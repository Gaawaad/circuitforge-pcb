"""Differential pairs in the window: the panel, its dialog, the tool and the orders in the chat."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog
from test_pairs import PAIR, codes, pair_board, skewed
from test_simulation_ui import accept, wait, window  # noqa: F401
from test_ui import app, ui  # noqa: F401

from circuitforge.ai.answers import Change
from circuitforge.ai.proposals import plan
from circuitforge.core.model import Layer
from circuitforge.core.pairs import pair_status
from circuitforge.core.project import Project
from circuitforge.core.schematic import Schematic
from circuitforge.core.units import mm
from circuitforge.ui.layers_dialog import DISTANCE, MATERIAL, CopperLayersDialog
from circuitforge.ui.pair_tool import PairTool
from circuitforge.ui.pairs_panel import PairDialog

TOP, BOTTOM = Layer.TOP, Layer.BOTTOM


@pytest.fixture
def pcb(ui):  # noqa: F811
    load(ui, pair_board())
    return ui


def load(ui, board):  # noqa: F811
    ui.state.open_project(Project(board), None, "Test")
    ui.w.show_workspace("pcb")
    ui.settle()
    ui.canvas.zoom_fit()
    ui.settle()


def status(ui):  # noqa: F811
    return pair_status(ui.board, ui.board.rules.pairs[0])


def test_a_pair_is_routed_with_two_clicks(pcb):
    pcb.key(Qt.Key.Key_D)
    pcb.click(*pcb.pad("J1.2"))
    tool = pcb.canvas.tool
    assert isinstance(tool, PairTool) and tool.busy
    pcb.hover(*pcb.pad("J2.3"))
    pcb.settle()
    assert tool.end and not tool.problem and len(tool.lines) == 2
    pcb.canvas.grab()  # paints it
    pcb.click(*pcb.pad("J2.3"))
    assert not tool.busy and codes(pcb.board) == []
    assert status(pcb).equal and {t.width for t in pcb.board.traces} == {PAIR.width}
    pcb.w.actions_["undo"].trigger()
    assert not pcb.board.traces


def test_corners_vias_and_steps_back(pcb):
    pcb.key(Qt.Key.Key_D)
    pcb.click(*pcb.pad("J1.3"))
    tool = pcb.canvas.tool
    pcb.click(20, 20)
    pcb.click(28, 28)
    assert len(tool.sections[0].before) == 2
    pcb.key(Qt.Key.Key_Backspace)
    assert len(tool.sections[0].before) == 1
    pcb.hover(28, 20)
    pcb.settle()
    pcb.key(Qt.Key.Key_V)
    assert len(tool.sections) == 2 and pcb.state.active_layer is BOTTOM
    pcb.canvas.grab()
    pcb.key(Qt.Key.Key_Backspace)
    assert len(tool.sections) == 1 and not tool.done and pcb.state.active_layer is TOP
    pcb.key(Qt.Key.Key_V)
    pcb.click(*pcb.pad("J2.2"))
    assert not tool.busy and len(pcb.board.vias) == 2
    found = status(pcb)
    assert found.equal and [r.layer for r in found.runs] == [TOP, BOTTOM]
    assert not {"short", "clearance"} & set(codes(pcb.board))


def test_a_pair_can_end_in_the_open_and_go_on(pcb):
    pcb.key(Qt.Key.Key_D)
    pcb.click(*pcb.pad("J1.2"))
    pcb.click(25, 20)
    pcb.key(Qt.Key.Key_Return)
    assert pcb.board.traces and not status(pcb).routed
    ends = [t.end for t in pcb.board.traces if t.net == "dp"]
    x, y = max(ends)
    pcb.click(x / 1e6, y / 1e6)
    assert pcb.canvas.tool.busy
    pcb.click(*pcb.pad("J2.2"))
    assert status(pcb).routed and codes(pcb.board) == []


def test_what_the_tool_refuses(pcb):
    said = []
    pcb.state.message.connect(lambda text, _e: said.append(text))
    pcb.key(Qt.Key.Key_D)
    pcb.click(30, 5)
    assert "Start on a pad" in said[-1]
    pcb.click(*pcb.pad("J1.1"))
    assert "in no differential pair" in said[-1]
    pcb.click(*pcb.pad("J1.2"))
    pcb.click(10, 21)
    assert pcb.canvas.tool.busy and not pcb.canvas.tool.sections[0].before  # too close
    pcb.key(Qt.Key.Key_Escape)
    assert not pcb.canvas.tool.busy
    load(pcb, pair_board(crossed=True))
    pcb.key(Qt.Key.Key_D)
    pcb.click(*pcb.pad("J1.2"))
    pcb.hover(*pcb.pad("J2.2"))
    pcb.settle()
    assert pcb.canvas.tool.problem
    pcb.click(*pcb.pad("J2.2"))
    assert pcb.canvas.tool.busy and not pcb.board.traces


def test_finding_editing_and_deleting(pcb, monkeypatch):
    panel = pcb.w.pcb.pairs
    pcb.state.run("Delete", lambda: {"rules": replace(pcb.board.rules, pairs=())})
    pcb.settle()
    assert not panel.hint.isHidden() and not panel.edit_button.isEnabled()
    panel.find_button.click()
    (pair,) = pcb.board.rules.pairs
    assert (pair.name, pair.positive, pair.negative) == ("USB_D", "dp", "dm")
    assert panel.tree.topLevelItemCount() == 1 and panel.edit_button.isEnabled()

    def edit(dialog):
        dialog.impedance.setCurrentText("USB: 90 Ω")
        assert "too high" in dialog.result.text()
        dialog.work_out.click()
        assert "as wanted" in dialog.result.text()
        dialog.nets[1].setCurrentIndex(dialog.nets[1].findData("dp"))
        dialog.accept()
        assert "two different nets" in dialog.problem.text() and not dialog.result.isHidden()
        dialog.nets[1].setCurrentIndex(dialog.nets[1].findData("dm"))
        dialog.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PairDialog, "exec", edit)
    panel.edit_button.click()
    (pair,) = pcb.board.rules.pairs
    assert pair.impedance == 90 and pair.width > mm(0.5)
    panel.route_button.click()
    assert isinstance(pcb.canvas.tool, PairTool)
    pcb.click(*pcb.pad("J1.2"))
    pcb.click(*pcb.pad("J2.2"))
    pcb.settle()
    top = panel.tree.topLevelItem(0)
    assert top.text(1) == "✓" and top.text(2) == "90 of 90" and top.childCount() == 2
    assert not panel.match_button.isEnabled()
    panel.delete_button.click()
    assert not pcb.board.rules.pairs and pcb.board.traces


def test_impedances_as_people_type_them(pcb):
    dialog = PairDialog(pcb.state, None, PAIR)
    for text, value in (("85", 85), ("100 ohms", 100), ("92,5 Ω", 92.5), ("", None), ("Not fixed", None)):
        dialog.impedance.setEditText(text)
        assert dialog._ohms() == value
    dialog.impedance.setEditText("many")
    dialog.accept()
    assert "type a number" in dialog.problem.text()
    dialog.impedance.setEditText("290")
    dialog.find_width()
    assert "narrower" in dialog.problem.text() and not dialog.problem.isHidden()


def test_matching_from_the_panel(window, monkeypatch):  # noqa: F811
    window.state.open_project(Project(skewed()), None, "Test")
    window.show_workspace("pcb")
    window.state.analyse_now()
    panel = window.pcb.pairs
    assert panel.match_button.isEnabled() and "Δ" in panel.tree.topLevelItem(0).text(1)
    accept(monkeypatch)
    panel.match_button.click()
    wait(lambda: not window.fixer.busy, 60)
    assert pair_status(window.state.board, PAIR).equal
    window.state.analyse_now()
    assert panel.tree.topLevelItem(0).text(1) == "✓"


def test_distances_between_layers(pcb):
    dialog = CopperLayersDialog(pcb.state)
    assert dialog.gaps() == () and not dialog.usual.isEnabled()
    dialog.set_count(4)
    assert dialog.table.item(0, DISTANCE).text().startswith("0.21")
    dialog.table.item(0, DISTANCE).setText("0.1 mm")
    dialog.table.item(1, MATERIAL).setText("4,6")
    dialog.table.item(2, DISTANCE).setText("nonsense")
    assert [(g.height, g.er) for g in dialog.gaps()] == [(mm(0.1), 4.4), (mm(1.18), 4.6), (mm(0.21), 4.4)]
    assert "add up" not in dialog.sum.text()
    dialog.table.item(1, DISTANCE).setText("0.5")
    assert "add up" in dialog.sum.text()
    dialog.usual.click()
    assert dialog.gaps() == ()
    dialog.table.item(0, MATERIAL).setText("4")
    dialog.set_count(6)
    assert dialog.gaps() == ()


def test_orders_to_the_assistant():
    board = pair_board()
    board.apply({"rules": replace(board.rules, pairs=())})
    made = plan([Change("make_pair", "USB_D+, USB_D-", settings=("impedance=90 ohm", "gap=0.2"))], board, Schematic())
    assert not made.steps[0].problem and "about 90 Ω on the top layer" in made.steps[0].text
    (pair,) = made.after.rules.pairs
    assert pair.name == "USB_D" and pair.impedance == 90 and pair.gap == mm(0.2)
    again = plan([Change("make_pair", "USB_D", value="Link", settings=("width=0.4",))], made.after, Schematic())
    assert again.after.rules.pairs[0].name == "Link" and again.after.rules.pairs[0].width == mm(0.4)
    for change, problem in (
        (Change("make_pair", "USB_D+"), "positive and its negative"),
        (Change("make_pair", "USB_D+, USB_D-", settings=("colour=1",)), "colour"),
        (Change("make_pair", "USB_D+, USB_D-", settings=("impedance=much",)), "number"),
        (Change("make_pair", "USB_D+, GND", settings=("gap=0.01",)), "clearance"),
    ):
        assert problem in plan([change], board, Schematic()).steps[0].problem
    waves = plan([Change("match_lengths", "USB")], skewed(), Schematic())
    assert not waves.steps[0].problem and pair_status(waves.after, PAIR).equal
