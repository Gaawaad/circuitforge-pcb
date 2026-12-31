"""Copper connectivity: what is joined, what still needs routing, what is shorted.

Two pieces of copper are joined when they share a layer and their outlines
touch. A filled zone joins everything on its net that it touches. Plated holes and vias are present on both layers.

Copper without a net (typically a trace drawn before nets were assigned)
belongs electrically to whatever it touches. Each connected island of such
copper is therefore resolved first, then treated as part of the net it touches.
"""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass, field

from .geometry import BoxIndex, Point, Shape, near_pairs
from .model import Board, Layer, PadKind, Zone
from .pacing import breathe
from .zones import Piece, ZoneFill, fill_board


@dataclass(frozen=True, slots=True)
class CopperItem:
    owner: str  # component, trace or via id
    pad: int | None  # pad index within the component
    label: str
    shape: Shape
    layers: frozenset[Layer]
    net: str | None
    anchors: tuple[Point, ...]  # where a connection line may attach


@dataclass(frozen=True, slots=True)
class RatLine:
    """A connection that is still missing."""

    net: str
    a: Point
    b: Point
    a_owner: str
    b_owner: str


@dataclass(frozen=True, slots=True)
class Contact:
    """Copper of different nets touching, or unassigned copper that needs a net."""

    nets: tuple[str, ...]
    owners: tuple[str, ...]
    labels: tuple[str, ...]
    location: Point


@dataclass(frozen=True, slots=True)
class Area:
    """One piece of a filled zone."""

    zone: Zone
    piece: Piece


@dataclass(slots=True)
class NetStatus:
    pads: int = 0
    missing: int = 0


@dataclass(slots=True)
class Connectivity:
    rats: list[RatLine] = field(default_factory=list)
    shorts: list[Contact] = field(default_factory=list)
    unassigned: list[Contact] = field(default_factory=list)
    nets: dict[str, NetStatus] = field(default_factory=dict)
    items: list[CopperItem] = field(default_factory=list)
    #: (item, item, gap) for copper on a shared layer that is closer than the analysis was asked to look.
    near: list[tuple[int, int, float]] = field(default_factory=list)
    #: What each item is electrically part of: a net id, or a name for its island of unassigned copper.
    identity: list[str] = field(default_factory=list)
    fills: dict[str, ZoneFill] = field(default_factory=dict)
    areas: list[Area] = field(default_factory=list)
    #: (item, area) for copper that a zone of the same net covers or touches.
    covered: list[tuple[int, int]] = field(default_factory=list)


class _Union:
    def __init__(self, n: int) -> None:
        self.parent = list(range(n))

    def find(self, i: int) -> int:
        while self.parent[i] != i:
            self.parent[i] = self.parent[self.parent[i]]
            i = self.parent[i]
        return i

    def join(self, a: int, b: int) -> None:
        self.parent[self.find(a)] = self.find(b)


def copper_items(board: Board) -> list[CopperItem]:
    items = [
        CopperItem(p.component_id, p.index, p.label, p.shape, p.layers, p.net, (p.center,))
        for p in board.all_pads()
        if p.kind is not PadKind.HOLE
    ]
    for t in board.traces:
        items.append(CopperItem(t.id, None, "trace", t.shape(), frozenset((t.layer,)), t.net, (t.start, t.end)))
    both = frozenset(Layer)
    items += [CopperItem(v.id, None, "via", v.shape(), both, v.net, (v.position,)) for v in board.vias]
    return items


def close_pairs(items: list[CopperItem], reach: int = 0) -> list[tuple[int, int, float]]:
    """Pairs of items on a shared layer whose copper is at most ``reach`` apart, with the gap."""
    pairs = []
    for i, j in near_pairs([item.shape.bbox for item in items], reach):
        a, b = items[i], items[j]
        if a.layers & b.layers and (gap := a.shape.distance(b.shape)) <= reach:
            pairs.append((i, j, gap))
    return sorted(pairs)


def touching_pairs(items: list[CopperItem]) -> list[tuple[int, int]]:
    return [(i, j) for i, j, _ in close_pairs(items)]


def analyse(board: Board, reach: int = 0) -> Connectivity:
    """Work out connections. ``near`` lists copper up to ``reach`` apart for the clearance check."""
    items = copper_items(board)
    near = close_pairs(items, reach)
    pairs = [(i, j) for i, j, gap in near if gap <= 0]
    result = Connectivity(nets={net.id: NetStatus() for net in board.nets}, items=items, near=near)

    # 1. Resolve islands of copper that has no net of its own.
    islands = _Union(len(items))
    for i, j in pairs:
        if items[i].net is None and items[j].net is None:
            islands.join(i, j)
    contacts: dict[int, list[tuple[int, int]]] = defaultdict(list)  # island -> (own item, assigned item)
    members: dict[int, list[int]] = defaultdict(list)
    for i, item in enumerate(items):
        if item.net is None:
            members[islands.find(i)].append(i)
    for i, j in pairs:
        if (items[i].net is None) != (items[j].net is None):
            loose, fixed = (i, j) if items[i].net is None else (j, i)
            contacts[islands.find(loose)].append((loose, fixed))

    effective = [item.net for item in items]
    for root, group in members.items():
        touched = contacts.get(root, [])
        nets = tuple(dict.fromkeys(items[f].net or "" for _, f in touched))
        pads = [i for i in group if items[i].pad is not None]
        if len(nets) > 1:
            involved = [items[i] for i in group] + [items[f] for _, f in touched]
            result.shorts.append(_contact(nets, involved, items[touched[0][0]].anchors[0]))
        elif nets:
            for i in group:
                effective[i] = nets[0]
            if pads:
                result.unassigned.append(
                    _contact(
                        nets, [items[i] for i in group] + [items[f] for _, f in touched], items[pads[0]].anchors[0]
                    )
                )
        elif len({(items[i].owner, items[i].label) for i in pads}) > 1:
            result.unassigned.append(_contact((), [items[i] for i in group], items[pads[0]].anchors[0]))

    result.identity = [net or f"~{islands.find(i)}" for i, net in enumerate(effective)]

    # 2. Direct contact between different nets.
    for i, j in pairs:
        breathe()
        a, b = items[i], items[j]
        if a.net and b.net and a.net != b.net:
            result.shorts.append(_contact((a.net, b.net), [a, b], _contact_point(a, b)))

    # 3. Clusters of each net, and the shortest links that would join them.
    result.fills = fill_board(board)
    result.areas = [Area(f.zone, piece) for f in result.fills.values() for piece in f.pieces]
    places = BoxIndex(item.shape.bbox for item in items) if result.areas else None
    for k, area in enumerate(result.areas):
        if area.zone.net is None or places is None:
            continue
        for i in places.near(area.piece.bbox):
            if (
                effective[i] == area.zone.net
                and area.zone.layer in items[i].layers
                and area.piece.touches(items[i].shape)
            ):
                result.covered.append((i, k))
    joined = _Union(len(items) + len(result.areas))
    for i, k in result.covered:
        joined.join(i, len(items) + k)
    for i, j in pairs:
        if effective[i] is not None and effective[i] == effective[j]:
            joined.join(i, j)
    clusters: dict[str, dict[int, list[int]]] = defaultdict(lambda: defaultdict(list))
    for i, net in enumerate(effective):
        if net is not None:
            clusters[net][joined.find(i)].append(i)
    for net_id, status in result.nets.items():
        breathe()
        groups = clusters.get(net_id, {}).values()
        status.pads = len(
            {items[i].label for g in groups for i in g if items[i].pad is not None and items[i].net == net_id}
        )
        # Copper that reaches no pad is not something the net has to connect to.
        needed = [g for g in groups if any(items[i].pad is not None for i in g)]
        lines = _spanning_lines(net_id, items, needed)
        status.missing = len(lines)
        result.rats += lines
    return result


def _contact(nets: tuple[str, ...], items: list[CopperItem], at: Point) -> Contact:
    return Contact(
        nets,
        tuple(dict.fromkeys(i.owner for i in items)),
        tuple(dict.fromkeys(i.label for i in items if i.pad is not None)),
        at,
    )


def _contact_point(a: CopperItem, b: CopperItem) -> Point:
    """A point near where the two items touch: the overlap of their bounding boxes."""
    p, q = a.shape.bbox, b.shape.bbox
    return ((max(p[0], q[0]) + min(p[2], q[2])) // 2, (max(p[1], q[1]) + min(p[3], q[3])) // 2)


def _spanning_lines(net: str, items: list[CopperItem], groups: list[list[int]]) -> list[RatLine]:
    """Minimum spanning tree between clusters (Prim), measured anchor to anchor."""
    if len(groups) < 2:
        return []
    anchors = [[(p, items[i].owner) for i in g for p in items[i].anchors] for g in groups]
    lines = []
    waiting = set(range(1, len(groups)))
    # For each waiting cluster: distance to the tree, tree anchor, own anchor.
    best = {k: _nearest(anchors[0], anchors[k]) for k in waiting}
    while waiting:
        breathe()
        k = min(waiting, key=lambda n: (best[n][0], n))
        waiting.remove(k)
        _, near, far = best[k]
        lines.append(RatLine(net, near[0], far[0], near[1], far[1]))
        for m in waiting:
            candidate = _nearest(anchors[k], anchors[m])
            if candidate[0] < best[m][0]:
                best[m] = candidate
    return lines


_Anchor = tuple[Point, str]


def _nearest(a: list[_Anchor], b: list[_Anchor]) -> tuple[float, _Anchor, _Anchor]:
    least, found = math.inf, (a[0], b[0])
    for p in a:
        x, y = p[0]
        for q in b:
            at = q[0]
            if (away := math.hypot(x - at[0], y - at[1])) < least:
                least, found = away, (p, q)
    return least, *found
