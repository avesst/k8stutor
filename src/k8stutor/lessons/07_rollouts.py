from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, container, fail, pod_ready, pods_for, require, require_deployment_ready

WEB_YAML = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 4
  selector:
    matchLabels:
      app: web
  strategy:
    type: RollingUpdate
    rollingUpdate:
      maxSurge: 25%        # how many extra Pods may exist during an update
      maxUnavailable: 25%  # how many Pods may be missing during an update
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
"""

BAD_IMAGE = "nginx:1.99-doesnotexist"


def require_image_everywhere(k, want_prefix):
    d = require_deployment_ready(k, "web")
    image = container(d, "nginx")["image"]
    if not image.startswith(want_prefix):
        fail(f"Deployment `web` uses image `{image}`; it should use `{want_prefix}-alpine`.")
    stale = [
        p["metadata"]["name"] for p in pods_for(k, "app=web")
        if not container(p, "nginx")["image"].startswith(want_prefix)
    ]
    if stale:
        fail(f"Some Pods still run another image: {', '.join(stale)}. Wait for the rollout to finish.")
    return d


def check_update(k):
    require_image_everywhere(k, "nginx:1.28")
    return "All 4 Pods run nginx 1.28, and there was no moment with zero Pods serving."


def rs_count(k):
    return [str(len([
        rs for rs in k.list("replicasets")
        if any(o.get("name") == "web" for o in dig(rs, "metadata.ownerReferences", []))
    ]))]


def ready_count(k):
    return [str(len([p for p in pods_for(k, "app=web") if pod_ready(p)]))]


def check_rollback(k):
    d = require(k, "deployment", "web")
    image = container(d, "nginx")["image"]
    if image == BAD_IMAGE:
        fail(f"The Deployment still points at `{BAD_IMAGE}`. Roll back with `kubectl rollout undo deployment/web`.")
    broken = [p["metadata"]["name"] for p in pods_for(k, "app=web") if container(p, "nginx")["image"] == BAD_IMAGE]
    if broken:
        fail(f"Pods with the broken image are still around: {', '.join(broken)}. Wait a few seconds.")
    require_image_everywhere(k, "nginx:1.28")
    return "Rolled back: all Pods run nginx 1.28 again."


def current_revision(k):
    d = k.get("deployment", "web")
    return [dig(d, "metadata.annotations", {}).get("deployment.kubernetes.io/revision", "")] if d else []


LESSON = Lesson(
    title="Rolling updates and rollbacks",
    summary="changing a running application without downtime",
    namespace="rollouts",
    files={"web.yaml": WEB_YAML},
    setup="kubectl apply -f web.yaml >/dev/null\nkubectl rollout status deployment/web --timeout=120s >/dev/null",
    steps=[
        Page(
            title="How a rolling update works",
            text="""
            The tutor created a Deployment `web` with 4 replicas of `nginx:1.27-alpine`
            from `web.yaml` in your workspace (`!cat web.yaml`).

            When you change anything in a Deployment's Pod **template** (image, env,
            resources), the Deployment creates a **new ReplicaSet** for the new template
            and then shifts Pods over step by step: scale the new one up a bit, wait
            until those Pods are Ready, scale the old one down a bit, and repeat. Two
            settings bound the process:

            - `maxSurge`: how many Pods above `replicas` may exist at once.
            - `maxUnavailable`: how many below `replicas` may be missing.

            The old ReplicaSet is kept, scaled to 0. That is your rollback.

            ```diagram
             kubectl set image deployment/web ...
                      │
                      ▼  new Pod template  =  new ReplicaSet
             ┌ ReplicaSet web-old ┐        ┌ ReplicaSet web-new ┐
             │ nginx:1.27  ●●●●   │        │ nginx:1.28         │
             └────────────────────┘        └────────────────────┘
               then, in small steps:  new +1 ─▶ wait until Ready
                                      old -1 ─▶ repeat
             ┌ ReplicaSet web-old ┐        ┌ ReplicaSet web-new ┐
             │ nginx:1.27  (0)    │        │ nginx:1.28  ●●●●   │
             └────────────────────┘        └────────────────────┘
               kept at 0 replicas: that is your rollback
            ```

            Changes outside the template, such as `replicas`, do not trigger a rollout.
            The alternative strategy, `Recreate`, kills all old Pods first. Use it only
            when two versions must never run at the same time.
            """,
        ),
        Quiz(
            title="Doing the maths",
            text="""
            `web` has `replicas: 4`, `maxSurge: 25%` and `maxUnavailable: 25%`. (Percentages
            are rounded: surge up, unavailable down.)

            During a rollout, what is the **maximum** total number of `web` Pods that
            can exist at the same time?
            """,
            answers=["5", "five"],
            hints=["25% of 4 is 1. Surge adds to `replicas`."],
            explain="""
            4 + 1 surge = 5 at most, and 4 - 1 unavailable = 3 Ready at least. For
            capacity-critical services, `maxUnavailable: 0` with `maxSurge: 1` is common:
            never drop below full capacity, at the cost of one extra Pod's resources.
            """,
        ),
        Quiz(
            title="Predict: a new image",
            text="""
            Before the next step: you will change the image of `web`. Right now `kubectl
            get rs` lists one ReplicaSet. How many will it list after the rollout?
            """,
            answers=["2", "two"],
            explain="""
            Two. A new image is a new Pod template, so a new ReplicaSet. The old one
            stays, scaled to 0, so you can roll back. Compare with scaling in lesson @n:deployments@,
            which kept one.
            """,
        ),
        Task(
            title="Roll out a new version",
            text="""
            Update the image to `nginx:1.28-alpine` and watch the rollout. The container
            in the template is named `nginx`:

            ```
            kubectl set image deployment/web nginx=nginx:1.28-alpine
            kubectl rollout status deployment/web
            kubectl get rs
            ```

            Watch the live view on the right during the rollout to see Pods come and
            go, or run `kubectl get pods -w` in the shell beside the tutor (press s).

            A note on GitOps: `kubectl set image` changes only the live object. Your
            `web.yaml` still says 1.27, and the next `kubectl apply -f web.yaml` would roll
            back. In real life you edit the file (in git) and apply. Both ways work for
            this task.
            """,
            check=check_update,
            solution="""
kubectl set image deployment/web nginx=nginx:1.28-alpine
kubectl rollout status deployment/web --timeout=120s
""",
            hints=[
                "`kubectl set image deployment/web nginx=nginx:1.28-alpine`",
                "Or edit `web.yaml` (`image: nginx:1.28-alpine`) and `kubectl apply -f web.yaml`.",
            ],
        ),
        Quiz(
            title="Revisions",
            text="""
            Each ReplicaSet of a Deployment is a **revision**:

            ```
            kubectl get rs -o wide
            kubectl rollout history deployment/web
            kubectl rollout history deployment/web --revision=1
            ```

            How many ReplicaSets belong to `web` now?
            """,
            answers=rs_count,
            hints=["Count the lines of `kubectl get rs`, including the one scaled to 0."],
            explain="""
            The old ReplicaSet stays, scaled to 0. `spec.revisionHistoryLimit` (default
            10) controls how many old ones are kept.

            The CHANGE-CAUSE column is empty unless you set the annotation
            `kubernetes.io/change-cause` yourself, for example
            `kubectl annotate deployment/web kubernetes.io/change-cause="nginx 1.28"`.
            """,
        ),
        Quiz(
            title="A bad release",
            text=f"""
            The tutor just pushed a broken release: the image `{BAD_IMAGE}`
            does not exist. Look at what happened:

            ```
            kubectl rollout status deployment/web     # hangs: Ctrl-C to stop
            kubectl get pods
            kubectl describe pod <one-of-the-new-pods>  # read the Events
            ```

            What STATUS do the new Pods show? (Either of the two related values is fine.)
            """,
            setup=f"kubectl set image deployment/web nginx={BAD_IMAGE}",
            answers=["ImagePullBackOff", "ErrImagePull"],
            hints=["Look at the STATUS column of `kubectl get pods` for the youngest Pods."],
            explain="""
            `ErrImagePull` is the failure itself. `ImagePullBackOff` means the kubelet is
            waiting longer and longer between retries, much like systemd's restart
            back-off. After `progressDeadlineSeconds` (default 600) the Deployment reports
            the rollout as failed, but it never rolls back on its own.
            """,
        ),
        Quiz(
            title="The rollout protected you",
            text="""
            Count the `web` Pods that are still **Ready** (READY `1/1`):

            ```
            kubectl get pods -l app=web
            ```

            How many are Ready?
            """,
            answers=ready_count,
            hints=["Count Pods whose READY column is `1/1`."],
            explain="""
            `maxUnavailable` stopped the rollout from removing more old Pods while the new
            ones were not Ready. The service runs at reduced capacity, but it still runs.
            This is why readiness matters so much (lesson @n:probes@).
            """,
        ),
        Task(
            title="Roll back",
            text="""
            Undo the bad release:

            ```
            kubectl rollout undo deployment/web
            kubectl rollout status deployment/web
            ```

            `undo` goes back to the previous revision. `--to-revision=N` picks a specific
            one from `rollout history`.
            """,
            check=check_rollback,
            solution="""
kubectl rollout undo deployment/web
kubectl rollout status deployment/web --timeout=120s
""",
            hints=["`kubectl rollout undo deployment/web`"],
        ),
        Quiz(
            title="Rollback is a roll forward",
            text="""
            Look at the history again:

            ```
            kubectl rollout history deployment/web
            ```

            What is the revision number of the current (newest) revision?
            """,
            answers=current_revision,
            hints=["The last line of `kubectl rollout history`."],
            explain="""
            A rollback does not rewind history. It re-uses the old ReplicaSet and gives
            it a new revision number, so the 1.28 revision moved from 2 to the top. For
            a GitOps setup the honest rollback is `git revert`: otherwise the next sync
            re-applies the broken version.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            A rollout is the Deployment owning **two** ReplicaSets at once and moving
            replicas from one to the other:

            ```diagram
                                ┏━━owns━━▶ ReplicaSet web-old  3 → 2 → 1 → 0  (kept for rollback)
             Deployment web ━━━━┫
                                ┗━━owns━━▶ ReplicaSet web-new  0 → 1 → 2 → 3
            ```

            Each ReplicaSet selects only its own Pods, because the selector includes
            the `pod-template-hash` label. A rollback scales an old ReplicaSet up
            again. The Deployment waits for new Pods to be **Ready** before
            continuing, which is why a bad release stalled instead of taking everything
            down; lesson @n:probes@ shows where "Ready" comes from.
            """,
        ),
        Quiz(
            title="Recall: two at once",
            text="""
            In the middle of a rollout, how many ReplicaSets does the Deployment have
            with Pods running?
            """,
            answers=["2", "two"],
            explain="""
            Two: the old one shrinking, the new one growing.
            """,
        ),
        Quiz(
            title="Recall: rollback",
            text="""
            Which kind of object does Kubernetes keep (scaled to 0) so that `kubectl
            rollout undo` is possible?
            """,
            answers=["replicaset", "replicasets", "rs", "old replicaset", "the old replicaset", "replica set"],
            explain="""
            Old ReplicaSets stay with 0 replicas, up to `revisionHistoryLimit`. Undo
            scales one of them up.
            """,
        ),
    ],
)
