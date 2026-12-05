"""Lessons are modules named NN_slug.py that define a module-level LESSON.

NN sets the lesson's number and order. The slug is the lesson's stable id: progress
and workspace directories are keyed by it, so lessons can be renumbered freely.
"""

from __future__ import annotations

import importlib
import pkgutil
import re

from ..lesson import Lesson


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
    return lessons
