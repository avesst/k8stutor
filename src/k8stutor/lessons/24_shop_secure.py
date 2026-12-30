import urllib.error
import urllib.request

from k8stutor.gateway import EG_NS, INSTALL, UNINSTALL, node_address, require_gateway, route_ok
from k8stutor.kube import dig
from k8stutor.lesson import (
    Lesson, Page, Quiz, Task, container, fail, labels, not_restricted, pod_ready, pods_for, require,
)
from k8stutor.shop import (
    API_YAML_5, PART_3, PART_4, SAFE_IMAGE, WEB_SERVICE_5, WEB_YAML_5, break_shop, explain_fault, fault_answer,
    require_address, require_probes, require_tier, write_file,
)

HOST = "shop.example.test"
ENFORCE = "pod-security.kubernetes.io/enforce"
FAULTS = ("route", "config", "probe", "selector", "port", "pods")
NEED = "deployment/web deployment/api service/web service/api configmap/shop-page configmap/api-config httproute/shop"
ROLLOUT = "kubectl rollout status deployment/web --timeout=120s\nkubectl rollout status deployment/api --timeout=120s\n"
APPLY_ALL = ("kubectl apply -f config.yaml -f web.yaml -f web-service.yaml -f api.yaml -f front-door.yaml -f policies.yaml\n"
             + ROLLOUT)

FRONT_DOOR = f"""
apiVersion: gateway.networking.k8s.io/v1
kind: Gateway
metadata:
  name: shop
spec:
  gatewayClassName: eg
  listeners:
    - name: http
      protocol: HTTP
      port: 80
---
apiVersion: gateway.networking.k8s.io/v1
kind: HTTPRoute
metadata:
  name: shop
spec:
  parentRefs:
    - name: shop
  hostnames:
    - {HOST}
  rules:
    - backendRefs:
        - name: web
          port: 80
"""


def allow(tier: str, sources: str, port: int) -> str:
    return f"""
---
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: {tier}
spec:
  podSelector:
    matchLabels:
      app: shop
      tier: {tier}
  policyTypes: [Ingress]
  ingress:
    - from:
{sources.strip(chr(10))}
      ports:
        - protocol: TCP
          port: {port}"""


def from_tier(tier: str) -> str:
    return f"""
        - podSelector:
            matchLabels:
              tier: {tier}"""


POLICIES = """
apiVersion: networking.k8s.io/v1
kind: NetworkPolicy
metadata:
  name: default-deny
spec:
  podSelector: {}
  policyTypes: [Ingress]
""".rstrip() + allow("web", f"""
        - namespaceSelector:
            matchLabels:
              kubernetes.io/metadata.name: {EG_NS}""", 8080) + allow("api", from_tier("web"), 8080) + allow(
    "db", from_tier("api") + from_tier("backup"), 5432)


def front_page(k) -> tuple[int, str]:
    """GET the shop's page through the front door, from the host."""
    req = urllib.request.Request(node_address(k, "shop", "shop"), headers={"Host": HOST})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status, r.read(2000).decode(errors="replace")
    except urllib.error.HTTPError as e:
        return e.code, ""
    except OSError as e:
        return 0, str(e)


def check_apps(k):
    """Both apps hardened and healthy. Doesn't depend on who may talk to whom."""
    for name, file, n in (("web", "web.yaml", 4), ("api", "api.yaml", 2)):
        d = require(k, "deployment", name)
        problem = not_restricted(d)
        if problem:
            fail(f"The Pods of `{name}` don't meet the `restricted` standard yet: {problem}.")
        require_probes(d)
        require_tier(k, name, file, n, images=(container(d)["image"],))


def check_hardened(k):
    check_apps(k)
    require_address(k, "web", "web-service.yaml", 80)
    require_address(k, "api", "api.yaml", 8080)
    got = labels(require(k, "namespace", "shop", ns=None)).get(ENFORCE)
    if got not in ("baseline", "restricted"):
        fail(f"Namespace `shop` has {f'`{ENFORCE}={got}`' if got else f'no label `{ENFORCE}`'}; it should be `baseline`.")
    return "Both apps run without root, on the same addresses as before."


def check_front_door(k):
    require_gateway(k, "shop", "shop")
    rt = route_ok(k, "shop", "shop")
    if HOST not in dig(rt, "spec.hostnames", []):
        fail(f"HTTPRoute `shop` is about {dig(rt, 'spec.hostnames', [])}, not about `{HOST}`.")
    status, page = front_page(k)
    if status != 200 or "Welcome to the shop" not in page:
        fail(f"The front door answers with status {status or 'nothing'} for `{HOST}`, not with the shop's page. {page[:120]}")
    return f"`{HOST}` shows the shop, from outside the cluster."


def can_connect(k, pod: str, host: str, port: int) -> bool:
    rc, _ = k.exec(pod, "nc", "-z", "-w", "2", host, str(port), timeout=20)
    return rc == 0


def pod_of(k, tier: str) -> str:
    pods = [p for p in pods_for(k, f"app=shop,tier={tier}") if pod_ready(p)]
    if not pods:
        fail(f"No `{tier}` Pod is Ready.")
    return pods[0]["metadata"]["name"]


def check_policies(k):
    check_front_door(k)
    web, api = pod_of(k, "web"), pod_of(k, "api")
    require(k, "pod", "stranger")
    wanted = [
        (web, "web", "api", 8080, True), (api, "api", "db", 5432, True),
        ("stranger", "stranger", "web", 80, False), ("stranger", "stranger", "api", 8080, False),
        ("stranger", "stranger", "db", 5432, False), (web, "web", "db", 5432, False), (api, "api", "web", 80, False),
    ]
    for pod, who, host, port, want in wanted:
        got = can_connect(k, pod, host, port)
        if got and not want:
            fail(f"`{who}` can reach `{host}:{port}`, but it shouldn't.")
        if want and not got:
            fail(f"`{who}` can't reach `{host}:{port}`, but it should.")
    pod = k.get("pod", "backup-shell")
    if pod and pod_ready(pod):
        rc, _ = k.exec("backup-shell", "pg_isready", "-h", "db", "-t", "3")
        if rc != 0:
            fail("The backup can't reach `db:5432` any more. Tonight's backup would fail.")
    elif not any(dig(s, "podSelector.matchLabels.tier") == "backup" for p in k.list("networkpolicies")
                 for r in dig(p, "spec.ingress", []) for s in r.get("from", [])):
        fail("No policy lets in Pods with the label `tier=backup`. Tonight's backup would fail.")
    return "Everyone reaches what they need, and nothing else."


def check_repaired(k):
    check_apps(k)
    for s in ("web", "api"):
        eps = [e for es in k.list("endpointslices", selector=f"kubernetes.io/service-name={s}") for e in es.get("endpoints") or []]
        if not any(dig(e, "conditions.ready") for e in eps):
            fail(f"Service `{s}` has no ready endpoints.")
    require(k, "configmap", "shop-page")
    require(k, "configmap", "api-config")
    check_policies(k)
    return "The shop works again. " + explain_fault(k)


WORDS = """
            - `route`: the front door doesn't know the shop's host name
            - `selector`: a Service looks for the wrong Pods
            - `port`: a Service sends traffic to a port where nothing listens
            - `pods`: a Deployment has no Pods
            - `config`: a Pod needs a ConfigMap that isn't there
            - `probe`: the readiness probe asks for the wrong thing
"""

LESSON = Lesson(
    title="The shop, part 5: open to the world",
    summary="no root, a front door, and a firewall",
    namespace="shop",
    workdir="shop",
    setup=PART_3 + PART_4 + INSTALL + """
kubectl get pod stranger >/dev/null 2>&1 || kubectl run stranger --image=busybox:1.37 -- sleep infinity
kubectl wait --for=condition=Ready pod/stranger --timeout=120s
""",
    cleanup="kubectl delete httproute,gateway -n shop --all --ignore-not-found --timeout=60s 2>/dev/null || true\n" + UNINSTALL,
    steps=[
        Page(
            title="What the shop needs next",
            text=f"""
            The shop works, but only inside the cluster. Before you let the world in, you make
            sure that someone who breaks into one part doesn't get the rest for free:

            ```diagram
             customer
                │ http://{HOST}
                ▼
             Gateway shop ──▶ web ──▶ api ──▶ db ◀── backup
                              no root  no root
                              nothing else may talk to anything else
            ```

            This part uses the last three lessons: Pod security, network policies and the
            Gateway API. The tutor has installed Envoy Gateway again, with the GatewayClass
            `eg`, and has added a Pod `stranger` that has no business in the shop.
            """,
        ),
        Task(
            title="Goal: nothing runs as root",
            text=f"""
            - `web` and `api` meet the `restricted` standard. Use the image `{SAFE_IMAGE}`.
              It listens on port **8080** instead of 80.
            - The addresses stay the same: `http://web` and `http://api:8080`.
            - The namespace refuses anything that breaks the `baseline` standard. (Not
              `restricted`: the PostgreSQL image starts as root, and only then changes to
              another user.)

            Change your existing files. Before you apply them, go through every place that
            mentions a port.
            """,
            check=check_hardened,
            solution=write_file("web.yaml", WEB_YAML_5) + write_file("web-service.yaml", WEB_SERVICE_5) + write_file("api.yaml", API_YAML_5)
            + f"kubectl label namespace shop {ENFORCE}=baseline --overwrite\nkubectl apply -f web.yaml -f web-service.yaml -f api.yaml\n" + ROLLOUT,
            hints=[
                "`site.yaml` from lesson @n:podsecurity@ has the settings you need. A read-only filesystem isn't demanded here.",
                "The Service keeps its `port`. What has to change is where it sends the traffic.",
                "Don't forget the probes: the kubelet asks the container directly.",
                "The label is `pod-security.kubernetes.io/enforce=baseline`, on the namespace.",
            ],
            timeout=180,
        ),
        Task(
            title="Goal: a front door",
            text=f"""
            Write `front-door.yaml`, so that a customer outside the cluster who asks for
            `{HOST}` gets the shop's page. Call both objects `shop`.

            Test it from your own shell:

            ```
            kubectl get nodes -o wide
            kubectl get svc -n {EG_NS}
            curl -H 'Host: {HOST}' http://<node-ip>:<node-port>/
            ```
            """,
            check=check_front_door,
            solution=write_file("front-door.yaml", FRONT_DOOR) + "kubectl apply -f front-door.yaml",
            hints=[
                "A Gateway and an HTTPRoute, as in lesson @n:ingress@.",
                "The route sends traffic to a Service, so it uses the Service's port, not the container's.",
            ],
            timeout=240,
        ),
        Task(
            title="Goal: only who needs to",
            text=f"""
            Write `policies.yaml`, so that these connections work, and no others within the
            shop:

            | From | To |
            |---|---|
            | the front door | `web` |
            | `web` | `api` |
            | `api` | `db` |
            | the backup (`tier=backup`) | `db` |

            The front door's proxy runs in another namespace, `{EG_NS}`.

            Test with `nc`, which only tries to connect. This one should fail:

            ```
            kubectl exec stranger -- nc -z -w 2 db 5432 && echo open || echo closed
            ```
            """,
            check=check_policies,
            solution=write_file("policies.yaml", POLICIES) + "kubectl apply -f policies.yaml\nsleep 3",
            hints=[
                "Start with a policy that denies everything, then add one for each app that receives traffic: three more.",
                "A policy sees the traffic when it arrives at the Pod. The Service has already changed the port by then, so use the container's port.",
                f"The label of the other namespace is `kubernetes.io/metadata.name={EG_NS}`.",
                "`db` has two sources. Two items under `from` mean \"or\".",
            ],
        ),
        Quiz(
            title="A customer calls",
            setup=break_shop(FAULTS, NEED),
            text=f"""
            Something is wrong with the shop, and there are more places to look now. Follow
            the request from the outside in:

            ```diagram
             front door ──▶ route ──▶ Service ──▶ endpoints ──▶ Pod
            ```

            A warning: your policies make testing harder. `stranger` can't reach anything,
            fault or no fault, so test each address from a Pod that may use it.

            Answer with one word:
            {WORDS}
            """,
            answers=fault_answer,
            hints=[
                "Look at the Pods first: 4 `web` and 2 `api`, all Ready and none left over from a rollout?",
                "Then the endpoints of each Service, and `curl` through the front door.",
                "`kubectl exec deploy/web -- wget -qO- -T 3 http://api:8080` tests the api from where it is allowed.",
            ],
            explain="""
            Next, repair it.
            """,
        ),
        Task(
            title="Repair it",
            text="""
            Bring the shop back to what your files describe.
            """,
            check=check_repaired,
            solution=APPLY_ALL,
            hints=["`kubectl diff -f <file>` shows what differs from a file."],
            timeout=180,
        ),
        Quiz(
            title="And again",
            setup=break_shop(FAULTS, NEED, again=True),
            text=f"""
            Another fault, of another kind. Try it without hints.
            {WORDS}
            """,
            answers=fault_answer,
            hints=["Pods, endpoints, front door. In that order."],
            explain="""
            Repair it in the next step.
            """,
        ),
        Task(
            title="Repair it again",
            text="""
            Bring the shop back once more.
            """,
            check=check_repaired,
            solution=APPLY_ALL,
            hints=["Apply the file that describes the broken object."],
            timeout=180,
        ),
        Page(
            title="How this connects",
            text="""
            Look at your `shop` directory. It describes a complete, small system:

            | File | What it describes |
            |---|---|
            | `web.yaml`, `api.yaml`, `config.yaml` | the apps and their settings |
            | `web-service.yaml`, and part of `api.yaml` | addresses inside |
            | `db.yaml`, `backup.yaml` | the data, and its safety net |
            | `front-door.yaml` | the way in |
            | `policies.yaml` | who may talk to whom |

            What it still can't do: exist twice (a test shop and a real one), or update
            itself. The next section is about that.

            For a real site you would also want TLS. That is a second listener on the Gateway,
            with a certificate from a Secret. Usually cert-manager gets the certificate from
            Let's Encrypt and renews it.
            """,
        ),
        Quiz(
            title="Recall: refused or silent",
            text="""
            A connection between two Pods doesn't fail at once, but hangs until it times out.
            Which kind of object do you suspect first?
            """,
            answers=["networkpolicy", "network policy", "a networkpolicy", "networkpolicies", "netpol", "policy"],
            explain="""
            A NetworkPolicy: it drops packets without an answer. A wrong port on a Pod that
            you may reach answers at once with "connection refused".
            """,
        ),
        Quiz(
            title="Recall: which port",
            text="""
            Service `web` has `port: 80` and `targetPort: 8080`. You write a NetworkPolicy that
            lets clients reach the web Pods. Which port number goes in it?
            """,
            answers=["8080"],
            explain="""
            8080. The policy is applied at the Pod, after the Service has translated the
            address and the port.
            """,
        ),
    ],
)
