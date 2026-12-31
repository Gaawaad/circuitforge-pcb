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
from collections.abc import Hashable, Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from typing import Any, Protocol

from .geometry import Point, bbox_of, polygon_area, polygon_problem
from .imported import Note
from .library import builtin_library
from .model import Board, FootprintDef, Net, natural_key, new_id
from .netlist import Netlist, build_netlist
from .schematic import Label, Schematic, Symbol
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
