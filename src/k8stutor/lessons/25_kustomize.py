from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, container, fail, require, require_deployment_ready
from k8stutor.shop import write_file

DEMO_FILES = {
    "demo/base/deployment.yaml": """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: hello
spec:
  replicas: 1
  selector:
    matchLabels:
      app: hello
  template:
    metadata:
      labels:
        app: hello
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          envFrom:
            - configMapRef:
                name: hello-config
""",
    "demo/base/kustomization.yaml": """
resources:
  - deployment.yaml
configMapGenerator:
  - name: hello-config
    literals:
      - GREETING=hello
""",
    "demo/test/kustomization.yaml": """
namePrefix: test-
resources:
  - ../base
""",
    "shop/base/web.yaml": """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 1
  selector:
    matchLabels:
      app: web
  template:
    metadata:
      labels:
        app: web
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          ports:
            - containerPort: 80
          volumeMounts:
            - name: page
              mountPath: /usr/share/nginx/html
      volumes:
        - name: page
          configMap:
            name: shop-page
---
apiVersion: v1
kind: Service
metadata:
  name: web
spec:
  selector:
    app: web
  ports:
    - port: 80
""",
    "shop/base/index.html": "<h1>Welcome to the shop</h1>\n",
}

BASE = """
resources:
  - web.yaml
configMapGenerator:
  - name: shop-page
    files:
      - index.html
"""
TEST = """
namespace: shop-test
resources:
  - ../base
"""
PROD = """
namespace: shop-prod
resources:
  - ../base
replicas:
  - name: web
    count: 3
patches:
  - target:
      kind: Deployment
      name: web
    patch: |
      apiVersion: apps/v1
      kind: Deployment
      metadata:
        name: web
      spec:
        template:
          spec:
            containers:
              - name: nginx
                resources:
                  requests:
                    cpu: 20m
                    memory: 32Mi
                  limits:
                    memory: 64Mi
"""

SETUP = """
for ns in shop-test shop-prod; do
  kubectl create namespace $ns --dry-run=client -o yaml | kubectl apply -f - >/dev/null
  kubectl label namespace $ns k8stutor=lesson --overwrite >/dev/null
done
"""


def generated_name(k):
    d = k.get("deployment", "test-hello")
    return [dig(container(d), "envFrom.0.configMapRef.name")] if d else []


def check_demo(k):
    require_deployment_ready(k, "test-hello", replicas=1)
    return "`test-hello` runs, and there is no file with that name in it."


def page(k, ns: str) -> str:
    rc, out = k.exec("deploy/web", "cat", "/usr/share/nginx/html/index.html", ns=ns)
    return out if rc == 0 else ""


def deployment(k, ns: str) -> dict:
    d = require(k, "deployment", "web", ns=ns)
    if not dig(d, "metadata.annotations", {}).get("kubectl.kubernetes.io/last-applied-configuration"):
        fail(f"Deployment `web` in `{ns}` was not created with `kubectl apply -k`.")
    want = dig(d, "spec.replicas", 1)
    if dig(d, "status.readyReplicas", 0) < want or dig(d, "status.updatedReplicas", 0) < want or dig(d, "status.replicas", 0) > want:
        fail(f"Deployment `web` in `{ns}` isn't fully rolled out yet: `kubectl get pods -n {ns}`.")
    name = dig(d, "spec.template.spec.volumes.0.configMap.name", "")
    if not name.startswith("shop-page-"):
        fail(f"In `{ns}`, the page comes from ConfigMap `{name}`. Let `configMapGenerator` make it, so that its name gets a hash.")
    return d


def check_test(k):
    d = deployment(k, "shop-test")
    if dig(d, "spec.replicas") != 1:
        fail(f"The test shop has {dig(d, 'spec.replicas')} replicas; it should have 1, as in the base.")
    if "Welcome to the shop" not in page(k, "shop-test"):
        fail("The web Pod in `shop-test` doesn't have the page from `index.html`.")
    return "The test shop runs, built from the base."


def check_prod(k):
    check_test(k)
    d = deployment(k, "shop-prod")
    if dig(d, "spec.replicas") != 3:
        fail(f"The real shop has {dig(d, 'spec.replicas')} replicas; it should have 3.")
    if dig(container(d), "resources.limits.memory") != "64Mi":
        fail("The real shop's container has no memory limit of `64Mi`.")
    if dig(container(d), "resources.requests.memory") != "32Mi":
        fail("The real shop's container doesn't request `32Mi` of memory.")
    t = k.get("deployment", "web", ns="shop-test")
    if container(t).get("resources"):
        fail("The test shop has limits too, so they are in the base. They should only be in the `prod` overlay.")
    return "Two shops from one base, each with its own size."


def check_sale(k):
    for ns in ("shop-test", "shop-prod"):
        deployment(k, ns)
        if "SALE" not in page(k, ns):
            fail(f"The web Pods in `{ns}` don't show the word `SALE` yet.")
    return "Both shops show the new page, and the Pods were replaced without a `rollout restart`."


LESSON = Lesson(
    title="Kustomize",
    summary="one set of manifests, several environments",
    namespace="kustomize",
    setup=SETUP,
    cleanup="kubectl delete namespace shop-test shop-prod --ignore-not-found --wait=true",
    files=DEMO_FILES,
    steps=[
        Page(
            title="The same thing twice, but not quite",
            text="""
            You need the shop twice: a small one for testing and a real one. They are nearly
            the same, but differ in namespace, number of replicas and limits. If you copy the
            files, they drift apart, and one day the test shop no longer tests anything.

            **Kustomize** keeps one copy, the **base**, and describes only the differences, in
            an **overlay** per environment:

            ```diagram
                          base/
                          web.yaml, index.html
                            ▲             ▲
                  refers to │             │ refers to
                        test/             prod/
                        namespace         namespace, 3 replicas, limits
                            │             │
                            ▼             ▼
                     finished YAML     finished YAML ──▶ kubectl apply
            ```

            There are no variables or templates in it: the base is ordinary YAML that you
            could apply as it is. Kustomize is built into kubectl, so you don't have to
            install anything.
            """,
        ),
        Task(
            title="See one work",
            text="""
            Look at the example in the directory `demo`. An overlay is a directory with a
            `kustomization.yaml` in it:

            ```
            !find demo -type f | xargs tail -n +1
            ```

            `kubectl kustomize` shows the finished YAML without applying it:

            ```
            kubectl kustomize demo/base
            kubectl kustomize demo/test
            ```

            Compare the two. Then apply the test version. It is `-k` with a directory now,
            instead of `-f` with a file:

            ```
            kubectl apply -k demo/test
            kubectl get all
            ```
            """,
            check=check_demo,
            solution="kubectl apply -k demo/test\nkubectl rollout status deployment/test-hello --timeout=120s",
            hints=["`kubectl apply -k demo/test`"],
        ),
        Quiz(
            title="A name with a tail",
            text="""
            The base asks for a ConfigMap `hello-config`. Look at what it became:

            ```
            kubectl get configmaps
            kubectl get deployment test-hello -o yaml
            ```

            What is the full name of the ConfigMap that Deployment `test-hello` uses?
            """,
            answers=generated_name,
            hints=["Under `envFrom` in the Deployment."],
            explain="""
            The tail is a hash of the contents, and Kustomize put the same name in the
            Deployment. When the contents change, the name changes, and so does the Pod
            template. That starts a rollout. In shop part 3 you had to run `rollout restart`
            yourself; here you get it for free.
            """,
        ),
        Task(
            title="Write a base and an overlay",
            text="""
            Now the shop. In `shop/base` there are two finished files, `web.yaml` and
            `index.html`. Read `web.yaml`: it expects a ConfigMap `shop-page`, which doesn't
            exist yet.

            Write two files:

            - `shop/base/kustomization.yaml`: includes `web.yaml`, and generates `shop-page`
              from the file `index.html`.
            - `shop/test/kustomization.yaml`: the base, in the namespace `shop-test`.

            Check with `kubectl kustomize shop/test` first, and then apply it.
            """,
            check=check_test,
            solution="mkdir -p shop/test\n" + write_file("shop/base/kustomization.yaml", BASE) + write_file("shop/test/kustomization.yaml", TEST)
            + "kubectl apply -k shop/test\nkubectl rollout status -n shop-test deployment/web --timeout=120s",
            hints=[
                "Start from the two files in `demo`.",
                "A generator can read `files:` instead of `literals:`. It is a list of file names.",
                "The overlay needs `namespace: shop-test` instead of `namePrefix`.",
                "Look at the result in the right namespace: `kubectl get pods -n shop-test`.",
            ],
        ),
        Page(
            title="Changing what the base says",
            text="""
            For common changes, `kustomization.yaml` has fields of its own:

            ```
            replicas:
              - name: hello
                count: 5
            images:
              - name: nginx
                newTag: 1.28-alpine
            ```

            For everything else there are **patches**. A patch is a piece of a manifest: just
            enough to find the right place, and what should be different there.

            ```
            patches:
              - target:
                  kind: Deployment
                  name: hello
                patch: |
                  apiVersion: apps/v1
                  kind: Deployment
                  metadata:
                    name: hello
                  spec:
                    template:
                      spec:
                        containers:
                          - name: nginx          # finds the container by its name
                            env:
                              - name: DEBUG
                                value: "yes"
            ```

            Kustomize merges it with the base, much as `kubectl apply` does with what is in
            the cluster.
            """,
        ),
        Task(
            title="Write the real shop",
            text="""
            Write `shop/prod/kustomization.yaml`, and apply it. In the real shop:

            - everything is in the namespace `shop-prod`;
            - `web` has 3 replicas;
            - its container requests `20m` CPU and `32Mi` memory, and may use at most `64Mi`
              memory.

            Don't change anything in the base: the test shop has to stay as it is.
            """,
            check=check_prod,
            solution="mkdir -p shop/prod\n" + write_file("shop/prod/kustomization.yaml", PROD)
            + "kubectl apply -k shop/prod\nkubectl rollout status -n shop-prod deployment/web --timeout=120s",
            hints=[
                "Copy `shop/test/kustomization.yaml`, and add one thing at a time. Look at `kubectl kustomize shop/prod` after each.",
                "`replicas` has a field of its own; `resources` needs a patch. (The word `resources` means two things here: at the top of the file it lists what to include, in a container it is CPU and memory.)",
                "`diff <(kubectl kustomize shop/test) <(kubectl kustomize shop/prod)` shows exactly how the two differ.",
            ],
        ),
        Quiz(
            title="Predict: one edit",
            text="""
            Next you change `index.html` in the base, and then apply both overlays. Will the
            Pods be replaced by themselves, without a `rollout restart`? (yes or no)
            """,
            answers=["yes", "y"],
            explain="""
            Yes. New contents give the ConfigMap a new hash and so a new name. The Deployment
            refers to the new name, and that is a change of its Pod template.
            """,
        ),
        Task(
            title="A sale in both shops",
            text="""
            Put the word `SALE` on the page, in both shops. One edit, two commands.
            """,
            check=check_sale,
            solution="""echo '<h1>Welcome to the shop</h1><p>SALE</p>' > shop/base/index.html
kubectl apply -k shop/test
kubectl apply -k shop/prod
kubectl rollout status -n shop-test deployment/web --timeout=120s
kubectl rollout status -n shop-prod deployment/web --timeout=120s""",
            hints=["Edit `shop/base/index.html`, then apply `shop/test` and `shop/prod`."],
        ),
        Quiz(
            title="What is left behind",
            text="""
            Look at the ConfigMaps in the test shop:

            ```
            kubectl get configmaps -n shop-test
            ```

            How many of them are called `shop-page-...`?
            """,
            answers=lambda k: [str(sum(c["metadata"]["name"].startswith("shop-page-") for c in k.list("configmaps", ns="shop-test")))],
            hints=["Don't count `kube-root-ca.crt`. Every namespace has that one."],
            explain="""
            The old one is still there. `kubectl apply` creates and changes, but it never
            deletes what is no longer in your files. It has one advantage: after a rollback,
            the old Pods find their old ConfigMap. To get rid of the rest you need something
            that remembers what it has applied. Helm does (next lesson), and so do the GitOps
            tools (lesson @n:gitops@).
            """,
        ),
        Page(
            title="How this connects",
            text="""
            Kustomize runs on your machine. The cluster never hears of it:

            ```diagram
             base + overlay ──kubectl kustomize──▶ plain YAML ──apply──▶ API server
            ```

            So when something looks wrong in the cluster, look at the finished YAML first.
            It tells you whether the mistake is in your files or happens in the cluster.

            The base can come from somewhere else, too: `resources` accepts a git URL. That is
            how many projects are published, and how you adapt them without changing their
            files.
            """,
        ),
        Quiz(
            title="Recall: look first",
            text="""
            Which `kubectl` subcommand shows what an overlay produces, without applying it?
            """,
            answers=["kustomize", "kubectl kustomize"],
            explain="""
            `kubectl kustomize <directory>`. `kubectl diff -k <directory>` goes one step
            further and compares it with the cluster.
            """,
        ),
        Quiz(
            title="Recall: what goes where",
            text="""
            The test environment needs a change that the real one must not get. In which of
            the two do you make it: the base or an overlay?
            """,
            answers=["overlay", "an overlay", "the overlay"],
            explain="""
            In the overlay for the test environment. What is in the base applies to all of
            them.
            """,
        ),
    ],
)
