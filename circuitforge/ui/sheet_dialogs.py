"""Schematic dialogs: rule settings and the update between schematic and PCB."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHeaderView,
    QLabel,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.checks import Severity
from ..core.erc import OFF, RULES
from ..core.schematic import ErcSettings
from ..core.sync import Difference, SyncPlan
from .widgets import plural


def _table(headers: list[str], stretch: int) -> QTableWidget:
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().hide()
    table.setShowGrid(False)
    table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
    for column in range(len(headers)):
        mode = QHeaderView.ResizeMode.Stretch if column == stretch else QHeaderView.ResizeMode.ResizeToContents
        table.horizontalHeader().setSectionResizeMode(column, mode)
    return table


class RulesDialog(QDialog):
    """Severity of each electrical rule."""

    def __init__(self, settings: ErcSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Electrical rules")
        chosen = dict(settings.severities)
        self.combos: dict[str, QComboBox] = {}
        self.table = _table(["Rule", "Severity"], 0)
        self.table.setRowCount(len(RULES))
        for row, rule in enumerate(RULES.values()):
            self.table.setItem(row, 0, QTableWidgetItem(rule.title))
            combo = QComboBox()
            combo.addItem(f"Default ({rule.severity.value})", None)
            for name in [*(s.value for s in Severity), OFF]:
                combo.addItem(name, name)
            combo.setCurrentIndex(max(0, combo.findData(chosen.get(rule.id))))
            self.combos[rule.id] = combo
            self.table.setCellWidget(row, 1, combo)
        self.table.resizeRowsToContents()
        note = QLabel(
            "The settings belong to this project. Single violations can be accepted with a reason in the "
            "Messages panel instead.",
            wordWrap=True,
        )
        note.setProperty("role", "muted")
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok
            | QDialogButtonBox.StandardButton.Cancel
            | QDialogButtonBox.StandardButton.RestoreDefaults
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        buttons.button(QDialogButtonBox.StandardButton.RestoreDefaults).clicked.connect(
            lambda: [c.setCurrentIndex(0) for c in self.combos.values()]
        )
        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addWidget(note)
        layout.addWidget(buttons)
        self.resize(560, 640)

    @property
    def severities(self) -> tuple[tuple[str, str], ...]:
        found = ((rule, combo.currentData()) for rule, combo in self.combos.items())
        return tuple(sorted((rule, value) for rule, value in found if value))


class UpdateDialog(QDialog):
    """Shows every difference before anything is changed."""

    def __init__(
        self,
        title: str,
        plan: Callable[[bool], SyncPlan],
        note: Callable[[SyncPlan], str] = lambda _p: "",
        warning: str = "",
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle(title)
        self._make = plan
        self._note = note
        self.summary = QLabel(wordWrap=True)
        self.summary.setProperty("role", "heading")
        self.table = _table(["Kind", "Item", "What will change"], 2)
        self.remove = QCheckBox("Also remove board parts whose symbol was deleted")
        self.remove.setChecked(True)
        self.details = QLabel(wordWrap=True)
        self.details.setProperty("role", "muted")
        self.warning = QLabel(warning, wordWrap=True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Apply | QDialogButtonBox.StandardButton.Cancel)
        self.apply = self.buttons.button(QDialogButtonBox.StandardButton.Apply)
        self.apply.clicked.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        for widget in (self.summary, self.table, self.remove, self.details, self.warning, self.buttons):
            layout.addWidget(widget)
        self.warning.setVisible(bool(warning))
        self.resize(660, 520)
        self.plan = plan(True)
        self.remove.setVisible(any(d.kind == "Remove" for d in self.plan.differences))
        self.remove.toggled.connect(self._refresh)
        self._show()

    def _refresh(self) -> None:
        self.plan = self._make(self.remove.isChecked())
        self._show()

    def _show(self) -> None:
        plan = self.plan
        rows: list[Difference] | list[str]
        if plan.problems:
            self.summary.setText(f"{plural(len(plan.problems), 'problem')} must be solved first. Nothing was changed.")
            rows = plan.problems
        else:
            count = len(plan.differences)
            self.summary.setText(plural(count, "difference") if count else "Both sides already agree.")
            rows = plan.differences
        self.table.setRowCount(len(rows))
        for i, row in enumerate(rows):
            cells = ("Problem", "", row) if isinstance(row, str) else (row.kind.value, row.subject, row.text)
            for column, text in enumerate(cells):
                item = QTableWidgetItem(text)
                item.setToolTip(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
                self.table.setItem(i, column, item)
        self.apply.setEnabled(bool(plan.changes) and not plan.problems)
        text = self._note(plan)
        self.details.setText(text)
        self.details.setVisible(bool(text))
