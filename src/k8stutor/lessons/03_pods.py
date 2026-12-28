from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, container, expect_label, fail, require, require_pod_ready


def check_web(k):
    pod = require(k, "pod", "web")
    image = container(pod)["image"]
    if not image.startswith("nginx"):
        fail(f"Pod `web` runs image `{image}`; it should run `nginx:1.27-alpine`.")
    require_pod_ready(k, "web")
    return f"Pod `web` is running on node `{pod['spec']['nodeName']}` with IP {dig(pod, 'status.podIP')}."


def web_node(k):
    pod = k.get("pod", "web")
    return [dig(pod, "spec.nodeName")] if pod else []


def alpine_version(k):
    rc, out = k.exec("web", "cat", "/etc/os-release")
    for line in out.splitlines():
        if line.startswith("VERSION_ID="):
            v = line.split("=", 1)[1].strip('"')
            return [v, ".".join(v.split(".")[:2])]
    return []


def check_hello(k):
    pod = require(k, "pod", "hello")
    expect_label(pod, "app", "hello")
    c = container(pod)
    if not c["image"].startswith("busybox"):
        fail(f"Pod `hello` runs image `{c['image']}`; use `busybox:1.37`.")
    if not (c.get("command") or c.get("args")):
        fail("The container has no `command`, so busybox just runs `sh` and exits. Did you keep the command from the starter file?")
    require_pod_ready(k, "hello")
    if not dig(pod, "metadata.annotations", {}).get("kubectl.kubernetes.io/last-applied-configuration"):
        return "Pod `hello` is running. (Next time, try creating it with `kubectl apply -f hello.yaml`.)"
    return "Pod `hello` is running, created declaratively with `kubectl apply`."


def check_web_gone(k):
    pod = k.get("pod", "web")
    if pod is not None:
        if pod["metadata"].get("deletionTimestamp"):
            fail("Pod `web` is still terminating. Check again in a few seconds.")
        fail("Pod `web` still exists.")
    return "Pod `web` is gone, and nothing brought it back."


HELLO_YAML = """
# A Pod manifest. Fill in the two TODOs, then: kubectl apply -f hello.yaml
apiVersion: v1
kind: Pod
metadata:
  name: hello
  labels:
    app: TODO            # set the label app=hello
spec:
  containers:
    - name: hello
      image: TODO        # use busybox:1.37
      command: ["sh", "-c", "while true; do echo hello from $(hostname); sleep 5; done"]
"""

LESSON = Lesson(
    title="Pods",
    summary="the smallest thing Kubernetes runs",
    namespace="pods",
    files={"hello.yaml": HELLO_YAML},
    steps=[
        Page(
            title="What a Pod is",
            text="""
            A **Pod** is one or more containers that share a network namespace (one IP
            address, one `localhost`, one set of ports) and can share volumes. In Linux
            terms: a group of processes put into the same network and IPC namespaces with
            `unshare`, each with its own mount namespace and cgroup.

            ```diagram
             ┌────────────── Pod web  (IP 10.244.1.5) ─────────────┐
             │ shared: one network namespace (IP, localhost,       │
             │         ports) and the Pod's volumes                │
             │ ┌──────────────────┐ localhost ┌──────────────────┐ │
             │ │ container: nginx │◀─────────▶│ container:       │ │
             │ │ listens on :80   │           │ log shipper      │ │
             │ └──────────────────┘           │ (optional)       │ │
             │                                └──────────────────┘ │
             └─────────────────────────────────────────────────────┘
            ```

            Most Pods hold a single container. Extra containers are for tightly coupled
            helpers, such as a log shipper or a proxy ("sidecars").

            Pods are **cattle, not pets**. A Pod is placed on one node once, and it never
            moves. If the node dies, the Pod dies with it. Nothing recreates a bare Pod.
            That is the job of higher-level objects such as Deployments, which you will
            meet in lesson @n:deployments@.

            You are now in the namespace `pods`, which the tutor created for this lesson.
            """,
        ),
        Task(
            title="Run your first Pod",
            text="""
            The quickest way to create a Pod is imperatively, with `kubectl run`:

            ```
            kubectl run web --image=nginx:1.27-alpine
            ```

            ```diagram
             kubectl run web
                    │
                    ▼
             API server stores the Pod (no node assigned yet)
                    │
                    ▼
             kube-scheduler picks a node, sets spec.nodeName
                    │
                    ▼
             kubelet on that node: pull image, start container
            
             STATUS:  Pending ──▶ ContainerCreating ──▶ Running
            ```

            Then watch it start (Ctrl-C stops watching):

            ```
            kubectl get pods -w
            ```

            The status goes from `ContainerCreating` (pulling the image) to `Running`.
            If it gets stuck, `kubectl describe pod web` shows the **Events** at the
            bottom. That is the first place to look whenever something does not start.
            """,
            check=check_web,
            solution="kubectl run web --image=nginx:1.27-alpine\nkubectl wait --for=condition=Ready pod/web --timeout=90s",
            hints=[
                "`kubectl run web --image=nginx:1.27-alpine`",
                "If it is stuck, run `kubectl describe pod web` and read the Events section.",
            ],
        ),
        Quiz(
            title="Where did it land?",
            text="""
            The scheduler picked a node for `web`. Find out which one:

            ```
            kubectl get pod web -o wide
            ```

            Which node is the Pod running on?
            """,
            answers=web_node,
            hints=["The NODE column."],
            explain="""
            You can also pull a single field out with JSONPath, which is handy in scripts:

            ```
            kubectl get pod web -o jsonpath='{.spec.nodeName}{"\\n"}'
            ```
            """,
        ),
        Quiz(
            title="Look inside",
            text="""
            `kubectl exec` runs a command inside a running container, like
            `docker exec`. `kubectl logs` shows the container's stdout/stderr.

            ```
            kubectl exec web -- cat /etc/os-release
            kubectl exec -it web -- sh          # interactive shell; exit with Ctrl-D
            kubectl logs web
            ```

            Which Alpine `VERSION_ID` is the nginx image built on?
            """,
            answers=alpine_version,
            hints=["`kubectl exec web -- cat /etc/os-release` and look for VERSION_ID."],
            explain="""
            The `--` separates kubectl's own options from the command to run in the
            container. Without it, kubectl would try to parse the command's flags itself.
            """,
        ),
        Task(
            title="Declarative: write a manifest",
            text="""
            `kubectl run` is fine for experiments, but real work is **declarative**: you
            keep YAML manifests (in git, for GitOps), and `kubectl apply -f` makes the
            cluster match them. Running `apply` again with the same file changes nothing,
            so it is idempotent.

            A starter manifest is waiting in this lesson's workspace. Fill in the two
            TODOs (label `app=hello`, image `busybox:1.37`) and apply it:

            ```
            !cat hello.yaml
            !${EDITOR:-vi} hello.yaml
            kubectl apply -f hello.yaml
            ```

            Tip: `kubectl run web --image=nginx --dry-run=client -o yaml` prints a
            manifest without creating anything. It is a quick way to get a skeleton.
            """,
            check=check_hello,
            solution="""
sed -i 's/app: TODO .*/app: hello/; s/image: TODO .*/image: busybox:1.37/' hello.yaml
kubectl apply -f hello.yaml
kubectl wait --for=condition=Ready pod/hello --timeout=90s
""",
            hints=[
                "Replace `TODO` in the `labels` section with `hello`, and in `image` with `busybox:1.37`. Keep the indentation.",
                "Then: `kubectl apply -f hello.yaml`, and `kubectl get pods --show-labels` to verify.",
            ],
        ),
        Quiz(
            title="Read the logs",
            text="""
            The `hello` container prints a line every 5 seconds. Follow its output:

            ```
            kubectl logs -f hello
            ```

            What exactly does each line say?
            """,
            answers=["hello from hello"],
            hints=["The hostname of a Pod's containers is the Pod name."],
            explain="""
            A container's hostname is its Pod's name. Logs are whatever the process writes
            to stdout and stderr. The kubelet stores them on the node under
            `/var/log/pods`, and `kubectl logs` fetches them from there. So log to stdout,
            not to files.
            """,
        ),
        Quiz(
            title="Predict: delete a bare Pod",
            text="""
            Before the next step: you are about to delete the Pod `web`, which you
            created yourself with `kubectl run`. Will anything recreate it? (yes or no)
            """,
            answers=["no", "n"],
            explain="""
            No. Nothing owns it, so no controller compares it with a record that says it
            should exist. Test it in the next step.
            """,
        ),
        Task(
            title="Pods are mortal",
            text="""
            Delete the `web` Pod and watch what happens:

            ```
            kubectl delete pod web
            kubectl get pods
            ```

            Nothing restarts it, because nothing was told to keep it running. Compare it
            to a process started by hand versus one supervised by systemd. The next
            lessons introduce the "systemd" of Kubernetes: controllers.
            """,
            check=check_web_gone,
            solution="kubectl delete pod web --wait=true",
            hints=["`kubectl delete pod web`"],
        ),
        Page(
            title="How this connects",
            text="""
            A Pod is the unit every other object eventually creates. On the map it is
            where most links end. A bare Pod has only these:

            ```diagram
             (nothing) ━━owns━━▶ Pod web ──refers to──▶ Node @cluster@-worker2
                                 ▲                           ▲ written by the scheduler
                      kubelet on that node starts it via containerd
            ```

            The Pod you created by hand had **no owner**. That is why it stayed dead
            when you deleted it: no controller was comparing a record against reality
            for it. From the next lessons on, you will almost never create Pods
            yourself; you will create objects that own them.
            """,
        ),
        Quiz(
            title="Recall: why it stayed dead",
            text="""
            You deleted the Pod you had created yourself and nothing replaced it. Which
            `metadata` field was empty on it, the one that would have tied it to a
            controller?
            """,
            answers=["ownerReferences", "metadata.ownerReferences", "ownerreference", "owner references", "ownerref"],
            explain="""
            Pods created by a ReplicaSet, Job or DaemonSet carry `ownerReferences`. A
            bare Pod has none, so no controller cares whether it exists.
            """,
            hints=["It starts with `owner`."],
        ),
        Quiz(
            title="Recall: who picked the node",
            text="""
            Which component chose the node your Pod runs on?
            """,
            answers=["scheduler", "kube-scheduler", "the scheduler", "kube scheduler"],
            explain="""
            The scheduler wrote `spec.nodeName`; the kubelet on that node saw it and
            started the containers.
            """,
        ),
    ],
)
