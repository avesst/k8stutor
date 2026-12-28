from k8stutor.kube import dig
from k8stutor.lesson import (
    Lesson, Page, Quiz, Task, container, fail, labels, require, require_applied, require_deployment_ready,
)

IMAGE = "nginx:1.27-alpine"

WEB_SOLUTION = """
cat > web.yaml <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 4
  selector:
    matchLabels:
      app: shop
      tier: web
  strategy:
    rollingUpdate:
      maxSurge: 1
      maxUnavailable: 0
  template:
    metadata:
      labels:
        app: shop
        tier: web
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          ports:
            - containerPort: 80
EOF
kubectl apply -f web.yaml
kubectl rollout status deployment/web --timeout=120s
"""

# Scaling first leaves three old Pods running; the bad image then adds one that never starts.
BREAK = """
kubectl scale deployment/web --replicas=3
kubectl rollout status deployment/web --timeout=60s
kubectl set image deployment/web '*=nginx:1.27-alpnie'
"""


def max_unavailable(d: dict) -> int:
    """maxUnavailable as a number of Pods; percentages round down."""
    v = str(dig(d, "spec.strategy.rollingUpdate.maxUnavailable", 0))
    return int(v[:-1]) * dig(d, "spec.replicas", 1) // 100 if v.endswith("%") else int(v)


def require_web(k) -> dict:
    d = require(k, "deployment", "web")
    require_applied(d, "web.yaml")
    image = container(d)["image"]
    if image != IMAGE:
        fail(f"Deployment `web` uses image `{image}`; it should use `{IMAGE}`.")
    got = labels(d["spec"]["template"])
    if got.get("app") != "shop" or got.get("tier") != "web":
        fail(f"The Pods get the labels `{got}`; they should have `app=shop` and `tier=web`. "
             "A selector cannot be changed later: if apply refuses, delete the Deployment first.")
    if dig(d, "spec.strategy.type") != "RollingUpdate":
        fail("Deployment `web` replaces all Pods at once during an update. Use the RollingUpdate strategy.")
    require_deployment_ready(k, "web", replicas=4)
    if max_unavailable(d) > 0:
        fail(f"During an update, {max_unavailable(d)} of the 4 Pods may be missing. The shop needs all 4: "
             "look at `kubectl explain deployment.spec.strategy.rollingUpdate`.")
    return d


def check_web(k):
    require_web(k)
    return "The shop's web front runs from your own manifest."


def check_repaired(k):
    require_web(k)
    return "The cluster matches your file again: 4 Pods with the right image."


LESSON = Lesson(
    title="The shop, part 1: a web front",
    summary="build your own app, starting from nothing",
    namespace="shop",
    workdir="shop",
    steps=[
        Page(
            title="An app of your own",
            text="""
            From here on you also build one application of your own: a small **shop**. It
            starts with a web front and grows after later lessons. Two things are different
            from the other lessons:

            - **You get goals, not commands.** There is no starter file. Decide which
              object you need, and write it.
            - **The files are yours.** They are in a directory of their own, `shop`, and
              resetting the lesson removes the objects in the cluster but leaves your files.
              Keep them in git if you like.

            Getting stuck is part of it. This works for every manifest:

            ```
            kubectl explain <kind>.spec              # which fields are there?
            kubectl apply --dry-run=server -f <file> # is it valid?
            kubectl get events                       # what happened?
            ```
            """,
        ),
        Task(
            title="Goal: a web front",
            text="""
            Write `web.yaml` and apply it. The shop needs:

            - something named `web` that keeps **4** copies of `nginx:1.27-alpine` running,
              and replaces them if they die;
            - the labels `app=shop` and `tier=web` on every Pod;
            - container port 80 listed;
            - **all 4** copies available during an update, never fewer.

            The last one is from lesson @n:rollouts@: the default setting is not enough.
            """,
            check=check_web,
            solution=WEB_SOLUTION,
            hints=[
                "Something that keeps N copies running and handles updates: which kind is that? `kubectl api-resources` shows its `apiVersion`.",
                "`spec` needs `replicas`, `selector` and `template`. The template is a Pod without `apiVersion` and `kind`.",
                "Both labels go in two places: `selector.matchLabels` and `template.metadata.labels`.",
                "For the last goal: `kubectl explain deployment.spec.strategy.rollingUpdate`. How many Pods may be unavailable?",
            ],
        ),
        Quiz(
            title="Something is wrong",
            setup=BREAK,
            text="""
            A colleague "only changed a small thing" in the cluster, and now the latest
            release never finishes. Find the Pod that is stuck.

            A Pod goes through these stages, in this order:

            `created`, `scheduled`, `image pulled`, `started`, `ready`

            What is the last stage the stuck Pod reached?
            """,
            answers=["scheduled"],
            hints=[
                "`kubectl get pods -o wide` shows which Pod is stuck, and whether it has a node.",
                "`kubectl describe pod <name>`: the Events at the bottom list the stages it passed.",
            ],
            explain="""
            It has a node, so the scheduler did its part, but the kubelet cannot pull the
            image. The old Pods still run, because your manifest does not let the update
            remove any before a new one is Ready.
            """,
        ),
        Task(
            title="Repair it",
            text="""
            Your file still says what the shop should look like. Ask how the cluster
            differs from it:

            ```
            kubectl diff -f web.yaml
            ```

            Lines with `-` are what the cluster has now, and lines with `+` are what your
            file would make it. Your colleague changed more than one thing.

            Bring the cluster back to what your file says.
            """,
            check=check_repaired,
            solution="kubectl apply -f web.yaml\nkubectl rollout status deployment/web --timeout=120s",
            hints=[
                "You don't need to edit anything: the file is right, and the cluster is wrong.",
                "`kubectl apply -f web.yaml`",
            ],
        ),
        Page(
            title="How this connects",
            text="""
            You did by hand what a GitOps tool does all day: compare the files with the
            cluster, and apply the difference.

            ```diagram
             web.yaml ──kubectl diff──▶ what differs?
                 │
                 └────kubectl apply──▶ API server ──▶ Deployment web ━━owns━━▶ ReplicaSet ━━▶ Pods
            ```

            `kubectl rollout undo` would have brought the image back, but not the number of
            copies, because scaling is not part of a revision. The file covers both.

            Nothing can reach the shop yet: its Pods have IP addresses, but those change.
            That is the subject of lesson @n:services@.
            """,
        ),
        Quiz(
            title="Recall: what undo forgets",
            text="""
            Someone scales a Deployment from 4 to 3 and nothing else. Does that create a
            new revision that `kubectl rollout undo` can go back from? (yes or no)
            """,
            answers=["no", "n"],
            explain="""
            No. Only a change to the Pod template creates a new ReplicaSet, and with it a
            revision.
            """,
        ),
    ],
)
