import json

from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz


def node_count(k):
    return [str(len(k.list("nodes", ns=None)))]


def runtime(k):
    nodes = k.list("nodes", ns=None)
    full = dig(nodes[0], "status.nodeInfo.containerRuntimeVersion", "")
    return [full, full.split(":")[0], full.split("//")[-1]]


def scheduler_node(k):
    pods = k.list("pods", ns="kube-system", selector="component=kube-scheduler")
    return [dig(p, "spec.nodeName") for p in pods]


def server_version(k):
    git = json.loads(k.kubectl("get", "--raw", "/version").stdout)["gitVersion"]
    return [git, git.lstrip("v")]


LESSON = Lesson(
    title="Cluster anatomy",
    summary="nodes, the control plane, and the API",
    namespace=None,
    steps=[
        Page(
            title="The programs behind the records",
            text="""
            Lesson @n:bigpicture@ described Kubernetes as records plus controllers that act on them.
            This lesson looks at the actual programs that do that work, and where
            they run.

            A cluster has two halves:

            - **Control plane** (the brain). `kube-apiserver` is the only front door: a
              REST API, and every tool (kubectl, the other components) talks to it.
              `etcd` is the key-value database behind it. `kube-scheduler` decides which
              node runs a new Pod. `kube-controller-manager` runs the control loops.
            - **Nodes** (the muscle). On every node, `kubelet` is an agent that asks the
              API server "what should run here?" and makes the container runtime
              (`containerd`) do it. `kube-proxy` programs iptables/nftables so that
              Service IPs work.

            ```diagram
                         ┌────────── control plane node ─────────┐
             kubectl ───▶│ kube-apiserver ◀────▶ etcd            │
              (HTTPS)    │   ▲   ▲                               │
                         │   │   kube-scheduler                  │
                         │   └── kube-controller-manager         │
                         └───────────────────┬───────────────────┘
                             kubelets watch  │  the API server
                      ┌──────────────────────┴───┐
             ┌────────┴──── worker ───┐ ┌────────┴──── worker ───┐
             │ kubelet     kube-proxy │ │ kubelet     kube-proxy │
             │ containerd ──▶ Pods    │ │ containerd ──▶ Pods    │
             └────────────────────────┘ └────────────────────────┘
            ```

            Your practice cluster runs in **kind** (Kubernetes in Docker): each "node" is
            a Docker container that runs its own systemd, kubelet and containerd. Try:

            ```
            !docker ps --filter name=@cluster@
            ```
            """,
        ),
        Quiz(
            title="Count the nodes",
            text="""
            `kubectl get <type>` lists objects of one type. Nodes are objects in the API
            like everything else.

            ```
            kubectl get nodes
            ```

            How many nodes does your cluster have?
            """,
            answers=node_count,
            hints=["Run `kubectl get nodes` and count the lines below the header."],
            explain="""
            One node has the `control-plane` role; the others are workers. Ordinary
            workloads go to the workers, because the control-plane node carries a
            **taint** that repels them (lesson @n:scheduling@ covers taints).
            """,
        ),
        Quiz(
            title="Wide output",
            text="""
            Most `get` commands accept `-o wide` for extra columns, `-o yaml` for the
            full object, and `-o jsonpath=...` to pull out one field.

            ```
            kubectl get nodes -o wide
            ```

            Which container runtime do the nodes use? (The name is enough.)
            """,
            answers=runtime,
            hints=["Look at the CONTAINER-RUNTIME column."],
            explain="""
            containerd is the same runtime Docker uses underneath. Kubernetes talks to it
            through the CRI (Container Runtime Interface), so the kubelet does not care
            which runtime is installed. You can even look inside a node:

            ```
            !docker exec @cluster@-worker crictl ps
            ```
            """,
        ),
        Quiz(
            title="The control plane runs in Pods",
            text="""
            The control plane components are themselves Pods in the `kube-system`
            namespace. `-n` selects a namespace, `-A` means all namespaces.

            ```
            kubectl get pods -n kube-system -o wide
            ```

            On which node does the `kube-scheduler` Pod run? (Give the node name.)
            """,
            answers=scheduler_node,
            hints=["The NODE column of `kubectl get pods -n kube-system -o wide`."],
            explain="""
            These are **static Pods**. Who starts the API server if the API server is not
            running yet? The kubelet on the control-plane node reads manifest files from
            a directory, much as systemd reads unit files:

            ```
            !docker exec @cluster@-control-plane ls /etc/kubernetes/manifests
            ```
            """,
        ),
        Quiz(
            title="It's all a REST API",
            text="""
            kubectl is just an HTTP client. Raise the verbosity to see the requests it
            sends:

            ```
            kubectl get nodes -v=6
            ```

            You can also call API paths directly. What `gitVersion` does the API server
            report?

            ```
            kubectl get --raw /version
            ```
            """,
            answers=server_version,
            hints=["The answer looks like `v1.xx.y`."],
            explain="""
            Everything in Kubernetes (Pods, Services, Nodes, even permissions) is an
            object at a URL like `/api/v1/namespaces/default/pods/web`. Every object
            has `apiVersion`, `kind`, `metadata` (name, namespace, labels) and usually
            `spec` (what you want) and `status` (what is actually there).

            ```diagram
             GET /api/v1/namespaces/default/pods/web
             ┌─────────────────────────────────────┐
             │ apiVersion: v1                      │
             │ kind: Pod                           │
             │ metadata: name, namespace, labels   │ ◀ who it is
             │ spec:     containers, volumes, ...  │ ◀ what you want
             │ status:   phase, podIP, conditions  │ ◀ what is there
             └─────────────────────────────────────┘
            ```
            """,
        ),
        Quiz(
            title="Finding your way around",
            text="""
            Two commands answer "what can I create, and what fields does it have?":

            ```
            kubectl api-resources
            kubectl explain pod.spec.containers
            ```

            `api-resources` also lists short names that save typing (`po` for pods,
            `deploy` for deployments, and so on). What is the short name for
            `persistentvolumeclaims`?
            """,
            answers=["pvc"],
            hints=["`kubectl api-resources | grep persistent`"],
            explain="""
            A note on namespaces: each lesson in this tutor works in its own namespace,
            and the tutor sets it as kubectl's default when you start the lesson. So
            `kubectl get pods` shows that lesson's Pods without `-n`. Check what is
            set with `kubectl config get-contexts`.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            The programs in this lesson are the top half of the concept map (press `m`):

            ```diagram
             kubectl ──▶ kube-apiserver ◀──▶ etcd       only the API server touches etcd
                              ▲
               ┌──────────────┼──────────────┬─────────────────┐
             controller-   scheduler      kubelet (per node) kube-proxy (per node)
             manager       writes         starts what is     writes Service rules
             fixes counts  spec.nodeName  bound to its node
            ```

            Every arrow points at the API server. The components never talk to each
            other directly: the scheduler does not tell a kubelet to start a Pod; it
            writes the node name into the Pod's record, and the kubelet on that node
            notices. That is why you can learn the whole system by reading records
            with `kubectl get <type> <name> -o yaml`. For example, the record of one node:

            ```
            kubectl get node @cluster@-worker -o yaml
            ```
            """,
        ),
        Quiz(
            title="Recall: the only door",
            text="""
            Which component is the only one that reads and writes `etcd`?
            """,
            answers=["kube-apiserver", "apiserver", "api server", "the api server", "api-server", "kube apiserver"],
            explain="""
            Everything else, kubectl included, goes through the API server. That single
            door is where authentication, authorization and validation happen (lesson
            @n:rbac@).
            """,
            hints=["Look at the diagram on the previous page."],
        ),
        Quiz(
            title="Recall: spec and status",
            text="""
            Every record has a `spec` and a `status`. Which of the two do controllers
            write?
            """,
            answers=["status", "the status", ".status"],
            explain="""
            You write `spec`, controllers report what they see in `status`. When they
            match, nothing happens.
            """,
            hints=["Lesson @n:bigpicture@, step 2."],
        ),
    ],
)
