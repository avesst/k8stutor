from k8stutor.kube import dig
from k8stutor.lesson import (
    Lesson, Page, Quiz, Task, fail, labels, pod_spec, pods_for, require,
    require_deployment_ready,
)
from k8stutor.shop import write_file

CP_LABEL = "node-role.kubernetes.io/control-plane"


def nodes(k) -> list[dict]:
    return sorted(k.list("nodes", ns=None), key=lambda n: n["metadata"]["name"])


def workers(k) -> list[dict]:
    return [n for n in nodes(k) if CP_LABEL not in labels(n)]


def nodes_with_label(k, key, value) -> list[dict]:
    return [n for n in nodes(k) if labels(n).get(key) == value]


def has_taint(node, key, value, effect) -> bool:
    return any(
        t.get("key") == key and t.get("value", "") == value and t.get("effect") == effect
        for t in dig(node, "spec.taints", [])
    )


def check_ssd_label(k):
    ssd = nodes_with_label(k, "disk", "ssd")
    if not ssd:
        fail("No node has the label `disk=ssd` yet.")
    if len(ssd) > 1:
        fail(f"{len(ssd)} nodes have `disk=ssd`; label exactly one worker (remove it with `kubectl label node <name> disk-`).")
    if CP_LABEL in labels(ssd[0]):
        fail("You labelled the control-plane node. Use a worker instead (`kubectl label node <name> disk-` removes it).")
    return f"Node `{ssd[0]['metadata']['name']}` is labelled `disk=ssd`."


def check_fast(k):
    d = require(k, "deployment", "fast")
    sel = pod_spec(d).get("nodeSelector") or {}
    if sel.get("disk") != "ssd":
        fail(f"Deployment `fast` has nodeSelector `{sel}`; it should select `disk: ssd`.")
    require_deployment_ready(k, "fast", replicas=2)
    ssd = {n["metadata"]["name"] for n in nodes_with_label(k, "disk", "ssd")}
    for p in pods_for(k, "app=fast"):
        if p["spec"].get("nodeName") not in ssd:
            fail(f"Pod `{p['metadata']['name']}` runs on `{p['spec'].get('nodeName')}`, which is not labelled `disk=ssd`.")
    return f"Both `fast` Pods run on `{', '.join(ssd)}`."


def cp_taint(k):
    for n in nodes(k):
        if CP_LABEL in labels(n):
            out = []
            for t in dig(n, "spec.taints", []):
                val = f"={t['value']}" if t.get("value") else ""
                out += [f"{t['key']}{val}:{t['effect']}", t["key"]]
            return out
    return []


def check_batch_node(k):
    tainted = [n for n in nodes(k) if has_taint(n, "dedicated", "batch", "NoSchedule")]
    labelled = nodes_with_label(k, "dedicated", "batch")
    if not tainted:
        fail("No node has the taint `dedicated=batch:NoSchedule` yet.")
    if len(tainted) > 1:
        fail("More than one node has the taint. Remove extras with `kubectl taint node <name> dedicated-`.")
    node = tainted[0]
    if labels(node).get("disk") == "ssd":
        fail("You tainted the `disk=ssd` node. Use the *other* worker (`kubectl taint node <name> dedicated-` undoes it).")
    if CP_LABEL in labels(node):
        fail("You tainted the control-plane node. Use the worker without `disk=ssd`.")
    if [n["metadata"]["name"] for n in labelled] != [node["metadata"]["name"]]:
        fail(f"Also label node `{node['metadata']['name']}` (and only that one) with `dedicated=batch`.")
    return f"Node `{node['metadata']['name']}` is now reserved for batch work."


def check_cruncher(k):
    d = require(k, "deployment", "cruncher")
    tols = pod_spec(d).get("tolerations") or []
    if not any(t.get("key") == "dedicated" for t in tols):
        fail("Deployment `cruncher` has no toleration for the `dedicated` taint.")
    require_deployment_ready(k, "cruncher")
    batch = {n["metadata"]["name"] for n in nodes_with_label(k, "dedicated", "batch")}
    for p in pods_for(k, "app=cruncher"):
        if p["spec"].get("nodeName") not in batch:
            fail(f"Pod `{p['metadata']['name']}` runs on `{p['spec'].get('nodeName')}`, not on the batch node.")
    return "`cruncher` tolerates the taint and runs on the batch node."


def check_drained(k):
    ssd = nodes_with_label(k, "disk", "ssd")
    if not ssd:
        fail("No node is labelled `disk=ssd` any more. Did you remove the label?")
    node = ssd[0]
    name = node["metadata"]["name"]
    if not dig(node, "spec.unschedulable"):
        fail(f"Node `{name}` is still schedulable. Drain it with `kubectl drain {name} --ignore-daemonsets --delete-emptydir-data --force`.")
    left = [p["metadata"]["name"] for p in pods_for(k, "app=fast") if p["spec"].get("nodeName") == name]
    if left:
        fail(f"Pods {', '.join(left)} still run on `{name}`. Cordon only stops new Pods; drain also evicts the existing ones.")
    return f"Node `{name}` is drained. The `fast` Pods have nowhere to go."


def fast_status(k):
    pods = pods_for(k, "app=fast")
    return [dig(pods[0], "status.phase")] if pods else ["Pending"]


def check_uncordoned(k):
    for n in nodes(k):
        if dig(n, "spec.unschedulable"):
            fail(f"Node `{n['metadata']['name']}` is still cordoned (SchedulingDisabled).")
    require_deployment_ready(k, "fast", replicas=2)
    return "The node is back in service, and `fast` is running again."


def check_agent(k):
    ds = require(k, "daemonset", "node-agent")
    total = len(nodes(k))
    desired = dig(ds, "status.desiredNumberScheduled", 0)
    ready = dig(ds, "status.numberReady", 0)
    if desired < total:
        fail(f"DaemonSet `node-agent` targets {desired} of {total} nodes. Tainted nodes are skipped unless the Pods tolerate the taints: use `operator: Exists`.")
    if ready < total:
        fail(f"DaemonSet `node-agent` has {ready}/{total} Pods ready. Wait a few seconds.")
    return f"One `node-agent` Pod on each of the {total} nodes."


CRUNCHER_YAML = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: cruncher
spec:
  replicas: 1
  selector:
    matchLabels:
      app: cruncher
  template:
    metadata:
      labels:
        app: cruncher
    spec:
      nodeSelector:
        dedicated: batch
      tolerations:
        - key: dedicated
          operator: Equal
          value: batch
          effect: NoSchedule
      containers:
        - name: work
          image: busybox:1.37
          command: ["sleep", "infinity"]
"""

FAST_YAML = """
apiVersion: apps/v1
kind: Deployment
metadata:
  name: fast
spec:
  replicas: 2
  selector:
    matchLabels:
      app: fast
  template:
    metadata:
      labels:
        app: fast
    spec:
      nodeSelector:
        disk: ssd
      containers:
        - name: nginx
          image: nginx:1.27-alpine
"""

AGENT_YAML = """
apiVersion: apps/v1
kind: DaemonSet
metadata:
  name: node-agent
spec:
  selector:
    matchLabels:
      app: node-agent
  template:
    metadata:
      labels:
        app: node-agent
    spec:
      tolerations:
        - operator: Exists
      containers:
        - name: agent
          image: busybox:1.37
          command: ["sh", "-c", "echo collecting metrics on $NODE; sleep 3600"]
          env:
            - name: NODE
              valueFrom:
                fieldRef:
                  fieldPath: spec.nodeName
"""

# Node labels, taints and cordons are cluster-wide: undo them when leaving or resetting.
CLEANUP = """
for n in $(kubectl get nodes -o jsonpath='{.items[*].metadata.name}'); do
  kubectl label node "$n" disk- dedicated- >/dev/null 2>&1 || true
  # kubectl taint rejects the node/<name> form, so pass plain names.
  kubectl taint node "$n" dedicated- >/dev/null 2>&1 || true
  kubectl uncordon "$n" >/dev/null
done
"""

LESSON = Lesson(
    title="Scheduling, taints and DaemonSets",
    summary="controlling which node runs what",
    namespace="scheduling",
    cleanup=CLEANUP,
    steps=[
        Page(
            title="How the scheduler decides",
            text="""
            For every new Pod without a node, `kube-scheduler` runs two phases:

            1. **Filter**: drop nodes that cannot run the Pod: not enough unreserved
               CPU or memory (lesson @n:resources@), a missing required label, a taint the Pod
               does not tolerate, a cordoned node.
            2. **Score**: rank the remaining nodes (spread replicas, balance usage) and
               pick the best one.

            ```diagram
            new Pod, spec.nodeName empty
                    │
                    ▼
            ┌─ 1. filter ──────────────────────────────┐
            │ control-plane  ✖ taint not tolerated     │
            │ worker         ✔ fits                    │
            │ worker2        ✔ fits                    │
            └──────────────────────────────────────────┘
                    │
                    ▼
            ┌─ 2. score ───────────────────────────────┐
            │ worker 61      worker2 78  ◀ highest     │
            └──────────────────────────────────────────┘
                    │
                    ▼
            spec.nodeName = worker2 ─▶ its kubelet starts the Pod
            ```

            Then it writes the node name into `spec.nodeName`. The kubelet on that node
            sees the Pod and starts it. If no node passes the filter, the Pod stays
            `Pending` with a `FailedScheduling` event that explains why.

            You have three tools to steer it:

            - **nodeSelector / node affinity**: the Pod says "I want nodes like this".
            - **taints / tolerations**: the node says "keep away, unless you tolerate
              me".
            - **cordon / drain**: take a node out of service for maintenance.

            Careful: this lesson changes nodes, which affects the whole cluster. The
            tutor undoes the changes when you leave or reset the lesson.
            """,
        ),
        Task(
            title="Label a node",
            text="""
            Nodes carry labels just like Pods (lesson @n:labels@). Some are built in:

            ```
            kubectl get nodes --show-labels
            ```

            Pretend that one worker has fast disks. Label **one** worker node (not the
            control plane) with `disk=ssd`:

            ```
            kubectl label node @cluster@-worker disk=ssd
            kubectl get nodes -L disk
            ```
            """,
            check=check_ssd_label,
            solution="kubectl label node $(kubectl get nodes -l '!node-role.kubernetes.io/control-plane' -o name | sort | head -1 | cut -d/ -f2) disk=ssd",
            hints=["`kubectl label node <worker-name> disk=ssd`. `-L disk` adds a column that shows the label."],
        ),
        Task(
            title="Pin Pods with nodeSelector",
            revision=2,
            text="""
            Write `fast.yaml`: a Deployment `fast` with 2 copies of `nginx:1.27-alpine`,
            labelled `app=fast`, that may only run on nodes with the label `disk=ssd`.

            The new part is a field of the Pod, next to `containers`:

            ```
            spec:
              nodeSelector:          # labels the node must have
                <key>: <value>
              containers:
                ...
            ```

            Apply it, and look at the NODE column of `kubectl get pods -o wide`. Both Pods
            land on the same node, even though the other worker is idle.

            `nodeSelector` is a hard requirement. **Node affinity**
            (`spec.affinity.nodeAffinity`) is the more expressive version. It supports
            operators such as `In` and `NotIn`, and soft preferences that the scheduler
            tries to meet but can ignore.
            """,
            check=check_fast,
            solution=write_file("fast.yaml", FAST_YAML) + "kubectl apply -f fast.yaml\nkubectl rollout status deployment/fast --timeout=90s",
            hints=[
                "`kubectl create deployment fast --image=nginx:1.27-alpine --replicas=2 --dry-run=client -o yaml` gives you the outline, with the label `app=fast`.",
                "The Pod's `spec` in a Deployment is `spec.template.spec`.",
            ],
        ),
        Quiz(
            title="Why nothing runs on the control plane",
            text="""
            Your Pods never land on the control-plane node. Look at the taints:

            ```
            kubectl describe nodes | grep -E '^Name:|^Taints:'
            ```

            What is the taint on the control-plane node? (A taint has the form
            `key=value:effect`, where the value is optional. The key is enough.)
            """,
            answers=cp_taint,
            hints=["It starts with `node-role.kubernetes.io/`."],
            explain="""
            A taint has the form `key=value:effect`. The effects are:

            - `NoSchedule`: new Pods without a matching toleration are not placed here.
            - `PreferNoSchedule`: avoid if possible.
            - `NoExecute`: also evict running Pods that do not tolerate it.

            The system Pods in `kube-system` (kube-proxy, kindnet) carry tolerations,
            and that is why they run on the control-plane node too.
            """,
        ),
        Task(
            title="Reserve a node",
            text="""
            Dedicate the **other** worker (the one without `disk=ssd`) to batch work.
            The usual pattern is a label (so batch Pods can find the node) plus a taint
            (so other Pods stay off it):

            ```
            kubectl label node @cluster@-worker2 dedicated=batch
            kubectl taint node @cluster@-worker2 dedicated=batch:NoSchedule
            ```

            ```diagram
                                   ┌─ node: the non-ssd worker ─┐
                                   │ label dedicated=batch      │
                                   │ taint dedicated=batch:     │
                                   │       NoSchedule           │
                                   └────────────────────────────┘
             ordinary Pod ──────────▶ ✖ repelled by the taint
             Pod with a toleration ─▶ ✔ allowed, not attracted
             toleration + nodeSelector
               dedicated=batch ─────▶ ✔ allowed and attracted
            ```

            (Use whichever worker is not `disk=ssd` in your cluster.
            `kubectl taint node <name> dedicated-` removes a taint again.)
            """,
            check=check_batch_node,
            solution="""
n=$(kubectl get nodes -l '!node-role.kubernetes.io/control-plane,!disk' -o name | sort | head -1 | cut -d/ -f2)
kubectl label node "$n" dedicated=batch
kubectl taint node "$n" dedicated=batch:NoSchedule
""",
            hints=["`kubectl get nodes -L disk` shows which worker has the ssd label. Use the other one."],
        ),
        Task(
            title="Tolerate the taint",
            revision=2,
            text="""
            Write `cruncher.yaml`: a Deployment `cruncher` with 1 Pod that runs
            `busybox:1.37` with `sleep infinity`, on the batch node.

            First give it only the nodeSelector `dedicated=batch`, apply it, and see what
            happens:

            ```
            kubectl describe pod -l app=cruncher
            ```

            Then add what is missing. A Pod accepts a taint with a **toleration**, also next
            to `containers`. This one accepts the control plane's taint:

            ```
            tolerations:
              - key: node-role.kubernetes.io/control-plane
                operator: Exists         # whatever the value is
                effect: NoSchedule
            ```

            Yours should match only this one key **and** value. `kubectl explain
            pod.spec.tolerations` shows how to give a value.
            """,
            check=check_cruncher,
            solution=write_file("cruncher.yaml", CRUNCHER_YAML) + "kubectl apply -f cruncher.yaml\nkubectl rollout status deployment/cruncher --timeout=90s",
            hints=[
                "The event says that a node had an untolerated taint, and which one.",
                "`operator: Equal`, with `key: dedicated` and `value: batch`.",
                "A toleration only **allows** a Pod onto a tainted node. The nodeSelector is what **sends** it there, so you need both.",
            ],
        ),
        Quiz(
            title="Predict: draining a node",
            text="""
            Before the next step: you will drain the `disk=ssd` node, where both `fast`
            Pods run. Remember that `fast` has a nodeSelector. Will its Pods be running
            on another node afterwards? (yes or no)
            """,
            answers=["no", "n"],
            hints=["Which nodes have the label `disk=ssd`?"],
            explain="""
            No. Drain evicts the Pods, and their ReplicaSet creates replacements, but
            the scheduler may only place those on a `disk=ssd` node. The only one is
            being drained. Without the nodeSelector (and the taint on the other
            worker), they would have started elsewhere.
            """,
        ),
        Task(
            title="Drain a node for maintenance",
            text="""
            Time to patch the kernel on the `disk=ssd` node. Two steps:

            - `kubectl cordon <node>` marks it unschedulable: no new Pods, existing ones
              stay.
            - `kubectl drain <node>` cordons it **and** evicts its Pods, so that their
              controllers recreate them elsewhere.

            ```
            kubectl drain <ssd-node> --ignore-daemonsets --delete-emptydir-data --force
            kubectl get pods -o wide
            ```

            `--ignore-daemonsets` is needed because DaemonSet Pods (kube-proxy, the
            network plugin) belong on every node and are not evicted.

            `--force` is needed because of the bare Pods left over from earlier lessons.
            Without it, drain stops at "cannot delete Pods that declare no controller"
            and evicts nothing. No controller recreates those Pods, so they are deleted
            for good. On a real cluster, check what they are before you add the flag.
            """,
            check=check_drained,
            solution="""
n=$(kubectl get nodes -l disk=ssd -o name | cut -d/ -f2)
kubectl drain "$n" --ignore-daemonsets --delete-emptydir-data --force --timeout=120s
""",
            hints=["`kubectl get nodes -l disk=ssd` gives you the node name."],
            timeout=150,
        ),
        Quiz(
            title="Where did they go?",
            text="""
            ```
            kubectl get pods -l app=fast -o wide
            kubectl describe pod -l app=fast | grep -A3 Events
            ```

            The ReplicaSet recreated the two `fast` Pods. What is their STATUS?
            """,
            answers=fast_status,
            hints=["They need a `disk=ssd` node, and the only one is cordoned."],
            explain="""
            `Pending`: the replacement Pods require `disk=ssd`, and the only such node is
            cordoned. A hard nodeSelector cuts both ways. In production, spread
            important workloads across nodes, and use PodDisruptionBudgets so that a
            drain never takes down all replicas at once.
            """,
        ),
        Task(
            title="Back in service",
            text="""
            Maintenance is done. Make the node schedulable again:

            ```
            kubectl uncordon <ssd-node>
            kubectl get pods -l app=fast -w
            ```

            The Pending Pods are scheduled right away. Note: Kubernetes never moves
            already running Pods back to rebalance a cluster. Only new Pods use the
            freed capacity.
            """,
            check=check_uncordoned,
            solution="""
for n in $(kubectl get nodes -o name); do kubectl uncordon "$n"; done
kubectl rollout status deployment/fast --timeout=90s
""",
            hints=["`kubectl uncordon <node>`"],
        ),
        Task(
            title="One Pod per node: DaemonSets",
            revision=2,
            text="""
            A **DaemonSet** runs exactly one copy of a Pod on every node, and adds one
            automatically when a node joins. Use it for things that belong to the node: log
            shippers, monitoring agents, the network plugin. Compare it to a service enabled
            on every host. Your cluster already has two:

            ```
            kubectl get daemonset -n kube-system
            ```

            Its manifest is a Deployment without `replicas` (the nodes decide how many) and
            with another `kind`.

            Write `agent.yaml`: a DaemonSet `node-agent` that runs `busybox:1.37` with
            `sleep infinity` on **every** node. That includes the control plane and the batch
            node, so the Pods have to accept every taint there is. How does kube-proxy do
            that?

            ```
            kubectl get daemonset kube-proxy -n kube-system -o yaml
            ```
            """,
            check=check_agent,
            solution=write_file("agent.yaml", AGENT_YAML) + "kubectl apply -f agent.yaml\nkubectl rollout status daemonset/node-agent --timeout=90s",
            hints=[
                "Start from your `cruncher.yaml`. Change the kind and the names, and remove `replicas` and the nodeSelector.",
                "Look for `tolerations` in kube-proxy's manifest. It has only one entry, and that entry has no `key`.",
                "`- operator: Exists` without a `key` tolerates every taint.",
            ],
        ),
        Page(
            title="How this connects",
            text="""
            Everything in this lesson is input to one decision, made by the scheduler,
            written as one field:

            ```diagram
             Pod: nodeSelector, tolerations, requests ─┐
             Node: labels, taints, free capacity ──────┼──▶ scheduler ──▶ Pod.spec.nodeName
                                                       │
             cordon/drain: Node unschedulable ─────────┘
            ```

            Drain evicts Pods; it does not move them. The **owners** (ReplicaSets)
            notice that Pods are missing and create new ones, which the scheduler
            places on the remaining nodes. A DaemonSet is an owner that wants exactly
            one Pod per eligible node.
            """,
        ),
        Quiz(
            title="Recall: taints",
            text="""
            Where is a taint set: on the Node or on the Pod?
            """,
            answers=["node", "the node", "on the node", "nodes"],
            explain="""
            On the Node. Pods carry tolerations that allow them past it.
            """,
        ),
        Quiz(
            title="Recall: after a drain",
            text="""
            You drained a node. Which kind of object created the replacement Pods on
            other nodes?
            """,
            answers=["replicaset", "replicasets", "rs", "the replicaset", "replica set"],
            explain="""
            The ReplicaSets that owned the evicted Pods. Drain only evicts; the owners
            do the rest.
            """,
        ),
    ],
)
