"""How wide new traces should be.

A board does not say how much current a net carries, so the choice is a plain rule: what the
user set for the net or its class, or else what the net has already, or else a wide trace for
supplies and ground and a usual one for signals. The width calculator is there for the rest.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable

from .geometry import Point, Shape, dist, edges
from .model import Board
from .units import mm

SIGNAL = mm(0.25)
SUPPLY = mm(0.5)  # about 1.4 A for 10 K in 35 µm copper on an outer layer, after IPC-2221
STEP = mm(0.05)
SHORT = mm(1)  # a change of width has to last at least this long
NECK = mm(0.5)  # a trace becomes wider this far outside a small pad

_GROUND = re.compile(r"[ADPS]?GND[ADPS]?\d*|A?VSS[AD]?\d*|0V|EARTH|CHASSIS")
_SUPPLY = re.compile(r"[+-]?\d+([.,]\d+)?V(\d+|[AD])?|V[+-]|[ADP]?V(CC|DD|EE|PP|BAT|BUS|IN|OUT|SYS|MOT)(IO|[AD])?\d*")
_ONLY_MEASURED = re.compile(r"SENSE|SNS|FB|FEEDBACK|REF|MON|DIV|ADC|EN|PG|GOOD|OK")

Piece = tuple[Point, Point, int]  # start, end, width


def is_supply(name: str) -> bool:
    """Whether a net is a supply or ground, going by its name, such as GND, +5V, 3V3_USB or VBAT."""
    first, *rest = re.split(r"[_ ]", name.rpartition("/")[2].upper())
    if any(_ONLY_MEASURED.fullmatch(word) for word in rest):
        return False
    return bool(_GROUND.fullmatch(first) or _SUPPLY.fullmatch(first))


def best_width(board: Board, net: str) -> int:
    """The width for a net without traces."""
    least = board.net_limits(net).trace_width or 0
    if not is_supply(board.net_name(net)):
        return max(least, SIGNAL)
    found = next((n for n in board.nets if n.id == net), None)
    klass = board.rules.net_class(found.net_class) if found else None
    chosen = (found and found.limits.trace_width) or (klass and klass.limits.trace_width)
    return least if chosen else max(least, SUPPLY)


def usual_width(board: Board, net: str) -> int:
    """The width that new traces of a net should have: that of most of its copper, if the rules allow it."""
    least = board.net_limits(net).trace_width or 0
    lengths: Counter[int] = Counter()
    for trace in board.traces:
        if trace.net == net and trace.width >= least:
            lengths[trace.width] += round(dist(trace.start, trace.end))
    return max(lengths, key=lambda w: (lengths[w], w)) if lengths else best_width(board, net)


def narrow_side(shape: Shape) -> int:
    """The smaller of the two sizes of a pad."""
    if len(shape.points) < 3:
        return 2 * shape.radius
    sizes = []
    for a, b in edges(shape.points):
        if length := dist(a, b):
            across = [((p[0] - a[0]) * (b[1] - a[1]) - (p[1] - a[1]) * (b[0] - a[0])) / length for p in shape.points]
            sizes.append(max(across) - min(across))
    return round(min(sizes, default=0)) + 2 * shape.radius


def dressed(
    line: list[Point],
    width: int,
    wanted: int,
    least: int,
    pads: Iterable[Shape],
    fits: Callable[[Shape], bool],
) -> list[Piece]:
    """The pieces of a line that fits with ``width``, each as wide as is good for it.

    They are narrower next to pads that are smaller than the trace, and wider than ``width``,
    up to ``wanted``, where there is room."""
    if width >= wanted:
        steps = [width]
    else:
        steps = [wanted, max(width, (wanted + width) // 2 // STEP * STEP), width]
    necks = []
    for pad in pads:
        if (side := max(least, narrow_side(pad))) < steps[0]:
            necks += [(pad, side) for end in (line[0], line[-1]) if pad.contains(end)]
    found: list[Piece] = []

    def add(p: Point, q: Point, most: int) -> None:
        tries = list(dict.fromkeys(min(step, most) for step in steps))
        size = next((s for s in tries[:-1] if fits(Shape((p, q), s // 2))), tries[-1])
        if size < tries[0] and dist(p, q) >= 2 * SHORT and (middle := _on(p, q, 0.5)):
            add(p, middle, most)
            add(middle, q, most)
        elif found and found[-1][2] == size and _straight(found[-1][0], p, q):
            found[-1] = (found[-1][0], q, size)
        else:
            found.append((p, q, size))

    for p, q in zip(line, line[1:], strict=False):
        for a, b, most in _at_necks(p, q, necks, steps[0]):
            add(a, b, most)
    return found


def _at_necks(p: Point, q: Point, necks: list[tuple[Shape, int]], most: int) -> list[Piece]:
    """A piece of a line, divided where it leaves the surroundings of small pads."""
    if not necks:
        return [(p, q, most)]

    def limit(at: Point) -> int:
        return min([side for pad, side in necks if pad.distance(Shape((at,))) < NECK], default=most)

    count = max(1, round(dist(p, q) / mm(0.1)))
    points = [p, *(m for k in range(1, count) if (m := _on(p, q, k / count))), q]
    found: list[Piece] = []
    for a, b in zip(points, points[1:], strict=False):
        here = min(limit(a), limit(b))
        if found and found[-1][2] == here:
            found[-1] = (found[-1][0], b, here)
        else:
            found.append((a, b, here))
    return found


def _on(p: Point, q: Point, share: float) -> Point | None:
    """A point of a line that divides it without changing its angle, for lines at multiples of 45°."""
    dx, dy = q[0] - p[0], q[1] - p[1]
    if dx and dy and abs(dx) != abs(dy):
        return None
    step = round(max(abs(dx), abs(dy)) * share)
    return p[0] + step * ((dx > 0) - (dx < 0)), p[1] + step * ((dy > 0) - (dy < 0))


def _straight(a: Point, b: Point, c: Point) -> bool:
    return (b[0] - a[0]) * (c[1] - b[1]) == (b[1] - a[1]) * (c[0] - b[0])
