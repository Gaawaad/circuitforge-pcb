"""Repairs for problems that the rule checks report.

Nothing here guesses what a circuit is for. Every repair is tried on a copy, the
check runs again, and only a repair that removes the problem without causing
another one is offered. What needs a decision by an engineer has no repair.
"""

from __future__ import annotations

import math
import time
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping
from dataclasses import dataclass, field, replace
from difflib import get_close_matches

from . import autoroute, ops, sheet_ops
from .autoroute import route_missing, via_sizes
from .checks import Issue, Severity
from .connectivity import copper_items
from .drc import trace_ends
from .drc_rules import RULES as BOARD_RULES
from .edge import problem_of
from .effects import Checked, Effect, check_board, check_sheet, compare_boards, compare_sheets
from .geometry import Point, Shape, bbox_of, bbox_overlap, dist
from .library import footprint_library
from .matching import match_net, match_pair
from .model import (
    Board,
    Changes,
    Component,
    IntegrityError,
    Islands,
    LabelPlace,
    Outline,
    PadConnection,
    PadKind,
    SilkText,
    Trace,
    Via,
    Zone,
    short_text,
)
from .netlist import PinRef, build_netlist
from .ops import OperationError
from .pacing import Cancelled, finished
from .placing import find_spot, neighbourhood, place_new_parts
from .rules import Limits
from .schematic import Label, PinType, Schematic, Symbol, sheet_of
from .sheet_edits import GROUNDS, connect_pin, is_connected, mark_unused, supplies
from .sheet_ops import SheetChanges
from .sync import plan_board_update
from .units import mm
from .widths import usual_width

MARGIN = mm(5)
REROUTE = "Route a piece of "

Edit = tuple[Changes, SheetChanges]
Way = tuple[str, Callable[[], Edit]]


@dataclass(slots=True)
class Piece:
    """A part of a repair that also makes sense without the other parts."""

    changes: Changes
    count: int = 1  # how many things it repairs


@dataclass(slots=True)
class Repair:
    text: str
    board: Changes = field(default_factory=dict)
    sheet: SheetChanges = field(default_factory=dict)
    effect: Effect = field(default_factory=Effect)
    issue: Issue | None = None  # None where many are solved together
    issues: list[Issue] = field(default_factory=list)  # those that are solved together, except for connections
    pieces: list[Piece] = field(default_factory=list)  # of ``board``; empty when it cannot be divided
    wording: str = ""  # the text for another number of things, with {count} in it
    after: Checked | None = field(default=None, repr=False)  # the board with the repair, where it is known


@dataclass(slots=True)
class Repairs:
    done: list[Repair]
    board: Board  # with everything done
    sheet: Schematic
    left: list[Issue]  # errors and warnings that need a person
    unfinished: bool = False  # time was up, so another run may do more
    start: list[Issue] = field(default_factory=list)  # errors and warnings before the first repair
    why: dict[str, str] = field(default_factory=dict)  # key of an issue without a repair -> the reason


@dataclass(frozen=True, slots=True)
class Progress:
    """How far a run is, about the issues that were reported at its start."""

    text: str  # what it is working on
    start: tuple[Issue, ...]
    working: frozenset[str] = frozenset()  # keys of issues
    solved: frozenset[str] = frozenset()  # a repair was found; the design itself is still as it was
    left: Mapping[str, str] = field(default_factory=dict)  # key -> why there is no repair


Tell = Callable[[Progress], None]

DECIDE = "There is no automatic repair for this. It needs a decision from you."
FAILED = "Every repair that was tried would cause another problem or does not solve this one."
NO_WAY = "No way was found for this connection. Move parts or other traces to make room."
TIME_UP = "The time for this was up before a repair was found."


def repair(
    issue: Issue,
    board: Board,
    sheet: Schematic,
    seconds: float = 15.0,
    now: Checked | None = None,
    why: dict[str, str] | None = None,
) -> Repair | None:
    """The best repair for one problem, or None. Then ``why`` gets the reason."""
    stop = time.monotonic() + seconds
    if (issue.code in _SHEET and issue.code not in BOARD_RULES) or not _is_on_board(issue, board, sheet):
        return _best(issue, _sheet_ways(issue, sheet), board, sheet, None, stop, why)
    now = now or check_board(board)
    return _best(issue, _board_ways(issue, board, now, stop), board, sheet, now, stop, why)


def _is_on_board(issue: Issue, board: Board, sheet: Schematic) -> bool:
    if issue.code not in BOARD_RULES:
        return False
    return issue.code not in _SHEET or not any(k in sheet.objects for k in issue.objects)


def update_board(board: Board, sheet: Schematic) -> Changes:
    """Bring changes of the schematic to the board, with new parts next to what they connect to."""
    plan = plan_board_update(sheet, board, skip_problems=True)
    if not plan.changes:
        return {}
    return plan.changes | place_new_parts(applied(board, plan.changes), plan.added)


def repair_all(
    board: Board,
    sheet: Schematic,
    seconds: float = math.inf,
    wanted: Callable[[], bool] = lambda: True,
    sides: Collection[str] = ("schematic", "pcb"),
    linked: bool = False,
    tell: Tell | None = None,
) -> Repairs:
    """Repair whatever can be repaired. Errors and warnings only; hints are left alone.

    With ``linked``, repairs of the schematic also reach the board. ``tell`` hears about
    every step. When the thread is cancelled, what was found until then is returned."""
    run = Run(board, sheet, time.monotonic() + seconds, wanted, linked, tell)
    try:
        run.begin(sides)
        if "schematic" in sides:
            run.repair_sheet()
        if "pcb" in sides:
            run.repair_board()
    except Cancelled:
        finished()  # the rest is quick
    return run.result()


def still_open(start: Iterable[Issue], now: Iterable[Issue], routed: Mapping[str, int] | None = None) -> set[str]:
    """Keys of the issues in ``start`` that are not solved ``now``.

    A new trace changes which ends the remaining lines run between, so missing connections are
    counted per net. ``routed`` holds how many more of them were routed since."""
    keys: set[str] = set()
    missing: Counter[str] = Counter()
    for issue in now:
        keys.add(issue.key)
        if issue.code == "unrouted":
            missing[_net_of(issue)] += 1
    if routed:
        missing.subtract(routed)
    found: set[str] = set()
    lines: dict[str, list[str]] = defaultdict(list)
    for issue in start:
        if issue.code == "unrouted":
            lines[_net_of(issue)].append(issue.key)
        elif issue.key in keys:
            found.add(issue.key)
    for net, own in lines.items():
        own.sort(key=lambda k: k not in keys)  # those that are still there as they were come first
        found.update(own[: max(0, missing[net])])
    return found


def _net_of(unrouted: Issue) -> str:
    return unrouted.key.split("|")[1]


def _serious(issues: Iterable[Issue]) -> list[Issue]:
    return [i for i in issues if i.severity is not Severity.INFO]


class Run:
    """One run over all problems, on copies of the design."""

    def __init__(
        self,
        board: Board,
        sheet: Schematic,
        stop: float,
        wanted: Callable[[], bool],
        linked: bool,
        tell: Tell | None,
    ) -> None:
        self.original = board
        self.board, self.sheet = board.snapshot(), Schematic(dict(sheet.objects))
        self.stop, self.wanted, self.linked, self.tell = stop, wanted, linked, tell
        self.done: list[Repair] = []
        self.start: list[Issue] = []  # what this run is about
        self.why: dict[str, str] = {}
        self.no_way: set[str] = set()  # nets that could not be routed completely
        self.on_sheet: list[Issue] = []  # what is reported now
        self.now: Checked | None = None
        self.routed: dict[str, int] = {}

    def going(self) -> bool:
        return self.wanted() and time.monotonic() < self.stop

    def begin(self, sides: Collection[str]) -> None:
        if "schematic" in sides:
            self.on_sheet = _serious(check_sheet(self.sheet, self.original).issues)
            self.start += self.on_sheet
        if "pcb" in sides:
            self.now = check_board(self.board)
            self.start += self.on_board

    @property
    def on_board(self) -> list[Issue]:
        return _serious(self.now.result.issues) if self.now else []

    def say(self, text: str, working: Iterable[Issue]) -> None:
        if self.tell is None:
            return
        remaining = still_open(self.start, [*self.on_sheet, *self.on_board], self.routed)
        busy: set[str] = set()
        nets: set[str] = set()
        for issue in working:
            if issue.code == "unrouted":
                nets.add(_net_of(issue))
            else:
                busy.add(issue.key)
        left = {k: v for k, v in self.why.items() if k in remaining and k not in busy}
        for issue in self.start:
            if issue.code != "unrouted" or issue.key not in remaining:
                continue
            net = _net_of(issue)
            if net in nets:
                busy.add(issue.key)
                nets.remove(net)  # one connection at a time
            elif net in self.no_way:
                left[issue.key] = NO_WAY
        solved = frozenset(i.key for i in self.start if i.key not in remaining and i.key not in busy)
        self.tell(Progress(text, tuple(self.start), frozenset(busy), solved, left))

    def take(self, found: Repair | None) -> None:
        """Make a repair on the copies. All at once, so that a cancelled run leaves nothing half done."""
        if found is None:
            return
        board, sheet = self.board, self.sheet
        if found.board:
            board = found.after.board if found.after else applied(board, found.board)
        if found.sheet:
            sheet = Schematic(dict(sheet.objects))
            sheet.apply(found.sheet)
            on_sheet = _serious(check_sheet(sheet, self.original).issues)
            if self.linked and self.original.components:
                found.board = update_board(board, sheet)
                board = applied(board, found.board) if found.board else board
        else:
            on_sheet = self.on_sheet
        now = self.now
        if now and board is not self.board:
            now = found.after or check_board(board)
        found.after = None
        self.board, self.sheet, self.now, self.on_sheet = board, sheet, now, on_sheet
        self.done.append(found)

    def careful(self, issue: Issue, seconds: float) -> Repair | None:
        """The repair of one problem as it is now."""
        return repair(issue, self.board, self.sheet, min(seconds, self.stop - time.monotonic()), self.now, self.why)

    def repair_sheet(self) -> None:
        tried: set[str] = set()
        while self.going():
            issue = next((i for i in self.on_sheet if i.key not in tried), None)
            if issue is None:
                break
            tried.add(issue.key)
            self.say(issue.text, [issue])
            # Leaving a pin open can be right, but only the user can say so.
            if issue.code == "pin-unconnected":
                self.why[issue.key] = DECIDE
            else:
                self.take(repair(issue, self.board, self.sheet, 5, why=self.why))

    def repair_board(self) -> None:
        tried: set[str] = set()
        together: set[str] = set()
        while self.going() and self.now:
            waiting = [i for i in self.on_board if i.key not in tried]
            if not waiting:
                break
            # Parts first, copper next and missing connections last, because each can upset the ones after it.
            issue = min(waiting, key=turn_of)
            if issue.code == "unrouted":
                tried |= {i.key for i in waiting if i.code == "unrouted"}
                self.route()
                continue
            kind = next((k for k, codes in _TOGETHER.items() if issue.code in codes), None)
            if kind and kind not in together:
                together.add(kind)
                group = [i for i in waiting if i.code in _TOGETHER[kind]]
                if len(group) >= FEW:
                    self.repair_together(kind, group)
                    continue
            tried.add(issue.key)
            self.say(issue.text, [issue])
            found = self.careful(issue, 10.0)
            self.take(found)
            if found:  # there may be a way now where there was none
                tried = {k for k in tried if not k.startswith("unrouted|")}
                self.no_way.clear()
            elif kind:  # the same was tried for whatever else is wrong with the same thing
                for other in waiting:
                    if other.code in _TOGETHER[kind] and other.objects == issue.objects and kind != "names":
                        tried.add(other.key)
                        self.why[other.key] = self.why.get(issue.key, FAILED)

    def repair_together(self, kind: str, group: list[Issue]) -> None:
        """Repair many problems of one kind with one look at the whole board instead of one for each."""
        for wording, wishes in _wishes(kind, group, self.board):
            assert self.now
            keys = {i.key for i in self.on_board}
            group = [i for i in group if i.key in keys]
            wishes = {k: v for k, v in wishes.items() if any(k in i.objects for i in group)}
            if len(wishes) < 2 or not self.going():
                continue
            self.say(wording.replace("{count}", str(len(wishes))), group)
            self.take(_settled(self.board, self.now, wording, wishes, group))
        if kind == "vias":
            self.route_around_vias(group)

    def route_around_vias(self, group: list[Issue]) -> None:
        """Route the nets again whose vias have no room to grow, some nets at a time."""
        assert self.now
        missing = {r.net for r in self.now.conn.rats}  # routing these as well would take long
        by_net: dict[str, list[Issue]] = defaultdict(list)
        for issue in group:
            via = self.board.objects.get(issue.objects[0])
            if (
                isinstance(via, Via)
                and via.net
                and via.net not in missing
                and any(i.key == issue.key for i in self.on_board)
            ):
                by_net[via.net].append(issue)
        nets = list(by_net)
        for first in range(0, len(nets), NETS_AT_ONCE):
            some = nets[first : first + NETS_AT_ONCE]
            if len(some) < 2 or not self.going():
                break
            issues = [i for n in some for i in by_net[n]]
            names = ", ".join(self.board.net_name(n) for n in some)
            self.say(f"Routing {names} again with larger vias", issues)
            assert self.now
            self.take(_rerouted_vias(self.board, self.now, issues, some, self.stop))

    def route(self) -> None:
        assert self.now
        best = 0

        def heard(net: str, routed: Mapping[str, int]) -> None:
            nonlocal best
            if (count := sum(routed.values())) >= best:  # a second attempt begins at nothing again
                best, self.routed = count, dict(routed)
            line = next((i for i in self.on_board if i.code == "unrouted" and _net_of(i) == net), None)
            self.say(f"Routing {self.board.net_name(net)}", [line] if line else [])

        try:
            self.take(_route_everything(self.board, self.now, self.stop - time.monotonic(), heard))
        finally:
            self.routed = {}
        self.no_way = {_net_of(i) for i in self.on_board if i.code == "unrouted"}

    def result(self) -> Repairs:
        left = [*self.on_sheet, *self.on_board]
        why = dict(self.why)
        remaining = still_open(self.start, left)
        for issue in [*self.start, *left]:
            if issue.code == "unrouted" and _net_of(issue) in self.no_way:
                why[issue.key] = NO_WAY
        why = {k: v for k, v in why.items() if k in remaining or any(i.key == k for i in left)}
        out_of_time = bool(left) and time.monotonic() >= self.stop
        return Repairs(self.done, self.board, self.sheet, left, out_of_time, self.start, why)


# -- many at once --------------------------------------------------------------

#: Fewer problems of one kind than this are repaired one by one.
FEW = 4
NETS_AT_ONCE = 8
_TOGETHER = {
    "traces": ("trace-width",),
    "vias": ("via-diameter", "drill", "annular-ring"),
    "names": ("silk-overlap", "silk-over-pad", "silk-edge"),
}


def _wishes(kind: str, group: list[Issue], board: Board) -> Iterator[tuple[str, Changes]]:
    """Changes that each solve something on their own, by the object that they change."""
    if kind == "names":
        for turn in (0, 1):  # which of two parts has the name that is in the way is not known
            for place in LabelPlace:
                if place is LabelPlace.HIDDEN:
                    continue
                parts = [o for i in group for o in [board.objects.get(k) for k in i.objects][turn : turn + 1]]
                yield (
                    f"Print the names of {{count}} parts {_PLACES[place].replace('its', 'their').replace('it', 'them')}",
                    {p.id: replace(p, label=place) for p in parts if isinstance(p, Component) and p.label != place},
                )
        return
    copper = [o for k in dict.fromkeys(k for i in group for k in i.objects) if (o := board.objects.get(k))]
    if kind == "traces":
        traces = [o for o in copper if isinstance(o, Trace)]
        best = {n: usual_width(board, n) for n in {t.net for t in traces} if n}
        wide = [t for t in traces if t.net and best[t.net] > (board.net_limits(t.net).trace_width or 0)]
        yield (
            "Make {count} pieces of trace as wide as suits their nets",
            {t.id: replace(t, width=best[t.net or ""]) for t in wide},
        )
        yield (
            "Make {count} pieces of trace as wide as the rules ask",
            {o.id: replace(o, width=board.net_limits(o.net).trace_width or 0) for o in copper if isinstance(o, Trace)},
        )
        return
    vias = [o for o in copper if isinstance(o, Via)]
    ring = board.rules.limits.via_ring
    grown: Changes = {}
    for via in vias:
        limits = board.net_limits(via.net)
        drill = max(via.drill, limits.via_drill or 0)
        grown[via.id] = replace(
            via, drill=drill, diameter=max(via.diameter, limits.via_diameter or 0, drill + 2 * ring)
        )
    yield "Make {count} vias as large as the rules ask", grown


def _settled(board: Board, now: Checked, wording: str, wishes: Changes, group: list[Issue]) -> Repair | None:
    """As many of the changes as go together without a new problem."""
    wishes = dict(wishes)
    for _ in range(8):
        if not wishes:
            return None
        after = check_board(applied(board, wishes))
        effect = compare_boards(now, after)
        bad = {k for i in _serious(effect.new) for k in i.objects} & wishes.keys()
        open_ = still_open(group, after.result.issues)
        solved = [i for i in group if i.key not in open_]
        bad |= wishes.keys() - {k for i in solved for k in i.objects}
        if bad:
            wishes = {k: v for k, v in wishes.items() if k not in bad}
            continue
        if effect.count(Severity.ERROR):
            return None
        pieces = [Piece({k: v}) for k, v in wishes.items()]
        text = _counted(wording, len(pieces))
        return Repair(text, wishes, effect=effect, issues=solved, pieces=pieces, wording=wording, after=after)
    return None


def _rerouted_vias(board: Board, now: Checked, issues: list[Issue], nets: list[str], stop: float) -> Repair | None:
    """Take out vias that are too small and route their nets again. Nets that this does not help stay as they are."""
    gone = [v for k in dict.fromkeys(i.objects[0] for i in issues) if isinstance(v := board.objects[k], Via)]
    changes = replaced(board, now, gone, nets, min(stop, time.monotonic() + 2 * len(nets)))
    by_net: dict[str, Changes] = defaultdict(dict)
    for key, obj in changes.items():
        by_net[getattr(obj or board.objects[key], "net", None) or ""][key] = obj
    for _ in range(4):
        after = check_board(applied(board, {k: o for own in by_net.values() for k, o in own.items()}))
        effect = compare_boards(now, after)
        bad = {_net_of(i) for i in effect.new if i.code == "unrouted"}
        touched = {k for i in _serious(effect.new) for k in i.objects}
        bad |= {n for n, own in by_net.items() if touched & own.keys()}
        still = {i.key for i in after.result.issues}
        bad |= {n for i in issues if i.key in still and (n := getattr(board.objects[i.objects[0]], "net", None))}
        if not bad & by_net.keys():
            if effect.count(Severity.ERROR) or not by_net:
                return None
            wording = "Route {count} nets again with larger vias"
            solved = [i for i in issues if i.key not in still]
            pieces = [Piece(own) for own in by_net.values()]
            every = {k: o for own in by_net.values() for k, o in own.items()}
            text = _counted(wording, len(pieces))
            return Repair(text, every, effect=effect, issues=solved, pieces=pieces, wording=wording, after=after)
        by_net = {n: own for n, own in by_net.items() if n not in bad}  # type: ignore[assignment]
        if not by_net:
            return None
    return None


def _counted(wording: str, count: int) -> str:
    text = wording.replace("{count}", str(count))
    if count == 1:
        for many, one in (
            ("pieces of trace", "piece of trace"),
            ("1 vias", "1 via"),
            ("1 nets", "1 net"),
            ("the names of 1 parts", "1 name"),
        ):
            text = text.replace(many, one)
    return text


def own_via_limits(board: Board) -> tuple[Limits, int] | None:
    """Limits that allow the vias that the board already has, and how many break the present ones.

    A board made for finer rules, such as an imported one, breaks them with nearly every via."""
    limits = board.rules.limits
    small = [
        v
        for v in board.vias
        if v.diameter < limits.via_diameter
        or v.drill < limits.via_drill
        or (v.diameter - v.drill) // 2 < limits.via_ring
    ]
    if len(small) < 10 or len(small) * 2 < len(board.vias):
        return None
    new = replace(
        limits,
        via_diameter=min(limits.via_diameter, *(v.diameter for v in small)),
        via_drill=min(limits.via_drill, *(v.drill for v in small)),
        via_ring=min(limits.via_ring, *((v.diameter - v.drill) // 2 for v in small)),
    )
    return (new, len(small)) if new.via_drill > 0 and new.via_ring > 0 else None


# -- a design that was changed meanwhile ---------------------------------------


@dataclass(slots=True)
class _Part:
    """A repair, or a piece of one, that is made or left out as a whole."""

    step: int
    board: Changes
    sheet: SheetChanges
    before: dict[str, object]  # the objects that it changes, as they were
    issues: list[Issue]
    count: int = 1

    @property
    def nets(self) -> set[str]:
        return {o.net for o in self.board.values() if isinstance(o, (Trace, Via)) and o.net}


def refit(
    found: Repairs, old_board: Board, old_sheet: Schematic, board: Board, sheet: Schematic
) -> tuple[Repairs, int]:
    """The repairs that still fit after the design was changed, and how many do not.

    A repair fits when the user changed nothing that it changes, when its problem is still
    there, and when it causes no other problem on the design as it is now."""
    parts = _parts_of(found, old_board, old_sheet)
    now, now_sheet = check_board(board), check_sheet(sheet, board).issues
    reported = {i.key for i in [*now.result.issues, *now_sheet]}
    at_start = {i.key for i in found.start}
    open_nets = {r.net for r in now.conn.rats}
    expected = {i.key for r in found.done for i in r.effect.new}

    def gone(part: _Part) -> bool:
        """Whether the user solved it already."""
        if found.done[part.step].issue is None and not part.issues:
            return not part.nets & open_nets
        keys = [i.key for i in part.issues if i.key in at_start and i.code != "unrouted"]
        return bool(keys) and not reported & set(keys)

    out = {n for n, p in enumerate(parts) if gone(p)}
    solved_by_user = {parts[n].step for n in out}
    for _ in range(12):
        copy, new_sheet = board.snapshot(), Schematic(dict(sheet.objects))
        used = []
        for n, part in enumerate(parts):
            if n in out or any(
                (copy.objects.get(k) if k in part.board else new_sheet.objects.get(k)) != v
                for k, v in part.before.items()
            ):
                continue
            try:
                if part.board:
                    copy.apply(part.board)
                if part.sheet:
                    new_sheet.apply(part.sheet)
            except IntegrityError:
                continue
            used.append(n)
        if not used:
            break
        after, after_sheet = check_board(copy), check_sheet(new_sheet, copy).issues
        effects = [compare_boards(now, after), compare_sheets(sheet, new_sheet, board)]
        new = [i for e in effects for i in _serious(e.new)]
        bad = {k for i in new if i.key not in expected or i.severity is Severity.ERROR for k in i.objects}
        left = {i.key for i in [*after.result.issues, *after_sheet]}
        drop = {
            n
            for n in used
            if bad & (parts[n].board.keys() | parts[n].sheet.keys())
            or any(i.key in left and i.code != "unrouted" for i in parts[n].issues)
        }
        if not drop:
            if any(e.count(Severity.ERROR) for e in effects):
                used = []
            break
        out |= drop
    else:
        used = []
    done = [r for step in range(len(found.done)) if (r := _joined(found.done[step], step, parts, used, board))]
    lost = {p.step for n, p in enumerate(parts) if n not in used} - solved_by_user
    result = replace(found, done=done, board=board, sheet=sheet)
    return result, len(lost)


def _parts_of(found: Repairs, board: Board, sheet: Schematic) -> list[_Part]:
    parts = []
    on_board: dict[str, object] = dict(board.objects)
    on_sheet: dict[str, object] = dict(sheet.objects)
    for step, fix in enumerate(found.done):
        pieces = fix.pieces if fix.pieces and not fix.sheet else [Piece(fix.board)]
        for piece in pieces:
            before = {k: on_board.get(k) for k in piece.changes} | {k: on_sheet.get(k) for k in fix.sheet}
            issues = [fix.issue] if fix.issue else [i for i in fix.issues if set(i.objects) & piece.changes.keys()]
            parts.append(_Part(step, piece.changes, fix.sheet, before, issues, piece.count))
        for store, changes in ((on_board, fix.board), (on_sheet, fix.sheet)):
            for key, obj in changes.items():
                store[key] = obj
    return parts


def _joined(fix: Repair, step: int, parts: list[_Part], used: list[int], board: Board) -> Repair | None:
    own = [parts[n] for n in used if parts[n].step == step]
    if not own:
        return None
    changes = {k: o for p in own for k, o in p.board.items()}
    if len(changes) == len(fix.board):
        return fix
    count = sum(p.count for p in own)
    text = _counted(fix.wording, count) if fix.wording else _routed_text(board, changes, count)
    issues = [i for i in fix.issues if set(i.objects) & changes.keys()]
    return replace(fix, text=text, board=changes, issues=issues, pieces=[Piece(p.board, p.count) for p in own])


def route_nets(board: Board, nets: Collection[str], seconds: float = 20.0) -> Repair:
    """Route what is missing on some nets. Raises :class:`OperationError` when nothing could be done."""
    found = route_missing(board, nets, seconds)
    names = ", ".join(sorted(board.net_name(n) for n in nets))
    if not found.done:
        if not found.failed:
            raise OperationError(f"{names} is already routed completely")
        raise OperationError(f"No way was found for {names}. Move parts or other traces to make room")
    return Repair(_routed_text(board, found.changes, found.done), found.changes)


def _route_everything(board: Board, now: Checked, seconds: float, tell: autoroute.Tell | None = None) -> Repair | None:
    found = route_missing(board, None, max(1.0, seconds), tell)
    if not found.done:
        return None
    changes = found.changes
    # Leave out the nets whose new copper breaks a rule, and look again.
    for _ in range(5):
        after = check_board(applied(board, changes))
        effect = compare_boards(now, after)
        errors = [i for i in effect.new if i.severity is Severity.ERROR]
        if not errors:
            count = effect.missing[0] - effect.missing[1]
            pieces = _by_routed_net(changes, now, after)
            return Repair(_routed_text(board, changes, count), changes, effect=effect, pieces=pieces, after=after)
        bad = {getattr(changes[k], "net", None) for i in errors for k in i.objects if k in changes}
        rest = {k: o for k, o in changes.items() if getattr(o, "net", None) not in bad}
        if not rest or len(rest) == len(changes):
            break
        changes = rest
    return None


def _by_routed_net(changes: Changes, now: Checked, after: Checked) -> list[Piece]:
    """New copper, net by net."""
    was, left = (Counter(r.net for r in c.conn.rats) for c in (now, after))
    nets: dict[str, Changes] = defaultdict(dict)
    for key, obj in changes.items():
        if isinstance(obj, (Trace, Via)) and obj.net:
            nets[obj.net][key] = obj
    return [Piece(own, was[net] - left[net]) for net, own in nets.items()]


def _routed_text(board: Board, changes: Changes, count: int) -> str:
    traces = [o for o in changes.values() if isinstance(o, Trace)]
    vias = sum(isinstance(o, Via) for o in changes.values())
    widths: dict[str, Counter[int]] = defaultdict(Counter)
    for t in traces:
        widths[board.net_name(t.net)][t.width] += round(dist(t.start, t.end))
    main = {name: widths[name].most_common(1)[0][0] / 1e6 for name in sorted(widths)}
    same = len(set(main.values())) == 1
    names = [name if same else f"{name} ({width:g} mm)" for name, width in main.items()]
    shown = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
    if same:
        shown += f", {next(iter(main.values())):g} mm wide"
    what = "1 missing connection" if count == 1 else f"{count} missing connections"
    return f"Route {what} on {shown}" + (f", with {vias} via{'s' if vias > 1 else ''}" if vias else "")


# -- trying --------------------------------------------------------------------


def applied(board: Board, changes: Changes) -> Board:
    copy = board.snapshot()
    copy.apply(changes)
    return copy


def _best(
    issue: Issue,
    ways: Iterable[Way],
    board: Board,
    sheet: Schematic,
    now: Checked | None,
    stop: float,
    why: dict[str, str] | None = None,
) -> Repair | None:
    """The first way without side effects, or else the one with the fewest new warnings."""
    good: list[tuple[int, int, Repair]] = []
    reason = DECIDE
    for number, (text, make) in enumerate(ways):
        if time.monotonic() > stop:
            reason = TIME_UP
            break
        reason = NO_WAY if issue.code == "unrouted" else FAILED
        checked = None
        try:
            on_board, on_sheet = make()
            if not on_board and not on_sheet:
                continue
            if now is not None:
                checked = check_board(applied(board, on_board))
                effect = compare_boards(now, checked)
            else:
                after = Schematic(dict(sheet.objects))
                after.apply(on_sheet)
                effect = compare_sheets(sheet, after, board)
        except (OperationError, IntegrityError):
            continue
        if not any(i.key == issue.key or same_net(i, issue) for i in effect.solved) or effect.count(Severity.ERROR):
            continue
        found = Repair(_wording(text, board, on_board), on_board, on_sheet, effect, issue, after=checked)
        warnings = effect.count(Severity.WARNING)
        if not warnings:
            return found
        good.append((warnings, number, found))
    if not good or (issue.severity is not Severity.ERROR):
        if why is not None:
            why[issue.key] = reason
        return None
    return min(good, key=lambda g: g[:2])[2]


def _wording(text: str, board: Board, changes: Changes) -> str:
    if not text:
        return _routed_text(board, changes, 1)
    if text.startswith(REROUTE) and not any(
        isinstance(o, Trace) and k not in board.objects for k, o in changes.items()
    ):
        return f"Remove copper of {text.removeprefix(REROUTE).removesuffix(' another way')} that is in the way"
    return text


def same_net(a: Issue, b: Issue) -> bool:
    return a.code == b.code == "unrouted" and a.key.split("|")[1] == b.key.split("|")[1]


# -- the board -----------------------------------------------------------------

_ORDER = (
    "outline-missing",
    "outline-invalid",
    "duplicate-reference",
    "outside-board",
    "courtyard-overlap",
    "body-overlap",
    "zone-net",
    "trace-width",
    "via-diameter",
    "drill",
    "annular-ring",
    "short",
    "clearance",
    "hole-clearance",
    "hole-spacing",
    "edge-clearance",
    "pad-without-net",
    "unrouted",
    "zone-spokes",
    "zone-island",
    "zone-empty",
    "trace-end",
    "length-mismatch",
    "pair-skew",
    "silk-overlap",
    "silk-over-pad",
)


def turn_of(issue: Issue) -> int:
    """Parts first, copper next and missing connections last."""
    return _ORDER.index(issue.code) if issue.code in _ORDER else len(_ORDER) // 2


def _board_ways(issue: Issue, board: Board, now: Checked, stop: float) -> Iterator[Way]:
    things = [board.objects[k] for k in issue.objects if k in board.objects]
    parts = [o for o in things if isinstance(o, Component)]
    copper: list[Trace | Via] = [o for o in things if isinstance(o, (Trace, Via))]
    zones = [o for o in things if isinstance(o, Zone)]
    match issue.code:
        case "unrouted":
            net = issue.key.split("|")[1]
            yield "", lambda: (route_missing(board, {net}, _left(stop)).changes, {})
        case "length-mismatch":
            key = issue.key.split("|")[1]
            yield f"Make {board.net_name(key)} as long as its group", lambda: (match_net(board, key).changes, {})
        case "pair-skew" if pair := board.rules.pair(issue.key.split("|")[1]):
            yield f"Make both traces of {pair.name} equally long", lambda: (match_pair(board, pair).changes, {})
        case "trace-width":
            yield from _wider(board, now, copper, stop)
        case "via-diameter" | "drill" | "annular-ring" if copper:
            yield from _bigger_vias(board, now, copper, stop)
        case "short" | "clearance" | "hole-clearance" | "hole-spacing" | "edge-clearance":
            yield from _rerouted(board, now, copper, stop)
            yield from _moved(board, now, parts, stop)
        case "outside-board":
            yield from _rerouted(board, now, copper, stop)
            yield from _moved(board, now, parts, stop)
        case "courtyard-overlap" | "body-overlap" | "body-pins":
            yield from _moved(board, now, parts, stop)
        case "trace-end":
            yield (
                "Remove a piece of trace that leads nowhere",
                lambda: (_pruned(board, now, dict.fromkeys(issue.objects), ()), {}),
            )
        case "pad-without-net":
            yield from _pads(board, issue, parts, copper)
        case "zone-net":
            yield from _zone_nets(board, zones)
        case "zone-spokes":
            for zone in zones:
                name = board.net_name(zone.net)
                yield (
                    f"Use two spokes that fit on the {name} zone",
                    lambda: (
                        {zone.id: replace(zone, spoke_width=max(zone.min_width, mm(0.25)))},
                        {},
                    ),
                )
                yield (
                    f"Join pads to the {name} zone without spokes",
                    lambda: (
                        {zone.id: replace(zone, connection=PadConnection.SOLID)},
                        {},
                    ),
                )
        case "zone-island":
            yield (
                "Leave out parts of the zone that reach nothing",
                lambda: (
                    {z.id: replace(z, islands=Islands.REMOVE) for z in zones},
                    {},
                ),
            )
        case "zone-empty":
            yield "Remove a zone that has no copper", lambda: ({z.id: None for z in zones}, {})
        case "outline-missing" | "outline-invalid":
            yield from _outline(board)
        case "duplicate-reference":
            yield from _renumbered(board, parts)
        case "silk-over-pad" | "silk-overlap" | "silk-edge":
            yield from _texts([o for o in things if isinstance(o, SilkText)], board)
            yield from _labels(parts)
            if issue.code == "silk-overlap":
                yield from _moved(board, now, parts, stop)


def _left(stop: float) -> float:
    return max(0.5, stop - time.monotonic())


def _names_of(board: Board, objects: Iterable[Trace | Via]) -> str:
    return ", ".join(sorted({board.net_name(o.net) for o in objects}))


def _rerouted(board: Board, now: Checked, copper: list[Trace | Via], stop: float) -> Iterator[Way]:
    """Take out the copper that is in the way and find another path for its net."""
    by_net = Counter(o.net for o in copper if o.net)
    for net in sorted(by_net, key=lambda n: (now.conn.nets[n].pads, n)):
        own = [o for o in copper if o.net == net]
        yield (
            f"{REROUTE}{board.net_name(net)} another way",
            lambda: (
                replaced(board, now, own, {net}, stop),
                {},
            ),
        )
    if len(by_net) == 1:
        [net] = by_net
        if now.conn.nets[net].pads <= 12:
            every = [o for o in board.objects.values() if isinstance(o, (Trace, Via)) and o.net == net]
            yield f"Route {board.net_name(net)} again", lambda: (replaced(board, now, every, {net}, stop), {})
    if loose := [o for o in copper if o.net is None]:
        yield "Remove copper that belongs to no net", lambda: (dict.fromkeys(o.id for o in loose), {})


def replaced(
    board: Board,
    now: Checked,
    gone: Iterable[Trace | Via],
    nets: Collection[str],
    stop: float,
    also: Changes | None = None,
) -> Changes:
    changes = _pruned(board, now, {**(also or {}), **{o.id: None for o in gone}}, nets)
    widths = {n: usual_width(board, n) for n in nets}  # as they were
    found = route_missing(applied(board, changes), nets, _left(stop), widths=widths)
    return changes | found.changes


def _pruned(board: Board, now: Checked, changes: Changes, nets: Collection[str]) -> Changes:
    """``changes``, and without the pieces of trace that would lead nowhere because of them.

    Only what touches the changed objects is looked at, which is much quicker than a check of the board."""
    conn = now.conn
    known = trace_ends(board, conn)
    touching: dict[int, list[int]] = defaultdict(list)
    for i, j, gap in conn.near:
        if gap <= 0:
            touching[i].append(j)
            touching[j].append(i)
    poured: dict[int, list[int]] = defaultdict(list)
    for i, k in conn.covered:
        poured[i].append(k)
    own: dict[str, list[int]] = defaultdict(list)
    for i, item in enumerate(conn.items):
        own[item.owner].append(i)
    fresh = [i for i in copper_items(applied(board, changes)) if i.owner in changes]
    changes = dict(changes)

    def is_loose(i: int, trace: Trace) -> bool:
        for point in (trace.start, trace.end):
            tip = Shape((point,), trace.width // 2)
            if (
                not any(conn.areas[k].piece.touches(tip) for k in poured[i])
                and not any(
                    conn.items[j].owner not in changes and conn.items[j].shape.touches(tip) for j in touching[i]
                )
                and not any(trace.layer in item.layers and item.shape.touches(tip) for item in fresh)
            ):
                return True
        return False

    todo = [i for key in changes for i in own[key]]
    while todo:
        for j in touching[todo.pop()]:
            trace = board.objects[conn.items[j].owner]
            if not isinstance(trace, Trace) or trace.id in changes or trace.id in known:
                continue
            if (not nets or trace.net in nets) and is_loose(j, trace):
                changes[trace.id] = None
                todo.append(j)
    return changes


def _wider(board: Board, now: Checked, copper: list[Trace | Via], stop: float) -> Iterator[Way]:
    traces = [o for o in copper if isinstance(o, Trace)]
    for net in {t.net for t in traces}:
        need = board.net_limits(net).trace_width or 0
        name = board.net_name(net)
        thin = [t for t in board.traces if t.net == net and t.width < need]
        # First in the width that suits the net, such as a wide one for a supply, then as the rules ask.
        for width in dict.fromkeys((usual_width(board, net) if net else need, need)):
            text = f"Make the traces of {name} {width / 1e6:g} mm wide"
            yield text, lambda: ({t.id: replace(t, width=width) for t in thin}, {})
        own = [t for t in traces if t.net == net]
        yield f"Widen a trace of {name}", lambda: ({t.id: replace(t, width=need) for t in own}, {})
        if net:
            yield (
                f"Route {name} again with wider traces",
                lambda: (
                    replaced(board, now, own, {net}, stop),
                    {},
                ),
            )


def _bigger_vias(board: Board, now: Checked, copper: list[Trace | Via], stop: float) -> Iterator[Way]:
    for via in (o for o in copper if isinstance(o, Via)):
        name = board.net_name(via.net)
        for diameter, drill in reversed(via_sizes(board, via.net)):
            size = f"{diameter / 1e6:g} mm with a {drill / 1e6:g} mm hole"
            yield (
                f"Make a via of {name} {size}",
                lambda: (
                    {via.id: replace(via, diameter=diameter, drill=drill)},
                    {},
                ),
            )
        if via.net:
            net = via.net
            yield f"{REROUTE}{name} another way", lambda: (replaced(board, now, [via], {net}, stop), {})


def _moved(board: Board, now: Checked, parts: list[Component], stop: float) -> Iterator[Way]:
    """Move one part to the closest free place, small parts before large ones."""
    missing = {r.net for r in now.conn.rats}  # before this, so nobody expects them to be routed by it
    for part in sorted(parts, key=lambda c: (len(c.footprint.pads), c.ref))[:3]:
        near = _touching(board, now, part)
        at = part.position
        if (rim := board.rim) and not rim.contains(at):
            x0, y0, x1, y1 = rim.box
            # Back to what it connects to, or else to the closest edge.
            at = neighbourhood(board, part) or (min(max(at[0], x0), x1), min(max(at[1], y0), y1))
        for turn in (0, 90):
            turned = replace(part, rotation=(part.rotation + turn) % 360)

            def make(
                turned: Component = turned, part: Component = part, near: list[Trace | Via] = near, at: Point = at
            ) -> Edit:
                spot = find_spot(board, turned, at, [o.id for o in near])
                if spot is None or (spot == part.position and turned == part):
                    return {}, {}
                # Pads that lay on those of the other part were joined without a trace, and need one now.
                nets = {o.net for o in near if o.net} | ({n for _, n in part.pad_nets} - missing)
                there = replace(turned, position=spot)
                return replaced(board, now, near, nets, stop, {part.id: there}), {}

            what = f"Move {part.ref} to a free place" + (" and turn it" if turn else "")
            yield what + (" and route it again" if near else ""), make


def _touching(board: Board, now: Checked, part: Component) -> list[Trace | Via]:
    found: dict[str, Trace | Via] = {}
    items = now.conn.items
    for i, j, gap in now.conn.near:
        if gap > 0:
            continue
        for a, b in ((items[i], items[j]), (items[j], items[i])):
            other = board.objects[b.owner]
            if a.owner == part.id and isinstance(other, (Trace, Via)):
                found[other.id] = other
    return list(found.values())


def _pads(board: Board, issue: Issue, parts: list[Component], copper: list[Trace | Via]) -> Iterator[Way]:
    nets = {o.net for o in copper if o.net} | {n for c in parts for _, n in c.pad_nets}
    touching = {o.net for o in copper if o.net}
    for net in sorted(touching or (nets if len(nets) == 1 else set())):
        free = [
            (p.component_id, p.number)
            for c in parts
            if c.symbol is None  # what a symbol connects is decided in the schematic
            for p in board.pads(c)
            if p.net is None and p.number and f"{p.label}" in issue.text
        ]
        if free:
            yield (
                f"Assign the pads to {board.net_name(net)}",
                lambda: (
                    ops.assign_pads(board, free, net),
                    {},
                ),
            )


def _zone_nets(board: Board, zones: list[Zone]) -> Iterator[Way]:
    ground = next((n for name in GROUNDS if (n := board.net_by_name(name))), None)
    if ground:
        yield f"Join the zone to {ground.name}", lambda: ({z.id: replace(z, net=ground.id) for z in zones}, {})


def _outline(board: Board) -> Iterator[Way]:
    old = board.outline
    if old and problem_of(old.points):
        x0, y0, x1, y1 = bbox_of(old.points)
        text = "Replace the board outline with a rectangle of the same size"
    else:
        try:
            x0, y0, x1, y1 = bbox_of(ops.outline_around(board, MARGIN, mm(0.5)))
        except OperationError:
            return
        text = "Draw a rectangular board outline around everything"
    outline = Outline(((x0, y0), (x1, y0), (x1, y1), (x0, y1)))
    yield text, lambda: ({outline.id: outline}, {})


def _renumbered(board: Board, parts: list[Component]) -> Iterator[Way]:
    taken = {c.ref for c in board.components}
    for part in parts[1:]:
        if part.symbol is None:
            ref = ops.next_reference(part.ref.rstrip("0123456789?") or "X", taken)
            yield f"Call the second {part.ref} {ref}", lambda: (ops.set_reference(board, part.id, ref), {})


#: A text is moved this far at most, in steps of this size.
_TEXT_REACH, _TEXT_STEP = mm(12), mm(0.5)


def _texts(texts: list[SilkText], board: Board) -> Iterator[Way]:
    """Move a text to the closest place where it touches nothing and can be read."""
    for text in texts:
        yield f"Move the text “{short_text(text.text)}” to a free place", lambda: (_free_place(text, board), {})


def _free_place(text: SilkText, board: Board) -> Changes:
    need, rim = board.rules.limits.silk_clearance, board.rim
    taken = [(s, 0) for c in board.components if c.side is text.side for s in (*board.silk(c), *board.label(c))]
    taken += [(s, 0) for t in board.texts if t.side is text.side and t.id != text.id for s in t.strokes()]
    pads = [p for p in board.all_pads() if text.side in p.layers or p.kind is PadKind.HOLE]
    taken += [(p.shape, need) for p in pads]
    x0, y0, x1, y1 = bbox_of(text.frame())
    m = _TEXT_REACH + need
    boxes = [(s, gap, s.bbox) for s, gap in taken if bbox_overlap(s.bbox, (x0 - m, y0 - m, x1 + m, y1 + m))]
    steps = range(-(_TEXT_REACH // _TEXT_STEP), _TEXT_REACH // _TEXT_STEP + 1)
    for dx, dy in sorted(
        ((i * _TEXT_STEP, j * _TEXT_STEP) for i in steps for j in steps), key=lambda d: math.hypot(*d)
    ):
        frame = Shape(tuple((x + dx, y + dy) for x, y in text.frame()))
        a, b, c, d = frame.bbox
        if rim and (not all(rim.contains(p) for p in frame.points) or rim.gap(frame, 0)[1] is not None):
            continue
        if any(
            bbox_overlap(box, (a - gap, b - gap, c + gap, d + gap)) and shape.distance(frame) <= gap
            for shape, gap, box in boxes
        ):
            continue
        x, y = text.position
        return {text.id: replace(text, position=(x + dx, y + dy))} if (dx, dy) != (0, 0) else {}
    return {}


def _labels(parts: list[Component]) -> Iterator[Way]:
    for part in parts:
        for place in LabelPlace:
            if place not in (part.label, LabelPlace.HIDDEN):
                text = f"Print the name of {part.ref} {_PLACES[place]}"
                yield text, lambda: ({part.id: replace(part, label=place)}, {})


_PLACES = {
    LabelPlace.ABOVE: "above it",
    LabelPlace.BELOW: "below it",
    LabelPlace.LEFT: "to its left",
    LabelPlace.RIGHT: "to its right",
    LabelPlace.CENTER: "on its middle",
}


# -- the schematic -------------------------------------------------------------

_SHEET = {
    "input-unconnected",
    "pin-unconnected",
    "power-missing",
    "duplicate-reference",
    "not-annotated",
    "footprint-missing",
    "footprint-unknown",
    "pin-map-invalid",
    "name-conflict",
    "name-case",
    "label-single",
    "wire-loose",
    "mark-floating",
    "no-connect-used",
}


def _sheet_ways(issue: Issue, sheet: Schematic) -> Iterator[Way]:
    netlist = build_netlist(sheet)
    things = [sheet.objects[k] for k in issue.objects if k in sheet.objects]
    parts = [o for o in things if isinstance(o, Symbol) and not o.symbol.power]
    pins = [PinRef(p, pin) for p in parts for pin in p.symbol.pins]
    here = [p for p in pins if p.position == issue.location]
    match issue.code:
        case "input-unconnected" | "power-missing":
            for pin in here:
                if pin.pin.type is PinType.POWER_IN and (name := _supply_for(pin, sheet)):
                    if issue.code == "input-unconnected":
                        text = f"Connect {pin.label} ({pin.pin.name}) to {name}"
                        yield text, lambda: ({}, connect_pin(sheet, pin.label, str(name)))
                    elif not any(n.name.casefold() == name.casefold() for n in netlist.nets):
                        yield f"Name the net of {pin.label} {name}", lambda: ({}, _name_net(sheet, pin, name))
        case "pin-unconnected":
            for pin in here:
                if pin.pin.type in (PinType.OUTPUT, PinType.OPEN_COLLECTOR, PinType.TRI_STATE, PinType.POWER_OUT):
                    text = f"Mark {pin.label} as unused"
                    yield text, lambda: ({}, mark_unused(sheet, pin.label))
        case "duplicate-reference":
            taken = {s.ref for s in sheet.parts}
            for part in parts[1:]:
                ref = ops.next_reference(part.ref.rstrip("0123456789?") or part.symbol.prefix, taken)
                yield (
                    f"Call the second {part.ref} {ref}",
                    lambda: (
                        {},
                        sheet_ops.set_reference(sheet, part.id, ref),
                    ),
                )
        case "not-annotated":
            yield "Number the parts that have no number", lambda: ({}, sheet_ops.annotate(sheet))
        case "footprint-missing" | "footprint-unknown" | "pin-map-invalid":
            for part in parts:
                if part.pin_map:
                    yield f"Reset the pin assignment of {part.ref}", lambda: ({}, {part.id: replace(part, pin_map=())})
                for name in part.symbol.footprints[:1]:
                    if name in footprint_library():
                        yield (
                            f"Give {part.ref} the footprint {name}",
                            lambda: (
                                {},
                                {part.id: replace(part, footprint=name, pin_map=())},
                            ),
                        )
        case "name-conflict" | "name-case":
            labels = [o for o in things if isinstance(o, Label)]
            net = netlist.by_object.get(labels[0].id) if labels else None
            if net:
                name = net.name
                if issue.code == "name-case" and not net.power:
                    name = Counter(x.text for x in net.labels).most_common(1)[0][0] or net.name
                yield (
                    f"Use the name {name} everywhere on its net",
                    lambda: (
                        {},
                        {x.id: replace(x, text=str(name)) for x in net.labels if x.text != name},
                    ),
                )
        case "label-single":
            for label in (o for o in things if isinstance(o, Label)):
                names = {n.name for n in netlist.nets if n.named and n.name != label.text}
                for name in get_close_matches(label.text, names, 1, 0.75):
                    text = f"Correct the label {label.text} to {name}"
                    yield text, lambda: ({}, {label.id: replace(label, text=name)})
        case "wire-loose":
            yield from _loose_wire(issue, sheet)
        case "mark-floating" | "no-connect-used":
            gone = [k for k in issue.objects if k in sheet.objects and not isinstance(sheet.objects[k], Symbol)]
            what = "mark that touches nothing" if issue.code == "mark-floating" else "no-connect mark from a pin in use"
            yield f"Remove a {what}", lambda: ({}, dict.fromkeys(gone))


def _supply_for(pin: PinRef, sheet: Schematic) -> str | None:
    """The supply a pin plainly belongs to, going by its name and what the sheet uses."""
    netlist = build_netlist(sheet)
    name = pin.pin.name.upper()
    used = {s.value for net in netlist.nets for s in net.power}
    if name in GROUNDS:
        return next((g for g in (name, *GROUNDS) if g in used), "GND")
    if same := next((n for n in used if n.upper() == name), None):
        return same
    if any(p.type is PinType.POWER_OUT for p in pin.symbol.symbol.pins):
        return None  # the input of a regulator is not what it supplies
    names = supplies(netlist)
    return names[0] if len(names) == 1 else None


def _name_net(sheet: Schematic, pin: PinRef, name: str | None) -> SheetChanges:
    from .symbols import symbol_library

    symbol = next((s for s in symbol_library().values() if s.power and s.value == name), None)
    if symbol is None:
        raise OperationError(f"There is no power symbol {name}")
    _, changes = sheet_ops.add_symbol(sheet, symbol, pin.position, sheet=pin.symbol.sheet)
    return changes


def _loose_wire(issue: Issue, sheet: Schematic) -> Iterator[Way]:
    end = issue.location
    if end is None:
        return
    netlist = build_netlist(sheet)
    own = netlist.by_object.get(issue.objects[0])
    page = sheet_of(sheet.objects.get(issue.objects[0]))
    free = [
        PinRef(s, p)
        for s in sheet.parts
        if s.sheet == page
        for p in s.symbol.pins
        if not is_connected(n := netlist.by_pin.get((s.id, p.number))) and n is not own
    ]
    for pin in sorted(free, key=lambda p: dist(p.position, end))[:1]:
        if dist(pin.position, end) <= mm(7.62):  # it plainly was meant to reach it
            corner = (pin.position[0], end[1])
            path = (end, corner, pin.position)
            yield f"Extend a wire to {pin.label}", lambda: ({}, sheet_ops.add_wires(path, page))
    yield "Remove a wire that leads nowhere", lambda: ({}, _without_tail(sheet, issue.objects[0]))


def _without_tail(sheet: Schematic, key: str) -> SheetChanges:
    before = build_netlist(sheet)
    after = Schematic({k: o for k, o in sheet.objects.items() if k != key})
    if before.partition() != build_netlist(after).partition():
        raise OperationError("The wire also joins other things")
    return {key: None}


__all__ = [
    "DECIDE",
    "NO_WAY",
    "TIME_UP",
    "Progress",
    "Repair",
    "Repairs",
    "Run",
    "applied",
    "own_via_limits",
    "refit",
    "repair",
    "repair_all",
    "replaced",
    "route_nets",
    "same_net",
    "still_open",
    "turn_of",
    "update_board",
]
