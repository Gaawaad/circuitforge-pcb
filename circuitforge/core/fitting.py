"""Makes the board as small as its parts and traces allow, and cuts away the areas that nothing uses."""

from __future__ import annotations

import math
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, replace

from .areas import grown, minus
from .edge import Radii, fitted
from .geometry import BBox, Point, bbox_of, edges, point_in_polygon, polygon_area
from .model import OUTLINE_ID, Board, Changes, Component, Outline, SilkText, Trace, Via, Zone
from .ops import OperationError, rectangle, set_outline
from .pacing import breathe
from .units import mm

#: Sizes are rounded up to this, so that the board gets handy measures.
GRID = mm(0.5)
#: The most squares in one direction that are looked at. Larger boards use larger squares.
CELLS = 240
#: A cut has to save this share of the rectangle, or the edge gets corners for next to nothing.
WORTH = 0.03
MOST_CUTS = 16
#: Cuts that are tried in detail before the search for another one ends
TRIES = 60
#: A zone that covers less than this share of the board can be there for its own sake.
SMALL_ZONE = 0.5


@dataclass(frozen=True, slots=True)
class Fit:
    corners: tuple[Point, ...]
    radii: Radii
    before: float  #: area in nm², 0 without an outline
    after: float

    @property
    def cuts(self) -> bool:
        return len(self.corners) > 4


def fit_board(board: Board, margin: int, radius: int = 0, smallest: int = mm(5), *, follow: bool = True) -> Fit:
    """The outline that leaves ``margin`` around everything on the board.

    With ``follow``, empty areas along the sides are cut away where that takes off at least ``smallest`` in both
    directions. The board stays in one piece, and is nowhere narrower than ``smallest``.
    """
    if margin < 0 or radius < 0 or smallest < GRID:
        raise OperationError("These sizes are not usable")
    used = list(_used(board, margin))
    if not used:
        raise OperationError("There are no parts on the board yet")
    corners: tuple[Point, ...]
    boxes = [bbox_of(points, reach) for points, reach, _ in used]
    limits = [limit for _, _, limit in used]
    clipped = [
        (max(b[0], c[0]), max(b[1], c[1]), min(b[2], c[2]), min(b[3], c[3])) for b, c in zip(boxes, limits, strict=True)
    ]
    span = max(
        max(b[2] for b in clipped) - min(b[0] for b in clipped), max(b[3] for b in clipped) - min(b[1] for b in clipped)
    )
    cell = GRID * max(1, math.ceil(span / GRID / CELLS))
    # What sticks out over the edge on purpose keeps the edge where it is, also between two grid lines.
    x0, y0 = (_down(min(b[i] for b in clipped), [c[i] for c in limits]) for i in (0, 1))
    x1, y1 = (_up(max(b[i] for b in clipped), [c[i] for c in limits], o) for i, o in ((2, x0), (3, y0)))
    corners = rectangle((x0, y0), (x1, y1))
    if follow:
        corners = _Cutter(used, (x0, y0, x1, y1), cell, smallest).run()
    need = board.rules.limits.edge_clearance
    old = board.outline
    return Fit(
        corners,
        _radii(corners, radius, margin, need),
        abs(polygon_area(old.points)) if old else 0,
        abs(polygon_area(corners)),
    )


def fit_changes(board: Board, fit: Fit) -> Changes:
    """The new outline. Zones that covered the whole board get its new shape too."""
    changes = set_outline(fit.corners, fit.radii)
    if old := board.outline:
        for zone in board.zones:
            if set(zone.points) == set(old.corners):
                changes[zone.id] = replace(zone, points=fit.corners)
    assert OUTLINE_ID in changes
    return changes


_EVERYWHERE = (-math.inf, -math.inf, math.inf, math.inf)
#: a convex shape, the distance around it that has to stay, and the box outside of which nothing is needed
_Used = tuple[tuple[Point, ...], int, tuple[float, float, float, float]]


def _down(value: float, limits: list[float]) -> int:
    return int(value) if value in limits else math.floor(value / GRID) * GRID


def _up(value: float, limits: list[float], start: int) -> int:
    return int(value) if value in limits else start + math.ceil((value - start) / GRID) * GRID


def _used(board: Board, margin: int) -> Iterator[_Used]:
    old = board.outline
    edge = bbox_of(old.points) if old else None
    silk = board.rules.limits.silk_clearance
    for obj in board.objects.values():
        if isinstance(obj, Component):
            limit: tuple[float, float, float, float] = _EVERYWHERE
            pads = board.pads(obj)
            box = bbox_of(obj.courtyard())
            if old and edge and _sticks_out(box, edge) and all(point_in_polygon(p.center, old.points) for p in pads):
                # A connector that reaches over the edge does so on purpose.
                limit = tuple(edge[i] if _beyond(box, edge, i) else _EVERYWHERE[i] for i in range(4))  # type: ignore[assignment]
            yield obj.courtyard(), margin, limit
            for pad in pads:
                yield pad.shape.points, pad.shape.radius + margin, limit
            for stroke in (*board.silk(obj), *board.label(obj)):
                yield stroke.points, stroke.radius + silk, limit
        elif isinstance(obj, SilkText):
            for stroke in obj.strokes():
                yield stroke.points, stroke.radius + silk, _EVERYWHERE
        elif isinstance(obj, (Trace, Via)):
            shape = obj.shape()
            yield shape.points, shape.radius + margin, _EVERYWHERE
        elif isinstance(obj, Zone) and old and _for_its_own_sake(obj, board, old):
            for a, b in edges(obj.points):
                yield (a, b), margin, _EVERYWHERE
    for cutout in board.cutouts:
        for a, b in edges(cutout.points):
            yield (a, b), margin, _EVERYWHERE


def _for_its_own_sake(zone: Zone, board: Board, outline: Outline) -> bool:
    """Whether an area of copper is there for a few parts, for example to cool one, and not under most of them."""
    if abs(polygon_area(zone.points)) >= SMALL_ZONE * abs(polygon_area(outline.points)):
        return False
    parts = board.components
    return 2 * sum(point_in_polygon(c.position, zone.points) for c in parts) < max(1, len(parts))


def _beyond(box: BBox, edge: BBox, i: int) -> bool:
    return box[i] < edge[i] if i < 2 else box[i] > edge[i]


def _sticks_out(box: BBox, edge: BBox) -> bool:
    return any(_beyond(box, edge, i) for i in range(4))


def _radii(corners: tuple[Point, ...], radius: int, margin: int, need: int) -> Radii:
    """A curve takes material away at an outer corner. It must not come too close to what lies in that corner."""
    if not radius:
        return ()
    most = max(0.0, (margin * math.sqrt(2) - need) / (math.sqrt(2) - 1))
    turn = polygon_area(corners)
    result = []
    for i, b in enumerate(corners):
        a, c = corners[i - 1], corners[(i + 1) % len(corners)]
        outer = ((b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])) * turn > 0
        result.append(min(radius, int(most)) if outer else radius)
    return tuple(int(r) for r in fitted(corners, tuple(result)))


class _Cutter:
    """Cuts rectangles off the sides of the board, the largest first, as long as each one is worth it."""

    def __init__(self, used: list[_Used], box: BBox, cell: int, smallest: int) -> None:
        self.box, self.cell, self.smallest = box, cell, smallest
        self.nx = max(1, math.ceil((box[2] - box[0]) / cell))
        self.ny = max(1, math.ceil((box[3] - box[1]) / cell))
        self.taken = [bytearray(self.nx) for _ in range(self.ny)]
        self.gone = [bytearray(self.nx) for _ in range(self.ny)]
        for item in used:
            breathe()
            self._mark(*item)

    def _mark(self, points: tuple[Point, ...], reach: int, limit: tuple[float, float, float, float]) -> None:
        """Every square that the shape with this distance around it touches, and at most a few more."""
        x0, y0, _, _ = self.box
        cell = self.cell
        low, high = min(p[1] for p in points), max(p[1] for p in points)
        first = max(0, math.floor((max(low - reach, limit[1]) - y0) / cell))
        last = min(self.ny - 1, math.ceil((min(high + reach, limit[3]) - y0) / cell) - 1)
        for row in range(first, last + 1):
            # The part of the shape that is near enough to reach this row
            a, b = max(low, y0 + row * cell - reach), min(high, y0 + (row + 1) * cell + reach)
            xs = [p[0] for p in points if a <= p[1] <= b]
            for p, q in edges(points):
                if p[1] != q[1]:
                    for y in (a, b):
                        if min(p[1], q[1]) <= y <= max(p[1], q[1]):
                            xs.append(round(p[0] + (q[0] - p[0]) * (y - p[1]) / (q[1] - p[1])))
            if not xs:
                continue
            left = max(0, math.floor((max(min(xs) - reach, limit[0]) - x0) / cell))
            right = min(self.nx, math.ceil((min(max(xs) + reach, limit[2]) - x0) / cell))
            if right > left:
                self.taken[row][left:right] = b"\1" * (right - left)

    def run(self) -> tuple[Point, ...]:
        x0, y0, x1, y1 = self.box
        shape = rectangle((x0, y0), (x1, y1))
        worth = max(self.smallest**2, WORTH * (x1 - x0) * (y1 - y0))
        for _ in range(MOST_CUTS):
            found = self._best(shape, worth)
            if found is None:
                break
            shape, cut = found
            for row in range(cut[1], cut[3]):
                self.gone[row][cut[0] : cut[2]] = b"\1" * (cut[2] - cut[0])
        return shape

    def _best(self, shape: tuple[Point, ...], worth: float) -> tuple[tuple[Point, ...], BBox] | None:
        sums = self._sums()

        def gain(c: BBox) -> int:
            return sums[c[3]][c[2]] - sums[c[1]][c[2]] - sums[c[3]][c[0]] + sums[c[1]][c[0]]

        least = worth / self.cell**2
        found = {c: g for c in self._cuts(shape) if (g := gain(c)) >= least}
        for cut in sorted(found, key=lambda c: (-found[c], c))[:TRIES]:
            breathe()
            if made := self._without(shape, cut):
                return made, cut
        return None

    def _sums(self) -> list[list[int]]:
        """How many squares of board lie below and left of each grid point."""
        sums = [[0] * (self.nx + 1)]
        for row in self.gone:
            line, total = [0], 0
            for x, gone in enumerate(row):
                total += not gone
                line.append(sums[-1][x + 1] + total)
            sums.append(line)
        return sums

    def _cuts(self, shape: tuple[Point, ...]) -> set[BBox]:
        """Empty rectangles that start at a side, in squares, with variants that suit the shape better."""
        nx, ny = self.nx, self.ny
        x0, y0, _, _ = self.box
        size = math.ceil(self.smallest / self.cell)
        lines_x = {round((p[0] - x0) / self.cell) for p in shape}
        lines_y = {round((p[1] - y0) / self.cell) for p in shape}
        columns = [bytes(row[x] for row in self.taken) for x in range(nx)]
        result: set[BBox] = set()
        for side in range(4):
            lanes = columns if side < 2 else self.taken
            depth_all, width_all = (ny, nx) if side < 2 else (nx, ny)
            along, across = (lines_x, lines_y) if side < 2 else (lines_y, lines_x)
            if side % 2:
                heights = [depth_all if (k := lane.rfind(1)) < 0 else depth_all - 1 - k for lane in lanes]
                across = {depth_all - v for v in across}
            else:
                heights = [depth_all if (k := lane.find(1)) < 0 else k for lane in lanes]
            for start, end, depth in _rectangles(heights):
                starts = {start, *(v for v in along if start < v < start + size)}
                ends = {end, *(v for v in along if end - size < v < end)}
                depths = {depth, min(depth, depth_all - size), *(v for v in across if depth - size < v < depth)}
                for a in starts:
                    for b in ends:
                        for d in depths:
                            if b - a < size or d < size or (a == 0 and b == width_all and d == depth_all):
                                continue
                            low, high = (depth_all - d, depth_all) if side % 2 else (0, d)
                            result.add((a, low, b, high) if side < 2 else (low, a, high, b))
        return result

    def _without(self, shape: tuple[Point, ...], cut: BBox) -> tuple[Point, ...] | None:
        """The board without this rectangle, or None if that is no good board."""
        x0, y0, x1, y1 = self.box
        far = self.cell  # beyond the side, so that no sliver stays there
        left = x0 + cut[0] * self.cell if cut[0] else x0 - far
        low = y0 + cut[1] * self.cell if cut[1] else y0 - far
        right = x0 + cut[2] * self.cell if cut[2] < self.nx else x1 + far
        high = y0 + cut[3] * self.cell if cut[3] < self.ny else y1 + far
        left_over = minus([shape], [rectangle((left, low), (right, high))])
        if len(left_over) != 1:
            return None
        ring = _simple(left_over[0])
        if any(max(abs(a[0] - b[0]), abs(a[1] - b[1])) < self.smallest for a, b in edges(ring)):
            return None
        # A bridge that is too narrow falls apart when the board is made smaller all around.
        return ring if len(grown([ring], -(self.smallest // 2 - 1))) == 1 else None


def _simple(ring: Sequence[Point]) -> tuple[Point, ...]:
    """The corners of a ring of level and upright lines, without points in the middle of a side."""
    points = [(int(x), int(y)) for x, y in ring]
    n = len(points)
    kept = [
        p
        for i, p in enumerate(points)
        if not (
            points[i - 1][0] == p[0] == points[(i + 1) % n][0] or points[i - 1][1] == p[1] == points[(i + 1) % n][1]
        )
    ]
    return tuple(kept if polygon_area(kept) > 0 else kept[::-1])


def _rectangles(heights: list[int]) -> Iterator[tuple[int, int, int]]:
    """The rectangles below a row of columns that cannot get any larger: first column, column after the last, height."""
    open_: list[tuple[int, int]] = []
    for i, height in enumerate([*heights, 0]):
        start = i
        while open_ and open_[-1][1] > height:
            start, tall = open_.pop()
            yield start, i, tall
        if height and (not open_ or open_[-1][1] < height):
            open_.append((start, height))
