"""What the imports of other programs' projects share.

A project of another program is rebuilt with CircuitForge's own objects. What
is connected must come out exactly as it was, although every program has its
own idea of when two wires touch. So an import first collects what the other
program joins, in :class:`Groups`, then draws the wires, and at the end
:meth:`Converter._repair` compares the drawing with those groups and puts
labels where they differ.
"""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable, Hashable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Any, Protocol

from .edge import with_curves
from .geometry import BBox, Point, bbox_of, point_in_polygon, polygon_area, polygon_problem
from .imported import Note
from .library import builtin_library
from .model import (
    Board,
    Component,
    Cutout,
    FootprintDef,
    LabelPlace,
    Layer,
    Net,
    Outline,
    SilkShape,
    natural_key,
    new_id,
)
from .netlist import Netlist, build_netlist
from .schematic import GRID, Label, Schematic, Symbol
from .sync import Kind, plan_board_update
from .units import mm


class Groups:
    """Which things are joined."""

    def __init__(self) -> None:
        self.parent: dict[Hashable, Hashable] = {}

    def find(self, key: Hashable) -> Hashable:
        self.parent.setdefault(key, key)
        while self.parent[key] != key:
            self.parent[key] = self.parent[self.parent[key]]
            key = self.parent[key]
        return key

    def join(self, a: Hashable, b: Hashable) -> None:
        self.parent[self.find(a)] = self.find(b)


@dataclass(slots=True)
class Connection:
    """A pin as the other program joins it."""

    symbol: str
    pin: str
    at: Point
    group: Hashable
    away: int  # direction in which a label leads away from the part


class Drawn(Protocol):
    """A line of a drawing, or a circle when there is one point and a radius."""

    @property
    def points(self) -> tuple[Point, ...]: ...
    @property
    def radius(self) -> int: ...


@dataclass(slots=True)
class Claim:
    """A name that the other program gives to a net. The lowest ``rank`` wins."""

    rank: tuple[int, int]
    text: str
    member: Hashable


@dataclass(slots=True)
class Mark:
    """A name as it is written on a sheet, to become a label."""

    member: Hashable
    at: Point
    text: str
    angle: int
    sheet: str = ""


@dataclass(slots=True)
class Simplified:
    """Names of what had to be changed, for the report."""

    shapes: set[str] = field(default_factory=set)
    slots: set[str] = field(default_factory=set)
    offsets: set[str] = field(default_factory=set)
    copper: set[str] = field(default_factory=set)
    paste: set[str] = field(default_factory=set)

    def report(self, note: Callable[[str, Iterable[str]], None], program: str) -> None:
        if self.shapes:
            note(
                "These pads have a shape that CircuitForge does not have. They became rectangles of the same size, so"
                " check them before you order the board.",
                sorted_names(self.shapes),
            )
        if self.slots:
            note(
                "These pads have a long hole. CircuitForge has only round holes, so they became as wide as the short side"
                " of the long hole. The part will not fit, so do not have the board made without changing them.",
                sorted_names(self.slots),
            )
        if self.offsets:
            note(
                f"The hole of these pads is not in the middle in {program}. The hole stayed in its place and the copper"
                " became smaller.",
                sorted_names(self.offsets),
            )
        if self.paste:
            note(
                "These footprints have openings for solder paste of their own. They were left out, and CircuitForge"
                " puts paste on the whole pad.",
                sorted_names(self.paste),
            )


class Shelf:
    """The footprints of an import. Equal ones share a definition; changed copies get a name of their own."""

    def __init__(self, taken: Iterable[str], program: str) -> None:
        self.taken = set(taken)
        self.program = program
        self.used: dict[str, list[FootprintDef]] = defaultdict(list)

    def named(self, made: FootprintDef) -> FootprintDef:
        base = made.name if made.name not in self.taken else f"{made.name} ({self.program})"
        for known in self.used[base]:
            if _same(known, made):
                return known
        count = len(self.used[base]) + 1
        made = replace(made, name=base if count == 1 else f"{base} ({count})")
        self.used[base].append(made)
        return made


def _same(a: FootprintDef, b: FootprintDef) -> bool:
    """Whether two footprints differ by no more than rounding."""

    def flat(fp: FootprintDef) -> tuple[list[Any], list[int]]:
        names: list[Any] = [(p.number, p.shape, p.kind, p.drill, p.corner, round(p.rotation, 1)) for p in fp.pads]
        names += [len(s.points) for s in fp.silk]
        sizes = [v for p in fp.pads for v in (p.x, p.y, p.width, p.height)]
        sizes += [v for s in fp.silk for q in s.points for v in q] + [s.radius for s in fp.silk]
        return names, sizes

    (names, sizes), (others, numbers) = flat(a), flat(b)
    return names == others and all(abs(m - n) <= 100 for m, n in zip(sizes, numbers, strict=True))


def direction(v: Point) -> int:
    if abs(v[0]) >= abs(v[1]):
        return 0 if v[0] >= 0 else 180
    return 90 if v[1] > 0 else 270


def sorted_names(names: Iterable[str]) -> list[str]:
    return sorted(set(names), key=natural_key)


class Converter:
    """Holds the new project while it is made."""

    #: name of the other program, for the report
    program = ""

    def __init__(self, title: str) -> None:
        self.title = title
        self.notes: list[Note] = []
        self.library = builtin_library()
        self.sheet = Schematic()
        self.board = Board()
        self.renamed: dict[str, str] = {}
        self.refs: set[str] = set()
        self.connections: list[Connection] = []
        self.groups = Groups()
        #: group -> name of the net, once the groups are complete
        self.names: dict[Hashable, str] = {}

    def note(self, text: str, places: Iterable[str] = (), check: bool = True) -> None:
        self.notes.append(Note(text, list(places), check))

    def _ref(self, wanted: str, prefix: str, copy: bool = False) -> str:
        """A reference that CircuitForge accepts: it ends in a number and is used once."""
        wanted = wanted.strip()
        base, n = wanted, 1
        if not wanted:
            base = prefix
        elif wanted[-1].isdigit():
            if wanted.casefold() not in self.refs:
                self.refs.add(wanted.casefold())
                return wanted
            base, n = wanted + "_", 2
        while f"{base}{n}".casefold() in self.refs:
            n += 1
        self.refs.add(f"{base}{n}".casefold())
        if wanted and not copy:
            self.renamed[wanted] = f"{base}{n}"
        return f"{base}{n}"

    def _label(self, c: Connection, name: str) -> None:
        symbol = self.sheet.objects[c.symbol]
        assert isinstance(symbol, Symbol)
        pin = next(p for p in symbol.symbol.pins if p.number == c.pin)
        x, y = symbol.to_sheet((pin.x, pin.y))
        dx, dy = {0: (-1, 0), 90: (0, -1), 180: (1, 0), 270: (0, 1)}[pin.angle]
        far = symbol.to_sheet((pin.x + dx, pin.y + dy))
        made = Label(new_id("lbl"), (x, y), name, direction((far[0] - x, far[1] - y)))
        self.sheet.objects[made.id] = made

    def _repair(self) -> None:
        """Make the drawing connect exactly what the other program connects.

        In the other program two wires can touch without a connection, which means a
        connection in CircuitForge. Such nets are joined by labels instead.
        """
        wanted: dict[Hashable, set[tuple[str, str]]] = defaultdict(set)
        for c in self.connections:
            wanted[self.groups.find(c.group)].add((c.symbol, c.pin))
        group_of = {pin: group for group, pins in wanted.items() for pin in pins}
        redrawn: set[Hashable] = set()
        wrong: set[Hashable] = set()
        for _ in range(6):
            netlist = build_netlist(self.sheet)
            wrong = set()
            keep = set()
            for net in netlist.nets:
                mixed = {group_of[p.key] for p in net.pins if p.key in group_of}
                mixed |= {self.groups.find(("line", w.id)) for w in net.wires}
                if len(mixed) > 1:
                    # The largest net stays as it is, unless it runs through a pin of another one.
                    if not mixed & redrawn:
                        keep.add(max(mixed, key=lambda g: (len(wanted[g]), str(g))))
                    wrong |= mixed
            for group, pins in wanted.items():
                if len({id(netlist.by_pin.get(pin)) for pin in pins}) > 1:
                    wrong.add(group)
                    keep.discard(group)
            todo = wrong - redrawn - keep
            if not todo:
                break
            for wire in self.sheet.wires:
                if self.groups.find(("line", wire.id)) in todo:
                    del self.sheet.objects[wire.id]
            for c in self.connections:
                group = self.groups.find(c.group)
                if group in todo and (len(wanted[group]) > 1 or group in self.names):
                    self._label(c, self._net_name(group, c))
            redrawn |= todo
        self.sheet.revision += 1
        if redrawn:
            self.note(
                f"On these nets, wires touch in {self.program} without being connected. CircuitForge would connect them, so"
                " labels took the place of the wires.",
                sorted_names(self.names.get(g, "") for g in redrawn if g in self.names),
                check=False,
            )
        if wrong:
            self.note(
                f"These connections may differ from {self.program}. Compare them before you go on.",
                sorted_names(self._pin_name(p) for g in wrong for p in wanted[g])[:60],
            )

    def _pin_name(self, pin: tuple[str, str]) -> str:
        symbol = self.sheet.objects[pin[0]]
        assert isinstance(symbol, Symbol)
        return f"{symbol.ref}.{pin[1]}"

    def _net_name(self, group: Hashable, c: Connection) -> str:
        if group not in self.names:
            self.names[group] = f"N_{self._pin_name((c.symbol, c.pin)).replace('.', '_')}"
        return self.names[group]

    def _rename_nets(self, netlist: Netlist) -> None:
        """Give the nets on the PCB their names from the schematic, for further copies of the board too."""
        votes: dict[str, Counter[str]] = defaultdict(Counter)
        for comp in self.board.components:
            symbol = self.sheet.objects.get(comp.symbol or "")
            if isinstance(symbol, Symbol):
                pins = {symbol.pad_for(p.number): p.number for p in symbol.symbol.pins}
                for pad, net_id in comp.pad_nets:
                    if found := netlist.by_pin.get((symbol.id, pins.get(pad, ""))):
                        votes[net_id][found.name] += 1
        names = {n.id: n.name for n in self.board.nets}
        taken = {n.casefold() for i, n in names.items() if i not in votes}
        changes: dict[str, Any] = {}
        for net_id, count in sorted(votes.items(), key=lambda kv: -kv[1].total()):
            name = max(count, key=lambda n: (count[n], n))
            while name.casefold() in taken:
                name += "_"
            taken.add(name.casefold())
            net = self.board.objects[net_id]
            assert isinstance(net, Net)
            changes[net_id] = replace(net, name=name)
        self.board.apply(changes)

    def _tie(self, changes: dict[str, Any]) -> None:
        """Put parts that have found their symbol onto the board, and name those that have none."""
        only_board: list[str] = []
        for comp in self.board.components:
            if comp.id not in changes:
                ref = self._ref(comp.ref, comp.footprint.prefix)
                changes[comp.id] = replace(comp, ref=ref)
                if comp.footprint.pads and comp.footprint.prefix != "H":
                    only_board.append(ref)
        self.board.apply(changes)
        # The board may hold another footprint than the schematic asks for. The board was made, so it counts.
        for comp in self.board.components:
            symbol = self.sheet.objects.get(comp.symbol or "")
            if isinstance(symbol, Symbol) and symbol.footprint != comp.footprint.name:
                self.sheet.apply({symbol.id: replace(symbol, footprint=comp.footprint.name)})
        if self.renamed:
            self.note(
                "Every part in CircuitForge needs a name of its own that ends in a number, so these got a new one.",
                [f"{old} is now {new}" for old, new in sorted(self.renamed.items())],
            )
        if only_board and self.sheet.parts:
            self.note("These parts are on the PCB but not in the schematic.", sorted_names(only_board))

    def _name_nets(self, claims: Iterable[Claim], marks: Iterable[Mark]) -> None:
        """Every name goes to one net. A net whose name is taken gets the name of its sheet in front."""
        groups, names = self.groups, self.names
        owner: dict[str, Hashable] = {}
        others: set[str] = set()
        for claim in sorted(claims, key=lambda c: (*c.rank, c.text)):
            if claim.text:
                net = groups.find(claim.member)
                if owner.setdefault(claim.text.casefold(), net) == net:
                    names.setdefault(net, claim.text)
        for mark in marks:
            root, text = groups.find(mark.member), mark.text
            if owner.get(text.casefold()) != root and root not in names:
                base = f"{mark.sheet}/{text}" if mark.sheet else text or "NET"
                name, n = base, 2
                while name.casefold() in owner:
                    name, n = f"{base}_{n}", n + 1
                owner[name.casefold()] = root
                names[root] = name
            if names.get(root, text) != text:
                others.add(f"{text}: {names[root]}")
                text = names[root]
            made = Label(new_id("lbl"), mark.at, text, mark.angle)
            self.sheet.objects[made.id] = made
        if others:
            self.note(
                "These nets had more than one name. In CircuitForge every label shows the name that counts in"
                f" {self.program}.",
                sorted_names(others),
                check=False,
            )

    def _bring_in_step(self, library: dict[str, FootprintDef] | None = None) -> None:
        """Give the PCB the nets of the schematic, and say where the two disagreed."""
        netlist = build_netlist(self.sheet)
        self._rename_nets(netlist)
        plan = plan_board_update(self.sheet, self.board, False, library, netlist, skip_problems=True)
        moves = [d for d in plan.differences if d.kind is Kind.NET and d.text.startswith("Move from ")]
        fresh = [d.subject for d in moves if d.text.startswith("Move from (no net) ")]
        moved = [f"{d.subject}: {d.text}" for d in moves if d.subject not in fresh]
        self.board.apply(plan.changes)
        if fresh:
            self.note("These pads had no net on the PCB and got the one from the schematic.", fresh)
        if moved:
            self.note(
                "The PCB and the schematic disagree about these pads in the original too. The schematic was followed.",
                moved,
            )


# -- helpers -------------------------------------------------------------------------------------------


#: Middle of the page, which is A4 on its side.
_MIDDLE = (mm(148.5), mm(105))


def side_by_side(boxes: Sequence[BBox]) -> list[Point]:
    """How far to move each sheet, so that all are beside and below each other, on the grid."""
    offsets: list[Point] = []
    columns = math.ceil(math.sqrt(len(boxes)))
    gap, top = mm(20), 0
    for start in range(0, len(boxes), columns):
        left, lowest = 0, 0
        for box in boxes[start : start + columns]:
            offsets.append(
                (math.ceil((left - box[0]) / GRID) * GRID, math.floor((top - box[3]) / GRID) * GRID)
                if len(boxes) > 1
                else (0, 0)
            )
            left += box[2] - box[0] + gap
            lowest = max(lowest, box[3] - box[1])
        top -= lowest + gap
    # Around the middle of the page, like a drawing that was made here.
    x0, y0, x1, y1 = bbox_of(
        (x + dx, y + dy) for (dx, dy), box in zip(offsets, boxes, strict=True) for x, y in (box[:2], box[2:])
    )
    mx, my = ((c - (a + b) // 2) // GRID * GRID for a, b, c in ((x0, x1, _MIDDLE[0]), (y0, y1, _MIDDLE[1])))
    return [(x + mx, y + my) for x, y in offsets]


def board_drawing(shapes: list[SilkShape], side: Layer, category: str) -> Component:
    """Lines and texts on the silkscreen that belong to no part."""
    if side is Layer.BOTTOM:  # a part on the bottom is mirrored when it is placed
        shapes = [SilkShape(tuple((-x, y) for x, y in s.points), s.radius) for s in shapes]
    x, y = shapes[0].points[0]
    definition = FootprintDef(
        f"Board drawing ({side.value})",
        category,
        "Lines and texts on the silkscreen of the board",
        "DRAWING",
        (),
        tuple(shapes),
        (x - 1_000, y - 1_000, x + 1_000, y + 1_000),
    )
    return Component(new_id("cmp"), "", "", definition, (0, 0), side=side, label=LabelPlace.HIDDEN)


def corners(points: tuple[Point, ...], radius: int) -> Iterator[Point]:
    x0, y0, x1, y1 = bbox_of(points, radius)
    yield from ((x0, y0), (x1, y1))


def without_repeats(points: tuple[Point, ...]) -> tuple[Point, ...]:
    kept: list[Point] = []
    for p in points:
        if not kept or p != kept[-1]:
            kept.append(p)
    if len(kept) > 1 and kept[0] == kept[-1]:
        kept.pop()
    # Corners on a straight line, also where the line turns back on itself.
    changed = True
    while changed and len(kept) > 3:
        changed = False
        for i in range(len(kept)):
            a, b, c = kept[i - 1], kept[i], kept[(i + 1) % len(kept)]
            if (b[0] - a[0]) * (c[1] - b[1]) == (b[1] - a[1]) * (c[0] - b[0]):
                del kept[i]
                changed = True
                break
    return tuple(kept)


def middle(points: Iterable[Point]) -> Point:
    x0, y0, x1, y1 = bbox_of(points)
    return ((x0 + x1) // 2, (y0 + y1) // 2)


def board_edges(shapes: Sequence[tuple[Point, ...]], note: Callable[[str], None]) -> list[Outline | Cutout]:
    """The outline, which is the first shape, and the other shapes as cut-outs. Curves become round corners again."""
    outer, *others = shapes
    made: list[Outline | Cutout] = [Outline(*with_curves(outer))]
    rings: list[tuple[Point, ...]] = []
    odd = 0
    for shape in others:
        inside = all(point_in_polygon(p, outer) for p in shape)
        if not inside or any(point_in_polygon(shape[0], ring) or point_in_polygon(ring[0], shape) for ring in rings):
            odd += 1
            continue
        rings.append(shape)
        made.append(Cutout(new_id("cut"), *with_curves(shape)))
    if odd:
        note(
            f"{odd} closed shapes on the board edge layer were left out, because they lie outside the board or in a"
            " cut-out."
        )
    return made


def outlines(lines: Sequence[Drawn]) -> list[tuple[Point, ...]]:
    """The closed shapes made of these lines, largest first."""
    shapes: list[tuple[Point, ...]] = []
    loose: list[list[Point]] = []
    for line in lines:
        if line.radius:
            (x, y), r = line.points[0], line.radius
            turns = [2 * math.pi * k / 72 for k in range(72)]
            shapes.append(tuple((x + round(r * math.cos(t)), y + round(r * math.sin(t))) for t in turns))
        elif line.points[0] == line.points[-1]:
            shapes.append(line.points)
        else:
            loose.append(list(line.points))
    near = mm(0.05)
    while loose:
        chain = loose.pop()
        while True:
            end = chain[-1]
            for i, other in enumerate(loose):
                if math.dist(end, other[0]) <= near or math.dist(end, other[-1]) <= near:
                    piece = loose.pop(i)
                    chain += (piece if math.dist(end, piece[0]) <= near else piece[::-1])[1:]
                    break
            else:
                break
            if math.dist(chain[0], chain[-1]) <= near:
                break
        if len(chain) > 3 and math.dist(chain[0], chain[-1]) <= near:
            shapes.append(tuple(chain[:-1]))
    good = [p for p in (without_repeats(s) for s in shapes) if not polygon_problem(p)]
    good.sort(key=lambda p: abs(polygon_area(p)), reverse=True)
    return good
