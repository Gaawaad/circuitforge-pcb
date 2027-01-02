"""Suggests where the parts of a board could go.

Simulated annealing on the parts' outlines: it moves, turns and swaps parts at
random and keeps what makes the connections shorter, more and more strictly.
The random numbers always start the same, so the same board gives the same
suggestion. The result is then moved to positions that pass the clearance
rules, and traces of the moved parts are drawn again.
"""

from __future__ import annotations

import math
import random
import time
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace

from .autoroute import route_again, without_copper
from .connectivity import analyse
from .decoupling import supply_pins
from .effects import check_board
from .geometry import Point, bbox_of, point_in_polygon
from .model import Board, Changes, Component, Layer, PadKind, natural_key, place_pads
from .ops import OperationError
from .pacing import breathe
from .placing import find_spot, free_places
from .repairs import repair
from .schematic import Schematic
from .units import mm

GAP = mm(1.2)  # wanted between parts, so that traces fit
DECOUPLING = 2.0  # how much more a decoupling capacitor's distance counts
PLANE = 0.2  # how much a net counts that a copper zone connects anyway
SEEDS = 3

Place = tuple[int, int, int]  # x, y, quarter turns


@dataclass(slots=True)
class Arrangement:
    changes: Changes = field(default_factory=dict)
    moved: list[str] = field(default_factory=list)  # references
    length: tuple[float, float] = (0.0, 0.0)  # of the straight connections in nm, before and after
    missing: int = 0  # connections that found no way
    improved: bool = True  # False when the parts had no allowed places before, so that lengths cannot be compared

    @property
    def text(self) -> str:
        before, after = self.length
        count = f"{len(self.moved)} parts" if len(self.moved) != 1 else "1 part"
        if not self.improved:
            return f"Place {count} on the board, with connections of {after / 1e6:.0f} mm"
        share = f"{(after - before) / before * 100:+.0f} %".replace("-", "−")
        return f"Move {count}: connections of {after / 1e6:.0f} mm instead of {before / 1e6:.0f} mm ({share})"


def is_fixed(comp: Component) -> bool:
    """Parts whose place the housing usually decides: connectors, and holes without a connection."""
    plated = any(p.kind is not PadKind.HOLE for p in comp.footprint.pads)
    return not plated or not comp.pad_nets or comp.footprint.prefix.upper() in ("J", "P", "X", "H", "MH")


def connection_length(board: Board) -> float:
    """The shortest straight lines that would join the pads of every net, added up."""
    nets: dict[str, list[Point]] = defaultdict(list)
    for pad in board.all_pads():
        if pad.net:
            nets[pad.net].append(pad.center)
    return sum(_tree(points) for points in nets.values())


def net_lengths(board: Board, nets: Collection[str]) -> dict[str, float]:
    """The same for each of these nets."""
    points: dict[str, list[Point]] = {n: [] for n in nets}
    for pad in board.all_pads():
        if pad.net in points:
            points[pad.net].append(pad.center)
    return {n: _tree(p) for n, p in points.items() if len(p) > 1}


def _tree(points: list[Point]) -> float:
    if len(points) < 2:
        return 0.0
    waiting = {k: math.dist(points[0], points[k]) for k in range(1, len(points))}
    total = 0.0
    while waiting:
        k = min(waiting, key=lambda i: waiting[i])
        total += waiting.pop(k)
        for i in waiting:
            waiting[i] = min(waiting[i], math.dist(points[k], points[i]))
    return total


def arrange(
    board: Board,
    sheet: Schematic | None = None,
    only: Collection[str] | None = None,
    seconds: float = 60.0,
    wanted: Callable[[], bool] = lambda: True,
) -> Arrangement:
    """Suggest places for ``only`` these parts, or for all that are not fixed. ``board`` is left alone.

    Raises :class:`OperationError` when there is nothing to arrange or nothing better was found."""
    outline = board.outline
    if outline is None or board.rim is None:
        raise OperationError("Draw the board outline first. The parts are placed inside it")
    if only is None:
        parts = [c for c in board.components if not is_fixed(c)]
        # Whatever lies outside the board still has to be placed, connectors as well.
        parts += [c for c in board.components if is_fixed(c) and c.pad_nets and not _inside(c, outline.points)]
    else:
        parts = [c for c in board.components if c.id in only and c.pad_nets]
    if not parts:
        raise OperationError("There are no parts with connections to arrange. Connectors and holes stay where they are")
    parts.sort(key=lambda c: (natural_key(c.ref), c.id))
    stop = time.monotonic() + seconds
    had_copper = any(True for _ in board.traces)
    before = connection_length(board)
    legal = _is_legal(board, parts)

    ids = {c.id for c in parts}
    nets = {n for c in parts for _, n in c.pad_nets}
    bare = without_copper(board, nets) if had_copper else board
    best: tuple[tuple[int, int, float], Arrangement] | None = None
    for seed in range(SEEDS):
        if best and (not wanted() or time.monotonic() > stop - seconds / 3):
            break
        places = _anneal(bare, sheet, parts, seed, wanted)
        placed = _legalise(bare, parts, places)
        if placed is None:
            continue
        after = connection_length(placed)
        if legal and after > 0.97 * before:
            continue
        result = Arrangement(length=(before, after), improved=legal)
        result.moved = [c.ref for c in parts if placed.objects[c.id] != c]
        if not result.moved:
            continue
        if had_copper:
            routed = route_again(placed, board, nets, max(5.0, (stop - time.monotonic()) / (SEEDS - seed)))
            placed.apply(routed.changes)
            result.missing = len(analyse(placed).rats)
        _settle_names(placed, sheet, ids)
        errors = len(check_board(placed).result.issues)
        result.changes = difference(board, placed)
        rank = (result.missing, errors, after)
        if best is None or rank < best[0]:
            best = rank, result
    if best is None:
        if not wanted():
            raise OperationError("Stopped before a suggestion was ready")
        raise OperationError(
            "No clearly better arrangement was found. The connections are already short"
            if legal
            else "The parts do not fit on the board. Make the outline larger, or use smaller footprints"
        )
    return best[1]


def _settle_names(board: Board, sheet: Schematic | None, ids: Collection[str]) -> None:
    """Print the names of moved parts somewhere else where they came too close to something."""
    for issue in check_board(board).result.issues:
        mine = issue.code.startswith("silk") and set(ids) & set(issue.objects)
        if mine and (found := repair(issue, board, sheet or Schematic(), 3)):
            board.apply(found.board)


def difference(old: Board, new: Board) -> Changes:
    changes: Changes = {k: v for k, v in new.objects.items() if old.objects.get(k) != v}
    return changes | {k: None for k in old.objects if k not in new.objects}


def _inside(comp: Component, edge: tuple[Point, ...]) -> bool:
    return all(point_in_polygon(p, edge) for p in comp.courtyard())


def _is_legal(board: Board, parts: list[Component]) -> bool:
    edge = board.outline.points if board.outline else ()
    if not all(_inside(c, edge) for c in parts):
        return False
    if (rim := board.rim) and any(rim.over_cutout(c.courtyard()) for c in parts):
        return False
    boxes = [(c.id, c.side, bbox_of(c.courtyard())) for c in board.components]
    ids = {c.id for c in parts}
    for i, (a, side, p) in enumerate(boxes):
        for b, other, q in boxes[i + 1 :]:
            if side is other and (a in ids or b in ids) and _overlap(p, q, -mm(0.05)) > 0:
                return False
    return True


Box = tuple[int, int, int, int]


def _overlap(a: Box, b: Box, gap: int = 0) -> float:
    """How far two boxes with a gap between them reach into each other, as a length."""
    w = min(a[2], b[2]) - max(a[0], b[0]) + gap
    if w <= 0:
        return 0.0
    h = min(a[3], b[3]) - max(a[1], b[1]) + gap
    return math.sqrt(w * h) if h > 0 else 0.0


class _Table:
    """The board reduced to boxes and points, which makes trying a move quick."""

    def __init__(
        self,
        board: Board,
        sheet: Schematic | None,
        parts: list[Component],
        gap: int = GAP,
        apart: Iterable[tuple[str, str, int]] = (),
        pulls: Mapping[str, float] | None = None,
    ) -> None:
        self.parts, self.gap = parts, gap
        ids = {c.id: k for k, c in enumerate(parts)}
        assert board.outline
        self.edge = _coarse(board.outline.points)
        self.area = bbox_of(self.edge)
        self.square = len(self.edge) == 4 and _area(self.edge) > 0.999 * _box_area(self.area)
        self.boxes: list[list[Box]] = []  # by part and turn, around the position
        self.turned: list[list[dict[str, list[Point]]]] = []
        for c in parts:
            boxes, points = [], []
            for turn in range(4):
                origin = replace(c, position=(0, 0), rotation=(c.rotation + 90 * turn) % 360)
                pads = place_pads(origin)
                reach = [p.shape.bbox for p in pads]
                yard = bbox_of(origin.courtyard())
                boxes.append(
                    bbox_of([*((b[0], b[1]) for b in reach), *((b[2], b[3]) for b in reach), yard[:2], yard[2:]])
                )
                by_number: dict[str, list[Point]] = defaultdict(list)
                for p in pads:
                    by_number[p.number].append(p.center)
                points.append(dict(by_number))
            self.boxes.append(boxes)
            self.turned.append(points)
        through = [any(p.kind is not PadKind.SMD for p in c.footprint.pads) for c in parts]
        self.through = through
        self.fixed = [
            (bbox_of(c.courtyard()), c.side, any(p.kind is not PadKind.SMD for p in c.footprint.pads))
            for c in board.components
            if c.id not in ids
        ]
        # Nothing can stand over a cut-out, on either side.
        self.fixed += [(bbox_of(c.points), Layer.TOP, True) for c in board.cutouts]
        #: what each part has to keep more distance from: other parts, and boxes that stay
        self.far: dict[int, list[tuple[int, int]]] = defaultdict(list)
        self.far_fixed: dict[int, list[tuple[Box, int]]] = defaultdict(list)
        for a, b, more in apart:
            for one, other in ((a, b), (b, a)):
                if one in ids and other in ids:
                    self.far[ids[one]].append((ids[other], more))
                elif one in ids and isinstance(stays := board.objects.get(other), Component):
                    self.far_fixed[ids[one]].append((bbox_of(stays.courtyard()), more))
        planes = {z.net for z in board.zones}
        #: (weight, fixed points, [(part, pad)])
        self.nets: list[tuple[float, list[Point], list[tuple[int, str]]]] = []
        fixed: dict[str, list[Point]] = defaultdict(list)
        loose: dict[str, list[tuple[int, str]]] = defaultdict(list)
        for c in board.components:
            if c.id in ids:
                for number, net in c.pad_nets:
                    loose[net].append((ids[c.id], number))
            else:
                for pad in board.pads(c):
                    if pad.net:
                        fixed[pad.net].append(pad.center)
        for net, ends in sorted(loose.items()):
            if len(ends) + len(fixed[net]) > 1:
                self.nets.append((PLANE if net in planes else (pulls or {}).get(net, 1.0), fixed[net], ends))
        for pair in self._decoupling(board, sheet, ids):
            self.nets.append(pair)
        self.of_part: list[list[int]] = [[] for _ in parts]
        for k, (_, _, ends) in enumerate(self.nets):
            for i in {i for i, _ in ends}:
                self.of_part[i].append(k)

    @staticmethod
    def _decoupling(
        board: Board, sheet: Schematic | None, ids: dict[str, int]
    ) -> list[tuple[float, list[Point], list[tuple[int, str]]]]:
        """Each small capacitor belongs next to one supply pin, spread over the pins."""
        if sheet is None:
            return []
        by_ref = {c.ref: c for c in board.components if c.symbol}
        symbols = {s.ref: s for s in sheet.real_parts}
        found, used = [], set()
        for pin in supply_pins(sheet, board):
            circuit = by_ref.get(pin.circuit)
            free = [ref for ref, _, _ in pin.capacitors if ref in by_ref and ref not in used]
            if circuit is None or not free:
                continue
            # The smallest capacitor works at the highest frequencies, where the distance matters.
            ref = min(free, key=lambda r: (_box_area(bbox_of(by_ref[r].courtyard())), natural_key(r)))
            cap = by_ref[ref]
            net = dict(circuit.pad_nets).get(symbols[pin.circuit].pad_for(pin.pin))
            end = next((n for n, owner in cap.pad_nets if owner == net), None)
            if net is None or end is None:
                continue
            used.add(ref)
            pads, points = [], []
            for comp, number in ((circuit, symbols[pin.circuit].pad_for(pin.pin)), (cap, end)):
                if comp.id in ids:
                    pads.append((ids[comp.id], number))
                else:
                    points += [p.center for p in board.pads(comp) if p.number == number][:1]
            if pads:
                found.append((DECOUPLING, points, pads))
        return found

    def length(self, net: int, places: list[Place]) -> float:
        """Half the extent of the box around the net, which is close to the shortest routes."""
        weight, fixed, ends = self.nets[net]
        xs, ys = [p[0] for p in fixed], [p[1] for p in fixed]
        for i, number in ends:
            x, y, turn = places[i]
            for px, py in self.turned[i][turn].get(number, ()):
                xs.append(x + px)
                ys.append(y + py)
        return weight * (max(xs) - min(xs) + max(ys) - min(ys)) if xs else 0.0

    def box(self, i: int, place: Place) -> Box:
        x, y, turn = place
        x0, y0, x1, y1 = self.boxes[i][turn]
        return (x + x0, y + y0, x + x1, y + y1)

    def crowding(self, i: int, places: list[Place], at_edge: Collection[int] = ()) -> float:
        """How far a part overlaps with others or leaves the board. Those ``at_edge`` are meant to touch it."""
        box, side = self.box(i, places[i]), self.parts[i].side
        total, gap = 0.0, self.gap
        for k, more in self.far.get(i, ()):
            total += _overlap(box, self.box(k, places[k]), more)
        for other, more in self.far_fixed.get(i, ()):
            total += _overlap(box, other, more)
        # Most parts are far away, and this runs millions of times, so that is found out first.
        low_x, low_y, high_x, high_y = box[0] - gap, box[1] - gap, box[2] + gap, box[3] + gap
        for k, (x, y, turn) in enumerate(places):
            a, b, c, d = self.boxes[k][turn]
            if x + a >= high_x or x + c <= low_x or y + b >= high_y or y + d <= low_y or k == i:
                continue
            if self.parts[k].side is side or self.through[k] or self.through[i]:
                total += _overlap(box, (x + a, y + b, x + c, y + d), gap)
        for other, where, through in self.fixed:
            if where is side or through or self.through[i]:
                total += _overlap(box, other, gap)
        if i in at_edge:
            return total
        x0, y0, x1, y1 = self.area
        total += 2 * sum(
            max(0, d) for d in (x0 + GAP - box[0], y0 + GAP - box[1], box[2] + GAP - x1, box[3] + GAP - y1)
        )
        if not self.square:
            corners = ((box[0], box[1]), (box[0], box[3]), (box[2], box[1]), (box[2], box[3]))
            total += sum(mm(5) for p in corners if not point_in_polygon(p, self.edge))
        return total


def _coarse(points: tuple[Point, ...]) -> tuple[Point, ...]:
    """The same line with fewer corners on its curves, which is exact enough for a search."""
    if len(points) <= 40:
        return points
    kept = [points[0]]
    for p in points[1:]:
        if math.dist(p, kept[-1]) >= mm(2):
            kept.append(p)
    return tuple(kept) if len(kept) > 2 else points


def _area(points: tuple[Point, ...]) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, (*points[1:], points[0]), strict=True))) / 2


def _box_area(box: Box) -> float:
    return float(box[2] - box[0]) * (box[3] - box[1])


def _anneal(
    board: Board,
    sheet: Schematic | None,
    parts: list[Component],
    seed: int,
    wanted: Callable[[], bool],
    rails: Mapping[int, Sequence[Place]] | None = None,
    effort: float = 1.0,
    gap: int = GAP,
    apart: Iterable[tuple[str, str, int]] = (),
    pulls: Mapping[str, float] | None = None,
) -> list[Place]:
    """``rails`` holds the only places that some of the parts can take, in an order where neighbours are close.

    ``apart`` holds pairs of parts that should keep a distance, ``pulls`` nets whose length counts more or less."""
    rails = rails or {}
    table, rng, n = _Table(board, sheet, parts, gap, apart, pulls), random.Random(seed), len(parts)
    x0, y0, x1, y1 = table.area
    size = max(x1 - x0, y1 - y0)
    places: list[Place] = []
    for c in parts:
        x, y = c.position
        if not _inside(c, table.edge):
            x, y = rng.randint(x0, x1), rng.randint(y0, y1)
        places.append((x, y, 0))
    at = {i: min(range(len(rail)), key=lambda k: math.dist(rail[k][:2], places[i][:2])) for i, rail in rails.items()}
    for i, k in at.items():
        places[i] = rails[i][k]
    steps = round(min(120_000, 6_000 + 4_000 * n) * effort)
    lengths = [table.length(k, places) for k in range(len(table.nets))]

    def score(which: Collection[int], push: float) -> float:
        return push * sum(table.crowding(i, places, rails) for i in which)

    hot, cold = size / 4, size / 2000
    best, best_cost = list(places), math.inf
    for step in range(steps):
        share = step / steps
        if step % 500 == 0:
            breathe()
            if not wanted():
                break
        heat = hot * (cold / hot) ** share
        push = 1.0 + 9.0 * share
        reach = max(mm(0.5), size / 2 * (1 - share) ** 2)
        i = rng.randrange(n)
        which = [i]
        old = {i: places[i]}
        kind = rng.random()
        rail = rails.get(i)
        if kind < 0.15 and n > 1 and not rail:
            k = rng.randrange(n - 1)
            k += k >= i
            if k not in rails:
                which.append(k)
                old[k] = places[k]
        touched = {net for p in which for net in table.of_part[p]}
        before = sum(lengths[t] for t in touched) + score(which, push)
        x, y, turn = places[i]
        was = at.get(i, 0)
        if rail:
            far = len(rail) if kind < 0.3 else max(1, round(len(rail) / 4 * (1 - share) ** 2))
            at[i] = (was + rng.randint(-far, far)) % len(rail)
            places[i] = rail[at[i]]
        elif len(which) == 2:
            a, b = places[which[1]], places[i]
            places[i], places[which[1]] = (a[0], a[1], turn), (b[0], b[1], a[2])
        elif kind < 0.35:
            places[i] = (x, y, (turn + rng.randint(1, 3)) % 4)
        else:
            places[i] = (round(x + rng.uniform(-reach, reach)), round(y + rng.uniform(-reach, reach)), turn)
        fresh = {t: table.length(t, places) for t in touched}
        change = sum(fresh.values()) + score(which, push) - before
        if change <= 0 or rng.random() < math.exp(-change / heat):
            for t, value in fresh.items():
                lengths[t] = value
        else:
            for p, place in old.items():
                places[p] = place
            if rail:
                at[i] = was
        if step % (10 * n) == 0 and share > 0.7:
            cost = sum(lengths) + score(range(n), 10.0)
            if cost < best_cost:
                best, best_cost = list(places), cost
    cost = sum(lengths) + score(range(n), 10.0)
    return places if cost <= best_cost else best


def _legalise(
    board: Board,
    parts: list[Component],
    places: list[Place],
    rails: Mapping[int, Sequence[Place]] | None = None,
    spare: Callable[[Board, Component, Point], Component | None] = lambda *_: None,
) -> Board | None:
    """The parts at allowed positions close to the suggested ones, those on rails and the large ones first.

    ``spare`` finds another place for a part whose rail is full."""
    rails = rails or {}
    ids = {c.id for c in parts}
    placed = Board({k: o for k, o in board.objects.items() if k not in ids})
    order = sorted(range(len(parts)), key=lambda i: (i not in rails, -_box_area(bbox_of(parts[i].courtyard())), i))
    for i in order:
        breathe()
        x, y, turn = places[i]
        if rail := rails.get(i):
            comp = _first_free(
                placed, parts[i], sorted(rail, key=lambda p: (math.dist(p[:2], (x, y)), p[2] != turn, p))
            )
            comp = comp or spare(placed, parts[i], (x, y))
            if comp is None:
                return None
            placed.apply({comp.id: comp})
            continue
        for more in (0, 1, 2, 3):
            comp = replace(parts[i], rotation=(parts[i].rotation + 90 * (turn + more)) % 360)
            if spot := find_spot(placed, comp, (x, y)):
                placed.apply({comp.id: replace(comp, position=spot)})
                break
        else:
            return None
    # Keep the order of the objects, so that nothing else depends on this.
    return Board({k: placed.objects.get(k, o) for k, o in board.objects.items()})


def _first_free(board: Board, comp: Component, places: Iterable[Place]) -> Component | None:
    free: dict[int, Callable[[Point], bool]] = {}
    for x, y, turn in places:
        turned = replace(comp, position=(x, y), rotation=(comp.rotation + 90 * turn) % 360)
        if turn not in free:
            free[turn] = free_places(board, turned)
        if free[turn]((x, y)):
            return turned
    return None


def traces_length(board: Board, net: str | None = None) -> float:
    return sum(math.dist(t.start, t.end) for t in board.traces if net is None or t.net == net)


__all__ = ["Arrangement", "arrange", "connection_length", "is_fixed", "net_lengths", "traces_length"]
