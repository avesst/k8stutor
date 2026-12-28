import re

from k8stutor.kube import dig
from k8stutor.lesson import (
    Lesson, Page, Quiz, Task, container, fail, labels, pods_for, require, require_applied, require_deployment_ready,
)

ORIG = "k8stutor/original-pods"


def check_create(k):
    d = require(k, "deployment", "web")
    image = container(d)["image"]
    if not image.startswith("nginx:1.27"):
        fail(f"Deployment `web` uses image `{image}`; it should use `nginx:1.27-alpine`.")
    require_deployment_ready(k, "web", replicas=3)
    return "Deployment `web` has 3 ready replicas."


def owned_replicasets(k, name="web"):
    return [
        rs for rs in k.list("replicasets")
        if any(o.get("kind") == "Deployment" and o.get("name") == name
               for o in dig(rs, "metadata.ownerReferences", []))
    ]


def rs_names(k):
    return [rs["metadata"]["name"] for rs in owned_replicasets(k) if dig(rs, "spec.replicas", 0) > 0]


# Remember which Pods existed when the step began, so the check can tell a replacement apart.
RECORD_PODS = f"""
pods=$(kubectl get pods -l app=web -o jsonpath='{{.items[*].metadata.name}}' 2>/dev/null || true)
kubectl annotate deployment web "{ORIG}=$pods" --overwrite >/dev/null 2>&1 || true
"""


def check_selfheal(k):
    d = require(k, "deployment", "web")
    orig = dig(d, "metadata.annotations", {}).get(ORIG)
    if not orig:
        fail("The tutor could not record the Pods at the start of this step. Press r to reset the lesson and redo it.")
    orig = set(orig.split())
    current = {p["metadata"]["name"] for p in pods_for(k, "app=web")}
    if current <= orig:
        fail("All Pods are still the originals. Delete one of them: `kubectl delete pod <name>`.")
    require_deployment_ready(k, "web", replicas=3)
    new = ", ".join(sorted(current - orig))
    return f"A replacement Pod appeared: {new}. The ReplicaSet noticed 2 != 3 and fixed it."


def check_scale(k):
    require_deployment_ready(k, "web", replicas=5)
    return "Five replicas, all ready."


def check_clock(k):
    d = require(k, "deployment", "clock")
    require_applied(d, "clock.yaml")
    image = container(d)["image"]
    if image != "busybox:1.37":
        fail(f"Deployment `clock` uses image `{image}`; it should use `busybox:1.37`.")
    if labels(d["spec"]["template"]).get("app") != "clock":
        fail("The Pods of Deployment `clock` should have the label `app=clock` (`spec.template.metadata.labels`).")
    if not (container(d).get("command") or container(d).get("args")):
        fail("The container has no `command`, so busybox has nothing to do and exits.")
    require_deployment_ready(k, "clock", replicas=2)
    for p in pods_for(k, "app=clock"):
        name = p["metadata"]["name"]
        if not re.search(r"\d\d:\d\d:\d\d", k.logs(name)):
            fail(f"Pod `{name}` runs, but it has not printed the time. Look at `kubectl logs {name}`.")
    return "Deployment `clock` runs from a manifest you wrote yourself."


LESSON = Lesson(
    title="Deployments and ReplicaSets",
    summary="keeping N copies running, whatever happens",
    namespace="deployments",
    steps=[
        Page(
            title="Controllers: the systemd of Kubernetes",
            text="""
            In lesson @n:pods@ a deleted Pod stayed dead. In practice you almost never create
            Pods yourself. You create a **controller** object that creates Pods for you
            and keeps them running.

            Every controller runs the same loop, over and over:

            ```diagram
                      ┌───────────────────────────────┐
                      │ desired: spec.replicas = 3    │
                      └───────────────┬───────────────┘
                                      ▼
               ┌──────▶  observe: count Pods matching the selector
               │                      │
               │                      ▼
               │         differs? create or delete Pods
               │                      │
               └──────────────────────┘   repeat forever
            ```

            For stateless applications the controller is a **Deployment**. It works
            through a middle layer:

            ```diagram
             ┌ Deployment web ─────────────────────────────────┐
             │ 3 replicas of nginx:1.27, rollout strategy      │
             └───────────────────────┬─────────────────────────┘
                                     │ owns
             ┌ ReplicaSet web-6d4f9c ┴─────────────────────────┐
             │ exactly 3 Pods with pod-template-hash=6d4f9c    │
             └───────┬─────────────────┬─────────────────┬─────┘
                     │ owns            │                 │
             ┌───────┴───────┐ ┌───────┴───────┐ ┌───────┴───────┐
             │ Pod           │ │ Pod           │ │ Pod           │
             │ web-6d4f9c-.. │ │ web-6d4f9c-.. │ │ web-6d4f9c-.. │
             └───────────────┘ └───────────────┘ └───────────────┘
            ```

            The ReplicaSet keeps the count right. The Deployment manages ReplicaSets, one
            per version of the Pod template, which is what makes rolling updates possible
            (lesson @n:rollouts@).
            """,
        ),
        Task(
            title="Create a Deployment",
            text="""
            Create a Deployment named `web` with 3 replicas of `nginx:1.27-alpine`:

            ```
            kubectl create deployment web --image=nginx:1.27-alpine --replicas=3
            kubectl get deployments,replicasets,pods
            ```

            `kubectl create deployment` labels the Pods `app=web` and uses that label as
            the selector. To see the YAML it would generate, add
            `--dry-run=client -o yaml`. That is a good way to learn the manifest format.
            """,
            check=check_create,
            solution="""
kubectl create deployment web --image=nginx:1.27-alpine --replicas=3
kubectl rollout status deployment/web --timeout=120s
""",
            hints=[
                "`kubectl create deployment web --image=nginx:1.27-alpine --replicas=3`",
                "If replicas are not ready, `kubectl get pods` and `kubectl describe pod <name>` show why.",
            ],
        ),
        Quiz(
            title="Meet the ReplicaSet",
            text="""
            You did not create a ReplicaSet, but there is one:

            ```
            kubectl get replicasets
            kubectl describe replicaset
            ```

            What is the ReplicaSet's name?
            """,
            answers=rs_names,
            hints=["`kubectl get rs` (rs is the short name)."],
            explain="""
            The suffix is the **pod-template-hash**: a hash of the Pod template. Change the
            template (for example the image) and you get a new hash, a new ReplicaSet,
            and new Pods. Pod names add another random suffix on top.
            """,
        ),
        Quiz(
            title="Who owns a Pod?",
            text="""
            Objects created by a controller carry an **ownerReference** pointing to their
            parent. That is how `kubectl delete deployment` cascades down to everything
            below it, and how garbage collection works.

            ```
            kubectl get pods
            kubectl get pod <one-pod-name> -o jsonpath='{.metadata.ownerReferences[0].kind}{"\\n"}'
            ```

            Which **kind** of object directly owns the Pods?
            """,
            answers=["ReplicaSet", "replicasets", "rs"],
            hints=["Not the Deployment: look at `.metadata.ownerReferences` of a Pod."],
            explain="""
            And the ReplicaSet in turn is owned by the Deployment. You can see the whole
            chain at once with `kubectl describe pod <name>` (the "Controlled By" line).
            """,
        ),
        Task(
            title="Self-healing",
            text="""
            Now repeat the experiment from lesson @n:pods@. In one window, watch the Pods. In
            another window (or after Ctrl-C), delete one:

            ```
            kubectl get pods -w
            kubectl delete pod <one-of-the-web-pods>
            ```

            The Pod goes, and within a second a new one with a different name appears. The
            ReplicaSet saw 2 Pods where 3 were wanted. The same thing happens when a node
            dies: the Pods on it are replaced on the remaining nodes.
            """,
            setup=RECORD_PODS,
            check=check_selfheal,
            solution="""
kubectl delete pod "$(kubectl get pods -l app=web -o jsonpath='{.items[0].metadata.name}')"
kubectl rollout status deployment/web --timeout=120s
""",
            hints=[
                "Copy a Pod name from `kubectl get pods` and run `kubectl delete pod <name>`.",
            ],
        ),
        Quiz(
            title="Predict: scaling",
            text="""
            Before the next step: you will scale `web` from 3 to 5 replicas. How many
            ReplicaSets will the Deployment have afterwards?
            """,
            answers=["1", "one"],
            explain="""
            One. Scaling only changes `spec.replicas`; the same ReplicaSet creates two
            more Pods. A new ReplicaSet appears only when the Pod template changes,
            which is the next lesson.
            """,
        ),
        Task(
            title="Scaling",
            text="""
            Change the number of replicas to 5:

            ```
            kubectl scale deployment web --replicas=5
            kubectl get pods -o wide
            ```

            Notice how the scheduler spreads the Pods across the worker nodes. Scaling
            down picks Pods to remove (unready and younger Pods go first).

            `kubectl scale` edits `spec.replicas` on the Deployment object. You could do
            the same with `kubectl edit deployment web` or by changing a manifest and
            running `kubectl apply`.
            """,
            check=check_scale,
            solution="""
kubectl scale deployment web --replicas=5
kubectl rollout status deployment/web --timeout=120s
""",
            hints=["`kubectl scale deployment web --replicas=5`"],
        ),
        Quiz(
            title="Who is in charge?",
            text="""
            Try to go behind the Deployment's back and scale its ReplicaSet directly:

            ```
            kubectl scale replicaset <rs-name> --replicas=1
            kubectl get rs -w
            ```

            Wait a few seconds. How many replicas does the ReplicaSet have afterwards?
            """,
            answers=["5", "five"],
            hints=["The Deployment controller reconciles its ReplicaSets too. Who wants how many?"],
            explain="""
            The Deployment still says 5, so the Deployment controller put the ReplicaSet
            back to 5. Always change the **top-level** object. The same rule applies one
            level up with GitOps: if Argo CD or Flux manages the Deployment, a manual
            `kubectl scale` gets reverted to what is in git.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            This lesson added the first real **owns** chain, and showed that owning
            and selecting work together:

            ```diagram
             Deployment web ━━owns━━▶ ReplicaSet web-6d4f9c ━━owns━━▶ Pod × 3
                                              ┊ selects app=web,pod-template-hash=6d4f9c
                                              └┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄▶ (counts them)
            ```

            **Owns** decides what is deleted together. **Selects** decides what the
            ReplicaSet counts. That is why the unlabelled Pod in lesson @n:bigpicture@ was no longer
            counted, and a replacement appeared.

            The ReplicaSet controller is the loop from lesson @n:bigpicture@ in its plainest form:
            desired 3, observed 2, create 1.
            """,
        ),
        Quiz(
            title="Recall: cascading delete",
            text="""
            Deleting the Deployment also deletes its ReplicaSet and Pods. Which kind of
            link makes that happen: owns, selects or refers to?
            """,
            answers=["owns", "own", "owner", "ownership"],
            explain="""
            Owns. The garbage collector deletes objects whose owner is gone.
            """,
        ),
        Quiz(
            title="Recall: lesson @n:bigpicture@ revisited",
            text="""
            In lesson @n:bigpicture@ you removed the `app` label from a Pod and a new Pod appeared.
            Which object created it: the Deployment, the ReplicaSet or the Service?
            """,
            answers=["replicaset", "the replicaset", "rs", "replica set"],
            explain="""
            The ReplicaSet. It counts Pods by selector, saw 2 instead of 3, and created
            one. The Deployment only manages ReplicaSets.
            """,
            hints=["Which object directly owns Pods?"],
        ),
        Page(
            title="Three parts of a Deployment",
            text="""
            So far commands wrote the manifest for you. Next you write one yourself. The
            `spec` of a Deployment answers three questions:

            ```diagram
             replicas   how many Pods should there be?
             selector   which Pods count?          a label query
             template   what does a new Pod look like?   a Pod, with its own labels
            ```

            The ReplicaSet creates Pods from `template` and finds them again with
            `selector`. So the template must give every Pod the labels that the selector
            looks for. If it doesn't, the ReplicaSet would never see its own Pods, and the
            API server refuses the manifest.
            """,
        ),
        Task(
            title="Write it from an empty file",
            text="""
            Write `clock.yaml`, a Deployment named `clock`:

            - It keeps 2 Pods running, labelled `app=clock`.
            - Each runs `busybox:1.37` and prints the date every 5 seconds, forever.

            In a shell, that is `while true; do date; sleep 5; done`.

            ```
            !${EDITOR:-vi} clock.yaml
            kubectl apply --dry-run=server -f clock.yaml
            kubectl apply -f clock.yaml
            kubectl logs deployment/clock
            ```

            Start with the Pod, as in lesson @n:manifests@, and build the Deployment around
            it. Look fields up with `kubectl explain deployment.spec` and
            `kubectl explain pod.spec.containers`. Don't generate the file with
            `kubectl create` this time.
            """,
            check=check_clock,
            solution="""
cat > clock.yaml <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: clock
spec:
  replicas: 2
  selector:
    matchLabels:
      app: clock
  template:
    metadata:
      labels:
        app: clock
    spec:
      containers:
        - name: clock
          image: busybox:1.37
          command: ["sh", "-c", "while true; do date; sleep 5; done"]
EOF
kubectl apply -f clock.yaml
kubectl rollout status deployment/clock --timeout=120s
""",
            hints=[
                "The top: `apiVersion: apps/v1`, `kind: Deployment`, `metadata` with the name, and `spec`.",
                "`spec` has three parts at the same level: `replicas`, `selector` (with `matchLabels`) and `template`.",
                "`template` holds `metadata` (with `labels`) and `spec` (with `containers`): a Pod without `apiVersion` and `kind`.",
                "The container's `command` is a list: the program, then its arguments. To run a shell loop: `[\"sh\", \"-c\", \"<the loop>\"]`.",
            ],
        ),
    ],
)
