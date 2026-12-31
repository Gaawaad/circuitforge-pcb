"""Repairs from the rule checks and proposals of the assistant, always with a preview.

The work happens beside the window, which shows a Stop button when it takes
longer than a moment. Nothing changes before the user has seen the result and
pressed Apply.
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QProgressDialog

from ..ai.answers import Change
from ..ai.proposals import Cache, Plan, from_repairs, plan
from ..core.checks import Issue, Severity
from ..core.drc_rules import RULES as BOARD_RULES
from ..core.model import Board
from ..core.repairs import Repairs, repair, repair_all
from ..core.schematic import Schematic
from .ai_dialogs import ProposalDialog
from .ai_settings import Job
from .widgets import plural

if TYPE_CHECKING:
    from .main_window import MainWindow

SIDES = ("schematic", "pcb")
REPAIRS = "These repairs were found. Nothing has been changed yet."
ARRANGED = "This arrangement was found. Nothing has been changed yet."
ROUTED = "These traces were found. Nothing has been changed yet."
TIDIED = "These traces can be drawn better. Nothing has been changed yet."
#: What each of them is called in the Edit menu.
LABELS = {REPAIRS: "Repair", ARRANGED: "Arrange parts", ROUTED: "Route", TIDIED: "Tidy traces"}


@dataclass(slots=True)
class Outcome:
    """How it went. ``applied`` is the number of changes made; None when the user did not want them."""

    applied: int | None = 0
    found: int = 0
    left: list[Issue] = field(default_factory=list)  # errors and warnings without a repair
    problem: str = ""
    unfinished: bool = False  # another run may repair more
    steps: list[str] = field(default_factory=list)  # what was done


Finish = Callable[[Outcome], None]


class Fixer:
    def __init__(self, window: MainWindow) -> None:
        self.window, self.state = window, window.state
        self._job: Job | None = None
        self._stop = threading.Event()
        self.progress: QProgressDialog | None = None

    @property
    def busy(self) -> bool:
        return self._job is not None

    def close(self) -> None:
        """The window goes away, so whatever is being worked out is not wanted any more."""
        self._stop.set()
        if self._job:
            self._job.abandon()
            self._job = None
        if self.progress:
            self.progress.close()

    def copies(self) -> tuple[Board, Schematic]:
        """The design as it is now, for work beside the window."""
        return Board(dict(self.state.board.objects)), Schematic(dict(self.state.sheet.design.objects))

    # -- what can be asked for --------------------------------------------

    def fix(self, issue: Issue, finish: Finish | None = None) -> None:
        """Repair one reported problem."""
        board, sheet = self.copies()

        def work() -> Repairs:
            found = repair(issue, board, sheet, 20)
            return Repairs([found] if found else [], board, sheet, [] if found else [issue])

        self._repair(work, "Looking for a repair…", finish or self._tell)

    def fix_all(self, sides: Collection[str] = SIDES, finish: Finish | None = None) -> None:
        """Repair whatever can be repaired."""
        board, sheet = self.copies()
        linked, stop = self.window.link.automatic, self._stop

        def work() -> Repairs:
            return repair_all(board, sheet, 45, lambda: not stop.is_set(), sides, linked)

        self._repair(work, "Looking for repairs and routes…", finish or self._tell)

    def ask(self, action: str, target: str, intro: str, text: str) -> None:
        """Let the program work out one large change, such as a new arrangement, and show it."""
        self._plan([Change(action, target)], {}, text, intro, [], self._tell)

    def preview(self, changes: Sequence[Change], finish: Finish) -> None:
        """Show what proposed changes would do, and make those that the user picks."""
        cache: Cache = {}
        self._plan(changes, cache, "Trying the changes on a copy…", None, [], finish)

    # -- how it is done ---------------------------------------------------

    def _repair(self, work: Callable[[], Repairs], text: str, finish: Finish) -> None:
        def found(result: Repairs) -> None:
            def ended(outcome: Outcome) -> None:
                outcome.unfinished = result.unfinished
                finish(outcome)

            if not result.done:
                ended(Outcome(0, 0, result.left))
                return
            changes, cache = from_repairs(result.done)
            self._plan(changes, cache, "Checking the result…", REPAIRS, result.left, ended)

        self._run(work, text, found, finish)

    def _plan(
        self, changes: Sequence[Change], cache: Cache, text: str, intro: str | None, left: list[Issue], finish: Finish
    ) -> None:
        board, sheet = self.copies()
        follow, linked, stop = self.state.follow, self.window.link.automatic, self._stop

        def work() -> Plan:
            return plan(changes, board, sheet, follow, linked=linked, cache=cache, wanted=lambda: not stop.is_set())

        def ready(result: Plan) -> None:
            if intro and result.empty and result.steps and result.steps[0].problem:
                finish(Outcome(None, 0, left, result.steps[0].problem))
                return
            finish(self._show(changes, cache, result, intro, left))

        self._run(work, text, ready, finish)

    def _show(
        self, changes: Sequence[Change], cache: Cache, result: Plan, intro: str | None, left: list[Issue]
    ) -> Outcome:
        window, state = self.window, self.state
        dialog = ProposalDialog(
            state, window.colors, changes, window, cache=cache, ready=result, linked=window.link.automatic, intro=intro
        )
        usable = sum(not s.problem for s in result.steps)
        if dialog.exec() != QDialog.DialogCode.Accepted or dialog.plan.empty:
            return Outcome(None, usable, left)
        chosen = dialog.plan
        label = LABELS.get(intro or "", "Apply AI proposal")
        done = bool(chosen.sheet) and state.sheet.run(label, chosen.sheet)
        if chosen.board:
            done = state.run(label, chosen.board) or done
        if not done:
            return Outcome(0, usable, left, "The changes could not be applied.")
        state.check_now()
        state.sheet.check_now()
        if chosen.board:
            window.show_workspace("pcb", carry_selection=False)
        else:
            window.show_workspace("schematic", carry_selection=False)
        return Outcome(dialog.count, usable, left, steps=dialog.chosen_steps)

    def _run(self, work: Callable[[], object], text: str, then: Callable, finish: Finish) -> None:
        if self.busy:
            return
        state = self.state
        before = (state.board, state.board.revision, state.sheet.design, state.sheet.design.revision)
        self._stop.clear()
        progress = QProgressDialog(text, "Stop", 0, 0, self.window)
        progress.setWindowTitle("CircuitForge")
        progress.setWindowModality(Qt.WindowModality.WindowModal)
        progress.setAutoClose(False)
        progress.setMinimumDuration(400)
        self.progress = progress
        job = self._job = Job(work, self.window, "working out the changes")

        def over() -> bool:
            if self._job is not job:
                return False
            self._job, self.progress = None, None
            progress.canceled.disconnect(stopped)
            progress.close()
            progress.deleteLater()
            return True

        def stopped() -> None:
            self._stop.set()
            job.abandon()
            if over():
                self._stop = threading.Event()  # the old one still tells the old job to end
                finish(Outcome(None, 0, [], "Stopped. Nothing was changed."))

        def done(result: object) -> None:
            if not over():
                return
            if before != (state.board, state.board.revision, state.sheet.design, state.sheet.design.revision):
                finish(Outcome(None, 0, [], "The design was changed meanwhile, so nothing was done. Try again."))
                return
            then(result)

        def failed(error: Exception) -> None:
            if over():
                finish(Outcome(None, 0, [], str(error)))

        progress.canceled.connect(stopped)
        job.done.connect(done)
        job.failed.connect(failed)
        job.start()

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
        left = f"{' and '.join(kinds)} {verb} a decision from you{'' if len(sides) == 1 else ', on both tabs'}."
    if outcome.applied is None:
        return "Nothing was changed.", False
    if outcome.unfinished:
        left = f"{plural(len(outcome.left), 'problem')} left. The time for one run was up, so fix all again for more."
    if outcome.applied:
        text = f"{plural(outcome.applied, 'change')} applied and checked. Ctrl+Z takes {'it' if outcome.applied == 1 else 'them'} back."
        return f"{text} {left}".strip(), bool(left)
    if outcome.left:
        return f"There is no automatic repair for this. {left}", True
    return "There is nothing to repair. The rule checks report no errors or warnings.", False
