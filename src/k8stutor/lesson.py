"""Lesson model and helpers that lesson files use to write their checks.

A lesson is a list of steps. There are three kinds of step:

- Page: text only; the learner reads it and moves on.
- Task: the learner changes the cluster; `check(kube)` inspects it.
- Quiz: the learner types in an answer. A title starting with "Recall:" or "Predict:"
  marks a question to answer without looking it up; the prompt changes accordingly.

A Task check raises Fail("what is wrong and how to fix it") on the first problem
it finds, and returns None or a short success message when everything is right.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Callable

from .kube import Kube, dig


class Fail(Exception):
    pass


def fail(msg: str):
    raise Fail(msg)


@dataclass
class Page:
    title: str
    text: str
    setup: str = ""


@dataclass
class Task:
    title: str
    text: str
    check: Callable[[Kube], str | None]
    solution: str
    hints: list[str] = field(default_factory=list)
    setup: str = ""
    # How long the selftest waits for the check to pass after running the solution.
    timeout: int = 120
    # Raise it when the exercise changes so much that it should be done again.
    revision: int = 1


@dataclass
class Quiz:
    title: str
    text: str
    # Accepted answers, or a function computing them from the live cluster.
    answers: list[str] | Callable[[Kube], list[str]]
    explain: str = ""
    hints: list[str] = field(default_factory=list)
    setup: str = ""
    revision: int = 1  # see Task

    @property
    def prompt(self) -> str:
        """How to arrive at the answer, shown below the question."""
        if self.title.startswith("Recall:"):
            return "Recall the answer from what you have read so far"
        if self.title.startswith("Predict:"):
            return "Make your prediction"
        if "kubectl" not in self.text:
            if re.search(r"^\s*!", self.text, re.M):
                return "Run the command above to find the answer"
            return "Work out the answer from the text above"
        return "Find the answer with kubectl"

    def accepted(self, kube: Kube) -> list[str]:
        a = self.answers(kube) if callable(self.answers) else self.answers
        return [x for x in a if x]

    def is_correct(self, given: str, kube: Kube) -> bool:
        return normalize(given) in {normalize(a) for a in self.accepted(kube)}


Step = Page | Task | Quiz


@dataclass
class Lesson:
    title: str
    summary: str
    steps: list[Step]
    # Namespace the lesson works in; it becomes kubectl's default while the lesson is active.
    namespace: str | None = None
    # Starter files written to workspace/<lesson id>/ (not overwritten unless the lesson is reset).
    files: dict[str, str] = field(default_factory=dict)
    # Shell run when the lesson starts (after the namespace exists) and when it is reset/left.
    setup: str = ""
    cleanup: str = ""
    # Workspace directory shared by several lessons. The learner's files in it survive a reset.
    workdir: str = ""
    # Like Task.revision, but for every exercise of the lesson at once.
    revision: int = 1
    id: str = ""
    number: int = 0


def normalize(s: str) -> str:
    s = s.strip().strip("'\"`").strip().lower()
    return re.sub(r"\s+", " ", s)


# ---------------------------------------------------------------- check helpers


def require(kube: Kube, kind: str, name: str, ns="__default__", what: str | None = None) -> dict:
    """Fetch an object or fail with a message saying it is missing."""
    obj = kube.get(kind, name) if ns == "__default__" else kube.get(kind, name, ns=ns)
    if obj is None:
        where = kube.ns if ns == "__default__" else ns
        loc = f" in namespace `{where}`" if where else ""
        fail(f"No {what or kind} named `{name}` found{loc}.")
    return obj


def containers(obj: dict) -> list[dict]:
    """Container specs of a Pod or of anything with a pod template (Deployment, Job, ...)."""
    spec = obj.get("spec", {})
    if obj.get("kind") == "CronJob":
        spec = dig(spec, "jobTemplate.spec", {})
    if "template" in spec:
        spec = spec["template"].get("spec", {})
    return spec.get("containers", [])


def pod_spec(obj: dict) -> dict:
    spec = obj.get("spec", {})
    if obj.get("kind") == "CronJob":
        spec = dig(spec, "jobTemplate.spec", {})
    if "template" in spec:
        return spec["template"].get("spec", {})
    return spec


def container(obj: dict, name: str | None = None) -> dict:
    cs = containers(obj)
    if not cs:
        fail(f"`{obj['metadata']['name']}` has no containers.")
    if name is None:
        return cs[0]
    for c in cs:
        if c.get("name") == name:
            return c
    fail(f"`{obj['metadata']['name']}` has no container named `{name}` (found: {', '.join(c['name'] for c in cs)}).")


def pod_ready(pod: dict) -> bool:
    conds = dig(pod, "status.conditions", [])
    return any(c["type"] == "Ready" and c["status"] == "True" for c in conds)


def pod_state(pod: dict) -> str:
    """Human summary of why a pod is (not) running, similar to the STATUS column of kubectl get pods."""
    name = pod["metadata"]["name"]
    if pod["metadata"].get("deletionTimestamp"):
        return f"Pod `{name}` is terminating."
    phase = dig(pod, "status.phase", "Unknown")
    for cs in dig(pod, "status.containerStatuses", []) + dig(pod, "status.initContainerStatuses", []):
        waiting = dig(cs, "state.waiting")
        if waiting:
            reason = waiting.get("reason", "Waiting")
            msg = waiting.get("message", "")
            return f"Pod `{name}`: container `{cs['name']}` is waiting ({reason}){': ' + msg[:160] if msg else ''}."
        term = dig(cs, "state.terminated")
        if term and phase not in ("Succeeded",):
            return f"Pod `{name}`: container `{cs['name']}` terminated ({term.get('reason')}, exit code {term.get('exitCode')})."
    if phase == "Pending":
        for c in dig(pod, "status.conditions", []):
            if c["type"] == "PodScheduled" and c["status"] == "False":
                return f"Pod `{name}` is Pending and not scheduled: {c.get('message', '')}"
        return f"Pod `{name}` is Pending (still starting; wait a few seconds)."
    if phase == "Running" and not pod_ready(pod):
        return f"Pod `{name}` is Running but not Ready yet."
    return f"Pod `{name}` is {phase}."


def require_pod_ready(kube: Kube, name: str) -> dict:
    pod = require(kube, "pod", name)
    if not pod_ready(pod):
        fail(pod_state(pod))
    return pod


def pods_for(kube: Kube, selector: dict | str) -> list[dict]:
    """Pods matching a label selector given as a dict (matchLabels) or a string."""
    if isinstance(selector, dict):
        selector = ",".join(f"{k}={v}" for k, v in selector.items())
    return [p for p in kube.list("pods", selector=selector) if not p["metadata"].get("deletionTimestamp")]


def require_deployment_ready(kube: Kube, name: str, replicas: int | None = None) -> dict:
    d = require(kube, "deployment", name)
    want = dig(d, "spec.replicas", 1)
    if replicas is not None and want != replicas:
        fail(f"Deployment `{name}` asks for {want} replicas; it should ask for {replicas}.")
    ready = dig(d, "status.readyReplicas", 0)
    updated = dig(d, "status.updatedReplicas", 0)
    total = dig(d, "status.replicas", 0)
    if ready < want or updated < want or total > want:
        detail = ""
        pods = pods_for(kube, dig(d, "spec.selector.matchLabels", {}))
        bad = [p for p in pods if not pod_ready(p)]
        if bad:
            detail = " " + pod_state(bad[0])
        fail(f"Deployment `{name}` has {ready}/{want} replicas ready ({updated} up to date).{detail}")
    return d


def not_restricted(obj: dict) -> str | None:
    """The first thing that keeps an object's Pods from meeting the `restricted` Pod Security
    Standard, or None. Covers what the lessons teach; the API server has the last word."""
    spec = pod_spec(obj)
    pod_ctx = spec.get("securityContext") or {}
    if spec.get("hostNetwork") or spec.get("hostPID") or any("hostPath" in v for v in spec.get("volumes", [])):
        return "the Pod uses the node's own network, processes or files"
    for c in spec.get("containers", []):
        ctx = c.get("securityContext") or {}
        if ctx.get("privileged"):
            return f"container `{c['name']}` is `privileged`"
        if ctx.get("runAsNonRoot", pod_ctx.get("runAsNonRoot")) is not True:
            return "`runAsNonRoot: true` is missing"
        if ctx.get("allowPrivilegeEscalation") is not False:
            return f"`allowPrivilegeEscalation: false` is missing in container `{c['name']}`"
        if "ALL" not in dig(ctx, "capabilities.drop", []):
            return f"container `{c['name']}` does not drop `ALL` capabilities"
        if dig(ctx, "seccompProfile.type", dig(pod_ctx, "seccompProfile.type")) not in ("RuntimeDefault", "Localhost"):
            return "`seccompProfile` with `type: RuntimeDefault` is missing"
    return None


def require_applied(obj: dict, file: str):
    """Fail unless the object was created from a manifest with `kubectl apply`."""
    if not dig(obj, "metadata.annotations", {}).get("kubectl.kubernetes.io/last-applied-configuration"):
        kind, name = obj["kind"], obj["metadata"]["name"]
        fail(f"{kind} `{name}` exists, but it was not created from a manifest. Delete it "
             f"(`kubectl delete {kind.lower()} {name}`), then run `kubectl apply -f {file}`.")


def labels(obj: dict) -> dict:
    return obj.get("metadata", {}).get("labels") or {}


def expect_label(obj: dict, key: str, value: str):
    got = labels(obj).get(key)
    kind = obj.get("kind", "object")
    name = obj["metadata"]["name"]
    if got is None:
        fail(f"{kind} `{name}` has no label `{key}` (want `{key}={value}`).")
    if got != value:
        fail(f"{kind} `{name}` has label `{key}={got}`; want `{key}={value}`.")
