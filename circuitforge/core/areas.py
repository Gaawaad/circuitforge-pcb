"""Joins, subtracts and widens areas given as rings of points."""

from __future__ import annotations

from collections.abc import Sequence

import pyclipper as pc

from .geometry import Point, polygon_area
from .zones import ARC, Piece, _combine, _offset, _pieces

Ring = Sequence[Point]


def union(rings: Sequence[Ring], more: Sequence[Ring] = ()) -> list[Ring]:
    return _combine(pc.CT_UNION, [*rings, *more], ())


def minus(rings: Sequence[Ring], away: Sequence[Ring]) -> list[Ring]:
    return _combine(pc.CT_DIFFERENCE, rings, away) if away else list(rings)


def grown(rings: Sequence[Ring], by: int) -> list[Ring]:
    return _offset(rings, by)


def pieces(rings: Sequence[Ring]) -> list[Piece]:
    return _pieces(rings)


def left_turning(ring: Ring) -> Ring:
    """The ring counter-clockwise, so that rings add up instead of cancelling out."""
    return ring if polygon_area(ring) >= 0 else ring[::-1]


def lines(paths: Sequence[Ring], width: int) -> list[Ring]:
    """The area that a round pen of this width covers along the paths."""
    if width <= 0 or not paths:
        return []
    tool = pc.PyclipperOffset(2.0, min(ARC, max(100, width // 50)))
    for path in paths:
        # A path that does not move is a dot.
        tool.AddPath(path if len(path) > 1 else [path[0], path[0]], pc.JT_ROUND, pc.ET_OPENROUND)
    return tool.Execute(width / 2)
