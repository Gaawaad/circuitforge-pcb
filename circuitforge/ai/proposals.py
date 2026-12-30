"""Works out what proposed changes would do, on a copy of the design.

The assistant can only ask for the few edits listed here. The numbers it gives
are checked, the design rules check judges the result, and nothing is applied
until the user has seen both.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass, field, replace

from ..core import ops, sheet_ops
from ..core.checks import Issue
from ..core.connectivity import analyse
from ..core.drc import reach_for, run_drc
from ..core.model import Board, Changes, Component, IntegrityError, natural_key
from ..core.ops import OperationError
from ..core.schematic import Schematic, Symbol
from ..core.sheet_ops import SheetChanges
from ..core.units import mm
from .answers import Change

NARROWEST, WIDEST = mm(0.05), mm(20)


@dataclass(frozen=True, slots=True)
class Step:
    change: Change
    text: str
    problem: str = ""  # why it cannot be done


@dataclass(slots=True)
class Plan:
    steps: list[Step]
    after: Board  # the board as it would be
    board: Changes = field(default_factory=dict)
    sheet: SheetChanges = field(default_factory=dict)
    solved: list[Issue] = field(default_factory=list)
    new: list[Issue] = field(default_factory=list)
    missing: tuple[int, int] = (0, 0)  # connections still to route, before and after

    @property
    def empty(self) -> bool:
        return not self.board and not self.sheet


def plan(
    changes: Iterable[Change],
    board: Board,
    schematic: Schematic,
    follow: bool = True,
    chosen: Collection[int] | None = None,
) -> Plan:
    """Try the changes one after another. ``chosen`` holds the numbers of those to try; the others are only described."""
    copy, sheet = Board(dict(board.objects)), Schematic(dict(schematic.objects))
    steps = []
    for number, change in enumerate(changes):
        text, problem = _describe(change, copy, sheet), ""
        try:
            on_board, on_sheet = _edit(change, copy, sheet, follow)
            if chosen is None or number in chosen:
                copy.apply(on_board)
                sheet.apply(on_sheet)
        except (OperationError, IntegrityError) as exc:
            problem = str(exc)
        steps.append(Step(change, text, problem))
    result = Plan(steps, copy, _difference(board.objects, copy.objects), _difference(schematic.objects, sheet.objects))
    before, after = analyse(board, reach_for(board)), analyse(copy, reach_for(copy))
    was, now = run_drc(board, before).issues, run_drc(copy, after).issues
    old, new = {i.key: i for i in was}, {i.key: i for i in now}
    result.solved = [i for k, i in old.items() if k not in new]
    result.new = [i for k, i in new.items() if k not in old or _worse(i, old[k])]
    result.missing = len(before.rats), len(after.rats)
    return result


def _worse(now: Issue, then: Issue) -> bool:
    return now.measured is not None and then.measured is not None and now.measured < then.measured


def _difference(old: dict, new: dict) -> dict:
    found = {k: v for k, v in new.items() if old.get(k) != v}
    return found | {k: None for k in old if k not in new}


def _part(board: Board, ref: str) -> Component:
    folded = ref.casefold()
    found = next((c for c in board.components if c.ref.casefold() == folded), None)
    if found is None:
        raise OperationError(f"There is no part {ref} on the board")
    return found


def _edit(change: Change, board: Board, sheet: Schematic, follow: bool) -> tuple[Changes, SheetChanges]:
    if change.action == "move_part":
        comp = _part(board, change.target)
        if change.x is None or change.y is None:
            raise OperationError("The new position is missing")
        if max(abs(change.x), abs(change.y)) > 2000:
            raise OperationError("The new position is far outside the board")
        at = (round(change.x * 100) * 10_000, round(change.y * 100) * 10_000)
        box = board.bbox(["outline"]) if board.outline else None
        if box and not (box[0] <= at[0] <= box[2] and box[1] <= at[1] <= box[3]):
            raise OperationError("The new position is outside the board")
        moved = ops.move(board, [comp.id], at[0] - comp.position[0], at[1] - comp.position[1], follow)
        if change.rotation is None:
            return moved, {}
        copy = Board(dict(board.objects))
        copy.apply(moved)
        return moved | _turned(copy, comp.id, change.rotation, follow), {}
    if change.action == "rotate_part":
        if change.rotation is None:
            raise OperationError("The new angle is missing")
        return _turned(board, _part(board, change.target).id, change.rotation, follow), {}
    if change.action == "set_trace_width":
        net = board.net_by_name(change.target)
        if net is None:
            raise OperationError(f"There is no net {change.target} on the board")
        if change.width is None:
            raise OperationError("The new width is missing")
        width = mm(change.width)
        if not NARROWEST <= width <= WIDEST:
            raise OperationError("The new width is not usable")
        traces = [t for t in board.traces if t.net == net.id]
        if not traces:
            raise OperationError(f"{net.name} has no traces yet")
        return {t.id: replace(t, width=width) for t in traces}, {}
    if change.action == "set_value":
        return _value(change, board, sheet)
    raise OperationError(f"“{change.action}” is not something the assistant can do")


def _turned(board: Board, key: str, angle: float, follow: bool) -> Changes:
    comp = board.objects[key]
    assert isinstance(comp, Component)
    turn = (angle - comp.rotation) % 360
    return ops.rotate(board, [key], turn, follow) if turn else {}


def _value(change: Change, board: Board, sheet: Schematic) -> tuple[Changes, SheetChanges]:
    value = " ".join((change.value or "").split())
    if not value or len(value) > 60:
        raise OperationError("The new value is missing or not usable")
    folded = change.target.casefold()
    symbols: list[Symbol] = [s for s in sheet.parts if s.ref.casefold() == folded]
    parts = [c for c in board.components if c.ref.casefold() == folded]
    if not symbols and not parts:
        raise OperationError(f"There is no part {change.target}")
    on_sheet: SheetChanges = {}
    for symbol in symbols:
        on_sheet |= sheet_ops.set_value(sheet, symbol.id, value)
    return {c.id: replace(c, value=value) for c in parts}, on_sheet


def _describe(change: Change, board: Board, sheet: Schematic) -> str:
    target = change.target
    comp = next((c for c in board.components if c.ref.casefold() == target.casefold()), None)
    if change.action == "move_part" and change.x is not None and change.y is not None:
        start = f" from {comp.position[0] / 1e6:.2f}, {comp.position[1] / 1e6:.2f}" if comp else ""
        turn = f", turned to {change.rotation:g}°" if change.rotation is not None else ""
        return f"Move {target}{start} to {change.x:.2f}, {change.y:.2f} mm{turn}"
    if change.action == "rotate_part" and change.rotation is not None:
        return f"Turn {target}{f' from {comp.rotation:g}°' if comp else ''} to {change.rotation:g}°"
    if change.action == "set_trace_width" and change.width is not None:
        net = board.net_by_name(target)
        widths = sorted({t.width for t in board.traces if net and t.net == net.id})
        start = f" from {' and '.join(f'{w / 1e6:g}' for w in widths[:3])}" if widths else ""
        return f"Make the traces of {target}{start} to {change.width:g} mm wide"
    if change.action == "set_value":
        old = next((s.value for s in sheet.parts if s.ref.casefold() == target.casefold()), comp.value if comp else "")
        return f"Change the value of {target} from {old or 'nothing'} to {change.value or 'nothing'}"
    return f"{change.action} {target}"


def moved_parts(old: Board, new: Board) -> list[str]:
    """References of the parts that a plan changes."""
    before = {c.id: c for c in old.components}
    return sorted((c.ref for c in new.components if before.get(c.id) != c), key=natural_key)
