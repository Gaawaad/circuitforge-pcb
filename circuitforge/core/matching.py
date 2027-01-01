"""Makes the traces of a group equally long.

The shorter ones get waves: the trace leaves its line at 45°, runs to the side
and comes back. How far it goes to the side is worked out from the missing
length, so the result is exact. A wave has fixed proportions, by which it is
known again later: matching once more begins with taking the old waves out.

Everything is tried on a copy with the exact shapes, and what makes a rule check
worse is not used.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass, field, replace

from .autoroute import _Room, via_sizes
from .checks import Severity
from .connectivity import Connectivity, analyse, copper_items
from .effects import Checked, check_board, compare_boards
from .geometry import Point, Shape, bbox_of, bbox_overlap, dist
from .lengths import Spot, Stretch, group_nets, group_status, measure, trace_of
from .model import Board, Changes, Layer, Net, Trace, new_id
from .ops import OperationError
from .pacing import breathe
from .rules import DiffPair, LengthGroup

#: A wave as high as twice its corners gains this much for each unit of height; corners cost some length.
_CORNER = 8 - 4 * math.sqrt(2)
_FLAT = 2 * math.sqrt(2) - 2
#: Rounding of slanted waves, when they are looked for.
_NEAR = 20
#: Problems that changing a length may cause for the moment.
_LENGTHS = ("length-mismatch", "pair-skew")
#: Waves that make up for the corners of a pair reach this far to the side.
PAIR_WAVES = 1_500_000
#: Waves are at most this many times as high as their lines are apart, unless that is not enough.
USUAL = 3
_CLOSE = 1_000  # a length that is this close is right


@dataclass(slots=True)
class Matched:
    changes: Changes = field(default_factory=dict)
    longer: dict[str, float] = field(default_factory=dict)  # name of a net -> how much longer it is now
    left: dict[str, str] = field(default_factory=dict)  # name of a net -> why it does not have the right length

    @property
    def text(self) -> str:
        rows = [f"{name} {way / 1e6:+.2f} mm" for name, way in self.longer.items()]
        text = ", ".join(rows[:8]) + (f" and {len(rows) - 8} more" if len(rows) > 8 else "")
        text = f"Match lengths: {text}" if rows else "Match lengths"
        return f"{text}. {_reasons(self.left)}" if self.left else text


def match_group(board: Board, group: LengthGroup, wanted: Callable[[], bool] = lambda: True) -> Matched:
    """Give all nets of a group the same length. ``board`` is left alone.

    Raises :class:`OperationError` when there is nothing to do, or nothing can be done."""
    nets = group_nets(board, group.id)
    if len(nets) < 2 and group.target is None:
        raise OperationError(f"The group {group.name} needs at least two nets")
    before = group_status(board, group)
    if before.matched:
        raise OperationError(f"The traces of {group.name} are equally long already")
    unrouted = {r.net.name: "not completely routed" for r in before.rows if r.route is None}
    if len(unrouted) == len(nets):
        raise OperationError(f"The nets of {group.name} are not routed yet. Lengths can be matched after that")
    if group.target is None and len(nets) - len(unrouted) < 2:
        raise OperationError(f"Only one net of {group.name} is completely routed. Route the others first")
    work = _Work(board, group)
    ready = [r.net for r in before.rows if r.route]
    # Without the old waves, the longest trace is the one that needs none.
    work.straighten([n.id for n in ready])
    routes = measure(work.board, [n.id for n in ready])
    target = float(group.target or max(r.length for r in routes.values()))
    for net in sorted(ready, key=lambda n: (routes[n.id].length, n.name)):
        if not wanted():
            break
        work.lengthen(net, target)
    after = {r.net.id: r for r in group_status(work.board, group).rows}
    result = Matched(_difference(board, work.board), left=dict(unrouted))
    for row in before.rows:
        now = after[row.net.id]
        if not row.route or not now.route:
            continue
        gain = now.route.length - row.route.length
        if abs(gain) > _CLOSE:
            result.longer[row.net.name] = gain
        if abs(now.route.length - target) > group.tolerance + 500:
            result.left[row.net.name] = _why(now.route.length - target)
    if not result.changes:
        raise OperationError(f"Nothing could be changed. {_reasons(result.left)}")
    return result


def match_net(board: Board, net_id: str) -> Matched:
    """Make one net as long as the rest of its group, and leave the others alone."""
    net = board.objects.get(net_id)
    group = board.rules.length_group(net.length_group) if isinstance(net, Net) else None
    if not isinstance(net, Net) or group is None:
        raise OperationError("The net is in no length group")
    status = group_status(board, group)
    row = next(r for r in status.rows if r.net.id == net_id)
    if row.route is None:
        raise OperationError(f"{net.name} is not completely routed")
    if row.fits:
        raise OperationError(f"{net.name} has the right length already")
    work = _Work(board, group)
    work.straighten([net_id])
    work.lengthen(net, status.target)
    length = measure(work.board, [net_id])[net_id].length
    if abs(length - status.target) > group.tolerance + 500:
        raise OperationError(f"{net.name}: {_why(length - status.target)}")
    return Matched(_difference(board, work.board), {net.name: length - row.route.length})


def match_pair(board: Board, pair: DiffPair) -> Matched:
    """Make both traces of a differential pair equally long, with waves on the shorter one."""
    before = measure(board, pair.nets)
    if len(before) < 2:
        raise OperationError(f"Both nets of {pair.name} have to be routed first")
    lengths = [before[n].length for n in pair.nets]
    if abs(lengths[0] - lengths[1]) <= pair.tolerance + 500:
        raise OperationError(f"The traces of {pair.name} are equally long already")
    work = _Work(board, LengthGroup(pair.id, pair.name, tolerance=pair.tolerance, height=PAIR_WAVES))
    work.straighten(pair.nets)
    routes = measure(work.board, pair.nets)
    short, long = sorted(pair.nets, key=lambda n: routes[n].length)
    net = work.board.objects[short]
    assert isinstance(net, Net)
    work.lengthen(net, routes[long].length)
    routes = measure(work.board, pair.nets)
    rest = routes[short].length - routes[long].length
    if abs(rest) > pair.tolerance + 500:
        raise OperationError(f"{net.name}: {_why(rest)}. There is no room for waves beside {pair.name}")
    gains = {board.net_name(n): routes[n].length - before[n].length for n in pair.nets}
    return Matched(_difference(board, work.board), {n: g for n, g in gains.items() if abs(g) > _CLOSE})


def remove_waves(board: Board, nets: Collection[str]) -> Changes:
    """Changes that take the waves out of the traces of some nets again."""
    if not (changes := _straight(board, nets)):
        raise OperationError("These traces have no waves")
    copy = _with(board, changes)
    effect = compare_boards(check_board(board), check_board(copy))
    if effect.missing[1] > effect.missing[0] or any(
        i.severity is Severity.ERROR and i.code not in _LENGTHS for i in effect.new
    ):
        raise OperationError("Something is in the way of the straight traces now, so the waves have to stay")
    return changes


def _why(rest: float) -> str:
    return f"{abs(rest) / 1e6:.2f} mm too {'long' if rest > 0 else 'short'}"


def _reasons(left: dict[str, str]) -> str:
    """What is left to do, with one piece of advice for each kind."""
    rows = [f"{name} is {reason}" for name, reason in left.items()]
    text = ", ".join(rows[:8]) + (f" and {len(rows) - 8} more are not right" if len(rows) > 8 else "") + "."
    if any(r.endswith("short") for r in left.values()):
        text += " There is no room for more waves: move other copper away, or allow higher waves."
    if any(r.endswith("long") for r in left.values()):
        text += " What is too long needs a shorter way, or the group a larger length."
    return text


def _difference(old: Board, new: Board) -> Changes:
    changes: Changes = {k: v for k, v in new.objects.items() if old.objects.get(k) != v}
    return changes | {k: None for k in old.objects if k not in new.objects}


def _with(board: Board, changes: Changes) -> Board:
    copy = Board(dict(board.objects))
    copy.apply(changes)
    return copy


# -- the form of a wave --------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Form:
    """The proportions of the waves on a trace. ``pitch`` is the distance between the middles of two lines."""

    pitch: int

    @property
    def corner(self) -> float:
        return self.pitch / 4

    def gain(self, height: float) -> float:
        """How much longer a trace gets by a wave."""
        return height * _FLAT if height < 2 * self.corner else 2 * height - _CORNER * self.corner

    def height(self, gain: float) -> float:
        low = 2 * self.corner * _FLAT
        return gain / _FLAT if gain < low else (gain + _CORNER * self.corner) / 2

    def points(self, height: float) -> list[Spot]:
        """Along the trace and to its side, from where the wave leaves the line to where it comes back."""
        h, c = height, self.corner
        if h < 2 * c:
            return [(0, 0), (h, h), (2 * h, h), (3 * h, 0)]
        return [(0, 0), (c, c), (c, h - c), (2 * c, h), (4 * c, h), (5 * c, h - c), (5 * c, c), (6 * c, 0)]


@dataclass(frozen=True, slots=True)
class _Wave:
    at: float  # where it begins, from the start of the trace
    side: int  # 1 is left of the trace, -1 right
    height: float


def _placed(trace: Trace, wave: _Wave, form: _Form) -> list[Point]:
    (x, y), length = trace.start, dist(trace.start, trace.end)
    ux, uy = (trace.end[0] - x) / length, (trace.end[1] - y) / length
    result = []
    for along, aside in form.points(wave.height):
        a, b = wave.at + along, aside * wave.side
        result.append((round(x + a * ux - b * uy), round(y + a * uy + b * ux)))
    return result


def _drawn(trace: Trace, waves: list[_Wave], form: _Form) -> Changes:
    """The trace with its waves. The first piece keeps the id."""
    points = [trace.start]
    for wave in sorted(waves, key=lambda w: w.at):
        points += _placed(trace, wave, form)
    points.append(trace.end)
    points = [p for k, p in enumerate(points) if not k or p != points[k - 1]]
    changes: Changes = {}
    for k, (a, b) in enumerate(zip(points, points[1:], strict=False)):
        key = new_id("trc") if k else trace.id
        changes[key] = replace(trace, id=key, start=a, end=b)
    return changes


# -- adding waves --------------------------------------------------------------


class _Work:
    """A copy of the board on which the nets of one group are changed one after another."""

    def __init__(self, board: Board, group: LengthGroup) -> None:
        self.board, self.group = _with(board, {}), group
        self.now: Checked = check_board(self.board)

    def straighten(self, nets: Collection[str]) -> None:
        """Take out all old waves, or as many of them as nothing else is in the way of."""
        if self.try_changes(_straight(self.board, nets)):
            return
        left = list(nets)
        while left:  # the waves of one net can reach into those of another one, which has to go first
            done = [n for n in left if self.try_changes(_straight(self.board, {n}))]
            if not done:
                break
            left = [n for n in left if n not in done]

    def try_changes(self, changes: Changes) -> bool:
        """Make changes, unless they cause a problem."""
        if not changes:
            return False
        copy = _with(self.board, changes)
        checked = check_board(copy)
        effect = compare_boards(self.now, checked)
        if effect.missing[1] > effect.missing[0] or any(
            i.severity is not Severity.INFO and i.code not in _LENGTHS for i in effect.new
        ):
            return False
        self.board, self.now = copy, checked
        return True

    def lengthen(self, net: Net, target: float) -> None:
        """Add waves until the net is as long as ``target``, or as close to it as there is room."""
        barred: set[str] = set()  # traces whose waves turned out to do harm
        for _ in range(6):
            route = measure(self.board, [net.id]).get(net.id)
            if route is None or target - route.length < _CLOSE:
                return
            changes, used = self._waves(net.id, route.stretches, target - route.length, barred)
            if not changes:
                return
            # Waves do not get waves of their own.
            barred |= set(changes) if self.try_changes(changes) else used

    def _waves(
        self, net: str, stretches: tuple[Stretch, ...], missing: float, barred: Collection[str]
    ) -> tuple[Changes, set[str]]:
        """Waves on the longest straight parts first, and all of one height. High ones only where it takes them."""
        conn = analyse(self.board)
        for usual in (True, False):
            found, total = self._found(conn, net, stretches, missing, barred, usual)
            if total >= missing:
                break
        by_trace: dict[str, tuple[Trace, list[_Wave], _Form]] = {}
        for trace, wave, form, side in _levelled(found, missing):
            # Something small may lie inside a high wave and be in the way of a lower one.
            if side.fits(_placed(trace, wave, form)):
                by_trace.setdefault(trace.id, (trace, [], form))[1].append(wave)
        changes: Changes = {}
        for trace, waves, form in by_trace.values():
            changes |= _drawn(trace, waves, form)
        return changes, set(by_trace)

    def _found(
        self,
        conn: Connectivity,
        net: str,
        stretches: tuple[Stretch, ...],
        missing: float,
        barred: Collection[str],
        usual: bool,
    ) -> tuple[list[tuple[Trace, _Wave, _Form, _Side]], float]:
        own = [i for i in copper_items(self.board) if i.net == net]
        limit = self.board.net_limits(net).clearance or 0
        found: list[tuple[Trace, _Wave, _Form, _Side]] = []
        total = 0.0
        #: copper of this net that waves have to keep away from, with the trace that it comes from
        near: list[tuple[str, Shape, frozenset[Layer]]] = [(i.owner, i.shape, i.layers) for i in own]
        for stretch in sorted(stretches, key=lambda s: (-round(s.length), s.trace, s.start)):
            if stretch.trace in barred:
                continue
            trace = trace_of(self.board, stretch)
            gap = max(limit, self.group.gap or 2 * trace.width)
            form = _Form(trace.width + gap)
            if stretch.length < 2 * form.pitch:
                break
            side = _Side(self.board, conn, net, trace, near, gap, self.group.height)
            most = min(self.group.height, USUAL * form.pitch) if usual else self.group.height
            for wave in _room_for(side, stretch, form, most, missing - total):
                found.append((trace, wave, form, side))
                total += form.gain(wave.height)
                near += [
                    (f"{trace.id}~", Shape(line, trace.width // 2), frozenset((trace.layer,)))
                    for line in _lines(_placed(trace, wave, form))
                ]
            if total >= missing:
                break
        return found, total


def _lines(points: list[Point]) -> list[tuple[Point, Point]]:
    return [(a, b) for a, b in zip(points, points[1:], strict=False) if a != b]


class _Side:
    """Tells whether there is room beside a trace."""

    def __init__(
        self,
        board: Board,
        conn: Connectivity,
        net: str,
        trace: Trace,
        near: list[tuple[str, Shape, frozenset[Layer]]],
        gap: int,
        height: int,
    ) -> None:
        window = bbox_of((trace.start, trace.end), height)
        self.room = _Room(board, conn, net, trace.width, via_sizes(board, net)[0], window)
        self.trace, self.gap = trace, gap
        self.own = [s for owner, s, on in near if owner != trace.id and trace.layer in on]

    def fits(self, points: list[Point]) -> bool:
        breathe()
        lines = _lines(points)
        radius, on = self.trace.width // 2, (self.trace.layer,)
        shapes = [Shape(line, radius) for line in lines]
        if not all(self.room.fits(s, on) for s in shapes):
            return False
        # The first and the last piece touch the trace itself, so only the others keep a distance to its net.
        gap = self.gap - 100
        for shape in shapes[1:-1]:
            x0, y0, x1, y1 = shape.bbox
            box = (x0 - gap, y0 - gap, x1 + gap, y1 + gap)
            if any(bbox_overlap(box, s.bbox) and shape.distance(s) < gap for s in self.own):
                return False
        return True


def _room_for(side: _Side, stretch: Stretch, form: _Form, most: int, missing: float) -> list[_Wave]:
    """Waves as high as they can be along a stretch: all that fit, or the ones around its middle that are enough."""
    trace, pitch = side.trace, form.pitch
    begin, end = sorted((dist_to(trace, stretch.start), dist_to(trace, stretch.end)))
    last = end - pitch / 2 - 1.5 * pitch
    at = begin + pitch / 2 + (last - begin - pitch / 2) % (2 * pitch) / 2  # as much is left at one end as at the other
    waves: list[_Wave] = []
    while at <= last:
        best = max(
            (_Wave(at, sign, _highest(side, at, sign, form, most)) for sign in (1, -1)),
            key=lambda w: (round(w.height, -4), w.side == (waves[-1].side if waves else 1)),
        )
        if best.height < form.corner:
            at += pitch / 2
            continue
        waves.append(best)
        at += 2 * pitch
    middle = (begin + end) / 2 - 0.75 * pitch
    for count in range(1, len(waves) + 1):
        groups = [waves[k : k + count] for k in range(len(waves) - count + 1)]
        if enough := [g for g in groups if sum(form.gain(w.height) for w in g) >= missing]:
            return min(enough, key=lambda g: abs((g[0].at + g[-1].at) / 2 - middle))
    return waves


def dist_to(trace: Trace, spot: Spot) -> float:
    return math.dist(trace.start, spot)


def _highest(side: _Side, at: float, sign: int, form: _Form, most: int) -> float:
    def fits(height: float) -> bool:
        return side.fits(_placed(side.trace, _Wave(at, sign, height), form))

    if fits(most):
        return most
    low, high = 0.0, float(most)
    while high - low > max(10_000, most / 100):
        middle = (low + high) / 2
        low, high = (middle, high) if fits(middle) else (low, middle)
    return low


def _levelled(
    found: list[tuple[Trace, _Wave, _Form, _Side]], missing: float
) -> list[tuple[Trace, _Wave, _Form, _Side]]:
    """The waves cut to one height with which they gain exactly what is missing."""
    if sum(form.gain(w.height) for _, w, form, _ in found) <= missing:
        return found
    low, high = 0.0, max(w.height for _, w, _, _ in found)
    for _ in range(60):
        middle = (low + high) / 2
        if sum(form.gain(min(w.height, middle)) for _, w, form, _ in found) < missing:
            low = middle
        else:
            high = middle
    return [(t, replace(w, height=min(w.height, high)), f, s) for t, w, f, s in found]


# -- taking waves out ----------------------------------------------------------


def _straight(board: Board, nets: Collection[str]) -> Changes:
    """Draw the traces of some nets without the waves that this module made."""
    changes: Changes = {}
    joints = board.joints()
    by_net: dict[str, list[Trace]] = defaultdict(list)
    for trace in board.traces:
        if trace.net in nets:
            by_net[trace.net or ""].append(trace)
    for traces in by_net.values():
        left = {t.id: t for t in traces}

        def beyond(trace: Trace, at: Point, left: dict[str, Trace] = left) -> Trace | None:
            """The only trace that goes on where this one ends."""
            others = [k for k in joints.ends.get((at, trace.layer), ()) if k != trace.id]
            if joints.holders.get((at, trace.layer)) or len(others) != 1 or others[0] not in left:
                return None
            other = left[others[0]]
            return other if other.width == trace.width else None

        while left:
            first = left[min(left)]
            chain, points = [first], [first.start, first.end]
            for forward in (True, False):
                while following := beyond(chain[-1 if forward else 0], points[-1 if forward else 0]):
                    if following in chain:
                        break
                    at = points[-1 if forward else 0]
                    far = following.end if following.start == at else following.start
                    chain.insert(len(chain) if forward else 0, following)
                    points.insert(len(points) if forward else 0, far)
            for trace in chain:
                left.pop(trace.id, None)
            if len(points) - 1 != len(chain) or (kept := _without_waves(points)) == points:
                continue
            for trace in chain:
                changes[trace.id] = None
            for k, (a, b) in enumerate(_lines(kept)):
                changes[chain[k].id] = replace(first, id=chain[k].id, start=a, end=b)
    return changes


def _without_waves(points: list[Point]) -> list[Point]:
    points = list(points)
    k = 1
    while k < len(points) - 4:
        count = next((n for n in (8, 4) if k + n < len(points) and _is_wave(points[k - 1 : k + n + 1])), 0)
        if count:
            # Both ends lie on the line, so they are corners no longer, unless the next wave begins there.
            del points[k : k + count]
        else:
            k += 1
    return points


def _is_wave(points: list[Point]) -> bool:
    """Whether the points between the first and the last are a wave on a straight line."""
    (ax, ay), (bx, by) = points[1], points[-2]
    length = math.hypot(bx - ax, by - ay)
    if length < 1:
        return False
    ux, uy = (bx - ax) / length, (by - ay) / length
    flat = [((x - ax) * ux + (y - ay) * uy, (y - ay) * ux - (x - ax) * uy) for x, y in points]
    # Far away, a rounded coordinate of the short wave counts many times.
    if any(abs(aside) > _NEAR + 3 * abs(along) / length for along, aside in (flat[0], flat[-1])):
        return False
    if flat[0][0] >= 0 or flat[-1][0] <= length:
        return False
    height = max(abs(q[1]) for q in flat[1:-1])
    if min(q[1] for q in flat[1:-1]) < -_NEAR and max(q[1] for q in flat[1:-1]) > _NEAR:
        return False
    # A low wave is three times as long as high, a high one six times as long as its corners.
    form = _Form(round(length * 2 / 3)) if len(points) == 10 else _Form(4 * round(height))
    if len(points) == 10 and height < 2 * form.corner - _NEAR:
        return False
    model = form.points(height)
    return len(model) == len(points) - 2 and all(
        abs(p[0] - q[0]) <= _NEAR and abs(abs(p[1]) - q[1]) <= _NEAR for p, q in zip(flat[1:-1], model, strict=True)
    )


__all__ = ["Matched", "match_group", "match_net", "match_pair", "remove_waves"]
