"""Starting points for own parts: common packages from their dimensions, and symbols from a list of pins."""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from .library import _box, _chip, _circle, _dual_row, _line, _make, _pad, _quad, _tht
from .model import FootprintDef, PadShape, natural_key
from .ops import OperationError
from .schematic import PinType, SymbolDef
from .symbols import block_symbol

MOST_PINS = 1000


@dataclass(frozen=True, slots=True)
class Dimension:
    key: str
    label: str
    default: float  # millimetres, or a count
    tip: str = ""
    count: bool = False


@dataclass(frozen=True, slots=True)
class Template:
    key: str
    title: str
    about: str
    dimensions: tuple[Dimension, ...]
    make: Callable[[Mapping[str, float]], FootprintDef]

    def build(self, values: Mapping[str, float]) -> FootprintDef:
        """The footprint, or OperationError with the reason why there is none."""
        for d in self.dimensions:
            value = values[d.key]
            if d.count and (value != int(value) or not 1 <= value <= MOST_PINS):
                raise OperationError(f"{d.label}: choose a whole number from 1 to {MOST_PINS}")
            if not d.count and not 0 <= value <= 500:
                raise OperationError(f"{d.label}: choose a length up to 500 mm")
            if not d.count and value == 0 and d.key not in _MAY_BE_ZERO:
                raise OperationError(f"{d.label} is missing")
        drill = values.get("drill", 0)
        if drill and drill >= min(values["pad_w"], values["pad_h"]):
            raise OperationError("The hole must be smaller than the pad")
        return self.make(values)


_MAY_BE_ZERO = {"drill", "ep_w", "ep_h"}
_PAD = (
    Dimension("pad_w", "Pad width (X)", 1.6),
    Dimension("pad_h", "Pad height (Y)", 1.6),
)
_DRILL = Dimension("drill", "Hole", 0, "Diameter of the holes. 0 for surface-mount pads")
_BODY = (Dimension("body_w", "Body width (X)", 5), Dimension("body_h", "Body height (Y)", 5))
_THERMAL = (
    Dimension(
        "ep_w", "Thermal pad width", 0, "The large pad below the body, with the number after the last pin. 0 for none"
    ),
    Dimension("ep_h", "Thermal pad height", 0),
)


def _with(dimensions: tuple[Dimension, ...], **defaults: float) -> tuple[Dimension, ...]:
    return tuple(replace(d, default=defaults.get(d.key, d.default)) for d in dimensions)


def _add_thermal(fp: FootprintDef, v: Mapping[str, float]) -> FootprintDef:
    if not v["ep_w"] or not v["ep_h"]:
        return fp
    number = len(fp.pads) + 1
    return replace(fp, pads=(*fp.pads, _pad(number, 0, 0, v["ep_w"], v["ep_h"], PadShape.RECT)))


def _two_pads(v: Mapping[str, float]) -> FootprintDef:
    if v["drill"]:
        half = v["pitch"] / 2
        pads = [
            _tht(1, -half, 0, v["pad_w"], v["drill"], square=True, height=v["pad_h"]),
            _tht(2, half, 0, v["pad_w"], v["drill"], height=v["pad_h"]),
        ]
        bx, by = v["body_w"] / 2, max(v["body_h"], v["pad_h"] + 0.5) / 2
        # The body is drawn around the pads, or as two lines between them.
        inside = bx > half + v["pad_w"] / 2 + 0.2
        silk = [_box(-bx, -by, bx, by)] if inside else [_line((-bx, by), (bx, by)), _line((-bx, -by), (bx, -by))]
        return _make("", "", "", "R", pads, silk, (-bx, -by, bx, by))
    return _chip("", "", "", "R", v["pitch"], (v["pad_w"], v["pad_h"]), (v["body_w"], v["body_h"]))


def _two_rows(v: Mapping[str, float]) -> FootprintDef:
    pins = int(v["pins"])
    if pins % 2 or pins < 4:
        raise OperationError("Two rows need an even number of pins, 4 or more")
    if v["row"] - v["pad_w"] < 0.8:
        raise OperationError("The rows are so close that the pads leave no room between them")
    fp = _dual_row("", "", pins, v["pitch"], v["row"], (v["pad_w"], v["pad_h"]), v["body_w"], v["drill"])
    return _add_thermal(fp, v)


def _four_sides(v: Mapping[str, float]) -> FootprintDef:
    pins = int(v["pins"])
    if pins % 4 or pins < 8:
        raise OperationError("Four sides need a number of pins that 4 divides, 8 or more")
    fp = _quad("", "", pins, v["pitch"], v["row"], (v["pad_w"], v["pad_h"]), v["body_w"])
    # The mark of pin 1 goes beside it. At the corner it would run into the outline of small bodies.
    edge, reach = (pins // 4 - 1) * v["pitch"] / 2, v["row"] / 2 + v["pad_w"] / 2
    half = v["body_w"] / 2
    fp = _make("", "", "", "U", fp.pads, [*fp.silk[:-1], _circle(-reach - 0.4, edge, 0.15)], (-half, -half, half, half))
    return _add_thermal(fp, v)


def _one_row(v: Mapping[str, float]) -> FootprintDef:
    pins, pitch = int(v["pins"]), v["pitch"]
    x0 = -(pins - 1) * pitch / 2
    w, h, drill = v["pad_w"], v["pad_h"], v["drill"]
    pads = [
        _tht(i + 1, x0 + i * pitch, 0, w, drill, square=i == 0, height=h)
        if drill
        else _pad(i + 1, x0 + i * pitch, 0, w, h, PadShape.ROUNDRECT)
        for i in range(pins)
    ]
    x = max(v["body_w"] / 2, w / 2 - x0 + 0.3)
    y = max(v["body_h"] / 2, h / 2 + 0.3)
    silk = [_box(-x, -y, x, y), _line((-x - 0.3, y - 1), (-x - 0.3, y + 0.3), (-x + 1, y + 0.3))]
    return _make("", "", "", "J", pads, silk, (-x, -y, x, y))


#: Letters of the rows of a ball grid. I, O, Q, S, X and Z are left out by convention.
_ROWS = "ABCDEFGHJKLMNPRTUVWY"


def row_name(index: int) -> str:
    size = len(_ROWS)
    return _ROWS[index] if index < size else _ROWS[index // size - 1] + _ROWS[index % size]


def _grid(v: Mapping[str, float]) -> FootprintDef:
    columns, rows, pitch = int(v["columns"]), int(v["rows"]), v["pitch"]
    if columns * rows > MOST_PINS or rows > 60:
        raise OperationError(f"The grid can have up to 60 rows and {MOST_PINS} balls")
    if v["ball"] >= pitch:
        raise OperationError("The pads must be smaller than their distance")
    x0, y0 = -(columns - 1) * pitch / 2, (rows - 1) * pitch / 2
    pads = [
        _pad(f"{row_name(r)}{c + 1}", x0 + c * pitch, y0 - r * pitch, v["ball"], v["ball"], PadShape.CIRCLE)
        for r in range(rows)
        for c in range(columns)
    ]
    x = max(v["body_w"] / 2, -x0 + v["ball"] / 2 + 0.3)
    y = max(v["body_h"] / 2, y0 + v["ball"] / 2 + 0.3)
    return _make("", "", "", "U", pads, [_box(-x, -y, x, y), _circle(-x - 0.4, y0, 0.15)], (-x, -y, x, y))


_PINS = Dimension("pins", "Number of pins", 8, count=True)
_PITCH = Dimension("pitch", "Pitch", 1.27, "Distance from the middle of one pad to the middle of the next")
_ROW = Dimension("row", "Distance of the rows", 4.95, "From the middle of the pads on one side to those on the other")

TEMPLATES: dict[str, Template] = {
    t.key: t
    for t in (
        Template(
            "two_rows",
            "Two rows",
            "SOIC, TSSOP, DFN, DIP and the like. Pin 1 is at the top left, counted against the clock.",
            (
                _PINS,
                _PITCH,
                _ROW,
                *_with(_PAD, pad_w=1.95, pad_h=0.6),
                _DRILL,
                replace(_BODY[0], default=3.9),
                *_THERMAL,
            ),
            _two_rows,
        ),
        Template(
            "four_sides",
            "Four sides",
            "QFN, QFP and the like. The pad size is that of the left side.",
            (
                replace(_PINS, default=32),
                replace(_PITCH, default=0.5),
                replace(_ROW, default=4.9),
                *_with(_PAD, pad_w=0.8, pad_h=0.3),
                replace(_BODY[0], default=5, label="Body size"),
                *_THERMAL,
            ),
            _four_sides,
        ),
        Template(
            "two_pads",
            "Two pads",
            "Resistors, capacitors, diodes, crystals and other parts with two connections.",
            (
                replace(_PITCH, default=1.9, tip="Distance from the middle of one pad to the middle of the other"),
                *_with(_PAD, pad_w=1.0, pad_h=1.4),
                _DRILL,
                *_with(_BODY, body_w=2.0, body_h=1.25),
            ),
            _two_pads,
        ),
        Template(
            "one_row",
            "One row",
            "Connectors, headers and modules with pins in line.",
            (
                replace(_PINS, default=4),
                replace(_PITCH, default=2.54),
                *_with(_PAD, pad_w=1.7, pad_h=1.7),
                replace(_DRILL, default=1.0),
                *_with(_BODY, body_w=10.2, body_h=2.6),
            ),
            _one_row,
        ),
        Template(
            "grid",
            "Ball grid",
            "BGA and other packages with pads in a grid, named A1, A2 and so on from the top left.",
            (
                Dimension("columns", "Columns", 8, count=True),
                Dimension("rows", "Rows", 8, count=True),
                replace(_PITCH, default=0.8),
                Dimension("ball", "Pad diameter", 0.4),
                *_with(_BODY, body_w=7, body_h=7),
            ),
            _grid,
        ),
    )
}


# -- symbols -------------------------------------------------------------------

_KINDS = {t.value: t for t in PinType} | {
    "in": PinType.INPUT,
    "out": PinType.OUTPUT,
    "io": PinType.BIDIRECTIONAL,
    "i/o": PinType.BIDIRECTIONAL,
    "power": PinType.POWER_IN,
    "nc": PinType.NOT_CONNECTED,
}


def read_pins(text: str) -> list[tuple[str, str, PinType | None]]:
    """Pins from lines such as ``1 VCC`` or ``3, OUT, output``. The type may be left out."""
    found: list[tuple[str, str, PinType | None]] = []
    seen: set[str] = set()
    for line in text.splitlines():
        if not line.strip():
            continue
        if re.search(r"[,;\t]", line):
            parts = [p.strip() for p in re.split(r"[,;\t]", line)]
        else:
            parts = line.split(None, 2)
        number, name = parts[0], parts[1] if len(parts) > 1 else ""
        kind = None
        if len(parts) > 2 and parts[2]:
            kind = _KINDS.get(parts[2].casefold())
            if kind is None:
                raise OperationError(f"Pin {number}: {parts[2]} is not a type of pin. Use {', '.join(PinType)}")
        if not number:
            raise OperationError(f"There is no pin number in “{line.strip()}”")
        if number in seen:
            raise OperationError(f"Pin {number} is there twice")
        seen.add(number)
        found.append((number, name, kind))
    if len(found) > MOST_PINS:
        raise OperationError(f"A symbol can have up to {MOST_PINS} pins")
    return found


def symbol_from_pins(pins: list[tuple[str, str, PinType | None]]) -> SymbolDef:
    """A rectangle with the pins sorted to its sides by what their names mean."""
    if not pins:
        raise OperationError("Write one pin on each line, such as 1 VCC")
    drawn = block_symbol("", [(n, name) for n, name, _ in pins])
    kinds = {n: kind for n, _, kind in pins if kind}
    return replace(
        drawn,
        description="",
        footprints=(),
        show_names=True,
        pins=tuple(replace(p, type=kinds.get(p.number, p.type)) for p in drawn.pins),
    )


def symbol_for(footprint: FootprintDef) -> SymbolDef:
    """A symbol with a pin for every pad of a footprint."""
    numbers = sorted(footprint.pad_numbers, key=natural_key)
    names = {p.number: p.name for p in footprint.pads if p.name}
    drawn = symbol_from_pins([(n, names.get(n, ""), None) for n in numbers if n])
    return replace(drawn, prefix=footprint.prefix, footprints=(footprint.name,))
