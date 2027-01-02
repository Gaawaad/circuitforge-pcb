"""Parts of other programs that become parts of the library."""

from __future__ import annotations

from dataclasses import replace

import bcd_file
import pytest

from circuitforge.core import proteus_import
from circuitforge.core.conversion import convert, exchange, foreign
from circuitforge.core.counterparts import NoCounterpart, counterpart
from circuitforge.core.erc import run_erc
from circuitforge.core.netlist import build_netlist
from circuitforge.core.part_search import find, mentioned, recommend, web_searches
from circuitforge.core.schematic import GRID, PinDef, Schematic, Symbol, SymbolDef, Wire
from circuitforge.core.sheet_ops import preview
from circuitforge.core.symbols import symbol_library


def joined(sch: Schematic) -> set[frozenset[tuple[str, str]]]:
    return {frozenset((r.symbol.ref, r.pin.number) for r in n.pins) for n in build_netlist(sch).nets if len(n.pins) > 1}


def drawn(name: str, pins: list[tuple], ref: str = "U1", value: str = "", **more) -> Symbol:
    """A part as the reader of Proteus files makes it. Pins: number, name, x, y and angle."""
    made = tuple(PinDef(n, text, x * GRID, y * GRID, angle, GRID) for n, text, x, y, angle in pins)
    return Symbol(
        "sym_x", ref, value or name, SymbolDef(name, "Proteus", "", ref.rstrip("0123456789"), made, ()), (0, 0), **more
    )


def test_a_bcd_circuit_becomes_parts_of_the_library(tmp_path):
    found = proteus_import.load(bcd_file.write(tmp_path / "BCD.pdsprj"))
    sch = found.project.schematic
    names = {p.ref: p.symbol.name for p in sch.parts}
    assert names["U1"] == "74LS47" and names["DSW1"] == "Switch_DIP_04" and names["J1"] == "Screw_Terminal_01x02"
    assert names["7SEG1"] == "Display_7Segment_Anode" and {names[f"R{i}"] for i in (*range(1, 8), *range(12, 16))} == {
        "Resistor"
    }
    assert not foreign(sch)
    nets = {n.name: {r.label for r in n.pins} for n in build_netlist(sch).nets if n.named}
    assert nets["VCC"] == {"7SEG1.3", "DSW1.1", "DSW1.2", "DSW1.3", "DSW1.4", "J1.1", "U1.16", "U1.3", "U1.4", "U1.5"}
    assert nets["GND"] == {"J1.2", "R12.2", "R13.2", "R14.2", "R15.2", "U1.8"}
    wanted = {"a": "7", "b": "6", "c": "4", "d": "2", "e": "1", "f": "9", "g": "10"}
    u1 = next(p for p in sch.parts if p.ref == "U1")
    outputs = {p.name: p.number for p in u1.symbol.pins}
    for i, (segment, pin) in enumerate(wanted.items(), 1):
        assert {("U1", outputs[segment]), (f"R{i}", "1")} in joined(sch)
        assert {(f"R{i}", "2"), ("7SEG1", pin)} in joined(sch)
    assert not [i for i in run_erc(sch).issues if i.severity == "Error"]
    assert not sch.labels, "everything is still wired"
    # The wires of the inputs stay straight.
    assert {u1.pin_position(p)[1] for p in u1.symbol.pins if p.name in "ABCD"} == {
        s.pin_position(p)[1] for s in sch.parts if s.ref == "DSW1" for p in s.symbol.pins
    }


def test_units_and_names_lead_to_the_real_part():
    amp = drawn("LM358", [("1", "", 4, 0, 180), ("2", "-", 0, 1, 0), ("3", "+", 0, -1, 0), ("4", "V-", 2, -4, 90), ("5", "+", 0, -9, 0), ("6", "-", 0, -7, 0), ("7", "", 4, -8, 180), ("8", "V+", 2, 4, 270)])  # fmt: skip
    found = counterpart(amp)
    assert found.symbol.name.startswith("LM358") and len(found.symbol.pins) == 8
    assert found.pins == {str(n): str(n) for n in range(1, 9)} and not found.pin_map


def test_a_footprint_keeps_its_pads():
    pins = [(c, c, 0, -i, 0) for i, c in enumerate("ABCDEFG")] + [("CA", "", 6, 4, 270)]
    shown = drawn("7SEG-COM-ANODE", pins, "DS1", footprint="7SEG-56")
    found = counterpart(shown, ["A", "B", "C", "D", "E", "F", "G", "CA", "CA1", "DP1"])
    assert found.footprint == "7SEG-56"
    there = {p.number: p.name for p in found.symbol.pins}
    pads = {there[n]: p for n, p in found.pin_map}
    assert (
        pads["A"] == "A" and pads["DP"] == "DP1" and {p for n, p in found.pin_map if there[n] == "CA"} == {"CA", "CA1"}
    )


def test_what_is_not_certain_stays():
    for part in (
        drawn("TIP999", [("1", "", 0, 0, 0), ("2", "", 0, -1, 0), ("3", "", 0, -2, 0)], "Q1"),
        drawn("7SEG", [(c, c, 0, -i, 0) for i, c in enumerate("ABCDEFGH")], "DS1"),
        drawn("74LS47", [(str(n), "XYZ", 0, -n, 0) for n in range(1, 30)]),
    ):
        with pytest.raises(NoCounterpart):
            counterpart(part)


@pytest.mark.parametrize("rotation", (0, 90, 180, 270))
@pytest.mark.parametrize("mirrored", (False, True))
def test_every_turn_keeps_the_connections(rotation, mirrored):
    part = drawn("2N2222", [("B", "B", -3, 0, 0), ("E", "E", 1, -4, 90), ("C", "C", 1, 4, 270)], "Q1", rotation=rotation, mirrored=mirrored)  # fmt: skip
    resistor = symbol_library()["Resistor"]
    sch = Schematic()
    things = {part.id: part}
    for i, pin in enumerate(part.symbol.pins):
        x, y = part.pin_position(pin)
        other = Symbol(f"sym_{i}", f"R{i + 1}", "1k", resistor, (x * 4, y * 4))
        end = other.pin_position(resistor.pins[0])
        things[other.id] = other
        for j, (a, b) in enumerate(
            [((x, y), (x * 2, y * 2)), ((x * 2, y * 2), (end[0], y * 2)), ((end[0], y * 2), end)]
        ):
            if a != b:
                things[f"w{i}{j}"] = Wire(f"w{i}{j}", a, b)
    sch.apply(things)
    before = joined(sch)
    assert len(before) == 3
    found = convert(sch)
    assert found.done == [("Q1", "Transistor_NPN")], found.kept
    sch.apply(found.changes)
    change = {("Q1", "B"): ("Q1", "1"), ("Q1", "E"): ("Q1", "2"), ("Q1", "C"): ("Q1", "3")}
    assert joined(sch) == {frozenset(change.get(p, p) for p in net) for net in before}


def test_a_choice_of_the_user_is_followed():
    part = drawn("MYSTERY", [("1", "", 0, 0, 0), ("2", "", 6, 0, 180)], "X1")
    sch = Schematic()
    sch.apply({part.id: part})
    assert convert(sch).kept[0][0] == "X1"
    chosen = replace(counterpart(drawn("RES", [("1", "", 0, 0, 0), ("2", "", 6, 0, 180)], "R1")), footprint=None)
    assert convert(sch, chosen={part.id: chosen}).done == [("X1", "Resistor")]
    after = preview(sch, exchange(sch, part, chosen))
    assert after.parts[0].id == part.id and after.parts[0].ref == "X1"


@pytest.mark.parametrize(
    ("text", "first"),
    (
        ("7 segment display", "Display_7Segment"),
        ("dip switch 4 bit", "Switch_DIP_04"),
        ("7447", "74LS47"),
        ("relay", "Relay"),
        ("optocoupler", "Optocoupler"),
        ("ldr", "Photoresistor"),
    ),
)
def test_search_recommends(text, first):
    assert recommend(text)[0].name.startswith(first)


def test_search_knows_what_it_does_not_know():
    assert recommend("") == [] and find("TIP999") is None
    assert [s.name for s in mentioned("bcd circuit with a 7447 and 220 ohm, 10k resistors")] == ["74LS47"]
    assert all(link.startswith("https://") and "a+b" in link for _, link in web_searches("a b"))
