"""The simulation against results that are known from formulas, and its refusal to make anything up."""

from __future__ import annotations

import math
import threading
import time
from dataclasses import replace

import pytest

from circuitforge.core import sheet_ops
from circuitforge.core.example import build_example
from circuitforge.core.project import ProjectError, from_dict, to_dict
from circuitforge.core.schematic import GRID, Label, Schematic, Symbol
from circuitforge.core.simulation import SIM_ID, Analysis, Probe, SimSettings
from circuitforge.core.symbols import symbol_library
from circuitforge.core.sync import plan_board_update
from circuitforge.sim.deck import build_deck, find_supplies, voltage_in
from circuitforge.sim.engine import SimulationError, Stopped, find_engine
from circuitforge.sim.library import ModelError, read_library
from circuitforge.sim.raw import RawError, read_raw
from circuitforge.sim.simulate import measure, simulate
from circuitforge.sim.sources import parse_source

ENGINE = find_engine()
needs_engine = pytest.mark.skipif(ENGINE is None, reason="ngspice is not installed")


def sheet(*parts) -> Schematic:
    """Parts as (reference, symbol, value, {pin: net}, properties), connected by labels."""
    library, design = symbol_library(), Schematic()
    objects = {}
    for i, (ref, name, value, nets, *more) in enumerate(parts):
        definition = library[name]
        part = Symbol(
            ref, ref, value, definition, (i * 60 * GRID, 0), properties=tuple(more[0].items()) if more else ()
        )
        objects[ref] = part
        for pin, net in nets.items():
            at = part.pin_position(next(p for p in definition.pins if p.number == str(pin)))
            objects[f"{ref}_{pin}"] = Label(f"{ref}_{pin}", at, net)
    design.apply(objects)
    return design


def go(design, **settings):
    return simulate(ENGINE, design, SimSettings(**settings), limit=30)


def volts(results, ref, pin):
    return results.voltage((ref, str(pin)))


DIVIDER = (
    ("V1", "Source_Voltage", "10V", {1: "IN", 2: "GND"}),
    ("R1", "Resistor", "3k", {1: "IN", 2: "OUT"}),
    ("R2", "Resistor", "2k", {1: "OUT", 2: "GND"}),
)


@needs_engine
def test_divider():
    results = go(sheet(*DIVIDER), analysis=Analysis.OP)
    assert volts(results, "R2", 1) == pytest.approx(4, rel=1e-6)
    points = {p.ref: p for p in results.part_points()}
    assert points["R1"].current == pytest.approx(2e-3, rel=1e-6)
    assert points["R1"].power == pytest.approx(12e-3, rel=1e-6)
    assert points["V1"].power == pytest.approx(-20e-3, rel=1e-6)


@needs_engine
def test_sweep_is_a_straight_line_both_ways():
    for start, stop in ((0, 10), (10, -10)):
        results = go(sheet(*DIVIDER), analysis=Analysis.DC, dc_start=start, dc_stop=stop, dc_step=0.5)
        curve = results.curve(Probe("v", "R2", "1"))
        assert list(curve.y) == pytest.approx([0.4 * x for x in curve.x], abs=1e-6)
        assert results.x_label == "V1" and curve.x[-1] == pytest.approx(stop)


@needs_engine
def test_filter_has_its_corner_where_the_formula_says():
    design = sheet(
        ("V1", "Source_Voltage", "0", {1: "IN", 2: "GND"}),
        ("R1", "Resistor", "1k", {1: "IN", 2: "OUT"}),
        ("C1", "Capacitor", "100n", {1: "OUT", 2: "GND"}),
    )
    corner = 1 / (2 * math.pi * 1e3 * 100e-9)
    results = go(design, analysis=Analysis.AC, ac_points=100)
    curve = results.curve(Probe("v", "C1", "1"))
    k = min(range(len(curve.x)), key=lambda i: abs(curve.x[i] - corner))
    assert curve.decibels()[k] == pytest.approx(-3.01, abs=0.1) and curve.phase()[k] == pytest.approx(-45, abs=1)


@needs_engine
def test_capacitor_charges_after_the_time_constant():
    design = sheet(
        ("V1", "Source_Voltage", "PULSE(0 5 0 1n 1n 1 2)", {1: "IN", 2: "GND"}),
        ("R1", "Resistor", "10k", {1: "IN", 2: "OUT"}),
        ("C1", "Capacitor", "1u", {1: "OUT", 2: "GND"}),
    )
    results = go(design, duration=50e-3)
    assert results.curve(Probe("v", "C1", "1")).at(10e-3) == pytest.approx(5 * (1 - math.exp(-1)), rel=2e-3)


@needs_engine
def test_the_example_against_the_555_formula():
    design = build_example().schematic
    by_ref = {p.ref: p.id for p in design.parts}
    results = simulate(ENGINE, design, design.sim)
    found = measure(results.curve(Probe("v", by_ref["U1"], "3")))
    assert found.frequency == pytest.approx(1.44 / ((1e3 + 2 * 68e3) * 10e-6), rel=0.03)
    timing = measure(results.curve(Probe("v", by_ref["U1"], "6")), 2.0)
    assert (timing.low, timing.high) == pytest.approx((3, 6), abs=0.05)  # a third and two thirds of 9 V


@needs_engine
@pytest.mark.parametrize("value", ["5V", "15V"])
@pytest.mark.parametrize("parts", [("1k", "10k", "1n", 11), ("10k", "100k", "100n", 8), ("4.7k", "4.7k", "1u", 8)])
def test_the_timer_model_runs_with_other_parts(value, parts):
    design = build_example().schematic
    by_ref = {p.ref: p.id for p in design.parts}
    r1, r2, c1, periods = parts
    for ref, text in (("J1", value), ("R1", r1), ("R2", r2), ("C1", c1), ("D1", "blue")):
        design.apply(sheet_ops.set_value(design, by_ref[ref], text))
    ohms = {"1k": 1e3, "10k": 1e4, "100k": 1e5, "4.7k": 4700}
    expected = 1.44 / ((ohms[r1] + 2 * ohms[r2]) * {"1n": 1e-9, "100n": 1e-7, "1u": 1e-6}[c1])
    if c1 == "1n":
        design.apply(sheet_ops.set_value(design, by_ref["C2"], "100p"))  # a large one would still be charging
    results = simulate(ENGINE, design, replace(design.sim, duration=periods / expected))
    assert measure(results.curve(design.sim.probes[0])).frequency == pytest.approx(expected, rel=0.08)


@needs_engine
def test_an_oscillator_has_no_steady_state():
    design = build_example().schematic
    with pytest.raises(SimulationError, match="steady state"):
        simulate(ENGINE, design, replace(design.sim, analysis=Analysis.OP))


@needs_engine
def test_semiconductors_and_regulators():
    design = sheet(
        ("V1", "Source_Voltage", "12V", {1: "IN", 2: "GND"}),
        ("U1", "Regulator_IN_GND_OUT", "7805", {1: "IN", 2: "GND", 3: "OUT"}),
        ("R1", "Resistor", "100", {1: "OUT", 2: "GND"}),
        ("R2", "Resistor", "1k", {1: "OUT", 2: "A"}),
        ("D1", "LED", "red", {2: "A", 1: "GND"}),
        ("R3", "Resistor", "1k", {1: "IN", 2: "K"}),
        ("D2", "Diode_Zener", "5V1", {1: "K", 2: "GND"}),
    )
    results = go(design, analysis=Analysis.OP)
    assert volts(results, "R1", 1) == pytest.approx(5, abs=0.05)
    assert volts(results, "D1", 2) == pytest.approx(1.8, abs=0.15)
    assert volts(results, "D2", 1) == pytest.approx(5.1, abs=0.1)
    assert any("U1" in n for n in results.deck.notes) and any("D2" in n for n in results.deck.notes)


# -- what cannot be calculated -------------------------------------------------


def problems(design, **settings):
    return " ".join(p.text for p in build_deck(design, SimSettings(**settings)).problems)


def test_what_is_missing_is_said():
    assert "no ground" in problems(sheet(("R1", "Resistor", "1k", {1: "A", 2: "B"})))
    assert "no parts" in problems(Schematic())
    text = problems(sheet(("C1", "Capacitor", "104", {1: "A", 2: "GND"}), ("R1", "Resistor", "", {1: "A", 2: "GND"})))
    assert "104 of C1" in text and "R1 has no value" in text
    text = problems(sheet(("Y1", "Crystal", "16MHz", {1: "A", 2: "GND"})))
    assert "no simulation model for Y1" in text
    assert "source to vary" in problems(sheet(("R1", "Resistor", "1k", {1: "A", 2: "GND"})), analysis=Analysis.AC)
    # Labels alone bring no voltage, and a table full of zeros would look like a result.
    lamp = sheet(("R1", "Resistor", "1k", {1: "+5V", 2: "A"}), ("D1", "LED", "red", {2: "A", 1: "GND"}))
    assert "Nothing supplies" in problems(lamp)
    with pytest.raises(SimulationError, match="Y1"):
        simulate(ENGINE, sheet(("Y1", "Crystal", "16MHz", {1: "A", 2: "GND"})), SimSettings())


@needs_engine
def test_failures_are_explained_with_the_names_of_the_design():
    design = sheet(
        ("V1", "Source_Voltage", "5V", {1: "A", 2: "GND"}), ("V2", "Source_Voltage", "6V", {1: "A", 2: "GND"})
    )
    with pytest.raises(SimulationError, match=r"(?s)two voltage sources.*V[12]"):
        go(design, analysis=Analysis.OP)


@needs_engine
def test_stop_ends_the_program():
    stop = threading.Event()
    threading.Timer(0.3, stop.set).start()
    started = time.monotonic()
    design = build_example().schematic
    with pytest.raises(Stopped):
        simulate(ENGINE, design, replace(design.sim, duration=5000, step=0.026), stop=stop)
    assert time.monotonic() - started < 5


def test_names_of_the_design_never_reach_the_simulator():
    design = sheet(("R1\n.control", "Resistor", "1k", {1: "A\n.system x", 2: "GND"}))
    text = build_deck(design, SimSettings(analysis=Analysis.OP)).text
    assert ".control" not in text and "system" not in text


def test_supplies_and_their_voltages():
    assert [voltage_in(n) for n in ("+3V3", "12V", "+5V", "VCC", "-12V", "NET5", "5")] == [
        3.3,
        12,
        5,
        None,
        -12,
        None,
        None,
    ]
    design = build_example().schematic
    from circuitforge.core.netlist import build_netlist

    netlist = build_netlist(design)
    supply = find_supplies(netlist, SimSettings())[0]
    assert (supply.net, supply.volts, supply.why) == ("VCC", 9, "from J1")
    assert find_supplies(netlist, SimSettings(supplies=(("vcc", 5.0),)))[0].volts == 5
    assert find_supplies(netlist, SimSettings(supplies=(("VCC", None),))) == []


@pytest.mark.parametrize(
    "text", ["5V", "-3.3", "SINE(0 1 1k)", "PULSE(0 5 0 1n 1n 1m 2m)", "PWL(0 0 1m 5)", "sin(0 1 1k)"]
)
def test_sources_that_are_understood(text):
    parse_source(text, "V")


def test_only_numbers_of_a_source_are_used():
    assert parse_source("5V 1% .include x", "V") == parse_source("5V", "V")
    with pytest.raises(ValueError):
        parse_source("5V\n.include x", "V")


@pytest.mark.parametrize("text", ["", "SINE(1)", "PULSE(0 5", "EXP(1 2)", "PWL(0 0 1m)", "SINE(0 1 1k)\n.include x"])
def test_sources_that_are_refused(text):
    with pytest.raises(ValueError):
        parse_source(text, "V")


@pytest.mark.parametrize(
    "text",
    [
        ".include /etc/passwd",
        ".lib x.lib",
        ".control\nshell rm\n.endc",
        ".model X D(Is=1)\n.system echo",
        ".subckt a 1 2\nA1 1 2 d\n.ends",
        ".subckt a 1 2\nV1 1 2 PWL file=x\n.ends",
        ".subckt a 1 2\nR1 1 2 1k",
        "R1 1 2 1k",
        "+ 3",
        ".SUBCKT a 1 2\n.INCLUDE x\n.ENDS",
    ],
)
def test_model_texts_that_could_do_more_than_describe_a_part_are_refused(text):
    with pytest.raises(ModelError):
        read_library(text)
    assert "cannot be used" in problems(sheet(*DIVIDER), models=text)


@needs_engine
def test_a_subcircuit_of_the_user():
    text = "* half\n.subckt HALF in out com\nR1 in out 1k\nR2 out com 1k\n.ends HALF\n"
    parts = (
        ("V1", "Source_Voltage", "10V", {1: "IN", 2: "GND"}),
        ("Q1", "Transistor_NPN", "HALF", {1: "IN", 2: "GND", 3: "OUT"}, {"Simulation pins": "1 3 2"}),
        ("R9", "Resistor", "1MEG", {1: "OUT", 2: "GND"}),
    )
    results = go(sheet(*parts), analysis=Analysis.OP, models=text)
    assert volts(results, "R9", 1) == pytest.approx(5, rel=1e-2)


def test_damaged_results_are_refused():
    for data in (
        b"",
        b"nonsense",
        b"Title: x\nNo. Variables: 2\nNo. Points: 5\nVariables:\n\t0\ttime\ttime\nBinary:\n12",
    ):
        with pytest.raises(RawError):
            read_raw(data)


# -- the project ---------------------------------------------------------------


def test_sources_are_not_parts_of_the_board():
    design = sheet(*DIVIDER)
    plan = plan_board_update(design, build_example().board, skip_problems=True)
    assert not any("V1" in p for p in plan.problems)
    from circuitforge.core.erc import run_erc

    assert not any("V1" in i.text and "footprint" in i.text for i in run_erc(design).issues)


def test_settings_are_saved():
    project = build_example()
    probes = (Probe("i", project.schematic.parts[0].id, "1"),)
    settings = SimSettings(
        Analysis.DC, 1.5, source="net:VCC", supplies=(("+5V", None), ("VCC", 9.5)), probes=probes, models="* é"
    )
    project.schematic.apply({SIM_ID: settings})
    raw = to_dict(project)
    assert from_dict(raw).schematic.sim == settings
    old = to_dict(build_example())
    old["format_version"] = 4
    old["board"]["outline"] = old["board"]["outline"]["corners"]
    del old["board"]["cutouts"]
    del old["schematic"]["simulation"]
    assert from_dict(old).schematic.sim == SimSettings()


@pytest.mark.parametrize(
    "change",
    [
        {"analysis": "magic"},
        {"duration": -1},
        {"duration": "1"},
        {"dc_stop": math.inf},
        {"temperature": math.nan},
        {"supplies": {"VCC": "9"}},
        {"probes": [{"kind": "x", "symbol": "a", "pin": "1"}]},
        {"ac_points": 0},
        {"models": 3},
    ],
)
def test_damaged_settings_are_refused(change):
    raw = to_dict(build_example())
    raw["schematic"]["simulation"].update(change)
    with pytest.raises(ProjectError):
        from_dict(raw)
