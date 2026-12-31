"""The example project: a 555 LED blinker, drawn, placed and routed.

The timer runs as an astable oscillator. With R1 = 1 k, R2 = 68 k and
C1 = 10 uF the usual formula f = 1.44 / ((R1 + 2 R2) C1) gives about 1 Hz.
R3 = 470 ohm keeps the LED current near 12 mA from a 9 V supply, assuming a
2 V LED and an output high level about 1.5 V below the supply.
"""

from __future__ import annotations

from dataclasses import replace

from . import ops, sheet_ops
from .document import Document
from .geometry import Point
from .library import builtin_library
from .model import BoardInfo, Component, Layer, Trace, new_id
from .project import Project
from .schematic import GRID, SIM_ID, Schematic, Symbol
from .simulation import Analysis, Probe, SimSettings
from .symbols import builtin_symbols
from .units import mil, mm

WIDTH, HEIGHT = mil(2000), mil(1400)

#: reference: (footprint, value, x mil, y mil, rotation)
PARTS: dict[str, tuple[str, str, int, int, float]] = {
    "U1": ("DIP-8_W7.62", "NE555", 950, 700, 0),
    "J1": ("TerminalBlock_2P_P5.08", "9V DC", 300, 700, 270),
    "R1": ("R_0805", "1k", 1300, 900, 270),
    "R2": ("R_0805", "68k", 1300, 625, 270),
    "R3": ("R_0805", "470", 600, 550, 0),
    "C1": ("CP_Radial_D6.3_P2.50", "10uF 25V", 1500, 500, 270),
    "C2": ("C_0805", "10n", 1200, 400, 270),
    "C3": ("C_0805", "100n", 950, 1125, 180),
    "D1": ("LED_THT_D5.0", "Red", 600, 250, 0),
    "H1": ("MountingHole_M3", "", 150, 150, 0),
    "H2": ("MountingHole_M3", "", 1850, 150, 0),
    "H3": ("MountingHole_M3", "", 1850, 1250, 0),
    "H4": ("MountingHole_M3", "", 150, 1250, 0),
}

NETS: dict[str, list[str]] = {
    "VCC": ["J1.1", "U1.8", "U1.4", "R1.1", "C3.1"],
    "GND": ["J1.2", "U1.1", "C1.2", "C2.2", "C3.2", "D1.1"],
    "DISCH": ["U1.7", "R1.2", "R2.1"],
    "TIMING": ["U1.2", "U1.6", "R2.2", "C1.1"],
    "CTRL": ["U1.5", "C2.1"],
    "OUT": ["U1.3", "R3.2"],
    "LED_A": ["R3.1", "D1.2"],
}

T, B = Layer.TOP, Layer.BOTTOM

#: (net, layer, width mm, path). A path point is a pad name or (x, y) in mils.
ROUTES: list[tuple[str, Layer, float, list[str | tuple[int, int]]]] = [
    ("CTRL", T, 0.3, ["U1.5", (1200, 450), (1200, 425), "C2.1"]),
    ("OUT", T, 0.4, ["U1.3", (725, 650), (625, 550), "R3.2"]),
    ("LED_A", T, 0.4, ["R3.1", (575, 550), (575, 325), "D1.2"]),
    ("DISCH", T, 0.3, ["U1.7", (1200, 750), (1300, 650), "R2.1"]),
    ("DISCH", T, 0.3, [(1200, 750), (1300, 850), (1300, 875), "R1.2"]),
    ("TIMING", B, 0.3, ["U1.2", (1000, 750), "U1.6"]),
    ("TIMING", T, 0.3, ["U1.6", (1225, 650), (1275, 600), (1300, 600), "R2.2"]),
    ("TIMING", T, 0.3, ["R2.2", (1300, 600), (1450, 600), (1500, 550), "C1.1"]),
    ("VCC", B, 0.6, ["J1.1", (550, 800), "U1.4"]),
    ("VCC", T, 0.6, ["U1.4", "U1.8"]),
    ("VCC", T, 0.6, ["U1.8", (1200, 850), (1275, 925), (1300, 925), "R1.1"]),
    ("VCC", T, 0.6, ["U1.8", (1100, 1000), (975, 1125), "C3.1"]),
    ("GND", B, 0.6, ["J1.2", (300, 500), "D1.1"]),
    ("GND", T, 0.6, ["J1.2", (550, 850), "U1.1"]),
    ("GND", T, 0.6, ["U1.1", (800, 1000), (925, 1125), "C3.2"]),
    ("GND", B, 0.6, ["D1.1", (625, 325), (1150, 325)]),
    ("GND", T, 0.6, [(1150, 325), (1200, 375), "C2.2"]),
    ("GND", B, 0.6, [(1150, 325), (1375, 325), (1500, 450), "C1.2"]),
]
#: (net, x mil, y mil)
VIAS: list[tuple[str, int, int]] = [("GND", 1150, 325)]


#: reference: (symbol, x, y, rotation) in 50 mil steps on the sheet
SYMBOLS: dict[str, tuple[str, int, int, int]] = {
    "U1": ("NE555", 110, 80, 0),
    "J1": ("Connector_02", 58, 80, 0),
    "R1": ("Resistor", 90, 86, 270),
    "R2": ("Resistor", 90, 74, 270),
    "R3": ("Resistor", 134, 84, 180),
    "C1": ("Capacitor_Polarised", 90, 62, 270),
    "C2": ("Capacitor", 124, 72, 270),
    "C3": ("Capacitor", 72, 80, 270),
    "D1": ("LED", 142, 78, 90),
}
SUPPLIES = [("VCC", 90, 92), ("VCC", 100, 90), ("VCC", 72, 88)]
SUPPLIES += [("GND", x, y) for x, y in ((90, 58), (118, 68), (124, 68), (142, 74), (72, 76), (66, 76))]
WIRES = [
    [(90, 92), (90, 90)],
    [(100, 90), (100, 82), (102, 82)],
    [(100, 84), (102, 84)],
    [(90, 82), (90, 78)],
    [(90, 80), (102, 80)],
    [(102, 78), (98, 78), (98, 70), (90, 70)],
    [(98, 76), (102, 76)],
    [(90, 70), (90, 66)],
    [(118, 84), (130, 84)],
    [(138, 84), (142, 84), (142, 82)],
    [(118, 80), (124, 80), (124, 76)],
    [(118, 76), (118, 68)],
    [(61, 82), (66, 82), (66, 86), (72, 86)],
    [(72, 88), (72, 84)],
    [(61, 80), (66, 80), (66, 76)],
]
LABELS = [("DISCH", 92, 80), ("TIMING", 91, 70), ("OUT", 121, 84), ("LED_A", 138, 84), ("CTRL", 119, 80)]


def _draw_schematic(sch: Schematic) -> dict[str, str]:
    """Fill the sheet and return the symbol id of each part."""

    def at(x: int, y: int) -> Point:
        return (x * GRID, y * GRID)

    library = builtin_symbols()
    ids: dict[str, str] = {}
    for ref, (name, x, y, rotation) in SYMBOLS.items():
        key, changes = sheet_ops.add_symbol(sch, library[name], at(x, y), rotation)
        part = changes[key]
        assert isinstance(part, Symbol)
        footprint, value = PARTS[ref][:2]
        sch.apply({key: replace(part, ref=ref, value=value, footprint=footprint)})
        ids[ref] = key
    for name, x, y in SUPPLIES:
        sch.apply(sheet_ops.add_symbol(sch, library[name], at(x, y))[1])
    for path in WIRES:
        sch.apply(sheet_ops.add_wires(at(x, y) for x, y in path))
    for name, x, y in LABELS:
        sch.apply(sheet_ops.add_label(at(x, y), name))
    probes = (Probe("v", ids["U1"], "3"), Probe("v", ids["U1"], "2"))  # OUT and TIMING
    sch.apply({SIM_ID: SimSettings(Analysis.TRAN, duration=5.0, probes=probes)})
    sch.revision = 0
    return ids


def build_example(routed: bool = True) -> Project:
    project = Project(editor={"grid": mil(25), "units": "mil"})
    doc = Document(project.board)
    board = doc.design
    library = builtin_library()
    doc.execute("Info", {"info": BoardInfo("555 LED blinker", "A", "")})
    doc.execute("Outline", ops.set_outline(ops.rectangle((0, 0), (WIDTH, HEIGHT))))
    symbols = _draw_schematic(project.schematic)
    ids: dict[str, str] = {}
    for ref, (footprint, value, x, y, rotation) in PARTS.items():
        ids[ref], changes = ops.add_component(
            board, library[footprint], (mil(x), mil(y)), rotation, value=value, ref=ref
        )
        part = changes[ids[ref]]
        assert isinstance(part, Component)
        doc.execute("Place", {part.id: replace(part, symbol=symbols.get(ref))})
    nets: dict[str, str] = {}
    for name, pads in NETS.items():
        nets[name], changes = ops.create_net(board, name)
        doc.execute("Net", changes)
        pairs = [(ids[ref], number) for ref, number in (p.split(".") for p in pads)]
        doc.execute("Assign", ops.assign_pads(board, pairs, nets[name]))
    if routed:
        centers: dict[str, Point] = {p.label: p.center for p in board.all_pads()}

        def at(point: str | tuple[int, int]) -> Point:
            return centers[point] if isinstance(point, str) else (mil(point[0]), mil(point[1]))

        for name, layer, width, path in ROUTES:
            points = [at(p) for p in path]
            for a, b in zip(points, points[1:], strict=False):
                trace = Trace(new_id("trc"), layer, a, b, mm(width), nets[name])
                doc.execute("Route", {trace.id: trace})
        for name, x, y in VIAS:
            _, changes = ops.add_via((mil(x), mil(y)), mm(0.8), mm(0.4), nets[name])
            doc.execute("Via", changes)
        _, changes = ops.board_zone(board, Layer.BOTTOM, nets["GND"])
        doc.execute("Ground plane", changes)
    board.revision = 0
    return project
