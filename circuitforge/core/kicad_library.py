"""Reads parts from the library files of KiCad: symbols (``.kicad_sym``) and footprints (``.kicad_mod``).

Websites of part makers and distributors offer the same two formats, so this
serves both the parts collection that comes with the program and files that a
user downloaded.

A KiCad symbol can have several units, such as the two amplifiers of an LM358.
CircuitForge has one drawing per part, so the units are put beside each other.
"""

from __future__ import annotations

import fnmatch
import math
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace

from .geometry import BBox, Point, bbox_of
from .kicad import Node, Stroke, pin_numbers, readable, stroke_of
from .kicad_board import FootprintReader
from .kicad_sheet import PIN_TYPES
from .model import FootprintDef, PadKind
from .output_settings import ModelRef
from .schematic import GRID, PinDef, PinType, SymbolDef, SymbolShape

#: Room between two units of a part.
_GAP = 4 * GRID
_WAYS = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


@dataclass(frozen=True, slots=True)
class LibrarySymbol:
    """A symbol, and what its library says about it."""

    symbol: SymbolDef
    keywords: str = ""
    datasheet: str = ""
    #: "Library:Name" of the footprint that belongs to it, if there is only one
    footprint: str = ""
    #: patterns of the footprints that fit
    filters: tuple[str, ...] = ()


@dataclass(slots=True)
class _Drawing:
    pins: list[PinDef]
    hidden: set[str]
    shapes: list[SymbolShape]

    def box(self) -> BBox:
        points = [(p.x, p.y) for p in self.pins]
        for s in self.shapes:
            points += [(x + d, y + d) for x, y in s.points for d in (-s.radius, s.radius)]
        return bbox_of(points or [(0, 0)])


def _own_properties(node: Node) -> dict[str, str]:
    return {p.text(): p.text(1) for p in node.all("property")}


def _lineage(name: str, known: Mapping[str, Node]) -> list[Node]:
    """A symbol and those that it builds on, itself first."""
    found: list[Node] = []
    seen: set[str] = set()
    while name in known and name not in seen:
        seen.add(name)
        found.append(known[name])
        name = known[name].value("extends")
    return found


def is_power(name: str, known: Mapping[str, Node]) -> bool:
    return any(node.get("power") or "power" in node.values for node in _lineage(name, known))


def read_symbol(name: str, known: Mapping[str, Node], category: str) -> LibrarySymbol | None:
    """One symbol of a library whose symbols are ``known`` by name. None when it has no pins."""
    line = _lineage(name, known)
    properties: dict[str, str] = {}
    for node in reversed(line):
        properties |= _own_properties(node)
    source = next((n for n in line if n.get("symbol")), None)
    if source is None:
        return None
    drawing = _arranged(_units(source))
    if not drawing.pins:
        return None
    pins = _on_grid(_without_copies(drawing))

    def hides(what: str) -> bool:
        child = source.get(what)
        return child is not None and (child.flag("hide") or "hide" in child.values)

    names, numbers = not hides("pin_names"), not hides("pin_numbers")
    called = readable(name)
    symbol = SymbolDef(
        called,
        category,
        readable(properties.get("Description") or properties.get("ki_description", "")),
        re.sub(r"[^A-Za-z]", "", properties.get("Reference", "")) or "U",
        tuple(pins),
        tuple(drawing.shapes),
        readable(properties.get("Value", "")) or called,
        show_pins=names or numbers,
        show_names=names,
    )
    sheet = properties.get("Datasheet", "").strip()
    return LibrarySymbol(
        symbol,
        " ".join(properties.get("ki_keywords", "").split()),
        sheet if re.match(r"https?://\S+$", sheet) else "",
        properties.get("Footprint", "").strip(),
        tuple(properties.get("ki_fp_filters", "").split()),
    )


def _units(source: Node) -> list[_Drawing]:
    """The drawing of every unit. What belongs to all units goes to the first."""
    bodies: dict[int, list[Node]] = {}
    for child in source.all("symbol"):
        match = re.search(r"_(\d+)_(\d+)$", child.text())
        if match and int(match[2]) in (0, 1):  # 2 is the other way to draw a gate
            bodies.setdefault(int(match[1]), []).append(child)
    common = bodies.pop(0, [])
    if not bodies:
        bodies = {1: []}
    found = []
    for index, unit in enumerate(sorted(bodies)):
        drawing = _Drawing([], set(), [])
        for body in [*common, *bodies[unit]]:
            for child in body.children:
                if child.name == "pin":
                    if index == 0 or body not in common:
                        _read_pin(child, drawing)
                elif stroke := stroke_of(child):
                    drawing.shapes.append(_shape(stroke))
        found.append(drawing)
    return found


def _shape(stroke: Stroke) -> SymbolShape:
    # The reader counts Y downwards, but symbols do not.
    return SymbolShape(tuple((x, -y) for x, y in stroke.points), stroke.radius, stroke.filled)


def _read_pin(node: Node, drawing: _Drawing) -> None:
    at = node.get("at") or Node()
    angle = round(at.number(2) / 90) % 4 * 90
    hidden, kind = node.flag("hide"), node.text()
    length = 0 if hidden else max(0, node.child_length("length"))
    for extra, number in enumerate(pin_numbers(node.value("number"))):
        if number in ("", "~"):
            continue
        if hidden or extra:
            drawing.hidden.add(number)
        name = readable(node.value("name"))
        type_ = PIN_TYPES.get(kind, PinType.UNSPECIFIED if kind == "unspecified" else PinType.PASSIVE)
        drawing.pins.append(PinDef(number, name, at.length(0), at.length(1), angle, length, type_))


def _arranged(units: list[_Drawing]) -> _Drawing:
    """The units in columns, about as wide as high."""
    if len(units) == 1:
        return units[0]
    boxes = [u.box() for u in units]
    sizes = [(b[2] - b[0] + _GAP, b[3] - b[1] + _GAP) for b in boxes]
    tallest = max(max(h for _, h in sizes), math.sqrt(sum(w * h for w, h in sizes)))
    whole = _Drawing([], set(), [])
    x = y = column = 0
    for unit, box, (width, height) in zip(units, boxes, sizes, strict=True):
        if y and y + height > tallest * 1.05:
            x, y, column = x + column, 0, 0
        dx, dy = _to_grid(x - box[0]), _to_grid(-y - box[3])
        whole.pins += [replace(p, x=p.x + dx, y=p.y + dy) for p in unit.pins]
        whole.hidden |= unit.hidden
        whole.shapes += [replace(s, points=tuple((a + dx, b + dy) for a, b in s.points)) for s in unit.shapes]
        y, column = y + height, max(column, width)
    x0, y0, x1, y1 = whole.box()
    dx, dy = -_to_grid((x0 + x1) // 2), -_to_grid((y0 + y1) // 2)
    whole.pins = [replace(p, x=p.x + dx, y=p.y + dy) for p in whole.pins]
    whole.shapes = [replace(s, points=tuple((a + dx, b + dy) for a, b in s.points)) for s in whole.shapes]
    return whole


def _to_grid(value: int) -> int:
    return round(value / (2 * GRID)) * 2 * GRID


def _without_copies(drawing: _Drawing) -> list[PinDef]:
    """Every pin number once. The visible pin of several at one place comes first."""
    found: dict[str, PinDef] = {}
    for pin in sorted(drawing.pins, key=lambda p: p.number in drawing.hidden):
        found.setdefault(pin.number, pin)
    return list(found.values())


def _on_grid(pins: list[PinDef]) -> list[PinDef]:
    """Wires reach only pins on the grid. The free end of others is moved there, with the line that leads to it."""
    taken = {(p.x, p.y) for p in pins if not p.x % GRID and not p.y % GRID}
    found = []
    for pin in pins:
        if pin.x % GRID or pin.y % GRID:
            dx, dy = _WAYS[pin.angle]
            nearest = (round(pin.x / GRID) * GRID, round(pin.y / GRID) * GRID)
            around = [(nearest[0] + a * GRID, nearest[1] + b * GRID) for a in range(-3, 4) for b in range(-3, 4)]
            free = [p for p in around if p not in taken] or [nearest]
            at: Point = min(free, key=lambda p: math.dist(p, (pin.x, pin.y)))
            taken.add(at)
            length = pin.length + (pin.x - at[0]) * dx + (pin.y - at[1]) * dy
            pin = replace(pin, x=at[0], y=at[1], length=max(0, length))
        found.append(pin)
    return found


# -- footprints -----------------------------------------------------------------------------


def read_footprint(root: Node, category: str, prefix: str = "U") -> tuple[FootprintDef, FootprintReader]:
    """A footprint, and the reader that knows what had to be simplified."""
    reader = FootprintReader(())
    made, _ = reader.read(root, prefix)
    text = " ".join(readable(root.value("descr")).split())
    if all(p.kind is PadKind.HOLE for p in made.pads):
        prefix = "H"
    return replace(made, category=category, description=text, prefix=prefix), reader


def model_of(root: Node) -> tuple[str, ModelRef] | None:
    """The name of the 3D model as the file has it, and how it is placed."""
    node = next((m for m in root.all("model") if not m.flag("hide")), None)
    if node is None or not node.text():
        return None
    return node.text(), placement(node)


def placement(node: Node) -> ModelRef:
    """How a model is moved, turned and scaled, without the file."""

    def three(name: str, default: float) -> tuple[float, float, float]:
        part = (node.get(name) or Node()).get("xyz") or Node()
        return (part.number(0, default), part.number(1, default), part.number(2, default))

    turn, scale = three("rotate", 0.0), three("scale", 1.0)
    size = scale[0] if len(set(scale)) == 1 and 0 < scale[0] < 1000 else 1.0
    return ModelRef("", three("offset", 0.0), (-turn[0] + 0.0, -turn[1] + 0.0, -turn[2] + 0.0), size)


# -- what fits together ---------------------------------------------------------------------


def suits(pattern: str, library: str, name: str) -> bool:
    """Whether a footprint filter of KiCad covers a footprint."""
    target = f"{library}:{name}" if ":" in pattern else name
    return fnmatch.fnmatchcase(target.casefold(), pattern.casefold().replace("[", "[[]"))


def every_pin_has_a_pad(pins: Iterable[str], pads: Iterable[str]) -> bool:
    return set(pins) <= set(pads)


__all__ = [
    "LibrarySymbol",
    "every_pin_has_a_pad",
    "is_power",
    "model_of",
    "placement",
    "read_footprint",
    "read_symbol",
    "suits",
]
