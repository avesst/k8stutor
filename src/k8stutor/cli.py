"""Command line entry point. Without arguments it starts the full-screen tutor."""

from __future__ import annotations

import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import ui
from .course import Course
from .kube import CLUSTER, KIND_CONFIG, KUBECONFIG, STATE_DIR, Kube, KubeError, cluster_exists, env, open_shell, shell
from .lesson import Fail, Quiz, Task

USAGE = """\
Usage: k8stutor                      start the tutor
       k8stutor status               show the current lesson and step
       k8stutor shell                open a shell in the current lesson's workspace
       k8stutor cluster up|down|status
       k8stutor selftest [LESSON ...] [--keep]
"""


def inotify_warning():
    """kind nodes share the host's inotify instances; the common default of 128 is too low."""
    try:
        n = int(Path("/proc/sys/fs/inotify/max_user_instances").read_text())
    except (OSError, ValueError):
        return
    if n < 512:
        ui.info(
            f"fs.inotify.max_user_instances is {n}. kind recommends 512; with less, kube-proxy and "
            "CoreDNS may crash with `too many open files`. To raise it (as root): "
            "`sysctl fs.inotify.max_user_instances=512`, and persist it in /etc/sysctl.d/."
        )


def cluster_cmd(args: list[str], course: Course | None = None) -> int:
    sub = args[0] if args else "status"
    if not shutil.which("kind"):
        ui.bad("`kind` is not installed. See https://kind.sigs.k8s.io/docs/user/quick-start/#installation")
        return 1
    if sub == "up":
        if cluster_exists():
            ui.ok(f"Cluster `{CLUSTER}` already exists.")
            return 0
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        inotify_warning()
        ui.info(f"Creating kind cluster `{CLUSTER}` (1 control plane + 2 workers). This takes a minute or two.")
        r = subprocess.run(
            ["kind", "create", "cluster", "--name", CLUSTER, "--config", str(KIND_CONFIG),
             "--kubeconfig", str(KUBECONFIG), "--wait", "180s"], env=env())
        if r.returncode != 0:
            ui.bad("kind could not create the cluster. A low inotify limit is a common cause (see above).")
            return r.returncode
        # A fresh cluster has none of the lesson objects, so setups must run again.
        (course or Course()).forget_all_cluster_state()
        ui.ok("Cluster is ready.")
        return 0
    if sub == "down":
        if not cluster_exists():
            ui.info("No cluster to delete.")
            return 0
        if sys.stdin.isatty():
            if input(f"Delete cluster `{CLUSTER}` and everything in it? [y/N] ").strip().lower() != "y":
                return 1
        r = subprocess.run(["kind", "delete", "cluster", "--name", CLUSTER, "--kubeconfig", str(KUBECONFIG)], env=env())
        (course or Course()).forget_all_cluster_state()
        return r.returncode
    if sub == "status":
        if not cluster_exists():
            ui.info("No cluster. Create it with `k8stutor cluster up`.")
            return 1
        r = Kube().kubectl("get", "nodes", "-o", "wide")
        print(r.stdout or r.stderr)
        return r.returncode
    ui.bad("Usage: k8stutor cluster up|down|status")
    return 2


def selftest(names: list[str], keep: bool) -> int:
    """Run every lesson's solutions against the cluster and confirm the checks agree."""
    course = Course(persist=False, workspace=STATE_DIR / "selftest-workspace")
    lessons = [course.find_lesson(n) for n in names] if names else course.lessons
    failures = 0
    for l in lessons:
        if l is None:
            ui.bad("Unknown lesson")
            return 2
        ui.rule(f"{l.number} {l.title}")
        course.reset(l)
        course.p["lesson"] = l.id
        for i, s in enumerate(l.steps):
            course.p["step"][l.id] = i
            course.prepare(log=ui.info)
            label = f"step {i + 1} {s.title}"
            try:
                if isinstance(s, Task):
                    try:
                        s.check(course.kube)
                        ui.info(f"{label}: check passed before the solution ran (fine if earlier steps did the work)")
                    except Fail:
                        pass
                    r = shell(s.solution, cwd=course.lesson_dir(), timeout=s.timeout + 60)
                    if r.returncode != 0:
                        raise Fail(f"solution exited {r.returncode}:\n{r.stdout}{r.stderr}")
                    deadline = time.time() + s.timeout
                    while True:
                        try:
                            s.check(course.kube)
                            break
                        except Fail as e:
                            if time.time() > deadline:
                                raise Fail(f"check still failing after {s.timeout}s: {e}")
                            time.sleep(3)
                elif isinstance(s, Quiz):
                    acc = s.accepted(course.kube)
                    if not acc or not s.is_correct(acc[0], course.kube):
                        raise Fail(f"no usable answer: {acc}")
                    ui.info(f"{label}: answer `{acc[0]}`")
                ui.ok(label)
            except (Fail, KubeError, subprocess.TimeoutExpired) as e:
                ui.bad(f"{label}: {e}")
                failures += 1
                break
        if not keep:
            course.reset(l)
    print()
    (ui.ok if not failures else ui.bad)(f"selftest finished with {failures} failing lesson(s)")
    return 1 if failures else 0


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv:
        from .tui import run

        run()
        return 0
    cmd, args = argv[0], argv[1:]
    if cmd in ("-h", "--help", "help"):
        print(USAGE)
        return 0
    if cmd == "cluster":
        return cluster_cmd(args)
    if cmd == "selftest":
        return selftest([a for a in args if a != "--keep"], "--keep" in args)
    course = Course()
    l = course.lesson
    if cmd == "status":
        done, total = course.course_progress()
        print(f"Lesson {l.number}: {l.title}, step {course.idx + 1}/{len(l.steps)}: {course.step.title}")
        print(f"Course progress: {done}/{total} exercises")
        return 0
    if cmd == "shell":
        d = course.lesson_dir()
        print(f"Shell for lesson {l.number} ({l.title}) in {d}, using the tutor's cluster. Type `exit` to leave.")
        return open_shell(d)
    print(USAGE)
    return 2
