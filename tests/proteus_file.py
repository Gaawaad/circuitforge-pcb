"""Builds small Proteus projects from nothing, for the tests of the import.

Nothing here comes from a real project: it writes the records described in
``docs/proteus-format.md``. Coordinates are in mm.
"""

from __future__ import annotations

import struct
import zipfile
from dataclasses import dataclass, field
from pathlib import Path


def u8(*v: int) -> bytes:
    return struct.pack(f"<{len(v)}B", *v)


def u16(*v: int) -> bytes:
    return struct.pack(f"<{len(v)}H", *v)


def u32(*v: int) -> bytes:
    return struct.pack(f"<{len(v)}I", *v)


def at(*v: float) -> bytes:
    return struct.pack(f"<{len(v)}i", *(round(x * 100_000) for x in v))


def pstr(text: str) -> bytes:
    raw = text.encode("latin-1")
    return u8(len(raw)) + raw


def cstr(text: str) -> bytes:
    return text.encode("latin-1") + b"\0"


def place(x: float, y: float, rotation: int = 0, mirror: int = 0) -> bytes:
    return at(x, y) + u16(rotation * 10, mirror)


# -- drawings


def shape(kind: int, geometry: bytes, filled: bool = False) -> bytes:
    color, fill = b"\x10\x20\x30\0", b"\x10\x20\x30\0" if filled else b"\xf0\xf0\xf0\0"
    style = u8(0) + u32(0) + color + u8(0 if filled else 1) + fill + fill + u8(2, 0x7F, 0) + cstr("COMPONENT")
    body = u32(0) + u8(kind, 2) + u32(len(style) + 4) + style + geometry
    return u32(len(body) + 4) + body


def line(x0: float, y0: float, x1: float, y1: float) -> bytes:
    return shape(0, at(x0, y0, x1, y1))


def box(x: float, y: float, w: float, h: float) -> bytes:
    return shape(1, place(x, y) + at(w, h))


def circle(x: float, y: float, r: float) -> bytes:
    return shape(2, at(x, y, r))


def text(x: float, y: float, words: str, height: float = 2) -> bytes:
    return shape(4, (place(x, y) + u16(2 | 2 << 2, 0) + at(height, height)).ljust(60, b"\0") + cstr(words))


def path(*points: tuple[float, float], kinds: list[int] | None = None) -> bytes:
    return shape(7, _path(points, kinds))


def _path(points, kinds=None) -> bytes:
    kinds = kinds or [0] + [1] * (len(points) - 1)
    return u32(len(points)) + bytes(16) + u16(0) + b"".join(at(*p) for p in points) + b"".join(u8(k, 0) for k in kinds)


def marker(name: str, x: float, y: float) -> bytes:
    body = u32(0) + u8(6, 0) + bytes(6) + at(x, y) + bytes(4) + cstr(name)
    return u32(len(body) + 4) + body


def drawing(*shapes: bytes) -> bytes:
    if not shapes:
        return u32(4)
    body = u32(len(shapes), 1) + b"".join(shapes)
    return u32(len(body) + 4) + body


def library(*sections: dict[str, bytes]) -> bytes:
    out = b""
    for section in sections:
        out += b"\xfe\xff"
        for name, body in section.items():
            out += pstr(name) + u32(0, len(body) + 4) + body
        out += b"\0"
    return out


def label(words: str) -> bytes:
    return b"\xff" + pstr(words) + at(0, 0) + u16(0, 0, 0) + u32(30) + bytes(26)


# -- the schematic


@dataclass
class Pin:
    name: str
    x: float
    y: float
    rotation: int = 0
    kind: int = 0
    visible: bool = True
    number: str = ""


def device(pins: list[Pin], *shapes: bytes, about: str = "{PREFIX=U}") -> bytes:
    body = u32(0) + u16(len(pins), 0, 1, 1) + drawing(*shapes)
    for p in pins:
        flags = 0x0E if p.visible else 0
        body += u8(p.kind, flags) + u16(0) + place(p.x, p.y, p.rotation)
        body += cstr("$PINSHORT") + cstr(p.name) + cstr(p.number)
    return body + u16(len(about)) + bytes(2) + about.encode() + b"\0"


SYMBOLS = {
    "$PINSHORT": u32(2, 1) + line(0, 0, -2.54, 0) + marker("$MKRNODE", -2.54, 0),
    "$TERGROUND": u32(1, 1) + marker("$MKRNODE", 0, 2.54),
    "$TERPOWER": u32(1, 1) + marker("$MKRNODE", 0, -2.54),
    "$TERDEFAULT": u32(1, 1) + marker("$MKRNODE", 2.54, 0),
}
#: Two pins, 5.08 mm either side of the middle.
TWO_PINS = device(
    [Pin("1", -2.54, 0), Pin("2", 2.54, 0, 180)], box(-2.54, -1, 5.08, 2), about="{PREFIX=R}\n{DESC=Test resistor}"
)


@dataclass
class Part:
    ref: str
    value: str
    device: str
    pins: list[tuple[str, str]]  # (name, pad)
    x: float
    y: float
    rotation: int = 0
    mirror: int = 0
    wires: list[int] = field(default_factory=list)  # 1 is the first wire of the sheet; 0 is open
    entry: int = 0  # entry in the parts list; units of one part share it


@dataclass
class Terminal:
    style: str
    label: str
    x: float
    y: float
    rotation: int = 0
    wire: int = 0


@dataclass
class Sheet:
    parts: list[Part] = field(default_factory=list)
    wires: list[list[tuple[float, float]]] = field(default_factory=list)
    terminals: list[Terminal] = field(default_factory=list)


def _sheet(sheet: Sheet, start: int, first_id: int) -> bytes:
    out = b"ISIS CIRCUIT FILE\x1a" + bytes(17) + b"OBJECT DATA\0"
    offsets = [0]
    for points in sheet.wires:
        offsets.append(start + len(out))
        style = u8(0) + u32(0) + bytes(14) + cstr("WIRE")
        out += b"\0" + u32(len(style) + 4) + style + u16(0, len(points)) + b"".join(at(*p) for p in points)
    for t in sheet.terminals:
        out += b"\x10" + place(t.x, t.y, t.rotation) + pstr(t.style) + u16(0) + u32(0) + label(t.label)
        out += u32(offsets[t.wire])
    for n, p in enumerate(sheet.parts):
        more = "{PRIMITIVE=TEST}"
        out += b"\0" + label(p.ref) + label(p.value) + label("") + label("") + u32(len(more)) + more.encode()
        out += u16(len(p.pins)) + pstr(p.device) + place(p.x, p.y, p.rotation, p.mirror) + u32(first_id + n) + bytes(9)
        out += b"".join(u32(offsets[w]) for w in p.wires)
    return out + b"\xff"


def schematic(devices: dict[str, bytes], sheets: list[Sheet]) -> bytes:
    out = b"\x01\x02ACTIVE REGION\0\0" + library(SYMBOLS, devices)
    first = 1
    for sheet in sheets:
        out += _sheet(sheet, len(out), first)
        first += len(sheet.parts)
    return out


def parts_list(sheets: list[Sheet], packages: dict[str, str]) -> bytes:
    """Every part is its own entry unless it names one with ``entry``."""
    parts = [p for s in sheets for p in s.parts]
    elements, listed = b"", {}
    for n, p in enumerate(parts, 1):
        entry = p.entry or 100 + n
        ref = p.ref.split(":")[0]
        listed.setdefault(entry, (ref, p.value, p.device, packages.get(ref, "")))
        pins = b"".join(pstr(a) + pstr(b) for a, b in p.pins)
        elements += u32(n, 0, 0, n) + pstr(p.ref) + u32(len(p.pins)) + pins + u32(0) + u32(entry, 0)
    out = bytes(8) + u32(len(parts)) + elements + bytes(14) + u32(len(listed))
    for entry, texts in listed.items():
        about = f"{{PACKAGE={texts[3]}}}\n".encode()
        out += u32(entry, 1, 0, 0, 0) + b"".join(pstr(t) for t in texts) + u32(len(about) + 5) + about + b"\0"
    return out + bytes(4)


# -- the board

STYLES = (
    "C-70-30,CPAD,70th,70th,30th,5th,25th,0,0\n"
    "S-70-30,SPAD,70th,70th,30th,5th,25th,0,0\n"
    "V40,CVIA,40th,40th,15th,5th,15th,0,0\n"
    "ODD,PSMPAD,5,0,0,0,0,0\n+ 0,0\n+ 2mm,0\n+ 2mm,1mm\n+ 1mm,2mm\n+ 0,1mm\n"
    "SMD,RSMPAD,1mm,2mm,0,5th,0,0,0\n"
    "FREE,STACK,HOLE,3mm,0\n+ <NONE>"
)
CPAD, SPAD, VIA, ODD, SMD, FREE = range(6)
WIDTHS = "T20,0.5mm,0\nT40,1mm,0"


def _pad(style: int, x: float, y: float, net: str = "", rotation: int = 0) -> bytes:
    tail = u32(1) + pstr(net) if net else u32(0)
    return b"\xff\xff\0\x80" + u16(style) + u8(0) + at(x, y) + u16(rotation * 10, 0) + bytes(5) + u32(1) + tail


def package(pads: list[tuple[str, float, float, str]], *silk: bytes) -> bytes:
    out = u32(0) + u16(1, 0, len(pads)) + bytes(14) + drawing(*silk) + drawing() * 11
    for number, x, y, style in pads:
        out += u32(0x8000FFFF) + at(x, y) + u16(0) + bytes(14) + number.encode().ljust(8, b"\0") + cstr(style)
    return out


@dataclass
class Placed:
    ref: str
    package: str
    x: float
    y: float
    pads: list[tuple[int, float, float, str]]  # (style, x, y, net), where they are on the board
    rotation: int = 0
    mirror: int = 0
    entry: int = 0


def placed(p: Placed) -> bytes:
    out = b"\0" + place(p.x, p.y, p.rotation, p.mirror) + u32(p.entry) + pstr(p.package) + label(p.ref) + label("")
    return out + u32(len(p.pads)) + b"".join(_pad(s, x, y, n, p.rotation) for s, x, y, n in p.pads) + cstr("")


def graphic(layer: int, record: bytes) -> bytes:
    return b"\x03" + u32(layer) + place(0, 0) + record + cstr("f")


def zone(layer: int, points: list[tuple[float, float]], net: str, clearance: float = 0.3) -> bytes:
    outline = _path(points)
    out = u8(1, layer) + u32(len(outline) + 4) + outline
    out += pstr(net) + pstr("DEFAULT") + pstr("RELIEF") + at(clearance) + u32(63500) + bytes(10)
    # The copper worked out by Proteus: one area with one hole, one relief, one more list.
    out += b"\x43\0\x01\0" + u32(1) + u32(3) + at(0, 0, 1, 0, 1, 1) + u32(1) + u32(3) + at(0, 0, 1, 0, 1, 1) + u32(7)
    out += u32(1) + at(0, 0) + u32(4) + at(*[0] * 16) + u32(0, 0)
    return out + u32(1) + bytes(16) + b"\0"


def track(layer: int, width: int, points: list[tuple[float, float]], net: str) -> bytes:
    head = u32(len(points) - 1) + u8(layer, width, 0) + bytes(3) + b"\0" + bytes(3) + bytes(2) + u8(0, 0) + bytes(2)
    head += u8(1, 0, 0, 0, 0, 0, 0)
    return head + b"".join(at(*p) for p in points) + b"\xff\xff\xff\xff\0" + pstr(net)


def via(x: float, y: float, net: str) -> bytes:
    raw = _pad(VIA, x, y, net)
    return raw[:24] + b"\xff\xff\xff\xff" + raw[28:]


def board(packages: dict[str, bytes], items: list[bytes], copper: list[bytes]) -> bytes:
    out = bytes(0x11) + b"\x2d" + bytes(20) + f"{STYLES}\n*\n{WIDTHS}\n*\n".encode()
    out += library(packages, {}) + bytes(8) + b"".join(items) + b"\xff" + bytes(3)
    return out + b"".join(copper) + bytes(80)


def write(target: Path, sch: bytes | None, parts: bytes = b"", pcb: bytes | None = None) -> Path:
    with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("PROJECT.XML", '<PROJECT><TIMESTAMP RELEASE="813" FILEVER="845"/></PROJECT>')
        if sch is not None:
            archive.writestr("ROOT.DSN", sch)
            archive.writestr("ROOT.CDB", parts)
        if pcb is not None:
            archive.writestr("ROOT.LYT", pcb)
    return target
