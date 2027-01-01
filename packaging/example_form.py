"""What an example consists of, for ``make_examples.py`` and ``advanced_examples.py``."""

from __future__ import annotations

from dataclasses import dataclass, field

from circuitforge.core.model import Layer
from circuitforge.core.rules import Limits
from circuitforge.core.schematic import SymbolDef

#: ref: (symbol, value, footprint)
Parts = dict[str, tuple[str | SymbolDef, str, str]]
Place = tuple[float, float, float]  # x mm, y mm, rotation

R, C = "R_0805", "C_0805"
CP5, CP6, CP8 = "CP_Radial_D5.0_P2.00", "CP_Radial_D6.3_P2.50", "CP_Radial_D8.0_P3.50"
T2, T3 = "TerminalBlock_2P_P5.08", "TerminalBlock_3P_P5.08"


def header(pins: int) -> str:
    return f"PinHeader_1x{pins:02d}_P2.54"


def small(value: str) -> tuple[str, str, str]:
    """A chip resistor or a ceramic capacitor."""
    return ("Capacitor", value, C) if value[-1] in "pnu" else ("Resistor", value, R)


def round_cap(value: str, footprint: str) -> tuple[str, str, str]:
    return "Capacitor_Polarised", value, footprint


@dataclass(frozen=True)
class Pair:
    """Two nets that are drawn side by side, from a pair of pads to another one or to a place near it."""

    name: str
    nets: tuple[str, str]  # positive, negative
    ohms: float
    start: str  # the pads, such as "U4.1 U4.3"
    way: tuple[tuple[float, float], ...] = ()  # the line in the middle between them, in mm
    end: str = ""
    tolerance: float = 0.15  # how much longer one of them may be, in mm


@dataclass
class Example:
    title: str
    size: tuple[float, float]  # mm
    parts: Parts
    nets: dict[str, str]  # name: pins
    drawn: dict[str, tuple]  # place in the schematic in steps of 50 mil: x, y, turn, mirrored
    places: dict[str, Place]  # what has its place on the board; the rest is arranged
    level: str = ""  # connectors with their supply symbols pointing away, because the pins are close together
    labels: str = ""  # nets and single pins that get a label instead of a wire
    unused: str = ""
    pages: dict[str, tuple[str, ...]] = field(default_factory=dict)  # sheet: its parts in rows; else one sheet
    sim: dict = field(default_factory=dict)
    probes: str = ""  # such as "U1.3 i:R3.1"
    models: dict[str, tuple[str, str]] = field(default_factory=dict)  # ref: (model, pin order)
    model_text: str = ""
    wide: dict[str, float] = field(default_factory=dict)  # net: trace width in mm
    holes: bool = True
    wired: str = ""  # when this is given, all other nets get labels
    spare: str = ""  # parts whose pins without a connection stay open on purpose
    inner: tuple[str, ...] = ()  # names of the inner copper layers
    planes: dict[Layer, str] = field(default_factory=lambda: {Layer.BOTTOM: "GND"})
    plane_area: tuple[float, float, float, float] | None = None  # left, bottom, right, top; else the whole board
    pours: list[tuple[Layer, str, tuple[float, float, float, float]]] = field(default_factory=list)  # left, bottom, ...
    limits: Limits = field(default_factory=Limits)
    pairs: tuple[Pair, ...] = ()
    #: Traces on the top that are drawn by hand: net, width and points in mm. A point can also be a pad such as "U1.4".
    traces: tuple[tuple[str, float, tuple[str | tuple[float, float], ...]], ...] = ()
    strong: str = ""  # pads with much current, which get several vias to their plane
    belly: str = ""  # pads below chips that lead heat through many vias to the planes
    signal: float = 0.2  # width of traces on boards with inner layers, in mm
    heavy: dict[str, float] = field(default_factory=dict)  # net: width that its traces get where there is room
    seconds: float = 120  # for the traces of these boards
