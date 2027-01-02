"""What the user wants from a recommendation: the goal, what has to stay, hot parts and strong currents.

How hot a part gets is not in the design. The guess goes by its package and
type, and the user can correct it. None of this replaces a look at the datasheet.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from .calculators import trace_area
from .forms import Shape
from .geometry import Point, bbox_of, local_to_board, point_in_polygon, polygon_area, rotate
from .model import Board, Changes, Component, PadKind, Trace, Zone, new_id
from .noise import Noise
from .ops import rectangle
from .units import mm

RISE = 10.0  # K that a trace may get warmer by its current
COPPER = 35e-6  # m, one ounce
WIDEST = mm(5)  # a wider one should be an area
PIECE = mm(3)  # shorter narrow pieces, such as those into a small pad, do no harm
ROOMY = mm(2.5)  # between parts that are soldered by hand


class Goal(StrEnum):
    BALANCED = "Balanced"
    SMALL = "Smallest board"
    CHEAP = "Lowest cost"
    SOLDER = "Easiest to solder"
    SIGNALS = "Best signals"


class Heat(StrEnum):
    COOL = "Stays cool"
    WARM = "Gets warm"
    HOT = "Gets hot"


#: The distance that heat-sensitive parts and other hot ones keep.
ROOM = {Heat.COOL: 0, Heat.WARM: mm(3), Heat.HOT: mm(5)}
#: Half the side of the copper square that cools a surface-mount part.
COOLING = {Heat.COOL: 0, Heat.WARM: mm(6), Heat.HOT: mm(9)}


@dataclass(frozen=True, slots=True)
class Wishes:
    goal: Goal = Goal.BALANCED
    shapes: tuple[Shape, ...] = ()  # of the board, besides the one it has
    largest: tuple[int, int] | None = None
    grid: int = mm(1)  # sizes of the board are rounded up to this
    layers: int | None = None  # None lets the program recommend them
    advise: bool = False  # whether to look at other numbers of layers
    locked: frozenset[str] = frozenset()  # parts and holes
    heat: Mapping[str, Heat] = field(default_factory=dict)  # by part, without those that stay cool
    currents: Mapping[str, float] = field(default_factory=dict)  # by net, in A
    noise: Mapping[str, Noise] = field(default_factory=dict)  # by part, without those that do not matter
    fast: frozenset[str] | None = None  # nets with fast signals, or None when nobody has looked

    @property
    def gap(self) -> int | None:
        return ROOMY if self.goal is Goal.SOLDER else None


_HOT = re.compile(
    r"TO-?(?:220|247|252|263|3P?)(?!\d)|D2?PAK|SOT-?223|(?:^|\W)L?M?(?:78|79)\d\d|LM(?:317|338|350|1117)|AMS1117|L29[38]"
)
_WARM = re.compile(
    r"D_?SM[ABC](?:\W|$)|DO-?(?:41|201|214)|TPS5\d|LM25\d\d|XL\d{4}|MP\d{4}|DRV8|TMC\d|A49\d\d|(?:^|\W)AP\d{4}|LM386|TDA\d|PAM8|MCP73|TP40\d\d"
)
_SENSITIVE = re.compile(
    r"(?:^|\W|_)CP_|ELECTROLYTIC|TANTAL|CRYSTAL|OSCILLATOR|BATTERY|THERMISTOR|NTC|TMP\d|LM35|DS18B|DHT|BM[EP]\d|SHT\d"
)


def _words(comp: Component) -> str:
    return f"{comp.value} {comp.footprint.name} {comp.footprint.category}".upper()


def guess_heat(board: Board) -> dict[str, Heat]:
    """The parts that probably get warm, by their package and type."""
    found: dict[str, Heat] = {}
    for comp in board.components:
        if not comp.pad_nets or comp.ref[:1].upper() in "JHCR":
            continue
        words = _words(comp)
        if _HOT.search(words):
            found[comp.id] = Heat.HOT
        elif _WARM.search(words):
            found[comp.id] = Heat.WARM
    return found


def is_sensitive(comp: Component) -> bool:
    """Whether heat harms a part or makes it wrong."""
    return bool(comp.pad_nets and _SENSITIVE.search(_words(comp)))


def far_apart(parts: Iterable[Component], heat: Mapping[str, Heat]) -> list[tuple[str, str, int]]:
    """Pairs of parts that should keep a distance, and how much."""
    parts = list(parts)
    pairs = []
    for a in parts:
        if room := ROOM[heat.get(a.id, Heat.COOL)]:
            for b in parts:
                hot = b.id in heat
                if a.id != b.id and ((hot and a.id < b.id) or (is_sensitive(b) and not hot)):
                    pairs.append((a.id, b.id, room))
    return pairs


def width_for(amps: float) -> int:
    """The least width of a trace on an outer layer, after IPC-2221, in steps of 0.05 mm."""
    if amps <= 0:
        return 0
    step = mm(0.05)
    return min(WIDEST, -(-round(trace_area(amps, RISE) / COPPER * 1e9) // step) * step)


def widths_for(currents: Mapping[str, float]) -> dict[str, int]:
    return {net: width for net, amps in currents.items() if (width := width_for(amps))}


def too_thin(board: Board, currents: Mapping[str, float], planes: Iterable[str]) -> dict[str, int]:
    """The narrowest long piece of each net that is narrower than its current needs."""
    planes = set(planes)
    found: dict[str, int] = {}
    wanted = {n: w for n, w in widths_for(currents).items() if n not in planes}
    for trace in board.traces:
        need = wanted.get(trace.net or "", 0)
        if need and trace.width < 0.95 * need and _length(trace) >= PIECE:
            assert trace.net
            found[trace.net] = min(trace.width, found.get(trace.net, trace.width))
    return found


def _length(trace: Trace) -> float:
    return ((trace.end[0] - trace.start[0]) ** 2 + (trace.end[1] - trace.start[1]) ** 2) ** 0.5


# -- copper areas --------------------------------------------------------------


def cooling_areas(board: Board, heat: Mapping[str, Heat]) -> Changes:
    """Copper around the large pad of each hot surface-mount part, which carries the heat away."""
    assert board.outline
    x0, y0, x1, y1 = bbox_of(board.outline.points)
    changes: Changes = {}
    for comp in board.components:
        reach = COOLING[heat.get(comp.id, Heat.COOL)]
        if not reach:
            continue
        pads = [p for p in board.pads(comp) if p.kind is PadKind.SMD and p.net]
        sizes = sorted(((_box(p.shape.bbox), k) for k, p in enumerate(pads)), reverse=True)
        if len(sizes) < 2 or sizes[0][0] < 1.5 * sizes[1][0]:
            continue  # no pad is there for the heat
        pad = pads[sizes[0][1]]
        x, y = pad.center
        if any(
            z.net == pad.net and z.layer is comp.side and point_in_polygon(pad.center, z.points) for z in board.zones
        ):
            continue
        corners = rectangle((max(x0, x - reach), max(y0, y - reach)), (min(x1, x + reach), min(y1, y + reach)))
        above = max((z.priority for z in board.zones if z.layer is comp.side), default=-1) + 1
        zone = Zone(new_id("zon"), comp.side, corners, pad.net, priority=above)
        changes[zone.id] = zone
    return changes


def _box(box: Sequence[int]) -> float:
    return float(box[2] - box[0]) * (box[3] - box[1])


def zones_along(old: Board, new: Board, whole: float) -> Changes:
    """Small copper areas that belong to one part go where the part goes."""
    changes: Changes = {}
    for zone in old.zones:
        if not zone.net or abs(polygon_area(zone.points)) >= whole or new.objects.get(zone.id) != zone:
            continue
        owners: dict[str, float] = {}
        for comp in old.components:
            for pad in old.pads(comp):
                if pad.net == zone.net and point_in_polygon(pad.center, zone.points):
                    owners[comp.id] = max(owners.get(comp.id, 0.0), _box(pad.shape.bbox))
        if not owners:
            continue
        key = max(owners, key=lambda k: (owners[k], k))
        before, after = old.objects[key], new.objects.get(key)
        if isinstance(before, Component) and isinstance(after, Component) and before != after:
            changes[zone.id] = replace(zone, points=tuple(_moved(p, before, after) for p in zone.points))
    return changes


def _moved(p: Point, before: Component, after: Component) -> Point:
    mirrored = before.side is not after.side
    x, y = rotate((p[0] - before.position[0], p[1] - before.position[1]), -before.rotation)
    return local_to_board((x, y), after.position, after.rotation, mirrored)
