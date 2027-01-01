"""Helpers for manual routing: corner geometry and short-circuit prevention."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from enum import StrEnum

from .connectivity import CopperItem, copper_items
from .geometry import BoxIndex, Point, Shape, bbox_overlap
from .model import Board, Layer, PadKind

#: Rounding, and arcs drawn as short lines, can make a gap this much too small: half a micrometre.
TOLERANCE = 500


class CornerMode(StrEnum):
    DIAGONAL = "45°"
    RIGHT_ANGLE = "90°"
    FREE = "Any angle"


def corner_path(a: Point, b: Point, mode: CornerMode, swap: bool = False) -> list[Point]:
    """Points from a to b, with one corner when the mode needs it.

    ``swap`` selects the other of the two possible corners.
    """
    dx, dy = b[0] - a[0], b[1] - a[1]
    if (dx, dy) == (0, 0):
        return [a]
    if mode is CornerMode.FREE or dx == 0 or dy == 0 or (mode is CornerMode.DIAGONAL and abs(dx) == abs(dy)):
        return [a, b]
    if mode is CornerMode.RIGHT_ANGLE:
        return [a, (a[0], b[1]) if swap else (b[0], a[1]), b]
    diagonal = min(abs(dx), abs(dy))
    sx, sy = (1 if dx > 0 else -1), (1 if dy > 0 else -1)
    if swap:  # diagonal first
        return [a, (a[0] + sx * diagonal, a[1] + sy * diagonal), b]
    return [a, (b[0] - sx * diagonal, b[1] - sy * diagonal), b]


@dataclass(frozen=True, slots=True)
class Obstacle:
    label: str
    net: str | None
    owner: str


@dataclass(frozen=True, slots=True)
class Crowding:
    """Copper that new copper would come too close to, without touching it."""

    label: str
    gap: float
    needed: int


class ObstacleMap:
    """Finds copper that new copper of a given net would short to."""

    def __init__(self, board: Board) -> None:
        self.items: list[CopperItem] = copper_items(board)
        self.clearance = {net.id: board.net_limits(net.id).clearance or 0 for net in board.nets}
        self.default = board.rules.limits.clearance
        self.hole_clearance = board.rules.limits.hole_clearance
        self.holes = [(p.label, p.shape, p.component_id) for p in board.all_pads() if p.kind is PadKind.HOLE]
        self.partner = {net: pair.other(net) for pair in board.rules.pairs for net in pair.nets}
        self._index = BoxIndex(item.shape.bbox for item in self.items)
        self._farthest = max([self.default, *self.clearance.values()])

    def blocking(
        self, shape: Shape, layers: Collection[Layer], net: str | None, loose: bool = False
    ) -> Obstacle | None:
        """The first foreign copper or mounting hole the shape touches.

        Copper without a net only blocks with ``loose``, and neither does anything when the
        new copper itself has no net yet, except holes.
        """
        box = shape.bbox
        for label, hole, owner in self.holes:
            if bbox_overlap(box, hole.bbox) and shape.distance(hole) <= 0:
                return Obstacle(f"mounting hole {label}", None, owner)
        if net is None:
            return None
        for item in (self.items[k] for k in self._index.near(box)):
            if (
                (loose or item.net is not None)
                and item.net != net
                and not item.layers.isdisjoint(layers)
                and shape.distance(item.shape) <= 0
            ):
                return Obstacle(item.label, item.net, item.owner)
        return None

    def crowding(self, shape: Shape, layers: Collection[Layer], net: str | None) -> Crowding | None:
        """The place where new copper would break a clearance rule worst."""
        own = self.default if net is None else self.clearance.get(net, self.default)
        worst: Crowding | None = None

        def consider(label: str, other: Shape, needed: int) -> None:
            nonlocal worst
            x0, y0, x1, y1 = shape.bbox
            if bbox_overlap((x0 - needed, y0 - needed, x1 + needed, y1 + needed), other.bbox):
                gap = shape.distance(other)
                if 0 < gap < needed - TOLERANCE and (worst is None or gap - needed < worst.gap - worst.needed):
                    worst = Crowding(label, gap, needed)

        for label, hole, _ in self.holes:
            consider(f"mounting hole {label}", hole, self.hole_clearance)
        if net is not None:
            x0, y0, x1, y1 = shape.bbox
            far = self._farthest
            for item in (self.items[k] for k in self._index.near((x0 - far, y0 - far, x1 + far, y1 + far))):
                if item.net != net and not item.layers.isdisjoint(layers):
                    needed = max(own, self.default if item.net is None else self.clearance.get(item.net, self.default))
                    if item.net is not None and self.partner.get(net) == item.net:
                        needed = self.default
                    consider(item.label, item.shape, needed)
        return worst


def path_shapes(points: Iterable[Point], width: int) -> list[Shape]:
    pts = list(points)
    return [Shape((a, b), width // 2) for a, b in zip(pts, pts[1:], strict=False) if a != b]
