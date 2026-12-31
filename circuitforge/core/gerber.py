"""Writes manufacturing layers as Gerber X2 files and holes as Excellon files.

Follows the Gerber Layer Format Specification of Ucamco (RS-274X with X2
attributes). Coordinates are written with six decimals, which is exact in
millimetres.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime

from .. import APP_NAME, __version__
from .fabrication import Fab, Hole, Item, LayerArt
from .geometry import Point, Shape

NM_PER_UNIT = {"mm": 1_000_000, "in": 25_400_000}


@dataclass(frozen=True, slots=True)
class FileInfo:
    """What the header of every file says."""

    project: str
    revision: str
    created: datetime
    units: str = "mm"
    origin: Point = (0, 0)


def field_text(text: str) -> str:
    """Text for an attribute: characters with a meaning in the format are written as codes."""
    return "".join(c if " " <= c <= "~" and c not in "%*,\\" else f"\\u{ord(c):04X}" for c in text if ord(c) < 0x10000)


class _Writer:
    def __init__(self, info: FileInfo) -> None:
        self.info = info
        self.unit = NM_PER_UNIT[info.units]
        self.lines: list[str] = []
        self.macros: dict[str, str] = {}
        self.apertures: dict[tuple[str, str], int] = {}
        self.definitions: list[str] = []
        self.current: int | None = None
        self.attributes: dict[str, str] = {}

    # -- numbers ----------------------------------------------------------

    def size(self, nm: float) -> str:
        """A length inside an aperture definition."""
        text = f"{nm / self.unit:.6f}".rstrip("0").rstrip(".")
        return "0" if text == "-0" else text

    def at(self, p: Point) -> str:
        x, y = p[0] - self.info.origin[0], p[1] - self.info.origin[1]
        if self.unit != 1_000_000:
            x, y = round(x * 1_000_000 / self.unit), round(y * 1_000_000 / self.unit)
        return f"X{x}Y{y}"

    # -- apertures --------------------------------------------------------

    def aperture(self, shape: Shape, use: str) -> tuple[int, Point]:
        """The aperture that draws a shape in one flash, and where to put it."""
        xs, ys = [p[0] for p in shape.points], [p[1] for p in shape.points]
        x0, y0, x1, y1 = min(xs), min(ys), max(xs), max(ys)
        at = ((x0 + x1) // 2, (y0 + y1) // 2)
        r, n = shape.radius, len(shape.points)
        w, h = x1 - x0 + 2 * r, y1 - y0 + 2 * r
        corners = {(x0, y0), (x1, y0), (x1, y1), (x0, y1)}
        if n == 1 or (w == h == 2 * r):
            template = f"C,{self.size(2 * r)}"
        elif n == 4 and r == 0 and set(shape.points) == corners:
            template = f"R,{self.size(w)}X{self.size(h)}"
        elif n == 2 and (x0 == x1 or y0 == y1):
            template = f"O,{self.size(w)}X{self.size(h)}"
        else:
            template = self._macro(shape, at)
        return self._define(template, use), at

    def _macro(self, shape: Shape, at: Point) -> str:
        """An exact macro: the area between the corners, a thick line along each side and a circle on each corner."""
        points = [(p[0] - at[0], p[1] - at[1]) for p in shape.points]
        closed = [*points, points[0]]
        body = []
        if len(points) > 2:
            path = ",".join(f"{self.size(x)},{self.size(y)}" for x, y in closed)
            body.append(f"4,1,{len(points)},{path},0")
        if shape.radius:
            width = self.size(2 * shape.radius)
            sides = zip(closed, closed[1:], strict=False) if len(points) > 2 else [(points[0], points[-1])]
            for (ax, ay), (bx, by) in sides:
                body.append(f"20,1,{width},{self.size(ax)},{self.size(ay)},{self.size(bx)},{self.size(by)},0")
            body += [f"1,1,{width},{self.size(x)},{self.size(y)}" for x, y in points]
        text = "*\n".join(body)
        return self.macros.setdefault(text, f"PAD{len(self.macros) + 1}")

    def _define(self, template: str, use: str) -> int:
        key = (template, use)
        if key not in self.apertures:
            self.apertures[key] = code = 10 + len(self.apertures)
            if use:
                self.definitions.append(f"%TA.AperFunction,{use}*%")
            self.definitions.append(f"%ADD{code}{template}*%")
            if use:
                self.definitions.append("%TD.AperFunction*%")
        return self.apertures[key]

    def use(self, code: int) -> None:
        if code != self.current:
            self.current = code
            self.lines.append(f"D{code}*")

    # -- content ----------------------------------------------------------

    def attribute(self, name: str, value: str | None) -> None:
        """Set or clear an attribute of the objects that follow."""
        if self.attributes.get(name) == value:
            return
        if value is None:
            del self.attributes[name]
            self.lines.append(f"%TD.{name}*%")
        else:
            self.attributes[name] = value
            self.lines.append(f"%TO.{name},{value}*%")

    def describe(self, item: Item) -> None:
        self.attribute("P", ",".join(field_text(t) for t in item.pin if t) if item.pin else None)
        self.attribute("C", field_text(item.ref) if item.ref else None)
        self.attribute("N", field_text(item.net) if item.net else None)

    def region(self, rings: Iterable[Point]) -> None:
        points = list(rings)
        self.lines.append("G36*")
        self.lines.append(f"{self.at(points[0])}D02*")
        self.lines += [f"{self.at(p)}D01*" for p in [*points[1:], points[0]]]
        self.lines.append("G37*")

    def draw(self, item: Item) -> None:
        shape = item.shape
        if item.flash or len(set(shape.points)) == 1:
            code, at = self.aperture(shape, item.use)
            self.use(code)
            self.lines.append(f"{self.at(at)}D03*")
            return
        self.use(self._define(f"C,{self.size(2 * shape.radius)}", item.use))
        self.lines.append(f"{self.at(shape.points[0])}D02*")
        self.lines += [f"{self.at(p)}D01*" for p in shape.points[1:]]


def gerber(art: LayerArt, info: FileInfo) -> str:
    w = _Writer(info)
    dark = True

    def polarity(value: bool) -> None:
        nonlocal dark
        if value != dark:
            dark = value
            w.lines.append("%LPD*%" if value else "%LPC*%")

    for piece, net in art.areas:
        polarity(True)
        w.attribute("N", field_text(net) if net else None)
        w.region(piece.outer)
        if piece.holes:
            polarity(False)
            for hole in piece.holes:
                w.region(hole)
    polarity(True)
    for item in art.items:
        w.describe(item)
        w.draw(item)
    for name in list(w.attributes):
        w.attribute(name, None)
    if art.cleared:
        polarity(False)
        for shape in art.cleared:
            w.draw(Item(shape, flash=True))
        polarity(True)
    macros = [f"%AM{name}*\n{body}*%" for body, name in w.macros.items()]
    head = [
        f"%TF.GenerationSoftware,{field_text(APP_NAME)},{field_text(APP_NAME)},{__version__}*%",
        f"%TF.CreationDate,{info.created.isoformat(timespec='seconds')}*%",
        f"%TF.ProjectId,{field_text(info.project) or 'board'},{_project_id(info)},{field_text(info.revision) or '-'}*%",
        "%TF.SameCoordinates,Original*%",
        f"%TF.FileFunction,{art.function}*%",
        f"%TF.FilePolarity,{art.fab.polarity}*%",
        "%FSLAX46Y46*%" if info.units == "mm" else "%FSLAX36Y36*%",
        f"%MO{'MM' if info.units == 'mm' else 'IN'}*%",
        "%LPD*%",
        "G01*",
    ]
    return "\n".join([*head, *macros, *w.definitions, *w.lines, "M02*", ""])


def _project_id(info: FileInfo) -> uuid.UUID:
    return uuid.uuid5(uuid.NAMESPACE_OID, info.project)


def excellon(holes: list[Hole], info: FileInfo, kind: str, layers: int = 2) -> str:
    """``kind`` is "PTH", "NPTH" or "MixedPlating", and ``layers`` the number of copper layers."""
    unit, places = NM_PER_UNIT[info.units], 4 if info.units == "mm" else 5
    tools: dict[tuple[int, str, bool], list[Hole]] = {}
    for hole in holes:
        tools.setdefault((hole.diameter, hole.use, hole.plated), []).append(hole)
    plating = {
        "PTH": f"Plated,1,{layers},PTH",
        "NPTH": f"NonPlated,1,{layers},NPTH",
        "MixedPlating": f"MixedPlating,1,{layers}",
    }[kind]
    lines = [
        "M48",
        f"; {APP_NAME} {__version__}, {info.created.isoformat(timespec='seconds')}",
        f"; #@! TF.CreationDate,{info.created.isoformat(timespec='seconds')}",
        f"; #@! TF.GenerationSoftware,{field_text(APP_NAME)},{field_text(APP_NAME)},{__version__}",
        f"; #@! TF.FileFunction,{plating}",
        "FMAT,2",
        "METRIC" if info.units == "mm" else "INCH",
    ]
    kinds = [plated for _, _, plated in tools]
    for number, (diameter, use, plated) in enumerate(tools, 1):
        if number == 1 or kinds[number - 2] != plated:
            lines.append(f";TYPE={'PLATED' if plated else 'NON_PLATED'}")
        lines.append(f"; #@! TA.AperFunction,{'Plated,PTH' if plated else 'NonPlated,NPTH'},{use}")
        lines.append(f"T{number}C{diameter / unit:.{places}f}")
    lines += ["%", "G90", "G05"]
    for number, group in enumerate(tools.values(), 1):
        lines.append(f"T{number}")
        for hole in group:
            x, y = ((hole.position[i] - info.origin[i]) / unit for i in (0, 1))
            lines.append(f"X{x:.{places}f}Y{y:.{places}f}")
    lines += ["M30", ""]
    return "\n".join(lines)


def file_name(stem: str, fab: Fab, names: str) -> str:
    return f"{stem}.{fab.protel}" if names == "protel" else f"{stem}-{fab.file_name}.gbr"
