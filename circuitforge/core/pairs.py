"""Differential pairs: which nets look like one, how good the traces of a pair are, and how to draw them.

Both traces of a pair come from one line in the middle between them. Corners
are mitred, so the distance stays the same around them. At pads and vias, which
are wider apart, each trace leaves straight and then turns in at 45°.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

from .connectivity import Connectivity, CopperItem, analyse, copper_items
from .geometry import BoxIndex, Point, Shape, closest_on_segment, dist
from .impedance import Surroundings, around, differential
from .lengths import Route, Spot, measure, trace_of
from .model import SIDES, Board, Component, Layer, Trace, Via, new_id
from .ops import OperationError
from .pacing import breathe
from .rules import DiffPair
from .units import mm

#: The traces are side by side while the gap is at most this many times the right one.
SLACK = 1.25
#: How far the impedance may be from the wanted one.
IMPEDANCE_TOLERANCE = 0.1
#: How often the distance between the traces is measured.
STEP = mm(0.1)
#: Places along a pair where a plane is looked for.
PLACES = 24
#: The partner of a pad, trace end or via is at most this far away.
REACH = mm(8)
_ROUND = 500


# -- finding pairs -------------------------------------------------------------

_ENDINGS = (("+", "-"), ("_P", "_N"), ("_DP", "_DM"), ("DP", "DM"), ("P", "N"))


def partner_name(name: str) -> tuple[str, str] | None:
    """(what both names have in common, name of the negative net) when a name looks like the positive net of a pair."""
    upper = name.upper()
    for plus, minus in _ENDINGS:
        stem = name[: -len(plus)]
        if not upper.endswith(plus) or not stem.strip("_-/~"):
            continue
        # "CLKP" can be one, and "LOOP" or "VPP" are names of their own. The other net has to exist anyway.
        ending = name[len(stem) :]
        return stem.rstrip("_-"), stem + (minus if ending == ending.upper() else minus.lower())
    return None


def likely_pairs(board: Board) -> list[tuple[str, str, str]]:
    """(name, positive net, negative net) for nets in no pair yet whose names belong together."""
    nets = {n.name.casefold(): n for n in board.nets if not board.rules.pair_of(n.id)}
    found = []
    for net in nets.values():
        for name, other in _partners(net.name):
            if (negative := nets.get(other.casefold())) and negative is not net:
                found.append((name, net.id, negative.id))
                break
    return found


def _partners(name: str) -> Iterable[tuple[str, str]]:
    # A name such as "USB_D+/CONN" has the sign in the middle.
    if guess := partner_name(name):
        yield guess
    if re.search(r"[^+]\+[^+]", name) and name.count("+") == 1:
        yield name.replace("+", ""), name.replace("+", "-")


# -- measuring -----------------------------------------------------------------


@dataclass(slots=True)
class Run:
    """What a pair looks like on one layer, where its traces are side by side."""

    layer: Layer
    length: float
    width: int  # of most of it
    gap: int
    planes: frozenset[Layer]  # that carry the return current under most of it
    bare: float  # how much of it has no plane, from 0 to 1
    impedance: float | None  # None without a plane
    at: Point


@dataclass(slots=True)
class PairStatus:
    pair: DiffPair
    #: The way of the positive and the negative net; None while it is not complete.
    routes: tuple[Route | None, Route | None]
    together: float = 0.0
    apart: float = 0.0
    runs: list[Run] = field(default_factory=list)

    @property
    def routed(self) -> bool:
        return None not in self.routes

    @property
    def difference(self) -> float | None:
        """How much longer the positive one is."""
        a, b = self.routes
        return a.length - b.length if a and b else None

    @property
    def equal(self) -> bool:
        return self.difference is not None and abs(self.difference) <= self.pair.tolerance + _ROUND

    def off(self, run: Run) -> float:
        """How far the impedance of a run is from the wanted one, as a share of it."""
        if not self.pair.impedance or run.impedance is None:
            return 0.0
        return run.impedance / self.pair.impedance - 1

    @property
    def main(self) -> Run | None:
        return max(self.runs, key=lambda r: r.length, default=None)


def pair_status(board: Board, pair: DiffPair, conn: Connectivity | None = None) -> PairStatus:
    conn = conn or analyse(board)
    found = measure(board, pair.nets, conn)
    status = PairStatus(pair, (found.get(pair.positive), found.get(pair.negative)))
    a, b = status.routes
    if a and b:
        pieces = _side_by_side(board, pair, a, b)
        other = _side_by_side(board, pair, b, a)
        status.together = sum(p.length for p in pieces)
        status.apart = max(
            sum(s.length for s in route.stretches) - sum(p.length for p in near)
            for route, near in ((a, pieces), (b, other))
        )
        by_layer: dict[Layer, list[_Piece]] = defaultdict(list)
        for piece in pieces:
            by_layer[piece.layer].append(piece)
        order = board.layers
        status.runs = [_run(board, conn, layer, by_layer[layer]) for layer in order if layer in by_layer]
    return status


@dataclass(slots=True)
class _Piece:
    layer: Layer
    length: float
    width: int
    gap: int
    at: Point  # in the middle between the traces


def _side_by_side(board: Board, pair: DiffPair, route: Route, other: Route) -> list[_Piece]:
    """The pieces of a route that have the other one beside them."""
    lines = [(trace_of(board, s), s) for s in other.stretches]
    shapes = [Shape((_whole(s.start), _whole(s.end)), t.width // 2) for t, s in lines]
    most = round(pair.gap * SLACK) + mm(0.02)
    index = BoxIndex(s.bbox for s in shapes)
    found = []
    for stretch in route.stretches:
        trace = trace_of(board, stretch)
        if not stretch.length:
            continue
        ux, uy = ((stretch.end[k] - stretch.start[k]) / stretch.length for k in (0, 1))
        count = max(1, math.ceil(stretch.length / STEP))
        reach = trace.width // 2 + most
        for k in range(count):
            breathe()
            way = stretch.length * (k + 0.5) / count
            x, y = round(stretch.start[0] + ux * way), round(stretch.start[1] + uy * way)
            near = [
                shapes[n]
                for n in index.near((x - reach, y - reach, x + reach, y + reach))
                if _beside(lines[n], trace, (ux, uy))
            ]
            if not near:
                continue
            spot = Shape(((x, y),), trace.width // 2)
            best = min(near, key=spot.distance)
            gap = spot.distance(best)
            if gap <= most:
                a, b = best.points[0], best.points[-1]
                middle = _middle((x, y), a, b)
                found.append(_Piece(trace.layer, stretch.length / count, trace.width, round(gap), middle))
    return found


def _beside(line: tuple[Trace, object], trace: Trace, along: tuple[float, float]) -> bool:
    """Whether a trace is on the same layer and roughly in the same direction. Traces that only meet do not couple."""
    other = line[0]
    if other.layer is not trace.layer:
        return False
    length = dist(other.start, other.end)
    if not length:
        return False
    turn = (along[0] * (other.end[0] - other.start[0]) + along[1] * (other.end[1] - other.start[1])) / length
    return abs(turn) > 0.7


def _whole(spot: Spot) -> Point:
    return round(spot[0]), round(spot[1])


def _middle(p: Point, a: Point, b: Point) -> Point:
    q = closest_on_segment(p, a, b)
    return round((p[0] + q[0]) / 2), round((p[1] + q[1]) / 2)


def _run(board: Board, conn: Connectivity, layer: Layer, pieces: list[_Piece]) -> Run:
    forms: Counter[tuple[int, int]] = Counter()
    for piece in pieces:
        forms[piece.width, round(piece.gap, -4)] += round(piece.length)
    (width, gap), _ = forms.most_common(1)[0]
    step = max(1, len(pieces) // PLACES)
    places = [p.at for p in pieces[step // 2 :: step]]
    planes: Counter[frozenset[Layer]] = Counter(planes_at(board, conn, layer, at) for at in places)
    bare = planes.pop(frozenset(), 0) / len(places)
    under = planes.most_common(1)[0][0] if planes else frozenset()
    where = around(board, layer, under)
    ohms = differential(width, gap, where) if where and gap > 0 else None
    return Run(layer, sum(p.length for p in pieces), width, gap, under, bare, ohms, pieces[len(pieces) // 2].at)


def planes_at(board: Board, conn: Connectivity, layer: Layer, at: Point) -> frozenset[Layer]:
    """The next layers above and below that have a filled zone at a place."""
    layers = board.layers
    k = layers.index(layer)
    found = set()
    for side in (reversed(layers[:k]), layers[k + 1 :]):
        for other in side:
            if any(a.zone.layer is other and a.zone.net and a.piece.contains(at) for a in conn.areas):
                found.add(other)
                break
    return frozenset(found)


def expected(board: Board, layer: Layer) -> tuple[Surroundings, bool]:
    """What a pair on a layer will have around it, and whether the board has a plane for that already.

    Without one, the next layer is taken for a plane, as it should become one."""
    planes = {z.layer for z in board.zones if z.net and z.layer is not layer}
    if where := around(board, layer, planes):
        return where, True
    layers = board.layers
    k = layers.index(layer)
    beside = {layers[k + 1] if k + 1 < len(layers) else layers[k - 1]}
    if layer not in SIDES:
        beside = {layers[k - 1], layers[k + 1]}
    where = around(board, layer, beside)
    assert where
    return where, False


# -- where a pair begins and ends ----------------------------------------------


@dataclass(frozen=True, slots=True)
class End:
    """One pad, via or trace end of each net, where a pair begins or ends."""

    positive: Point
    negative: Point
    layers: frozenset[Layer]
    shapes: tuple[Shape, Shape] | None = None  # None for the ends of traces, which need no way out
    owners: tuple[str, str] = ("", "")

    @property
    def middle(self) -> Point:
        (a, b), (c, d) = self.positive, self.negative
        return (a + c) // 2, (b + d) // 2


def end_at(board: Board, pair: DiffPair, at: Point, owner: str) -> End | None:
    """The pad, via or trace end that was clicked, together with the closest one of the other net."""
    items = [i for i in copper_items(board) if i.net in pair.nets]
    mine = [i for i in items if i.owner == owner]
    if not mine:
        return None
    first = min(mine, key=lambda i: (not i.shape.contains(at), min(dist(at, a) for a in i.anchors)))
    a = min(first.anchors, key=lambda p: dist(at, p))
    others = [(i, p) for i in items if i.net != first.net and i.layers & first.layers for p in i.anchors]
    kind = _kind(board, first)
    # Two pads of one part belong together, then two of a kind.
    others = [o for o in others if dist(a, o[1]) <= REACH and _kind(board, o[0]) == kind]
    if not others:
        return None
    second, b = min(others, key=lambda o: (o[0].owner != first.owner, dist(a, o[1])))
    loose = kind == "trace"
    shapes = None if loose else (first.shape, second.shape)
    owners = (first.owner, second.owner)
    if first.net == pair.positive:
        return End(a, b, first.layers & second.layers, shapes, owners)
    return End(b, a, first.layers & second.layers, shapes and (shapes[1], shapes[0]), (owners[1], owners[0]))


def _kind(board: Board, item: CopperItem) -> str:
    obj = board.objects[item.owner]
    return "pad" if isinstance(obj, Component) else "via" if isinstance(obj, Via) else "trace"


def via_end(board: Board, pair: DiffPair, at: Point, before: Point, size: tuple[int, int]) -> End:
    """Two vias beside each other, across the way that the pair comes along. The positive one is on the left;
    :func:`turned` swaps them."""
    diameter, drill = size
    limits = board.rules.limits
    hole = max(limits.hole_spacing + drill, limits.hole_clearance + (drill + diameter) // 2)
    apart = max(pair.spacing, diameter + limits.clearance, hole)
    length = dist(before, at) or 1.0
    ux, uy = (at[0] - before[0]) / length, (at[1] - before[1]) / length
    dx, dy = round(-uy * apart / 2), round(ux * apart / 2)
    a, b = (at[0] + dx, at[1] + dy), (at[0] - dx, at[1] - dy)
    shapes = (Shape((a,), diameter // 2), Shape((b,), diameter // 2))
    return End(a, b, board.copper, shapes)


def turned(end: End) -> End:
    """The same place with both nets exchanged."""
    shapes = end.shapes and (end.shapes[1], end.shapes[0])
    return End(end.negative, end.positive, end.layers, shapes, (end.owners[1], end.owners[0]))


# -- drawing -------------------------------------------------------------------


def offset(points: Sequence[Point], by: float) -> list[Point]:
    """A line beside another one, to its left for positive distances, with mitred corners.

    Raises :class:`OperationError` where a piece is too short for that."""
    points = _without_repeats(points)
    if len(points) < 2:
        raise OperationError("The pair needs more room here")
    ways = [_direction(a, b) for a, b in zip(points, points[1:], strict=False)]
    result = []
    for k, (x, y) in enumerate(points):
        before, after = ways[max(0, k - 1)], ways[min(k, len(ways) - 1)]
        turn = 1 + before[0] * after[0] + before[1] * after[1]
        if turn < 0.2:
            raise OperationError("The pair cannot turn back this sharply")
        nx, ny = -(before[1] + after[1]) / turn, (before[0] + after[0]) / turn
        result.append((round(x + nx * by), round(y + ny * by)))
    for way, a, b in zip(ways, result, result[1:], strict=False):
        if (b[0] - a[0]) * way[0] + (b[1] - a[1]) * way[1] <= 0:
            raise OperationError("The corners are too close together for a pair")
    return result


def draw(
    pair: DiffPair, centre: Sequence[Point], start: End | None = None, end: End | None = None
) -> tuple[list[Point], list[Point]]:
    """The corners of the positive and the negative trace along a line in the middle between them.

    Raises :class:`OperationError` with the reason when they cannot be drawn."""
    centre = _without_repeats(centre)
    if len(centre) < 2:
        raise OperationError("The pair needs more room here")
    sides = [s for s in (start and _side(start, centre[0], centre[1]), end and _side(end, centre[-2], centre[-1])) if s]
    if len(set(sides)) > 1:
        raise OperationError(
            "The two nets arrive the wrong way round. Come from the other side, or change layer with vias on the way"
        )
    side = sides[0] if sides else 1
    half = pair.spacing / 2
    lines = offset(centre, side * half), offset(centre, -side * half)
    room = [0.0, 0.0]
    for k, (stop, a, b) in enumerate(((start, centre[0], centre[1]), (end, centre[-1], centre[-2]))):
        if stop:
            room[k] = _way_out(stop, a, b, half)
    first, last = dist(centre[0], centre[1]), dist(centre[-2], centre[-1])
    # At a corner, the inner trace is shorter than the line in the middle.
    spare = half if len(centre) > 2 else 0
    if room[0] + spare > first or room[1] + spare > last or (len(centre) == 2 and sum(room) > first):
        raise OperationError("There is too little straight way for both traces to come together")
    result = []
    for line, which in zip(lines, ("positive", "negative"), strict=True):
        line = list(line)
        if start:
            line[:1] = _fan(getattr(start, which), line[0], _direction(centre[0], centre[1]), room[0])
        if end:
            back = _fan(getattr(end, which), line[-1], _direction(centre[-1], centre[-2]), room[1])
            line[-1:] = reversed(back)
        result.append(_simple(line))
    return result[0], result[1]


def _side(end: End, a: Point, b: Point) -> int:
    """1 when the positive net is left of the way from a to b, -1 on the right, 0 when it is in front or behind."""
    ux, uy = _direction(a, b)
    dx, dy = end.positive[0] - end.negative[0], end.positive[1] - end.negative[1]
    aside = ux * dy - uy * dx
    return 0 if abs(aside) < 0.3 * math.hypot(dx, dy) else 1 if aside > 0 else -1


def _way_out(end: End, a: Point, b: Point, half: float) -> float:
    """How far along the line both traces have come together."""
    ux, uy = _direction(a, b)
    most = 0.0
    for k, (x, y) in enumerate((end.positive, end.negative)):
        along = (x - a[0]) * ux + (y - a[1]) * uy
        aside = abs((y - a[1]) * ux - (x - a[0]) * uy)
        out = 0.0
        if end.shapes:
            shape = end.shapes[k]
            out = max((p[0] - x) * ux + (p[1] - y) * uy for p in shape.points) + shape.radius
        most = max(most, along + out + abs(aside - half))
    return most


def _fan(at: Point, line: Point, way: tuple[float, float], room: float) -> list[Point]:
    """From a pad to where its trace has reached its place beside the other one."""
    ux, uy = way
    dx, dy = at[0] - line[0], at[1] - line[1]
    aside = abs(dx * -uy + dy * ux)
    meet = (round(line[0] + ux * room), round(line[1] + uy * room))
    if aside < 1_000:
        return [at, meet] if dist(at, line) > 1_000 else [at]
    along = dx * ux + dy * uy
    straight = room - aside - along
    corner = (round(at[0] + ux * straight), round(at[1] + uy * straight))
    return [at, corner, meet]


def _direction(a: Point, b: Point) -> tuple[float, float]:
    length = dist(a, b) or 1.0
    return (b[0] - a[0]) / length, (b[1] - a[1]) / length


def _without_repeats(points: Sequence[Point]) -> list[Point]:
    return _simple([p for k, p in enumerate(points) if not k or p != points[k - 1]])


def _simple(points: Sequence[Point]) -> list[Point]:
    """Without points that lie on the straight line between their neighbours."""
    result: list[Point] = []
    for p in points:
        if result and p == result[-1]:
            continue
        while len(result) > 1:
            a, b = _direction(result[-2], result[-1]), _direction(result[-1], p)
            off = abs(a[0] * b[1] - a[1] * b[0]) * min(dist(result[-2], result[-1]), dist(result[-1], p))
            if off > 2 or a[0] * b[0] + a[1] * b[1] < 0:
                break
            result.pop()
        result.append(p)
    return result


def as_traces(pair: DiffPair, lines: tuple[Sequence[Point], Sequence[Point]], layer: Layer) -> list[Trace]:
    return [
        Trace(new_id("trc"), layer, a, b, pair.width, net)
        for net, line in zip(pair.nets, lines, strict=True)
        for a, b in zip(line, line[1:], strict=False)
        if a != b
    ]


def as_vias(pair: DiffPair, end: End, size: tuple[int, int]) -> list[Via]:
    spots = zip(pair.nets, (end.positive, end.negative), strict=True)
    return [Via(new_id("via"), at, *size, net) for net, at in spots]


def way_from(end: End, toward: Point) -> list[Point]:
    """Straight directions out of a pair of pads: across the line between them, the one that leads there first."""
    dx, dy = end.positive[0] - end.negative[0], end.positive[1] - end.negative[1]
    angle = round(math.degrees(math.atan2(dy, dx)) / 45) * 45 + 90
    x, y = toward[0] - end.middle[0], toward[1] - end.middle[1]
    found = [
        (round(math.cos(math.radians(a)) * 1000), round(math.sin(math.radians(a)) * 1000)) for a in (angle, angle + 180)
    ]
    return sorted(found, key=lambda d: -(d[0] * x + d[1] * y))


__all__ = [
    "IMPEDANCE_TOLERANCE",
    "End",
    "PairStatus",
    "Run",
    "as_traces",
    "as_vias",
    "draw",
    "end_at",
    "expected",
    "likely_pairs",
    "offset",
    "pair_status",
    "turned",
    "via_end",
    "way_from",
]
