"""Several different ways to place the parts of a board, measured and compared.

Each plan first decides at which edges the inputs, outputs and supplies belong.
Then connectors slide along these edges while the other parts are arranged
around them (see ``arrange.py``), so the result fits boards of any shape. All
results, and the board as it is, are measured alike, and the best is recommended
with its reasons.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from .arrange import (
    _anneal,
    _is_legal,
    _legalise,
    _settle_names,
    connection_length,
    difference,
    is_fixed,
    traces_length,
)
from .autoroute import route_again, without_copper
from .checks import Severity
from .decoupling import supply_pins
from .effects import check_board
from .geometry import BBox, Point, bbox_of, dist, segments_intersect
from .model import Board, Changes, Component, natural_key
from .ops import OperationError
from .pacing import breathe
from .placing import find_spot
from .ports import EDGES, OUTWARD, Place, Port, Role, Side, edge_places, find_ports, side_of, upright
from .schematic import Schematic
from .units import mm

#: Longer than this by so much, and a board has two ends that inputs and outputs belong at.
LONG = 1.15
END = 0.25  # the share of the board that counts as its end
FULL = 1.2  # times the length of an end: what the connectors there may need, as a few can go elsewhere
SEEDS = 2
MANY = 60  # parts, from which on each plan is tried only once
MOST_LINES = 1500  # connections, above which their crossings are not counted
ROUTING = 25.0  # seconds for the traces of one placement
CLOSE = mm(5)  # a supply capacitor this close does its work
GOOD_LEAD = 3.0  # points that a suggestion has to be ahead of the board as it is


class Kind(StrEnum):
    NOW = "now"
    FLOW = "flow"
    POWER = "power"
    ONE_SIDE = "one-side"
    SHORT = "short"
    KEEP = "keep"


NAMES = {
    Kind.NOW: "As it is now",
    Kind.FLOW: "From input to output",
    Kind.POWER: "Supply on its own side",
    Kind.ONE_SIDE: "All connectors on one side",
    Kind.SHORT: "Any edge, short connections",
    Kind.KEEP: "Connectors stay",
}
SUITS = {
    Kind.NOW: "",
    Kind.FLOW: "Signals run from one end of the board to the other. Good when cables come and go at opposite ends, "
    "and for circuits whose output must not reach back to the input.",
    Kind.POWER: "Inputs and outputs are at opposite ends, and the supply comes in between them. Good for audio, "
    "sensors and everything else that noise on the supply can disturb.",
    Kind.ONE_SIDE: "All cables leave at the same side. Good for a box with one open side, or a board that stands "
    "on its edge.",
    Kind.SHORT: "Every connector may be at any edge, wherever its connections get short. Good when the housing "
    "does not decide where the connectors are.",
    Kind.KEEP: "Only the other parts move. Good when the housing is made already.",
}


@dataclass(slots=True)
class Measures:
    """What a placement is judged by. None where the board has nothing to measure."""

    length: float  # straight connections in nm
    crossings: int | None  # of these straight lines
    missing: int  # connections without a trace
    errors: int  # of the design rules check, without missing connections
    traces: float  # length in nm
    vias: int
    at_edge: tuple[int, int]  # connectors and controls that stand at an edge, and how many there are
    apart: float | None  # the smallest distance between an input and an output
    capacitors: float | None  # the largest distance of a supply pin to its closest capacitor
    open: list[tuple[Point, Point]] = field(default_factory=list)  # the lines of the missing connections


@dataclass(slots=True)
class Placement:
    kind: Kind
    board: Board
    measures: Measures
    changes: Changes = field(default_factory=dict)
    sides: dict[str, Side | None] = field(default_factory=dict)  # by the key of the port
    moved: list[str] = field(default_factory=list)  # references
    spilled: list[str] = field(default_factory=list)  # connectors that found no room at the edge they belong at
    score: float = 0.0
    good: list[str] = field(default_factory=list)
    weak: list[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return NAMES[self.kind]

    @property
    def text(self) -> str:
        count = f"{len(self.moved)} parts" if len(self.moved) != 1 else "1 part"
        return f"{self.name}: move {count}, with connections of {self.measures.length / 1e6:.0f} mm"


@dataclass(slots=True)
class Comparison:
    now: Placement
    found: list[Placement] = field(default_factory=list)  # the best first
    left_out: dict[Kind, str] = field(default_factory=dict)  # plans without a result, and why
    routed: bool = False
    fits_now: bool = True  # False while parts lie beside the board or on each other

    @property
    def best(self) -> Placement | None:
        """The recommended placement, or None when none is clearly better than the board as it is."""
        if not self.found:
            return None
        first = self.found[0]
        if not self.fits_now:
            return first
        a, b = first.measures, self.now.measures
        bad = (a.errors + a.missing, b.errors + b.missing) if self.routed else (a.errors, b.errors)
        if bad[0] != bad[1]:
            return first if bad[0] < bad[1] else None
        return first if first.score >= self.now.score + GOOD_LEAD else None

    @property
    def advice(self) -> str:
        best = self.best
        if best:
            return f"Recommended: {best.name}. {'. '.join(best.good[:2]) or SUITS[best.kind].rstrip('.')}."
        if self.found:
            return (
                "None of these is clearly better than the board as it is now. Choose one if its layout suits you more."
            )
        return "No other placement was found for this board."

    @property
    def details(self) -> list[str]:
        """What to know about the plans that gave nothing."""
        return [f"{NAMES[kind]}: {why}" for kind, why in self.left_out.items()]


#: At which sides each port may stand, by its key. Ports that are missing stay where they are.
Sides = dict[str, tuple[Side, ...]]
Tell = Callable[[Comparison, str], None]


def compare_placements(
    board: Board,
    sheet: Schematic | None = None,
    ports: Sequence[Port] | None = None,
    route: bool | None = None,
    kinds: Iterable[Kind] | None = None,
    wanted: Callable[[], bool] = lambda: True,
    tell: Tell = lambda _so_far, _next: None,
    routing: float = ROUTING,
) -> Comparison:
    """Work out one placement for every plan that suits the board. ``board`` is left alone.

    ``ports`` can hold the corrections of the user. With ``route``, traces are drawn for every
    placement, so that they are compared by what really finds a way; the default is to do so when the board has
    traces. ``tell`` hears after each one what there is so far, and what comes next."""
    if board.outline is None or board.rim is None:
        raise OperationError("Draw the board outline first. The parts are placed inside it")
    ports = find_ports(board, sheet) if ports is None else list(ports)
    wired = [c for c in board.components if c.pad_nets]
    if not wired:
        raise OperationError("There are no parts with connections to place")
    route = any(True for _ in board.traces) if route is None else route
    now = Placement(Kind.NOW, board, _measure(board, sheet, ports), sides=_sides(board, ports))
    result = Comparison(now, routed=route, fits_now=_is_legal(board, wired))
    plans = [(k, s) for k, s in _plans(board, ports, result.left_out) if kinds is None or k in kinds]
    made: list[Placement] = []
    for number, (kind, sides) in enumerate(plans):
        if not wanted():
            break
        tell(result, NAMES[kind])
        try:
            one = _Work(board, sheet, ports, sides, wanted).run(kind, route, routing)
        except OperationError as exc:
            result.left_out[kind] = str(exc)
            continue
        if one is None:
            continue
        if any(_same(one.board, other.board) for other in made):
            result.left_out[kind] = "It gives the same places as another suggestion"
            continue
        made.append(one)
        _judge(result, made)
        tell(result, NAMES[plans[number + 1][0]] if number + 1 < len(plans) else "")
    if not made:
        if not wanted():
            raise OperationError("Stopped before a suggestion was ready")
        why = next(iter(result.left_out.values()), "This way to place the connectors does not suit the board")
        raise OperationError(why)
    return result


# -- plans ---------------------------------------------------------------------


def _plans(board: Board, ports: Sequence[Port], left_out: dict[Kind, str]) -> list[tuple[Kind, Sides]]:
    """The plans that differ from each other on this board. ``left_out`` gets the reasons against the others."""
    assert board.outline
    x0, y0, x1, y1 = bbox_of(board.outline.points)
    tall = y1 - y0 > LONG * (x1 - x0)
    start, end = (Side.TOP, Side.BOTTOM) if tall else (Side.LEFT, Side.RIGHT)
    long_sides = (Side.LEFT, Side.RIGHT) if tall else (Side.BOTTOM, Side.TOP)
    loose = [p for p in ports if p.side is not Side.STAY and p.role is not Role.LIGHTS]
    edgy = [p for p in loose if p.side is not Side.ANYWHERE and (p.role is not Role.JUMPER or p.side is not Side.AUTO)]
    role = {p.key: p.role for p in edgy}
    plugs = [p for p in edgy if p.role is not Role.CONTROL]

    def made(wish: Mapping[str, tuple[Side, ...]]) -> Sides:
        """What the user chose comes before the plan."""
        return {p.key: wish.get(p.key, EDGES) if p.side is Side.AUTO else (p.side,) for p in edgy}

    flow = {p.key: (start,) if role[p.key] in (Role.POWER, Role.INPUT) else (end,) for p in plugs}
    # Connectors that work both ways are shared out, so that both ends get about the same.
    both = [p for p in plugs if p.role is Role.BOTH]
    size = {p.key: _size(board, p) for p in plugs}
    load = {s: sum(size[k] for k, v in flow.items() if v == (s,) and role[k] is not Role.BOTH) for s in (start, end)}
    for port in sorted(both, key=lambda p: (-size[p.key], natural_key(p.ref))):
        less = min((start, end), key=lambda s: load[s])
        flow[port.key] = (less,)
        load[less] += size[port.key]
    result: list[tuple[Kind, Sides]] = []
    if max(load.values()) > FULL * ((x1 - x0) if tall else (y1 - y0)):
        left_out[Kind.FLOW] = "The connectors need more room than the ends of the board have"
    elif plugs:
        result.append((Kind.FLOW, made(flow)))
        power = {k: long_sides if role[k] is Role.POWER else v for k, v in flow.items()}
        if power != flow:
            # Without the supply, the ends can have become uneven.
            result.append((Kind.POWER, made(power)))
    if len(edgy) > 1:
        need = sum(_size(board, p) + mm(1.5) for p in edgy)
        if board.outline.is_circle:
            need *= 2  # only the flat middle part of each side counts
        for side in sorted(EDGES, key=lambda s: (s not in long_sides, EDGES.index(s) * -1)):
            room = (x1 - x0) if side in (Side.TOP, Side.BOTTOM) else (y1 - y0)
            if need < 0.9 * room:
                result.append((Kind.ONE_SIDE, made({p.key: (side,) for p in edgy})))
                break
    if edgy:
        result.append((Kind.SHORT, made({})))
    if all(_is_legal(board, [c]) for p in edgy if isinstance(c := board.objects.get(p.key), Component)):
        result.append((Kind.KEEP, {}))
    return result


def _size(board: Board, port: Port) -> int:
    comp = board.objects[port.key]
    assert isinstance(comp, Component)
    x0, y0, x1, y1 = comp.footprint.courtyard
    return max(x1 - x0, y1 - y0)


class _Work:
    """One plan on one board."""

    def __init__(
        self, board: Board, sheet: Schematic | None, ports: Sequence[Port], sides: Sides, wanted: Callable[[], bool]
    ) -> None:
        self.old, self.sheet, self.ports, self.sides, self.wanted = board, sheet, ports, sides, wanted
        self.nowhere: list[str] = []  # connectors for whose edge the plan has no place at all
        self.spilled: list[str] = []

    def run(self, kind: Kind, route: bool, routing: float) -> Placement | None:
        old = self.old
        stay = self._staying(kind)
        parts = [c for c in old.components if c.pad_nets and c.id not in stay]
        parts = [upright(c) if c.id in self.sides else c for c in parts]
        parts.sort(key=lambda c: (natural_key(c.ref), c.id))
        if not parts:
            raise OperationError("There are no parts besides the connectors that could move")
        nets = {n for c in parts for _, n in c.pad_nets}
        bare = without_copper(old, nets)
        bare.apply({c.id: c for c in parts})
        rails = self._rails(bare, parts, kind)
        effort = min(1.0, 2 * MANY / len(parts))
        best: tuple[float, Board, list[str]] | None = None
        for seed in range(SEEDS if len(parts) < MANY else 1):
            if best and not self.wanted():
                break
            places = _anneal(bare, self.sheet, parts, seed, self.wanted, rails, effort)
            self.spilled = list(self.nowhere)
            placed = _legalise(bare, parts, places, rails, lambda b, c, at: self._spare(kind, b, c, at))
            if placed is None:
                continue
            spilled = self.spilled
            rank = connection_length(placed) + mm(10) * (_crossings(placed) or 0)
            if best is None or rank < best[0]:
                best = rank, placed, spilled
        if best is None:
            if not self.wanted():
                return None
            raise OperationError("The parts do not fit on the board like this")
        placed = best[1]
        moved = [c.ref for c in placed.components if old.objects[c.id] != c]
        if not moved:
            return None
        if route:
            self._route(placed, nets, routing)
        _settle_names(placed, self.sheet, {c.id for c in parts})
        ports = self.ports
        return Placement(
            kind,
            placed,
            _measure(placed, self.sheet, ports),
            difference(old, placed),
            _sides(placed, ports),
            sorted(moved, key=natural_key),
            spilled=sorted(best[2], key=natural_key),
        )

    def _spare(self, kind: Kind, board: Board, comp: Component, near: Point) -> Component | None:
        """Another place for a connector whose edge is full, unless the user or the plan insists on that edge."""
        chosen = {p.key for p in self.ports if p.side is not Side.AUTO}
        if comp.id in chosen or kind is Kind.ONE_SIDE:
            where = " or ".join(s.value.lower() for s in self.sides[comp.id])
            raise OperationError(f"{comp.ref} finds no room at the {where} edge")
        self.spilled.append(comp.ref)
        if places := edge_places(board, comp, EDGES):
            x, y, turn = min(places, key=lambda p: (dist(p[:2], near), p))
            return replace(comp, position=(x, y), rotation=(comp.rotation + 90 * turn) % 360)
        spot = find_spot(board, comp, near)
        return replace(comp, position=spot) if spot else None

    def _route(self, placed: Board, nets: set[str], seconds: float) -> None:
        placed.apply(route_again(placed, self.old, nets, seconds).changes)

    def _staying(self, kind: Kind) -> set[str]:
        """Everything that keeps its place: what the user wants to keep, and holes without a connection."""
        old, stay = self.old, set()
        for port in self.ports:
            if port.side is Side.STAY or (kind is Kind.KEEP and port.role is not Role.JUMPER):
                # What lies beside the board or on another part cannot stay there.
                parts = [c for k in port.ids if isinstance(c := old.objects.get(k), Component)]
                if port.side is Side.STAY or _is_legal(old, parts):
                    stay |= set(port.ids)
        known = {k for p in self.ports for k in p.ids}
        # Connectors that are no port, such as a shield of its own, are not understood well enough to move them.
        others = [c for c in old.components if c.id not in known and c.pad_nets and is_fixed(c)]
        return stay | {c.id for c in others if _is_legal(old, [c])}

    def _rails(self, bare: Board, parts: list[Component], kind: Kind) -> dict[int, list[Place]]:
        """The places at the edges that the plan allows."""
        ends = kind in (Kind.FLOW, Kind.POWER)  # a step in the edge is no end of the board
        ids = {c.id for c in parts}
        chosen = {p.key for p in self.ports if p.side is not Side.AUTO}
        empty = Board({k: o for k, o in bare.objects.items() if k not in ids})
        rails = {}
        for i, comp in enumerate(parts):
            if comp.id not in self.sides:
                continue
            places = edge_places(empty, comp, self.sides[comp.id])
            if not places and comp.id not in chosen and kind is not Kind.ONE_SIDE:
                places = edge_places(empty, comp, EDGES)
                if not places:
                    continue  # too large for any edge, so it goes wherever there is room
                self.nowhere.append(comp.ref)
                rails[i] = places
                continue
            if not places:
                where = " or ".join(s.value.lower() for s in self.sides[comp.id])
                raise OperationError(f"{comp.ref} finds no room at the {where} edge")
            if ends and len(self.sides[comp.id]) == 1 and comp.id not in chosen:
                places = _outermost(bare, self.sides[comp.id][0], places)
            rails[i] = places
        return rails


def _outermost(board: Board, side: Side, places: list[Place]) -> list[Place]:
    """Those close to the end of the board, for shapes whose edge has steps."""
    assert board.outline
    x0, y0, x1, y1 = bbox_of(board.outline.points)
    dx, dy = OUTWARD[side]
    reach = [p[0] * dx + p[1] * dy for p in places]
    least = max(reach) - END * ((x1 - x0) if dx else (y1 - y0))
    return [p for p, r in zip(places, reach, strict=True) if r >= least]


def _same(a: Board, b: Board) -> bool:
    """Whether all parts are at nearly the same places."""
    others = {c.id: c for c in b.components}
    return all(
        dist(c.position, others[c.id].position) < mm(1) and c.rotation == others[c.id].rotation for c in a.components
    )


# -- measuring -----------------------------------------------------------------


def _sides(board: Board, ports: Sequence[Port]) -> dict[str, Side | None]:
    return {
        p.key: side_of(board, c)
        for p in ports
        if p.role is not Role.LIGHTS and isinstance(c := board.objects.get(p.key), Component)
    }


def _measure(board: Board, sheet: Schematic | None, ports: Sequence[Port]) -> Measures:
    checked = check_board(board)
    issues = [i for i in checked.result.issues if i.severity is Severity.ERROR and i.code != "unrouted"]
    sides = _sides(board, ports)
    edgy = [p for p in ports if p.role not in (Role.LIGHTS, Role.JUMPER) and p.side is not Side.ANYWHERE]
    pins = [p.closest for p in supply_pins(sheet, board)] if sheet else []
    gaps = [g for g in pins if g is not None]
    return Measures(
        length=connection_length(board),
        crossings=_crossings(board),
        missing=len(checked.conn.rats),
        errors=len(issues),
        traces=traces_length(board),
        vias=len(board.vias),
        at_edge=(sum(sides.get(p.key) is not None for p in edgy), len(edgy)),
        apart=_apart(board, ports),
        capacitors=max(gaps, default=None),
        open=[(r.a, r.b) for r in checked.conn.rats],
    )


def _apart(board: Board, ports: Sequence[Port]) -> float | None:
    centers: dict[Role, list[Point]] = defaultdict(list)
    for port in ports:
        comp = board.objects.get(port.key)
        if isinstance(comp, Component):
            centers[port.role].append(comp.position)
    return min((dist(a, b) for a in centers[Role.INPUT] for b in centers[Role.OUTPUT]), default=None)


def _crossings(board: Board) -> int | None:
    """How often the straight connections of different nets cross. Each crossing needs a via or a detour."""
    planes = {z.net for z in board.zones}
    nets: dict[str, list[Point]] = defaultdict(list)
    for pad in board.all_pads():
        if pad.net and pad.net not in planes:
            nets[pad.net].append(pad.center)
    lines: list[tuple[BBox, Point, Point, str]] = []
    for net, points in nets.items():
        lines += [(bbox_of((a, b)), a, b, net) for a, b in _tree_lines(points)]
    if len(lines) > MOST_LINES:
        return None
    lines.sort(key=lambda line: line[0])
    count = 0
    for i, (box, a, b, net) in enumerate(lines):
        breathe()
        for other, c, d, name in lines[i + 1 :]:
            if other[0] > box[2]:
                break
            if name != net and other[1] <= box[3] and other[3] >= box[1] and segments_intersect(a, b, c, d):
                count += 1
    return count


def _tree_lines(points: list[Point]) -> list[tuple[Point, Point]]:
    waiting = {k: (dist(points[0], points[k]), 0) for k in range(1, len(points))}
    lines = []
    while waiting:
        k = min(waiting, key=lambda i: waiting[i])
        lines.append((points[waiting.pop(k)[1]], points[k]))
        for i, (gap, _) in waiting.items():
            if (d := dist(points[k], points[i])) < gap:
                waiting[i] = (d, k)
    return lines


# -- judging -------------------------------------------------------------------


def _judge(result: Comparison, made: list[Placement]) -> None:
    """Give points, put the best first, and say what speaks for and against each one."""
    every = [result.now, *made]
    shortest = min(p.measures.length for p in every) or 1.0
    box = result.now.board.outline
    assert box
    x0, y0, x1, y1 = bbox_of(box.points)
    span = max(x1 - x0, y1 - y0)
    for one in every:
        one.score = _points(one.measures, shortest, span, result.routed)
    result.found = sorted(made, key=lambda p: (p.measures.errors, p.measures.missing if result.routed else 0, -p.score))
    for one in result.found:
        _explain(one, result, made, span)


def _points(m: Measures, shortest: float, span: int, routed: bool) -> float:
    """From 0 to 100. What this board has nothing of does not count."""
    parts = [(25.0, shortest / m.length if m.length else 1.0)]
    if routed:
        # Every via and every detour costs a little, a missing connection a lot.
        detour = m.traces / m.length if m.length and m.traces else 1.0
        parts.append((25.0, 1 / (1 + m.missing) / (1 + 0.02 * m.vias + 0.2 * max(0.0, detour - 1))))
    elif m.crossings is not None:
        parts.append((25.0, 1 / (1 + m.crossings / 10)))
    if m.at_edge[1]:
        parts.append((20.0, m.at_edge[0] / m.at_edge[1]))
    if m.apart is not None:
        parts.append((20.0, min(1.0, m.apart / (0.8 * span))))
    if m.capacitors is not None:
        parts.append((10.0, min(1.0, CLOSE / max(1.0, m.capacitors))))
    return 100 * sum(w * v for w, v in parts) / sum(w for w, _ in parts)


def _explain(one: Placement, result: Comparison, made: list[Placement], span: int) -> None:
    """The reasons, those that set it apart from the others first."""
    m, now = one.measures, result.now.measures
    good: list[str] = []
    weak: list[str] = []
    usual: list[str] = []  # good as well, but mostly true for all suggestions
    if m.errors:
        weak.append(f"The design rules check reports {m.errors} {'error' if m.errors == 1 else 'errors'}")
    if result.routed and m.missing:
        weak.append(f"{m.missing} {'connection finds' if m.missing == 1 else 'connections find'} no way")
    if one.spilled:
        names = ", ".join(one.spilled[:5]) + (f" and {len(one.spilled) - 5} more" if len(one.spilled) > 5 else "")
        weak.append(f"No room for {names} at the edge meant for {'it' if len(one.spilled) == 1 else 'them'}")
    if m.apart is not None:
        text = f"{m.apart / 1e6:.0f} mm between input and output"
        if m.apart >= 0.6 * span:
            good.append(text)
        elif m.apart < 0.4 * span:
            weak.append(f"Only {text}")
    if len(made) > 1 and m.length == min(p.measures.length for p in made):
        good.append("It has the shortest connections of all suggestions")
    if result.fits_now and now.length:
        share = m.length / now.length - 1
        if abs(share) >= 0.03:
            text = f"Connections are {abs(share):.0%} {'shorter' if share < 0 else 'longer'} than now"
            (good if share < 0 else weak).append(text)
    counts = (m.vias, now.vias, "vias") if result.routed else (m.crossings, now.crossings, "crossing connections")
    if result.fits_now and counts[0] is not None and counts[1] is not None and counts[0] != counts[1]:
        compared = now.missing == 0 or not result.routed
        if compared:
            (good if counts[0] < counts[1] else weak).append(f"{counts[1]} {counts[2]} now, {counts[0]} here")
    if result.routed and not m.missing:
        usual.append("All connections are routed")
    if m.at_edge[1]:
        there, count = m.at_edge
        if there == count:
            usual.append("All connectors and controls are at an edge" if count > 1 else "The connector is at an edge")
        elif result.fits_now and there > now.at_edge[0]:
            good.append(f"{there} of {count} connectors and controls are at an edge, instead of {now.at_edge[0]}")
        else:
            weak.append(f"{count - there} of {count} connectors and controls are not at an edge")
    if m.capacitors is not None:
        text = f"{m.capacitors / 1e6:.1f} mm from a supply pin to its capacitor"
        if m.capacitors <= CLOSE:
            usual.append(f"At most {text}")
        elif m.capacitors > CLOSE + mm(1):
            weak.append(f"Up to {text}")
    good += usual
    one.good, one.weak = good, weak


def placement_of(board: Board, sheet: Schematic | None, kind: Kind, wanted: Callable[[], bool]) -> Placement:
    """The placement of one plan, for orders in the chat."""
    plans = compare_placements(board, sheet, kinds=(kind,), wanted=wanted)
    return plans.found[0]


def moved_ports(ports: Sequence[Port], key: str, **what: object) -> list[Port]:
    """The list with one port corrected."""
    return [replace(p, **what) if p.key == key else p for p in ports]  # type: ignore[arg-type]
