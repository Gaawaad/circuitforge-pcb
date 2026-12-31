"""The dialog with the AI services and the order in which they are asked."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPoint, QRect, QRectF, QSize, Qt, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QPainter
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLayout,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QTabWidget,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..ai.providers import PROVIDERS, QUICK, SEEING, STRONG, Connection, Message, automatic_model, seeing_model
from ..ai.router import DEFAULT_ROUTES, GRADES, KINDS, Candidate, Kind, Measured, Step
from .ai_meter import GOOD, limits_text, state_text
from .ai_settings import LEAST_DATA, MOST_DATA, AISettings, Job
from .widgets import plural

if TYPE_CHECKING:
    from .main_window import MainWindow
    from .theme import Theme

AUTOMATIC = "Automatic"
_TINY = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


class Switch(QCheckBox):
    """A check box that looks like a switch."""

    def __init__(self, theme: Theme, name: str) -> None:
        super().__init__()
        self.theme = theme
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAccessibleName(name)
        self.setToolTip("Only services that are switched on are ever asked")

    def sizeHint(self) -> QSize:
        return QSize(38, 22)

    def hitButton(self, _pos: QPoint) -> bool:
        return True

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        on = self.isChecked()
        body = QRectF(1, 2, 34, 18)
        if self.hasFocus():
            p.setPen(QColor(self.theme.text))
        else:
            p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.theme.accent if on else self.theme.border))
        p.drawRoundedRect(body, 9, 9)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(self.theme.accent_text if on else self.theme.muted))
        p.drawEllipse(QRectF(body.right() - 16 if on else body.left() + 2, 4, 14, 14))


class Pill(QLabel):
    def __init__(self, theme: Theme) -> None:
        super().__init__()
        self.theme = theme

    def say(self, text: str, color: str | None = None) -> None:
        color = color or self.theme.muted
        self.setText(text)
        self.setStyleSheet(f"color: {color}; border: 1px solid {color}; border-radius: 8px; padding: 0px 7px;")


class ServiceCard(QFrame):
    """One service. Nothing typed here is kept before OK."""

    changed = Signal()

    def __init__(self, ai: AISettings, provider: str, theme: Theme) -> None:
        super().__init__()
        self.ai, self.provider, self.theme = ai, provider, theme
        self.info = info = PROVIDERS[provider].info
        self.new_key: str | None = None  # typed, or empty when the stored one is to be deleted
        self.offered = ai.offered(provider)
        self._job: Job | None = None
        self._has_key = bool(info.needs_key and ai.keys.get(provider))
        self.setObjectName("card")
        self.setStyleSheet(
            f"QFrame#card {{ background: {theme.panel}; border: 1px solid {theme.border}; border-radius: 8px; }}"
        )
        draft = ai.connection(provider, with_key=False)

        name = QLabel(info.name)
        name.setProperty("role", "heading")
        self.state = Pill(theme)
        self.training = Pill(theme)
        self.switch = Switch(theme, f"Use {info.name}")
        self.switch.setChecked(ai.enabled(provider))
        self.switch.toggled.connect(self.renew)
        head = QHBoxLayout()
        head.addWidget(name)
        head.addWidget(self.state)
        head.addWidget(self.training)
        head.addStretch(1)
        head.addWidget(self.switch)
        note = QLabel(info.note, wordWrap=True)
        note.setProperty("role", "muted")

        self.account = QLineEdit(draft.account)
        self.account.setPlaceholderText(f"Your {info.account_label}")
        self.account.setVisible(bool(info.account_label))
        self.account.textEdited.connect(self.renew)
        self.key = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.key.setAccessibleName(f"API key for {info.name}")
        self.key.textEdited.connect(self._key_typed)
        self.look = QToolButton(text="Show", checkable=True)
        self.look.setToolTip("Show what you typed. A stored key is never shown.")
        self.look.toggled.connect(
            lambda on: self.key.setEchoMode(QLineEdit.EchoMode.Normal if on else QLineEdit.EchoMode.Password)
        )
        self.remove_key = QPushButton("Remove")
        self.remove_key.setToolTip("Delete the stored key")
        self.remove_key.clicked.connect(self._remove_key)
        self.get_key = QPushButton("Get a key…" if info.needs_key else "Get Ollama…")
        self.get_key.setToolTip(info.key_page)
        self.get_key.clicked.connect(lambda: QDesktopServices.openUrl(QUrl(info.key_page)))
        self.test = QPushButton("Test")
        self.test.setToolTip("Ask for one short answer. No design data is sent.")
        self.test.clicked.connect(self.test_connection)
        keys = QHBoxLayout()
        for widget in (self.key, self.look, self.remove_key):
            keys.addWidget(widget, 1 if widget is self.key else 0)
            widget.setVisible(info.needs_key)
        if not info.needs_key:
            keys.addStretch(1)
        keys.addWidget(self.test)
        keys.addWidget(self.get_key)

        # -- what matters once it is switched on
        self.body = QWidget()
        body = QVBoxLayout(self.body)
        body.setContentsMargins(0, 0, 0, 0)
        self.models: dict[str, QComboBox] = {}
        models = QGridLayout()
        for number, (grade, tip) in enumerate(
            (
                (STRONG, "For questions, reviews and fixes"),
                (QUICK, "For short answers, and as a reserve with a limit of its own"),
                (SEEING, "For circuits in pictures and drawings. It has to be a model that can see"),
            )
        ):
            combo = QComboBox(editable=True)
            combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setToolTip(f"{tip}. “{AUTOMATIC}” uses a model that suits the assistant.")
            combo.wheelEvent = lambda event: event.ignore()  # type: ignore[method-assign]
            self.models[grade] = combo
            models.addWidget(QLabel(GRADES[grade]), number // 2, number % 2 * 2)
            models.addWidget(combo, number // 2, number % 2 * 2 + 1)
        models.setColumnStretch(1, 1)
        models.setColumnStretch(3, 1)
        self._list_models({g: ai.chosen_model(provider, g) for g in GRADES})
        self.load = QPushButton("Load list")
        self.load.setToolTip("Ask the service which models you can use")
        self.load.clicked.connect(self.load_models)
        models.addWidget(self.load, 1, 2, 1, 2, Qt.AlignmentFlag.AlignRight)
        body.addLayout(models)
        self.left = QLabel(wordWrap=True)
        self.left.setProperty("role", "muted")
        self.more = QToolButton(text="More settings", checkable=True)
        self.more.toggled.connect(lambda on: self.extra.setVisible(on))
        line = QHBoxLayout()
        line.addWidget(self.left, 1)
        line.addWidget(self.more, 0, Qt.AlignmentFlag.AlignTop)
        body.addLayout(line)
        self.extra = QWidget()
        self.extra.hide()
        form = QFormLayout(self.extra)
        form.setContentsMargins(0, 0, 0, 0)
        self.url = QLineEdit(draft.url or info.url)
        self.timeout = QSpinBox(minimum=5, maximum=900, suffix=" s", value=int(draft.timeout))
        self.timeout.setToolTip("Then the next service is asked")
        self.limit = QSpinBox(minimum=LEAST_DATA, maximum=MOST_DATA, singleStep=2_000, suffix=" characters")
        self.limit.setValue(ai.data_limit(provider))
        self.limit.setGroupSeparatorShown(True)
        self.limit.setToolTip("Larger designs are shortened to this size, and the assistant is told what is missing")
        self.own = QSpinBox(minimum=0, maximum=1_000_000, specialValueText="as reported by the service")
        self.own.setValue(ai.own_limit(provider))
        self.own.setToolTip(
            "If the service shows you a daily limit for your account, enter it here to see what is left"
        )
        self.paid = QCheckBox("I have a paid plan, whose terms rule out training with my data")
        self.paid.setChecked(ai.paid(provider))
        self.paid.toggled.connect(self.renew)
        self.usage = QLabel(wordWrap=True)
        self.usage.setToolTip("Counted by this program. The service's own page shows what it charges.")
        self.reset = QPushButton("Reset")
        self.reset.clicked.connect(self._reset_usage)
        used = QHBoxLayout()
        used.addWidget(self.usage, 1)
        used.addWidget(self.reset)
        form.addRow("Address", self.url)
        form.addRow("Give up after", self.timeout)
        form.addRow("Design data", self.limit)
        form.addRow("Requests a day", self.own)
        form.addRow(self.paid)
        form.addRow("Used so far", used)
        form.setRowVisible(self.url, info.url_editable)
        form.setRowVisible(self.paid, info.trains and not info.trains_paid)
        form.setRowVisible(self.own, info.needs_key)
        body.addWidget(self.extra)

        self.status = QLabel(wordWrap=True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self.status.hide()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(12, 10, 12, 10)
        layout.addLayout(head)
        layout.addWidget(note)
        layout.addWidget(self.account)
        layout.addLayout(keys)
        layout.addWidget(self.body)
        layout.addWidget(self.status)
        self._show_usage()
        self.renew()

    # -- what is entered --------------------------------------------------

    def model(self, grade: str) -> str:
        """Empty for an automatic choice."""
        text = self.models[grade].currentText().strip()
        return "" if text.startswith(AUTOMATIC) else text

    def _automatic(self, grade: str) -> str:
        if grade == SEEING:
            best = self.model(STRONG) or automatic_model(self.info, STRONG, self.offered)
            return seeing_model(self.info, best, self.offered)
        return automatic_model(self.info, grade, self.offered)

    def draft(self, grade: str = STRONG) -> Connection:
        """The connection as it is entered here, with an automatic model filled in."""
        typed = self.new_key if self.new_key is not None else self.ai.keys.get(self.provider)
        url = self.url.text().strip() if self.info.url_editable else ""
        return Connection(
            self.provider,
            self.model(grade) or self._automatic(grade),
            "" if url.rstrip("/") == self.info.url else url,
            self.account.text().strip(),
            float(self.timeout.value()),
            typed if self.info.needs_key else "",
        )

    def candidate(self, grade: str = STRONG) -> Candidate:
        return Candidate(self.draft(grade), grade, self.limit.value(), self.own.value())

    @property
    def ready(self) -> bool:
        has_key = self._has_key or not self.info.needs_key or bool(self.draft().url)
        return has_key and bool(self.account.text().strip() or not self.info.account_label)

    def store(self) -> bool:
        """Returns False when a key could only be kept until the application closes."""
        connection = replace(self.draft(), model=self.model(STRONG), key="")
        old = replace(
            self.ai.connection(self.provider, with_key=False), model=self.ai.chosen_model(self.provider, STRONG)
        )
        if self.new_key is not None or connection != old:
            self.ai.records.forgive(self.provider)
        self.ai.store(
            connection,
            self.model(QUICK),
            self.limit.value(),
            self.own.value(),
            self.paid.isChecked(),
            self.model(SEEING),
        )
        self.ai.set_offered(self.provider, self.offered)
        self.ai.switch(self.provider, self.switch.isChecked())
        return self.new_key is None or self.ai.keys.set(self.provider, self.new_key)

    # -- showing ----------------------------------------------------------

    def renew(self) -> None:
        on = self.switch.isChecked()
        if not self.ready:
            missing = self.info.account_label if self._has_key else "key"
            self.state.say(f"No {missing}", self.theme.warning if on else None)
        elif not on:
            self.state.say("Off")
        else:
            why, tone = state_text(self.candidate(), self.ai.records)
            color = {"error": self.theme.error, "warning": self.theme.warning}.get(tone, GOOD)
            self.state.say((why[:1].upper() + why[1:]) or "Ready", color)
        trains = self.info.trains_paid if self.paid.isChecked() else self.info.trains
        if not self.info.needs_key and self.draft().local:
            self.training.say("Stays on this computer", GOOD)
        else:
            self.training.say("May train with your data" if trains else "No training", None if trains else GOOD)
        self.body.setVisible(on)
        self.test.setEnabled(self.ready and self._job is None)
        self.remove_key.setEnabled(self._has_key)
        self._show_key_hint()
        parts = []
        for grade in GRADES:
            c = self.candidate(grade)
            if c.model and (grade == STRONG or c.model != self.draft().model):
                text = limits_text(c, self.ai.records)
                took = self.ai.records.seconds(c.provider, c.model)
                parts.append(f"{c.model}: {text}" + (f", {took:.1f} s per answer" if took is not None else ""))
        self.left.setText("\n".join(parts) or "Choose a model. “Load list” shows what you can use.")
        self.changed.emit()

    def _show_key_hint(self) -> None:
        if self.new_key == "":
            text = "The key is deleted when you choose OK"
        elif not self.ai.keys.lasting:
            text = "Kept until you close the application"
            self.key.setToolTip("This computer offers no credential storage, so the key has to be entered every time")
        else:
            text = "Key stored. Paste a new one to replace it" if self._has_key else "Paste your key here"
        self.key.setPlaceholderText(text)

    def _list_models(self, chosen: dict[str, str]) -> None:
        for grade, combo in self.models.items():
            automatic = self._automatic(grade)
            combo.clear()
            combo.addItems([f"{AUTOMATIC}: {automatic}" if automatic else AUTOMATIC, *self.offered])
            combo.setEditText(chosen[grade] or combo.itemText(0))
            line = combo.lineEdit()
            assert line is not None
            line.setCursorPosition(0)

    def _key_typed(self, text: str) -> None:
        self.new_key = text.strip() or None
        self._has_key = bool(self.new_key or self.ai.keys.get(self.provider))
        if self.new_key and not self.switch.isChecked():
            self.switch.setChecked(True)  # whoever enters a key wants to use it
        self.renew()

    def _remove_key(self) -> None:
        self.new_key = ""
        self._has_key = False
        self.key.clear()
        self.renew()

    def _show_usage(self) -> None:
        def said(numbers: tuple[int, int, int]) -> str:
            return f"{plural(numbers[0], 'answer')}, {numbers[1] + numbers[2]:,} tokens"

        today = self.ai.usage(self.provider, date.today().isoformat())
        total = self.ai.usage(self.provider, "total")
        self.usage.setText(f"Today {said(today)}. In all {said(total)}.")
        self.reset.setEnabled(total[0] > 0)

    def _reset_usage(self) -> None:
        self.ai.reset_usage(self.provider)
        self._show_usage()

    # -- asking the service -----------------------------------------------

    def _start(self, work: Callable[[Measured], object], done: Callable[[Any], None], text: str) -> None:
        self.say(text)
        self.load.setEnabled(False)
        measured = Measured(self.candidate(), self.ai.records, self.ai.transport)
        self._job = job = Job(lambda: work(measured), self)
        self.test.setEnabled(False)
        job.done.connect(done)
        job.failed.connect(lambda error: self._finish(str(error), False))
        job.start()

    def _finish(self, text: str, good: bool) -> None:
        self.stop()
        self.load.setEnabled(True)
        self.renew()
        self.say(text, good)

    def stop(self) -> None:
        if self._job:
            self._job.abandon()
            self._job = None

    def say(self, text: str, good: bool = True) -> None:
        self.status.setProperty("role", "" if good else "error")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(text)
        self.status.setVisible(bool(text))

    def _offer(self, names: list[str]) -> None:
        chosen = {g: self.model(g) for g in GRADES}
        self.offered = [n for n in names if " " not in n]
        self._list_models(chosen)

    def load_models(self) -> None:
        def done(names: list[str]) -> None:
            self._offer(names)
            self._finish(f"{plural(len(names), 'model')} to choose from." if names else "No model was found.", True)

        self._start(lambda m: m.service.models(), done, "Asking for the list of models…")

    def test_connection(self) -> None:
        """The list of models first, because an automatic choice depends on it."""
        info, records, transport = self.info, self.ai.records, self.ai.transport
        candidate, automatic = self.candidate(), not self.model(STRONG)
        question = [
            Message("system", "Answer only with JSON."),
            Message("user", 'This is a connection test. Answer with {"ok": true}.'),
        ]

        def work(measured: Measured) -> object:
            names: list[str] = []
            asked = candidate
            if automatic:
                names = measured.service.models()
                model = automatic_model(info, STRONG, names)
                asked = replace(candidate, connection=replace(candidate.connection, model=model))
                measured = Measured(asked, records, transport)
            reply = measured.run(lambda service: service.complete(question, _TINY))
            measured.look_up_limits()
            return names, asked.model, reply

        def done(found: Any) -> None:
            names, model, reply = found
            if names:
                self._offer(names)
            self.ai.count(self.provider, reply.usage)
            self._show_usage()
            self._finish(f"{model} answered. No design data was sent for this test.", True)

        self._start(work, done, "Waiting for an answer…")


class FlowLayout(QLayout):
    """Places widgets in rows, like words in a text."""

    def __init__(self, gap: int = 6) -> None:
        super().__init__()
        self._items: list[Any] = []
        self._gap = gap

    def addItem(self, item) -> None:
        self._items.append(item)

    def count(self) -> int:
        return len(self._items)

    def itemAt(self, index: int):
        return self._items[index] if 0 <= index < len(self._items) else None

    def takeAt(self, index: int):
        return self._items.pop(index) if 0 <= index < len(self._items) else None

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(QRect(0, 0, width, 0), False)

    def sizeHint(self) -> QSize:
        return self.minimumSize()

    def minimumSize(self) -> QSize:
        sizes = [i.sizeHint() for i in self._items]
        return QSize(max((s.width() for s in sizes), default=0), max((s.height() for s in sizes), default=0))

    def setGeometry(self, rect: QRect) -> None:
        super().setGeometry(rect)
        self._place(rect, True)

    def _place(self, rect: QRect, really: bool) -> int:
        x, y, height = rect.x(), rect.y(), 0
        for item in self._items:
            size = item.sizeHint()
            if x > rect.x() and x + size.width() > rect.right() + 1:
                x, y, height = rect.x(), y + height + self._gap, 0
            if really:
                item.setGeometry(QRect(QPoint(x, y), size))
            x, height = x + size.width() + self._gap, max(height, size.height())
        return y + height - rect.y()


class HealthBar(QWidget):
    def __init__(self, theme: Theme, value: int) -> None:
        super().__init__()
        self.theme, self.value = theme, value
        self.setFixedHeight(16)
        self.setMinimumWidth(120)

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        track = QRectF(0, 5, self.width(), 6)
        p.setBrush(QColor(self.theme.border))
        p.drawRoundedRect(track, 3, 3)
        color = GOOD if self.value >= 60 else self.theme.warning if self.value >= 30 else self.theme.error
        p.setBrush(QColor(color))
        if self.value:
            p.drawRoundedRect(QRectF(0, 5, max(6.0, track.width() * self.value / 100), 6), 3, 3)


class RoutingPage(QWidget):
    """The order in which services are asked, for each kind of question."""

    def __init__(self, ai: AISettings, cards: dict[str, ServiceCard], theme: Theme) -> None:
        super().__init__()
        self.ai, self.cards, self.theme = ai, cards, theme
        self.routes = {kind: ai.route(kind) for kind in Kind}
        intro = QLabel(
            "Each kind of question goes to the first service in its list. When that one is at its limit, does not "
            "answer, or has too little room for the request, the next one is asked. Only services that are switched on "
            "take part, and design data only goes to those that you allow for the open project.",
            wordWrap=True,
        )
        intro.setProperty("role", "muted")
        self.healthiest = QCheckBox("Ask the healthiest service first instead of keeping to the order")
        self.healthiest.setToolTip("Health is made of recent success, room left under the limits, and speed")
        self.healthiest.setChecked(ai.healthiest)
        head = QLabel("Health at the moment")
        head.setProperty("role", "heading")
        self.health = QGridLayout()
        self.health.setColumnStretch(1, 1)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(head)
        layout.addLayout(self.health)
        layout.addWidget(self.healthiest)
        self.flows: dict[Kind, FlowLayout] = {}
        for kind, (title, tip) in KINDS.items():
            line = QFrame(frameShape=QFrame.Shape.HLine)
            line.setStyleSheet(f"color: {theme.border};")
            layout.addWidget(line)
            name = QLabel(title)
            name.setProperty("role", "heading")
            what = QLabel(tip)
            what.setProperty("role", "muted")
            box = QWidget()
            policy = QSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum)
            policy.setHeightForWidth(True)
            box.setSizePolicy(policy)
            self.flows[kind] = flow = FlowLayout()
            box.setLayout(flow)
            layout.addWidget(name)
            layout.addWidget(what)
            layout.addWidget(box)
        layout.addStretch(1)
        self.renew()

    def renew(self) -> None:
        while item := self.health.takeAt(0):
            _drop(item.widget())
        records = self.ai.records
        shown = [c for c in self.cards.values() if c.switch.isChecked() and c.ready]
        for row, card in enumerate(shown):
            candidate = card.candidate()
            score, took = candidate.score(records), records.seconds(candidate.provider, candidate.model)
            why, _ = state_text(candidate, records)
            detail = QLabel(why or (f"{took:.1f} s per answer" if took is not None else "not used yet"))
            detail.setProperty("role", "muted")
            for column, widget in enumerate(
                (QLabel(card.info.name), HealthBar(self.theme, score), QLabel(str(score)), detail)
            ):
                self.health.addWidget(widget, row, column)
        if not shown:
            self.health.addWidget(QLabel("No service is ready yet."), 0, 0, 1, 4)
        for kind in Kind:
            self._show_route(kind)

    def _show_route(self, kind: Kind) -> None:
        flow, steps, theme = self.flows[kind], self.routes[kind], self.theme
        while item := flow.takeAt(0):
            _drop(item.widget())
        number = 0
        for index, step in enumerate(steps):
            card = self.cards[step.provider]
            on = card.switch.isChecked() and card.ready
            number += on
            model = card.draft(step.grade).model.rsplit("/", 1)[-1] or "no model"
            chip = QToolButton(text=f"{f'{number}.  ' if on else ''}{card.info.name}  {GRADES[step.grade]}")
            chip.setToolTip(f"{model}" if on else f"{model}. Not switched on, so it is passed over.")
            color, edge = (theme.text, GOOD) if on else (theme.muted, theme.border)
            chip.setStyleSheet(
                f"QToolButton {{ color: {color}; border: 1px solid {edge}; border-radius: 6px; padding: 4px 8px; }}"
                f"QToolButton::menu-indicator {{ image: none; }}"
            )
            menu = QMenu(chip)
            for text, target in (("Move to the front", 0), ("Move earlier", index - 1), ("Move later", index + 1)):
                action = menu.addAction(text, lambda i=index, t=target, k=kind: self._move(k, i, t))
                action.setEnabled(0 <= target < len(steps) and target != index)
            menu.addSeparator()
            menu.addAction("Remove", lambda i=index, k=kind: self._remove(k, i))
            chip.setMenu(menu)
            chip.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
            flow.addWidget(chip)
        rest = [Step(p, g) for p in PROVIDERS for g in GRADES if Step(p, g) not in steps]
        add = QToolButton(text="+ Add")
        menu = QMenu(add)
        for step in rest:
            text = f"{PROVIDERS[step.provider].info.name}, {GRADES[step.grade]}"
            menu.addAction(text, lambda s=step, k=kind: self._add(k, s))
        add.setStyleSheet("QToolButton { padding: 4px 8px; } QToolButton::menu-indicator { image: none; }")
        add.setMenu(menu)
        add.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        add.setEnabled(bool(rest))
        flow.addWidget(add)
        if tuple(steps) != DEFAULT_ROUTES[kind]:
            reset = QToolButton(text="Reset")
            reset.setToolTip("Back to the suggested order")
            reset.clicked.connect(lambda _c=False, k=kind: self._reset(k))
            flow.addWidget(reset)
        flow.invalidate()

    def _move(self, kind: Kind, index: int, target: int) -> None:
        steps = self.routes[kind]
        steps.insert(target, steps.pop(index))
        self._show_route(kind)

    def _remove(self, kind: Kind, index: int) -> None:
        del self.routes[kind][index]
        self._show_route(kind)

    def _add(self, kind: Kind, step: Step) -> None:
        self.routes[kind].append(step)
        self._show_route(kind)

    def _reset(self, kind: Kind) -> None:
        self.routes[kind] = list(DEFAULT_ROUTES[kind])
        self._show_route(kind)


def _drop(widget: QWidget | None) -> None:
    if widget:
        widget.hide()
        widget.deleteLater()


def _scrolled(widget: QWidget) -> QScrollArea:
    area = QScrollArea(widgetResizable=True, frameShape=QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setWidget(widget)
    return area


class AISettingsDialog(QDialog):
    def __init__(self, ai: AISettings, window: MainWindow) -> None:
        super().__init__(window)
        self.setWindowTitle("AI settings")
        self.ai = ai
        self.lasting = True
        theme = window.colors.theme
        intro = QLabel(
            "The assistant is optional. It uses services of your choice with your own accounts, and it never changes "
            "your design without asking. With several services it can go on when one reaches its limit.",
            wordWrap=True,
        )
        self.cards = {p: ServiceCard(ai, p, theme) for p in PROVIDERS}
        page = QWidget()
        services = QVBoxLayout(page)
        services.addWidget(intro)
        for card in self.cards.values():
            services.addWidget(card)
        services.addStretch(1)
        self.routing = RoutingPage(ai, self.cards, theme)
        self.tabs = QTabWidget()
        self.tabs.addTab(_scrolled(page), "Services")
        self.tabs.addTab(_scrolled(self.routing), "Routing")
        self.tabs.currentChanged.connect(lambda _i: self.routing.renew())
        self.local_only = QCheckBox("Never send design data to other computers")
        self.local_only.setToolTip("Only a model on this computer can be used then")
        self.local_only.setChecked(ai.local_only)
        self.status = QLabel()
        self.status.setProperty("role", "muted")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        # Enter in a field must not start a test or open a web page.
        for button in self.findChildren(QPushButton):
            button.setAutoDefault(False)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.local_only)
        layout.addWidget(self.status)
        layout.addWidget(buttons)
        self.resize(780, 720)
        for card in self.cards.values():
            card.changed.connect(self._count)
        self.local_only.toggled.connect(self._count)
        self._count()

    def _count(self) -> None:
        on = [c for c in self.cards.values() if c.switch.isChecked()]
        ready = [c for c in on if c.ready]
        text = f"{len(ready)} of {len(self.cards)} services ready."
        if self.local_only.isChecked() and any(not c.draft().local for c in on):
            text += " Those on other computers are not asked."
        self.status.setText(text)

    def accept(self) -> None:
        self.lasting = all([card.store() for card in self.cards.values()])
        for kind, steps in self.routing.routes.items():
            self.ai.set_route(kind, steps)
        self.ai.set_healthiest(self.routing.healthiest.isChecked())
        self.ai.set_local_only(self.local_only.isChecked())
        self.ai.changed.emit()
        super().accept()

    def done(self, result: int) -> None:
        for card in self.cards.values():
            card.stop()
        self.ai.save_records()
        super().done(result)
