"""Angles of traces: straight pieces at multiples of 45°, and no corner of 90° or sharper.

Sharp inner corners hold back the etching liquid, and odd angles take room and look untidy."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable

from .geometry import Point
from .model import Board, Layer
from .units import mm

LONGEST_CUT = mm(1.5)
SHORTEST_CUT = mm(0.1)


def is_odd(p: Point, q: Point) -> bool:
    """Whether a piece runs at another angle than a multiple of 45°."""
    dx, dy = abs(q[0] - p[0]), abs(q[1] - p[1])
    return bool(dx and dy) and dx != dy


def is_sharp(a: Point, b: Point, c: Point) -> bool:
    """Whether a line from a over b to c turns by 90° or more at b."""
    return (b[0] - a[0]) * (c[0] - b[0]) + (b[1] - a[1]) * (c[1] - b[1]) <= 0


def without_sharp_corners(points: list[Point], fits: Callable[[Point, Point], bool]) -> list[Point]:
    """The line with sharp corners cut off at 45°, where the cut fits."""
    line = list(points)
    k, left = 1, 4 * len(line)
    while k < len(line) - 1 and left:
        left -= 1
        a, b, c = line[k - 1 : k + 2]
        cut = None if not is_sharp(a, b, c) or is_odd(a, b) or is_odd(b, c) else _cut(a, b, c, fits)
        if cut:
            line[k : k + 1] = cut  # the first new corner is looked at next, because it can be one of 90°
        else:
            k += 1
    return line


def _cut(a: Point, b: Point, c: Point, fits: Callable[[Point, Point], bool]) -> list[Point] | None:
    size = min(LONGEST_CUT, _reach(a, b) // 2, _reach(b, c) // 2)
    while size >= SHORTEST_CUT:
        p, q = _toward(b, a, size), _toward(b, c, size)
        if p == q:  # the line comes straight back
            return None
        if fits(p, q):
            return [p, q]
        size //= 2
    return None


def _reach(p: Point, q: Point) -> int:
    return max(abs(q[0] - p[0]), abs(q[1] - p[1]))


def _toward(p: Point, q: Point, size: int) -> Point:
    dx, dy = q[0] - p[0], q[1] - p[1]
    return p[0] + size * ((dx > 0) - (dx < 0)), p[1] + size * ((dy > 0) - (dy < 0))


def poor_angles(board: Board, net: str | None = None) -> int:
    """How many pieces run at odd angles, and how many corners outside of pads are sharp, on one net or on all."""
    count = 0
    ends: dict[tuple[str | None, Layer, Point], list[Point]] = defaultdict(list)
    for trace in board.traces:
        if net is None or trace.net == net:
            count += is_odd(trace.start, trace.end)
            ends[trace.net, trace.layer, trace.start].append(trace.end)
            ends[trace.net, trace.layer, trace.end].append(trace.start)
    vias = {v.position for v in board.vias}
    sharp = [
        (layer, at)
        for (_, layer, at), others in ends.items()
        if len(others) == 2 and at not in vias and is_sharp(others[0], at, others[1])
    ]
    if sharp:
        pads = [p for p in board.all_pads() if p.net and (net is None or p.net == net)]
        count += sum(not any(layer in p.layers and p.shape.contains(at) for p in pads) for layer, at in sharp)
    return count
