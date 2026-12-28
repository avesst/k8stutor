"""Lessons are modules named NN_slug.py that define a module-level LESSON.

NN sets the lesson's number and order. The slug is the lesson's stable id: progress
and workspace directories are keyed by it, so lessons can be renumbered freely.
"""

from __future__ import annotations

import importlib
import pkgutil
import re

from ..kube import CLUSTER
from ..lesson import Lesson

# Lesson text writes node and container names as "@cluster@-worker"; the real names
# depend on the kind cluster's name.
# Text refers to another lesson's number as "@n:services@", so that lessons can be
# renumbered freely.
TOKEN = re.compile(r"@cluster@|@n:(\w+)@")


def _fill(obj, numbers: dict[str, int]):
    """Replace the tokens in every string field of a lesson or step."""

    def fill(value):
        if not isinstance(value, str):
            return value
        return TOKEN.sub(lambda m: str(numbers[m.group(1)]) if m.group(1) else CLUSTER, value)

    for name, value in vars(obj).items():
        if isinstance(value, str):
            setattr(obj, name, fill(value))
        elif isinstance(value, list):
            setattr(obj, name, [fill(v) for v in value])
        elif isinstance(value, dict):
            setattr(obj, name, {k: fill(v) for k, v in value.items()})


def load() -> list[Lesson]:
    lessons = []
    for mod in sorted(m.name for m in pkgutil.iter_modules(__path__)):
        m = re.match(r"(\d+)_(.+)$", mod)
        if not m:
            continue
        lesson = importlib.import_module(f"{__name__}.{mod}").LESSON
        lesson.id = m.group(2)
        lesson.number = int(m.group(1))
        lessons.append(lesson)
    numbers = {l.id: l.number for l in lessons}
    for lesson in lessons:
        for obj in (lesson, *lesson.steps):
            _fill(obj, numbers)
    return lessons
