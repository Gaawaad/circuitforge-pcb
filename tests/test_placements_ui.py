"""The window that compares placements, its search in the background, and the order for it in the chat."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog
from test_simulation_ui import wait
from test_ui import app, ui  # noqa: F401

from circuitforge.ai.answers import Change
from circuitforge.ai.proposals import plan
from circuitforge.core import placements
from circuitforge.core.examples import open_example
from circuitforge.core.forms import Shape
from circuitforge.core.noise import Noise
from circuitforge.core.placements import Kind
from circuitforge.core.ports import Role, Side
from circuitforge.core.units import mm
from circuitforge.core.wishes import Goal, Heat
from circuitforge.ui import placement_search
from circuitforge.ui.placements_dialog import HERE, OTHER, PlacementsDialog


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(placements, "SEEDS", 1)


@pytest.fixture
def window(ui):  # noqa: F811
    ui.w.open_example()
    return ui.w


@pytest.fixture
def small(monkeypatch):
    """A search that tries little, and takes only a few seconds."""
    real = placements.compare_placements
    calls = []

    def compare(board, sheet, ports, route, *, wishes, **more):
        calls.append((ports, route, wishes))
        few = replace(wishes, shapes=(Shape.SQUARE,) if wishes.shapes else ())
        return real(board, sheet, ports, route, kinds=(Kind.SHORT, Kind.KEEP), wishes=few, **more)

    monkeypatch.setattr(placement_search, "compare_placements", compare)
    return calls


def dialog_for(window) -> PlacementsDialog:
    dialog = PlacementsDialog(window.state, window.colors, window.pcb.placements, window)
    dialog.show()
    return dialog


def places(window) -> dict:
    return {c.ref: (c.position, c.rotation) for c in window.state.board.components}


def test_from_the_menu_to_the_board(window, monkeypatch, small):
    before, size, seen = places(window), window.state.board.outline, []

    def use(dialog):
        dialog.show()
        wait(lambda: not dialog.search.busy, 120)
        dialog.show_what.show_value(OTHER)
        dialog._show_result()
        assert [p.shape for p in dialog._shown] == [Shape.SQUARE]
        seen.append(dialog.list.item(0).text())
        dialog._pick()
        assert dialog.chosen.name in dialog.details.text() and dialog.apply.isEnabled()
        dialog.grab()
        dialog.accept()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PlacementsDialog, "exec", use)
    window.actions_["placements"].trigger()
    assert "Square board" in seen[0]
    board = window.state.board
    assert places(window) != before and board.outline != size
    assert window.state.doc.undo_label == "Place parts" and "Square board" in window.hint.text()
    assert not window.state.conn.rats
    window.active.undo()
    assert places(window) == before and window.state.board.outline == size


def test_the_work_goes_on_while_the_window_is_closed(window, small, monkeypatch):
    dialog = dialog_for(window)
    assert dialog.leave.text() == "Go on in the background"
    dialog.reject()
    search = window.pcb.placements
    assert search.busy and not search.chip.isHidden()
    window.state.set_option(grid=mm(1))  # the program can be used meanwhile
    wait(lambda: not search.busy, 120)
    assert "ready" in search.chip.text() and "ready" in window.hint.text()
    # Opened again, everything is there and nothing starts anew.
    again = dialog_for(window)
    assert len(small) == 1 and not search.busy and again.list.count() >= 3 and again.leave.text() == "Close"
    again.show_what.show_value(HERE)
    again._show_result()
    assert all(p.shape is None for p in again._shown) and again._shown[-1].kind is Kind.NOW
    again.reject()


def test_results_are_there_after_a_restart(window, small, tmp_path):
    path = tmp_path / "blinker" / "blinker.cforge"
    search = window.pcb.placements
    search.choices.goal = Goal.SMALL
    dialog = dialog_for(window)
    wait(lambda: not search.busy, 120)
    advice = dialog.advice.text()
    dialog.reject()
    path.parent.mkdir()
    assert window._save_to(path)
    wait(lambda: any(search.folder.glob("*.placements")), 20)
    window.open_example()
    assert search.result is None
    assert window.open_path(path)
    dialog = dialog_for(window)
    assert len(small) == 1 and not search.busy
    assert dialog.advice.text() == advice and dialog.goal.value is Goal.SMALL and dialog.changes()
    dialog.reject()


def test_a_changed_board_cannot_get_old_results(window, small):
    search = window.pcb.placements
    dialog = dialog_for(window)
    wait(lambda: not search.busy, 120)
    dialog.reject()
    chip = next(c for c in window.state.board.components if c.ref == "R1")
    window.state.run("Change", {chip.id: replace(chip, value="47k")})
    dialog = dialog_for(window)
    assert "has changed" in dialog.details.text() and not dialog.apply.isEnabled()
    dialog.reject()


def test_choices_are_used_and_remembered(window, monkeypatch):
    asked = []

    def compare(board, sheet, ports, route, **more):
        asked.append((ports, route, more["wishes"]))
        raise placements.OperationError("Nothing found")

    monkeypatch.setattr(placement_search, "compare_placements", compare)
    dialog = dialog_for(window)
    search = window.pcb.placements
    wait(lambda: not search.busy)
    assert dialog.status.text() == "Nothing found" and not dialog.apply.isEnabled()

    def choose(combo, value):
        combo.show_value(value)
        combo.picked.emit(value)

    choose(dialog.table.cellWidget(0, 2), Side.BOTTOM)
    assert "Suggest again" in dialog.status.text()
    choose(dialog.goal, Goal.SOLDER)
    choose(dialog.layers, 4)
    dialog.route.setChecked(False)
    dialog.largest.setText("70mm x 50mm")
    dialog.largest.editingFinished.emit()
    choose(dialog.heat_table.cellWidget(0, 1), Heat.HOT)
    amps = dialog.current_table.cellWidget(0, 1)
    amps.setText("2,5")
    amps.editingFinished.emit()
    assert "mil" in dialog.current_table.item(0, 2).text()
    amps.setText("lots")
    amps.editingFinished.emit()
    assert amps.text() == "2.5"
    dialog.find.setText("H1")
    shown = [dialog.parts.item(i) for i in range(dialog.parts.count()) if not dialog.parts.item(i).isHidden()]
    assert len(shown) == 1
    shown[0].setCheckState(Qt.CheckState.Checked)
    choose(dialog.noise_table.cellWidget(0, 1), Noise.NOISY)
    net = dialog.fast_list.item(0)
    net.setCheckState(Qt.CheckState.Checked)
    dialog.both.setChecked(False)
    dialog.again.click()
    wait(lambda: not search.busy)
    (ports, route, first), (ports2, route2, wishes) = asked
    assert ports[0].side is Side.AUTO and route and first.goal is Goal.BALANCED and first.shapes and first.advise
    assert ports2[0].side is Side.BOTTOM and not route2
    assert (wishes.goal, wishes.layers, wishes.largest) == (Goal.SOLDER, 4, (mm(70), mm(50)))
    assert Heat.HOT in wishes.heat.values() and list(wishes.currents.values()) == [2.5] and len(wishes.locked) == 1
    assert Noise.NOISY in wishes.noise.values() and wishes.fast == {net.data(Qt.ItemDataRole.UserRole)}
    assert Shape.BOTH in first.shapes and Shape.BOTH not in wishes.shapes
    known = placement_search.Choices.read(json.loads(json.dumps(search.choices.out())))
    assert known == search.choices
    older = {k: v for k, v in search.choices.out().items() if k not in ("both", "noise", "fast")}
    assert placement_search.Choices.read(json.loads(json.dumps(older))).both  # from 3.13
    dialog.keep_size.setChecked(True)
    assert not search.choices.shapes and not dialog.sizes.isChecked()
    dialog.reject()
    again = dialog_for(window)
    wait(lambda: not search.busy)
    assert again.ports[0].side is Side.BOTTOM and again.ports[0].role is Role.POWER
    assert again.goal.value is Goal.SOLDER and again.layers.value == 4 and again.largest.text()
    again.reject()


def test_layers_for_the_board_as_it_is(window, small):
    dialog = dialog_for(window)
    search = window.pcb.placements
    wait(lambda: not search.busy, 120)
    now = search.result.now
    now.layers = None
    dialog.show_what.show_value(HERE)
    dialog._show_result()
    dialog.list.setCurrentRow(len(dialog._shown) - 1)
    dialog._pick()
    assert dialog.chosen is now and not dialog.apply.isEnabled()
    dialog.work_layers.click()
    wait(lambda: not search.busy, 120)
    assert dialog.chosen is now and dialog.plans.count() == 2 and dialog.plans.item(0).text().startswith("★ 2 layers")
    dialog.plans.setCurrentRow(1)
    assert dialog.stack.rowCount() == 4 and dialog.stack.item(1, 1).text() == "Ground"
    assert dialog.apply.isEnabled() and "4 layers" in dialog.apply.text()
    assert window.state.run("Layers", dialog.changes()) and len(window.state.board.layers) == 4
    dialog.reject()


def test_stop_keeps_what_is_there(window):
    dialog = dialog_for(window)
    search = window.pcb.placements
    wait(lambda: search.result is not None and search.result.found, 60)
    dialog.stop_button.click()
    wait(lambda: not search.busy, 30)
    assert dialog.list.count() >= 1 and dialog.apply.isEnabled() and dialog.stop_button.isHidden()
    dialog.reject()


def test_another_project_ends_the_work(window):
    dialog = dialog_for(window)
    search = window.pcb.placements
    job = search._job
    dialog.reject()
    window.open_example()
    assert not search.busy and search.result is None and search.chip.isHidden()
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
