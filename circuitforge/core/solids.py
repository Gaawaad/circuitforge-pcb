"""Simple bodies for the library's packages.

They show roughly how much room a part takes. Heights are common values for the
kind of package, not those of a particular product: measure or use the
manufacturer's model where it matters.

All lengths are millimetres in the footprint's own directions, with Z counted
from the surface of the board.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, replace

from .model import FootprintDef, PadKind

Vec = tuple[float, float, float]
Color = tuple[float, float, float]
#: x0, y0, z0, x1, y1, z1
Extent = tuple[float, float, float, float, float, float]

BLACK, METAL, GOLD = (0.13, 0.13, 0.14), (0.78, 0.79, 0.8), (0.85, 0.68, 0.32)
WHITE, TAN, BLUE = (0.93, 0.93, 0.9), (0.76, 0.62, 0.42), (0.16, 0.36, 0.62)
GREEN, RED, GLASS = (0.18, 0.5, 0.28), (0.85, 0.16, 0.14), (0.8, 0.42, 0.25)


@dataclass(frozen=True, slots=True)
class Block:
    x0: float
    y0: float
    z0: float
    x1: float
    y1: float
    z1: float
    color: Color


@dataclass(frozen=True, slots=True)
class Round:
    """A cylinder along Z, or along X when ``lying``, with an optional dome on top."""

    x: float
    y: float
    z: float
    radius: float
    length: float
    color: Color
    lying: bool = False
    dome: bool = False


Solid = Block | Round


def _box(w: float, d: float, h: float, color: Color, z: float = 0.0, x: float = 0.0, y: float = 0.0) -> Block:
    return Block(x - w / 2, y - d / 2, z, x + w / 2, y + d / 2, z + h, color)


def _chip(w: float, d: float, h: float, color: Color) -> list[Solid]:
    end = w * 0.2
    return [
        _box(w - 2 * end, d, h * 0.96, color),
        _box(end, d, h, METAL, x=-(w - end) / 2),
        _box(end, d, h, METAL, x=(w - end) / 2),
    ]


def _pins(fp: FootprintDef, top: float, size: float = 0.5, below: float = 1.0) -> list[Solid]:
    """Straight leads through every plated hole."""
    return [
        _box(size, size, top + below + 1.6, METAL, -below - 1.6, p.x / 1e6, p.y / 1e6)
        for p in fp.pads
        if p.kind is PadKind.THROUGH
    ]


def _leads(fp: FootprintDef, half_x: float, half_y: float, height: float) -> list[Solid]:
    """Gull-wing leads from the body to the outer half of each pad."""
    result: list[Solid] = []
    for p in fp.pads:
        x, y, w, h = p.x / 1e6, p.y / 1e6, p.width / 1e6, p.height / 1e6
        if 45 < p.rotation % 180 < 135:
            w, h = h, w
        if w >= h:
            lead, outer = h * 0.65, abs(x) + w * 0.25
            a, b = sorted((math.copysign(half_x, x), math.copysign(outer, x)))
            result.append(Block(a, y - lead / 2, 0, b, y + lead / 2, 0.18, METAL))
            a, b = sorted((math.copysign(half_x, x), math.copysign(half_x + 0.2, x)))
            result.append(Block(a, y - lead / 2, 0, b, y + lead / 2, height, METAL))
        else:
            lead, outer = w * 0.65, abs(y) + h * 0.25
            a, b = sorted((math.copysign(half_y, y), math.copysign(outer, y)))
            result.append(Block(x - lead / 2, a, 0, x + lead / 2, b, 0.18, METAL))
            a, b = sorted((math.copysign(half_y, y), math.copysign(half_y + 0.2, y)))
            result.append(Block(x - lead / 2, a, 0, x + lead / 2, b, height, METAL))
    return result


#: length, width and height of chip parts by size
_CHIPS = {"0402": (1.0, 0.5), "0603": (1.6, 0.8), "0805": (2.0, 1.25), "1206": (3.2, 1.6)}


def _span(fp: FootprintDef) -> tuple[float, float, float, float]:
    """The drawn area of the footprint without its safety distance."""
    x0, y0, x1, y1 = (v / 1e6 for v in fp.courtyard)
    return x0 + 0.35, y0 + 0.35, x1 - 0.35, y1 - 0.35


def plain_name(name: str) -> str:
    """The name of a package without what an import adds to it: "C_0402 (KiCad) (2)" is a C_0402."""
    return re.sub(r"(?: \((?:(?:KiCad|Altium|Proteus)(?: \d+)?|\d+)\))+$", "", name)


#: Packages with two pads whose body is made of blocks, so that it can follow the pads.
_TWO_PADS = re.compile(r"(?:R|C|L|LED|Fuse)_(?:0402|0603|0805|1206)|D_SOD-123|D_SMA")


def _turned(fp: FootprintDef) -> tuple[int, int, int]:
    """Quarter turns and middle of a part with two pads. Other programs may draw it upright or off the centre."""
    a, b = fp.pads
    x, y = b.x - a.x, b.y - a.y
    quarter = (0 if x >= 0 else 2) if abs(x) >= abs(y) else (1 if y > 0 else 3)
    return quarter, (a.x + b.x) // 2, (a.y + b.y) // 2


def _quarter(x: float, y: float, turns: int) -> tuple[float, float]:
    for _ in range(turns % 4):
        x, y = -y, x
    return x, y


def _along_the_pads(fp: FootprintDef, turns: int, x: int, y: int) -> list[Solid] | None:
    """The body of the package lying flat, brought to where the pads are."""
    pads = []
    for p in fp.pads:
        px, py = _quarter(p.x - x, p.y - y, -turns)
        pads.append(replace(p, x=round(px), y=round(py), rotation=(p.rotation - 90 * turns) % 360))
    made = _make(replace(fp, pads=tuple(pads)))
    result: list[Solid] = []
    for s in made or ():
        assert isinstance(s, Block)
        a, b = _quarter(s.x0, s.y0, turns), _quarter(s.x1, s.y1, turns)
        (x0, x1), (y0, y1) = sorted((a[0], b[0])), sorted((a[1], b[1]))
        result.append(Block(x0 + x / 1e6, y0 + y / 1e6, s.z0, x1 + x / 1e6, y1 + y / 1e6, s.z1, s.color))
    return result if made is not None else None


def _make(fp: FootprintDef) -> list[Solid] | None:
    name = plain_name(fp.name)
    if len(fp.pads) == 2 and _TWO_PADS.fullmatch(name) and (place := _turned(fp)) != (0, 0, 0):
        return _along_the_pads(fp, *place)
    x0, y0, x1, y1 = _span(fp)
    if m := re.fullmatch(r"(R|C|L|LED|Fuse)_(0402|0603|0805|1206)", name):
        length, width = _CHIPS[m[2]]
        height, color = {
            "R": (0.5, BLACK),
            "C": (min(width, 1.2), TAN),
            "L": (min(width, 1.2), (0.3, 0.3, 0.32)),
            "LED": (0.7, WHITE),
            "Fuse": (0.6, WHITE),
        }[m[1]]
        return _chip(length, width, height, color)
    if m := re.fullmatch(r"(?:R_Axial|D_DO-35|D_DO-41)_P([\d.]+)", name):
        half = float(m[1]) / 2
        radius, length, color = {"R_A": (1.25, 6.3, TAN), "D_D": (0.95, 3.9, GLASS)}[name[:3]]
        if "DO-41" in name:
            radius, length, color = 1.35, 5.0, BLACK
        lead = Round(-half, 0, radius, 0.28, 2 * half, METAL, lying=True)
        body: list[Solid] = [Round(-length / 2, 0, radius, radius, length, color, lying=True), lead]
        if name.startswith("D_"):
            body.append(Round(-length / 2 + 0.5, 0, radius, radius * 1.02, 0.6, WHITE, lying=True))
        return body + _pins(fp, radius, 0.5)
    if name.startswith("C_Disc"):
        width = 4.6 if name.endswith("P2.50") else 6.6
        return [_box(width, 2.4, 5.5, TAN, 0.8), *_pins(fp, 1.0)]
    if m := re.fullmatch(r"CP_Radial_D([\d.]+)_P[\d.]+", name):
        r = float(m[1]) / 2
        return [Round(0, 0, 0.3, r, 11.0, (0.12, 0.16, 0.3)), Round(0, 0, 11.3, r * 0.85, 0.05, METAL), *_pins(fp, 0.4)]
    if m := re.fullmatch(r"LED_THT_D([\d.]+)", name):
        r = float(m[1]) / 2
        return [Round(0, 0, 1.0, r + 0.4, 1.0, RED), Round(0, 0, 2.0, r, 1.4 * r, RED, dome=True), *_pins(fp, 1.0)]
    if name.startswith("Crystal_HC49"):
        return [_box(11.0, 4.6, 3.5, METAL, 0.3), *_pins(fp, 0.4)]
    if name.startswith("Button_THT_6x6"):
        return [_box(6.0, 6.0, 3.5, BLACK, 0.1), Round(0, 0, 3.6, 1.7, 1.4, (0.25, 0.25, 0.27)), *_pins(fp, 0.5, 0.7)]
    if name == "D_SOD-123":
        return [_box(2.7, 1.6, 1.1, BLACK, 0.05), *_leads(fp, 1.35, 0.8, 0.5), _box(0.4, 1.6, 0.02, WHITE, 1.15, -0.9)]
    if name == "D_SMA":
        return [_box(4.3, 2.6, 2.1, BLACK, 0.1), *_leads(fp, 2.1, 1.3, 1.0), _box(0.6, 2.6, 0.02, WHITE, 2.2, -1.4)]
    if name.startswith("TerminalBlock"):
        solids: list[Solid] = [Block(x0 + 0.3, y0, 0, x1, y1, 10.0, GREEN)]
        for p in fp.pads:
            x = p.x / 1e6
            solids += [
                Round(x, -0.5, 10.0, 1.7, 0.05, METAL),
                Block(x - 1.6, y0 - 0.02, 1.2, x + 1.6, y0, 5.0, (0.08, 0.08, 0.08)),
            ]
        return solids + _pins(fp, 0.5, 0.9)
    if name.startswith("WireToBoard"):
        return [
            Block(x0 + 0.3, y0, 0, x1, y1, 2.0, WHITE),
            Block(x0 + 0.3, y1 - 0.8, 2.0, x1, y1, 7.0, WHITE),
            *_pins(fp, 7.0, 0.64),
        ]
    if name.startswith("PinHeader"):
        return [
            *(_box(2.5, 2.5, 2.5, BLACK, 0, p.x / 1e6, p.y / 1e6) for p in fp.pads),
            *(_box(0.64, 0.64, 11.5, GOLD, -3.0, p.x / 1e6, p.y / 1e6) for p in fp.pads),
        ]
    if m := re.fullmatch(r"DIP-(\d+)_W([\d.]+)", name):
        length, row = int(m[1]) / 2 * 2.54 - 0.4, float(m[2])
        width = row - 1.2
        solids = [
            _box(width, length, 3.4, BLACK, 0.5),
            Round(-width / 2 + 1.2, length / 2 - 1.2, 3.9, 0.5, 0.01, METAL),
        ]
        for p in fp.pads:
            x, y = p.x / 1e6, p.y / 1e6
            a, b = sorted((math.copysign(width / 2, x), x + math.copysign(0.15, x)))
            solids += [Block(a, y - 0.7, 1.9, b, y + 0.7, 2.2, METAL)]
        return solids + _pins(fp, 2.2, 0.5)
    if name.startswith("Display_7Segment"):
        bars = [(x, y, 5.6, 0.9) for x in (-3.4, 3.4) for y in (-3.4, 3.4)] + [(x, 0, 0.9, 5.2) for x in (-6.8, 0, 6.8)]
        lit = [_box(w, h, 0.02, RED, 8.0, x, y) for x, y, w, h in bars]
        return [_box(19.0, 12.6, 7.6, (0.16, 0.16, 0.18), 0.4), *lit, *_pins(fp, 0.4, 0.5)]
    if name.startswith("Bridge_DIP-4"):
        return [_box(6.2, 8.2, 3.2, BLACK, 0.5), *_pins(fp, 1.5, 0.5)]
    if name.startswith("Relay_SPDT"):
        return [_box(19.0, 15.0, 15.3, (0.1, 0.25, 0.6), 0.2), *_pins(fp, 0.2, 0.6)]
    if m := re.fullmatch(r"(SOIC|TSSOP|LQFP)-(\d+).*", name):
        count = int(m[2])
        pitch, width, height = {"SOIC": (1.27, 3.9, 1.6), "TSSOP": (0.65, 4.4, 1.05), "LQFP": (0.0, 7.0, 1.45)}[m[1]]
        length = {"SOIC": count / 2 * pitch - 0.2, "TSSOP": count / 2 * pitch + 0.45, "LQFP": 7.0}[m[1]]
        dot = Round(-width / 2 + 0.7, length / 2 - 0.7, height + 0.1, 0.25, 0.01, METAL)
        return [_box(width, length, height, BLACK, 0.1), dot, *_leads(fp, width / 2, length / 2, height * 0.5)]
    if name.startswith("SOT-23"):
        return [_box(1.4, 2.9, 1.0, BLACK, 0.08), *_leads(fp, 0.7, 1.45, 0.5)]
    if name == "SOT-223":
        return [_box(3.5, 6.5, 1.6, BLACK, 0.08), *_leads(fp, 1.75, 3.25, 0.8)]
    if name.startswith("TO-92"):
        return [Round(0, 0.5, 4.0, 2.3, 4.6, BLACK), *_pins(fp, 4.0, 0.45)]
    if name.startswith("TO-220"):
        solids = [Block(-5.0, 1.9, 4.0, 5.0, 3.2, 19.5, METAL), Block(-5.0, -1.4, 4.0, 5.0, 1.9, 13.0, BLACK)]
        return solids + _pins(fp, 4.0, 0.8)
    if all(p.kind is PadKind.HOLE for p in fp.pads):
        return []
    return None


_known: dict[str, tuple[FootprintDef, tuple[Solid, ...] | None]] = {}


def solids_for(fp: FootprintDef) -> tuple[Solid, ...] | None:
    """The body of a library package. None when there is no shape for it."""
    cached = _known.get(fp.name)
    if cached is None or cached[0] != fp:
        made = _make(fp)
        cached = _known[fp.name] = (fp, None if made is None else tuple(made))
    return cached[1]


def extent_of(solids: tuple[Solid, ...]) -> Extent | None:
    """The box around everything above the board."""
    boxes = list(_boxes(solids))
    if not boxes:
        return None
    low = [min(b[i] for b in boxes) for i in range(3)]
    high = [max(b[i] for b in boxes) for i in range(3, 6)]
    return (low[0], low[1], max(low[2], 0.0), high[0], high[1], high[2])


def _boxes(solids: tuple[Solid, ...]) -> Iterator[Extent]:
    for s in solids:
        if isinstance(s, Block):
            yield (s.x0, s.y0, s.z0, s.x1, s.y1, s.z1)
        elif s.lying:
            yield (s.x, s.y - s.radius, s.z - s.radius, s.x + s.length, s.y + s.radius, s.z + s.radius)
        else:
            top = s.z + s.length + (s.radius if s.dome else 0)
            yield (s.x - s.radius, s.y - s.radius, s.z, s.x + s.radius, s.y + s.radius, top)
