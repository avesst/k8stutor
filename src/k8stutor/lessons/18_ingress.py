from k8stutor.kube import dig
from k8stutor.lesson import Lesson, Page, Quiz, Task, fail, pod_ready, require

NS = "ingress"
EG_VERSION = "v1.9.3"
EG_URL = f"https://github.com/envoyproxy/gateway/releases/download/{EG_VERSION}/install.yaml"
EG_NS = "envoy-gateway-system"


def cond(obj, ctype):
    for c in dig(obj, "status.conditions", []):
        if c["type"] == ctype:
            return c
    return None


def gateway_class_controller(k):
    gc = k.get("gatewayclass", "eg", ns=None)
    return [dig(gc, "spec.controllerName")] if gc else []


def check_gateway(k):
    gw = require(k, "gateway", "web", what="Gateway")
    if dig(gw, "spec.gatewayClassName") != "eg":
        fail(f"Gateway `web` uses class `{dig(gw, 'spec.gatewayClassName')}`; it should use `eg`.")
    listeners = dig(gw, "spec.listeners", [])
    if not any(l.get("protocol") == "HTTP" and l.get("port") == 80 for l in listeners):
        fail("Gateway `web` needs a listener with `protocol: HTTP` and `port: 80`.")
    c = cond(gw, "Accepted")
    if not c or c["status"] != "True":
        msg = c.get("message", "") if c else "no status yet; the controller may still be working"
        fail(f"Gateway `web` is not accepted by the controller: {msg}")
    pods = k.list("pods", ns=EG_NS, selector=f"gateway.envoyproxy.io/owning-gateway-name=web,"
                                              f"gateway.envoyproxy.io/owning-gateway-namespace={NS}")
    if not pods:
        fail("The controller has not started an Envoy proxy for Gateway `web` yet. Check again in a few seconds.")
    if not any(pod_ready(p) for p in pods):
        fail(f"The Envoy proxy Pod for Gateway `web` is not ready yet (`kubectl get pods -n {EG_NS}`).")
    return "Gateway `web` is accepted, and an Envoy proxy is running for it."


def route_ok(k, name):
    rt = require(k, "httproute", name, what="HTTPRoute")
    parents = dig(rt, "spec.parentRefs", [])
    if not any(p.get("name") == "web" for p in parents):
        fail(f"HTTPRoute `{name}` is not attached to Gateway `web` (`parentRefs`).")
    for ps in dig(rt, "status.parents", []):
        for c in ps.get("conditions", []):
            if c["type"] in ("Accepted", "ResolvedRefs") and c["status"] != "True":
                fail(f"HTTPRoute `{name}`: {c['type']} is False: {c.get('message', '')}")
    if not dig(rt, "status.parents"):
        fail(f"HTTPRoute `{name}` has no status yet; the controller has not processed it. Check again shortly.")
    return rt


def check_route(k):
    rt = route_ok(k, "shop")
    if "shop.example.test" not in dig(rt, "spec.hostnames", []):
        fail("HTTPRoute `shop` should list `shop.example.test` under `hostnames`.")
    backends = [b for r in dig(rt, "spec.rules", []) for b in r.get("backendRefs", [])]
    if not any(b.get("name") == "blue" and b.get("port") == 80 for b in backends):
        fail("HTTPRoute `shop` should send traffic to Service `blue` on port 80.")
    return "HTTPRoute `shop` is accepted and sends shop.example.test to `blue`."


def check_canary(k):
    rt = route_ok(k, "shop")
    weights = {b.get("name"): b.get("weight", 1) for r in dig(rt, "spec.rules", []) for b in r.get("backendRefs", [])}
    if "green" not in weights:
        fail("HTTPRoute `shop` does not send anything to `green` yet. Add a second backendRef.")
    if weights.get("blue") != 80 or weights.get("green") != 20:
        fail(f"Weights are {weights}; set blue to 80 and green to 20.")
    return "80% of requests go to blue and 20% to green."


def backend(color):
    return f"""
apiVersion: apps/v1
kind: Deployment
metadata:
  name: {color}
spec:
  selector:
    matchLabels: {{app: {color}}}
  template:
    metadata:
      labels: {{app: {color}}}
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          command: ["sh", "-c", "echo hello from {color} > /usr/share/nginx/html/index.html && exec nginx -g 'daemon off;'"]
          ports: [{{containerPort: 80}}]
---
apiVersion: v1
kind: Service
metadata:
  name: {color}
spec:
  selector: {{app: {color}}}
  ports: [{{port: 80}}]
"""


SETUP = f"""
echo "Installing Envoy Gateway {EG_VERSION} (a Gateway API controller)..."
kubectl apply --server-side --force-conflicts -f {EG_URL} >/dev/null
kubectl wait --for=condition=Available -n {EG_NS} deployment/envoy-gateway --timeout=240s
kubectl apply -f - <<'EOF'
# Tell Envoy Gateway to expose proxies as NodePort Services:
# kind has no cloud load balancer to hand out external IPs.
apiVersion: gateway.envoyproxy.io/v1alpha1
kind: EnvoyProxy
metadata:
  name: nodeport
  namespace: {EG_NS}
spec:
  provider:
    type: Kubernetes
    kubernetes:
      envoyService:
        type: NodePort
---
apiVersion: gateway.networking.k8s.io/v1
kind: GatewayClass
metadata:
  name: eg
spec:
  controllerName: gateway.envoyproxy.io/gatewayclass-controller
  parametersRef:
    group: gateway.envoyproxy.io
    kind: EnvoyProxy
    name: nodeport
    namespace: {EG_NS}
EOF
kubectl apply -n {NS} -f - <<'EOF'
{backend("blue")}
---
{backend("green")}
EOF
kubectl rollout status -n {NS} deployment/blue --timeout=120s
kubectl rollout status -n {NS} deployment/green --timeout=120s
"""

CLEANUP = f"""
kubectl delete httproute,gateway -n {NS} --all --ignore-not-found --timeout=60s 2>/dev/null || true
kubectl delete gatewayclass eg --ignore-not-found --timeout=60s 2>/dev/null \\
  || kubectl patch gatewayclass eg --type=merge -p '{{"metadata":{{"finalizers":null}}}}' 2>/dev/null || true
kubectl delete -f {EG_URL} --ignore-not-found --timeout=180s >/dev/null 2>&1 || true
"""

GATEWAY_YAML = """
# A Gateway: one entry point (an Envoy proxy) with one HTTP listener.
# Fill in the TODOs, then: kubectl apply -f gateway.yaml
apiVersion: gateway.networking.k8s.io/v1
kind: Gateway
metadata:
  name: web
spec:
  gatewayClassName: TODO     # which GatewayClass? see: kubectl get gatewayclass
  listeners:
    - name: http
      protocol: HTTP
      port: TODO             # plain HTTP port
"""

ROUTE_YAML = """
# An HTTPRoute: requests for shop.example.test go to Service blue.
# Fill in the TODOs, then: kubectl apply -f route.yaml
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: shop
spec:
  parentRefs:
    - name: TODO             # the Gateway to attach to
  hostnames:
    - shop.example.test
  rules:
    - backendRefs:
        - name: TODO         # the Service to send traffic to
          port: 80
"""

INGRESS_EXAMPLE = """
            ```
            apiVersion: networking.k8s.io/v1
            kind: Ingress
            metadata:
              name: shop
            spec:
              ingressClassName: some-controller
              rules:
                - host: shop.example.test
                  http:
                    paths:
                      - path: /
                        pathType: Prefix
                        backend:
                          service: {name: blue, port: {number: 80}}
            ```
"""

CURL_HELP = f"""
            ```
            kubectl get nodes -o wide                 # INTERNAL-IP of any node
            kubectl get svc -n {EG_NS}                # the envoy-{NS}-web-... Service; 80:<NodePort>
            !curl -H 'Host: shop.example.test' http://<node-ip>:<node-port>/
            ```
"""

LESSON = Lesson(
    title="Getting traffic in: Ingress and Gateway API",
    summary="HTTP routing from outside the cluster",
    namespace=NS,
    setup=SETUP,
    cleanup=CLEANUP,
    files={"gateway.yaml": GATEWAY_YAML, "route.yaml": ROUTE_YAML},
    steps=[
        Page(
            title="From Services to HTTP routing",
            text=f"""
            A ClusterIP Service (lesson @n:services@) is reachable only inside the cluster. A
            NodePort or LoadBalancer Service opens one TCP port per application. That
            is layer 4: it knows nothing about hostnames or URL paths.

            For HTTP you usually want one entry point that routes by host and path, a
            **reverse proxy**, like an nginx or HAProxy front end with virtual hosts.
            Kubernetes models this declaratively, and a **controller** turns your
            objects into proxy configuration.

            The classic API for this is **Ingress**:
            {INGRESS_EXAMPLE}
            Ingress is simple but limited. Anything beyond host and path matching
            (header matching, traffic splits, TLS passthrough) ended up in
            controller-specific annotations. The most popular controller,
            ingress-nginx, was retired in March 2026, and you should not start new
            setups with it.

            Its successor is the **Gateway API**, which splits the job by role:

            - **GatewayClass**: which controller implements gateways (set up by the
              infrastructure provider).
            - **Gateway**: an actual entry point with listeners (ports, protocols, TLS),
              owned by the cluster operator.
            - **HTTPRoute**: routing rules from host/path to Services, owned by the
              application team and attached to a Gateway.

            ```diagram
            curl -H 'Host: shop.example.test' http://node:port/
               │
               ▼
            Gateway web, listener :80        GatewayClass eg
              served by Envoy proxy Pods ◀── configured by the
              behind a NodePort Service      Envoy Gateway controller
               │
               ▼
            HTTPRoute shop: host shop.example.test
               │
               ▼
            Service blue ──▶ blue Pods
            ```

            The tutor has just installed **Envoy Gateway** {EG_VERSION}, one
            implementation of the Gateway API, plus a GatewayClass `eg`. It also
            deployed two small web apps in this namespace, `blue` and `green`, each with
            its own Service.
            """,
        ),
        Quiz(
            title="Who implements it?",
            text="""
            The Gateway API is just a set of CRDs (custom resource types added to the
            API). Some controller has to act on them.

            ```
            kubectl get gatewayclass
            kubectl get crd | grep gateway.networking
            ```

            What is the CONTROLLER name of the GatewayClass `eg`?
            """,
            answers=gateway_class_controller,
            hints=["`kubectl get gatewayclass eg` shows the CONTROLLER column."],
            explain=f"""
            Several implementations exist: Envoy Gateway, Istio, Cilium, Traefik, NGINX
            Gateway Fabric, cloud load balancers and more. Your Gateway and HTTPRoute
            YAML stays the same; only the GatewayClass changes. The controller itself is
            an ordinary Deployment: `kubectl get pods -n {EG_NS}`.
            """,
        ),
        Task(
            title="Create a Gateway",
            text=f"""
            Fill in `gateway.yaml` (class `eg`, HTTP on port 80) and apply it:

            ```
            !${{EDITOR:-vi}} gateway.yaml
            kubectl apply -f gateway.yaml
            kubectl get gateway web
            kubectl get pods,svc -n {EG_NS}
            ```

            Watch the controller react: for each Gateway, it starts an Envoy proxy
            Deployment and a Service in `{EG_NS}`. That is a reconciliation loop
            (lesson @n:bigpicture@) at work.
            """,
            check=check_gateway,
            timeout=180,
            solution="""
sed -i 's/gatewayClassName: TODO .*/gatewayClassName: eg/; s/port: TODO .*/port: 80/' gateway.yaml
kubectl apply -f gateway.yaml
""",
            hints=[
                "`gatewayClassName: eg` and `port: 80`.",
                "If the Gateway is not accepted, `kubectl describe gateway web` shows the conditions and their messages.",
            ],
        ),
        Task(
            title="Route a hostname",
            text="""
            A Gateway on its own routes nothing. Fill in `route.yaml` so that requests
            for `shop.example.test` go to Service `blue`, and attach the route to
            Gateway `web`:

            ```
            kubectl apply -f route.yaml
            kubectl describe httproute shop
            ```

            In the status, look at the `Conditions`. Each one spans several lines, with
            its name in `Type`, below its `Status`:

            ```
            Status:  True
            Type:    Accepted
            ```

            `Status` should be `True` for both `Accepted` (the Gateway took the route)
            and `ResolvedRefs` (the backend Service exists).
            """,
            check=check_route,
            timeout=120,
            solution="""
sed -i '0,/- name: TODO/s//- name: web/; 0,/- name: TODO/s//- name: blue/' route.yaml
kubectl apply -f route.yaml
""",
            hints=[
                "`parentRefs` gets `- name: web`; `backendRefs` gets `- name: blue`.",
            ],
        ),
        Quiz(
            title="Call it from your shell",
            text=f"""
            The Envoy proxy listens on a NodePort. kind nodes are Docker containers whose
            IP addresses your host can reach directly, so you can curl from your own
            shell. Envoy picks the route by the `Host` header, so send it explicitly:
            {CURL_HELP}
            What does the response say?
            """,
            answers=["hello from blue"],
            hints=[
                "The NodePort is the number after `80:` in the PORT(S) column of the envoy Service.",
                "Without `-H 'Host: shop.example.test'`, Envoy finds no matching route and returns 404.",
            ],
            explain="""
            In a cloud cluster, that Service would be of type LoadBalancer, and DNS for
            `shop.example.test` would point at the load balancer's address. The tutor
            configured NodePort because kind has no cloud load balancer.
            """,
        ),
        Task(
            title="Canary: split the traffic",
            text=f"""
            HTTPRoute can split traffic by weight. Ingress could not do this without
            controller-specific annotations. Send 80% of `shop.example.test` to `blue`
            and 20% to `green`:

            ```
                - backendRefs:
                    - name: blue
                      port: 80
                      weight: 80
                    - name: green
                      port: 80
                      weight: 20
            ```

            ```diagram
                                 ┌─ weight 80 ─▶ Service blue
            HTTPRoute shop ──────┤
                                 └─ weight 20 ─▶ Service green

            20 requests: about 16 answer blue, about 4 green
            ```

            Edit `route.yaml`, apply it, and fire some requests:

            ```
            !for i in $(seq 20); do curl -s -H 'Host: shop.example.test' http://<node-ip>:<node-port>/; done | sort | uniq -c
            ```

            Combined with lesson @n:rollouts@, this is how progressive delivery tools roll out a
            new version step by step.
            """,
            check=check_canary,
            solution="""
cat > route.yaml <<'EOF'
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: shop
spec:
  parentRefs:
    - name: web
  hostnames:
    - shop.example.test
  rules:
    - backendRefs:
        - name: blue
          port: 80
          weight: 80
        - name: green
          port: 80
          weight: 20
EOF
kubectl apply -f route.yaml
""",
            hints=[
                "Both entries go in the same `backendRefs` list, each with its own `weight`.",
            ],
        ),
        Page(
            title="Recap",
            text=f"""
            - Services give you stable addresses inside the cluster; ingress gets HTTP
              traffic **into** the cluster and routes it.
            - **Ingress** is the old, simple API and is still widespread, so you will
              read plenty of it. **Gateway API** is the current one, with roles
              (GatewayClass, Gateway, Route), richer matching, and traffic splitting.
            - Both are only objects; a controller does the work. No controller, no
              traffic.
            - TLS is configured on the Gateway listener (`protocol: HTTPS` with a
              certificate Secret), often with cert-manager filling in the Secret.

            The tutor uninstalls Envoy Gateway (including its CRDs and the
            `{EG_NS}` namespace) when you leave or reset this lesson.
            """,
        ),
        Page(
            title="How this connects",
            text="""
            The Gateway API adds a few **refers to** links in front of the Service
            chain from lesson @n:services@, and one more controller:

            ```diagram
             HTTPRoute ──parentRefs──▶ Gateway ──gatewayClassName──▶ GatewayClass eg
                 │                        ▲
                 └──backendRefs──▶ Service ┄┄selects┄┄▶ Pods
                                          │
             Envoy Gateway controller watches them all ──▶ creates an Envoy Deployment
                                                            + Service, and configures it
            ```

            Traffic then flows: client → NodePort → Envoy Pods → Service → Pod. The
            controller is the same idea as in lesson @n:bigpicture@, installed by you instead of
            built in.
            """,
        ),
        Quiz(
            title="Recall: the backend",
            text="""
            An HTTPRoute sends traffic to which kind of object?
            """,
            answers=["service", "services", "a service"],
            explain="""
            A Service, through `backendRefs`. The Service then selects the Pods as
            usual.
            """,
        ),
        Quiz(
            title="Recall: the controller",
            text="""
            What reads Gateways and HTTPRoutes and configures the proxy? (the kind of
            program)
            """,
            answers=["controller", "a controller", "the controller", "gateway controller", "envoy gateway", "the gateway controller", "envoy gateway controller"],
            explain="""
            A controller: Envoy Gateway in this cluster. Without one installed, Gateway
            objects are just records.
            """,
        ),
    ],
)
