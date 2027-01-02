"""The design rules check, operated through the window."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QInputDialog
from test_ui import Driver, app, ui  # noqa: F401

from circuitforge.core.checks import Severity
from circuitforge.core.model import Trace, Via
from circuitforge.core.presets import PRESETS
from circuitforge.core.rules import OFF
from circuitforge.core.units import Unit, mm
from circuitforge.ui.rules_dialog import DesignRulesDialog


@pytest.fixture
def board(ui):  # noqa: F811
    """Two resistors joined by a net, inside an outline."""
    ui.key(Qt.Key.Key_B)
    ui.click(0, 0)
    ui.click(60, 40)
    ui.place("R_0805", 20, 20)
    ui.place("R_0805", 40, 20)
    ui.key(Qt.Key.Key_C)
    ui.click(*ui.pad("R1.2"))
    ui.click(*ui.pad("R2.1"))
    ui.key(Qt.Key.Key_S)
    return ui


def codes(ui) -> list[str]:  # noqa: F811
    return sorted(i.code for i in ui.state.issues if i.severity is not Severity.INFO)


def rows(ui) -> list[str]:  # noqa: F811
    tree = ui.w.pcb.messages.tree
    return ["|".join(tree.topLevelItem(r).text(c) for c in range(5)) for r in range(tree.topLevelItemCount())]


def select_row(ui, text: str) -> None:  # noqa: F811
    panel = ui.w.pcb.messages
    item = next(panel.tree.topLevelItem(i) for i, row in enumerate(rows(ui)) if text in row)
    panel.tree.setCurrentItem(item)
    panel.tree.itemClicked.emit(item, 1)
    ui.settle()


def edit_rules(ui, monkeypatch, action) -> None:  # noqa: F811
    """Open the dialog, let ``action`` operate it, and press OK."""

    def run(dialog: DesignRulesDialog) -> int:
        dialog.grab()
        action(dialog)
        dialog.accept()
        assert dialog.result() == 1, dialog.problem.text()
        return 1

    monkeypatch.setattr(DesignRulesDialog, "exec", run)
    ui.w.pcb.messages.rules_button.click()
    ui.settle()


def narrow_route(ui) -> None:  # noqa: F811
    ui.state.set_option(trace_width=mm(0.25))
    ui.key(Qt.Key.Key_X)
    ui.click(*ui.pad("R1.2"))
    ui.click(*ui.pad("R2.1"))
    ui.key(Qt.Key.Key_S)


def test_live_check_marks_and_clears(board, monkeypatch):
    assert codes(board) == ["unrouted"]
    narrow_route(board)
    assert codes(board) == []
    edit_rules(board, monkeypatch, lambda d: d.edits["trace_width"].setText("0.4"))
    assert codes(board) == ["trace-width"]
    assert any("0.25 mm|0.4 mm" in row for row in rows(board))
    assert "1 error" in board.w.counts.text()
    before = board.canvas.grab().toImage()
    board.state.set_visible("markers", False)
    assert board.canvas.grab().toImage() != before
    board.state.set_option(units=Unit.MIL)
    assert any("mil|" in row for row in rows(board))
    board.state.undo()  # the rules are part of the design
    board.settle()
    assert codes(board) == []


def test_clicking_accepting_and_restoring(board, monkeypatch):
    narrow_route(board)
    edit_rules(board, monkeypatch, lambda d: d.edits["trace_width"].setText("0.4"))
    trace = board.board.traces[0]
    select_row(board, "too narrow")
    panel = board.w.pcb.messages
    assert board.state.selection == {trace.id} and board.canvas.marked == board.state.issues[0].key
    assert "wider" in panel.advice.text() and panel.advice.isVisibleTo(panel)
    monkeypatch.setattr(QInputDialog, "getText", lambda *_a, **_k: ("Carries a signal only", True))
    panel.accept_button.click()
    board.settle()
    assert codes(board) == [] and any("Carries a signal only" in row for row in rows(board))
    select_row(board, "Carries a signal only")
    assert panel.restore_button.isEnabled() and not panel.accept_button.isEnabled()
    panel.restore_button.click()
    board.settle()
    assert codes(board) == ["trace-width"]


def test_rules_dialog(board, monkeypatch):
    net = board.board.nets[0]

    def change(d: DesignRulesDialog) -> None:
        d.preset.setCurrentIndex(d.preset.values.index("oshpark-2"))
        d.preset.activated.emit(d.preset.currentIndex())
        assert "docs.oshpark.com" in d.source.text() and "hole to copper" in d.source.text()
        d.tabs.setCurrentIndex(1)
        d.add_class.click()
        d.add_class.click()
        d.class_table.item(0, 0).setText("Power")
        d.class_table.item(0, 2).setText("0.8 mm")
        d.class_table.setCurrentCell(1, 0)
        d.remove_class.click()
        d.tabs.setCurrentIndex(2)
        combo = d.class_combos[0]
        combo.show_value(next(v for k, v in zip(["(board)", "Power"], combo.values, strict=True) if k == "Power"))
        d.net_table.item(0, 2).setText("0.5")
        d.severity.combos["silk-edge"].show_value(OFF)
        d.grab()

    edit_rules(board, monkeypatch, change)
    rules = board.board.rules
    assert rules.limits == PRESETS["oshpark-2"].limits and rules.preset == "oshpark-2"
    assert [c.name for c in rules.classes] == ["Power"] and rules.severities == (("silk-edge", OFF),)
    limits = board.board.net_limits(net.id)
    assert (limits.clearance, limits.trace_width) == (mm(0.5), mm(0.8))
    before = board.board.objects
    edit_rules(board, monkeypatch, lambda d: None)  # opening it changes nothing, in either unit
    board.state.set_option(units=Unit.MIL)
    edit_rules(board, monkeypatch, lambda d: None)
    assert board.board.objects == before


def test_rules_dialog_explains_mistakes(board):
    dialog = DesignRulesDialog(board.state)
    dialog.edits["clearance"].setText("wide")
    dialog.accept()
    assert dialog.result() == 0 and "Copper clearance" in dialog.problem.text()
    dialog.edits["clearance"].setText("0.3")
    dialog.add_class.click()
    dialog.class_table.item(0, 0).setText(" ")
    dialog.accept()
    assert "name" in dialog.problem.text()


def test_routing_follows_the_rules_of_the_net(board, monkeypatch):
    edit_rules(
        board, monkeypatch, lambda d: (d.net_table.item(0, 3).setText("0.6"), d.net_table.item(0, 5).setText("0.5"))
    )
    board.key(Qt.Key.Key_X)
    board.click(*board.pad("R1.2"))
    board.click(30, 30)
    board.key(Qt.Key.Key_V)
    board.click(35, 30)
    board.key(Qt.Key.Key_Return)
    assert {o.width for o in board.board.objects.values() if isinstance(o, Trace)} == {mm(0.6)}
    via = next(o for o in board.board.objects.values() if isinstance(o, Via))
    assert (via.diameter, via.drill) == (mm(0.9), mm(0.5))


def test_routing_too_close_warns_but_is_allowed(board):
    x, _ = board.pad("R1.1")
    board.state.set_option(snap=False, go_around=False)
    top = next(p for p in board.board.all_pads() if p.label == "R1.1").shape.bbox[3] / 1e6
    board.key(Qt.Key.Key_X)
    board.state.set_option(active_net=board.board.nets[0].id)
    line = top + 0.125 + 0.1
    # Close enough that a pixel of the screen is much smaller than the distances that count here.
    board.canvas.view.fit(
        (mm(x - 5), mm(line - 3), mm(x + 5), mm(line + 3)), board.canvas.width(), board.canvas.height()
    )
    board.click(x - 4, line)
    board.hover(x + 0.5, line)
    assert board.canvas.tool.crowded and not board.canvas.tool.blocked
    board.canvas.grab()
    board.click(x + 0.5, line)
    assert "rules ask for" in board.w.hint.text()
    board.key(Qt.Key.Key_Return)
    assert "clearance" in codes(board)


def test_checking_on_request(board, monkeypatch):
    board.w.actions_["drc_live"].setChecked(False)
    narrow_route(board)
    assert not board.state.drc_current and "Not checked" in board.w.counts.text()
    assert any("has changed since" in row for row in rows(board))
    board.w.pcb.messages.check_button.click()
    assert board.state.drc_current and codes(board) == []
    other = Driver(board.folder)
    try:
        assert not other.state.live_check  # remembered
    finally:
        other.state.mark_saved()
        other.w.close()
    board.w.actions_["drc_live"].setChecked(True)


@pytest.mark.parametrize(
    ("typed", "saved", "start"), [("r", "r.html", "<!DOCTYPE html>"), ("r.csv", "r.csv", "\ufeffSev")]
)
def test_report(board, tmp_path, monkeypatch, typed, saved, start):
    monkeypatch.setattr(
        "circuitforge.ui.board_workspace.QFileDialog.getSaveFileName", lambda *_a: (str(tmp_path / typed), "")
    )
    board.w.pcb.messages.report_button.click()
    text = (tmp_path / saved).read_text(encoding="utf-8")
    assert text.startswith(start) and "R1.2 to R2.1" in text
