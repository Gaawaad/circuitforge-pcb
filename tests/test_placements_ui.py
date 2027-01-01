"""The window that compares placements, and the order for it in the chat."""

from __future__ import annotations

import pytest
from PySide6.QtWidgets import QDialog
from test_simulation_ui import wait
from test_ui import app, ui  # noqa: F401

from circuitforge.ai.answers import Change
from circuitforge.ai.proposals import plan
from circuitforge.core import placements
from circuitforge.core.examples import open_example
from circuitforge.core.ports import Role, Side
from circuitforge.ui import placements_dialog
from circuitforge.ui.placements_dialog import PlacementsDialog


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(placements, "SEEDS", 1)


@pytest.fixture
def window(ui):  # noqa: F811
    ui.w.open_example()
    return ui.w


def dialog_for(window, **more) -> PlacementsDialog:
    return PlacementsDialog(window.state, window.colors, window.pcb.port_choices, window, **more)


def places(window) -> dict:
    return {c.ref: (c.position, c.rotation) for c in window.state.board.components}


def test_from_the_menu_to_the_board(window, monkeypatch):
    before, seen = places(window), []

    def use_second(dialog):
        dialog.show()
        wait(lambda: dialog._job is None, 90)
        seen.append([dialog.list.item(i).text() for i in range(dialog.list.count())])
        dialog.list.setCurrentRow(1)
        dialog._pick()
        assert dialog.chosen.name in dialog.details.text() and dialog.apply.isEnabled()
        dialog.grab()
        dialog.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PlacementsDialog, "exec", use_second)
    window.actions_["placements"].trigger()
    assert len(seen[0]) >= 3 and all("mm" in text for text in seen[0])
    after = places(window)
    assert after != before and after["H1"] == before["H1"]
    assert window.state.doc.undo_label == "Place parts" and "placed" in window.hint.text()
    assert not window.state.conn.rats
    window.active.undo()
    assert places(window) == before


def test_corrections_are_used_and_remembered(window, monkeypatch):
    asked = []

    def compare(board, sheet, ports, route, **_more):
        asked.append((ports, route))
        raise placements.OperationError("Nothing found")

    monkeypatch.setattr(placements_dialog, "compare_placements", compare)
    dialog = dialog_for(window)
    wait(lambda: dialog._job is None)
    assert dialog.status.text() == "Nothing found" and not dialog.apply.isEnabled()
    combo = dialog.table.cellWidget(0, 2)
    combo.setCurrentIndex(list(Side).index(Side.BOTTOM))
    combo.activated.emit(combo.currentIndex())
    assert "Suggest again" in dialog.status.text()
    dialog.route.setChecked(False)
    dialog.again.click()
    wait(lambda: dialog._job is None)
    assert asked[0][0][0].side is Side.AUTO and asked[0][1]
    assert asked[1][0][0].side is Side.BOTTOM and not asked[1][1]
    dialog.reject()
    again = dialog_for(window, start=False)
    assert again.ports[0].side is Side.BOTTOM and again.ports[0].role is Role.POWER


def test_stop_keeps_what_is_there(window):
    dialog = dialog_for(window)
    wait(lambda: dialog.list.count() >= 1, 60)
    dialog.stop()
    wait(lambda: dialog._job is None, 30)
    assert dialog.list.count() >= 1 and dialog.apply.isEnabled() and dialog.stop_button.isHidden()
    dialog.reject()


def test_closing_ends_the_work(window):
    dialog = dialog_for(window)
    job = dialog._job
    dialog.reject()
    assert dialog._job is None
    wait(lambda: not job.thread.is_alive(), 30)


def test_a_board_without_an_edge_says_so(window, monkeypatch):
    monkeypatch.setattr(PlacementsDialog, "exec", lambda _d: pytest.fail("there is nothing to show"))
    window.state.run("Delete", {"outline": None})
    window.actions_["placements"].trigger()
    assert "board edge" in window.hint.text()


def test_the_assistant_can_ask_for_one_kind():
    project = open_example("low-pass-filter")
    result = plan([Change("arrange_parts", "all", value="one-side")], project.board, project.schematic)
    assert result.steps[0].text.startswith("All connectors on one side: move") and not result.new
    assert result.missing == (0, 0) and result.board
    # With a single connector there is nothing to bring together.
    project = open_example("led-flasher")
    result = plan([Change("arrange_parts", "all", value="one-side")], project.board, project.schematic)
    assert "does not suit" in result.steps[0].problem
