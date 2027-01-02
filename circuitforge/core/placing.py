"""Finds free room for a part on the board."""

from __future__ import annotations

import math
from collections.abc import Callable, Collection
from dataclasses import replace

from .geometry import BoxIndex, Point, bbox_of, convex_overlap, dist, point_in_polygon
from .geometry import Shape as _Shape
from .model import Board, Component, PadKind, place_pads
from .units import mm

STEP = mm(0.5)
FARTHEST = mm(40)
APART = mm(1.5)  # between two places that are offered for one part


def free_places(board: Board, comp: Component, ignore: Collection[str] = ()) -> Callable[[Point], bool]:
    """Tells for any position whether the part, turned as it is, could be there.

    Copper in ``ignore`` does not count as being in the way."""
    limits = board.rules.limits
    rim = board.rim
    others = [c for c in board.components if c.id != comp.id]
    yards = [(bbox_of(y), y) for c in others if c.side is comp.side for y in (c.courtyard(),)]
    pads = [(p.shape, p.layers, p.net, p.kind) for c in others for p in board.pads(c)]
    copper = [(t.shape(), frozenset((t.layer,)), t.net, None) for t in board.traces if t.id not in ignore]
    copper += [(v.shape(), frozenset(type(comp.side)), v.net, None) for v in board.vias if v.id not in ignore]
    things = [(s.bbox, s, layers, net, kind) for s, layers, net, kind in [*pads, *copper]]
    gap = limits.clearance
    # On a large board only what is near a place is looked at.
    near_yards, near_things = BoxIndex(b for b, _ in yards), BoxIndex(t[0] for t in things)
    origin = replace(comp, position=(0, 0))
    own_pads, own_yard = place_pads(origin), origin.courtyard()

    def free(at: Point) -> bool:
        yard = tuple((x + at[0], y + at[1]) for x, y in own_yard)
        box = bbox_of(yard)
        if rim and (not all(point_in_polygon(p, rim.outer) for p in yard) or rim.over_cutout(yard)):
            return False
        if any(convex_overlap(yard, yards[k][1]) > 0 for k in near_yards.near(box)):
            return False
        for pad in own_pads:
            shape = _Shape(tuple((x + at[0], y + at[1]) for x, y in pad.shape.points), pad.shape.radius)
            x0, y0, x1, y1 = shape.bbox
            if rim and rim.gap(shape, limits.edge_clearance)[1] is not None:
                return False
            wide = (x0 - gap, y0 - gap, x1 + gap, y1 + gap)
            for k in near_things.near(wide):
                _, other, layers, net, kind = things[k]
                hole = kind is PadKind.HOLE or pad.kind is PadKind.HOLE
                if not hole and (layers.isdisjoint(pad.layers) or (net is not None and net == pad.net)):
                    continue
                if shape.distance(other) < (max(gap, limits.hole_clearance) if hole else gap):
                    return False
        return True

    return free


def find_spot(
    board: Board, comp: Component, near: Point, ignore: Collection[str] = (), farthest: int = FARTHEST
) -> Point | None:
    """The free position closest to ``near``. Copper in ``ignore`` does not count as being in the way."""
    return next(iter(find_spots(board, comp, near, ignore, 1, farthest)), None)


def find_spots(
    board: Board, comp: Component, near: Point, ignore: Collection[str] = (), most: int = 1, farthest: int = FARTHEST
) -> list[Point]:
    """Up to ``most`` free positions, the closest first, that are not right next to each other."""
    found: list[Point] = []
    free, rim = free_places(board, comp, ignore), board.rim
    start = (round(near[0] / STEP) * STEP, round(near[1] / STEP) * STEP)
    rings = farthest // STEP
    if rim:
        x0, y0, x1, y1 = rim.box
        rings = min(rings, math.ceil(max(dist(start, p) for p in ((x0, y0), (x0, y1), (x1, y0), (x1, y1))) / STEP))
    for ring in range(rings + 1):
        around = [
            (dx, dy)
            for dx in range(-ring, ring + 1)
            for dy in ((-ring, ring) if abs(dx) < ring else range(-ring, ring + 1))
        ]
        for dx, dy in sorted(set(around), key=lambda d: (d[0] ** 2 + d[1] ** 2, d)):
            at = (start[0] + dx * STEP, start[1] + dy * STEP)
            if all(dist(at, other) >= APART for other in found) and free(at):
                found.append(at)
                if len(found) == most:
                    return found
    return found


def place_new_parts(board: Board, ids: Collection[str]) -> dict[str, Component]:
    """Puts parts that were just added next to what they connect to. Those without room stay where they are."""
    copy, placed = Board(dict(board.objects)), {}
    waiting = set(ids)
    for key in ids:
        comp = copy.objects.get(key)
        if not isinstance(comp, Component):
            continue
        near = neighbourhood(copy, comp, waiting)
        waiting.discard(key)
        if near is None:
            continue
        ways = []
        for turn in (0, 90):
            turned = replace(comp, rotation=turn)
            if spot := find_spot(copy, turned, near):
                ways.append((dist(spot, near), turn, replace(turned, position=spot)))
        if ways:
            placed[key] = min(ways)[2]
            copy.apply({key: placed[key]})
    return placed


def neighbourhood(board: Board, comp: Component, waiting: Collection[str] = ()) -> Point | None:
    """The middle of the closest pads that the part has to reach, looking at small nets before large ones."""
    by_net: dict[str, list[tuple[Point, str]]] = {}
    for pad in board.all_pads():
        if pad.net and pad.component_id not in waiting and pad.component_id != comp.id:
            by_net.setdefault(pad.net, []).append((pad.center, pad.component_id))
    nets = sorted({n for _, n in comp.pad_nets if n in by_net}, key=lambda n: (len(by_net[n]), n))
    if not nets:
        return None
    if len(nets) == 1:
        return by_net[nets[0]][0][0]

    def prefer(owner: str) -> int:
        # Parts with many pins are what small parts are usually placed for.
        other = board.objects[owner]
        return -len(other.footprint.pads) if isinstance(other, Component) else 0

    pairs = [
        (prefer(o1) if o1 == o2 else 0, dist(p, q), p, q) for p, o1 in by_net[nets[0]] for q, o2 in by_net[nets[1]]
    ]
    _, _, p, q = min(pairs)
    return (p[0] + q[0]) // 2, (p[1] + q[1]) // 2
