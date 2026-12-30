"""Full-screen terminal UI: a course dashboard and a paged lesson view with a live cluster panel."""

from __future__ import annotations

import asyncio
import os
import re
import shutil
import signal
import subprocess
import textwrap

from rich._wrap import divide_line
from rich.segment import Segment
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.content import Content
from textual.screen import ModalScreen, Screen
from textual.strip import Strip
from textual.style import Style
from textual.widgets import Footer, Input, Label, OptionList, RichLog, Static
from textual.widgets import Markdown as TextualMarkdown
from textual.widgets.markdown import MarkdownFence
from textual.widgets.option_list import Option

from . import ask, complete, concepts, links, live
from .course import SECTIONS, Course, Outcome
from .kube import CLUSTER, KUBECONFIG, Kube, KubeError, cluster_exists, env, open_shell
from .lesson import Lesson, Page, Quiz, Task

SHELL_PREFIX = 'k() { kubectl "$@"; }\n'

# Commands that need the real terminal: interactive kubectl flags, editors, pagers.
_INTERACTIVE_FLAGS = re.compile(r"\s-[a-z]*(it|ti)[a-z]*\b|\s--tty\b|(^|\s)(kubectl|k)\s+edit\b")
_INTERACTIVE_PROGRAMS = {"vi", "vim", "nvim", "nano", "emacs", "less", "more", "top", "htop", "watch",
                         "bash", "sh", "zsh", "ssh", "man", "k9s"}


def is_interactive(line: str) -> bool:
    if _INTERACTIVE_FLAGS.search(line):
        return True
    if line.startswith("!"):
        first = line[1:].strip().split(" ", 1)[0]
        return first.startswith("$") or os.path.basename(first) in _INTERACTIVE_PROGRAMS
    return False


def bar(done: int, total: int, width: int = 10) -> Text:
    filled = round(width * done / total) if total else 0
    t = Text("━" * filled, style="green")
    t.append("━" * (width - filled), style="grey30")
    return t


def pct(done: int, total: int) -> int:
    return round(100 * done / total) if total else 0


# ---------------------------------------------------------------- markdown


class WrappedCode(Content):
    """Code whose continuation lines are indented and marked. The marker is only drawn, so it is never copied."""

    MARKER = "↪ "

    def _rows(self, width: int, style_line=lambda y, line: line):
        """Yield (content, offset in the source line, source line number, indent) for each row on screen.

        The indent is None on the first row of a source line.
        """
        for y, line in enumerate(self.split(allow_blank=True)):
            line = style_line(y, line).expand_tabs(8)
            breaks = divide_line(line.plain, width)
            if not breaks:
                yield line.rstrip_end(width), 0, y, None
                continue
            first, rest = line.divide(breaks[:1])
            yield first.rstrip(), 0, y, None
            indent = min(len(line.plain) - len(line.plain.lstrip()), width // 2)
            offsets = divide_line(rest.plain, max(1, width - indent - len(self.MARKER)))
            for row, offset in zip(rest.divide(offsets), [0, *offsets]):
                yield row.rstrip(), breaks[0] + offset, y, indent

    def get_height(self, rules, width):
        return sum(1 for _ in self._rows(width)) if width else 0

    def render_strips(self, width, height, style, options):
        if not width:
            return []

        def style_line(y, line):
            if options.post_style is not None:
                line = line.stylize(options.post_style)
            if options.selection and options.selection_style and (span := options.selection.get_span(y)):
                start, end = span
                line = line.stylize(options.selection_style, start, len(line) if end == -1 else end)
            return line

        strips = []
        for row, x, y, indent in self._rows(width, style_line):
            segments = []
            if indent is not None:
                segments.append(Segment(" " * indent + self.MARKER, (style + Style(dim=True)).rich_style))
            for text, text_style in row.render(style, end="", parse_style=options.get_style):
                # The offset lets Textual map the mouse position to the source text.
                segments.append(Segment(text, (style + text_style).rich_style_with_offset(x, y)))
                x += len(text)
            strips.append(Strip(segments))
        return strips[:height]


class Fence(MarkdownFence):
    """A code block that wraps long lines, except in diagrams, where wrapping would break the drawing."""

    def __init__(self, markdown, token, code):
        super().__init__(markdown, token, code)
        self.set_class(self.lexer != "diagram", "wrap")

    @classmethod
    def highlight(cls, code, language, ansi=False, dark=False):
        content = super().highlight(code, language, ansi=ansi, dark=dark)
        return content if language == "diagram" else WrappedCode(content.plain, content.spans)


class Paragraph(TextualMarkdown.BLOCKS["paragraph_open"]):
    """A paragraph that can be coloured as a verdict when it starts with a check mark or cross."""

    def build_from_token(self, token):
        super().build_from_token(token)
        self.set_class(token.content.startswith("✔"), "right")
        self.set_class(token.content.startswith("✘"), "wrong")


class Markdown(TextualMarkdown):
    BLOCKS = {**TextualMarkdown.BLOCKS, "fence": Fence, "code_block": Fence, "paragraph_open": Paragraph}


# ---------------------------------------------------------------- confirm dialog


class Confirm(ModalScreen[bool]):
    BINDINGS = [("y", "answer(True)", "Yes"), ("n", "answer(False)", "No"), ("escape", "answer(False)", "Cancel")]

    def __init__(self, question: str):
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Label(self.question)
            yield Label(Text("y = yes   n = no", style="dim"))

    def action_answer(self, value: bool):
        self.dismiss(value)


# ---------------------------------------------------------------- warm-up


class WarmupScreen(ModalScreen):
    """A few recall questions from earlier lessons, one try each."""

    BINDINGS = [Binding("escape", "dismiss", "Skip")]

    def __init__(self, questions: list[tuple[Lesson, Quiz]]):
        super().__init__()
        self.questions = questions
        self.i = 0
        self.right = 0
        self.answered = False

    def compose(self) -> ComposeResult:
        with Vertical(id="warmup-box"):
            with VerticalScroll(id="warmup-scroll", can_focus=False):
                yield Markdown(id="warmup-question")
                yield Markdown(id="warmup-feedback")
            yield Input(id="warmup-input", placeholder="Type your answer and press Enter")

    def on_mount(self):
        self.query_one("#warmup-box").border_subtitle = "Esc: skip"
        self.show_question()

    def show_question(self):
        lesson, quiz = self.questions[self.i]
        self.answered = False
        self.query_one("#warmup-box").border_title = (
            f"WARM-UP {self.i + 1}/{len(self.questions)} · from lesson {lesson.number}: {lesson.title}")
        self.query_one("#warmup-question", Markdown).update(textwrap.dedent(quiz.text).strip("\n"))
        self.query_one("#warmup-feedback", Markdown).update("")
        inp = self.query_one("#warmup-input", Input)
        inp.value = ""
        inp.placeholder = "Type your answer and press Enter"
        inp.focus()

    @on(Input.Submitted, "#warmup-input")
    def submitted(self, event: Input.Submitted):
        event.stop()
        if self.answered:
            self.i += 1
            if self.i < len(self.questions):
                self.show_question()
            else:
                self.app.notify(f"Warm-up done: {self.right} of {len(self.questions)} right.")
                self.dismiss()
            return
        text = event.value.strip()
        if not text:
            return
        lesson, quiz = self.questions[self.i]
        right = self.app.course.answer_review(lesson, quiz, text)
        self.right += right
        self.answered = True
        head = "✔ **Correct.**" if right else f"✘ **Not quite.**\n\nThe answer is **{quiz.answers[0]}**. This one comes back in a later warm-up."
        self.query_one("#warmup-feedback", Markdown).update(f"---\n\n{head}\n\n{textwrap.dedent(quiz.explain).strip()}")
        event.input.value = ""
        event.input.placeholder = "Press Enter to continue"


# ---------------------------------------------------------------- concept map


class MapScreen(Screen):
    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("m", "app.pop_screen", "Back"),
        Binding("q", "app.pop_screen", "Back", show=False),
    ]

    def compose(self) -> ComposeResult:
        with VerticalScroll(id="map-scroll"):
            yield Static(id="map")
            yield Markdown(id="map-legend")
            yield Static(id="map-lesson")
        yield Footer()

    def on_mount(self):
        c: Course = self.app.course
        state = {}
        for l in c.lessons:
            state[l.id] = "done" if c.lesson_complete(l) else "todo"
        state[c.lesson.id] = "current"
        self.query_one("#map", Static).update(concepts.render(state))
        self.query_one("#map-legend", Markdown).update(concepts.LINKS)
        key = Text("\n Concept colors:  ")
        key.append("■ learned", style="bold green")
        key.append("   ")
        key.append(f" in this lesson ({c.lesson.number}) ", style="bold black on cyan")
        key.append("   ")
        key.append("■ not learned yet", style="grey54")
        mine = concepts.concepts_in(c.lesson.id)
        if mine:
            key.append(f"\n\n New in lesson {c.lesson.number} ({c.lesson.title}): ", style="bold")
            key.append(", ".join(mine), style="cyan")
        self.query_one("#map-lesson", Static).update(key)
        self.query_one("#map-scroll").focus()


# ---------------------------------------------------------------- links of a Pod


class LinksScreen(Screen):
    """Pick a Pod and see what owns it, what selects it and what it refers to."""

    BINDINGS = [
        Binding("escape", "app.pop_screen", "Back"),
        Binding("l", "app.pop_screen", "Back"),
        Binding("q", "app.pop_screen", "Back", show=False),
    ]

    def __init__(self, namespace: str):
        super().__init__()
        self.namespace = namespace
        self.objs: links.Objects | None = None

    def compose(self) -> ComposeResult:
        yield Static(id="links-title")
        with Horizontal(id="links-main"):
            yield OptionList(id="links-pods")
            with VerticalScroll(id="links-scroll"):
                yield Static(id="links-chain")
        yield Footer()

    def on_mount(self):
        self.query_one("#links-title", Static).update(Text.assemble(
            ("Links of a Pod", "bold"), (f"  namespace {self.namespace} · ", "dim"),
            ("━━▶ owns", links.OWNS), ("  ", ""), ("┄┄▶ selects", links.SELECTS), ("  ", ""),
            ("──▶ refers to", links.REFERS), ("  · refreshes every 2s", "dim"),
        ))
        self.query_one("#links-pods", OptionList).focus()
        self.refresh_links()
        self.set_interval(2, self.refresh_links)

    @work(exclusive=True, group="links")
    async def refresh_links(self):
        self.objs = await links.fetch(self.namespace)
        if not self.is_attached:
            return
        ol = self.query_one("#links-pods", OptionList)
        chain = self.query_one("#links-chain", Static)
        if self.objs.error:
            chain.update(Text(self.objs.error, style="red"))
            return
        pods = self.objs.pods()
        names = [p["metadata"]["name"] for p in pods]
        shown = [ol.get_option_at_index(i).id for i in range(ol.option_count)]
        current = shown[ol.highlighted] if ol.highlighted is not None and shown else None
        ol.clear_options()
        for p in pods:
            sym, style, _ = live.pod_status(p)
            label = Text.assemble((f"{sym} ", style), p["metadata"]["name"], no_wrap=True, overflow="ellipsis")
            ol.add_option(Option(label, id=p["metadata"]["name"]))
        if not names:
            chain.update(Text("No Pods in this namespace yet. Create some, and they appear here.", style="dim"))
            return
        ol.highlighted = names.index(current) if current in names else 0
        self._show()

    def _show(self):
        ol = self.query_one("#links-pods", OptionList)
        if self.objs is None or ol.highlighted is None or not ol.option_count:
            return
        pod = self.objs.get("Pod", ol.get_option_at_index(ol.highlighted).id)
        if pod:
            self.query_one("#links-chain", Static).update(links.chain(pod, self.objs))

    def on_option_list_option_highlighted(self, _event):
        self._show()


# ---------------------------------------------------------------- questions to Claude


class AskScreen(ModalScreen):
    """Ask about the current step. `turns` outlives the screen, so reopening it continues the conversation."""

    BINDINGS = [
        Binding("escape", "dismiss", "Back to the lesson"),
        Binding("up", "scroll(-1)", show=False),
        Binding("down", "scroll(1)", show=False),
        Binding("pageup", "scroll(-10)", show=False),
        Binding("pagedown", "scroll(10)", show=False),
    ]

    def __init__(self, course: Course, turns: list[ask.Turn], output: str, result: Outcome | None):
        super().__init__()
        self.course = course
        self.turns = turns
        self.output = output
        self.result = result
        self.answering = False

    def compose(self) -> ComposeResult:
        with Vertical(id="ask-box"):
            with VerticalScroll(id="ask-log", can_focus=False):
                yield Static(Text("Sent to Claude: this lesson up to the current step and its solution, hints you opened, "
                                  "your last command with its output, the last check result, and this conversation. "
                                  "The claude CLI adds your account email, working directory and system details.",
                                  style="dim"))
                for t in self.turns:
                    yield Static(Text(f"› {t.question}"), classes="ask-question")
                    yield Markdown(t.answer)
            yield Input(id="ask-input", placeholder="Ask about this step and press Enter")

    def on_mount(self):
        box = self.query_one("#ask-box")
        box.border_title = f"ASK · {self.course.step.title}"
        box.border_subtitle = "↑↓ PgUp PgDn scroll · Esc: back"
        self.query_one("#ask-input").focus()
        self.query_one("#ask-log").anchor()

    def action_scroll(self, lines: int):
        self.query_one("#ask-log").scroll_relative(y=lines, animate=False)

    @on(Input.Submitted, "#ask-input")
    def submitted(self, event: Input.Submitted):
        question = event.value.strip()
        if not question:
            return
        if self.answering:
            self.notify("Wait for the current answer first.", severity="warning")
            return
        event.input.value = ""
        self.answering = True
        self.answer(question)

    @work(group="ask")
    async def answer(self, question: str):
        prompt = ask.build_prompt(self.course, self.turns, question, self.output, self.result)
        log = self.query_one("#ask-log")
        waiting = Static(Text("⏳ Thinking...", style="dim"))
        md = Markdown()
        await log.mount(Static(Text(f"› {question}"), classes="ask-question"), waiting, md)
        log.anchor()
        text, finished = "", False
        stream = Markdown.get_stream(md)
        try:
            async for piece in ask.ask(prompt):
                waiting.display = False
                text += piece
                await stream.write(piece)
            finished = True
        except ask.AskError as e:
            await log.mount(Static(Text(f"✘ {e}", style="red")))
        finally:
            # Also reached when the screen closes mid-answer: keep what there is.
            if text:
                self.turns.append(ask.Turn(question, text if finished else text + " …\n\n*(stopped)*"))
            self.answering = False
            waiting.display = False
            await stream.stop()


# ---------------------------------------------------------------- dashboard


class Dashboard(Screen):
    BINDINGS = [
        Binding("enter", "open", "Open lesson", show=True),
        Binding("r", "reset", "Reset lesson"),
        Binding("w", "warmup", "Warm-up"),
        Binding("m", "map", "Concept map"),
        Binding("u", "cluster_up", "Create cluster"),
        Binding("q", "app.quit", "Quit"),
    ]

    def compose(self) -> ComposeResult:
        yield Static(id="dash-header")
        yield OptionList(id="outline")
        yield Static(id="dash-status")
        yield Footer()

    @property
    def course(self) -> Course:
        return self.app.course

    def on_mount(self):
        self.refresh_outline()
        self.check_cluster()

    def on_screen_resume(self):
        self.refresh_outline()

    def on_resize(self):
        self.refresh_outline()

    def refresh_outline(self):
        c = self.course
        done, total = c.course_progress()
        lessons_done = sum(c.lesson_complete(l) for l in c.lessons)
        head = Text("k8stutor", style="bold cyan")
        head.append("   Course progress ", style="bold")
        head.append(f"{pct(done, total):>3}%  ", style="bold green")
        head.append_text(bar(done, total, 40))
        head.append(f"\n{done} of {total} exercises · {lessons_done} of {len(c.lessons)} lessons complete", style="dim")
        self.query_one("#dash-header", Static).update(head)

        ol = self.query_one("#outline", OptionList)
        ol.clear_options()
        current = None
        index: dict[str, int] = {}
        by_id = {l.id: l for l in c.lessons}
        for title, ids in SECTIONS:
            ol.add_option(Option(Text(f"\n{title.upper()}", style="bold cyan"), disabled=True))
            for lid in ids:
                l = by_id.get(lid)
                if not l:
                    continue
                d, t = c.lesson_progress(l)
                is_current = l.id == c.lesson.id
                # Completion wins over "current": a finished lesson always shows its check mark.
                if d == t:
                    mark, base = "✔", "green"
                elif is_current:
                    mark, base = "▶", "cyan"
                else:
                    mark, base = " ", ""
                line = Text(f" {mark} ", style=base, no_wrap=True, overflow="ellipsis")
                title = l.title if len(l.title) <= 40 else l.title[:39] + "…"
                line.append(f"{l.number:>2}  {title:<40}", style="bold" if is_current else "")
                line.append_text(bar(d, t, 12))
                line.append(f" {d:>2}/{t:<2}", style="dim")
                room = self.app.size.width - 8
                if room - len(line) >= 20:
                    line.append(f"  {l.summary}", style="dim")
                line.truncate(max(20, room), overflow="ellipsis")
                ol.add_option(Option(line, id=l.id))
                index[l.id] = ol.option_count - 1
                if is_current:
                    current = ol.option_count - 1
        # Select where the learner continues: the current lesson, or the next unfinished
        # one once the current lesson is complete.
        if c.lesson_complete(c.lesson):
            nxt = next((l for l in c.lessons if l.number > c.lesson.number and not c.lesson_complete(l)), None)
            if nxt:
                current = index.get(nxt.id, current)
        if current is not None:
            ol.highlighted = current
        ol.focus()

    @work(thread=True, group="cluster-status")
    def check_cluster(self):
        try:
            exists = cluster_exists()
            nodes = len(Kube().list("nodes", ns=None)) if exists else 0
        except (KubeError, FileNotFoundError, OSError) as e:
            exists, nodes = False, str(e)
        self.app.call_from_thread(self._show_cluster, exists, nodes)

    def _show_cluster(self, exists: bool, nodes):
        self.cluster_ok = exists
        if exists:
            msg = Text(f"Cluster `{CLUSTER}`: running, {nodes} nodes", style="green")
        else:
            msg = Text("No practice cluster yet. Press u to create it (takes a minute or two).", style="yellow")
        self.query_one("#dash-status", Static).update(msg)
        self.refresh_bindings()

    def check_action(self, action: str, parameters) -> bool | None:
        if action == "cluster_up":
            return not getattr(self, "cluster_ok", True)
        return True

    def action_warmup(self):
        questions = self.course.warmup(n=5)
        if questions:
            self.app.push_screen(WarmupScreen(questions))
        else:
            self.notify("Nothing to repeat yet. Warm-ups use the recall questions of lessons you have done.")

    def _selected(self) -> Lesson | None:
        ol = self.query_one("#outline", OptionList)
        if ol.highlighted is None:
            return None
        opt = ol.get_option_at_index(ol.highlighted)
        return self.course.lesson_by_id(opt.id) if opt.id else None

    @on(OptionList.OptionSelected, "#outline")
    def selected(self, event: OptionList.OptionSelected):
        lesson = self.course.lesson_by_id(event.option.id)
        if lesson:
            self.app.open_lesson(lesson)

    def action_map(self):
        self.app.push_screen(MapScreen())

    def action_open(self):
        lesson = self._selected()
        if lesson:
            self.app.open_lesson(lesson)

    def action_reset(self):
        lesson = self._selected()
        if not lesson:
            return

        def done(yes: bool | None):
            if yes:
                self.notify(f"Resetting lesson {lesson.number}...")
                self.do_reset(lesson)

        self.app.push_screen(Confirm(f"Reset lesson {lesson.number} ({lesson.title})? This deletes its namespace and progress{'; your files are kept' if lesson.workdir else ' and files'}."), done)

    @work(thread=True, group="course")
    def do_reset(self, lesson: Lesson):
        self.course.reset(lesson)
        self.app.call_from_thread(self.refresh_outline)
        self.app.call_from_thread(self.notify, f"Lesson {lesson.number} reset.")

    def action_cluster_up(self):
        from .cli import cluster_cmd

        with self.app.suspend():
            rc = cluster_cmd(["up"])
            if rc == 0:
                self.course.forget_all_cluster_state()
            input("\nPress Enter to return to the tutor...")
        self.check_cluster()


# ---------------------------------------------------------------- lesson view


class CommandBar(Input):
    def check_consume_key(self, key: str, character: str | None) -> bool:
        # On a question the bar has focus from the start; `?` still opens Ask until something is typed.
        if key == "question_mark" and not self.value:
            return False
        return super().check_consume_key(key, character)


class LessonScreen(Screen):
    BINDINGS = [
        Binding("left", "prev", "Prev", priority=True),
        Binding("right", "next", "Next", priority=True),
        Binding("c", "check", "Check"),
        Binding("h", "hint", "Hint"),
        Binding("x", "solution", "Solution"),
        Binding("question_mark", "ask", "Ask", key_display="?", priority=True),
        # Every command starts with `k` or `!`, so typing one starts the command bar.
        # These are priority bindings: Textual runs those before it forwards the next
        # key, so a fast burst ("kubectl run ...") lands in the bar, not on shortcuts.
        # check_action turns them off while the bar has focus, so they type normally.
        Binding("colon", "command", "Command", priority=True),
        Binding("a", "command", "Answer", show=False, priority=True),
        Binding("k", "start_command('k')", show=False, priority=True),
        Binding("exclamation_mark", "start_command('!')", show=False, priority=True),
        Binding("s", "shell", "Shell"),
        Binding("v", "toggle_live", "Live"),
        Binding("o", "toggle_output", "Output"),
        Binding("z", "zoom_output", "Zoom"),
        Binding("m", "map", "Map"),
        Binding("l", "links", "Links"),
        Binding("d", "dashboard", "Dashboard"),
        Binding("r", "reset", "Reset"),
        Binding("q", "quit", "Quit"),
        Binding("escape", "escape", "Stop", priority=True),
        Binding("tab", "complete", show=False, priority=True),
        Binding("pageup", "page_output(-1)", show=False, priority=True),
        Binding("pagedown", "page_output(1)", show=False, priority=True),
        Binding("up", "history(-1)", show=False, priority=True),
        Binding("down", "history(1)", show=False, priority=True),
    ]

    def __init__(self, cleanup: Lesson | None = None):
        super().__init__()
        self.pending_cleanup = cleanup
        self.preparing: tuple[str, int] | None = None
        self.busy: str | None = None
        self.result: Outcome | None = None
        self.show_solution: str | None = None
        self.solution_armed = False
        self.proc: asyncio.subprocess.Process | None = None
        self.history: list[str] = []
        self.last_command: list[str] = []  # its command line and output, for questions to Claude
        self.cmd_start = 0  # line in #output where the last command begins
        self.hist_pos = 0
        self.tracker = live.Tracker()
        self.snap: live.Snapshot | None = None

    @property
    def course(self) -> Course:
        return self.app.course

    def compose(self) -> ComposeResult:
        with Horizontal(id="top"):
            yield Static(id="top-left")
            yield Static(id="top-right")
        yield Static(id="steps")
        with Horizontal(id="main"):
            with VerticalScroll(id="content"):
                yield Markdown(id="text")
                yield Markdown(id="feedback")
            with VerticalScroll(id="livebox"):
                yield Static(id="live")
        yield RichLog(id="output", wrap=False, markup=False, highlight=False, max_lines=2000)
        yield Static(id="completions")
        yield CommandBar(id="cmd", select_on_focus=False)
        yield Footer()

    def on_mount(self):
        box = self.query_one("#livebox")
        box.border_title = "LIVE"
        if self.app.size.width < 100:
            box.display = False
            self.notify("Live view hidden: the terminal is narrow. Press v to show it.")
        self.show_step()
        self.set_interval(2.0, self.poll_live)
        self.poll_live()

    # ------------------------------------------------------------ rendering

    def show_step(self):
        c = self.course
        l, s = c.lesson, c.step
        self.result, self.show_solution, self.solution_armed = None, None, False

        done, total = c.course_progress()
        self.query_one("#top-left", Static).update(Text(f"Lesson {l.number} · {l.title}", style="bold"))
        right = Text(f"course {pct(done, total)}% ", style="dim")
        right.append_text(bar(done, total, 20))
        self.query_one("#top-right", Static).update(right)
        self.render_steps()

        body = textwrap.dedent(s.text).strip("\n")
        if isinstance(s, Task):
            body += "\n\n---\n\n**Your turn.** Type the commands (just start with `kubectl` or `k`), then press **c** to check."
        elif isinstance(s, Quiz):
            body += f"\n\n---\n\n**Question.** {s.prompt}, then type it below and press Enter."
        else:
            body += "\n\n---\n\nPress **→** to continue."
        self.query_one("#text", Markdown).update(body)
        self.query_one("#content").scroll_home(animate=False)

        cmd = self.query_one("#cmd", Input)
        cmd.value = ""
        if isinstance(s, Quiz):
            cmd.placeholder = "Type your answer here (commands work too: kubectl …  k …  !shell)"
            self.set_focus(cmd)
        else:
            cmd.placeholder = "Start typing kubectl …, k … or !shell to run a command (Tab completes)"
            self.focus_text()
        self.render_feedback()
        self.query_one("#livebox").border_title = f"LIVE · namespace {l.namespace or 'kube-system'}"
        if self.pending_cleanup or c.needs_prepare():
            self.prepare()
        self.refresh_bindings()

    def render_steps(self):
        c = self.course
        l, i = c.lesson, c.idx
        t = Text(" ")
        for j, st in enumerate(l.steps):
            if j == i:
                t.append("◉", style="bold cyan")
            elif isinstance(st, Page):
                t.append("•", style="grey50")
            elif c.is_done(l, j):
                t.append("●", style="green")
            else:
                t.append("○", style="grey50")
            t.append(" ")
        s = c.step
        kind = "READ" if isinstance(s, Page) else "TASK" if isinstance(s, Task) else "QUESTION"
        t.append(f"  step {i + 1}/{len(l.steps)} · ", style="dim")
        t.append(s.title, style="bold")
        t.append(f"  [{kind}]", style={"READ": "grey50", "TASK": "yellow", "QUESTION": "magenta"}[kind])
        if c.is_done(l, i):
            t.append("  ✔ done", style="green")
        self.query_one("#steps", Static).update(t)

    def render_feedback(self, reveal: bool = False):
        """Redraw the feedback box; `reveal` scrolls down to it."""
        parts = []
        fb = self.query_one("#feedback", Markdown)
        fb.remove_class("ok", "bad", "hint", "busy")
        cls = None
        if self.busy:
            parts.append(f"⏳ {self.busy}")
            cls = "busy"
        hints = self.course.hints_shown()
        total = len(getattr(self.course.step, "hints", []))
        for n, h in enumerate(hints, 1):
            parts.append(f"**Hint {n}/{total}:** {h}")
            cls = cls or "hint"
        if self.show_solution:
            parts.append("**Solution:**\n\n" + self.show_solution)
            cls = "hint"
        if self.result:
            r = self.result
            if r.ok:
                text = f"✔ **{r.message}**"
                if r.explain:
                    text += "\n\n" + textwrap.dedent(r.explain).strip()
                last = self.course.idx == len(self.course.lesson.steps) - 1
                text += "\n\nPress **→** to " + ("finish the lesson." if last else "continue.")
                parts.append(text)
                cls = "ok"
            else:
                parts.append(f"✘ {r.message}")
                cls = "bad"
        fb.display = bool(parts)
        if cls:
            fb.add_class(cls)
        updated = fb.update("\n\n".join(parts))
        if reveal:
            self.scroll_to_feedback(updated)

    @work(group="reveal")
    async def scroll_to_feedback(self, updated):
        # Markdown mounts its new text asynchronously; scrolling earlier uses the old height.
        step = self.course.step
        await updated
        if self.is_attached and self.course.step is step:
            self.query_one("#content").scroll_end(animate=False)

    def refresh_header_progress(self):
        done, total = self.course.course_progress()
        right = Text(f"course {pct(done, total)}% ", style="dim")
        right.append_text(bar(done, total, 20))
        self.query_one("#top-right", Static).update(right)
        self.render_steps()

    # ------------------------------------------------------------ cluster work (threads)

    def _log(self, msg: str):
        if " failed:" in msg:
            self.app.call_from_thread(self._set_result, Outcome(False, msg))
        else:
            self.app.call_from_thread(self._set_busy, msg)

    def _set_busy(self, msg: str | None, reveal: bool = False):
        self.busy = msg
        self.render_feedback(reveal)

    def _set_result(self, outcome: Outcome):
        self.result = outcome
        self.render_feedback(reveal=True)
        self.refresh_header_progress()

    @work(thread=True, group="prepare")
    def prepare(self):
        self.preparing = (self.course.lesson.id, self.course.idx)
        self.app.call_from_thread(self._set_busy, "Preparing the cluster for this step...")
        try:
            if self.pending_cleanup:
                old, self.pending_cleanup = self.pending_cleanup, None
                self.course.cleanup_lesson(old, self._log)
            self.course.prepare(self._log)
        except KubeError as e:
            self.app.call_from_thread(self._set_result, Outcome(False, str(e)))
        finally:
            self.app.call_from_thread(self._prepared)

    def _prepared(self):
        self.busy = None
        self.render_feedback()
        # The learner may have moved on while setup ran. A setup that failed is not retried
        # until the step is opened again.
        c = self.course
        if (c.lesson.id, c.idx) != self.preparing and c.needs_prepare():
            self.prepare()

    def _guard(self) -> bool:
        if self.busy:
            self.notify("Wait a moment: the cluster is being prepared.", severity="warning")
            return False
        return True

    def action_check(self):
        s = self.course.step
        if isinstance(s, Page):
            self.notify("Nothing to check on this page. Press → to continue.")
            return
        if isinstance(s, Quiz):
            self.action_command()
            self.notify("This step is a question: type your answer and press Enter.")
            return
        if self._guard():
            self._set_busy("Checking...", reveal=True)
            self.run_check()

    @work(thread=True, group="grade")
    def run_check(self):
        outcome = self.course.check()
        self.app.call_from_thread(self._graded, outcome)

    @work(thread=True, group="grade")
    def run_answer(self, text: str):
        outcome = self.course.answer(text)
        self.app.call_from_thread(self._graded, outcome)

    def _graded(self, outcome: Outcome):
        self.busy = None
        self._set_result(outcome)
        if outcome.ok:
            self.focus_text()

    # ------------------------------------------------------------ navigation

    def check_action(self, action: str, parameters) -> bool | None:
        cmd = self.query_one("#cmd", Input)
        typing = self.focused is cmd
        if action in ("prev", "next"):
            # In the output pane the arrows scroll; elsewhere they change step.
            if self.focused is self.query_one("#output"):
                return False
            return not typing or cmd.value == ""
        if action == "ask":
            return not typing or cmd.value == ""
        if action in ("history", "complete", "page_output"):
            return typing
        if action in ("command", "start_command"):
            return not typing
        if action == "escape":
            return typing or self.proc is not None or self.has_class("zoomed")
        return True

    def action_prev(self):
        c = self.course
        if c.idx > 0:
            c.set_step(c.idx - 1)
            self.show_step()

    def action_next(self):
        c = self.course
        if c.idx < len(c.lesson.steps) - 1:
            c.set_step(c.idx + 1)
            self.show_step()
            return
        l = c.lesson
        if c.lesson_complete(l):
            self.app.notify(f"Lesson {l.number} complete: {l.title}.", title="Well done")
        else:
            todo = [str(i + 1) for i in c.gradable(l) if not c.is_done(l, i)]
            self.app.notify(f"End of lesson {l.number}. Unfinished steps: {', '.join(todo)}.", severity="warning")
        self.app.pop_screen()

    def action_quit(self):
        self.app.exit()

    def action_map(self):
        self.app.push_screen(MapScreen())

    def action_links(self):
        self.app.push_screen(LinksScreen(self.course.lesson.namespace or "kube-system"))

    def action_ask(self):
        c = self.course
        turns = self.app.asked.setdefault((c.lesson.id, c.idx), [])
        self.app.push_screen(AskScreen(c, turns, "\n".join(self.last_command), self.result))

    def action_dashboard(self):
        self.app.pop_screen()

    def action_hint(self):
        if not getattr(self.course.step, "hints", []):
            self.notify("No hints for this step." + ("" if isinstance(self.course.step, Page) else " Press x for the solution."))
            return
        if not self.course.next_hint():
            self.notify("No more hints. Press x to see the solution.")
        self.render_feedback(reveal=True)

    def action_solution(self):
        if isinstance(self.course.step, Page):
            self.notify("Nothing to solve on this page.")
            return
        if not self.solution_armed:
            self.solution_armed = True
            tip = " (Try h for a hint first.)" if self.course.hints_left() else ""
            self.notify("Press x again to show the solution." + tip)
            return
        self.load_solution()

    @work(thread=True, group="grade")
    def load_solution(self):
        try:
            text = self.course.solution()
        except KubeError as e:
            text = f"(could not compute the answer: {e})"
        self.app.call_from_thread(self._show_solution, text)

    def _show_solution(self, text: str):
        self.show_solution = text
        self.render_feedback(reveal=True)

    def action_reset(self):
        l = self.course.lesson

        def done(yes: bool | None):
            if yes:
                self.do_reset()

        self.app.push_screen(Confirm(f"Reset lesson {l.number}? This deletes its namespace{'; your files are kept' if l.workdir else ' and files'}. The lesson starts over."), done)

    @work(thread=True, group="prepare")
    def do_reset(self):
        self.app.call_from_thread(self._set_busy, "Resetting the lesson...")
        self.course.reset(log=self._log)
        self.app.call_from_thread(self._after_reset)

    def _after_reset(self):
        self.busy = None
        self.show_step()

    # ------------------------------------------------------------ live view

    def poll_live(self):
        if self.query_one("#livebox").display:
            self.fetch_live()

    @work(exclusive=True, group="live")
    async def fetch_live(self):
        ns = self.course.lesson.namespace or "kube-system"
        snap = await live.fetch(ns)
        if not self.is_attached:
            return  # the screen was closed while kubectl ran
        self.tracker.update(snap)
        self.snap = snap
        box = self.query_one("#livebox")
        self.query_one("#live", Static).update(live.render(snap, self.tracker, box.size.width - 2))

    def action_toggle_live(self):
        box = self.query_one("#livebox")
        box.display = not box.display
        if box.display:
            self.fetch_live()

    # ------------------------------------------------------------ commands

    def action_command(self):
        self.set_focus(self.query_one("#cmd", Input))

    def action_start_command(self, first: str):
        cmd = self.query_one("#cmd", Input)
        self.set_focus(cmd)
        cmd.value = first
        cmd.cursor_position = len(first)

    def focus_text(self):
        # While the output is zoomed the text is hidden, so focus the output instead.
        target = "#output" if self.has_class("zoomed") else "#content"
        self.set_focus(self.query_one(target))

    def action_toggle_output(self):
        out = self.query_one("#output", RichLog)
        if self.has_class("zoomed"):
            self.action_zoom_output()
        out.display = not out.display
        self._output_title()

    def action_zoom_output(self, keep_focus: bool = False):
        out = self.query_one("#output", RichLog)
        cmd = self.query_one("#cmd", Input)
        zoomed = not self.has_class("zoomed")
        self.set_class(zoomed, "zoomed")
        if zoomed:
            out.display = True
            if not keep_focus:
                self.set_focus(out)
            # Open at the start of the last command, like a pager.
            self.call_after_refresh(out.scroll_to, y=self.cmd_start, animate=False)
        elif self.focused is not cmd:
            self.focus_text()
        self._output_title()

    def action_page_output(self, direction: int):
        """PgUp/PgDn in the command bar: zoom the output and page through it, keep typing focus."""
        out = self.query_one("#output", RichLog)
        if not out.lines:
            return
        if not self.has_class("zoomed"):
            self.action_zoom_output(keep_focus=True)
            return
        if direction < 0:
            out.scroll_page_up(animate=False)
        else:
            out.scroll_page_down(animate=False)

    def _output_title(self):
        out = self.query_one("#output", RichLog)
        n = max(0, len(out.lines) - self.cmd_start - 1)
        if self.has_class("zoomed") and self.focused is self.query_one("#cmd"):
            hint = "PgUp PgDn scroll · Esc: back"
        elif self.has_class("zoomed"):
            hint = "↑↓ PgUp PgDn Home End scroll · z or Esc: back"
        else:
            hint = "z: full screen · o: hide"
        out.border_title = f"OUTPUT · last command: {n} lines · {hint}" if out.lines else f"OUTPUT · {hint}"

    def action_escape(self):
        box = self.query_one("#completions", Static)
        if box.display:
            box.display = False
            return
        if self.proc is not None:
            try:
                os.killpg(self.proc.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            return
        if self.has_class("zoomed"):
            self.action_zoom_output()
            return
        self.focus_text()

    def action_history(self, delta: int):
        if not self.history:
            return
        self.hist_pos = max(0, min(len(self.history), self.hist_pos + delta))
        cmd = self.query_one("#cmd", Input)
        cmd.value = self.history[self.hist_pos] if self.hist_pos < len(self.history) else ""
        cmd.cursor_position = len(cmd.value)

    # ------------------------------------------------------------ tab completion

    def action_complete(self):
        cmd = self.query_one("#cmd", Input)
        line = cmd.value[: cmd.cursor_position]
        self.run_completion(line, cmd.value)

    @work(exclusive=True, group="complete")
    async def run_completion(self, line: str, value: str):
        result = await complete.complete(line, self.course.lesson_dir())
        cmd = self.query_one("#cmd", Input)
        if cmd.value != value or result is None:
            return  # the learner kept typing, or this is not a command
        values = [v for v, _ in result.items if v.startswith(result.word)]
        if not values:
            self.show_completions(Text("no completions", style="dim"))
            return
        if len(values) == 1:
            new = values[0]
            if not (result.nospace or new.endswith("/")):
                new += " "
        else:
            new = complete.common_prefix(values)
        rest = value[len(line):]
        head = line[: result.start] + new
        if head + rest != value:
            self._completing = True  # keep the list visible through this Changed event
            cmd.value = head + rest
        cmd.cursor_position = len(head)
        if len(values) > 1:
            self.show_completions(self._format_completions(result.items, result.word))
        else:
            self.query_one("#completions", Static).display = False

    def _format_completions(self, items: list[tuple[str, str]], word: str) -> Text:
        items = [(v, d) for v, d in items if v.startswith(word)]
        width = max(20, self.size.width - 4)
        t = Text()
        if any(d for _, d in items):
            # Subcommands come with descriptions: one per line, like kubectl's own help.
            col = min(24, max(len(v) for v, _ in items) + 2)
            for v, d in items[:8]:
                t.append(v.ljust(col), style="bold cyan")
                t.append((d or "")[: width - col] + "\n", style="dim")
            more = len(items) - 8
        else:
            col = min(40, max(len(v) for v, _ in items) + 2)
            per_row = max(1, width // col)
            shown = items[: per_row * 4]
            for i, (v, _) in enumerate(shown):
                t.append(v.ljust(col) if (i + 1) % per_row else v + "\n", style="cyan")
            more = len(items) - len(shown)
        if more > 0:
            t.append(f"\n… {more} more, type more letters to narrow down", style="dim")
        t.rstrip()
        return t

    def show_completions(self, content):
        box = self.query_one("#completions", Static)
        box.update(content)
        box.display = True

    @on(Input.Changed, "#cmd")
    def input_changed(self, event: Input.Changed):
        if getattr(self, "_completing", False):
            self._completing = False
            return
        self.query_one("#completions", Static).display = False

    @on(Input.Submitted, "#cmd")
    def submitted(self, event: Input.Submitted):
        line = event.value.strip()
        event.input.value = ""
        self.query_one("#completions", Static).display = False
        if not line:
            return
        if not self.history or self.history[-1] != line:
            self.history.append(line)
        self.hist_pos = len(self.history)
        if line.startswith("!") or re.match(r"^(kubectl|k)(\s|$)", line):
            self.run_command(line)
            # Hand the keyboard back to the shortcuts (c to check, and so on). On a
            # question the learner usually types the answer next, so stay in the bar.
            if not isinstance(self.course.step, Quiz):
                self.focus_text()
        elif isinstance(self.course.step, Quiz):
            if self._guard():
                self._set_busy("Checking your answer...", reveal=True)
                self.run_answer(line)
        else:
            self.notify("Commands start with kubectl, k, or ! for any other shell command.", severity="warning")

    def run_command(self, line: str):
        script = SHELL_PREFIX + (line[1:] if line.startswith("!") else line)
        cwd = self.course.lesson_dir()
        cwd.mkdir(parents=True, exist_ok=True)
        if is_interactive(line):
            with self.app.suspend():
                print(f"\033[36m$ {line}\033[0m  (the tutor resumes when this command exits)\n")
                subprocess.run(["bash", "-c", script], cwd=cwd, env=env())
            self.fetch_live()
            return
        if self.proc is not None:
            self.notify("A command is still running. Press Esc to stop it.", severity="warning")
            return
        out = self.query_one("#output", RichLog)
        out.display = True
        if out.lines:
            out.write(Text(""))
        self.cmd_start = len(out.lines)
        self.last_command = [f"$ {line}"]
        out.write(Text(f"$ {line}", style="bold cyan"))
        self._output_title()
        self.stream(script, str(cwd))

    @work(group="cmd")
    async def stream(self, script: str, cwd: str):
        out = self.query_one("#output", RichLog)
        proc = await asyncio.create_subprocess_exec(
            "bash", "-c", script, cwd=cwd, env=env(),
            stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT, start_new_session=True,
        )
        self.proc = proc
        self.refresh_bindings()
        try:
            assert proc.stdout is not None
            async for raw in proc.stdout:
                text = raw.decode(errors="replace").rstrip("\n")
                out.write(Text(text))
                self.last_command.append(text)
            rc = await proc.wait()
            if rc not in (0, -signal.SIGTERM):
                out.write(Text(f"(exit status {rc})", style="red"))
            elif rc == -signal.SIGTERM:
                out.write(Text("(stopped)", style="yellow"))
        finally:
            self.proc = None
            if proc.returncode is None:
                # Cancelled, e.g. the learner left the lesson during `kubectl get -w`.
                try:
                    os.killpg(proc.pid, signal.SIGTERM)
                except ProcessLookupError:
                    pass
            if self.is_attached:
                self.refresh_bindings()
                self._output_title()
        if self.is_attached:
            self.fetch_live()

    def action_shell(self):
        d = self.course.lesson_dir()
        d.mkdir(parents=True, exist_ok=True)
        sh = os.environ.get("SHELL", "/bin/bash")
        envs = [f"KUBECONFIG={KUBECONFIG}", "K8STUTOR=1"]
        if os.environ.get("REX_BLOCK") and shutil.which("rex"):
            cmd = ["rex", "run", "--split=below", "--ratio", "40", "-b", os.environ["REX_BLOCK"],
                   "--shell=none", "--", "env", *envs, "sh", "-c", 'cd "$1" && exec "$2"', "sh", str(d), sh]
        elif os.environ.get("TMUX") and shutil.which("tmux"):
            cmd = ["tmux", "split-window", "-v", "-l", "40%", "-c", str(d), "env", *envs, sh]
        else:
            with self.app.suspend():
                print(f"Shell in {d} with KUBECONFIG={KUBECONFIG}. Type `exit` to return to the tutor.\n")
                open_shell(d)
            return
        r = subprocess.run(cmd, capture_output=True, text=True)
        if r.returncode == 0:
            self.notify("Opened a shell below, already pointed at the tutor cluster.")
        else:
            self.notify(f"Could not open a shell: {(r.stderr or r.stdout).strip()}", severity="error")


# ---------------------------------------------------------------- app

CSS = """
Screen { background: $background; }
#dash-header { padding: 1 2 0 2; height: auto; }
#map-scroll { padding: 1 2; }
#map { width: auto; }
#map-legend { margin: 1 0 0 0; max-width: 90; }
#links-title { height: 1; background: $boost; padding: 0 1; }
#links-main { height: 1fr; }
#links-pods { width: 38; height: 1fr; border: none; border-right: solid $panel-lighten-1; background: $background; }
#links-scroll { width: 1fr; padding: 0 2; }
#outline { height: 1fr; margin: 1 1 0 1; border: none; background: $background; }
#outline > .option-list--option { padding: 0 1; }
#dash-status { padding: 0 2; height: 1; }

#top { height: 1; background: $boost; padding: 0 1; }
#top-left { width: 1fr; }
#top-right { width: auto; }
#steps { height: 1; padding: 0 1; margin-bottom: 1; }
#main { height: 1fr; }
#content { width: 3fr; padding: 0 2 0 1; }
#text { margin: 0; }
#feedback { margin: 1 0 1 0; padding: 0 1; border: round $panel-lighten-2; display: none; }
#feedback.ok { border: round $success; }
#feedback.bad { border: round $error; }
#feedback.hint { border: round $secondary; }
#feedback.busy { border: round $warning; }
#feedback Paragraph.right, #warmup-feedback Paragraph.right { color: $text-success; }
#feedback Paragraph.wrong, #warmup-feedback Paragraph.wrong { color: $text-error; }
#livebox { width: 2fr; max-width: 60; border: round $primary-darken-1; border-title-color: $text-muted; padding: 0 1; }
#output { height: 40%; min-height: 8; border-top: solid $panel-lighten-1; border-title-color: $text-muted; display: none; padding: 0 1; }
#output:focus { border-top: solid $accent; }
LessonScreen.zoomed #main, LessonScreen.zoomed #steps { display: none; }
LessonScreen.zoomed #output { height: 1fr; }
#cmd { margin: 0 0; }
#completions { display: none; height: auto; max-height: 10; padding: 0 2; background: $boost; }
AskScreen { align: center middle; }
#ask-box { width: 90%; max-width: 110; height: 85%; border: round $accent; background: $surface; padding: 0 1; }
#ask-log { height: 1fr; }
#ask-log Markdown { margin: 0; }
WarmupScreen { align: center middle; }
#warmup-box { width: 90%; max-width: 90; height: 24; border: round $accent; background: $surface; padding: 1 2 0 2; }
#warmup-scroll { height: 1fr; }
Fence.wrap { overflow: hidden; }
Fence.wrap > Label { width: 1fr; }
.ask-question { margin: 1 0; color: $accent; text-style: bold; }
Confirm { align: center middle; }
CommandPalette > Vertical { width: 80; max-width: 90%; }
#dialog { width: 70; height: auto; padding: 1 2; border: thick $warning; background: $surface; }
#dialog Label { width: 100%; }
"""


class TutorApp(App):
    TITLE = "k8stutor"
    CSS = CSS

    def __init__(self):
        super().__init__()
        self.course = Course()
        # Questions asked in this session, by lesson id and step index.
        self.asked: dict[tuple[str, int], list[ask.Turn]] = {}

    def on_mount(self):
        self.push_screen(Dashboard())

    def open_lesson(self, lesson: Lesson):
        n = self.course.rewritten(lesson)
        if not n:
            self._open_lesson(lesson)
            return

        def done(yes: bool | None):
            if yes:
                self.start_over(lesson)
            else:
                self.course.keep(lesson)
                self._open_lesson(lesson)

        lost = "" if lesson.workdir else " and its files"
        self.push_screen(Confirm(
            f"{n} exercise{'s' if n > 1 else ''} in lesson {lesson.number} changed since you did {'them' if n > 1 else 'it'}. "
            f"Start the lesson over? That deletes its namespace{lost}. With `n` it opens as you left it."), done)

    @work(thread=True, group="course")
    def start_over(self, lesson: Lesson):
        self.call_from_thread(self.notify, f"Resetting lesson {lesson.number}...")
        self.course.reset(lesson)
        self.call_from_thread(self._open_lesson, lesson)

    def _open_lesson(self, lesson: Lesson):
        old = self.course.select_lesson(lesson)
        self.push_screen(LessonScreen(cleanup=old))
        # The lesson is prepared behind the warm-up.
        if questions := self.course.lesson_warmup():
            self.push_screen(WarmupScreen(questions))


def run():
    TutorApp().run()
