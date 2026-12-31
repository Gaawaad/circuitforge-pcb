"""What the assistant remembers and what it learned: the user reads, changes and deletes it here."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..ai.answers import LONGEST_NOTE
from ..ai.experience import Lesson
from .ai_settings import MOST_NOTES
from .widgets import plural

KEY = Qt.ItemDataRole.UserRole


class NotesDialog(QDialog):
    def __init__(
        self,
        notes: Sequence[str],
        parent: QWidget | None = None,
        lessons: Sequence[Lesson] = (),
        summary: str = "",
        learning: bool = True,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("What the assistant remembers")
        self.forgotten: set[str] = set()
        self.forget_all = False
        head = QLabel(
            "<b>Your rules</b><br>Your preferences and corrections, one on each line. They hold for all projects and "
            "go along with every question to an AI service. Change or delete them as you like.",
            wordWrap=True,
        )
        self.text = QPlainTextEdit("\n".join(notes))
        self.text.setPlaceholderText("Use 0805 resistors and capacitors\nLeave at least 0.3 mm between traces")
        self.text.setTabChangesFocus(True)
        self.state = QLabel(wordWrap=True)
        self.state.setProperty("role", "muted")
        learned = QLabel(
            "<b>Learned from your decisions</b><br>What the program found out from the proposals that you applied, "
            "left out, undid or corrected. Lines with a tick go along with questions as well, exactly as they are "
            "written here. Your own rules come first.",
            wordWrap=True,
        )
        self.learning = QCheckBox("Learn from what I do with proposals")
        self.learning.setToolTip("Without this, nothing new is learned, and nothing that was learned is sent")
        self.learning.setChecked(learning)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        for lesson in lessons:
            item = QListWidgetItem(f"{lesson.text}\n{lesson.why}")
            item.setData(KEY, lesson.key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if lesson.on else Qt.CheckState.Unchecked)
            self.list.addItem(item)
        self.summary = QLabel(summary, wordWrap=True)
        self.summary.setProperty("role", "muted")
        self.forget = QPushButton("Forget selected")
        self.forget.setToolTip("Also delete what it was learned from")
        self.forget.clicked.connect(self._forget_selected)
        self.clear = QPushButton("Forget everything learned")
        self.clear.clicked.connect(self._forget_all)
        row = QHBoxLayout()
        row.addWidget(self.learning, 1)
        row.addWidget(self.forget)
        row.addWidget(self.clear)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.save = buttons.addButton("Save", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(head)
        layout.addWidget(self.text, 1)
        layout.addWidget(self.state)
        layout.addSpacing(8)
        layout.addWidget(learned)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.summary)
        layout.addLayout(row)
        layout.addWidget(buttons)
        self.resize(600, 560)
        self.text.textChanged.connect(self._check)
        self.list.itemSelectionChanged.connect(self._can_forget)
        self.learning.toggled.connect(self.list.setEnabled)
        self.list.setEnabled(learning)
        self._can_forget()
        self._check()

    @property
    def notes(self) -> list[str]:
        return [line.strip() for line in self.text.toPlainText().splitlines() if line.strip()]

    @property
    def off(self) -> set[str]:
        """The lessons without a tick."""
        items = (self.list.item(n) for n in range(self.list.count()))
        return {i.data(KEY) for i in items if i.checkState() != Qt.CheckState.Checked}

    def _can_forget(self) -> None:
        self.forget.setEnabled(bool(self.list.selectedItems()))

    def _forget_selected(self) -> None:
        for item in self.list.selectedItems():
            self.forgotten.add(item.data(KEY))
            self.list.takeItem(self.list.row(item))

    def _forget_all(self) -> None:
        self.forget_all = True
        self.list.clear()
        self.summary.setText("Everything that was learned is deleted when you save.")
        self.clear.setEnabled(False)

    def _check(self) -> None:
        notes = self.notes
        long = sum(len(n) > LONGEST_NOTE for n in notes)
        if len(notes) > MOST_NOTES:
            text = f"There is room for {MOST_NOTES} notes, and these are {len(notes)}."
        elif long:
            text = f"{plural(long, 'note')} {'is' if long == 1 else 'are'} longer than {LONGEST_NOTE} characters."
        else:
            text = plural(len(notes), "note")
        self.state.setText(text)
        self.save.setEnabled(len(notes) <= MOST_NOTES and not long)
