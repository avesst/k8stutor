import urllib.request

from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, pod_ready, pods_for, require, require_applied

NODE_PORT = 30080

SETUP = """
kubectl create deployment web --image=nginx:1.27-alpine --replicas=2 --port=80 >/dev/null
kubectl rollout status deployment/web --timeout=120s >/dev/null
"""

# A working Service to look at. Each Pod answers with its own name.
EXAMPLE = """
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: hello
spec:
  replicas: 2
  selector:
    matchLabels: {app: hello}
  template:
    metadata:
      labels: {app: hello}
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          command: ["sh", "-c", "echo I am $(hostname) > /usr/share/nginx/html/index.html; exec nginx -g 'daemon off;'"]
---
apiVersion: v1
kind: Service
metadata:
  name: hello
spec:
  selector:
    app: hello
  ports:
    - port: 8080
      targetPort: 80
---
apiVersion: v1
kind: Pod
metadata:
  name: client
spec:
  containers:
    - {name: sh, image: "busybox:1.37", command: [sleep, infinity]}
EOF
kubectl rollout status deployment/hello --timeout=120s >/dev/null
kubectl wait --for=condition=Ready pod/client --timeout=120s >/dev/null
"""

BROKEN_API = """
kubectl create deployment api --image=nginx:1.27-alpine --replicas=2 --port=80 >/dev/null
kubectl apply -f - >/dev/null <<'EOF'
apiVersion: v1
kind: Service
metadata:
  name: api
spec:
  selector:
    app: api-server
  ports:
    - port: 80
      targetPort: 8080
EOF
kubectl rollout status deployment/api --timeout=120s >/dev/null
"""

def ready_endpoints(k, svc):
    n = 0
    for es in k.list("endpointslices", selector=f"kubernetes.io/service-name={svc}"):
        n += sum(1 for e in es.get("endpoints") or [] if dig(e, "conditions.ready", False))
    return n


def probe(k, url):
    """Fetch a URL from inside a web Pod. Returns (ok, output)."""
    pods = [p for p in pods_for(k, "app=web") if pod_ready(p)]
    if not pods:
        fail("No ready `web` Pods to test from. Is the `web` Deployment still there? (Press r to reset the lesson; that recreates it.)")
    rc, out = k.exec(pods[0]["metadata"]["name"], "wget", "-q", "-T", "3", "-O", "-", url)
    return rc == 0, out


def check_expose(k):
    svc = require(k, "service", "web")
    require_applied(svc, "service.yaml")
    sel = dig(svc, "spec.selector", {})
    if sel != {"app": "web"}:
        fail(f"Service `web` selects `{sel}`; it should select `app=web`.")
    port = dig(svc, "spec.ports.0.port")
    if port != 80:
        fail(f"Service `web` listens on port {port}; it should be 80.")
    if ready_endpoints(k, "web") < 2:
        fail("Service `web` does not have 2 ready endpoints yet. Check `kubectl get endpointslices`.")
    ok, out = probe(k, "http://web")
    if not ok:
        fail(f"Requests to http://web fail: {out[:200]}")
    return f"Service `web` has ClusterIP {dig(svc, 'spec.clusterIP')} and 2 endpoints."


def endpoint_count(k):
    return [str(ready_endpoints(k, "web"))]


def check_api(k):
    svc = require(k, "service", "api")
    sel = dig(svc, "spec.selector", {}) or {}
    pods = pods_for(k, sel) if sel else []
    if not pods:
        fail(f"Service `api` selects `{sel}`, but no Pods carry those labels. Compare with `kubectl get pods --show-labels`.")
    names = {p["metadata"]["name"] for p in pods}
    if any(not n.startswith("api-") for n in names):
        fail(f"Service `api` selects `{sel}`, which also matches Pods that are not the api: {', '.join(sorted(names))}.")
    tp = dig(svc, "spec.ports.0.targetPort")
    if tp not in (80, "80"):
        fail(f"The selector is right now, and endpoints exist. But `targetPort` is {tp}, and nginx listens on port 80. Traffic is sent to a closed port.")
    if ready_endpoints(k, "api") < 1:
        fail("Service `api` has no ready endpoints yet. Wait a few seconds.")
    ok, out = probe(k, "http://api")
    if not ok:
        fail(f"Requests to http://api still fail: {out[:200]}")
    return "Service `api` now reaches its Pods: http://api answers."


def node_ip(k):
    nodes = k.list("nodes", ns=None)
    for a in dig(nodes[0], "status.addresses", []):
        if a["type"] == "InternalIP":
            return a["address"]
    return None


def check_nodeport(k):
    svc = require(k, "service", "web-nodeport")
    require_applied(svc, "nodeport.yaml")
    if dig(svc, "spec.type") != "NodePort":
        fail(f"Service `web-nodeport` has type `{dig(svc, 'spec.type')}`; it should be `NodePort`.")
    if dig(svc, "spec.selector", {}) != {"app": "web"}:
        fail(f"Service `web-nodeport` selects `{dig(svc, 'spec.selector')}`; it should select `app=web`.")
    np = dig(svc, "spec.ports.0.nodePort")
    if np != NODE_PORT:
        fail(f"Service `web-nodeport` uses nodePort {np}; set `nodePort: {NODE_PORT}`.")
    ip = node_ip(k)
    try:
        with urllib.request.urlopen(f"http://{ip}:{NODE_PORT}/", timeout=5) as r:
            r.read()
    except OSError as e:
        fail(f"The Service looks right, but http://{ip}:{NODE_PORT}/ is not answering from this machine yet ({e}).")
    return f"http://{ip}:{NODE_PORT}/ answers from your host."


def server_header(k):
    ip = node_ip(k)
    try:
        with urllib.request.urlopen(f"http://{ip}:{NODE_PORT}/", timeout=5) as r:
            h = r.headers.get("Server", "")
    except OSError:
        return []
    return [h]


LESSON = Lesson(
    title="Services and DNS",
    summary="a stable address in front of changing Pods",
    namespace="services",
    setup=SETUP,
    steps=[
        Page(
            title="Why Pods need a Service",
            text="""
            Every Pod gets its own IP address, but Pods come and go (lessons @n:deployments@ and
            @n:rollouts@), and each replacement gets a new IP. A client that remembers a
            Pod's IP soon talks to nobody.

            A **Service** is a fixed address in front of a changing group of Pods. It has a
            name and an IP that stay the same, and it passes each connection on to one of
            the Pods.

            ```diagram
             client ──▶ Service web            always the same name and IP
                           │
                           │ which Pods have app=web, right now?
                           ├──────▶ Pod web-…-x7k2q   app=web
                           └──────▶ Pod web-…-p9d4m   app=web
            ```

            How does it know its Pods? The same way a ReplicaSet does: with a **label
            selector**. The Service keeps no list of its own that you have to maintain.

            Three details for later in this lesson: the IP is virtual (the **ClusterIP**), a
            DNS server in the cluster knows the name, and the kernel on every node does the
            forwarding, much like DNAT rules you would write yourself.

            In the next step you try one that already works.
            """,
        ),
        Quiz(
            title="See one work",
            revision=2,
            setup=EXAMPLE,
            text="""
            The tutor has created a Deployment `hello` with 2 Pods, a Service `hello` in
            front of it, and a Pod `client` to test from. Each `hello` Pod answers with its
            own name.

            Look at both, and note the IPs:

            ```
            kubectl get pods -l app=hello -o wide
            kubectl get service hello
            ```

            Send a few requests to the Service's name. Different Pods answer:

            ```
            kubectl exec client -- wget -qO- http://hello:8080
            ```

            Now delete both Pods. The Deployment replaces them. Look again, and send
            another request:

            ```
            kubectl delete pod -l app=hello
            kubectl get pods -l app=hello -o wide
            kubectl get service hello
            kubectl exec client -- wget -qO- http://hello:8080
            ```

            Which IPs changed: those of the `pods`, that of the `service`, or `both`?
            """,
            answers=["pods", "the pods", "pod", "pod ips", "the pods'"],
            hints=["Compare the IP column of the Pods and the CLUSTER-IP of the Service, before and after."],
            explain="""
            Only the Pods'. The client used the same address both times and noticed nothing.
            That is the whole point of a Service.
            """,
        ),
        Task(
            title="Write a Service for web",
            revision=2,
            text="""
            This is the manifest of the Service `hello` you just used:

            ```
            apiVersion: v1
            kind: Service
            metadata:
              name: hello            # the name clients use: http://hello
            spec:
              selector:              # which Pods? (no matchLabels, unlike a Deployment)
                app: hello
              ports:
                - port: 8080         # the port clients connect to
                  targetPort: 80     # the port the container listens on
            ```

            It doesn't mention the Deployment at all. Only the label connects the two.

            The tutor also created a Deployment `web`, with 2 nginx Pods labelled `app=web`,
            and nothing in front of it. Write `service.yaml` for it from an empty file, so
            that clients reach it at `http://web`, on the normal HTTP port.

            ```
            !${EDITOR:-vi} service.yaml
            kubectl apply --dry-run=server -f service.yaml
            kubectl apply -f service.yaml
            kubectl exec client -- wget -qO- http://web
            ```

            (`kubectl expose deployment web --port=80` would create the same Service without
            a file. That is handy for a quick test.)
            """,
            check=check_expose,
            solution="""
cat > service.yaml <<'EOF'
apiVersion: v1
kind: Service
metadata:
  name: web
spec:
  selector:
    app: web
  ports:
    - port: 80
      targetPort: 80
EOF
kubectl apply -f service.yaml
sleep 3
""",
            hints=[
                "Three things differ from `hello`: the name, the label, and the port clients use.",
                "The name in `http://web` is the Service's name. Without a port, `http://` means port 80.",
                "nginx in the `web` Pods listens on port 80 too, so here `port` and `targetPort` are the same.",
            ],
        ),
        Quiz(
            title="EndpointSlices",
            text="""
            The result of the Service's label search is stored in an object of its own, an
            **EndpointSlice**: the IPs of the matching Pods, right now. A controller in the
            control plane updates it as Pods come and go.

            Find which Pod IPs the Service sends traffic to, and compare them with the Pods:

            ```
            kubectl get endpointslices -l kubernetes.io/service-name=web
            kubectl get pods -o wide
            ```

            How many ready endpoints does Service `web` have?
            """,
            answers=endpoint_count,
            hints=["All `web` Pods are Ready, so count the IPs in the ENDPOINTS column."],
            explain="""
            Scale the Deployment and the list follows. A Pod that is not Ready (lesson @n:probes@)
            stays in the list but is marked as not ready, so it gets no traffic. This is
            the first thing to check when "the Service does not work": an empty list
            means the selector matches no Pods.
            """,
        ),
        Quiz(
            title="Test from inside the cluster",
            text="""
            ClusterIPs only exist inside the cluster. To test one, start a throwaway Pod
            with a shell (`--rm` deletes it when you exit):

            ```
            kubectl run tmp --rm -it --image=busybox:1.37 --restart=Never -- sh
            ```

            Inside it, try:

            ```
            nslookup web
            nslookup web.services.svc.cluster.local
            wget -qO- http://web
            cat /etc/resolv.conf
            ```

            What text is in the HTML `<title>` of the page that `http://web` returns?
            """,
            answers=["Welcome to nginx!", "Welcome to nginx"],
            hints=["`wget -qO- http://web | grep title`"],
            explain="""
            `/etc/resolv.conf` explains the short names: kubelet writes a `search` line
            with `<namespace>.svc.cluster.local svc.cluster.local cluster.local`, so
            `web` expands to `web.services.svc.cluster.local`. From another namespace you
            would use `web.services`.
            """,
        ),
        Task(
            title="Fix a broken Service",
            text="""
            The tutor created a Deployment `api` and a Service `api` for it. The Service
            does not work: `wget -qO- http://api` from a test Pod fails. There are **two**
            mistakes in the Service. Find and fix them.

            ```
            kubectl get pods --show-labels
            kubectl describe service api
            kubectl get endpointslices -l kubernetes.io/service-name=api
            kubectl edit service api          # or: kubectl patch / kubectl apply
            ```

            `kubectl edit` opens the live object in `$EDITOR`. The change is applied when
            you save and quit.
            """,
            setup=BROKEN_API,
            check=check_api,
            solution="""
kubectl patch service api --type=merge -p '{"spec":{"selector":{"app":"api"},"ports":[{"port":80,"targetPort":80}]}}'
sleep 3
""",
            hints=[
                "Compare the Service's `Selector` with the labels on the `api-...` Pods.",
                "The second mistake is in the port: which port does nginx listen on inside the container?",
            ],
        ),
        Task(
            title="Reach the cluster from outside: NodePort",
            revision=2,
            text=f"""
            A **NodePort** Service additionally opens one port (30000-32767) on **every**
            node and forwards it to the Pods. It is the simplest way in from outside.
            Cloud setups use `type: LoadBalancer` on top of this, and lesson @n:ingress@ covers
            HTTP routing with Ingress.

            ```diagram
             your host: curl http://<any node IP>:30080
                             │
                 ┌───────────┴───────────┬───────────────────────┐
                 ▼                       ▼                       ▼
             ┌ control-plane ┐   ┌ worker ───────┐   ┌ worker2 ──────┐
             │ :30080        │   │ :30080        │   │ :30080        │
             └───────┬───────┘   └───────┬───────┘   └───────┬───────┘
                     └──── kube-proxy ───┴─▶ web-nodeport ◀──┘
                                                 │
                                                 ▼
                                         a Ready web Pod
            ```

            Write `nodeport.yaml`: a second Service, named `web-nodeport`, for the same Pods.
            It should open port {NODE_PORT} on every node. Your `service.yaml` is a good start;
            these show what to add:

            ```
            kubectl explain service.spec.type
            kubectl explain service.spec.ports.nodePort
            ```

            kind nodes are Docker containers whose IPs your host can reach directly:

            ```
            kubectl get nodes -o wide                 # INTERNAL-IP column
            !curl -s http://<node-ip>:{NODE_PORT}/ | head -5
            ```
            """,
            check=check_nodeport,
            solution=f"""
cat > nodeport.yaml <<'EOF'
apiVersion: v1
kind: Service
metadata:
  name: web-nodeport
spec:
  type: NodePort
  selector:
    app: web
  ports:
    - port: 80
      targetPort: 80
      nodePort: {NODE_PORT}
EOF
kubectl apply -f nodeport.yaml
sleep 3
""",
            hints=[
                "Only three things differ from `service.yaml`: the name, a `type`, and one more number for the port.",
                f"`type: NodePort` goes directly under `spec`, and `nodePort: {NODE_PORT}` next to `port` and `targetPort`.",
                f"Any node's IP works, even the control plane: kube-proxy opens the port everywhere.",
            ],
        ),
        Quiz(
            title="From the host",
            text=f"""
            Ask the NodePort for headers only, from your own shell:

            ```
            !curl -sI http://<node-ip>:{NODE_PORT}/
            ```

            What is the value of the `Server` header?
            """,
            answers=server_header,
            hints=["It looks like `nginx/1.27.x`."],
            explain="""
            Your request went host → node IP:30080 → kube-proxy's DNAT rule → a Pod IP,
            possibly on a different node. To see those rules yourself:

            ```
            !docker exec @cluster@-worker iptables-save | grep 30080
            ```

            (If kube-proxy runs in nftables mode, try `nft list ruleset | grep 30080`.)
            """,
        ),
        Page(
            title="How this connects",
            text="""
            A Service is a chain of records, each written or read by a different
            program:

            ```diagram
             Service web ┄┄selects app=web┄┄▶ Pods
                  │                              │
                  │ EndpointSlice controller writes their IPs, and which are ready, into
                  │                              ▼
                  │                       EndpointSlice web-xxxxx ── read by kube-proxy,
                  │                                                  which writes iptables
                  └── CoreDNS answers "web" with the Service's ClusterIP
            ```

            When a Service "does not work", walk the chain: does the selector match
            any Pods (`kubectl get pods -l ...`)? Does the EndpointSlice list
            addresses? Does the `targetPort` match the port the container listens on?
            The broken Service in this lesson failed at the first check and then at
            the last one.
            """,
        ),
        Quiz(
            title="Recall: where the IPs live",
            text="""
            Which kind of object holds the actual Pod IPs a Service sends traffic to?
            """,
            answers=["endpointslice", "endpointslices", "endpoint slice", "endpoints", "endpoint"],
            explain="""
            The EndpointSlice. `kubectl get endpointslices` is the quickest check of a
            Service.
            """,
        ),
        Quiz(
            title="Recall: who programs the node",
            text="""
            Which component turns Service IPs into iptables or nftables rules on every
            node?
            """,
            answers=["kube-proxy", "kubeproxy", "kube proxy"],
            explain="""
            kube-proxy watches Services and EndpointSlices; it does not proxy traffic
            itself.
            """,
        ),
        Quiz(
            title="Recall: a case of capitals",
            text="""
            A Service selects `app=web`, but the Pods are labelled `app=Web`. How many
            endpoints does it have?
            """,
            answers=["0", "zero", "none"],
            explain="""
            Zero. Label values are case sensitive, and a selector that matches nothing
            is not an error, just an empty list.
            """,
        ),
    ],
)
