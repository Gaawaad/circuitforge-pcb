"""Shows several placements of the whole board side by side, with what speaks for each one."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from html import escape

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListView,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.model import Board, Component
from ..core.ops import OperationError
from ..core.placements import SUITS, Comparison, Kind, Placement, compare_placements
from ..core.ports import Port, Role, Side, find_ports
from ..core.schematic import Schematic
from .ai_dialogs import BoardPicture
from .ai_settings import Job
from .render import View
from .state import AppState
from .theme import Palette
from .widgets import ChoiceCombo, plural

#: How each kind of port is marked on the pictures. The word is always there, so the colour is only a help.
TAGS = {
    Role.POWER: ("POWER", "#e5484d"),
    Role.INPUT: ("IN", "#3b9eff"),
    Role.OUTPUT: ("OUT", "#f5a524"),
    Role.BOTH: ("IN/OUT", "#a78bfa"),
    Role.CONTROL: ("CONTROL", "#46a758"),
}
THUMB = QSize(138, 100)
#: What the user said about a part: what it is for, and where it goes. Kept while the program runs.
Choices = dict[str, tuple[Role, Side]]


class PlacementPicture(BoardPicture):
    """A board with its inputs, outputs and supplies marked."""

    def __init__(self, palette: Palette, board: Board, title: str, small: bool = False) -> None:
        self.ports: Sequence[Port] = ()
        self.lines: Sequence[tuple] = ()
        self.small = small
        super().__init__(palette, board, (), title)

    def show_placement(self, one: Placement, ports: Sequence[Port], title: str) -> None:
        self.ports, self.lines, self.title = ports, one.measures.open, title
        self.set_board(one.board, ())

    def draw_notes(self, p: QPainter, view: View) -> None:
        line = QColor(self.palette_.theme.muted)
        line.setAlpha(150)
        p.setPen(QPen(line, 0.8))
        for a, b in self.lines:
            p.drawLine(view.to_screen(a), view.to_screen(b))
        font = QFont(p.font())
        font.setPixelSize(11)
        font.setBold(True)
        p.setFont(font)
        for port in self.ports:
            comp = self.board.objects.get(port.key)
            if port.role not in TAGS or not isinstance(comp, Component) or not (at := self.board.object_bbox(comp)):
                continue
            word, name = TAGS[port.role]
            color = QColor(name)
            box = QRectF(view.to_screen((at[0], at[3])), view.to_screen((at[2], at[1]))).adjusted(-2, -2, 2, 2)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color, 1.5 if self.small else 2))
            p.drawRoundedRect(box, 3, 3)
            if self.small:  # no room for words
                color.setAlpha(190)
                p.fillRect(box, color)
                continue
            metrics = QFontMetricsF(font)
            tag = QRectF(QPointF(), metrics.size(0, word)).adjusted(-4, -1, 4, 1)
            tag.moveCenter(box.center())
            tag.moveLeft(max(2.0, min(tag.left(), self.width() - tag.width() - 2)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(tag, 3, 3)
            p.setPen(QColor("#101418"))
            p.drawText(tag, Qt.AlignmentFlag.AlignCenter, word)
        p.setFont(QFont())


class PlacementsDialog(QDialog):
    """Asks where the connectors belong, suggests placements for that, and lets the user pick one."""

    def __init__(
        self, state: AppState, colors: Palette, choices: Choices, parent: QWidget | None = None, *, start: bool = True
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Recommended placements")
        self.state, self.colors, self.choices = state, colors, choices
        self.board, self.sheet = state.board.snapshot(), Schematic(dict(state.sheet.design.objects))
        self.ports = [self._corrected(p) for p in find_ports(self.board, self.sheet)]
        self.used: Sequence[Port] = self.ports  # what the results shown are made for
        self.result: Comparison | None = None
        self._job: Job | None = None
        self._stopped = False
        self._picked: Kind | None = None  # once the user has chosen one, new results do not change that

        self.table = self._port_table()
        head = QLabel("Connectors and controls")
        head.setProperty("role", "heading")
        hint = QLabel(
            "Correct what was not understood, or choose a side because of your housing."
            if self.ports
            else "This board has no connectors or controls, so only the other parts are placed.",
            wordWrap=True,
        )
        hint.setProperty("role", "muted")
        self.route = QCheckBox("Draw the traces too")
        self.route.setChecked(any(True for _ in self.board.traces))
        self.route.setToolTip("Every suggestion is then compared by the traces that really find a way. Takes longer")
        self.route.toggled.connect(self._edited)
        self.again = QPushButton("Suggest again")
        self.again.clicked.connect(self.start)
        side = QWidget()
        left = QVBoxLayout(side)
        left.setContentsMargins(0, 0, 0, 0)
        left.addWidget(head)
        left.addWidget(hint)
        left.addWidget(self.table, 1)
        left.addWidget(self.route)
        left.addWidget(self.again)

        self.advice = QLabel(wordWrap=True)
        self.advice.setProperty("role", "heading")
        self.before = PlacementPicture(colors, self.board, "Now")
        self.before.ports = self.ports
        self.after = PlacementPicture(colors, self.board, "")
        pictures = QHBoxLayout()
        pictures.addWidget(self.before, 1)
        pictures.addWidget(self.after, 1)
        self.list = QListWidget()
        self.list.setViewMode(QListView.ViewMode.IconMode)
        self.list.setFlow(QListView.Flow.LeftToRight)
        self.list.setWrapping(False)
        self.list.setMovement(QListView.Movement.Static)
        self.list.setIconSize(THUMB)
        self.list.setGridSize(QSize(THUMB.width() + 9, THUMB.height() + 58))
        self.list.setFixedHeight(THUMB.height() + 76)
        self.list.setWordWrap(True)
        self.list.setAccessibleName("Suggestions")
        self.list.currentRowChanged.connect(self._show_chosen)
        self.list.itemClicked.connect(self._pick)
        self.list.itemDoubleClicked.connect(lambda _i: self.apply.isEnabled() and self.accept())
        self.details = QLabel(wordWrap=True)
        self.details.setTextFormat(Qt.TextFormat.RichText)
        self.progress = QProgressBar(textVisible=False, maximum=0)
        self.progress.setFixedHeight(6)
        self.status = QLabel(wordWrap=True)
        self.status.setProperty("role", "muted")
        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("Keep the suggestions that are there already")
        self.stop_button.clicked.connect(self.stop)
        working = QHBoxLayout()
        working.addWidget(self.status, 1)
        working.addWidget(self.stop_button)
        main = QWidget()
        right = QVBoxLayout(main)
        right.setContentsMargins(0, 0, 0, 0)
        right.addWidget(self.advice)
        right.addLayout(pictures, 1)
        right.addWidget(self.list)
        right.addWidget(self.details)
        right.addWidget(self.progress)
        right.addLayout(working)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(side)
        split.addWidget(main)
        split.setStretchFactor(1, 1)
        split.setSizes([330, 900])
        split.setChildrenCollapsible(False)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.apply = buttons.addButton("Use this placement", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(split, 1)
        layout.addWidget(buttons)
        self.resize(1260, 780)
        self.finished.connect(lambda _r: self._drop())
        self._show_result()
        if start:
            self.start()

    # -- connectors --------------------------------------------------------

    def _corrected(self, port: Port) -> Port:
        role, side = self.choices.get(port.key, (port.role, port.side))
        return replace(port, role=role, side=side)

    def _port_table(self) -> QTableWidget:
        table = QTableWidget(len(self.ports), 3)
        table.setHorizontalHeaderLabels(["Part", "What it is", "Side"])
        table.verticalHeader().hide()
        table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        for row, port in enumerate(self.ports):
            item = QTableWidgetItem(f"{port.ref}  {port.text}".rstrip())
            item.setToolTip(f"{port.ref}  {port.text}\n{port.why}.")
            table.setItem(row, 0, item)
            lights = port.role is Role.LIGHTS
            roles = [Role.LIGHTS] if lights else [r for r in Role if r is not Role.LIGHTS]
            sides = (Side.STAY, Side.ANYWHERE) if lights else tuple(Side)
            what = ChoiceCombo({r.value: r for r in roles}, port.role)
            what.setToolTip(f"{port.why}.")
            what.setAccessibleName(f"What {port.ref} is")
            what.picked.connect(lambda value, n=row: self._set(n, role=value))
            where = ChoiceCombo({s.value: s for s in sides}, port.side)
            where.setAccessibleName(f"Side of {port.ref}")
            where.picked.connect(lambda value, n=row: self._set(n, side=value))
            table.setCellWidget(row, 1, what)
            table.setCellWidget(row, 2, where)
        header = table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        return table

    def _set(self, row: int, **what: object) -> None:
        port = replace(self.ports[row], **what)  # type: ignore[arg-type]
        if port == self.ports[row]:
            return
        self.ports = [*self.ports[:row], port, *self.ports[row + 1 :]]
        self.choices[port.key] = (port.role, port.side)
        self._edited()

    def _edited(self) -> None:
        self.again.setDefault(True)
        self.status.setText("Press Suggest again to use your changes.")

    # -- working it out ----------------------------------------------------

    def start(self) -> None:
        self._drop()
        self._stopped, self._picked, self.result = False, None, None
        board, sheet, ports, route = self.board, self.sheet, list(self.ports), self.route.isChecked()
        self.used = ports
        self._show_result()

        def work() -> Comparison | OperationError:
            try:
                return compare_placements(
                    board,
                    sheet,
                    ports,
                    route,
                    wanted=lambda: self._job is job and not self._stopped,
                    tell=lambda so_far, coming: job.news.emit((replace(so_far, found=list(so_far.found)), coming)),
                )
            except OperationError as exc:
                return exc

        job = Job(work, self, "working out placements")
        self._job = job
        job.news.connect(lambda news: self._job is job and self._heard(*news))
        job.done.connect(lambda result: self._job is job and self._done(result))
        job.failed.connect(lambda error: self._job is job and self._done(error))
        self._set_busy(True)
        self.status.setText("Looking for placements…")
        self.state.give_way("placements", True)
        job.start()

    def stop(self) -> None:
        """Keep what is there."""
        self._stopped = True
        if self._job:
            self._job.cancel()
            self.status.setText("Stopping…")
            self.stop_button.setEnabled(False)

    def _drop(self) -> None:
        if self._job:
            self._job.abandon()
            self._job = None
        self.state.give_way("placements", False)

    def _set_busy(self, on: bool) -> None:
        self.progress.setVisible(on)
        self.stop_button.setVisible(on)
        self.stop_button.setEnabled(on)
        self.again.setText("Start again" if on else "Suggest again")

    def _heard(self, so_far: Comparison, coming: str) -> None:
        if so_far.found:
            self.result = so_far
            self._show_result()
        if coming and not self._stopped:
            self.status.setText(f"Working on: {coming}…")

    def _done(self, result: Comparison | Exception) -> None:
        self._job = None
        self.state.give_way("placements", False)
        self._set_busy(False)
        if isinstance(result, Comparison):
            self.result = result
            self.status.setText("\n".join(f"Left out: {line}" for line in result.details))
            self._show_result()
        elif self._stopped:
            self.status.setText("Stopped.")
        else:
            self.status.setText(str(result))
        if self.ports != self.used or (self.result and self.route.isChecked() != self.result.routed):
            self._edited()

    # -- the results -------------------------------------------------------

    @property
    def chosen(self) -> Placement | None:
        row = self.list.currentRow()
        return self.result.found[row] if self.result and 0 <= row < len(self.result.found) else None

    def _pick(self) -> None:
        if one := self.chosen:
            self._picked = one.kind

    def _show_result(self) -> None:
        result = self.result
        found = result.found if result else []
        best = result.best if result else None
        with QSignalBlocker(self.list):
            self.list.clear()
            for one in found:
                item = QListWidgetItem(self._thumbnail(one), self._caption(one, one is best))
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
                item.setToolTip(SUITS[one.kind])
                if one is best:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.list.addItem(item)
            kinds = [one.kind for one in found]
            if found:
                self.list.setCurrentRow(kinds.index(self._picked) if self._picked in kinds else 0)
        self.advice.setText(result.advice if result else "Several placements are being worked out.")
        if result:
            self.before.show_placement(result.now, self.used, "Now")
        self._show_chosen()

    def _thumbnail(self, one: Placement) -> QIcon:
        picture = PlacementPicture(self.colors, one.board, "", small=True)
        picture.setMinimumSize(THUMB)
        picture.resize(THUMB)
        picture.show_placement(one, self.used, "")
        icon = QIcon(picture.grab())
        picture.deleteLater()
        return icon

    def _caption(self, one: Placement, best: bool) -> str:
        m = one.measures
        facts = [f"{m.length / 1e6:.0f} mm"]
        if self.result and self.result.routed:
            facts.append(f"{m.missing} missing" if m.missing else plural(m.vias, "via"))
        elif m.crossings is not None:
            facts.append(plural(m.crossings, "crossing"))
        return f"{'★ ' if best else ''}{one.name}\n{', '.join(facts)}"

    def _show_chosen(self, _row: int = -1) -> None:
        one = self.chosen
        self.apply.setEnabled(one is not None)
        self.after.setVisible(one is not None)
        if one is None or self.result is None:
            self.details.setText("")
            return
        self.after.show_placement(one, self.used, one.name)
        rows = [f"<b>{escape(one.name)}</b>. {escape(SUITS[one.kind])}"]
        if one.good:
            rows.append("<b>For it:</b> " + escape(". ".join(one.good)) + ".")
        if one.weak:
            rows.append("<b>Against it:</b> " + escape(". ".join(one.weak)) + ".")
        if note := self._note():
            rows.append(escape(note))
        self.details.setText("<br>".join(rows))

    def _note(self) -> str:
        """What using a placement does to the traces that are there."""
        assert self.result
        if not any(True for _ in self.board.traces):
            return ""
        if not self.result.routed:
            return "The traces of the moved parts are removed. Use Route missing connections afterwards."
        rules = self.board.rules
        if rules.length_groups or rules.pairs:
            return "Differential pairs and equal lengths are drawn as ordinary traces, so route and match them again."
        return ""
