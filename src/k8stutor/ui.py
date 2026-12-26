"""Plain terminal output for the command-line subcommands (selftest, cluster)."""

from __future__ import annotations

import os
import re
import shutil
import sys

COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ

_CODES = {
    "bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33",
    "blue": "34", "magenta": "35", "cyan": "36", "heading": "1;36", "code": "33",
}


def c(text: str, style: str) -> str:
    if not COLOR:
        return text
    return f"\033[{_CODES[style]}m{text}\033[0m"


def width() -> int:
    return min(shutil.get_terminal_size((90, 24)).columns, 96) - 2


def _inline(s: str) -> str:
    """Colour `code` and **bold** spans in a message."""
    s = re.sub(r"`([^`]+)`", lambda m: c(m.group(1), "code"), s)
    return re.sub(r"\*\*([^*]+)\*\*", lambda m: c(m.group(1), "bold"), s)


def ok(msg: str):
    print(c("✔ ", "green") + _inline(msg))


def bad(msg: str):
    print(c("✘ ", "red") + _inline(msg))


def info(msg: str):
    print(c("» ", "blue") + _inline(msg))


def rule(title: str = ""):
    w = width()
    if title:
        t = f" {title} "
        print(c("──" + t + "─" * max(0, w - len(t) - 2), "blue"))
    else:
        print(c("─" * w, "blue"))
