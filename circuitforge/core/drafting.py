"""Draws a schematic from a list of parts and connections.

Parts are placed next to what they are connected to, short connections become
wires, supplies get their symbols, and long connections get labels. At the end
the nets of the drawing are worked out again and compared with the list, so
a drawing never says something else than the list it was made from.
"""

from __future__ import annotations

import heapq
import re
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field, replace

from .counterparts import Counterpart
from .geometry import Point
from .library import footprint_library
from .model import natural_key, new_id
from .netlist import build_netlist
from .ops import OperationError, next_reference
from .schematic import GRID, Label, NoConnect, Schematic, Symbol, SymbolDef, sheet_of
from .sheet_ops import SheetChanges, add_wires, place_for
from .symbols import is_ground, is_supply, supply_symbol

Cell = tuple[int, int]  # a point in steps of the grid
Box = tuple[int, int, int, int]

MOST_PARTS = 150
LONGEST_WIRE = 60  # what a wire may cost before a label is clearer
_BEND, _CROSSING = 4, 7
_MADE_UP = re.compile(r"^(?:N|NET|NODE|\$|N\$)?[-_ ]?\W?\d+$|^N_|^NET-", re.I)


@dataclass(frozen=True, slots=True)
class DraftPart:
    ref: str
    symbol: SymbolDef
    value: str = ""
    footprint: str | None = None
    source: str = ""  # where it was found, such as "page 3"
    sure: bool = True


@dataclass(frozen=True, slots=True)
class DraftNet:
    name: str
    pins: tuple[tuple[str, str], ...]  # (reference, pin number)
    source: str = ""
    sure: bool = True


@dataclass(slots=True)
class Circuit:
    """Parts and connections without a drawing. Every pin is in one net at most."""

    parts: list[DraftPart] = field(default_factory=list)
    nets: list[DraftNet] = field(default_factory=list)
    unused: list[tuple[str, str]] = field(default_factory=list)  # pins that are left open on purpose

    def part(self, ref: str) -> DraftPart | None:
        return next((p for p in self.parts if p.ref == ref), None)

    def without(self, refs: Iterable[str]) -> Circuit:
        """The circuit without some of its parts, and without the nets that then join nothing."""
        gone = set(refs)
        nets = [replace(n, pins=tuple(p for p in n.pins if p[0] not in gone)) for n in self.nets]
        return Circuit(
            [p for p in self.parts if p.ref not in gone],
            [n for n in nets if n.pins],
            [p for p in self.unused if p[0] not in gone],
        )

    def with_part(self, ref: str, match: Counterpart) -> Circuit:
        """The circuit with a library part in the place of another. Pins that it has on top stay open if that is normal."""

        def pins(given: Iterable[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
            kept = (p for p in given if p[0] != ref or p[1] in match.pins)
            return tuple((ref, match.pins[p[1]]) if p[0] == ref else p for p in kept)

        nets = [replace(n, pins=pins(n.pins)) for n in self.nets]

        return Circuit(
            [replace(p, symbol=match.symbol, footprint=match.footprint) if p.ref == ref else p for p in self.parts],
            [n for n in nets if n.pins],
            [*pins(self.unused), *((ref, n) for n in match.unused)],
        )


@dataclass(slots=True)
class Draft:
    changes: SheetChanges
    ids: dict[str, str]  # reference in the circuit -> symbol id
    renamed: list[str] = field(default_factory=list)  # what is called differently in the design, in words
    joined: list[str] = field(default_factory=list)  # supplies that the design has already


def fit_names(circuit: Circuit, sheet: Schematic) -> tuple[Circuit, list[str], list[str]]:
    """Give new names to whatever a design already uses, so that nothing is joined by accident.

    Supplies are meant to be the same everywhere, so they keep their names.
    """
    taken = {s.ref for s in sheet.symbols if s.ref}
    upper = {t.upper() for t in taken}
    new_refs: dict[str, str] = {}
    said: list[str] = []
    for part in circuit.parts:
        ref = part.ref
        if ref.upper() in upper:
            ref = next_reference(
                re.sub(r"\d+$", "", part.ref) or part.symbol.prefix, taken | {p.ref for p in circuit.parts}
            )
            said.append(f"{part.ref} is now {ref}")
        new_refs[part.ref] = ref
        taken.add(ref)
        upper.add(ref.upper())
    used = {name.casefold(): name for n in build_netlist(sheet).nets for name in (n.names or [n.name]) if name}
    own = {n.name.casefold() for n in circuit.nets}
    nets, joined = [], []
    for net in circuit.nets:
        name = net.name
        if name.casefold() in used and is_supply(name):
            name = used[name.casefold()]
            joined.append(name)
        elif name.casefold() in used:
            number = 2
            while f"{name}_{number}".casefold() in used or f"{name}_{number}".casefold() in own:
                number += 1
            name = f"{name}_{number}"
            own.add(name.casefold())
            if not _MADE_UP.match(net.name):
                said.append(f"net {net.name} is now {name}")
        nets.append(replace(net, name=name, pins=tuple((new_refs[r], p) for r, p in net.pins)))
    parts = [replace(p, ref=new_refs[p.ref]) for p in circuit.parts]
    return Circuit(parts, nets, [(new_refs[r], p) for r, p in circuit.unused]), said, joined


def draw(circuit: Circuit, sheet: Schematic | None = None, page: str = "") -> Draft:
    """The circuit as new objects of a schematic, beside what is there already on the sheet ``page``."""
    sheet = sheet or Schematic()
    if not circuit.parts:
        raise OperationError("There are no parts to draw")
    if len(circuit.parts) > MOST_PARTS:
        raise OperationError(f"A draft can have {MOST_PARTS} parts at most, and this one has {len(circuit.parts)}")
    old_refs = [p.ref for p in circuit.parts]
    circuit, renamed, joined = fit_names(circuit, sheet)
    for wired in (True, False):  # labels alone always work, but wires are easier to read
        drawing = _Drawing(circuit, wired)
        if _matches(circuit, drawing.objects):
            break
    else:
        raise OperationError("The connections could not be drawn. Two pins of the draft lie on the same place")
    changes = _put(drawing.objects, sheet, page)
    ids = {old: drawing.symbols[p.ref].id for old, p in zip(old_refs, circuit.parts, strict=True)}
    return Draft(changes, ids, renamed, joined)


def _matches(circuit: Circuit, objects: SheetChanges) -> bool:
    """Whether the drawing has exactly the connections of the list."""
    netlist = build_netlist(Schematic({k: o for k, o in objects.items() if o is not None}))
    refs = {s.id: s.ref for s in netlist_symbols(objects)}
    drawn = {frozenset((refs[k], pin) for k, pin in (p.key for p in n.pins)) for n in netlist.nets if n.pins}
    wanted = {frozenset(n.pins) for n in circuit.nets if n.pins}
    named = {n.name.casefold() for n in circuit.nets}
    pins = {(p.ref, pin.number) for p in circuit.parts for pin in p.symbol.pins}
    wanted |= {frozenset([pin]) for pin in pins - {q for n in wanted for q in n}}
    return drawn == wanted and all(name.casefold() in named for n in netlist.nets for name in n.names)


def netlist_symbols(objects: SheetChanges) -> list[Symbol]:
    return [o for o in objects.values() if isinstance(o, Symbol) and not o.symbol.power]


def _put(objects: SheetChanges, sheet: Schematic, page: str = "") -> SheetChanges:
    """Move a drawing to the middle of an empty sheet, or to the right of what is on it."""
    box = Schematic({k: o for k, o in objects.items() if o is not None}).bbox()
    assert box
    page = page or sheet.sheets[0].id
    there = Schematic({k: o for k, o in sheet.objects.items() if sheet_of(o) == page}).bbox()
    dx, dy = place_for(box, there)

    def moved(p: Point) -> Point:
        return p[0] + dx, p[1] + dy

    found: SheetChanges = {}
    for key, obj in objects.items():
        if isinstance(obj, (Symbol, Label, NoConnect)):
            found[key] = replace(obj, position=moved(obj.position), sheet=page)
        else:
            found[key] = replace(obj, start=moved(obj.start), end=moved(obj.end), sheet=page)  # type: ignore[union-attr, call-arg, type-var]
    return found


# -- drawing -------------------------------------------------------------------


@dataclass(slots=True)
class _Tip:
    """The end of a placed pin."""

    ref: str
    number: str
    at: Cell
    out: Cell  # one step away from the part


def _cell(p: Point) -> Cell:
    return p[0] // GRID, p[1] // GRID


def _overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _reach(tip: _Tip, steps: int, side: int = 1) -> Box:
    """The room in front of a pin."""
    (x, y), (dx, dy) = tip.at, tip.out
    xs, ys = sorted((x, x + dx * steps)), sorted((y, y + dy * steps))
    wide_x, wide_y = (side if dy else 0), (side if dx else 0)
    return xs[0] - wide_x, ys[0] - wide_y, xs[1] + wide_x, ys[1] + wide_y


class _Placed:
    """A symbol at a place, with the room that it and its texts need."""

    __slots__ = ("body", "captions", "room", "solid", "symbol", "tips")

    def __init__(self, symbol: Symbol) -> None:
        self.symbol = symbol
        box = _outline(symbol)
        self.body = box
        self.tips: list[_Tip] = []
        for pin in symbol.symbol.pins:
            dx, dy = {0: (-1, 0), 90: (0, -1), 180: (1, 0), 270: (0, 1)}[pin.angle % 360]
            a = symbol.pin_position(pin)
            b = symbol.to_sheet((pin.x + dx * GRID, pin.y + dy * GRID))
            self.tips.append(_Tip(symbol.ref, pin.number, _cell(a), ((b[0] - a[0]) // GRID, (b[1] - a[1]) // GRID)))
        # No wire crosses the pins either. Their ends lie on the edge of this box.
        xs, ys = [t.at[0] for t in self.tips], [t.at[1] for t in self.tips]
        outs = {t.out for t in self.tips}
        self.solid: Box = (
            min(xs) if (-1, 0) in outs else box[0] - 1,
            min(ys) if (0, -1) in outs else box[1] - 1,
            max(xs) if (1, 0) in outs else box[2] + 1,
            max(ys) if (0, 1) in outs else box[3] + 1,
        )
        # Captions stand above and below, or beside a part whose pins point up or down.
        upright = any(t.out[1] for t in self.tips)
        text = max(len(symbol.ref), len(symbol.value)) * 17 // 20 + 1
        x0, y0, x1, y1 = box
        self.captions: list[Box]
        if upright and not all(any(t.out[0] == d for t in self.tips) for d in (-1, 1)):
            middle = (y0 + y1) // 2
            if any(t.out[0] > 0 for t in self.tips):
                x0 -= text + 1
                self.captions = [(x0, middle - 2, box[0], middle + 2)]
            else:
                x1 += text + 1
                self.captions = [(box[2], middle - 2, x1, middle + 2)]
        else:
            more = max(0, -(-(text - (x1 - x0)) // 2))
            x0, y0, x1, y1 = x0 - more, y0 - 2, x1 + more, y1 + 2
            self.captions = [(x0, y0, x1, box[1]), (x0, box[3], x1, y1)]
        self.room: Box = (x0, y0, x1, y1)


def _outline(symbol: Symbol) -> Box:
    x0, y0, x1, y1 = symbol.body()
    return x0 // GRID, y0 // GRID, -(-x1 // GRID), -(-y1 // GRID)


class _Drawing:
    def __init__(self, circuit: Circuit, wired: bool) -> None:
        self.circuit = circuit
        self.objects: SheetChanges = {}
        self.symbols: dict[str, Symbol] = {}
        self.placed: dict[str, _Placed] = {}
        self.net_of = {pin: n for n, net in enumerate(circuit.nets) for pin in net.pins}
        self.supply = [is_supply(n.name) for n in circuit.nets]
        self.tips: dict[int, list[_Tip]] = defaultdict(list)  # placed pins of each net
        #: grid point -> the nets there. Pins count as well, those without a net as -1.
        self.pins: dict[Cell, int] = {}
        self.wires: dict[Cell, dict[int, set[str]]] = defaultdict(dict)  # net -> "h", "v" and "x" for ends and corners
        self._texts: dict[Cell, int] = {}
        self.signs: list[Box] = []  # power symbols and labels
        self.planned: dict[int, list[Cell]] = {}  # corners of wires that were laid out together with the parts
        self._place_all(spread=not wired)
        for placed in self.placed.values():
            self.objects[placed.symbol.id] = placed.symbol
            self.symbols[placed.symbol.ref] = placed.symbol
            for tip in placed.tips:
                self.pins[tip.at] = self.net_of.get((tip.ref, tip.number), -1)
        self._connect(wired)
        for pin in circuit.unused:
            at = next(t.at for t in self.placed[pin[0]].tips if t.number == pin[1])
            mark = NoConnect(new_id("ncm"), (at[0] * GRID, at[1] * GRID))
            self.objects[mark.id] = mark

    # -- places for the parts ---------------------------------------------

    def _place_all(self, spread: bool) -> None:
        signals: dict[str, set[int]] = {p.ref: set() for p in self.circuit.parts}
        for (ref, _), net in self.net_of.items():
            if not self.supply[net] and len(self.circuit.nets[net].pins) > 1:
                signals[ref].add(net)
        size = {p.ref: len(p.symbol.pins) for p in self.circuit.parts}
        order = {p.ref: n for n, p in enumerate(self.circuit.parts)}
        parts = {p.ref: p for p in self.circuit.parts}
        left = [p.ref for p in self.circuit.parts if signals[p.ref]]
        while left:
            reached = set(self.tips)
            linked = [r for r in left if signals[r] & reached]
            pool = linked or left
            ref = max(
                pool, key=lambda r: (len(signals[r] & reached) if linked else 0, size[r], len(signals[r]), -order[r])
            )
            left.remove(ref)
            best = self._beside(parts[ref], signals[ref] & reached, spread) if linked else None
            self._take(best or self._apart(parts[ref]))
            for taken in self._ladder(ref, parts, set(left)):
                left.remove(taken)
        # Parts between supplies only, such as decoupling capacitors, stand in rows below.
        rest = sorted((r for r in parts if not signals[r]), key=lambda r: (size[r] > 2, natural_key(r)))
        self._rows([parts[r] for r in rest])

    def _ladder(self, ref: str, parts: dict[str, DraftPart], left: set[str]) -> list[str]:
        """Places a part that is joined to ``ref`` through several small ones, such as a display behind its resistors.

        The small ones stand in a column between the two, in the order of the pins, and each has its own wire. Returns
        what was placed.
        """
        nets, here = self.circuit.nets, self.placed[ref]
        rungs: dict[str, list[tuple[_Tip, str, int, str, int]]] = defaultdict(list)
        for tip in here.tips:
            near = self.net_of.get((ref, tip.number))
            if near is None or self.supply[near] or len(nets[near].pins) != 2 or not tip.out[0]:
                continue
            small, entry = next((p for p in nets[near].pins if p[0] != ref), (ref, ""))
            if small not in left or len(parts[small].symbol.pins) != 2:
                continue
            leaving = next((q.number for q in parts[small].symbol.pins if q.number != entry), "")
            far = self.net_of.get((small, leaving))
            if far is None or self.supply[far] or len(nets[far].pins) != 2:
                continue
            other, pin = next(p for p in nets[far].pins if p[0] != small)
            if other in left and other != ref and len(parts[other].symbol.pins) > 3:
                rungs[other].append((tip, small, near, pin, far))
        for other, row in sorted(rungs.items(), key=lambda kv: -len(kv[1])):
            side = row[0][0].out[0]
            row.sort(key=lambda e: -e[0].at[1])
            if len(row) < 3 or any(e[0].out[0] != side for e in row):
                continue
            turned = (self._symbol(parts[other], (0, 0), t, m) for t, m in self._turns(parts[other]))
            pins = {e[3] for e in row}
            model = next((p for p in turned if all(t.out == (-side, 0) for t in p.tips if t.number in pins)), None)
            if model is None:
                continue
            ends = {t.number: t.at for t in model.tips}
            first, count = row[0][0].at, len(row)
            placed, x = [], first[0] + side * _even(count + 5)
            for n, (_, small, near, _, _) in enumerate(row):
                lying = (self._symbol(parts[small], (0, 0), t, m) for t, m in self._turns(parts[small]))
                rung = next(
                    (p for p in lying if any(t.out == (-side, 0) and self._net(t) == near for t in p.tips)), None
                )
                if rung is None:
                    break
                entry_at = next(t.at for t in rung.tips if self._net(t) == near)
                step = _even(max(6, rung.room[3] - rung.room[1]))
                placed.append(model_at(rung, (x - entry_at[0], first[1] - n * step - entry_at[1])))
            if len(placed) < count:
                continue
            out = [next(t.at for t in p.tips if t.out == (side, 0)) for p in placed]
            edge = max((p[0] for p in out), key=lambda v: v * side) + side * _even(count + 5)
            top = ends[row[0][3]]
            placed.append(model_at(model, (edge - top[0], first[1] - top[1])))
            if not self._free([b for p in placed for b in self._room(p)]):
                continue
            tips = {t.number: t.at for t in placed[-1].tips}
            for n, (tip, _, near, pin, far) in enumerate(row):
                start, last = (x, out[n][1]), tips[pin]
                a, b = x - side * (n + 2), out[n][0] + side * (n + 2)
                self.planned[near] = _bent([tip.at, (a, tip.at[1]), (a, start[1]), start])
                self.planned[far] = _bent([out[n], (b, out[n][1]), (b, last[1]), last])
            for p in placed:
                self._take(p)
            return [p.symbol.ref for p in placed]
        return []

    def _net(self, tip: _Tip) -> int | None:
        return self.net_of.get((tip.ref, tip.number))

    def _take(self, placed: _Placed) -> None:
        self.placed[placed.symbol.ref] = placed
        for tip in placed.tips:
            net = self.net_of.get((tip.ref, tip.number))
            if net is not None and not self.supply[net]:
                self.tips[net].append(tip)

    def _symbol(self, part: DraftPart, at: Cell, turn: int = 0, mirrored: bool = False) -> _Placed:
        position = (at[0] * GRID, at[1] * GRID)
        return _Placed(
            Symbol(new_id("sym"), part.ref, part.value, part.symbol, position, turn, mirrored, part.footprint)
        )

    def _room(self, placed: _Placed) -> list[Box]:
        """Everything a part needs: itself, its texts and what is drawn at its pins."""
        x0, y0, x1, y1 = placed.room
        boxes = [(x0 - 1, y0 - 1, x1 + 1, y1 + 1)]
        for tip in placed.tips:
            net = self.net_of.get((tip.ref, tip.number))
            # Nothing may touch an open pin either, or it would be joined.
            boxes.append(_reach(tip, 1 if net is None else 6 if self.supply[net] else 3))
        return boxes

    def _free(self, boxes: Sequence[Box]) -> bool:
        return not any(_overlap(a, b) for a in boxes for b in self._taken)

    @property
    def _taken(self) -> list[Box]:
        if len(self._cache[1]) != len(self.placed):
            self._cache = (
                [b for p in self.placed.values() for b in self._room(p)],
                set(self.placed),
            )
        return self._cache[0]

    _cache: tuple[list[Box], set[str]] = ([], set())

    def _turns(self, part: DraftPart) -> list[tuple[int, bool]]:
        if not part.symbol.show_pins:
            return [(0, False), (90, False), (180, False), (270, False)]
        if part.symbol.category == "Transistors":
            return [(0, False), (0, True), (90, False), (270, False)]
        sides = {p.angle for p in part.symbol.pins}
        return [(0, False), (0, True)] if len(sides) == 1 else [(0, False)]

    def _beside(self, part: DraftPart, nets: set[int], spread: bool) -> _Placed | None:
        """The best place close to the pins that the part is connected to."""
        goals = {n: self.tips[n][-6:] for n in nets}
        reach = 22 if len(part.symbol.pins) > 3 else 14
        best: tuple[float, _Placed] | None = None
        around = self._all_box()
        for turn, mirrored in self._turns(part):
            model = self._symbol(part, (0, 0), turn, mirrored)
            base = self._leaning(model)
            boxes = self._room(model)
            joints = [
                (tip, goals[net])
                for tip in model.tips
                if (net := self.net_of.get((tip.ref, tip.number))) is not None and net in goals
            ]
            seen: set[Cell] = set()
            for tip, targets in joints:
                for goal in targets:
                    cx, cy = goal.at[0] - tip.at[0], goal.at[1] - tip.at[1]
                    for dx in range(-reach, reach + 1, 2):
                        for dy in range(-reach, reach + 1, 2):
                            if (at := (cx + dx, cy + dy)) in seen:
                                continue
                            seen.add(at)
                            cost = base + self._cost(joints, at, around)
                            if best is not None and cost >= best[0]:
                                continue
                            if self._free([_shift(b, at) for b in boxes]):
                                best = cost, model_at(model, at)
        return best[1] if best else None

    def _leaning(self, placed: _Placed) -> float:
        """Grounds should point down and supplies up."""
        cost = 0.0
        for tip in placed.tips:
            net = self.net_of.get((tip.ref, tip.number))
            if net is not None and self.supply[net] and len(placed.tips) <= 3:
                cost += 0 if tip.out == ((0, -1) if is_ground(self.circuit.nets[net].name) else (0, 1)) else 7
        return cost

    def _cost(self, joints: list[tuple[_Tip, list[_Tip]]], at: Cell, around: Box) -> float:
        cost = 0.0
        for tip, targets in joints:
            x, y = tip.at[0] + at[0], tip.at[1] + at[1]
            nearest = 1e9
            for goal in targets:
                dx, dy = goal.at[0] - x, goal.at[1] - y
                length = float(abs(dx) + abs(dy))
                if length < 4:
                    length += 8  # room for a wire that can be seen, and for another part on it
                if dx and dy:
                    length += _BEND
                if dx * tip.out[0] + dy * tip.out[1] < 0:
                    length += 9
                if dx * goal.out[0] + dy * goal.out[1] > 0:
                    length += 9
                nearest = min(nearest, length)
            cost += nearest
        # Keeps the drawing together and wider than high, like the sheet.
        far_x = max(0, around[0] - at[0], at[0] - around[2])
        far_y = max(0, around[1] - at[1], at[1] - around[3])
        return cost + 0.1 * far_x + 0.2 * far_y

    def _all_box(self) -> Box:
        boxes = [p.body for p in self.placed.values()] or [(0, 0, 0, 0)]
        return min(b[0] for b in boxes), min(b[1] for b in boxes), max(b[2] for b in boxes), max(b[3] for b in boxes)

    def _apart(self, part: DraftPart) -> _Placed:
        """To the right of everything, for a part that is connected to nothing placed so far."""
        model = min((self._symbol(part, (0, 0), t, m) for t, m in self._turns(part)), key=lambda p: self._leaning(p))
        if not self.placed:
            return model
        right = max(b[2] for b in self._taken)
        middle = (self._all_box()[1] + self._all_box()[3]) // 2
        left = min(b[0] for b in self._room(model))
        return model_at(model, (_even(right - left + 6), _even(middle)))

    def _rows(self, parts: list[DraftPart]) -> None:
        if not parts:
            return
        boxes = self._taken
        x0 = min((b[0] for b in boxes), default=0)
        wide = max(max((b[2] for b in boxes), default=0) - x0, 90)
        x, y = x0, min((b[1] for b in boxes), default=0) - 4
        lowest = y
        for part in parts:
            model = min(
                (self._symbol(part, (0, 0), t, m) for t, m in self._turns(part)), key=lambda p: self._leaning(p)
            )
            room = self._room(model)
            a, b, c, d = (f(v[i] for v in room) for i, f in enumerate((min, min, max, max)))
            if x > x0 and x + c - a > x0 + wide:
                x, y = x0, lowest - 3
            at = (_even(x - a + 1), _even(y - d - 1))
            self._take(model_at(model, at))
            x, lowest = at[0] + c + 1, min(lowest, at[1] + b)

    # -- wires, supplies and labels ---------------------------------------

    def _connect(self, wired: bool) -> None:
        nets = self.circuit.nets
        tips = {(t.ref, t.number): t for p in self.placed.values() for t in p.tips}
        groups: dict[int, list[list[_Tip]]] = {}
        # Supplies first: their symbols have to stand at the pins, and wires can go around them.
        for number, net in enumerate(nets):
            if self.supply[number]:
                for pin in net.pins:
                    self._sign(number, tips[pin])
        signals = [n for n in range(len(nets)) if not self.supply[n]]

        def span(number: int) -> int:
            at = [tips[p].at for p in nets[number].pins]
            return max(a[0] for a in at) - min(a[0] for a in at) + max(a[1] for a in at) - min(a[1] for a in at)

        for number, path in self.planned.items():
            if wired and not any(self._blocked(number, p) or self._crossed(number, p) for p in _points(path)):
                self._draw_wire(number, path)
                groups[number] = [[tips[p] for p in nets[number].pins]]
        for number in sorted(signals, key=span):
            if number in groups:
                continue
            mine = [tips[p] for p in nets[number].pins]
            groups[number] = self._wire_up(number, mine) if wired else [[t] for t in mine]
        for number in signals:
            parts, name = groups[number], nets[number].name
            if len(parts) > 1 or len(nets[number].pins) == 1:
                for group in parts:
                    self._name(number, group)
            elif not _MADE_UP.match(name):
                self._name_wire(number, parts[0])

    def _wire_up(self, net: int, tips: list[_Tip]) -> list[list[_Tip]]:
        """Joins pins by wires where they are close. Returns the groups that are left."""
        groups = [[t] for t in tips]
        reached: list[set[Cell]] = [{t.at} for t in tips]
        failed: set[frozenset[str]] = set()
        while len(groups) > 1:
            pairs = [
                (min(abs(a.at[0] - b.at[0]) + abs(a.at[1] - b.at[1]) for a in groups[i] for b in groups[j]), i, j)
                for i in range(len(groups))
                for j in range(i + 1, len(groups))
                if frozenset((str(groups[i][0]), str(groups[j][0]))) not in failed
            ]
            if not pairs:
                break
            distance, i, j = min(pairs)
            path = self._find_way(net, reached[i], reached[j]) if distance <= LONGEST_WIRE else None
            if path is None:
                failed.add(frozenset((str(groups[i][0]), str(groups[j][0]))))
                continue
            self._draw_wire(net, path)
            groups[i] += groups.pop(j)
            reached[i] |= reached.pop(j) | set(_points(path))
        return groups

    def _blocked(self, net: int, at: Cell) -> bool:
        """Whether a wire of the net cannot pass here at all."""
        if self.pins.get(at, net) != net:
            return True
        x, y = at
        if any(b[0] < x < b[2] and b[1] < y < b[3] for b in self._signs_and_bodies):
            return True
        return any("x" in how for other, how in self.wires.get(at, {}).items() if other != net)

    @property
    def _signs_and_bodies(self) -> list[Box]:
        return [*self._bodies, *self.signs]

    @property
    def _bodies(self) -> list[Box]:
        if self._body_cache is None:
            self._body_cache = [p.solid for p in self.placed.values()]
        return self._body_cache

    _body_cache: list[Box] | None = None

    def _find_way(self, net: int, starts: set[Cell], goals: set[Cell]) -> list[Cell] | None:
        """The cheapest way on the grid, with few bends and crossings."""
        xs, ys = [g[0] for g in goals], [g[1] for g in goals]
        near = (min(xs), min(ys), max(xs), max(ys))

        def guess(p: Cell) -> int:
            return max(near[0] - p[0], 0, p[0] - near[2]) + max(near[1] - p[1], 0, p[1] - near[3])

        tips = {t.at: t.out for t in self.tips.get(net, ())}
        blocked: dict[Cell, bool] = {}
        came: dict[tuple[Cell, Cell], tuple[Cell, Cell] | None] = {}
        costs: dict[tuple[Cell, Cell], int] = {}
        queue: list[tuple[int, int, Cell, Cell]] = []
        for at in starts:
            for way in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                if at in tips and way == (-tips[at][0], -tips[at][1]):
                    continue  # through the part
                costs[at, way], came[at, way] = 0, None
                heapq.heappush(queue, (guess(at), 0, at, way))
        while queue:
            _, cost, at, way = heapq.heappop(queue)
            if cost > costs[at, way]:
                continue
            if at in goals:
                back = [at]
                before = came[at, way]
                while before:
                    back.append(before[0])
                    before = came[before]
                return back[::-1]
            for turn in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                if turn == (-way[0], -way[1]):
                    continue
                if turn != way and self._others(net, at):
                    continue  # a corner on another wire would join the two
                then = (at[0] + turn[0], at[1] + turn[1])
                if then in goals and then in tips and turn == tips[then]:
                    continue
                if then not in blocked:
                    blocked[then] = self._blocked(net, then)
                if blocked[then]:
                    continue
                more = cost + 1 + (_BEND if turn != way else 0) + self._on_text(then)
                for how in self._others(net, then):
                    if ("h" if turn[0] else "v") in how or then in goals:
                        more = 10**6  # on top of another wire
                    more += _CROSSING
                if more > LONGEST_WIRE or more >= costs.get((then, turn), 10**9):
                    continue
                costs[then, turn], came[then, turn] = more, (at, way)
                heapq.heappush(queue, (more + guess(then), more, then, turn))
        return None

    def _on_text(self, at: Cell) -> int:
        """What it costs to run through the name of a part."""
        if at not in self._texts:
            captions = (b for p in self.placed.values() for b in p.captions)
            self._texts[at] = 6 * any(b[0] <= at[0] <= b[2] and b[1] <= at[1] <= b[3] for b in captions)
        return self._texts[at]

    def _others(self, net: int, at: Cell) -> list[set[str]]:
        return [how for other, how in self.wires.get(at, {}).items() if other != net]

    def _crossed(self, net: int, at: Cell) -> bool:
        return bool(self._others(net, at))

    def _draw_wire(self, net: int, path: list[Cell]) -> None:
        corners = [
            p for n, p in enumerate(path) if n in (0, len(path) - 1) or _step(path[n - 1], p) != _step(p, path[n + 1])
        ]
        self.objects |= add_wires([(x * GRID, y * GRID) for x, y in corners])
        for a, b in zip(corners, corners[1:], strict=False):
            for p in _points([a, b]):
                self.wires[p].setdefault(net, set()).add("h" if a[1] == b[1] else "v")
        for p in corners:
            self.wires[p].setdefault(net, set()).add("x")

    def _stub(self, net: int, tip: _Tip, steps: int) -> list[Cell] | None:
        """A short way straight out of a pin, or nothing when something is in the way."""
        way = [(tip.at[0] + tip.out[0] * n, tip.at[1] + tip.out[1] * n) for n in range(steps + 1)]
        if any(self._blocked(net, p) or self._others(net, p) for p in way[1:]):
            return None
        return way

    def _clear(self, box: Box, own: Iterable[Cell] = ()) -> int:
        """How much a sign at this place would cover."""
        mine = set(own)
        captions = (b for p in self.placed.values() for b in p.captions)
        count = sum(4 for b in (*self._bodies, *self.signs, *captions) if _overlap(box, b))
        count += sum(3 for p in self.pins if box[0] < p[0] < box[2] and box[1] < p[1] < box[3] and p not in mine)
        return count + sum(
            1
            for p, there in self.wires.items()
            if there and box[0] < p[0] < box[2] and box[1] < p[1] < box[3] and p not in mine
        )

    def _sign(self, net: int, tip: _Tip) -> None:
        """A supply symbol at a pin."""
        name = self.circuit.nets[net].name
        symbol = supply_symbol(name)
        down = is_ground(name)
        wide = max(2, (len(name) * 17 // 20 + 1) // 2 + 1)
        best: tuple[int, list[Cell], int, Box] | None = None
        outward = (
            {(0, -1): 0, (0, 1): 180, (1, 0): 90, (-1, 0): 270}
            if down
            else {(0, 1): 0, (0, -1): 180, (-1, 0): 90, (1, 0): 270}
        )
        for steps in (2, 1, 3, 4, 5, 6, 0):
            way = self._stub(net, tip, steps) if steps else [tip.at]
            if way is None:
                continue
            x, y = way[-1]
            for turn, extra in ((0, 0), (outward[tip.out], 2)):
                dx, dy = {0: (0, -1), 90: (1, 0), 180: (0, 1), 270: (-1, 0)}[turn]
                if not down:
                    dx, dy = -dx, -dy
                if (dx, dy) == (-tip.out[0], -tip.out[1]):
                    continue  # it would stand on its own pin
                if dx:
                    long = 4 + len(name) * 17 // 20
                    box = (min(x, x + dx * long), y - 1, max(x, x + dx * long), y + 1)
                else:
                    box = (x - wide, min(y, y + dy * 5), x + wide, max(y, y + dy * 5))
                cost = 3 * self._clear(box, way) + extra + abs(steps - 2)
                if best is None or cost < best[0]:
                    best = cost, way, turn, box
            if best and best[0] <= 1:
                break
        if best is None:
            best = 0, [tip.at], 0, (tip.at[0] - 1, tip.at[1] - 1, tip.at[0] + 1, tip.at[1] + 1)
        _, way, turn, box = best
        if len(way) > 1:
            self._draw_wire(net, way)
        at = way[-1]
        sign = Symbol(new_id("sym"), "", name, symbol, (at[0] * GRID, at[1] * GRID), turn)
        self.objects[sign.id] = sign
        self.pins[at] = net
        self.signs.append(box)

    def _name(self, net: int, group: list[_Tip]) -> None:
        """A label at the pin of a group where there is the most room."""
        name = self.circuit.nets[net].name
        long = len(name) * 17 // 20 + 2
        best: tuple[int, list[Cell], int, Box] | None = None
        for tip in group:
            turn = {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}[tip.out]
            for steps in (2, 1, 3, 4, 0):
                way = self._stub(net, tip, steps) if steps else [tip.at]
                if way is None:
                    continue
                (x, y), (dx, dy) = way[-1], tip.out
                xs, ys = sorted((x, x + dx * long)), sorted((y, y + dy * long))
                box = (xs[0], y, xs[1], y + 2) if dx else (x - 2, ys[0], x, ys[1])
                cost = 3 * self._clear(box, way) + abs(steps - 2)
                if best is None or cost < best[0]:
                    best = cost, way, turn, box
        assert best
        _, way, turn, box = best
        if len(way) > 1:
            self._draw_wire(net, way)
        self._label(net, way[-1], turn, box)

    def _name_wire(self, net: int, group: list[_Tip]) -> None:
        """A label on a wire, so that a name from the document is not lost."""
        name = self.circuit.nets[net].name
        long = len(name) * 17 // 20 + 1
        rows = [p for p, there in self.wires.items() if "h" in there.get(net, ())]
        best: tuple[int, Cell, int, Box] | None = None
        for x, y in rows:
            box = (x, y, x + long, y + 2)
            covered = sum((x + n, y) not in self.wires or net not in self.wires[x + n, y] for n in range(long))
            cost = 4 * self._clear(box) + covered + (2 if self._others(net, (x, y)) else 0) * 50
            if best is None or cost < best[0]:
                best = cost, (x, y), 0, box
        if best is None:
            self._name(net, group)
        else:
            self._label(net, *best[1:])

    def _label(self, net: int, at: Cell, turn: int, box: Box) -> None:
        label = Label(new_id("lbl"), (at[0] * GRID, at[1] * GRID), self.circuit.nets[net].name, turn)
        self.objects[label.id] = label
        self.wires[at].setdefault(net, set()).add("x")
        self.signs.append(box)


def _shift(box: Box, by: Cell) -> Box:
    return box[0] + by[0], box[1] + by[1], box[2] + by[0], box[3] + by[1]


def model_at(placed: _Placed, at: Cell) -> _Placed:
    x, y = placed.symbol.position
    return _Placed(replace(placed.symbol, position=(x + at[0] * GRID, y + at[1] * GRID)))


def _bent(path: list[Cell]) -> list[Cell]:
    """Only the corners of a path whose pieces may have no length."""
    some = [p for n, p in enumerate(path) if n == 0 or p != path[n - 1]]
    return [p for n, p in enumerate(some) if n in (0, len(some) - 1) or _step(some[n - 1], p) != _step(p, some[n + 1])]


def _even(value: int) -> int:
    return value // 2 * 2


def _step(a: Cell, b: Cell) -> Cell:
    return (b[0] > a[0]) - (b[0] < a[0]), (b[1] > a[1]) - (b[1] < a[1])


def _points(corners: Sequence[Cell]) -> list[Cell]:
    found = [corners[0]]
    for a, b in zip(corners, corners[1:], strict=False):
        dx, dy = _step(a, b)
        while found[-1] != b:
            found.append((found[-1][0] + dx, found[-1][1] + dy))
    return found


def footprint_for(symbol: SymbolDef, package: str) -> str | None:
    """The footprint of the library that a package name means, when its pads fit the pins."""

    def plain(text: str) -> str:
        return re.sub(r"[^A-Z0-9]", "", text.upper())

    pins = {p.number for p in symbol.pins}
    library = footprint_library()
    fitting = [n for n in (*symbol.footprints, *library) if n in library and set(library[n].pad_numbers) >= pins]
    if wanted := plain(package):
        other = {"SO": "SOIC", "SOP": "SOIC", "PDIP": "DIP", "CDIP": "DIP"}
        spelled = [wanted]
        if (match := re.match(r"([A-Z]+)(\d+)$", wanted)) and match[1] in other:
            spelled.append(other[match[1]] + match[2])
        if match := re.fullmatch(r"(\d+)(?:PIN|LEAD)?([A-Z]+)", wanted):
            spelled.append(other.get(match[2], match[2]) + match[1])
        for name in fitting:
            parts = plain(name)
            if any(
                w == parts or parts.startswith(w) or (w.isdigit() and len(w) == 4 and parts.endswith(w))
                for w in spelled
            ):
                return name
        return None if len(pins) > 3 else (symbol.footprints[0] if symbol.footprints else None)
    return symbol.footprints[0] if symbol.footprints and len(symbol.pins) <= 3 else None


__all__ = ["Circuit", "Draft", "DraftNet", "DraftPart", "draw", "fit_names", "footprint_for"]
