"""Thin wrapper around kubectl and kind, scoped to the tutor's own cluster."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

_STATE_HOME = Path(os.environ.get("XDG_STATE_HOME", Path.home() / ".local" / "state"))
STATE_ROOT = _STATE_HOME / "k8stutor"
# Until the project was renamed it was called k8slearn; move its state over once.
_OLD_ROOT = _STATE_HOME / "k8slearn"
if _OLD_ROOT.is_dir() and not STATE_ROOT.exists():
    _OLD_ROOT.rename(STATE_ROOT)


def _cluster_name() -> str:
    for var in ("K8STUTOR_CLUSTER", "K8SLEARN_CLUSTER"):
        if os.environ.get(var):
            return os.environ[var]
    # A kind cluster cannot be renamed, so keep using one created under the old name.
    if (STATE_ROOT / "k8slearn" / "kubeconfig").exists():
        return "k8slearn"
    return "k8stutor"


CLUSTER = _cluster_name()
CONTEXT = f"kind-{CLUSTER}"
STATE_DIR = STATE_ROOT / CLUSTER
KUBECONFIG = STATE_DIR / "kubeconfig"
KIND_CONFIG = Path(__file__).resolve().parent / "kind-cluster.yaml"

# Sentinel meaning "use the Kube object's namespace".
_NS = object()


class KubeError(Exception):
    pass


def env() -> dict[str, str]:
    """Environment for every kubectl/kind call: the tutor's kubeconfig only."""
    e = dict(os.environ)
    e["KUBECONFIG"] = str(KUBECONFIG)
    e["K8STUTOR_CLUSTER"] = CLUSTER
    return e


def dig(obj, path: str, default=None):
    """Walk a dotted path through nested dicts/lists: dig(pod, "spec.containers.0.image")."""
    for part in path.split("."):
        if isinstance(obj, list):
            try:
                obj = obj[int(part)]
            except (ValueError, IndexError):
                return default
        elif isinstance(obj, dict):
            obj = obj.get(part)
        else:
            return default
        if obj is None:
            return default
    return obj


class Kube:
    def __init__(self, namespace: str | None = None):
        self.ns = namespace

    def kubectl(self, *args: str, input: str | None = None, timeout: int = 60) -> subprocess.CompletedProcess:
        cmd = ["kubectl", "--context", CONTEXT, *args]
        try:
            return subprocess.run(
                cmd, input=input, capture_output=True, text=True, env=env(), timeout=timeout
            )
        except subprocess.TimeoutExpired as e:
            raise KubeError(f"kubectl timed out after {timeout}s: {' '.join(args)}") from e

    def _ns_args(self, ns) -> list[str]:
        ns = self.ns if ns is _NS else ns
        return ["-n", ns] if ns else []

    @staticmethod
    def _raise(r: subprocess.CompletedProcess):
        msg = r.stderr.strip() or r.stdout.strip()
        if "connection refused" in msg or "no such host" in msg or "context" in msg and "does not exist" in msg:
            raise KubeError("Cannot reach the cluster. Start it with: k8stutor cluster up")
        raise KubeError(msg)

    def get(self, kind: str, name: str, ns=_NS) -> dict | None:
        """Return one object as a dict, or None if it does not exist. Pass ns=None for cluster-scoped kinds."""
        r = self.kubectl("get", kind, name, *self._ns_args(ns), "-o", "json")
        if r.returncode != 0:
            if "NotFound" in r.stderr or "not found" in r.stderr:
                return None
            self._raise(r)
        return json.loads(r.stdout)

    def list(self, kind: str, ns=_NS, selector: str | None = None) -> list[dict]:
        args = ["get", kind, "-o", "json"]
        if ns == "*":
            args.append("-A")
        else:
            args += self._ns_args(ns)
        if selector:
            args += ["-l", selector]
        r = self.kubectl(*args)
        if r.returncode != 0:
            self._raise(r)
        return json.loads(r.stdout).get("items", [])

    def exec(self, pod: str, *cmd: str, container: str | None = None, ns=_NS, timeout: int = 30) -> tuple[int, str]:
        args = ["exec", pod, *self._ns_args(ns)]
        if container:
            args += ["-c", container]
        r = self.kubectl(*args, "--", *cmd, timeout=timeout)
        return r.returncode, (r.stdout + r.stderr).strip()

    def logs(self, pod: str, ns=_NS, container: str | None = None, previous: bool = False) -> str:
        args = ["logs", pod, *self._ns_args(ns)]
        if container:
            args += ["-c", container]
        if previous:
            args.append("--previous")
        r = self.kubectl(*args)
        return r.stdout if r.returncode == 0 else ""

    def can_i(self, verb: str, resource: str, as_user: str, ns=_NS) -> bool:
        r = self.kubectl("auth", "can-i", verb, resource, "--as", as_user, *self._ns_args(ns))
        return r.stdout.strip() == "yes"


def shell(script: str, cwd: Path | None = None, capture: bool = True, timeout: int | None = 300) -> subprocess.CompletedProcess:
    """Run a bash snippet against the tutor's cluster (used for setup, cleanup and solutions)."""
    full = f"set -euo pipefail\nkubectl config use-context {CONTEXT} >/dev/null\n{script}"
    return subprocess.run(
        ["bash", "-c", full], cwd=cwd, env=env(), text=True,
        capture_output=capture, timeout=timeout,
    )


def open_shell(cwd: Path) -> int:
    """Run the user's own shell in `cwd`, pointed at the tutor's cluster, until they exit it."""
    cwd.mkdir(parents=True, exist_ok=True)
    e = env()
    e["K8STUTOR"] = "1"
    return subprocess.run([os.environ.get("SHELL", "/bin/bash")], cwd=cwd, env=e).returncode


def cluster_exists() -> bool:
    r = subprocess.run(["kind", "get", "clusters"], capture_output=True, text=True, env=env())
    return CLUSTER in r.stdout.split()
