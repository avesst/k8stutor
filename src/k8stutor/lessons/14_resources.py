import re

from k8stutor.kube import dig
from k8stutor.lesson import (
    Lesson, Page, Quiz, Task, container, fail, pod_state, pods_for, require,
    require_deployment_ready, require_pod_ready,
)
from k8stutor.shop import write_file

_SUFFIX = {
    "": 1, "m": 1e-3, "k": 1e3, "M": 1e6, "G": 1e9, "T": 1e12,
    "Ki": 2**10, "Mi": 2**20, "Gi": 2**30, "Ti": 2**40,
}


def qty(s) -> float | None:
    """Parse a Kubernetes quantity ("100m", "64Mi", "0.5") into a plain number."""
    if s is None:
        return None
    m = re.fullmatch(r"([0-9.]+)([a-zA-Z]*)", str(s))
    if not m or m.group(2) not in _SUFFIX:
        return None
    return float(m.group(1)) * _SUFFIX[m.group(2)]


def expect_qty(res: dict, section: str, key: str, want: str):
    got = dig(res, f"{section}.{key}")
    if got is None:
        fail(f"`resources.{section}.{key}` is not set; want `{want}`.")
    if abs(qty(got) - qty(want)) > 1e-9:
        fail(f"`resources.{section}.{key}` is `{got}`; want `{want}`.")


def check_limited(k):
    pod = require(k, "pod", "limited")
    res = container(pod).get("resources", {})
    expect_qty(res, "requests", "cpu", "100m")
    expect_qty(res, "requests", "memory", "64Mi")
    expect_qty(res, "limits", "cpu", "200m")
    expect_qty(res, "limits", "memory", "128Mi")
    require_pod_ready(k, "limited")
    return "Pod `limited` runs with requests and limits."


def qos(k):
    pod = k.get("pod", "limited")
    return [dig(pod, "status.qosClass")] if pod else []


def memory_max(k):
    rc, out = k.exec("limited", "cat", "/sys/fs/cgroup/memory.max")
    return [out.strip()] if rc == 0 else []


def oom_reason(k):
    for p in pods_for(k, "app=hungry"):
        r = dig(p, "status.containerStatuses.0.lastState.terminated.reason")
        if r:
            return [r]
    return ["OOMKilled"]


def check_hungry(k):
    d = require(k, "deployment", "hungry")
    limit = qty(dig(container(d), "resources.limits.memory"))
    if limit is None:
        fail("Keep a memory limit on `hungry`; raise it rather than remove it.")
    if limit < 128 * 2**20:
        fail(f"The memory limit is {dig(container(d), 'resources.limits.memory')}; the program needs more than 40Mi plus overhead. Try `256Mi`.")
    require_deployment_ready(k, "hungry")
    for p in pods_for(k, "app=hungry"):
        if dig(p, "status.containerStatuses.0.restartCount", 0):
            fail(f"Pod `{p['metadata']['name']}` restarted. Wait for the new Pod from the rollout. {pod_state(p)}")
    return "`hungry` now fits inside its memory limit."


def check_greedy(k):
    pod = require(k, "pod", "greedy")
    cpu = qty(dig(container(pod), "resources.requests.cpu"))
    if cpu is not None and cpu > 2:
        fail(f"Pod `greedy` still requests {dig(container(pod), 'resources.requests.cpu')} CPUs. No node has that much. Edit `greedy.yaml`, delete the Pod, and apply again.")
    require_pod_ready(k, "greedy")
    return "`greedy` was scheduled after you lowered its request."


def check_quota(k):
    q = require(k, "resourcequota", "compute")
    hard = dig(q, "spec.hard", {})
    if hard.get("pods") != "10":
        fail(f"ResourceQuota `compute` should set `pods=10` (got `{hard.get('pods')}`).")
    if qty(hard.get("requests.cpu")) != 2:
        fail(f"ResourceQuota `compute` should set `requests.cpu=2` (got `{hard.get('requests.cpu')}`).")
    if qty(hard.get("limits.memory")) != 2**30:
        fail(f"ResourceQuota `compute` should set `limits.memory=1Gi` (got `{hard.get('limits.memory')}`).")
    return "The namespace now has a budget. See it with `kubectl describe quota compute`."


DEMO = """
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: Pod
metadata:
  name: demo
spec:
  containers:
    - name: app
      image: busybox:1.37
      # Burns as much CPU as it is allowed to.
      command: ["sh", "-c", "while :; do :; done"]
      resources:
        requests: {cpu: 50m, memory: 32Mi}
        limits: {cpu: 100m, memory: 64Mi}
EOF
kubectl wait --for=condition=Ready pod/demo --timeout=120s >/dev/null
"""

LIMITED_YAML = """
apiVersion: v1
kind: Pod
metadata:
  name: limited
spec:
  containers:
    - name: app
      image: busybox:1.37
      command: ["sleep", "infinity"]
      resources:
        requests:
          cpu: 100m
          memory: 64Mi
        limits:
          cpu: 200m
          memory: 128Mi
"""

GREEDY_YAML = """
apiVersion: v1
kind: Pod
metadata:
  name: greedy
spec:
  containers:
    - name: app
      image: busybox:1.37
      command: ["sleep", "3600"]
      resources:
        requests:
          cpu: "64"
"""

HUNGRY_SETUP = """
kubectl apply -f - <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: hungry
spec:
  replicas: 1
  selector:
    matchLabels:
      app: hungry
  template:
    metadata:
      labels:
        app: hungry
    spec:
      containers:
        - name: app
          image: busybox:1.37
          # Buffers 40 MiB in memory, then idles.
          command: ["sh", "-c", "head -c 40m /dev/zero | tail > /dev/null && echo loaded && sleep 3600"]
          resources:
            limits:
              memory: 32Mi
EOF
"""

LESSON = Lesson(
    title="Requests, limits and QoS",
    summary="how CPU and memory are reserved and capped",
    namespace="resources",
    files={"greedy.yaml": GREEDY_YAML},
    revision=2,
    steps=[
        Page(
            title="Requests and limits",
            text="""
            Every container can declare two numbers per resource:

            - **requests**: what the container is guaranteed. The **scheduler** only
              places a Pod on a node whose unreserved capacity covers the sum of its
              requests. Requests are a booking, not a measurement: an idle Pod still
              "uses" its requested amount for scheduling.
            - **limits**: the ceiling, enforced by the kubelet through **cgroups**, the
              same mechanism as systemd's `CPUQuota=` and `MemoryMax=`.

            ```diagram
            Node with 2 CPU (2000m) allocatable:
            ┌────────────────────────────────────────────┐
            │███████████████▓▓▓▓▓▓▓▓▓░░░░░░░░░░░░░░░░░░░░│
            └────────────────────────────────────────────┘
             █ Pod A requests 700m    ▓ Pod B requests 400m
             ░ 900m unreserved: a new Pod fits only if its
               CPU requests add up to 900m or less

            usage:  below request   request..limit   above limit
                    guaranteed,     allowed if the   CPU: throttled
                    booked by the   node has spare   memory: the
                    scheduler       capacity         kernel OOM-kills
            ```

            The two resources behave very differently at the limit:

            - **CPU** is compressible. A container that hits its CPU limit is
              **throttled** (it gets less CPU time per period), and it keeps running.
            - **Memory** is not compressible. A container that exceeds its memory limit
              is **OOM-killed** by the kernel, and the kubelet restarts it.

            Units: CPU in cores, so `500m` is half a core ("milli"). Memory in bytes with
            suffixes: `Mi`/`Gi` are powers of two, `M`/`G` are powers of ten.
            """,
        ),
        Quiz(
            title="See one work",
            setup=DEMO,
            text="""
            Pod `demo` runs an endless loop that would use a whole CPU if it could. Look at
            what it asks for and what it may use:

            ```
            kubectl get pod demo -o jsonpath='{.spec.containers[0].resources}{"\\n"}'
            ```

            The kernel counts every time it had to stop the process because its share for
            this period was used up. Run this twice, a few seconds apart:

            ```
            kubectl exec demo -- grep -E 'nr_periods|nr_throttled' /sys/fs/cgroup/cpu.stat
            ```

            Does the kernel hold this Pod to its `request` or to its `limit`?
            """,
            answers=["limit", "the limit", "limits", "its limit"],
            hints=["The request is a minimum: what the Pod is sure to get. The other one is a maximum."],
            explain="""
            The limit. `nr_throttled` keeps growing: the process is paused in nearly every
            period, but it is never killed. The request plays no part here, because the
            scheduler has already used it to pick a node.
            """,
        ),
        Task(
            title="Write a Pod with limits",
            text="""
            This is the container of `demo`. `resources` sits next to `image`:

            ```
            containers:
              - name: app
                image: busybox:1.37
                command: ["sh", "-c", "while :; do :; done"]
                resources:
                  requests:            # what the scheduler reserves on a node
                    cpu: 50m           # 0.05 CPU
                    memory: 32Mi
                  limits:              # the ceiling, enforced by the kernel
                    cpu: 100m
                    memory: 64Mi
            ```

            Write `limited.yaml`: a Pod `limited` with one `busybox:1.37` container that runs
            `sleep infinity`.

            - It is sure to get a tenth of a CPU and 64Mi of memory.
            - It can never use more than a fifth of a CPU, or more than 128Mi.
            """,
            check=check_limited,
            solution=write_file("limited.yaml", LIMITED_YAML) + "kubectl apply -f limited.yaml\nkubectl wait --for=condition=Ready pod/limited --timeout=90s",
            hints=[
                "\"Sure to get\" is a request, \"never more than\" is a limit.",
                "1 CPU is `1000m`, so a tenth is `100m`.",
                "If `apply` complains about a Pod that already exists, `kubectl delete pod limited` first.",
            ],
        ),
        Quiz(
            title="Quality of Service",
            text="""
            From requests and limits, Kubernetes derives a **QoS class** for each Pod.
            When a node runs low on memory, the class decides which Pods are evicted
            first:

            - **Guaranteed**: every container has requests equal to limits for both CPU
              and memory. Evicted last.
            - **Burstable**: at least one request or limit is set, but the Pod is not
              Guaranteed.
            - **BestEffort**: nothing is set. Evicted first.

            ```diagram
            Node runs short of memory: who is evicted first?

             first ▶ BestEffort   no requests or limits at all
                     Burstable    some requests or limits set
             last  ▶ Guaranteed   requests == limits for CPU
                                  and memory, in every container
            ```

            Which QoS class did `limited` get?

            ```
            kubectl get pod limited -o jsonpath='{.status.qosClass}{"\\n"}'
            ```
            """,
            answers=qos,
            hints=["Requests (100m/64Mi) differ from limits (200m/128Mi)."],
            explain="""
            Burstable, because requests and limits differ. Production databases are often
            made Guaranteed on purpose, so that they are the last thing evicted.
            """,
        ),
        Quiz(
            title="It's just a cgroup",
            text="""
            The memory limit ends up as a plain cgroup v2 setting. Read it from inside
            the container:

            ```
            kubectl exec limited -- cat /sys/fs/cgroup/memory.max
            kubectl exec limited -- cat /sys/fs/cgroup/cpu.max
            ```

            What does `memory.max` contain?
            """,
            answers=memory_max,
            hints=["128Mi in bytes is 128 × 1024 × 1024."],
            explain="""
            134217728 bytes is 128Mi. `cpu.max` reads `20000 100000`: 20 ms of CPU time
            per 100 ms period, which is 200m. Exactly what systemd would write for
            `CPUQuota=20%`.
            """,
        ),
        Quiz(
            title="Out of memory",
            text="""
            A Deployment `hungry` just appeared. Its program loads 40 MiB into memory,
            but its limit is only `32Mi`. Watch it:

            ```
            kubectl get pods -l app=hungry -w
            kubectl describe pod -l app=hungry
            ```

            In `describe`, look at the container's **Last State**. What is the `Reason`
            the container was terminated with?
            """,
            setup=HUNGRY_SETUP,
            answers=oom_reason,
            hints=["Under `Last State: Terminated` there is a `Reason:` line. Exit code 137 means killed by signal 9."],
            explain="""
            `OOMKilled`, exit code 137 (128 + SIGKILL). The kernel's OOM killer did it
            inside the container's cgroup. You would see the same thing in `dmesg` on
            the node. The kubelet keeps restarting the container, and the Pod ends up
            in `CrashLoopBackOff`.
            """,
        ),
        Task(
            title="Give it enough memory",
            text="""
            Raise the memory limit of `hungry` to `256Mi`. `kubectl set resources` edits
            the Pod template, and the Deployment rolls out a new Pod:

            ```
            kubectl set resources deployment hungry --limits=memory=256Mi
            kubectl get pods -l app=hungry -w
            ```
            """,
            check=check_hungry,
            solution="""
kubectl set resources deployment hungry --limits=memory=256Mi
kubectl rollout status deployment/hungry --timeout=90s
""",
            hints=["`kubectl set resources deployment hungry --limits=memory=256Mi`"],
        ),
        Quiz(
            title="Predict: an impossible request",
            text="""
            Before the next step: `greedy.yaml` asks for 64 CPUs, more than any node
            has. What STATUS will `kubectl get pod greedy` show?
            """,
            answers=["pending", "Pending"],
            explain="""
            Pending. The scheduler finds no node with room for the request, so the Pod
            never gets a node and nothing starts. It does not crash; it waits.
            """,
        ),
        Task(
            title="A request no node can satisfy",
            text="""
            `greedy.yaml` requests 64 CPUs. Apply it, then find out why it never starts:

            ```
            kubectl apply -f greedy.yaml
            kubectl get pod greedy
            kubectl describe pod greedy        # read the Events
            ```

            The scheduler reports something like `0/3 nodes are available: ...
            Insufficient cpu`. Requests are checked against node **allocatable**
            capacity (`kubectl describe node` shows it), not against actual usage.

            Fix it: change the request to `100m` in `greedy.yaml`, delete the Pod (most
            resource fields of a Pod cannot be changed in place), and apply again.
            """,
            check=check_greedy,
            solution="""
kubectl apply -f greedy.yaml
sed -i 's/cpu: "64"/cpu: 100m/' greedy.yaml
kubectl delete pod greedy --wait=true
kubectl apply -f greedy.yaml
kubectl wait --for=condition=Ready pod/greedy --timeout=90s
""",
            hints=[
                "`kubectl describe pod greedy` shows a `FailedScheduling` event.",
                "Edit `greedy.yaml` (`cpu: 100m`), then `kubectl delete pod greedy` and `kubectl apply -f greedy.yaml`.",
            ],
        ),
        Task(
            title="Budgets per namespace",
            text="""
            Admins rarely trust every team to set sensible numbers. Two namespaced
            objects help:

            - **LimitRange**: defaults and min/max per container (for example "every
              container without limits gets 256Mi").
            - **ResourceQuota**: a total budget for the namespace, like filesystem
              quotas per user.

            Create a quota named `compute` that allows at most 10 Pods, 2 CPUs of
            requests and 1Gi of memory limits:

            ```
            kubectl create quota compute --hard=pods=10,requests.cpu=2,limits.memory=1Gi
            kubectl describe quota compute
            ```

            Note: once a quota covers `requests.cpu`, every new Pod in the namespace
            **must** declare a CPU request, or the API server rejects it. That is why
            quotas usually come together with a LimitRange that supplies defaults.
            """,
            check=check_quota,
            solution="kubectl create quota compute --hard=pods=10,requests.cpu=2,limits.memory=1Gi",
            hints=["`kubectl create quota compute --hard=pods=10,requests.cpu=2,limits.memory=1Gi`"],
        ),
        Page(
            title="How this connects",
            text="""
            Requests and limits are read by two different programs at two different
            times:

            ```diagram
             Pod requests ──read by──▶ scheduler: does it fit on the Node?  (at placement)
             Pod limits   ──read by──▶ kubelet + containerd ──▶ cgroup on the node
                                                              ──▶ kernel OOM-kills on overrun
             ResourceQuota ──checked by──▶ API server when a Pod is created in the namespace
            ```

            So a Pod can be `Pending` because of its **requests** (the scheduler finds
            no room), and `OOMKilled` because of its **limits** (the kernel enforces
            the cgroup). Different symptoms, different fixes.
            """,
        ),
        Quiz(
            title="Recall: placement",
            text="""
            Which value does the scheduler use to decide whether a Pod fits on a node:
            the request or the limit?
            """,
            answers=["request", "requests", "the request", "the requests"],
            explain="""
            Requests. Limits are never used for placement, which is why a node can be
            overcommitted on limits.
            """,
        ),
        Quiz(
            title="Recall: OOMKilled",
            text="""
            Who actually kills a container that goes over its memory limit?
            """,
            answers=["kernel", "the kernel", "linux", "the linux kernel", "oom killer", "the oom killer", "oom-killer"],
            explain="""
            The Linux kernel's OOM killer, enforcing the cgroup's memory limit. The
            kubelet only reports it.
            """,
        ),
    ],
)
