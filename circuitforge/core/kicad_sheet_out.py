"""Writes the schematic as ``.kicad_sch`` files.

KiCad joins things by position as CircuitForge does, with three differences that matter here: a wire that ends on
another one needs a dot, a label counts on its own sheet only unless it is a global one, and a name in another
spelling is another name.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from .geometry import BBox, Point, bbox_union
from .kicad_write import (
    GENERATOR,
    SHEET_FORM,
    SYMBOL_FORM,
    Expr,
    Names,
    Text,
    font,
    key_for,
    length,
    net_text,
    spot,
)
from .model import natural_key
from .netlist import Netlist, SheetNet, WireIndex, build_netlist, on_wire
from .project import Project
from .schematic import (
    GRID,
    SHEETS,
    Label,
    PinDef,
    PinType,
    Schematic,
    Sheet,
    Symbol,
    SymbolDef,
    SymbolShape,
    sheet_for,
)
from .units import mm

PIN_TYPES = {
    PinType.INPUT: "input",
    PinType.OUTPUT: "output",
    PinType.BIDIRECTIONAL: "bidirectional",
    PinType.TRI_STATE: "tri_state",
    PinType.PASSIVE: "passive",
    PinType.POWER_IN: "power_in",
    PinType.POWER_OUT: "power_out",
    PinType.OPEN_COLLECTOR: "open_collector",
    PinType.UNSPECIFIED: "unspecified",
    PinType.NOT_CONNECTED: "no_connect",
}
#: Schematics of KiCad count in steps of 100 nm.
STEP = 100
TEXT, SMALL = mm(1.27), mm(1.0)
PAPERS = tuple(zip(("A4", "A3", "A2", "A1", "A0"), SHEETS, strict=True))
#: Room that KiCad's frame and title block take.
_FRAME, _TITLE = mm(12), (mm(120), mm(45))
_BLOCK = 2 * GRID
_FLAG = SymbolDef(
    "PWR_FLAG",
    "Power",
    "Tells the rules check of KiCad that a net has a supply",
    "#FLG",
    (PinDef("1", "pwr", 0, 0, 90, 0, PinType.POWER_OUT),),
    (
        SymbolShape(
            ((0, 0), (0, mm(1.27)), (mm(-1.016), mm(1.905)), (0, mm(2.54)), (mm(1.016), mm(1.905)), (0, mm(1.27)))
        ),
    ),
    "PWR_FLAG",
    power=True,
    show_pins=False,
)


@dataclass(slots=True)
class SheetFiles:
    """The schematic as files, and what the board has to know about it."""

    files: dict[str, Expr] = field(default_factory=dict)
    library: Expr | None = None
    #: symbol -> where KiCad finds it, beginning below the first sheet
    paths: dict[str, str] = field(default_factory=dict)
    #: (symbol, pin) -> name that KiCad gives the net
    nets: dict[tuple[str, str], str] = field(default_factory=dict)
    #: sheets for the project file: (id, name)
    sheets: list[tuple[str, str]] = field(default_factory=list)
    flags: int = 0
    #: names that had another spelling somewhere
    respelled: list[str] = field(default_factory=list)


def _grid(value: int, step: int = _BLOCK) -> int:
    return value // step * step


def _round(p: Point) -> Point:
    return (round(p[0] / STEP) * STEP, round(p[1] / STEP) * STEP)


def _net_names(design: Schematic, netlist: Netlist) -> tuple[dict[str, str], set[str]]:
    """Folded name -> the one spelling that is written, and the folded names that count on all sheets."""
    spelled: dict[str, str] = {}
    sheets: dict[str, set[str]] = defaultdict(set)
    everywhere: set[str] = set()
    for net in netlist.nets:
        for name in net.names:
            spelled.setdefault(name.casefold(), name)
    for label in design.labels:
        sheets[label.text.casefold()].add(label.sheet)
    for symbol in design.symbols:
        if symbol.symbol.power:
            everywhere.add(symbol.value.casefold())
    everywhere |= {name for name, found in sheets.items() if len(found) > 1}
    return {k: net_text(v) for k, v in spelled.items()}, everywhere


class SheetWriter:
    def __init__(self, project: Project, stem: str, footprints: dict[str, str]) -> None:
        """``footprints`` are the names of the footprints in the library that is written beside the schematic."""
        self.project, self.stem, self.footprints = project, stem, footprints
        self.design = project.schematic
        self.netlist = build_netlist(self.design)
        self.result = SheetFiles()
        self.spelled, self.everywhere = _net_names(self.design, self.netlist)
        self.root = self._key("root")
        self.symbols: dict[tuple[SymbolDef, tuple[str, ...]], tuple[str, Expr]] = {}
        self.names = Names()
        self.numbers = {"#PWR": 0, "#FLG": 0}

    def _key(self, *parts: str) -> str:
        return key_for(self.project.id, "schematic", *parts)

    def run(self) -> SheetFiles:
        spellings: dict[str, set[str]] = defaultdict(set)
        for net in self.netlist.nets:
            for name in net.names:
                spellings[name.casefold()].add(name)
        self.result.respelled = sorted(min(s) for s in spellings.values() if len(s) > 1)
        sheets = self.design.sheets
        pages: dict[str, tuple[str, str]] = {}  # sheet -> path of its symbols, and its name in net names
        if len(sheets) == 1:
            pages[sheets[0].id] = ("", "/")
            self.result.sheets.append((self.root, ""))
            self.result.files[f"{self.stem}.kicad_sch"] = self._sheet(sheets[0], self.root, f"/{self.root}", "1")
        else:
            files = Names([self.stem])
            self.result.sheets.append((self.root, ""))
            listed = []
            for number, sheet in enumerate(sheets, 2):
                box = self._key("box", sheet.id)
                file = files.give(f"{self.stem}-{sheet.name}", "Sheet") + ".kicad_sch"
                title = net_text(sheet.name)
                pages[sheet.id] = (f"/{box}", f"/{title}/")
                listed.append((sheet, title, file, box, str(number)))
                self.result.sheets.append((box, sheet.name))
                self.result.files[file] = self._sheet(
                    sheet, self._key("sheet", sheet.id), f"/{self.root}/{box}", str(number)
                )
            self.result.files[f"{self.stem}.kicad_sch"] = self._overview(listed)
        for symbol in self.design.parts:
            self.result.paths[symbol.id] = f"{pages[symbol.sheet][0]}/{self._key(symbol.id)}"
        for net in self.netlist.nets:
            if net.pins and (name := self._kicad_name(net, {k: v[1] for k, v in pages.items()})):
                for ref in net.pins:
                    self.result.nets[ref.key] = name
        self.result.library = [
            "kicad_symbol_lib",
            ["version", SYMBOL_FORM],
            ["generator", GENERATOR],
            *(drawn for _, drawn in self.symbols.values()),
        ]
        return self.result

    # -- names of nets ------------------------------------------------------------------------

    def _kicad_name(self, net: SheetNet, pages: dict[str, str]) -> str:
        """The name that KiCad works out for a net, so that the board has the same one from the start."""
        labels = {x.text.casefold() for x in net.labels}
        for found in (sorted(labels & self.everywhere), sorted({s.value.casefold() for s in net.power})):
            if found:
                return min(self.spelled[name] for name in found)
        if net.labels:
            return min(pages[x.sheet] + self.spelled[x.text.casefold()] for x in net.labels)
        names = []
        alone = len(net.pins) == 1
        for ref in net.pins:
            if ref.symbol.symbol.power:
                continue
            pin, symbol = ref.pin, ref.symbol
            pad = symbol.pad_for(pin.number)
            text = net_text(pin.name)
            same = sum(p.name == pin.name for p in symbol.symbol.pins) > 1
            named = f"-{text}" if text and pin.name != pad else ""
            tail = f"-Pad{pad}" if same or alone or not named else ""
            names.append(f"{'unconnected' if alone else 'Net'}-({symbol.ref}{named}{tail})")
        # KiCad takes the name of a pin before its number.
        return min(names, key=lambda n: ("-Pad" in n, n), default="")

    # -- symbols ------------------------------------------------------------------------------

    def _definition(self, symbol: SymbolDef, pads: tuple[str, ...]) -> str:
        """The name of a symbol in the library. Parts whose pins go to other pads need a symbol of their own."""
        plain = replace(symbol, footprints=(), value=symbol.value if symbol.power else "")
        if (plain, pads) not in self.symbols:
            name = self.names.give(symbol.value if symbol.power else symbol.name, "Symbol")
            self.symbols[plain, pads] = name, self._drawn(plain, pads, name)
        return self.symbols[plain, pads][0]

    def _drawn(self, symbol: SymbolDef, pads: tuple[str, ...], name: str) -> Expr:
        shapes: list[Expr] = []
        for shape in symbol.shapes:
            points = [_round(p) for p in shape.points]
            closed = len(points) > 3 and points[0] == points[-1]
            fill = "outline" if shape.filled else "background" if closed and not symbol.power else "none"
            look: list[Expr] = [["stroke", ["width", "0.254"], ["type", "default"]], ["fill", ["type", fill]]]
            if shape.radius:
                shapes.append(["circle", ["center", *spot("", points[0])[1:]], ["radius", length(shape.radius)], *look])
            else:
                shapes.append(["polyline", ["pts", *(spot("xy", p) for p in points)], *look])
        pins: list[Expr] = []
        for pin, pad in zip(symbol.pins, pads, strict=True):
            text = (
                net_text(symbol.value) if symbol.power and symbol.prefix != _FLAG.prefix else net_text(pin.name) or "~"
            )
            kind = "power_in" if symbol.power and pin.type is not PinType.POWER_OUT else PIN_TYPES[pin.type]
            pins.append(
                [
                    "pin",
                    kind,
                    "line",
                    spot("at", _round((pin.x, pin.y)), pin.angle),
                    ["length", length(_round((pin.length, 0))[0])],
                    ["name", Text(text), font(SMALL)],
                    ["number", Text(pad), font(SMALL)],
                ]
            )
        hidden = symbol.power or not symbol.show_pins
        prefix = (symbol.prefix or "#PWR") if symbol.power else symbol.prefix or "X"
        box = symbol.body
        return [
            "symbol",
            Text(name),
            *([["power"]] if symbol.power else []),
            *([["pin_numbers", "hide"]] if hidden else []),
            ["pin_names", ["offset", "0.508"], *(["hide"] if hidden or not symbol.names_shown else [])],
            ["in_bom", "no" if symbol.virtual else "yes"],
            ["on_board", "no" if symbol.virtual else "yes"],
            self._property("Reference", prefix, _round((0, box[3] + mm(1.9))), 0, symbol.power),
            self._property("Value", symbol.value if symbol.power else name, _round((0, box[1] - mm(1.9))), 0),
            self._property("Footprint", "", (0, 0), 0, True),
            self._property("Datasheet", "", (0, 0), 0, True),
            self._property("ki_description", symbol.description, (0, 0), 0, True),
            ["symbol", Text(f"{name}_0_1"), *shapes],
            ["symbol", Text(f"{name}_1_1"), *pins],
        ]

    @staticmethod
    def _property(name: str, value: str, at: Point, angle: int, hide: bool = False) -> Expr:
        return ["property", Text(name), Text(value), spot("at", at, angle), font(TEXT, hide=hide)]

    def _placed(self, symbol: Symbol, at: Point, path: str, key: str, ref: str, move: Callable[[Point], Point]) -> Expr:
        definition = symbol.symbol
        pads = tuple(p.number if definition.power else symbol.pad_for(p.number) for p in definition.pins)
        drawn = replace(definition, value=symbol.value) if definition.power else definition
        name = self._definition(drawn, pads)
        turn = (-symbol.rotation if symbol.mirrored else symbol.rotation) % 360
        known = {n.casefold(): v for n, v in symbol.properties}
        footprint = self.footprints.get(symbol.footprint or "", "")
        ref_at, value_at = (move(p) for p in _captions(symbol, ref))
        # A text turns with its symbol, so it is turned back where the symbol stands upright.
        angle = 90 if turn in (90, 270) else 0
        yes, no = "yes", "no"
        on_board = no if definition.virtual else yes
        fields = [
            self._property("Reference", ref, _round(ref_at), angle, definition.power),
            self._property("Value", symbol.value, _round(value_at), angle),
            self._property("Footprint", f"{self.stem}:{footprint}" if footprint else "", at, 0, True),
            self._property("Datasheet", known.get("datasheet", ""), at, 0, True),
        ]
        taken = {"reference", "value", "footprint", "datasheet"}
        for title, text in symbol.properties:
            if title.casefold() not in taken and title.strip():
                taken.add(title.casefold())
                fields.append(self._property(title, text, at, 0, True))
        return [
            "symbol",
            ["lib_id", Text(f"{self.stem}:{name}")],
            spot("at", at, turn),
            *([["mirror", "y"]] if symbol.mirrored else []),
            ["unit", "1"],
            ["in_bom", on_board],
            ["on_board", on_board],
            ["dnp", yes if known.get("dnp") else no],
            ["uuid", key],
            *fields,
            *(["pin", Text(pad), ["uuid", self._key(key, "pin", str(n))]] for n, pad in enumerate(pads)),
            [
                "instances",
                ["project", Text(self.stem), ["path", Text(path), ["reference", Text(ref)], ["unit", "1"]]],
            ],
        ]

    # -- sheets -------------------------------------------------------------------------------

    def _sheet(self, sheet: Sheet, key: str, path: str, page: str) -> Expr:
        here = self.design.on(sheet.id)
        flagged = self._unsupplied(sheet.id)
        box = here.bbox() or (0, 0, 0, 0)
        row = _grid(box[1]) - 5 * _BLOCK
        places = [(_grid(box[0]) + _BLOCK + 8 * _BLOCK * n, row) for n in range(len(flagged))]
        if places:
            box = bbox_union([box, (*places[0], places[-1][0] + 4 * _BLOCK, row + 2 * _BLOCK)]) or box
            box = (box[0], box[1] - 3 * _BLOCK, box[2], box[3])
        paper, move = _page(box)

        # A symbol and its pins are rounded one after the other. Wires and labels follow the pin.
        pin_at: dict[Point, Point] = {}
        for symbol in here.symbols:
            sx, sy = _round(symbol.position)
            for pin in symbol.symbol.pins:
                x, y = replace(symbol, position=(0, 0)).to_sheet(_round((pin.x, pin.y)))
                pin_at.setdefault(symbol.pin_position(pin), (sx + x, sy + y))

        def at(p: Point) -> Point:
            return move(pin_at.get(p) or _round(p))

        items: list[Expr] = []
        dots = self._dots(here)
        for dot in sorted(dots):
            items.append(
                [
                    "junction",
                    spot("at", at(dot)),
                    ["diameter", "0"],
                    ["color", "0", "0", "0", "0"],
                    self._id("dot", sheet.id, str(dot)),
                ]
            )
        items += [["no_connect", spot("at", at(m.position)), self._id(m.id)] for m in here.no_connects]
        for wire in here.wires:  # KiCad has no wires that go on past a dot
            stops = [wire.start, *(d for d in dots if d not in (wire.start, wire.end) and on_wire(d, wire)), wire.end]
            stops.sort(key=lambda p: math.dist(p, wire.start))
            for n, (a, b) in enumerate(zip(stops, stops[1:], strict=False)):
                if at(a) != at(b):
                    items.append(self._wire(at(a), at(b), f"{wire.id} {n}"))
        items += [self._label(label, at(label.position)) for label in here.labels]
        for symbol in here.symbols:
            ref = symbol.ref
            if symbol.symbol.power:
                ref = self._number("#PWR")
            items.append(self._placed(symbol, move(_round(symbol.position)), path, self._key(symbol.id), ref, move))
        for supply, place in zip(flagged, places, strict=True):
            pin = supply.symbol.pins[0]
            copy = replace(supply, position=(place[0] - pin.x, place[1] - pin.y), rotation=0, mirrored=False)
            beside = (place[0] + 3 * _BLOCK, place[1])
            flag = Symbol("", "", _FLAG.value, _FLAG, beside)
            for made, kind in ((copy, "#PWR"), (flag, _FLAG.prefix)):
                own = self._key(supply.id, kind)
                items.append(self._placed(made, move(_round(made.position)), path, own, self._number(kind), move))
            items.append(self._wire(move(_round(place)), move(beside), f"{supply.id} flag"))
            self.result.flags += 1
        body = [*self._used(items), *items]
        last: list[Expr] = [["sheet_instances", ["path", Text("/"), ["page", Text("1")]]]] if page == "1" else []
        return self._file(key, paper, sheet.name if page != "1" else "", body, last)

    def _id(self, *parts: str) -> Expr:
        return ["uuid", self._key(*parts)]

    def _number(self, prefix: str) -> str:
        self.numbers[prefix] += 1
        return f"{prefix}{self.numbers[prefix]:02d}"

    def _wire(self, a: Point, b: Point, key: str) -> Expr:
        stroke = ["stroke", ["width", "0"], ["type", "default"]]
        return ["wire", ["pts", spot("xy", a), spot("xy", b)], stroke, self._id(key)]

    def _label(self, label: Label, at: Point) -> Expr:
        folded = label.text.casefold()
        text = Text(self.spelled[folded])
        side = "left" if label.rotation in (0, 90) else "right"
        if folded not in self.everywhere:
            look = font(TEXT, justify=(side, "bottom"))
            return ["label", text, spot("at", at, label.rotation), look, self._id(label.id)]
        where = self._property("Intersheetrefs", "${INTERSHEET_REFS}", at, 0, True)
        shape = ["shape", "passive"]
        look = font(TEXT, justify=(side,))
        return ["global_label", text, shape, spot("at", at, label.rotation), look, self._id(label.id), where]

    def _dots(self, here: Schematic) -> set[Point]:
        """Every place where a wire goes on past something that it is joined to."""
        index = WireIndex(here.wires)
        ends = [(w.sheet, p) for w in here.wires for p in (w.start, w.end)]
        pins = [(s.sheet, s.pin_position(p)) for s in here.symbols for p in s.symbol.pins]
        marks = [(x.sheet, x.position) for x in here.labels] + [(x.sheet, x.position) for x in here.junctions]
        count: dict[tuple[str, Point], int] = defaultdict(int)
        for place in (*ends, *pins):
            count[place] += 1
        found = set()
        for place in {*ends, *pins, *marks}:
            passing = sum(place[1] not in (w.start, w.end) for w in index.through(place))
            if count[place] + 2 * passing >= 3:
                found.add(place[1])
        return found

    def _unsupplied(self, page: str) -> list[Symbol]:
        """One supply symbol of each net that no part feeds. KiCad asks for a flag there, which CircuitForge does not.

        It is put on the first sheet where the net has such a symbol."""
        order = {s.id: n for n, s in enumerate(self.design.sheets)}
        found = []
        for net in self.netlist.nets:
            if not net.power or any(p.pin.type is PinType.POWER_OUT for p in net.pins):
                continue
            first = min(net.power, key=lambda s: (order[s.sheet], natural_key(s.value), s.id))
            if first.sheet == page and len(first.symbol.pins) == 1:
                found.append(first)
        return sorted(found, key=lambda s: (natural_key(s.value), s.id))

    def _used(self, items: list[Expr]) -> list[Expr]:
        """Each file has a copy of the symbols that are on it."""
        names = {str(part[1]) for item in items for part in item if item[0] == "symbol" and part[0] == "lib_id"}
        drawn: list[Expr] = []
        for name, body in self.symbols.values():
            if (full := f"{self.stem}:{name}") in names:
                drawn.append([body[0], Text(full), *body[2:]])
        return [["lib_symbols", *drawn]]

    def _file(self, key: str, paper: str, comment: str, body: list[Expr], last: list[Expr]) -> Expr:
        info = self.project.board.info
        title: Expr = ["title_block"]
        for name, text in (("title", info.title), ("rev", info.revision), ("company", info.author)):
            if text:
                title.append([name, Text(text)])
        if comment:
            title.append(["comment", "1", Text(comment)])
        return [
            "kicad_sch",
            ["version", SHEET_FORM],
            ["generator", GENERATOR],
            ["uuid", key],
            ["paper", Text(paper)],
            *([title] if len(title) > 1 else []),
            *body,
            *last,
        ]

    def _overview(self, listed: list[tuple[Sheet, str, str, str, str]]) -> Expr:
        """The first page, which has a box for each sheet. A click on a box opens the sheet."""
        width, height = mm(63.5), mm(25.4)
        boxes: list[Expr] = []
        for n, (_, title, file, key, page) in enumerate(listed):
            x, y = mm(25.4) + n % 3 * mm(81.28), mm(30.48) + n // 3 * mm(40.64)
            name, under = font(TEXT, justify=("left", "bottom")), font(TEXT, justify=("left", "top"))
            boxes.append(
                [
                    "sheet",
                    spot("at", (x, y)),
                    ["size", length(width), length(height)],
                    ["stroke", ["width", "0.1524"], ["type", "solid"]],
                    ["fill", ["color", "0", "0", "0", "0.0000"]],
                    ["uuid", key],
                    ["property", Text("Sheetname"), Text(title), spot("at", (x, y - mm(0.7)), 0), name],
                    ["property", Text("Sheetfile"), Text(file), spot("at", (x, y + height + mm(0.6)), 0), under],
                    [
                        "instances",
                        ["project", Text(self.stem), ["path", Text(f"/{self.root}"), ["page", Text(page)]]],
                    ],
                ]
            )
        need = mm(30.48) + ((len(listed) + 2) // 3) * mm(40.64) + mm(35)
        paper = next((name for name, size in PAPERS if need <= size[1]), PAPERS[-1][0])
        last: list[Expr] = [["sheet_instances", ["path", Text("/"), ["page", Text("1")]]]]
        return self._file(self.root, paper, "", [["lib_symbols"], *boxes], last)


def _captions(symbol: Symbol, ref: str) -> tuple[Point, Point]:
    """The middles of reference and value, on the side of the body where the program draws them too."""
    x0, y0, x1, y1 = symbol.body()
    gap, half = mm(1), TEXT // 2
    ways = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}
    still = replace(symbol, position=(0, 0))
    directions = [still.to_sheet(ways[p.angle]) for p in symbol.symbol.pins]
    middle = ((x0 + x1) // 2, (y0 + y1) // 2)

    def wide(text: str) -> int:
        return round(len(text) * TEXT * 0.9)

    if symbol.symbol.power:
        dx, dy = directions[0] if directions else (0, 1)
        if dx:
            x = x1 + gap + wide(symbol.value) // 2 if dx > 0 else x0 - gap - wide(symbol.value) // 2
            return middle, (x, middle[1])
        return middle, (middle[0], y1 + gap + half if dy > 0 else y0 - gap - half)
    left, right = any(d[0] > 0 for d in directions), any(d[0] < 0 for d in directions)
    above, below = y1 + gap + half, y0 - gap - half
    if not any(d[1] for d in directions):
        return (middle[0], above), (middle[0], below)
    if left and right:
        return (x0 + wide(ref) // 2, above), (x0 + wide(symbol.value) // 2, below)
    side = -1 if right else 1
    edge = x0 - gap if right else x1 + gap
    return (
        (edge + side * wide(ref) // 2, middle[1] + mm(0.5) + half),
        (edge + side * wide(symbol.value) // 2, middle[1] - mm(0.5) - half),
    )


def _page(box: BBox) -> tuple[str, Callable[[Point], Point]]:
    """The paper for a drawing, and how points get from the sheet to KiCad's page, which counts Y downwards."""
    x0, y0, x1, y1 = box
    dx = max(0, -_grid(x0 - _FRAME))
    dy = max(0, -_grid(y0 - _FRAME))
    name, (width, height) = _paper_for(x1 + dx, y1 + dy + _FRAME)
    if x1 + dx > width - _TITLE[0] and y0 + dy < _TITLE[1]:  # above the title block, as far as there is room
        free = height - _FRAME - (y1 + dy)
        dy += max(0, _grid(min(free, _TITLE[1] - (y0 + dy))))
    top = _grid(height)
    return name, lambda p: (p[0] + dx, top - dy - p[1])


def _paper_for(width: int, height: int) -> tuple[str, tuple[int, int]]:
    size = sheet_for(width, height)
    return next(p for p in PAPERS if p[1] == size)


__all__ = ["SheetFiles", "SheetWriter"]
