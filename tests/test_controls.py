"""Operates every control on screen, the way a curious user would.

Regression: choosing a layer, corner style or unit from its list failed with
"'str' object has no attribute 'value'" in 1.0 and 1.1, because Qt returned the
enum member as plain text. Shortcuts worked, so tests that used them passed.
"""

from __future__ import annotations

from enum import Enum

import pytest
from PySide6.QtWidgets import QComboBox, QDialog, QFileDialog, QInputDialog, QMenu, QPushButton, QTreeWidget
from test_ui import app, ui  # noqa: F401

from circuitforge.core import project
from circuitforge.core.model import SIDES, Layer
from circuitforge.core.routing import CornerMode
from circuitforge.core.units import Unit
from circuitforge.ui.widgets import ChoiceCombo


def pick(combo: QComboBox, index: int) -> None:
    """What a click on an entry of the open list does."""
    combo.setCurrentIndex(index)
    combo.activated.emit(index)


def rows(tree: QTreeWidget) -> list:
    """All items in order. (QTreeWidgetItemIterator crashes in Qt 6.8 once the tree is rebuilt.)"""
    found = []

    def walk(item) -> None:
        found.append(item)
        for i in range(item.childCount()):
            walk(item.child(i))

    for i in range(tree.topLevelItemCount()):
        walk(tree.topLevelItem(i))
    return found


def check_types(state) -> None:
    """Everything that should be an enum member still is one."""
    assert isinstance(state.active_layer, Layer)
    assert isinstance(state.units, Unit)
    assert isinstance(state.corner_mode, CornerMode)
    for obj in state.board.objects.values():
        for name in ("layer", "side"):
            if hasattr(obj, name):
                assert isinstance(getattr(obj, name), Layer), obj


@pytest.fixture
def window(ui, monkeypatch):  # noqa: F811
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("NEW", True))
    monkeypatch.setattr(QMenu, "exec", lambda *_a: None)
    for name in ("RulesDialog", "UpdateDialog"):
        monkeypatch.setattr(f"circuitforge.ui.sheet_workspace.{name}.exec", lambda _d: QDialog.DialogCode.Rejected)
    monkeypatch.setattr(
        "circuitforge.ui.board_workspace.DesignRulesDialog.exec", lambda _d: QDialog.DialogCode.Rejected
    )
    monkeypatch.setattr("circuitforge.ui.board_workspace.CopperLayersDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.lengths_panel.GroupDialog.exec", lambda _d: QDialog.DialogCode.Rejected)
    monkeypatch.setattr("circuitforge.ui.pairs_panel.PairDialog.exec", lambda _d: QDialog.DialogCode.Rejected)
    monkeypatch.setattr("circuitforge.ui.board_workspace.BoardShapeDialog.exec", lambda _d: QDialog.DialogCode.Rejected)
    monkeypatch.setattr("circuitforge.ui.board_workspace.FitBoardDialog.exec", lambda _d: QDialog.DialogCode.Rejected)
    monkeypatch.setattr("circuitforge.ui.board_workspace.PlacementsDialog.exec", lambda _d: 0)
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a: ("", ""))
    ui.w.open_example()
    ui.w.sheet.canvas.ask_text = lambda *_a: "reason"
    ui.settle()
    return ui


def test_toolbar_lists(window):
    pcb, state = window.w.pcb, window.state
    for combo, option, members in (
        (pcb.layer_combo, "active_layer", SIDES),
        (pcb.corner_combo, "corner_mode", CornerMode),
        (pcb.unit_combo, "units", Unit),
    ):
        for index in reversed(range(len(members))):
            pick(combo, index)
            window.settle()
            window.canvas.grab()
            assert getattr(state, option) is list(members)[index]
            assert combo.currentIndex() == index
    state.write_editor()
    project.from_dict(project.to_dict(state.project))


def test_side_and_layer_in_properties(window):
    state = window.state
    part, trace = window.part("R1"), window.board.traces[0]
    state.select({part.id})
    window.settle()
    pick(window.w.pcb.properties.findChild(ChoiceCombo, "Side"), 1)
    window.settle()
    assert window.part("R1").side is Layer.BOTTOM
    state.select({trace.id})
    window.settle()
    other = trace.layer.other
    pick(window.w.pcb.properties.findChild(ChoiceCombo, "Layer"), list(SIDES).index(other))
    window.settle()
    assert window.board.objects[trace.id].layer is other
    window.canvas.grab()
    check_types(state)


@pytest.mark.parametrize("workspace", ["pcb", "schematic"])
def test_every_list_works(window, workspace):
    """Each entry of each list, for every kind of selected object."""
    window.w.show_workspace(workspace)
    active = window.w.active
    model = active.model
    objects = (window.board if workspace == "pcb" else window.state.sheet.design).objects
    kinds: dict[object, str] = {}
    for key, obj in objects.items():
        kinds.setdefault((type(obj), getattr(getattr(obj, "symbol", None), "power", None)), key)
    selections = [set(), *({k} for k in kinds.values()), set(objects)]
    for selection in selections:
        model.select(selection)
        window.settle()
        for place in (window.w, active.properties):
            count = len([c for c in place.findChildren(QComboBox) if c.isVisible()])
            for number in range(count):
                entries = 1
                index = 0
                while index < entries:
                    # Panels are rebuilt after an edit, so look the list up again each time.
                    combos = [c for c in place.findChildren(QComboBox) if c.isVisible()]
                    if number >= len(combos):
                        break
                    combo = combos[number]
                    entries = min(combo.count(), 6)
                    if index < combo.count():
                        pick(combo, index)
                    window.settle()
                    index += 1
        active.canvas.grab()
        check_types(window.state)
        while model.doc.undo_label:
            model.undo()
        window.settle()


@pytest.mark.parametrize("workspace", ["pcb", "schematic"])
def test_every_button_and_tree_works(window, workspace):
    window.w.show_workspace(workspace)
    active = window.w.active
    window.settle()
    for tree in window.w.findChildren(QTreeWidget):
        if not tree.isVisible():
            continue
        for row in range(len(rows(tree))):
            now = rows(tree)  # clicking may rebuild the tree
            if row >= len(now):
                break
            item = now[row]
            tree.setCurrentItem(item)
            tree.itemClicked.emit(item, 0)
            if tree is active.explorer:
                tree.itemDoubleClicked.emit(item, 0)
            window.settle()
    for button in [b for b in window.w.findChildren(QPushButton) if b.isVisible()]:
        button.click()
        window.settle()
    active.canvas.grab()
    check_types(window.state)


def test_no_list_hands_enum_members_to_qt(window):
    for combo in window.w.findChildren(QComboBox):
        for index in range(combo.count()):
            assert not isinstance(combo.itemData(index), Enum)
