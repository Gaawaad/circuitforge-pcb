"""The design rules of a board: limits, net classes, nets and severities."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtGui import QPalette
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.drc_rules import RULES
from ..core.model import Board, new_id
from ..core.presets import PRESETS, READ_ON
from ..core.rules import LIMIT_LABELS, NET_LIMITS, DesignRules, Limits, NetClass, NetLimits
from ..core.units import MAX_COORD
from .sheet_dialogs import SeverityTable, make_table
from .state import AppState
from .widgets import ChoiceCombo

HINT_ROLE = Qt.ItemDataRole.UserRole + 1
NetSettings = dict[str, tuple[str | None, NetLimits]]


class _Inherited(QStyledItemDelegate):
    """Shows, in muted text, the value that an empty field takes from elsewhere."""

    def initStyleOption(self, option, index) -> None:
        super().initStyleOption(option, index)
        hint = index.data(HINT_ROLE)
        if not option.text and hint:
            option.text = hint
            option.features |= QStyleOptionViewItem.ViewItemFeature.HasDisplay
            option.palette.setBrush(QPalette.ColorRole.Text, option.palette.placeholderText())


class DesignRulesDialog(QDialog):
    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Design rules")
        self.state = state
        board: Board = state.board
        self.rules: DesignRules = board.rules
        self.nets: NetSettings = {}
        self._class_ids = [c.id for c in self.rules.classes]

        self.tabs = QTabWidget()
        self.tabs.addTab(self._limits_page(), "Limits")
        self.tabs.addTab(self._classes_page(), "Net classes")
        self.tabs.addTab(self._nets_page(board), "Nets")
        self.severity = SeverityTable(RULES, dict(self.rules.severities))
        self.tabs.addTab(self.severity, "Severity")
        self.tabs.currentChanged.connect(lambda _i: self._refresh_nets())
        self.problem = QLabel(wordWrap=True)
        self.problem.setProperty("role", "error")
        self.problem.hide()
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.tabs, 1)
        layout.addWidget(self.problem)
        layout.addWidget(buttons)
        self.resize(720, 600)

    # -- limits -----------------------------------------------------------

    def _limits_page(self) -> QWidget:
        page = QWidget()
        self.preset = ChoiceCombo({p.name: key for key, p in PRESETS.items()}, self.rules.preset)
        self.preset.picked.connect(self._apply_preset)
        self.source = QLabel(wordWrap=True)
        self.source.setProperty("role", "muted")
        self.source.setOpenExternalLinks(True)
        self.edits: dict[str, QLineEdit] = {}
        grid = QGridLayout()
        for i, (key, label) in enumerate(LIMIT_LABELS.items()):
            edit = QLineEdit(self.state.fmt(getattr(self.rules.limits, key)))
            edit.setAccessibleName(label)
            edit.textEdited.connect(self._describe)
            self.edits[key] = edit
            column = 0 if i < 6 else 2
            grid.addWidget(QLabel(label), i % 6, column)
            grid.addWidget(edit, i % 6, column + 1)
        grid.setHorizontalSpacing(14)
        top = QHBoxLayout()
        top.addWidget(QLabel("Start from"))
        top.addWidget(self.preset, 1)
        layout = QVBoxLayout(page)
        layout.addLayout(top)
        layout.addWidget(self.source)
        layout.addSpacing(8)
        layout.addWidget(QLabel("Smallest allowed values for the whole board:"))
        layout.addLayout(grid)
        layout.addStretch()
        self._describe()
        return page

    def _apply_preset(self, key: str) -> None:
        for name, edit in self.edits.items():
            edit.setText(self.state.fmt(getattr(PRESETS[key].limits, name)))
        self._describe()

    def _describe(self) -> None:
        preset = PRESETS.get(str(self.preset.value))
        if preset is None:
            self.source.setText("These limits do not come from a preset that this version knows.")
            return
        lines = [preset.note] if preset.note else []
        if preset.source:
            lines.append(
                f'Read on {READ_ON} from <a href="{preset.source}">the manufacturer\'s page</a>. These are the least '
                "the process accepts. Check the page before you order, because the figures change."
            )
        if preset.unpublished:
            names = ", ".join(LIMIT_LABELS[n].lower() for n in preset.unpublished)
            lines.append(f"Not stated there, so the generic value is used: {names}.")
        if any(e.text() != self.state.fmt(getattr(preset.limits, k)) for k, e in self.edits.items()):
            lines.append("<b>The values below have been changed.</b>")
        self.source.setText(" ".join(lines))

    # -- classes ----------------------------------------------------------

    def _limit_table(self, first: list[str], rows: int) -> QTableWidget:
        table = make_table([*first, *(LIMIT_LABELS[k] for k in NET_LIMITS)], 0)
        table.setEditTriggers(QTableWidget.EditTrigger.AllEditTriggers)
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectItems)
        table.setRowCount(rows)
        table.setItemDelegate(_Inherited(table))
        return table

    def _fill_limits(self, table: QTableWidget, row: int, offset: int, limits: NetLimits) -> None:
        for column, key in enumerate(NET_LIMITS, offset):
            value = getattr(limits, key)
            table.setItem(row, column, QTableWidgetItem("" if value is None else self.state.fmt(value)))

    def _classes_page(self) -> QWidget:
        page = QWidget()
        self.class_table = self._limit_table(["Class"], len(self.rules.classes))
        for row, c in enumerate(self.rules.classes):
            self.class_table.setItem(row, 0, QTableWidgetItem(c.name))
            self._fill_limits(self.class_table, row, 1, c.limits)
        self.add_class = QPushButton("Add class")
        self.remove_class = QPushButton("Remove class")
        self.add_class.clicked.connect(self._add_class)
        self.remove_class.clicked.connect(self._remove_class)
        row_ = QHBoxLayout()
        row_.addWidget(self.add_class)
        row_.addWidget(self.remove_class)
        row_.addStretch()
        note = QLabel(
            "A class gives several nets the same limits, for example wide traces for supplies. An empty field "
            "takes the value of the board. Choose the nets on the Nets page.",
            wordWrap=True,
        )
        note.setProperty("role", "muted")
        layout = QVBoxLayout(page)
        layout.addWidget(note)
        layout.addWidget(self.class_table, 1)
        layout.addLayout(row_)
        return page

    def _add_class(self) -> None:
        names = {self._text(self.class_table, r, 0).casefold() for r in range(self.class_table.rowCount())}
        number = 1
        while f"class {number}" in names:
            number += 1
        row = self.class_table.rowCount()
        self.class_table.insertRow(row)
        self.class_table.setItem(row, 0, QTableWidgetItem(f"Class {number}"))
        self._fill_limits(self.class_table, row, 1, NetLimits())
        self._class_ids.append(new_id("cls"))
        self._refresh_nets()
        self.class_table.setCurrentCell(row, 0)

    def _remove_class(self) -> None:
        row = self.class_table.currentRow()
        if row >= 0:
            self.class_table.removeRow(row)
            del self._class_ids[row]

    # -- nets -------------------------------------------------------------

    def _nets_page(self, board: Board) -> QWidget:
        page = QWidget()
        self.net_table = self._limit_table(["Net", "Class"], len(board.nets))
        self.class_combos: list[ChoiceCombo] = []
        for row, net in enumerate(board.nets):
            name = QTableWidgetItem(net.name)
            name.setFlags(name.flags() & ~Qt.ItemFlag.ItemIsEditable)
            self.net_table.setItem(row, 0, name)
            combo = ChoiceCombo(self._class_options(), net.net_class)
            combo.picked.connect(lambda _v: self._refresh_nets())
            self.class_combos.append(combo)
            self.net_table.setCellWidget(row, 1, combo)
            self._fill_limits(self.net_table, row, 2, net.limits)
        self.net_table.resizeRowsToContents()
        note = QLabel(
            "A value typed here holds for this net alone. An empty field takes the value of the class, or else of the "
            "board. Between two nets the larger clearance counts.",
            wordWrap=True,
        )
        note.setProperty("role", "muted")
        layout = QVBoxLayout(page)
        layout.addWidget(note)
        layout.addWidget(self.net_table, 1)
        return page

    def _class_options(self) -> dict[str, object]:
        options: dict[str, object] = {"(board)": None}
        for row, key in enumerate(self._class_ids):
            label = self._text(self.class_table, row, 0) or "(unnamed)"
            while label in options:
                label += " "  # two classes with one name are refused later, but both must be shown
            options[label] = key
        return options

    def _refresh_nets(self) -> None:
        """Classes and limits may have been changed on the other pages."""
        board = [self.edits[key].text() for key in NET_LIMITS]
        of_class: dict[object, list[str]] = {None: board}
        for row, key in enumerate(self._class_ids):
            self._hint(self.class_table, row, 1, board)
            of_class[key] = [
                self._text(self.class_table, row, c) or inherited for c, inherited in enumerate(board, start=1)
            ]
        options = self._class_options()
        for combo in self.class_combos:
            value = combo.value
            with QSignalBlocker(combo):
                combo.set_options(options, value if value in options.values() else None)
        for row, combo in enumerate(self.class_combos):
            self._hint(self.net_table, row, 2, of_class[combo.value])

    @staticmethod
    def _hint(table: QTableWidget, row: int, offset: int, texts: list[str]) -> None:
        for column, text in enumerate(texts, offset):
            if item := table.item(row, column):
                item.setData(HINT_ROLE, text)

    # -- result -----------------------------------------------------------

    @staticmethod
    def _text(table: QTableWidget, row: int, column: int) -> str:
        item = table.item(row, column)
        return item.text().strip() if item else ""

    def _length(self, text: str, what: str, old: int | None) -> int:
        if old is not None and text == self.state.fmt(old):
            return old  # keep exact values that the display rounds
        try:
            value = self.state.parse(text)
        except ValueError as exc:
            raise ValueError(f"{what}: {exc}") from exc
        if not 0 <= value < MAX_COORD:
            raise ValueError(f"{what} cannot be negative")
        return value

    def _read_limits(self, table: QTableWidget, row: int, offset: int, what: str, old: NetLimits) -> NetLimits:
        found: dict[str, int | None] = {}
        for column, key in enumerate(NET_LIMITS, offset):
            text = self._text(table, row, column)
            label = f"{LIMIT_LABELS[key]} of {what}"
            found[key] = self._length(text, label, getattr(old, key)) if text else None
        return NetLimits(**found)

    def _read(self) -> tuple[DesignRules, NetSettings]:
        preset = str(self.preset.value or self.rules.preset)
        base = PRESETS[preset].limits if preset in PRESETS else self.rules.limits
        limits: dict[str, int] = {}
        for key, edit in self.edits.items():
            now = getattr(self.rules.limits, key)
            old = now if edit.text() == self.state.fmt(now) and preset == self.rules.preset else getattr(base, key)
            limits[key] = self._length(edit.text(), LIMIT_LABELS[key], old)
        former = {c.id: c.limits for c in self.rules.classes}
        classes = []
        for row, key in enumerate(self._class_ids):
            name = self._text(self.class_table, row, 0)
            own = self._read_limits(self.class_table, row, 1, name or "a class", former.get(key, NetLimits()))
            classes.append(NetClass(key, name, own))
        self._refresh_nets()
        nets: NetSettings = {}
        for row, net in enumerate(self.state.board.nets):
            chosen = self.class_combos[row].value
            own = self._read_limits(self.net_table, row, 2, net.name, net.limits)
            nets[net.id] = (None if chosen is None else str(chosen), own)
        rules = replace(
            self.rules,
            limits=Limits(**limits),
            preset=preset,
            classes=tuple(classes),
            severities=self.severity.severities,
        )
        names = [c.name.casefold() for c in classes]
        if "" in names:
            raise ValueError("A net class needs a name")
        if len(set(names)) != len(names):
            raise ValueError("Two net classes have the same name")
        return rules, nets

    def accept(self) -> None:
        try:
            self.rules, self.nets = self._read()
        except ValueError as exc:
            self.problem.setText(str(exc))
            self.problem.show()
            return
        super().accept()
