"""Turns the sheets of a KiCad schematic into one CircuitForge schematic.

KiCad joins things in ways that a single flat sheet does not have: names that
count only on their own sheet, pins on the edge of a sheet, buses, and hidden
supply pins. All of them are followed here first, as groups. The labels in the
result then get names that are different wherever the nets are.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Hashable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from . import kicad
from .converting import Connection, Converter, sorted_names
from .geometry import BBox, Point, bbox_of, local_to_board
from .kicad import Node, Stroke, bus_members, pin_numbers, point_list, readable, stroke_of
from .model import FootprintDef, new_id
from .netlist import on_wire
from .project import ProjectError
from .schematic import GRID, Label, NoConnect, PinDef, PinType, Symbol, SymbolDef, SymbolShape, Wire
from .units import mm

CATEGORY = "KiCad"
_MOST_SHEETS = 500
#: Middle of the page, which is A4 on its side.
_MIDDLE = (mm(148.5), mm(105))
_PIN_TYPES = {
    "input": PinType.INPUT,
    "output": PinType.OUTPUT,
    "bidirectional": PinType.BIDIRECTIONAL,
    "tri_state": PinType.TRI_STATE,
    "passive": PinType.PASSIVE,
    "power_in": PinType.POWER_IN,
    "power_out": PinType.POWER_OUT,
    "open_collector": PinType.OPEN_COLLECTOR,
    "open_emitter": PinType.OPEN_COLLECTOR,
    "no_connect": PinType.NOT_CONNECTED,
}
#: How strongly a name counts when a net has several.
_GLOBAL, _LOCAL, _EDGE, _PIN = range(4)
_NAMED = {"global_label": _GLOBAL, "label": _LOCAL, "hierarchical_label": _EDGE}


@dataclass(slots=True)
class Page:
    """One sheet as often as it is used; each use has its own names and references."""

    key: int
    path: str  # as in the file: /id of the root/id of the sheet
    name: str  # for people: "Power/Regulator", "" for the root
    root: Node
    folder: Path
    depth: int
    aliases: dict[str, list[str]] = field(default_factory=dict)
    offset: Point = (0, 0)


@dataclass(slots=True)
class _Unit:
    """One drawing of a part. A part such as a double op-amp has several."""

    page: Page
    node: Node
    library: Node
    unit: int
    style: int

    @property
    def at(self) -> Point:
        x, y = (self.node.get("at") or Node()).point()
        return (x + self.page.offset[0], y + self.page.offset[1])

    @property
    def turn(self) -> tuple[int, bool]:
        """Rotation and mirroring in CircuitForge's order: first mirrored, then turned."""
        angle = round((self.node.get("at") or Node()).number(2) / 90) * 90
        mirror = self.node.value("mirror")
        if mirror == "y":
            return -angle % 360, True
        if mirror == "x":
            return (180 - angle) % 360, True
        return angle % 360, False

    def place(self, p: Point) -> Point:
        rotation, mirrored = self.turn
        return local_to_board(p, self.at, rotation, mirrored)

    def bodies(self) -> list[Node]:
        """The parts of the library symbol that belong to this unit."""
        found = []
        for child in self.library.all("symbol"):
            match = re.search(r"_(\d+)_(\d+)$", child.text())
            if match and int(match[1]) in (0, self.unit) and int(match[2]) in (0, self.style):
                found.append(child)
        return found


def _property(node: Node, name: str) -> str:
    return next((p.text(1) for p in node.all("property") if p.text().casefold() == name.casefold()), "")


def _name_and_file(sheet: Node) -> tuple[str, str]:
    """KiCad 6 wrote the names of these two properties in the language of the user, so their form decides."""
    title = _property(sheet, "Sheetname") or _property(sheet, "Sheet name")
    file = _property(sheet, "Sheetfile") or _property(sheet, "Sheet file")
    rest = [p.text(1) for p in sheet.all("property")]
    file = file or next((t for t in rest if t.endswith(kicad.SHEET)), "")
    return title or next((t for t in rest if t != file), ""), file


def _library_point(node: Node | None) -> Point:
    """Symbols in the library are the one place where KiCad counts Y upwards."""
    return (node.length(0), node.length(1)) if node else (0, 0)


class SheetReader:
    """Fills the schematic of a :class:`Converter` from ``.kicad_sch`` files."""

    def __init__(
        self, target: Converter, sheets: list[Path], settings: dict[str, Any], board_paths: dict[str, str]
    ) -> None:
        self.target, self.settings = target, settings
        #: board part -> path of its symbol, from the board that was read before
        self.board_paths = board_paths
        self.groups = target.groups
        self.pages: list[Page] = []
        #: groups of names for buses, which all sheets share
        self._aliases: dict[str, list[str]] = {}
        #: path of a symbol in KiCad -> symbol
        self.symbols: dict[str, str] = {}
        #: symbol -> name of the footprint in KiCad
        self.wanted: dict[str, str] = {}
        self.off_board: list[str] = []
        self._files: dict[Path, Node] = {}
        self._missing: list[str] = []
        self._other_names: set[str] = set()
        #: (strength, depth, text) of the names of a net, by a member of its group
        self._claims: list[tuple[int, int, str, Hashable]] = []
        self._labels: list[tuple[Hashable, Point, str, int]] = []
        self._buses: dict[int, list[Wire]] = {}
        self._through: dict[int, list[Wire]] = {}
        #: page -> pins on the edges of the sheets it contains, with the page behind each
        self._pins_of_sheets: dict[int, list[tuple[Page, Node]]] = {}
        #: page -> names of buses on it: strength, text, position, and the page whose nets are meant
        self._bus_names: dict[int, list[tuple[int, str, Point, Page]]] = {}
        self._symbols: dict[tuple[int, str], Node] = {}
        self._unknown: list[str] = []
        self._numbered: list[str] = []
        self._hidden: set[str] = set()
        self._flags = 0
        for sheet in sheets:
            root = self._read(sheet)
            self._visit(root, sheet, f"/{root.value('uuid')}", "", ())
        self._old_instances = self._instances()

    # -- the sheets ---------------------------------------------------------------------------

    def _read(self, path: Path) -> Node:
        real = path.resolve()
        if real not in self._files:
            self._files[real] = kicad.read(path, "kicad_sch")
        return self._files[real]

    def _visit(self, root: Node, file: Path, path: str, name: str, above: tuple[Path, ...]) -> Page:
        if len(self.pages) >= _MOST_SHEETS or len(above) > 30:
            raise ProjectError(f"The schematic has more than {_MOST_SHEETS} sheets")
        self._read_aliases(root)
        page = Page(len(self.pages), path, name, root, file.parent, len(above), self._aliases)
        self.pages.append(page)
        for sheet in root.all("sheet"):
            title, inside = _name_and_file(sheet)
            below = file.parent / inside
            inner = "/".join(p for p in (name, readable(title)) if p)
            real = below.resolve()
            if real in (*above, file.resolve()):
                raise ProjectError(f"{below.name}: the sheet contains itself")
            if below.suffix != kicad.SHEET or not below.is_file():
                self._missing.append(f"{inner} ({below.name})")
                continue
            child = self._visit(
                self._read(below), below, f"{path}/{sheet.value('uuid')}", inner, (*above, file.resolve())
            )
            self._edges(page, child, sheet)
        return page

    def _read_aliases(self, root: Node) -> None:
        for alias in root.all("bus_alias"):
            self._aliases.setdefault(alias.text(), (alias.get("members") or Node()).values)
        shared = kicad.setting(self.settings, "schematic", "bus_aliases")
        for name, members in shared.items() if isinstance(shared, dict) else ():
            if isinstance(members, list):
                self._aliases.setdefault(name, [m for m in members if isinstance(m, str)])

    def _edges(self, page: Page, child: Page, sheet: Node) -> None:
        """Remember the pins on the edge of a sheet; they join a net outside with one inside."""
        for pin in sheet.all("pin"):
            self._pins_of_sheets.setdefault(page.key, []).append((child, pin))

    def _instances(self) -> dict[str, Node]:
        """KiCad 6 keeps the references of all sheets in the first one."""
        found: dict[str, Node] = {}
        for page in self.pages:
            if page.depth == 0 and (listed := page.root.get("symbol_instances")):
                for node in listed.all("path"):
                    found[page.path + node.text()] = node
        return found

    def _arrange(self) -> None:
        """Put the sheets beside and below each other, on the grid."""
        boxes: list[BBox] = []
        for page in self.pages:
            points = [p.point() for n in page.root.all("wire", "bus") for p in (n.get("pts") or Node()).children] + [
                a.point()
                for n in page.root.all("symbol", "label", "global_label", "hierarchical_label")
                if (a := n.get("at"))
            ]
            boxes.append(bbox_of(points or [(0, 0)], mm(15)))
        columns = math.ceil(math.sqrt(len(self.pages)))
        gap, top = mm(20), 0
        for start in range(0, len(self.pages), columns):
            left, lowest = 0, 0
            for page, box in list(zip(self.pages, boxes, strict=True))[start : start + columns]:
                if len(self.pages) > 1:
                    page.offset = (
                        math.ceil((left - box[0]) / GRID) * GRID,
                        math.floor((top - box[3]) / GRID) * GRID,
                    )
                left += box[2] - box[0] + gap
                lowest = max(lowest, box[3] - box[1])
            top -= lowest + gap
        # Around the middle of the page, like a drawing that was made here.
        placed = [
            (x + page.offset[0], y + page.offset[1])
            for page, box in zip(self.pages, boxes, strict=True)
            for x, y in (box[:2], box[2:])
        ]
        x0, y0, x1, y1 = bbox_of(placed)
        dx, dy = ((c - (a + b) // 2) // GRID * GRID for a, b, c in ((x0, x1, _MIDDLE[0]), (y0, y1, _MIDDLE[1])))
        for page in self.pages:
            page.offset = (page.offset[0] + dx, page.offset[1] + dy)

    # -- everything ---------------------------------------------------------------------------

    def run(self) -> None:
        self._arrange()
        units: dict[Hashable, list[_Unit]] = {}
        for page in self.pages:
            self._wires(page)
            self._names(page)
        for page in self.pages:
            for node in page.root.all("symbol"):
                self._symbol(page, node, units)
        order = sorted(units.values(), key=lambda g: not self._reference(g[0])[-1:].isdigit())
        footprints = {
            path: comp.footprint for comp in self.target.board.components if (path := self.board_paths.get(comp.id))
        }
        by_ref = {c.ref.casefold(): c.footprint for c in self.target.board.components if c.ref}
        for group in order:
            self._part(group, footprints, by_ref)
        for page in self.pages:
            self._join_buses(page)
        self._name_nets()
        self.target._repair()
        self._report()

    # -- wires and names ----------------------------------------------------------------------

    def _at(self, page: Page, node: Node) -> Point:
        x, y = (node.get("at") or Node()).point()
        return (x + page.offset[0], y + page.offset[1])

    def _wires(self, page: Page) -> None:
        dx, dy = page.offset
        lines: list[Wire] = []
        buses: list[Wire] = []
        for node in page.root.all("wire", "bus"):
            points = [(x + dx, y + dy) for x, y in point_list(node.get("pts"))]
            for a, b in zip(points, points[1:], strict=False):
                if a == b:
                    continue
                made = Wire(new_id("wir"), a, b)
                if node.name == "bus":
                    buses.append(made)
                    kind = "busat"
                else:
                    lines.append(made)
                    self.target.sheet.objects[made.id] = made
                    kind = "at"
                self.groups.join(("line", made.id), (kind, page.key, a))
                self.groups.join(("line", made.id), (kind, page.key, b))
        self._through[page.key], self._buses[page.key] = lines, buses
        for node in page.root.all("junction"):
            at = self._at(page, node)
            self._tie(page, at)
        for node in page.root.all("no_connect"):
            mark = NoConnect(new_id("ncm"), self._at(page, node))
            self.target.sheet.objects[mark.id] = mark

    def _tie(self, page: Page, at: Point) -> bool:
        """Join everything that runs through a point. Tells whether a bus does."""
        for wire in self._through[page.key]:
            if on_wire(at, wire):
                self.groups.join(("line", wire.id), ("at", page.key, at))
        found = False
        for wire in self._buses[page.key]:
            if on_wire(at, wire):
                self.groups.join(("line", wire.id), ("busat", page.key, at))
                found = True
        return found

    def _names(self, page: Page) -> None:
        for node in page.root.all(*_NAMED):
            at, text = self._at(page, node), kicad.plain(node.text())
            angle = round((node.get("at") or Node()).number(2) / 90) % 4 * 90
            rank = _NAMED[node.name]
            self._tie(page, at)
            if bus_members(text, page.aliases) is not None:
                self._bus_names.setdefault(page.key, []).append((rank, text, at, page))
                continue
            scope: Hashable = ("global", text) if rank == _GLOBAL else ("local", page.key, text)
            self._name(page, rank, text, ("at", page.key, at), scope)
            self._labels.append((("at", page.key, at), at, text, angle))
        for child, pin in self._pins_of_sheets.get(page.key, ()):
            at, text = self._at(page, pin), kicad.plain(pin.text())
            angle = (round((pin.get("at") or Node()).number(2) / 90) + 2) % 4 * 90
            self._tie(page, at)
            if bus_members(text, child.aliases) is not None:
                self._bus_names.setdefault(page.key, []).append((_PIN, text, at, child))
                continue
            self.groups.join(("at", page.key, at), ("edge", child.key, text))
            if any(kicad.plain(n.text()) == text for n in child.root.all("hierarchical_label")):
                self.groups.join(("edge", child.key, text), ("local", child.key, text))
            self._claims.append((_PIN, page.depth, readable(text), ("at", page.key, at)))
            self._labels.append((("at", page.key, at), at, text, angle))

    def _name(self, page: Page, rank: int, text: str, member: Hashable, scope: Hashable) -> None:
        self.groups.join(member, scope)
        if rank == _GLOBAL:  # a name that counts everywhere also counts on its own sheet
            self.groups.join(scope, ("local", page.key, text))
        self._claims.append((rank, page.depth, readable(text), member))

    def _join_buses(self, page: Page) -> None:
        """Nets of a bus that has different names on both sides of a sheet's edge."""
        found: dict[Hashable, list[tuple[int, str, Page]]] = defaultdict(list)
        for rank, text, at, scope in self._bus_names.get(page.key, ()):
            found[self.groups.find(("busat", page.key, at))].append((rank, text, scope))
        for names in found.values():
            names.sort(key=lambda n: n[0])
            rank, text, scope = names[0]
            first = bus_members(text, scope.aliases) or []
            if rank == _GLOBAL:
                for member in first:
                    self.groups.join(("global", member), ("local", page.key, member))
            for kind, other, where in names if rank == _PIN else names[1:]:
                if kind == _LOCAL:
                    continue  # two names on one bus do not join its nets
                members = bus_members(other, where.aliases) or []
                if kind == _GLOBAL:
                    for member in members:
                        self.groups.join(("global", member), ("local", page.key, member))
                    continue
                # By name where they agree, else by their place in the bus.
                same = set(first) >= set(members)
                for index, member in enumerate(members):
                    if same or index < len(first):
                        inner = ("local", where.key, member)
                        outer = member if same else first[index]
                        self.groups.join(inner, ("local", page.key, outer))

    # -- parts --------------------------------------------------------------------------------

    def _instance(self, page: Page, node: Node) -> Node | None:
        listed = node.get("instances")
        for project in listed.all("project") if listed else ():
            for path in project.all("path"):
                if path.text() == page.path:
                    return path
        return self._old_instances.get(f"{page.path}/{node.value('uuid')}")

    def _reference(self, unit: _Unit) -> str:
        found = self._instance(unit.page, unit.node)
        return ((found.value("reference") if found else "") or _property(unit.node, "Reference")).strip()

    def _symbol(self, page: Page, node: Node, units: dict[Hashable, list[_Unit]]) -> None:
        library = self._library(page, node.value("lib_name") or node.value("lib_id"))
        ref = _property(node, "Reference")
        if library is None:
            self._unknown.append(ref or node.value("lib_id"))
            return
        found = self._instance(page, node)
        number = found.value("unit") if found else ""
        style = node.value("body_style") or node.value("convert") or "1"
        unit = int(n) if (n := number or node.value("unit", "1")).isdigit() else 1
        made = _Unit(page, node, library, unit, int(style) if style.isdigit() else 1)
        # Supply symbols of old libraries are known only by their reference, such as #PWR01.
        if library.get("power") or "power" in library.values or ref.startswith("#"):
            self._power(made)
            return
        ref = self._reference(made)
        key: Hashable = (ref.casefold(), 1) if ref[-1:].isdigit() else (page.key, id(node))
        copy = 1
        while any(other.unit == unit for other in units.get(key, ())):  # two parts with one name
            copy += 1
            key = (ref.casefold(), copy)
        units.setdefault(key, []).append(made)

    def _library(self, page: Page, name: str) -> Node | None:
        """A symbol of the sheet's own library, with what it takes over from its base."""
        known = self._symbols.get((page.key, name))
        if known is None:
            listed = {s.text(): s for s in (page.root.get("lib_symbols") or Node()).all("symbol")}
            known = listed.get(name)
            seen = {name}
            while known is not None and (base := known.value("extends")) and base not in seen:
                seen.add(base)
                parent = listed.get(base) or listed.get(f"{name.partition(':')[0]}:{base}")
                if parent is None:
                    break
                joined = Node()
                joined.name, joined.values = "symbol", known.values
                joined.children = [c for c in known.children if c.name != "extends"] + parent.children
                known = joined
            if known is None:
                return None
            self._symbols[page.key, name] = known
        return known

    def _drawing(self, unit: _Unit) -> list[Stroke]:
        found = []
        for body in unit.bodies():
            for child in body.children:
                stroke = stroke_of(child)
                if stroke:  # the reader counts Y downwards, but symbols do not
                    found.append(replace(stroke, points=tuple((x, -y) for x, y in stroke.points)))
        return found

    @staticmethod
    def _pins(unit: _Unit) -> list[Node]:
        return [pin for body in unit.bodies() for pin in body.all("pin")]

    def _power(self, unit: _Unit) -> None:
        """A supply symbol names its net after its value. A power flag names nothing and is not needed here."""
        pins = self._pins(unit)
        kind = unit.library.get("power")
        text = kicad.plain(_property(unit.node, "Value"))
        if kind is None and "power" not in unit.library.values and pins:
            text = (pins[0].get("name") or Node()).text()
        for pin in pins:
            at = unit.place(_library_point(pin.get("at")))
            self._tie_pin(unit.page, at)
            if pin.text() != "power_in":
                self._flags += 1
                continue
            member = ("at", unit.page.key, at)
            local = kind is not None and kind.text() == "local"
            scope: Hashable = ("local", unit.page.key, text) if local else ("global", text)
            self._name(unit.page, _LOCAL if local else _GLOBAL, text, member, scope)
            name = readable(text)
            if local or len(pins) != 1 or not name:
                self._labels.append((member, at, text, 0))
                continue
            shapes = tuple(SymbolShape(s.points, s.radius, s.filled) for s in self._drawing(unit))
            spot = _library_point(pin.get("at"))
            definition = SymbolDef(
                unit.library.text().rpartition(":")[2] or name,
                CATEGORY,
                f"{name}: joins every net with this name",
                "",
                (PinDef("1", "", spot[0], spot[1], 90, 0, PinType.POWER_IN),),
                shapes,
                name,
                power=True,
                show_pins=False,
            )
            rotation, mirrored = unit.turn
            made = Symbol(new_id("sym"), "", name, definition, unit.at, rotation, mirrored)
            self.target.sheet.objects[made.id] = made

    def _tie_pin(self, page: Page, at: Point) -> None:
        self.groups.find(("at", page.key, at))

    def _part(self, group: list[_Unit], on_board: dict[str, FootprintDef], by_ref: dict[str, FootprintDef]) -> None:
        first = group[0]
        wanted = self._reference(first)
        prefix = re.sub(r"[^A-Za-z]", "", _property(first.library, "Reference")) or "X"
        base = wanted.rstrip("?*") if not wanted[-1:].isdigit() else wanted
        ref = self.target._ref(base, prefix)
        if base != wanted and ref != wanted:
            self.target.renamed.pop(base, None)
            self._numbered.append(ref)
        key = new_id("sym")
        paths = [f"{unit.page.path}/{unit.node.value('uuid')}" for unit in group]
        # The board leaves out the id of the root sheet.
        short = ["/" + p.split("/", 2)[2] for p in paths]
        for path in short:
            self.symbols[path] = key
        footprint = next((on_board[p] for p in short if p in on_board), None) or by_ref.get(wanted.casefold())
        single = len(group) == 1
        rotation, mirrored = first.turn if single else (0, False)
        origin = first.at

        def local(unit: _Unit, p: Point) -> Point:
            if single:
                return p
            x, y = unit.place(p)
            return (x - origin[0], y - origin[1])

        pins: list[PinDef] = []
        shapes: list[SymbolShape] = []
        drawn: dict[str, Hashable] = {}
        for unit in group:
            shapes += [
                SymbolShape(tuple(local(unit, p) for p in s.points), s.radius, s.filled) for s in self._drawing(unit)
            ]
            names = {p.text(): p for p in unit.node.all("pin")}
            for pin in self._pins(unit):
                self._pin(key, unit, pin, names, local, pins, drawn)
        library = first.library
        hidden = [
            (child := library.get(name)) is not None and (child.flag("hide") or "hide" in child.values)
            for name in ("pin_names", "pin_numbers")
        ]
        body = _property(first.node, "Description") or _property(library, "Description")
        definition = SymbolDef(
            library.text().rpartition(":")[2] or prefix,
            CATEGORY,
            readable(body or _property(library, "ki_description")) or "Imported from KiCad",
            prefix,
            tuple(pins),
            tuple(shapes),
            show_pins=not all(hidden),
        )
        symbol = Symbol(
            key,
            ref,
            readable(_property(first.node, "Value")),
            definition,
            origin,
            rotation,
            mirrored,
            footprint.name if footprint else None,
            pin_map=tuple(sorted((p.number, p.number.rstrip("'")) for p in pins if p.number.endswith("'"))),
            properties=self._properties(first.node),
        )
        self.target.sheet.objects[key] = symbol
        if not first.node.flag("on_board", True):
            self.off_board.append(ref)
        elif name := _property(first.node, "Footprint"):
            self.wanted[key] = name

    def _pin(
        self,
        key: str,
        unit: _Unit,
        pin: Node,
        chosen: dict[str, Node],
        local: Any,
        pins: list[PinDef],
        drawn: dict[str, Hashable],
    ) -> None:
        number_node, name_node = pin.get("number") or Node(), pin.get("name") or Node()
        name, kind = name_node.text(), pin.text()
        if (used := chosen.get(number_node.text())) and (other := used.value("alternate")):
            for option in pin.all("alternate"):
                if option.text() == other:
                    name, kind = other, option.text(1)
        at_node = pin.get("at") or Node()
        spot = _library_point(at_node)
        angle = round(at_node.number(2) / 90) % 4 * 90
        length = pin.child_length("length")
        hide = pin.flag("hide")
        at = unit.place(spot)
        node = local(unit, spot)
        way = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[angle]
        far = local(unit, (spot[0] + way[0], spot[1] + way[1]))
        angle = {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}[far[0] - node[0], far[1] - node[1]]
        member: Hashable = ("at", unit.page.key, at)
        self._tie_pin(unit.page, at)
        for extra, number in enumerate(pin_numbers(number_node.text())):
            shown = number
            if number in drawn:
                # The same pad drawn twice is one net, wherever the two are.
                self.groups.join(drawn[number], member)
                if any(p.number.rstrip("'") == number and (p.x, p.y) == node for p in pins):
                    continue
                while any(p.number == shown for p in pins):
                    shown += "'"
            drawn.setdefault(number, member)
            text = readable(name) if not extra else ""
            pin_type = _PIN_TYPES.get(kind, PinType.UNSPECIFIED if kind == "unspecified" else PinType.PASSIVE)
            pins.append(PinDef(shown, text, node[0], node[1], angle, 0 if hide else max(0, length), pin_type))
            self.target.connections.append(Connection(key, shown, at, member, 0))
        if hide and kind == "power_in" and name not in ("", "~"):
            self._name(unit.page, _GLOBAL, name, member, ("global", name))
            self._labels.append((member, at, name, (angle + 180) % 360))
            self._hidden.add(readable(name))

    @staticmethod
    def _properties(node: Node) -> tuple[tuple[str, str], ...]:
        skipped = {"reference", "value", "footprint", "description", "sheetname", "sheetfile"}
        found: dict[str, str] = {}
        for child in node.all("property"):
            name, text = child.text().strip(), " ".join(child.text(1).split())
            if name.casefold() in skipped or name.startswith(("ki_", "Sim.")) or not name or text in ("", "~"):
                continue
            found.setdefault(name, text)
        if node.flag("dnp"):
            found.setdefault("DNP", "Do not fit this part")
        return tuple(sorted(found.items()))

    # -- names of the nets --------------------------------------------------------------------

    def _name_nets(self) -> None:
        """Every name goes to one net. A net whose name is taken gets the name of its sheet in front."""
        groups, names = self.groups, self.target.names
        owner: dict[str, Hashable] = {}
        for _, _, text, member in sorted(self._claims, key=lambda c: c[:3]):
            if text:
                owner.setdefault(text.casefold(), groups.find(member))
                names_of = owner[text.casefold()]
                if names_of == groups.find(member):
                    names.setdefault(names_of, text)
        for member, at, raw, angle in self._labels:
            root, text = groups.find(member), readable(raw)
            if owner.get(text.casefold()) != root and root not in names:
                assert isinstance(member, tuple)
                page = self.pages[member[1]]
                base = f"{page.name}/{text}" if page.name else text or "NET"
                name, n = base, 2
                while name.casefold() in owner:
                    name, n = f"{base}_{n}", n + 1
                owner[name.casefold()] = root
                names[root] = name
            if names.get(root, text) != text:
                self._other_names.add(f"{text}: {names[root]}")
                text = names[root]
            made = Label(new_id("lbl"), at, text, angle)
            self.target.sheet.objects[made.id] = made

    # -- report -------------------------------------------------------------------------------

    def _report(self) -> None:
        note = self.target.note
        if self._other_names:
            note(
                "These nets had more than one name. In CircuitForge every label shows the name that counts in KiCad.",
                sorted_names(self._other_names),
                check=False,
            )
        if self._missing:
            note("These sheets were not found beside the project, so what is on them is missing.", self._missing)
        if self._unknown:
            note("These symbols are not in the file and were left out.", sorted_names(self._unknown))
        if self._numbered:
            note("These parts had no number yet and got one.", sorted_names(self._numbered), check=False)
        if len(self.pages) > 1:
            note(
                f"The schematic has {len(self.pages)} sheets. They are next to each other on one sheet, and labels join"
                " them. Names that were used for different nets on different sheets got the name of the sheet in front.",
                [p.name or "Main sheet" for p in self.pages],
                check=False,
            )
        if any(self._buses.values()):
            note("Buses are not drawn. Their nets are joined by labels instead.", check=False)
        if self._hidden:
            note(
                "KiCad joins the hidden supply pins of some parts to these nets. The pins are visible here and have a"
                " label.",
                sorted_names(self._hidden),
                check=False,
            )
        if self._flags:
            note("Power flags were left out. They only serve KiCad's own check.", check=False)
        if self.off_board:
            note("These parts are marked in KiCad as not on the board.", sorted_names(self.off_board), check=False)
        roots = [p.root for p in self.pages]
        texts = sum(1 for r in roots for _ in r.all("text", "text_box", "table"))
        pictures = sum(1 for r in roots for _ in r.all("image"))
        lines = sum(1 for r in roots for _ in r.all("polyline", "rectangle", "circle", "arc", "bezier"))
        if texts or pictures or lines:
            found = [
                f"{n} {word}{'' if n == 1 else 's'}"
                for n, word in ((texts, "text"), (pictures, "picture"), (lines, "drawing"))
                if n
            ]
            note(f"Notes on the schematic were left out: {', '.join(found)}.", check=False)


__all__ = ["CATEGORY", "SheetReader"]
