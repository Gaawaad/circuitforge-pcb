"""Copper zones and printed names in the real window."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox
from test_ui import Driver, app, ui  # noqa: F401

from circuitforge.core.model import Islands, LabelPlace, Layer, PadConnection
from circuitforge.core.units import mm
from circuitforge.ui.tools import SelectTool, ZoneTool

K = Qt.Key


def pick(ui: Driver, name: str, text: str) -> None:  # noqa: F811
    combo = ui.w.pcb.properties.findChild(QComboBox, name)
    assert combo is not None, name
    index = combo.findText(text)
    assert index >= 0, text
    combo.setCurrentIndex(index)
    combo.activated.emit(index)
    ui.settle()


def start(ui: Driver) -> str:  # noqa: F811
    """The example board with its connections to ground taken away."""
    ui.w.open_example()
    ui.settle()
    gnd = ui.board.net_by_name("GND").id
    ui.state.select([o.id for o in (*ui.board.traces, *ui.board.vias, *ui.board.zones) if o.net == gnd])
    ui.key(K.Key_Delete)
    assert ui.state.conn.rats
    return gnd


def empty_spot(ui: Driver) -> tuple[float, float]:  # noqa: F811
    """A place, in millimetres, where there is nothing but the filling of a zone."""
    box = ui.board.bbox(["outline"])
    for x in range(box[0] + mm(1), box[2], mm(1.27)):
        for y in range(box[1] + mm(1), box[3], mm(1.27)):
            point = ui.canvas.snap_point((x, y))
            hits = ui.canvas.hits(point)
            near_edge = any(abs(point[i] - b) < mm(1.5) for i in (0, 1) for b in (box[i], box[i + 2]))
            if not near_edge and [h.id for h in hits] == [ui.board.zones[0].id]:
                return point[0] / 1e6, point[1] / 1e6
    raise AssertionError("no empty spot")


def test_drawing_a_zone_connects_ground(ui):  # noqa: F811
    gnd = start(ui)
    ui.w.pcb.set_layer(Layer.BOTTOM)
    x0, y0, x1, y1 = (v / 1e6 for v in ui.board.bbox(["outline"]))
    before = len(ui.state.conn.rats)
    ui.w.actions_["tool_zone"].trigger()
    assert isinstance(ui.canvas.tool, ZoneTool)
    for corner in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)):
        ui.click(*corner)
    ui.key(K.Key_Return)
    assert isinstance(ui.canvas.tool, SelectTool)
    (zone,) = ui.board.zones
    assert zone.net == gnd and zone.layer is Layer.BOTTOM and ui.state.selection == {zone.id}
    left = len(ui.state.conn.rats)
    assert ui.state.fills[zone.id].pieces and left < before
    ui.canvas.grab()

    pick(ui, "Pads", "Solid")
    pick(ui, "Isolated parts", "Keep")
    ui.field("Clearance", "0.5 mm")
    ui.field("Priority", "2")
    (zone,) = ui.board.zones
    assert (zone.connection, zone.islands, zone.clearance, zone.priority) == (
        PadConnection.SOLID,
        Islands.KEEP,
        mm(0.5),
        2,
    )
    ui.field("Priority", "many")
    assert ui.board.zones == [zone]
    # Surface-mount pads are on the other side, so they need a zone there.
    ui.w.pcb.set_layer(Layer.TOP)
    ui.w.actions_["board_zone"].trigger()
    ui.settle()
    assert not ui.state.conn.rats


def test_covering_the_board_and_editing_corners(ui):  # noqa: F811
    start(ui)
    ui.w.actions_["board_zone"].trigger()
    ui.settle()
    (zone,) = ui.board.zones
    assert zone.points == ui.board.outline.points
    x, y = (v / 1e6 for v in zone.points[0])
    ui.drag((x, y), (x + 2.54, y + 5.08))
    assert ui.board.zones[0].points[0] == (mm(x + 2.54), mm(y + 5.08))
    assert ui.board.outline.points[0] == (mm(x), mm(y))
    ui.key(K.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert ui.board.zones == [zone]
    ui.key(K.Key_Delete)
    assert not ui.board.zones and ui.board.outline


def test_a_zone_does_not_get_in_the_way(ui):  # noqa: F811
    gnd = start(ui)
    ui.w.actions_["board_zone"].trigger()
    ui.settle()
    (zone,) = ui.board.zones
    ui.key(K.Key_Escape)
    ui.state.select(())
    # Clicking the fill selects it, but dragging across it selects the parts on it.
    _, _, x1, y1 = (v / 1e6 for v in ui.board.bbox(["outline"]))
    spot = empty_spot(ui)
    ui.click(*spot)
    assert ui.state.selection == {zone.id}
    ui.state.select(())
    ui.drag(spot, (x1 + 5, y1 + 5))
    assert zone.id not in ui.state.selection and len(ui.state.selection) > 3
    assert ui.board.zones == [zone]
    # A via in the filled area takes the net of the zone.
    ui.state.select(())
    ui.w.pcb.use_tool("via")
    ui.click(*spot)
    assert [v.net for v in ui.board.vias].count(gnd) == 1


def test_zones_can_be_hidden(ui):  # noqa: F811
    start(ui)
    ui.w.actions_["board_zone"].trigger()
    ui.settle()
    ui.state.select(())
    spot = empty_spot(ui)
    ui.state.set_visible("zones", False)
    ui.click(*spot)
    assert not ui.state.selection


def test_the_printed_name_can_be_moved(ui):  # noqa: F811
    ui.w.open_example()
    ui.state.select([ui.part("R1").id])
    ui.settle()
    pick(ui, "Printed name", "Right")
    assert ui.part("R1").label is LabelPlace.RIGHT
    ui.canvas.grab()
