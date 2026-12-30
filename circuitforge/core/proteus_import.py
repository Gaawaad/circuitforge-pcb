"""Turns a Proteus project into a new CircuitForge project.

Everything that is changed, simplified or left out on the way is written into
the report, so that nobody has to find it out on a finished board. The Proteus
file itself is only read.
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from collections.abc import Hashable, Iterable, Iterator
from dataclasses import dataclass, replace
from functools import partial
from pathlib import Path
from typing import Any

from . import proteus
from .geometry import BBox, Point, bbox_of, bbox_union, point_in_polygon, polygon_area, polygon_problem
from .imported import Imported, Note
from .lettering import text_strokes
from .library import builtin_library
from .model import (
    Board,
    BoardInfo,
    Component,
    FootprintDef,
    LabelPlace,
    Layer,
    Net,
    Outline,
    PadDef,
    PadKind,
    PadShape,
    SilkShape,
    Trace,
    Via,
    Zone,
    natural_key,
    new_id,
)
from .netlist import Netlist, build_netlist, on_wire
from .project import Project
from .proteus import BoardPart, Device, DevicePin, Drawing, Line, Place, Sheet, SheetPart
from .schematic import GRID, Label, NoConnect, PinDef, PinType, Schematic, Symbol, SymbolDef, SymbolShape, Wire
from .symbols import symbol_library
from .sync import Kind, plan_board_update
from .units import mm

_PIN_TYPES = {
    1: PinType.INPUT,
    2: PinType.OUTPUT,
    3: PinType.BIDIRECTIONAL,
    7: PinType.POWER_IN,
}
_HIDDEN_POWER = 7
_RAILS = {"VDD": "VCC", "VCC/VDD": "VCC", "VSS": "GND"}
#: Middle of the page, which is A4 on its side.
_MIDDLE = (mm(148.5), mm(105))
#: Two placed pads of one package may differ by rounding.
_ROUNDING = 20


def load(path: Path) -> Imported:
    """Read a Proteus project as a new project that has not been saved yet."""
    return convert(proteus.read(path), path.stem.strip())


def convert(source: proteus.ProteusProject, title: str) -> Imported:
    return _Converter(source, title).run()


class _Groups:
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
class _Unit:
    """One drawing of a part on a sheet. A part such as a double op-amp has several."""

    part: SheetPart
    sheet: int
    place: Place
    device: Device


@dataclass(slots=True)
class _Connection:
    """A pin as Proteus joins it."""

    symbol: str
    pin: str
    at: Point
    group: Hashable
    away: int  # direction in which a label leads away from the part


def _shift(place: Place, by: Point) -> Place:
    return replace(place, x=place.x + by[0], y=place.y + by[1])


def _direction(v: Point) -> int:
    if abs(v[0]) >= abs(v[1]):
        return 0 if v[0] >= 0 else 180
    return 90 if v[1] > 0 else 270


def _readable(name: str) -> str:
    """Pin names: ``$RESET$`` has a bar over it, ``GND{00}`` is one of several."""
    name = re.sub(r"\{\d+\}$", "", name)
    name = re.sub(r"\$([^$]+)\$", r"/\1", name)
    return name.replace("$", "")


def _pads(text: str) -> list[str]:
    """``4,5`` and ``11/31`` name several pads on one pin."""
    return [p for p in (p.strip() for p in re.split(r"[,/]", text)) if p and p != "*"]


def _listed(names: Iterable[str]) -> list[str]:
    return sorted(set(names), key=natural_key)


class _Converter:
    def __init__(self, source: proteus.ProteusProject, title: str) -> None:
        self.source = source
        self.title = title
        self.notes: list[Note] = []
        self.library = builtin_library()
        self.sheet = Schematic()
        self.board = Board()
        #: listed part -> symbol id
        self.symbol_of: dict[int, str] = {}
        self.footprint_of: dict[int, FootprintDef] = {}
        self.renamed: dict[str, str] = {}
        self.refs: set[str] = set()
        self.pad_net: dict[tuple[int, str], str] = {}  # (listed part, pad) -> net on the PCB
        self.connections: list[_Connection] = []
        self.groups = _Groups()
        self.group_names: dict[Hashable, str] = {}

    def note(self, text: str, places: Iterable[str] = (), check: bool = True) -> None:
        self.notes.append(Note(text, list(places), check))

    def run(self) -> Imported:
        if self.source.layout:
            self._board(self.source.layout)
        if self.source.sheets:
            self._schematic(self.source.sheets)
            self._link()
        self.board.apply({self.board.info.id: BoardInfo(self.title)})
        project = Project(self.board, self.sheet)
        counts = {
            "parts": len(self.sheet.parts),
            "wires": len(self.sheet.wires),
            "sheets": len(self.source.sheets),
            "placed": sum(bool(c.footprint.pads) for c in self.board.components),
            "tracks": len(self.board.traces),
            "vias": len(self.board.vias),
            "zones": len(self.board.zones),
        }
        self.notes.sort(key=lambda n: not n.check)
        return Imported(project, f"Proteus {self.source.version}".strip(), self.notes, counts)

    # -- names --------------------------------------------------------------------------------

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

    # -- the board -----------------------------------------------------------------------------

    def _board(self, layout: proteus.Layout) -> None:
        nets: dict[str, Net] = {}

        def net(name: str) -> str | None:
            name = _RAILS.get(name.upper(), name)
            name = name.lstrip("#").strip() and (f"N{name[1:]}" if name.startswith("#") else name)
            if not name:
                return None
            return nets.setdefault(name.casefold(), Net(new_id("net"), name)).id

        objects: list[Any] = []
        used: dict[str, list[FootprintDef]] = defaultdict(list)
        simplified: set[str] = set()
        mirrored = []
        owners = self._owners(layout.parts)
        boards = _outlines([line for d in layout.drawings if d.layer == proteus.EDGE_LAYER for line in d.drawing.lines])
        if len(boards) > 1 and (kept := _one_of_a_panel(layout, boards, owners)):
            layout, boards = kept
            owners = self._owners(layout.parts)
            self.note(
                "The PCB is a panel with several copies of one board. Only the board that belongs to the schematic was"
                " brought in, because CircuitForge has one board per project."
            )
        for index, part in enumerate(layout.parts):
            listed = owners.get(index, 0)
            footprint = self._footprint(layout, part, used, simplified)
            bottom = part.place.mirror in (1, 2)
            if bottom:
                mirrored.append(part.ref or part.package)
            pads: dict[str, str] = {}
            for shape, pad in zip(footprint.pads, part.pads, strict=True):
                if shape.kind is not PadKind.HOLE and (key := net(pad.net)):
                    pads.setdefault(shape.number, key)
            ref = part.ref.strip() or (self.source.listed[listed].ref if listed else "")
            objects.append(
                Component(
                    new_id("cmp"),
                    ref,
                    part.value,
                    footprint,
                    (part.place.x, part.place.y),
                    _turn(part.place),
                    Layer.BOTTOM if bottom else Layer.TOP,
                    tuple(sorted(pads.items(), key=lambda kv: natural_key(kv[0]))),
                    symbol=f"#{listed}" if listed else None,
                )
            )
            if listed:
                self.footprint_of.setdefault(listed, footprint)
                for shape, pad in zip(footprint.pads, part.pads, strict=True):
                    if pad.net and shape.kind is not PadKind.HOLE:
                        self.pad_net[listed, shape.number] = _RAILS.get(pad.net.upper(), pad.net)
        if simplified:
            self.note(
                "These pads have a shape that CircuitForge does not have. They became rectangles of the same size, so"
                " check them before you order the board.",
                _listed(simplified),
            )
        if mirrored:
            self.note("These parts are mirrored in Proteus and were put on the bottom side.", _listed(mirrored))

        inner = 0
        for track in layout.tracks:
            layer = _copper(track.layer)
            if layer is None:
                inner += 1
                continue
            key = net(track.net)
            for a, b in zip(track.points, track.points[1:], strict=False):
                if a != b:
                    objects.append(Trace(new_id("trc"), layer, a, b, max(track.width, 1_000), key))
        if inner:
            self.note(f"{inner} tracks on inner layers were left out. CircuitForge has two copper layers.")
        for spot in layout.vias:
            objects.append(self._free_pad(layout, spot, net(spot.net)))
        left_out = 0
        for zone in layout.zones:
            layer = _copper(zone.layer)
            points = _without_repeats(zone.points)
            if layer is None or polygon_problem(points):
                left_out += 1
                continue
            objects.append(Zone(new_id("zon"), layer, points, net(zone.net), clearance=zone.clearance or mm(0.25)))
        if left_out:
            self.note(f"{left_out} copper areas were left out because of their shape or layer.")
        if layout.zones:
            self.note(
                "Copper areas are filled by CircuitForge from their outlines. The fill can differ a little from the"
                " one in Proteus.",
                check=False,
            )
        objects += self._drawings(layout, boards)
        if layout.pictures:
            self.note(f"{layout.pictures} pictures on the PCB were left out.")
        if layout.gaps:
            self.note(f"{layout.gaps} objects on the PCB could not be read. Compare the board with Proteus.")

        changes: dict[str, Any] = {n.id: n for n in nets.values()}
        changes |= {o.id: o for o in objects}
        self.board.apply(changes)

    def _owners(self, parts: list[BoardPart]) -> dict[int, int]:
        """Board part -> its entry in the parts list. Copies of a part, as on a panel, have none."""
        listed = self.source.listed
        owners: dict[int, int] = {}
        for index, part in enumerate(parts):
            found = listed.get(part.part)
            same = found and (not part.ref or found.ref.casefold() == part.ref.casefold())
            if same and part.part not in owners.values():
                owners[index] = part.part
        by_ref: dict[str, list[int]] = defaultdict(list)
        for key, entry in listed.items():
            if entry.ref and key not in owners.values():
                by_ref[entry.ref.casefold()].append(key)
        for index, part in enumerate(parts):
            if index not in owners and (keys := by_ref.get(part.ref.casefold())):
                owners[index] = keys.pop()
        return owners

    def _footprint(
        self, layout: proteus.Layout, part: BoardPart, used: dict[str, list[FootprintDef]], simplified: set[str]
    ) -> FootprintDef:
        package = layout.packages.get(part.package)
        if package and len(package.pads) != len(part.pads):
            package = None
        pads = []
        points: list[Point] = []
        for index, placed in enumerate(part.pads):
            x, y, turn = _to_local(part.place, placed)
            number = str(index + 1)
            if package:
                own = package.pads[index]
                number = own.number.strip()
                if max(abs(own.x - x), abs(own.y - y)) <= _ROUNDING:
                    x, y = own.x, own.y
            style = layout.styles[placed.style] if placed.style < len(layout.styles) else None
            pad = _pad(number, x, y, turn, style)
            if style and (style.outline or style.slot or style.kind == "?" or turn % 90):
                simplified.add(f"{part.package} ({style.name})")
            pads.append(pad)
            w, h = pad.width // 2, pad.height // 2
            points += [(x - w, y - h), (x + w, y + h)]
        silk = _silk(package.silk) if package else []
        points += [q for s in silk for q in _corners(s.points, s.radius)]
        box: BBox = bbox_of(points or [(0, 0)], mm(0.25))
        name = part.package if part.package not in self.library else f"{part.package} (Proteus)"
        prefix = re.sub(r"[\d_]+$", "", part.ref) or "U"
        made = FootprintDef(name, "Proteus", "Imported from Proteus", prefix, tuple(pads), tuple(silk), box)
        for known in used[name]:
            if (known.pads, known.silk) == (made.pads, made.silk):
                return known
        if used[name]:  # the same package with changed pads
            made = replace(made, name=f"{name} ({len(used[name]) + 1})")
        used[name].append(made)
        return made

    def _free_pad(self, layout: proteus.Layout, spot: proteus.BoardPad, net: str | None) -> Via | Component:
        style = layout.styles[spot.style]
        size = min(style.width, style.height)
        if 0 < style.drill < size and style.kind in ("CVIA", "CPAD"):
            return Via(new_id("via"), (spot.x, spot.y), size, style.drill, net)
        pad = _pad("1", 0, 0, spot.rotation, style)
        half = max(pad.width, pad.height) // 2 + mm(0.25)
        footprint = FootprintDef(
            f"Pad {style.name}", "Proteus", "A pad that belongs to no part", "H", (pad,), (), (-half, -half, half, half)
        )
        pads = (("1", net),) if net and pad.kind is not PadKind.HOLE else ()
        ref = self._ref("", "H")
        return Component(new_id("cmp"), ref, "", footprint, (spot.x, spot.y), pad_nets=pads, label=LabelPlace.HIDDEN)

    def _drawings(self, layout: proteus.Layout, outlines: list[tuple[Point, ...]]) -> list[Any]:
        silk = Drawing()
        other = 0
        for item in layout.drawings:
            if item.layer == proteus.TOP_SILK:
                silk.lines += item.drawing.lines
                silk.texts += item.drawing.texts
            elif item.layer != proteus.EDGE_LAYER:
                other += 1
        if other:
            self.note(f"{other} drawings or texts on other layers of the PCB, such as text in copper, were left out.")
        made: list[Any] = []
        if outlines:
            made.append(Outline(outlines[0]))
        elif layout.parts or layout.tracks:
            self.note("The PCB has no closed board edge. Draw one before you make production files.")
        if len(outlines) > 1:
            self.note(
                "Only the largest shape on the board edge layer is used. Other shapes there, such as cut-outs, were left"
                " out."
            )
        shapes = _silk(silk)
        if shapes:
            x, y = shapes[0].points[0]
            made.append(
                Component(
                    new_id("cmp"),
                    self._ref("", "DRAWING"),
                    "",
                    FootprintDef(
                        "Board drawing",
                        "Proteus",
                        "Lines and texts on the silkscreen of the board",
                        "DRAWING",
                        (),
                        tuple(shapes),
                        (x - 1_000, y - 1_000, x + 1_000, y + 1_000),
                    ),
                    (0, 0),
                    label=LabelPlace.HIDDEN,
                )
            )
        return made

    # -- the schematic ----------------------------------------------------------------------------

    def _schematic(self, sheets: list[Sheet]) -> None:
        offsets = _side_by_side(sheets)
        units: dict[Hashable, list[_Unit]] = {}
        generators = probes = gaps = 0
        missing: set[str] = set()
        for index, (sheet, offset) in enumerate(zip(sheets, offsets, strict=True)):
            gaps += sheet.gaps
            generators += len(sheet.generators)
            probes += len(sheet.probes)
            self._wires(index, sheet, offset)
            for part in sheet.parts:
                device = self.source.devices.get(part.device)
                if device is None:
                    missing.add(part.ref or part.device)
                    continue
                element = self.source.elements.get(part.element)
                listed = element.part if element and element.part in self.source.listed else 0
                key: Hashable = listed or (index, id(part))
                units.setdefault(key, []).append(_Unit(part, index, _shift(part.place, offset), device))
            for terminal in sheet.terminals:
                self._terminal(index, terminal, offset)
        # Parts with a proper reference keep it; the others are numbered around them.
        order = sorted(units.items(), key=lambda kv: not self._name(kv[0], kv[1])[-1:].isdigit())
        for key, group in order:
            self._part(key if isinstance(key, int) else 0, group)
        self._name_groups()
        self._repair()

        if len(sheets) > 1:
            self.note(f"The schematic has {len(sheets)} sheets. They are next to each other on one sheet.", check=False)
        if missing:
            self.note("These parts could not be read and were left out.", _listed(missing))
        if gaps:
            self.note(f"{gaps} objects on the schematic could not be read. Compare it with Proteus.")
        if generators:
            self.note("Signal generators were left out, because they only serve the simulation.", check=False)
        if probes:
            self.note("Voltage and current probes were left out, because they only serve the simulation.", check=False)

    def _wires(self, number: int, sheet: Sheet, offset: Point) -> None:
        for key, wire in sheet.wires.items():
            points = [(x + offset[0], y + offset[1]) for x, y in wire.points]
            for spot in (points[0], points[-1]):
                self.groups.join(("wire", number, key), ("at", number, spot))
            for a, b in zip(points, points[1:], strict=False):
                if a != b:
                    made = Wire(new_id("wir"), a, b)
                    self.sheet.objects[made.id] = made
                    self.groups.join(("line", made.id), ("wire", number, key))
        for probe in sheet.probes:  # a probe sits in a wire and joins its two halves
            ends = [w for w in probe.wires if w in sheet.wires]
            for one, other in zip(ends, ends[1:], strict=False):
                self.groups.join(("wire", number, one), ("wire", number, other))

    def _terminal(self, number: int, terminal: proteus.Terminal, offset: Point) -> None:
        spot = _shift(terminal.place, offset)
        drawing = self.source.symbols.get(terminal.style, Drawing())
        at = spot(drawing.marker(proteus.NODE) or (0, 0))
        name = terminal.label.strip()
        ground, power = terminal.style == "$TERGROUND", terminal.style == "$TERPOWER"
        if terminal.style == "$TERNC":
            mark = NoConnect(new_id("ncm"), at)
            self.sheet.objects[mark.id] = mark
            return
        if not name:
            name = "GND" if ground else "VCC" if power else ""
        if not name:
            return
        group = ("wire", number, terminal.wire) if terminal.wire else ("at", number, at)
        self.groups.join(group, ("at", number, at))
        self.groups.join(group, ("name", name.casefold()))
        self.group_names.setdefault(("name", name.casefold()), name)
        if ground or power:
            rotation, mirrored = _quarter(spot)
            made: Any = Symbol(new_id("sym"), "", name, _supply(name, ground), at, rotation, mirrored)
        else:
            made = Label(new_id("lbl"), at, name, _direction((spot.x - at[0], spot.y - at[1])))
        self.sheet.objects[made.id] = made

    def _name(self, listed: Hashable, group: list[_Unit]) -> str:
        part = self.source.listed.get(listed) if isinstance(listed, int) else None
        name = part.ref if part else group[0].part.ref
        return (name if part or len(group) == 1 else name.split(":")[0]).strip()

    def _part(self, listed: int, group: list[_Unit]) -> None:
        info = self.source.listed.get(listed)
        first = group[0]
        device = first.device
        about = dict(proteus.parse_properties(device.text))
        prefix = re.sub(r"[^A-Za-z]", "", about.get("PREFIX", "")) or "X"
        wanted = self._name(listed, group)
        ref = self._ref(wanted, prefix)
        footprint = self.footprint_of.get(listed) if listed else None
        key = new_id("sym")
        single = len(group) == 1
        rotation, mirrored = _quarter(first.place) if single else (0, False)
        origin = (first.place.x, first.place.y)

        def local(unit: _Unit, p: Point) -> Point:
            if single:
                return p
            x, y = unit.place(p)
            return (x - origin[0], y - origin[1])

        pins: list[PinDef] = []
        pad_of: dict[str, str] = {}
        hidden: list[tuple[str, str]] = []
        lines = [line.placed(partial(local, unit)) for unit in group for line in _with_texts(unit.device.drawing)]
        shapes = [SymbolShape(line.points, line.radius, line.filled) for line in lines]
        numbers = set(footprint.pad_numbers) if footprint else None
        for unit in group:
            element = self.source.elements.get(unit.part.element)
            for index, pin in enumerate(unit.device.pins):
                wire = unit.part.wires[index] if index < len(unit.part.wires) else 0
                pads = _pads(element.pins[index][1] if element and index < len(element.pins) else pin.number)
                if numbers is not None:
                    # Without a pad number, the pad with the name of the pin is meant.
                    pads = [p for p in pads or [pin.name.strip()] if p in numbers]
                node, angle, length = self._pin(pin, unit, local)
                at = unit.place(self._node(pin))
                if not pin.visible and pin.kind == _HIDDEN_POWER and not wire:
                    hidden += [(p, pin.name) for p in pads]
                    continue
                if not pads:
                    if numbers is not None or (not wire and not self._touched(unit.sheet, at)):
                        continue
                    pads = [pin.number.strip() or f"P{index + 1}"]
                for extra, pad in enumerate(pads):
                    number = pad
                    while number in pad_of:
                        number += "'"
                    if number != pad and numbers is not None:
                        continue  # the same pin drawn on two units
                    pad_of[number] = pad
                    name = _readable(pin.name)
                    pins.append(
                        PinDef(
                            number,
                            name if not extra else "",
                            *node,
                            angle,
                            length,
                            _PIN_TYPES.get(pin.kind, PinType.PASSIVE),
                        )
                    )
                    place = ("at", unit.sheet, at)
                    self.groups.join(("pin", key, number), place)
                    if wire:
                        self.groups.join(("pin", key, number), ("wire", unit.sheet, wire))
                    self.connections.append(_Connection(key, number, at, ("pin", key, number), 0))
        body = bbox_union([bbox_of(s.points, s.radius) for s in shapes] + [bbox_of([(p.x, p.y)]) for p in pins]) or (
            0,
            0,
            0,
            0,
        )
        category = "Proteus"
        definition = SymbolDef(
            device.name,
            category,
            about.get("DESC", "") or "Imported from Proteus",
            prefix,
            tuple(pins),
            tuple(shapes),
            show_pins=any(p.shows_name for u in group for p in u.device.pins),
        )
        symbol = Symbol(
            key,
            ref,
            (info.value if info else first.part.value).strip(),
            definition,
            origin,
            rotation,
            mirrored,
            footprint.name if footprint else None,
        )
        drawn = {*pad_of, *(pad for pad, _ in hidden)}
        if footprint:  # supply pads that only the PCB knows
            hidden += [
                (pad, net)
                for (part, pad), net in self.pad_net.items()
                if part == listed and pad not in drawn and not net.startswith("#")
            ]
        self._hidden_pins(symbol, [h for h in hidden if h[0] not in pad_of], body)
        if listed:
            self.symbol_of[listed] = key

    def _hidden_pins(self, symbol: Symbol, hidden: list[tuple[str, str]], body: BBox) -> None:
        """Supply pins that Proteus does not draw. Here they get a pin with the name of the net on it."""
        # Proteus joins hidden supply pins to these nets unless it is told otherwise.
        hidden = [(pad, _RAILS.get(name.upper(), name)) for pad, name in dict(hidden).items()]
        definition = symbol.symbol
        if hidden:
            busy = {c.at for c in self.connections} | {p for w in self.sheet.wires for p in (w.start, w.end)}
            wires = self.sheet.wires
            for step in range(1, 40):
                y = (body[1] // GRID - step) * GRID
                x = body[0] // GRID * GRID
                spots = [(x + 2 * i * GRID, y) for i in range(len(hidden))]
                placed = [symbol.to_sheet(p) for p in spots]
                if not any(p in busy or any(on_wire(p, w) for w in wires) for p in placed):
                    break
            pins = tuple(
                PinDef(pad, _readable(name), *spot, 90, GRID, PinType.POWER_IN)
                for (pad, name), spot in zip(hidden, spots, strict=True)
            )
            symbol = replace(symbol, symbol=replace(definition, pins=definition.pins + pins))
            for (pad, name), at in zip(hidden, placed, strict=True):
                name = _readable(name)
                group = ("pin", symbol.id, pad)
                self.groups.join(group, ("name", name.casefold()))
                self.group_names.setdefault(("name", name.casefold()), name)
                self.connections.append(_Connection(symbol.id, pad, at, group, 0))
                label = Label(new_id("lbl"), at, name, 270)
                self.sheet.objects[label.id] = label
        self.sheet.objects[symbol.id] = symbol

    def _node(self, pin: DevicePin) -> Point:
        """The end of a pin that connects."""
        return pin.place(self.source.symbols.get(pin.style, Drawing()).marker(proteus.NODE) or (0, 0))

    def _pin(self, pin: DevicePin, unit: _Unit, local: Any) -> tuple[Point, int, int]:
        node, base = local(unit, self._node(pin)), local(unit, (pin.place.x, pin.place.y))
        way = (base[0] - node[0], base[1] - node[1])
        length = max(abs(way[0]), abs(way[1])) if pin.visible else 0
        return node, _direction(way), length

    def _touched(self, sheet: int, at: Point) -> bool:
        return ("at", sheet, at) in self.groups.parent

    # -- connections -------------------------------------------------------------------------------

    def _name_groups(self) -> None:
        names: dict[Hashable, str] = {}
        for key, name in self.group_names.items():
            names.setdefault(self.groups.find(key), name)
        self.names = names

        # Pins that Proteus joins without a wire: several pins of one part with the same name.
        listed_of = {symbol: listed for listed, symbol in self.symbol_of.items()}
        sizes = Counter(self.groups.find(c.group) for c in self.connections)
        members: dict[tuple[str, str], list[_Connection]] = defaultdict(list)
        for c in self.connections:
            if net := self.pad_net.get((listed_of.get(c.symbol, 0), c.pin), ""):
                members[c.symbol, net].append(c)
        added = []
        for (key, net), group in members.items():
            symbol = self.sheet.objects[key]
            assert isinstance(symbol, Symbol)
            pin_names = {p.number: p.name for p in symbol.symbol.pins}
            twins = [c for c in group if len({pin_names[c.pin], *(pin_names[o.pin] for o in group)}) == 1]
            if net.startswith("#"):
                joined = twins
                name = names.get(self.groups.find(group[0].group), "")
            else:
                # A named net on the PCB also counts for a single pin that has no wire at all.
                alone = [c for c in group if sizes[self.groups.find(c.group)] == 1]
                joined = twins if len(twins) > 1 else alone
                name = next((n for g, n in names.items() if n.casefold() == net.casefold()), net)
            roots = {self.groups.find(c.group): c for c in joined}
            if not joined or (len(roots) < 2 and (net.startswith("#") or names.get(next(iter(roots))))):
                continue
            name = name or f"N_{symbol.ref}_{joined[0].pin}"
            target = ("name", name.casefold())
            for root, c in roots.items():
                if names.get(root, "").casefold() != name.casefold():
                    self._label(c, name)
                    added.append(f"{symbol.ref}.{c.pin}")
                self.groups.join(root, target)
            names = {self.groups.find(g): n for g, n in names.items()} | {self.groups.find(target): name}
        self.names = names
        if added:
            self.note(
                "These pins are connected on the PCB but have no wire in the schematic. They got a label with the name"
                " of the net.",
                _listed(added),
            )

    def _label(self, c: _Connection, name: str) -> None:
        symbol = self.sheet.objects[c.symbol]
        assert isinstance(symbol, Symbol)
        pin = next(p for p in symbol.symbol.pins if p.number == c.pin)
        x, y = symbol.to_sheet((pin.x, pin.y))
        dx, dy = {0: (-1, 0), 90: (0, -1), 180: (1, 0), 270: (0, 1)}[pin.angle]
        far = symbol.to_sheet((pin.x + dx, pin.y + dy))
        made = Label(new_id("lbl"), (x, y), name, _direction((far[0] - x, far[1] - y)))
        self.sheet.objects[made.id] = made

    def _repair(self) -> None:
        """Make the drawing connect exactly what Proteus connects.

        In Proteus two wires can touch without a connection, which means a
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
                "On these nets, wires touch in Proteus without being connected. CircuitForge would connect them, so"
                " labels took the place of the wires.",
                _listed(self.names.get(g, "") for g in redrawn if g in self.names),
                check=False,
            )
        if wrong:
            self.note(
                "These connections may differ from Proteus. Compare them before you go on.",
                _listed(self._pin_name(p) for g in wrong for p in wanted[g])[:60],
            )

    def _pin_name(self, pin: tuple[str, str]) -> str:
        symbol = self.sheet.objects[pin[0]]
        assert isinstance(symbol, Symbol)
        return f"{symbol.ref}.{pin[1]}"

    def _net_name(self, group: Hashable, c: _Connection) -> str:
        if group not in self.names:
            self.names[group] = f"N_{self._pin_name((c.symbol, c.pin)).replace('.', '_')}"
        return self.names[group]

    # -- both together ------------------------------------------------------------------------------

    def _link(self) -> None:
        """Tie the board parts to their symbols and bring the two in step."""
        changes: dict[str, Any] = {}
        only_board: list[str] = []
        copies: list[str] = []
        for comp in self.board.components:
            if not comp.footprint.pads or comp.footprint.prefix == "H":
                continue
            listed = int(comp.symbol[1:]) if comp.symbol else 0
            symbol = self.sheet.objects.get(self.symbol_of.get(listed, ""))
            if isinstance(symbol, Symbol):
                changes[comp.id] = replace(comp, symbol=symbol.id, ref=symbol.ref)
            else:
                copy = comp.ref.casefold() in self.refs
                ref = self._ref(comp.ref, comp.footprint.prefix, copy)
                (copies if copy else only_board).append(ref)
                changes[comp.id] = replace(comp, symbol=None, ref=ref)
        self.board.apply(changes)
        if self.renamed:
            self.note(
                "Every part in CircuitForge needs a name of its own that ends in a number, so these got a new one.",
                [f"{old} is now {new}" for old, new in sorted(self.renamed.items(), key=lambda kv: natural_key(kv[0]))],
            )
        if copies:
            self.note(
                "The PCB holds these parts more than once, as on a panel. The copies have no symbol in the schematic, so"
                " remove those you do not need.",
                _listed(copies),
            )
        if only_board and self.sheet.parts:
            self.note("These parts are on the PCB but not in the schematic.", _listed(only_board))
        if not self.board.components:
            return
        absent = [s.ref for s in self.sheet.parts if not s.footprint]
        if absent:
            self.note(
                "These parts are in the schematic but not on the PCB. Choose a footprint if you want to place them.",
                absent,
                check=False,
            )
        netlist = build_netlist(self.sheet)
        self._rename_nets(netlist)
        plan = plan_board_update(self.sheet, self.board, False, netlist=netlist, skip_problems=True)
        moves = [d for d in plan.differences if d.kind is Kind.NET and d.text.startswith("Move from ")]
        fresh = [d.subject for d in moves if d.text.startswith("Move from (no net) ")]
        moved = [f"{d.subject}: {d.text}" for d in moves if d.subject not in fresh]
        self.board.apply(plan.changes)
        if fresh:
            self.note("These pads had no net on the PCB and got the one from the schematic.", fresh)
        if moved:
            self.note(
                "The PCB and the schematic disagree about these pads in Proteus too. The schematic was followed.", moved
            )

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
            changes[net_id] = Net(net_id, name)
        self.board.apply(changes)


# -- helpers -------------------------------------------------------------------------------------------


def _turn(place: Place) -> float:
    """Rotation for a part that is mirrored left to right or not at all."""
    return (place.rotation + (180 if place.mirror & 2 else 0)) % 360


def _quarter(place: Place) -> tuple[int, bool]:
    return round(_turn(place) / 90) % 4 * 90, place.mirror in (1, 2)


def _copper(layer: int) -> Layer | None:
    return {proteus.TOP_COPPER: Layer.TOP, proteus.BOTTOM_COPPER: Layer.BOTTOM}.get(layer)


def _to_local(place: Place, pad: proteus.BoardPad) -> tuple[int, int, float]:
    back = Place(0, 0, (-place.rotation) % 360)
    x, y = back((pad.x - place.x, pad.y - place.y))
    turn = pad.rotation - place.rotation
    if place.mirror & 1:
        x = -x
    if place.mirror & 2:
        y = -y
    return x, y, (-turn if place.mirror in (1, 2) else turn) % 360


def _pad(number: str, x: int, y: int, turn: float, style: proteus.PadStyle | None) -> PadDef:
    if style is None or min(style.width, style.height) <= 0:
        return PadDef(number, x, y, mm(1), mm(1))
    width, height = style.width, style.height
    if style.outline:
        x0, y0, x1, y1 = bbox_of(style.outline)
        center = Place(0, 0, turn)(((x0 + x1) // 2, (y0 + y1) // 2))
        x, y, width, height = x + center[0], y + center[1], max(1, x1 - x0), max(1, y1 - y0)
    if round(turn / 90) % 2:
        width, height = height, width
    small = min(width, height)
    if style.kind in ("CPAD", "CVIA", "CSMPAD") or style.kind == "HOLE":
        shape = PadShape.CIRCLE
    elif style.kind in ("DPAD", "ECPAD"):
        shape = PadShape.OVAL if style.corner * 2 >= small * 0.8 else PadShape.ROUNDRECT
    else:
        shape = PadShape.RECT
    if style.drill >= small or style.kind == "HOLE":
        return PadDef(number, x, y, style.drill, style.drill, PadShape.CIRCLE, PadKind.HOLE, style.drill)
    kind = PadKind.THROUGH if style.drill else PadKind.SMD
    return PadDef(number, x, y, width, height, shape, kind, style.drill)


def _corners(points: tuple[Point, ...], radius: int) -> Iterator[Point]:
    x0, y0, x1, y1 = bbox_of(points, radius)
    yield from ((x0, y0), (x1, y1))


def _text_lines(text: proteus.Text) -> list[Line]:
    """Lettering as lines."""
    height = min(text.height, mm(20))
    strokes = text_strokes(text.text, height)
    if not strokes:
        return []
    x0, y0, x1, y1 = bbox_of(q for line in strokes for q in line)
    dx = {0: -x0, 1: -x1}.get(text.align & 3, -(x0 + x1) // 2)
    dy = {0: -y0, 1: -y1}.get(text.align >> 2 & 3, -(y0 + y1) // 2)
    # Letters stay readable: Proteus does not mirror them either.
    place = replace(text.place, mirror=0)
    return [Line(tuple(place((x + dx, y + dy)) for x, y in line)) for line in strokes]


def _with_texts(drawing: Drawing) -> list[Line]:
    return drawing.lines + [line for text in drawing.texts for line in _text_lines(text)]


def _silk(drawing: Drawing) -> list[SilkShape]:
    return [SilkShape(line.points, line.radius) for line in _with_texts(drawing)]


def _supply(name: str, ground: bool) -> SymbolDef:
    library = symbol_library()
    base = library["GND" if ground else "VCC"]
    if name in library and library[name].power and library[name].shapes == base.shapes:
        return library[name]
    return replace(base, name=name, value=name, description=f"{name}: joins every net with this name")


def _side_by_side(sheets: list[Sheet]) -> list[Point]:
    """Offsets that put the sheets in a row around the middle of the page, on the grid."""
    offsets: list[Point] = []
    boxes: list[BBox] = []
    right: int | None = None
    for sheet in sheets:
        points = [p for w in sheet.wires.values() for p in w.points]
        points += [(q.place.x, q.place.y) for q in sheet.parts]
        points += [(q.place.x, q.place.y) for q in sheet.terminals]
        x0, y0, x1, y1 = bbox_of(points or [(0, 0)], mm(15))
        shift = 0 if right is None else math.ceil((right - x0) / GRID) * GRID
        offsets.append((shift, 0))
        right = x1 + shift + mm(20)
        boxes.append((x0 + shift, y0, x1 + shift, y1))
    x0, y0, x1, y1 = bbox_union(boxes) or (0, 0, 0, 0)
    dx, dy = ((c - (a + b) // 2) // GRID * GRID for a, b, c in ((x0, x1, _MIDDLE[0]), (y0, y1, _MIDDLE[1])))
    return [(x + dx, y + dy) for x, y in offsets]


def _without_repeats(points: tuple[Point, ...]) -> tuple[Point, ...]:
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


def _middle(points: Iterable[Point]) -> Point:
    x0, y0, x1, y1 = bbox_of(points)
    return ((x0 + x1) // 2, (y0 + y1) // 2)


def _one_of_a_panel(
    layout: proteus.Layout, outlines: list[tuple[Point, ...]], owners: dict[int, int]
) -> tuple[proteus.Layout, list[tuple[Point, ...]]] | None:
    """Only the board with the parts of the schematic, if everything around it is a copy of it."""

    def center(part: BoardPart) -> Point:
        return _middle([(p.x, p.y) for p in part.pads] or [(part.place.x, part.place.y)])

    def drawn(item: proteus.BoardDrawing) -> Point:
        texts = [(t.place.x, t.place.y) for t in item.drawing.texts]
        return _middle([p for line in item.drawing.lines for p in line.points] + texts or [(0, 0)])

    owned = [center(layout.parts[i]) for i in owners]
    names = {layout.parts[i].ref.casefold() for i in owners}
    for outline in outlines:

        def inside(p: Point, outline: tuple[Point, ...] = outline) -> bool:
            return point_in_polygon(p, outline)

        outside = [p for p in layout.parts if not inside(center(p))]
        if not outside or not owned or not all(map(inside, owned)):
            continue
        if any(p.ref.casefold() not in names for p in outside if p.ref):
            continue
        kept = replace(
            layout,
            parts=[p for p in layout.parts if inside(center(p))],
            zones=[z for z in layout.zones if z.points and inside(_middle(z.points))],
            tracks=[t for t in layout.tracks if any(map(inside, t.points))],
            vias=[v for v in layout.vias if inside((v.x, v.y))],
            drawings=[d for d in layout.drawings if inside(drawn(d))],
        )
        return kept, [outline, *(o for o in outlines if o is not outline and inside(_middle(o)))]
    return None


def _outlines(lines: list[Line]) -> list[tuple[Point, ...]]:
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
    good = [p for p in (_without_repeats(s) for s in shapes) if not polygon_problem(p)]
    good.sort(key=lambda p: abs(polygon_area(p)), reverse=True)
    return good
