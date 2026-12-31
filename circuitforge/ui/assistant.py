"""The assistant panel: a conversation about the open design."""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html import escape
from typing import TYPE_CHECKING

from PySide6.QtCore import QMimeData, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent, QKeyEvent
from PySide6.QtWidgets import (
    QDialog,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from ..ai.answers import LONGEST_NOTE, Answer, Change, Finding
from ..ai.commands import asks_for_edit, read_note, read_order, wants_steps
from ..ai.context import Context, Design, Scope, Target, build_context
from ..ai.edits import EDITS
from ..ai.experience import Lesson
from ..ai.prompts import NOTHING_DONE, Exchange, Task, messages
from ..ai.proposals import Cache, Step, plan, shortcomings
from ..ai.providers import AIError, Message, Trouble
from ..ai.router import KIND_OF, KINDS, Candidate, Kind, Measured, Routed, Router, line_up
from ..core.checks import Issue, Severity
from ..core.drc_rules import RULES as BOARD_RULES
from ..core.erc import RULES as SHEET_RULES
from ..core.model import Component
from ..core.ops import OperationError
from ..core.report import values
from .ai_dialogs import DataDialog, Receiver
from .ai_meter import LimitsPanel
from .ai_settings import MOST_NOTES, AISettings, Job
from .ai_settings_dialog import AISettingsDialog
from .drafter import Drafter, about_papers
from .fixing import SIDES, Outcome, describe
from .learning import Learner
from .notes_dialog import NotesDialog
from .task import Worker
from .widgets import ChoiceCombo, plural

if TYPE_CHECKING:
    from .main_window import MainWindow

SCOPES: dict[str, object] = {
    "Automatic": Scope.AUTO,
    "Selected parts": Scope.SELECTION,
    "Schematic": Scope.SCHEMATIC,
    "PCB": Scope.BOARD,
    "Everything": Scope.ALL,
}
WAITING = "Waiting for an answer…"
MOST_LEFT = 8  # problems shown, and sent to the service, at a time
ALREADY_TRIED = "The program's own repairs do not solve these problems, so do not use fix_problem for them."
_VERBS = r"solve|fix|repair|resolve|correct|route|auto-?route"
_THINGS = r"issues?|problems?|errors?|warnings?|violations?|mistakes?|connections?|nets|traces|board|pcb|schematic|drc|erc|everything|all|them|it"
WELCOME = (
    "Ask about your design, or use a button below. Examples:",
    (
        "Solve my issues in the PCB.",
        "Remove the copper zones without a net.",
        "Review the selected circuit.",
        "Which traces may need wider copper?",
        "Make the LED blink at 2 Hz and check it with a simulation.",
        "Remember: use 0805 resistors.",
    ),
)


@dataclass(slots=True)
class _Request:
    """A question on its way."""

    task: Task
    question: str
    said: str  # the question as it is sent
    context: Context
    candidates: list[Candidate]
    messages: list[Message] = field(default_factory=list)


class _Input(QPlainTextEdit):
    """Enter sends, Ctrl+Enter starts work in steps, Shift+Enter starts a new line."""

    def __init__(self, panel: AssistantPanel) -> None:
        super().__init__()
        self.panel = panel
        self.setPlaceholderText("Ask about your design, or drop a document or a picture of a circuit here")
        self.setTabChangesFocus(True)
        self.setFixedHeight(64)

    # Files and pictures open the window for documents, with what is typed so far as the notes.

    def canInsertFromMimeData(self, source: QMimeData) -> bool:
        return self.panel.drafter.takes(source) or super().canInsertFromMimeData(source)

    def insertFromMimeData(self, source: QMimeData) -> None:
        if self.panel.drafter.takes(source):
            self.panel.drafter.open_later(source)
        else:
            super().insertFromMimeData(source)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        if enter and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
                self.panel.work_typed()
            else:
                self.panel.send_typed()
        else:
            super().keyPressEvent(event)


class AssistantPanel(QWidget):
    def __init__(self, window: MainWindow, ai: AISettings) -> None:
        super().__init__()
        self.window_, self.state, self.ai = window, window.state, ai
        self.history: list[Exchange] = []
        self._blocks: list[str] = []
        self._targets: list[Target] = []  # what the links in the conversation lead to
        self._proposals: list[tuple[list[Change], Cache | None]] = []
        self._offers: list[str] = []  # rules that the assistant suggests to remember
        #: (provider, address) -> whether it may get this project
        self._decided: dict[tuple[str, str], bool] = {}
        self._job: Job | None = None
        self._stop = threading.Event()
        self._waiting = WAITING
        self._design: object = self.state.sheet.design
        self.drafter = Drafter(self)
        self.worker = Worker(self)
        self.learner = Learner(self)
        self.setAcceptDrops(True)

        self.service = QLabel()
        self.service.setProperty("role", "muted")
        settings = QPushButton("AI settings…")
        settings.clicked.connect(self.edit_settings)
        self.clear_button = QPushButton("Clear")
        self.clear_button.setToolTip("Forget this conversation")
        self.clear_button.clicked.connect(self.clear)
        top = QHBoxLayout()
        top.addWidget(self.service, 1)
        top.addWidget(self.clear_button)
        top.addWidget(settings)
        self.meter = LimitsPanel(ai, window.colors)
        self.meter.chip.clicked.connect(window.show_assistant)
        self.view = QTextBrowser()
        self.view.setOpenLinks(False)
        self.view.setOpenExternalLinks(False)
        self.view.anchorClicked.connect(self._link)
        self.quick: dict[str, QPushButton] = {}
        quick = QGridLayout()
        for key, text, tip, slot in (
            (
                "fix",
                "Fix problems",
                "Solve what the rule checks report. You see everything before it changes",
                self.fix_problems,
            ),
            ("explain", "Explain problem", "Explain the problem selected in the Messages panel", self.explain_selected),
            ("schematic", "Review schematic", "Look for likely mistakes in the circuit", self.review_schematic),
            ("layout", "Review PCB", "Suggest improvements to placement and traces", self.review_layout),
            (
                "draft",
                "Circuit from a document or picture…",
                "Draft a schematic from a PDF, a picture, a Word file or your notes. You check it before it is added",
                self.drafter.open,
            ),
            (
                "task",
                "Work on it in steps",
                "Type a task first. The assistant plans it, calculates, simulates, tries changes on a copy and checks "
                "them. You see the result before anything changes (Ctrl+Enter)",
                self.work_typed,
            ),
        ):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(lambda _c=False, s=slot: s())
            wide = key in ("draft", "task")
            quick.addWidget(
                button, len(self.quick) // 2 + (key == "task"), 0 if wide else len(self.quick) % 2, 1, 2 if wide else 1
            )
            self.quick[key] = button
        self.scope = ChoiceCombo(SCOPES, Scope.AUTO)
        self.scope.setToolTip(
            "Which part of the design goes with a question. Automatic takes the selected parts, or an overview."
        )
        self.show_data = QPushButton("View data…")
        self.show_data.setToolTip("See exactly what would be sent")
        self.show_data.clicked.connect(self.view_data)
        data = QHBoxLayout()
        label = QLabel("Data")
        label.setProperty("role", "muted")
        data.addWidget(label)
        data.addWidget(self.scope, 1)
        data.addWidget(self.show_data)
        self.input = _Input(self)
        self.send_button = QPushButton("Send")
        self.send_button.clicked.connect(self._send_or_stop)
        entry = QHBoxLayout()
        entry.addWidget(self.input, 1)
        entry.addWidget(self.send_button, 0, Qt.AlignmentFlag.AlignBottom)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 6, 8, 8)
        layout.addLayout(top)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.meter)
        layout.addLayout(quick)
        layout.addLayout(data)
        layout.addLayout(entry)
        self.setMinimumWidth(300)
        self.ai.changed.connect(self._settings_changed)
        self.state.projectChanged.connect(self._project_changed)
        self._show_service()
        self.rebuild()

    # -- what the user can ask --------------------------------------------

    def send_typed(self) -> None:
        text = self.input.toPlainText().strip()
        if text and not self._job and self.worker.waiting:
            self.input.clear()
            self.worker.reply(text)
        elif text and not self._job and (note := read_note(text)):
            self.input.clear()
            self._add(_user(text))
            self.remember(note)
        elif text and not self._job and self.ai.connected and wants_steps(text):
            self.work_typed()
        elif text and not self._job and not self.window_.fixer.busy and (sides := wants_repairs(text)):
            self.input.clear()
            self.fix_problems(text, sides, typed=True)
        elif text and not self._job and not self.window_.fixer.busy and (order := read_order(text, self.state.board)):
            self.input.clear()
            self._carry_out(text, order)
        elif text and not self._job and about_papers(text):
            self.drafter.open()
        elif text and not self._job and self._ask(Task.CHAT, text, self._scope()):
            self.input.clear()

    def work_typed(self) -> None:
        """Take what is typed as a task for several steps."""
        text = self.input.toPlainText().strip()
        if self._job:
            return
        if not text:
            self._note(
                "Type a task first, for example “Make the LED blink at 2 Hz and check it with a simulation” or “Size "
                "the supply traces for 2 A”."
            )
            self.input.setFocus()
        elif self.worker.waiting:
            self.input.clear()
            self.worker.reply(text)
        elif self.worker.start(text):
            self.input.clear()

    def _carry_out(self, text: str, order: Change) -> None:
        """An order that needs no AI service, because it leaves nothing to guess."""
        self._add(_user(text))
        try:
            edit = EDITS[order.action](order, *self.window_.fixer.copies(), self.state.follow)
        except OperationError as exc:
            self.history.append(Exchange(text, str(exc)))
            self._note(f"{exc}.")
            return
        self.history.append(Exchange(text, f"The program itself proposed: {edit.text}"))
        self.preview([order], ordered=True, learn=False)

    def fix_problems(
        self, question: str = "Fix the reported problems.", sides: tuple[str, ...] = SIDES, typed: bool = False
    ) -> None:
        """Repair what the program can repair by itself, and ask the AI service about the rest."""
        if self._job or self.window_.fixer.busy:
            return
        self._add(_user(question))
        self._note("Trying the program's own repairs first. They need no AI service.")
        self.window_.fixer.fix_all(sides, lambda outcome: self._repaired(question, sides, outcome, typed))

    def _repaired(self, question: str, sides: tuple[str, ...], outcome: Outcome, typed: bool) -> None:
        self._done(outcome)
        scope = {("schematic",): Scope.SCHEMATIC, ("pcb",): Scope.BOARD}.get(sides, Scope.ALL)
        if typed and self.ai.connected and not (outcome.found or outcome.left or outcome.problem):
            # The rule checks are content, so the user may mean something that only the service can judge.
            self._ask(Task.CHAT, question, scope)
        if outcome.applied is None or outcome.unfinished or not outcome.left:
            return
        rows = [self._target(Target("problem", i.text, i, i.code in BOARD_RULES)) for i in outcome.left[:MOST_LEFT]]
        if len(outcome.left) > MOST_LEFT:
            rows.append(f"and {len(outcome.left) - MOST_LEFT} more")
        self._add(f"<ul>{''.join(f'<li>{r}</li>' for r in rows)}</ul>")
        if self.ai.connected:
            self._ask(Task.FIX, question, scope, outcome.left[:MOST_LEFT])
        else:
            self._note("Connect an AI service in the AI settings for proposals about these.")

    def explain_selected(self) -> None:
        row = self.window_.active.messages.current()
        if row and row.issue:
            self.explain(row.issue)
        else:
            self._note("Select a problem in the Messages panel first.")

    def explain(self, issue: Issue) -> None:
        if not self._job:
            self._ask(Task.EXPLAIN, f"Explain this problem: {issue.text}", Scope.AUTO, [issue])

    def review_schematic(self) -> None:
        if self.state.sheet.design.empty:
            self._note("The schematic is empty, so there is nothing to review.")
        elif not self._job:
            self._ask(Task.SCHEMATIC, "Review the schematic.", Scope.SCHEMATIC)

    def review_layout(self) -> None:
        self.window_.show_workspace("pcb")  # also brings the latest schematic changes
        if not self.state.board.components:
            self._note("The PCB has no parts yet, so there is nothing to review.")
        elif not self._job:
            self._ask(Task.LAYOUT, "Review the PCB layout.", Scope.BOARD)

    def explain_simulation(self, report: str) -> None:
        """The numbers come from the simulator. The service only explains them."""
        if not self._job:
            question = (
                "Explain these simulation results in the context of the schematic, and say which part values could be "
                "changed and why. Use only the numbers given here, and do not invent others.\n\n" + report
            )
            self._ask(Task.CHAT, question, Scope.SCHEMATIC)

    def _scope(self) -> Scope:
        value = self.scope.value
        return value if isinstance(value, Scope) else Scope.AUTO

    # -- sending ----------------------------------------------------------

    def design(self) -> Design:
        state, sheet = self.state, self.state.sheet
        if not state.drc_current:
            state.check_now()
        sheet.check_now()
        board_active = self.window_.active is self.window_.pcb
        if board_active:
            refs = {c.ref for c in state.selected(Component)}
            nets = {state.board.net_name(o.net) for o in state.selected_copper() if o.net}
            chosen = set(state.selection)
        else:
            chosen = set(sheet.selection)
            refs = {s.ref for s in sheet.selected_symbols() if s.ref and not s.symbol.power}
            found = (sheet.netlist.by_object.get(k) for k in sheet.selection)
            nets = {n.name for n in found if n and n.name}
        return Design(state.board, sheet.design, refs, nets, chosen, state.conn, state.drc, sheet.erc, sheet.netlist)

    def _request(
        self, task: Task, question: str, scope: Scope, focus: Sequence[Issue], candidates: list[Candidate]
    ) -> _Request:
        limit = max(c.data_limit for c in candidates)  # what goes to the others is a part of this
        context = build_context(self.design(), scope, limit, focus, adding=task is not Task.EXPLAIN)
        said = f"{question}\n{ALREADY_TRIED}" if task is Task.FIX else question
        request = _Request(task, question, said, context, candidates)
        request.messages = messages(task, said, context, self.history, self.ai.guidance())
        return request

    def _ask(self, task: Task, question: str, scope: Scope, focus: Sequence[Issue] = ()) -> bool:
        """Returns False when nothing was sent for a reason that keeps the question in place."""
        asked = task in (Task.EXPLAIN, Task.FIX)  # then the question is already in the conversation
        if task is Task.EXPLAIN:
            self._add(_user(question))
            self._add(self._facts(focus[0]))
        self.learner.look_back()
        if not self.ai.connected:
            if asked:
                self._note("Connect an AI service in the AI settings for a longer explanation.")
            else:
                self._note("No AI service is connected. Choose one in the AI settings. Everything else works without.")
            return False
        if scope is Scope.SELECTION:
            now = self.design()
            if not now.selected_parts and not now.selected_nets:
                self._note("Select parts, wires or traces first, or choose other data.")
                return False
        kind = KIND_OF[task]
        candidates = self.ai.candidates(kind)
        if not candidates:
            if self.ai.local_only:
                self._note("The AI settings do not allow sending design data to other computers.")
            else:
                self._note(f"No service that is switched on is in the list “{KINDS[kind][0]}” of the AI settings.")
            return False
        request = self._permitted(task, question, scope, focus, candidates)
        if request is None:
            return False
        if not asked:
            self._add(_user(question))
        history, notes, stop = list(self.history), self.ai.guidance(), threading.Event()
        board, sheet = self.window_.fixer.copies()
        follow, linked = self.state.follow, self.window_.link.automatic

        ordered = task is Task.CHAT and _is_order(question)

        failed: list[Step] = []

        def review(answer: Answer) -> str:
            if not answer.changes:
                return NOTHING_DONE if ordered else ""
            tried = plan(answer.changes, board, sheet, follow, linked=linked, wanted=lambda: not stop.is_set())
            if not stop.is_set():
                failed.extend(s for s in tried.steps if s.problem)
            return shortcomings(tried)

        def pause(seconds: float) -> bool:
            if not stop.is_set():
                job.said.emit(f"The service allows no more for the moment. Asking again in {seconds:.0f} seconds…")
            return not stop.wait(seconds)

        self._stop, self._waiting = stop, WAITING
        router = Router(
            request.candidates,
            self.ai.records,
            self.ai.transport,
            self.ai.healthiest,
            say=lambda text: job.said.emit(text),
            pause=pause,
            wanted=lambda: not stop.is_set(),
        )
        job = Job(lambda: router.ask(task, request.said, request.context, history, review, notes), self)
        self._start(job, request.candidates, lambda result: self._answered(job, request, result, failed))
        return True

    def _start(self, job: Job, candidates: list[Candidate], done: Callable[[Routed], None]) -> None:
        self._job = job
        self.meter.work_on(candidates)
        job.said.connect(lambda text: self._wait_text(job, text))
        job.done.connect(done)
        job.failed.connect(lambda error: self._failed(job, error))
        self._busy(True)
        job.start()

    def work(
        self, candidates: list[Candidate], what: Callable[[Router], Routed], done: Callable[[Routed], None]
    ) -> None:
        """Ask services for something else than an answer in the conversation."""
        stop = threading.Event()

        def pause(seconds: float) -> bool:
            if not stop.is_set():
                job.said.emit(f"The service allows no more for the moment. Asking again in {seconds:.0f} seconds…")
            return not stop.wait(seconds)

        def finished(routed: Routed) -> None:
            if job is self._job:
                self._drop_job()
                self.ai.count(routed.candidate.provider, routed.result.usage)
                self._look_up_limits(routed.candidate)
                done(routed)

        self._stop, self._waiting = stop, WAITING
        router = Router(
            candidates,
            self.ai.records,
            self.ai.transport,
            self.ai.healthiest,
            say=lambda text: job.said.emit(text),
            pause=pause,
            wanted=lambda: not stop.is_set(),
        )
        job = Job(lambda: what(router), self)
        self._start(job, candidates, finished)

    @property
    def busy(self) -> bool:
        return self._job is not None

    def _permitted(
        self, task: Task, question: str, scope: Scope, focus: Sequence[Issue], candidates: list[Candidate]
    ) -> _Request | None:
        """The request with the services that may have the data, or None when it is not to be sent."""
        made: list[_Request] = []

        def show(allowed: list[Candidate], receivers: list[Receiver], local_first: bool) -> DataDialog:
            request = self._request(task, question, scope, focus, allowed)
            made.append(request)
            return DataDialog(request.context, request.messages, receivers, True, self.window_, local_first=local_first)

        allowed = self.allow(candidates, self._decided, show)
        if allowed is None:
            return None
        if made and made[0].candidates == allowed:
            return made[0]
        return self._request(task, question, scope, focus, allowed)

    def allow(
        self,
        candidates: list[Candidate],
        decided: dict[tuple[str, str], bool],
        show: Callable[[list[Candidate], list[Receiver], bool], DataDialog],
    ) -> list[Candidate] | None:
        """The services that the user lets have the data. ``show`` makes the window with it, when it is needed."""
        candidates = [c for c in candidates if c.connection.local or decided.get(_place(c), True)]
        if not candidates:
            self._note(
                "You allowed none of the services for this project. They are offered again after you choose OK in the "
                "AI settings."
            )
            return None
        receivers = self._receivers(candidates)
        if all(r.key in decided for r in receivers):
            return candidates
        order = line_up(candidates, self.ai.records, self.ai.healthiest)
        dialog = show(candidates, receivers, order[0].connection.local)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            self._note("Nothing was sent.")
            return None
        if dialog.remember.isChecked():
            decided.update({r.key: r.key in dialog.chosen for r in receivers})
        return [c for c in candidates if c.connection.local or _place(c) in dialog.chosen]

    def _receivers(self, candidates: Sequence[Candidate]) -> list[Receiver]:
        """The services on other computers, in the order in which they would be asked now."""
        found: dict[tuple[str, str], Receiver] = {}
        for c in line_up(candidates, self.ai.records, self.ai.healthiest):
            if not c.connection.local:
                name = f"{c.name} at {c.connection.url}" if c.connection.url else c.name
                found.setdefault(_place(c), Receiver(_place(c), name, self.ai.trains(c.provider)))
        return list(found.values())

    def _look_up_limits(self, routed: Candidate) -> None:
        """Beside the window, for a service that does not mention limits in its answers."""
        measured = Measured(routed, self.ai.records, self.ai.transport)
        if measured.service.reports_limits:
            job = Job(measured.look_up_limits, self, "asking for limits")
            job.done.connect(lambda _none: self.meter.renew())
            job.start()

    def _send_or_stop(self) -> None:
        if self._job and self.worker.running:
            self._drop_job()
            self.worker.stopped()
        elif self._job:
            self._drop_job()
            self._note("Stopped waiting. The service may still count the question.")
        else:
            self.send_typed()

    def _wait_text(self, job: Job, text: str) -> None:
        if job is self._job:
            self._waiting = text
            self.rebuild()

    def _drop_job(self) -> None:
        if self._job:
            self._stop.set()
            self._job.abandon()
            self._job = None
            self.meter.work_on(None)
            self.ai.save_records()
        self._busy(False)

    def _busy(self, on: bool) -> None:
        self.send_button.setText("Stop" if on else "Send")
        for button in self.quick.values():
            button.setEnabled(not on)
        self.rebuild()

    def _failed(self, job: Job, error: AIError) -> None:
        if job is not self._job:
            return
        self._drop_job()
        self.show_error(error)
        if self.worker.running:
            self.worker.stopped("The task ended early.")

    def show_error(self, error: AIError) -> None:
        links = error.trouble in (
            Trouble.BLIND,
            Trouble.KEY,
            Trouble.MODEL,
            Trouble.SETTINGS,
            Trouble.TOO_LARGE,
            Trouble.TIMEOUT,
        )
        more = ' <a href="cf:settings">AI settings</a>' if links else ""
        self._add(f'<p style="color:{self._theme.error}">{escape(str(error))}{more}</p>')

    def _answered(self, job: Job, request: _Request, routed: Routed, failed: Sequence[Step] = ()) -> None:
        if job is not self._job:
            return
        self._drop_job()
        result = routed.result
        self.ai.count(routed.candidate.provider, result.usage)
        self._look_up_limits(routed.candidate)
        self.history.append(Exchange(request.question, _short(result.answer)))
        self._add(self._answer(routed, request))
        self.offer_to_remember(result.answer.remember)
        self.learner.failed(result.answer.changes, failed)
        ordered = request.task is Task.CHAT and _is_order(request.question)
        if (request.task is Task.FIX or ordered) and result.answer.changes:
            self.preview(result.answer.changes, ordered)

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.drafter.takes(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        event.acceptProposedAction()
        self.drafter.open_later(event.mimeData())

    # -- the conversation -------------------------------------------------

    @property
    def _theme(self):
        return self.window_.colors.theme

    def _add(self, html: str) -> None:
        self._blocks.append(html)
        self.rebuild()

    def _note(self, text: str) -> None:
        self._add(f'<p style="color:{self._theme.muted}">{escape(text)}</p>')

    def rebuild(self) -> None:
        blocks = self._blocks
        if not blocks:
            head, examples = WELCOME
            items = "".join(f"<li>{escape(e)}</li>" for e in examples)
            blocks = [f'<p style="color:{self._theme.muted}">{escape(head)}</p><ul>{items}</ul>']
        waiting = f'<p style="color:{self._theme.muted}">{escape(self._waiting)}</p>' if self._job else ""
        style = f"<style>a {{ color: {self._theme.accent}; }} li {{ margin-bottom: 3px; }}</style>"
        if self._blocks:
            blocks = [*blocks[:-1], '<a name="latest"></a>', blocks[-1]]
        self.view.setHtml(style + "".join(blocks) + waiting)
        bar = self.view.verticalScrollBar()
        bar.setValue(bar.maximum() if self._blocks else 0)
        if self._blocks and not self._job:
            self.view.scrollToAnchor("latest")  # a long answer is read from its start
        self.clear_button.setEnabled(bool(self._blocks))

    def clear(self) -> None:
        self._drop_job()
        self._blocks, self.history, self._targets, self._proposals, self._offers = [], [], [], [], []
        self.worker.forget()
        self.drafter.readings.clear()
        self.rebuild()

    def _project_changed(self) -> None:
        # Also sent when the open project is saved under another name.
        if self._design is not self.state.sheet.design:
            self._design = self.state.sheet.design
            self._decided.clear()
            self.learner.end_project()
            self.drafter.forget()
            self.clear()

    def _facts(self, issue: Issue) -> str:
        """What the rule check knows for certain, which needs no AI."""
        rule = (BOARD_RULES if issue.code in BOARD_RULES else SHEET_RULES)[issue.code]
        measured, required = values(issue, self.state.fmt)
        rows = [("Rule", rule.title), ("Severity", issue.severity.value)]
        if issue.location and issue.code in BOARD_RULES:
            rows.append(("Where", f"{self.state.fmt(issue.location[0])}, {self.state.fmt(issue.location[1])}"))
        rows += [(name, value) for name, value in (("Measured", measured), ("Required", required)) if value]
        table = "".join(
            f'<tr><td style="color:{self._theme.muted}; padding-right:10px">{escape(a)}</td><td>{escape(b)}</td></tr>'
            for a, b in rows
        )
        where = self._target(Target("problem", "Show it", issue, issue.code in BOARD_RULES))
        return f"<table>{table}</table><p>{escape(rule.explanation)} {where}</p>"

    def _answer(self, routed: Routed, request: _Request) -> str:
        result = routed.result
        answer, muted = result.answer, self._theme.muted
        parts = [f"<p>{_rich(answer.reply)}</p>"] if answer.reply else []
        parts += [self._finding(f) for f in answer.findings]
        if answer.changes:
            parts.append(self.proposal(answer.changes))
        model, name = routed.candidate.model, routed.candidate.name
        notes = [f"Written by {model} on {name}. AI can be wrong, so check before you rely on it."]
        if routed.skipped:
            notes.append(f"Not used: {'; '.join(f'{s.name}, because {s.why}' for s in routed.skipped)}.")
        if not answer.checked:
            notes.append("This answer came as plain text, so its form and the names in it were not checked.")
        if request.task is not Task.CHAT:
            notes.append(self._still_reported())
        if result.context.left_out:
            notes.append(f"It did not see: {', '.join(result.context.left_out)}.")
        usage = result.usage
        if usage.sent is not None or usage.received is not None:
            notes.append(f"{(usage.sent or 0) + (usage.received or 0):,} tokens used.")
        if usage.left:
            notes.append(f"Left: {usage.left}.")
        parts.append(f'<p style="color:{muted}; font-size:small">{escape(" ".join(notes))}</p>')
        return "".join(parts)

    def proposal(self, changes: list[Change], cache: Cache | None = None) -> str:
        """A link that opens the preview."""
        self._proposals.append((changes, cache))
        words = f"Preview {plural(len(changes), 'proposed change')}…"
        return f'<p><b><a href="cf:changes:{len(self._proposals) - 1}">{words}</a></b></p>'

    def _still_reported(self) -> str:
        """The rule checks have the last word, whatever the answer says."""
        rows = []
        for where, issues in (("schematic", self.state.sheet.erc.issues), ("PCB", self.state.issues)):
            errors = sum(i.severity is Severity.ERROR for i in issues)
            warnings = sum(i.severity is Severity.WARNING for i in issues)
            rows.append(f"{plural(errors, 'error')} and {plural(warnings, 'warning')} on the {where}")
        return f"The rule checks report {rows[0]}, and {rows[1]}."

    def _finding(self, finding: Finding) -> str:
        muted = self._theme.muted
        rows = [f"<p><b>{escape(finding.issue_type)}</b>"]
        if finding.objects:
            rows.append(" &nbsp;" + ", ".join(self._target(t) for t in finding.objects))
        rows.append(f'<br><span style="color:{muted}">Confidence: {finding.confidence}</span></p>')
        if finding.explanation:
            rows.append(f"<p>{_rich(finding.explanation)}</p>")
        if finding.causes:
            rows.append(
                "<p>Possible causes:</p><ul>" + "".join(f"<li>{_rich(c)}</li>" for c in finding.causes) + "</ul>"
            )
        if finding.suggested_action:
            rows.append(f"<p>What to do: {_rich(finding.suggested_action)}</p>")
        if finding.required_information:
            needed = "".join(f"<li>{_rich(r)}</li>" for r in finding.required_information)
            rows.append(f"<p>Needed to be sure:</p><ul>{needed}</ul>")
        if finding.needs_engineer:
            rows.append(f'<p style="color:{muted}">An engineer should verify this suggestion.</p>')
        if finding.unknown:
            names = ", ".join(finding.unknown)
            rows.append(
                f'<p style="color:{self._theme.warning}">It mentions things that are not in this design: {escape(names)}.</p>'
            )
        return "".join(rows)

    def _target(self, target: Target) -> str:
        self._targets.append(target)
        return f'<a href="cf:show:{len(self._targets) - 1}">{escape(target.name)}</a>'

    # -- links ------------------------------------------------------------

    def _link(self, url: QUrl) -> None:
        """Only links made here work; an answer cannot contain any."""
        match url.toString().split(":"):
            case ["cf", "settings"]:
                self.edit_settings()
            case ["cf", "show", number] if number.isdecimal() and int(number) < len(self._targets):
                self.show_target(self._targets[int(number)])
            case ["cf", "draft", number] if number.isdecimal():
                self.drafter.review(int(number))
            case ["cf", "changes", number] if number.isdecimal() and int(number) < len(self._proposals):
                changes, cache = self._proposals[int(number)]
                self.preview(changes, cache=cache)
            case ["cf", "remember", number] if number.isdecimal() and int(number) < len(self._offers):
                self.remember(self._offers[int(number)])
            case ["cf", "notes"]:
                self.edit_notes()
            case ["cf", "task", what]:
                self.worker.follow(what)

    def show_target(self, target: Target) -> None:
        window, state = self.window_, self.state
        if target.issue:
            workspace = window.pcb if target.on_board else window.sheet
            window.show_workspace(workspace.key, carry_selection=False)
            workspace.show_issue(target.issue)
            return
        # Prefer the side the user is looking at.
        if target.kind != "zone" and window.active is window.sheet and self._show_on_sheet(target):
            return
        if target.on_board:
            window.show_workspace("pcb", carry_selection=False)
            if target.kind == "zone":
                ids = [target.object] if target.object in state.board.objects else []
            elif target.kind == "part":
                ids = [c.id for c in state.board.components if c.ref == target.name]
            else:
                net = state.board.net_by_name(target.name)
                ids = [o.id for o in (*state.board.traces, *state.board.vias) if net and o.net == net.id]
                state.set_highlight(net.id if net else None)
            state.select(ids)
            if ids:
                window.pcb.zoom_selection()
            elif target.kind in ("part", "zone"):
                state.message.emit(f"{target.name} is no longer on the board", True)
            return
        window.show_workspace("schematic", carry_selection=False)
        self._show_on_sheet(target)

    def _show_on_sheet(self, target: Target) -> bool:
        sheet = self.state.sheet
        if target.kind == "part":
            ids = {s.id for s in sheet.design.parts if s.ref == target.name}
        else:
            ids = next((n.owners() for n in sheet.netlist.nets if n.name == target.name), set())
            sheet.set_highlight(target.name if ids else None)
        if ids:
            sheet.select(ids)
            self.window_.sheet.zoom_selection()
        return bool(ids)

    def preview(
        self, changes: list[Change], ordered: bool = False, cache: Cache | None = None, learn: bool = True
    ) -> None:
        """Show what changes would do. ``ordered`` also says so when the user then does not want them.
        ``learn`` is False for what the user ordered and no model proposed."""
        if not self.window_.fixer.busy:

            def finish(outcome: Outcome) -> None:
                if learn:
                    self.learner.seen(changes, outcome.trial)
                self._previewed(outcome, ordered)

            self.window_.fixer.preview(changes, finish, cache)

    def _done(self, outcome: Outcome) -> None:
        steps = "".join(f"<li>{escape(s)}</li>" for s in outcome.steps)
        if steps:
            self._add(f"<ul>{steps}</ul>")
        more = f" {self._still_reported()}" if outcome.applied else ""
        self._note(describe(outcome)[0] + more)

    def _previewed(self, outcome: Outcome, ordered: bool = False) -> None:
        if outcome.applied:
            self._done(outcome)
        elif outcome.problem or ordered:
            self._note(outcome.problem or "Nothing was changed.")
        self._learn(outcome)

    # -- what the user decided and wants to be remembered -------------------

    def _learn(self, outcome: Outcome) -> None:
        """The model hears with the next question what became of its proposal."""
        if not self.history or outcome.problem:
            return
        if outcome.applied:
            said = f"The user applied: {'; '.join(outcome.steps)}."
            if outcome.declined:
                said += f" The user did not want: {'; '.join(outcome.declined)}."
        else:
            said = "The user looked at the changes and did not apply them."
        last = self.history[-1]
        self.history[-1] = Exchange(last.question, f"{last.answer}\n({said[:600]})")

    def offer_to_remember(self, rules: Sequence[str]) -> None:
        """Nothing is kept before the user agrees, because text in a design could have led to it."""
        known = {n.casefold() for n in self.ai.notes}
        for rule in rules:
            if rule.casefold() not in known:
                self._offers.append(rule)
                link = f'<a href="cf:remember:{len(self._offers) - 1}">Remember this</a>'
                self._add(f"<p>For later tasks: “{escape(rule)}” {link}</p>")

    def remember(self, rule: str) -> None:
        notes = self.ai.notes
        if rule.casefold() in (n.casefold() for n in notes):
            text = "That is remembered already."
        elif len(notes) >= MOST_NOTES:
            text = f"There is only room for {MOST_NOTES} notes. Remove one first."
        else:
            self.ai.set_notes([*notes, rule])
            text = f"Remembered: “{rule[:LONGEST_NOTE]}” It goes along with every question from now on."
        self._add(
            f'<p style="color:{self._theme.muted}">{escape(text)} <a href="cf:notes">What the assistant remembers</a></p>'
        )

    def tell_lesson(self, lesson: Lesson) -> None:
        """What was learned is never used silently."""
        text = f"Learned from what you did: “{lesson.text}.” It goes along with questions from now on."
        self._add(
            f'<p style="color:{self._theme.muted}">{escape(text)} <a href="cf:notes">What the assistant remembers</a></p>'
        )

    def edit_notes(self) -> None:
        ai = self.ai
        self.learner.look_back()
        lessons = ai.experience.lessons()
        dialog = NotesDialog(ai.notes, self.window_, lessons, ai.experience.summary(), ai.learning)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            ai.set_notes(dialog.notes)
            ai.set_learning(dialog.learning.isChecked())
            if dialog.forget_all:
                self.learner.forget_all()
            else:
                self.learner.forget(dialog.forgotten)
                shown = {s.key for s in lessons}
                ai.experience.off = (ai.experience.off - shown) | dialog.off
                ai.save_experience()
        dialog.deleteLater()

    # -- settings and data ------------------------------------------------

    def _show_service(self) -> None:
        found = self.ai.candidates(Kind.CHAT, with_key=False)
        names = list(dict.fromkeys(c.name for c in found))
        if len(names) == 1:
            text = f"{names[0]}: {found[0].model or 'no model chosen'}"
        elif names:
            text = f"{names[0]} and {plural(len(names) - 1, 'more service')}"
        else:
            text = "No service allowed" if self.ai.connected else "Not connected"
        self.service.setText(text)
        self.service.setToolTip(", ".join(names) or text)
        self.show_data.setEnabled(bool(names))

    def _settings_changed(self) -> None:
        self._decided = {k: yes for k, yes in self._decided.items() if yes}  # refusals are asked about again
        self.drafter.decided = {k: yes for k, yes in self.drafter.decided.items() if yes}
        self._show_service()

    def edit_settings(self) -> None:
        dialog = AISettingsDialog(self.ai, self.window_)
        if dialog.exec() == QDialog.DialogCode.Accepted and not dialog.lasting:
            self._note(
                "Your key could not be stored by the operating system. It is kept until you close the application."
            )

    def view_data(self) -> None:
        candidates = self.ai.candidates(Kind.CHAT)
        if not candidates:
            return
        question = self.input.toPlainText().strip() or "(your question)"
        request = self._request(Task.CHAT, question, self._scope(), (), candidates)
        names = dict.fromkeys(c.name for c in line_up(candidates, self.ai.records, self.ai.healthiest))
        receiver = Receiver(("", ""), " or ".join(names))
        DataDialog(request.context, request.messages, [receiver], False, self.window_).exec()


def wants_repairs(text: str) -> tuple[str, ...]:
    """The sides to repair when a message plainly asks for that, such as "solve my issues in the pcb"."""
    low = text.casefold()
    polite = r"(?:please|can you|could you|i want you to|i need you to|you should|now|just|and|ok|hi|hello)"
    asked = re.match(rf"^\W*(?:{polite}\W+)*(?:{_VERBS})\b(.*)$", low, re.S)
    if not asked or len(low.split()) > 14 or not re.search(rf"\b(?:{_THINGS})\b", asked[1]):
        return ()
    board = re.search(r"\b(?:pcb|board|layout|traces?|drc)\b", low) or re.search(r"\broute", low)
    sheet = re.search(r"\b(?:schematic|circuit|erc)\b", low)
    return ("pcb",) if board and not sheet else ("schematic",) if sheet and not board else SIDES


def _is_order(question: str) -> bool:
    """Whether the user wants a change, and not a repair, for which the program has its own way."""
    return asks_for_edit(question) and not wants_repairs(question)


def _place(candidate: Candidate) -> tuple[str, str]:
    return candidate.provider, candidate.connection.address


def _user(text: str) -> str:
    return f"<hr><p><b>{escape(text).replace(chr(10), '<br>')}</b></p>"


def _rich(text: str) -> str:
    """Escaped text with the little formatting models like to use. Never links or pictures."""
    html = escape(text)
    html = re.sub(r"\*\*(\S(?:[^*]*\S)?)\*\*", r"<b>\1</b>", html)
    html = re.sub(r"`([^`\n]+)`", r"<code>\1</code>", html)
    return html.replace("\n", "<br>")


def _short(answer: Answer) -> str:
    """What the model is reminded of later."""
    lines = [answer.reply] if answer.reply else []
    lines += [f"- {f.issue_type}: {f.suggested_action or f.explanation}" for f in answer.findings]
    text = "\n".join(lines)
    return text if len(text) <= 1500 else text[:1499] + "…"
