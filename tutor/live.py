"""Live picture of the cluster: nodes with their Pods, plus a workload summary.

fetch() is async (two concurrent kubectl calls); render() turns a snapshot into
Rich renderables. Changes between snapshots are kept as a short event list so
the learner sees Pods appear, disappear and fail.
"""

from __future__ import annotations

import asyncio
import json
import time
from dataclasses import dataclass, field

from rich.console import Group
from rich.panel import Panel
from rich.text import Text

from .kube import CONTEXT, env

KINDS = "pods,deployments,statefulsets,daemonsets,jobs,cronjobs,services,endpointslices,persistentvolumeclaims"
FAILING = {
    "CrashLoopBackOff", "ImagePullBackOff", "ErrImagePull", "CreateContainerConfigError",
    "InvalidImageName", "RunContainerError", "CreateContainerError", "OOMKilled", "Error",
}


@dataclass
class Snapshot:
    namespace: str
    nodes: list[dict] = field(default_factory=list)
    objects: list[dict] = field(default_factory=list)
    error: str | None = None

    def of(self, kind: str) -> list[dict]:
        return [o for o in self.objects if o.get("kind") == kind]


async def _kubectl_json(*args: str) -> dict:
    proc = await asyncio.create_subprocess_exec(
        "kubectl", "--context", CONTEXT, *args, "-o", "json",
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE, env=env(),
    )
    out, err = await asyncio.wait_for(proc.communicate(), timeout=10)
    if proc.returncode != 0:
        raise RuntimeError(err.decode().strip().splitlines()[-1] if err.strip() else "kubectl failed")
    return json.loads(out)


async def fetch(namespace: str) -> Snapshot:
    snap = Snapshot(namespace)
    try:
        nodes, objs = await asyncio.gather(
            _kubectl_json("get", "nodes"),
            _kubectl_json("get", KINDS, "-n", namespace),
        )
        snap.nodes = nodes.get("items", [])
        snap.objects = objs.get("items", [])
    except (RuntimeError, asyncio.TimeoutError, json.JSONDecodeError) as e:
        msg = str(e) or "timed out"
        if "refused" in msg or "does not exist" in msg or "localhost:8080" in msg:
            msg = "Cannot reach the cluster. Create it from the dashboard (d, then u)."
        snap.error = msg
    return snap


# ---------------------------------------------------------------- pod status


def pod_status(pod: dict) -> tuple[str, str, str]:
    """(symbol, style, short status text), close to the STATUS column of kubectl get pods."""
    st = pod.get("status", {})
    if pod["metadata"].get("deletionTimestamp"):
        return "◌", "yellow", "Terminating"
    phase = st.get("phase", "Unknown")
    if phase == "Succeeded":
        return "✔", "dim", "Completed"
    statuses = st.get("initContainerStatuses", []) + st.get("containerStatuses", [])
    for cs in statuses:
        w = cs.get("state", {}).get("waiting")
        if w:
            reason = w.get("reason", "Waiting")
            return ("✖", "red", reason) if reason in FAILING else ("◐", "yellow", reason)
        t = cs.get("state", {}).get("terminated")
        if t and phase != "Succeeded" and t.get("reason") != "Completed":
            return "✖", "red", t.get("reason") or f"Exit {t.get('exitCode')}"
    if phase == "Failed":
        return "✖", "red", st.get("reason") or "Failed"
    if phase == "Pending":
        for c in st.get("conditions", []):
            if c.get("type") == "PodScheduled" and c.get("status") == "False":
                return "◐", "yellow", "Unschedulable"
        return "◐", "yellow", "Pending"
    ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in st.get("conditions", []))
    if phase == "Running":
        return ("●", "green", "Running") if ready else ("◐", "yellow", "NotReady")
    return "◐", "yellow", phase


def restarts(pod: dict) -> tuple[int, str]:
    n, last = 0, ""
    for cs in pod.get("status", {}).get("containerStatuses", []):
        n += cs.get("restartCount", 0)
        r = cs.get("lastState", {}).get("terminated", {}).get("reason")
        if r:
            last = r
    return n, last


# ---------------------------------------------------------------- change tracking


class Tracker:
    """Remembers the previous snapshot and records what changed."""

    def __init__(self):
        self.prev: dict[str, str] | None = None
        self.namespace = ""
        self.events: list[tuple[float, str, str]] = []

    def update(self, snap: Snapshot):
        if snap.error:
            return
        if snap.namespace != self.namespace:
            self.prev, self.namespace, self.events = None, snap.namespace, []
        cur = {p["metadata"]["name"]: pod_status(p)[2] for p in snap.of("Pod")}
        if self.prev is not None:
            now = time.time()
            for name in cur.keys() - self.prev.keys():
                self._add(now, f"+ {name} created", "green")
            for name in self.prev.keys() - cur.keys():
                self._add(now, f"- {name} gone", "yellow")
            for name in cur.keys() & self.prev.keys():
                if cur[name] != self.prev[name]:
                    style = "red" if cur[name] in FAILING else "cyan"
                    self._add(now, f"~ {name}: {self.prev[name]} → {cur[name]}", style)
        self.prev = cur

    def _add(self, t: float, text: str, style: str):
        self.events.append((t, text, style))
        self.events = self.events[-6:]


# ---------------------------------------------------------------- rendering


def _age(seconds: float) -> str:
    s = int(seconds)
    return f"{s}s" if s < 90 else f"{s // 60}m"


def _node_title(node: dict) -> Text:
    name = node["metadata"]["name"]
    labels = node["metadata"].get("labels", {})
    t = Text(name, style="bold")
    if "node-role.kubernetes.io/control-plane" in labels:
        t.append(" control-plane", style="dim")
    return t


def _node_notes(node: dict) -> list[Text]:
    notes = []
    spec = node.get("spec", {})
    if spec.get("unschedulable"):
        notes.append(Text("⛔ cordoned (SchedulingDisabled)", style="yellow"))
    for taint in spec.get("taints", []):
        if taint.get("key") == "node-role.kubernetes.io/control-plane":
            continue
        val = f"={taint['value']}" if taint.get("value") else ""
        notes.append(Text(f"⚑ taint {taint['key']}{val}:{taint['effect']}", style="magenta"))
    ready = any(c.get("type") == "Ready" and c.get("status") == "True" for c in node.get("status", {}).get("conditions", []))
    if not ready:
        notes.append(Text("✖ node NotReady", style="red"))
    return notes


def _pod_line(pod: dict, width: int) -> Text:
    sym, style, status = pod_status(pod)
    n, last = restarts(pod)
    extra = f" ↻{n}" if n else ""
    if n and last in FAILING and last != status:
        extra += f" {last}"
    tail = f" {status}{extra}"
    name = pod["metadata"]["name"]
    room = max(8, width - len(tail) - 2)
    if len(name) > room:
        name = name[: room - 1] + "…"
    t = Text(f"{sym} ", style=style)
    t.append(name.ljust(room))
    t.append(tail, style=style)
    return t


def _workloads(snap: Snapshot) -> list[Text]:
    lines = []
    for d in snap.of("Deployment") + snap.of("StatefulSet"):
        want = d.get("spec", {}).get("replicas", 1)
        ready = d.get("status", {}).get("readyReplicas", 0)
        kind = "deploy" if d["kind"] == "Deployment" else "sts"
        style = "green" if ready == want else "yellow"
        lines.append(Text(f"{kind}/{d['metadata']['name']}  {ready}/{want} ready", style=style))
    for d in snap.of("DaemonSet"):
        st = d.get("status", {})
        want, ready = st.get("desiredNumberScheduled", 0), st.get("numberReady", 0)
        lines.append(Text(f"ds/{d['metadata']['name']}  {ready}/{want} ready", style="green" if ready == want else "yellow"))
    for j in snap.of("Job"):
        st = j.get("status", {})
        want = j.get("spec", {}).get("completions") or 1
        ok, failed = st.get("succeeded", 0), st.get("failed", 0)
        style = "green" if ok >= want else ("red" if failed else "yellow")
        fail_txt = f", {failed} failed" if failed else ""
        lines.append(Text(f"job/{j['metadata']['name']}  {ok}/{want} done{fail_txt}", style=style))
    for c in snap.of("CronJob"):
        sched = c.get("spec", {}).get("schedule", "")
        susp = " (suspended)" if c.get("spec", {}).get("suspend") else ""
        lines.append(Text(f"cronjob/{c['metadata']['name']}  {sched}{susp}", style="cyan"))
    slices = snap.of("EndpointSlice")
    for s in snap.of("Service"):
        name = s["metadata"]["name"]
        spec = s.get("spec", {})
        ports = ",".join(dict.fromkeys(str(p.get("port")) for p in spec.get("ports", [])))
        eps = 0
        for sl in slices:
            if sl["metadata"].get("labels", {}).get("kubernetes.io/service-name") == name:
                eps += sum(1 for e in sl.get("endpoints") or [] if e.get("conditions", {}).get("ready"))
        style = "green" if eps else "red"
        typ = spec.get("type", "ClusterIP")
        typ = "" if typ == "ClusterIP" else f" {typ}"
        node_ports = ",".join(str(p["nodePort"]) for p in spec.get("ports", []) if p.get("nodePort"))
        np = f" node:{node_ports}" if node_ports else ""
        lines.append(Text(f"svc/{name}{typ} :{ports}{np} → {eps} ready", style=style))
    for p in snap.of("PersistentVolumeClaim"):
        phase = p.get("status", {}).get("phase", "?")
        lines.append(Text(f"pvc/{p['metadata']['name']}  {phase}", style="green" if phase == "Bound" else "yellow"))
    return lines


def render(snap: Snapshot | None, tracker: Tracker, width: int):
    if snap is None:
        return Text("Loading...", style="dim")
    if snap.error:
        return Text(snap.error, style="red")
    inner = max(20, width - 4)
    pods = [p for p in snap.of("Pod")]
    by_node: dict[str, list[dict]] = {}
    unscheduled = []
    for p in pods:
        node = p.get("spec", {}).get("nodeName")
        if node:
            by_node.setdefault(node, []).append(p)
        else:
            unscheduled.append(p)

    parts = []
    for node in sorted(snap.nodes, key=lambda n: n["metadata"]["name"]):
        name = node["metadata"]["name"]
        lines = _node_notes(node)
        mine = sorted(by_node.get(name, []), key=lambda p: p["metadata"]["name"])
        lines += [_pod_line(p, inner) for p in mine]
        if not mine:
            lines.append(Text("no Pods from this namespace", style="dim"))
        parts.append(Panel(Group(*lines), title=_node_title(node), title_align="left", border_style="blue", padding=(0, 1)))
    if unscheduled:
        lines = [_pod_line(p, inner) for p in unscheduled]
        parts.append(Panel(Group(*lines), title=Text("not scheduled", style="bold yellow"), title_align="left", border_style="yellow", padding=(0, 1)))

    wl = _workloads(snap)
    if wl:
        parts.append(Text(""))
        parts.extend(wl)
    if tracker.events:
        parts.append(Text(""))
        parts.append(Text("Recent changes", style="bold"))
        now = time.time()
        for t, text, style in reversed(tracker.events):
            line = Text(f"{_age(now - t):>4} ", style="dim")
            line.append(text[: inner], style=style)
            parts.append(line)
    parts.append(Text(""))
    parts.append(Text("● ready  ◐ starting  ✖ failing  ✔ done  ◌ ending", style="dim"))
    return Group(*parts)
