"""Questions about the current step, answered by Claude through the `claude` command line tool."""

from __future__ import annotations

import asyncio
import json
import os
import signal
import textwrap
from dataclasses import dataclass
from typing import AsyncIterator

from .course import Course, Outcome
from .kube import STATE_DIR
from .lesson import Page, Quiz, Task

# Enough for a manifest or `kubectl describe`; the end of the output is kept.
MAX_OUTPUT = 8000

SYSTEM = """\
You answer questions from a learner working through k8stutor, an interactive Kubernetes course in the \
terminal. The course is geared towards Linux system administrators, and the learner practises on a local \
kind cluster with one control plane and two workers.

Each message gives you the lesson up to the learner's current step, what they have done on that step, and \
their question. You cannot run commands or see the cluster: rely on the command output you are given, and \
when you need to see more, name the kubectl command the learner should run.

Answer the question first, in a few short paragraphs at most. Use Markdown with short code blocks, and no \
headings or tables, because the answer appears in a small terminal pane. Relate the answer to the current \
step where that helps. Say so when something is covered by neither the lesson nor your knowledge.

The reference solution or answer is there so that you do not mislead the learner. While the step is not \
done, do not state it or paraphrase it. Explain the idea or point to the next thing to look at instead. \
If the learner explicitly asks for the solution, tell them to press Esc and then x, which shows it.
"""


class AskError(Exception):
    pass


@dataclass
class Turn:
    question: str
    answer: str = ""


def _reference(step) -> str:
    if isinstance(step, Task):
        return step.solution.strip()
    if isinstance(step, Quiz):
        # Computed answers need the cluster; the explanation is enough for those.
        known = "" if callable(step.answers) else "Accepted answers: " + ", ".join(step.answers)
        return "\n".join(p for p in (known, textwrap.dedent(step.explain).strip()) if p)
    return ""


def build_prompt(course: Course, turns: list[Turn], question: str,
                 output: str = "", result: Outcome | None = None) -> str:
    lesson, idx, step = course.lesson, course.idx, course.step
    kind = "reading page" if isinstance(step, Page) else "task" if isinstance(step, Task) else "question"
    parts = []

    def add(tag: str, text: str):
        if text.strip():
            parts.append(f"<{tag}>\n{text.strip()}\n</{tag}>")

    add("lesson", f"Lesson {lesson.number}: {lesson.title}. Namespace: {lesson.namespace or 'default'}.")
    add("earlier_steps", "\n\n".join(
        f"## Step {i}: {s.title}\n{textwrap.dedent(s.text).strip()}" for i, s in enumerate(lesson.steps[:idx], 1)))
    done = ", already done" if course.is_done(lesson, idx) else "" if isinstance(step, Page) else ", not done yet"
    add("current_step", f"## Step {idx + 1}: {step.title} ({kind}{done})\n{textwrap.dedent(step.text).strip()}")
    add("reference_solution", _reference(step))
    add("hints_shown", "\n".join(f"- {h}" for h in course.hints_shown()))
    if result:
        add("last_check", ("Passed: " if result.ok else "Failed: ") + result.message)
    if len(output) > MAX_OUTPUT:
        output = "(start cut off)\n" + output[-MAX_OUTPUT:]
    add("last_command", output)
    add("conversation", "\n\n".join(f"Learner: {t.question}\n\nYou: {t.answer}" for t in turns))
    add("question", question)
    return "\n\n".join(parts)


async def ask(prompt: str) -> AsyncIterator[str]:
    """Yield the answer in pieces as it is written. Raises AskError when there is none."""
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    try:
        # No tools, MCP servers or personal customizations: this only ever returns text.
        proc = await asyncio.create_subprocess_exec(
            "claude", "-p", "--safe-mode", "--strict-mcp-config", "--tools", "", "--no-session-persistence",
            "--effort", "low", "--system-prompt", SYSTEM,
            "--output-format", "stream-json", "--include-partial-messages", "--verbose",
            cwd=STATE_DIR, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True, limit=2**24,
        )
    except FileNotFoundError:
        raise AskError("Asking needs the `claude` command (Claude Code), which is not on your PATH.") from None
    assert proc.stdin is not None and proc.stdout is not None
    noise: list[str] = []
    answered = False
    try:
        try:
            proc.stdin.write(prompt.encode())
            await proc.stdin.drain()
            proc.stdin.close()
        except (BrokenPipeError, ConnectionResetError):
            pass  # it exited early; the reason is in its output
        async for raw in proc.stdout:
            line = raw.decode(errors="replace").strip()
            try:
                msg = json.loads(line)
            except json.JSONDecodeError:
                msg = None
            if not isinstance(msg, dict):
                noise.append(line)
                continue
            if msg.get("type") == "stream_event":
                delta = msg["event"].get("delta", {})
                if delta.get("type") == "text_delta" and delta["text"]:
                    answered = True
                    yield delta["text"]
            elif msg.get("type") == "result" and msg.get("is_error"):
                raise AskError(str(msg.get("result") or msg.get("subtype") or "unknown error"))
        rc = await proc.wait()
        if rc != 0 or not answered:
            raise AskError("\n".join(noise[-5:]).strip() or f"`claude` gave no answer (exit status {rc}).")
    finally:
        if proc.returncode is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
