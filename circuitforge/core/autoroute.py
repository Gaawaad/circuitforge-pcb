"""Finds traces for connections that are still missing.

The search runs on a fine grid over the copper layers and keeps every distance
that the design rules ask for. The path is then straightened and measured again
with the exact shapes, so the grid never decides whether something fits.
Existing copper is never moved.
"""

from __future__ import annotations

import heapq
import math
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from functools import partial

from .connectivity import Area, Connectivity, CopperItem, analyse
from .corners import is_odd, is_sharp, without_sharp_corners
from .geometry import (
    BBox,
    Point,
    Shape,
    bbox_of,
    bbox_overlap,
    dist,
    point_segment_distance,
)
from .model import SIDES, Board, Changes, Islands, Layer, PadKind, Trace, Via, new_id
from .pacing import breathe
from .routing import TOLERANCE, CornerMode, corner_path
from .units import mm
from .widths import SIGNAL, dressed, is_supply, narrow_side, usual_width

PITCHES = (mm(0.25), mm(0.125))
USUAL_VIA = (mm(0.8), mm(0.4))
VIA_COST = mm(4)  # a via is worth this much detour
OTHER_ZONE = 1.4  # crossing the zone of another net cuts it up
AWAY = 1.6  # on a layer that is not meant for the net
MOST_STEPS = 400_000
MOST_SECONDS = 20.0  # for one connection, however much time there is
CELL = mm(2)

Node = tuple[int, int, int]  # column, row, layer number
#: The layers that are meant for a net. It can still use others where that saves a long way.
Homes = Mapping[str, Collection[Layer]]
#: Called with the net that is worked on, and how many connections of each net are routed so far.
Tell = Callable[[str, Mapping[str, int]], None]


@dataclass(slots=True)
class Routed:
    changes: Changes = field(default_factory=dict)
    done: int = 0
    #: (net id, how many connections are still missing) where no way was found
    failed: dict[str, int] = field(default_factory=dict)


class _OutOfTime(Exception):
    pass


def route_missing(
    board: Board,
    nets: Collection[str] | None = None,
    seconds: float = 20.0,
    tell: Tell | None = None,
    widths: Mapping[str, int] | None = None,
    homes: Homes | None = None,
    first: Collection[str] = (),
) -> Routed:
    """Route what is missing on ``nets``, or on every net. ``board`` itself is left alone.

    ``tell`` hears about every connection before it is tried. ``widths`` holds the wanted
    widths of nets where they are not the usual ones, ``homes`` the layers that they should stay on.
    The nets in ``first`` get their traces before the others, and with them the shortest ways."""
    stop = time.monotonic() + seconds
    widths = widths or {}
    early = tuple(first)
    one = _attempt(board, nets, early, stop, tell, widths, homes)
    if not one.failed or not one.done or time.monotonic() > stop:
        return one
    # Whatever found no way goes first in a second attempt, before the others take its room.
    two = _attempt(board, nets, (*one.failed, *early), stop, tell, widths, homes)
    best = min(one, two, key=_missing)
    if not two.failed.keys() - one.failed.keys() or time.monotonic() > stop:
        return best
    # Now others found no way, so the nets compete for room. Direct ways to the pads,
    # at any angle, take a little less of it, and a complete board matters more.
    third = _attempt(board, nets, early, stop, tell, widths, homes, direct=True)
    return _straighter(board, third) if _missing(third) < _missing(best) else best


def _straighter(board: Board, routed: Routed) -> Routed:
    """New pieces at odd angles drawn at 45° where there is room for that after all."""
    copy = board.snapshot()
    copy.apply(routed.changes)
    odd: dict[str, list[Trace]] = defaultdict(list)
    for piece in routed.changes.values():
        if isinstance(piece, Trace) and piece.net and is_odd(piece.start, piece.end):
            odd[piece.net].append(piece)
    changes = dict(routed.changes)
    for net, pieces in odd.items():
        breathe()
        conn = analyse(copy)
        window = bbox_of([p for t in pieces for p in (t.start, t.end)])
        room = _Room(copy, conn, net, max(t.width for t in pieces), (0, 0), window)
        for piece in pieces:
            for swap in (False, True):
                way = corner_path(piece.start, piece.end, CornerMode.DIAGONAL, swap)
                ends = list(zip(way, way[1:], strict=False))
                if all(room.fits(Shape(end, piece.width // 2), (piece.layer,)) for end in ends):
                    new = [replace(piece, id=new_id("trc"), start=p, end=q) for p, q in ends]
                    copy.apply({piece.id: None, **{t.id: t for t in new}})
                    del changes[piece.id]
                    changes |= {t.id: t for t in new}
                    break
    return replace(routed, changes=changes)


def _missing(routed: Routed) -> int:
    return sum(routed.failed.values())


def route_again(
    board: Board,
    old: Board,
    nets: Collection[str],
    seconds: float,
    narrower: bool = True,
    homes: Homes | None = None,
    least: Mapping[str, int] | None = None,
    first: Collection[str] = (),
) -> Routed:
    """Route nets whose traces were taken away, in the width that they had on the ``old`` board.

    ``least`` holds nets that should be at least this wide. With ``narrower``, what finds no way like that is tried in the width that the rules allow."""
    stop = time.monotonic() + seconds
    widths = {n: usual_width(old, n) for n in nets if any(t.net == n for t in old.traces)}
    for net, width in (least or {}).items():
        if net in nets:
            widths[net] = max(width, widths.get(net) or usual_width(board, net))
    strict = Board(dict(board.objects))
    strict.apply(
        {n.id: replace(n, limits=replace(n.limits, trace_width=widths[n.id])) for n in board.nets if n.id in widths}
    )
    result = route_missing(strict, nets, seconds * (0.7 if narrower else 1.0), homes=homes, first=first)
    if not result.failed or not narrower:
        return result
    copy = Board(dict(board.objects))
    copy.apply(result.changes)
    more = route_missing(copy, nets, max(1.0, stop - time.monotonic()), widths=widths, homes=homes, first=first)
    return Routed(result.changes | more.changes, result.done + more.done, more.failed)


def _attempt(
    board: Board,
    nets: Collection[str] | None,
    urgent: tuple[str, ...],
    stop: float,
    tell: Tell | None,
    widths: Mapping[str, int],
    homes: Homes | None = None,
    direct: bool = False,
) -> Routed:
    copy = board.snapshot()
    # An inner zone that nothing reaches yet is empty, but it is where the pads of its net should go.
    copy.apply({z.id: replace(z, islands=Islands.KEEP) for z in board.zones if z.net and z.layer not in SIDES})
    result = Routed()
    missing: Counter[str] | None = None
    hopeless: set[tuple[str, frozenset[Point]]] = set()
    while True:
        conn = analyse(copy)
        open_ = [r for r in conn.rats if nets is None or r.net in nets]
        counts = Counter(r.net for r in open_)
        missing = missing or counts
        result.done = sum(missing.values()) - len(open_)
        routed = Counter({n: missing[n] - counts[n] for n in missing})
        waiting = [r for r in open_ if (r.net, frozenset((r.a, r.b))) not in hopeless]
        if not waiting or time.monotonic() > stop:
            result.failed = dict(counts)
            return result
        rat = min(waiting, key=lambda r: (r.net not in urgent, dist(r.a, r.b), r.a, r.b))
        if tell:
            tell(rat.net, routed)
        try:
            # One hopeless connection must not use up the time of the others.
            now = time.monotonic()
            most = min(MOST_SECONDS, max(3.0, (stop - now) / 4))
            width = max(widths.get(rat.net, 0), copy.net_limits(rat.net).trace_width or 0)
            width = width if rat.net in widths else usual_width(copy, rat.net)
            home = homes.get(rat.net) if homes else None
            found = _route(copy, conn, rat.net, rat.a_owner, rat.a, rat.b, min(stop, now + most), width, direct, home)
        except _OutOfTime:
            found = None
        if found is None:
            hopeless.add((rat.net, frozenset((rat.a, rat.b))))
            continue
        copy.apply(found)
        result.changes |= found


def via_sizes(board: Board, net: str | None) -> list[tuple[int, int]]:
    """Usable (diameter, drill) pairs, the usual one first."""
    limits, ring = board.net_limits(net), board.rules.limits.via_ring
    found = []
    for diameter, drill in (USUAL_VIA, (limits.via_diameter or 0, limits.via_drill or 0)):
        drill = max(drill, limits.via_drill or 0, mm(0.2))
        size = (max(diameter, limits.via_diameter or 0, drill + 2 * ring), drill)
        if size not in found:
            found.append(size)
    return found


def _route(
    board: Board,
    conn: Connectivity,
    net: str,
    owner: str,
    a: Point,
    b: Point,
    stop: float,
    wanted: int,
    direct: bool,
    home: Collection[Layer] | None = None,
) -> Changes | None:
    start, goals, areas = _ends(conn, net, owner, a)
    if not start or not (goals or areas):
        return None
    least = board.net_limits(net).trace_width or SIGNAL
    vias = via_sizes(board, net)
    x0, y0, x1, y1 = bbox_of((a, b))
    near = (x0 - mm(8), y0 - mm(8), x1 + mm(8), y1 + mm(8))
    whole = board.bbox() or near
    tries: list[tuple[int, int, BBox, tuple[int, int]]] = []
    supply = is_supply(board.net_name(net))
    pads = [narrow_side(i.shape) for i in (*start, *goals) if i.pad is not None and {a, b} & {*i.anchors}]
    # What is too wide to leave a small pad may get out as wide as the pad.
    middle = max(least, min([wanted, *pads])) if supply else wanted
    for width in dict.fromkeys((wanted, middle, least)):
        tries += [(PITCHES[0], width, near, vias[0]), (PITCHES[0], width, whole, vias[0])]
        tries += [(PITCHES[1], width, near, vias[-1])]
    for pitch, width, window, via in tries:
        room = _Room(board, conn, net, width, via, window)
        # A signal keeps one width. For a supply, every wide piece helps.
        most = wanted if supply else width
        search = _Search(room, pitch, window, stop, most, least, direct, home)
        if found := search.run(start, goals, areas):
            return found
    return None


def _ends(conn: Connectivity, net: str, owner: str, at: Point) -> tuple[list[CopperItem], list[CopperItem], list[Area]]:
    """The joined copper that holds one end of the missing connection, and everything else on the net that has a pad."""
    mine = [i for i, name in enumerate(conn.identity) if name == net]
    links: dict[int, list[int]] = defaultdict(list)
    count = len(conn.items)
    for i, j, gap in conn.near:
        if gap <= 0 and conn.identity[i] == conn.identity[j] == net:
            links[i].append(j)
            links[j].append(i)
    for i, k in conn.covered:
        links[i].append(count + k)
        links[count + k].append(i)

    def reach(first: int) -> set[int]:
        seen, todo = {first}, [first]
        while todo:
            for other in links[todo.pop()]:
                if other not in seen:
                    seen.add(other)
                    todo.append(other)
        return seen

    first = next((i for i in mine if conn.items[i].owner == owner and at in conn.items[i].anchors), None)
    if first is None:
        return [], [], []
    groups = [reach(first)]
    left = set(mine) - groups[0]
    while left:
        groups.append(reach(min(left)))
        left -= groups[-1]
    groups = [groups[0], *(g for g in groups[1:] if any(i < count and conn.items[i].pad is not None for i in g))]
    # The search starts where there is no zone, because a zone is best as a place to arrive at.
    if len(groups) == 2 and any(k >= count for k in groups[0]) and all(k < count for k in groups[1]):
        groups.reverse()
    if not any(k >= count and conn.areas[k - count].zone.layer not in SIDES for k in groups[0]):
        # A plane that does not hold anything yet is a good place too, in its largest piece.
        planes: dict[str, int] = {}
        for k, area in enumerate(conn.areas):
            zone = area.zone
            if zone.net == net and zone.layer not in SIDES:
                best = planes.get(zone.id)
                if best is None or area.piece.area > conn.areas[best].piece.area:
                    planes[zone.id] = k
        groups.append({count + k for k in planes.values()})
    begin = [conn.items[i] for i in sorted(groups[0]) if i < count]
    others = sorted(set().union(*groups[1:]))
    return begin, [conn.items[i] for i in others if i < count], [conn.areas[i - count] for i in others if i >= count]


class _Room:
    """Tells where new copper of one net may be."""

    def __init__(
        self, board: Board, conn: Connectivity, net: str, width: int, via: tuple[int, int], window: BBox
    ) -> None:
        self.net, self.width, self.via = net, width, via
        limits = board.rules.limits
        own = board.net_limits(net).clearance or 0
        self.edge = limits.edge_clearance
        self.rim = board.rim
        #: (shape, gap to keep, layers it matters on; all of them for holes)
        self.things: list[tuple[Shape, int, frozenset[Layer]]] = []
        #: for new vias: other holes, and surface-mount pads of this net, where a via would swallow the solder
        spots: list[tuple[Shape, int, frozenset[Layer] | None]] = []
        self.every = every = board.copper
        self.layers, self.planes = _routable(board, net)
        for i, item in enumerate(conn.items):
            if conn.identity[i] != net:
                self.things.append((item.shape, board.clearance_between(net, item.net), item.layers))
        for pad in board.all_pads():
            if pad.drill:
                hole = Shape((pad.center,), pad.drill // 2)
                if pad.kind is PadKind.HOLE or pad.net != net:
                    self.things.append((hole, limits.hole_clearance, every))
                spots.append((hole, limits.hole_spacing, None))
            if pad.kind is PadKind.HOLE:
                self.things.append((pad.shape, limits.hole_clearance, every))
            if pad.kind is PadKind.SMD and pad.net == net:
                spots.append((pad.shape, 0, pad.layers))
        for via_ in board.vias:
            hole = Shape((via_.position,), via_.drill // 2)
            spots.append((hole, limits.hole_spacing, None))
            if via_.net != net:
                self.things.append((hole, limits.hole_clearance, every))
        reach = max([limits.hole_clearance, limits.clearance, own, *(gap for _, gap, _ in self.things)])
        self.reach = reach + max(width, via[0]) // 2 + mm(0.05)
        self.cells: dict[tuple[int, int], list[tuple[Shape, int, frozenset[Layer]]]] = defaultdict(list)
        around = bbox_of((window[:2], window[2:]), self.reach + mm(5))  # the first piece may start a little outside
        for thing in self.things:
            if not bbox_overlap(around, thing[0].bbox):
                continue
            for cell in _cells(thing[0].bbox, self.reach):
                self.cells[cell].append(thing)
        self.via_cells: dict[tuple[int, int], list[tuple[Shape, int, frozenset[Layer] | None]]] = defaultdict(list)
        for spot in spots:
            for cell in _cells(spot[0].bbox, spot[1] + via[0]):
                self.via_cells[cell].append(spot)
        self.inside: dict[tuple[int, int], bool] = {}
        self.zones = [
            (layer, conn.fills[z.id].pieces)
            for z in board.zones
            for layer in (z.layer,)
            if z.net != net and conn.fills[z.id].pieces
        ]

    def fits(self, shape: Shape, layers: Collection[Layer]) -> bool:
        """Exact check of new copper."""
        for cell in _cells(shape.bbox, 0):
            for other, gap, on in self.cells.get(cell, ()):
                if not on.isdisjoint(layers) and shape.distance(other) < gap - TOLERANCE // 2:
                    return False
        if self.rim is None:
            return True
        if not all(map(self.rim.contains, shape.points)):
            return False
        return self.rim.gap(shape, self.edge)[0] >= self.edge - TOLERANCE // 2

    def point_fits(self, p: Point, radius: int, layers: Collection[Layer]) -> bool:
        """The same for a round spot, but quicker."""
        cell = (p[0] // CELL, p[1] // CELL)
        for other, gap, on in self.cells.get(cell, ()):
            if not on.isdisjoint(layers) and _reaches(p, other, gap + radius):
                return False
        if self.rim is None or self._well_inside(cell):
            return True
        least = self.edge + radius
        x, y = p
        near = self.rim.near((x - least, y - least, x + least, y + least))
        if any(point_segment_distance(p, *side.points) < least for side in near):
            return False
        return self.rim.contains(p)

    def _well_inside(self, cell: tuple[int, int]) -> bool:
        """Whether a cell is so far from the edge of the board that no point in it needs a look."""
        known = self.inside.get(cell)
        if known is None:
            assert self.rim
            middle = (cell[0] * CELL + CELL // 2, cell[1] * CELL + CELL // 2)
            least = self.edge + self.reach + CELL
            x, y = middle
            near = self.rim.near((x - least, y - least, x + least, y + least))
            known = self.rim.contains(middle) and all(
                point_segment_distance(middle, *side.points) > least for side in near
            )
            self.inside[cell] = known
        return known

    def via_fits(self, p: Point) -> bool:
        diameter, drill = self.via
        if not self.point_fits(p, diameter // 2, self.every):
            return False
        for hole, gap, on in self.via_cells.get((p[0] // CELL, p[1] // CELL), ()):
            if _reaches(p, hole, gap + (drill if on is None else diameter) // 2):
                return False
        return True


def _routable(board: Board, net: str) -> tuple[tuple[Layer, ...], frozenset[int]]:
    """The layers that a net can use, and the numbers of those among them that new traces have to stay off.

    An inner layer with the zone of another net is a plane, which traces would cut up. A net only reaches its own
    copper there, through vias.
    """
    layers: list[Layer] = []
    planes: set[int] = set()
    for layer in board.layers:
        zones = {z.net == net for z in board.zones if z.layer is layer}
        plane = layer not in SIDES and False in zones
        if plane and True not in zones and not any(t.net == net and t.layer is layer for t in board.traces):
            continue
        if plane:
            planes.add(len(layers))
        layers.append(layer)
    return tuple(layers), frozenset(planes)


def _cells(box: BBox, grow: int) -> Iterator[tuple[int, int]]:
    for x in range((box[0] - grow) // CELL, (box[2] + grow) // CELL + 1):
        for y in range((box[1] - grow) // CELL, (box[3] + grow) // CELL + 1):
            yield x, y


def _reaches(p: Point, shape: Shape, least: float) -> bool:
    """Whether ``shape`` is closer than ``least`` to a point. Most shapes are far away, which their box tells quickly."""
    x0, y0, x1, y1 = shape.bbox
    x, y = p
    if x0 - x >= least or x - x1 >= least or y0 - y >= least or y - y1 >= least:
        return False
    return _gap(p, shape) < least


def _gap(p: Point, shape: Shape) -> float:
    points = shape.points
    if len(points) == 1:
        return math.hypot(p[0] - points[0][0], p[1] - points[0][1]) - shape.radius
    if len(points) == 2:
        return point_segment_distance(p, *points) - shape.radius
    return shape.distance(Shape((p,)))


class _Search:
    def __init__(
        self,
        room: _Room,
        pitch: int,
        window: BBox,
        stop: float,
        most: int,
        least: int,
        direct: bool = False,
        home: Collection[Layer] | None = None,
    ) -> None:
        self.room, self.pitch, self.stop = room, pitch, stop
        self.layers = room.layers
        cut = {layer for layer, _ in room.zones}
        #: what a step costs on each layer
        self.ground = [
            (OTHER_ZONE if layer in cut else 1.0) * (AWAY if home and layer not in home else 1.0)
            for layer in room.layers
        ]
        self.most, self.least = most, least  # widths
        self.direct = direct  # whether a line may reach a pad at any angle when that is shorter
        self.pads: list[CopperItem] = []
        self.low = (window[0] // pitch, window[1] // pitch)
        self.high = (-(-window[2] // pitch), -(-window[3] // pitch))
        self.free: dict[Node, bool] = {}
        self.vias: dict[tuple[int, int], bool] = {}
        self.barred: set[Node] = set()

    def run(self, start: list[CopperItem], goals: list[CopperItem], areas: list[Area]) -> Changes | None:
        begin, end = self._links(start), self._links(goals)
        self.pads = [i for i in (*start, *goals) if i.pad is not None]
        if not begin:
            return None
        for _ in range(6):
            path = self._path(begin, end, areas, goals)
            if path is None:
                return None
            found, bad = self._draw(path, begin, end)
            if found is not None:
                return found
            self.barred |= bad
            for node in bad:
                begin.pop(node, None)
                end.pop(node, None)
        return None

    # -- the grid ---------------------------------------------------------

    def _at(self, node: Node) -> Point:
        return node[0] * self.pitch, node[1] * self.pitch

    def _is_free(self, node: Node) -> bool:
        known = self.free.get(node)
        if known is None:
            inside = self.low[0] <= node[0] <= self.high[0] and self.low[1] <= node[1] <= self.high[1]
            known = inside and self.room.point_fits(self._at(node), self.room.width // 2, (self.layers[node[2]],))
            self.free[node] = known
        return known and node not in self.barred

    def _via_fits(self, node: Node) -> bool:
        key = node[:2]
        if key not in self.vias:
            self.vias[key] = self.room.via_fits(self._at(node))
        return self.vias[key]

    def _links(self, items: Iterable[CopperItem]) -> dict[Node, Point | None]:
        """Grid nodes on copper, each with the point the trace should begin at, if that is not the node itself."""
        found: dict[Node, Point | None] = {}
        for item in items:
            layers = [k for k, layer in enumerate(self.layers) if layer in item.layers]
            x0, y0, x1, y1 = item.shape.bbox
            x0, x1 = max(x0, self.low[0] * self.pitch), min(x1, self.high[0] * self.pitch)
            y0, y1 = max(y0, self.low[1] * self.pitch), min(y1, self.high[1] * self.pitch)
            if x0 > x1 or y0 > y1:
                continue
            for x in range(-(-x0 // self.pitch), x1 // self.pitch + 1):
                for y in range(-(-y0 // self.pitch), y1 // self.pitch + 1):
                    if _gap((x * self.pitch, y * self.pitch), item.shape) <= 0:
                        for k in layers:
                            if self._is_free((x, y, k)):
                                found.setdefault((x, y, k), item.anchors[0] if len(item.anchors) == 1 else None)
            for anchor in item.anchors:
                column, row = anchor[0] // self.pitch, anchor[1] // self.pitch
                for x in (column, column + 1):
                    for y in (row, row + 1):
                        for k in layers:
                            if self._is_free((x, y, k)):
                                found.setdefault((x, y, k), anchor)
        return found

    # -- searching --------------------------------------------------------

    def _path(
        self,
        begin: dict[Node, Point | None],
        end: dict[Node, Point | None],
        areas: list[Area],
        goals: list[CopperItem],
    ) -> list[Node] | None:
        """A* over the grid. Turns cost a little, vias and other nets' zones more."""
        pitch = self.pitch
        target = bbox_of([p for g in goals for p in g.anchors]) if goals and not areas else None
        via_cost = VIA_COST / pitch

        def ahead(node: Node) -> float:
            if target is None:
                return 0.0
            x, y = node[0] * pitch, node[1] * pitch
            dx = max(target[0] - x, 0, x - target[2]) / pitch
            dy = max(target[1] - y, 0, y - target[3]) / pitch
            return max(0.0, max(dx, dy) + 0.4142 * min(dx, dy) - 2)

        def arrived(node: Node) -> bool:
            if node in end:
                return True
            at, layer = self._at(node), self.layers[node[2]]
            return any(a.zone.layer is layer and a.piece.contains(at) for a in areas)

        cost = {node: 0.0 for node in begin}
        came: dict[Node, Node] = {}
        heap = [(ahead(node), node) for node in begin]
        heapq.heapify(heap)
        done: set[Node] = set()
        steps = 0
        while heap:
            _, node = heapq.heappop(heap)
            if node in done:
                continue
            done.add(node)
            if arrived(node):
                path = [node]
                while path[-1] in came:
                    path.append(came[path[-1]])
                return path[::-1]
            steps += 1
            if steps % 20 == 0:
                breathe()
            if steps % 500 == 0 and time.monotonic() > self.stop:
                raise _OutOfTime
            if steps > MOST_STEPS:
                return None
            x, y, layer = node
            before = came.get(node)
            heading = (x - before[0], y - before[1]) if before else (0, 0)
            base = cost[node]
            for dx, dy in _STEPS if layer not in self.room.planes else ():
                following = (x + dx, y + dy, layer)
                if following in done or not self._is_free(following):
                    continue
                price = base + (1.0 if dx == 0 or dy == 0 else 1.4142) * self.ground[layer]
                if heading != (0, 0) and heading != (dx, dy):
                    # A right angle or sharper is to be avoided more than a 45° bend.
                    price += 0.5 if heading[0] * dx + heading[1] * dy > 0 else 4.0
                if price < cost.get(following, math.inf):
                    cost[following], came[following] = price, node
                    heapq.heappush(heap, (price + ahead(following), following))
            for k in range(len(self.layers)):
                other = (x, y, k)
                if other not in done and self._is_free(other) and self._via_fits(node):
                    price = base + via_cost
                    if price < cost.get(other, math.inf):
                        cost[other], came[other] = price, node
                        heapq.heappush(heap, (price + ahead(other), other))
        return None

    # -- drawing ----------------------------------------------------------

    def _draw(
        self, path: list[Node], begin: dict[Node, Point | None], end: dict[Node, Point | None]
    ) -> tuple[Changes | None, set[Node]]:
        """Traces and vias along the path, or the nodes where they would not fit."""
        runs: list[tuple[int, list[Point]]] = []
        for node in path:
            if not runs or runs[-1][0] != node[2]:
                runs.append((node[2], []))
            runs[-1][1].append(self._at(node))
        if (first := begin.get(path[0])) is not None:
            runs[0][1].insert(0, first)
        if path[-1] in end and (last := end[path[-1]]) is not None:
            runs[-1][1].append(last)
        changes: Changes = {}
        bad: set[Node] = set()
        room = self.room
        for number, (layer, points) in enumerate(runs):
            if number:
                diameter, drill = room.via
                via = Via(new_id("via"), points[0], diameter, drill, room.net)
                changes[via.id] = via
            on = self.layers[layer]
            line = self._straightened(_merged(points), on)
            for p, q in zip(line, line[1:], strict=False):
                if not room.fits(Shape((p, q), room.width // 2), (on,)):
                    # Bars the middle of the piece, so that the next search goes around.
                    close = [
                        n for n in path if n[2] == layer and point_segment_distance(self._at(n), p, q) <= self.pitch
                    ]
                    bad |= {n for n in close if not self._comfortable(n)} or set(close[len(close) // 2 :][:1])
            if not bad:
                pads = [i.shape for i in self.pads if on in i.layers]
                fits = partial(room.fits, layers=(on,))
                for p, q, width in dressed(line, room.width, self.most, self.least, pads, fits):
                    trace = Trace(new_id("trc"), on, p, q, width, room.net)
                    changes[trace.id] = trace
        return (None, bad) if bad else (changes, bad)

    def _comfortable(self, node: Node) -> bool:
        return self.room.point_fits(self._at(node), self.room.width // 2 + self.pitch // 5, (self.layers[node[2]],))

    def _straightened(self, points: list[Point], layer: Layer) -> list[Point]:
        """Fewer corners where a direct way with one 45° bend also fits, and none that is sharp if possible."""

        def fits(p: Point, q: Point) -> bool:
            return self.room.fits(Shape((p, q), self.room.width // 2), (layer,))

        result, i = points[:1], 0
        while i < len(points) - 1:
            for j in range(len(points) - 1, i, -1):
                ways = [corner_path(points[i], points[j], CornerMode.DIAGONAL, swap) for swap in (False, True)]
                if self.direct:
                    old = _length(points[i : j + 1]) + 1
                    ways = [w for w in ways if _length(w) <= old]
                good = [w for w in ways if all(fits(p, q) for p, q in zip(w, w[1:], strict=False))]
                if len(result) > 1:
                    good.sort(key=lambda w: len(w) > 1 and is_sharp(result[-2], w[0], w[1]))
                if good or j == i + 1:
                    result += good[0][1:] if good else [points[j]]
                    break
            i = j
        return _merged(without_sharp_corners(_merged(result), fits))


def _length(line: list[Point]) -> float:
    return sum(dist(p, q) for p, q in zip(line, line[1:], strict=False))


_STEPS = ((1, 0), (1, 1), (0, 1), (-1, 1), (-1, 0), (-1, -1), (0, -1), (1, -1))


def _merged(points: list[Point]) -> list[Point]:
    """Without repeated points and corners that are none."""
    result: list[Point] = []
    for p in points:
        if result and p == result[-1]:
            continue
        if len(result) > 1:
            (ax, ay), (bx, by) = result[-2], result[-1]
            if (bx - ax) * (p[1] - by) == (by - ay) * (p[0] - bx) and (bx - ax) * (p[0] - bx) + (by - ay) * (
                p[1] - by
            ) >= 0:
                result.pop()
        result.append(p)
    return result


def without_copper(board: Board, nets: Collection[str]) -> Board:
    """A copy without the traces and vias of some nets."""
    copper: list[Trace | Via] = [*board.traces, *board.vias]
    gone = {o.id for o in copper if o.net in nets}
    return Board({k: o for k, o in board.objects.items() if k not in gone})


__all__ = ["Routed", "route_again", "route_missing", "usual_width", "via_sizes", "without_copper"]
