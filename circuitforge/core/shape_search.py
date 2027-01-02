"""Finds 3D models for a footprint in the parts collection, and brings them to its pads.

Every model of the collection belongs to a footprint there. That footprint may count from pin 1 where the one on
the board counts from the middle, or lie on its side. The pads with the same numbers tell how to turn and move the
model, and how well the two fit.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, replace

from .collection import Print, _plain, collection, pad_places
from .geometry import Point
from .model import FootprintDef
from .output_settings import ModelRef
from .solids import Extent, extent_of, plain_name, solids_for

#: More matches than anybody looks through.
LIMIT = 400
#: A model is taken without asking when its pads are this close, and its sides in all not further off, in millimetres.
SURE, SURE_SIZE = 0.15, 4.5
#: Pads closer than this are at the same place, in millimetres.
EXACT = 0.1

Pads = Mapping[str, Point]


@dataclass(frozen=True, slots=True)
class Fit:
    """How to bring one footprint onto another, and how well that goes."""

    turn: int  # degrees about Z
    x: float  # millimetres
    y: float
    error: float  # the largest distance between two pads with the same number
    unmatched: int  # pad numbers that only one of them has

    @property
    def exact(self) -> bool:
        return not self.unmatched and self.error <= EXACT


@dataclass(frozen=True, slots=True)
class Match:
    entry: Print
    ref: ModelRef  # turned and moved to the pads of the footprint that was asked for
    fit: Fit


def _turned(x: float, y: float, degrees: int) -> tuple[float, float]:
    for _ in range(degrees // 90 % 4):
        x, y = -y, x
    return x, y


def _middle(points: list[tuple[float, float]]) -> tuple[float, float]:
    xs, ys = [p[0] for p in points], [p[1] for p in points]
    return sum(xs) / len(xs), sum(ys) / len(ys)


def pads_of(footprint: FootprintDef) -> dict[str, Point]:
    return pad_places((p.number, p.x, p.y) for p in footprint.pads)


def fit(target: Pads, source: Pads) -> Fit:
    """The quarter turn and the shift that bring the pads of ``source`` closest to those of ``target``."""
    common = sorted(target.keys() & source.keys())
    unmatched = len(target.keys() ^ source.keys())
    if not common:
        if not target or not source:
            return Fit(0, 0.0, 0.0, math.inf, unmatched)
        (ax, ay), (bx, by) = _middle(list(target.values())), _middle(list(source.values()))
        return Fit(0, (ax - bx) / 1e6, (ay - by) / 1e6, math.inf, unmatched)
    goal = [(target[n][0] / 1e6, target[n][1] / 1e6) for n in common]
    gx, gy = _middle(goal)
    best: tuple[float, Fit] | None = None
    for turn in (0, 90, 180, 270):
        points = [_turned(source[n][0] / 1e6, source[n][1] / 1e6, turn) for n in common]
        px, py = _middle(points)
        dx, dy = gx - px, gy - py
        gaps = [math.hypot(x + dx - a, y + dy - b) for (x, y), (a, b) in zip(points, goal, strict=True)]
        total = sum(g * g for g in gaps)
        if best is None or total < best[0] - 1e-6:
            # Differences by rounding are none.
            dx, dy = (0.0 if abs(v) < 0.02 else round(v, 4) for v in (dx, dy))
            best = (total, Fit(turn, dx, dy, max(gaps), unmatched))
    assert best
    return best[1]


def moved(ref: ModelRef, by: Fit) -> ModelRef:
    """A model that is placed for one footprint, placed for the other."""
    if not by.turn and not by.x and not by.y:
        return ref
    ox, oy = _turned(ref.offset[0], ref.offset[1], by.turn)
    box = ref.extent
    if box:
        a, b = _turned(box[0], box[1], by.turn), _turned(box[3], box[4], by.turn)
        (x0, x1), (y0, y1) = sorted((a[0], b[0])), sorted((a[1], b[1]))
        x0, x1, y0, y1 = (round(v, 3) for v in (x0 + by.x, x1 + by.x, y0 + by.y, y1 + by.y))
        box = (x0, y0, box[2], x1, y1, box[5])
    return replace(
        ref,
        offset=(round(ox + by.x, 4), round(oy + by.y, 4), ref.offset[2]),
        rotation=(ref.rotation[0], ref.rotation[1], (ref.rotation[2] + by.turn) % 360),
        extent=box,
    )


def _size_of(footprint: FootprintDef) -> Extent:
    """About how large the part is: its typical body, else what the footprint draws, with no height."""
    solids = solids_for(footprint)
    if solids and (known := extent_of(solids)):
        return known
    x0, y0, x1, y1 = (v / 1e6 for v in footprint.courtyard)
    return (x0, y0, 0.0, x1, y1, 0.0)


def unlike(size: Extent, other: Extent | None) -> float:
    """How far the sides of two boxes are apart, in millimetres. The height counts where it is known."""
    if other is None:
        return math.inf
    return round(sum(abs(size[i] - other[i]) for i in ((0, 1, 3, 4, 5) if size[5] else (0, 1, 3, 4))), 1)


def find_shapes(text: str, footprint: FootprintDef) -> list[Match]:
    """Models whose footprint has every word in its text, those that fit the pads best first. Among equals, those whose name
    begins with the text, and then those of the expected size.

    Without a text, all models whose footprint has pads with the same numbers.
    """
    known, target = collection().shaped(), pads_of(footprint)
    if text.strip():
        prints = [e for e in collection().search(text, footprints=True) if isinstance(e, Print) and e.index in known]
    else:
        prints = [e for e in collection().footprints if e.index in known and known[e.index][1].keys() == target.keys()]
    prints.sort(key=lambda e: len(known[e.index][1].keys() ^ target.keys()))
    found = []
    for entry in prints if not text.strip() else prints[:LIMIT]:
        ref, pads = known[entry.index]
        how = fit(target, pads)
        found.append(Match(entry, moved(ref, how), how))
    size, start = _size_of(footprint), _plain(text)

    def order(m: Match) -> tuple[int, float, bool, float]:
        error = round(m.fit.error, 1) if m.fit.error < math.inf else math.inf
        other = not _plain(m.entry.name).startswith(start)
        return m.fit.unmatched, error, other, unlike(size, m.ref.extent)

    found.sort(key=order)
    # Footprints with larger pads for soldering by hand have the same model.
    once: dict[str, Match] = {}
    for match in found:
        once.setdefault(match.ref.path, match)
    return list(once.values())[:LIMIT]


def first_search(footprint: FootprintDef) -> str:
    """What to search for at first: as much of the package's name as leads to a model with the same pads."""
    words = plain_name(footprint.name).split("_")
    while words:
        text = "_".join(words)
        # A part of the name can also occur in quite other names, so there the pads have to be about right.
        near = math.inf if text == plain_name(footprint.name) else 1.0
        if any(not m.fit.unmatched and m.fit.error <= near for m in find_shapes(text, footprint)):
            return text
        words.pop()
    return "" if find_shapes("", footprint) else plain_name(footprint.name)


def sure_shape(footprint: FootprintDef) -> ModelRef | None:
    """The model that can be taken for a footprint without asking: the same kind of package on the same pads."""
    text = first_search(footprint)
    if not text:
        return None
    best = next(iter(find_shapes(text, footprint)), None)
    if best is None or best.fit.unmatched or best.fit.error > SURE:
        return None
    if not _plain(best.entry.name).startswith(_plain(text)):
        return None
    if not any(c.isdigit() for c in text) and unlike(_size_of(footprint), best.ref.extent) > SURE_SIZE:
        return None  # a name without a size says too little
    return best.ref
