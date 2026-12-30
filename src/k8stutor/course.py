"""Course state and lesson lifecycle, independent of any user interface.

Methods that touch the cluster block (they call kubectl), so the TUI runs them
in worker threads. Output goes through a `log` callback instead of print().
"""

from __future__ import annotations

import json
import random
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from .kube import CONTEXT, STATE_DIR, Kube, KubeError, shell
from .lesson import Fail, Lesson, Page, Quiz, Task
from .lessons import load

Log = Callable[[str], None]

# Course outline for the dashboard: (section title, lesson ids).
SECTIONS = [
    ("Foundations", ["bigpicture", "cluster", "pods", "manifests", "labels"]),
    ("Running applications", ["deployments", "rollouts", "shop_web"]),
    ("Networking and configuration", ["services", "shop_api", "config", "probes", "shop_config"]),
    ("Resources, storage and data", ["resources", "storage", "jobs", "statefulsets", "shop_db"]),
    ("Control and security", ["scheduling", "rbac", "podsecurity", "netpol", "ingress", "shop_secure"]),
    ("Packaging and delivery", ["kustomize", "helm", "operators", "gitops"]),
    ("Running a cluster", ["autoscaling", "monitoring", "nodes"]),
    ("Final challenge", ["troubleshooting"]),
]

_OLD_ID = re.compile(r"^\d+_(.+)$")


def _migrate_id(key: str) -> str:
    """Progress written before lesson ids became slugs used the module name ("06_services")."""
    m = _OLD_ID.match(key)
    return m.group(1) if m else key


def migrate_progress(p: dict) -> dict:
    p["lesson"] = _migrate_id(p.get("lesson", ""))
    for field in ("step", "done"):
        p[field] = {_migrate_id(k): v for k, v in p.get(field, {}).items()}
    p["hints"] = {_migrate_id(k.split(":")[0]) + ":" + k.split(":", 1)[1]: v
                  for k, v in p.get("hints", {}).items() if ":" in k}
    p["started"] = [_migrate_id(k) for k in p.get("started", [])]
    p["setup_done"] = [_migrate_id(k.split(":")[0]) + ":" + k.split(":", 1)[1]
                       for k in p.get("setup_done", []) if ":" in k]
    return p


def _quiet(_msg: str):
    pass


@dataclass
class Outcome:
    ok: bool
    message: str
    explain: str = ""


class Course:
    def __init__(self, persist: bool = True, workspace: Path | None = None):
        self.lessons: list[Lesson] = load()
        self.persist = persist
        self.workspace = workspace or STATE_DIR / "workspace"
        self.progress_file = STATE_DIR / "progress.json"
        self._lock = threading.Lock()
        # Lesson whose namespace is kubectl's default; unknown until this process has set it.
        self._context_lesson: str | None = None
        self.p = self._load_progress()
        if persist:
            self._migrate_workspace()

    # ------------------------------------------------------------ progress

    def _load_progress(self) -> dict:
        p = {"lesson": self.lessons[0].id, "step": {}, "done": {}, "hints": {}, "started": [], "setup_done": [],
             "reviews": {}, "warmed": [], "revisions": {}, "kept": []}
        if self.persist and self.progress_file.exists():
            try:
                p.update(json.loads(self.progress_file.read_text()))
            except json.JSONDecodeError:
                pass
        p = migrate_progress(p)
        if not self.lesson_by_id(p["lesson"]):
            p["lesson"] = self.lessons[0].id
        return p

    def _migrate_workspace(self):
        """Rename workspace/NN_slug directories (old layout) to workspace/slug."""
        if not self.workspace.is_dir():
            return
        for d in self.workspace.iterdir():
            m = _OLD_ID.match(d.name)
            if d.is_dir() and m and not (self.workspace / m.group(1)).exists():
                d.rename(self.workspace / m.group(1))

    def save(self):
        if not self.persist:
            return
        # The TUI saves from worker threads too.
        with self._lock:
            STATE_DIR.mkdir(parents=True, exist_ok=True)
            tmp = self.progress_file.with_suffix(".tmp")
            tmp.write_text(json.dumps(self.p, indent=1))
            tmp.replace(self.progress_file)

    @property
    def lesson(self) -> Lesson:
        return self.lesson_by_id(self.p["lesson"]) or self.lessons[0]

    def lesson_by_id(self, lid: str) -> Lesson | None:
        return next((l for l in self.lessons if l.id == lid), None)

    def step_index(self, lesson: Lesson) -> int:
        return min(self.p["step"].get(lesson.id, 0), len(lesson.steps) - 1)

    @property
    def idx(self) -> int:
        return self.step_index(self.lesson)

    @property
    def step(self):
        return self.lesson.steps[self.idx]

    @property
    def kube(self) -> Kube:
        return Kube(self.lesson.namespace)

    def lesson_dir(self, lesson: Lesson | None = None) -> Path:
        l = lesson or self.lesson
        return self.workspace / (l.workdir or l.id)

    def find_lesson(self, key: str) -> Lesson | None:
        for l in self.lessons:
            if key.isdigit() and l.number == int(key) or key == l.id:
                return l
        return None

    def is_done(self, lesson: Lesson, i: int) -> bool:
        if i not in self.p["done"].get(lesson.id, []):
            return False
        # The revision that was done is only recorded when it is not the first.
        return self.p["revisions"].get(f"{lesson.id}:{i}", 1) >= self.revision(lesson, i)

    @staticmethod
    def revision(lesson: Lesson, i: int) -> int:
        return max(lesson.revision, getattr(lesson.steps[i], "revision", 1))

    def rewritten(self, lesson: Lesson) -> int:
        """How many exercises the learner did have been rewritten since. Zero once they chose to
        keep the lesson as it is."""
        if self._version(lesson) in self.p["kept"]:
            return 0
        g = [i for i in self.gradable(lesson) if i in self.p["done"].get(lesson.id, [])]
        return sum(not self.is_done(lesson, i) for i in g)

    def _version(self, lesson: Lesson) -> str:
        return f"{lesson.id}:{sum(self.revision(lesson, i) for i in range(len(lesson.steps)))}"

    def keep(self, lesson: Lesson):
        """Remember that the learner does not want to start a rewritten lesson over."""
        self.p["kept"].append(self._version(lesson))
        self.save()

    @staticmethod
    def gradable(lesson: Lesson) -> list[int]:
        return [i for i, s in enumerate(lesson.steps) if not isinstance(s, Page)]

    def lesson_progress(self, lesson: Lesson) -> tuple[int, int]:
        g = self.gradable(lesson)
        return sum(self.is_done(lesson, i) for i in g), len(g)

    def lesson_complete(self, lesson: Lesson) -> bool:
        done, total = self.lesson_progress(lesson)
        return done == total

    def course_progress(self) -> tuple[int, int]:
        done = total = 0
        for l in self.lessons:
            d, t = self.lesson_progress(l)
            done, total = done + d, total + t
        return done, total

    def mark_done(self):
        done = self.p["done"].setdefault(self.lesson.id, [])
        if self.idx not in done:
            done.append(self.idx)
        if (revision := self.revision(self.lesson, self.idx)) > 1:
            self.p["revisions"][f"{self.lesson.id}:{self.idx}"] = revision
        self.save()

    # ------------------------------------------------------------ warm-up questions

    @staticmethod
    def is_recall(step) -> bool:
        """Questions that can be asked again later, away from their lesson."""
        return isinstance(step, Quiz) and step.title.startswith("Recall:") and not callable(step.answers)

    def _review(self, lesson: Lesson, step: Quiz) -> dict:
        return self.p["reviews"].setdefault(f"{lesson.id}:{step.title}", {"seen": 0, "missed": False})

    def warmup(self, before: Lesson | None = None, n: int = 3) -> list[tuple[Lesson, Quiz]]:
        """Recall questions the learner has done before, at most one per lesson: missed ones
        first, then those not seen for the longest time. With `before`, only from the lessons
        that come before that one."""
        pool = []
        for l in self.lessons:
            if l is before:
                break
            for i, s in enumerate(l.steps):
                if self.is_recall(s) and self.is_done(l, i):
                    r = self.p["reviews"].get(f"{l.id}:{s.title}", {})
                    pool.append((not r.get("missed"), r.get("seen", 0), random.random(), l, s))
        picked: dict[str, tuple[Lesson, Quiz]] = {}
        for *_, l, s in sorted(pool, key=lambda q: q[:3]):
            if len(picked) < n:
                picked.setdefault(l.id, (l, s))
        return list(picked.values())

    def lesson_warmup(self) -> list[tuple[Lesson, Quiz]]:
        """The warm-up for the current lesson: once, before the learner has done any of it."""
        l = self.lesson
        if l.id in self.p["warmed"] or self.p["done"].get(l.id) or self.step_index(l) > 0:
            return []
        self.p["warmed"].append(l.id)
        self.save()
        return self.warmup(before=l)

    def answer_review(self, lesson: Lesson, step: Quiz, text: str) -> bool:
        right = step.is_correct(text, self.kube)
        self._review(lesson, step).update(seen=int(time.time()), missed=not right)
        self.save()
        return right

    # ------------------------------------------------------------ navigation (no cluster access)

    def set_step(self, i: int):
        self.p["step"][self.lesson.id] = max(0, min(i, len(self.lesson.steps) - 1))
        self.save()

    # ------------------------------------------------------------ cluster side (blocking)

    def _run(self, script: str, what: str, log: Log) -> bool:
        if not script.strip():
            return True
        self.lesson_dir().mkdir(parents=True, exist_ok=True)
        try:
            r = shell(script, cwd=self.lesson_dir(), timeout=600)  # a first run may fetch many images
        except subprocess.TimeoutExpired:
            log(f"{what} took more than 10 minutes, and was stopped.")
            return False
        if r.returncode != 0:
            log(f"{what} failed:\n{r.stdout}{r.stderr}")
            return False
        return True

    def needs_prepare(self) -> bool:
        l = self.lesson
        if l.id not in self.p["started"] or l.id != self._context_lesson:
            return True
        return bool(self.step.setup.strip()) and f"{l.id}:{self.idx}" not in self.p["setup_done"]

    def prepare(self, log: Log = _quiet):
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
            k.kubectl("label", "namespace", l.namespace, "k8stutor=lesson", "--overwrite")
        k.kubectl("config", "set-context", CONTEXT, f"--namespace={l.namespace or 'default'}")
        self._context_lesson = l.id
        if l.id not in self.p["started"]:
            if l.setup.strip():
                log("Preparing the lesson in the cluster...")
            if self._run(l.setup, "Lesson setup", log):
                self.p["started"].append(l.id)
        key = f"{l.id}:{self.idx}"
        if self.step.setup.strip() and key not in self.p["setup_done"]:
            log("Preparing this step in the cluster...")
            if self._run(self.step.setup, "Step setup", log):
                self.p["setup_done"].append(key)
        self.save()

    def _forget_cluster_state(self, lesson: Lesson):
        if lesson.id in self.p["started"]:
            self.p["started"].remove(lesson.id)
        self.p["setup_done"] = [k for k in self.p["setup_done"] if not k.startswith(lesson.id + ":")]

    def select_lesson(self, lesson: Lesson) -> Lesson | None:
        """Make `lesson` current. Returns the previous lesson if its cleanup still has to run."""
        old = self.lesson
        self.p["lesson"] = lesson.id
        self.save()
        return old if old.id != lesson.id and old.cleanup.strip() else None

    def cleanup_lesson(self, old: Lesson, log: Log = _quiet):
        """Undo a lesson's cluster-wide changes (taints, installed controllers) when leaving it."""
        log(f"Cleaning up after lesson {old.number}...")
        self._run(old.cleanup, "Lesson cleanup", log)
        self._forget_cluster_state(old)
        self.save()

    def reset(self, lesson: Lesson | None = None, log: Log = _quiet, files: bool = True):
        l = lesson or self.lesson
        # First the cleanup: a namespace can't be deleted while a node or a controller it needs is broken.
        if l.cleanup.strip():
            self._run(l.cleanup, "Lesson cleanup", log)
        if l.namespace:
            log(f"Deleting namespace `{l.namespace}`...")
            Kube().kubectl("delete", "namespace", l.namespace, "--ignore-not-found", "--wait=true", timeout=180)
        if files and not l.workdir:
            shutil.rmtree(self.lesson_dir(l), ignore_errors=True)
        # Lessons that share the namespace lost their objects too.
        for other in self.lessons:
            if other is l or l.namespace and other.namespace == l.namespace:
                self._forget_cluster_state(other)
        if l.id in self.p["warmed"]:
            self.p["warmed"].remove(l.id)
        self.p["step"][l.id] = 0
        self.p["done"].pop(l.id, None)
        for field in ("hints", "revisions"):
            self.p[field] = {k: v for k, v in self.p[field].items() if not k.startswith(l.id + ":")}
        self.save()

    def forget_all_cluster_state(self):
        """After the cluster is recreated, every lesson's setup must run again."""
        self.p["started"], self.p["setup_done"] = [], []
        self.save()

    # ------------------------------------------------------------ grading

    def check(self) -> Outcome:
        s = self.step
        if isinstance(s, Page):
            return Outcome(True, "Nothing to check on this page.")
        if isinstance(s, Quiz):
            return Outcome(False, "This step is a question: type your answer.")
        try:
            msg = s.check(self.kube)
        except Fail as e:
            return Outcome(False, str(e))
        except KubeError as e:
            return Outcome(False, f"kubectl error: {e}")
        self.mark_done()
        return Outcome(True, msg or "Correct.")

    def answer(self, text: str) -> Outcome:
        s = self.step
        if not isinstance(s, Quiz):
            return Outcome(False, "This step is not a question.")
        try:
            right = s.is_correct(text, self.kube)
        except KubeError as e:
            return Outcome(False, f"kubectl error: {e}")
        if self.is_recall(s):
            r = self._review(self.lesson, s)
            r["seen"] = int(time.time())
            # Only a warm-up clears a miss: a second try right after the first proves little.
            r["missed"] = r["missed"] or not right
            self.save()
        if not right:
            help_ = "h for a hint" if self.hints_left() else "x for the solution"
            return Outcome(False, f"`{text}` is not quite right. Try again, or press {help_}.")
        self.mark_done()
        return Outcome(True, "Correct.", s.explain)

    def hints_shown(self) -> list[str]:
        hints = getattr(self.step, "hints", [])
        n = self.p["hints"].get(f"{self.lesson.id}:{self.idx}", 0)
        return hints[:n]

    def hints_left(self) -> bool:
        return len(self.hints_shown()) < len(getattr(self.step, "hints", []))

    def next_hint(self) -> bool:
        """Reveal one more hint. Returns False when there are none left."""
        hints = getattr(self.step, "hints", [])
        key = f"{self.lesson.id}:{self.idx}"
        n = self.p["hints"].get(key, 0)
        if n >= len(hints):
            return False
        self.p["hints"][key] = n + 1
        self.save()
        return True

    def solution(self) -> str:
        s = self.step
        if isinstance(s, Task):
            return "```\n" + s.solution.strip("\n") + "\n```"
        if isinstance(s, Quiz):
            return f"Accepted answer: `{s.accepted(self.kube)[0]}`"
        return "Nothing to solve on this page."
