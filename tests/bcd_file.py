"""The BCD counter display of a user, as Proteus would save it: a 74LS47, a 7-segment display and a DIP switch."""

from __future__ import annotations

from pathlib import Path

import proteus_file as pf
from proteus_file import Part, Pin, Sheet, Terminal, box

U = 2.54  # Proteus draws on a grid of 100 mil; positions below are multiples of it


def _rows(names: list[tuple[str, str]], x: float, top: float, turn: int, kind: int = 0) -> list[Pin]:
    return [Pin(n, x * U, (top - i) * U, turn, kind, number=p) for i, (n, p) in enumerate(names)]


IC_LEFT = [("A", "7"), ("B", "1"), ("C", "2"), ("D", "6"), ("BI/RBO", "4"), ("RBI", "5"), ("LT", "3")]
IC_RIGHT = [("QA", "13"), ("QB", "12"), ("QC", "11"), ("QD", "10"), ("QE", "9"), ("QF", "15"), ("QG", "14")]
DEVICES = {
    "74LS47": pf.device(
        [
            *_rows(IC_LEFT, -4, 3, 0, 1),
            *_rows(IC_RIGHT, 4, 3, 180, 2),
            Pin("VCC", -5 * U, -6 * U, 0, 7, False, "16"),
            Pin("GND", -4 * U, -6 * U, 0, 7, False, "8"),
        ],
        box(-4 * U, -4 * U, 8 * U, 8 * U),
    ),
    "7SEG-COM-ANODE": pf.device(
        [*_rows([(c, c) for c in "ABCDEFG"], -3, 3, 0), Pin("", 3 * U, 4 * U, 270, number="CA")],
        box(-3 * U, -5 * U, 7 * U, 9 * U),
        about="{PREFIX=7SEG}\n{DESC=Red, 7-Segment Common Anode}",
    ),
    "DIPSW_4": pf.device(
        [
            *_rows([("", str(n)) for n in (1, 2, 3, 4)], -2, 1, 0),
            *_rows([("", str(n)) for n in (8, 7, 6, 5)], 2, 1, 180),
        ],
        box(-2 * U, -3 * U, 4 * U, 5 * U),
        about="{PREFIX=DSW}",
    ),
    "TBLOCK-I2": pf.device(
        [Pin("1", 1 * U, 0, 180, number="1"), Pin("2", 1 * U, -U, 180, number="2")],
        box(-U, -2 * U, 2 * U, 3 * U),
        about="{PREFIX=J}",
    ),
    "RES": pf.device(
        [Pin("1", -1.5 * U, 0, number="1"), Pin("2", 1.5 * U, 0, 180, number="2")],
        box(-1.5 * U, -1, 3 * U, 2),
        about="{PREFIX=R}\n{DESC=Generic resistor symbol}",
    ),
}


def sheet() -> Sheet:
    made = Sheet()

    def wire(*points: tuple[float, float]) -> int:
        made.wires.append([(x * U, y * U) for x, y in points])
        return len(made.wires)

    def part(ref: str, value: str, device: str, x: float, y: float, wires: list[int], pins, turn: int = 0) -> None:
        made.parts.append(Part(ref, value, device, pins, x * U, y * U, turn, 0, wires))

    # The switch: its left side to VCC, its right side to the inputs, with a resistor to ground at each.
    for points in (((-36, 1), (-36, 0)), ((-36, 0), (-36, -1)), ((-36, -1), (-36, -2)), ((-39, 3), (-39, 0), (-36, 0))):
        wire(*points)
    lines = []
    for i, x in enumerate((-26, -22, -18, -14)):
        y = 1 - i
        first = wire((-30, y), (x, y))
        rest = wire((x, y), (-5, y))
        down = wire((x, y), (x, -9))
        lines.append((first, rest, down))
    part(
        "DSW1",
        "DIPSW_4",
        "DIPSW_4",
        -33,
        0,
        [1, 1, 2, 3, *(f for f, _, _ in lines)],
        [("", str(n)) for n in (1, 2, 3, 4, 8, 7, 6, 5)],
    )
    low = [wire((-26, -14), (-22, -14)), wire((-22, -14), (-18, -14)), wire((-18, -14), (-14, -14))]
    ground = wire((-22, -14), (-22, -15), (-25, -15), (-25, -17))
    for i, x in enumerate((-26, -22, -18, -14)):
        part(f"R{12 + i}", "10k", "RES", x, -11.5, [lines[i][2], low[min(i, 2)]], [("1", "1"), ("2", "2")], 270)
    # The decoder. Its test and blanking inputs are tied to VCC.
    tied = [wire((-5, -3), (-7, -3)), wire((-5, -4), (-7, -4)), wire((-5, -5), (-7, -5))]
    wire((-7, -3), (-7, -4)), wire((-7, -4), (-7, -5))
    high = wire((-7, -5), (-7, -7), (-10, -7), (-10, -6))
    right = []
    ends = []
    for i in range(7):
        y, out = 1 - i, 1 - 3 * i
        bend = 8 - (i - 1) if i else 8
        right.append(wire((5, y), (bend + 3, y), (bend + 3, out), (13, out)) if i else wire((5, y), (13, y)))
        seg = 19 + (i if i else 0)
        ends.append(wire((18, out), (seg, out), (seg, y), (26, y)) if i else wire((18, y), (26, y)))
    part(
        "U1",
        "74LS47",
        "74LS47",
        0,
        -2,
        [*(r for _, r, _ in lines), *tied, *right, 0, 0],
        [*IC_LEFT, *IC_RIGHT, ("VCC", "16"), ("GND", "8")],
    )
    for i in range(7):
        part(f"R{i + 1}", "220", "RES", 15.5, 1 - 3 * i, [right[i], ends[i]], [("1", "1"), ("2", "2")])
    top = wire((33, 3), (33, 8))
    part("7SEG1", "7SEG-COM-ANODE", "7SEG-COM-ANODE", 30, -2, [*ends, top], [*((c, c) for c in "ABCDEFG"), ("", "CA")])
    plus, minus = wire((-34, -12), (-32, -12), (-32, -11)), wire((-34, -13), (-31, -13), (-31, -16))
    part("J1", "TBLOCK-I2", "TBLOCK-I2", -36, -12, [plus, minus], [("1", "1"), ("2", "2")])
    made.terminals += [
        Terminal("$TERPOWER", "", -39 * U, 4 * U, 0, 4),
        Terminal("$TERGROUND", "", -25 * U, -18 * U, 0, ground),
        Terminal("$TERPOWER", "", -10 * U, -5 * U, 0, high),
        Terminal("$TERPOWER", "", 33 * U, 9 * U, 0, top),
        Terminal("$TERPOWER", "", -32 * U, -10 * U, 0, plus),
        Terminal("$TERGROUND", "", -31 * U, -17 * U, 0, minus),
    ]
    return made


def write(target: Path) -> Path:
    sheets = [sheet()]
    return pf.write(target, pf.schematic(DEVICES, sheets), pf.parts_list(sheets, {}))
