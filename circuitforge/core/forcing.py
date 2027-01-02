"""Repairs for problems that the careful ones in :mod:`repairs` leave.

A careful repair moves one part to a place that is free already, and takes out only the copper
that touches it. Here more is allowed: other traces make room and are drawn again, parts next to
the problem move as well, and as the last resort the board gets larger. Every way is still tried
on a copy and checked, and nothing is offered that leaves the problem where it is.
"""

from __future__ import annotations

import math
import time
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field, replace
from functools import partial

from .arrange import arrange, is_fixed
from .checks import Issue, Severity, priority_of_issue
from .drc_rules import RULES
from .effects import Checked, check_board, compare_boards
from .geometry import Point, bbox_of, dist
from .model import Board, Changes, Component, IntegrityError, Trace, Via
from .ops import OperationError
from .pacing import Cancelled, breathe, finished
from .placing import find_spots
from .repairs import DECIDE, TIME_UP, Repair, Repairs, Run, Tell, applied, replaced, same_net, turn_of
from .schematic import Schematic
from .units import mm

#: What can be solved by moving parts and drawing traces again.
FORCEABLE = frozenset(
    (
        "short",
        "clearance",
        "unrouted",
        "courtyard-overlap",
        "body-overlap",
        "body-pins",
        "outside-board",
        "edge-clearance",
        "hole-spacing",
        "hole-clearance",
        "trace-width",
        "via-diameter",
        "drill",
        "annular-ring",
    )
)
NOT_FORCED = (
    "No way was found, not even with other parts moved, their traces drawn again and a larger board. "
    "Use smaller parts, more copper layers, or a much larger board."
)

SECONDS = 60.0  # for one problem
ONE_TRY = 6.0
SPOTS = 6  # places that are tried for each part and direction
REACHES = (0, mm(2), mm(5))  # how far around the part copper is taken out and drawn again
NEIGHBOURS = 5
MOST_COPPER = 600  # pieces that may be taken out for a new arrangement

Copper = Trace | Via
Make = Callable[[], Changes]


def can_force(issue: Issue, board: Board) -> bool:
    """Whether the problem goes away when something moves. One inside a footprint does not."""
    if issue.code not in FORCEABLE or issue.severity is Severity.INFO:
        return False
    things = [board.objects.get(k) for k in issue.objects]
    alone = len(things) == 1 and isinstance(things[0], Component)
    return not alone or issue.code in ("outside-board", "edge-clearance")


@dataclass(slots=True)
class _Best:
    """The best result so far that is not good enough to stop at."""

    rank: tuple[int, int, int] | None = None
    repair: Repair | None = None


@dataclass(slots=True)
class _Force:
    issue: Issue
    board: Board
    now: Checked
    stop: float
    tries: int = 0
    best: _Best = field(default_factory=_Best)

    def run(self) -> Repair | None:
        for group in (self._ways, self._arranged, self._larger):
            for text, make in group():
                if time.monotonic() > self.stop:
                    return self.best.repair
                breathe()
                if found := self._try(text, make):
                    return found
            # Whatever leaves an error behind is only good enough when nothing else helps.
            if self.best.rank and self.best.rank[0] == 0:
                return self.best.repair
        return self.best.repair

    def _try(self, text: str, make: Make) -> Repair | None:
        self.tries += 1
        try:
            changes = make()
            if not changes:
                return None
            after = check_board(applied(self.board, changes))
        except (OperationError, IntegrityError):
            return None
        effect = compare_boards(self.now, after)
        if not any(i.key == self.issue.key or same_net(i, self.issue) for i in effect.solved):
            return None
        errors = [i for i in effect.new if i.severity is Severity.ERROR]
        # A connection that is still to be drawn is easier to finish by hand than parts that overlap.
        if errors and (self.issue.code == "unrouted" or any(i.code != "unrouted" for i in errors)):
            return None
        found = Repair(text, changes, effect=effect, issue=self.issue, after=after)
        warnings = [i for i in effect.new if i.severity is Severity.WARNING]
        others = [i for i in warnings if not i.code.startswith("silk")]  # printing is put right afterwards
        if not errors and not others:
            return found
        rank = (len(errors), len(others), self.tries)
        if self.best.rank is None or rank < self.best.rank:
            self.best.rank, self.best.repair = rank, found
        return None

    # -- what there is to work with ---------------------------------------

    def _copper(self) -> list[Copper]:
        return [o for o in self.board.objects.values() if isinstance(o, (Trace, Via))]

    def _parts(self) -> list[Component]:
        """The parts that the problem is about, those that are easy to move first."""
        ids = list(self.issue.objects)
        if self.issue.code == "unrouted":
            ids = []  # both ends are where they should be; what is between them is in the way
        found = [o for k in ids if isinstance(o := self.board.objects.get(k), Component)]
        found.sort(key=lambda c: (is_fixed(c), len(c.footprint.pads), c.ref))
        loose = [c for c in found if not is_fixed(c)]
        return loose or found

    def _places(self) -> list[Point]:
        """Where the problem is."""
        if self.issue.code == "unrouted":
            net = self.issue.key.split("|")[1]
            return [p for r in self.now.conn.rats if r.net == net for p in (r.a, r.b)]
        return [self.issue.location] if self.issue.location else []

    def _near(self, points: Iterable[Point], reach: int) -> list[Copper]:
        """Copper in a box around the points."""
        points = list(points)
        if not points:
            return []
        x0, y0, x1, y1 = bbox_of(points, reach)
        found = []
        for o in self._copper():
            a, b, c, d = o.shape().bbox
            if a <= x1 and c >= x0 and b <= y1 and d >= y0:
                found.append(o)
        return found

    def _redrawn(self, gone: Iterable[Copper], also: Changes | None = None, start: Checked | None = None) -> Changes:
        now = start or self.now
        gone = {o.id: o for o in gone}.values()
        nets = {o.net for o in gone if o.net}
        if self.issue.code == "unrouted":
            nets.add(self.issue.key.split("|")[1])
        for key in also or {}:  # pads can have been joined by lying on each other, without a trace
            if isinstance(part := now.board.objects.get(key), Component):
                nets |= {n for _, n in part.pad_nets}
        if not gone and not nets:
            return also or {}
        return replaced(now.board, now, gone, nets, min(self.stop, time.monotonic() + ONE_TRY), also)

    # -- the ways, gentle ones first --------------------------------------

    def _ways(self) -> Iterator[tuple[str, Make]]:
        """Draw the traces around the problem again, or move one of its parts and let traces make room for it."""
        if parts := self._parts():
            yield from self._moves(self.now, parts, "")
        places = self._places()
        for reach in (mm(1.5), mm(4), mm(10)):
            near = self._near(places, reach)
            names = _names(self.board, near)
            if near:
                yield f"Draw the traces of {names} around it again", partial(self._redrawn, near)

    def _moves(
        self, now: Checked, parts: list[Component], before: str, done: Changes | None = None
    ) -> Iterator[tuple[str, Make]]:
        board = now.board
        every = [o.id for o in self._copper()]
        found: list[tuple[float, int, int, Component, Component]] = []
        for number, part in enumerate(parts[:3]):
            start = part.position
            if (rim := board.rim) and not rim.contains(start):
                x0, y0, x1, y1 = rim.box
                start = (min(max(start[0], x0), x1), min(max(start[1], y0), y1))
            for turn in (0, 90, 180, 270):
                turned = replace(part, rotation=(part.rotation + turn) % 360)
                for spot in find_spots(board, turned, start, every, SPOTS):
                    there = replace(turned, position=spot)
                    if there == part:
                        continue
                    far = dist(spot, part.position) / 1e6 + (1.5 if turn else 0) + 2 * number
                    found += [(far + 4 * n, n, len(found), part, there) for n in range(len(REACHES))]
        found.sort(key=lambda f: f[:3])
        for _, n, _, part, there in found:

            def make(n: int = n, part: Component = part, there: Component = there) -> Changes:
                gone = self._in_the_way(now, part, there, REACHES[n])
                return (done or {}) | self._redrawn(gone, {part.id: there}, now)

            turned_too = " and turn it" if there.rotation != part.rotation else ""
            redraw = ", and draw the traces around it again" if n else ", and make room for it"
            away = f"{dist(part.position, there.position) / 1e6:.1f} mm"
            yield f"{before}{'m' if before else 'M'}ove {part.ref} by {away}{turned_too}{redraw}", make

    def _in_the_way(self, now: Checked, old: Component, new: Component, reach: int) -> list[Copper]:
        """Copper that ended at the part, that has no room next to its new place, or that is close to it."""
        board, limits = now.board, now.board.rules.limits
        before = [p for p in board.pads(old) if p.net]
        after = applied(board, {new.id: new}).pads(new)
        found = []
        for o in self._copper():
            shape = o.shape()
            layers = frozenset((o.layer,)) if isinstance(o, Trace) else frozenset(board.layers)
            gap = max(limits.clearance, limits.hole_clearance, board.net_limits(o.net).clearance or 0)
            if (
                any(o.net == p.net and layers & p.layers and p.shape.touches(shape) for p in before)
                or any(
                    (o.net != p.net or p.net is None)
                    and (layers & p.layers or p.drill)
                    and p.shape.distance(shape) < gap + mm(0.05)
                    for p in after
                )
                or (reach and any(p.shape.distance(shape) < reach for p in (*before, *after)))
            ):
                found.append(o)
        return found

    def _arranged(self) -> Iterator[tuple[str, Make]]:
        """Find new places for the parts around the problem as well."""
        places = self._places() or [p.position for p in self._parts()]
        if not places or self.board.rim is None:
            return
        own = {p.id for p in self._parts()}
        loose = [c for c in self.board.components if c.pad_nets and (c.id in own or not is_fixed(c))]
        loose.sort(key=lambda c: (c.id not in own, min(dist(c.position, p) for p in places)))
        for count in (2, NEIGHBOURS):
            some = loose[: len(own) + count]
            if not some or (count > 2 and len(loose) <= len(own) + 2):
                continue
            nets = {n for c in some for _, n in c.pad_nets}
            if sum(o.net in nets for o in self._copper()) > MOST_COPPER:
                return
            names = ", ".join(c.ref for c in some)
            time_left = max(3.0, min(20.0, (self.stop - time.monotonic()) / 2))
            ids = {c.id for c in some}
            yield (
                f"Find new places for {names} and draw their traces again",
                partial(self._new_places, ids, time_left),
            )

    def _new_places(self, ids: Collection[str], seconds: float) -> Changes:
        return arrange(self.board, None, ids, seconds).changes

    def _larger(self) -> Iterator[tuple[str, Make]]:
        """Make the board larger on one side, as the last resort."""
        rim, parts = self.board.rim, self._parts()
        if rim is None or self.issue.severity is not Severity.ERROR:
            return
        at = parts[0].position if parts else next(iter(self._places()), None)
        if at is None:
            return
        x0, y0, x1, y1 = rim.box
        sides = sorted(((at[0] - x0, 0), (at[1] - y0, 1), (x1 - at[0], 2), (y1 - at[1], 3)))
        for _, side in sides:
            more = mm(3)
            if parts:
                a, b, c, d = bbox_of(parts[0].courtyard())
                more = min(c - a, d - b) + 2 * self.board.rules.limits.edge_clearance + mm(1)
            more = math.ceil(more / mm(0.5)) * mm(0.5)
            changes = widened(self.board, side, more)
            if not changes:
                continue
            what = f"Make the board {more / 1e6:g} mm larger {_SIDES[side]}"
            now = check_board(applied(self.board, changes))
            if parts:
                for number, (text, make) in enumerate(self._moves(now, parts, f"{what}, ", changes)):
                    if number == 2 * SPOTS:
                        break
                    yield text, make
            else:
                near = self._near(self._places(), mm(10))
                yield (
                    f"{what}, and draw the traces again",
                    partial(self._redrawn, near, changes),
                )


_SIDES = ("on the left", "at the bottom", "on the right", "at the top")


def widened(board: Board, side: int, more: int) -> Changes:
    """The outline with one straight side moved outwards, and the zones that reach that side. Empty without one."""
    outline = board.outline
    if outline is None:
        return {}
    axis, sign = side % 2, -1 if side < 2 else 1
    edge = bbox_of(outline.corners)[side]

    def moved(points: tuple[Point, ...], slack: int) -> tuple[Point, ...]:
        return tuple(
            (x + (sign * more if axis == 0 else 0), y + (sign * more if axis == 1 else 0))
            if sign * (edge - (x, y)[axis]) <= slack
            else (x, y)
            for x, y in points
        )

    if sum(p[axis] == edge for p in outline.corners) < 2:
        return {}
    changes: Changes = {outline.id: replace(outline, corners=moved(outline.corners, 0))}
    for zone in board.zones:
        if (points := moved(zone.points, mm(1.5))) != zone.points:
            changes[zone.id] = replace(zone, points=points)
    return changes


def _names(board: Board, copper: Collection[Copper]) -> str:
    names = sorted({board.net_name(o.net) for o in copper if o.net})
    return ", ".join(names[:4]) + (f" and {len(names) - 4} more" if len(names) > 4 else "")


def force(
    issue: Issue, board: Board, seconds: float = SECONDS, now: Checked | None = None, why: dict[str, str] | None = None
) -> Repair | None:
    """A repair of one problem of the board that may change more than the problem itself, or None."""
    if not can_force(issue, board):
        reason = DECIDE
    else:
        stop = time.monotonic() + seconds
        if found := _Force(issue, board, now or check_board(board), stop).run():
            return found
        reason = TIME_UP if time.monotonic() > stop else NOT_FORCED
    if why is not None:
        why[issue.key] = reason
    return None


class _ForcedRun(Run):
    """First the careful repair of every problem, and the forced one where that finds nothing."""

    def force(self, keys: Collection[str] | None) -> None:
        tried: set[str] = set()
        first = {i.key for i in self.start}
        while self.going() and self.now:
            waiting = [
                i
                for i in self.on_board
                if i.key not in tried and (keys is None or i.key in keys) and (i.key in first or i.code == "unrouted")
            ]
            if not waiting:
                break
            issue = min(waiting, key=lambda i: (priority_of_issue(i, RULES), turn_of(i)))
            tried.add(issue.key)
            self.say(issue.text, [issue])
            known = {i.key for i in self.on_board}
            seconds = min(SECONDS, self.stop - time.monotonic())
            found = self.careful(issue, min(10.0, seconds))
            if found is None and can_force(issue, self.board):
                found = force(issue, self.board, seconds, self.now, self.why)
            if found is None:
                continue
            self.take(found)
            self.why.pop(issue.key, None)
            self._put_right(known)

    def _put_right(self, known: Collection[str]) -> None:
        """Solve what a forced repair disturbed, such as a printed name that now lies on a pad."""
        tried: set[str] = set()
        while self.going():
            issue = next((i for i in self.on_board if i.key not in known and i.key not in tried), None)
            if issue is None:
                return
            tried.add(issue.key)
            self.take(self.careful(issue, 5.0))


def force_all(
    board: Board,
    sheet: Schematic,
    keys: Collection[str] | None = None,
    seconds: float = math.inf,
    wanted: Callable[[], bool] = lambda: True,
    tell: Tell | None = None,
) -> Repairs:
    """Solve the problems of the board with these keys, or all of them, whatever has to move for that.

    The most important ones come first. When the thread is cancelled, what was found until then is returned."""
    others: set[str] = set()
    run = _ForcedRun(board, sheet, time.monotonic() + seconds, wanted, False, tell)
    try:
        run.begin(("pcb",))
        if keys is not None:
            others = {i.key for i in run.start} - set(keys)
            run.start = [i for i in run.start if i.key in keys]
        run.force(keys)
    except Cancelled:
        finished()
    result = run.result()
    result.left = [i for i in result.left if i.key not in others]  # nobody asked about those
    return result


__all__ = ["FORCEABLE", "can_force", "force", "force_all", "widened"]
