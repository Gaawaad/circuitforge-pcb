"""Which parts bump into each other, stick out, or are too tall."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass

from .geometry import Point, bbox_of, convex_overlap, edges, near_pairs, point_in_polygon, segment_distance
from .model import Board, Component, Layer, PadKind
from .output_settings import OutputSettings
from .solids import Extent, extent_of, solids_for

#: How far cut leads usually stick out on the other side.
PIN_LENGTH = 1.5


@dataclass(frozen=True, slots=True)
class Body:
    """The room a part takes on its side of the board."""

    comp: Component
    corners: tuple[Point, ...]
    bottom: float  # millimetres above the surface it is mounted on
    top: float


def extent(output: OutputSettings, comp: Component) -> Extent | None:
    """The size of a part, from its model file or its simple body. None when it is not known."""
    model = output.model(comp.footprint.name) or comp.footprint.model
    if model:
        return model.extent
    solids = solids_for(comp.footprint)
    return extent_of(solids) if solids else None


def body(output: OutputSettings, comp: Component) -> Body | None:
    size = extent(output, comp)
    if size is None:
        return None
    x0, y0, z0, x1, y1, z1 = size
    corners = tuple(
        comp.to_board((round(x * 1e6), round(y * 1e6))) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
    )
    return Body(comp, corners, max(z0, 0.0), z1)


def bodies(board: Board) -> list[Body]:
    return [b for c in board.components if (b := body(board.output, c))]


def collisions(found: list[Body]) -> Iterator[tuple[Body, Body, float]]:
    """Bodies that share space on the same side, and how deep they reach into each other (nm)."""
    for i, j in near_pairs([bbox_of(b.corners) for b in found]):
        a, b = found[i], found[j]
        if a.comp.side is b.comp.side and min(a.top, b.top) > max(a.bottom, b.bottom):
            depth = convex_overlap(a.corners, b.corners)
            if depth > 1000:
                yield a, b, depth


def pin_conflicts(board: Board, found: list[Body]) -> Iterator[tuple[Component, str, Point, Body]]:
    """Leads that come out of the board where a part sits on the other side."""
    pins = [
        (comp, pad)
        for comp in board.components
        for pad in board.pads(comp)
        if pad.kind is PadKind.THROUGH and solids_for(comp.footprint) != ()
    ]
    boxes = [bbox_of(b.corners) for b in found]
    for comp, pad in pins:
        x, y = pad.center
        for other, (x0, y0, x1, y1) in zip(found, boxes, strict=True):
            if (
                other.comp.side is not comp.side
                and x0 <= x <= x1
                and y0 <= y <= y1
                and other.bottom < PIN_LENGTH
                and point_in_polygon(pad.center, other.corners)
            ):
                yield comp, pad.label, pad.center, other


def overhang(board: Board, found: list[Body]) -> Iterator[Body]:
    """Parts that reach past the edge of the board, as connectors often do on purpose."""
    outline = board.outline
    if outline is None:
        return
    sides = list(edges(outline.points))
    for b in found:
        if not all(point_in_polygon(p.center, outline.points) for p in board.pads(b.comp)):
            continue  # a mistake with a rule of its own
        inside = all(point_in_polygon(c, outline.points) for c in b.corners)
        crossed = any(segment_distance(p, q, a, c) == 0 for p, q in edges(b.corners) for a, c in sides)
        if not inside or crossed:
            yield b


def too_tall(board: Board, found: list[Body]) -> Iterator[tuple[Body, int]]:
    limits = {Layer.TOP: board.output.max_height_top, Layer.BOTTOM: board.output.max_height_bottom}
    for b in found:
        limit = limits[b.comp.side]
        if limit and b.top * 1e6 > limit:
            yield b, limit


def without_shape(board: Board) -> list[Component]:
    """Parts whose size is unknown, so that they are not checked."""
    return [c for c in board.components if solids_for(c.footprint) != () and extent(board.output, c) is None]
