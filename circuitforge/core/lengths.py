"""How long the traces of a net are, and whether a group of nets is equally long.

The length of a net runs through its copper from pad to pad, along the middle of
the traces. Where a net has more than two pads, the two that are farthest from
each other count, so short branches do not. A change of layer adds the way
through the board. Everything is worked out from positions, as in
:mod:`connectivity`, so a trace may end anywhere on another one.
"""

from __future__ import annotations

import heapq
import math
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field

from .connectivity import Connectivity, CopperItem, close_pairs, copper_items
from .geometry import Point, closest_on_segment, nearest_points
from .model import Board, Layer, Net, Trace, natural_key
from .pacing import breathe
from .rules import LengthGroup

#: Middle lines closer than this meet. Coordinates of slanted traces are rounded.
MEET = 1_000

Spot = tuple[float, float]
Node = tuple[int, int]  # number of the item, and number of the place on it


@dataclass(frozen=True, slots=True)
class Stretch:
    """A straight part of a trace on the way, without any branch in between."""

    trace: str
    start: Spot
    end: Spot

    @property
    def length(self) -> float:
        return math.dist(self.start, self.end)


@dataclass(frozen=True, slots=True)
class Route:
    """The way of a net through its copper."""

    length: float
    stretches: tuple[Stretch, ...]
    pads: tuple[str, ...]  # ids of the parts at both ends
    labels: tuple[str, str]
    ends: tuple[Point, Point]

    @property
    def traces(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(s.trace for s in self.stretches))


@dataclass(slots=True)
class Row:
    net: Net
    route: Route | None  # None while its pads are not all joined by traces
    difference: float = 0.0  # from the target; negative when it is too short
    fits: bool = False


@dataclass(slots=True)
class GroupStatus:
    group: LengthGroup
    target: float
    rows: list[Row] = field(default_factory=list)

    @property
    def matched(self) -> bool:
        return len(self.rows) > 1 and all(r.fits for r in self.rows)


def group_nets(board: Board, group: str) -> list[Net]:
    return [n for n in board.nets if n.length_group == group]


def group_status(board: Board, group: LengthGroup, conn: Connectivity | None = None) -> GroupStatus:
    nets = group_nets(board, group.id)
    found = measure(board, [n.id for n in nets], conn)
    target = float(group.target or max((r.length for r in found.values()), default=0.0))
    status = GroupStatus(group, target)
    for net in nets:
        route = found.get(net.id)
        difference = route.length - target if route else 0.0
        # Half a micrometre is lost in rounding.
        status.rows.append(Row(net, route, difference, route is not None and abs(difference) <= group.tolerance + 500))
    return status


def measure(board: Board, nets: Collection[str], conn: Connectivity | None = None) -> dict[str, Route]:
    """The way through each of the nets. Those that traces do not join completely are left out."""
    if not nets:
        return {}
    by_net: dict[str, list[CopperItem]] = defaultdict(list)
    wanted = set(nets)
    if conn is not None:
        for item, name in zip(conn.items, conn.identity, strict=True):
            if name in wanted:
                by_net[name].append(item)
    else:
        for item in copper_items(board):
            if item.net in wanted:
                by_net[item.net or ""].append(item)
    return {net: route for net in nets if (route := _Copper(board, by_net[net]).route()) is not None}


def depth(board: Board, layer: Layer) -> int:
    """How deep a copper layer lies in the board, seen from the top."""
    layers = (Layer.TOP, Layer.BOTTOM)
    return board.output.thickness * layers.index(layer) // (len(layers) - 1)


class _Copper:
    """The copper of one net as places with ways between them."""

    def __init__(self, board: Board, items: list[CopperItem]) -> None:
        self.board, self.items = board, items
        self.spots: list[list[Spot]] = [[] for _ in items]
        #: for a via, the layer of each of its places
        self.levels: dict[int, list[Layer]] = defaultdict(list)
        self.links: dict[Node, list[tuple[Node, float]]] = defaultdict(list)
        loose: list[tuple[int, int]] = []
        for i, j, _ in close_pairs(items):
            breathe()
            a, b = items[i], items[j]
            layer = min(a.layers & b.layers)
            if self._is_trace(a) and self._is_trace(b):
                p, q = nearest_points(a.shape, b.shape)
                if math.dist(p, q) <= MEET:
                    self._join(i, p, j, q, layer, 0.0)
                else:
                    loose.append((i, j))
            else:
                p, q = self._middle(a, b), self._middle(b, a)
                self._join(i, p, j, q, layer, math.dist(p, q))
        # Copper that only overlaps is a joint where a trace ends there. Otherwise it is a sharp corner.
        ending = [(i, j) for i, j in loose if self._ends_open(i, j) or self._ends_open(j, i)]
        for i, j in ending:
            p, q = nearest_points(items[i].shape, items[j].shape)
            self._join(i, p, j, q, min(items[i].layers & items[j].layers), math.dist(p, q))
        for i, item in enumerate(items):
            if self._is_trace(item):
                start = item.shape.points[0]
                order = sorted(range(len(self.spots[i])), key=lambda k: math.dist(start, self.spots[i][k]))
                for k, m in zip(order, order[1:], strict=False):
                    self._link((i, k), (i, m), math.dist(self.spots[i][k], self.spots[i][m]))
            elif item.pad is None:
                for k, upper in enumerate(self.levels[i]):
                    for m, lower in enumerate(self.levels[i][:k]):
                        self._link((i, k), (i, m), abs(depth(board, upper) - depth(board, lower)))

    @staticmethod
    def _is_trace(item: CopperItem) -> bool:
        return len(item.anchors) == 2

    def _middle(self, item: CopperItem, other: CopperItem) -> Spot:
        if self._is_trace(item):
            return closest_on_segment(other.anchors[0], *item.anchors)
        return item.anchors[0]

    def _ends_open(self, i: int, j: int) -> bool:
        """Whether trace i ends on the copper of j, and at nothing else."""
        p, _ = nearest_points(self.items[i].shape, self.items[j].shape)
        return any(math.dist(p, end) <= MEET for end in self.items[i].anchors) and not any(
            math.dist(p, spot) <= MEET for spot in self.spots[i]
        )

    def _spot(self, i: int, at: Spot, layer: Layer) -> Node:
        spots, item = self.spots[i], self.items[i]
        if not self._is_trace(item):
            if item.pad is not None:  # a pad is one place, also when it goes through the board
                spots[:] = [at]
                return i, 0
            if layer not in self.levels[i]:
                self.levels[i].append(layer)
                spots.append(at)
            return i, self.levels[i].index(layer)
        for k, spot in enumerate(spots):
            if math.dist(spot, at) <= 1:
                return i, k
        spots.append(at)
        return i, len(spots) - 1

    def _join(self, i: int, p: Spot, j: int, q: Spot, layer: Layer, way: float) -> None:
        self._link(self._spot(i, p, layer), self._spot(j, q, layer), way)

    def _link(self, a: Node, b: Node, way: float) -> None:
        self.links[a].append((b, way))
        self.links[b].append((a, way))

    def route(self) -> Route | None:
        pads = [i for i, item in enumerate(self.items) if item.pad is not None]
        pads.sort(key=lambda i: (natural_key(self.items[i].label), self.items[i].pad or 0, self.items[i].owner))
        if len({self.items[i].label for i in pads}) < 2:
            return None
        first, _ = self._reach(pads[0])
        if any((i, 0) not in first for i in pads):
            return None
        a = max(pads, key=lambda i: first[i, 0])
        ways, came = self._reach(a)
        b = max(pads, key=lambda i: ways[i, 0])
        node, stretches = (b, 0), []
        while node in came:
            before = came[node]
            if before[0] == node[0] and self._is_trace(self.items[node[0]]):
                owner = self.items[node[0]].owner
                stretches.append(Stretch(owner, self.spots[node[0]][before[1]], self.spots[node[0]][node[1]]))
            node = before
        one, two = self.items[a], self.items[b]
        return Route(
            ways[b, 0],
            tuple(reversed(stretches)),
            tuple(dict.fromkeys((one.owner, two.owner))),
            (one.label, two.label),
            (one.anchors[0], two.anchors[0]),
        )

    def _reach(self, start: int) -> tuple[dict[Node, float], dict[Node, Node]]:
        """The shortest ways from a pad to everything else."""
        cost: dict[Node, float] = {(start, 0): 0.0}
        came: dict[Node, Node] = {}
        heap = [(0.0, (start, 0))]
        while heap:
            way, node = heapq.heappop(heap)
            if way > cost[node]:
                continue
            for other, step in self.links[node]:
                if way + step < cost.get(other, math.inf) - 1e-6:
                    cost[other], came[other] = way + step, node
                    heapq.heappush(heap, (way + step, other))
        return cost, came


def trace_of(board: Board, stretch: Stretch) -> Trace:
    trace = board.objects[stretch.trace]
    assert isinstance(trace, Trace)
    return trace


__all__ = ["GroupStatus", "Route", "Row", "Stretch", "depth", "group_nets", "group_status", "measure", "trace_of"]
