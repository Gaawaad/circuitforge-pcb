"""Where a board meets the world: its inputs, outputs, supplies and controls, and the edges where they belong.

What a connector is for follows from its own words ("Audio in"), from what its
nets reach in the schematic, and from the names of these nets, in this order.
It stays a guess, so the user can correct it.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from enum import StrEnum

from .edge import Rim
from .geometry import Point, bbox_of, point_in_polygon
from .model import Board, Component, PadKind, natural_key
from .placing import free_places
from .schematic import PinType, Schematic
from .symbols import is_ground, is_supply, pin_way
from .units import mm

Place = tuple[int, int, int]  # x, y, quarter turns


class Role(StrEnum):
    POWER = "Power in"
    INPUT = "Input"
    OUTPUT = "Output"
    BOTH = "In and out"
    CONTROL = "Control"
    JUMPER = "Jumper"
    LIGHTS = "Lights"


class Side(StrEnum):
    AUTO = "Automatic"
    LEFT = "Left"
    RIGHT = "Right"
    TOP = "Top"
    BOTTOM = "Bottom"
    ANYWHERE = "Anywhere"
    STAY = "Where it is"


#: The direction from the middle of the board to each side.
OUTWARD: dict[Side, Point] = {Side.LEFT: (-1, 0), Side.RIGHT: (1, 0), Side.TOP: (0, 1), Side.BOTTOM: (0, -1)}
EDGES = tuple(OUTWARD)

CONNECTORS = ("J", "P", "X", "CN", "CON")
CONTROLS = ("RV", "SW", "S", "BTN", "ENC", "POT")
GROUPS = ("Connectors", "Pin headers")
#: How many parts a signal may pass on its way from a connector to the circuit that uses it.
FAR = 4
ROW = 3  # this many equal lights in a line were put there on purpose
EDGE_STEP = mm(0.5)
#: What may remain between a connector and the edge in front of it.
AT_EDGE = mm(3)
#: A connector whose body reaches this much farther to one side than to the other opens to that side.
OPENING = mm(1.5)

_IN_WORDS = re.compile(r"\b(?:in|input|inputs|mic|microphone|sensor|sensors|antenna|keypad|buttons?|probe)\b", re.I)
_OUT_WORDS = re.compile(
    r"\b(?:out|output|outputs|speaker|headphones?|motor|motors|relay|load|fan|pump|lamp|leds?|heater|display|buzzer|servo)\b",
    re.I,
)
_IN_NET = re.compile(r"(?:^|[_\W])(?:A?IN|INPUT|MIC|SENSE|SENSOR|RXD?|BTN|BUTTON)\d*[+-]?(?:$|[_\W])", re.I)
_OUT_NET = re.compile(r"(?:^|[_\W])(?:A?OUT|OUTPUT|SPEAKER|SPK|MOTOR|TXD?|PWM|LED)\d*[+-]?(?:$|[_\W])", re.I)


@dataclass(frozen=True, slots=True)
class Port:
    """One connector or control, or a row of lights that belong together."""

    ids: tuple[str, ...]
    ref: str
    text: str  # the value
    role: Role
    why: str
    side: Side = Side.AUTO

    @property
    def key(self) -> str:
        return self.ids[0]


def find_ports(board: Board, sheet: Schematic | None = None) -> list[Port]:
    """What on the board is for somebody or something outside, with a guess what for."""
    world = _World(board, sheet)
    found = []
    for comp in sorted(board.components, key=lambda c: (natural_key(c.ref), c.id)):
        prefix = re.match(r"[A-Za-z]*", comp.ref)[0].upper()  # type: ignore[index]
        if not comp.pad_nets or re.search(r"crystal|oscillator|resonator", _words(comp), re.I):
            continue
        if prefix in CONTROLS or (comp.footprint.category in GROUPS and prefix not in CONNECTORS):
            role, why = Role.CONTROL, "People reach for it"
        elif prefix in CONNECTORS or comp.footprint.category in GROUPS:
            role, why = world.role(comp)
        else:
            continue
        side = Side.STAY if _over_the_edge(board, comp) else Side.AUTO
        if side is Side.STAY:
            why += ". It reaches over the edge on purpose, so it stays"
        found.append(Port((comp.id,), comp.ref, comp.value, role, why, side))
    return found + _lights(board)


def _words(comp: Component) -> str:
    return f"{comp.value} {comp.footprint.name} {comp.footprint.category}"


def _over_the_edge(board: Board, comp: Component) -> bool:
    """A connector that sticks out over the edge, with all of its pads on the board."""
    if board.outline is None:
        return False
    edge = board.outline.points
    pads = board.pads(comp)
    return all(point_in_polygon(p.center, edge) for p in pads) and not all(
        point_in_polygon(p, edge) for p in comp.courtyard()
    )


def _lights(board: Board) -> list[Port]:
    """Rows of equal lights. One light alone has no place of its own."""
    rim = board.rim
    lines: dict[tuple, list[Component]] = defaultdict(list)
    for comp in board.components:
        if not comp.pad_nets or not re.search(r"(?:^|[^A-Z])LEDS?(?:$|[^A-Z])", _words(comp).upper()):
            continue
        if rim and all(rim.contains(p) for p in comp.courtyard()):
            for axis in (0, 1):
                lines[comp.footprint.name, comp.side, axis, comp.position[axis]].append(comp)
    found, used = [], set()
    for _, row in sorted(lines.items(), key=lambda item: (-len(item[1]), str(item[0]))):
        row = sorted((c for c in row if c.id not in used), key=lambda c: (natural_key(c.ref), c.id))
        if len(row) < ROW:
            continue
        used |= {c.id for c in row}
        ids = tuple(c.id for c in row)
        why = f"{len(row)} lights in a line, so they stay together"
        found.append(Port(ids, f"{row[0].ref} to {row[-1].ref}", row[0].value, Role.LIGHTS, why, Side.STAY))
    return found


class _World:
    """What the nets of a board lead to."""

    def __init__(self, board: Board, sheet: Schematic | None) -> None:
        self.board = board
        self.names = {n.id: n.name for n in board.nets}
        self.supplies = {n for n, name in self.names.items() if is_supply(name)}
        symbols = {s.id: s for s in sheet.parts} if sheet else {}
        #: net -> (part, pad)
        self.on_net: dict[str, list[tuple[Component, str]]] = defaultdict(list)
        self.pins: dict[tuple[str, str], tuple[PinType, str]] = {}
        for comp in board.components:
            for number, net in comp.pad_nets:
                self.on_net[net].append((comp, number))
            if symbol := symbols.get(comp.symbol or ""):
                for pin in symbol.symbol.pins:
                    self.pins[comp.id, symbol.pad_for(pin.number)] = (pin.type, pin.name)
            else:
                for pad in comp.footprint.pads:
                    self.pins[comp.id, pad.number] = (PinType.UNSPECIFIED, pad.name)

    def way(self, comp: Component, number: str) -> str:
        """Whether a pin gives a signal ("out"), takes one ("in"), does both, or does not say."""
        kind, name = self.pins.get((comp.id, number), (PinType.UNSPECIFIED, ""))
        if kind in (PinType.OUTPUT, PinType.TRI_STATE, PinType.OPEN_COLLECTOR, PinType.POWER_OUT):
            return "out"
        if kind is PinType.INPUT:
            return "in"
        if kind is PinType.BIDIRECTIONAL:
            return "both"
        if comp.footprint.prefix.upper() == "Q" or re.match(r"Q\d", comp.ref):
            return {"C": "out", "D": "out", "B": "in", "G": "in"}.get(name.upper(), "")
        return pin_way(name) if len(comp.footprint.pad_numbers) > 3 else ""

    def signal(self, start: Component, net: str) -> str:
        """What the circuit does with a net that leaves the board at ``start``."""
        seen, nets = {net}, [net]
        for _ in range(FAR):
            ways, further = set(), []
            for one in nets:
                for comp, number in self.on_net[one]:
                    if comp.id == start.id or _is_connector(comp):
                        continue
                    if way := self.way(comp, number):
                        ways.add(way)
                    elif _passes(comp):
                        further += [n for _, n in comp.pad_nets if n not in seen and n not in self.supplies]
            if ways:
                # Where an output drives a net, the inputs on it only listen to the same signal.
                return "both" if "both" in ways else "out" if "out" in ways else "in"
            nets = sorted(set(further))
            seen |= set(nets)
        name = self.names.get(net, "")
        return "in" if _IN_NET.search(name) else "out" if _OUT_NET.search(name) else ""

    def role(self, comp: Component) -> tuple[Role, str]:
        nets = {n for _, n in comp.pad_nets}
        signals = sorted(nets - self.supplies)
        said_in, said_out = bool(_IN_WORDS.search(comp.value)), bool(_OUT_WORDS.search(comp.value))
        if signals and said_in != said_out:
            return (Role.INPUT if said_in else Role.OUTPUT), f"It is called “{comp.value}”"
        if not signals:
            powers = [n for n in nets if not is_ground(self.names[n])]
            driven = [n for n in powers if any(self.way(c, k) == "out" for c, k in self.on_net[n] if c.id != comp.id)]
            if driven:
                return Role.OUTPUT, f"The board makes {self.names[sorted(driven)[0]]} itself"
            return Role.POWER, "It only has supply pins"
        if len(nets) == len(signals) == 2 and len(comp.footprint.pad_numbers) == 2:
            return Role.JUMPER, "Two pins without ground or supply"
        ways = [self.signal(comp, n) for n in signals]
        ins, outs, both = ways.count("in"), ways.count("out"), ways.count("both")
        if both or (ins and outs and min(ins, outs) * 3 >= max(ins, outs)):
            return Role.BOTH, "Its signals go both ways"
        if ins or outs:
            role = Role.INPUT if ins > outs else Role.OUTPUT
            return role, f"The circuit {'takes' if role is Role.INPUT else 'gives'} its signals"
        return Role.BOTH, "The circuit does not show which way its signals go"


def _is_connector(comp: Component) -> bool:
    return comp.footprint.category in GROUPS and not comp.ref.upper().startswith(("RV", "R"))


def _passes(comp: Component) -> bool:
    """Whether a signal goes on behind this part, as it does behind a resistor."""
    return len(comp.pad_nets) in (2, 3) and comp.footprint.prefix.upper() not in ("Q", "U") and comp.ref[:1] not in "QU"


# -- the edges -----------------------------------------------------------------


def opening(comp: Component) -> Point | None:
    """The direction on the board in which a connector is plugged in. None when that is from above."""
    plated = [(p.x, p.y) for p in comp.footprint.pads if p.kind is not PadKind.HOLE]
    if not plated:
        return None
    x0, y0, x1, y1 = comp.footprint.courtyard
    px0, py0, px1, py1 = bbox_of(plated)
    reach: dict[Point, int] = {(-1, 0): px0 - x0, (1, 0): x1 - px1, (0, -1): py0 - y0, (0, 1): y1 - py1}
    way = max(reach, key=lambda w: reach[w])
    if "terminalblock" in comp.footprint.name.lower():
        way = (0, -1)  # where the wires go in, here and in KiCad's library, although the body hardly shows it
    elif reach[way] - reach[-way[0], -way[1]] < OPENING:
        return None
    here, there = comp.to_board((0, 0)), comp.to_board((way[0] * mm(1), way[1] * mm(1)))
    dx, dy = there[0] - here[0], there[1] - here[1]
    return (int(math.copysign(1, dx)), 0) if abs(dx) >= abs(dy) else (0, int(math.copysign(1, dy)))


def upright(comp: Component) -> Component:
    """Turned to the closest quarter, so that it is in line with the edges."""
    turn = round(comp.rotation / 90) * 90 % 360
    return comp if comp.rotation == turn else replace(comp, rotation=turn)


def edge_turns(comp: Component, side: Side) -> list[int]:
    """The quarter turns that let a part open to a side. One that is plugged in from above lies along the edge."""
    out, turns = OUTWARD[side], []
    for turn in range(4):
        turned = replace(comp, rotation=(comp.rotation + 90 * turn) % 360)
        way = opening(turned)
        x0, y0, x1, y1 = bbox_of(turned.courtyard())
        depth, width = (x1 - x0, y1 - y0) if out[0] else (y1 - y0, x1 - x0)
        if way == out or (way is None and depth <= width):
            turns.append(turn)
    return turns


def edge_places(board: Board, comp: Component, sides: Iterable[Side], step: int = mm(1)) -> list[Place]:
    """Every free place at these sides where the part touches the edge. ``comp`` itself is not in the way.

    Works for boards of any shape: the part is pushed outwards until its next step would leave the board."""
    rim = board.rim
    if rim is None:
        return []
    places: list[Place] = []
    for side in EDGES:  # in this order neighbours in the list are mostly neighbours on the board
        if side not in sides:
            continue
        for turn in edge_turns(comp, side):
            turned = replace(comp, position=(0, 0), rotation=(comp.rotation + 90 * turn) % 360)
            places += [(x, y, turn) for x, y in _pushed(rim, turned, OUTWARD[side], free_places(board, turned), step)]
    return places


def _pushed(rim: Rim, comp: Component, out: Point, free: Callable[[Point], bool], step: int) -> list[Point]:
    yard = comp.courtyard()
    box, area = bbox_of(yard), rim.box
    axis = 0 if out[0] else 1  # the direction towards the edge
    along = 1 - axis
    sign = out[axis]
    outermost = area[axis + 2] - box[axis + 2] if sign > 0 else area[axis] - box[axis]
    outermost = math.floor(outermost * sign / EDGE_STEP) * EDGE_STEP * sign
    depth = (area[axis + 2] - area[axis]) - (box[axis + 2] - box[axis])
    first = math.ceil((area[along] - box[along]) / step) * step
    last = area[along + 2] - box[along + 2]
    found = []
    for t in range(first, last + 1, step):
        for k in range(max(0, depth // EDGE_STEP) + 1):
            s = outermost - sign * k * EDGE_STEP
            at = (s, t) if axis == 0 else (t, s)
            if all(point_in_polygon((x + at[0], y + at[1]), rim.outer) for x, y in yard):
                if free(at) and _room_ahead(rim, yard, at, out) <= AT_EDGE:
                    found.append(at)
                break
    return found


def _room_ahead(rim: Rim, yard: tuple[Point, ...], at: Point, out: Point) -> float:
    """How far the edge is from the middle of the side that faces it."""
    x0, y0, x1, y1 = (v + at[i % 2] for i, v in enumerate(bbox_of(yard)))
    axis = 0 if out[0] else 1
    middle = ((y0 + y1) / 2, (x0 + x1) / 2)[axis]
    start = (x0, y0, x1, y1)[axis + (2 if out[axis] > 0 else 0)]
    best = math.inf
    for a, b in rim.lines:
        p, q = a[1 - axis], b[1 - axis]
        if p != q and min(p, q) <= middle <= max(p, q):
            cut = a[axis] + (b[axis] - a[axis]) * (middle - p) / (q - p)
            gap = (cut - start) * out[axis]
            if gap > -mm(0.1):
                best = min(best, max(0.0, gap))
    return best


def side_of(board: Board, comp: Component) -> Side | None:
    """The side of the board where a connector stands and opens outwards, or None when it does neither."""
    rim = board.rim
    if rim is None:
        return None
    way, yard = opening(comp), comp.courtyard()
    gaps = {side: _room_ahead(rim, yard, (0, 0), out) for side, out in OUTWARD.items() if way is None or way == out}
    side = min(gaps, key=lambda s: gaps[s])
    return side if gaps[side] <= AT_EDGE else None
