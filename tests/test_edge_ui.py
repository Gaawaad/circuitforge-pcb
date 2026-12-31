"""Drawing and changing the board edge with the mouse, the panel and the dialog."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog, QMenu
from test_ui import RIGHT, SHIFT, app, ui  # noqa: F401

from circuitforge.core import ops
from circuitforge.core.units import mm
from circuitforge.ui.board_image import board_image
from circuitforge.ui.board_workspace import EDGE_TOOLS
from circuitforge.ui.dialogs import BoardShapeDialog
from circuitforge.ui.render import handles
from circuitforge.ui.view3d import board_body


@pytest.fixture
def pcb(ui):  # noqa: F811
    ui.state.run("board", ops.set_outline(ops.rectangle((mm(10), mm(10)), (mm(60), mm(40)))))
    ui.w.actions_["fit"].trigger()
    ui.settle()
    return ui


def place(ui, kind, index, key="outline"):  # noqa: F811
    """Where a handle is, in millimetres."""
    (at,) = [h.at for h in handles(ui.board.objects[key], ui.canvas.view) if (h.kind, h.index) == (kind, index)]
    x, y = ui.canvas.view.to_board(at)
    return x / 1e6, y / 1e6


def test_dragging_sides_and_rounding_corners(pcb):
    pcb.click(30, 10)
    assert pcb.state.selection == {"outline"}
    pcb.drag(place(pcb, "side", 1), (70, 20))
    assert pcb.board.bbox(["outline"]) == (mm(10), mm(10), mm(70), mm(40))
    x, y = place(pcb, "round", 0)
    pcb.drag((x, y), (x + 4, y + 4))
    radii = pcb.board.outline.radii
    assert len(set(radii)) == 1 and radii[0] >= mm(2)
    x, y = place(pcb, "round", 0)
    pcb.drag((x, y), (x + 2, y + 2), SHIFT)
    assert pcb.board.outline.radii[0] > radii[0] and pcb.board.outline.radii[1:] == radii[1:]
    x, y = place(pcb, "round", 0)
    pcb.drag((x, y), (x + 40, y + 40))
    assert max(pcb.board.outline.radii) <= mm(15)  # no more than there is room for
    pcb.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert pcb.board.outline.radii[1:] == radii[1:]


def test_drawing_cutouts(pcb):
    pcb.w.pcb.use_tool("cutout_rect")
    pcb.drag((20, 20), (25, 24))
    (first,) = pcb.board.cutouts
    assert pcb.state.selection == {first.id} and pcb.board.bbox([first.id]) == (mm(20), mm(20), mm(25), mm(24))
    pcb.w.pcb.use_tool("cutout_circle")
    pcb.click(35, 25)
    pcb.click(38, 25)
    pcb.w.pcb.use_tool("cutout_slot")
    for at in ((45, 20), (45, 30), (46, 25)):
        pcb.click(*at)
    pcb.w.pcb.use_tool("cutout_polygon")
    for at in ((20, 30), (26, 30), (23, 35)):
        pcb.click(*at)
    pcb.key(Qt.Key.Key_Return)
    _, disc, slot, corner = pcb.board.cutouts
    assert disc.is_circle and pcb.board.bbox([disc.id]) == (mm(32), mm(22), mm(38), mm(28))
    assert pcb.board.bbox([slot.id]) == (mm(44), mm(19), mm(46), mm(31)) and len(corner.corners) == 3
    assert not {i.code for i in pcb.state.drc.issues} & {"cutout-invalid"}
    assert pcb.canvas.grab().toImage().width() > 100


def test_moving_and_changing_a_cutout(pcb):
    key, change = ops.add_cutout(ops.rectangle((mm(20), mm(20)), (mm(30), mm(30))))
    pcb.state.run("cut", change)
    pcb.settle()
    pcb.drag((23, 23), (28, 23))  # its inside takes it along at once
    assert pcb.board.bbox([key])[0] == mm(25)
    pcb.field("Middle X", "35")
    pcb.field("Width", "6")
    pcb.field("Corner radius", "1")
    assert pcb.board.bbox([key]) == (mm(30), mm(20), mm(36), mm(30))
    assert pcb.board.objects[key].radii == (mm(1),) * 4
    pcb.key(Qt.Key.Key_Delete)
    assert not pcb.board.cutouts


def test_the_round_board(pcb):
    pcb.w.pcb.use_tool("outline_circle")
    pcb.click(35, 25)
    pcb.click(45, 25)
    assert pcb.board.outline.is_circle and pcb.state.selection == {"outline"}
    pcb.drag(place(pcb, "side", 1), (47, 25))
    assert pcb.board.bbox(["outline"]) == (mm(23), mm(13), mm(47), mm(37))
    pcb.field("Diameter", "30")
    assert pcb.board.outline.is_circle and pcb.board.bbox(["outline"])[2] == mm(53)


def test_the_right_click_menu(pcb, monkeypatch):
    from circuitforge.ui import board_workspace

    wanted = ["Round this corner…"]

    class Menu(QMenu):
        def exec(self, _at):
            for action in self.actions():
                if action.text() == wanted[0]:
                    action.trigger()

    monkeypatch.setattr(board_workspace, "QMenu", Menu)
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("3", True))
    pcb.click(30, 10)
    for wanted[0], expected in (
        ("Round this corner…", (mm(3), 0, 0, 0)),
        ("Round all corners…", (mm(3),) * 4),
        ("Make all corners sharp", ()),
    ):
        _right(pcb, 10, 10)
        assert pcb.board.outline.radii == expected
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("wide", True))
    wanted[0] = "Round all corners…"
    _right(pcb, 10, 10)
    assert pcb.board.outline.radii == () and "wide" in pcb.w.hint.text()


def _right(ui, x, y):  # noqa: F811
    from PySide6.QtTest import QTest

    ui.hover(x, y)
    QTest.mouseClick(ui.canvas, RIGHT, Qt.KeyboardModifier.NoModifier, ui.at(x, y))
    ui.settle()


def test_the_dialog(pcb):
    dialog = BoardShapeDialog(pcb.state)
    dialog.radius.setText("4")
    assert pcb.state.run("shape", dialog.changes)
    assert pcb.board.outline.radii == (mm(4),) * 4 and pcb.board.bbox(["outline"])[0] == mm(10)
    dialog.radius.setText("99")
    assert "at most 15" in dialog.note.text()
    dialog.kind.setCurrentIndex(1)
    dialog.width_.setText("20")
    assert not dialog.note.text() and dialog.form.labelForField(dialog.width_).text() == "Diameter"
    pcb.state.run("shape", dialog.changes)
    assert pcb.board.outline.is_circle
    assert not dialog.around.isEnabled()
    pcb.place("R_0805", 30, 30)
    dialog = BoardShapeDialog(pcb.state)
    dialog.fit_parts()
    pcb.state.run("shape", dialog.changes)
    x0, _, x1, _ = pcb.board.bbox(["outline"])
    assert x0 < mm(25) and x1 > mm(35)


def test_pictures_show_no_board_in_a_cutout(pcb):
    pcb.state.run("cut", ops.add_cutout(ops.rectangle((mm(20), mm(20)), (mm(30), mm(30))))[1])
    image = board_image(pcb.board, type(pcb.state.active_layer).TOP, pcb.board.bbox(["outline"]))
    scale = image.width() / 50
    assert image.pixelColor(round(15 * scale), round(15 * scale)).alpha() == 0
    assert image.pixelColor(round(5 * scale), round(5 * scale)).alpha() == 255
    with_hole = len(board_body(pcb.board, 1.6))
    pcb.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert with_hole == len(board_body(pcb.board, 1.6)) + 8


def test_every_edge_tool_has_a_button(pcb):
    for key in EDGE_TOOLS:
        pcb.w.actions_[f"tool_{key}"].trigger()
        assert pcb.canvas.tool.name == key
        assert pcb.w.actions_[f"tool_{key}"].isChecked() and not pcb.w.actions_[f"tool_{key}"].icon().isNull()
