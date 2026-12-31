"""The panel for groups of nets whose traces are to be equally long."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import rule_ops
from ..core.lengths import GroupStatus, Row, group_nets, group_status
from ..core.matching import remove_waves
from ..core.model import Component, natural_key
from ..core.rules import RULES_ID, LengthGroup
from .state import AppState
from .widgets import plural

ID_ROLE = Qt.ItemDataRole.UserRole


def selected_nets(state: AppState) -> list[str]:
    """The nets of the selected traces, vias and pad, by name."""
    nets = {o.net for o in state.selected_copper() if o.net}
    if state.focus_pad:
        comp = state.board.objects.get(state.focus_pad[0])
        if isinstance(comp, Component) and (net := comp.net_of(state.focus_pad[1])):
            nets.add(net)
    return sorted(nets, key=lambda n: natural_key(state.board.net_name(n)))


class GroupDialog(QDialog):
    """Name of a group, the nets in it, and how they get equally long."""

    def __init__(self, state: AppState, parent: QWidget, group: LengthGroup, chosen: Collection[str]) -> None:
        super().__init__(parent)
        self.state, self.group, own = state, group, group.id
        known = state.board.rules.length_group(own) is not None
        self.setWindowTitle("Group of equal length" if known else "New group of equal length")
        self.name = QLineEdit(group.name)
        self.search = QLineEdit(placeholderText="Search nets", clearButtonEnabled=True)
        self.list = QListWidget()
        self.list.setAccessibleName("Nets of the group")
        groups = {g.id: g.name for g in state.board.rules.length_groups if g.id != own}
        for net in sorted(state.board.nets, key=lambda n: (n.id not in chosen, natural_key(n.name))):
            other = f"   (now in {groups[net.length_group]})" if net.length_group in groups else ""
            item = QListWidgetItem(net.name + other, self.list)
            item.setData(ID_ROLE, net.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if net.id in chosen else Qt.CheckState.Unchecked)
        self.count = QLabel()
        self.count.setProperty("role", "muted")
        self.problem = QLabel(wordWrap=True)
        self.problem.setProperty("role", "error")
        self.problem.hide()
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form = QFormLayout()
        form.addRow("Name", self.name)
        more = QFormLayout()
        self.fields: dict[str, QLineEdit] = {}
        for key, label, tip, empty in (
            ("target", "Length", "The length that all of them get", "As long as the longest one"),
            ("tolerance", "Tolerance", "How much a trace may differ from that length", ""),
            ("height", "Wave height", "How far a wave may reach to the side", ""),
            ("gap", "Wave gap", "Free space between the lines of a wave", "Twice the trace width"),
        ):
            value = getattr(group, key)
            edit = self.fields[key] = QLineEdit("" if value is None else state.fmt(value), placeholderText=empty)
            edit.setToolTip(tip)
            edit.setAccessibleName(label)
            more.addRow(label, edit)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.search)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.count)
        layout.addLayout(more)
        layout.addWidget(self.problem)
        layout.addWidget(self.buttons)
        self.search.textChanged.connect(self._filter)
        self.list.itemChanged.connect(lambda _i: self._counted())
        self.resize(380, 560)
        self._counted()

    def nets(self) -> list[str]:
        items = (self.list.item(k) for k in range(self.list.count()))
        return [i.data(ID_ROLE) for i in items if i.checkState() == Qt.CheckState.Checked]

    def accept(self) -> None:
        try:
            values = {key: self._value(key) for key in self.fields}
            changed = replace(self.group, name=self.name.text().strip(), **values)
            rule_ops.change_length_group(self.state.board, changed)  # tells what is wrong with the name
        except ValueError as exc:
            self.problem.setText(str(exc))
            self.problem.show()
            return
        self.group = changed
        super().accept()

    def _value(self, key: str) -> int | None:
        text, old = self.fields[key].text().strip(), getattr(self.group, key)
        if not text and key in ("target", "gap"):
            return None
        if old is not None and text == self.state.fmt(old):
            return old  # keep exact values that the display rounds
        value = self.state.parse(text)
        if value < (0 if key == "tolerance" else 1000):
            raise ValueError(f"{self.fields[key].accessibleName()}: {text} is too small")
        return value

    def _filter(self, text: str) -> None:
        for k in range(self.list.count()):
            item = self.list.item(k)
            item.setHidden(text.strip().casefold() not in item.text().casefold())

    def _counted(self) -> None:
        self.count.setText(f"{plural(len(self.nets()), 'net')} in this group")


class LengthsPanel(QWidget):
    matchRequested = Signal(str)  # name of a group
    showRequested = Signal(str)  # id of a net

    def __init__(self, state: AppState) -> None:
        super().__init__()
        self.state = state
        self.status: dict[str, GroupStatus] = {}
        self.tree = QTreeWidget()
        self.tree.setAccessibleName("Groups of equal length")
        self.tree.setHeaderLabels(["Net", "Length", "Off by"])
        self.tree.setIndentation(12)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.hint = QLabel(
            "Put nets that belong together in a group, such as the lines of a data bus. Then Match lengths adds waves "
            "to the shorter traces until all are equally long.",
            wordWrap=True,
        )
        self.hint.setProperty("role", "muted")

        def button(text: str, tip: str, action) -> QPushButton:
            made = QPushButton(text)
            made.setToolTip(tip)
            made.setMinimumWidth(40)
            made.clicked.connect(action)
            return made

        self.new_button = button("New group…", "Starts with the nets of the selected traces", self.new_group)
        self.edit_button = button("Edit…", "Nets, length and tolerance of this group", self.edit_group)
        self.match_button = button("Match lengths…", "Make the traces of this group equally long", self._match)
        self.straight_button = button("Remove waves", "Draw the traces of this group straight again", self.straighten)
        self.delete_button = button("Delete group", "The nets and their traces stay", self.delete_group)
        buttons = QGridLayout()
        buttons.addWidget(self.new_button, 0, 0)
        buttons.addWidget(self.edit_button, 0, 1)
        buttons.addWidget(self.match_button, 1, 0, 1, 2)
        buttons.addWidget(self.straight_button, 2, 0)
        buttons.addWidget(self.delete_button, 2, 1)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(self.hint)
        layout.addWidget(self.tree, 1)
        layout.addLayout(buttons)
        self.tree.currentItemChanged.connect(lambda *_: self._picked())
        self.tree.itemDoubleClicked.connect(self._double_clicked)
        state.boardChanged.connect(self.rebuild)  # new groups show at once, their lengths after the analysis
        state.analysisChanged.connect(self.rebuild)
        state.optionsChanged.connect(self.rebuild)
        self.rebuild()

    # -- content ----------------------------------------------------------

    def rebuild(self) -> None:
        board, fmt = self.state.board, self.state.fmt
        groups = board.rules.length_groups
        current = self._current_key()
        with QSignalBlocker(self.tree):
            closed = {
                i.data(0, ID_ROLE)
                for k in range(self.tree.topLevelItemCount())
                if (i := self.tree.topLevelItem(k)) and not i.isExpanded()
            }
            self.tree.clear()
            self.status = {g.id: group_status(board, g, self.state.conn) for g in groups}
            chosen: QTreeWidgetItem | None = None
            for group in groups:
                status = self.status[group.id]
                top = QTreeWidgetItem(
                    self.tree, [group.name, fmt(round(status.target, -4)) if status.target else "", ""]
                )
                top.setText(2, "equal" if status.matched else "")
                top.setToolTip(1, "The length that all of them should have")
                top.setData(0, ID_ROLE, group.id)
                top.setExpanded(group.id not in closed)
                chosen = top if group.id == current or chosen is None else chosen
                for row in status.rows:
                    item = QTreeWidgetItem(top, [row.net.name, *self._texts(row)])
                    item.setData(0, ID_ROLE, row.net.id)
                    if row.route:
                        item.setToolTip(0, f"From {row.route.labels[0]} to {row.route.labels[1]}")
                    chosen = item if row.net.id == current else chosen
            if chosen:
                self.tree.setCurrentItem(chosen)
        self.hint.setVisible(not groups)
        self._enable()

    def _texts(self, row: Row) -> tuple[str, str]:
        if row.route is None:
            return "not routed", ""
        off = "✓" if row.fits else f"{'+' if row.difference > 0 else ''}{self.state.fmt(round(row.difference, -4))}"
        return self.state.fmt(round(row.route.length, -4)), off

    def _current_key(self) -> str | None:
        item = self.tree.currentItem()
        return item.data(0, ID_ROLE) if item else None

    def group(self) -> LengthGroup | None:
        """The group that is selected, or the one of the selected net."""
        item = self.tree.currentItem()
        if item and item.parent():
            item = item.parent()
        return self.state.board.rules.length_group(item.data(0, ID_ROLE)) if item else None

    def _enable(self) -> None:
        has = self.group() is not None
        for button in (self.edit_button, self.match_button, self.straight_button, self.delete_button):
            button.setEnabled(has)

    def _picked(self) -> None:
        self._enable()
        key = self._current_key()
        item = self.tree.currentItem()
        self.state.set_highlight(key if item and item.parent() else None)

    def _double_clicked(self, item: QTreeWidgetItem) -> None:
        if item.parent():
            self.showRequested.emit(item.data(0, ID_ROLE))
        else:
            self.edit_group()

    # -- changes ----------------------------------------------------------

    def new_group(self) -> None:
        board = self.state.board
        key, changes = rule_ops.add_length_group(board, ())
        made = changes[RULES_ID].length_group(key)  # type: ignore[union-attr]
        self._ask(made, selected_nets(self.state), "New length group")

    def edit_group(self) -> None:
        if group := self.group():
            self._ask(group, [n.id for n in group_nets(self.state.board, group.id)], "Change length group")

    def _ask(self, group: LengthGroup, nets: Collection[str], label: str) -> None:
        dialog = GroupDialog(self.state, self, group, nets)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        chosen, changed = dialog.nets(), dialog.group
        dialog.deleteLater()
        if not accepted:
            return
        board = self.state.board
        if self.state.run(
            label,
            lambda: rule_ops.change_length_group(board, changed) | rule_ops.set_group_nets(board, chosen, group.id),
        ):
            self._select(group.id)

    def _select(self, key: str) -> None:
        for k in range(self.tree.topLevelItemCount()):
            if (item := self.tree.topLevelItem(k)) and item.data(0, ID_ROLE) == key:
                self.tree.setCurrentItem(item)

    def delete_group(self) -> None:
        if group := self.group():
            self.state.run(
                f"Delete length group {group.name}", lambda: rule_ops.delete_length_group(self.state.board, group.id)
            )

    def _match(self) -> None:
        if group := self.group():
            self.matchRequested.emit(group.name)

    def straighten(self) -> None:
        if group := self.group():
            nets = [n.id for n in group_nets(self.state.board, group.id)]
            self.state.run("Remove waves", lambda: remove_waves(self.state.board, nets))


__all__ = ["GroupDialog", "LengthsPanel", "selected_nets"]
