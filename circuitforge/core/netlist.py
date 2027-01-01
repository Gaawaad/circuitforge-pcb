"""Works out nets from the drawing."""

from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field

from .geometry import Point
from .model import natural_key
from .schematic import Junction, Label, NoConnect, PinDef, Schematic, Symbol, Wire, sheet_of

#: A point of one sheet.
Spot = tuple[str, Point]


@dataclass(frozen=True, slots=True)
class PinRef:
    symbol: Symbol
    pin: PinDef

    @property
    def label(self) -> str:
        return f"{self.symbol.ref}.{self.pin.number}"

    @property
    def key(self) -> tuple[str, str]:
        return (self.symbol.id, self.pin.number)

    @property
    def position(self) -> Point:
        return self.symbol.pin_position(self.pin)

    @property
    def spot(self) -> Spot:
        return self.symbol.sheet, self.position


@dataclass(slots=True)
class SheetNet:
    name: str
    named: bool  # the name was drawn, not made up
    names: list[str]  # every name given by labels and power symbols
    pins: list[PinRef]
    power: list[Symbol]
    labels: list[Label]
    wires: list[Wire]
    marks: list[str]  # ids of no-connect marks

    def owners(self) -> set[str]:
        ids = {w.id for w in self.wires} | {x.id for x in self.labels} | {s.id for s in self.power} | set(self.marks)
        return ids | {p.symbol.id for p in self.pins}

    def sheets(self) -> set[str]:
        """Ids of the sheets that the net reaches."""
        return {p.symbol.sheet for p in self.pins} | {sheet_of(o) for o in (*self.power, *self.labels, *self.wires)}


@dataclass(slots=True)
class Netlist:
    nets: list[SheetNet] = field(default_factory=list)
    #: (symbol id, pin number) -> net
    by_pin: dict[tuple[str, str], SheetNet] = field(default_factory=dict)
    #: wire, label, power symbol or mark id -> net
    by_object: dict[str, SheetNet] = field(default_factory=dict)
    #: points where a junction dot is drawn
    dots: set[Spot] = field(default_factory=set)
    #: wire ends that touch nothing: (wire id, point)
    loose_ends: list[tuple[str, Point]] = field(default_factory=list)
    #: ids of labels, junctions and no-connect marks that touch nothing
    floating: list[str] = field(default_factory=list)

    def partition(self) -> set[frozenset[tuple[str, str]]]:
        """Which pins and power symbols are joined, without names."""
        return {
            frozenset([p.key for p in n.pins] + [(s.id, "") for s in n.power] + [(x.id, "") for x in n.labels])
            for n in self.nets
        } - {frozenset()}


def on_wire(p: Point, w: Wire) -> bool:
    (ax, ay), (bx, by) = w.start, w.end
    return (
        (bx - ax) * (p[1] - ay) == (by - ay) * (p[0] - ax)
        and min(ax, bx) <= p[0] <= max(ax, bx)
        and min(ay, by) <= p[1] <= max(ay, by)
    )


class WireIndex:
    """Finds the wires through a point of a sheet. Horizontal and vertical wires are looked up by line."""

    def __init__(self, wires: list[Wire]) -> None:
        self.rows: dict[tuple[str, int], list[Wire]] = defaultdict(list)
        self.columns: dict[tuple[str, int], list[Wire]] = defaultdict(list)
        self.slanted: dict[str, list[Wire]] = defaultdict(list)
        for w in wires:
            if w.start[1] == w.end[1]:
                self.rows[w.sheet, w.start[1]].append(w)
            elif w.start[0] == w.end[0]:
                self.columns[w.sheet, w.start[0]].append(w)
            else:
                self.slanted[w.sheet].append(w)

    def through(self, spot: Spot) -> list[Wire]:
        sheet, p = spot
        near = (*self.rows.get((sheet, p[1]), ()), *self.columns.get((sheet, p[0]), ()), *self.slanted.get(sheet, ()))
        return [w for w in near if on_wire(p, w)]


def _spot(mark: Label | NoConnect | Junction) -> Spot:
    return mark.sheet, mark.position


def build_netlist(sch: Schematic) -> Netlist:
    wires = sch.wires
    index = WireIndex(wires)
    parent: dict[object, object] = {}

    def find(k: object) -> object:
        parent.setdefault(k, k)
        while parent[k] != k:
            parent[k] = parent[parent[k]]
            k = parent[k]
        return k

    def join(a: object, b: object) -> None:
        parent[find(a)] = find(b)

    result = Netlist()
    pins = [PinRef(s, p) for s in sch.symbols for p in s.symbol.pins]
    at: dict[Spot, int] = defaultdict(int)  # how many pins and wire ends meet at a point
    others: dict[Spot, int] = defaultdict(int)  # labels, marks and junctions there
    for ref in pins:
        at[ref.spot] += 1
    for w in wires:
        at[w.sheet, w.start] += 1
        at[w.sheet, w.end] += 1
    marks: list[Label | NoConnect | Junction] = [*sch.labels, *sch.no_connects, *sch.junctions]
    for mark in marks:
        others[_spot(mark)] += 1

    # Everything at one point is joined, together with every wire through that point.
    through: dict[Spot, list[Wire]] = {}
    for point in {*at, *others}:
        through[point] = index.through(point)
        find(point)
        for w in through[point]:
            join(("wire", w.id), point)

    for point, count in at.items():
        passing = sum(point[1] not in (w.start, w.end) for w in through[point])
        if count + 2 * passing >= 3:
            result.dots.add(point)
    result.dots |= {_spot(j) for j in sch.junctions if through[_spot(j)]}
    for w in wires:
        for end in (w.start, w.end):
            spot = (w.sheet, end)
            if at[spot] == 1 and not others[spot] and len(through[spot]) == 1:
                result.loose_ends.append((w.id, end))
    result.floating = [m.id for m in marks if not at[_spot(m)] and not through[_spot(m)]]

    # Labels and power symbols with the same name join their nets, whatever sheets they are on.
    for label in sch.labels:
        join(("name", label.text.casefold()), _spot(label))
    for ref in pins:
        if ref.symbol.symbol.power:
            join(("name", ref.symbol.value.casefold()), ref.spot)

    groups: dict[object, SheetNet] = {}

    def group(k: object) -> SheetNet:
        root = find(k)
        if root not in groups:
            groups[root] = SheetNet("", False, [], [], [], [], [], [])
        return groups[root]

    for ref in pins:
        net = group(ref.spot)
        if ref.symbol.symbol.power:
            net.power.append(ref.symbol)
        else:
            net.pins.append(ref)
    for w in wires:
        group(("wire", w.id)).wires.append(w)
    for label in sch.labels:
        group(_spot(label)).labels.append(label)
    for mark in sch.no_connects:
        group(_spot(mark)).marks.append(mark.id)

    used: set[str] = set()
    for net in groups.values():
        net.pins.sort(key=lambda r: (natural_key(r.symbol.ref), natural_key(r.pin.number), r.symbol.id))
        power = sorted(sorted({s.value for s in net.power}), key=natural_key)
        labels = sorted(sorted({x.text for x in net.labels} - set(power)), key=natural_key)
        net.names = power + labels
        if net.names:
            net.name, net.named = net.names[0], True
            used.add(net.name.casefold())
    for net in sorted(groups.values(), key=lambda n: [natural_key(p.label) for p in n.pins[:1]]):
        if not net.named and net.pins:
            base = "N_" + net.pins[0].label.replace(".", "_").replace("?", "")
            name, n = base, 2
            while name.casefold() in used:
                name, n = f"{base}_{n}", n + 1
            net.name = name
            used.add(name.casefold())
    result.nets = sorted(groups.values(), key=lambda n: natural_key(n.name))
    for net in result.nets:
        for ref in net.pins:
            result.by_pin[ref.key] = net
        for key in {w.id for w in net.wires} | {x.id for x in net.labels} | {s.id for s in net.power} | set(net.marks):
            result.by_object[key] = net
    for j in sch.junctions:
        if through[_spot(j)]:
            result.by_object[j.id] = group(_spot(j))
    return result
