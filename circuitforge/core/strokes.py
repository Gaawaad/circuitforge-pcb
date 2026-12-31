"""Lines and curves of drawings, as the importers hand them on."""

from __future__ import annotations

import math
from dataclasses import dataclass

from .geometry import Point

#: How far a line may leave the curve it stands for.
_CURVE = 500


@dataclass(frozen=True, slots=True)
class Stroke:
    """A line, or a circle when there is one point and a radius."""

    points: tuple[Point, ...]
    radius: int = 0
    filled: bool = False


def swept(center: tuple[float, float], radius: float, first: float, sweep: float, a: Point, b: Point) -> list[Point]:
    """The part of a circle from ``a`` to ``b`` as a line. The ends are exact."""
    step = 2 * math.acos(max(0.0, 1 - _CURVE / radius)) if radius > _CURVE else math.pi / 2
    count = max(2, min(360, math.ceil(abs(sweep) / step)))
    turns = (first + sweep * k / count for k in range(1, count))
    between = [(round(center[0] + radius * math.cos(t)), round(center[1] + radius * math.sin(t))) for t in turns]
    return [a, *between, b]


def curve_points(points: list[Point]) -> list[Point]:
    """A cubic Bézier curve as a line."""
    if len(points) != 4:
        return points
    found = []
    for k in range(17):
        t = k / 16
        weights = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t**3)
        x, y = (round(sum(w * p[i] for w, p in zip(weights, points, strict=True))) for i in (0, 1))
        found.append((x, y))
    return found
