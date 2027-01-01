"""Plane geometry on integer nanometre coordinates.

Coordinate system: X grows to the right, Y grows **up**, and positive angles
turn counter-clockwise, as in Gerber files.

All copper is described by :class:`Shape`: a point, a segment or a convex
polygon, swept by a disc of a given radius. Round pads, ovals, rectangles,
rounded rectangles, traces and vias are all exact in that form, so a single
distance function serves hit testing, connectivity and clearance checks.
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass
from functools import cached_property

from .pacing import breathe

Point = tuple[int, int]
BBox = tuple[int, int, int, int]  # min x, min y, max x, max y

_QUARTER = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def normalize_angle(degrees: float) -> float:
    """Wrap to [0, 360) with 0.001 degree resolution."""
    return round(degrees % 360.0, 3) % 360.0


def rotate(p: Point, degrees: float) -> Point:
    """Rotate about the origin. Multiples of 90 degrees are exact."""
    angle = normalize_angle(degrees)
    if angle in _QUARTER:
        c, s = _QUARTER[int(angle)]
        return (p[0] * c - p[1] * s, p[0] * s + p[1] * c)
    rad = math.radians(angle)
    cos, sin = math.cos(rad), math.sin(rad)
    return (round(p[0] * cos - p[1] * sin), round(p[0] * sin + p[1] * cos))


def rotate_about(p: Point, center: Point, degrees: float) -> Point:
    x, y = rotate((p[0] - center[0], p[1] - center[1]), degrees)
    return (x + center[0], y + center[1])


def local_to_board(p: Point, origin: Point, degrees: float, mirrored: bool) -> Point:
    """Map a footprint-local point to the board.

    A part on the bottom side is mirrored in its own X axis direction first,
    then rotated, then moved.
    """
    x, y = rotate((-p[0], p[1]) if mirrored else p, degrees)
    return (x + origin[0], y + origin[1])


def dist(a: Point, b: Point) -> float:
    return math.hypot(b[0] - a[0], b[1] - a[1])


def _cross(o: Point, a: Point, b: Point) -> int:
    return (a[0] - o[0]) * (b[1] - o[1]) - (a[1] - o[1]) * (b[0] - o[0])


def _on_segment(p: Point, a: Point, b: Point) -> bool:
    """Whether p, known to be collinear with ab, lies between a and b."""
    return min(a[0], b[0]) <= p[0] <= max(a[0], b[0]) and min(a[1], b[1]) <= p[1] <= max(a[1], b[1])


def segments_intersect(a: Point, b: Point, c: Point, d: Point) -> bool:
    """Exact test, true also when the segments only touch or overlap."""
    d1, d2 = _cross(c, d, a), _cross(c, d, b)
    d3, d4 = _cross(a, b, c), _cross(a, b, d)
    if ((d1 > 0) != (d2 > 0)) and d1 and d2 and ((d3 > 0) != (d4 > 0)) and d3 and d4:
        return True
    return (
        (d1 == 0 and _on_segment(a, c, d))
        or (d2 == 0 and _on_segment(b, c, d))
        or (d3 == 0 and _on_segment(c, a, b))
        or (d4 == 0 and _on_segment(d, a, b))
    )


def closest_on_segment(p: Point, a: Point, b: Point) -> tuple[float, float]:
    dx, dy = b[0] - a[0], b[1] - a[1]
    length2 = dx * dx + dy * dy
    if length2 == 0:
        return a
    t = max(0.0, min(1.0, ((p[0] - a[0]) * dx + (p[1] - a[1]) * dy) / length2))
    return (a[0] + t * dx, a[1] + t * dy)


def point_segment_distance(p: Point, a: Point, b: Point) -> float:
    qx, qy = closest_on_segment(p, a, b)
    return math.hypot(p[0] - qx, p[1] - qy)


def segment_distance(a: Point, b: Point, c: Point, d: Point) -> float:
    if segments_intersect(a, b, c, d):
        return 0.0
    return min(
        point_segment_distance(a, c, d),
        point_segment_distance(b, c, d),
        point_segment_distance(c, a, b),
        point_segment_distance(d, a, b),
    )


def edges(points: Sequence[Point]) -> Iterable[tuple[Point, Point]]:
    """Closed polygon edges; one edge for a segment, a null edge for a point."""
    n = len(points)
    if n <= 2:
        return ((points[0], points[-1]),)
    return ((points[i], points[(i + 1) % n]) for i in range(n))


def point_in_polygon(p: Point, polygon: Sequence[Point]) -> bool:
    """True inside or on the edge (even-odd rule)."""
    x, y = p
    inside = False
    a = polygon[-1] if polygon else p
    for b in polygon:
        ya, yb = a[1], b[1]
        if (ya < y and yb < y) or (ya > y and yb > y):  # most sides of a curve are above or below
            a = b
            continue
        turn = (b[0] - a[0]) * (y - ya) - (yb - ya) * (x - a[0])
        if turn == 0 and _on_segment(p, a, b):
            return True
        if (ya > y) != (yb > y) and (turn > 0) == (yb > ya):
            inside = not inside
        a = b
    return inside


def polygon_area(polygon: Sequence[Point]) -> float:
    """Signed area in nm²; positive when counter-clockwise."""
    return sum(a[0] * b[1] - b[0] * a[1] for a, b in edges(polygon)) / 2


def polygon_problem(polygon: Sequence[Point]) -> str | None:
    """Explain why a polygon cannot be a board outline, or return None."""
    if len(polygon) < 3:
        return "it needs at least three corners"
    n = len(polygon)
    sides = list(edges(polygon))
    if any(a == b for a, b in sides):
        return "two neighbouring corners are at the same point"
    for i in range(n):
        for j in range(i + 1, n):
            a, b = sides[i]
            c, d = sides[j]
            if j == i + 1 or (i == 0 and j == n - 1):
                # Neighbours share one corner; they may not fold back on each other.
                shared, p, q = (b, a, d) if j == i + 1 else (a, b, c)
                if _cross(shared, p, q) == 0 and (
                    (p[0] - shared[0]) * (q[0] - shared[0]) + (p[1] - shared[1]) * (q[1] - shared[1]) > 0
                ):
                    return "two sides lie on top of each other"
            elif segments_intersect(a, b, c, d):
                return "its sides cross each other"
    if polygon_area(polygon) == 0:
        return "it has no area"
    return None


def bbox_of(points: Iterable[Point], margin: int = 0) -> BBox:
    breathe()
    pts = list(points)
    xs = [p[0] for p in pts]
    ys = [p[1] for p in pts]
    return (min(xs) - margin, min(ys) - margin, max(xs) + margin, max(ys) + margin)


def bbox_union(boxes: Iterable[BBox]) -> BBox | None:
    items = list(boxes)
    if not items:
        return None
    return (
        min(b[0] for b in items),
        min(b[1] for b in items),
        max(b[2] for b in items),
        max(b[3] for b in items),
    )


def bbox_overlap(a: BBox, b: BBox) -> bool:
    return a[0] <= b[2] and b[0] <= a[2] and a[1] <= b[3] and b[1] <= a[3]


def bbox_contains(outer: BBox, inner: BBox) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


@dataclass(frozen=True)
class Shape:
    """A point, segment or convex polygon swept by a disc of ``radius``."""

    points: tuple[Point, ...]
    radius: int = 0

    @cached_property
    def bbox(self) -> BBox:
        return bbox_of(self.points, self.radius)

    def contains(self, p: Point, margin: float = 0) -> bool:
        if len(self.points) > 2 and point_in_polygon(p, self.points):
            return True
        reach = self.radius + margin
        return any(point_segment_distance(p, a, b) <= reach for a, b in edges(self.points))

    def distance(self, other: Shape) -> float:
        """Gap between the two outlines; zero or negative means they touch."""
        breathe()
        reach = self.radius + other.radius
        if len(self.points) > 2 and point_in_polygon(other.points[0], self.points):
            return -float(reach)
        if len(other.points) > 2 and point_in_polygon(self.points[0], other.points):
            return -float(reach)
        core = min(segment_distance(a, b, c, d) for a, b in edges(self.points) for c, d in edges(other.points))
        return core - reach

    def touches(self, other: Shape) -> bool:
        return bbox_overlap(self.bbox, other.bbox) and self.distance(other) <= 0


def nearest_points(a: Shape, b: Shape) -> tuple[tuple[float, float], tuple[float, float]]:
    """The points of the two cores that are closest to each other (equal where they cross)."""
    best: tuple[float, tuple[float, float], tuple[float, float]] | None = None
    for p, q in edges(a.points):
        for r, s in edges(b.points):
            if segments_intersect(p, q, r, s):
                hit = _crossing(p, q, r, s)
                return hit, hit
            for near, far in (
                (p, closest_on_segment(p, r, s)),
                (q, closest_on_segment(q, r, s)),
                (closest_on_segment(r, p, q), r),
                (closest_on_segment(s, p, q), s),
            ):
                d = math.hypot(near[0] - far[0], near[1] - far[1])
                if best is None or d < best[0]:
                    best = (d, near, far)
    assert best is not None
    return best[1], best[2]


def _crossing(p: Point, q: Point, r: Point, s: Point) -> tuple[float, float]:
    dx, dy, ex, ey = q[0] - p[0], q[1] - p[1], s[0] - r[0], s[1] - r[1]
    cross = dx * ey - dy * ex
    if cross == 0:  # they overlap along a line
        return next((c for c in (p, q) if _on_segment(c, r, s)), r)
    t = ((r[0] - p[0]) * ey - (r[1] - p[1]) * ex) / cross
    return (p[0] + t * dx, p[1] + t * dy)


def between(a: Shape, b: Shape) -> Point:
    """The middle of the narrowest place between two shapes."""
    (px, py), (qx, qy) = nearest_points(a, b)
    d = math.hypot(qx - px, qy - py)
    if d == 0:
        return (round(px), round(py))
    # Halfway between the outlines rather than between the cores.
    t = min(1.0, max(0.0, (a.radius + d - b.radius) / (2 * d)))
    return (round(px + t * (qx - px)), round(py + t * (qy - py)))


def convex_overlap(a: Sequence[Point], b: Sequence[Point]) -> float:
    """How deep two convex polygons reach into each other; zero when they only touch."""
    depth = math.inf
    for p, q in (*edges(a), *edges(b)):
        nx, ny = p[1] - q[1], q[0] - p[0]
        length = math.hypot(nx, ny)
        if length == 0:
            continue
        u = [(x * nx + y * ny) / length for x, y in a]
        v = [(x * nx + y * ny) / length for x, y in b]
        depth = min(depth, max(u) - min(v), max(v) - min(u))
        if depth <= 1e-6:
            return 0.0
    return depth


def near_pairs(boxes: Sequence[BBox], reach: int = 0) -> Iterator[tuple[int, int]]:
    """Index pairs of boxes that are at most ``reach`` apart (sweep over the X axis)."""
    active: list[int] = []
    for i in sorted(range(len(boxes)), key=lambda k: boxes[k][0]):
        breathe()
        x0, y0, _, y1 = boxes[i]
        x0, y0, y1 = x0 - reach, y0 - reach, y1 + reach
        active = [j for j in active if boxes[j][2] >= x0]
        for j in active:
            if boxes[j][1] <= y1 and y0 <= boxes[j][3]:
                yield (j, i) if j < i else (i, j)
        active.append(i)


class BoxIndex:
    """Finds the boxes near a place without looking at all of them.

    Boxes are listed in the squares of a grid that they touch. Very large ones
    are kept apart, so that they do not fill the grid.
    """

    _MOST = 64  # squares one box may occupy

    def __init__(self, boxes: Iterable[BBox], cell: int = 2_000_000) -> None:
        self.boxes = list(boxes)
        self._cell = cell
        self._cells: dict[tuple[int, int], list[int]] = {}
        self._large: list[int] = []
        for k, (x0, y0, x1, y1) in enumerate(self.boxes):
            breathe()
            i0, i1, j0, j1 = x0 // cell, x1 // cell, y0 // cell, y1 // cell
            if (i1 - i0 + 1) * (j1 - j0 + 1) > self._MOST:
                self._large.append(k)
                continue
            for i in range(i0, i1 + 1):
                for j in range(j0, j1 + 1):
                    self._cells.setdefault((i, j), []).append(k)

    def near(self, box: BBox) -> list[int]:
        """Indices of the boxes that overlap or touch ``box``, in ascending order."""
        x0, y0, x1, y1 = box
        cell, boxes = self._cell, self.boxes
        i0, i1, j0, j1 = x0 // cell, x1 // cell, y0 // cell, y1 // cell
        found: Iterable[int]
        if (i1 - i0 + 1) * (j1 - j0 + 1) > len(self._cells):
            found = range(len(boxes))
        else:
            some = set(self._large)
            for i in range(i0, i1 + 1):
                for j in range(j0, j1 + 1):
                    some.update(self._cells.get((i, j), ()))
            found = sorted(some)
        return [k for k in found if bbox_overlap(box, boxes[k])]


def swept_outline(shape: Shape, grow: int = 0, tolerance: int = 2_000) -> list[Point]:
    """A polygon around a shape grown by ``grow``.

    Round corners are replaced by tangents, so the polygon never lies inside
    the true outline and exceeds it by at most about ``tolerance``.
    """
    breathe()
    r = shape.radius + grow
    core = list(shape.points)
    if len(core) > 2 and polygon_area(core) < 0:
        core.reverse()
    if len(core) == 2 and core[0] == core[1]:
        core.pop()
    if r <= 0:
        return core
    # A step angle whose circumscribed corner sticks out by the tolerance.
    step = 2 * math.acos(r / (r + tolerance))
    result: list[Point] = []
    n = len(core)
    for i, (x, y) in enumerate(core):
        if n == 1:
            start, turn = 0.0, 2 * math.pi
        else:
            px, py = core[i - 1]
            qx, qy = core[(i + 1) % n]
            start = math.atan2(y - py, x - px) - math.pi / 2
            turn = (math.atan2(qy - y, qx - x) - math.pi / 2 - start) % (2 * math.pi)
        parts = max(1, math.ceil(turn / step - 1e-9))
        reach = r / math.cos(turn / parts / 2)
        for k in range(parts):
            angle = start + turn * (k + 0.5) / parts
            result.append((round(x + reach * math.cos(angle)), round(y + reach * math.sin(angle))))
    return result


def rect_points(width: int, height: int) -> tuple[Point, ...]:
    """Corners of a rectangle centred on the origin, counter-clockwise."""
    x, y = width // 2, height // 2
    return ((-x, -y), (x, -y), (x, y), (-x, y))
