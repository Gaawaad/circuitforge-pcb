"""Other sizes and shapes for a board, before its parts are placed anew.

For each shape there is a row of sizes, from one that is very tight to one
that is hardly better than the present board. :func:`carried` makes the board
with such an edge: everything that no plan moves comes along, such as mounting
holes, rows of lights, texts and copper zones.
"""

from __future__ import annotations

import math
from collections.abc import Collection, Iterable, Sequence
from dataclasses import replace
from enum import StrEnum

from .arrange import GAP, _is_legal
from .edge import Radii, circle
from .fitting import fit_board
from .geometry import BBox, Point, bbox_of, point_in_polygon, polygon_area
from .model import Board, Changes, Component, SilkText, Trace, Via
from .ops import OperationError, rectangle, set_outline
from .ports import Port, Side
from .units import mm

#: How much of the board its parts cover with the usual gaps: on the tightest board that is tried, with and
#: without a look at the traces, and on the largest.
TIGHT, LOOSE, SPARSE = 0.7, 0.5, 0.2
STEP = 1.13  # from one size to the next, as area
WORTH = 0.95  # the share of its present size below which a smaller board is worth a suggestion
MORE = 1.25  # the same for a board of another shape, which can be larger if it suits better
NEAR = 0.25  # the share of the board that counts as close to an edge
WHOLE = 0.8  # a zone that covers this share of the board is meant to cover all of it
ALIKE = 1.12  # proportions closer than this are the same
MARGIN = mm(0.5)  # from the parts to an edge that follows them
ROUNDING = mm(2)  # of the corners, when the present board gives no example


class Shape(StrEnum):
    SAME = "same"
    WIDE = "wide"
    SQUARE = "square"
    LONG = "long"
    ROUND = "round"
    CUT = "cut"
    BOTH = "both"  # parts on both sides, on a board of the best shape so far


PROPORTIONS = {Shape.WIDE: 1.5, Shape.SQUARE: 1.0, Shape.LONG: 2.5}
Edge = tuple[tuple[Point, ...], Radii]


def edge_of(board: Board) -> Edge:
    assert board.outline
    return board.outline.corners, board.outline.radii


def usual_area(board: Board) -> float:
    """The area inside the edge."""
    return abs(polygon_area(board.outline.points)) if board.outline else 0.0


def _plain(board: Board) -> bool:
    """Whether the board is an ordinary rectangle."""
    assert board.outline
    x0, y0, x1, y1 = bbox_of(board.outline.corners)
    return not board.outline.is_circle and set(board.outline.corners) == set(rectangle((x0, y0), (x1, y1)))


def _need(board: Board, gap: int) -> float:
    """The area that the parts take, with the usual gaps. The side with more of it counts."""
    area: dict[object, float] = {}
    for comp in board.components:
        x0, y0, x1, y1 = bbox_of(comp.courtyard())
        area[comp.side] = area.get(comp.side, 0.0) + float(x1 - x0 + gap) * (y1 - y0 + gap)
    return max(area.values())


def sizes_for(
    shape: Shape, board: Board, fine: bool, routed: bool, largest: tuple[int, int] | None, grid: int, gap: int = GAP
) -> list[Edge]:
    """Edges of this shape from small to large. ``fine`` says that the present board has room for everything.

    ``gap`` is what should be free between parts."""
    assert board.outline
    if board.cutouts:
        raise OperationError("The board has cut-outs, whose places only you can decide")
    box = bbox_of(board.outline.points)
    wide, high = box[2] - box[0], box[3] - box[1]
    tall = high > wide
    now = max(wide, high) / min(wide, high)
    if shape in PROPORTIONS and _plain(board) and max(now, PROPORTIONS[shape]) / min(now, PROPORTIONS[shape]) < ALIKE:
        raise OperationError("The board has this shape already")
    if shape is Shape.ROUND and board.outline.is_circle:
        raise OperationError("The board has this shape already")
    full, need = float(wide) * high, _need(board, gap)
    first = need / (TIGHT if routed else LOOSE)
    if fine:
        # Who wants more room between the parts may need a larger board for it.
        last = full * (MORE if gap > GAP else WORTH if shape is Shape.SAME else MORE)
    else:
        last = max(full, need / SPARSE)
    result: list[Edge] = []
    seen: set[tuple[int, int]] = set()
    area = first
    while area <= last * 1.0001:
        size = _size(shape, area, (wide, high), tall, grid)
        area *= STEP
        if size in seen or size[0] * size[1] > last:
            continue
        seen.add(size)
        if largest is None or (size[0] <= largest[0] and size[1] <= largest[1]):
            result.append(_edge(shape, board, box, size))
    if not result:
        if seen:
            raise OperationError("It would not stay within the largest size that you allow")
        raise OperationError(
            "The board can hardly get smaller"
            if shape is Shape.SAME
            else "It would have to be larger than the board is"
        )
    return result


def _size(shape: Shape, area: float, now: tuple[int, int], tall: bool, grid: int) -> tuple[int, int]:
    def up(value: float) -> int:
        return math.ceil(value / grid - 1e-6) * grid

    if shape is Shape.SAME:
        scale = math.sqrt(area / (float(now[0]) * now[1]))
        return up(now[0] * scale), up(now[1] * scale)
    if shape is Shape.ROUND:  # the parts need the area of the circle, not of the square around it
        side = up(math.sqrt(area * 4 / math.pi))
        return side, side
    ratio = PROPORTIONS[shape]
    long, short = up(math.sqrt(area * ratio)), up(math.sqrt(area / ratio))
    return (short, long) if tall else (long, short)


def _edge(shape: Shape, board: Board, box: BBox, size: tuple[int, int]) -> Edge:
    """The lower left corner stays where it is."""
    assert board.outline
    old, (x, y), (w, h) = board.outline, box[:2], size
    if shape is Shape.ROUND or (shape is Shape.SAME and old.is_circle):
        r = w // 2
        return circle((x + r, y + r), r)
    if shape is Shape.SAME:
        sx, sy = w / (box[2] - box[0]), h / (box[3] - box[1])
        corners = tuple((round(x + (px - x) * sx), round(y + (py - y) * sy)) for px, py in old.corners)
        return corners, old.radii if _plain(board) else tuple(int(r * min(sx, sy)) for r in old.radii)
    radius = (max(old.radii, default=0) if _plain(board) else ROUNDING) if not old.is_circle else ROUNDING
    return rectangle((x, y), (x + w, y + h)), (radius,) * 4 if radius else ()


# -- everything that no plan moves ---------------------------------------------


def _shift(box: BBox, old: BBox, new: BBox) -> Point:
    """Where something goes on a board of another size. What is close to an edge stays as close to it."""
    result = []
    for i in (0, 1):
        size = old[i + 2] - old[i]
        low, high = box[i] - old[i], old[i + 2] - box[i + 2]
        near = low < NEAR * size, high < NEAR * size
        if near[0] and not near[1]:
            move = new[i] - old[i]
        elif near[1] and not near[0]:
            move = new[i + 2] - old[i + 2]
        else:
            middle = (box[i] + box[i + 2]) / 2
            move = round(new[i] + (middle - old[i]) / size * (new[i + 2] - new[i]) - middle)
        result.append(int(move))
    return result[0], result[1]


def carried(board: Board, ports: Sequence[Port], edge: Edge, locked: Collection[str] = ()) -> Board | None:
    """The same parts with another edge and without traces, or None when what has to stay finds no room there.

    What is ``locked`` keeps its exact place. The rest keeps its distance from the closest edge."""
    assert board.outline
    old_edge = board.outline.points
    changes: Changes = {o.id: None for o in board.objects.values() if isinstance(o, (Trace, Via))}
    changes |= set_outline(*edge)
    made = Board({k: o for k, o in (board.objects | changes).items() if o is not None})
    assert made.outline
    old, new, line = bbox_of(old_edge), bbox_of(made.outline.points), made.outline.points
    groups = [[c] for c in board.components if not c.pad_nets or c.id in locked]
    for port in ports:
        if port.side is Side.STAY and not set(port.ids) & set(locked):
            groups.append([c for k in port.ids if isinstance(c := board.objects.get(k), Component)])
    moves: Changes = {}
    inside: list[Component] = []
    for group in groups:
        if not group:
            continue
        yards = [p for c in group for p in c.courtyard()]
        within = all(point_in_polygon(p, old_edge) for p in yards)
        if not within and len(set(line)) != 4:
            return None  # what reaches over the edge needs a straight one
        fixed = group[0].id in locked
        dx, dy = (0, 0) if fixed else _shift(bbox_of(yards), old, new)
        if fixed and not within and _shift(bbox_of(yards), old, new) != (0, 0):
            return None  # the edge that it reaches over is somewhere else
        if fixed and within:
            if not all(point_in_polygon(p, line) for p in yards):
                return None
        elif within:
            found = _pulled_in(yards, (dx, dy), line, new)
            if found is None:
                return None
            dx, dy = found
        placed = [replace(c, position=(c.position[0] + dx, c.position[1] + dy)) for c in group]
        moves |= {c.id: c for c in placed}
        if within:
            inside += placed
    for obj in board.objects.values():
        if isinstance(obj, SilkText):
            dx, dy = _shift(bbox_of(obj.frame()), old, new)
            moves[obj.id] = replace(obj, position=(obj.position[0] + dx, obj.position[1] + dy))
    moves |= _zones(board, edge[0], old, new)
    made.apply(moves)
    # The loose parts are somewhere else by now, so only what stays counts.
    ids = set(moves)
    rest = Board({k: o for k, o in made.objects.items() if k in ids or not isinstance(o, Component)})
    return made if _is_legal(rest, inside) else None


def _pulled_in(points: Iterable[Point], move: Point, line: tuple[Point, ...], box: BBox) -> Point | None:
    """Towards the middle, until it is on the board."""
    points = [(x + move[0], y + move[1]) for x, y in points]
    if len(line) == 4:
        return move if all(point_in_polygon(p, line) for p in points) else None
    at = bbox_of(points)
    way = (box[0] + box[2] - at[0] - at[2]) / 2, (box[1] + box[3] - at[1] - at[3]) / 2
    far = math.hypot(*way)
    steps = math.ceil(far / mm(0.5))
    for k in range(steps + 1):
        dx, dy = (round(w * k / steps) for w in way) if steps else (0, 0)
        # A little more than the line itself, so that the rim around a hole is not too thin.
        more = mm(1) / far if k and far else 0.0
        if all(point_in_polygon((x + dx, y + dy), line) for x, y in points):
            return move[0] + dx + round(way[0] * more), move[1] + dy + round(way[1] * more)
    return None


def _zones(board: Board, corners: tuple[Point, ...], old: BBox, new: BBox) -> Changes:
    """Zones over the whole board get its new shape, and others grow or shrink with it."""
    whole = usual_area(board)
    sx, sy = (new[2] - new[0]) / (old[2] - old[0]), (new[3] - new[1]) / (old[3] - old[1])
    changes: Changes = {}
    for zone in board.zones:
        points = corners
        if abs(polygon_area(zone.points)) < WHOLE * whole:
            points = tuple(
                (round(new[0] + (x - old[0]) * sx), round(new[1] + (y - old[1]) * sy)) for x, y in zone.points
            )
        if points != zone.points:
            changes[zone.id] = replace(zone, points=points)
    return changes


def cut_to_fit(board: Board) -> Board | None:
    """The same board without the empty areas at its sides, or None when there are none worth it."""
    assert board.outline
    if board.cutouts or board.outline.is_circle:
        return None
    box = bbox_of(board.outline.points)
    margin = max(MARGIN, board.rules.limits.edge_clearance)
    try:
        fit = fit_board(board, margin, min(max(board.outline.radii, default=0), ROUNDING), mm(8))
    except OperationError:
        return None
    if not fit.cuts or fit.after > WORTH * usual_area(board):
        return None
    # Connectors stand right at the edge, so the margin around them does not count.
    corners = tuple((min(max(x, box[0]), box[2]), min(max(y, box[1]), box[3])) for x, y in fit.corners)
    made = Board(dict(board.objects))
    made.apply(set_outline(corners, fit.radii))
    made.apply(_zones(board, corners, box, box))
    return made
