from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, labels, pod_ready, pod_state, require

SETUP = """
kubectl create deployment demo --image=nginx:1.27-alpine --replicas=3 >/dev/null
kubectl expose deployment demo --port=80 >/dev/null
kubectl apply -f needs-config.yaml >/dev/null
kubectl rollout status deployment/demo --timeout=120s >/dev/null
for i in $(seq 60); do
  kubectl get pod needs-config -o jsonpath='{.status.containerStatuses[0].state.waiting.reason}' 2>/dev/null \
    | grep -q ConfigError && break
  sleep 1
done
"""

NEEDS_CONFIG = """
apiVersion: v1
kind: Pod
metadata:
  name: needs-config
spec:
  containers:
    - name: app
      image: busybox:1.37
      command: ["sh", "-c", "echo $GREETING; sleep 3600"]
      env:
        - name: GREETING
          valueFrom:
            configMapKeyRef:
              name: settings
              key: greeting
"""


def check_unlabel(k):
    pods = [p for p in k.list("pods") if p["metadata"]["name"].startswith("demo-")
            and not p["metadata"].get("deletionTimestamp")]
    orphans = [p for p in pods if "app" not in labels(p)]
    if not orphans:
        fail("All demo Pods still carry `app=demo`. Remove it from one: `kubectl label pod <name> app-`.")
    members = [p for p in pods if labels(p).get("app") == "demo"]
    ready = [p for p in members if pod_ready(p)]
    if len(ready) < 3:
        fail(f"{len(ready)} of 3 Pods with `app=demo` are ready so far. Watch `kubectl get pods`.")
    o = orphans[0]["metadata"]["name"]
    return (f"`{o}` lost its label, so the ReplicaSet stopped counting it and made a replacement: "
            f"{len(pods)} demo Pods now. `{o}` keeps running with no owner and no Service traffic.")


def config_status(k):
    p = k.get("pod", "needs-config")
    reasons = [dig(cs, "state.waiting.reason") for cs in dig(p, "status.containerStatuses", [])] if p else []
    return [r for r in reasons if r] + ["CreateContainerConfigError"]


def check_config(k):
    require(k, "configmap", "settings", what="ConfigMap")
    p = require(k, "pod", "needs-config")
    if not pod_ready(p):
        fail(f"The ConfigMap exists; the Pod is `{pod_state(p)}`. The kubelet retries on its own "
             "within a few seconds, so give it a moment.")
    return "The kubelet found the ConfigMap on its next try and started the container."


LESSON = Lesson(
    title="The big picture",
    summary="records, controllers, and three kinds of link",
    namespace="bigpicture",
    files={"needs-config.yaml": NEEDS_CONFIG},
    setup=SETUP,
    steps=[
        Page(
            title="One idea behind everything",
            text="""
            Kubernetes has many object types, but one idea underneath all of them:

            1. **Everything is a record in a database.** A Pod, a Deployment, a
               Service: each is a YAML document stored by the API server in `etcd`.
               A record does not run anything by itself.
            2. **Controllers make reality match the records.** A controller is a
               program in a loop: watch the records of one kind, compare them with
               what exists, act on the difference. Then repeat, forever.

            ```diagram
              you ── kubectl apply ──▶ API server ──▶ etcd
                                           ▲          (the records)
                                           │ watch, compare, act
              ┌───────────────┬────────────┴──┬───────────────┐
              controllers     scheduler       kubelet         kube-proxy
              create Pods     pick a node     start the       route Service
              for the         for each Pod    containers      traffic
              Deployment                      on its node
            ```

            None of these programs call each other. Each one only watches the API for
            the records it cares about and writes its results back as records. That is
            also how you debug: find the step where the record says one thing and
            reality says another.

            In Linux terms: imagine `/etc` behind a single daemon that every service
            subscribes to, and each service is systemd with `Restart=always`, but for
            "three copies of version 1.27" rather than one process.

            The tutor has already created a few objects for this lesson. Look at
            them, and keep the live view (`v`) visible on the right:

            ```
            kubectl get all
            ```
            """,
        ),
        Quiz(
            title="Spec and status",
            text="""
            Every record has two halves: `spec` is what you want, written by you;
            `status` is what is there, written by a controller.

            ```
            kubectl get deployment demo -o yaml
            ```

            Find `spec.replicas` and `status.readyReplicas`. How many replicas does
            the Deployment want?
            """,
            answers=["3", "three"],
            hints=["Look for `replicas:` under `spec:` near the middle of the output."],
            explain="""
            When `status` matches `spec`, the controllers have nothing to do. Every
            change you make in this course edits a `spec`, and you then watch the
            controllers catch up.
            """,
        ),
        Quiz(
            title="Predict: delete a Pod",
            text="""
            First predict, then test. Making a prediction before you look is what
            turns a command into understanding: if you were wrong, you know exactly
            which part of your model to fix.

            The Deployment's record says 3 replicas. Suppose you delete one of its
            Pods. **How many `demo` Pods will exist ten seconds later?**

            Answer first. Then try it and watch the live view:

            ```
            kubectl delete pod <one of the demo Pods>
            ```
            """,
            answers=["3", "three"],
            hints=["Think about what the controller compares: the record says 3, reality now says 2."],
            explain="""
            Three. The controller saw 2 where the record says 3 and created a Pod with
            a new name. You did not ask for that; it is the loop doing its job.
            Deleting a Pod is not how you stop an application: you change the record.
            """,
        ),
        Page(
            title="Three kinds of link",
            text="""
            Objects connect to each other in only three ways. Most confusion goes away
            once you know which one you are looking at:

            | Link | How it works | Example |
            |---|---|---|
            | **owns** | the parent creates the child and is written into the child's `ownerReferences`; delete the parent and the children go | Deployment → ReplicaSet → Pod |
            | **selects** | a saved label search (`app=demo`), evaluated continuously; nothing is stored in the targets | Service → Pods, ReplicaSet → Pods |
            | **refers to** | one object names another, like a path in a config file | Pod → ConfigMap, Pod → node |

            ```diagram
             Deployment demo ━━owns━━▶ ReplicaSet demo-5f… ━━owns━━▶ Pod × 3
                                              ┊ selects app=demo        ▲
                                              └┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┤
             Service demo ┄┄┄┄┄┄┄┄┄┄┄┄┄ selects app=demo ┄┄┄┄┄┄┄┄┄┄┄┄┄┄┄┘
             Pod needs-config ──refers to──▶ ConfigMap settings  (missing!)
            ```

            **Selection** has no direct Linux equivalent. It is not a group
            membership list; it is a query that runs all the time. A Pod belongs to a
            Service or ReplicaSet only while its labels match.
            """,
        ),
        Quiz(
            title="Predict: remove a label",
            text="""
            The ReplicaSet counts its Pods with the selector `app=demo`. Suppose you
            remove the `app` label from one of the three Pods:

            ```
            kubectl label pod <one of the demo Pods> app-
            ```

            Don't run it yet. **How many Pods will exist in the namespace afterwards,
            counting every Pod named `demo-…`?**
            """,
            answers=["4", "four"],
            hints=[
                "After the change, how many Pods match `app=demo`? What does the ReplicaSet do about that?",
                "Does the Pod without the label stop?",
            ],
            explain="""
            Four. The ReplicaSet's search now finds only 2 Pods, so it creates a third.
            The unlabelled Pod is not deleted: nothing selects it any more, so it just
            keeps running on its own. The Service stops sending it traffic for the same
            reason. Test it in the next step.
            """,
        ),
        Task(
            title="Test your prediction",
            text="""
            Now run it, and watch the live view:

            ```
            kubectl get pods --show-labels
            kubectl label pod <one of the demo Pods> app-
            kubectl get pods --show-labels
            kubectl get endpointslices
            ```

            Press `c` to check. One Pod lost its label, and three Pods still carry
            `app=demo`.
            """,
            check=check_unlabel,
            solution="""
kubectl label "$(kubectl get pods -l app=demo -o name | head -1)" app-
kubectl rollout status deployment/demo --timeout=120s
""",
            hints=["Copy a name from `kubectl get pods` and run `kubectl label pod <name> app-`."],
        ),
        Quiz(
            title="A reference to nothing",
            text="""
            The Pod `needs-config` refers to a ConfigMap named `settings` for an
            environment variable (see `needs-config.yaml`). That ConfigMap does not
            exist.

            ```
            kubectl get pod needs-config
            kubectl describe pod needs-config
            ```

            What does the STATUS column show?
            """,
            answers=config_status,
            hints=["Run `kubectl get pod needs-config` and copy the STATUS value."],
            explain="""
            A reference is only a name. The API server accepted the Pod even though
            the ConfigMap is missing; the kubelet found out when it tried to start the
            container, and it keeps retrying. The `Events` at the bottom of
            `describe` say so.
            """,
        ),
        Task(
            title="Create what the reference points to",
            text="""
            Create the missing ConfigMap and watch the Pod start, without touching the
            Pod itself:

            ```
            kubectl create configmap settings --from-literal=greeting=hello
            kubectl get pod needs-config -w
            kubectl logs needs-config
            ```
            """,
            check=check_config,
            solution="""
kubectl create configmap settings --from-literal=greeting=hello
kubectl wait --for=condition=Ready pod/needs-config --timeout=120s
""",
            hints=["`kubectl create configmap settings --from-literal=greeting=hello`"],
            timeout=180,
        ),
        Page(
            title="How this connects",
            text="""
            You have seen the whole model once:

            - records with a `spec` you write and a `status` controllers write;
            - controllers that fix any difference (the deleted Pod came back);
            - **owns**, **selects** and **refers to** (the unlabelled Pod, the
              missing ConfigMap).

            Press `m` for the **concept map**. It shows every concept in the course
            and how they link. Concepts you have learned are green, those in your
            current lesson are highlighted, and the rest are waiting.

            Each following lesson puts a few more objects on that map, and ends with a
            page like this one that ties them to what you already know. When something
            confuses you later, ask: which record is this, which controller acts on
            it, and which kind of link connects it to the others?
            """,
        ),
    ],
)
