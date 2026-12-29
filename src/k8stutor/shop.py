"""Shared by the lessons that build "the shop": a reference manifest and check helpers."""

from __future__ import annotations

from .kube import dig
from .lesson import container, fail, labels, pod_ready, pods_for, require, require_applied, require_deployment_ready

IMAGE = "nginx:1.27-alpine"

WEB_YAML = """apiVersion: apps/v1
kind: Deployment
metadata:
  name: web
spec:
  replicas: 4
  selector:
    matchLabels:
      app: shop
      tier: web
  strategy:
    rollingUpdate:
      maxSurge: 1
      maxUnavailable: 0
  template:
    metadata:
      labels:
        app: shop
        tier: web
    spec:
      containers:
        - name: nginx
          image: nginx:1.27-alpine
          ports:
            - containerPort: 80
"""


def write_file(name: str, content: str) -> str:
    """Bash that writes a manifest into the workspace."""
    return f"cat > {name} <<'EOF'\n{content.strip()}\nEOF\n"


def require_tier(k, name: str, file: str, replicas: int) -> dict:
    """A ready shop Deployment whose Pods are labelled app=shop, tier=<name>."""
    d = require(k, "deployment", name)
    require_applied(d, file)
    image = container(d)["image"]
    if image != IMAGE:
        fail(f"Deployment `{name}` uses image `{image}`; it should use `{IMAGE}`.")
    got = labels(d["spec"]["template"])
    if got.get("app") != "shop" or got.get("tier") != name:
        fail(f"The Pods of `{name}` get the labels `{got}`; they should have `app=shop` and `tier={name}`. "
             "A selector cannot be changed later: if apply refuses, delete the Deployment first.")
    require_deployment_ready(k, name, replicas=replicas)
    return d


def require_address(k, tier: str, file: str, port: int) -> dict:
    """A Service named like the tier that reaches only that tier's Pods, tested from a shop Pod."""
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
    clients = [p for p in pods_for(k, "app=shop") if pod_ready(p)]
    if not clients:
        fail("No shop Pod is Ready, so there is nothing to test from.")
    url = f"http://{tier}" + (f":{port}" if port != 80 else "")
    rc, out = k.exec(clients[0]["metadata"]["name"], "wget", "-q", "-T", "3", "-O", "-", url)
    if rc != 0:
        fail(f"Service `{tier}` has endpoints, but `{url}` does not answer: {out[-150:]}")
    return svc
