"""The impedance of traces and pairs of traces, worked out from the field around them.

The surface of the copper is cut into narrow strips with an unknown charge each.
All strips of a trace have the same voltage, which gives as many equations as
unknowns. The planes and the surface of the board are not cut up: mirror images
of every charge stand for them. The impedance follows from the charge with and
without the material of the board.

Nothing here knows about a :class:`Board` except :func:`around`. Lengths are in
any unit, as long as it is the same one, because only their ratios count.
"""

from __future__ import annotations

import math
from collections.abc import Collection
from dataclasses import dataclass
from functools import lru_cache

from .model import SIDES, Board, Layer

#: Impedance of empty space in ohms.
_FREE = 376.730313668
#: Strips along the wide and the narrow side of a trace. More of them change the result by less than 0.5 %.
_WIDE, _NARROW = 12, 4
#: Mirror images weaker than this do not count.
_WEAK = 1e-5

#: Usual thickness of the finished copper outside and inside, in nanometres.
OUTER_COPPER = 35_000
INNER_COPPER = 15_200


@dataclass(frozen=True, slots=True)
class Surroundings:
    """What is above and below a trace."""

    #: Material between the trace and the plane that carries its return current.
    height: float
    er: float
    copper: float
    #: To a second plane on the other side, for a trace between two planes.
    second: float | None = None
    #: Material over a trace inside a board that has no plane on that side. 0 is a trace on the surface.
    cover: float = 0.0


def around(board: Board, layer: Layer, planes: Collection[Layer]) -> Surroundings | None:
    """What a trace on ``layer`` has around it when ``planes`` are filled with copper. None without any plane."""
    layers, gaps = board.layers, board.gaps
    at = layers.index(layer)
    copper = OUTER_COPPER if layer in SIDES else INNER_COPPER

    def reach(step: int) -> tuple[float, float, bool]:
        """Thickness, thickness over dielectric constant, and whether a plane comes at the end."""
        k, height, ratio = at, 0.0, 0.0
        while 0 <= k + step < len(layers):
            gap = gaps[k if step > 0 else k - 1]
            height, ratio, k = height + gap.height, ratio + gap.height / gap.er, k + step
            if layers[k] in planes:
                return height, ratio, True
        return height, ratio, False

    (up, up_ratio, above), (down, down_ratio, below) = reach(-1), reach(1)
    if not above and not below:
        return None
    er = (up + down) / (up_ratio + down_ratio)
    if above and below:
        return Surroundings(min(up, down), er, copper, second=max(up, down))
    height, cover = (up, down) if above else (down, up)
    return Surroundings(height, er, copper, cover=cover)


def single(width: float, where: Surroundings) -> float:
    """Impedance of one trace in ohms."""
    return _impedance(width, None, where)


def differential(width: float, gap: float, where: Surroundings) -> float:
    """Impedance between two equal traces that carry opposite signals."""
    return 2 * _impedance(width, gap, where)


def width_for(ohms: float, gap: float | None, where: Surroundings, least: float, most: float) -> float | None:
    """The width with which a trace, or a pair with this gap, has an impedance. None outside the limits."""

    def off(width: float) -> float:
        return (single(width, where) if gap is None else differential(width, gap, where)) - ohms

    low, high = math.log(least), math.log(most)
    at_low, at_high = off(least), off(most)
    if at_low < 0 or at_high > 0:  # wider traces always have a lower impedance
        return None
    for _ in range(40):
        middle = low + (high - low) * min(0.95, max(0.05, at_low / (at_low - at_high or 1)))
        now = off(math.exp(middle))
        if abs(now) < ohms * 1e-4:
            break
        if now > 0:
            low, at_low = middle, now
        else:
            high, at_high = middle, now
    return math.exp(middle)


@lru_cache(maxsize=4096)
def _impedance(width: float, gap: float | None, where: Surroundings) -> float:
    if width <= 0 or where.height <= 0 or where.copper <= 0 or (gap is not None and gap <= 0):
        raise ValueError("Width, gap, height and copper must be more than zero")
    strips = _strips(width, gap, where)
    if where.second is not None:  # the same material everywhere, so it only slows the wave down
        return _FREE / (_charge(strips, gap, where, 1.0) * math.sqrt(where.er))
    empty = _charge(strips, gap, where, 1.0)
    filled = empty if where.er == 1 else _charge(strips, gap, where, where.er)
    return _FREE / math.sqrt(empty * filled)


#: (middle x, middle y, half its length, whether it lies flat)
_Strip = tuple[float, float, float, bool]


def _strips(width: float, gap: float | None, where: Surroundings) -> list[_Strip]:
    """The surface of the trace on the right. Charge crowds at the corners, so strips are short there."""
    left = 0.0 if gap is None else gap / 2
    low, high = where.height, where.height + where.copper
    found: list[_Strip] = []
    for count, start, size, flat in ((_WIDE, left, width, True), (_NARROW, low, where.copper, False)):
        cuts = [start + size * (1 - math.cos(math.pi * k / count)) / 2 for k in range(count + 1)]
        for a, b in zip(cuts, cuts[1:], strict=False):
            middle, half = (a + b) / 2, (b - a) / 2
            for side in (low, high) if flat else (left, left + width):
                found.append((middle, side, half, True) if flat else (side, middle, half, False))
    return found


def _images(y: float, where: Surroundings, er: float) -> list[tuple[float, float]]:
    """(height, strength) of a charge at height y and of its mirror images above a plane at height 0.

    The strengths are for the potential in empty space, and include the charge itself as the first one."""
    surface = where.height + where.copper + where.cover if where.cover else where.height
    k = (er - 1) / (er + 1)
    if where.cover:  # the trace is inside the material
        found = [(y, 1 / er), (-y, -1 / er)]
        strength, n = -k / er, 1
        while abs(strength) > _WEAK:
            up = 2 * n * surface
            found += [(up + y, strength), (up - y, -strength), (-up - y, -strength), (y - up, strength)]
            strength, n = -k * strength, n + 1
        return found
    found = [(y, 1.0), (2 * surface - y, -k)] if k else [(y, 1.0)]
    strength, n = -(1 - k * k), 0
    while abs(strength) > _WEAK:
        found.append((-y - 2 * n * surface, strength))
        strength, n = -k * strength, n + 1
    return found


def _log_integral(dx: float, dy: float, half: float, flat: bool) -> float:
    """The mean of ln(distance) from a place to a strip whose middle is (dx, dy) away."""
    along, aside = (dx, abs(dy)) if flat else (dy, abs(dx))
    far = along * along + aside * aside
    if far > 36 * half * half:
        return 0.5 * math.log(far)
    total = 0.0
    for end in (along + half, along - half):
        sign = 1 if end == along + half else -1
        squared = end * end + aside * aside
        part = 0.5 * end * math.log(squared) - end if squared else 0.0
        if aside:
            part += aside * math.atan(end / aside)
        total += sign * part
    return total / (2 * half)


def _charge(strips: list[_Strip], gap: float | None, where: Surroundings, er: float) -> float:
    """Charge on one trace at 1 volt, in units of the dielectric constant of empty space."""
    rows: list[list[float]] = []
    between = None if where.second is None else where.height + where.copper + where.second
    images = [None if between else _images(y, where, er) for _, y, _, _ in strips]
    for x, y, _, _ in strips:
        row = []
        for (x2, y2, half, flat), mirrored in zip(strips, images, strict=True):
            total = 0.0
            # The other trace of a pair is the mirror image of this one with the opposite charge.
            for dx, sign in ((x - x2, 1.0),) if gap is None else ((x - x2, 1.0), (x + x2, -1.0)):
                if between:
                    total += sign * _between_planes(dx, y, y2, half, flat, between)
                else:
                    assert mirrored is not None
                    for at, strength in mirrored:
                        total -= sign * strength * _log_integral(dx, y - at, half, flat)
            row.append(total / (2 * math.pi))
        rows.append([*row, 1.0])
    return sum(_solved(rows))


def _between_planes(dx: float, y: float, y2: float, half: float, flat: bool, height: float) -> float:
    """Potential of a strip between two planes, times two pi. All mirror images are in the closed form."""
    turn = math.pi / height
    wide = math.cosh(min(700.0, abs(turn * dx)))
    near = wide - math.cos(turn * (y - y2))
    distance = dx * dx + (y - y2) ** 2
    # What is left without the charge itself is smooth, so its value in the middle will do.
    smooth = near / distance if distance > (height * 1e-6) ** 2 else turn * turn / 2
    rest = 0.5 * math.log((wide - math.cos(turn * (y + y2))) / smooth)
    return rest - _log_integral(dx, y - y2, half, flat)


def _solved(rows: list[list[float]]) -> list[float]:
    """Gauss elimination. Each row ends with its right side."""
    n = len(rows)
    for i in range(n):
        best = max(range(i, n), key=lambda r: abs(rows[r][i]))
        rows[i], rows[best] = rows[best], rows[i]
        pivot = rows[i]
        for r in range(i + 1, n):
            factor = rows[r][i] / pivot[i]
            if factor:
                row = rows[r]
                for c in range(i + 1, n + 1):
                    row[c] -= factor * pivot[c]
    result = [0.0] * n
    for i in reversed(range(n)):
        row = rows[i]
        result[i] = (row[n] - sum(row[c] * result[c] for c in range(i + 1, n))) / row[i]
    return result


__all__ = ["INNER_COPPER", "OUTER_COPPER", "Surroundings", "around", "differential", "single", "width_for"]
