"""Parts drawn in the schematic appear on the PCB, and changes on the PCB come back."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog
from test_sheet_ui import SheetDriver, app, ui  # noqa: F401

from circuitforge.core.model import Component, Layer, Net, Zone
from circuitforge.core.sync import plan_board_update

K = Qt.Key
CTRL = Qt.KeyboardModifier.ControlModifier


@pytest.fixture
def sh(ui):  # noqa: F811
    driver = SheetDriver(ui)
    driver.place("Resistor", 40, 40)
    driver.place("LED", 80, 40)
    driver.wire(driver.pin("R1", "2"), driver.pin("D1", "1"))
    return driver


def refs(sh) -> list[str]:
    return sorted(c.ref for c in sh.w.state.board.components)


def show(sh, key: str) -> None:
    sh.w.tabs.setCurrentIndex(["schematic", "pcb"].index(key))
    sh.settle()


def test_parts_and_connections_appear_when_the_pcb_is_opened(sh):
    assert refs(sh) == []
    show(sh, "pcb")
    board = sh.w.state.board
    assert refs(sh) == ["D1", "R1"]
    r1, d1 = (next(c for c in board.components if c.ref == ref) for ref in ("R1", "D1"))
    assert r1.net_of("2") and r1.net_of("2") == d1.net_of("1")
    assert sh.w.state.selection == {r1.id, d1.id}
    assert len(sh.w.state.conn.rats) == 1
    assert "2 new parts" in sh.w.hint.text()

    # A later change keeps what was arranged on the board.
    sh.w.state.run("move", {r1.id: replace(r1, position=(3_000_000, 4_000_000))})
    show(sh, "schematic")
    sh.place("Capacitor", 60, 80)
    show(sh, "pcb")
    assert refs(sh) == ["C1", "D1", "R1"]
    assert sh.w.state.board.objects[r1.id].position == (3_000_000, 4_000_000)


def test_nothing_happens_without_a_change_and_undo_is_respected(sh):
    show(sh, "pcb")
    sh.base.key(K.Key_Z, CTRL)
    assert refs(sh) == []
    show(sh, "schematic")
    show(sh, "pcb")
    assert refs(sh) == []
    show(sh, "schematic")
    sh.place("Capacitor", 60, 80)
    show(sh, "pcb")
    assert refs(sh) == ["C1", "D1", "R1"]


def test_a_deleted_symbol_leaves_the_pcb_and_can_come_back(sh):
    show(sh, "pcb")
    show(sh, "schematic")
    sh.sheet.select({sh.part("D1").id})
    sh.key(K.Key_Delete)
    show(sh, "pcb")
    assert refs(sh) == ["R1"] and "1 part removed" in sh.w.hint.text()
    sh.base.key(K.Key_Z, CTRL)
    assert refs(sh) == ["D1", "R1"]


def test_parts_that_are_not_ready_do_not_hold_up_the_others(sh):
    sh.sheet.run("x", {sh.part("D1").id: replace(sh.part("D1"), footprint=None)})
    show(sh, "pcb")
    assert refs(sh) == ["R1"] and "D1 has no footprint" in sh.w.hint.text()


def test_a_part_that_is_no_longer_ready_stays_as_it_is(sh):
    show(sh, "pcb")
    before = next(c for c in sh.w.state.board.components if c.ref == "D1")
    sh.sheet.run("x", {sh.part("D1").id: replace(sh.part("D1"), footprint=None)})
    plan = plan_board_update(sh.design, sh.w.state.board, skip_problems=True)
    assert plan.problems and before.id not in plan.changes and not plan.added
    assert before.net_of("1") and plan.changes.get(before.net_of("1"), 0) is not None


def test_names_and_values_changed_on_the_pcb_come_back(sh):
    show(sh, "pcb")
    r1 = next(c for c in sh.w.state.board.components if c.ref == "R1")
    sh.w.state.run("value", {r1.id: replace(r1, value="2k2")})
    show(sh, "schematic")
    assert sh.part("R1").value == "2k2"
    show(sh, "pcb")
    assert sh.w.state.board.objects[r1.id].value == "2k2"


def test_the_example_is_already_in_step(ui):  # noqa: F811
    sh = SheetDriver(ui)
    sh.w.open_example()
    for key in ("schematic", "pcb", "schematic", "pcb"):
        show(sh, key)
    assert not sh.w.state.dirty


def test_it_can_be_turned_off_and_f8_works_from_both_tabs(sh, monkeypatch):
    sh.w.actions_["link"].trigger()
    show(sh, "pcb")
    assert refs(sh) == []
    monkeypatch.setattr("circuitforge.ui.sheet_workspace.UpdateDialog.exec", lambda _d: QDialog.DialogCode.Accepted)
    assert sh.w.actions_["update_pcb"].isEnabled()
    QTest.keyClick(sh.w, K.Key_F8)
    sh.settle()
    assert refs(sh) == ["D1", "R1"] and all(isinstance(c, Component) for c in sh.w.state.board.components)
    show(sh, "schematic")
    assert sh.w.actions_["update_pcb"].isEnabled()


def test_saving_under_another_name_does_not_start_over(sh, tmp_path):
    show(sh, "pcb")
    sh.base.key(K.Key_Z, CTRL)
    sh.w.state.projectChanged.emit()
    show(sh, "schematic")
    show(sh, "pcb")
    assert refs(sh) == []


def test_a_zone_survives_when_its_net_is_gone(sh):
    show(sh, "pcb")
    state = sh.w.state
    old = Net("net_old", "OLD")
    zone = Zone("zon_x", Layer.TOP, ((0, 0), (9_000_000, 0), (9_000_000, 9_000_000)), old.id)
    state.run("zone", {old.id: old, zone.id: zone})
    plan = plan_board_update(state.project.schematic, state.board, False, None)
    state.run("update", plan.changes)
    assert old.id not in state.board.objects and state.board.objects[zone.id].net is None
