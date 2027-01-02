"""The edge of the board: rounded corners, cut-outs, and what is board and what is not.

The outline and every cut-out are stored as corners, each with a radius. Circles
and slots need no kind of their own: a circle is a square whose corners are as
round as they can be. Everything that measures or makes the edge uses the
polygon that :func:`rounded` draws from this, so all of it means the same edge.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from functools import cached_property, lru_cache

from .geometry import (
    BBox,
    BoxIndex,
    Point,
    Shape,
    bbox_of,
    bbox_overlap,
    edges,
    point_in_polygon,
    polygon_problem,
    segments_intersect,
)

#: How far the short lines of a curve may leave the true curve.
CURVE = 2_000
Radii = tuple[int, ...]


def _corner(before: Point, at: Point, after: Point) -> tuple[tuple[float, float], tuple[float, float], float] | None:
    """Directions to both neighbours, and the angle between them. None where there is nothing to round."""
    a, b = math.dist(at, before), math.dist(at, after)
    if a == 0 or b == 0:
        return None
    u = ((before[0] - at[0]) / a, (before[1] - at[1]) / a)
    v = ((after[0] - at[0]) / b, (after[1] - at[1]) / b)
    angle = math.acos(max(-1.0, min(1.0, u[0] * v[0] + u[1] * v[1])))
    return (u, v, angle) if 1e-4 < angle < math.pi - 1e-4 else None


def fitted(corners: Sequence[Point], radii: Sequence[int]) -> list[float]:
    """The radii that there is room for. Where two curves share a side that is too short, both get smaller."""
    n = len(corners)
    if n < 3 or not any(radii):
        return [0.0] * n
    reach = [0.0] * n  # how much of its two sides a corner uses
    slope = [0.0] * n
    for i, radius in enumerate(radii):
        if radius > 0 and (found := _corner(corners[i - 1], corners[i], corners[(i + 1) % n])):
            slope[i] = math.tan(found[2] / 2)
            reach[i] = radius / slope[i]
    share = [1.0] * n
    for i in range(n):
        k = (i + 1) % n
        need, there = reach[i] + reach[k], math.dist(corners[i], corners[k])
        if need > there:
            share[i], share[k] = min(share[i], there / need), min(share[k], there / need)
    return [reach[i] * share[i] * slope[i] for i in range(n)]


@lru_cache(maxsize=512)
def rounded(corners: tuple[Point, ...], radii: Radii) -> tuple[Point, ...]:
    """The closed line through the corners, with the round ones as short lines."""
    if not any(radii):
        return corners
    n = len(corners)
    result: list[Point] = []
    for i, radius in enumerate(fitted(corners, radii)):
        at = corners[i]
        found = _corner(corners[i - 1], at, corners[(i + 1) % n]) if radius >= 1 else None
        if found is None:
            result.append(at)
            continue
        u, v, angle = found
        far = radius / math.sin(angle / 2)
        size = math.hypot(u[0] + v[0], u[1] + v[1])
        cx, cy = at[0] + (u[0] + v[0]) / size * far, at[1] + (u[1] + v[1]) / size * far
        reach = radius / math.tan(angle / 2)
        first = math.atan2(at[1] + u[1] * reach - cy, at[0] + u[0] * reach - cx)
        sweep = math.copysign(math.pi - angle, v[0] * u[1] - v[1] * u[0])
        step = 2 * math.acos(1 - CURVE / radius) if radius > 2 * CURVE else math.pi / 2
        count = max(1, math.ceil(abs(sweep) / step))
        for k in range(count + 1):
            turn = first + sweep * k / count
            result.append((round(cx + radius * math.cos(turn)), round(cy + radius * math.sin(turn))))
    # Two curves that meet share a point.
    return tuple(p for i, p in enumerate(result) if p != result[i - 1]) or corners


@lru_cache(maxsize=512)
def problem_of(points: tuple[Point, ...]) -> str | None:
    """:func:`polygon_problem`, remembered, because curves have many sides."""
    return polygon_problem(points)


# -- shapes with curves --------------------------------------------------------


def circle(center: Point, radius: int) -> tuple[tuple[Point, ...], Radii]:
    (x, y), r = center, radius
    return ((x - r, y - r), (x + r, y - r), (x + r, y + r), (x - r, y + r)), (r,) * 4


def slot(a: Point, b: Point, width: int) -> tuple[tuple[Point, ...], Radii]:
    """What a cutter of this width leaves when it moves from ``a`` to ``b``."""
    if a == b:
        return circle(a, width // 2)
    r, size = width / 2, math.dist(a, b)
    dx, dy = (b[0] - a[0]) / size * r, (b[1] - a[1]) / size * r
    sides = ((a, -1, 1), (b, 1, 1), (b, 1, -1), (a, -1, -1))
    corners = tuple((round(p[0] + e * dx + s * dy), round(p[1] + e * dy - s * dx)) for p, e, s in sides)
    return corners, (width // 2,) * 4


def with_curves(points: Sequence[Point]) -> tuple[tuple[Point, ...], Radii]:
    """Corners and radii for a line whose curves were drawn as short lines, as they come out of other programs.

    The result draws the same line. Where that cannot be done, the points stay as they are."""
    points = tuple(points)
    plain: tuple[tuple[Point, ...], Radii] = points, ()
    n = len(points)
    if not 8 <= n <= 5_000:
        return plain
    lengths = [math.dist(points[i], points[(i + 1) % n]) for i in range(n)]
    ways = [math.atan2(points[(i + 1) % n][1] - points[i][1], points[(i + 1) % n][0] - points[i][0]) for i in range(n)]
    #: how much the line turns at each point
    turns = [(ways[i] - ways[i - 1] + math.pi) % (2 * math.pi) - math.pi for i in range(n)]

    def goes_on(i: int, like: int) -> bool:
        """Whether the side after point ``i`` continues the curve that point ``like`` is on."""
        loose = 4 / max(1.0, min(lengths[i], lengths[like]))  # coordinates are rounded
        same = abs(lengths[i] - lengths[i - 1]) <= 4 + 1e-3 * lengths[i]
        return same and 1e-4 < abs(turns[i]) < 0.35 and abs(turns[i] - turns[like]) <= loose + 1e-3

    def curve_from(start: int) -> int:
        """How many sides, beginning with this one, make up a curve."""
        first = (start + 1) % n
        count = 1
        while count < n and goes_on((start + count) % n, first):
            count += 1
        return count if count >= 3 else 0

    begin = next((i for i in range(n) if not goes_on(i, i)), None)
    if begin is None:  # nothing but one curve
        x0, y0, x1, y1 = bbox_of(points)
        middle = (sum(p[0] for p in points) / n, sum(p[1] for p in points) / n)
        radius = sum(math.dist(p, middle) for p in points) / n
        found = circle((round(middle[0]), round(middle[1])), round(radius))
        return found if max(x1 - x0, y1 - y0) > 0 and _same_line(points, found, lengths[0], turns[0]) else plain
    corners: list[Point] = []
    radii: list[int] = []
    longest = 0.0, 0.0
    i = 0
    while i < n:
        at = (begin + i) % n
        corners.append(points[at])
        radii.append(0)
        count = min(curve_from(at), n - i)
        if count < 3:
            i += 1
            continue
        turn = sum(turns[(at + k) % n] for k in range(1, count)) * count / (count - 1)
        radius = lengths[at] / 2 / math.sin(abs(turn) / count / 2)
        longest = max(longest, (lengths[at], abs(turn) / count))
        parts = max(1, math.ceil(abs(turn) / math.radians(100)))
        way = ways[at] - turn / count / 2  # along the curve where it begins
        place = (float(points[at][0]), float(points[at][1]))
        for _ in range(parts):
            reach = radius * math.tan(abs(turn) / parts / 2)
            tip = (place[0] + reach * math.cos(way), place[1] + reach * math.sin(way))
            way += turn / parts
            place = (tip[0] + reach * math.cos(way), tip[1] + reach * math.sin(way))
            corners.append((round(tip[0]), round(tip[1])))
            radii.append(round(radius))
        i += count
    _snap(corners, radii)
    # A point in the middle of a straight line, such as where a curve begins, says nothing.
    size = len(corners)
    keep = [
        k
        for k in range(size)
        if radii[k]
        or not _straight(
            corners[k - 1], corners[k], corners[(k + 1) % size], bool(radii[k - 1]) or bool(radii[(k + 1) % size])
        )
    ]
    shape = tuple(corners[k] for k in keep), tuple(radii[k] for k in keep)
    if len(keep) < 3 or not any(shape[1]) or not _same_line(points, shape, *longest):
        return plain
    return shape


def _snap(corners: list[Point], radii: list[int]) -> None:
    """Corners that were worked out get exactly in line with their neighbours, so that straight sides stay straight."""
    size = len(corners)
    for sharp in (True, False):  # points of the original line first
        for k in range(size):
            if not radii[k]:
                continue
            for other in (k - 1, (k + 1) % size):
                if sharp == bool(radii[other]):
                    continue
                (x, y), (u, v) = corners[k], corners[other]
                corners[k] = (u if abs(x - u) <= 200 else x, v if abs(y - v) <= 200 else y)


def _straight(a: Point, p: Point, b: Point, by_curve: bool) -> bool:
    if not by_curve:
        return False
    way = (math.atan2(b[1] - p[1], b[0] - p[0]) - math.atan2(p[1] - a[1], p[0] - a[0]) + math.pi) % (2 * math.pi)
    return abs(way - math.pi) < 2e-3


def _same_line(points: Sequence[Point], shape: tuple[tuple[Point, ...], Radii], side: float, turn: float) -> bool:
    """Whether the shape leaves the points no further than the short lines themselves leave the curve."""
    drawn = rounded(*shape)
    if problem_of(drawn):
        return False
    slack = 3 * CURVE + side * abs(turn) / 4
    for some, other in ((points, drawn), (drawn, points)):
        lines = [Shape(s) for s in edges(other)]
        index = BoxIndex(s.bbox for s in lines)
        for p in some:
            dot = Shape((p,))
            if not any(lines[k].distance(dot) <= slack for k in index.near(bbox_of((p,), round(slack) + 1))):
                return False
    return True


# -- board and no board --------------------------------------------------------


class Rim:
    """All edges of a board. Usable cut-outs only; the others are reported by the design rules check."""

    def __init__(self, outer: tuple[Point, ...], cutouts: Sequence[tuple[Point, ...]] = ()) -> None:
        self.outer = outer
        self.cutouts = tuple(cutouts)
        self.box = bbox_of(outer)

    @cached_property
    def lines(self) -> list[tuple[Point, Point]]:
        return [side for ring in (self.outer, *self.cutouts) for side in edges(ring)]

    @cached_property
    def sides(self) -> list[Shape]:
        return [Shape(side) for side in self.lines]

    @cached_property
    def _index(self) -> BoxIndex:
        return BoxIndex(s.bbox for s in self.sides)

    @cached_property
    def _boxes(self) -> list[BBox]:
        return [bbox_of(c) for c in self.cutouts]

    def near(self, box: BBox) -> list[Shape]:
        """The sides that are in or at a box."""
        return [self.sides[k] for k in self._index.near(box)]

    def gap(self, shape: Shape, reach: int) -> tuple[float, Shape | None]:
        """The distance to the closest edge, and that edge. ``reach`` and None when it is further away."""
        x0, y0, x1, y1 = shape.bbox
        best: tuple[float, Shape | None] = (float(reach), None)
        for side in self.near((x0 - reach, y0 - reach, x1 + reach, y1 + reach)):
            if (gap := shape.distance(side)) < best[0]:
                best = (gap, side)
        return best

    def cutout_at(self, p: Point) -> int | None:
        """The cut-out that a point is in. Its edge still belongs to the board."""
        for k, (box, ring) in enumerate(zip(self._boxes, self.cutouts, strict=True)):
            if (
                box[0] < p[0] < box[2]
                and box[1] < p[1] < box[3]
                and point_in_polygon(p, ring)
                and all(s.distance(Shape((p,))) > 0 for s in self.near((*p, *p)))
            ):
                return k
        return None

    def contains(self, p: Point) -> bool:
        return point_in_polygon(p, self.outer) and self.cutout_at(p) is None

    def over_cutout(self, area: Sequence[Point]) -> bool:
        """Whether any part of a convex area has no board under it because of a cut-out."""
        box = bbox_of(area)
        for near, ring in zip(self._boxes, self.cutouts, strict=True):
            if not bbox_overlap(box, near):
                continue
            if point_in_polygon(ring[0], area) or point_in_polygon(area[0], ring):
                return True
            if any(segments_intersect(a, b, c, d) for a, b in edges(area) for c, d in edges(ring)):
                return True
        return False


@lru_cache(maxsize=16)
def rim_of(outer: tuple[Point, ...], cutouts: tuple[tuple[Point, ...], ...]) -> Rim | None:
    """None when the outline is not usable."""
    if problem_of(outer):
        return None
    return Rim(outer, [c for c in cutouts if not problem_of(c)])


#: The corners of a side, or the start, a point on the way and the end of a curve.
Stretch = tuple[Point, Point] | tuple[Point, Point, Point]


def stretches(corners: Sequence[Point], radii: Radii) -> list[Stretch]:
    """The closed line through the corners as straight sides and true curves, each beginning where the last one ends."""
    n = len(corners)
    curves: list[Stretch | None] = []
    for i, radius in enumerate(fitted(corners, radii or (0,) * n)):
        at = corners[i]
        found = _corner(corners[i - 1], at, corners[(i + 1) % n]) if radius >= 1 else None
        if found is None:
            curves.append(None)
            continue
        u, v, angle = found
        reach, size = radius / math.tan(angle / 2), math.hypot(u[0] + v[0], u[1] + v[1])
        depth = radius / math.sin(angle / 2) - radius
        curves.append(
            (
                (round(at[0] + u[0] * reach), round(at[1] + u[1] * reach)),
                (round(at[0] + (u[0] + v[0]) / size * depth), round(at[1] + (u[1] + v[1]) / size * depth)),
                (round(at[0] + v[0] * reach), round(at[1] + v[1] * reach)),
            )
        )
    for i in range(n):  # two curves that meet share a point, whatever rounding did
        k = (i + 1) % n
        this, after = curves[i], curves[k]
        if this and math.dist(this[-1], after[0] if after else corners[k]) <= 2:
            curves[i] = (*this[:-1], after[0] if after else corners[k])  # type: ignore[assignment]
        elif after and not this and math.dist(corners[i], after[0]) <= 2:
            curves[k] = (corners[i], *after[1:])  # type: ignore[assignment]
    result: list[Stretch] = []
    for i, curve in enumerate(curves):
        after = curves[(i + 1) % n]
        if curve:
            result.append(curve)
        a, b = curve[-1] if curve else corners[i], after[0] if after else corners[(i + 1) % n]
        if a != b:
            result.append((a, b))
    return result
