"""Ways around obstacles for a trace that is drawn by hand.

Works without a grid, so that the trace lies exactly as close to other copper as
the rules allow. Every obstacle has an eight-sided hull at that distance, and a
way bends at the corners of hulls. Corners are only looked at once a line has run
into their obstacle, so open boards cost next to nothing. This has to keep up with the
mouse: every search ends when its time is up.
"""

from __future__ import annotations

import heapq
import itertools
import math
import time
from collections.abc import Callable, Collection, Iterator
from dataclasses import dataclass, field

from .connectivity import copper_items
from .corners import is_odd, without_sharp_corners
from .geometry import BBox, BoxIndex, Point, Shape, dist, edges
from .model import Board, Layer, PadKind
from .routing import CornerMode, corner_path
from .units import mm

CORNER = mm(0.3)  # a corner is worth this much detour
SHARP = mm(3)  # and one of 90° or more this much
SPARE = 50  # nanometres that lines keep in addition, for rounding
SLACK = 200  # and this little can be missing

Direction = tuple[int, int]
Extent = tuple[float, float, float, float]  # along x, y, x + y and x - y


@dataclass(slots=True)
class Obstacle:
    shape: Shape
    need: float  # from its core to the middle of the trace
    #: of the hull
    low: Extent = field(init=False)
    high: Extent = field(init=False)

    def __post_init__(self) -> None:
        self.low, self.high = _extent(self.shape.points, self.need)

    def blocks(self, p: Point, q: Point) -> bool:
        """Whether the middle of a trace from p to q would come too close."""
        (x0, y0, s0, d0), (x1, y1, s1, d1) = self.low, self.high
        px, py = p
        qx, qy = q
        if (px <= x0 and qx <= x0) or (px >= x1 and qx >= x1) or (py <= y0 and qy <= y0) or (py >= y1 and qy >= y1):
            return False
        ps, qs, pd, qd = px + py, qx + qy, px - py, qx - qy
        if (ps <= s0 and qs <= s0) or (ps >= s1 and qs >= s1) or (pd <= d0 and qd <= d0) or (pd >= d1 and qd >= d1):
            return False
        return Shape(self.shape.points).distance(Shape((p, q))) < self.need - SLACK

    def corners(self, square: bool) -> Iterator[Point]:
        """Corners of the hull, or of hulls around its ends where its sides run at odd angles."""
        points = self.shape.points
        odd = len(points) > 1 and any(is_odd(a, b) for a, b in edges(points))
        for part in [(p,) for p in points] if odd else [points]:
            (x0, y0, s0, d0), (x1, y1, s1, d1) = _extent(part, self.need + SPARE)
            if square:
                found = [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]
            else:
                found = [(x1, s1 - x1), (s1 - y1, y1), (d0 + y1, y1), (x0, x0 - d0)]
                found += [(x0, s0 - x0), (s0 - y0, y0), (d1 + y0, y0), (x1, x1 - d1)]
            for x, y in found:
                yield round(x), round(y)

    def beside(self, p: Point) -> Iterator[Point]:
        """Points on the hull that are close to p."""
        (x0, y0, s0, d0), (x1, y1, s1, d1) = _extent(self.shape.points, self.need + SPARE)
        x, y = p
        yield from ((round(x0), y), (round(x1), y), (x, round(y0)), (x, round(y1)))
        for s in (s0, s1):
            k = (s - x - y) / 2
            yield round(x + k), round(y + k)
        for d in (d0, d1):
            k = (d - x + y) / 2
            yield round(x + k), round(y - k)
        yield from self.corners(False)


def _extent(points: Collection[Point], grow: float) -> tuple[Extent, Extent]:
    wide = grow * math.sqrt(2)
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    sums, differences = [x + y for x, y in points], [x - y for x, y in points]
    return (
        (min(xs) - grow, min(ys) - grow, min(sums) - wide, min(differences) - wide),
        (max(xs) + grow, max(ys) + grow, max(sums) + wide, max(differences) + wide),
    )


@dataclass(frozen=True, slots=True)
class _Thing:
    """Something on the board that keeps new copper away."""

    shape: Shape
    gap: int
    layers: Collection[Layer]


class Surroundings:
    """What keeps the copper of one net away, on every layer and for every width.

    Copper without a net is avoided too, and everything when the new copper has no net yet."""

    def __init__(self, board: Board, net: str | None) -> None:
        limits, every = board.rules.limits, board.copper
        self.every = every
        self.things: list[_Thing] = []
        #: for vias: (middle of another hole, its radius and the distance to keep)
        self.holes: list[tuple[Point, int]] = []
        gaps: dict[str | None, int] = {}
        for item in copper_items(board):
            if net is None or item.net != net:
                if item.net not in gaps:
                    gaps[item.net] = board.clearance_between(net, item.net)
                self.things.append(_Thing(item.shape, gaps[item.net], item.layers))
        for pad in board.all_pads():
            if pad.kind is PadKind.HOLE:
                self.things.append(_Thing(pad.shape, limits.hole_clearance, every))
            if pad.drill:
                self.holes.append((pad.center, pad.drill // 2 + limits.hole_spacing))
                if pad.net != net or net is None:
                    hole = Shape((pad.center,), pad.drill // 2)
                    self.things.append(_Thing(hole, limits.hole_clearance, every))
        for via in board.vias:
            self.holes.append((via.position, via.drill // 2 + limits.hole_spacing))
            if via.net != net or net is None:
                self.things.append(_Thing(Shape((via.position,), via.drill // 2), limits.hole_clearance, every))
        self.rim = board.rim
        if self.rim:
            edge = limits.edge_clearance
            self.things += [_Thing(side, edge, every) for side in self.rim.sides]
        self.reach = max((t.gap for t in self.things), default=0)
        self.index = BoxIndex(t.shape.bbox for t in self.things)


class Avoider:
    """Finds ways for a trace of one width on some layers.

    ``ends`` are the places where the trace may begin or end on copper. What is already closer to them
    than the rules allow, such as the next pad of a small package, has to let the trace out."""

    def __init__(
        self, around: Surroundings, width: int, layers: Collection[Layer], ends: Collection[Point] = ()
    ) -> None:
        self.around, self.radius, self.layers = around, width // 2, layers
        self.ends = [Shape((p,), self.radius) for p in ends]
        self.known: dict[int, Obstacle | None] = {}

    def _obstacle(self, k: int) -> Obstacle | None:
        if k not in self.known:
            thing, gap = self.around.things[k], float(self.around.things[k].gap)
            found = not set(self.layers).isdisjoint(thing.layers)
            for end in self.ends if found else ():
                x0, y0, x1, y1 = end.bbox
                a0, b0, a1, b1 = thing.shape.bbox
                if a0 - x1 < gap and x0 - a1 < gap and b0 - y1 < gap and y0 - b1 < gap:
                    gap = min(gap, end.distance(thing.shape))
                    if gap <= 0:  # the trace begins or ends on it
                        found = False
                        break
            self.known[k] = Obstacle(thing.shape, thing.shape.radius + gap + self.radius) if found else None
        return self.known[k]

    def _near(self, box: BBox) -> Iterator[tuple[int, Obstacle]]:
        far = self.radius + self.around.reach
        for k in self.around.index.near((box[0] - far, box[1] - far, box[2] + far, box[3] + far)):
            if obstacle := self._obstacle(k):
                yield k, obstacle

    def _hit(self, p: Point, q: Point) -> tuple[int, Obstacle] | None:
        box = (min(p[0], q[0]), min(p[1], q[1]), max(p[0], q[0]), max(p[1], q[1]))
        return next((found for found in self._near(box) if found[1].blocks(p, q)), None)

    def fits(self, p: Point, q: Point) -> bool:
        return self._hit(p, q) is None

    def spot(self, p: Point, reach: int = mm(3), drill: int = 0) -> Point | None:
        """The closest place to p that is free, if there is one within reach. With ``drill``, it is for a via."""
        rim = self.around.rim

        def free(at: Point) -> bool:
            if not self.fits(at, at) or (rim and not rim.contains(at)):
                return False
            return not drill or all(dist(at, hole) >= least + drill // 2 for hole, least in self.around.holes)

        if free(p):
            return p
        found = {q for _, o in self._near((p[0], p[1], p[0], p[1])) if o.blocks(p, p) for q in o.beside(p)}
        # Where hulls overlap, the closest free place can be at any of those nearby.
        for step in range(2):
            for q in sorted(found, key=lambda q: (dist(p, q), q)):
                if dist(p, q) <= reach and free(q):
                    return q
            if step == 0:
                box = (p[0] - reach, p[1] - reach, p[0] + reach, p[1] + reach)
                found = {q for _, o in self._near(box) for q in o.beside(p)}
                if drill:
                    for (x, y), least in self.around.holes:
                        if abs(x - p[0]) < reach and abs(y - p[1]) < reach:
                            found |= set(Obstacle(Shape(((x, y),)), least + drill // 2).beside(p))
        return None

    def way(self, a: Point, b: Point, mode: CornerMode, swap: bool = False, seconds: float = 1.0) -> list[Point] | None:
        """The shortest way from a to b with few corners, or None when none was found in time."""
        search = Search(self, a, b, mode, swap)
        search.go_on(seconds)
        return search.found


class Search:
    """A search for a way that can be done in parts, so that the window stays responsive.

    ``found`` is the way once ``over`` is true, or None if there is none."""

    def __init__(self, room: Avoider, a: Point, b: Point, mode: CornerMode, swap: bool = False) -> None:
        self.room, self.mode = room, mode
        self.found: list[Point] | None = None
        self.over = True
        self._parts: list[tuple[bool, Iterator[list[Point] | None]]] = []
        plain = [corner_path(a, b, mode, s) for s in (swap, not swap)]
        for line in plain:
            if all(room.fits(p, q) for p, q in zip(line, line[1:], strict=False)):
                self.found = line
                return
        if not (room.fits(a, a) and room.fits(b, b)):
            return
        self.over = False
        there = (False, _Search(room, a, b, mode, swap).run())
        # Now and then it looks from the other end too, because an end that is walled in is soon noticed from there.
        self._parts = [there, there, there, (True, _Search(room, b, a, mode, not swap).run())]

    def go_on(self, seconds: float) -> bool:
        """Search for a while. Returns whether the search is over."""
        stop = time.perf_counter() + seconds
        while not self.over and time.perf_counter() < stop:
            for back, part in self._parts:
                try:
                    line = next(part)
                except StopIteration:  # everything that can be reached from this end was seen
                    self.over = True
                    break
                if line:
                    self.over = True
                    self.found = line[::-1] if back else line
                    if self.mode is CornerMode.DIAGONAL:
                        self.found = without_sharp_corners(self.found, self.room.fits)
                    break
        return self.over


class _Search:
    """A* over the corners of hulls. A line is only measured when it is the most promising one left."""

    def __init__(self, room: Avoider, a: Point, b: Point, mode: CornerMode, swap: bool) -> None:
        self.room, self.a, self.b, self.mode, self.swap = room, a, b, mode, swap
        self.nodes: list[Point] = [b]
        self.seen = {a, b}
        self.met: set[int] = set()  # obstacles that a line ran into
        self.open: set[Point] = {b}
        self.buried: set[Point] = set()  # corners that are too close to something else
        self.measured: dict[tuple[Point, Point], bool] = {}
        self.length: Callable[[Point, Point], float] = {
            CornerMode.DIAGONAL: _diagonal,
            CornerMode.RIGHT_ANGLE: lambda p, q: abs(p[0] - q[0]) + abs(p[1] - q[1]),
            CornerMode.FREE: dist,
        }[mode]
        self.ahead = {b: 0.0}  # how far it is from each corner to the end

    def run(self) -> Iterator[list[Point] | None]:
        """Yields None from time to time, and the way at the end. Just ends when there is no way."""
        # (estimate of the whole, length so far, count, place, which of the two ways there, place before)
        heap: list[tuple[float, float, int, Point, bool, Point]] = []
        came: dict[Point, list[Point]] = {}  # the line from the place before
        done: dict[Point, tuple[float, Direction]] = {self.a: (0.0, (0, 0))}
        count = itertools.count()
        ahead, length, mode = self.ahead, self.length, self.mode

        def offer(at: Point, nodes: list[Point]) -> None:
            so_far, heading = done[at]
            for node in nodes:
                if node in done:
                    continue
                base = so_far + length(at, node)
                for other, (first, bends) in enumerate(_ways(at, node, mode, self.swap)):
                    price = base + bends + other + _turn(heading, first)
                    heapq.heappush(heap, (price + ahead[node], price, next(count), node, bool(other), at))

        offer(self.a, self.nodes)
        turns = 0
        while heap:
            turns += 1
            if turns % 32 == 0:
                yield None
            _, price, _, node, other, before = heapq.heappop(heap)
            if node in done or node in self.buried:
                continue
            line = corner_path(before, node, mode, self.swap != other)
            new = self._measure(line)
            if new is not None:
                if new:
                    self.nodes += new
                    ahead.update((n, length(n, self.b)) for n in new)
                    for old in done:
                        offer(old, new)
                continue
            done[node], came[node] = (price, _direction(line[-2], line[-1])), line
            if node == self.b:
                way = [node]
                while way[-1] in came:
                    way += came[way[-1]][-2::-1]
                yield _merged(way[::-1])
                return
            self.nodes.remove(node)
            offer(node, self.nodes)

    def _measure(self, line: list[Point]) -> list[Point] | None:
        """None when the line fits. Otherwise the corners of what it ran into, if that was not known yet."""
        end = line[-1]
        if end in self.buried:
            return []
        hit = self.room._hit(end, end) if end not in self.open else None
        if hit:  # this corner lies within another hull, so the way may have to go around both
            self.buried.add(end)
            self.nodes.remove(end)
            return self._meet(*hit)
        self.open.add(end)
        for p, q in zip(line, line[1:], strict=False):
            known = self.measured.get((p, q))
            if known is None:
                hit = self.room._hit(p, q)
                self.measured[p, q] = hit is None
                if hit:
                    return self._meet(*hit)
            elif not known:
                return []
        return None

    def _meet(self, k: int, obstacle: Obstacle) -> list[Point]:
        if k in self.met:
            return []
        self.met.add(k)
        new = [c for c in obstacle.corners(self.mode is CornerMode.RIGHT_ANGLE) if c not in self.seen]
        self.seen.update(new)
        return list(dict.fromkeys(new))


def _diagonal(p: Point, q: Point) -> float:
    dx, dy = abs(p[0] - q[0]), abs(p[1] - q[1])
    return max(dx, dy) + 0.41421356 * min(dx, dy)


def _direction(p: Point, q: Point) -> Direction:
    """Where a line goes, in short. Lines at odd angles are told apart in steps of 15°."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    if dx and dy and dx != dy and dx != -dy:
        angle = math.radians(round(math.degrees(math.atan2(dy, dx)) / 15) * 15)
        return round(100 * math.cos(angle)), round(100 * math.sin(angle))
    return 100 * ((dx > 0) - (dx < 0)), 100 * ((dy > 0) - (dy < 0))


def _ways(p: Point, q: Point, mode: CornerMode, swap: bool) -> tuple[tuple[Direction, int], ...]:
    """The direction in which each way of ``corner_path`` leaves p, and the price of its corner."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    if mode is CornerMode.FREE or not dx or not dy or (mode is CornerMode.DIAGONAL and (dx == dy or dx == -dy)):
        return ((_direction(p, q), 0),)
    x, y = 100 if dx > 0 else -100, 100 if dy > 0 else -100
    along = (x, 0) if mode is CornerMode.RIGHT_ANGLE or abs(dx) > abs(dy) else (0, y)
    two = (along, CORNER), ((0, y) if mode is CornerMode.RIGHT_ANGLE else (x, y), CORNER)
    return two[::-1] if swap else two


def _turn(a: Direction, b: Direction) -> int:
    if a == (0, 0) or a == b:
        return 0
    return CORNER if a[0] * b[0] + a[1] * b[1] > 0 else SHARP


def _merged(points: list[Point]) -> list[Point]:
    """Without corners that are none."""
    line: list[Point] = []
    for p in points:
        if line and p == line[-1]:
            continue
        if len(line) > 1:
            (ax, ay), (bx, by) = line[-2:]
            if (bx - ax) * (p[1] - by) == (by - ay) * (p[0] - bx) and (bx - ax) * (p[0] - bx) + (by - ay) * (
                p[1] - by
            ) > 0:
                line.pop()
        line.append(p)
    return line
