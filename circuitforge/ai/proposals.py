"""Works out what proposed changes would do, on a copy of the design.

The assistant can only ask for the edits listed here. What it gives is checked,
the rule checks judge the result, and nothing is applied until the user has
seen both.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Collection, Iterable
from dataclasses import dataclass, field, replace

from ..core import ops, sheet_edits, sheet_ops
from ..core.arrange import arrange
from ..core.autoroute import route_missing
from ..core.checks import Issue, Severity
from ..core.effects import Effect, check_board, compare_boards, compare_sheets
from ..core.library import footprint_library
from ..core.matching import match_group, match_pair
from ..core.model import Board, Changes, Component, IntegrityError, Layer, natural_key
from ..core.ops import OperationError
from ..core.placements import Kind, placement_of
from ..core.repairs import Repair, repair, repair_all, route_nets, update_board
from ..core.rule_ops import add_length_group
from ..core.schematic import Schematic, Symbol
from ..core.sheet_ops import SheetChanges
from ..core.tidy import tidy
from .answers import Change
from .edits import EDITS, Edit, find_comp, find_net, layer_in, layer_text

BUILDS_ON = "It builds on a change that is not chosen"
PLANS = (Kind.FLOW, Kind.POWER, Kind.ONE_SIDE, Kind.SHORT)
EVERYTHING = ("", "*", "all", "everything", "all nets", "all problems")


@dataclass(frozen=True, slots=True)
class Step:
    change: Change
    text: str
    problem: str = ""  # why it cannot be done


#: What each step does, by its number and the numbers of the steps made before it.
Cache = dict[tuple[int, frozenset[int]], tuple[Edit | None, Step]]


@dataclass(slots=True)
class Plan:
    steps: list[Step]
    after: Board  # the board as it would be
    sheet_after: Schematic
    board: Changes = field(default_factory=dict)
    sheet: SheetChanges = field(default_factory=dict)
    effect: Effect = field(default_factory=Effect)
    routed: int = 0  # new connections of the schematic that were also routed

    @property
    def empty(self) -> bool:
        return not self.board and not self.sheet

    @property
    def solved(self) -> list[Issue]:
        return self.effect.solved

    @property
    def new(self) -> list[Issue]:
        return self.effect.new

    @property
    def missing(self) -> tuple[int, int]:
        return self.effect.missing


def plan(
    changes: Iterable[Change],
    board: Board,
    schematic: Schematic,
    follow: bool = True,
    chosen: Collection[int] | None = None,
    linked: bool = False,
    cache: Cache | None = None,
    seconds: float = 40.0,
    wanted: Callable[[], bool] = lambda: True,
) -> Plan:
    """Try the changes one after another.

    ``chosen`` holds the numbers of those to try; the others are only described.
    With ``linked``, changes of the schematic also reach the board. A ``cache``
    saves the work of steps that were tried before in the same situation.
    """
    copy, sheet = Board(dict(board.objects)), Schematic(dict(schematic.objects))
    cache = {} if cache is None else cache
    steps: list[Step] = []
    made: set[int] = set()
    for number, change in enumerate(changes):
        use = chosen is None or number in chosen
        found = cache.get((number, frozenset(made)))
        if found is None:
            known = next((v for (n, _), v in cache.items() if n == number), None)
            if not use:
                found = known
            elif known and known[0] and known[0].before is not None:  # worked out once, which can take long
                found = known if known[0].fits(copy, sheet) else (None, replace(known[1], problem=BUILDS_ON))
        if found is None:
            found = _try(change, copy, sheet, follow, linked, seconds, wanted)
            cache[number, frozenset(made)] = found
        edit, step = found
        steps.append(step)
        if use and edit is not None:
            try:
                copy.apply(edit.board)
                sheet.apply(edit.sheet)
            except IntegrityError:  # only possible for an edit that was made for other steps before it
                steps[-1] = replace(step, problem=BUILDS_ON)
                continue
            made.add(number)
    result = Plan(steps, copy, sheet)
    before, after = check_board(board), check_board(copy)
    result.sheet = _difference(schematic.objects, sheet.objects)
    if result.sheet and linked:  # what is new in the schematic should not be left for the user to route
        was, now = (Counter(r.net for r in c.conn.rats) for c in (before, after))
        if nets := {n for n, count in now.items() if count > was[n]}:
            found_ways = route_missing(copy, nets, seconds / 2)
            copy.apply(found_ways.changes)
            result.routed, after = found_ways.done, check_board(copy)
    result.board = _difference(board.objects, copy.objects)
    result.effect = compare_boards(before, after)
    if result.sheet:
        result.effect = compare_sheets(schematic, sheet, board).plus(result.effect)
    return result


def _try(
    change: Change,
    board: Board,
    sheet: Schematic,
    follow: bool,
    linked: bool,
    seconds: float,
    wanted: Callable[[], bool],
) -> tuple[Edit | None, Step]:
    text = _describe(change, board, sheet)
    try:
        if change.action == "fix_problem":
            edit = _repaired(change, board, sheet, linked, seconds, wanted)
        elif change.action == "route_net":
            edit = _routed(change, board, seconds)
        elif change.action == "arrange_parts":
            edit = _arranged(change, board, sheet, seconds, wanted)
        elif change.action == "tidy_traces":
            edit = _tidied(change, board, seconds, wanted)
        elif change.action == "match_lengths":
            edit = _matched(change, board, wanted)
        elif change.action in _WITHOUT_SHEET and not _in_schematic(change.target, sheet, board):
            edit = _WITHOUT_SHEET[change.action](change, board)
        elif change.action in _ON_SHEET:
            edit = _ON_SHEET[change.action](change, sheet)
        elif change.action in EDITS:
            edit = EDITS[change.action](change, board, sheet, follow)
        elif change.action in _ON_BOARD:
            edit = _ON_BOARD[change.action](change, board, follow)
        elif change.action == "set_value":
            edit = _value(change, board, sheet)
        else:
            raise OperationError(f"“{change.action}” is not something the assistant can do")
        after = Schematic(dict(sheet.objects))
        after.apply(edit.sheet)
        trial = Board(dict(board.objects))
        trial.apply(edit.board)
        if edit.sheet and linked and board.components:
            edit.board = edit.board | update_board(trial, after)
    except (OperationError, IntegrityError) as exc:
        return None, Step(change, text, str(exc))
    return edit, Step(change, edit.text or text)


def shortcomings(result: Plan) -> str:
    """What is wrong with a plan, in words for the model. Empty when there is nothing to improve."""
    rows = [f"- {s.change.action} {s.change.target}: {s.problem}" for s in result.steps if s.problem]
    errors = [i for i in result.new if i.severity is Severity.ERROR]
    rows += [f"- causes a new error: {i.text}" for i in errors[:6]]
    return "\n".join(rows)


def from_repairs(done: Iterable[Repair], board: Board, sheet: Schematic) -> tuple[list[Change], Cache]:
    """Repairs that were already worked out for a design, in the form that the preview takes."""
    changes: list[Change] = []
    cache: Cache = {}
    on_board: dict[str, object] = dict(board.objects)
    on_sheet: dict[str, object] = dict(sheet.objects)
    for number, step in enumerate(done):
        action = "fix_problem" if step.issue or step.issues else "route_net"
        reason = f"Solves: {step.issue.text}" if step.issue else ""
        if step.issues:
            reason = f"Solves {len(step.issues)} reported problems"
        change = Change(action, "" if step.issue or step.issues else "all", reason, issue=step.issue)
        changes.append(change)
        before = {k: on_board.get(k) for k in step.board} | {k: on_sheet.get(k) for k in step.sheet}
        cache[number, frozenset(range(number))] = (
            Edit(step.board, step.sheet, before=before),
            Step(change, step.text),
        )
        on_board.update(step.board)
        on_sheet.update(step.sheet)
    return changes, cache


def _difference(old: dict, new: dict) -> dict:
    found = {k: v for k, v in new.items() if old.get(k) != v}
    return found | {k: None for k in old if k not in new}


# -- repairs and routing -------------------------------------------------------


def _repaired(
    change: Change, board: Board, sheet: Schematic, linked: bool, seconds: float, wanted: Callable[[], bool]
) -> Edit:
    if change.issue is None:
        if change.target.casefold() not in EVERYTHING:
            raise OperationError(f"There is no reported problem {change.target}")
        every = repair_all(board, sheet, seconds, wanted, linked=linked)
        if not every.done:
            raise OperationError("The program has no repair for the reported problems")
        text = "; ".join(r.text for r in every.done)
        return Edit(
            _difference(board.objects, every.board.objects), _difference(sheet.objects, every.sheet.objects), text
        )
    found = repair(change.issue, board, sheet, min(seconds, 15.0))
    if found is None:
        raise OperationError("It is solved by an earlier change, or the program has no safe repair for it")
    return Edit(found.board, found.sheet, found.text)


def _routed(change: Change, board: Board, seconds: float) -> Edit:
    name = change.target or change.net or ""
    if name.casefold() in EVERYTHING:
        nets = {n.id for n in board.nets}
    elif net := find_net(board, name):
        nets = {net}
    else:
        raise OperationError(f"There is no net {name} on the board")
    found = route_nets(board, nets, seconds)
    return Edit(found.board, {}, found.text)


def _arranged(change: Change, board: Board, sheet: Schematic, seconds: float, wanted: Callable[[], bool]) -> Edit:
    only = None
    if change.target.casefold() not in EVERYTHING:
        only = {find_comp(board, ref).id for ref in change.target.replace(",", " ").split()}
    plan_name = (change.value or "").strip().casefold()
    if only is None and plan_name in PLANS:
        placed = placement_of(board, sheet, Kind(plan_name), wanted)
        return Edit(placed.changes, {}, placed.text)
    found = arrange(board, sheet, only, seconds, wanted)
    return Edit(found.changes, {}, found.text)


def _tidied(change: Change, board: Board, seconds: float, wanted: Callable[[], bool]) -> Edit:
    nets = None
    if change.target.casefold() not in EVERYTHING:
        net = find_net(board, change.target)
        if net is None:
            raise OperationError(f"There is no net {change.target} on the board")
        nets = {net}
    found = tidy(board, nets, seconds, wanted)
    return Edit(found.changes, {}, found.text)


def _matched(change: Change, board: Board, wanted: Callable[[], bool]) -> Edit:
    groups, target = board.rules.length_groups, change.target.strip()
    if group := next((g for g in groups if g.name.casefold() == target.casefold()), None):
        found = match_group(board, group, wanted)
        return Edit(found.changes, {}, found.text)
    # "pair USB" is always the pair, and "USB" as well when no group has that name.
    wanted_name = target.casefold()
    if pair := next(
        (p for p in board.rules.pairs if wanted_name in (f"pair {p.name}".casefold(), p.name.casefold())), None
    ):
        found = match_pair(board, pair)
        return Edit(found.changes, {}, found.text)
    if target.casefold() in EVERYTHING:
        if not groups:
            raise OperationError("There are no length groups yet")
        return _all_matched(board, wanted)
    nets = []
    for name in target.replace(",", " ").split():
        net = find_net(board, name)
        if net is None:
            raise OperationError(f"There is no length group and no net {name} on the board")
        nets.append(net)
    key, changes = add_length_group(board, nets, change.value or "")
    copy = Board(dict(board.objects))
    copy.apply(changes)
    group = copy.rules.length_group(key)
    assert group
    found = match_group(copy, group, wanted)
    return Edit(changes | found.changes, {}, found.text)


def _all_matched(board: Board, wanted: Callable[[], bool]) -> Edit:
    copy, texts, problems = Board(dict(board.objects)), [], []
    for group in board.rules.length_groups:
        try:
            found = match_group(copy, group, wanted)
        except OperationError as exc:
            problems.append(str(exc))
            continue
        copy.apply(found.changes)
        texts.append(f"{group.name}: {found.text}")
    if not texts:
        raise OperationError(". ".join(problems))
    return Edit(_difference(board.objects, copy.objects), {}, ". ".join(texts))


# -- edits of the board --------------------------------------------------------


def _move(change: Change, board: Board, follow: bool) -> Edit:
    comp = find_comp(board, change.target)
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
        return Edit(moved)
    copy = Board(dict(board.objects))
    copy.apply(moved)
    return Edit(moved | _turned(copy, comp.id, change.rotation, follow))


def _rotate(change: Change, board: Board, follow: bool) -> Edit:
    if change.rotation is None:
        raise OperationError("The new angle is missing")
    return Edit(_turned(board, find_comp(board, change.target).id, change.rotation, follow))


def _turned(board: Board, key: str, angle: float, follow: bool) -> Changes:
    comp = board.objects[key]
    assert isinstance(comp, Component)
    turn = (angle - comp.rotation) % 360
    return ops.rotate(board, [key], turn, follow) if turn else {}


def _flip(change: Change, board: Board, _follow: bool) -> Edit:
    return Edit(ops.flip(board, [find_comp(board, change.target).id]))


_ON_BOARD: dict[str, Callable[[Change, Board, bool], Edit]] = {
    "move_part": _move,
    "rotate_part": _rotate,
    "flip_part": _flip,
}


# -- edits of the schematic ----------------------------------------------------


def _add(change: Change, sheet: Schematic) -> Edit:
    pairs = []
    for text in change.connections:
        pin, sep, net = text.partition("=")
        if not sep or not net.strip():
            raise OperationError(f"“{text}” does not say which pin goes to which net")
        pairs.append((pin.strip().rpartition(".")[2], net.strip()))
    near = change.target if change.target.casefold() not in ("", "new") else None
    part, changes = sheet_edits.add_part(sheet, change.symbol or "", change.value or "", pairs, near)
    joined = ", ".join(f"{pin} to {net}" for pin, net in pairs)
    value = f" {part.value}" if part.value else ""
    text = f"Add {part.ref}, a {part.symbol.name}{value}" + (f", with pin {joined}" if joined else "")
    return Edit({}, changes, text)


def _connect(change: Change, sheet: Schematic) -> Edit:
    if not change.net:
        raise OperationError("The net is missing")
    return Edit({}, sheet_edits.connect_pin(sheet, change.target, change.net))


def _footprint(change: Change, sheet: Schematic) -> Edit:
    folded = (change.value or "").strip().casefold()
    name = next((n for n in footprint_library() if n.casefold() == folded), None)
    if name is None:
        raise OperationError(f"Footprint {change.value or '(missing)'} is not in the library")
    return Edit({}, sheet_ops.set_footprint(sheet, [sheet_edits.find_part(sheet, change.target).id], name))


_ON_SHEET: dict[str, Callable[[Change, Schematic], Edit]] = {
    "add_part": _add,
    "connect_pin": _connect,
    "disconnect_pin": lambda c, s: Edit({}, sheet_edits.disconnect_pin(s, c.target)),
    "mark_unused": lambda c, s: Edit({}, sheet_edits.mark_unused(s, c.target)),
    "remove_part": lambda c, s: Edit({}, sheet_edits.remove_part(s, c.target)),
    "set_footprint": _footprint,
}


# -- the same for parts that are only on the board, as in a project without a schematic --


def _in_schematic(target: str, sheet: Schematic, board: Board) -> bool:
    """False only for a part, or the pin of one, that the board has and the schematic has not."""
    names = {target.casefold(), target.casefold().rpartition(".")[0]}
    return any(s.ref.casefold() in names for s in sheet.parts) or not any(
        c.ref.casefold() in names for c in board.components
    )


def _pad(board: Board, pin: str) -> tuple[Component, str]:
    ref, _, number = pin.strip().rpartition(".")
    comp = find_comp(board, ref)
    if number not in comp.footprint.pad_numbers:
        raise OperationError(f"{comp.ref} has no pin {number}")
    return comp, number


def _connect_pad(change: Change, board: Board) -> Edit:
    comp, number = _pad(board, change.target)
    name = (change.net or "").strip()
    if not name:
        raise OperationError("The net is missing")
    if now := comp.net_of(number):
        raise OperationError(f"{comp.ref}.{number} is already connected to {board.net_name(now)}. Disconnect it first")
    if net := find_net(board, name):
        return Edit(ops.assign_pads(board, [(comp.id, number)], net))
    if "." in name:
        other, pad = _pad(board, name)
        return Edit(ops.connect_pads(board, (comp.id, number), (other.id, pad))[1])
    net, made = ops.create_net(board, name)
    return Edit(made | ops.assign_pads(board, [(comp.id, number)], net))


def _disconnect_pad(change: Change, board: Board) -> Edit:
    comp, number = _pad(board, change.target)
    if not comp.net_of(number):
        raise OperationError(f"{comp.ref}.{number} is not connected")
    return Edit(ops.assign_pads(board, [(comp.id, number)], None))


_WITHOUT_SHEET: dict[str, Callable[[Change, Board], Edit]] = {
    "connect_pin": _connect_pad,
    "disconnect_pin": _disconnect_pad,
    "remove_part": lambda c, b: Edit(ops.delete(b, [find_comp(b, c.target).id])),
}


def _value(change: Change, board: Board, sheet: Schematic) -> Edit:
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
    return Edit({c.id: replace(c, value=value) for c in parts}, on_sheet)


# -- words ---------------------------------------------------------------------


def _zone_layer(change: Change, board: Board) -> str:
    try:
        return layer_text(layer_in(change.value, board) or Layer.BOTTOM, board)
    except OperationError:  # the step says what is wrong with it
        return f"{change.value} layer"


def _describe(change: Change, board: Board, sheet: Schematic) -> str:
    target = change.target
    comp = next((c for c in board.components if c.ref.casefold() == target.casefold()), None)
    match change.action:
        case "move_part" if change.x is not None and change.y is not None:
            start = f" from {comp.position[0] / 1e6:.2f}, {comp.position[1] / 1e6:.2f}" if comp else ""
            turn = f", turned to {change.rotation:g}°" if change.rotation is not None else ""
            return f"Move {target}{start} to {change.x:.2f}, {change.y:.2f} mm{turn}"
        case "rotate_part" if change.rotation is not None:
            return f"Turn {target}{f' from {comp.rotation:g}°' if comp else ''} to {change.rotation:g}°"
        case "flip_part":
            return f"Put {target} on the other side of the board"
        case "set_trace_width" if change.width is not None:
            net = board.net_by_name(target)
            widths = sorted({t.width for t in board.traces if net and t.net == net.id})
            start = f" from {' and '.join(f'{w / 1e6:g}' for w in widths[:3])}" if widths else ""
            return f"Make the traces of {target}{start} to {change.width:g} mm wide"
        case "add_zone":
            where = _zone_layer(change, board)
            if change.points:
                return f"Add a zone of {target} with {len(change.points)} corners on the {where}"
            return f"Fill the {where} with a zone of {target}"
        case "set_value" | "set_footprint":
            symbol = next((s for s in sheet.parts if s.ref.casefold() == target.casefold()), None)
            if change.action == "set_footprint":
                old = symbol.footprint if symbol else None
                return f"Change the footprint of {target} from {old or 'none'} to {change.value or 'none'}"
            old = symbol.value if symbol else comp.value if comp else ""
            return f"Change the value of {target} from {old or 'nothing'} to {change.value or 'nothing'}"
        case "connect_pin":
            return f"Connect {target} to {change.net or 'nothing'}"
        case "disconnect_pin":
            return f"Disconnect {target}"
        case "mark_unused":
            return f"Mark {target} as unused"
        case "remove_part":
            return f"Remove {target}"
        case "add_part":
            return f"Add a {change.symbol or 'part'} {change.value or ''}".rstrip()
        case "route_net":
            return f"Route {target or 'the missing connections'}"
        case "fix_problem":
            return f"Repair: {change.issue.text}" if change.issue else "Repair the reported problems"
    return f"{change.action.replace('_', ' ').capitalize()} {target}".rstrip()


def moved_parts(old: Board, new: Board) -> list[str]:
    """References of the parts that a plan changes."""
    before = {c.id: c for c in old.components}
    return sorted((c.ref for c in new.components if before.get(c.id) != c), key=natural_key)


def changed_zones(old: Board, new: Board) -> set[str]:
    """Ids of the zones that a plan adds, changes or removes."""
    before, after = ({z.id: z for z in b.zones} for b in (old, new))
    return {k for k in before | after if before.get(k) != after.get(k)}
