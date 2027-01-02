"""Guessing which pin is which when the user puts another part in the place of one."""

import pytest

from circuitforge.ai.drafts import to_library
from circuitforge.core.counterparts import NoCounterpart, spellings
from circuitforge.core.drafting import Circuit, DraftNet, DraftPart
from circuitforge.core.pin_matching import guess_pins, links_in_circuit, matched
from circuitforge.core.schematic import PinDef, Symbol
from circuitforge.core.symbols import symbol_library

SEGMENTS = {"1": "7", "2": "6", "3": "4", "4": "2", "5": "1", "6": "9", "7": "10"}
DISPLAY = symbol_library()["Display_7Segment_Anode"]


def pins(*given) -> list[PinDef]:
    return [PinDef(number, name, 0, 0, 0, 0) for number, name in given]


@pytest.mark.parametrize("name", ["{}", "Q{}", "SEG {}", "seg{}"])
def test_segments_are_known_by_many_names(name):
    old = pins(*((str(i), name.format(c)) for i, c in enumerate("ABCDEFG", 1)))
    assert guess_pins(old, DISPLAY.pins) == SEGMENTS


def test_pins_without_names_are_known_by_the_chip_behind_the_resistors():
    from dataclasses import replace

    block = replace(DISPLAY, name="7SEG", pins=tuple(pins(*((str(i), "") for i in range(1, 9)))))
    driver = replace(DISPLAY, name="47", pins=tuple(pins(*((str(i), c) for i, c in enumerate("abcdefg", 9)))))
    parts = [DraftPart("DS1", block), DraftPart("U1", driver)]
    nets = [DraftNet("VCC", (("DS1", "8"),))]
    for i in range(1, 8):
        parts.append(DraftPart(f"R{i}", symbol_library()["Resistor"]))
        nets += [DraftNet(f"A{i}", (("U1", str(8 + i)), (f"R{i}", "1")))]
        nets += [DraftNet(f"B{i}", ((f"R{i}", "2"), ("DS1", str(i))))]
    links = links_in_circuit(Circuit(parts, nets), "DS1")
    assert links["1"].text == "R1.2, then U1.9 (a)" and links["8"].supply == "VCC"
    found = guess_pins(block.pins, DISPLAY.pins, links)
    assert found == SEGMENTS | {"8": "3"}
    part = Symbol("DS1", "DS1", "", block, (0, 0))
    assert matched(part, DISPLAY, found).dropped == ()
    with pytest.raises(NoCounterpart):
        matched(part, DISPLAY, {})


def test_pins_that_are_left_out_lose_their_connection():
    resistor, led = symbol_library()["Resistor"], symbol_library()["Connector_03"]
    circuit = Circuit([DraftPart("X1", led), DraftPart("R1", resistor)], [DraftNet("N", (("X1", "3"), ("R1", "1")))])
    match = matched(Symbol("X1", "X1", "", led, (0, 0)), resistor, {"1": "1", "2": "2"})
    assert match.dropped == ("3",)
    assert circuit.with_part("X1", match).nets == [DraftNet("N", (("R1", "1"),))]


def test_a_footprint_without_enough_pads_is_changed():
    small, large = symbol_library()["Connector_02"], symbol_library()["Connector_04"]
    part = Symbol("J1", "J1", "", small, (0, 0), footprint="PinHeader_1x02_P2.54")
    match = matched(part, large, {"1": "1", "2": "2"}, {"1", "2"})
    assert match.footprint != part.footprint and match.missing == ("3", "4")


def test_a_lost_first_character_is_found():
    assert "74LS47" in spellings("4LS47") and "74017" not in spellings("4017")


@pytest.mark.parametrize("numbers", [("1", "8"), ("1", "16")])
def test_a_switch_gets_as_many_switches_as_its_name_says(numbers):
    switch = DraftPart("DSW1", symbol_library()["Switch_DIP_08"], "DIPSW_4")
    circuit, _, _ = to_library(Circuit([switch], [DraftNet("N", tuple(("DSW1", n) for n in numbers))]))
    assert circuit.parts[0].symbol.name == "Switch_DIP_04"
    assert circuit.nets[0].pins == (("DSW1", "1"), ("DSW1", "8"))
    circuit, _, _ = to_library(Circuit([switch], [DraftNet("N", (("DSW1", "1"), ("DSW1", "12")))]))
    assert circuit.parts[0].symbol.name == ("Switch_DIP_08")
