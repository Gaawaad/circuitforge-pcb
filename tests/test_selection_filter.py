"""The selection filter of the PCB, with the mouse, Select all, the keyboard and the assistant."""

from __future__ import annotations

import sys
from collections import Counter

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QToolBar
from test_ui import SHIFT, app, ui  # noqa: F401

from circuitforge.core import ops
from circuitforge.core.model import SIDES, STACK_ID, Component, Cutout, Layer, LayerStack, Trace, Via, Zone
from circuitforge.core.units import mm
from circuitforge.ui.selection_filter import EVERYTHING, KINDS, NOTHING, PRESETS, SelectionFilter


@pytest.fixture
def pcb(ui):  # noqa: F811
    """The example board covered with zones on both sides and a part on the bottom."""
    ui.w.open_example()
    ui.w.show_workspace("pcb")
    ui.state.set_option(active_layer=Layer.TOP)
    ui.w.pcb.cover_board()
    ui.state.set_option(active_layer=Layer.BOTTOM)
    ui.w.pcb.cover_board()
    ui.state.run("Flip", lambda: ops.flip(ui.board, [ui.board.components[0].id]))
    ui.state.select(())
    ui.settle()
    ui.canvas.zoom_fit()
    assert {t.layer for t in ui.board.traces} == set(SIDES) and ui.board.vias
    return ui


def choose(ui, name):  # noqa: F811
    """Pick an entry of the list in the toolbar."""
    combo = ui.w.pcb.filter_combo
    combo.activated.emit(combo.findText(name))
    ui.settle()


def switch(ui, key):  # noqa: F811
    ui.w.actions_[f"select_{key}"].trigger()
    ui.settle()


def chosen(ui):  # noqa: F811
    return [ui.board.objects[k] for k in ui.state.selection]


def kinds(ui):  # noqa: F811
    return Counter(type(o) for o in chosen(ui))


def test_select_all_takes_what_the_filter_allows(pcb):
    board = pcb.board
    for name, expected in {
        "Everything": [*board.components, *board.traces, *board.vias, *board.zones],
        "Components only": board.components,
        "Traces only": board.traces,
        "Vias only": board.vias,
        "Zones only": board.zones,
        "Top copper only": [o for o in (*board.traces, *board.zones) if o.layer is Layer.TOP],
        "Bottom copper only": [o for o in (*board.traces, *board.zones) if o.layer is Layer.BOTTOM],
    }.items():
        choose(pcb, name)
        pcb.key(Qt.Key.Key_Escape)
        assert not pcb.state.selection
        pcb.key(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
        assert expected and pcb.state.selection == {o.id for o in expected}, name


def test_a_selection_is_narrowed_and_can_be_changed_again(pcb):
    pcb.w.pcb.select_all()
    everything = set(pcb.state.selection)
    choose(pcb, "Traces only")
    assert kinds(pcb) == {Trace: len(pcb.board.traces)}
    assert f"{len(pcb.board.traces)} of {len(everything)} selected" in pcb.w.hint.text()
    choose(pcb, "Components only")
    assert kinds(pcb) == {Component: len(pcb.board.components)}
    choose(pcb, "Everything")
    assert pcb.state.selection == everything


def test_nothing_comes_back_after_deselecting_or_deleting(pcb):
    pcb.w.pcb.select_all()
    choose(pcb, "Traces only")
    pcb.key(Qt.Key.Key_Delete)
    assert not pcb.board.traces and pcb.board.vias and pcb.board.components
    choose(pcb, "Everything")
    assert not pcb.state.selection
    pcb.w.pcb.select_all()
    choose(pcb, "Traces only")  # there are none any more
    assert not pcb.state.selection
    pcb.key(Qt.Key.Key_Escape)
    choose(pcb, "Everything")
    assert not pcb.state.selection


def test_kinds_and_sides_are_switched_one_by_one(pcb):
    for key in ("components", "zones", "vias", "bottom"):
        switch(pcb, key)
    assert pcb.state.filter == SelectionFilter(components=False, zones=False, vias=False, bottom=False)
    assert pcb.w.pcb.filter_combo.currentIndex() == -1
    pcb.w.pcb.select_all()
    assert pcb.state.selection == {t.id for t in pcb.board.traces if t.layer is Layer.TOP}
    choose(pcb, "Everything")
    assert all(pcb.w.actions_[f"select_{key}"].isChecked() for key in (*KINDS, "top", "inner", "bottom"))


def test_a_selection_box_and_clicks_obey_the_filter(pcb):
    x0, y0, x1, y1 = (v / 1e6 for v in pcb.board.bbox(["outline"]))
    choose(pcb, "Vias only")
    pcb.drag((x0 - 1, y0 - 1), (x1 + 1, y1 + 1))
    assert kinds(pcb) == {Via: len(pcb.board.vias)}
    part = pcb.board.components[1]
    pad = pcb.pad(next(p.label for p in pcb.board.pads(part)))
    before = pcb.board.objects.copy()
    pcb.click(*pad)
    assert not pcb.state.selection and "Vias only" in pcb.w.hint.text()
    pcb.drag(pad, (pad[0] + 5, pad[1]))  # starts a box instead of moving the part
    assert pcb.board.objects == before
    choose(pcb, "Components only")
    pcb.click(*pad)
    assert chosen(pcb) == [part]
    pcb.click(*pad)  # does not step to the zone beneath
    pcb.click(*pad)
    assert chosen(pcb) == [part]


def test_a_box_with_shift_adds_to_the_selection(pcb):
    x0, y0, x1, y1 = (v / 1e6 for v in pcb.board.bbox(["outline"]))
    part = pcb.board.components[1]
    pcb.state.select([part.id])
    pcb.state.set_filter(SelectionFilter(components=False, vias=False, zones=False))
    pcb.state.select([part.id])  # chosen in a list, which the filter leaves alone
    pcb.drag((x0 - 1, y0 - 1), (x1 + 1, y1 + 1), SHIFT)
    assert kinds(pcb) == {Component: 1, Trace: len(pcb.board.traces)}


def test_whole_net_and_delete_with_a_side(pcb):
    net = next(v.net for v in pcb.board.vias if v.net)
    choose(pcb, "Bottom copper only")
    pcb.state.set_option(active_net=net)
    pcb.w.pcb.select_net()
    expected = {t.id for t in pcb.board.traces if t.net == net and t.layer is Layer.BOTTOM}
    assert expected and pcb.state.selection == expected
    top = [t for t in pcb.board.traces if t.layer is Layer.TOP]
    pcb.w.pcb.select_all()
    pcb.key(Qt.Key.Key_Delete)
    assert pcb.board.traces == top and pcb.board.vias and all(z.layer is Layer.TOP for z in pcb.board.zones)


def test_the_assistant_sees_the_filtered_selection(pcb):
    pcb.w.pcb.select_all()
    choose(pcb, "Zones only")
    assert pcb.w.assistant.design().selected_objects == {z.id for z in pcb.board.zones}
    assert kinds(pcb) == {Zone: len(pcb.board.zones)}


def test_the_filter_rests_in_the_schematic(pcb):
    bar = next(b for b in pcb.w.pcb.bars if b.objectName() == "toolbar_filter")
    assert not bar.isHidden()
    pcb.w.show_workspace("schematic")
    assert bar.isHidden() and not pcb.w.actions_["select_traces"].isEnabled()


def test_names():
    assert [f.name for f in PRESETS.values()] == list(PRESETS)
    assert EVERYTHING.switched("vias", False).switched("bottom", False).name == (
        "Components, Traces, Zones, Texts, Edges (top and inner)"
    )
    assert SelectionFilter(*[False] * 9).name == "Nothing"


def press(ui, key):  # noqa: F811
    ui.w.actions_[key].trigger()
    ui.settle()


def ctrl_click(ui, key):  # noqa: F811
    """On a button of the bar below the board."""
    button = ui.w.findChild(QToolBar, "toolbar_filter").widgetForAction(ui.w.actions_[f"select_{key}"])
    QTest.mouseClick(button, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.ControlModifier)
    ui.settle()


def test_all_off_then_only_what_is_wanted(pcb):
    pcb.w.pcb.select_all()
    everything = set(pcb.state.selection)
    press(pcb, "filter_off")
    assert pcb.state.filter == NOTHING and not pcb.state.selection
    assert pcb.w.pcb.filter_combo.placeholderText() == "Nothing"
    switch(pcb, "traces")
    switch(pcb, "vias")
    assert kinds(pcb) == {Trace: len(pcb.board.traces), Via: len(pcb.board.vias)}
    press(pcb, "filter_on")
    assert pcb.state.filter == EVERYTHING and pcb.state.selection == everything


def test_ctrl_click_chooses_one_kind_or_side_and_all_again(pcb):
    ctrl_click(pcb, "traces")
    assert pcb.state.filter == PRESETS["Traces only"]
    ctrl_click(pcb, "bottom")
    pcb.w.pcb.select_all()
    assert pcb.state.selection == {t.id for t in pcb.board.traces if t.layer is Layer.BOTTOM}
    ctrl_click(pcb, "bottom")
    ctrl_click(pcb, "traces")
    assert pcb.state.filter == EVERYTHING


def test_unselect_all_and_invert(pcb):
    part = pcb.board.components[0]
    press(pcb, "select_all")
    everything = set(pcb.state.selection)
    pcb.key(Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier | SHIFT)
    assert not pcb.state.selection
    press(pcb, "filter_on")
    assert not pcb.state.selection
    pcb.state.select([part.id])
    press(pcb, "invert")
    assert pcb.state.selection == everything - {part.id}
    choose(pcb, "Components only")
    press(pcb, "invert")
    assert chosen(pcb) == [part]
    pcb.w.show_workspace("schematic")
    press(pcb, "select_all")
    press(pcb, "invert")
    assert not pcb.state.sheet.selection
    press(pcb, "invert")
    assert pcb.state.sheet.selection
    press(pcb, "select_none")
    assert not pcb.state.sheet.selection


def test_similar_objects(pcb):
    trace = pcb.board.traces[0]
    pcb.state.select([trace.id])
    press(pcb, "select_similar")
    same = {t.id for t in pcb.board.traces if (t.layer, t.width) == (trace.layer, trace.width)}
    assert len(same) > 1 and pcb.state.selection == same
    hole = pcb.part("H1")
    pcb.state.select([hole.id])
    press(pcb, "select_similar")
    assert {c.ref for c in chosen(pcb)} == {"H1", "H2", "H3", "H4"}
    pcb.state.select([])
    assert not pcb.w.actions_["select_similar"].isEnabled()


def test_one_layer_of_a_board_with_many(pcb):
    bar = pcb.w.pcb
    assert not bar._filter_layer_action.isVisible()
    # Without a display, Windows has no fonts and draws every letter as a wide box.
    if sys.platform != "win32":
        assert pcb.w.findChild(QToolBar, "toolbar_filter").sizeHint().width() < 1366  # a small screen
    pcb.state.run("Layers", {STACK_ID: LayerStack(("GND", ""))})
    pcb.settle()
    assert bar._filter_layer_action.isVisible()
    trace = pcb.board.traces[0]
    pcb.state.run("Move", ops.set_trace_layer(pcb.board, [trace.id], Layer.IN2))
    pcb.settle()
    bar.filter_layer.activated.emit(bar.filter_layer.findText(pcb.board.layer_name(Layer.IN2)))
    press(pcb, "select_all")
    assert chosen(pcb) == [pcb.board.objects[trace.id]]
    assert pcb.state.filter.name == "Everything on inner copper 2"
    switch(pcb, "traces")
    assert not pcb.state.selection and pcb.state.filter.layer is Layer.IN2
    switch(pcb, "top")  # a side takes the place of the single layer
    assert pcb.state.filter.layer is None
    pcb.state.set_filter(EVERYTHING.on_layer(Layer.IN2))
    pcb.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    pcb.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert pcb.state.filter == EVERYTHING and not bar._filter_layer_action.isVisible()


def add_cutout(ui):  # noqa: F811
    edge = ui.board.outline
    x, y = edge.corners[0]
    step = mm(2)
    hole = Cutout("hole", ((x + step, y + step), (x + 2 * step, y + step), (x + 2 * step, y + 2 * step)))
    assert ui.state.run("Cut-out", {hole.id: hole})
    ui.settle()
    return {edge.id, hole.id}


def test_the_button_selects_the_board_edges(pcb):
    edges = add_cutout(pcb)
    press(pcb, "select_edges")
    assert pcb.state.selection == edges
    choose(pcb, "Traces only")  # the filter still narrows what is selected
    assert not pcb.state.selection
    press(pcb, "select_edges")  # but it does not keep the button from working
    assert pcb.state.selection == edges
    pcb.state.run("No edges", dict.fromkeys(edges))
    pcb.settle()
    press(pcb, "select_edges")
    assert not pcb.state.selection and "no edge yet" in pcb.w.hint.text()


def test_select_all_takes_the_board_edge_only_by_itself(pcb):
    edges = add_cutout(pcb)
    press(pcb, "select_all")
    most = set(pcb.state.selection)
    assert most & edges == {"hole"}
    choose(pcb, "Board edges only")
    assert pcb.state.selection == edges
    choose(pcb, "Everything")
    assert pcb.state.selection == most
    press(pcb, "select_none")
    choose(pcb, "Board edges only")
    press(pcb, "select_all")
    assert pcb.state.selection == edges
    press(pcb, "invert")
    assert not pcb.state.selection
    press(pcb, "invert")
    assert pcb.state.selection == edges
    # Texts are another kind, so that they are not deleted together with the board.
    pcb.state.set_filter(PRESETS["Board edges only"].switched("texts", True))
    press(pcb, "select_all")
    assert pcb.state.selection == {"hole"}
