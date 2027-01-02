"""Which parts of a board can move to the bottom side, so that the board gets smaller.

Only small surface-mount parts go there. Tall and heavy ones could fall off when
the other side is soldered, connectors and lights belong where people see
them, and hot parts need the air and the copper of the top.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import replace

from .arrange import GAP
from .geometry import bbox_of
from .model import SIDES, Board, Component, PadKind, natural_key
from .noise import Noise
from .ops import OperationError
from .ports import Port
from .units import mm
from .wishes import Wishes

LARGEST = mm(7)  # the longest side of a part that goes to the bottom
PADS = 8  # the most that it may have
FEW = 4  # fewer parts than this are not worth a second side

_SEEN = re.compile(r"LED|LIGHT|PHOTO|LDR|SENSOR|BUTTON|SWITCH|TEST|CRYSTAL|ANTENNA")


def two_sided(board: Board) -> bool:
    """Whether the user has put parts on the bottom already."""
    return any(c.side is not SIDES[0] and c.pad_nets for c in board.components)


def can_go_below(comp: Component) -> bool:
    x0, y0, x1, y1 = comp.footprint.courtyard
    words = f"{comp.value} {comp.footprint.name} {comp.footprint.category}".upper()
    return (
        bool(comp.pad_nets)
        and comp.side is SIDES[0]
        and all(p.kind is PadKind.SMD for p in comp.footprint.pads)
        and len(comp.footprint.pads) <= PADS
        and max(x1 - x0, y1 - y0) <= LARGEST
        and not _SEEN.search(words)
    )


def spread(board: Board, ports: Sequence[Port], wishes: Wishes) -> Board:
    """The same board with small parts on the bottom, until both sides hold about the same.

    Raises :class:`OperationError` when that makes no sense for this board."""
    if two_sided(board):
        raise OperationError("The board has parts on both sides already")
    stay = set(wishes.locked) | set(wishes.heat) | {k for p in ports for k in p.ids}
    stay |= {k for k, n in wishes.noise.items() if n is Noise.NOISY}  # their currents need short ways
    gap = wishes.gap or GAP

    def area(comp: Component) -> float:
        x0, y0, x1, y1 = bbox_of(comp.courtyard())
        return float(x1 - x0 + gap) * (y1 - y0 + gap)

    below = [c for c in board.components if c.id not in stay and can_go_below(c)]
    below.sort(key=lambda c: (area(c), natural_key(c.ref)))
    through = [c for c in board.components if any(p.kind is not PadKind.SMD for p in c.footprint.pads)]
    top, bottom = sum(map(area, board.components)), sum(map(area, through))
    moved: list[Component] = []
    for comp in below:
        if bottom + area(comp) > top - area(comp):
            break
        top, bottom = top - area(comp), bottom + area(comp)
        moved.append(comp)
    if len(moved) < FEW:
        raise OperationError("Too few small surface-mount parts could go to the bottom side")
    made = Board(dict(board.objects))
    made.apply({c.id: replace(c, side=SIDES[1]) for c in moved})
    return made
