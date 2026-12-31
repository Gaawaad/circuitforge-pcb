"""Reads Proteus 8 projects (``.pdsprj``).

The format is not published. What is known here was worked out from files saved
by Proteus 8.6 and 8.13 and is written down in ``docs/proteus-format.md``. This
module only reads: it returns what is in the file, in nanometres, and leaves
the conversion into a CircuitForge project to :mod:`proteus_import`.

A file is untrusted input. Every count and length is checked before it is used,
and anything that cannot be understood is skipped and counted.
"""

from __future__ import annotations

import math
import re
import struct
import zipfile
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

from .geometry import Point
from .project import ProjectError
from .units import MAX_COORD, NM_PER_INCH, NM_PER_MIL, NM_PER_MM

SUFFIX = ".pdsprj"
#: Proteus counts in steps of 10 nm.
STEP = 10
#: Largest part of a project that is read into memory.
MAX_PART = 256 * 1024 * 1024
#: Straight pieces used for a curve.
_CURVE = 8

EDGE_LAYER = 28
TOP_SILK = 16
TOP_COPPER = 0
BOTTOM_COPPER = 15

NODE = "$MKRNODE"


class _Unreadable(ValueError):
    """What is at this place is not the expected record."""


# -- what a project contains -------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Place:
    """Where something stands: mirrored first, then turned, then moved."""

    x: int = 0
    y: int = 0
    rotation: float = 0.0  # degrees, counter-clockwise
    mirror: int = 0  # 1: left and right swapped, 2: up and down swapped

    def __call__(self, p: tuple[float, float]) -> Point:
        x = -p[0] if self.mirror & 1 else p[0]
        y = -p[1] if self.mirror & 2 else p[1]
        turns = self.rotation / 90
        if turns == int(turns):
            c, s = ((1, 0), (0, 1), (-1, 0), (0, -1))[int(turns) % 4]
        else:
            c, s = math.cos(math.radians(self.rotation)), math.sin(math.radians(self.rotation))  # type: ignore[assignment]
        return (round(x * c - y * s) + self.x, round(x * s + y * c) + self.y)


@dataclass(frozen=True, slots=True)
class Line:
    """A line through points, or a circle: one point and a radius."""

    points: tuple[Point, ...]
    radius: int = 0
    filled: bool = False

    @property
    def closed(self) -> bool:
        return self.radius > 0 or (len(self.points) > 3 and self.points[0] == self.points[-1])

    def placed(self, place: Callable[[Point], Point]) -> Line:
        return Line(tuple(place(p) for p in self.points), self.radius, self.filled)


@dataclass(frozen=True, slots=True)
class Text:
    text: str
    place: Place
    align: int  # bits 0-1: left, right, centre; bits 2-3: bottom, top, middle
    height: int


@dataclass(frozen=True, slots=True)
class Marker:
    name: str
    at: Point


@dataclass(slots=True)
class Drawing:
    lines: list[Line] = field(default_factory=list)
    texts: list[Text] = field(default_factory=list)
    markers: list[Marker] = field(default_factory=list)

    def marker(self, name: str) -> Point | None:
        return next((m.at for m in self.markers if m.name == name), None)


@dataclass(frozen=True, slots=True)
class DevicePin:
    name: str
    number: str
    place: Place  # where the pin meets the body
    style: str  # name of the pin symbol
    kind: int
    visible: bool
    shows_name: bool


@dataclass(slots=True)
class Device:
    name: str
    drawing: Drawing
    pins: list[DevicePin]
    text: str


@dataclass(frozen=True, slots=True)
class Element:
    """What the parts list knows about one part, or about one unit of it."""

    ref: str
    pins: tuple[tuple[str, str], ...]  # (name, pad) in the order of the drawing
    part: int


@dataclass(frozen=True, slots=True)
class ListedPart:
    ref: str
    value: str
    device: str
    package: str
    properties: tuple[tuple[str, str], ...]


@dataclass(slots=True)
class SheetPart:
    ref: str
    value: str
    device: str
    place: Place
    element: int
    wires: list[int]  # one per pin; 0 where nothing is connected
    text: str


@dataclass(slots=True)
class SheetWire:
    points: tuple[Point, ...]


@dataclass(slots=True)
class Terminal:
    style: str
    label: str
    place: Place
    wire: int


@dataclass(slots=True)
class Generator:
    label: str
    wires: tuple[int, ...]


@dataclass(slots=True)
class Sheet:
    parts: list[SheetPart] = field(default_factory=list)
    wires: dict[int, SheetWire] = field(default_factory=dict)
    terminals: list[Terminal] = field(default_factory=list)
    generators: list[Generator] = field(default_factory=list)  # signal sources
    probes: list[Generator] = field(default_factory=list)
    gaps: int = 0


@dataclass(frozen=True, slots=True)
class PadStyle:
    name: str
    kind: str
    width: int
    height: int
    drill: int = 0
    slot: bool = False
    corner: int = 0
    outline: tuple[Point, ...] = ()


@dataclass(frozen=True, slots=True)
class PackagePad:
    number: str
    x: int
    y: int
    rotation: float
    style: str


@dataclass(slots=True)
class Package:
    name: str
    silk: Drawing
    pads: list[PackagePad]


@dataclass(frozen=True, slots=True)
class BoardPad:
    x: int
    y: int
    rotation: float
    style: int
    net: str


@dataclass(slots=True)
class BoardPart:
    ref: str
    value: str
    package: str
    place: Place
    part: int
    pads: list[BoardPad]


@dataclass(frozen=True, slots=True)
class BoardDrawing:
    layer: int
    drawing: Drawing


@dataclass(frozen=True, slots=True)
class BoardZone:
    layer: int
    points: tuple[Point, ...]
    net: str
    relief: str
    clearance: int


@dataclass(frozen=True, slots=True)
class Track:
    layer: int
    width: int
    points: tuple[Point, ...]
    net: str


@dataclass(slots=True)
class Layout:
    styles: list[PadStyle] = field(default_factory=list)
    packages: dict[str, Package] = field(default_factory=dict)
    parts: list[BoardPart] = field(default_factory=list)
    drawings: list[BoardDrawing] = field(default_factory=list)
    zones: list[BoardZone] = field(default_factory=list)
    tracks: list[Track] = field(default_factory=list)
    vias: list[BoardPad] = field(default_factory=list)
    pictures: int = 0
    gaps: int = 0


@dataclass(slots=True)
class ProteusProject:
    version: str
    devices: dict[str, Device]
    symbols: dict[str, Drawing]  # pin and terminal symbols
    sheets: list[Sheet]
    elements: dict[int, Element]
    listed: dict[int, ListedPart]
    layout: Layout | None


# -- bytes -------------------------------------------------------------------------------------


class _Data:
    """Checked access to the bytes of a file."""

    def __init__(self, raw: bytes) -> None:
        self.raw = raw

    def __len__(self) -> int:
        return len(self.raw)

    def unpack(self, layout: str, at: int) -> tuple[int, ...]:
        if at < 0:
            raise _Unreadable("position")
        try:
            return struct.unpack_from(layout, self.raw, at)
        except struct.error as exc:
            raise _Unreadable("end of data") from exc

    def u8(self, at: int) -> int:
        return self.unpack("<B", at)[0]

    def u16(self, at: int) -> int:
        return self.unpack("<H", at)[0]

    def u32(self, at: int) -> int:
        return self.unpack("<I", at)[0]

    def point(self, at: int) -> Point:
        x, y = self.unpack("<ii", at)
        if max(abs(x), abs(y)) * STEP > MAX_COORD:
            raise _Unreadable("coordinate")
        return (x * STEP, y * STEP)

    def place(self, at: int) -> Place:
        x, y = self.point(at)
        turn, mirror = self.unpack("<hh", at + 8)
        if abs(turn) > 3600 or mirror not in range(4):
            raise _Unreadable("rotation")
        return Place(x, y, turn / 10 % 360, mirror)

    def text(self, at: int) -> tuple[str, int]:
        """Text with its length in front, and the position after it."""
        end = at + 1 + self.u8(at)
        if end > len(self.raw):
            raise _Unreadable("text")
        return self.raw[at + 1 : end].decode("latin-1"), end

    def name(self, at: int) -> tuple[str, int]:
        found, end = self.text(at)
        if not found or not found.isprintable():
            raise _Unreadable("name")
        return found, end

    def cstring(self, at: int, limit: int = 400) -> tuple[str, int]:
        end = self.raw.find(b"\0", at, at + limit)
        if at < 0 or end < 0:
            raise _Unreadable("text")
        return self.raw[at:end].decode("latin-1"), end + 1


# -- drawings, which both editors store alike -----------------------------------------------------


def _bezier(a: Point, b: Point, c: Point, d: Point) -> list[Point]:
    """Points of a curve after its first one."""
    out = []
    for i in range(1, _CURVE + 1):
        t = i / _CURVE
        w = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t**3)
        out.append(
            (
                round(w[0] * a[0] + w[1] * b[0] + w[2] * c[0] + w[3] * d[0]),
                round(w[0] * a[1] + w[1] * b[1] + w[2] * c[1] + w[3] * d[1]),
            )
        )
    return out


def _path(data: _Data, at: int) -> tuple[list[tuple[Point, ...]], int]:
    """An outline of lines and curves as polylines, and the position after it."""
    count = data.u32(at)
    if not 2 <= count <= 20_000:
        raise _Unreadable("path")
    spots = [data.point(at + 22 + 8 * i) for i in range(count)]
    kinds = data.raw[at + 22 + 8 * count : at + 22 + 10 * count : 2]
    if len(kinds) != count:
        raise _Unreadable("path")
    paths: list[list[Point]] = []
    i = 0
    while i < count:
        if kinds[i] == 0 or not paths:
            paths.append([spots[i]])
        elif kinds[i] == 2 and i + 2 < count:
            paths[-1] += _bezier(paths[-1][-1], spots[i], spots[i + 1], spots[i + 2])
            i += 2
        else:
            paths[-1].append(spots[i])
        i += 1
    return [tuple(p) for p in paths if len(p) > 1], at + 22 + 10 * count


def _record(data: _Data, at: int, place: Place, into: Drawing) -> int:
    """Read one drawing record and return the position after it."""
    size = data.u32(at)
    kind = data.u8(at + 8)
    end = at + size
    if size < 24 or end > len(data):
        raise _Unreadable("drawing")
    if kind in (6, 8):  # a marker, such as the point where a pin connects
        name, _ = data.cstring(at + 28, 24)
        into.markers.append(Marker(name, place(data.point(at + 16))))
        return end
    style = data.u32(at + 10)
    if not 20 <= style <= 200:
        raise _Unreadable("drawing style")
    body = at + 10 + style
    line_color, fill, fill_color = data.raw[at + 19 : at + 22], data.u8(at + 23), data.raw[at + 24 : at + 27]
    # Other fills are only a background, which CircuitForge draws itself.
    solid = fill == 0 and line_color == fill_color

    def add(points: tuple[Point, ...], radius: int = 0, filled: bool = solid) -> None:
        into.lines.append(Line(tuple(place(p) for p in points), radius, filled))

    if kind == 0:
        a, b = data.point(body), data.point(body + 8)
        if a != b:
            add((a, b), filled=False)
    elif kind == 1:
        corner = data.place(body)
        w, h = data.point(body + 12)
        add(tuple(corner(p) for p in ((0, 0), (w, 0), (w, h), (0, h), (0, 0))))
    elif kind == 2:
        radius = data.point(body + 4)[1]
        if radius > 0:
            add((data.point(body),), radius)
    elif kind == 3:
        a, b, c, d = (data.point(body + 8 * i) for i in range(4))
        add((a, *_bezier(a, b, c, d)), filled=False)
    elif kind == 4:
        where = data.place(body)
        text, _ = data.cstring(body + 60)
        spot = place((where.x, where.y))
        turned = Place(*spot, (where.rotation + place.rotation) % 360, where.mirror ^ place.mirror)
        into.texts.append(Text(text, turned, data.u16(body + 12), max(1, abs(data.point(body + 16)[1]))))
    elif kind == 7:
        for path in _path(data, body)[0]:
            add(path, filled=solid and path[0] == path[-1])
    return end


def _symbol(data: _Data, at: int) -> tuple[Drawing, int]:
    """A drawing made of several records: size, count, 1, records."""
    size = data.u32(at)
    drawing = Drawing()
    if size == 4:
        return drawing, at + 4
    if size < 12 or at + size > len(data):
        raise _Unreadable("symbol")
    here = at + 12
    for _ in range(min(data.u32(at + 4), 100_000)):
        here = _record(data, here, Place(), drawing)
    if here != at + size:
        raise _Unreadable("symbol")
    return drawing, here


def _library(data: _Data, at: int) -> tuple[list[dict[str, tuple[int, int]]], int]:
    """Sections of a library: name -> (first, last position) of each entry."""
    sections: list[dict[str, tuple[int, int]]] = []
    while data.raw[at : at + 2] == b"\xfe\xff":
        at += 2
        entries: dict[str, tuple[int, int]] = {}
        while data.u8(at):
            name, here = data.name(at)
            size = data.u32(here + 4)
            end = here + 4 + size
            if size < 4 or end > len(data):
                raise _Unreadable("library")
            entries[name] = (here + 8, end)
            at = end
        sections.append(entries)
        at += 1
    return sections, at


# -- the schematic ---------------------------------------------------------------------------------


def _device(data: _Data, name: str, at: int, end: int) -> Device:
    pin_count, states = data.u16(at + 4), data.u16(at + 6)
    drawing, here = _symbol(data, at + 12)
    pins = []
    for _ in range(pin_count):
        kind, flags = data.u8(here), data.u8(here + 1)
        place = data.place(here + 4)
        style, here = data.cstring(here + 16)
        label, here = data.cstring(here)
        number, here = data.cstring(here)
        pins.append(DevicePin(label, number, place, style, kind, bool(flags & 2), bool(flags & 4)))
    for _ in range(states):  # further drawings for the simulation, such as a lit segment
        _, here = data.cstring(here)
        here += data.u32(here)
    text = data.raw[here + 4 : end].split(b"\0")[0].decode("latin-1")
    return Device(name, drawing, pins, text)


def _label(data: _Data, at: int) -> tuple[str, int]:
    if data.u8(at) != 0xFF:
        raise _Unreadable("label")
    text, here = data.text(at + 1)
    size = data.u32(here + 14)
    if not 20 < size < 200:
        raise _Unreadable("label")
    return text, here + 14 + size


def _is_wire(data: _Data, at: int) -> bool:
    return at == 0 or (0 < at < len(data) - 40 and data.u8(at) == 0 and 20 <= data.u32(at + 1) <= 120)


class _SheetReader:
    """Reads the objects of one sheet, one after the other."""

    def __init__(self, data: _Data) -> None:
        self.data = data
        self.sheet = Sheet()

    def read(self, at: int) -> int:
        while True:
            start = at
            try:
                if self.data.u8(at) == 0xFF:
                    return at + 1
                at = self._object(at)
            except _Unreadable:
                self.sheet.gaps += 1
                found = self._next(start + 1)
                if found is None:
                    return start
                at = found

    def _next(self, at: int) -> int | None:
        """The next wire or part after something that could not be read."""
        stop = self.data.raw.find(b"ISIS CIRCUIT FILE", at)
        stop = len(self.data) if stop < 0 else stop
        for m in re.compile(rb"\0[\x14-\x78]\0\0\0|[\0\x08]\xff").finditer(self.data.raw, at, stop):
            kept = self.sheet
            self.sheet = Sheet()
            try:
                self._object(m.start())
            except _Unreadable:
                continue
            finally:
                self.sheet = kept
            return m.start()
        return None

    def _object(self, at: int) -> int:
        tag = self.data.u8(at)
        if tag == 1:  # a dot where wires meet; the wires end there anyway
            return at + 25
        group = tag >> 4
        if group == 0:
            return (self._part if self.data.u8(at + 1) == 0xFF else self._wire)(at)
        if group == 1:
            return self._terminal(at)
        if group == 2:
            return _record(self.data, at + 13, self.data.place(at + 1), Drawing())
        if group == 3:
            return self._generator(at)
        raise _Unreadable("object")

    def _wire(self, at: int) -> int:
        data = self.data
        here = at + 1 + data.u32(at + 1)
        count = data.u16(here + 2)
        if not _is_wire(data, at) or not 2 <= count <= 5_000:
            raise _Unreadable("wire")
        points = tuple(data.point(here + 4 + 8 * i) for i in range(count))
        self.sheet.wires[at] = SheetWire(points)
        return here + 4 + 8 * count

    def _part(self, at: int) -> int:
        data = self.data
        ref, here = _label(data, at + 1)
        value, here = _label(data, here)
        _, here = _label(data, here)
        short, here = _label(data, here)
        size = data.u32(here)
        here += 4
        # Short properties are stored in the label; their length is still given.
        starts = [here, here + size] if short and len(short) == size else [here + size, here]
        for start in dict.fromkeys(starts):
            try:
                count = data.u16(start)
                device, body = data.name(start + 2)
                place, element = data.place(body), data.u32(body + 12)
                if count > 2_000:
                    continue
                wires = [data.u32(body + 25 + 4 * i) for i in range(count)]
                if not all(_is_wire(data, w) for w in wires):
                    continue
            except _Unreadable:
                continue
            text = short if start == here else data.raw[here:start].decode("latin-1")
            self.sheet.parts.append(SheetPart(ref, value, device, place, element, wires, text))
            return body + 25 + 4 * count
        raise _Unreadable("part")

    def _terminal(self, at: int) -> int:
        data = self.data
        place = data.place(at + 1)
        style, here = data.name(at + 13)
        here += 6 + data.u32(here + 2)
        label, here = _label(data, here)
        self.sheet.terminals.append(Terminal(style, label, place, data.u32(here)))
        return here + 4

    def _generator(self, at: int) -> int:
        data = self.data
        _, here = data.name(at + 15)
        style, here = data.name(here)
        label, here = _label(data, here)
        text, here = _label(data, here)
        size = data.u32(here)
        here += 4 + (0 if len(text) == size else size)
        if "PROBE" in style:
            self.sheet.probes.append(Generator(label, (data.u32(here + 2), data.u32(here + 6))))
            return here + 10
        self.sheet.generators.append(Generator(label, (data.u32(here + 2),)))
        return here + 11 + data.u32(here + 11)


def _read_schematic(raw: bytes) -> tuple[dict[str, Device], dict[str, Drawing], list[Sheet]]:
    data = _Data(raw)
    start = raw.find(b"\xfe\xff", max(0, raw.find(b"ACTIVE REGION")))
    if start < 0:
        raise _Unreadable("schematic library")
    sections, _ = _library(data, start)
    symbols: dict[str, Drawing] = {}
    devices: dict[str, Device] = {}
    for name, (at, _end) in (sections[0] if sections else {}).items():
        try:
            symbols[name] = _loose_symbol(data, at)
        except _Unreadable:
            continue
    for name, (at, end) in (sections[1] if len(sections) > 1 else {}).items():
        try:
            devices[name] = _device(data, name, at, end)
        except _Unreadable:
            continue
    sheets = []
    for m in re.finditer(rb"ISIS CIRCUIT FILE\x1a.{17}OBJECT DATA\0", raw, re.DOTALL):
        reader = _SheetReader(data)
        reader.read(m.end())
        if reader.sheet.parts or reader.sheet.wires or reader.sheet.gaps:
            sheets.append(reader.sheet)
    return devices, symbols, sheets


def _loose_symbol(data: _Data, at: int) -> Drawing:
    """A symbol of the first library section: count, 1, records."""
    drawing = Drawing()
    here = at + 8
    for _ in range(min(data.u32(at), 100_000)):
        here = _record(data, here, Place(), drawing)
    return drawing


# -- the parts list --------------------------------------------------------------------------------


def _elements(data: _Data, at: int) -> tuple[dict[int, Element], int]:
    count = data.u32(at)
    if not 1 <= count <= 20_000:
        raise _Unreadable("elements")
    at += 4
    found: dict[int, Element] = {}
    for _ in range(count):
        key, _sheet, _zero, again = data.unpack("<4I", at)
        if key != again or key in found:
            raise _Unreadable("element")
        ref, here = data.text(at + 16)
        pin_count = data.u32(here)
        here += 4
        if pin_count > 5_000:
            raise _Unreadable("element")
        pins = []
        for _ in range(pin_count):
            name, here = data.text(here)
            pad, here = data.text(here)
            pins.append((name, pad))
        here += 4 + data.u32(here)
        found[key] = Element(ref, tuple(pins), data.u32(here))
        at = here + 8
    return found, at


def parse_properties(text: str) -> tuple[tuple[str, str], ...]:
    """``{NAME=VALUE}`` lines, as Proteus writes them."""
    return tuple((m[1].strip(), m[2].strip()) for m in re.finditer(r"^\{([^=}\n]+)=([^\n]*)\}\s*$", text, re.MULTILINE))


def _listed(data: _Data, at: int) -> dict[int, ListedPart]:
    count = data.u32(at)
    if not 1 <= count <= 20_000:
        raise _Unreadable("parts")
    at += 4
    found = {}
    for _ in range(count):
        key = data.u32(at)
        texts, here = [], at + 20
        for _ in range(4):
            found_text, here = data.text(here)
            texts.append(found_text)
        size = data.u32(here)
        if size < 5 or here + size > len(data):
            raise _Unreadable("part")
        body = data.raw[here + 4 : here + size - 1].decode("latin-1")
        ref, value, device, package = texts
        found[key] = ListedPart(ref, value, device, package, parse_properties(body))
        at = here + size
    return found


def _read_parts(raw: bytes) -> tuple[dict[int, Element], dict[int, ListedPart]]:
    data = _Data(raw)
    best: tuple[dict[int, Element], int] = ({}, 0)
    # The list follows a table of sheets of varying length.
    for at in range(min(len(raw), 65_536)):
        try:
            found = _elements(data, at)
        except _Unreadable:
            continue
        if len(found[0]) > len(best[0]):
            best = found
    elements, end = best
    for gap in (12, 14) if elements else ():
        try:
            return elements, _listed(data, end + gap)
        except _Unreadable:
            continue
    return elements, {}


# -- the board ---------------------------------------------------------------------------------------

_UNITS = {"th": NM_PER_MIL, "in": NM_PER_INCH, "mm": NM_PER_MM, "um": 1_000, "nm": 1}


def parse_size(text: str) -> int:
    """``40th``, ``0.1in``, ``2.5mm`` or ``75um`` in nanometres."""
    m = re.fullmatch(r"([-+]?\d*\.?\d+(?:e[-+]?\d+)?)\s*(th|in|mm|um|nm)?", text.strip(), re.IGNORECASE)
    if not m:
        raise _Unreadable(f"size {text!r}")
    size = round(float(m[1]) * _UNITS.get((m[2] or "mm").lower(), 0))
    if abs(size) > MAX_COORD:
        raise _Unreadable("size")
    return size


def _groups(text: str) -> Iterator[tuple[list[str], list[str]]]:
    """Fields of each style, and its continuation lines."""
    fields: list[str] | None = None
    more: list[str] = []
    for line in text.split("\n"):
        if line.startswith("+"):
            more.append(line[1:].strip())
            continue
        if fields:
            yield fields, more
        fields, more = ([f.strip() for f in line.split(",")] if line and line[0] not in ";*" else None), []
    if fields:
        yield fields, more


def _pad_style(fields: list[str], more: list[str], known: dict[str, PadStyle]) -> PadStyle:
    name, kind = fields[0], fields[1]
    if kind == "PSMPAD":
        points = []
        for line in more:
            x, y = line.split(",")[:2]
            points.append((parse_size(x), parse_size(y)))
        width = 2 * max((abs(x) for x, _ in points), default=0)
        height = 2 * max((abs(y) for _, y in points), default=0)
        return PadStyle(name, kind, width, height, outline=tuple(points))
    if kind == "STACK":
        slot = fields[2] == "SLOT"
        drill = parse_size(fields[3])
        if slot:
            drill = min(drill, parse_size(fields[4]))
        base = next((known[m] for m in more if m in known), None)
        if base is None:
            return PadStyle(name, "HOLE", drill, drill, drill, slot)
        return PadStyle(name, base.kind, base.width, base.height, drill, slot, base.corner, base.outline)
    width, height, drill = (parse_size(f) for f in fields[2:5])
    corner = parse_size(fields[8]) if kind == "DPAD" and len(fields) > 8 else 0
    return PadStyle(name, kind, width, height, drill, False, corner)


def _read_styles(raw: bytes) -> tuple[list[PadStyle], list[int], int]:
    """Pad styles, trace widths and the position after them. Records refer to both by index."""
    first = re.search(rb"[^\0\n;]{1,60},(?:CPAD|SPAD|DPAD|RSMPAD|CSMPAD|ECPAD|PSMPAD|CVIA|STACK),", raw)
    if not first:
        raise _Unreadable("pad styles")
    middle = raw.find(b"\n*\n", first.start())
    last = raw.find(b"\n*\n", middle + 3)
    if middle < 0 or last < 0:
        raise _Unreadable("pad styles")
    styles: list[PadStyle] = []
    known: dict[str, PadStyle] = {}
    for fields, more in _groups(raw[first.start() : middle].decode("latin-1")):
        try:
            style = _pad_style(fields, more, known)
        except (_Unreadable, IndexError, ValueError):
            style = PadStyle(fields[0], "?", 0, 0)
        styles.append(style)
        known[style.name] = style
    widths = []
    for fields, _ in _groups(raw[middle + 3 : last].decode("latin-1")):
        try:
            widths.append(parse_size(fields[1]))
        except (_Unreadable, IndexError):
            widths.append(0)
    return styles, widths, last + 3


def _package(data: _Data, name: str, at: int) -> Package:
    count = data.u16(at + 8)
    silk, here = _symbol(data, at + 24)
    for _ in range(11):  # the same part on the other drawing layers
        here += max(4, data.u32(here))
    pads = []
    for _ in range(count):
        x, y = data.point(here + 4)
        turn = data.unpack("<h", here + 12)[0]
        number, _ = data.cstring(here + 28, 9)
        style, end = data.cstring(here + 36, 64)
        pads.append(PackagePad(number, x, y, turn / 10 % 360, style))
        here = end
    return Package(name, silk, pads)


#: Values that Proteus shows in place of a net name.
_NO_NET = {"", "{NC}", "{VOID}"}


def _net(text: str) -> str:
    name = text.split("=")[0].strip()
    return "" if name in _NO_NET else name


def _board_pad(data: _Data, at: int) -> tuple[BoardPad, int]:
    if data.u8(at + 3) != 0x80 or data.u8(at + 17) > 3 or any(data.raw[at + 18 : at + 24]):
        raise _Unreadable("pad")
    x, y = data.point(at + 7)
    turn = data.unpack("<h", at + 15)[0]
    net, end = data.text(at + 32) if data.u32(at + 28) else ("", at + 32)
    if len(data) < end:
        raise _Unreadable("pad")
    return BoardPad(x, y, turn / 10 % 360, data.u16(at + 4), _net(net)), end


_FILL = re.compile(rb"\x43(?:\0|\0\0\0)\x01\0")


class _LayoutReader:
    def __init__(self, raw: bytes) -> None:
        self.data = _Data(raw)
        styles, self.widths, end = _read_styles(raw)
        self.layout = Layout(styles)
        start = raw.find(b"\xfe\xff", end)
        if start < 0:
            raise _Unreadable("package library")
        sections, at = _library(self.data, start)
        for name, (first, _last) in (sections[0] if sections else {}).items():
            try:
                self.layout.packages[name] = _package(self.data, name, first)
            except _Unreadable:
                continue
        at = self._objects(at + 8)
        self._tracks(at)
        self._vias(at)

    def _objects(self, at: int) -> int:
        while True:
            start = at
            try:
                if self.data.u8(at) == 0xFF:
                    return at + 1
                at = self._object(at)
            except _Unreadable:
                self.layout.gaps += self.data.raw[start] != 6  # dimension lines are left out on purpose
                following = self._next(start + 1)
                if following is None:
                    return start
                at = following

    def _next(self, at: int) -> int | None:
        """The next object after something that could not be read."""
        kept = self.layout
        for m in re.compile(rb"[\0-\x03]").finditer(self.data.raw, at, at + 200_000):
            self.layout = Layout(kept.styles)
            try:
                self._object(m.start(), strict=True)
            except _Unreadable:
                continue
            finally:
                self.layout = kept
            return m.start()
        return None

    def _object(self, at: int, strict: bool = False) -> int:
        tag, data = self.data.u8(at), self.data
        if tag == 0:
            return self._part(at + 1)
        if tag == 1:
            return self._zone(at, strict)
        if tag == 3:
            layer = data.u32(at + 1)
            if layer > 64:
                raise _Unreadable("layer")
            drawing = Drawing()
            end = _record(data, at + 17, data.place(at + 5), drawing)
            self.layout.drawings.append(BoardDrawing(layer, drawing))
            return end if data.u8(end) == 0xFF else data.cstring(end)[1]
        if tag == 2:  # a pad or via that belongs to no part
            pad, end = _board_pad(data, at + 1)
            if data.raw[end : end + 3] != b"\0\0\0" or pad.style >= len(self.layout.styles):
                raise _Unreadable("pad")
            self.layout.vias.append(pad)
            return end + 3
        if tag == 5:  # a picture
            data.place(at + 5)
            _, end = data.cstring(at + 29 + data.u32(at + 25))
            self.layout.pictures += 1
            return end
        raise _Unreadable("object")

    def _part(self, at: int) -> int:
        data = self.data
        place, part = data.place(at), data.u32(at + 12)
        package, here = data.name(at + 16)
        ref, here = _label(data, here)
        value, here = _label(data, here)
        count = data.u32(here)
        if count > 5_000:
            raise _Unreadable("part")
        here += 4
        pads = []
        for _ in range(count):
            pad, here = _board_pad(data, here)
            pads.append(pad)
        self.layout.parts.append(BoardPart(ref, value, package, place, part, pads))
        return data.cstring(here)[1]

    def _zone(self, at: int, strict: bool) -> int:
        data = self.data
        layer, size, count = data.u8(at + 1), data.u32(at + 2), data.u32(at + 6)
        if not 3 <= count <= 20_000 or size != 26 + 10 * count:
            raise _Unreadable("zone")
        paths, here = _path(data, at + 6)
        net, here = data.text(here)
        _, here = data.name(here)
        relief, here = data.name(here)
        clearance = data.u32(here) * STEP
        if strict:
            return here
        points = max(paths, key=len, default=())
        if points and points[0] == points[-1]:
            points = points[:-1]
        self.layout.zones.append(BoardZone(layer, points, _net(net), relief, clearance))
        # The copper that Proteus worked out follows. It is worked out anew here.
        mark = _FILL.search(data.raw, here + 8, here + 40)
        if not mark:
            raise _Unreadable("zone")
        areas = data.u32(mark.end())
        here = mark.end() + 4
        for _ in range(areas):
            here += 4 + 8 * data.u32(here)
            holes = data.u32(here)
            here += 4
            for _ in range(holes):
                here += 4 + 8 * data.u32(here)
        here += 4 * areas
        spokes = data.u32(here)
        here += 4
        for _ in range(spokes):
            here += 20 + 16 * data.u32(here + 8)
        return here + 5 + 16 * data.u32(here)

    def _tracks(self, at: int) -> None:
        """Tracks come in runs per layer, without a table of contents, so their headers are looked for."""
        data = self.data
        newer = data.u8(0x11) >= 0x2D
        head, closing = (27, b"\xff" * 4 + b"\0") if newer else (26, b"\xff" * 8)
        gap = rb"\0" if newer else rb""
        pattern = re.compile(
            rb"..\0\0[\0-\x1f]." + gap + rb"...\0...\0\0[\0\x01][\0\x01]\0\0\x01\0\0\0[\0\x01]\0.", re.DOTALL
        )
        while m := pattern.search(data.raw, at):
            at = m.start() + 1
            count = data.u32(m.start())
            end = m.start() + head + 8 * (count + 1)
            if not 0 < count < 20_000 or data.raw[end : end + len(closing)] != closing:
                continue
            try:
                points = tuple(data.point(m.start() + head + 8 * i) for i in range(count + 1))
                net, at = data.text(end + len(closing))
            except _Unreadable:
                continue
            layer, style = data.u8(m.start() + 4), data.u8(m.start() + 5)
            width = self.widths[style] if style < len(self.widths) else 0
            self.layout.tracks.append(Track(layer, width, points, _net(net)))

    def _vias(self, at: int) -> None:
        data = self.data
        pattern = re.compile(rb"..\xff\x80.{13}\0{7}\xff{4}|\xff\xff\0\x80.{13}\0{7}\xff{4}", re.DOTALL)
        while m := pattern.search(data.raw, at):
            at = m.start() + 1
            try:
                via, end = _board_pad(data, m.start())
            except _Unreadable:
                continue
            if via.style < len(self.layout.styles):
                self.layout.vias.append(via)
                at = end


# -- the project -------------------------------------------------------------------------------------


def is_proteus(path: Path) -> bool:
    """Whether the content, not only the name, is that of a Proteus project."""
    try:
        with zipfile.ZipFile(path) as archive:
            names = {n.upper() for n in archive.namelist()}
    except (OSError, zipfile.BadZipFile):
        return False
    return "ROOT.DSN" in names or "ROOT.LYT" in names


def _members(path: Path) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(path) as archive:
            found = {}
            for info in archive.infolist():
                name = info.filename.upper()
                if name in ("PROJECT.XML", "ROOT.CDB", "ROOT.DSN", "ROOT.LYT"):
                    if info.file_size > MAX_PART:
                        raise ProjectError(f"{path.name} is too large to be opened")
                    found[name] = archive.read(info)
            return found
    except OSError as exc:
        raise ProjectError(f"Could not open {path}: {exc.strerror or exc}") from exc
    except (zipfile.BadZipFile, zipfile.LargeZipFile, NotImplementedError, RuntimeError, EOFError, ValueError) as exc:
        raise ProjectError(f"{path.name} is damaged or is not a Proteus 8 project") from exc


def _version(about: bytes) -> str:
    m = re.search(rb'RELEASE="?(\d)(\d\d)', about)
    return f"{int(m[1])}.{int(m[2])}" if m else ""


def read(path: Path) -> ProteusProject:
    """Read a project. The file is opened for reading only."""
    raw = _members(path)
    if "ROOT.DSN" not in raw and "ROOT.LYT" not in raw:
        raise ProjectError(f"{path.name} is not a Proteus 8 project")
    found = ProteusProject(_version(raw.get("PROJECT.XML", b"")), {}, {}, [], {}, {}, None)
    if schematic := raw.get("ROOT.DSN"):
        try:
            found.devices, found.symbols, found.sheets = _read_schematic(schematic)
        except _Unreadable as exc:
            raise ProjectError(f"The schematic of {path.name} is in a form that CircuitForge cannot read") from exc
    found.elements, found.listed = _read_parts(raw.get("ROOT.CDB", b""))
    if board := raw.get("ROOT.LYT"):
        try:
            found.layout = _LayoutReader(board).layout
        except _Unreadable as exc:
            raise ProjectError(f"The PCB of {path.name} is in a form that CircuitForge cannot read") from exc
    return found
