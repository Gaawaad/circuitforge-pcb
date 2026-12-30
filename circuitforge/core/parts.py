"""Parts list (BOM) and placement file."""

from __future__ import annotations

import csv
import io
from dataclasses import dataclass, field

from .fabrication import origin
from .geometry import Point, bbox_of
from .model import Board, Component, Layer, PadKind, natural_key
from .schematic import Schematic, Symbol


@dataclass(slots=True)
class PartLine:
    """Parts that are bought as one item."""

    value: str
    footprint: str
    refs: list[str] = field(default_factory=list)
    properties: dict[str, str] = field(default_factory=dict)
    through_hole: bool = False

    @property
    def missing(self) -> list[str]:
        """What someone who buys the part still has to find out."""
        found = [] if self.value else ["value"]
        if not any(k.casefold() in _PART_NUMBER for k, v in self.properties.items() if v):
            found.append("part number")
        return found


_PART_NUMBER = {"mpn", "manufacturer part number", "part number", "part no", "part no.", "order number"}


def is_part(comp: Component) -> bool:
    """Mounting holes are drilled, not bought."""
    return any(p.kind is not PadKind.HOLE for p in comp.footprint.pads)


def parts_list(board: Board, schematic: Schematic | None = None) -> list[PartLine]:
    lines: dict[tuple, PartLine] = {}
    for comp in sorted(board.components, key=lambda c: natural_key(c.ref)):
        if not is_part(comp):
            continue
        symbol = schematic.objects.get(comp.symbol or "") if schematic else None
        properties = dict(symbol.properties) if isinstance(symbol, Symbol) else {}
        key = (comp.value, comp.footprint.name, tuple(sorted(properties.items())))
        if key not in lines:
            through = any(p.kind is PadKind.THROUGH for p in comp.footprint.pads)
            lines[key] = PartLine(comp.value, comp.footprint.name, [], properties, through)
        lines[key].refs.append(comp.ref)
    return list(lines.values())


def _table(rows: list[list[str]]) -> str:
    out = io.StringIO()
    # A leading = or @ would make a spreadsheet run the text as a formula.
    safe = [[f"'{c}" if c[:1] in ("=", "@") else c for c in row] for row in rows]
    csv.writer(out, lineterminator="\r\n").writerows(safe)
    return "\ufeff" + out.getvalue()  # the mark makes Excel read it as UTF-8


def bom_csv(board: Board, schematic: Schematic | None = None) -> str:
    lines = parts_list(board, schematic)
    names = list(dict.fromkeys(name for line in lines for name in line.properties))
    rows = [["Item", "Quantity", "References", "Value", "Footprint", "Mounting", *names, "Still unknown"]]
    for number, line in enumerate(lines, 1):
        rows.append(
            [
                str(number),
                str(len(line.refs)),
                ", ".join(line.refs),
                line.value,
                line.footprint,
                "Through-hole" if line.through_hole else "Surface mount",
                *(line.properties.get(n, "") for n in names),
                ", ".join(line.missing),
            ]
        )
    return _table(rows)


def part_centre(comp: Component) -> Point:
    """Where a machine picks the part up: the middle of its pads."""
    pads = [p for p in comp.footprint.pads if p.kind is not PadKind.HOLE]
    x0, y0, x1, y1 = bbox_of(
        [(p.x + sx * p.width // 2, p.y + sy * p.height // 2) for p in pads for sx in (-1, 1) for sy in (-1, 1)]
    )
    return comp.to_board(((x0 + x1) // 2, (y0 + y1) // 2))


def placement_angle(board: Board, comp: Component) -> float:
    """Counter-clockwise turn in degrees, with the correction for the footprint."""
    export = board.output.export
    offset = dict(export.angle_offsets).get(comp.footprint.name, 0.0)
    if comp.side is Layer.TOP:
        angle = comp.rotation + offset
    elif export.bottom_angle == "from_bottom":
        # Looking at the bottom, turning goes the other way around.
        angle = offset - comp.rotation
    else:
        angle = comp.rotation - offset
    return round(angle % 360, 3) % 360


def placed_parts(board: Board) -> list[Component]:
    export = board.output.export
    return [
        c
        for c in sorted(board.components, key=lambda c: natural_key(c.ref))
        if is_part(c) and (export.place_through_hole or not any(p.kind is PadKind.THROUGH for p in c.footprint.pads))
    ]


def placement_csv(board: Board) -> str:
    metric = board.output.export.units == "mm"
    unit, suffix = (1_000_000, "mm") if metric else (25_400_000, "in")
    ox, oy = origin(board)
    rows = [["Designator", "Value", "Footprint", f"Mid X ({suffix})", f"Mid Y ({suffix})", "Rotation", "Layer"]]
    for comp in placed_parts(board):
        x, y = part_centre(comp)
        rows.append(
            [
                comp.ref,
                comp.value,
                comp.footprint.name,
                f"{(x - ox) / unit:.{4 if metric else 5}f}",
                f"{(y - oy) / unit:.{4 if metric else 5}f}",
                f"{placement_angle(board, comp):g}",
                "Top" if comp.side is Layer.TOP else "Bottom",
            ]
        )
    return _table(rows)
