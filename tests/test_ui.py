"""Drives the real window with mouse and keyboard events."""

from __future__ import annotations

import sys
import traceback

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QPoint, QSettings, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QLineEdit, QMessageBox, QTableWidget

from circuitforge.core import project
from circuitforge.core.connectivity import analyse
from circuitforge.core.library import builtin_library
from circuitforge.core.model import SIDES, Component, Layer
from circuitforge.core.routing import CornerMode
from circuitforge.core.units import Unit, mil, mm
from circuitforge.ui.board_workspace import TOOLS
from circuitforge.ui.dialogs import GuideDialog, NewProjectDialog, StartDialog, guide_text, name_problem
from circuitforge.ui.main_window import MainWindow
from circuitforge.ui.tools import PlaceTool, RouteTool, SelectTool

LEFT, RIGHT, MIDDLE = Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton, Qt.MouseButton.MiddleButton
NONE, SHIFT = Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ShiftModifier


@pytest.fixture(scope="session")
def app():
    return QApplication.instance() or QApplication([])


class Driver:
    """A user at the keyboard. Positions are millimetres on the board."""

    def __init__(self, folder):
        self.folder = folder
        settings = QSettings(str(folder / "settings.ini"), QSettings.Format.IniFormat)
        self.w = MainWindow(settings, folder / "recovery")
        self.w.resize(self.w.width(), 940)  # room for a board on which a pixel is less than half a grid step
        self.w.show()
        QTest.qWaitForWindowExposed(self.w)
        self.settle()

    state = property(lambda self: self.w.state)
    board = property(lambda self: self.w.state.board)
    canvas = property(lambda self: self.w.pcb.canvas)

    def settle(self):
        for _ in range(4):
            QApplication.processEvents()
        self.state.analyse_now()
        QApplication.processEvents()

    def at(self, x, y) -> QPoint:
        return self.canvas.view.to_screen((mm(x), mm(y))).toPoint()

    def hover(self, x, y):
        QTest.mouseMove(self.canvas, self.at(x, y))

    def click(self, x, y, modifiers=NONE):
        self.hover(x, y)
        QTest.mouseClick(self.canvas, LEFT, modifiers, self.at(x, y))
        self.settle()

    def drag(self, start, end, modifiers=NONE, button=LEFT):
        a, b = self.at(*start), self.at(*end)
        QTest.mousePress(self.canvas, button, modifiers, a)
        # QTest.mouseMove carries no buttons; the canvas tracks the press itself.
        for i in range(1, 5):
            QTest.mouseMove(self.canvas, a + (b - a) * i / 4)
        QTest.mouseRelease(self.canvas, button, modifiers, b)
        self.settle()

    def key(self, key, modifiers=NONE):
        self.canvas.setFocus()
        QTest.keyClick(self.canvas, key, modifiers)
        self.settle()

    def part(self, ref) -> Component:
        return next(c for c in self.board.components if c.ref == ref)

    def pad(self, label):
        """Pad centre in mm."""
        p = next(p for p in self.board.all_pads() if p.label == label)
        return p.center[0] / 1e6, p.center[1] / 1e6

    def field(self, name, text):
        edit = self.w.pcb.properties.findChild(QLineEdit, name)
        assert edit is not None, name
        edit.setFocus()
        edit.selectAll()
        QTest.keyClicks(edit, text)
        QTest.keyClick(edit, Qt.Key.Key_Return)
        self.settle()

    def place(self, name, x, y):
        self.w.pcb.library.search.setText(name)
        assert self.w.pcb.library.current().name == name
        self.w.pcb.library.button.click()
        self.click(x, y)
        self.key(Qt.Key.Key_Escape)


@pytest.fixture
def ui(app, tmp_path, monkeypatch):
    errors = []  # Qt swallows exceptions raised in slots and events, so collect them
    monkeypatch.setattr(sys, "excepthook", lambda *info: errors.append("".join(traceback.format_exception(*info))))
    # Nobody is there to answer these. Tests that need an answer give their own.
    monkeypatch.setattr("circuitforge.ui.own_parts.NewSymbolDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.own_parts.NewFootprintDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.own_parts.QFileDialog.getOpenFileName", lambda *_a: ("", ""))
    driver = Driver(tmp_path)
    yield driver
    for editor in driver.w.own_parts._editors.values():
        editor.model.doc.mark_saved()
    driver.state.mark_saved()
    driver.w.close()
    driver.w.deleteLater()
    assert not errors, chr(10).join(errors)  # last, because a window left open disturbs the next test


def test_the_version_1_acceptance_workflow(ui, tmp_path):
    """Create, outline, place, assign nets, route with a via, save, reopen."""
    path = tmp_path / "demo" / "demo.cforge"
    assert ui.w.create_project(path, None)
    ui.w.show_workspace("pcb")
    ui.canvas.view.fit((0, 0, mm(60), mm(40)), ui.canvas.width(), ui.canvas.height())

    ui.key(Qt.Key.Key_B)
    ui.drag((5, 5), (55, 35))
    assert ui.board.outline.points[2] == (mm(55), mm(35))
    assert isinstance(ui.canvas.tool, SelectTool)

    ui.place("R_0805", 15, 20)
    ui.place("LED_0805", 40, 20)
    ui.place("PinHeader_1x02_P2.54", 27, 28)
    assert {c.ref for c in ui.board.components} == {"R1", "D1", "J1"}

    ui.key(Qt.Key.Key_C)
    ui.click(*ui.pad("R1.2"))
    ui.click(*ui.pad("D1.2"))
    ui.click(*ui.pad("J1.1"))
    ui.click(*ui.pad("R1.1"))
    ui.key(Qt.Key.Key_Escape)
    assert len(ui.board.nets) == 2 and len(ui.state.conn.rats) == 2

    # R1.2 to D1.2: start on top, change to the bottom through a via, and come back.
    ui.key(Qt.Key.Key_X)
    ui.click(*ui.pad("R1.2"))
    ui.click(20, 20)
    ui.hover(22, 20)
    ui.key(Qt.Key.Key_V)
    assert ui.state.active_layer is Layer.BOTTOM
    ui.click(22, 15)
    ui.hover(35, 15)
    ui.key(Qt.Key.Key_V)
    ui.click(*ui.pad("D1.2"))
    assert not ui.canvas.tool.busy
    assert len(ui.board.vias) == 2 and {t.layer for t in ui.board.traces} == set(SIDES)
    assert len(ui.state.conn.rats) == 1

    ui.state.set_option(active_layer=Layer.TOP)
    ui.click(*ui.pad("J1.1"))
    ui.click(*ui.pad("R1.1"))
    assert ui.state.conn.rats == [] and ui.state.conn.shorts == []

    assert ui.w.save() and not ui.w.isWindowModified()
    before = dict(ui.board.objects)
    conn = ui.state.conn
    ui.w.open_example()
    assert ui.board.objects != before
    assert ui.w.open_path(path)
    assert ui.board.objects == before
    again = analyse(ui.board)
    assert (again.rats, again.nets) == (conn.rats, conn.nets)


def test_place_rotate_flip_undo(ui):
    ui.w.pcb.place_footprint(builtin_library()["SOIC-8"])
    assert isinstance(ui.canvas.tool, PlaceTool)
    ui.hover(20, 20)
    ui.key(Qt.Key.Key_R)
    ui.key(Qt.Key.Key_F)
    ui.click(20, 20)
    ui.click(40, 20)
    u1 = ui.part("U1")
    assert (u1.rotation, u1.side, u1.position) == (90, Layer.BOTTOM, (mm(20), mm(20)))
    ui.key(Qt.Key.Key_Escape)
    assert isinstance(ui.canvas.tool, SelectTool)
    ui.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert len(ui.board.components) == 1
    ui.key(Qt.Key.Key_Y, Qt.KeyboardModifier.ControlModifier)
    assert len(ui.board.components) == 2


def test_select_move_duplicate_delete(ui):
    # A pixel, at both ends of the drag, must not add up to half a grid step.
    ui.canvas.view.fit((mm(12), mm(12), mm(62), mm(62)), ui.canvas.width(), ui.canvas.height())
    ui.place("R_0805", 20, 20)
    ui.place("R_0805", 40, 20)
    r1, r2 = ui.part("R1").id, ui.part("R2").id
    ui.click(60, 60)
    assert not ui.state.selection
    ui.drag((20, 20), (25.0, 30.1))
    assert ui.part("R1").position == (mm(25), mm(30))  # snapped to the 0.5 mm grid
    ui.click(40, 20, SHIFT)
    assert ui.state.selection == {r1, r2}
    ui.drag((40, 20), (45, 20))
    assert ui.part("R1").position == (mm(30), mm(30)) and ui.part("R2").position == (mm(45), mm(20))
    ui.click(40, 20, SHIFT)  # empty space with Shift keeps the selection
    assert len(ui.state.selection) == 2
    ui.key(Qt.Key.Key_Right)
    ui.key(Qt.Key.Key_Right)
    assert ui.part("R1").position == (mm(31), mm(30))
    ui.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert ui.part("R1").position == (mm(30), mm(30))  # both nudges are one step
    ui.key(Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier)
    assert {c.ref for c in ui.board.components} == {"R1", "R2", "R3", "R4"}
    assert ui.state.selection == {ui.part("R3").id, ui.part("R4").id}
    ui.key(Qt.Key.Key_Delete)
    assert {c.ref for c in ui.board.components} == {"R1", "R2"}


def test_window_selection_direction(ui):
    ui.place("R_0805", 20, 20)
    ui.click(60, 60)
    ui.drag((10, 10), (20, 30))  # rightwards: must enclose
    assert not ui.state.selection
    ui.drag((20, 30), (10, 10))  # leftwards: touching is enough
    assert ui.state.selection == {ui.part("R1").id}
    ui.click(60, 60)
    ui.drag((10, 10), (30, 30))
    assert ui.state.selection == {ui.part("R1").id}


def test_escape_abandons_a_drag(ui):
    ui.place("R_0805", 20, 20)
    a, b = ui.at(20, 20), ui.at(30, 30)
    QTest.mousePress(ui.canvas, LEFT, NONE, a)
    QTest.mouseMove(ui.canvas, b)
    assert ui.canvas.tool.busy and ui.canvas.tool.preview
    ui.key(Qt.Key.Key_Delete)  # ignored in the middle of a drag
    ui.key(Qt.Key.Key_Escape)
    QTest.mouseRelease(ui.canvas, LEFT, NONE, b)
    assert ui.part("R1").position == (mm(20), mm(20))


def test_routing_refuses_shorts(ui):
    ui.place("R_0805", 20, 20)
    ui.place("R_0805", 30, 20)
    ui.key(Qt.Key.Key_C)
    ui.click(*ui.pad("R1.1"))
    ui.click(*ui.pad("R2.2"))
    ui.click(*ui.pad("R1.2"))
    ui.click(*ui.pad("R2.1"))
    ui.w.actions_["go_around"].trigger()  # off
    ui.key(Qt.Key.Key_X)
    ui.click(*ui.pad("R1.1"))
    ui.click(*ui.pad("R2.2"))  # straight through R1.2 and R2.1
    assert ui.canvas.tool.busy and not ui.board.traces
    assert "would touch" in ui.w.hint.text()
    ui.click(19, 24)
    ui.click(31, 24)
    ui.click(*ui.pad("R2.2"))
    assert not ui.canvas.tool.busy and ui.board.traces
    assert len(ui.state.conn.rats) == 1 and not ui.state.conn.shorts


def test_route_step_back_finish_and_cancel(ui):
    ui.state.set_option(corner_mode=CornerMode.FREE)
    ui.key(Qt.Key.Key_X)
    for point in ((10, 10), (20, 10), (20, 20), (30, 20)):
        ui.click(*point)
    ui.key(Qt.Key.Key_Backspace)
    ui.key(Qt.Key.Key_Return)
    assert [(t.start, t.end) for t in ui.board.traces] == [
        ((mm(10), mm(10)), (mm(20), mm(10))),
        ((mm(20), mm(10)), (mm(20), mm(20))),
    ]
    ui.click(40, 40)
    ui.click(50, 40)
    ui.key(Qt.Key.Key_Escape)
    assert len(ui.board.traces) == 2 and isinstance(ui.canvas.tool, RouteTool)
    # Collinear clicks become one trace, and the whole route is one undo step.
    for x in (40, 45, 50):
        ui.click(x, 40)
    ui.key(Qt.Key.Key_Return)
    assert len(ui.board.traces) == 3
    ui.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert len(ui.board.traces) == 2


def test_route_without_a_net_joins_the_net_it_reaches(ui):
    ui.place("R_0805", 20, 20)
    ui.place("R_0805", 40, 20)
    ui.key(Qt.Key.Key_C)
    ui.click(*ui.pad("R1.2"))
    ui.click(*ui.pad("R2.1"))
    ui.key(Qt.Key.Key_X)
    ui.click(30, 30)
    ui.click(30, 20)
    ui.click(*ui.pad("R2.1"))
    assert ui.board.traces and all(t.net == ui.board.nets[0].id for t in ui.board.traces)


def test_connect_offers_to_merge(ui):
    for i in range(4):
        ui.place("R_0805", 20 + 10 * i, 20)
    ui.key(Qt.Key.Key_C)
    for a, b in (("R1.2", "R2.1"), ("R3.2", "R4.1")):
        ui.click(*ui.pad(a))
        ui.click(*ui.pad(b))
    questions = []
    ui.canvas.ask = lambda _title, text: questions.append(text) or len(questions) > 1
    for expected in (2, 1):
        ui.click(*ui.pad("R1.2"))
        ui.click(*ui.pad("R3.2"))
        assert len(ui.board.nets) == expected
    assert len(questions) == 2


def test_polygon_outline_and_corner_editing(ui):
    ui.key(Qt.Key.Key_P)
    for point in ((10, 10), (60, 10), (60, 40), (30, 40), (10, 30)):
        ui.click(*point)
    ui.click(10, 10)
    assert len(ui.board.outline.points) == 5
    ui.click(45, 10)
    assert ui.state.selection == {"outline"}
    ui.drag((60, 40), (55, 45))
    assert ui.board.outline.corners[2] == (mm(55), mm(45))
    before = ui.board.outline
    ui.drag((55, 45), (5, 5))  # would make the sides cross
    assert ui.board.outline == before and "not a usable" in ui.w.hint.text()


def test_measure_tool(ui):
    ui.key(Qt.Key.Key_M)
    ui.click(10, 10)
    ui.click(13, 14)
    assert ui.canvas.tool.text().startswith("5 mm")
    assert not ui.state.doc.undo_label


def test_via_tool(ui):
    ui.key(Qt.Key.Key_V)
    ui.click(10, 10)
    ui.click(10, 10)
    assert len(ui.board.vias) == 1
    ui.place("MountingHole_M3", 30, 30)
    ui.key(Qt.Key.Key_V)
    ui.click(31, 30)
    assert len(ui.board.vias) == 1


def test_properties_edit_component(ui):
    ui.place("R_0805", 20, 20)
    ui.settle()
    ui.field("Reference", "R7")
    ui.field("Value", "4k7")
    ui.field("X", "1in")
    ui.field("Rotation", "45")
    r = ui.part("R7")
    assert (r.value, r.position, r.rotation) == ("4k7", (mm(25.4), mm(20)), 45)
    ui.field("X", "rubbish")
    assert ui.part("R7") == r and "not a length" in ui.w.hint.text()
    side = ui.w.pcb.properties.findChild(QComboBox, "Side")
    side.setCurrentIndex(1)
    side.activated.emit(1)
    ui.settle()
    assert ui.part("R7").side is Layer.BOTTOM
    ui.state.run("n", {})
    from circuitforge.core import ops

    net, changes = ops.create_net(ui.board, "GND")
    ui.state.run("Net", changes)
    ui.settle()
    combo = ui.w.pcb.properties.findChild(QTableWidget, "Pads").cellWidget(0, 2)
    index = combo.findText("GND")
    combo.setCurrentIndex(index)
    combo.activated.emit(index)
    ui.settle()
    assert ui.part("R7").net_of("1") == net


def test_properties_edit_copper_and_board(ui):
    ui.state.set_option(corner_mode=CornerMode.FREE)
    ui.key(Qt.Key.Key_X)
    for point in ((10, 10), (30, 10), (30, 30)):
        ui.click(*point)
    ui.key(Qt.Key.Key_Return)
    ui.key(Qt.Key.Key_V)
    ui.click(50, 50)
    ui.key(Qt.Key.Key_Escape)
    ui.state.select(t.id for t in ui.board.traces)
    ui.settle()
    ui.field("Width", "0.8")
    assert {t.width for t in ui.board.traces} == {mm(0.8)}
    ui.state.select([ui.board.vias[0].id])
    ui.settle()
    ui.field("Drill", "5")
    assert ui.board.vias[0].drill == mm(0.4) and "smaller" in ui.w.hint.text()
    ui.field("Diameter", "1.2")
    assert ui.board.vias[0].diameter == mm(1.2)
    ui.state.select([])
    ui.settle()
    ui.field("Title", "Test board")
    assert ui.board.info.title == "Test board"


def test_overlapping_objects_can_be_reached_by_clicking_again(ui):
    ui.w.open_example()
    ui.settle()
    x, y = ui.pad("U1.8")
    seen = set()
    for _ in range(6):
        ui.click(x, y)
        seen |= {type(ui.board.objects[k]).__name__ for k in ui.state.selection}
    assert seen == {"Component", "Trace"}


def test_hidden_layers_cannot_be_picked(ui):
    ui.w.open_example()
    ui.settle()
    trace = next(t for t in ui.board.traces if t.layer is Layer.BOTTOM and ui.board.net_name(t.net) == "GND")
    middle = ((trace.start[0] + trace.end[0]) // 2, (trace.start[1] + trace.end[1]) // 2)
    assert any(h.id == trace.id for h in ui.canvas.hits(middle))
    ui.state.set_visible("bottom", False)
    assert not any(h.id == trace.id for h in ui.canvas.hits(middle))


def test_view_navigation(ui):
    ui.w.open_example()
    ui.settle()
    view = ui.canvas.view
    corner = view.to_screen(ui.board.outline.points[0])
    assert ui.canvas.rect().contains(corner.toPoint())
    before = view.key()
    ui.drag((10, 10), (20, 20), button=MIDDLE)
    assert view.key() != before and view.scale == before[0]
    point = view.to_board(corner)
    view.zoom_at(corner, 3)
    assert abs(view.to_board(corner)[0] - point[0]) < 10
    ui.key(Qt.Key.Key_Home)
    assert view.key() == pytest.approx(before)
    assert not ui.state.doc.dirty


def test_canvas_draws_the_layers(ui):
    ui.w.open_example()
    ui.state.select(())
    ui.state.set_visible("text", False)
    ui.settle()

    def color_at(x, y):
        image: QImage = ui.canvas.grab().toImage()
        ratio = image.width() / ui.canvas.width()
        p = ui.at(x, y)
        return image.pixelColor(int(p.x() * ratio), int(p.y() * ratio))

    trace = next(t for t in ui.board.traces if t.layer is Layer.TOP and ui.board.net_name(t.net) == "LED_A")
    x, y = (trace.start[0] + trace.end[0]) / 2e6, (trace.start[1] + trace.end[1]) / 2e6
    shown = color_at(x, y)
    assert shown.red() > shown.blue() + 60
    ui.state.set_visible("top", False)
    hidden = color_at(x, y)
    assert hidden.red() < 80


def test_units_grid_and_width_controls(ui):
    ui.key(Qt.Key.Key_U)
    assert ui.state.units is Unit.MIL
    ui.key(Qt.Key.Key_G)
    assert ui.state.grid == mil(25)
    ui.w.pcb.width_combo.setEditText("0.3mm")
    QTest.keyClick(ui.w.pcb.width_combo.lineEdit(), Qt.Key.Key_Return)
    assert ui.state.trace_width == mm(0.3)
    ui.w.pcb.via_combo.setEditText("0.4 / 0.8")
    QTest.keyClick(ui.w.pcb.via_combo.lineEdit(), Qt.Key.Key_Return)
    assert ui.state.via_size == (mm(0.8), mm(0.4))
    ui.w.pcb.via_combo.setEditText("40/20")
    QTest.keyClick(ui.w.pcb.via_combo.lineEdit(), Qt.Key.Key_Return)
    assert ui.state.via_size == (mil(40), mil(20))
    ui.key(Qt.Key.Key_W)
    assert ui.state.trace_width == mil(12)


def test_typing_in_a_field_does_not_trigger_shortcuts(ui):
    ui.place("R_0805", 20, 20)
    ui.settle()
    ui.w.pcb.library.search.setFocus()
    ui.w.pcb.library.search.clear()
    QTest.keyClicks(ui.w.pcb.library.search, "rfx")
    assert ui.w.pcb.library.search.text() == "rfx"
    assert ui.part("R1").rotation == 0 and isinstance(ui.canvas.tool, SelectTool)


def test_issues_can_be_shown(ui):
    ui.place("R_0805", 20, 20)
    ui.place("R_0805", 40, 20)
    ui.key(Qt.Key.Key_C)
    ui.click(*ui.pad("R1.2"))
    ui.click(*ui.pad("R2.1"))
    issue = next(i for i in ui.state.issues if i.code == "unrouted")
    ui.w.pcb.show_issue(issue)
    assert ui.state.selection == {ui.part("R1").id, ui.part("R2").id}


def test_autosave_and_recovery(ui, app, tmp_path):
    ui.place("R_0805", 20, 20)
    ui.w.autosave()
    assert ui.w.recovery.file.exists()
    other = Driver(tmp_path)
    try:
        assert other.w.recovery.find() == []  # the first window is still running
        ui.w.recovery._lock.unlock()  # what the system does when a process dies
        found = other.w.recovery.find()
        assert len(found) == 1
        other.w.restore(found[0])
        assert other.board.objects == ui.board.objects
        assert other.state.doc.dirty and other.w.recovery.file.exists() and not found[0].file.exists()
        (tmp_path / "recovery" / "bad.recovery").write_text("{", encoding="utf-8")
        assert other.w.recovery.find() == []
    finally:
        other.state.mark_saved()
        other.w.close()
    assert not other.w.recovery.file.exists()


def test_save_as_and_close_prompt(ui, tmp_path, monkeypatch):
    ui.place("R_0805", 20, 20)
    target = tmp_path / "copy"
    monkeypatch.setattr("circuitforge.ui.main_window.QFileDialog.getSaveFileName", lambda *_a, **_k: (str(target), ""))
    answers = [QMessageBox.StandardButton.Cancel, QMessageBox.StandardButton.Save]
    monkeypatch.setattr("circuitforge.ui.main_window.QMessageBox.question", lambda *_a, **_k: answers.pop(0))
    ui.w._projects_folder = lambda: tmp_path
    assert not ui.w.close()
    assert ui.w.isVisible()
    scale = ui.canvas.view.key()
    assert ui.w.confirm_discard()
    assert ui.canvas.view.key() == scale  # saving does not move the view
    saved = project.load(target.with_suffix(".cforge"))
    assert saved.board.objects == ui.board.objects and saved.editor["grid"] == ui.state.grid
    assert not ui.state.doc.dirty and ui.w.recent()[0].name == "copy.cforge"


def test_opening_a_damaged_file_keeps_the_current_project(ui, tmp_path, monkeypatch):
    ui.w.open_example()
    shown = []
    monkeypatch.setattr("circuitforge.ui.main_window.QMessageBox.warning", lambda *a: shown.append(a[-1]))
    bad = tmp_path / "bad.cforge"
    bad.write_text("{}", encoding="utf-8")
    assert not ui.w.open_path(bad)
    assert shown and len(ui.board.components) == 13


def test_odd_editor_preferences_are_ignored(ui):
    from circuitforge.core.project import Project

    ui.state.open_project(Project(editor={"grid": "x", "units": 3, "via_drill": mm(9), "trace_width": -1}), None, "x")
    assert (ui.state.grid, ui.state.units, ui.state.via_size[1]) == (mm(0.5), Unit.MM, mm(0.4))


def test_every_tool_and_menu_action_runs(ui, monkeypatch):
    # These wait for the user; other tests operate them.
    monkeypatch.setattr("circuitforge.ui.sheet_workspace.UpdateDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.board_workspace.DesignRulesDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.board_workspace.CopperLayersDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.board_workspace.BoardShapeDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.board_workspace.FitBoardDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.board_workspace.PlacementsDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.board_workspace.TextDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.main_window.ExportDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.main_window.QFileDialog.getSaveFileName", lambda *_a: ("", ""))
    monkeypatch.setattr(ui.w.sheet.canvas, "ask_text", lambda *_a: None)
    monkeypatch.setattr(ui.w.sheet.canvas, "ask", lambda *_a: False)
    monkeypatch.setattr("circuitforge.ui.main_window.QFileDialog.getExistingDirectory", lambda *_a: "")
    monkeypatch.setattr("circuitforge.ui.fab_view.QFileDialog.getOpenFileNames", lambda *_a: ([], ""))
    monkeypatch.setattr("circuitforge.ui.fixing.ProposalDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.assistant.AISettingsDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.drafter.SourceDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.assistant.NotesDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.assistant.ChatsDialog.exec", lambda _d: 0)
    monkeypatch.setattr("circuitforge.ui.board_workspace.QFileDialog.getSaveFileName", lambda *_a: ("", ""))
    ui.w.open_example()
    ui.settle()
    for key in TOOLS:
        ui.w.pcb.use_tool(key)
        ui.click(20, 20)
        ui.canvas.grab()
        ui.canvas.escape()
    skip = {"new", "open", "save", "save_as", "quit", "new_net", "guide", "shortcuts", "about", "example"}
    skip.add("import")
    ui.w.pcb.use_tool("select")
    for name, action in ui.w.actions_.items():
        if name not in skip:
            ui.w.show_workspace("pcb")  # some actions belong to the schematic and show it
            ui.state.select([ui.board.components[0].id] if ui.board.components else [])
            action.trigger()
            ui.settle()
            while ui.w.fixer.busy:  # its preview has to open here, not during a later action
                ui.settle()
            ui.canvas.grab()


def test_theme_switch(ui):
    ui.w.set_theme("light")
    ui.canvas.grab()
    assert ui.w.colors.theme.name == "light"
    ui.w.set_theme("dark")


def test_dialogs(ui, tmp_path):
    dialog = NewProjectDialog(tmp_path, Unit.MM)
    dialog.name.setText("Amp")
    dialog.board_width.setText("50")
    assert dialog.path == tmp_path / "Amp" / "Amp.cforge" and dialog.size_nm == (mm(50), mm(60))
    ok = dialog.buttons.button(dialog.buttons.StandardButton.Ok)
    assert ok.isEnabled()
    dialog.board_width.setText("wide")
    assert not ok.isEnabled()
    assert name_problem("a/b") and name_problem("CON") and name_problem(" ") and not name_problem("لوحة 1")
    StartDialog([tmp_path / "x.cforge"]).grab()
    GuideDialog().grab()
    assert "Route" in guide_text() or "route" in guide_text()


def test_routing_on_the_wrong_side_of_a_pad_explains_itself(ui):
    ui.place("R_0805", 20, 20)
    ui.place("R_0805", 40, 20)
    ui.key(Qt.Key.Key_C)
    ui.click(*ui.pad("R1.2"))
    ui.click(*ui.pad("R2.1"))
    ui.key(Qt.Key.Key_X)
    ui.click(*ui.pad("R1.2"))
    ui.hover(25, 20)
    ui.key(Qt.Key.Key_V)
    ui.click(*ui.pad("R2.1"))
    assert ui.canvas.tool.busy and "Press V" in ui.w.hint.text()
    ui.key(Qt.Key.Key_V)
    ui.key(Qt.Key.Key_Return)
    assert not ui.state.conn.rats


def test_nothing_happens_after_the_window_is_closed(ui, tmp_path):
    """A check that was postponed by the last edit must not reach a window that is gone."""
    second = Driver(tmp_path / "second")
    second.w.open_example()
    second.settle()
    second.state.run("Delete", {second.state.board.traces[0].id: None})
    second.state.sheet.select({second.state.sheet.design.parts[0].id})
    second.state.mark_saved()
    second.w.close()
    second.w.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    for _ in range(4):
        QApplication.processEvents()
