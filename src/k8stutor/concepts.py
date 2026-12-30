"""The concept map: every Kubernetes concept in the course and how they connect.

The map is a fixed text diagram. Concept names in it are coloured by the learner's
progress (learned, in the current lesson, not yet reached) and the three kinds of
link get their own arrow style:

    ━━▶  owns      the parent creates and deletes the child (ownerReferences)
    ┄┄▶  selects   a label query, evaluated continuously
    ──▶  refers    one object names another
"""

from __future__ import annotations

import re

from rich.text import Text

# Concept -> id of the lesson that introduces it.
CONCEPTS: dict[str, str] = {
    "kubectl": "bigpicture",
    "API server": "bigpicture",
    "etcd": "bigpicture",
    "controllers": "bigpicture",
    "scheduler": "cluster",
    "kubelet": "cluster",
    "containerd": "cluster",
    "Node": "cluster",
    "Pod": "pods",
    "Namespace": "labels",
    "labels": "labels",
    "Deployment": "deployments",
    "ReplicaSet": "deployments",
    "rollout": "rollouts",
    "Service": "services",
    "EndpointSlice": "services",
    "kube-proxy": "services",
    "CoreDNS": "services",
    "ConfigMap": "config",
    "Secret": "config",
    "probes": "probes",
    "requests/limits": "resources",
    "PersistentVolumeClaim": "storage",
    "PersistentVolume": "storage",
    "StorageClass": "storage",
    "Job": "jobs",
    "CronJob": "jobs",
    "StatefulSet": "statefulsets",
    "DaemonSet": "scheduling",
    "taints": "scheduling",
    "ServiceAccount": "rbac",
    "Role": "rbac",
    "RoleBinding": "rbac",
    "Pod Security": "podsecurity",
    "NetworkPolicy": "netpol",
    "Gateway": "ingress",
    "HTTPRoute": "ingress",
    "Kustomize": "kustomize",
    "Helm": "helm",
    "CustomResourceDefinition": "operators",
    "operator": "operators",
    "GitOps": "gitops",
    "metrics-server": "autoscaling",
    "HorizontalPodAutoscaler": "autoscaling",
    "Prometheus": "monitoring",
    "static Pods": "nodes",
}

MAP = r"""
 HOW IT RUNS   every object is a record; components watch the API and act on it

   kubectl ──HTTP──▶ API server ◀──▶ etcd
                         ▲
      ┌──────────────┬───┴──────────┬────────────────┬──────────────┐
      │ watch        │ watch        │ watch          │ watch        │ watch
   controllers    scheduler      kubelet         kube-proxy      CoreDNS
   create and     picks a Node   runs the Pod's  turns Service   answers
   delete         for each Pod   containers via  IPs into        Service
   objects                       containerd      iptables rules  names

   etcd, the API server, the scheduler and the controllers are static Pods: the
   kubelet of the control plane starts them from files.

 WHAT YOU DECLARE      ━━▶ owns      ┄┄▶ selects (labels)      ──▶ refers to (name)

   Deployment ━━▶ ReplicaSet ━━▶ Pod ──▶ Node     a rollout = a new ReplicaSet
   DaemonSet ━━━━━━━━━━━━━━━━━━▶ Pod              one per Node (taints can keep
   StatefulSet ━━━━━━━━━━━━━━━━▶ Pod              Pods away); Jobs run to the end
   CronJob ━━━━▶ Job ━━━━━━━━━━▶ Pod
   HorizontalPodAutoscaler ──▶ Deployment         reads metrics-server, sets replicas

   Service ┄┄▶ Pod                its EndpointSlice lists the Ready Pods (probes)
   Gateway ◀── HTTPRoute ──▶ Service
   NetworkPolicy ┄┄▶ Pod          which traffic may reach the Pods

   Pod ──▶ ConfigMap, Secret      as files or environment variables
   Pod ──▶ PersistentVolumeClaim ──▶ PersistentVolume ◀── StorageClass
   Pod ──▶ ServiceAccount ◀── RoleBinding ──▶ Role
   Pod: requests/limits reserve and cap CPU and memory on its Node

   A Namespace groups objects; labels are how selectors find them.
   Its Pod Security label decides which Pods may be created in it.

 WHERE IT COMES FROM

   Kustomize, Helm ──▶ API server       run on your machine, and send plain YAML
   GitOps: git ──▶ API server           a controller applies what is in git
   CustomResourceDefinition             adds a new kind; an operator acts on it
   Prometheus ──▶ Pod                   fetches numbers, and raises alerts
"""

LINKS = """
**owns** (━━▶): the parent creates the child and is recorded in the child's
`ownerReferences`. Delete the parent and the children go too.

**selects** (┄┄▶): a saved label search, evaluated all the time. Nothing is stored in
the Pods; a typo in a label simply matches nothing.

**refers to** (──▶): one object names another, like a path in a config file. If the
target is missing, the referring object waits or fails.
"""

_ARROWS = [
    (re.compile(r"━+▶|◀━+"), "bold yellow"),
    (re.compile(r"┄+▶|◀┄+"), "bold magenta"),
    (re.compile(r"(?<![│┌┬┴┐└])──+▶|◀──+(?!▶)|◀──▶"), "bold blue"),
]

_NAMES = re.compile(
    "|".join(rf"(?<![\w-]){re.escape(n)}(?![\w-])" for n in sorted(CONCEPTS, key=len, reverse=True))
)


def render(state: dict[str, str]) -> Text:
    """state maps lesson id -> "done", "current" or "todo"."""
    text = Text(MAP.strip("\n"))
    for pattern, style in _ARROWS:
        for m in pattern.finditer(text.plain):
            text.stylize(style, m.start(), m.end())
    for m in _NAMES.finditer(text.plain):
        lesson = CONCEPTS[m.group(0)]
        s = state.get(lesson, "todo")
        style = {"done": "bold green", "current": "bold black on cyan"}.get(s, "grey54")
        text.stylize(style, m.start(), m.end())
    for header in ("HOW IT RUNS", "WHAT YOU DECLARE", "WHERE IT COMES FROM"):
        i = text.plain.find(header)
        text.stylize("bold cyan", i, i + len(header))
    return text


def concepts_in(lesson_id: str) -> list[str]:
    return [c for c, l in CONCEPTS.items() if l == lesson_id]
