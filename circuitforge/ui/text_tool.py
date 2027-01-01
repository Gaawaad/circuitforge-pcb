"""Free text on the silkscreen: the tool that places it, and the dialog for its words and looks."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, Signal
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QFormLayout, QLabel, QPlainTextEdit, QWidget

from ..core import ops
from ..core.geometry import normalize_angle
from ..core.lettering import FONTS, known
from ..core.model import SIDES, Layer, SilkText, text_problem
from ..core.units import mm
from .base_canvas import ToolEvent
from .state import AppState
from .tools import Tool
from .widgets import ChoiceCombo, CommitEdit, LengthEdit

SILK_LAYERS = {"Top silkscreen": Layer.TOP, "Bottom silkscreen": Layer.BOTTOM}
FONT_NAMES = {name: key for key, name in FONTS.items()}
#: Many board makers print smaller text badly.
SMALL_HEIGHT, SMALL_LINE = mm(1), mm(0.15)


def show_side(state: AppState, side: Layer) -> None:
    """Show the silkscreen that a text is on, so that it does not seem to vanish."""
    key = "silk_top" if side is Layer.TOP else "silk_bottom"
    if not state.visible[key]:
        state.set_visible(key, True)


def parse_angle(text: str) -> float:
    """An angle in degrees, from 0 up to 360."""
    try:
        angle = normalize_angle(float(text.replace("°", "").replace(",", ".")))
    except (ValueError, OverflowError):
        angle = float("nan")
    if angle != angle:
        raise ValueError(f"“{text}” is not an angle")
    return angle


def change_texts(state: AppState, ids: list[str], **values: object) -> bool:
    """Change texts as one step, and keep showing them."""
    done = state.run("Change text", lambda: ops.change_texts(state.board, ids, **values))
    if done and isinstance(side := values.get("side"), Layer):
        show_side(state, side)
    return done


class TextTool(Tool):
    name = "text"
    hint = "Click where the text should be, then type it. Click a text to change it. Esc stops."

    def press(self, e: ToolEvent) -> None:
        if text := self.canvas.text_at(e.raw):
            self.state.select({text.id})
            self.canvas.textRequested.emit(text)
            return
        layer = self.state.active_layer
        style = self.state.text_style
        side = layer if layer in SIDES else style.side
        self.canvas.textRequested.emit(replace(style, id="", position=self.canvas.to_grid(e.raw), side=side))

    def double_click(self, e: ToolEvent) -> None:
        pass  # the first click has opened the dialog


class TextDialog(QDialog):
    """The words of a text, its font, size and layer. The board shows every change at once."""

    changed = Signal(object)  # the SilkText as it would be

    def __init__(self, state: AppState, text: SilkText, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state, self.silk = state, text
        self.setWindowTitle("Edit text" if text.id else "Add text")
        self.words = QPlainTextEdit(text.text)
        self.words.setTabChangesFocus(True)
        self.words.setAccessibleName("Text")
        self.words.setFixedHeight(self.words.fontMetrics().lineSpacing() * 3 + 16)
        self.words.selectAll()
        self.words.textChanged.connect(lambda: self._set(text=self.words.toPlainText()))
        self.words.installEventFilter(self)
        self.side = ChoiceCombo(SILK_LAYERS, text.side)
        self.side.picked.connect(self._turn_over)
        self.font_ = ChoiceCombo(FONT_NAMES, text.font)
        self.font_.picked.connect(lambda font: self._set(font=font))
        self.size_ = LengthEdit(state, text.height, 1)
        self.size_.changed.connect(lambda v: self._set(height=v))
        self.line = LengthEdit(state, text.thickness, 1)
        self.line.changed.connect(lambda v: self._set(thickness=v))
        self.angle = CommitEdit(f"{text.rotation:g}°")
        self.angle.committed.connect(self._turn)
        self.note = QLabel(wordWrap=True)
        self.note.setProperty("role", "muted")
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.ok = self.buttons.button(QDialogButtonBox.StandardButton.Ok)
        self.ok.setText("Save" if text.id else "Add")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form = QFormLayout(self)
        for name, field in (
            ("Text", self.words),
            ("Layer", self.side),
            ("Font", self.font_),
            ("Height", self.size_),
            ("Line width", self.line),
            ("Rotation", self.angle),
        ):
            form.addRow(name, field)
        form.addRow(self.note)
        form.addRow(self.buttons)
        self.setMinimumWidth(340)
        self._check()

    def _set(self, **values: object) -> None:
        self.silk = replace(self.silk, **values)  # type: ignore[arg-type]
        self._check()
        self.changed.emit(self.silk)

    def _turn_over(self, side: Layer) -> None:
        if side is not self.silk.side:
            self._set(side=side, rotation=normalize_angle(-self.silk.rotation))
            self.angle.show_text(f"{self.silk.rotation:g}°")

    def _turn(self, text: str) -> None:
        try:
            self._set(rotation=parse_angle(text))
        except ValueError as exc:
            self.state.message.emit(str(exc), True)
        self.angle.show_text(f"{self.silk.rotation:g}°")

    def _check(self) -> None:
        silk = self.silk
        problem = text_problem(silk)
        self.ok.setEnabled(not problem)
        missing = dict.fromkeys(ch for ch in silk.text if ch != "\n" and not known(ch, silk.font))
        if problem:
            note = problem
        elif missing:
            note = f"The fonts have no shape for {' '.join(list(missing)[:8])}. A box is printed instead."
        elif silk.height < SMALL_HEIGHT or silk.thickness < SMALL_LINE:
            f = self.state.fmt
            note = f"This is small. Many board makers need a height of {f(SMALL_HEIGHT)} and lines of {f(SMALL_LINE)}."
        else:
            note = "Enter finishes, Shift+Enter starts a new line."
        self.note.setText(note)

    def eventFilter(self, watched, event) -> bool:
        if watched is self.words and event.type() == QEvent.Type.KeyPress and isinstance(event, QKeyEvent):
            enter = event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
            if enter and not event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                if self.ok.isEnabled():
                    self.accept()
                return True
        return super().eventFilter(watched, event)

    def accept(self) -> None:
        # A value that is still being typed counts as well.
        for edit in (self.size_, self.line, self.angle):
            edit._finish()
        if not text_problem(self.silk):
            super().accept()

    def stand_beside(self, canvas: QWidget, at: QPointF) -> None:
        """Open to the side of a place on the board, so that the text stays in view."""
        self.adjustSize()
        gap, room = 90, self.screen().availableGeometry()
        spot = canvas.mapToGlobal(at.toPoint())
        x = spot.x() + gap
        if x + self.width() > room.right():
            x = spot.x() - gap - self.width()
        y = spot.y() - self.height() // 2
        self.move(
            QPoint(
                max(room.left(), min(x, room.right() - self.width())),
                max(room.top(), min(y, room.bottom() - self.height())),
            )
        )
