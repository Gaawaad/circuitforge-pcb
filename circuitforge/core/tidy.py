"""Draws existing traces again where that makes them shorter or simpler, or their angles better.

One net after another is taken off a copy of the board and routed anew. The
new route is only kept when it is better by numbers and no rule check gets
worse, so the result is never worse than what was there.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection
from dataclasses import dataclass, field

from .arrange import difference, traces_length
from .autoroute import route_again, without_copper
from .checks import Severity
from .corners import poor_angles
from .effects import check_board, compare_boards
from .model import Board, Changes, natural_key
from .ops import OperationError
from .units import mm

VIA = mm(5)  # a via counts like this much trace
PIECE = mm(0.4)  # and a piece of trace like this, which prefers straight lines
ANGLE = mm(1)  # an odd angle or a sharp corner


@dataclass(slots=True)
class Tidied:
    changes: Changes = field(default_factory=dict)
    nets: list[str] = field(default_factory=list)  # names
    length: tuple[float, float] = (0.0, 0.0)
    vias: tuple[int, int] = (0, 0)
    angles: tuple[int, int] = (0, 0)  # odd angles and sharp corners

    @property
    def text(self) -> str:
        names = ", ".join(self.nets[:6]) + (f" and {len(self.nets) - 6} more" if len(self.nets) > 6 else "")
        before, after = self.length
        text = f"Draw {names} again: {after / 1e6:.0f} mm of traces instead of {before / 1e6:.0f} mm"
        if self.vias[0] != self.vias[1]:
            text += f", {self.vias[1]} instead of {self.vias[0]} vias"
        if self.angles[1] < self.angles[0]:
            text += f", {self.angles[1] or 'none'} instead of {self.angles[0]} at odd angles or with sharp corners"
        return text


def _cost(board: Board, net: str) -> float:
    pieces = [t for t in board.traces if t.net == net]
    copper = traces_length(board, net) + PIECE * len(pieces) + VIA * sum(v.net == net for v in board.vias)
    return copper + ANGLE * poor_angles(board, net)


def tidy(
    board: Board,
    nets: Collection[str] | None = None,
    seconds: float = 45.0,
    wanted: Callable[[], bool] = lambda: True,
) -> Tidied:
    """Improve the traces of ``nets``, or of all. ``board`` is left alone.

    Raises :class:`OperationError` when nothing gets better."""
    stop = time.monotonic() + seconds
    drawn = {t.net for t in board.traces if t.net}
    # Drawn again one by one, the traces of a differential pair would part.
    paired = {n for p in board.rules.pairs for n in p.nets}
    if nets is not None and drawn & set(nets) and not (drawn & set(nets)) - paired:
        raise OperationError("The traces of differential pairs stay as they are, so that they remain side by side")
    drawn -= paired
    if not (drawn if nets is None else drawn & set(nets)):
        raise OperationError("There are no traces to tidy")
    names = {n.id: n.name for n in board.nets}
    copy = Board(dict(board.objects))
    now = check_board(copy)
    done: set[str] = set()
    for _ in range(2):  # a second round can use the room that the first one made
        better = False
        order = sorted(
            (n for n in (drawn if nets is None else drawn & set(nets)) if n in names),
            key=lambda n: (-_cost(copy, n), natural_key(names[n])),
        )
        for net in order:
            left = stop - time.monotonic()
            if left <= 0 or not wanted():
                break
            open_before = sum(r.net == net for r in now.conn.rats)
            bare = without_copper(copy, {net})
            routed = route_again(bare, copy, {net}, min(left, 8.0), narrower=False)
            if sum(routed.failed.values()) > open_before:
                continue
            bare.apply(routed.changes)
            # A way in steps of 45° is up to 8 % longer than a direct one.
            straighter = poor_angles(bare, net) < poor_angles(copy, net)
            if _cost(bare, net) > (1.09 if straighter else 0.97) * _cost(copy, net) - 1:
                continue
            checked = check_board(bare)
            effect = compare_boards(now, checked)
            if effect.missing[1] > effect.missing[0] or any(i.severity is not Severity.INFO for i in effect.new):
                continue
            copy, now, better = bare, checked, True
            done.add(net)
        if not better:
            break
    if not done:
        raise OperationError("No better way was found. The traces are already tidy")
    return Tidied(
        difference(board, copy),
        sorted((names[n] for n in done), key=natural_key),
        (traces_length(board), traces_length(copy)),
        (len(board.vias), len(copy.vias)),
        (poor_angles(board), poor_angles(copy)),
    )
