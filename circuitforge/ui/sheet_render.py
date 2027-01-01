"""Draws schematic objects with QPainter."""

from __future__ import annotations

from collections.abc import Collection, Iterable

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPen, QPolygonF

from ..core.geometry import BBox, Point, bbox_overlap
from ..core.model import BoardInfo
from ..core.netlist import Netlist
from ..core.schematic import (
    GRID,
    SHEETS,
    Junction,
    Label,
    NoConnect,
    PinDef,
    Schematic,
    SheetObject,
    Symbol,
    Wire,
    label_end,
    sheet_for,
)
from ..core.units import mm
from .render import View
from .theme import Palette

SHEET: BBox = (0, 0, *SHEETS[0])
MARGIN = mm(7)
TEXT = mm(1.5)  # height of references, values and labels
SMALL = mm(1.15)  # height of pin names and numbers
_FONT_PIXELS = 64  # text is laid out at this size and scaled, so that it does not jump while zooming
_VECTORS = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


def pin_direction(symbol: Symbol, pin: PinDef) -> tuple[int, int]:
    """From the connecting end of a placed pin towards the body."""
    dx, dy = _VECTORS[pin.angle]
    a, b = symbol.to_sheet((pin.x, pin.y)), symbol.to_sheet((pin.x + dx, pin.y + dy))
    return (b[0] - a[0], b[1] - a[1])


def sheet_links(design: Schematic, netlist: Netlist, page: str) -> list[tuple[Label, str]]:
    """The labels of a sheet whose nets go on elsewhere, each with the numbers of those sheets."""
    if len(design.sheets) == 1:
        return []
    number = {s.id: n for n, s in enumerate(design.sheets, 1)}
    found = []
    for net in netlist.nets:
        here = [x for x in net.labels if x.sheet == page]
        if here and not net.power and (others := net.sheets() - {page}):
            text = "→ " + ", ".join(str(n) for n in sorted(number[k] for k in others))
            found += [(label, text) for label in here]
    return found


class SheetRenderer:
    def __init__(self, palette: Palette) -> None:
        self.palette = palette

    def color(self, role: str) -> QColor:
        return QColor(self.palette.theme.sheet[role])

    def _pen(self, view: View, color: QColor, width: int, minimum: float = 1.0) -> QPen:
        size = max(minimum, view.pixels(width))
        return QPen(color, size, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)

    def text(
        self,
        p: QPainter,
        view: View,
        at: Point,
        text: str,
        height: int,
        color: QColor,
        align: str = "center",
        vertical: str = "middle",
        angle: int = 0,
    ) -> None:
        """Draw one line of text. ``align`` and ``vertical`` say which part of it lies at the point."""
        pixels = view.pixels(height)
        if not text or pixels < 3:
            return
        font = QFont(p.font())
        font.setPixelSize(_FONT_PIXELS)
        p.save()
        p.setFont(font)
        p.setPen(color)
        p.translate(view.to_screen(at))
        p.rotate(-angle)
        factor = pixels * 1.35 / _FONT_PIXELS
        p.scale(factor, factor)
        metrics = p.fontMetrics()
        width = metrics.horizontalAdvance(text)
        x = {"left": 0.0, "center": -width / 2, "right": -width}[align]
        cap = metrics.capHeight()
        y = {"above": 0.0, "middle": cap / 2, "below": cap}[vertical]
        p.drawText(QPointF(x, y), text)
        p.restore()

    # -- sheet ------------------------------------------------------------

    def draw_sheet(
        self,
        p: QPainter,
        view: View,
        info: BoardInfo,
        name: str,
        width: int,
        height: int,
        content: BBox | None = None,
        sheet: str = "",
        grid: bool = True,
    ) -> None:
        """Paper, grid, frame and title block. The paper is as large as ``content`` asks for.

        ``sheet`` names the sheet where there are several.
        """
        x0, y0, x1, y1 = (0, 0, *sheet_for(content[2], content[3])) if content else SHEET
        paper = QRectF(view.to_screen((x0, y1)), view.to_screen((x1, y0)))
        p.fillRect(paper, self.color("paper"))
        step = GRID * 2
        while view.pixels(step) < 9:
            step *= 5
        a, b, c, d = view.visible_box(width, height)
        a, b, c, d = max(a, x0), max(b, y0), min(c, x1), min(d, y1)
        if grid and a < c and b < d:
            p.setPen(QPen(self.palette.layer("grid"), 1.6))
            columns = range(-(-a // step), c // step + 1)
            rows = range(-(-b // step), d // step + 1)
            p.drawPoints(QPolygonF([view.to_screen((i * step, j * step)) for i in columns for j in rows]))
        frame = self.color("frame")
        p.setPen(self._pen(view, frame, mm(0.25)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        fx, fy, fr, ft = x0 + MARGIN, y0 + MARGIN, x1 - MARGIN, y1 - MARGIN
        p.drawRect(QRectF(view.to_screen((fx, ft)), view.to_screen((fr, fy))))
        left, row = fr - mm(90), mm(8)
        p.drawRect(QRectF(view.to_screen((left, fy + 2 * row)), view.to_screen((fr, fy))))
        p.drawLine(QLineF(view.to_screen((left, fy + row)), view.to_screen((fr, fy + row))))
        text, muted = self.color("text"), QColor(self.palette.theme.muted)
        # A long title gets smaller letters, so that it stays in its field.
        title = info.title or name
        font = QFont(p.font())
        font.setPixelSize(_FONT_PIXELS)
        wide = QFontMetricsF(font).horizontalAdvance(title) * 1.35 / _FONT_PIXELS
        size = min(mm(2.6), int(mm(84) / max(wide, 1)))
        self.text(p, view, (left + mm(3), fy + row * 3 // 2), title, size, text, "left")
        details = [f"Revision {info.revision}" if info.revision else "", info.author]
        self.text(p, view, (left + mm(3), fy + row // 2), "   ".join(d for d in details if d), TEXT, muted, "left")
        if sheet:
            self.text(p, view, (left, fy + 2 * row + mm(1.5)), sheet, mm(2.2), text, "left", "above")

    # -- objects ----------------------------------------------------------

    def draw_objects(
        self,
        p: QPainter,
        view: View,
        objects: Iterable[SheetObject],
        clip: BBox | None = None,
        color: QColor | None = None,
    ) -> None:
        """Draw objects; ``color`` replaces all colours, for highlighting."""
        symbols: list[Symbol] = []
        for obj in objects:
            if isinstance(obj, Wire):
                box = (*map(min, obj.start, obj.end), *map(max, obj.start, obj.end))
                if clip and not bbox_overlap(box, clip):  # type: ignore[arg-type]
                    continue
                p.setPen(self._pen(view, color or self.color("wire"), mm(0.25), 1.4))
                p.drawLine(QLineF(view.to_screen(obj.start), view.to_screen(obj.end)))
            elif isinstance(obj, Symbol):
                symbols.append(obj)
            elif isinstance(obj, Label):
                self._label(p, view, obj, color or self.color("label"))
            elif isinstance(obj, NoConnect):
                self.cross(p, view, obj.position, color or self.color("mark"))
            elif isinstance(obj, Junction):
                self.dot(p, view, obj.position, color or self.color("wire"))
        for symbol in symbols:
            self._symbol(p, view, symbol, color)

    def dot(self, p: QPainter, view: View, at: Point, color: QColor) -> None:
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(color)
        r = max(2.0, view.pixels(mm(0.5)))
        p.drawEllipse(view.to_screen(at), r, r)

    def cross(self, p: QPainter, view: View, at: Point, color: QColor) -> None:
        c, r = view.to_screen(at), max(3.0, view.pixels(mm(0.8)))
        p.setPen(self._pen(view, color, mm(0.25), 1.4))
        p.drawLine(QLineF(c.x() - r, c.y() - r, c.x() + r, c.y() + r))
        p.drawLine(QLineF(c.x() - r, c.y() + r, c.x() + r, c.y() - r))

    def open_end(self, p: QPainter, view: View, at: Point) -> None:
        """Shows that a pin is not connected yet."""
        r = max(2.0, view.pixels(mm(0.45)))
        p.setPen(self._pen(view, QColor(self.palette.theme.muted), mm(0.12)))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(view.to_screen(at), r, r)

    def _label(self, p: QPainter, view: View, label: Label, color: QColor) -> None:
        x, y = label.position
        gap = mm(0.45)
        upright = label.rotation in (90, 270)
        at = (x - gap, y) if upright else (x, y + gap)
        align = "left" if label.rotation in (0, 90) else "right"
        self.text(p, view, at, label.text, TEXT, color, align, "above", 90 if upright else 0)
        p.setPen(self._pen(view, color, mm(0.12), 1))
        p.drawLine(QLineF(view.to_screen(label.position), view.to_screen(label_end(label))))

    def link(self, p: QPainter, view: View, label: Label, text: str) -> None:
        """The sheets on which the net of a label goes on, at the far end of it."""
        gap = mm(0.8)
        dx, dy = _VECTORS[label.rotation]
        x, y = label_end(label)
        align = "left" if label.rotation in (0, 90) else "right"
        muted = QColor(self.palette.theme.muted)
        self.text(p, view, (x + dx * gap, y + dy * gap), text, SMALL, muted, align, "middle", 90 if dy else 0)

    def _symbol(self, p: QPainter, view: View, s: Symbol, tint: QColor | None) -> None:
        power = s.symbol.power
        body = tint or self.color("power" if power else "body")
        pin_color = tint or self.color("power" if power else "pin")
        p.setPen(self._pen(view, pin_color, mm(0.18)))
        for pin in s.symbol.pins:
            dx, dy = pin_direction(s, pin)
            x, y = s.pin_position(pin)
            if pin.length:
                end = (x + dx * pin.length, y + dy * pin.length)
                p.drawLine(QLineF(view.to_screen((x, y)), view.to_screen(end)))
        for shape in s.symbol.shapes:
            p.setPen(self._pen(view, body, mm(0.25), 1.2))
            points = [view.to_screen(s.to_sheet(q)) for q in shape.points]
            closed = len(points) > 3 and shape.points[0] == shape.points[-1]
            p.setBrush(body if shape.filled else self.color("fill") if closed else Qt.BrushStyle.NoBrush)
            if shape.radius:
                r = view.pixels(shape.radius)
                p.drawEllipse(points[0], r, r)
            elif closed or shape.filled:
                p.drawPolygon(QPolygonF(points))
            else:
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawPolyline(QPolygonF(points))
        if s.symbol.show_pins:
            self._pin_texts(p, view, s)
        self._captions(p, view, s, tint)

    def _pin_texts(self, p: QPainter, view: View, s: Symbol) -> None:
        name_color, number_color = self.color("name"), QColor(self.palette.theme.muted)
        named = s.symbol.names_shown
        seen: set[tuple[int, int]] = set()
        for pin in s.symbol.pins:
            if (pin.x, pin.y) in seen:
                continue  # supply pins on top of each other: the first one speaks for all
            seen.add((pin.x, pin.y))
            dx, dy = pin_direction(s, pin)
            x, y = s.pin_position(pin)
            middle = (x + dx * pin.length // 2, y + dy * pin.length // 2)
            gap = mm(0.35)
            if not pin.length and pin.name:
                pass  # a pin that its library hides has no line on which a number could stand
            elif dy:
                self.text(p, view, (middle[0] - gap, middle[1]), pin.number, SMALL, number_color, "center", "above", 90)
            else:
                self.text(p, view, (middle[0], middle[1] + gap), pin.number, SMALL, number_color, "center", "above")
            if named and pin.name:
                inner = pin.length + mm(0.8)
                at = (x + dx * inner, y + dy * inner)
                forward = dx > 0 or dy > 0
                self.text(
                    p, view, at, pin.name, SMALL, name_color, "left" if forward else "right", "middle", 90 if dy else 0
                )

    def _captions(self, p: QPainter, view: View, s: Symbol, tint: QColor | None) -> None:
        """Reference and value, on a side of the body without pins."""
        x0, y0, x1, y1 = s.body()
        gap = mm(1)
        directions = [pin_direction(s, pin) for pin in s.symbol.pins]
        if s.symbol.power:
            dx, dy = directions[0]
            color = tint or self.color("power")
            at = (x1 + gap if dx > 0 else x0 - gap if dx < 0 else (x0 + x1) // 2, y1 + gap if dy > 0 else y0 - gap)
            if dx:
                self.text(p, view, (at[0], (y0 + y1) // 2), s.value, TEXT, color, "left" if dx > 0 else "right")
            else:
                self.text(p, view, at, s.value, TEXT, color, "center", "above" if dy > 0 else "below")
            return
        text = tint or self.color("text")
        muted = tint or QColor(self.palette.theme.muted)
        upright = any(dy for _, dy in directions)
        left, right = any(dx > 0 for dx, _ in directions), any(dx < 0 for dx, _ in directions)
        if not upright:
            middle = (x0 + x1) // 2
            self.text(p, view, (middle, y1 + gap), s.ref, TEXT, text, "center", "above")
            self.text(p, view, (middle, y0 - gap), s.value, TEXT, muted, "center", "below")
        elif left and right:
            self.text(p, view, (x0, y1 + gap), s.ref, TEXT, text, "left", "above")
            self.text(p, view, (x0, y0 - gap), s.value, TEXT, muted, "left", "below")
        else:
            x, align = (x0 - gap, "right") if right else (x1 + gap, "left")
            middle = (y0 + y1) // 2
            if s.value:
                self.text(p, view, (x, middle + mm(0.5)), s.ref, TEXT, text, align, "above")
                self.text(p, view, (x, middle - mm(0.5)), s.value, TEXT, muted, align, "below")
            else:
                self.text(p, view, (x, middle), s.ref, TEXT, text, align)

    def draw_selection(self, p: QPainter, view: View, sch: Schematic, objects: Collection[SheetObject]) -> None:
        color = QColor(self.palette.theme.accent)
        fill = QColor(color)
        fill.setAlphaF(0.13)
        for obj in objects:
            box = sch.object_bbox(obj)
            if box is None:
                continue
            if isinstance(obj, Wire):
                p.setPen(self._pen(view, color, mm(0.45), 3))
                p.drawLine(QLineF(view.to_screen(obj.start), view.to_screen(obj.end)))
                continue
            x0, y0, x1, y1 = box
            pad = mm(0.8)
            if isinstance(obj, Label):
                y0, y1, x0, x1 = (y0, y1 + TEXT, x0, x1) if x1 > x0 else (y0, y1, x0 - TEXT, x1)
            p.setPen(QPen(color, 1.3))
            p.setBrush(fill)
            rect = QRectF(view.to_screen((x0 - pad, y1 + pad)), view.to_screen((x1 + pad, y0 - pad)))
            p.drawRoundedRect(rect, 3, 3)
