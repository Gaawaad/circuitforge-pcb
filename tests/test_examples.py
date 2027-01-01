"""Every example that comes with the program is complete, free of problems and does what its text says."""

from __future__ import annotations

from importlib import resources

import pytest
from PySide6.QtWidgets import QDialog
from test_ui import app, ui  # noqa: F401

from circuitforge.core.connectivity import analyse
from circuitforge.core.drc import run_drc
from circuitforge.core.erc import run_erc
from circuitforge.core.examples import BLINKER, EXAMPLES, find, open_example
from circuitforge.core.library import footprint_library
from circuitforge.core.schematic import SHEETS, sheet_for
from circuitforge.core.simulation import SIM_ID
from circuitforge.core.sync import plan_board_update
from circuitforge.core.units import mm
from circuitforge.sim.engine import find_engine
from circuitforge.sim.simulate import measure, simulate
from circuitforge.ui import main_window
from circuitforge.ui.examples_dialog import ExamplesDialog

KEYS = [e.key for e in EXAMPLES]
needs_engine = pytest.mark.skipif(find_engine() is None, reason="ngspice is not installed")


def test_the_list_and_the_files_agree():
    folder = resources.files("circuitforge").joinpath("resources", "examples")
    assert {f.name for f in folder.iterdir()} == {f"{k}.cforge" for k in KEYS if k != BLINKER}
    assert len(set(KEYS)) == len(KEYS)


@pytest.mark.parametrize("key", KEYS)
def test_an_example_has_no_problems(key):
    project = open_example(key)
    footprints = footprint_library() | project.board.footprints  # as the program does it
    assert run_erc(project.schematic, footprints=footprints).issues == []
    assert run_drc(project.board).issues == []
    conn = analyse(project.board)
    assert not conn.rats and not conn.shorts and project.board.traces
    plan = plan_board_update(project.schematic, project.board)
    assert not plan.problems and not plan.differences


def curves(key):
    sheet = open_example(key).schematic
    settings = sheet.objects[SIM_ID]
    results = simulate(find_engine(), sheet, settings, limit=60)
    return {results.label(p): results.curve(p) for p in settings.probes}


@needs_engine
def test_the_supply_gives_its_voltages():
    found = curves("power-supply")
    assert found["+5V"].y[-1] == pytest.approx(5, abs=0.05) and found["+3V3"].y[-1] == pytest.approx(3.3, abs=0.05)
    assert 8 < found["VSYS"].y[-1] < 8.8


@needs_engine
def test_the_flasher_changes_sides():
    found = curves("led-flasher")
    assert measure(found["LEFT"]).frequency == pytest.approx(1.7, abs=0.2)
    late = [t / 100 for t in range(100, 400)]
    apart = sum((found["LEFT"].at(t) > 1.5) != (found["RIGHT"].at(t) > 1.5) for t in late)
    assert apart > 0.9 * len(late)


@needs_engine
def test_the_night_light_waits_for_the_dark():
    found = curves("night-light")
    lamp = found["I(D1)"]
    assert abs(lamp.at(1)) < 1e-4 and lamp.at(7) == pytest.approx(18e-3, rel=0.2)
    assert found["LIGHT"].at(1) > found["LEVEL"].at(1) and found["LIGHT"].at(7) < found["LEVEL"].at(7)


@needs_engine
def test_the_motor_gets_pulses():
    gate = measure(curves("motor-speed")["GATE"])
    assert gate.frequency == pytest.approx(1300, rel=0.05) and gate.high > 10


@needs_engine
def test_the_chaser_goes_on_one_by_one():
    found = curves("led-chaser")
    # The moment when each output comes on for the second time, after a whole round.
    starts = []
    for name in ("Q0", "Q1", "Q2"):
        curve = found[name]
        ups = [t for t, a, b in zip(curve.x[1:], curve.y, curve.y[1:], strict=False) if a < 3 <= b and t > 0.4]
        starts.append(ups[0])
    beat = 1 / measure(found["CLOCK"], 0.4, 2.0).frequency
    assert starts[1] - starts[0] == pytest.approx(beat, rel=0.1)
    assert starts[2] - starts[1] == pytest.approx(beat, rel=0.1)


@needs_engine
def test_gains_and_corner_frequencies():
    amp = curves("microphone-preamp")["OUT"]
    loudness = dict(zip(amp.x, amp.magnitude(), strict=True))
    assert loudness[min(loudness, key=lambda f: abs(f - 1000))] == pytest.approx(48, rel=0.03)
    out = curves("low-pass-filter")["OUT"]
    level = dict(zip(out.x, out.decibels(), strict=True))

    def at(frequency):
        return level[min(level, key=lambda f: abs(f - frequency))]

    assert at(100) == pytest.approx(0, abs=0.2)
    assert -4 < at(1073) < -1.5 and at(10_000) < -35
    found = curves("lm386-amplifier")
    assert measure(found["SPEAKER"]).rms / measure(found["VOLUME"]).rms == pytest.approx(20, rel=0.03)


@needs_engine
def test_the_shifter_reaches_both_levels():
    found = curves("level-shifter")
    assert max(found["LOW1"].y) == pytest.approx(3.3, abs=0.05) and max(found["HIGH1"].y) == pytest.approx(5, abs=0.05)
    assert min(found["HIGH1"].y[-20:]) < 0.1


@needs_engine
def test_the_converter_holds_its_voltage():
    out = curves("step-down-converter")["+5V"]
    late = [y for x, y in zip(out.x, out.y, strict=True) if x > 0.9 * out.x[-1]]
    assert sum(late) / len(late) == pytest.approx(5, rel=0.03) and max(out.y) < 5.5


@pytest.mark.parametrize("key", [e.key for e in EXAMPLES if "layers" in e.title])
def test_boards_with_inner_layers_use_them(key):
    board = open_example(key).board
    inner = board.layers[1:-1]
    assert f"{len(inner) + 2} layers" in find(key).title
    for layer in inner:
        assert any(z.layer == layer for z in board.zones) or any(t.layer == layer for t in board.traces), layer
    planes = {z.net for z in board.zones if z.layer in inner}
    assert len(planes) >= 2 and sum(v.net in planes for v in board.vias) >= 10


def test_the_network_lines_are_pairs():
    pairs = open_example("ethernet-board").board.rules.pairs
    assert {p.impedance for p in pairs} == {90, 100}


def test_only_the_example_without_a_simulation_says_so():
    for example in EXAMPLES:
        assert bool(open_example(example.key).schematic.objects[SIM_ID].probes) == example.simulated


def test_an_example_is_chosen_in_the_window(ui, monkeypatch):  # noqa: F811
    dialogs = []

    def choose(dialog):
        dialogs.append(dialog)
        for row in range(len(EXAMPLES)):
            dialog.list.setCurrentRow(row)
            assert dialog.title.text() == EXAMPLES[row].title and not dialog.grab().isNull()
        dialog.list.setCurrentRow(KEYS.index("night-light"))
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(main_window.ExamplesDialog, "exec", choose)
    ui.w.choose_example()
    assert isinstance(dialogs[0], ExamplesDialog)
    assert ui.w.state.path is None and "night light" in ui.w.windowTitle()
    assert {c.ref for c in ui.w.state.board.components} >= {"RV1", "U1", "Q1"}
    monkeypatch.setattr(main_window.ExamplesDialog, "exec", lambda _d: QDialog.DialogCode.Rejected)
    before = ui.w.state.board
    ui.w.choose_example()
    assert ui.w.state.board is before


def test_a_large_drawing_gets_a_larger_sheet():
    assert sheet_for(mm(290), mm(200)) == SHEETS[0]
    assert sheet_for(mm(290), mm(220)) == SHEETS[1]
    assert sheet_for(mm(9000), mm(1)) == SHEETS[-1]
    for example in EXAMPLES:
        box = open_example(example.key).schematic.bbox()
        paper = sheet_for(box[2], box[3])
        assert box[0] >= mm(5) and box[1] >= mm(5) and box[2] <= paper[0] - mm(5) and box[3] <= paper[1] - mm(5)
