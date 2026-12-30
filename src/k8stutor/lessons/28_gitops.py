from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, labels, require, require_applied, require_deployment_ready
from k8stutor.shop import write_file

NS = "gitops"
GIT_NS = "gitops-git"
FLUX = "https://github.com/fluxcd/flux2/releases/download/v2.10.2/install.yaml"
REPO = f"http://git.{GIT_NS}:3000/tutor/config.git"
KUSTOMIZATION = "kustomizations.kustomize.toolkit.fluxcd.io"


def app(name: str, replicas: int) -> str:
    return f"""apiVersion: apps/v1
kind: Deployment
metadata:
  name: {name}
spec:
  replicas: {replicas}
  selector:
    matchLabels:
      app: {name}
  template:
    metadata:
      labels:
        app: {name}
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
"""


SETUP = f"""
command -v git >/dev/null || {{ echo "This lesson needs the program git, which is not installed."; exit 1; }}
echo "Installing Flux and a small git server..."
kubectl apply --server-side --force-conflicts -f {FLUX} >/dev/null
# The lesson uses only two of Flux's controllers, and those wait for the notification-controller.
kubectl get deployments -n flux-system -o name | grep -vE '(source|kustomize|notification)-controller' \\
  | xargs -r kubectl scale -n flux-system --replicas=0 >/dev/null
kubectl create namespace {GIT_NS} --dry-run=client -o yaml | kubectl apply -f - >/dev/null
kubectl label namespace {GIT_NS} k8stutor=lesson --overwrite >/dev/null
kubectl apply -n {GIT_NS} -f - >/dev/null <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: git
spec:
  strategy: {{type: Recreate}}
  selector:
    matchLabels: {{app: git}}
  template:
    metadata:
      labels: {{app: git}}
    spec:
      containers:
        - name: gitea
          image: gitea/gitea:1.24-rootless
          env:
            - {{name: GITEA__security__INSTALL_LOCK, value: "true"}}
            - {{name: GITEA__database__DB_TYPE, value: sqlite3}}
            - {{name: GITEA__database__PATH, value: /var/lib/gitea/gitea.db}}
            - {{name: GITEA__repository__ENABLE_PUSH_CREATE_USER, value: "true"}}
            - {{name: GITEA__repository__DEFAULT_PUSH_CREATE_PRIVATE, value: "false"}}
          readinessProbe:
            httpGet: {{path: /api/healthz, port: 3000}}
            periodSeconds: 3
          volumeMounts:
            - {{name: data, mountPath: /var/lib/gitea}}
      volumes:
        - name: data
          emptyDir: {{}}
---
apiVersion: v1
kind: Service
metadata:
  name: git
spec:
  type: NodePort
  selector: {{app: git}}
  ports: [{{port: 3000}}]
EOF
kubectl rollout status -n {GIT_NS} deployment/git --timeout=240s >/dev/null
kubectl exec -n {GIT_NS} deploy/git -- gitea admin user create --username tutor --password k8stutor \\
  --email tutor@example.test --must-change-password=false >/dev/null 2>&1 || true
ip=$(kubectl get nodes -o jsonpath='{{.items[0].status.addresses[?(@.type=="InternalIP")].address}}')
port=$(kubectl get service git -n {GIT_NS} -o jsonpath='{{.spec.ports[0].nodePort}}')
url="http://tutor:k8stutor@$ip:$port/tutor/config.git"
# After a pause, go on with the learner's own repository. The server has lost its copy.
new=; [ -d config/.git ] || {{ new=1; rm -rf config; git init -q -b main config; git -C config remote add origin "$url"; }}
cd config
git remote set-url origin "$url"
if [ -n "$new" ]; then
git config user.name "k8stutor learner"
git config user.email learner@example.test
git config commit.gpgsign false
mkdir demo shop
cat > demo/demo.yaml <<'EOF'
{app("demo", 1).strip()}
EOF
cat > shop/web.yaml <<'EOF'
{app("web", 1).strip()}
EOF
cat > shop/old-banner.yaml <<'EOF'
{app("old-banner", 1).strip()}
EOF
git add .
git commit -q -m "Add demo and shop"
fi
# The port of the Service opens a moment after the Pod is Ready.
for i in $(seq 30); do git push -q --force -u origin main 2>/dev/null && break; sleep 2; done
git push -q --force -u origin main
kubectl create configmap first-commit --from-literal=sha="$(git rev-list --max-parents=0 HEAD)" --dry-run=client -o yaml | kubectl apply -f - >/dev/null
cd ..
kubectl wait --for=condition=Established crd/{KUSTOMIZATION} crd/gitrepositories.source.toolkit.fluxcd.io --timeout=60s >/dev/null
kubectl rollout status -n flux-system deployment/source-controller --timeout=240s >/dev/null
kubectl rollout status -n flux-system deployment/kustomize-controller --timeout=240s >/dev/null
kubectl rollout status -n flux-system deployment/notification-controller --timeout=240s >/dev/null
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: source.toolkit.fluxcd.io/v1
kind: GitRepository
metadata:
  name: config
spec:
  url: {REPO}
  ref:
    branch: main
  interval: 15s
---
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: demo
spec:
  sourceRef:
    kind: GitRepository
    name: config
  path: ./demo
  targetNamespace: {NS}
  prune: true
  interval: 20s
EOF
kubectl wait --for=condition=Ready gitrepository/config {KUSTOMIZATION}/demo --timeout=120s >/dev/null
if [ -e shop-sync.yaml ]; then kubectl apply -f shop-sync.yaml >/dev/null || true; fi
"""

CLEANUP = f"""
kubectl delete {KUSTOMIZATION},gitrepositories.source.toolkit.fluxcd.io -n {NS} --all --ignore-not-found --timeout=60s 2>/dev/null || true
kubectl delete namespace {GIT_NS} --ignore-not-found --wait=true
kubectl delete -f {FLUX} --ignore-not-found --timeout=180s >/dev/null 2>&1 || true
"""

SYNC = f"""
apiVersion: kustomize.toolkit.fluxcd.io/v1
kind: Kustomization
metadata:
  name: shop
spec:
  sourceRef:
    kind: GitRepository
    name: config
  path: ./shop
  targetNamespace: {NS}
  prune: true
  interval: 20s
"""

BAD_COMMIT = f"""
kubectl get {KUSTOMIZATION} shop >/dev/null 2>&1 || {{ echo "The shop isn't synchronised yet. Finish the earlier steps of this lesson first, then come back."; exit 1; }}
url=$(git -C config remote get-url origin)
tmp=$(mktemp -d)
git clone -q "$url" "$tmp/c"
cd "$tmp/c"
sed -i 's/replicas: .*/replicas: three/' shop/web.yaml
git -c user.name="A colleague" -c user.email=colleague@example.test -c commit.gpgsign=false commit -q -am "Scale the shop" || true
git push -q origin main
cd / && rm -rf "$tmp"
kubectl wait --for=condition=Ready=False {KUSTOMIZATION}/shop -n {NS} --timeout=90s >/dev/null || true
"""


def ready(obj: dict) -> tuple[bool, str]:
    for c in dig(obj, "status.conditions", []):
        if c["type"] == "Ready":
            return c["status"] == "True", c.get("message", "")
    return False, "it has not been processed yet"


def synced(k) -> dict:
    ks = require(k, KUSTOMIZATION, "shop", what="Kustomization")
    ok, msg = ready(ks)
    if not ok:
        fail(f"Kustomization `shop` is not Ready: {msg[:300]}")
    return ks


def by_flux(d: dict) -> bool:
    return labels(d).get("kustomize.toolkit.fluxcd.io/name") == "shop"


def check_sync(k):
    require_applied(require(k, KUSTOMIZATION, "shop", what="Kustomization"), "shop-sync.yaml")
    ks = synced(k)
    if dig(ks, "spec.prune") is not True:
        fail("Objects that disappear from git should be deleted too. Which field of the Kustomization does that?")
    for name in ("web", "old-banner"):
        if not by_flux(require(k, "deployment", name)):
            fail(f"Deployment `{name}` was not created by the Kustomization `shop`.")
    return "Flux has read the directory `shop` and applied it."


def check_scaled(k):
    ks = synced(k)
    first = dig(k.get("configmap", "first-commit") or {}, "data.sha", "")
    if first and first in dig(ks, "status.lastAppliedRevision", ""):
        fail("Flux has not seen a new commit yet. Did you commit **and** push? It looks every 15 seconds.")
    require_deployment_ready(k, "web", replicas=3)
    return "You changed a file, and the cluster followed."


def check_pruned(k):
    check_sync_ok = synced(k)
    if k.get("deployment", "old-banner"):
        fail(f"Deployment `old-banner` is still there. Flux has applied `{dig(check_sync_ok, 'status.lastAppliedRevision', '')[:20]}`; is its file gone from git, and is that pushed?")
    require(k, "deployment", "web")
    return "Gone from git, and gone from the cluster."


def check_reverted(k):
    ks = synced(k)
    if dig(ks, "status.lastAttemptedRevision") != dig(ks, "status.lastAppliedRevision"):
        fail("Flux is still working on the latest commit. Check again in a few seconds.")
    require_deployment_ready(k, "web", replicas=3)
    return "The history now shows both the mistake and the repair."


LESSON = Lesson(
    title="GitOps with Flux",
    summary="git decides what runs in the cluster",
    namespace=NS,
    setup=SETUP,
    cleanup=CLEANUP,
    steps=[
        Page(
            title="Who runs kubectl apply?",
            text=f"""
            So far it was you. That works until there are two of you, or until someone fixes
            something directly in the cluster and forgets to tell. Then nobody knows what is
            supposed to run.

            With **GitOps**, a controller inside the cluster does it instead. It fetches a git
            repository and applies what is in it, again and again:

            ```diagram
             you ──git push──▶ git repository
                                    ▲
                                    │ fetch, every 15 seconds
                                    │
             cluster:        Flux ──┴──▶ compare ──▶ apply the difference
            ```

            The cluster fetches; nobody sends. So no build server needs credentials for your
            cluster, and git is always right: who changed what, when, and how to undo it.

            You use GitOps at work already, so this lesson looks at the other side: what
            happens in the cluster. The tutor has installed **Flux** and a small git server.
            Your copy of the repository is in the directory `config`.

            (git doesn't run inside the tutor. Open a shell with `s`, or `k8stutor shell`, or
            put `!` in front: `!git -C config log`.)
            """,
        ),
        Quiz(
            title="See one work",
            text="""
            Flux already takes care of the directory `demo`. Compare what git says with what
            runs:

            ```
            !cat config/demo/demo.yaml
            kubectl get deployment demo
            ```

            Now do what you shouldn't, and change it in the cluster. Then wait half a minute:

            ```
            kubectl scale deployment demo --replicas=4
            kubectl get deployment demo -w
            ```

            How many replicas does `demo` end up with?
            """,
            answers=["1", "one"],
            hints=["Flux looks every 20 seconds. What does git say?"],
            explain="""
            One, as in git. The difference between git and the cluster is called **drift**,
            and Flux corrects it. That is a blessing, until you are fixing something in the
            middle of the night and your fix disappears: `kubectl patch kustomization demo
            --type=merge -p '{"spec":{"suspend":true}}'` pauses it.
            """,
        ),
        Page(
            title="Two objects do it",
            text=f"""
            Flux is an operator (lesson @n:operators@) with kinds of its own. A GitRepository
            says what to fetch, and a Kustomization what to apply:

            ```
            apiVersion: source.toolkit.fluxcd.io/v1
            kind: GitRepository
            metadata:
              name: config
            spec:
              url: {REPO}
              ref:
                branch: main
              interval: 15s                 # how often to look
            ---
            apiVersion: kustomize.toolkit.fluxcd.io/v1
            kind: Kustomization
            metadata:
              name: demo
            spec:
              sourceRef:                    # from which source
                kind: GitRepository
                name: config
              path: ./demo                  # which directory in it
              targetNamespace: {NS}        # where the objects go
              prune: true                   # delete what is no longer in git
              interval: 20s                 # how often to compare with the cluster
            ```

            Don't confuse this Kustomization with the file `kustomization.yaml` from lesson
            @n:kustomize@. This one is an object in the cluster. It can point to a directory
            with such a file in it, or to one with ordinary manifests, as here.

            See both with `kubectl get gitrepositories,kustomizations`.
            """,
        ),
        Task(
            title="Hand over the shop",
            text="""
            The repository has another directory, `shop`, that nobody applies yet. Write
            `shop-sync.yaml`: a Kustomization `shop` that keeps this namespace equal to that
            directory, and deletes what disappears from it. Apply it.

            ```
            kubectl get kustomizations
            kubectl get deployments
            ```

            (Put the file next to `config`, not inside it.)
            """,
            check=check_sync,
            solution=write_file("shop-sync.yaml", SYNC) + f"kubectl apply -f shop-sync.yaml\nkubectl wait --for=condition=Ready {KUSTOMIZATION}/shop --timeout=120s",
            hints=[
                "The Kustomization `demo` on the previous page needs only two changes.",
                "The source is the same GitRepository. You don't need a second one.",
                "If READY is False, the message in the same line says why.",
            ],
        ),
        Task(
            title="Change something, with git",
            text="""
            Make the shop's `web` run 3 replicas. This time, keep your hands off `kubectl
            apply` and `kubectl scale`:

            ```
            cd config
            ${EDITOR:-vi} shop/web.yaml
            git commit -am "Run three replicas of web"
            git push
            kubectl get kustomizations -w
            ```

            The REVISION in the STATUS column is the commit that is applied. Compare it with
            `git log --oneline`.
            """,
            check=check_scaled,
            solution="cd config\nsed -i 's/replicas: .*/replicas: 3/' shop/web.yaml\ngit commit -q -am 'Run three replicas of web'\ngit push -q",
            hints=[
                "`git status` shows what isn't committed, or isn't pushed.",
                "`kubectl get gitrepositories` shows the last commit that Flux has fetched.",
            ],
        ),
        Quiz(
            title="Predict: remove a file",
            text="""
            `shop/old-banner.yaml` describes a Deployment that nobody needs any more. If you
            only delete the file, commit and push, does the Deployment disappear from the
            cluster? (yes or no)
            """,
            answers=["yes", "y"],
            hints=["Look at your `shop-sync.yaml`."],
            explain="""
            Yes, because of `prune: true`. Flux remembers what it has applied, which `kubectl
            apply` doesn't. The other side of it: if you delete the wrong directory in git, it
            disappears from production too.
            """,
        ),
        Task(
            title="Clean up, with git",
            text="""
            Remove `old-banner` from the shop, the GitOps way.
            """,
            check=check_pruned,
            solution="cd config\ngit rm -q shop/old-banner.yaml\ngit commit -q -m 'Remove the old banner'\ngit push -q",
            hints=["`git rm shop/old-banner.yaml`, then commit and push."],
        ),
        Quiz(
            title="A colleague's commit",
            setup=BAD_COMMIT,
            text="""
            A colleague has pushed a change to the shop, and says that nothing happened. Check
            whether the shop still runs, and find out what Flux thinks of the commit:

            ```
            kubectl get deployment web
            kubectl get kustomizations
            kubectl describe kustomization shop
            ```

            Which field of the Deployment does the API server refuse?
            """,
            answers=["replicas", "spec.replicas", ".spec.replicas"],
            hints=[
                "The reason is in the status of the Kustomization, not in that of the Deployment.",
                "The message mentions `.spec.` and then the name of the field.",
            ],
            explain="""
            `replicas`: somebody wrote `three` instead of `3`. The shop itself is unharmed. It
            still runs the last version that worked, and only the update is stuck. That is why
            "nothing happens after my push" means: look at the status of the GitOps object
            first.
            """,
        ),
        Task(
            title="Undo it",
            text="""
            Undo your colleague's commit, so that the history shows what happened. The shop
            should run 3 replicas, and the Kustomization should be Ready again.
            """,
            check=check_reverted,
            solution="cd config\ngit pull -q\ngit revert --no-edit HEAD >/dev/null\ngit push -q",
            hints=[
                "Fetch the commit first: `git pull`.",
                "`git revert HEAD` makes a new commit that undoes the last one.",
            ],
        ),
        Page(
            title="Flux and Argo CD",
            text="""
            The other widespread tool is **Argo CD**. It does the same job:

            | | Flux | Argo CD |
            |---|---|---|
            | What to apply | GitRepository + Kustomization | Application |
            | Delete what is gone from git | `prune: true` | `automated.prune: true` |
            | Correct changes in the cluster | always | `automated.selfHeal: true` |
            | Apply without a click | always | only with `automated` |
            | Helm charts | HelmRelease | in the Application |
            | See it | `kubectl`, `flux` | a web page |

            Notice the defaults. Argo CD only shows a difference and waits, unless you tell it
            otherwise.

            Two questions that every GitOps setup must answer:

            - **Secrets** can't be in git as they are. Encrypt them (SOPS works directly with
              Flux, Sealed Secrets with both), or keep only a reference in git and let the
              External Secrets operator fetch the value.
            - **Environments**: one overlay per environment, from lesson @n:kustomize@, and
              one Kustomization or Application for each.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            It is the loop from lesson @n:bigpicture@ once more, one level further out:

            ```diagram
             git ──▶ Kustomization ──▶ Deployment ──▶ ReplicaSet ──▶ Pods
                     Flux              each controller compares what should be
                                       with what is, and corrects the difference
            ```

            So you can also look for a fault in that order. Has the commit been fetched
            (GitRepository)? Has it been applied (Kustomization)? Only then look at the
            Deployment and its Pods.
            """,
        ),
        Quiz(
            title="Recall: a fix that disappears",
            text="""
            At night you fix something with `kubectl edit`. A minute later, the change is
            gone. Where should you have made it?
            """,
            answers=["git", "in git", "the git repository", "in the git repository", "repository", "the repository"],
            explain="""
            In git. Or, in an emergency, pause the synchronisation first, and don't forget to
            put the change in git and start it again.
            """,
        ),
        Quiz(
            title="Recall: what prune does",
            text="""
            `kubectl apply` leaves objects alone when their file is gone. Which field of a Flux
            Kustomization makes it delete them?
            """,
            answers=["prune", "spec.prune", "prune: true"],
            explain="""
            `prune: true`. Check it before you move files around in a repository that runs
            production.
            """,
        ),
    ],
)
