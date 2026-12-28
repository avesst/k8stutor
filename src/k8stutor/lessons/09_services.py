import urllib.request

from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, pod_ready, pods_for, require

NODE_PORT = 30080

SETUP = """
kubectl create deployment web --image=nginx:1.27-alpine --replicas=2 --port=80 >/dev/null
kubectl rollout status deployment/web --timeout=120s >/dev/null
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

NODEPORT_YAML = f"""
# A NodePort Service: opens the same port on every node and forwards it to the Pods.
# Fill in the TODOs, then: kubectl apply -f nodeport.yaml
apiVersion: v1
kind: Service
metadata:
  name: web-nodeport
spec:
  type: TODO              # NodePort
  selector:
    app: TODO             # the label of the web Pods
  ports:
    - port: 80            # the Service's own port (on its ClusterIP)
      targetPort: 80      # the container port traffic goes to
      nodePort: TODO      # {NODE_PORT} (allowed range: 30000-32767)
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
    files={"nodeport.yaml": NODEPORT_YAML},
    steps=[
        Page(
            title="Why Pods need a Service",
            text="""
            Every Pod gets its own IP address, but Pods come and go (lessons @n:deployments@ and @n:rollouts@), and
            their IPs change with them. Clients need one stable address.

            A **Service** gives you that:

            - a **ClusterIP**: a virtual IP that no interface owns. On every node,
              `kube-proxy` writes iptables/nftables (or IPVS) rules that DNAT traffic for
              that IP to one of the Pods, much like a load balancer built from netfilter
              rules.
            - a **DNS name** served by CoreDNS: `<service>.<namespace>.svc.cluster.local`,
              or just `<service>` from inside the same namespace.
            - a **label selector**: the Service sends traffic to every Ready Pod whose
              labels match. The current list of Pod IPs is kept in **EndpointSlice**
              objects, which the control plane updates as Pods come and go.

            ```diagram
             client Pod: wget http://web
                  │  CoreDNS: web.services.svc.cluster.local
                  ▼          = 10.96.x.y  (ClusterIP, virtual)
             ┌────────────────────────────────────────────┐
             │ kube-proxy rules on every node: DNAT to    │
             │ one of the IPs in EndpointSlice web        │
             └──────────┬─────────────────────┬───────────┘
                        ▼                     ▼
             ┌ Pod web-… ────────┐ ┌ Pod web-… ────────┐
             │ app=web  Ready    │ │ app=web  Ready    │
             │ 10.244.1.5:80     │ │ 10.244.2.7:80     │
             └───────────────────┘ └───────────────────┘
             The selector app=web decides who is in the slice.
            ```

            The tutor created a Deployment `web` (2 nginx Pods, label `app=web`) in
            namespace `services`.
            """,
        ),
        Quiz(
            title="Predict: the endpoints",
            text="""
            Before the next step: the Deployment `web` runs 2 Pods labelled `app=web`.
            You will create a Service that selects `app=web`. How many addresses will
            its EndpointSlice list?
            """,
            answers=["2", "two"],
            explain="""
            Two: one per Ready Pod the selector matches. Scale the Deployment later and
            the list follows by itself.
            """,
        ),
        Task(
            title="Expose the Deployment",
            text="""
            `kubectl expose` creates a Service that uses the Deployment's selector:

            ```
            kubectl expose deployment web --port=80
            kubectl get service web
            kubectl describe service web
            ```

            The equivalent YAML is short: `kind: Service`, a `selector`, and a list of
            `ports`. Look at it with `kubectl get svc web -o yaml`.
            """,
            check=check_expose,
            solution="kubectl expose deployment web --port=80\nsleep 3",
            hints=["`kubectl expose deployment web --port=80`"],
        ),
        Quiz(
            title="EndpointSlices",
            text="""
            Find which Pod IPs the Service sends traffic to, and compare them with the Pods:

            ```
            kubectl get endpointslices -l kubernetes.io/service-name=web
            kubectl get pods -o wide
            ```

            How many ready endpoints does Service `web` have?
            """,
            answers=endpoint_count,
            hints=["Count the IPs in the ENDPOINTS column."],
            explain="""
            Scale the Deployment and the list follows. A Pod that is not Ready (lesson @n:probes@)
            is taken out of the list, so it gets no traffic. This is the first thing to
            check when "the Service does not work": no endpoints means the selector
            matches no Ready Pods.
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

            Fill in `nodeport.yaml` in your workspace and apply it:

            ```
            !${{EDITOR:-vi}} nodeport.yaml
            kubectl apply -f nodeport.yaml
            ```

            kind nodes are Docker containers whose IPs your host can reach directly:

            ```
            kubectl get nodes -o wide                 # INTERNAL-IP column
            !curl -s http://<node-ip>:{NODE_PORT}/ | head -5
            ```
            """,
            check=check_nodeport,
            solution=f"""
sed -i 's/type: TODO .*/type: NodePort/; s/app: TODO .*/app: web/; s/nodePort: TODO .*/nodePort: {NODE_PORT}/' nodeport.yaml
kubectl apply -f nodeport.yaml
sleep 3
""",
            hints=[
                f"`type: NodePort`, `app: web`, `nodePort: {NODE_PORT}`. Keep the indentation.",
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
             Service web ┄┄selects app=web┄┄▶ Pods (only the Ready ones)
                  │                              │
                  │ EndpointSlice controller writes their IPs into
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
