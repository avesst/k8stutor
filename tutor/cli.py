"""Command line and interactive shell for the tutor."""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import ui
from .kube import (
    CLUSTER, CONTEXT, KIND_CONFIG, KUBECONFIG, PROJECT_DIR, STATE_DIR,
    Kube, KubeError, cluster_exists, env, shell,
)
from .lesson import Fail, Lesson, Page, Quiz, Task
from .lessons import load

HELP = """
# Commands
- `lessons` list all lessons, `lesson N` jump to lesson N
- `show` show the current step again
- `check` check your work on a task
- `hint` show the next hint, `solution` show the solution
- `next` / `back` move between steps, `goto N` jump to step N
- `reset` delete everything in this lesson's namespace and start it over
- `shell` open a sub-shell with kubectl pointed at the tutor cluster
- `cluster up|down|status` manage the kind cluster
- `quit` leave (progress is saved)

# Running commands
Lines starting with `kubectl` or `k` run directly, for example `k get pods`.
Prefix any other shell command with `!`, for example `!vim pod.yaml` or `!ls`.
Commands run in this lesson's workspace directory, where starter files live.

On a quiz step, type your answer on its own.
"""


class App:
    def __init__(self, persist: bool = True, workspace: Path | None = None):
        self.lessons: list[Lesson] = load()
        self.persist = persist
        self.workspace = workspace or PROJECT_DIR / "workspace"
        self.progress_file = STATE_DIR / "progress.json"
        self.p = self._load_progress()

    # ------------------------------------------------------------ progress

    def _load_progress(self) -> dict:
        p = {"lesson": self.lessons[0].id, "step": {}, "done": {}, "hints": {}, "started": [], "setup_done": []}
        if self.persist and self.progress_file.exists():
            try:
                p.update(json.loads(self.progress_file.read_text()))
            except json.JSONDecodeError:
                pass
        return p

    def save(self):
        if self.persist:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            self.progress_file.write_text(json.dumps(self.p, indent=1))

    @property
    def lesson(self) -> Lesson:
        for l in self.lessons:
            if l.id == self.p["lesson"]:
                return l
        return self.lessons[0]

    @property
    def idx(self) -> int:
        return min(self.p["step"].get(self.lesson.id, 0), len(self.lesson.steps) - 1)

    @property
    def step(self):
        return self.lesson.steps[self.idx]

    @property
    def kube(self) -> Kube:
        return Kube(self.lesson.namespace)

    def lesson_dir(self, lesson: Lesson | None = None) -> Path:
        return self.workspace / (lesson or self.lesson).id

    def is_done(self, lesson: Lesson, i: int) -> bool:
        return i in self.p["done"].get(lesson.id, [])

    def lesson_complete(self, lesson: Lesson) -> bool:
        return all(isinstance(s, Page) or self.is_done(lesson, i) for i, s in enumerate(lesson.steps))

    def find_lesson(self, key: str) -> Lesson | None:
        for l in self.lessons:
            if key.isdigit() and l.number == int(key) or key in (l.id, l.id.split("_", 1)[1]):
                return l
        return None

    # ------------------------------------------------------------ lesson lifecycle

    def _run(self, script: str, what: str) -> bool:
        if not script.strip():
            return True
        self.lesson_dir().mkdir(parents=True, exist_ok=True)
        r = shell(script, cwd=self.lesson_dir())
        if r.returncode != 0:
            ui.bad(f"{what} failed:\n{r.stdout}{r.stderr}")
            return False
        return True

    def prepare(self, verbose: bool = True):
        """Make sure the cluster side of the current lesson and step exists."""
        l = self.lesson
        d = self.lesson_dir()
        d.mkdir(parents=True, exist_ok=True)
        for name, content in l.files.items():
            f = d / name
            if not f.exists():
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(content.lstrip("\n"))
        k = Kube()
        if l.namespace:
            k.kubectl("create", "namespace", l.namespace)
            k.kubectl("label", "namespace", l.namespace, "k8slearn=lesson", "--overwrite")
        k.kubectl("config", "set-context", CONTEXT, f"--namespace={l.namespace or 'default'}")
        if l.id not in self.p["started"]:
            if verbose and l.setup.strip():
                ui.info("Preparing the lesson in the cluster...")
            if self._run(l.setup, "Lesson setup"):
                self.p["started"].append(l.id)
        key = f"{l.id}:{self.idx}"
        if self.step.setup.strip() and key not in self.p["setup_done"]:
            if verbose:
                ui.info("Preparing this step in the cluster...")
            if self._run(self.step.setup, "Step setup"):
                self.p["setup_done"].append(key)
        self.save()

    def _forget_cluster_state(self, lesson: Lesson):
        if lesson.id in self.p["started"]:
            self.p["started"].remove(lesson.id)
        self.p["setup_done"] = [k for k in self.p["setup_done"] if not k.startswith(lesson.id + ":")]

    def leave(self):
        l = self.lesson
        if l.cleanup.strip():
            self._run(l.cleanup, "Lesson cleanup")
            self._forget_cluster_state(l)
            self.save()

    def reset(self, lesson: Lesson | None = None, files: bool = True):
        l = lesson or self.lesson
        if l.namespace:
            ui.info(f"Deleting namespace `{l.namespace}` (this can take a few seconds)...")
            Kube().kubectl("delete", "namespace", l.namespace, "--ignore-not-found", "--wait=true", timeout=180)
        if l.cleanup.strip():
            self._run(l.cleanup, "Lesson cleanup")
        if files:
            shutil.rmtree(self.lesson_dir(l), ignore_errors=True)
        self._forget_cluster_state(l)
        self.p["step"][l.id] = 0
        self.p["done"].pop(l.id, None)
        self.p["hints"] = {k: v for k, v in self.p["hints"].items() if not k.startswith(l.id + ":")}
        self.save()

    def goto_lesson(self, l: Lesson):
        if l.id != self.lesson.id:
            self.leave()
        self.p["lesson"] = l.id
        self.save()
        self.prepare()
        self.show()

    def goto_step(self, i: int):
        self.p["step"][self.lesson.id] = max(0, min(i, len(self.lesson.steps) - 1))
        self.save()
        self.prepare()
        self.show()

    def advance(self):
        l = self.lesson
        if self.idx + 1 < len(l.steps):
            self.goto_step(self.idx + 1)
            return
        print()
        if self.lesson_complete(l):
            ui.ok(f"Lesson {l.number} complete: {l.title}.")
        else:
            todo = [str(i + 1) for i, s in enumerate(l.steps) if not isinstance(s, Page) and not self.is_done(l, i)]
            ui.info(f"End of lesson {l.number}. Steps not finished yet: {', '.join(todo)} (use `goto N`).")
        nxt = next((x for x in self.lessons if x.number > l.number), None)
        if nxt:
            ui.info(f"Next: lesson {nxt.number}, {nxt.title}. Type `lesson {nxt.number}` to start it.")
        else:
            ui.info("That was the last lesson.")

    def mark_done(self):
        done = self.p["done"].setdefault(self.lesson.id, [])
        if self.idx not in done:
            done.append(self.idx)
        self.save()

    # ------------------------------------------------------------ display

    def header(self) -> str:
        l = self.lesson
        return f"Lesson {l.number}: {l.title} · step {self.idx + 1}/{len(l.steps)}"

    def show(self):
        s = self.step
        print()
        ui.rule(self.header())
        print(ui.c(s.title, "bold") + (ui.c("  (done)", "green") if self.is_done(self.lesson, self.idx) else ""))
        print()
        ui.say(s.text)
        print()
        if isinstance(s, Page):
            ui.info("Type `next` to continue.")
        elif isinstance(s, Task):
            ui.info("When you are done, type `check`. Stuck? `hint`.")
        else:
            ui.info("Type your answer. Stuck? `hint`.")

    def prompt(self) -> str:
        l = self.lesson
        tag = f"{l.number:02d} {l.id.split('_', 1)[1]} {self.idx + 1}/{len(l.steps)}"
        return ui.prompt_c(f"[{tag}]", "blue") + " k8s> "

    # ------------------------------------------------------------ actions

    def check(self) -> bool:
        s = self.step
        if isinstance(s, Page):
            ui.info("Nothing to check on this page. Type `next`.")
            return True
        if isinstance(s, Quiz):
            ui.info("This step is a question: type your answer.")
            return False
        try:
            msg = s.check(self.kube)
        except Fail as e:
            ui.bad(str(e))
            return False
        except KubeError as e:
            ui.bad(f"kubectl error: {e}")
            return False
        ui.ok(msg or "Correct.")
        self.mark_done()
        self.advance()
        return True

    def answer(self, text: str) -> bool:
        s = self.step
        if not isinstance(s, Quiz):
            ui.bad("This step is not a question.")
            return False
        try:
            right = s.is_correct(text, self.kube)
        except KubeError as e:
            ui.bad(f"kubectl error: {e}")
            return False
        if not right:
            ui.bad("Not quite. Try again, or type `hint`.")
            return False
        ui.ok("Correct.")
        if s.explain:
            print()
            ui.say(s.explain)
        self.mark_done()
        self.advance()
        return True

    def hint(self):
        s = self.step
        hints = getattr(s, "hints", [])
        if not hints:
            ui.info("No hints for this step." + (" Try `solution`." if isinstance(s, Task) else ""))
            return
        key = f"{self.lesson.id}:{self.idx}"
        n = self.p["hints"].get(key, 0)
        if n >= len(hints):
            ui.info("No more hints." + (" Type `solution` to see one." if isinstance(s, Task) else ""))
            n = len(hints) - 1
        print(ui.c(f"Hint {n + 1}/{len(hints)}: ", "magenta") + ui.render(hints[n]))
        self.p["hints"][key] = n + 1
        self.save()

    def solution(self):
        s = self.step
        if isinstance(s, Task):
            ui.say("One way to solve it:\n\n```\n" + s.solution.strip("\n") + "\n```")
        elif isinstance(s, Quiz):
            ui.say(f"Accepted answer: `{s.accepted(self.kube)[0]}`")
        else:
            ui.info("Nothing to solve on this page.")

    def run_shell(self, line: str):
        d = self.lesson_dir()
        d.mkdir(parents=True, exist_ok=True)
        script = 'k() { kubectl "$@"; }\n' + line
        try:
            subprocess.run(["bash", "-c", script], cwd=d, env=env())
        except KeyboardInterrupt:
            print()

    def subshell(self):
        sh = os.environ.get("SHELL", "/bin/bash")
        d = self.lesson_dir()
        d.mkdir(parents=True, exist_ok=True)
        ui.info(f"Sub-shell in `{d}` with KUBECONFIG={KUBECONFIG}. Type `exit` to return.")
        e = env()
        e["K8SLEARN"] = "1"
        subprocess.run([sh], cwd=d, env=e)

    def list_lessons(self):
        for l in self.lessons:
            mark = ui.c("✔", "green") if self.lesson_complete(l) else " "
            cur = ui.c("▶", "blue") if l.id == self.lesson.id else " "
            print(f" {cur}{mark} {l.number:2d}  {ui.c(l.title, 'bold')}  {ui.c(l.summary, 'dim')}")


# ---------------------------------------------------------------- cluster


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


def cluster_cmd(app: App | None, args: list[str]) -> int:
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
        if app:
            # A fresh cluster has none of the lesson objects, so setups must run again.
            app.p["started"], app.p["setup_done"] = [], []
            app.save()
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
        if app:
            app.p["started"], app.p["setup_done"] = [], []
            app.save()
        return r.returncode
    if sub == "status":
        if not cluster_exists():
            ui.info("No cluster. Create it with `cluster up`.")
            return 1
        r = Kube().kubectl("get", "nodes", "-o", "wide")
        print(r.stdout or r.stderr)
        return r.returncode
    ui.bad("Usage: cluster up|down|status")
    return 2


# ---------------------------------------------------------------- selftest


def selftest(names: list[str], keep: bool) -> int:
    """Run every lesson's solutions against the cluster and confirm the checks agree."""
    app = App(persist=False, workspace=STATE_DIR / "selftest-workspace")
    lessons = [app.find_lesson(n) for n in names] if names else app.lessons
    failures = 0
    for l in lessons:
        if l is None:
            ui.bad("Unknown lesson")
            return 2
        ui.rule(f"{l.number} {l.title}")
        app.reset(l)
        app.p["lesson"] = l.id
        for i, s in enumerate(l.steps):
            app.p["step"][l.id] = i
            app.prepare(verbose=False)
            label = f"step {i + 1} {s.title}"
            try:
                if isinstance(s, Task):
                    try:
                        s.check(app.kube)
                        ui.info(f"{label}: check passed before the solution ran (fine if earlier steps did the work)")
                    except Fail:
                        pass
                    r = shell(s.solution, cwd=app.lesson_dir(), timeout=s.timeout + 60)
                    if r.returncode != 0:
                        raise Fail(f"solution exited {r.returncode}:\n{r.stdout}{r.stderr}")
                    deadline = time.time() + s.timeout
                    while True:
                        try:
                            s.check(app.kube)
                            break
                        except Fail as e:
                            if time.time() > deadline:
                                raise Fail(f"check still failing after {s.timeout}s: {e}")
                            time.sleep(3)
                elif isinstance(s, Quiz):
                    acc = s.accepted(app.kube)
                    if not acc or not s.is_correct(acc[0], app.kube):
                        raise Fail(f"no usable answer: {acc}")
                    ui.info(f"{label}: answer `{acc[0]}`")
                ui.ok(label)
            except (Fail, KubeError, subprocess.TimeoutExpired) as e:
                ui.bad(f"{label}: {e}")
                failures += 1
                break
        if not keep:
            app.reset(l)
    print()
    (ui.ok if not failures else ui.bad)(f"selftest finished with {failures} failing lesson(s)")
    return 1 if failures else 0


# ---------------------------------------------------------------- entry points


def repl(app: App):
    try:
        import readline  # noqa: F401  (line editing and history for input())
    except ImportError:
        pass
    if not cluster_exists():
        ui.info("The practice cluster does not exist yet.")
        if input("Create it now with kind? [Y/n] ").strip().lower() in ("", "y", "yes"):
            if cluster_cmd(app, ["up"]) != 0:
                return 1
        else:
            ui.info("You can read lessons, but tasks need the cluster (`cluster up`).")
    ui.say("Welcome to **k8slearn**. Type `help` for commands, `lessons` for the course outline.")
    try:
        app.prepare()
    except KubeError as e:
        ui.bad(str(e))
    app.show()
    while True:
        try:
            print()
            line = input(app.prompt()).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        try:
            dispatch(app, line, interactive=True)
        except SystemExit:
            return 0
        except KubeError as e:
            ui.bad(str(e))
        except KeyboardInterrupt:
            print()


def dispatch(app: App, line: str, interactive: bool) -> int:
    if line.startswith("!"):
        app.run_shell(line[1:])
        return 0
    words = shlex.split(line) if not line.startswith(("kubectl ", "k ")) else line.split()
    cmd, args = (words[0].lower(), words[1:]) if words else ("", [])
    if cmd in ("kubectl", "k"):
        app.run_shell(line)
    elif cmd in ("quit", "exit", "q"):
        raise SystemExit
    elif cmd in ("help", "?"):
        ui.say(HELP)
    elif cmd in ("show", "s", "status"):
        app.prepare()
        app.show()
    elif cmd in ("check", "c"):
        return 0 if app.check() else 1
    elif cmd in ("hint", "h"):
        app.hint()
    elif cmd == "solution":
        if interactive and input("Show the solution? Try a hint first. [y/N] ").strip().lower() != "y":
            return 0
        app.solution()
    elif cmd in ("next", "n"):
        app.advance()
    elif cmd in ("back", "b", "prev"):
        app.goto_step(app.idx - 1)
    elif cmd == "goto" and args and args[0].isdigit():
        app.goto_step(int(args[0]) - 1)
    elif cmd in ("lessons", "ls"):
        app.list_lessons()
    elif cmd == "lesson" and args:
        l = app.find_lesson(args[0])
        if not l:
            ui.bad(f"No lesson `{args[0]}`. Type `lessons` for the list.")
            return 1
        app.goto_lesson(l)
    elif cmd == "reset":
        if interactive and input(f"Delete everything from lesson {app.lesson.number} and start it over? [y/N] ").strip().lower() != "y":
            return 0
        app.reset()
        app.prepare()
        app.show()
    elif cmd == "shell":
        app.subshell()
    elif cmd == "cluster":
        return cluster_cmd(app, args)
    elif cmd == "answer" and args:
        return 0 if app.answer(" ".join(args)) else 1
    elif isinstance(app.step, Quiz):
        return 0 if app.answer(line) else 1
    else:
        ui.bad(f"Unknown command `{cmd}`. Type `help`. Shell commands need a `!` in front.")
        return 1
    return 0


def main(argv: list[str]) -> int:
    if argv and argv[0] == "selftest":
        keep = "--keep" in argv
        return selftest([a for a in argv[1:] if a != "--keep"], keep)
    if argv and argv[0] in ("-h", "--help"):
        print("Usage: k8slearn [command ...]   (no command starts the interactive tutor)")
        print("       k8slearn selftest [lesson ...] [--keep]")
        ui.say(HELP)
        return 0
    app = App()
    if not argv:
        return repl(app) or 0
    if argv[0] == "cluster":
        return cluster_cmd(app, argv[1:])
    try:
        return dispatch(app, " ".join(shlex.quote(a) for a in argv), interactive=sys.stdin.isatty())
    except SystemExit:
        return 0
    except KubeError as e:
        ui.bad(str(e))
        return 1
