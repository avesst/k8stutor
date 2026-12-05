"""Lessons are modules named NN_name.py that define a module-level LESSON."""

from __future__ import annotations

import importlib
import pkgutil
import re

from ..lesson import Lesson


def load() -> list[Lesson]:
    lessons = []
    for mod in sorted(m.name for m in pkgutil.iter_modules(__path__)):
        m = re.match(r"(\d+)_", mod)
        if not m:
            continue
        lesson = importlib.import_module(f"{__name__}.{mod}").LESSON
        lesson.id = mod
        lesson.number = int(m.group(1))
        lessons.append(lesson)
    return lessons
