"""Terminal output: a small Markdown subset rendered with ANSI colours."""

from __future__ import annotations

import os
import re
import shutil
import sys
import textwrap

COLOR = sys.stdout.isatty() and "NO_COLOR" not in os.environ

_CODES = {
    "bold": "1", "dim": "2", "red": "31", "green": "32", "yellow": "33",
    "blue": "34", "magenta": "35", "cyan": "36", "heading": "1;36", "code": "33",
}


def c(text: str, style: str) -> str:
    if not COLOR:
        return text
    return f"\033[{_CODES[style]}m{text}\033[0m"


def prompt_c(text: str, style: str) -> str:
    """Like c(), for input() prompts: \\001/\\002 tell readline/libedit the escape codes are
    zero-width, otherwise it miscounts the prompt length and redraws edits in the wrong column."""
    if not COLOR:
        return text
    return f"\001\033[{_CODES[style]}m\002{text}\001\033[0m\002"


def width() -> int:
    return min(shutil.get_terminal_size((90, 24)).columns, 96) - 2


NBSP = " "


def _inline(s: str) -> str:
    """Apply `code` and **bold** after wrapping (ANSI codes would confuse textwrap)."""
    s = re.sub(r"`([^`]+)`", lambda m: c(m.group(1), "code"), s)
    s = re.sub(r"\*\*([^*]+)\*\*", lambda m: c(m.group(1), "bold"), s)
    return s.replace(NBSP, " ")


def _protect(s: str) -> str:
    # Keep inline code spans on one line when wrapping.
    return re.sub(r"`[^`]+`", lambda m: m.group(0).replace(" ", NBSP), s)


_BULLET = re.compile(r"^(\s*)([-*]|\d+\.)\s+")


def render(text: str) -> str:
    lines = textwrap.dedent(text).strip("\n").splitlines()
    w = width()
    out: list[str] = []
    para: list[str] = []
    indent = ("", "")

    def flush():
        nonlocal para, indent
        if para:
            joined = _protect(" ".join(x.strip() for x in para))
            wrapped = textwrap.wrap(
                joined, w, initial_indent=indent[0], subsequent_indent=indent[1],
                break_on_hyphens=False, break_long_words=False,
            )
            out.extend(_inline(x) for x in wrapped)
        para, indent = [], ("", "")

    in_code = False
    for line in lines:
        if line.lstrip().startswith("```"):
            flush()
            in_code = not in_code
            continue
        if in_code:
            out.append("    " + c(line, "code"))
            continue
        if not line.strip():
            flush()
            out.append("")
            continue
        if line.startswith("#"):
            flush()
            out.append(c(line.lstrip("#").strip(), "heading"))
            continue
        m = _BULLET.match(line)
        if m:
            flush()
            lead = m.group(1)
            marker = "•" if m.group(2) in "-*" else m.group(2)
            indent = (f"{lead}  {marker} ", lead + " " * (len(marker) + 3))
            para = [line[m.end():]]
            continue
        para.append(line)
    flush()
    return "\n".join(out)


def say(text: str = ""):
    print(render(text) if text else "")


def ok(msg: str):
    print(c("✔ ", "green") + _inline(_protect(msg)))


def bad(msg: str):
    print(c("✘ ", "red") + _inline(_protect(msg)))


def info(msg: str):
    print(c("» ", "blue") + _inline(_protect(msg)))


def rule(title: str = ""):
    w = width()
    if title:
        t = f" {title} "
        print(c("──" + t + "─" * max(0, w - len(t) - 2), "blue"))
    else:
        print(c("─" * w, "blue"))
