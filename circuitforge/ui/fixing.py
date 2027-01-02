"""Repairs from the rule checks and proposals of the assistant, always with a preview.

The work happens beside the window, which stays usable. A bar above the list of
problems shows how far it is, and the list shows it for every problem. Nothing
changes before the user has seen the result and pressed Apply. When the design
was edited meanwhile, only repairs that still fit are offered.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QDialog, QMessageBox

from ..ai.answers import Change
from ..ai.experience import Trial
from ..ai.proposals import Cache, Plan, from_repairs, plan
from ..core.checks import Issue, Severity
from ..core.drc_rules import RULES as BOARD_RULES
from ..core.forcing import can_force, force_all
from ..core.model import Board
from ..core.repairs import Progress, Repairs, own_via_limits, refit, repair, repair_all, still_open
from ..core.rule_ops import change_rules
from ..core.rules import LIMIT_LABELS, Limits
from ..core.schematic import Schematic, Symbol
from .ai_dialogs import ProposalDialog
from .ai_settings import Job
from .fix_bar import FixBar
from .issue_panel import Mark, Marks
from .widgets import plural

if TYPE_CHECKING:
    from .main_window import MainWindow

SIDES = ("schematic", "pcb")
REPAIRS = "These repairs were found. Nothing has been changed yet."
FORCED = (
    "These repairs may move other parts, draw their traces again or make the board larger. "
    "Nothing has been changed yet."
)
ARRANGED = "This arrangement was found. Nothing has been changed yet."
ROUTED = "These traces were found. Nothing has been changed yet."
TIDIED = "These traces can be drawn better. Nothing has been changed yet."
MATCHED = "These waves make the traces equally long. Nothing has been changed yet."
#: What each of them is called in the Edit menu.
LABELS = {
    REPAIRS: "Repair",
    FORCED: "Forced repair",
    ARRANGED: "Arrange parts",
    ROUTED: "Route",
    TIDIED: "Tidy traces",
    MATCHED: "Match lengths",
}
AI_LABEL = "Apply AI proposal"
#: A result that is there after this many seconds is shown at once. Later the user may be
#: busy with something else, so the bar offers it instead of a window that opens by itself.
QUICK = 1.0
STOPPED = "Stopped. Nothing was changed."
OUT_OF_DATE = "The design was changed meanwhile, so nothing was done. Try again."


@dataclass(slots=True)
class Outcome:
    """How it went. ``applied`` is the number of changes made; None when the user did not want them."""

    applied: int | None = 0
    found: int = 0
    left: list[Issue] = field(default_factory=list)  # errors and warnings without a repair
    problem: str = ""
    unfinished: bool = False  # another run may repair more
    steps: list[str] = field(default_factory=list)  # what was done
    declined: list[str] = field(default_factory=list)  # possible changes that the user did not want
    solved: int = 0  # how many of the reported problems are gone
    trial: Trial | None = None  # what the user saw and chose, once there was a preview
    forceable: bool = False  # more can be solved when other things may move


Finish = Callable[[Outcome], None]


@dataclass(slots=True)
class _Task:
    """One thing that was asked for, from the search to the answer of the user."""

    finish: Finish
    board: Board  # the design as it was at the start
    sheet: Schematic
    seen: tuple  # which state of the design that was
    intro: str | None = None
    changes: Sequence[Change] = ()
    cache: Cache = field(default_factory=dict)
    repairs: Repairs | None = None
    plan: Plan | None = None
    lost: int = 0  # repairs that no longer fit
    stopped: bool = False
    began: float = field(default_factory=time.monotonic)
    trial: Trial | None = None  # of a preview that was closed without a decision
    progress: Progress | None = None  # the latest news, written by the thread that works


class Fixer:
    def __init__(self, window: MainWindow) -> None:
        self.window, self.state, self.bar = window, window.state, FixBar()
        self._task: _Task | None = None
        self._job: Job | None = None
        self._stop = threading.Event()
        self._corrected: list[Issue] = []
        self._ended = False  # the bar shows how the last run ended
        self._unwanted: Board | None = None  # the board for which the offer about vias was declined
        self._news = QTimer(window, interval=100)
        self._news.timeout.connect(self._show_progress)

    def connect_panels(self) -> None:
        self.state.projectChanged.connect(self._project_changed)
        self.state.analysisChanged.connect(self._checked)
        self.state.sheet.checked.connect(self._checked)

    @property
    def busy(self) -> bool:
        """Whether something is being worked out or waits for an answer of the user."""
        return self._task is not None

    def close(self) -> None:
        """The window goes away, so whatever is being worked out is not wanted any more."""
        self._drop()

    def copies(self) -> tuple[Board, Schematic]:
        """The design as it is now, for work beside the window."""
        return self.state.board.snapshot(), Schematic(dict(self.state.sheet.design.objects))

    # -- what can be asked for --------------------------------------------

    def fix(self, issue: Issue, finish: Finish | None = None) -> None:
        """Repair one reported problem."""

        def work(task: _Task) -> Repairs:
            why: dict[str, str] = {}
            found = repair(issue, task.board, task.sheet, 60, why=why)
            done = [found] if found else []
            return Repairs(done, task.board, task.sheet, [] if found else [issue], start=[issue], why=why)

        if task := self._begin(finish, REPAIRS):
            task.progress = Progress(issue.text, (issue,), frozenset((issue.key,)))
            self._search(task, work, f"Looking for a repair: {issue.text}")

    def fix_all(self, sides: Collection[str] = SIDES, finish: Finish | None = None) -> None:
        """Repair whatever can be repaired."""
        linked = self.window.link.automatic

        def work(task: _Task) -> Repairs:
            def hear(progress: Progress) -> None:
                task.progress = progress

            return repair_all(
                task.board, task.sheet, wanted=lambda: not task.stopped, sides=sides, linked=linked, tell=hear
            )

        if task := self._begin(finish, REPAIRS):
            self._search(task, work, "Looking for repairs and routes…")

    def force(self, issues: Sequence[Issue], finish: Finish | None = None) -> None:
        """Solve these problems of the board, even if other things have to move for it."""
        keys = {i.key for i in issues}

        def work(task: _Task) -> Repairs:
            def hear(progress: Progress) -> None:
                task.progress = progress

            return force_all(task.board, task.sheet, keys, wanted=lambda: not task.stopped, tell=hear)

        if task := self._begin(finish, FORCED):
            what = issues[0].text if len(issues) == 1 else plural(len(issues), "problem")
            self._search(task, work, f"Making room to solve: {what}")

    def ask(self, action: str, target: str, intro: str, text: str) -> None:
        """Let the program work out one large change, such as a new arrangement, and show it."""
        if task := self._begin(None, intro):
            task.changes = [Change(action, target)]
            self._work_out(task, text)

    def preview(self, changes: Sequence[Change], finish: Finish, cache: Cache | None = None) -> None:
        """Show what proposed changes would do, and make those that the user picks.

        ``cache`` holds what was worked out for them already."""
        if task := self._begin(finish, None):
            task.changes, task.cache = changes, dict(cache or {})
            self._work_out(task, "Trying the changes on a copy…")

    # -- one task after another -------------------------------------------

    def _now(self) -> tuple:
        state = self.state
        return (state.board, state.board.revision, state.sheet.design, state.sheet.design.revision)

    def _begin(self, finish: Finish | None, intro: str | None) -> _Task | None:
        if self._task:
            text = "Something else is still being worked out. The bar in the Messages panel shows it."
            if not self._job:
                text = "Look at what was found first, or discard it, in the bar of the Messages panel."
            self.state.message.emit(text, True)
            self._show_dock()
            return None
        self._forget()
        self._stop = threading.Event()
        task = self._task = _Task(finish or self._tell, *self.copies(), self._now(), intro)
        for panel in self._panels():
            panel.set_repairing(True)
        self._show_dock()
        return task

    def _end(self, task: _Task, outcome: Outcome) -> None:
        if task is not self._task:
            return
        self._task = None
        self._news.stop()
        for panel in self._panels():
            panel.set_repairing(False)
        outcome.forceable = task.intro != FORCED and any(can_force(i, self.state.board) for i in outcome.left)
        self._show_end(task, outcome)
        task.finish(outcome)

    def _drop(self) -> None:
        """End everything without a word."""
        self._stop.set()
        if self._job:
            self._job.abandon()
            self._job = None
        self.state.give_way("repairs", False)
        self._task = None
        self._news.stop()
        for panel in self._panels():
            panel.set_repairing(False)
        self._forget()

    def discard(self) -> None:
        if (task := self._task) and not self._job:
            found = len(task.repairs.done) if task.repairs else 0
            left = task.repairs.left if task.repairs else []
            self._end(task, Outcome(None, found, left, trial=task.trial))

    def _panels(self) -> list:
        return [w.messages for w in getattr(self.window, "workspaces", {}).values()]

    def _show_dock(self) -> None:
        dock = self.window.docks["messages"]
        dock.show()
        dock.raise_()

    # -- working things out -----------------------------------------------

    def _run(self, task: _Task, work: Callable[[], object], then: Callable, stop: Callable[[], None]) -> None:
        """Do some work beside the window. ``stop`` is what the Stop button does."""
        job = self._job = Job(work, self.window, "working out the changes")

        def over() -> bool:
            if self._job is not job:
                return False
            self._job = None
            self.state.give_way("repairs", False)
            job.deleteLater()
            return self._task is task

        def done(result: object) -> None:
            if over():
                then(result)

        def failed(error: Exception) -> None:
            if over():
                self._end(task, Outcome(None, 0, [], STOPPED if task.stopped else str(error)))

        self._stop_button = stop
        job.done.connect(done)
        job.failed.connect(failed)
        self.state.give_way("repairs", True)
        job.start()

    def stop(self) -> None:
        if self._job:
            self._stop_button()

    def _search(self, task: _Task, work: Callable[[_Task], Repairs], text: str) -> None:
        def found(result: Repairs) -> None:
            self._news.stop()
            self._show_progress()
            task.repairs = result
            if result.done:
                self._offer(task)
            elif task.stopped:
                self._end(task, Outcome(None, 0, [], STOPPED))
            else:
                self._end(task, Outcome(0, 0, result.left))

        def stop() -> None:  # what was found so far is kept
            task.stopped = True
            if self._job:
                self._job.cancel()
            self.bar.set_text("Stopping…")
            self.bar.buttons[0].setEnabled(False)

        self.bar.work(text, ("Stop", self.stop))
        self._run(task, lambda: work(task), found, stop)
        self._news.start()
        self._show_progress()

    def _work_out(self, task: _Task, text: str) -> None:
        """Try changes that are not known to work, on a copy."""
        follow, linked, stop = self.state.follow, self.window.link.automatic, self._stop

        def work() -> Plan:
            return plan(
                task.changes,
                task.board,
                task.sheet,
                follow,
                linked=linked,
                cache=task.cache,
                wanted=lambda: not stop.is_set(),
            )

        def ready(result: Plan) -> None:
            task.plan = result
            if task.intro and result.empty and result.steps and result.steps[0].problem:
                self._end(task, Outcome(None, 0, [], result.steps[0].problem))
            else:
                self._offer(task)

        self.bar.work(text, ("Stop", self.stop))
        self._run(task, work, ready, self._give_up)

    def _give_up(self) -> None:
        self._stop.set()
        if self._job:
            self._job.abandon()
            self._job = None
        self.state.give_way("repairs", False)
        if self._task:
            self._end(self._task, Outcome(None, 0, [], STOPPED))

    # -- showing the result -----------------------------------------------

    def _offer(self, task: _Task) -> None:
        if time.monotonic() - task.began < QUICK:
            self._show_found(task, at_once=True)
            return
        self._wait_for_user(task)

    def _wait_for_user(self, task: _Task) -> None:
        if task.repairs:
            start, left = task.repairs.start, task.repairs.left
            solved = len(start) - len(still_open(start, left))
            text = f"Repairs were found for {solved} of {plural(len(start), 'problem')}."
            if task.stopped:
                text = f"Stopped. {text}"
            self._mark(task)
        else:
            text = "The result is ready."
        show = ("Show repairs…" if task.repairs else "Show…", lambda: self._show_found(task))
        self.bar.say(f"{text} Nothing has been changed yet.", show, ("Discard", self.discard))

    def _show_found(self, task: _Task, at_once: bool = False) -> None:
        """Open the preview, after making sure that the result fits the design as it is now."""
        if task is not self._task or self._job:
            return
        self.window.active.canvas.tool.cancel()
        now = self._now()
        if task.repairs is None:
            if now == task.seen:
                self._open_preview(task, at_once)
            else:
                self._end(task, Outcome(None, 0, [], OUT_OF_DATE))
            return
        if task.plan and now == task.seen:
            self._open_preview(task, at_once)
            return
        board, sheet = self.copies()
        follow, linked, found = self.state.follow, self.window.link.automatic, task.repairs

        def work() -> tuple[Repairs, int, list[Change], Cache, Plan]:
            lost = 0
            fitting = found
            if now != task.seen:
                fitting, lost = refit(found, task.board, task.sheet, board, sheet)
            changes, cache = from_repairs(fitting.done, board, sheet)
            return fitting, lost, changes, cache, plan(changes, board, sheet, follow, linked=linked, cache=cache)

        def ready(result: tuple[Repairs, int, list[Change], Cache, Plan]) -> None:
            task.repairs, lost, task.changes, task.cache, task.plan = result
            task.lost += lost
            task.board, task.sheet, task.seen = board, sheet, now
            if not task.repairs.done:
                self._end(task, Outcome(None, 0, task.repairs.left, OUT_OF_DATE))
            else:  # once more from the top, in case the design was changed again
                self._show_found(task, at_once)

        def stop() -> None:
            if self._job:
                self._job.abandon()
                self._job = None
            self.state.give_way("repairs", False)
            self._wait_for_user(task)

        self.bar.work("Checking the result…", ("Stop", self.stop))
        self._run(task, work, ready, stop)

    def _open_preview(self, task: _Task, at_once: bool) -> None:
        window, state, result = self.window, self.state, task.plan
        assert result
        left = task.repairs.left if task.repairs else []
        intro = task.intro
        if task.lost:
            intro = f"{intro} {plural(task.lost, 'repair')} no longer fit{'s' if task.lost == 1 else ''} your changes."
        self.bar.say("The preview is open. Nothing has been changed yet.")
        dialog = ProposalDialog(
            state,
            window.colors,
            task.changes,
            window,
            cache=task.cache,
            ready=result,
            linked=window.link.automatic,
            intro=intro,
        )
        usable = sum(not s.problem for s in result.steps)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted and not dialog.plan.empty
        task.trial = Trial(dialog.decisions(accepted))
        dialog.deleteLater()
        if task is not self._task:
            return
        if not accepted:
            if at_once:
                self._end(task, Outcome(None, usable, left, trial=task.trial))
            else:  # it took long to find, so it is not thrown away by closing a window
                self._wait_for_user(task)
            return
        chosen = dialog.plan
        label = LABELS.get(task.intro or "", AI_LABEL)
        made = task.trial.made
        for part in chosen.sheet.values():  # the parts collection has footprints that the project may not know yet
            if isinstance(part, Symbol) and part.footprint:
                state.ensure_footprint(part.footprint)
        done = bool(chosen.sheet) and state.sheet.run(label, chosen.sheet)
        if done and state.sheet.doc.last:
            made.append((state.sheet.doc, state.sheet.doc.last))
        if chosen.board and state.run(label, chosen.board):
            done = True
            if state.doc.last:
                made.append((state.doc, state.doc.last))
        if not done:
            self._end(task, Outcome(0, usable, left, "The changes could not be applied."))
            return
        state.check_now()
        state.sheet.check_now()
        window.show_workspace("pcb" if chosen.board else "schematic", carry_selection=False)
        solved = self._corrected_by(task)
        self._end(
            task,
            Outcome(
                dialog.count,
                usable,
                left,
                unfinished=task.stopped or bool(task.lost),
                steps=dialog.chosen_steps,
                declined=dialog.declined_steps,
                solved=len(solved),
                trial=task.trial,
            ),
        )

    def _corrected_by(self, task: _Task) -> list[Issue]:
        if not task.repairs:
            return []
        start = task.repairs.start
        found = {i.key for i in start} - still_open(start, task.repairs.left)
        reported = still_open(start, [*self.state.drc.issues, *self.state.sheet.erc.issues])
        return [i for i in start if i.key in found - reported]

    # -- the bar and the list ---------------------------------------------

    def _show_progress(self) -> None:
        task = self._task
        if not task or not task.progress:
            return
        news = task.progress
        keys = dict.fromkeys(i.key for i in news.start)
        marks = {k: Mark.WAITING for k in keys}
        marks |= dict.fromkeys(news.solved, Mark.FOUND) | dict.fromkeys(news.left, Mark.LEFT)
        marks |= dict.fromkeys(news.working, Mark.WORKING)
        self._set_marks(Marks(marks, news.left))
        if task.stopped:
            return
        total, done = len(keys), len(news.solved) + len(news.left)
        self.bar.set_progress(done, total if total > 1 else 0)
        counts = [f"{len(news.solved)} found"]
        if news.left:
            counts.append(f"{len(news.left)} not repaired")
        counts.append(f"{total - done} to go")
        self.bar.set_text(f"Now: {news.text}", ", ".join(counts) if total > 1 else "")

    def _set_marks(self, marks: Marks | None) -> None:
        for panel in self._panels():
            panel.set_marks(marks)

    def _mark(self, task: _Task, applied: Collection[str] = ()) -> None:
        """Show for every problem how a finished search ended."""
        found = task.repairs
        assert found
        still = still_open(found.start, found.left)
        rest = Mark.SKIPPED if task.stopped else Mark.LEFT
        marks = {i.key: Mark.LEFT if i.key in found.why else rest for i in found.left}
        for issue in found.start:
            if issue.key in applied:
                marks[issue.key] = Mark.CORRECTED
            elif issue.key in still:
                marks[issue.key] = Mark.LEFT if issue.key in found.why else rest
            elif self._task is task:
                marks[issue.key] = Mark.FOUND
        self._corrected = [i for i in found.start if i.key in applied]
        self._set_marks(Marks(marks, found.why, self._corrected))

    def _show_end(self, task: _Task, outcome: Outcome) -> None:
        """Leave the result in the list until the user closes it."""
        found = task.repairs
        if not found or outcome.problem or outcome.applied is None or not (outcome.applied or found.left):
            self._forget()
            self._hint()
            return
        corrected = self._corrected_by(task) if outcome.applied else []
        self._mark(task, {i.key for i in corrected})
        text = f"{plural(len(corrected), 'problem')} corrected."
        tried = sum(i.key in found.why for i in found.left)
        if untried := len(found.left) - tried if task.stopped else 0:
            text += f" {untried} not tried."
        if rest := len(found.left) - untried:
            text += f" {rest} not repaired. Click one in the list to see why."
        self._ended = True
        buttons = [("Close", self._close_end)]
        if task.intro != FORCED and (more := [i for i in found.left if can_force(i, self.state.board)]):
            buttons.insert(0, ("Force repair…", lambda: self.force(more)))
        self.bar.say(text, *buttons)

    def _close_end(self) -> None:
        self._forget()
        self._hint()

    def _forget(self) -> None:
        self._ended, self._corrected = False, []
        self.bar.clear()
        self._set_marks(None)

    def _project_changed(self) -> None:
        if self._task is None or self._task.seen[0] is not self.state.board:
            self._drop()

    def _checked(self) -> None:
        if self._task:
            return
        if self._ended:
            reported = {i.key for i in [*self.state.drc.issues, *self.state.sheet.erc.issues]}
            if not any(i.key in reported for i in self._corrected):
                return
            self._forget()  # undone, or broken again
        self._hint()

    # -- vias of a board that was made for finer rules ----------------------

    def _hint(self) -> None:
        """Offer the sizes of the vias on the board as its rules. That is for the user to decide."""
        state = self.state
        reported = any(i.code in ("via-diameter", "drill", "annular-ring") for i in state.drc.issues)
        offer = own_via_limits(state.board) if reported and state.board is not self._unwanted else None
        if offer is None:
            self.bar.clear()
            return
        limits, count = offer
        self.bar.say(
            f"{count} vias are smaller than the rules of this board allow. Fix all makes them larger. "
            "If your board maker can make them as they are, change the rules instead.",
            ("Allow these vias…", lambda: self._allow_vias(limits)),
            ("Not now", self._decline_hint),
        )

    def _decline_hint(self) -> None:
        self._unwanted = self.state.board
        self.bar.clear()

    def _allow_vias(self, limits: Limits) -> None:
        state, old = self.state, self.state.board.rules
        rows = [
            f"{LIMIT_LABELS[name]}: {state.fmt(getattr(limits, name))} instead of {state.fmt(getattr(old.limits, name))}"
            for name in ("via_diameter", "via_drill", "via_ring")
            if getattr(limits, name) != getattr(old.limits, name)
        ]
        text = "\n".join(["The smallest allowed sizes become:", "", *rows, "", "Your board maker has to support them."])
        if QMessageBox.question(self.window, "Allow the vias of this board", text) != QMessageBox.StandardButton.Yes:
            return
        state.run("Change rules", change_rules(state.board, replace(old, limits=limits)))

    # -- telling the user -------------------------------------------------

    def _tell(self, outcome: Outcome) -> None:
        text, warning = describe(outcome)
        self.state.message.emit(text, warning)


def describe(outcome: Outcome) -> tuple[str, bool]:
    """A sentence or two about an outcome, and whether it is a warning."""
    if outcome.problem:
        return outcome.problem, True
    left = ""
    if outcome.left:
        errors = sum(i.severity is Severity.ERROR for i in outcome.left)
        kinds = [plural(errors, "error")] if errors else []
        kinds += [plural(len(outcome.left) - errors, "warning")] if len(outcome.left) > errors else []
        sides = {i.code in BOARD_RULES for i in outcome.left}
        verb = "needs" if len(outcome.left) == 1 else "need"
        need = f"{verb} a decision from you{'' if len(sides) == 1 else ', on both tabs'}"
        if outcome.forceable:
            need = f"{'is' if len(outcome.left) == 1 else 'are'} left. Force repair in the Messages panel can do more"
        left = f"{' and '.join(kinds)} {need}."
    if outcome.applied is None:
        return "Nothing was changed.", False
    if outcome.unfinished and outcome.left:
        left = f"{plural(len(outcome.left), 'problem')} left. Not everything was tried, so fix all again for more."
    if outcome.applied:
        solved = f", {plural(outcome.solved, 'problem')} corrected" if outcome.solved else ""
        text = f"{plural(outcome.applied, 'change')} applied and checked{solved}. Ctrl+Z takes {'it' if outcome.applied == 1 else 'them'} back."
        return f"{text} {left}".strip(), bool(left)
    if outcome.left:
        return f"There is no automatic repair for this. {left}", True
    return "There is nothing to repair. The rule checks report no errors or warnings.", False
