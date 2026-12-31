"""Draws symbols and footprints with mouse and keyboard, and uses them in a design."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QLineEdit, QMessageBox
from test_ui import LEFT, NONE, SHIFT, app, ui  # noqa: F401

from circuitforge.core.library import own_footprints
from circuitforge.core.model import FootprintDef, PadKind, PadShape
from circuitforge.core.netlist import build_netlist
from circuitforge.core.schematic import GRID, PinType, SymbolDef
from circuitforge.core.symbols import own_symbols
from circuitforge.core.units import mm
from circuitforge.ui.part_dialogs import NewFootprintDialog, NewSymbolDialog, RepeatDialog
from circuitforge.ui.part_tools import PartSelectTool

K, CTRL = Qt.Key, Qt.KeyboardModifier.ControlModifier
YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No


class EditorDriver:
    """A user in one of the editors. Positions are millimetres, or grid steps for symbols."""

    def __init__(self, ui, kind):  # noqa: F811
        self.ui, self.w = ui, ui.w
        self.e = ui.w.own_parts.editor(kind)
        self.unit = GRID if kind is SymbolDef else mm(1)
        self.e.open(None)
        self.look()

    canvas = property(lambda self: self.e.canvas)
    design = property(lambda self: self.e.model.design)

    def look(self, half=12):
        QApplication.processEvents()
        box = half * self.unit
        self.canvas.view.fit((-box, -box, box, box), self.canvas.width(), self.canvas.height())

    def at(self, x, y) -> QPoint:
        return self.canvas.view.to_screen((x * self.unit, y * self.unit)).toPoint()

    def click(self, x, y, modifiers=NONE):
        QTest.mouseMove(self.canvas, self.at(x, y))
        QTest.mouseClick(self.canvas, LEFT, modifiers, self.at(x, y))
        QApplication.processEvents()

    def drag(self, start, end):
        a, b = self.at(*start), self.at(*end)
        QTest.mousePress(self.canvas, LEFT, NONE, a)
        for i in range(1, 5):
            QTest.mouseMove(self.canvas, a + (b - a) * i / 4)
        QTest.mouseRelease(self.canvas, LEFT, NONE, b)
        QApplication.processEvents()

    def do(self, name):
        self.e.actions_[name].trigger()
        QApplication.processEvents()

    def field(self, name, text):
        QApplication.processEvents()
        edit = self.e.form.findChild(QLineEdit, name)
        assert edit is not None, name
        edit.setFocus()
        edit.selectAll()
        QTest.keyClicks(edit, text)
        QTest.keyClick(edit, K.Key_Return)
        QApplication.processEvents()

    def problems(self):
        self.e.check_now()
        return [self.e.issues.item(i).text() for i in range(self.e.issues.count())]


@pytest.fixture
def answers(monkeypatch):
    """Questions that were asked; answered with Yes unless told otherwise."""
    asked = []

    def question(_parent, _title, text, *_rest):
        asked.append(text)
        return asked.reply

    class Asked(list):
        reply = YES

    asked = Asked()
    monkeypatch.setattr(QMessageBox, "question", question)
    return asked


def test_from_drawing_a_part_to_the_board(ui, answers, tmp_path):  # noqa: F811
    """Draw a footprint and a symbol, place the part, wire it, bring it to the board, change it, save and reopen."""
    f = EditorDriver(ui, FootprintDef)
    f.do("tool_pad")
    f.click(-2, 1)
    f.click(-2, -1)
    f.do("rotate")
    f.click(2, 0)
    f.canvas.escape()
    assert [i.pad.number for i in f.design.pads] == ["1", "2", "3"]
    f.click(2, 0)
    f.field("Width", "1.2mm")
    f.field("Height", "2.4mm")
    pad = f.design.pads[2].pad
    assert (pad.width, pad.height, pad.shape) == (mm(1.2), mm(2.4), PadShape.ROUNDRECT)
    f.do("tool_rect")
    f.click(-1, -2)
    f.click(1, 2)
    f.canvas.escape()
    f.click(8, 8)
    assert not f.e.model.selection
    assert not f.e.save() and "needs a name" in f.e.hint.text()
    f.field("Name", "SENSOR-3")
    assert f.e.save() and not f.e.isWindowModified()
    assert ui.w.pcb.library.current().name == "SENSOR-3"

    s = EditorDriver(ui, SymbolDef)
    s.do("tool_rect")
    s.click(-4, -4)
    s.click(4, 4)
    s.do("tool_pin")
    s.click(-6, 2)
    s.click(-6, -2)
    s.do("rotate")
    s.do("rotate")
    s.click(6, 0)
    s.canvas.escape()
    assert [(i.pin.number, i.pin.angle) for i in s.design.pins] == [("1", 0), ("2", 0), ("3", 180)]
    for row, name in enumerate(("VDD", "GND", "OUT")):
        s.e.table.item(row, 1).setText(name)
    s.e.table.item(2, 2).setText("output")
    assert s.design.pins[2].pin.type is PinType.OUTPUT and s.design.pins[0].pin.name == "VDD"
    s.e.model.select([])
    s.field("Name", "Sensor")
    combo = next(c for c in s.e.form.findChildren(type(s.e.grid)) if c.objectName() == "Add")
    index = combo.values.index("SENSOR-3")
    assert index == 1  # the best fit comes first
    combo.activated.emit(index)
    assert s.e.save() and own_symbols()["Sensor"].footprints == ("SENSOR-3",)

    ui.w.show_workspace("schematic")
    assert ui.w.sheet.library.current().name == "Sensor"
    ui.w.sheet.place_symbol(ui.w.sheet.library.current())
    ui.w.sheet.canvas.tool.press(ui.w.sheet.canvas._event(_mouse(ui.w.sheet.canvas)))
    ui.w.sheet.canvas.escape()
    assert [p.footprint for p in ui.state.sheet.design.parts] == ["SENSOR-3"]
    ui.w.show_workspace("pcb")
    ui.settle()
    comp = ui.part("U1")
    assert comp.footprint == own_footprints()["SENSOR-3"]

    # A change reaches the board after a question, and can be undone there.
    ui.state.select([comp.id])
    ui.w.own_parts.edit_selected()
    f.look()
    f.click(2, 0)
    f.field("X", "3mm")
    answers.reply = NO
    assert f.e.save() and "U1 in this design uses another version" in answers[-1]
    assert ui.part("U1").footprint != own_footprints()["SENSOR-3"]
    answers.reply = YES
    f.click(3, 0)
    f.field("X", "4mm")
    assert f.e.save() and ui.part("U1").footprint == own_footprints()["SENSOR-3"]
    ui.state.undo()
    assert ui.part("U1").footprint != own_footprints()["SENSOR-3"]
    ui.state.redo()

    path = tmp_path / "with.cforge"
    assert ui.w._save_to(path) and ui.w.open_path(path)
    assert ui.part("U1").footprint == own_footprints()["SENSOR-3"]


def _mouse(canvas):
    from PySide6.QtCore import QEvent, QPointF
    from PySide6.QtGui import QMouseEvent

    middle = QPointF(canvas.width() / 2, canvas.height() / 2)
    return QMouseEvent(QEvent.Type.MouseButtonPress, middle, canvas.mapToGlobal(middle), LEFT, LEFT, NONE)


def test_editing_with_mouse_and_keys(ui):  # noqa: F811
    f = EditorDriver(ui, FootprintDef)
    f.do("tool_line")
    for p in ((-5, -5), (5, -5), (5, 5), (-5, -5)):  # closes at the first corner
        f.click(*p)
    line = f.design.drawings[0]
    assert line.points[0] == line.points[-1] and len(line.points) == 4
    f.canvas.escape()
    f.drag((5, 5), (5, 8))
    assert (mm(5), mm(8)) in f.design.drawings[0].points
    f.drag((-5, -5), (-6, -6))  # both ends of a closed shape go along
    points = f.design.drawings[0].points
    assert points[0] == points[-1] == (mm(-6), mm(-6))
    f.do("undo")
    assert f.design.drawings[0].points[0] == (mm(-5), mm(-5))

    f.do("tool_circle")
    f.drag((0, 0), (2, 0))
    assert f.design.drawings[1].radius == mm(2)
    f.do("tool_arc")
    for p in ((-3, 0), (3, 0), (0, 3)):
        f.click(*p)
    assert len(f.design.drawings[2].points) > 10
    f.do("tool_line")
    f.click(8, 8)
    f.click(9, 9)
    QTest.keyClick(f.canvas, K.Key_Backspace)
    f.canvas.escape()
    f.canvas.escape()
    assert isinstance(f.canvas.tool, PartSelectTool) and len(f.design.drawings) == 3

    f.do("select_all")
    f.do("delete")
    assert not f.design.items
    f.do("tool_pad")
    f.click(0, 0)
    f.canvas.escape()
    f.e.repeat_by(3, mm(2), 0)
    assert [(i.pad.number, i.pad.x) for i in f.design.pads] == [(str(n + 1), mm(2 * n)) for n in range(4)]
    f.look()
    f.e.model.select([])
    f.click(0, 0)
    f.click(2, 0, SHIFT)
    assert len(f.e.model.selection) == 2
    combo = next(c for c in f.e.form.findChildren(type(f.e.grid)) if c.objectName() == "Type")
    combo.activated.emit(combo.values.index(PadKind.THROUGH))
    assert [bool(i.pad.drill) for i in f.design.pads] == [True, True, False, False]
    f.canvas.setFocus()
    QTest.keyClick(f.canvas, K.Key_Up)
    assert [i.pad.y for i in f.design.pads] == [f.canvas.grid, f.canvas.grid, 0, 0]
    f.drag((0, 0), (0, 4))
    assert f.design.pads[1].pad.y == f.design.pads[0].pad.y == mm(4) + f.canvas.grid
    f.e.table.item(3, 0).setText("EP")
    assert f.design.pads[3].pad.number == "EP"
    f.canvas.grab()
    f.e.mirror()
    f.do("rotate")
    f.canvas.grab()


def test_pins_stay_on_the_grid_of_the_schematic(ui):  # noqa: F811
    s = EditorDriver(ui, SymbolDef)
    s.canvas.set_grid(GRID // 4)
    s.do("tool_pin")
    s.click(-5.3, 1.2)
    s.canvas.escape()
    s.drag((-4.9, 1), (-2.6, 2.3))
    pin = s.design.pins[0].pin
    assert (pin.x % GRID, pin.y % GRID) == (0, 0) and (pin.x, pin.y) != (-5 * GRID, GRID)
    s.field("X", "1mm")
    assert s.design.pins[0].pin.x == GRID
    s.e.model.select([])
    assert "There is no body yet" in s.problems()


def test_builtin_parts_are_copied(ui, answers):  # noqa: F811
    ui.place("SOIC-8", 20, 20)
    ui.state.select([ui.part("U1").id])
    ui.w.own_parts.edit_selected()
    editor = ui.w.own_parts.editor(FootprintDef)
    assert editor.model.design.info.name == "SOIC-8_own" and editor.dirty
    assert editor.save()
    assert ui.part("U1").footprint.name == "SOIC-8_own" and "U1 in this design" in answers[-1]
    ui.w.pcb.library.search.setText("SOIC-8_own")
    ui.w.own_parts.delete(ui.w.pcb.library.current())
    assert not own_footprints() and ui.part("U1").footprint.name == "SOIC-8_own"
    assert editor.dirty  # the open drawing is the only one left
    editor.model.doc.mark_saved()


def test_a_changed_symbol_says_which_wires_to_check(ui, answers):  # noqa: F811
    ui.w.open_example()
    ui.w.show_workspace("schematic")
    sheet = ui.state.sheet
    part = next(p for p in sheet.design.parts if p.ref == "U1")
    sheet.select([part.id])
    ui.w.own_parts.edit_selected()
    editor = ui.w.own_parts.editor(SymbolDef)
    first = editor.model.design.pins[0]
    editor.model.select([first.id])
    before = len(build_netlist(sheet.design).nets)
    editor.nudge(0, 30)
    assert editor.save()
    changed = next(p for p in sheet.design.parts if p.ref == "U1")
    assert changed.symbol.name == "NE555_own" and "Check the wires at" in editor.hint.text()
    assert f"U1.{first.pin.number}" in editor.hint.text()
    sheet.undo()
    assert next(p for p in sheet.design.parts if p.ref == "U1") == part
    assert len(build_netlist(sheet.design).nets) == before


def test_new_part_dialogs(ui):  # noqa: F811
    d = NewFootprintDialog(ui.state, ui.w.pcb.renderer, ui.w)
    d.name.setText(" QFN  32 ")
    for row in range(d.kinds.count()):
        d.kinds.setCurrentRow(row)
        assert d.problem.text() == ""
    assert d.result_part() is None  # an empty drawing
    d.kinds.setCurrentRow(1)
    d.inputs["pins"].setValue(30)
    assert "4 divides" in d.problem.text() and d.result_part() is None
    d.inputs["pins"].setValue(24)
    d.inputs["pitch"].setText("20mil")
    assert len(d.result_part().pads) == 24
    d.inputs["pitch"].setText("wide")
    assert d.problem.text().startswith("Pitch")
    d.deleteLater()

    d = NewSymbolDialog(ui.w.sheet.renderer, ui.w)
    assert d.result_part() is None
    d.footprint.setCurrentIndex(d.footprint.values.index("SOIC-8"))
    d.footprint.picked.emit("SOIC-8")
    assert len(d.result_part().pins) == 8
    d.pins.setPlainText("1 A\n9 B")
    d.name.setText("X1")
    assert "no pad for 1 pin: 9" in d.problem.text() and d.result_part().name == "X1"
    d.deleteLater()

    d = RepeatDialog(ui.state, GRID, True, ui.w)
    d.dx.setText("0")
    d.dy.setText("0")
    d.accept()
    assert d.problem.text() and d.result() != QDialog.DialogCode.Accepted
    d.dy.setText("-2.6mm")
    d.accept()
    assert d.values == (3, 0, -2 * GRID)
    d.deleteLater()


def test_unsaved_drawings_are_not_lost(ui, monkeypatch):  # noqa: F811
    buttons = QMessageBox.StandardButton
    f = EditorDriver(ui, FootprintDef)
    f.do("tool_pad")
    f.click(0, 0)
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: buttons.Cancel)
    assert not f.e.close() and f.e.isVisible()
    assert not ui.w.close() and ui.w.isVisible() is not None
    assert f.design.pads
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: buttons.Save)
    assert not f.e.close()  # it cannot be saved yet, because it has no name
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: buttons.Discard)
    assert f.e.close()


def test_exchanging_parts(ui, answers, tmp_path):  # noqa: F811
    own = ui.w.own_parts
    d = NewFootprintDialog(ui.state, ui.w.pcb.renderer, ui.w)
    d.name.setText("PKG")
    own.library.save(d.result_part())
    d.deleteLater()
    own.export_file(tmp_path / "out.cflib")
    own.delete(own_footprints()["PKG"])
    assert not own_footprints()
    own.import_file(tmp_path / "out.cflib")
    assert list(own_footprints()) == ["PKG"] and "Added 1 part" in ui.w.hint.text()
    own.import_file(tmp_path / "out.cflib")
    assert "already" in ui.w.hint.text()
    shown = []
    ui.w.own_parts._failed = lambda exc, parent=None: shown.append(str(exc))
    (tmp_path / "bad.cflib").write_text("x")
    own.import_file(tmp_path / "bad.cflib")
    assert shown and list(own_footprints()) == ["PKG"]
