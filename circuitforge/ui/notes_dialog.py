"""What the assistant remembers: the user reads, changes and deletes it here."""

from __future__ import annotations

from collections.abc import Sequence

from PySide6.QtWidgets import QDialog, QDialogButtonBox, QLabel, QPlainTextEdit, QVBoxLayout, QWidget

from ..ai.answers import LONGEST_NOTE
from .ai_settings import MOST_NOTES
from .widgets import plural


class NotesDialog(QDialog):
    def __init__(self, notes: Sequence[str], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("What the assistant remembers")
        head = QLabel(
            "Your preferences and corrections, one on each line. They hold for all projects and go along with every "
            "question to an AI service. Change or delete them as you like.",
            wordWrap=True,
        )
        self.text = QPlainTextEdit("\n".join(notes))
        self.text.setPlaceholderText("Use 0805 resistors and capacitors\nLeave at least 0.3 mm between traces")
        self.text.setTabChangesFocus(True)
        self.state = QLabel(wordWrap=True)
        self.state.setProperty("role", "muted")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.save = buttons.addButton("Save", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(head)
        layout.addWidget(self.text, 1)
        layout.addWidget(self.state)
        layout.addWidget(buttons)
        self.resize(520, 360)
        self.text.textChanged.connect(self._check)
        self._check()

    @property
    def notes(self) -> list[str]:
        return [line.strip() for line in self.text.toPlainText().splitlines() if line.strip()]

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
