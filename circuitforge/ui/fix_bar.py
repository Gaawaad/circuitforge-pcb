"""The bar above the list of problems that shows how the search for repairs goes."""

from __future__ import annotations

from collections.abc import Callable, Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QProgressBar, QPushButton, QSizePolicy, QWidget


class _Line(QLabel):
    """One line that is cut off instead of making the window wider."""

    def __init__(self) -> None:
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self._all = ""

    def show_text(self, text: str) -> None:
        self._all = text
        self.setToolTip(text)
        self._cut()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._cut()

    def _cut(self) -> None:
        self.setText(self.fontMetrics().elidedText(self._all, Qt.TextElideMode.ElideRight, self.width()))


class FixBar(QFrame):
    """Progress, a sentence and up to two buttons. Hidden while there is nothing to say."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("fix_bar")
        self.progress = QProgressBar()
        self.progress.setFixedWidth(170)
        self.progress.setMaximumHeight(16)
        self.line = _Line()
        self.count = QLabel()
        self.count.setProperty("role", "muted")
        self.buttons = (QPushButton(), QPushButton())
        self._slots: list[Callable[[], object] | None] = [None, None]
        row = QHBoxLayout(self)
        row.setContentsMargins(8, 4, 8, 4)
        row.setSpacing(8)
        row.addWidget(self.progress)
        row.addWidget(self.line, 1)
        row.addWidget(self.count)
        for number, button in enumerate(self.buttons):
            button.clicked.connect(lambda _on=False, n=number: self._press(n))
            row.addWidget(button)
        self.hide()

    @property
    def text(self) -> str:
        return self.line.toolTip()

    def _press(self, number: int) -> None:
        if slot := self._slots[number]:
            slot()

    def say(self, text: str, *buttons: tuple[str, Callable[[], object]], count: str = "") -> None:
        """Show a sentence with buttons and without a progress bar."""
        self.progress.hide()
        self._fill(text, count, buttons)

    def work(self, text: str, *buttons: tuple[str, Callable[[], object]], count: str = "") -> None:
        """Show that something is going on, but not how far it is."""
        self.set_progress(0, 0)
        self._fill(text, count, buttons)

    def set_progress(self, done: int, total: int) -> None:
        if (self.progress.value(), self.progress.maximum()) != (done, total):
            self.progress.setRange(0, total)
            self.progress.setValue(done)
        self.progress.setTextVisible(total > 0)
        self.progress.show()

    def set_text(self, text: str, count: str = "") -> None:
        self.line.show_text(text)
        self.count.setText(count)
        self.count.setVisible(bool(count))

    def _fill(self, text: str, count: str, buttons: Sequence[tuple[str, Callable[[], object]]]) -> None:
        self.set_text(text, count)
        for number, button in enumerate(self.buttons):
            label, slot = buttons[number] if number < len(buttons) else ("", None)
            button.setText(label)
            button.setEnabled(True)
            button.setVisible(slot is not None)
            self._slots[number] = slot
        self.show()

    def clear(self) -> None:
        self._slots = [None, None]
        self.hide()
