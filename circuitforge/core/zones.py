"""Works out the copper of zones.

A filling is never stored. It follows from the zone, the board and everything
on it, so it cannot be out of date. Obstacles are drawn slightly too large
rather than too small, which makes the clearances safe.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field

import pyclipper as pc

from .geometry import (
    BBox,
    BoxIndex,
    Point,
    Shape,
    bbox_of,
    bbox_overlap,
    edges,
    point_in_polygon,
    polygon_area,
    polygon_problem,
    segment_distance,
    swept_outline,
)
from .model import Board, Component, Islands, Pad, PadConnection, PadKind, Zone
from .pacing import breathe

Path = Sequence[Point]
#: How far a rounded outline may differ from the true curve.
ARC = 2_000
_CELL = 1_000_000
#: Added to every gap, so that rounding never takes from it.
_SPARE = 10


class Piece:
    """One connected area of copper: an outer edge and any number of holes."""

    def __init__(self, outer: Iterable[Point], holes: Iterable[Iterable[Point]]) -> None:
        self.outer: tuple[Point, ...] = tuple(outer)
        self.holes: tuple[tuple[Point, ...], ...] = tuple(tuple(h) for h in holes)
        self.bbox: BBox = bbox_of(self.outer)
        self._cells: dict[tuple[int, int], list[tuple[Point, Point]]] | None = None
        self._rows: dict[int, list[tuple[Point, Point]]] | None = None  # outer sides by height
        self._hole_index: BoxIndex | None = None

    @property
    def area(self) -> float:
        return abs(polygon_area(self.outer)) - sum(abs(polygon_area(h)) for h in self.holes)

    def rings(self) -> tuple[tuple[Point, ...], ...]:
        return (self.outer, *self.holes)

    def contains(self, p: Point) -> bool:
        breathe()
        x0, y0, x1, y1 = self.bbox
        if not (x0 <= p[0] <= x1 and y0 <= p[1] <= y1) or not self._inside_outer(p):
            return False
        if self._hole_index is None:
            self._hole_index = BoxIndex(bbox_of(h) for h in self.holes)
        return not any(point_in_polygon(p, self.holes[k]) for k in self._hole_index.near((*p, *p)))

    def _inside_outer(self, p: Point) -> bool:
        """The even-odd test, which only depends on the sides at the height of the point."""
        if self._rows is None:
            self._rows = defaultdict(list)
            for side in edges(self.outer):
                breathe()
                low, high = sorted((side[0][1], side[1][1]))
                for row in range(low // _CELL, high // _CELL + 1):
                    self._rows[row].append(side)
        x, y = p
        inside = False
        for a, b in self._rows.get(y // _CELL, ()):
            if (a[1] < y and b[1] < y) or (a[1] > y and b[1] > y):
                continue
            cross = (b[0] - a[0]) * (y - a[1]) - (b[1] - a[1]) * (x - a[0])
            if cross == 0 and min(a[0], b[0]) <= x <= max(a[0], b[0]):
                return True
            if (a[1] > y) != (b[1] > y) and (cross > 0) == (b[1] > a[1]):
                inside = not inside
        return inside

    def _near(self, box: BBox) -> Iterator[tuple[Point, Point]]:
        if self._cells is None:
            self._cells = defaultdict(list)
            for ring in self.rings():
                for a, b in edges(ring):
                    x0, y0, x1, y1 = bbox_of((a, b))
                    for i in range(x0 // _CELL, x1 // _CELL + 1):
                        for j in range(y0 // _CELL, y1 // _CELL + 1):
                            self._cells[i, j].append((a, b))
        for i in range(box[0] // _CELL, box[2] // _CELL + 1):
            for j in range(box[1] // _CELL, box[3] // _CELL + 1):
                yield from self._cells.get((i, j), ())

    def touches(self, shape: Shape) -> bool:
        if not bbox_overlap(self.bbox, shape.bbox):
            return False
        if self.contains(shape.points[0]):
            return True
        core = list(edges(shape.points))
        return any(segment_distance(a, b, c, d) <= shape.radius for a, b in self._near(shape.bbox) for c, d in core)

    def distance(self, shape: Shape, reach: int) -> float:
        """Gap to a shape, or ``reach`` when it is farther away than that."""
        x0, y0, x1, y1 = shape.bbox
        box = (x0 - reach, y0 - reach, x1 + reach, y1 + reach)
        if not bbox_overlap(self.bbox, box):
            return float(reach)
        if self.contains(shape.points[0]):
            return 0.0
        core = list(edges(shape.points))
        found = (segment_distance(a, b, c, d) - shape.radius for a, b in self._near(box) for c, d in core)
        return max(0.0, min(found, default=float(reach)))


@dataclass(slots=True)
class ZoneFill:
    zone: Zone
    pieces: list[Piece] = field(default_factory=list)
    #: kept pieces that reach nothing on the zone's net
    islands: list[Piece] = field(default_factory=list)
    #: pads joined by fewer than two spokes: (component id, pad label, position, spokes)
    starved: list[tuple[str, str, Point, int]] = field(default_factory=list)

    @property
    def area(self) -> float:
        return sum(p.area for p in self.pieces)


@dataclass(frozen=True, slots=True)
class _Block:
    """Something the copper must stay away from."""

    shape: Shape
    need: int


def zone_names(board: Board) -> dict[str, str]:
    """Short names for the zones, which have none of their own: "zone1" and so on, with their ids."""
    return {f"zone{number}": zone.id for number, zone in enumerate(board.zones, 1)}


def fill_board(board: Board) -> dict[str, ZoneFill]:
    """Fill every zone. The result is remembered until the board changes."""
    cached = board.fills
    if cached is not None and cached[0] == board.revision:
        return cached[1]
    fills: dict[str, ZoneFill] = {}
    zones = sorted(board.zones, key=lambda z: (-z.priority, abs(polygon_area(z.points)), z.id))
    if zones:
        inside = _board_area(board)
        for zone in zones:
            fills[zone.id] = _fill(board, zone, inside, [f for f in fills.values() if f.zone.layer is zone.layer])
    board.fills = (board.revision, fills)
    return fills


def _board_area(board: Board) -> list[Path] | None:
    """Where copper is allowed at all; None without a usable outline."""
    rim = board.rim
    if rim is None:
        return None
    keep = board.rules.limits.edge_clearance + ARC
    inside = _offset([rim.outer], -keep)
    if not rim.cutouts:
        return inside
    return _combine(pc.CT_DIFFERENCE, inside, _offset([_left(c) for c in rim.cutouts], keep))


def _left(path: Path) -> Path:
    """Counter-clockwise, because areas that turn the other way count as holes."""
    return path if polygon_area(path) > 0 else path[::-1]


def _offset(paths: Sequence[Path], by: int) -> list[Path]:
    if not paths:
        return []
    tool = pc.PyclipperOffset(2.0, ARC)
    tool.AddPaths(paths, pc.JT_ROUND, pc.ET_CLOSEDPOLYGON)
    return tool.Execute(by)


def _combine(kind: int, subject: Sequence[Path], clip: Sequence[Path]) -> list[Path]:
    if not subject:
        return []
    tool = pc.Pyclipper()
    tool.AddPaths(subject, pc.PT_SUBJECT, True)
    if clip:
        tool.AddPaths(clip, pc.PT_CLIP, True)
    return tool.Execute(kind, pc.PFT_NONZERO, pc.PFT_NONZERO)


def _pieces(paths: Sequence[Path]) -> list[Piece]:
    if not paths:
        return []
    tool = pc.Pyclipper()
    tool.AddPaths(paths, pc.PT_SUBJECT, True)
    tree = tool.Execute2(pc.CT_UNION, pc.PFT_NONZERO, pc.PFT_NONZERO)
    found: list[Piece] = []
    stack = list(tree.Childs)
    while stack:
        node = stack.pop()
        found.append(Piece(map(tuple, node.Contour), (map(tuple, h.Contour) for h in node.Childs)))
        for hole in node.Childs:
            stack.extend(hole.Childs)
    # An order that does not depend on the library.
    return sorted(found, key=lambda p: (p.bbox, len(p.outer)))


def _blocks(board: Board, zone: Zone) -> list[_Block]:
    limits = board.rules.limits
    own = max(zone.clearance, board.net_limits(zone.net).clearance or 0)

    def need(net: str | None) -> int:
        return max(own, board.net_limits(net).clearance or 0)

    def foreign(net: str | None) -> bool:
        return net is None or net != zone.net

    found = []
    for pad in board.all_pads():
        if zone.layer in pad.layers and foreign(pad.net):
            found.append(_Block(pad.shape, need(pad.net)))
        if pad.drill and (pad.kind is PadKind.HOLE or foreign(pad.net)):
            found.append(_Block(Shape((pad.center,), pad.drill // 2), max(limits.hole_clearance, own)))
    for trace in board.traces:
        if trace.layer is zone.layer and foreign(trace.net):
            found.append(_Block(trace.shape(), need(trace.net)))
    for via in board.vias:
        if foreign(via.net):
            found.append(_Block(via.shape(), need(via.net)))
            found.append(_Block(Shape((via.position,), via.drill // 2), max(limits.hole_clearance, own)))
    box = bbox_of(zone.points)
    near = [b for b in found if bbox_overlap(box, bbox_of(b.shape.points, b.shape.radius + b.need))]
    # Rounding depends on the order, so an order of their own makes equal boards fill equally.
    return sorted(near, key=lambda b: (b.shape.points, b.shape.radius, b.need))


def _fill(board: Board, zone: Zone, inside: list[Path] | None, earlier: list[ZoneFill]) -> ZoneFill:
    result = ZoneFill(zone)
    if polygon_problem(zone.points):
        return result
    area = _combine(pc.CT_UNION, [zone.points], [])
    if inside is not None:
        area = _combine(pc.CT_INTERSECTION, area, inside)
    blocks = _blocks(board, zone)
    others: list[tuple[ZoneFill, int]] = []
    keep_out: list[Path] = [swept_outline(b.shape, b.need + _SPARE) for b in blocks]
    for other in earlier:
        if other.zone.net is None or other.zone.net != zone.net:
            gap = max(zone.clearance, other.zone.clearance)
            gap = max(gap, *(board.net_limits(z.net).clearance or 0 for z in (zone, other.zone)))
            others.append((other, gap))
            for piece in other.pieces:
                keep_out += _offset(list(piece.rings()), gap + 2 * ARC)
    pads = [p for p in board.all_pads() if zone.net and p.net == zone.net and zone.layer in p.layers]
    relieved = sorted(
        (p for p in pads if _relieved(zone, p) and point_in_polygon(p.center, zone.points)), key=lambda p: p.center
    )
    gaps = [swept_outline(p.shape, zone.thermal_gap) for p in relieved]
    free = _combine(pc.CT_DIFFERENCE, area, keep_out)
    copper = _open(_combine(pc.CT_DIFFERENCE, free, gaps), zone.min_width // 2)
    base = _pieces(copper)
    parts = BoxIndex(p.bbox for p in base)
    obstacles = BoxIndex(bbox_of(b.shape.points, b.shape.radius + b.need) for b in blocks)
    spokes: list[Path] = []
    for pad in relieved:
        good = [
            s
            for s, tip in _spokes(board, zone, pad)
            if any(base[k].contains(tip) for k in parts.near((*tip, *tip)))
            and not any(s.distance(blocks[k].shape) < blocks[k].need for k in obstacles.near(s.bbox))
            and not any(o.distance(s, gap) < gap for f, gap in others for o in f.pieces)
        ]
        spokes += [s.points for s in good]
        if len(good) == 1:
            result.starved.append((pad.component_id, pad.label, pad.center, len(good)))
    if spokes:
        spokes = _combine(pc.CT_INTERSECTION, spokes, area)
    pieces = _pieces([*copper, *spokes])
    own = [p.shape for p in pads]
    own += [t.shape() for t in board.traces if zone.net and t.net == zone.net and t.layer is zone.layer]
    own += [v.shape() for v in board.vias if zone.net and v.net == zone.net]
    reachable = BoxIndex(s.bbox for s in own)
    for piece in pieces:
        if any(piece.touches(own[k]) for k in reachable.near(piece.bbox)):
            result.pieces.append(piece)
        elif zone.islands is Islands.KEEP or zone.net is None:
            result.pieces.append(piece)
            result.islands.append(piece)
    return result


def _open(paths: list[Path], half: int) -> list[Path]:
    """Remove everything too thin to be made, without growing anything."""
    if half <= 0:
        return paths
    return _combine(pc.CT_INTERSECTION, _offset(_offset(paths, -half), half), paths)


def _relieved(zone: Zone, pad: Pad) -> bool:
    if zone.connection is PadConnection.THERMAL_HOLES:
        return pad.kind is PadKind.THROUGH
    return zone.connection is PadConnection.THERMAL


def _spokes(board: Board, zone: Zone, pad: Pad) -> Iterator[tuple[Shape, Point]]:
    """Four bars from the middle of a pad, along its own axes, each with the point it must reach."""
    comp = board.objects[pad.component_id]
    assert isinstance(comp, Component)
    spec = comp.footprint.pads[pad.index]
    half = min(zone.spoke_width, spec.width, spec.height) // 2
    beyond = zone.thermal_gap + zone.min_width // 2 + 4 * ARC
    for dx, dy, length in ((1, 0, spec.width), (-1, 0, spec.width), (0, 1, spec.height), (0, -1, spec.height)):
        reach = length // 2 + beyond
        corners = [
            (spec.x + along * dx - across * dy, spec.y + along * dy + across * dx)
            for along, across in ((0, -half), (reach, -half), (reach, half), (0, half))
        ]
        points = tuple(comp.to_board(c) for c in corners)
        if polygon_area(points) < 0:
            points = tuple(reversed(points))
        yield Shape(points), comp.to_board((spec.x + dx * reach, spec.y + dy * reach))
