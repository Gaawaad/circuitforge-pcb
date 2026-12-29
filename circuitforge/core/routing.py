"""Helpers for manual routing: corner geometry and short-circuit prevention."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from enum import StrEnum

from .connectivity import CopperItem, copper_items
from .geometry import Point, Shape, bbox_overlap
from .model import Board, Layer, PadKind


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


class ObstacleMap:
    """Finds copper that new copper of a given net would short to."""

    def __init__(self, board: Board) -> None:
        self.items: list[CopperItem] = copper_items(board)
        self.holes = [(p.label, p.shape, p.component_id) for p in board.all_pads() if p.kind is PadKind.HOLE]

    def blocking(self, shape: Shape, layers: Collection[Layer], net: str | None) -> Obstacle | None:
        """The first foreign copper or mounting hole the shape touches.

        Copper without a net never blocks, and neither does anything when the
        new copper itself has no net yet, except holes.
        """
        box = shape.bbox
        for label, hole, owner in self.holes:
            if bbox_overlap(box, hole.bbox) and shape.distance(hole) <= 0:
                return Obstacle(f"mounting hole {label}", None, owner)
        if net is None:
            return None
        for item in self.items:
            if (
                item.net is not None
                and item.net != net
                and bbox_overlap(box, item.shape.bbox)
                and not item.layers.isdisjoint(layers)
                and shape.distance(item.shape) <= 0
            ):
                return Obstacle(item.label, item.net, item.owner)
        return None


def path_shapes(points: Iterable[Point], width: int) -> list[Shape]:
    pts = list(points)
    return [Shape((a, b), width // 2) for a, b in zip(pts, pts[1:], strict=False) if a != b]
