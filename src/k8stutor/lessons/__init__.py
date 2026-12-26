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
TOKEN = "@cluster@"


def _fill(obj):
    """Replace TOKEN in every string field of a lesson and its steps."""
    for name, value in vars(obj).items():
        if isinstance(value, str) and TOKEN in value:
            setattr(obj, name, value.replace(TOKEN, CLUSTER))
        elif isinstance(value, list) and any(isinstance(v, str) for v in value):
            setattr(obj, name, [v.replace(TOKEN, CLUSTER) if isinstance(v, str) else v for v in value])
        elif isinstance(value, dict):
            setattr(obj, name, {k: v.replace(TOKEN, CLUSTER) if isinstance(v, str) else v for k, v in value.items()})


def load() -> list[Lesson]:
    lessons = []
    for mod in sorted(m.name for m in pkgutil.iter_modules(__path__)):
        m = re.match(r"(\d+)_(.+)$", mod)
        if not m:
            continue
        lesson = importlib.import_module(f"{__name__}.{mod}").LESSON
        lesson.id = m.group(2)
        lesson.number = int(m.group(1))
        _fill(lesson)
        for step in lesson.steps:
            _fill(step)
        lessons.append(lesson)
    return lessons
