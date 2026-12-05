"""The links of one Pod: what owns it, what selects it, and what it refers to.

fetch() reads everything needed for one namespace; chain() renders the three
kinds of link (the same ones the concept map uses) for a single Pod, marking
targets that do not exist.
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field

from rich.text import Text

from .kube import CONTEXT, env
from .live import pod_status

KINDS = ("pods,replicasets,deployments,statefulsets,daemonsets,jobs,cronjobs,services,"
         "endpointslices,persistentvolumeclaims,networkpolicies")
# Only names are needed for these, so their contents (Secret data) are never read.
NAMED = "configmaps,secrets,serviceaccounts"

OWNS, SELECTS, REFERS = "bold yellow", "bold magenta", "bold blue"


@dataclass
class Objects:
    namespace: str
    items: list[dict] = field(default_factory=list)
    names: set[str] = field(default_factory=set)
    pvs: dict[str, dict] = field(default_factory=dict)
    error: str | None = None

    def of(self, kind: str) -> list[dict]:
        return [o for o in self.items if o.get("kind") == kind]

    def get(self, kind: str, name: str) -> dict | None:
        return next((o for o in self.of(kind) if o["metadata"]["name"] == name), None)

    def pods(self) -> list[dict]:
        return sorted(self.of("Pod"), key=lambda p: p["metadata"]["name"])


async def _kubectl(*args: str) -> str:
    proc = await asyncio.create_subprocess_exec(
        "kubectl", "--context", CONTEXT, *args,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env(),
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=10)
    if proc.returncode != 0:
        raise RuntimeError(err.decode().strip().splitlines()[-1] if err.strip() else "kubectl failed")
    return out.decode()


async def fetch(namespace: str) -> Objects:
    objs = Objects(namespace)
    try:
        items, names, pvs = await asyncio.gather(
            _kubectl("get", KINDS, "-n", namespace, "-o", "json"),
            _kubectl("get", NAMED, "-n", namespace, "-o", "name"),
            _kubectl("get", "persistentvolumes", "-o", "json"),
        )
        objs.items = json.loads(items).get("items", [])
        objs.names = set(names.split())  # "configmap/x", "secret/y", ...
        objs.pvs = {pv["metadata"]["name"]: pv for pv in json.loads(pvs).get("items", [])}
    except (RuntimeError, asyncio.TimeoutError, json.JSONDecodeError) as e:
        objs.error = str(e) or "timed out"
    return objs


# ---------------------------------------------------------------- selectors


def matches(selector: dict | None, labels: dict) -> bool:
    """A label selector in either form: a plain map (Service) or matchLabels/matchExpressions."""
    if selector is None:
        return False
    if "matchLabels" not in selector and "matchExpressions" not in selector:
        return bool(selector) and all(labels.get(k) == v for k, v in selector.items())
    if any(labels.get(k) != v for k, v in (selector.get("matchLabels") or {}).items()):
        return False
    for e in selector.get("matchExpressions") or []:
        key, op, values = e.get("key"), e.get("operator"), e.get("values") or []
        if op == "In" and labels.get(key) not in values:
            return False
        if op == "NotIn" and key in labels and labels[key] in values:
            return False
        if op == "Exists" and key not in labels:
            return False
        if op == "DoesNotExist" and key in labels:
            return False
    return True


def show_selector(selector: dict | None) -> str:
    if not selector:
        return "(every Pod)"
    if "matchLabels" not in selector and "matchExpressions" not in selector:
        return ",".join(f"{k}={v}" for k, v in selector.items())
    parts = [f"{k}={v}" for k, v in (selector.get("matchLabels") or {}).items()]
    for e in selector.get("matchExpressions") or []:
        vals = ",".join(e.get("values") or [])
        parts.append(f"{e.get('key')} {e.get('operator')} ({vals})" if vals else f"{e.get('operator')} {e.get('key')}")
    return ",".join(parts) or "(every Pod)"


# ---------------------------------------------------------------- the chain


def _owners(obj: dict, objs: Objects) -> list[tuple[str, str, bool]]:
    """(kind, name, exists) from the direct owner upwards."""
    out = []
    seen = set()
    cur = obj
    while True:
        refs = [r for r in cur["metadata"].get("ownerReferences", []) if r.get("controller", True)]
        if not refs:
            return out
        r = refs[0]
        key = (r["kind"], r["name"])
        if key in seen:
            return out
        seen.add(key)
        parent = objs.get(r["kind"], r["name"])
        out.append((r["kind"], r["name"], parent is not None))
        if parent is None:
            return out
        cur = parent


def _references(pod: dict) -> list[tuple[str, str, str]]:
    """(kind, name, how) for everything the Pod names."""
    spec = pod.get("spec", {})
    refs = []
    for c in spec.get("initContainers", []) + spec.get("containers", []):
        for e in c.get("env", []):
            vf = e.get("valueFrom", {})
            if "configMapKeyRef" in vf:
                refs.append(("ConfigMap", vf["configMapKeyRef"]["name"], f"env {e['name']}"))
            if "secretKeyRef" in vf:
                refs.append(("Secret", vf["secretKeyRef"]["name"], f"env {e['name']}"))
        for ef in c.get("envFrom", []):
            if "configMapRef" in ef:
                refs.append(("ConfigMap", ef["configMapRef"]["name"], "envFrom"))
            if "secretRef" in ef:
                refs.append(("Secret", ef["secretRef"]["name"], "envFrom"))
    for v in spec.get("volumes", []):
        if "configMap" in v:
            refs.append(("ConfigMap", v["configMap"]["name"], f"volume {v['name']}"))
        if "secret" in v:
            refs.append(("Secret", v["secret"]["secretName"], f"volume {v['name']}"))
        if "persistentVolumeClaim" in v:
            refs.append(("PersistentVolumeClaim", v["persistentVolumeClaim"]["claimName"], f"volume {v['name']}"))
        for src in (v.get("projected") or {}).get("sources", []):
            if "configMap" in src:
                refs.append(("ConfigMap", src["configMap"]["name"], f"volume {v['name']}"))
            if "secret" in src:
                refs.append(("Secret", src["secret"]["name"], f"volume {v['name']}"))
    # The automatic API token volume projects the kube-root-ca.crt ConfigMap into every Pod.
    refs = [r for r in refs if not (r[0] == "ConfigMap" and r[1] == "kube-root-ca.crt")]
    return list(dict.fromkeys(refs))


def _in_slice(pod: dict, service: str, objs: Objects) -> bool | None:
    """True if the Pod is a ready endpoint of the Service, False if listed but not ready, None if absent."""
    name = pod["metadata"]["name"]
    for sl in objs.of("EndpointSlice"):
        if sl["metadata"].get("labels", {}).get("kubernetes.io/service-name") != service:
            continue
        for e in sl.get("endpoints") or []:
            if (e.get("targetRef") or {}).get("name") == name:
                return bool(e.get("conditions", {}).get("ready"))
    return None


def _head(t: Text, title: str, arrow: str, style: str, note: str):
    t.append("\n")
    t.append(title, style="bold")
    t.append(f"  {arrow} ", style=style)
    t.append(note + "\n", style="dim")


def chain(pod: dict, objs: Objects) -> Text:
    name = pod["metadata"]["name"]
    labels = pod["metadata"].get("labels", {})
    sym, style, status = pod_status(pod)
    t = Text()
    t.append("Pod ", style="bold")
    t.append(name, style="bold cyan")
    t.append(f"  {sym} {status}\n", style=style)
    t.append("labels: ", style="dim")
    t.append((", ".join(f"{k}={v}" for k, v in labels.items()) or "(none)") + "\n")

    _head(t, "OWNED BY", "━━▶", OWNS, "delete the owner and this Pod goes too")
    owners = _owners(pod, objs)
    static = bool(owners) and owners[0][0] == "Node"
    if static:
        t.append(f"  Node {owners[0][1]}")
        t.append(": a static Pod, run by that node's kubelet from a manifest file\n", style="dim")
    elif not owners:
        t.append("  nothing", style="yellow")
        t.append(": no controller recreates this Pod if it is deleted\n", style="dim")
    else:
        line = Text("  ")
        for kind, oname, exists in reversed(owners):
            line.append(f"{kind} {oname}", style="" if exists else "red")
            line.append(" ━━▶ ", style=OWNS)
        line.append("this Pod")
        t.append_text(line)
        t.append("\n")

    _head(t, "SELECTED BY", "┄┄▶", SELECTS, "label searches that currently match this Pod")
    found = False
    for kind in ("ReplicaSet", "StatefulSet", "DaemonSet", "Job"):
        for o in objs.of(kind):
            sel = o.get("spec", {}).get("selector")
            if matches(sel, labels):
                found = True
                t.append(f"  {kind} {o['metadata']['name']}", style="")
                t.append(f"  {show_selector(sel)}  ", style="dim")
                t.append("counts this Pod\n", style="dim")
    for s in objs.of("Service"):
        sel = s.get("spec", {}).get("selector")
        if matches(sel, labels):
            found = True
            sname = s["metadata"]["name"]
            t.append(f"  Service {sname}")
            t.append(f"  {show_selector(sel)}  ", style="dim")
            ready = _in_slice(pod, sname, objs)
            if ready:
                t.append("gets traffic (Ready in its EndpointSlice)\n", style="green")
            elif ready is False:
                t.append("no traffic: listed but not Ready\n", style="yellow")
            else:
                t.append("no traffic: not in its EndpointSlice\n", style="yellow")
    for np in objs.of("NetworkPolicy"):
        sel = np.get("spec", {}).get("podSelector")
        if sel == {} or matches(sel, labels):
            found = True
            t.append(f"  NetworkPolicy {np['metadata']['name']}")
            t.append(f"  {show_selector(sel)}  ", style="dim")
            t.append("limits traffic to this Pod\n", style="dim")
    if not found:
        t.append("  nothing", style="yellow")
        t.append(": no Service sends it traffic, no controller counts it\n", style="dim")

    _head(t, "REFERS TO", "──▶", REFERS, "objects this Pod names")
    node = pod.get("spec", {}).get("nodeName")
    if node:
        t.append(f"  Node {node}")
        t.append("  set by the kubelet (static Pod)\n" if static else "  written by the scheduler\n", style="dim")
    else:
        t.append("  Node: none yet", style="yellow")
        t.append("  the scheduler has not placed it\n", style="dim")
    sa = pod.get("spec", {}).get("serviceAccountName") or "default"
    t.append(f"  ServiceAccount {sa}", style="" if f"serviceaccount/{sa}" in objs.names else "red")
    t.append("  its identity towards the API\n", style="dim")
    for kind, rname, how in _references(pod):
        if kind == "PersistentVolumeClaim":
            pvc = objs.get(kind, rname)
            t.append(f"  {kind} {rname}", style="" if pvc else "red")
            t.append(f"  {how}", style="dim")
            if not pvc:
                t.append("  missing\n", style="red")
                continue
            vol = pvc.get("spec", {}).get("volumeName")
            if vol:
                t.append(" ──▶ ", style=REFERS)
                t.append(f"PersistentVolume {vol}")
                sc = objs.pvs.get(vol, {}).get("spec", {}).get("storageClassName")
                t.append(f"  ({sc})\n" if sc else "\n", style="dim")
            else:
                t.append(f"  {pvc.get('status', {}).get('phase', 'Pending')}, no volume yet\n", style="yellow")
            continue
        exists = f"{kind.lower()}/{rname}" in objs.names
        t.append(f"  {kind} {rname}", style="" if exists else "red")
        t.append(f"  {how}", style="dim")
        t.append("\n" if exists else "  missing: the kubelet cannot start the container\n",
                 style="red" if not exists else "")
    return t
