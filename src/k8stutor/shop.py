"""Shared by the lessons that build "the shop": reference manifests, faults and check helpers."""

from __future__ import annotations

from .kube import KubeError, dig
from .lesson import container, fail, labels, pod_ready, pods_for, require, require_applied, require_deployment_ready

IMAGE = "nginx:1.27-alpine"

# ---------------------------------------------------------------- reference manifests


def _indent(text: str, n: int) -> str:
    return "".join(f"{' ' * n}{line}\n" for line in text.splitlines() if line.strip())


def tier_yaml(name: str, replicas: int, container: str = "", pod: str = "", strategy: str = "",
              image: str = IMAGE, port: int = 80) -> str:
    """A shop Deployment. `container` and `pod` are extra YAML for the container and the Pod spec."""
    return f"""apiVersion: apps/v1
kind: Deployment
metadata:
  name: {name}
spec:
  replicas: {replicas}
  selector:
    matchLabels:
      app: shop
      tier: {name}
{_indent(strategy, 2)}  template:
    metadata:
      labels:
        app: shop
        tier: {name}
    spec:
{_indent(pod, 6)}      containers:
        - name: nginx
          image: {image}
          ports:
            - containerPort: {port}
{_indent(container, 10)}"""


def service_yaml(name: str, port: int, target: int = 80) -> str:
    return f"""apiVersion: v1
kind: Service
metadata:
  name: {name}
spec:
  selector:
    app: shop
    tier: {name}
  ports:
    - port: {port}
      targetPort: {target}
"""


def probes_yaml(port: int = 80) -> str:
    return f"""
readinessProbe:
  httpGet:
    path: /
    port: {port}
  periodSeconds: 3
livenessProbe:
  tcpSocket:
    port: {port}
"""


STRATEGY = """
strategy:
  rollingUpdate:
    maxSurge: 1
    maxUnavailable: 0
"""
PAGE_VOLUME = "volumes:\n  - name: page\n    configMap:\n      name: shop-page\n"
PAGE_MOUNT = "volumeMounts:\n  - name: page\n    mountPath: /usr/share/nginx/html\n"
API_ENV = """
envFrom:
  - configMapRef:
      name: api-config
env:
  - name: API_KEY
    valueFrom:
      secretKeyRef:
        name: api-secret
        key: API_KEY
"""

# Part 1 and 2.
WEB_YAML = tier_yaml("web", 4, strategy=STRATEGY)
WEB_SERVICE = service_yaml("web", 80)
API_YAML = tier_yaml("api", 2) + "---\n" + service_yaml("api", 8080)

# Part 3: settings from outside the image, and probes.
CONFIG_YAML = """apiVersion: v1
kind: ConfigMap
metadata:
  name: shop-page
data:
  index.html: |
    <h1>Welcome to the shop</h1>
---
apiVersion: v1
kind: ConfigMap
metadata:
  name: api-config
data:
  CURRENCY: SEK
  LOG_LEVEL: info
"""
WEB_YAML_3 = tier_yaml("web", 4, strategy=STRATEGY, pod=PAGE_VOLUME, container=PAGE_MOUNT + probes_yaml())
API_YAML_3 = tier_yaml("api", 2, container=API_ENV + probes_yaml()) + "---\n" + service_yaml("api", 8080)
API_SECRET = "kubectl create secret generic api-secret --from-literal=API_KEY=k3y-from-the-tutor"


# Part 4: a database, and backups of it.
DB_IMAGE = "postgres:18-alpine"
DB_SECRET = "kubectl create secret generic db-secret --from-literal=POSTGRES_PASSWORD=p4ss-from-the-tutor"
DB_YAML = f"""apiVersion: v1
kind: Service
metadata:
  name: db
spec:
  clusterIP: None
  selector:
    app: shop
    tier: db
  ports:
    - port: 5432
---
apiVersion: apps/v1
kind: StatefulSet
metadata:
  name: db
spec:
  serviceName: db
  replicas: 1
  selector:
    matchLabels:
      app: shop
      tier: db
  template:
    metadata:
      labels:
        app: shop
        tier: db
    spec:
      containers:
        - name: postgres
          image: {DB_IMAGE}
          ports:
            - containerPort: 5432
          env:
            - name: POSTGRES_DB
              value: shop
            - name: POSTGRES_PASSWORD
              valueFrom:
                secretKeyRef:
                  name: db-secret
                  key: POSTGRES_PASSWORD
          readinessProbe:
            exec:
              command: ["pg_isready", "-h", "127.0.0.1", "-U", "postgres"]
            periodSeconds: 5
          volumeMounts:
            - name: data
              mountPath: /var/lib/postgresql
  volumeClaimTemplates:
    - metadata:
        name: data
      spec:
        accessModes: [ReadWriteOnce]
        resources:
          requests:
            storage: 1Gi
"""
# Part 5: apps without root, a front door, and network policies.
SAFE_IMAGE = "nginxinc/nginx-unprivileged:1.27-alpine"
SAFE_POD = """
securityContext:
  runAsNonRoot: true
  seccompProfile:
    type: RuntimeDefault
"""
SAFE_CONTAINER = """
securityContext:
  allowPrivilegeEscalation: false
  capabilities:
    drop: ["ALL"]
"""
WEB_YAML_5 = tier_yaml("web", 4, strategy=STRATEGY, pod=SAFE_POD + PAGE_VOLUME,
                       container=SAFE_CONTAINER + PAGE_MOUNT + probes_yaml(8080), image=SAFE_IMAGE, port=8080)
API_YAML_5 = (tier_yaml("api", 2, pod=SAFE_POD, container=SAFE_CONTAINER + API_ENV + probes_yaml(8080),
                        image=SAFE_IMAGE, port=8080) + "---\n" + service_yaml("api", 8080, 8080))
WEB_SERVICE_5 = service_yaml("web", 80, 8080)


def write_file(name: str, content: str) -> str:
    """Bash that writes a manifest into the workspace."""
    return f"cat > {name} <<'EOF'\n{content.strip()}\nEOF\n"


def ensure(obj: str, file: str, content: str) -> str:
    """Bash for a lesson's setup: apply the learner's file if `obj` is missing (after a reset or
    in a new cluster), and supply the file too if there is none."""
    return f"""
if ! kubectl get {obj} >/dev/null 2>&1; then
  [ -e {file} ] || {write_file(file, content)}
  kubectl apply -f {file} || true
fi
"""


def ensure_secret(name: str, create: str) -> str:
    return f"kubectl get secret {name} >/dev/null 2>&1 || {create}\n"


PART_1 = ensure("deployment web", "web.yaml", WEB_YAML)
PART_2 = ensure("service web", "web-service.yaml", WEB_SERVICE) + ensure("deployment api", "api.yaml", API_YAML)
PART_3 = (
    ensure("configmap shop-page api-config", "config.yaml", CONFIG_YAML)
    + ensure_secret("api-secret", API_SECRET)
    + ensure("deployment web", "web.yaml", WEB_YAML_3)
    + ensure("service web", "web-service.yaml", WEB_SERVICE)
    + ensure("deployment api", "api.yaml", API_YAML_3)
)

PART_4 = (
    ensure_secret("db-secret", DB_SECRET)
    + ensure("service db", "db.yaml", DB_YAML)
    + ensure("statefulset db", "db.yaml", DB_YAML)
)

# ---------------------------------------------------------------- faults

FAULT_KEY = "k8stutor/fault"

# Bash that breaks $tier in one way. `kubectl apply` of the learner's own files has to repair it,
# so each fault only changes fields that those files are certain to set.
FAULTS = {
    "selector": """kubectl patch service "$tier" --type=merge -p '{"spec":{"selector":{"tier":"'"$tier"'-v2"}}}'""",
    # web-service.yaml may leave targetPort out, and apply would not repair that.
    "port": """tier=api
      kubectl patch service api --type=json -p '[{"op":"add","path":"/spec/ports/0/targetPort","value":8000}]'""",
    "pods": """kubectl scale "deployment/$tier" --replicas=0
      kubectl wait --for=delete pod -l "app=shop,tier=$tier" --timeout=60s""",
    "config": """if [ "$tier" = web ]; then cm=shop-page; else cm=api-config; fi
      kubectl delete configmap "$cm"
      kubectl rollout restart "deployment/$tier\"""",
    "route": """tier=web
      kubectl patch httproute shop --type=json -p '[{"op":"replace","path":"/spec/hostnames/0","value":"shop.exmaple.test"}]'""",
    "probe": """kubectl patch deployment "$tier" --type=json -p '[{"op":"replace","path":"/spec/template/spec/containers/0/readinessProbe/httpGet/path","value":"/healthy"}]'""",
}

EXPLAINED = {
    "selector": "The selector of Service `{0}` matched no Pods. The sign: healthy Pods, but no endpoints.",
    "port": "Service `{0}` sent traffic to port 8000, where nothing listens. The sign: healthy Pods and endpoints, but no connection.",
    "pods": "Deployment `{0}` was scaled to 0. The sign: no endpoints, and no Pods with the right labels either.",
    "config": "The ConfigMap that `{0}` needs was gone. The sign: new Pods that never start, and an event that names what is missing.",
    "route": "HTTPRoute `shop` listed the wrong host name. The sign: everything inside the cluster works, but the front door answers 404.",
    "probe": "The readiness probe of `{0}` asked for a page that doesn't exist. The sign: a new Pod that is Running but never Ready.",
}


def break_shop(faults: tuple[str, ...], need: str, again: bool = False) -> str:
    """Bash that breaks one tier in one way and records "<fault> <tier>" on the namespace.
    With `again`, it picks another kind of fault than last time. `need` lists what must exist."""
    cases = "\n".join(f"  {name}) {FAULTS[name]};;" for name in faults)
    last = f"$(kubectl get namespace shop -o jsonpath='{{.metadata.annotations.{FAULT_KEY}}}')" if again else ""
    return f"""
for o in {need}; do
  kubectl get "$o" >/dev/null 2>&1 || {{ echo "$o does not exist yet. Finish the earlier steps of this lesson first, then come back."; exit 1; }}
done
last="{last}"
names=({' '.join(faults)}); name=${{names[$((RANDOM % {len(faults)}))]}}
while [ "$name" = "${{last%% *}}" ]; do name=${{names[$((RANDOM % {len(faults)}))]}}; done
tiers=(web api); tier=${{tiers[$((RANDOM % 2))]}}
case $name in
{cases}
esac
kubectl annotate namespace shop "{FAULT_KEY}=$name $tier" --overwrite
"""


def current_fault(k) -> tuple[str, str]:
    ns = k.get("namespace", "shop", ns=None)
    value = (dig(ns, "metadata.annotations", {}) if ns else {}).get(FAULT_KEY)
    if not value:
        raise KubeError("The tutor has not broken the shop yet. Finish the earlier steps, then open this step again.")
    fault, tier = value.split()
    return fault, tier


def fault_answer(k):
    return [current_fault(k)[0]]


def explain_fault(k) -> str:
    fault, tier = current_fault(k)
    return EXPLAINED[fault].format(tier)


# ---------------------------------------------------------------- checks


def require_tier(k, name: str, file: str, replicas: int, images: tuple[str, ...] = (IMAGE,)) -> dict:
    """A ready shop Deployment whose Pods are labelled app=shop, tier=<name>."""
    d = require(k, "deployment", name)
    require_applied(d, file)
    image = container(d)["image"]
    if image not in images:
        fail(f"Deployment `{name}` uses image `{image}`; it should use `{images[-1]}`.")
    got = labels(d["spec"]["template"])
    if got.get("app") != "shop" or got.get("tier") != name:
        fail(f"The Pods of `{name}` get the labels `{got}`; they should have `app=shop` and `tier={name}`. "
             "A selector cannot be changed later: if apply refuses, delete the Deployment first.")
    require_deployment_ready(k, name, replicas=replicas)
    return d


def require_address(k, tier: str, file: str, port: int) -> str:
    """A Service named like the tier that reaches only that tier's Pods, tested from a web Pod.
    Returns the page it answers with."""
    svc = require(k, "service", tier)
    require_applied(svc, file)
    sel = dig(svc, "spec.selector", {})
    pods = pods_for(k, {"app": "shop", "tier": tier})
    if sel.get("tier") != tier and all((labels(p).get(key) == v) for p in pods for key, v in sel.items()):
        fail(f"Service `{tier}` selects `{sel}`. That matches its Pods, but it would match other shop Pods too.")
    ports = [p.get("port") for p in dig(svc, "spec.ports", [])]
    if port not in ports:
        fail(f"Service `{tier}` listens on port {ports}; clients should reach it on port {port}.")
    ready = 0
    for es in k.list("endpointslices", selector=f"kubernetes.io/service-name={tier}"):
        ready += sum(1 for e in es.get("endpoints") or [] if dig(e, "conditions.ready", False))
    if not ready:
        fail(f"Service `{tier}` has no ready endpoints: it finds no Ready Pods.")
    clients = [p for p in pods_for(k, "app=shop,tier=web") if pod_ready(p)]
    if not clients:
        fail("No web Pod is Ready, so there is nothing to test from.")
    url = f"http://{tier}" + (f":{port}" if port != 80 else "")
    rc, out = k.exec(clients[0]["metadata"]["name"], "wget", "-q", "-T", "3", "-O", "-", url)
    if rc != 0:
        fail(f"Service `{tier}` has endpoints, but `{url}` does not answer: {out[-150:]}")
    return out


def require_probes(d: dict):
    name, c = d["metadata"]["name"], container(d)
    if not dig(c, "readinessProbe.httpGet"):
        fail(f"The container of `{name}` has no `readinessProbe` that asks for a page (`httpGet`).")
    if not c.get("livenessProbe"):
        fail(f"The container of `{name}` has no `livenessProbe`.")
