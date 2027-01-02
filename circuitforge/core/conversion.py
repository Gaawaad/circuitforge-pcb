"""Exchanges parts that were drawn in another program for parts of the library, in a drawing that stays as it was.

Each part is exchanged on its own. Pins that come to lie where the old ones were keep their wires. For the others
the last piece of wire is drawn again around what is in its way, or a label takes its place. A part is only
exchanged when all connections are the same afterwards; otherwise it stays as it was, with the reason.
"""

from __future__ import annotations

import contextlib
import heapq
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace

from .collection import CollectionError, collection
from .counterparts import Counterpart, NoCounterpart, counterpart
from .geometry import BBox, Point, bbox_overlap, bbox_union
from .library import footprint_library
from .model import natural_key, new_id
from .netlist import Netlist, PinRef, WireIndex, build_netlist, on_wire
from .ops import OperationError
from .project import Project
from .schematic import GRID, Label, NoConnect, PinType, Schematic, Symbol, SymbolDef, Wire
from .sheet_edits import attach
from .sheet_ops import SheetChanges, add_wires, preview
from .symbols import BLOCKS, is_supply, supply_symbol, symbol_library

#: Categories of the symbols that the readers of other programs make.
FOREIGN = ("Proteus", "Altium", "KiCad")
_MARGIN = 16 * GRID
_NEAR = 24 * GRID
_BEND, _CROSSING, _BESIDE = 3.0, 4.0, 8.0
_FARTHEST = 400.0
_TRIES = 6
_WAYS = ((1, 0), (-1, 0), (0, 1), (0, -1))
_OUTWARD = {0: (-1, 0), 90: (0, -1), 180: (1, 0), 270: (0, 1)}


@dataclass(slots=True)
class Converted:
    changes: SheetChanges = field(default_factory=dict)
    #: (reference, name of the library part)
    done: list[tuple[str, str]] = field(default_factory=list)
    #: (reference, why it stays as it was)
    kept: list[tuple[str, str]] = field(default_factory=list)
    #: pins such as U1.16 that the library part has and the old one had not
    missing: list[str] = field(default_factory=list)


def foreign(sch: Schematic) -> list[Symbol]:
    """Parts that were only drawn by another program, or made from a list of pins."""
    known = symbol_library()
    return [
        s
        for s in sch.parts
        if s.symbol.category in FOREIGN or (s.symbol.category == BLOCKS and s.symbol.name not in known)
    ]


def convert(
    sch: Schematic,
    ids: Collection[str] | None = None,
    pads: Callable[[Symbol], Collection[str] | None] = lambda _s: None,
    chosen: Mapping[str, Counterpart] | None = None,
    wanted: Callable[[], bool] = lambda: True,
) -> Converted:
    """Exchange parts for their counterparts in the library: those in ``ids``, or all that another program drew.

    ``pads`` gives the pads that a part has on the board, and ``chosen`` the library parts that the user picked.
    """
    result = Converted()
    parts = [s for s in sch.parts if s.id in ids] if ids is not None else foreign(sch)
    parts.sort(key=lambda s: -len(s.symbol.pins))  # small parts then adapt to the large ones
    known: dict[tuple, Counterpart | str] = {}
    now, nets = sch, build_netlist(sch)
    for part in parts:
        if not wanted():
            break
        found: Counterpart | str
        if chosen and part.id in chosen:
            found = chosen[part.id]
        else:
            own = pads(part)
            key = (
                part.symbol,
                part.value,
                part.ref.rstrip("0123456789"),
                part.footprint,
                part.pin_map,
                tuple(own or ()),
            )
            if key not in known:
                try:
                    known[key] = counterpart(part, own)
                except NoCounterpart as exc:
                    known[key] = str(exc)
            found = known[key]
        if isinstance(found, str):
            result.kept.append((part.ref, found))
            continue
        try:
            changes, now, nets = _exchanged(now, nets, part, found)
        except OperationError as exc:
            result.kept.append((part.ref, str(exc)))
            continue
        result.changes |= changes
        result.done.append((part.ref, found.symbol.name))
        result.missing += [f"{part.ref}.{n}" for n in found.missing]
    result.changes = {k: v for k, v in result.changes.items() if v is not None or k in sch.objects}
    result.done.sort(key=lambda d: natural_key(d[0]))
    result.kept.sort(key=lambda d: natural_key(d[0]))
    return result


def bring_footprints(project: Project) -> None:
    """Give a project the footprints of the parts collection that its parts name."""
    known = footprint_library().keys() | project.board.footprints.keys() | project.footprints.keys()
    for name in {s.footprint for s in project.schematic.parts if s.footprint} - known:
        with contextlib.suppress(CollectionError):
            if found := collection().footprint_named(name):
                project.footprints[name] = found


def exchange(sch: Schematic, part: Symbol, match: Counterpart) -> SheetChanges:
    """Put a library part in the place of another. Raises when a connection would change."""
    return _exchanged(sch, build_netlist(sch), part, match)[0]


def _exchanged(
    sch: Schematic, before: Netlist, part: Symbol, match: Counterpart
) -> tuple[SheetChanges, Schematic, Netlist]:
    """The changes, and the schematic and its nets after them."""
    opened: SheetChanges = {}
    if match.dropped:
        spots = {part.pin_position(p) for p in part.symbol.pins if p.number in match.dropped}
        opened = {m.id: None for m in sch.no_connects if m.sheet == part.sheet and m.position in spots}
        left = tuple(p for p in part.symbol.pins if p.number in match.pins)
        part = replace(part, symbol=replace(part.symbol, pins=left))
        sch = preview(sch, {**opened, part.id: part})
        before = build_netlist(sch)
    here = sch.on(part.sheet)
    near = _around(here, part)
    for place in (near, here) if len(near.objects) < len(here.objects) else (here,):
        for new in _placed(place, part, match):
            found = _Exchange(place, before, part, new, match).changes()
            if found is None:
                continue
            after = preview(sch, found)
            nets = build_netlist(after)
            if _same(before, nets, part, match):
                return opened | found, after, nets
    raise OperationError("there is no room for the library part without changing connections")


def _around(here: Schematic, part: Symbol) -> Schematic:
    """What is drawn near a part. On a large sheet this is much faster to work with than everything."""
    pins = [part.pin_position(p) for p in part.symbol.pins]
    boxes = [here.object_bbox(w) for w in here.wires if any(on_wire(p, w) for p in pins)]
    area = bbox_union(b for b in (here.object_bbox(part), *boxes) if b)
    assert area
    area = (area[0] - _NEAR, area[1] - _NEAR, area[2] + _NEAR, area[3] + _NEAR)
    return Schematic(
        {k: o for k, o in here.objects.items() if (b := here.object_bbox(o)) is None or bbox_overlap(b, area)}
    )


def _same(before: Netlist, after: Netlist, part: Symbol, match: Counterpart) -> bool:
    """Whether the same pins are joined, under the same names."""

    def key(pin: tuple[str, str]) -> tuple[str, str]:
        return (part.id, match.pins[pin[1]]) if pin[0] == part.id else pin

    old = {frozenset(key(p.key) for p in n.pins): n for n in before.nets if n.pins}
    new = {frozenset(p.key for p in n.pins): n for n in after.nets if n.pins}
    extra = {frozenset([(part.id, n)]) for n in (*match.unused, *match.missing)}
    if old.keys() != new.keys() - extra:
        return False
    return all(not net.named or (new[pins].named and new[pins].name == net.name) for pins, net in old.items())


# -- where the new part goes ---------------------------------------------------------------------------


def _outward(symbol: Symbol, angle: int) -> Point:
    dx, dy = _OUTWARD[angle % 360]
    (ax, ay), (bx, by) = symbol.to_sheet((0, 0)), symbol.to_sheet((dx * GRID, dy * GRID))
    return (bx - ax) // GRID, (by - ay) // GRID


def _placed(here: Schematic, part: Symbol, match: Counterpart) -> Iterable[Symbol]:
    """The new part in the places where its pins are closest to the old ones, the best first."""
    old = {match.pins[p.number]: (part.pin_position(p), _outward(part, p.angle)) for p in part.symbol.pins}
    mine = {p for p, _ in old.values()}
    boxes: list[BBox] = []
    others: list[Symbol | Label] = [*here.symbols, *here.labels]
    for other in others:
        if isinstance(other, Label):
            own = other.position in mine
        else:
            own = other.id == part.id or (
                other.symbol.power and any(other.pin_position(p) in mine for p in other.symbol.pins)
            )
        if not own and (box := here.object_bbox(other)):
            boxes.append(box)
    options: list[tuple[float, int, Symbol]] = []
    for turn in (0, 90, 180, 270):
        for mirrored in (False, True):
            base = replace(
                part,
                symbol=match.symbol,
                position=(0, 0),
                rotation=turn,
                mirrored=mirrored,
                pin_map=match.pin_map,
                footprint=match.footprint,
            )
            pins = {p.number: (base.pin_position(p), _outward(base, p.angle)) for p in match.symbol.pins}
            votes = Counter((old[n][0][0] - pins[n][0][0], old[n][0][1] - pins[n][0][1]) for n in old)
            turned = sum(pins[n][1] != old[n][1] for n in old)
            for (x, y), _ in votes.most_common(12):
                # Every pin that stays in its place keeps its wire, so those count more than how far the others go.
                away = 0.0
                for n, (p, _) in old.items():
                    dx, dy = abs(pins[n][0][0] + x - p[0]), abs(pins[n][0][1] + y - p[1])
                    away += min(6.0, (dx + dy) / GRID + (dx > 0))
                cost = away + 5 * turned + (turn != 0) + 2 * mirrored
                options.append((cost, len(options), replace(base, position=(x, y))))
    options.sort(key=lambda o: o[:2])
    ranked = []
    for cost, number, new in options[:40]:
        box = here.object_bbox(new)
        assert box
        inner = (box[0] + 1, box[1] + 1, box[2] - 1, box[3] - 1)
        cost += 40 * sum(bbox_overlap(inner, b) for b in boxes)
        ranked.append((cost, number, new))
    ranked.sort(key=lambda o: o[:2])
    return [new for _, _, new in ranked[:_TRIES]]


# -- drawing the wires again ---------------------------------------------------------------------------


class _Exchange:
    """One attempt with the part in one place."""

    def __init__(self, here: Schematic, before: Netlist, part: Symbol, new: Symbol, match: Counterpart) -> None:
        self.here, self.before, self.part, self.new, self.match = here, before, part, new, match
        self.now = here  # the sheet as it becomes
        self.made: SheetChanges = {}
        self.spots = {part.pin_position(p) for p in part.symbol.pins}
        self.kept: set[Point] = set()  # where other pins' wires have to go, so those places must stay

    def _do(self, changes: SheetChanges) -> None:
        self.made |= changes
        self.now = preview(self.now, changes)

    def changes(self) -> SheetChanges | None:
        part, new, match = self.part, self.new, self.match
        self.now = preview(self.here, {part.id: None})
        at = {p.number: new.pin_position(p) for p in match.symbol.pins}
        way = {p.number: _outward(new, p.angle) for p in match.symbol.pins}
        moved = [
            (match.pins[p.number], part.pin_position(p), _outward(part, p.angle))
            for p in part.symbol.pins
            if part.pin_position(p) != at[match.pins[p.number]]
        ]
        old_spots = {part.pin_position(p): at[match.pins[p.number]] for p in part.symbol.pins}
        supply = {p.number: p.type in (PinType.POWER_IN, PinType.POWER_OUT) for p in match.symbol.pins}
        ends: dict[str, Point | None] = {}  # pin of the new part -> where its wire has to go
        signs: list[tuple[str, str, SymbolDef | None]] = []
        for pin, spot, side in moved:
            if self._extended(spot, at[pin], way[pin]):
                continue
            far = (abs(spot[0] - at[pin][0]) + abs(spot[1] - at[pin][1])) > 6 * GRID or side != way[pin]
            end = self._rip(spot)
            self.kept.add(end)
            marks = [m for m in self.now.no_connects if m.position == end]
            if marks:
                self._do({m.id: None for m in marks[1:]} | {marks[0].id: replace(marks[0], position=at[pin])})
                ends[pin] = None
                continue
            found = self._only_signs(end)
            if found and (far or end == spot):
                self._do({s.id: None for s in found})
                sign = found[0]
                name = sign.value if isinstance(sign, Symbol) else sign.text
                power = sign.symbol if isinstance(sign, Symbol) else None
                if power is None and is_supply(name) and supply.get(pin):
                    power = supply_symbol(name)
                signs.append((pin, name, power))
                ends[pin] = None
                continue
            if end != spot and end in old_spots:  # two pins of this part were joined directly
                ends[pin] = old_spots[end]
            else:
                ends[pin] = end if self._anything(end) else None
        self._do({new.id: new})
        if not self._clear(at):
            return None
        for pin in match.unused:
            mark = NoConnect(new_id("ncm"), at[pin], new.sheet)
            self._do({mark.id: mark})
        todo = [(abs(q[0] - at[p][0]) + abs(q[1] - at[p][1]), p, q) for p, q in ends.items() if q and q != at[p]]
        unrouted: list[tuple[str, Point]] = []
        for _, pin, end in sorted(todo):
            path = self._way(at[pin], way[pin], end, set(at.values()) - {at[pin], end})
            if path is not None:
                self._do(add_wires(path, new.sheet))
            else:
                unrouted.append((pin, end))
        refs = {p.number: PinRef(new, p) for p in match.symbol.pins}
        back = {v: k for k, v in match.pins.items()}
        try:
            for pin, end in unrouted:
                net = self.before.by_pin[part.id, back[pin]]
                sign_of = next((s.symbol for s in net.power if s.value == net.name), None)
                self._do(attach(self.now, refs[pin], net.name, sign_of))
                there = build_netlist(self.now)
                others = [
                    n
                    for n in there.nets
                    if any(r.spot == (new.sheet, end) for r in n.pins) or any(on_wire(end, w) for w in n.wires)
                ]
                if others and net.name not in others[0].names:
                    made = Label(new_id("lbl"), end, net.name, 0, new.sheet)
                    self._do({made.id: made})
            for pin, name, power in signs:
                self._do(attach(self.now, refs[pin], name, power))
        except OperationError:
            return None
        return {k: v for k, v in self.made.items() if v is not None or k in self.here.objects}

    # -- taking wires away ---------------------------------------------------------------------

    def _at(self, p: Point) -> list[object]:
        """What else is at a point, apart from wires."""
        marks: list[Label | NoConnect] = [*self.now.labels, *self.now.no_connects]
        found: list[object] = [x for x in marks if x.position == p]
        found += [s for s in self.now.symbols if any(s.pin_position(q) == p for q in s.symbol.pins)]
        return found

    def _anything(self, p: Point) -> bool:
        return bool(self._at(p)) or any(on_wire(p, w) for w in self.now.wires)

    def _only_signs(self, p: Point) -> list[Symbol | Label]:
        """The labels and supply symbols at a point, when nothing else is there and all say the same."""
        there = self._at(p)
        signs = [o for o in there if isinstance(o, Label) or (isinstance(o, Symbol) and o.symbol.power)]
        names = {o.value if isinstance(o, Symbol) else o.text for o in signs}
        if len(signs) != len(there) or len(names) != 1 or any(on_wire(p, w) for w in self.now.wires):
            return []
        return sorted(signs, key=lambda o: isinstance(o, Label))

    def _extended(self, spot: Point, pin: Point, way: Point) -> bool:
        """Lengthen the wire at an old pin, when the new pin is straight behind it. Everything else stays as it was."""
        dx, dy = spot[0] - pin[0], spot[1] - pin[1]
        ahead = dx * way[1] == dy * way[0] and dx * way[0] + dy * way[1] > 0
        wires = [w for w in self.now.wires if on_wire(spot, w)]
        if not ahead or not wires:
            return False
        stub = Wire(new_id("wir"), pin, spot, self.new.sheet)
        between = [p for p in self._contacts() - {spot} if on_wire(p, stub)]
        if between or any(on_wire(w.start, stub) and on_wire(w.end, stub) for w in wires):
            return False
        only = wires[0]
        straight = (only.start[0] == only.end[0]) == (way[0] == 0) and (only.start[1] == only.end[1]) == (way[1] == 0)
        if len(wires) == 1 and not self._at(spot) and spot in (only.start, only.end) and straight:
            far = only.end if only.start == spot else only.start
            self._do({only.id: replace(only, start=pin, end=far)})
        else:
            self._do({stub.id: stub})
        return True

    def _rip(self, start: Point) -> Point:
        """Take away the wire from an old pin to the first thing that it meets, and say where that is."""
        at = start
        for _ in range(200):
            wires = [w for w in self.now.wires if on_wire(at, w)]
            if (
                (at != start and at in self.spots | self.kept)
                or self._at(at)
                or len(wires) != 1
                or at not in (wires[0].start, wires[0].end)
            ):
                return at
            wire = wires[0]
            far = wire.end if wire.start == at else wire.start
            on = [p for p in self._contacts() if p not in (at, far) and on_wire(p, wire)]
            dots = [j.id for j in self.now.junctions if j.position == at]
            if on:
                near = min(on, key=lambda p: abs(p[0] - at[0]) + abs(p[1] - at[1]))
                self._do({wire.id: replace(wire, start=near, end=far)} | dict.fromkeys(dots))
                return near
            self._do({wire.id: None} | dict.fromkeys(dots))
            at = far
        return at

    def _contacts(self) -> set[Point]:
        found = {p for w in self.now.wires for p in (w.start, w.end)}
        found |= {s.pin_position(p) for s in self.now.symbols for p in s.symbol.pins}
        return (
            found
            | self.spots
            | self.kept
            | {x.position for x in self.now.labels}
            | {x.position for x in self.now.no_connects}
            | {x.position for x in self.now.junctions}
        )

    # -- a new way -----------------------------------------------------------------------------

    def _clear(self, at: Mapping[str, Point]) -> bool:
        """Whether no new pin lies on something that it did not belong to before."""
        netlist = build_netlist(self.now)
        back = {v: k for k, v in self.match.pins.items()}
        for pin in at:
            net = netlist.by_pin[self.new.id, pin]
            allowed: set[tuple[str, str]] = set()
            if pin in back:
                allowed = {
                    (k, self.match.pins[n]) if k == self.part.id else (k, n)
                    for k, n in (p.key for p in self.before.by_pin[self.part.id, back[pin]].pins)
                }
            if any(p.key not in allowed for p in net.pins if p.key != (self.new.id, pin)):
                return False
            if pin not in back and (net.wires or net.labels or net.power):
                return False
        return True

    def _way(self, start: Point, out: Point, goal: Point, own: set[Point]) -> list[Point] | None:
        """The cheapest way from a pin to a point, with few bends and crossings."""
        netlist = build_netlist(self.now)
        mine = next(
            (n for n in netlist.nets if any(r.position == start and r.symbol.id == self.new.id for r in n.pins)), None
        )
        there = [n for n in netlist.nets if any(on_wire(goal, w) for w in n.wires)]
        there += [n for n in netlist.nets if any(r.position == goal for r in n.pins)]
        same = {id(n) for n in (mine, *there) if n}
        if any(on_wire(start, w) for n in there for w in n.wires):
            return []  # the new pin lies on the wire already
        x0, x1 = min(start[0], goal[0]) - _MARGIN, max(start[0], goal[0]) + _MARGIN
        y0, y1 = min(start[1], goal[1]) - _MARGIN, max(start[1], goal[1]) + _MARGIN
        window: BBox = (x0, y0, x1, y1)
        solid: set[Point] = set(own)
        goals: list[Wire] = []
        foreign: list[Wire] = []
        for net in netlist.nets:
            pins = {r.position for r in net.pins}
            if id(net) in same:
                solid |= pins - {start, goal}
                goals += net.wires
                continue
            solid |= pins | {p for w in net.wires for p in (w.start, w.end)} | {x.position for x in net.labels}
            solid |= {s.pin_position(p) for s in net.power for p in s.symbol.pins}
            foreign += net.wires
        solid |= {m.position for m in self.now.no_connects}
        solid -= {start, goal}
        near = [p for p in solid if _inside(p, window)]
        xs = sorted({*range(-(-x0 // GRID) * GRID, x1 + 1, GRID), start[0], goal[0], *(p[0] for p in near)})
        ys = sorted({*range(-(-y0 // GRID) * GRID, y1 + 1, GRID), start[1], goal[1], *(p[1] for p in near)})
        column, row = {x: i for i, x in enumerate(xs)}, {y: i for i, y in enumerate(ys)}
        bodies = [s.body() for s in self.now.symbols if not s.symbol.power]
        bodies = [b for b in bodies if bbox_overlap(b, window)]
        drawn: list[Symbol | Label] = [*self.now.symbols, *self.now.labels]
        beside = [b for o in drawn if (b := self.now.object_bbox(o))]
        beside = [b for b in beside if bbox_overlap(b, window)]
        others, joined = WireIndex(foreign), WireIndex(goals)
        sheet = self.new.sheet
        costs: dict[tuple[Point, Point], float] = {(start, out): 0.0}
        came: dict[tuple[Point, Point], tuple[Point, Point] | None] = {(start, out): None}
        queue = [(0.0, 0.0, start, out)]
        seen: dict[Point, tuple[bool, float, str]] = {}

        def look(p: Point) -> tuple[bool, float, str]:
            """Whether a point is blocked, what it costs, and the directions of other wires there."""
            if p not in seen:
                blocked = p in solid or any(b[0] < p[0] < b[2] and b[1] < p[1] < b[3] for b in bodies)
                crossed = ""
                for w in others.through((sheet, p)):
                    crossed += "h" if w.start[1] == w.end[1] else "v" if w.start[0] == w.end[0] else "hv"
                more = _BESIDE * any(b[0] < p[0] < b[2] and b[1] < p[1] < b[3] for b in beside)
                more += _BESIDE / 2 * any(_on_edge(p, b) for b in bodies)
                seen[p] = blocked, more + _CROSSING * bool(crossed), crossed
            return seen[p]

        while queue:
            _, cost, at, way = heapq.heappop(queue)
            if cost > costs[at, way]:
                continue
            if at != start and (at == goal or joined.through((sheet, at))):
                path = [at]
                step = came[at, way]
                while step:
                    path.append(step[0])
                    step = came[step]
                return _corners(path[::-1])
            for turn in _WAYS:
                if turn == (-way[0], -way[1]) or (turn != way and look(at)[2]):
                    continue  # a corner on another wire would join the two
                i, j = column[at[0]] + turn[0], row[at[1]] + turn[1]
                if not (0 <= i < len(xs) and 0 <= j < len(ys)):
                    continue
                then = (xs[i], ys[j])
                blocked, more, crossed = look(then)
                if (blocked or ("h" if turn[0] else "v") in crossed) and then != goal:
                    continue
                total = cost + (abs(then[0] - at[0]) + abs(then[1] - at[1])) / GRID + more + _BEND * (turn != way)
                if total > _FARTHEST or total >= costs.get((then, turn), 1e9):
                    continue
                costs[then, turn], came[then, turn] = total, (at, way)
                guess = (abs(goal[0] - then[0]) + abs(goal[1] - then[1])) / GRID if not goals else 0.0
                heapq.heappush(queue, (total + guess, total, then, turn))
        return None


def _inside(p: Point, b: BBox) -> bool:
    return b[0] <= p[0] <= b[2] and b[1] <= p[1] <= b[3]


def _on_edge(p: Point, b: BBox) -> bool:
    return _inside(p, b) and (p[0] in (b[0], b[2]) or p[1] in (b[1], b[3]))


def _corners(path: list[Point]) -> list[Point]:
    return [
        p
        for n, p in enumerate(path)
        if n in (0, len(path) - 1)
        or not (path[n - 1][0] == p[0] == path[n + 1][0] or path[n - 1][1] == p[1] == path[n + 1][1])
    ]


__all__ = ["FOREIGN", "Converted", "bring_footprints", "convert", "exchange", "foreign"]
