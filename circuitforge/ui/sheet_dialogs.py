"""Schematic dialogs: rule settings and the update between schematic and PCB."""

from __future__ import annotations

from collections.abc import Callable, Mapping

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.checks import Rule, Severity
from ..core.erc import RULES
from ..core.rules import OFF
from ..core.schematic import ErcSettings
from ..core.sync import Difference, SyncPlan
from .widgets import ChoiceCombo, plural


def make_table(headers: list[str], stretch: int) -> QTableWidget:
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


class SeverityTable(QWidget):
    """How serious each rule is."""

    def __init__(self, rules: Mapping[str, Rule], chosen: Mapping[str, str]) -> None:
        super().__init__()
        self._other = {k: v for k, v in chosen.items() if k not in rules}  # from a newer version
        self.combos: dict[str, ChoiceCombo] = {}
        self.table = make_table(["Rule", "Severity"], 0)
        self.table.setRowCount(len(rules))
        for row, rule in enumerate(rules.values()):
            item = QTableWidgetItem(rule.title)
            item.setToolTip(rule.explanation)
            self.table.setItem(row, 0, item)
            options: dict[str, object] = {f"Default ({rule.severity.value})": None}
            options |= {name: name for name in [*(s.value for s in Severity), OFF]}
            combo = ChoiceCombo(options, chosen.get(rule.id))
            self.combos[rule.id] = combo
            self.table.setCellWidget(row, 1, combo)
        self.table.resizeRowsToContents()
        note = QLabel(
            "The settings belong to this project. Single violations can be accepted with a reason in the "
            "Messages panel instead.",
            wordWrap=True,
        )
        note.setProperty("role", "muted")
        self.defaults = QPushButton("Restore defaults")
        self.defaults.clicked.connect(self.restore_defaults)
        bottom = QHBoxLayout()
        bottom.addWidget(note, 1)
        bottom.addWidget(self.defaults)
        layout = QVBoxLayout(self)
        layout.addWidget(self.table)
        layout.addLayout(bottom)

    def restore_defaults(self) -> None:
        for combo in self.combos.values():
            combo.setCurrentIndex(0)

    @property
    def severities(self) -> tuple[tuple[str, str], ...]:
        found = {rule: str(combo.value) for rule, combo in self.combos.items() if combo.value}
        return tuple(sorted({**self._other, **found}.items()))


class RulesDialog(QDialog):
    """Severity of each electrical rule."""

    def __init__(self, settings: ErcSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Electrical rules")
        self.page = SeverityTable(RULES, dict(settings.severities))
        self.combos = self.page.combos
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.page)
        layout.addWidget(buttons)
        self.resize(560, 640)

    @property
    def severities(self) -> tuple[tuple[str, str], ...]:
        return self.page.severities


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
        self.table = make_table(["Kind", "Item", "What will change"], 2)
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
