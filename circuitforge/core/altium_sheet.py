"""Turns the sheets of an Altium schematic into one CircuitForge schematic.

Altium joins things in ways that a single flat sheet does not have: names that
count only on their own sheet, ports and the entries of sheet symbols, buses,
signal harnesses, sheets that are used several times, and hidden pins. All of
them are followed here first, as groups. The labels in the result then get
names that are different wherever the nets are.

A bus and a harness are both a *bundle* of nets here. Bundles are joined with
each other first, and then the nets in them: those of a bus by their numbers,
those of a harness by their names.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Hashable, Iterator
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from .altium import Files, Record, SheetFile, read_sheet, readable
from .converting import Claim, Connection, Converter, Groups, Mark, direction, side_by_side, sorted_names
from .geometry import BBox, Point, bbox_of
from .model import Component, new_id
from .netlist import build_netlist, on_wire
from .project import ProjectError
from .schematic import Junction, NoConnect, PinDef, PinType, Symbol, SymbolDef, SymbolShape, Wire
from .strokes import Stroke, curve_points, swept
from .units import mm

CATEGORY = "Altium"
_MOST_SHEETS = 500
_UNIT = 254_000
_WAYS: dict[int, Point] = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}
_PIN_TYPES = (
    PinType.INPUT,
    PinType.BIDIRECTIONAL,
    PinType.OUTPUT,
    PinType.OPEN_COLLECTOR,
    PinType.PASSIVE,
    PinType.TRI_STATE,
    PinType.OPEN_COLLECTOR,
    PinType.POWER_IN,
)
# The kinds of records that matter here.
_PART, _PIN, _BEZIER, _LINES, _POLYGON, _ELLIPSE, _PIE = 1, 2, 5, 6, 7, 8, 9
_ROUND_BOX, _OVAL_ARC, _ARC, _LINE, _BOX, _SHEET, _ENTRY = 10, 11, 12, 13, 14, 15, 16
_POWER, _PORT, _OPEN, _LABEL, _BUS, _WIRE = 17, 18, 22, 25, 26, 27
_JUNCTION, _NAME, _SHEET_NAME, _SHEET_FILE, _PARAMETER = 29, 34, 32, 33, 41
_MODEL, _MAP, _MASK = 45, 47, 211
_CONNECTOR, _MEMBER, _HARNESS = 215, 216, 218
#: How strongly a name counts when a net has several.
_GLOBAL, _LOCAL, _EDGE, _INSIDE = range(4)
#: What HierarchyMode in the project says about where names count.
_AUTOMATIC, _FLAT, _HIERARCHICAL, _ALL_GLOBAL, _STRICT = range(5)
_VECTOR = re.compile(r"^(.*)\[\s*(\d+)\s*\.\.\s*(\d+)\s*\](.*)$")
_REPEAT = re.compile(r"^\s*REPEAT\s*\(\s*([^,()]*?)\s*(?:,\s*(\d+)\s*,\s*(\d+)\s*)?\)\s*$", re.IGNORECASE)


@dataclass(slots=True)
class _Page:
    """One sheet as often as it is used."""

    key: int
    #: ids of the sheet symbols that lead here, as the board writes them: ``ABC\\DEF``
    path: str
    name: str  # for people: "Power/Regulator", "" for the first sheet
    room: str  # added to the names of the parts when the sheet is used several times
    file: SheetFile
    depth: int
    #: which copy it is of a sheet that one symbol repeats, from 0
    copy: int = 0
    shared: bool = False
    offset: Point = (0, 0)
    children: dict[int, list[Record]] = field(default_factory=dict)
    wires: list[Wire] = field(default_factory=list)
    bundles: list[Wire] = field(default_factory=list)

    def at(self, record: Record, x: str = "LOCATION.X", y: str = "LOCATION.Y") -> Point:
        return (_length(record, x) + self.offset[0], _length(record, y) + self.offset[1])

    def of(self, *kinds: int) -> Iterator[tuple[int, Record]]:
        for index, record in enumerate(self.file.records):
            if record.whole("RECORD") in kinds:
                yield index, record


@dataclass(slots=True)
class _Unit:
    """One drawing of a part. A part such as a double op-amp has several."""

    page: _Page
    index: int
    record: Record
    wanted: str
    #: the part on the board, when it is known by its path
    placed: Component | None


@dataclass(slots=True)
class _Vector:
    """The nets of a bus as one name on it lists them, such as ``D[0..7]``."""

    page: int
    at: Point
    rank: int
    nets: list[tuple[int, Hashable]]
    #: whether each of them leads to another copy of a sheet
    repeated: bool = False


def _length(record: Record, key: str) -> int:
    """A length on a sheet. They are in steps of 10 mil, with a fraction beside them."""
    value = record.number(key) * _UNIT + record.number(key + "_FRAC") * _UNIT / 100_000
    if abs(value) > 1e12:
        raise ProjectError("The schematic is damaged")
    return round(value / 10) * 10


def _aside(record: Record) -> int:
    """How far an entry is from the corner of its sheet symbol or harness connector."""
    return round((record.number("DISTANCEFROMTOP") * 10 + record.number("DISTANCEFROMTOP_FRAC1") / 100_000) * _UNIT)


def _on_edge(box: Record, corner: Point, side: int, aside: int) -> Point:
    """A point on the edge of a box whose top left corner is given."""
    x, y = corner
    if side >= 2:
        return (x + aside, y if side == 2 else y - _length(box, "YSIZE"))
    return (x if side == 0 else x + _length(box, "XSIZE"), y - aside)


def _vector(text: str) -> list[tuple[int, str]] | None:
    """The nets of ``D[0..7]`` with their numbers, or None for the name of a single net."""
    match = _VECTOR.match(text)
    if not match:
        return None
    first, last = int(match[2]), int(match[3])
    if abs(first - last) > 4096:
        return None
    step = 1 if last >= first else -1
    return [(n, f"{match[1]}{n}{match[4]}") for n in range(first, last + step, step)]


def _key(text: str) -> str:
    return text.strip().casefold()


class SheetReader:
    """Fills the schematic of a :class:`Converter` from ``.SchDoc`` files."""

    def __init__(self, target: Converter, files: Files, paths: dict[str, str]) -> None:
        self.target, self.files = target, files
        self.groups = target.groups
        self.pages: list[_Page] = []
        #: board part -> symbol
        self.linked: dict[str, str] = {}
        #: symbol -> name of the footprint in Altium
        self.wanted: dict[str, str] = {}
        self._claims: list[Claim] = []
        self._labels: list[Mark] = []
        self._supplies: list[tuple[_Page, Record]] = []
        #: (page, name) of supplies that count only on that page
        self._local: set[tuple[int, str]] = set()
        self._loaded: dict[Path, SheetFile] = {}
        self._missing: list[str] = list(files.missing)
        self._numbered: list[str] = []
        self._hidden: set[str] = set()
        self._graphics = self._masks = 0
        #: page -> entries of its sheet symbols: name, position, side, and the pages behind the symbol
        self._entries: dict[int, list[tuple[str, Point, int, list[_Page]]]] = defaultdict(list)
        self._vectors: list[_Vector] = []
        #: harness connectors: node of the bundle, and for each entry its name and node on the wire
        self._harnesses: list[tuple[Hashable, list[tuple[str, tuple[int, Point]]]]] = []
        self._by_path: dict[str, list[Component]] = defaultdict(list)
        by_id: dict[str, list[Component]] = defaultdict(list)
        for comp in target.board.components:
            if path := paths.get(comp.id):
                self._by_path[path].append(comp)
                by_id[path.rpartition("\\")[2]].append(comp)
        self._by_id = {key: found[0] for key, found in by_id.items() if len(found) == 1}
        #: (page, name) of a part with several drawings -> the part on the board
        self._units_of: dict[tuple[int, str], Component] = {}
        self._by_ref = {c.ref.casefold(): c for c in target.board.components if c.ref}
        self._open()

    # -- the sheets ---------------------------------------------------------------------------

    def _read(self, path: Path) -> SheetFile:
        real = path.resolve()
        if real not in self._loaded:
            self._loaded[real] = read_sheet(path)
        return self._loaded[real]

    def _open(self) -> None:
        listed = {p.name.casefold(): p for p in self.files.sheets}
        self._listed = listed
        inner: set[str] = set()
        for path in self.files.sheets:
            for record in self._read(path).records:
                if record.whole("RECORD") == _SHEET_FILE:
                    names = {PureWindowsPath(n.strip()).name.casefold() for n in record.text("TEXT").split(";")}
                    inner |= names - {path.name.casefold()}
        tops = [p for p in self.files.sheets if p.name.casefold() not in inner] or self.files.sheets[:1]
        for path in tops:
            self._visit(path, "", path.stem if len(tops) > 1 else "", "", ())
        used = Counter(p.file.path for p in self.pages)
        for page in self.pages:
            page.shared = used[page.file.path] > 1

    def _visit(self, path: Path, ids: str, name: str, room: str, above: tuple[_Page, ...], copy: int = 0) -> _Page:
        if len(self.pages) >= _MOST_SHEETS or len(above) > 30:
            raise ProjectError(f"The schematic has more than {_MOST_SHEETS} sheets")
        page = _Page(len(self.pages), ids, name, room, self._read(path), len(above), copy)
        self.pages.append(page)
        for record in page.file.records:
            if "OWNERINDEX" in record or record.whole("RECORD") in (_PIN, _NAME, _ENTRY, _SHEET_FILE):
                page.children.setdefault(record.whole("OWNERINDEX"), []).append(record)
        above = (*above, page)
        for index, symbol in page.of(_SHEET):
            own = page.children.get(index, [])
            texts = {r.whole("RECORD"): r.text("TEXT") for r in own if r.whole("RECORD") in (_SHEET_NAME, _SHEET_FILE)}
            title = texts.get(_SHEET_NAME, "")
            copies = [title]
            if (match := _REPEAT.match(title)) and match[2]:
                first, last = sorted((int(match[2]), int(match[3])))
                copies = [f"{match[1]}{n}" for n in range(first, min(last, first + _MOST_SHEETS) + 1)]
            behind: list[_Page] = []
            below = "\\".join(p for p in (ids, symbol.text("UNIQUEID")) if p)
            for number, one in enumerate(copies):
                label = "/".join(p for p in (name, readable(one)) if p)
                for file in texts.get(_SHEET_FILE, "").split(";"):
                    if not file.strip():
                        continue
                    found = self._find(file.strip(), path.parent)
                    if found is None:
                        self._missing.append(PureWindowsPath(file.strip()).name)
                    elif around := next((p for p in above if p.file.path.resolve() == found.resolve()), None):
                        behind.append(around)  # only a hint that the sheets belong together
                    else:
                        behind.append(self._visit(found, below, label, readable(one), above, number))
            for entry in own:
                if entry.whole("RECORD") == _ENTRY:
                    side = entry.whole("SIDE")
                    corner = page.at(symbol)  # sheets get their place later
                    at = _on_edge(symbol, corner, side, _aside(entry))
                    self._entries[page.key].append((entry.text("NAME"), at, side, behind))
        return page

    def _find(self, name: str, folder: Path) -> Path | None:
        """The file of a sheet symbol: from the project's list, or beside the sheet that uses it."""
        plain = PureWindowsPath(name).name
        for ending in ("", ".SchDoc"):
            if found := self._listed.get((plain + ending).casefold()):
                return found
        try:
            wanted = {plain.casefold(), f"{plain}.schdoc".casefold()}
            return next((p for p in folder.iterdir() if p.name.casefold() in wanted and p.is_file()), None)
        except OSError:
            return None

    def _arrange(self) -> None:
        """Put the sheets beside and below each other, on the grid."""
        boxes: list[BBox] = []
        for page in self.pages:
            points = [p for _, r in page.of(_WIRE, _BUS) for p in self._line(page, r)]
            points += [page.at(r) for _, r in page.of(_PART, _LABEL, _POWER, _PORT)]
            boxes.append(bbox_of(points or [(0, 0)], mm(15)))
        for page, offset in zip(self.pages, side_by_side(boxes), strict=True):
            page.offset = offset

    @staticmethod
    def _line(page: _Page, record: Record) -> list[Point]:
        count = min(record.whole("LOCATIONCOUNT"), 100_000)
        return [page.at(record, f"X{i}", f"Y{i}") for i in range(1, count + 1)]

    # -- everything ---------------------------------------------------------------------------

    def run(self) -> None:
        self._arrange()
        mode = self.files.settings.whole("HIERARCHYMODE")
        if mode == _AUTOMATIC:
            if any(self._entries.values()):
                mode = _HIERARCHICAL
            else:
                mode = _FLAT if any(True for p in self.pages for _ in p.of(_PORT)) else _ALL_GLOBAL
        self.mode = mode
        for page in self.pages:
            self._wires(page)
        for page in self.pages:
            self._localise(page)
        for page in self.pages:
            self._names(page)
            self._ports(page)
            self._connectors(page)
        units: dict[Hashable, list[_Unit]] = {}
        for page in self.pages:
            # The board knows only one of the drawings of a part, so that one goes first.
            parts = sorted(page.of(_PART), key=lambda p: self._path(page, p[1]) not in self._by_path)
            for index, record in parts:
                self._collect(page, index, record, units)
        for group in sorted(units.values(), key=lambda g: not g[0].wanted[-1:].isdigit()):
            self._part(group)
        for page in self.pages:
            self._open_ends(page)
        self._join_bundles()
        for page, record in self._supplies:
            self._power(page, record)
        self._to_open_ends()
        self.target._name_nets(self._claims, self._labels)
        self.target._repair()
        self._report()

    # -- wires and names ----------------------------------------------------------------------

    def _wires(self, page: _Page) -> None:
        harness = [r for r in page.file.more if r.whole("RECORD") == _HARNESS]
        for record in [r for _, r in page.of(_WIRE, _BUS)] + harness:
            single = record.whole("RECORD") == _WIRE
            points = self._line(page, record)
            for a, b in zip(points, points[1:], strict=False):
                if a == b:
                    continue
                made = Wire(new_id("wir"), a, b)
                if single:
                    page.wires.append(made)
                    self.target.sheet.objects[made.id] = made
                else:
                    page.bundles.append(made)
                self.groups.join(("line", made.id), ("at" if single else "busat", page.key, a))
                self.groups.join(("line", made.id), ("at" if single else "busat", page.key, b))
        # The end of one wire on the middle of another joins them.
        for wire in [*page.wires, *page.bundles]:
            self._touch(page, wire.start)
            self._touch(page, wire.end)
        for _, record in page.of(_JUNCTION):
            at = page.at(record)
            self._touch(page, at)
            if sum(on_wire(at, w) and at not in (w.start, w.end) for w in page.wires) > 1:
                dot = Junction(new_id("jun"), at)
                self.target.sheet.objects[dot.id] = dot

    def _touch(self, page: _Page, at: Point) -> tuple[Hashable, Hashable]:
        """Join everything that runs through a point. Returns its node for nets and its node for bundles."""
        nodes = (("at", page.key, at), ("busat", page.key, at))
        for node, lines in zip(nodes, (page.wires, page.bundles), strict=True):
            self.groups.find(node)
            for wire in lines:
                if on_wire(at, wire):
                    self.groups.join(("line", wire.id), node)
        return nodes

    def _scope(self, page: _Page, text: str) -> Hashable:
        """What a net label stands for."""
        return ("label", -1 if self.mode == _ALL_GLOBAL else page.key, _key(text))

    def _label(self, page: _Page, at: Point, angle: int, text: str, rank: int) -> None:
        """A name to be written on the sheet."""
        node = ("at", page.key, at)
        self._claims.append(Claim((rank, page.depth), readable(text), node))
        self._labels.append(Mark(node, at, readable(text), angle, page.name))

    def _to_open_ends(self) -> None:
        """Move labels along their wires to ends that lead nowhere, which would look like a mistake here.

        In Altium the name is often written along a short wire that ends in the open, or at a bus.
        """
        lines = {w.id: w for w in self.target.sheet.wires}
        open_ends = build_netlist(self.target.sheet).loose_ends
        free = [(lines[key], end) for key, end in open_ends if key in lines]
        for mark in self._labels:
            for wire, end in free:
                if on_wire(mark.at, wire):
                    other = wire.end if end == wire.start else wire.start
                    mark.at, mark.angle = end, direction((other[0] - end[0], other[1] - end[1]))
                    free.remove((wire, end))
                    break

    def _names(self, page: _Page) -> None:
        rank = _GLOBAL if self.mode == _ALL_GLOBAL else _LOCAL
        for _, record in page.of(_LABEL):
            at, text = page.at(record), record.text("TEXT")
            if not text.strip():
                continue
            net, bundle = self._touch(page, at)
            on_bundle = any(on_wire(at, w) for w in page.bundles)
            if on_bundle and (members := _vector(text)):
                nodes = [(n, self._scope(page, name)) for n, name in members]
                self._vectors.append(_Vector(page.key, at, rank, nodes))
            elif on_bundle:
                self.groups.join(bundle, ("bundle", self._scope(page, text)))
            else:
                self.groups.join(net, self._scope(page, text))
                self._label(page, at, record.whole("ORIENTATION") % 4 * 90, text, rank)
        for _, record in page.of(_POWER):
            if text := record.text("TEXT").strip():
                self._supply(page, self._touch(page, page.at(record))[0], text)
                self._supplies.append((page, record))

    def _localise(self, page: _Page) -> None:
        """A supply that is wired to a port counts only on its own sheet. The port says where it comes from."""
        if self.mode not in (_HIERARCHICAL, _STRICT):
            return
        ports = [self._touch(page, at)[0] for _, r in page.of(_PORT) for at, _ in self._ends(page, r)]
        supplies = [(self._touch(page, page.at(r))[0], _key(r.text("TEXT"))) for _, r in page.of(_POWER)]
        brought = {self.groups.find(node) for node in ports}
        for node, name in supplies:
            if self.mode == _STRICT or self.groups.find(node) in brought:
                self._local.add((page.key, name))

    def _supply(self, page: _Page, node: Hashable, text: str) -> None:
        """A supply name mostly counts everywhere, and joins labels of the same name on its sheet."""
        whole: Hashable = ("supply", page.key if (page.key, _key(text)) in self._local else -1, _key(text))
        self.groups.join(node, whole)
        self.groups.join(whole, self._scope(page, text))

    def _power(self, page: _Page, record: Record) -> None:
        """The symbol of a supply, or a label where that would join more than Altium does."""
        at, text = page.at(record), record.text("TEXT")
        net: Hashable = ("at", page.key, at)
        turn = record.whole("ORIENTATION") % 4 * 90
        name = readable(text)
        if self.groups.find(net) != self.groups.find(("supply", -1, _key(text))):
            self._label(page, at, turn, text, _LOCAL)
            return
        self._claims.append(Claim((_GLOBAL, page.depth), name, net))
        # Drawn upwards from the pin, and turned from there.
        style = record.whole("STYLE")
        u = _UNIT
        stem = SymbolShape(((0, 0), (0, 5 * u)))
        shapes = [stem, SymbolShape(((-5 * u, 5 * u), (5 * u, 5 * u)))]
        if style == 0:
            shapes = [SymbolShape(((0, 0), (0, 4 * u))), SymbolShape(((0, 7 * u),), 3 * u)]
        elif style == 1:
            shapes = [stem, SymbolShape(((-3 * u, 5 * u), (3 * u, 5 * u), (0, 10 * u), (-3 * u, 5 * u)))]
        elif style in (4, 6, 8):
            shapes += [SymbolShape(((-w * u, h * u), (w * u, h * u))) for w, h in ((3, 7), (1, 9))]
        elif style in (5, 9):
            shapes = [stem, SymbolShape(((-5 * u, 5 * u), (5 * u, 5 * u), (0, 10 * u), (-5 * u, 5 * u)))]
        pin = PinDef("1", "", 0, 0, 90, 0, PinType.POWER_IN)
        about = f"{name}: joins every net with this name"
        definition = SymbolDef(name, CATEGORY, about, "", (pin,), tuple(shapes), name, power=True, show_pins=False)
        made = Symbol(new_id("sym"), "", name, definition, at, (turn - 90) % 360)
        self.target.sheet.objects[made.id] = made

    def _ports(self, page: _Page) -> None:
        for _, record in page.of(_PORT):
            text, start = record.text("NAME"), page.at(record)
            scope: Hashable = ("port", page.key if self.mode in (_HIERARCHICAL, _STRICT) else -1, _key(text))
            if not text.strip():
                scope = ("port", page.key, start)
            for at, angle in self._ends(page, record):
                self._attach(page, at, text, angle, scope)
        for text, spot, side, behind in self._entries.get(page.key, ()):
            if self.mode not in (_HIERARCHICAL, _STRICT) or not text.strip():
                continue
            at = (spot[0] + page.offset[0], spot[1] + page.offset[1])
            angle = {0: 0, 1: 180, 2: 270, 3: 90}.get(side, 0)
            repeated = _REPEAT.match(text)
            if repeated:
                nodes: list[tuple[int, Hashable]] = [
                    (i, ("port", child.key, _key(repeated[1]))) for i, child in enumerate(behind)
                ]
                self._touch(page, at)
                self._vectors.append(_Vector(page.key, at, _INSIDE, nodes, repeated=True))
                continue
            for child in behind:
                self._attach(page, at, text, angle, ("port", child.key, _key(text)))

    @staticmethod
    def _ends(page: _Page, port: Record) -> tuple[tuple[Point, int], ...]:
        """Both ends of a port, where it connects, and the direction in which its label leads away."""
        (x, y), long = page.at(port), _length(port, "WIDTH")
        if port.whole("STYLE") in (4, 5, 6, 7):
            return (((x, y), 90), ((x, y + long), 270))
        return (((x, y), 0), ((x + long, y), 180))

    def _attach(self, page: _Page, at: Point, text: str, angle: int, scope: Hashable) -> None:
        """Join a port or a sheet entry with what is at its end: a net, or a bundle of nets."""
        net, bundle = self._touch(page, at)
        self.groups.join(net, scope)
        self.groups.join(bundle, ("bundle", scope))
        if members := _vector(text):
            nodes = [(n, self._scope(page, name)) for n, name in members]
            self._vectors.append(_Vector(page.key, at, _EDGE, nodes))
        elif text.strip() and any(on_wire(at, w) for w in page.wires):
            self._label(page, at, angle, text, _EDGE)

    def _connectors(self, page: _Page) -> None:
        """Harness connectors: boxes that put wires together into one bundle."""
        for index, record in enumerate(page.file.more):
            if record.whole("RECORD") != _CONNECTOR:
                continue
            corner = page.at(record)
            side = record.whole("HARNESSCONNECTORSIDE")
            aside = _length(record, "PRIMARYCONNECTIONPOSITION")
            _, bundle = self._touch(page, _on_edge(record, corner, side, aside))
            members = []
            for entry in page.file.more:
                if entry.whole("RECORD") == _MEMBER and entry.whole("OWNERINDEX") == index:
                    at = _on_edge(record, corner, entry.whole("SIDE"), _aside(entry))
                    self._touch(page, at)
                    name = entry.text("NAME")
                    members.append((_key(name), (page.key, at)))
                    if any(on_wire(at, w) for w in page.wires):
                        angle = {0: 0, 1: 180, 2: 270, 3: 90}.get(entry.whole("SIDE"), 0)
                        self._label(page, at, angle, name, _INSIDE)
                    if vector := _vector(name):
                        nodes = [(n, self._scope(page, one)) for n, one in vector]
                        self._vectors.append(_Vector(page.key, at, _INSIDE, nodes))
            self._harnesses.append((bundle, members))

    def _join_bundles(self) -> None:
        """The nets inside buses and harnesses."""
        # Harnesses can hold buses and further harnesses, so this goes on until nothing new is joined.
        for _ in range(100):
            before = {k: self.groups.find(k) for k, _ in self._harnesses}
            first: dict[Hashable, tuple[int, Point]] = {}
            merged = False
            for bundle, members in self._harnesses:
                for name, place in members:
                    other = first.setdefault((before[bundle], name), place)
                    for kind in ("at", "busat"):
                        a, b = (kind, *other), (kind, *place)
                        if self.groups.find(a) != self.groups.find(b):
                            self.groups.join(a, b)
                            merged = True
            if not merged:
                break
        # On one sheet, a name on the bus itself counts more than those of the ports it leads to.
        own = self._drawn_together()
        named = {own.find((v.page, v.at)) for v in self._vectors if v.rank <= _LOCAL}
        found: dict[Hashable, list[_Vector]] = defaultdict(list)
        for vector in self._vectors:
            place = (vector.page, vector.at)
            if vector.rank <= _LOCAL or vector.repeated or own.find(place) not in named:
                found[self.groups.find(("busat", *place))].append(vector)
        for vectors in found.values():
            vectors.sort(key=lambda v: v.rank)
            base = vectors[0].nets
            numbers = dict(base)
            for vector in vectors[1:]:
                same = {n for n, _ in vector.nets} <= set(numbers)
                for index, (n, node) in enumerate(vector.nets):
                    if same:
                        self.groups.join(numbers[n], node)
                    elif index < len(base):
                        self.groups.join(base[index][1], node)

    def _drawn_together(self) -> Groups:
        """Which points are on one bus as it is drawn on its sheet, without what ports and names join."""
        own = Groups()
        for page in self.pages:
            points = [v.at for v in self._vectors if v.page == page.key]
            points += [p for w in page.bundles for p in (w.start, w.end)]
            for wire in page.bundles:
                for at in points:
                    if on_wire(at, wire):
                        own.join((page.key, at), (page.key, wire.start))
        return own

    # -- parts --------------------------------------------------------------------------------

    @staticmethod
    def _path(page: _Page, record: Record) -> str:
        return "\\".join(p for p in (page.path, record.text("UNIQUEID")) if p)

    def _collect(self, page: _Page, index: int, record: Record, units: dict[Hashable, list[_Unit]]) -> None:
        own = page.children.get(index, [])
        if record.whole("COMPONENTKIND") == 2 and not any(r.whole("RECORD") == _PIN for r in own):
            self._graphics += 1
            return
        text = next((r.text("TEXT") for r in own if r.whole("RECORD") == _NAME), "").strip()
        key = record.text("UNIQUEID")
        path = self._path(page, record)
        same = self._by_path.get(path, [])
        placed = same[min(page.copy, len(same) - 1)] if same else None
        if placed is None and not page.shared and key:
            placed = self._by_id.get(key)
        wanted = readable(text)
        if (page.key, wanted) in self._units_of and placed is None:
            placed = self._units_of[page.key, wanted]
        elif placed and record.whole("PARTCOUNT") > 2:
            self._units_of[page.key, wanted] = placed
        given = self.files.names.get(path)
        if placed and placed.ref and (self.files.names or page.shared or wanted.endswith("?") or not wanted):
            wanted = placed.ref
        elif given:
            wanted = given
        elif page.shared and wanted[-1:].isdigit():
            wanted = f"{wanted}_{page.room}"
        unit = _Unit(page, index, record, wanted, placed)
        ref = wanted.casefold()
        group: Hashable = (ref, 1) if ref and not ref.endswith(("?", "*")) else (page.key, index)
        copy = 1
        part = record.whole("CURRENTPARTID", 1)
        while any(o.record.whole("CURRENTPARTID", 1) == part or not _alike(o, unit) for o in units.get(group, ())):
            copy += 1
            group = (ref, copy)
        units.setdefault(group, []).append(unit)

    def _pins(self, unit: _Unit) -> list[Record]:
        return [r for r in self._own(unit) if r.whole("RECORD") == _PIN]

    @staticmethod
    def _own(unit: _Unit) -> list[Record]:
        """What belongs to this unit of the part, in the look that is chosen."""
        part, look = unit.record.whole("CURRENTPARTID", 1), unit.record.whole("DISPLAYMODE")
        return [
            r
            for r in unit.page.children.get(unit.index, [])
            if r.whole("OWNERPARTID", -1) in (part, 0, -1) and r.whole("OWNERPARTDISPLAYMODE") == look
        ]

    def _part(self, group: list[_Unit]) -> None:
        group.sort(key=lambda u: u.record.whole("CURRENTPARTID", 1))
        first = group[0]
        records = [r for u in group for r in u.page.children.get(u.index, [])]
        parameters: dict[str, str] = {}
        for record in records:
            if record.whole("RECORD") == _PARAMETER and record.text("NAME"):
                parameters.setdefault(record.text("NAME").strip(), " ".join(record.text("TEXT").split()))
        plain = {k.casefold(): v for k, v in parameters.items()}

        def filled(text: str) -> str:
            """``=Value`` stands for another parameter of the part."""
            for _ in range(5):
                if not text.startswith("=") or text[1:].strip().casefold() not in plain:
                    break
                text = plain[text[1:].strip().casefold()]
            return "" if text == "*" else readable(text)

        wanted = first.wanted
        base = wanted.rstrip("?*") if not wanted[-1:].isdigit() else wanted
        prefix = re.sub(r"[^A-Za-z].*$", "", base) or "X"
        ref = self.target._ref(base, prefix)
        if base != wanted and ref != wanted:
            self.target.renamed.pop(base, None)
            self._numbered.append(ref)
        key = new_id("sym")
        placed = next((u.placed for u in group if u.placed), None)
        if placed is None and not (self.files.names or first.page.shared):
            placed = self._by_ref.get(wanted.casefold())
        if placed and placed.id not in self.linked:
            self.linked[placed.id] = key
        else:
            placed = None
        origin = first.page.at(first.record)
        pads, footprint = self._footprint(first)
        pins: list[PinDef] = []
        shapes: list[SymbolShape] = []
        drawn: dict[str, Hashable] = {}
        renamed: dict[str, str] = {}
        hidden = True
        for unit in group:
            for record in self._own(unit):
                if stroke := _stroke(unit.page, record):
                    points = tuple((x - origin[0], y - origin[1]) for x, y in stroke.points)
                    shapes.append(SymbolShape(points, stroke.radius, stroke.filled))
                elif record.whole("RECORD") == _PIN:
                    self._pin(key, unit, record, origin, pads, pins, drawn, renamed)
                    hidden &= not record.whole("PINCONGLOMERATE") & 0x18
        name = first.record.text("LIBREFERENCE").strip() or prefix
        about = readable(first.record.text("COMPONENTDESCRIPTION"))
        definition = SymbolDef(
            first.record.text("DESIGNITEMID").strip() or name,
            CATEGORY,
            about or "Imported from Altium",
            prefix,
            tuple(pins),
            tuple(shapes),
            show_pins=not hidden,
        )
        skipped = {"comment", "description", "designator"}
        properties = {k: filled(v) for k, v in parameters.items() if k.casefold() not in skipped and v not in ("", "*")}
        self.target.sheet.objects[key] = Symbol(
            key,
            ref,
            filled(plain.get("comment", "")) or name,
            definition,
            origin,
            footprint=placed.footprint.name if placed else None,
            pin_map=tuple(sorted(renamed.items())),
            properties=tuple(sorted((k, v) for k, v in properties.items() if v)),
        )
        if footprint:
            self.wanted[key] = footprint

    @staticmethod
    def _footprint(unit: _Unit) -> tuple[dict[str, list[str]], str]:
        """Which pads belong to a pin, where the numbers differ, and the name of the footprint."""
        page = unit.page
        found: list[tuple[bool, dict[str, list[str]], str]] = []
        lists = [unit.index] + [i for i, r in enumerate(page.file.records) if r.whole("RECORD") == 44]
        owned = {i for i in lists if i == unit.index or page.file.records[i].whole("OWNERINDEX") == unit.index}
        for index, model in page.of(_MODEL):
            if model.whole("OWNERINDEX") not in owned or model.text("MODELTYPE").upper() != "PCBLIB":
                continue
            maps = {i for i, r in page.of(46) if r.whole("OWNERINDEX") == index}
            pads: dict[str, list[str]] = {}
            for _, row in page.of(_MAP):
                if row.whole("OWNERINDEX") in maps:
                    count = min(row.whole("DESIMPCOUNT", 1), 1000)
                    pads[row.text("DESINTF")] = [t for i in range(count) if (t := row.text(f"DESIMP{i}").strip())]
            found.append((model.flag("ISCURRENT"), pads, model.text("MODELNAME").strip()))
        found.sort(key=lambda f: not f[0])
        return (found[0][1], found[0][2]) if found else ({}, "")

    def _pin(
        self,
        key: str,
        unit: _Unit,
        record: Record,
        origin: Point,
        pads: dict[str, list[str]],
        pins: list[PinDef],
        drawn: dict[str, Hashable],
        renamed: dict[str, str],
    ) -> None:
        page, look = unit.page, record.whole("PINCONGLOMERATE")
        x, y = page.at(record)
        length, turn = max(0, _length(record, "PINLENGTH")), look % 4 * 90
        way = _WAYS[turn]
        at = (x + way[0] * length, y + way[1] * length)
        net, _ = self._touch(page, at)
        number, name = record.text("DESIGNATOR").strip(), record.text("NAME")
        hide = bool(look & 4)
        listed = pads.get(number) or [number]
        spot = (at[0] - origin[0], at[1] - origin[1])
        kind = record.whole("ELECTRICAL")
        pin_type = _PIN_TYPES[kind] if 0 <= kind < len(_PIN_TYPES) else PinType.PASSIVE
        for extra, pad in enumerate(listed):
            shown = number if not extra else f"{number}'"
            if not extra and number in drawn:
                # The same pin drawn twice is one net, wherever the two are.
                self.groups.join(drawn[number], net)
                if any(p.number.rstrip("'") == number and (p.x, p.y) == spot for p in pins):
                    continue
            while any(p.number == shown for p in pins):
                shown += "'"
            drawn.setdefault(number, net)
            if shown != pad:
                renamed[shown] = pad
            text = readable(name) if not extra else ""
            pins.append(PinDef(shown, text, *spot, (turn + 180) % 360, 0 if hide else length, pin_type))
            self.target.connections.append(Connection(key, shown, at, net, 0))
        supply = record.text("HIDDENNETNAME").strip()
        if hide and supply:
            self._supply(page, net, supply)
            self._hidden.add(readable(supply))
            self._label(page, at, turn, supply, _GLOBAL)

    def _open_ends(self, page: _Page) -> None:
        """Marks for pins that are left open. Altium also has them on wires, to silence a warning there."""
        pins = Counter(c.at for c in self.target.connections)
        for _, record in page.of(_OPEN):
            at = page.at(record)
            if pins[at] == 1 and not any(on_wire(at, w) for w in page.wires):
                mark = NoConnect(new_id("ncm"), at)
                self.target.sheet.objects[mark.id] = mark
        self._masks += sum(r.flag("ISACTIVE", True) for _, r in page.of(_MASK))

    # -- report -------------------------------------------------------------------------------

    def _report(self) -> None:
        note = self.target.note
        if self._missing:
            note("These sheets were not found beside the project, so what is on them is missing.", set(self._missing))
        if self._masks:
            note(
                f"The schematic has {self._masks} compile masks, which tell Altium to ignore the parts under them."
                " CircuitForge does not have them, so those parts count here."
            )
        if self._numbered:
            note("These parts had no number yet and got one.", sorted_names(self._numbered), check=False)
        if len(self.pages) > 1:
            note(
                f"The schematic has {len(self.pages)} sheets. They are next to each other on one sheet, and labels join"
                " them. Names that were used for different nets on different sheets got the name of the sheet in front.",
                [p.name or "Main sheet" for p in self.pages],
                check=False,
            )
        if any(p.bundles for p in self.pages):
            note("Buses and harnesses are not drawn. Their nets are joined by labels instead.", check=False)
        if self._hidden:
            note(
                "Altium joins the hidden pins of some parts to these nets. The pins are visible here and have a label.",
                sorted_names(self._hidden),
                check=False,
            )
        texts = sum(1 for p in self.pages for _ in p.of(4, 28, 209))
        pictures = sum(1 for p in self.pages for _ in p.of(30)) + self._graphics
        if texts or pictures:
            words = ((texts, "text"), (pictures, "picture"))
            found = [f"{n} {word}{'' if n == 1 else 's'}" for n, word in words if n]
            note(f"Notes on the schematic were left out: {', '.join(found)}.", check=False)


def _alike(a: _Unit, b: _Unit) -> bool:
    """Whether two drawings can be units of one part."""
    return a.record.text("LIBREFERENCE") == b.record.text("LIBREFERENCE")


def _stroke(page: _Page, record: Record) -> Stroke | None:
    """A line, a shape or a circle of a symbol."""
    kind = record.whole("RECORD")
    # A body with a light colour inside is only a background, which would hide the names of the pins.
    filled = record.flag("ISSOLID") and record.text("AREACOLOR") == record.text("COLOR")
    if kind in (_LINES, _POLYGON, _BEZIER):
        points = SheetReader._line(page, record)
        if kind == _BEZIER:
            points = [p for i in range(0, len(points) - 3, 3) for p in curve_points(points[i : i + 4])]
        if kind == _POLYGON and points:
            points.append(points[0])
        return Stroke(tuple(points), 0, filled and kind == _POLYGON) if len(points) > 1 else None
    if kind not in (_LINE, _BOX, _ROUND_BOX, _ELLIPSE, _ARC, _OVAL_ARC, _PIE):
        return None
    a = page.at(record)
    if kind in (_LINE, _BOX, _ROUND_BOX):
        b = page.at(record, "CORNER.X", "CORNER.Y")
        if a == b:
            return None
        if kind == _LINE:
            return Stroke((a, b))
        return Stroke((a, (b[0], a[1]), b, (a[0], b[1]), a), 0, filled)
    radius = _length(record, "RADIUS")
    other = _length(record, "SECONDARYRADIUS") if "SECONDARYRADIUS" in record else radius
    if radius <= 0 or other <= 0:
        return None
    first, last = record.number("STARTANGLE"), record.number("ENDANGLE", 360)
    sweep = (last - first) % 360 or 360.0
    if kind == _ELLIPSE:
        first, sweep = 0.0, 360.0
    if sweep == 360 and radius == other:
        return Stroke((a,), radius, filled)

    def around(degrees: float) -> Point:
        turn = math.radians(degrees)
        return (round(a[0] + radius * math.cos(turn)), round(a[1] + other * math.sin(turn)))

    if radius == other:
        start, end = around(first), around(first + sweep)
        points = swept(a, radius, math.radians(first), math.radians(sweep), start, end)
    else:
        points = [around(first + sweep * k / 36) for k in range(37)]
    if kind == _PIE:
        points = [a, *points, a]
    return Stroke(tuple(points), 0, filled and kind in (_ELLIPSE, _PIE))


__all__ = ["CATEGORY", "SheetReader"]
