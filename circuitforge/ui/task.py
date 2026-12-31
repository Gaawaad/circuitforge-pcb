"""Tasks that the assistant works through in several steps, as the conversation shows them."""

from __future__ import annotations

import threading
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from html import escape
from typing import TYPE_CHECKING

from ..ai.agent import MOST_STEPS, Agent, End, Ended, Entry, Progress, Tool, as_text, for_preview
from ..ai.context import Scope
from ..ai.prompts import Exchange
from ..ai.router import KINDS, Candidate, Kind, Router
from .ai_dialogs import DataDialog, Receiver
from .ai_settings import Job
from .widgets import plural

if TYPE_CHECKING:
    from .assistant import AssistantPanel

LABELS = {
    Tool.CHANGE: "Tried on a copy",
    Tool.UNDO: "Taken back",
    Tool.CALCULATE: "Calculated",
    Tool.SIMULATE: "Simulated",
    Tool.LOOK: "Looked closer",
}
MOST_LINES = 12  # of a result
LONGEST_LINE = 240  # characters
NOT_SHOWN = ("Power at the end:", "Simulation with ngspice:")
CHANGED = "The design was changed meanwhile, so the task starts again from the design as it is now."


@dataclass(slots=True)
class _Open:
    """The task at hand."""

    agent: Agent
    candidates: list[Candidate]
    seen: tuple  # which state of the design it started from
    block: int  # its place in the conversation
    asked: str = ""  # a question that waits for the user
    said: list[str] = field(default_factory=list)  # questions with their answers
    tokens: int = 0
    steps: int = 0
    progress: Progress = field(default_factory=Progress)  # what is known on the thread of the window


class Worker:
    """Starts tasks, shows how they go on, and brings the result to the preview."""

    def __init__(self, panel: AssistantPanel) -> None:
        self.panel = panel
        self._task: _Open | None = None
        self.running = False

    @property
    def waiting(self) -> bool:
        """Whether the next message answers a question of the assistant."""
        return bool(self._task and self._task.asked and not self.running)

    def forget(self) -> None:
        self._task, self.running = None, False

    # -- starting ---------------------------------------------------------

    def start(self, goal: str) -> bool:
        """Returns False when nothing was started, for a reason that keeps the text in place."""
        panel = self.panel
        panel.learner.look_back()
        ai, scope = panel.ai, panel._scope()
        if not ai.connected:
            panel._note("No AI service is connected. Choose one in the AI settings. Everything else works without.")
            return False
        if scope is Scope.SELECTION:
            now = panel.design()
            if not now.selected_parts and not now.selected_nets:
                panel._note("Select parts, wires or traces first, or choose other data.")
                return False
        candidates = ai.candidates(Kind.TASK)
        if not candidates:
            if ai.local_only:
                panel._note("The AI settings do not allow sending design data to other computers.")
            else:
                panel._note(
                    f"No service that is switched on is in the list “{KINDS[Kind.TASK][0]}” of the AI settings."
                )
            return False

        def show(allowed: list[Candidate], receivers: list[Receiver], local_first: bool) -> DataDialog:
            agent = self._agent(goal)
            context = agent.context(_limit(allowed))
            sent = agent.messages(context)
            return DataDialog(context, sent, receivers, True, panel.window_, local_first=local_first, steps=MOST_STEPS)

        allowed = panel.allow(candidates, panel._decided, show)
        if allowed is None:
            return False
        panel._add(f"<hr><p><b>{escape(goal).replace(chr(10), '<br>')}</b></p>")
        self._begin(self._agent(goal), allowed)
        return True

    def _agent(self, goal: str) -> Agent:
        panel = self.panel
        window, scope = panel.window_, panel._scope()
        design = panel.design()
        board, sheet = window.fixer.copies()
        design = replace(design, board=board, schematic=sheet)
        return Agent(
            goal,
            design,
            Scope.ALL if scope is Scope.AUTO else scope,
            panel.state.follow,
            window.link.automatic,
            window.simulation.engine_path(),
            list(panel.history),
            panel.ai.guidance(),
        )

    def _begin(self, agent: Agent, candidates: list[Candidate]) -> None:
        panel = self.panel
        panel._blocks.append("")
        self._task = _Open(agent, candidates, panel.window_.fixer._now(), len(panel._blocks) - 1)
        self._run()

    def _run(self) -> None:
        task, panel, ai = self._task, self.panel, self.panel.ai
        assert task
        agent, candidates = task.agent, task.candidates
        stop = agent.stop = panel._stop = threading.Event()
        task.asked = ""

        def pause(seconds: float) -> bool:
            if not stop.is_set():
                job.said.emit(f"The service allows no more for the moment. Going on in {seconds:.0f} seconds…")
            return not stop.wait(seconds)

        router = Router(
            candidates,
            ai.records,
            ai.transport,
            ai.healthiest,
            say=lambda text: job.said.emit(text),
            pause=pause,
            wanted=lambda: not stop.is_set(),
        )

        def tell(progress: Progress) -> None:
            job.news.emit(progress)

        agent.tell = tell
        job = Job(lambda: agent.run(router, _limit(candidates)), panel, "working on the task")
        job.news.connect(lambda progress: self._news(job, task, progress))
        self.running = True
        panel._waiting = "Planning the task…"
        self._draw(task)
        panel._start(job, candidates, lambda ended: self._ended(job, task, ended))

    # -- going on ---------------------------------------------------------

    def reply(self, text: str) -> None:
        """The answer of the user to a question."""
        task, panel = self._task, self.panel
        assert task
        said = f"You asked: {task.asked}\nThe user answered: {text}"
        task.said.append(said)
        panel._add(f"<p><b>{escape(text)}</b></p>")
        self._go_on(text)

    def _go_on(self, answer: str = "") -> None:
        task, panel = self._task, self.panel
        assert task
        if panel.window_.fixer._now() == task.seen:
            if answer:
                task.agent.answer(answer)
        else:
            panel._note(CHANGED)
            agent = self._agent(task.agent.goal)
            for said in task.said:
                agent.answer(said)
            task.agent, task.progress = agent, agent.progress
            task.seen = panel.window_.fixer._now()
        # What follows is shown below, so the earlier steps stay where they are.
        panel._blocks.append("")
        task.block = len(panel._blocks) - 1
        task.steps = len(task.agent.progress.entries)
        self._run()

    def follow(self, what: str) -> None:
        """A link in the conversation was clicked."""
        if self.panel.busy or not self._task:
            return
        if what == "go-on":
            self._go_on()
        elif what == "end":
            task = self._task
            self._task = None
            self._close(task, "The task was ended.")

    # -- what comes back --------------------------------------------------

    def _news(self, job: Job, task: _Open, progress: Progress) -> None:
        if job is not self.panel._job:
            return
        task.progress = progress
        if progress.candidate:
            self.panel.ai.count(progress.candidate.provider, progress.usage)
            task.tokens += (progress.usage.sent or 0) + (progress.usage.received or 0)
        self._draw(task)

    def stopped(self, text: str = "Stopped. The service may still count the last question.") -> None:
        """The user pressed Stop, or something went wrong. What was found so far can still be used."""
        task = self._task
        self.forget()
        if task:
            self._close(task, text)

    def _close(self, task: _Open, text: str) -> None:
        """End a task that is not finished, and offer what there is."""
        panel, kept = self.panel, task.progress.kept
        panel._note(text)
        if kept:
            changes, cache = for_preview(kept)
            panel._add(f"<p>These changes were tried so far.</p>{panel.proposal(changes, cache)}")
        panel.history.append(Exchange(task.agent.goal, f"Not finished. {as_text(task.progress)}"))

    def _ended(self, job: Job, task: _Open, ended: Ended) -> None:
        panel = self.panel
        if job is not panel._job:
            return
        panel._drop_job()
        self.running = False
        task.progress = ended.progress
        self._draw(task)
        if ended.progress.candidate:
            panel._look_up_limits(ended.progress.candidate)
        muted = panel._theme.muted
        end = '<a href="cf:task:end">End the task</a>'
        go_on = f'<p><a href="cf:task:go-on">Go on</a> &nbsp; {end}</p>'
        match ended.how:
            case End.QUESTION:
                task.asked = ended.say
                hint = f'<p style="color:{muted}">Type your answer below. {end}</p>'
                panel._add(f"<p>{_rich(ended.say)}</p>{hint}")
                panel.input.setFocus()
            case End.LIMIT:
                panel._add(f"<p>The task is not finished after {plural(MOST_STEPS, 'step')} at most.</p>{go_on}")
            case End.TROUBLE:
                assert ended.error
                panel.show_error(ended.error)
                panel._add(go_on)
            case End.DONE:
                self._task = None
                self._done(task, ended)

    def _done(self, task: _Open, ended: Ended) -> None:
        panel, kept = self.panel, ended.progress.kept
        rows = [f"<p>{_rich(ended.say)}</p>"]
        changes, cache = for_preview(kept)
        panel.learner.failed(changes, task.agent.failed)
        if kept:
            rows.append(panel.proposal(changes, cache))
        notes = []
        if who := ended.progress.candidate:
            notes.append(f"Written by {who.model} on {who.name}. AI can be wrong, so check before you rely on it.")
        if any(e.tool in (Tool.CALCULATE, Tool.SIMULATE) and e.good for e in ended.progress.entries):
            notes.append("The results of calculations and simulations above come from the program, not from the AI.")
        if ended.left_out:
            notes.append(f"It did not see: {', '.join(ended.left_out)}.")
        if task.tokens:
            notes.append(f"{task.tokens:,} tokens used.")
        rows.append(f'<p style="color:{panel._theme.muted}; font-size:small">{escape(" ".join(notes))}</p>')
        panel._add("".join(rows))
        panel.offer_to_remember(ended.remember)
        panel.history.append(Exchange(task.agent.goal, f"{ended.say}\n{as_text(ended.progress)}"[:1500]))
        if kept:
            panel.preview(changes, True, cache)

    # -- showing it -------------------------------------------------------

    def _draw(self, task: _Open) -> None:
        panel = self.panel
        if task.block < len(panel._blocks):
            panel._blocks[task.block] = self._html(task.progress, task.steps)
            panel.rebuild()

    def _html(self, progress: Progress, first: int) -> str:
        theme = self.panel._theme
        rows = []
        if progress.plan:
            points = []
            for number, text in enumerate(progress.plan):
                mark = "✓" if number < progress.done else "▸" if number == progress.done and self.running else "○"
                tone = theme.muted if number < progress.done else theme.text
                points.append(f'<span style="color:{tone}">{mark} {escape(text)}</span>')
            rows.append(f"<p>{'<br>'.join(points)}</p>")
        rows += [self._entry(e) for e in progress.entries[first:]]
        return "".join(rows)

    def _entry(self, entry: Entry) -> str:
        theme = self.panel._theme
        head = escape(entry.say)
        if entry.tool:
            head = f"<b>{LABELS[entry.tool]}</b>{f': {head}' if head else ''}"
        lines = entry.result.splitlines()
        if entry.tool is Tool.SIMULATE and entry.good:  # the model gets all of it, the user reads what was asked for
            lines = [t for t in lines if not t.startswith(NOT_SHOWN)]
        shown = [escape(t if len(t) <= LONGEST_LINE else f"{t[:LONGEST_LINE]}…") for t in lines[:MOST_LINES]]
        if len(lines) > MOST_LINES:
            shown.append(f"and {len(lines) - MOST_LINES} more lines")
        tone = theme.muted if entry.good else theme.warning
        body = f'<br><span style="color:{tone}">{"<br>".join(shown)}</span>' if shown else ""
        return f"<p>{head}{body}</p>"


def _limit(candidates: Sequence[Candidate]) -> int:
    return max(c.data_limit for c in candidates)


def _rich(text: str) -> str:
    from .assistant import _rich as rich

    return rich(text)
