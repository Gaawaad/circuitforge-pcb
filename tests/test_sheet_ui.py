"""Drives the schematic workspace with mouse and keyboard events."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QDialog, QLineEdit, QMenu, QTableWidget
from test_ui import LEFT, NONE, SHIFT, Driver, app, ui  # noqa: F401

from circuitforge.core import project
from circuitforge.core.connectivity import analyse
from circuitforge.core.netlist import build_netlist
from circuitforge.core.schematic import GRID, Label
from circuitforge.ui.sheet_dialogs import RulesDialog
from circuitforge.ui.sheet_tools import SheetSelectTool, SymbolTool, WireTool
from circuitforge.ui.sheet_workspace import SHEET_TOOLS

K = Qt.Key


class SheetDriver:
    """A user drawing a schematic. Positions are 50 mil steps."""

    def __init__(self, base: Driver) -> None:
        self.base, self.w = base, base.w
        self.ws = base.w.sheet
        self.canvas = self.ws.canvas
        self.w.show_workspace("schematic")
        self.settle()
        self.canvas.view.fit((0, 0, 160 * GRID, 120 * GRID), self.canvas.width(), self.canvas.height())

    sheet = property(lambda self: self.w.state.sheet)
    design = property(lambda self: self.w.state.sheet.design)

    def settle(self):
        QApplication.processEvents()
        self.sheet.check_now()
        self.base.settle()

    def at(self, x, y) -> QPoint:
        return self.canvas.view.to_screen((x * GRID, y * GRID)).toPoint()

    def hover(self, x, y):
        QTest.mouseMove(self.canvas, self.at(x, y))

    def click(self, x, y, modifiers=NONE):
        self.hover(x, y)
        QTest.mouseClick(self.canvas, LEFT, modifiers, self.at(x, y))
        self.settle()

    def drag(self, start, end, modifiers=NONE):
        a, b = self.at(*start), self.at(*end)
        QTest.mousePress(self.canvas, LEFT, modifiers, a)
        for i in range(1, 5):
            QTest.mouseMove(self.canvas, a + (b - a) * i / 4)
        QTest.mouseRelease(self.canvas, LEFT, modifiers, b)
        self.settle()

    def key(self, key, modifiers=NONE):
        self.canvas.setFocus()
        QTest.keyClick(self.canvas, key, modifiers)
        self.settle()

    def place(self, name, x, y, turns=0):
        self.ws.library.search.setText(name.replace("_", " "))
        self.ws.library.tree.setCurrentItem(
            next(
                i
                for i in self.ws.library.tree.findItems(
                    name.replace("_", " "), Qt.MatchFlag.MatchExactly | Qt.MatchFlag.MatchRecursive
                )
            )
        )
        self.ws.library.button.click()
        for _ in range(turns):
            self.key(K.Key_R)
        self.click(x, y)
        self.key(K.Key_Escape)

    def wire(self, *points):
        self.key(K.Key_W)
        for p in points:
            self.click(*p)
        if self.canvas.tool.busy:
            self.key(K.Key_Return)
        self.key(K.Key_Escape)

    def label(self, text, x, y):
        self.canvas.ask_text = lambda *_a: text
        self.key(K.Key_L)
        self.click(x, y)
        self.key(K.Key_Escape)

    def part(self, ref):
        return next(s for s in self.design.parts if s.ref == ref)

    def pin(self, ref, number):
        part = self.part(ref)
        x, y = part.pin_position(next(p for p in part.symbol.pins if p.number == number))
        return x / GRID, y / GRID

    def nets(self):
        return {n.name: [p.label for p in n.pins] for n in build_netlist(self.design).nets if n.pins}

    def field(self, name, text):
        edit = self.ws.properties.findChild(QLineEdit, name)
        assert edit is not None, name
        edit.setFocus()
        edit.selectAll()
        QTest.keyClicks(edit, text)
        QTest.keyClick(edit, K.Key_Return)
        self.settle()

    def codes(self):
        return sorted(i.code for i in self.sheet.erc.issues)


@pytest.fixture
def sh(ui):  # noqa: F811
    return SheetDriver(ui)


def test_the_version_1_1_workflow(sh, tmp_path, monkeypatch):
    """Draw a circuit, pass the rules check, update the PCB, save, reopen, change, update again."""
    path = tmp_path / "led" / "led.cforge"
    assert sh.w.create_project(path, (50_000_000, 30_000_000))
    assert sh.w.active is sh.ws
    sh.canvas.view.fit((0, 0, 160 * GRID, 120 * GRID), sh.canvas.width(), sh.canvas.height())
    sh.place("Connector_02", 40, 60, turns=2)
    sh.place("Resistor", 70, 80)
    sh.place("LED", 90, 70, turns=3)
    assert [p.ref for p in sh.design.parts] == ["D1", "J1", "R1"]
    sh.wire(sh.pin("J1", "1"), sh.pin("R1", "1"))
    sh.wire(sh.pin("R1", "2"), sh.pin("D1", "2"))
    sh.wire(sh.pin("D1", "1"), sh.pin("J1", "2"))
    assert len(sh.nets()) == 3 and all(len(p) == 2 for p in sh.nets().values()), sh.nets()
    assert sh.codes() == []
    sh.label("LED_K", *sh.pin("D1", "1"))
    assert "LED_K" in sh.nets()

    seen = []

    def accept(dialog):
        seen.append([(d.kind.value, d.subject) for d in dialog.plan.differences])
        dialog.grab()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr("circuitforge.ui.sheet_workspace.UpdateDialog.exec", accept)
    sh.w.actions_["update_pcb"].trigger()
    sh.settle()
    assert ("Add", "R1") in seen[0] and sh.w.active is sh.w.pcb
    board = sh.w.state.board
    assert len(board.components) == 3 and len(sh.w.state.selection) == 3
    pads = {n.name: set(board.pad_labels_on(n.id)) for n in board.nets}
    assert pads["LED_K"] == {"D1.1", "J1.2"}
    assert len(sh.w.state.conn.rats) == 3

    assert sh.w.save() and not sh.w.state.dirty and not sh.w.isWindowModified()
    saved = project.load(path)
    assert saved.schematic.objects == sh.design.objects and saved.board.objects == board.objects
    assert saved.editor["workspace"] == "pcb"
    sh.w.open_example()
    assert sh.w.open_path(path)
    assert sh.design.objects == saved.schematic.objects and sh.w.active is sh.w.pcb

    sh.w.show_workspace("schematic")
    sh.settle()
    sh.sheet.select({sh.part("R1").id})
    sh.settle()
    sh.field("Value", "330")
    sh.w.actions_["update_pcb"].trigger()
    assert seen[1] == [("Change", "R1")]
    assert next(c for c in sh.w.state.board.components if c.ref == "R1").value == "330"
    sh.w.actions_["undo"].trigger()
    assert next(c for c in sh.w.state.board.components if c.ref == "R1").value == ""
    assert sh.w.isWindowModified()


def test_place_turn_mirror_and_undo(sh):
    sh.place("Transistor_NPN", 40, 40)
    key = sh.part("Q1").id
    sh.sheet.select({key})
    sh.key(K.Key_R)
    assert sh.part("Q1").rotation == 90
    sh.key(K.Key_R, SHIFT)
    sh.key(K.Key_F)
    assert sh.part("Q1").mirrored
    for _ in range(4):
        sh.key(K.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert sh.design.empty
    sh.key(K.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert sh.part("Q1").position == (40 * GRID, 40 * GRID)


def test_power_symbols(sh):
    sh.key(K.Key_P)
    assert isinstance(sh.canvas.tool, SymbolTool) and sh.canvas.tool.symbol.name == "GND"
    sh.click(40, 40)
    sh.ws.place_power("+5V")
    sh.click(60, 60)
    sh.key(K.Key_Escape)
    assert sorted(s.value for s in sh.design.symbols) == ["+5V", "GND"]
    sh.key(K.Key_P)
    assert sh.canvas.tool.symbol.name == "+5V", "P repeats the last supply"
    sh.key(K.Key_Escape)
    sh.sheet.select([s.id for s in sh.design.symbols if s.value == "+5V"])
    sh.settle()
    sh.field("Net", "VBAT")
    assert "VBAT" in [s.value for s in sh.design.symbols]


def test_drawing_wires(sh):
    sh.place("Resistor", 40, 40)
    sh.place("Resistor", 80, 60)
    sh.key(K.Key_W)
    assert isinstance(sh.canvas.tool, WireTool)
    sh.click(*sh.pin("R1", "2"))
    assert sh.canvas.tool.busy
    sh.click(50, 50)
    sh.click(55, 52)
    sh.key(K.Key_Backspace)
    assert len(sh.canvas.tool.corners) == 2 and sh.design.wires == []
    sh.hover(60, 60)
    first = sh.canvas.tool._next((60 * GRID, 60 * GRID))
    sh.key(K.Key_Slash)
    assert sh.canvas.tool._next((60 * GRID, 60 * GRID)) != first
    sh.canvas.grab()
    sh.click(*sh.pin("R2", "1"))
    assert not sh.canvas.tool.busy, "a wire ends when it reaches a pin"
    assert ["R1.2", "R2.1"] in sh.nets().values()
    count = len(sh.design.wires)
    sh.click(20, 20)
    sh.hover(30, 20)
    sh.key(K.Key_Return)
    assert len(sh.design.wires) == count + 1 and "wire-loose" in sh.codes()
    sh.click(20, 10)
    sh.key(K.Key_Escape)
    assert isinstance(sh.canvas.tool, WireTool) and not sh.canvas.tool.busy
    sh.key(K.Key_Escape)
    assert isinstance(sh.canvas.tool, SheetSelectTool)


def test_junction_and_no_connect(sh):
    sh.place("Resistor", 40, 40)
    sh.wire((50, 30), (50, 45))
    sh.wire((50, 45), (60, 45))
    sh.key(K.Key_W)
    sh.click(44, 38)
    sh.click(56, 38)
    sh.key(K.Key_Return)
    sh.key(K.Key_J)
    sh.click(50, 38)
    assert len(sh.design.junctions) == 1
    sh.click(50, 38)
    assert not sh.design.junctions
    sh.click(10, 10)
    assert "junction belongs" in sh.w.hint.text()
    sh.key(K.Key_Q)
    sh.click(*sh.pin("R1", "1"))
    assert len(sh.design.no_connects) == 1 and sh.codes().count("pin-unconnected") == 1
    sh.canvas.grab()


def test_labels(sh):
    sh.place("Resistor", 40, 40)
    sh.label("SIG", *sh.pin("R1", "2"))
    assert sh.nets()["SIG"] == ["R1.2"]
    sh.canvas.ask_text = lambda *_a: "two words"
    sh.key(K.Key_L)
    assert "spaces" in sh.w.hint.text() and isinstance(sh.canvas.tool, SheetSelectTool)
    sh.canvas.ask_text = lambda *_a: None
    sh.key(K.Key_L)
    assert isinstance(sh.canvas.tool, SheetSelectTool)
    x, y = sh.pin("R1", "2")
    sh.canvas.ask_text = lambda *_a: "OUT"
    QTest.mouseDClick(sh.canvas, LEFT, NONE, sh.at(x + 1.5, y + 0.6))
    assert [x.text for x in sh.design.objects.values() if isinstance(x, Label)] == ["OUT"]
    sh.sheet.select([x.id for x in sh.design.labels])
    sh.settle()
    sh.field("Net", "IN")
    assert sh.design.labels[0].text == "IN"


def test_moving_a_part_keeps_its_wires(sh):
    sh.place("Resistor", 40, 40)
    sh.place("Resistor", 80, 40)
    sh.wire(sh.pin("R1", "2"), sh.pin("R2", "1"))
    before = sh.nets()
    sh.drag((40, 40), (44, 60))
    assert sh.part("R1").position == (44 * GRID, 60 * GRID)
    assert sh.nets() == before and len(sh.design.wires) == 2
    sh.drag((80, 40), (52, 60))  # R2.1 lands on R1.2: still one net
    assert sh.nets()["N_R1_2"] == ["R1.2", "R2.1"]
    sh.key(K.Key_Right)
    sh.key(K.Key_Right)
    assert sh.part("R2").position[0] == 54 * GRID
    assert sh.w.actions_["undo"].text().endswith("Nudge”")
    sh.key(K.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert sh.part("R2").position[0] == 52 * GRID, "a series of nudges is one step"


def test_joining_nets_by_a_move_is_reported(sh):
    for x, y in ((40, 40), (60, 40), (40, 60), (60, 60)):
        sh.place("Resistor", x, y)
    sh.wire(sh.pin("R1", "2"), sh.pin("R2", "1"))
    sh.wire(sh.pin("R3", "2"), sh.pin("R4", "1"))
    wire = sh.design.wires[0]
    sh.sheet.select({wire.id})
    y = wire.start[1] // GRID
    sh.drag((50, y), (50, 100 - y))
    assert "This connected" in sh.w.hint.text()


def test_select_by_window_duplicate_delete(sh):
    sh.place("Resistor", 40, 40)
    sh.place("Capacitor", 60, 40)
    sh.wire(sh.pin("R1", "2"), sh.pin("C1", "1"))
    sh.drag((30, 50), (75, 30))
    assert len(sh.sheet.selection) == 3
    sh.key(K.Key_D, Qt.KeyboardModifier.ControlModifier)
    assert sorted(p.ref for p in sh.design.parts) == ["C1", "C2", "R1", "R2"]
    assert len(sh.nets()["N_C2_1"]) == 2
    sh.key(K.Key_Delete)
    assert len(sh.design.parts) == 2
    sh.key(K.Key_Escape)
    sh.drag((50, 45), (38, 38))  # leftwards: whatever it touches
    assert sh.part("R1").id in sh.sheet.selection


def test_numbering(sh):
    sh.w.actions_["sheet_auto_number"].setChecked(False)
    sh.place("Resistor", 80, 40)
    sh.place("Resistor", 40, 40)
    assert [p.ref for p in sh.design.parts] == ["R?", "R?"] and "not-annotated" in sh.codes()
    sh.w.actions_["sheet_annotate"].trigger()
    assert sh.part("R1").position[0] == 40 * GRID
    sh.w.actions_["sheet_annotate"].trigger()
    assert "already" in sh.w.hint.text()


def test_part_properties(sh):
    sh.place("Transistor_NPN", 40, 40)
    sh.sheet.select({sh.part("Q1").id})
    sh.settle()
    sh.field("Reference", "Q7")
    sh.field("Value", "BC547")
    assert (sh.part("Q7").value) == "BC547"
    sh.field("Reference", "nonsense")
    assert sh.part("Q7") and "reference" in sh.w.hint.text().lower()
    panel = sh.ws.properties
    combo = panel.findChild(QComboBox, "Footprint")
    index = combo.values.index("TO-92_Wide")
    combo.setCurrentIndex(index)
    combo.activated.emit(index)
    sh.settle()
    assert sh.part("Q7").footprint == "TO-92_Wide"
    pins = panel.findChild(QTableWidget, "Pins")
    pad = pins.cellWidget(0, 2)
    pad.setCurrentText("3")
    pad.activated.emit(pad.currentIndex())
    sh.settle()
    number = sh.part("Q7").symbol.pins[0].number
    assert sh.part("Q7").pad_for(number) == "3" and "pin-map-invalid" in sh.codes()
    extra = panel.findChild(QTableWidget, "Extra")
    extra.item(0, 0).setText("Manufacturer")
    sh.settle()
    extra = panel.findChild(QTableWidget, "Extra")
    extra.item(0, 1).setText("unknown")
    sh.settle()
    assert sh.part("Q7").properties == (("Manufacturer", "unknown"),)


def test_clicking_a_violation_highlights_it_and_it_can_be_accepted(sh):
    sh.place("Resistor", 40, 40)
    sh.sheet.select(())
    panel = sh.ws.messages
    item = panel.tree.topLevelItem(0)
    panel.tree.setCurrentItem(item)
    panel.tree.itemClicked.emit(item, 0)
    assert sh.sheet.selection == {sh.part("R1").id} and sh.canvas.marked is not None
    sh.canvas.grab()
    sh.canvas.ask_text = lambda *_a: "Test point"
    panel.accept_button.click()
    sh.settle()
    assert len(sh.codes()) == 1 and len(sh.sheet.erc.excluded) == 1
    rows = [panel.tree.topLevelItem(i) for i in range(panel.tree.topLevelItemCount())]
    accepted = next(r for r in rows if r.text(0) == "Accepted")
    assert "Test point" in accepted.text(1)
    panel.tree.setCurrentItem(accepted)
    panel.restore_button.click()
    sh.settle()
    assert len(sh.codes()) == 2


def test_rules_dialog(sh, monkeypatch):
    sh.place("Resistor", 40, 40)

    def choose(dialog):
        dialog.combos["pin-unconnected"].setCurrentText("Off")
        dialog.grab()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(RulesDialog, "exec", choose)
    sh.w.actions_["sheet_rules"].trigger()
    sh.settle()
    assert sh.codes() == [] and sh.design.erc.severities == (("pin-unconnected", "Off"),)
    sh.key(K.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert len(sh.codes()) == 2


def test_update_dialog_explains_problems_and_can_keep_parts(sh, monkeypatch):
    sh.w.open_example()
    sh.w.show_workspace("schematic")
    sh.settle()
    sh.sheet.select({sh.part("C2").id})
    sh.key(K.Key_Delete)
    dialog = sh.ws.board_dialog()
    assert not dialog.remove.isHidden() and dialog.apply.isEnabled()
    dialog.remove.setChecked(False)
    assert not any(d.kind == "Remove" for d in dialog.plan.differences)
    sh.place("Resistor", 20, 20)
    sh.sheet.run("x", {sh.part("R4").id: replace(sh.part("R4"), footprint=None)})
    dialog = sh.ws.board_dialog()
    assert not dialog.apply.isEnabled() and "R4 has no footprint" in dialog.table.item(0, 2).text()


def test_changes_made_on_the_board_come_back(sh, monkeypatch):
    sh.w.open_example()
    board = sh.w.state.board
    r1 = next(c for c in board.components if c.ref == "R1")
    sh.w.state.run("x", {r1.id: replace(r1, value="2k2")})
    monkeypatch.setattr("circuitforge.ui.sheet_workspace.UpdateDialog.exec", lambda _d: QDialog.DialogCode.Accepted)
    sh.w.actions_["show_schematic"].trigger()
    sh.w.actions_["update_sheet"].trigger()
    assert sh.part("R1").value == "2k2"


def test_the_selection_follows_to_the_other_side(sh):
    sh.w.open_example()
    sh.w.show_workspace("schematic")
    sh.sheet.select({sh.part("U1").id})
    sh.settle()
    sh.w.actions_["show_on_pcb"].trigger()
    board = sh.w.state
    assert sh.w.active is sh.w.pcb and [board.board.objects[k].ref for k in board.selection] == ["U1"]
    board.select({next(c.id for c in board.board.components if c.ref == "D1")})
    sh.w.tabs.setCurrentIndex(0)
    assert sh.sheet.selection == {sh.part("D1").id}


def test_a_part_is_shown_and_highlighted_on_the_other_side(sh):
    sh.w.open_example()
    state, pcb = sh.w.state, sh.w.pcb
    there, back = sh.w.actions_["show_on_pcb"], sh.w.actions_["show_in_schematic"]
    r1 = next(c for c in state.board.components if c.ref == "R1")
    d1 = next(c for c in state.board.components if c.ref == "D1")

    sh.w.show_workspace("pcb")
    state.select(())
    assert not back.isEnabled() and not there.isEnabled()
    state.select({r1.id})
    assert back.isEnabled()
    back.trigger()
    assert sh.w.active is sh.ws and sh.sheet.selection == sh.canvas.lit == {sh.part("R1").id}
    sh.canvas.grab()
    x, y = sh.canvas.view.to_board(sh.canvas.rect().center())
    x0, y0, x1, y1 = sh.design.bbox([sh.part("R1").id])
    assert x0 <= x <= x1 and y0 <= y <= y1

    # The way back leaves another tool, and lights up several parts.
    pcb.use_tool("route")
    sh.sheet.select({sh.part("R1").id, sh.part("D1").id})
    assert not sh.canvas.lit and there.isEnabled() and not back.isEnabled()
    there.trigger()
    assert sh.w.active is pcb and state.selection == pcb.canvas.lit == {r1.id, d1.id}
    dimmed = pcb.canvas.grab().toImage()
    pcb.canvas.end_spotlight()
    assert pcb.canvas.grab().toImage() != dimmed

    # A click, Esc, an edit and highlighting a net each end it.
    click = lambda: QTest.mouseClick(pcb.canvas, LEFT, NONE, pcb.canvas.rect().center())  # noqa: E731
    for end in (click, pcb.canvas.escape, lambda: pcb.nudge(1, 0), pcb.toggle_highlight):
        pcb.canvas.spotlight([r1.id])
        assert pcb.canvas.lit
        end()
        assert not pcb.canvas.lit


def test_a_part_that_is_only_on_one_side_is_named(sh):
    sh.w.open_example()
    state = sh.w.state
    sh.w.show_workspace("pcb")
    r1 = next(c for c in state.board.components if c.ref == "R1")
    state.run("x", {r1.id: replace(r1, symbol=None)})
    state.select({r1.id})
    sh.w.actions_["show_in_schematic"].trigger()
    assert sh.w.active is sh.w.pcb and "R1 is not in the schematic" in sh.w.hint.text()
    d1 = next(c for c in state.board.components if c.ref == "D1")
    state.select({r1.id, d1.id})
    sh.w.actions_["show_in_schematic"].trigger()
    assert sh.sheet.selection == {sh.part("D1").id} and "R1 is not in the schematic" in sh.w.hint.text()
    ground = next(s for s in sh.design.symbols if s.symbol.power)
    sh.sheet.select({ground.id})
    assert not sh.w.actions_["show_on_pcb"].isEnabled()


def test_highlight_and_explorer(sh):
    sh.w.open_example()
    sh.w.show_workspace("schematic")
    sh.settle()
    sh.ws._show_from_explorer("net:TIMING")
    assert sh.sheet.highlight == "TIMING"
    sh.canvas.grab()
    sh.key(K.Key_Escape)
    assert sh.sheet.highlight is None
    sh.ws.explorer._items["net:OUT"].setSelected(True)
    assert sh.sheet.highlight == "OUT"
    sh.ws.explorer.clearSelection()
    sh.ws.explorer._items[sh.part("R1").id].setSelected(True)
    assert sh.sheet.selection == {sh.part("R1").id}


def test_every_schematic_action_runs(sh, monkeypatch):
    sh.w.open_example()
    sh.w.show_workspace("schematic")
    sh.canvas.ask_text = lambda *_a: "X"
    sh.canvas.ask = lambda *_a: False
    monkeypatch.setattr("circuitforge.ui.assistant.ChatsDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.sheet_workspace.UpdateDialog.exec", lambda _d: QDialog.DialogCode.Rejected)
    monkeypatch.setattr(RulesDialog, "exec", lambda _d: QDialog.DialogCode.Rejected)
    monkeypatch.setattr("circuitforge.ui.main_window.ExportDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.main_window.QFileDialog.getSaveFileName", lambda *_a: ("", ""))
    monkeypatch.setattr("circuitforge.ui.main_window.QFileDialog.getExistingDirectory", lambda *_a: "")
    monkeypatch.setattr("circuitforge.ui.fab_view.QFileDialog.getOpenFileNames", lambda *_a: ([], ""))
    monkeypatch.setattr("circuitforge.ui.fixing.ProposalDialog.exec", lambda _d: QDialog.DialogCode.Rejected)
    monkeypatch.setattr("circuitforge.ui.assistant.AISettingsDialog.exec", lambda _d: QDialog.DialogCode.Rejected)
    monkeypatch.setattr("circuitforge.ui.drafter.SourceDialog.exec", lambda _d: QDialog.DialogCode.Rejected)
    monkeypatch.setattr("circuitforge.ui.assistant.NotesDialog.exec", lambda _d: QDialog.DialogCode.Rejected)

    class Menu(QMenu):
        def exec(self, *_at):
            assert self.actions()

    monkeypatch.setattr("circuitforge.ui.sheet_workspace.QMenu", Menu)
    for key in SHEET_TOOLS:
        sh.ws.use_tool(key)
        sh.click(30, 30)
        sh.canvas.grab()
    skip = {"new", "open", "save", "save_as", "quit", "guide", "shortcuts", "about", "example"}
    skip.add("import")
    for name, action in sh.w.actions_.items():
        sh.w.show_workspace("schematic")  # some actions show another tab
        if name not in skip and action.isEnabled():
            sh.sheet.select({sh.design.parts[0].id} if sh.design.parts else ())
            action.trigger()
            sh.settle()
            while sh.w.fixer.busy:  # its preview has to open here, not during a later action
                sh.settle()
            sh.canvas.grab()
            sh.w.show_workspace("schematic")
    for position in ((5, 5), (110, 80)):
        QTest.mouseClick(sh.canvas, Qt.MouseButton.RightButton, NONE, sh.at(*position))
    for name in ("light", "dark"):
        sh.w.set_theme(name)
        sh.canvas.grab()


def test_shortcuts_belong_to_the_visible_workspace(sh):
    sh.key(K.Key_W)
    assert isinstance(sh.canvas.tool, WireTool)
    width = sh.w.state.trace_width
    sh.w.show_workspace("pcb")
    sh.base.key(K.Key_W)
    assert sh.w.state.trace_width != width and isinstance(sh.canvas.tool, WireTool)
    assert sh.w.pcb.bars[0].isVisible() and not sh.ws.bars[0].isVisible()


def test_panels_are_remembered_per_workspace(sh, tmp_path):
    sh.w.show_workspace("pcb")
    sh.w.docks["layers"].hide()
    sh.w.show_workspace("schematic")
    assert sh.w.docks["layers"].isHidden() and sh.w.docks["nets"].isHidden()
    sh.w.show_workspace("pcb")
    assert sh.w.docks["layers"].isHidden() and not sh.w.docks["nets"].isHidden()
    sh.w.show_workspace("schematic")
    sh.w.close()
    other = Driver(tmp_path)
    try:
        assert other.w.docks["layers"].isHidden() and not other.w.docks["nets"].isHidden()
        other.w.reset_layout()
        assert not other.w.docks["layers"].isHidden()
    finally:
        other.w.close()


def test_schematic_changes_are_autosaved(sh):
    sh.place("Resistor", 40, 40)
    sh.w.autosave()
    assert sh.w.recovery.file.exists()
    text = sh.w.recovery.file.read_text(encoding="utf-8")
    sh.place("Resistor", 60, 40)
    sh.w.autosave()
    assert sh.w.recovery.file.read_text(encoding="utf-8") != text


def test_version_1_project_can_get_a_schematic(sh):
    from pathlib import Path

    assert sh.w.open_path(Path(__file__).parent / "data" / "version-1.0.cforge")
    assert sh.w.active is sh.w.pcb and not analyse(sh.w.state.board).rats
    sh.w.actions_["show_schematic"].trigger()
    sh.w.actions_["update_pcb"].trigger()
    assert "Draw a schematic first" in sh.w.hint.text()


def test_a_wire_does_not_run_back_through_its_part(sh):
    sh.place("LED", 60, 60, turns=3)
    sh.place("Resistor", 90, 40)
    x, y = sh.pin("D1", "1")
    other = sh.pin("D1", "2")
    sh.wire((x, y), (x + 20, other[1] + (other[1] - y)))
    assert not any({"D1.1", "D1.2"} <= set(pins) for pins in sh.nets().values())
