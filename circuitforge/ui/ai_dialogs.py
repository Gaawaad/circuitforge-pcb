"""Shows what is sent to an AI service, and what proposed changes would do."""

from __future__ import annotations

import json
from collections.abc import Sequence

from PySide6.QtCore import QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontDatabase, QPainter, QPen
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..ai.answers import Change
from ..ai.context import Context
from ..ai.proposals import Plan, moved_parts, plan
from ..ai.providers import Message
from ..core.checks import Severity
from ..core.model import Board, Layer
from ..core.zones import fill_board
from .render import Renderer, View
from .state import LAYERS, AppState
from .theme import Palette
from .widgets import plural


def reading_pane(text: str) -> QPlainTextEdit:
    pane = QPlainTextEdit(text, readOnly=True)
    pane.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
    pane.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
    return pane


class DataDialog(QDialog):
    """Exactly what goes to the service. Asks for permission when ``receiver`` is a cloud service."""

    def __init__(
        self, context: Context, messages: Sequence[Message], receiver: str, ask: bool, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        size = sum(len(m.text) for m in messages)
        if ask:
            self.setWindowTitle("Send design data?")
            text = f"This will be sent to {receiver} over the internet: {context.summary}."
        else:
            self.setWindowTitle("Data for the assistant")
            text = f"With your next question, {receiver} gets: {context.summary}."
        head = QLabel(text, wordWrap=True)
        head.setProperty("role", "heading")
        details = [f"{size:,} characters in all. File names, the title and the author are not included."]
        if context.left_out:
            details.append(f"Left out to keep it short: {', '.join(context.left_out)}.")
        note = QLabel(" ".join(details), wordWrap=True)
        note.setProperty("role", "muted")
        tabs = QTabWidget()
        self.data = reading_pane(json.dumps(context.data, ensure_ascii=False, indent=2))
        tabs.addTab(self.data, "Design data")
        everything = "\n\n".join(f"=== {m.role} ===\n{m.text}" for m in messages)
        self.everything = reading_pane(everything)
        tabs.addTab(self.everything, "Whole message")
        self.remember = QCheckBox(f"Do not ask again for {receiver} while this project is open")
        self.remember.setVisible(ask)
        if ask:
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
            self.send = buttons.addButton("Send", QDialogButtonBox.ButtonRole.AcceptRole)
        else:
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(head)
        layout.addWidget(note)
        layout.addWidget(tabs, 1)
        layout.addWidget(self.remember)
        layout.addWidget(buttons)
        self.resize(640, 560)


class BoardPicture(QWidget):
    """A small picture of a board with some parts marked."""

    def __init__(self, palette: Palette, board: Board, marked: Sequence[str], title: str) -> None:
        super().__init__()
        self.palette_, self.title = palette, title
        self.renderer = Renderer(palette)
        self.setMinimumSize(260, 200)
        self.set_board(board, marked)

    def set_board(self, board: Board, marked: Sequence[str]) -> None:
        self.board, self.marked = board, set(marked)
        self.fills = fill_board(board)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(380, 290)

    def paintEvent(self, _event) -> None:
        theme = self.palette_.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.canvas))
        box = self.board.bbox()
        if box:
            view = View()
            view.fit(box, self.width(), self.height() - 20, 12)
            view.y += 20
            visible = {key: key not in ("courtyard", "text", "grid") for key in LAYERS}
            self.renderer.draw_board_area(p, view, self.board.outline)
            area = view.visible_box(self.width(), self.height())
            self.renderer.draw_objects(p, view, self.board.objects.values(), visible, Layer.TOP, area, fills=self.fills)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.accent), 2))
            for comp in self.board.components:
                if comp.ref in self.marked and (at := self.board.object_bbox(comp)):
                    a, b = view.to_screen((at[0], at[3])), view.to_screen((at[2], at[1]))
                    p.drawRoundedRect(QRectF(a - QPointF(3, 3), b + QPointF(3, 3)), 4, 4)
        p.setPen(QColor(theme.muted))
        p.drawText(QRectF(8, 4, self.width() - 16, 18), Qt.AlignmentFlag.AlignLeft, self.title)
        p.end()


class ProposalDialog(QDialog):
    """Proposed changes with their effect. The user picks which ones to make."""

    def __init__(self, state: AppState, colors: Palette, changes: Sequence[Change], parent: QWidget | None = None):
        super().__init__(parent)
        self.setWindowTitle("Proposed changes")
        self.state, self.changes = state, list(changes)
        intro = QLabel("The assistant proposes these changes. Nothing has been changed yet.", wordWrap=True)
        intro.setProperty("role", "heading")
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.plan = self._make(None)
        for step in self.plan.steps:
            text = f"{step.text}\nNot possible: {step.problem}" if step.problem else step.text
            if step.change.reason and not step.problem:
                text += f"\n{step.change.reason}"
            item = QListWidgetItem(text)
            flags = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
            item.setFlags(Qt.ItemFlag.NoItemFlags if step.problem else flags)
            item.setCheckState(Qt.CheckState.Unchecked if step.problem else Qt.CheckState.Checked)
            self.list.addItem(item)
        self.before = BoardPicture(colors, state.board, (), "Now")
        self.after = BoardPicture(colors, self.plan.after, (), "After the changes")
        pictures = QHBoxLayout()
        pictures.addWidget(self.before, 1)
        pictures.addWidget(self.after, 1)
        self.effect = QLabel(wordWrap=True)
        self.effect.setTextFormat(Qt.TextFormat.PlainText)
        hint = QLabel(
            "The rules check above is exact. Whether the changes are good engineering is for you to judge.",
            wordWrap=True,
        )
        hint.setProperty("role", "muted")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.apply = buttons.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.list, 1)
        layout.addLayout(pictures, 2)
        layout.addWidget(self.effect)
        layout.addWidget(hint)
        layout.addWidget(buttons)
        self.resize(820, 680)
        self.list.itemChanged.connect(lambda _i: self._refresh())
        self._show()

    def _make(self, chosen: set[int] | None) -> Plan:
        return plan(self.changes, self.state.board, self.state.sheet.design, self.state.follow, chosen)

    def _chosen(self) -> set[int]:
        rows = range(self.list.count())
        return {i for i in rows if self.list.item(i).checkState() == Qt.CheckState.Checked}

    def _refresh(self) -> None:
        self.plan = self._make(self._chosen())
        self._show()

    def _show(self) -> None:
        result, chosen = self.plan, self._chosen()
        marked = moved_parts(self.state.board, result.after)
        self.before.set_board(self.state.board, marked)
        self.after.set_board(result.after, marked)
        self.effect.setText(describe_effect(result))
        serious = any(i.severity is Severity.ERROR for i in result.new)
        self.effect.setProperty("role", "error" if serious else "")
        self.effect.style().unpolish(self.effect)
        self.effect.style().polish(self.effect)
        self.apply.setEnabled(not result.empty)
        self.apply.setText(f"Apply {plural(len(chosen), 'change')}" if chosen else "Apply")


def describe_effect(result: Plan) -> str:
    """What the design rules check says about a plan."""
    if result.empty:
        return "Nothing would change."
    lines = []
    if result.new:
        lines.append(f"The design rules check would report {plural(len(result.new), 'new problem')}:")
        lines += [f"  • {i.severity.value}: {i.text}" for i in result.new[:5]]
        if len(result.new) > 5:
            lines.append(f"  • and {len(result.new) - 5} more")
    else:
        lines.append("The design rules check finds no new problems.")
    if result.solved:
        lines.append(f"{plural(len(result.solved), 'reported problem')} would be solved.")
    before, after = result.missing
    if before != after:
        lines.append(f"Connections still to route: {after} instead of {before}.")
    return "\n".join(lines)
