"""Envoy Gateway, the Gateway API controller that some lessons install, and checks for its objects."""

from __future__ import annotations

from .kube import dig
from .lesson import fail, pod_ready, require

EG_VERSION = "v1.9.3"
EG_URL = f"https://github.com/envoyproxy/gateway/releases/download/{EG_VERSION}/install.yaml"
EG_NS = "envoy-gateway-system"

INSTALL = f"""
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
        # Answer on every node, not only on the one where the proxy runs.
        externalTrafficPolicy: Cluster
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
"""

# Delete the Gateways and HTTPRoutes first: the controller has to be there to clean up after them.
UNINSTALL = f"""
kubectl delete gatewayclass eg --ignore-not-found --timeout=60s 2>/dev/null \\
  || kubectl patch gatewayclass eg --type=merge -p '{{"metadata":{{"finalizers":null}}}}' 2>/dev/null || true
kubectl delete -f {EG_URL} --ignore-not-found --timeout=180s >/dev/null 2>&1 || true
"""


def _cond(obj, ctype):
    return next((c for c in dig(obj, "status.conditions", []) if c["type"] == ctype), None)


def require_gateway(k, ns: str, name: str) -> dict:
    gw = require(k, "gateway", name, what="Gateway")
    if dig(gw, "spec.gatewayClassName") != "eg":
        fail(f"Gateway `{name}` uses class `{dig(gw, 'spec.gatewayClassName')}`; it should use `eg`.")
    listeners = dig(gw, "spec.listeners", [])
    if not any(l.get("protocol") == "HTTP" and l.get("port") == 80 for l in listeners):
        fail(f"Gateway `{name}` needs a listener with `protocol: HTTP` and `port: 80`.")
    c = _cond(gw, "Accepted")
    if not c or c["status"] != "True":
        msg = c.get("message", "") if c else "no status yet; the controller may still be working"
        fail(f"Gateway `{name}` is not accepted by the controller: {msg}")
    pods = k.list("pods", ns=EG_NS, selector=f"gateway.envoyproxy.io/owning-gateway-name={name},"
                                              f"gateway.envoyproxy.io/owning-gateway-namespace={ns}")
    if not pods:
        fail(f"The controller has not started an Envoy proxy for Gateway `{name}` yet. Check again in a few seconds.")
    if not any(pod_ready(p) for p in pods):
        fail(f"The Envoy proxy Pod for Gateway `{name}` is not ready yet (`kubectl get pods -n {EG_NS}`).")
    return gw


def route_ok(k, name: str, gateway: str) -> dict:
    rt = require(k, "httproute", name, what="HTTPRoute")
    if not any(p.get("name") == gateway for p in dig(rt, "spec.parentRefs", [])):
        fail(f"HTTPRoute `{name}` is not attached to Gateway `{gateway}` (`parentRefs`).")
    for ps in dig(rt, "status.parents", []):
        for c in ps.get("conditions", []):
            if c["type"] in ("Accepted", "ResolvedRefs") and c["status"] != "True":
                fail(f"HTTPRoute `{name}`: {c['type']} is False: {c.get('message', '')}")
    if not dig(rt, "status.parents"):
        fail(f"HTTPRoute `{name}` has no status yet; the controller has not processed it. Check again shortly.")
    return rt


def node_address(k, ns: str, name: str) -> str:
    """http://<node-ip>:<node-port> of a Gateway's proxy, reachable from the host."""
    svcs = k.list("services", ns=EG_NS, selector=f"gateway.envoyproxy.io/owning-gateway-name={name},"
                                                 f"gateway.envoyproxy.io/owning-gateway-namespace={ns}")
    port = next((p.get("nodePort") for s in svcs for p in dig(s, "spec.ports", []) if p.get("port") == 80), None)
    nodes = k.list("nodes", ns=None)
    ip = next((a["address"] for a in dig(nodes[0], "status.addresses", []) if a["type"] == "InternalIP"), None)
    if not port or not ip:
        fail(f"The proxy of Gateway `{name}` has no NodePort yet. Check again in a few seconds.")
    return f"http://{ip}:{port}"
