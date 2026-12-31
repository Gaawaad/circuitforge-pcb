"""Small reusable input widgets."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from PySide6.QtCore import QEvent, QSignalBlocker, QSize, Qt, Signal
from PySide6.QtWidgets import QComboBox, QInputDialog, QLineEdit, QScrollArea, QWidget

from .state import AppState

NEW_NET = "New net…"


def plural(count: int, noun: str) -> str:
    return f"{count} {noun}{'' if count == 1 else 's'}"


class Shrinkable(QScrollArea):
    """Lets its content become smaller than it needs, and scrolls it then.

    The panels of a window need their sizes one beside the other. Without this they could ask for more than the
    screen has, and Qt then makes the window larger than the screen.
    """

    LEAST_WIDTH = 300

    def __init__(self, content: QWidget, least_height: int) -> None:
        super().__init__()  # not resizable by Qt, which would scroll as soon as the content has less than it likes
        self._least_height = least_height
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setWidget(content)

    def sizeHint(self) -> QSize:
        return self.widget().sizeHint() + QSize(self._bars()[0], 0)

    def minimumSizeHint(self) -> QSize:
        least = self._content_minimum()
        width = least.width() + self._bars()[0]
        return QSize(min(width, self.LEAST_WIDTH), min(least.height(), self._least_height))

    def _content_minimum(self) -> QSize:
        return self.widget().minimumSizeHint().expandedTo(self.widget().minimumSize())

    def _bars(self) -> tuple[int, int]:
        """Width and height that the scroll bars take from the content now."""
        room, least = self.maximumViewportSize(), self._content_minimum()
        wide, high = self.verticalScrollBar().sizeHint().width(), self.horizontalScrollBar().sizeHint().height()
        right = wide if least.height() > room.height() else 0
        below = high if least.width() + right > room.width() else 0
        if below and least.height() + below > room.height():
            right = wide
        return right, below

    def _fit(self) -> None:
        room, (right, below) = self.maximumViewportSize(), self._bars()
        self.widget().resize(QSize(room.width() - right, room.height() - below).expandedTo(self._content_minimum()))
        self.updateGeometry()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def eventFilter(self, watched, event) -> bool:
        if watched is self.widget() and event.type() == QEvent.Type.LayoutRequest:
            self._fit()
        return super().eventFilter(watched, event)


class CommitEdit(QLineEdit):
    """A line edit that reports a change once, when editing ends. Esc reverts."""

    committed = Signal(str)

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self._shown = text
        self.editingFinished.connect(self._finish)

    def show_text(self, text: str) -> None:
        self._shown = text
        self.setText(text)
        self.setCursorPosition(0)

    def _finish(self) -> None:
        if self.text() != self._shown:
            self._shown = self.text()
            self.committed.emit(self.text())

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Escape:
            self.setText(self._shown)
            self.clearFocus()
        else:
            super().keyPressEvent(event)


class LengthEdit(CommitEdit):
    """Edits a length in the project's display unit; other units may be typed too."""

    changed = Signal(int)

    def __init__(self, state: AppState, value: int, minimum: int | None = None) -> None:
        super().__init__(state.fmt(value))
        self.state = state
        self.value = value
        self.minimum = minimum
        self.setToolTip("Type a length. Units such as mm, mil and in are understood.")
        self.committed.connect(self._parse)

    def _parse(self, text: str) -> None:
        try:
            value = self.state.parse(text)
            if self.minimum is not None and value < self.minimum:
                raise ValueError(f"The value must be at least {self.state.fmt(self.minimum)}")
        except ValueError as exc:
            self.state.message.emit(str(exc), True)
            self.show_text(self.state.fmt(self.value))
            return
        old, self.value = self.value, value
        self.show_text(self.state.fmt(value))
        if value != old:
            self.changed.emit(value)


class ChoiceCombo(QComboBox):
    """Chooses one of several Python values.

    The values stay in Python: Qt would hand an enum member back as plain text.
    """

    picked = Signal(object)

    def __init__(self, options: Mapping[str, object], current: object = None) -> None:
        super().__init__()
        self.values: list[object] = []
        self.set_options(options, current)
        self.activated.connect(lambda i: self.picked.emit(self.values[i]))

    def set_options(self, options: Mapping[str, object], current: object = None) -> None:
        self.clear()
        self.values = list(options.values())
        self.addItems(list(options))
        self.show_value(current)

    @property
    def value(self) -> object:
        index = self.currentIndex()
        return self.values[index] if index >= 0 else None

    def show_value(self, value: object) -> None:
        self.setCurrentIndex(self.values.index(value) if value in self.values else -1)

    def wheelEvent(self, event) -> None:
        event.ignore()  # scrolling a panel must not change values


class NetCombo(QComboBox):
    """Chooses a net, no net, or a new one."""

    chosen = Signal(object)  # net id or None

    def __init__(self, state: AppState, current: str | None, mixed: bool = False) -> None:
        super().__init__()
        self.state = state
        self.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.setMinimumContentsLength(8)
        self.fill(current, mixed)
        self.activated.connect(self._activated)

    def fill(self, current: str | None, mixed: bool = False) -> None:
        with QSignalBlocker(self):
            self.clear()
            if mixed:
                self.addItem("(several)", "")
            self.addItem("(no net)", None)
            for net in self.state.board.nets:
                self.addItem(net.name, net.id)
            self.addItem(NEW_NET, NEW_NET)
            self.setCurrentIndex(0 if mixed else max(0, self.findData(current)))
            self._index = self.currentIndex()

    def wheelEvent(self, event) -> None:
        event.ignore()  # scrolling a panel must not change nets

    def _activated(self, index: int) -> None:
        data = self.itemData(index)
        if data == NEW_NET:
            created = ask_new_net(self.state, self)
            if created is None:
                self.setCurrentIndex(self._index)
                return
            data = created
        elif data == "" or index == self._index:
            return
        self.chosen.emit(data)


def ask_new_net(state: AppState, parent: QWidget) -> str | None:
    from ..core import ops

    name, ok = QInputDialog.getText(parent, "New net", "Net name:")
    if not ok:
        return None
    created: list[str] = []

    def create():
        net_id, changes = ops.create_net(state.board, name)
        created.append(net_id)
        return changes

    return created[0] if state.run(f"Create net {name.strip()}", create) and created else None


def value_combo(values: list, text: Callable, parse: Callable, apply: Callable, tip: str, width: int) -> QComboBox:
    """Editable combo box for toolbar lengths. ``parse`` may raise ValueError with a message."""
    combo = QComboBox(editable=True)
    combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
    combo.setToolTip(tip)
    combo.setFixedWidth(width)
    combo.setCompleter(None)

    def fill(current, choices=values) -> None:
        with QSignalBlocker(combo):
            combo.clear()
            for value in choices:
                combo.addItem(text(value), value)
            combo.setEditText(text(current))

    def commit() -> None:
        apply(parse(combo.currentText()))

    combo.fill = fill  # type: ignore[attr-defined]
    combo.activated.connect(lambda _i: commit())
    line = combo.lineEdit()
    assert line is not None
    line.returnPressed.connect(commit)
    line.returnPressed.connect(combo.clearFocus)
    line.editingFinished.connect(commit)
    return combo
