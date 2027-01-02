"""Inner copper layers in the window: the dialog, the lists, routing, the filter and what is shown."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog
from test_drc import IN1, IN2
from test_ui import app, ui  # noqa: F401

from circuitforge.core import ops
from circuitforge.core.model import SIDES, STACK_ID, Layer, LayerStack, Trace, Zone
from circuitforge.core.project import Project
from circuitforge.ui.layers_dialog import NAME, CopperLayersDialog
from circuitforge.ui.selection_filter import INNER_ONLY

TOP, BOTTOM = SIDES
SHIFT = Qt.KeyboardModifier.ShiftModifier


@pytest.fixture
def four(ui):  # noqa: F811
    """The example board with four layers. The first inner one is a ground plane."""
    ui.w.open_example()
    ui.w.show_workspace("pcb")
    ui.state.run("Layers", {STACK_ID: LayerStack(("GND", ""))})
    ui.state.set_option(active_layer=IN1, active_net=ui.board.net_by_name("GND").id)
    ui.w.pcb.cover_board()
    ui.state.set_option(active_layer=TOP)
    ui.settle()
    return ui


def texts(combo):
    return [combo.itemText(i) for i in range(combo.count())]


def test_the_dialog_changes_the_layers(ui, monkeypatch):  # noqa: F811
    ui.w.open_example()
    ui.settle()

    def add(dialog):
        dialog.count.picked.emit(4)
        dialog.table.item(1, NAME).setText(" Ground ")
        assert dialog.table.rowCount() == 4 and dialog.warning.isHidden()
        assert not dialog.table.item(0, NAME).flags() & Qt.ItemFlag.ItemIsEditable
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(CopperLayersDialog, "exec", add)
    ui.w.actions_["copper_layers"].trigger()
    ui.settle()
    assert ui.board.stack.inner == ("Ground", "")
    assert texts(ui.w.pcb.layer_combo) == ["Top copper", "Inner copper 1 (Ground)", "Inner copper 2", "Bottom copper"]
    assert list(ui.w.pcb.layers.items)[:5] == ["top", "in1", "in2", "bottom", "zones"]
    ui.w.actions_["undo"].trigger()
    ui.settle()
    assert ui.board.layers == SIDES and texts(ui.w.pcb.layer_combo) == ["Top copper", "Bottom copper"]
    assert "in1" not in ui.w.pcb.layers.items


def test_the_dialog_warns_before_copper_goes(four):
    four.state.run("Trace", {"trc_x": Trace("trc_x", IN2, (0, 0), (10**6, 0), 250_000, None)})
    dialog = CopperLayersDialog(four.state)
    dialog.table.selectRow(1)
    dialog.move_layer(1)  # the plane goes below the traces
    assert dialog.layers() == [(IN2, ""), (IN1, "GND")]
    assert not dialog.down.isEnabled() and dialog.up.isEnabled()
    dialog.set_count(6)
    dialog.set_count(4)  # takes the empty ones away again
    assert dialog.layers() == [(IN2, ""), (IN1, "GND")] and dialog.warning.isHidden()
    dialog.set_count(2)
    assert "Inner copper 1 (GND)" in dialog.warning.text() and "1 trace" in dialog.warning.text()
    assert not dialog.warning.isHidden()


def test_routing_through_a_via_to_a_chosen_layer(four):
    ui = four  # noqa: F811
    ui.w.pcb.use_tool("route")
    net = ui.board.net_by_name("GND").id
    ui.state.set_option(active_net=None)
    before = set(ui.board.objects)
    x0, y0, _, _ = (v / 1e6 for v in ui.board.bbox(["outline"]))
    ui.click(x0 + 2, y0 + 1)
    ui.hover(x0 + 4, y0 + 1)
    ui.w.pcb.set_layer(IN2)  # as the list in the toolbar does
    assert ui.state.active_layer is IN2 and ui.canvas.tool.busy
    ui.hover(x0 + 7, y0 + 1)
    ui.key(Qt.Key.Key_V)  # back to the layer before
    assert ui.state.active_layer is TOP
    ui.click(x0 + 9, y0 + 1)
    ui.key(Qt.Key.Key_Return)
    new = [ui.board.objects[k] for k in set(ui.board.objects) - before]
    assert sorted(o.layer for o in new if isinstance(o, Trace)) == sorted([TOP, IN2, TOP])
    assert len(new) == 5 and net


def test_keys_walk_through_the_layers(four):
    seen = []
    for _ in range(4):
        four.key(Qt.Key.Key_PageDown, SHIFT)
        seen.append(four.state.active_layer)
    assert seen == [IN1, IN2, BOTTOM, BOTTOM]
    four.key(Qt.Key.Key_PageUp, SHIFT)
    assert four.state.active_layer is IN2
    four.state.run("Two layers", lambda: ops.set_layers(four.board, []))
    four.settle()
    assert four.state.active_layer is TOP and four.state.other_layer is BOTTOM


def test_inner_copper_is_drawn_and_can_stand_alone(four):
    four.canvas.zoom_fit()
    panel = four.w.pcb.layers

    def picture():
        four.settle()
        return four.canvas.grab().toImage()

    everything = picture()
    panel.items["in1"].setCheckState(0, Qt.CheckState.Unchecked)
    assert not four.state.visible["in1"] and picture() != everything
    panel._show_alone(IN1)
    assert [x for x in four.board.layers if four.state.visible[x.value]] == [IN1] and four.state.active_layer is IN1
    alone = picture()
    colors = {panel.palette_.layer(layer.value).name() for layer in Layer if layer.number < 9}
    assert len(colors) == 10 and alone != everything
    four.state.show_copper(four.board.layers)
    assert picture() != alone


def test_the_filter_knows_inner_layers(four):
    pcb = four.w.pcb
    assert INNER_ONLY in texts(pcb.filter_combo) and four.w.actions_["select_inner"].isVisible()
    pcb.filter_combo.activated.emit(pcb.filter_combo.findText(INNER_ONLY))
    pcb.select_all()
    assert {type(o) for o in four.state.selected((Trace, Zone))} == {Zone} and len(four.state.selection) == 1
    four.state.open_project(Project(), None, "Empty")
    four.settle()
    assert INNER_ONLY not in texts(pcb.filter_combo) and four.state.filter.name == "Everything"
    assert not four.w.actions_["select_inner"].isVisible()


def test_properties_and_drawings(four, tmp_path):
    from datetime import UTC, datetime

    from circuitforge.ui.documents import fabrication_pdf
    from circuitforge.ui.widgets import ChoiceCombo

    zone = next(z for z in four.board.zones if z.layer is IN1)
    four.state.select([zone.id])
    four.settle()
    combo = four.w.pcb.properties.findChild(ChoiceCombo, "Layer")
    assert combo.currentText() == "Inner copper 1 (GND)"
    combo.activated.emit(2)
    four.settle()
    assert four.board.objects[zone.id].layer is IN2
    assert fabrication_pdf(four.state.project, "demo", datetime(2026, 1, 2, tzinfo=UTC)).startswith(b"%PDF")


def test_the_other_layers_can_be_dimmed(four):
    four.canvas.zoom_fit()
    board, action, box = four.board, four.w.actions_["focus_layer"], four.w.pcb.layers.focus
    trace = next(t for t in board.traces if t.layer is TOP)
    middle = tuple((a + b) // 2 for a, b in zip(trace.start, trace.end, strict=True))

    def color():
        four.settle()
        at = four.canvas.view.to_screen(middle).toPoint()
        return four.canvas.grab().toImage().pixelColor(at * four.canvas.devicePixelRatioF())

    clear = color()
    action.trigger()
    assert (
        four.state.focus_layer and box.isChecked() and abs(color().red() - clear.red()) < 15
    )  # it is on the layer that is worked on
    four.state.set_option(active_layer=BOTTOM)
    faint = color()
    assert faint.red() < clear.red() - 40  # still there behind the others, but not in the way
    assert four.state.visible["top"]
    box.click()
    assert not four.state.focus_layer and not action.isChecked() and color().red() > faint.red() + 20
