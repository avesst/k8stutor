"""Tab completion for the command bar.

kubectl lines use kubectl's own completion engine (`kubectl __complete`, the hidden
command behind its bash/zsh completion), so subcommands, flags, flag values and
resource names from the cluster all work. `!` shell lines complete commands from
PATH and file names in the lesson directory.
"""

from __future__ import annotations

import asyncio
import os
import shlex
from dataclasses import dataclass
from pathlib import Path

from .kube import env

# Cobra completion directives (bit flags on the last output line, ":<n>").
_ERROR, _NOSPACE, _NOFILE, _FILEEXT, _DIRS = 1, 2, 4, 8, 16


@dataclass
class Completion:
    start: int  # index in the line where the word being completed starts
    word: str  # the partial word
    items: list[tuple[str, str]]  # (value, description)
    nospace: bool = False


def _split(line: str) -> tuple[list[str], str, int]:
    """Words before the cursor word, the cursor word, and where it starts."""
    start = len(line) - len(line.split(" ")[-1]) if line and not line.endswith(" ") else len(line)
    word = line[start:]
    try:
        before = shlex.split(line[:start])
    except ValueError:  # unbalanced quote
        before = line[:start].split()
    return before, word, start


def _files(word: str, cwd: Path, exts: list[str] | None = None, dirs_only: bool = False) -> list[tuple[str, str]]:
    path = Path(os.path.expanduser(word))
    base = path if word.endswith("/") else path.parent
    prefix = "" if word.endswith("/") else path.name
    folder = base if base.is_absolute() else cwd / base
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        return []
    shown = word[: len(word) - len(prefix)]
    out = []
    for e in entries:
        if not e.name.startswith(prefix) or (e.name.startswith(".") and not prefix.startswith(".")):
            continue
        if e.is_dir():
            out.append((shown + e.name + "/", ""))
        elif not dirs_only and (not exts or e.suffix.lstrip(".") in exts):
            out.append((shown + e.name, ""))
    return out


_path_cache: list[str] | None = None


def _commands(prefix: str) -> list[tuple[str, str]]:
    global _path_cache
    if _path_cache is None:
        names = set()
        for d in os.environ.get("PATH", "").split(":"):
            try:
                names.update(n for n in os.listdir(d) if os.access(os.path.join(d, n), os.X_OK))
            except OSError:
                pass
        _path_cache = sorted(names)
    return [(n, "") for n in _path_cache if n.startswith(prefix)]


async def _kubectl(before: list[str], word: str, cwd: Path) -> tuple[list[tuple[str, str]], bool]:
    proc = await asyncio.create_subprocess_exec(
        "kubectl", "__complete", *before[1:], word,
        stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL, env=env(), cwd=cwd,
    )
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=5)
    except asyncio.TimeoutError:
        proc.kill()
        return [], False
    lines = out.decode(errors="replace").splitlines()
    directive = 0
    if lines and lines[-1].startswith(":"):
        try:
            directive = int(lines.pop()[1:])
        except ValueError:
            pass
    items = []
    for ln in lines:
        # Cobra may print notes such as "_activeHelp_ ..." meant for interactive shells.
        if not ln or ln.startswith("_activeHelp_"):
            continue
        value, _, desc = ln.partition("\t")
        items.append((value, desc))
    if directive & _ERROR:
        return [], False
    if directive & _FILEEXT:
        return _files(word, cwd, exts=[v for v, _ in items]), False
    if directive & _DIRS:
        return _files(word, cwd, dirs_only=True), False
    if not items and not directive & _NOFILE:
        return _files(word, cwd), False
    return items, bool(directive & _NOSPACE)


async def complete(line: str, cwd: Path) -> Completion | None:
    """Completions for the word at the end of `line`, or None if this is not a command."""
    if line.startswith("!"):
        before, word, start = _split(line[1:])
        start += 1
        if not before:
            return Completion(start, word, _commands(word))
        return Completion(start, word, _files(word, cwd))
    before, word, start = _split(line)
    if not before:
        # `k` is already a complete alias; only longer prefixes grow into "kubectl".
        if len(word) > 1 and "kubectl".startswith(word) and word != "kubectl":
            return Completion(start, word, [("kubectl", "")])
        return None
    if before[0] not in ("kubectl", "k"):
        return None
    items, nospace = await _kubectl(before, word, cwd)
    return Completion(start, word, items, nospace)


def common_prefix(values: list[str]) -> str:
    return os.path.commonprefix(values) if values else ""
