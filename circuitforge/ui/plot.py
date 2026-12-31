"""A plot of curves over time, frequency or a swept value.

Quantities with different units get panes of their own above each other, which
share the horizontal axis.
"""

from __future__ import annotations

import math
from array import array
from bisect import bisect_left, bisect_right
from collections.abc import Sequence
from dataclasses import dataclass, field

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPaintEvent, QPen, QPixmap, QPolygonF, QWheelEvent
from PySide6.QtWidgets import QSizePolicy, QWidget

from ..core.quantity import format_quantity
from ..sim.simulate import interpolate
from .theme import Palette

#: Colours for curves on a dark and on a light background. Their order keeps neighbours apart for colour-blind people.
CURVE_COLORS = {
    "dark": ("#338ced", "#e76624", "#00a888", "#d28e05", "#e24d8b", "#0aac23", "#9887ef", "#eb6263"),
    "light": ("#257de0", "#f47230", "#00b894", "#f2a600", "#ee7fac", "#008a17", "#6a4ce2", "#ec4647"),
}
LEFT, RIGHT, TOP, BOTTOM, BETWEEN = 66, 26, 20, 36, 24


@dataclass(slots=True)
class Line:
    name: str
    slot: int  # which colour
    x: array
    y: array


@dataclass(slots=True)
class Pane:
    title: str
    unit: str
    lines: list[Line] = field(default_factory=list)


def ticks(low: float, high: float, most: int) -> list[float]:
    """Round numbers between two values."""
    span = high - low
    if span <= 0 or not math.isfinite(span) or most < 1:
        return []
    rough = span / most
    base = 10 ** math.floor(math.log10(rough))
    step = next(m * base for m in (1, 2, 5, 10) if m * base >= rough * (1 - 1e-9))
    first = math.ceil(low / step - 1e-9)
    return [k * step for k in range(first, math.floor(high / step + 1e-9) + 1)]


def tick_texts(values: Sequence[float], unit: str) -> list[str]:
    """Labels with one prefix for the whole axis, so that they can be compared at a glance."""
    if unit in ("dB", "°"):
        return [f"{v:g}".replace("-", "−") for v in (round(v, 9) for v in values)]
    top = max((abs(v) for v in values), default=0)
    size = max(-5, min(3, math.floor(math.log10(top) / 3 + 1e-9))) if top else 0
    sign = {-5: "f", -4: "p", -3: "n", -2: "µ", -1: "m", 0: "", 1: "k", 2: "M", 3: "G"}[size]
    return [f"{round(v / 1000.0**size, 9):g} {sign}{unit}".replace("-", "−") for v in values]


def value_text(value: float, unit: str) -> str:
    return f"{value:.1f} {unit}" if unit in ("dB", "°") else format_quantity(value, unit, 4)


class Plot(QWidget):
    #: The horizontal value under the mouse, or None
    pointed = Signal(object)

    def __init__(self, palette: Palette) -> None:
        super().__init__()
        self.palette_ = palette
        self.panes: list[Pane] = []
        self.x_label, self.x_unit, self.log = "", "", False
        self.whole = (0.0, 1.0)
        self.view = (0.0, 1.0)
        self.empty_text = "Press Run to calculate the circuit"
        self.at: float | None = None
        self.marker: float | None = None
        self._drag: tuple[float, float] | None = None
        self._image: QPixmap | None = None
        self.setMouseTracking(True)
        self.setMinimumSize(300, 150)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.setAccessibleName("Simulation plot")
        self.setToolTip("")

    def show_panes(self, panes: list[Pane], x_label: str, x_unit: str, log: bool, keep_view: bool = False) -> None:
        self.panes = [p for p in panes if p.lines]
        ends = [e for p in self.panes for ln in p.lines if len(ln.x) for e in (ln.x[0], ln.x[-1])]
        whole = (min(ends), max(ends)) if ends else (0.0, 1.0)
        if whole[0] == whole[1]:
            whole = (whole[0] - 0.5, whole[1] + 0.5)
        keep_view = keep_view and whole == self.whole and log == self.log
        self.x_label, self.x_unit, self.log, self.whole = x_label, x_unit, log, whole
        if not keep_view:
            self.view, self.marker = whole, None
        self.redraw()

    def redraw(self) -> None:
        self._image = None
        self.update()

    def color(self, slot: int) -> QColor:
        colors = CURVE_COLORS[self.palette_.theme.name]
        return QColor(colors[slot % len(colors)])

    # -- places -----------------------------------------------------------

    def _areas(self) -> list[QRectF]:
        count = max(1, len(self.panes))
        height = (self.height() - TOP - BOTTOM - BETWEEN * (count - 1)) / count
        width = max(10, self.width() - LEFT - RIGHT)
        return [QRectF(LEFT, TOP + k * (height + BETWEEN), width, max(10.0, height)) for k in range(count)]

    def _to_x(self, value: float) -> float:
        a, b = self.view
        width = self.width() - LEFT - RIGHT
        if self.log:
            return LEFT + width * math.log(max(value, 1e-300) / a) / math.log(b / a)
        return LEFT + width * (value - a) / (b - a)

    def _from_x(self, x: float) -> float:
        a, b = self.view
        share = (x - LEFT) / max(1, self.width() - LEFT - RIGHT)
        return a * (b / a) ** share if self.log else a + (b - a) * share

    def _range(self, pane: Pane) -> tuple[float, float]:
        low, high = math.inf, -math.inf
        a, b = self.view
        for line in pane.lines:
            first, last = max(0, bisect_left(line.x, a) - 1), bisect_right(line.x, b) + 1
            if part := line.y[first:last]:
                low, high = min(low, min(part)), max(high, max(part))
        if not (math.isfinite(low) and math.isfinite(high)):
            return (-1.0, 1.0)
        least = {"dB": 2.0, "°": 10.0}.get(pane.unit, max(1e-12, 1e-3 * max(abs(low), abs(high))))
        if high - low < least:  # noise on a constant value should look constant
            middle = (low + high) / 2
            low, high = middle - least, middle + least
        room = 0.06 * (high - low)
        return low - room, high + room

    # -- mouse ------------------------------------------------------------

    def _zoom_to(self, a: float, b: float) -> None:
        low, high = self.whole
        a, b = max(low, min(a, b)), min(high, max(a, b))
        if b - a > 1e-9 * (high - low):
            self.view = (a, b)
            self.redraw()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.panes:
            self._drag = (event.position().x(), event.position().x())
        elif event.button() == Qt.MouseButton.RightButton:
            self.marker = None
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        x = event.position().x()
        inside = bool(self.panes) and LEFT <= x <= self.width() - RIGHT
        self.at = self._from_x(x) if inside else None
        if self._drag:
            self._drag = (self._drag[0], x)
        self.pointed.emit(self.at)
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.MouseButton.LeftButton or self._drag is None:
            return
        (a, _), self._drag = self._drag, None
        b = event.position().x()
        if abs(a - b) > 5:
            self._zoom_to(self._from_x(a), self._from_x(b))
        elif LEFT <= b <= self.width() - RIGHT:
            self.marker = self._from_x(b)
        self.update()

    def mouseDoubleClickEvent(self, _event: QMouseEvent) -> None:
        self.marker = None
        self.zoom_fit()

    def zoom_fit(self) -> None:
        self.view = self.whole
        self.redraw()

    def leaveEvent(self, _event) -> None:
        self.at = None
        self.pointed.emit(None)
        self.update()

    def wheelEvent(self, event: QWheelEvent) -> None:
        if not self.panes or not event.angleDelta().y():
            return
        factor = 0.8 if event.angleDelta().y() > 0 else 1.25
        x = event.position().x()
        left, right = LEFT, self.width() - RIGHT
        self._zoom_to(self._from_x(x - (x - left) * factor), self._from_x(x + (right - x) * factor))
        event.accept()

    # -- painting ---------------------------------------------------------

    def resizeEvent(self, _event) -> None:
        self._image = None

    def _paint_image(self) -> QPixmap:
        ratio = self.devicePixelRatioF()
        if self._image is not None and self._image.devicePixelRatio() == ratio:
            return self._image
        theme = self.palette_.theme
        image = QPixmap(self.size() * ratio)
        image.setDevicePixelRatio(ratio)
        image.fill(QColor(theme.field))
        p = QPainter(image)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        muted, grid = QColor(theme.muted), QColor(theme.grid)
        if not self.panes:
            p.setPen(muted)
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, self.empty_text)
        areas = self._areas()
        across, texts = self._x_ticks()
        for pane, area in zip(self.panes, areas, strict=False):
            low, high = self._range(pane)
            up = ticks(low, high, max(2, int(area.height() / 34)))

            def to_y(v: float, area=area, low=low, high=high) -> float:
                return area.bottom() - area.height() * (v - low) / (high - low)

            p.setPen(QPen(grid, 1))
            for v in across:
                p.drawLine(QPointF(self._to_x(v), area.top()), QPointF(self._to_x(v), area.bottom()))
            for v, text in zip(up, tick_texts(up, pane.unit), strict=True):
                p.setPen(QPen(muted if v == 0 else grid, 1))
                p.drawLine(QPointF(area.left(), to_y(v)), QPointF(area.right(), to_y(v)))
                p.setPen(muted)
                box = QRectF(0, to_y(v) - 9, LEFT - 6, 18)
                p.drawText(box, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)
            p.setPen(QColor(theme.text))
            p.drawText(QPointF(area.left(), area.top() - 7), pane.title)
            p.save()
            p.setClipRect(area.adjusted(0, -2, 0, 2))
            for line in pane.lines:
                p.setPen(
                    QPen(
                        self.color(line.slot),
                        2,
                        Qt.PenStyle.SolidLine,
                        Qt.PenCapStyle.RoundCap,
                        Qt.PenJoinStyle.RoundJoin,
                    )
                )
                p.drawPolyline(QPolygonF([QPointF(x, to_y(y)) for x, y in self._thinned(line)]))
            p.restore()
        if self.panes:
            p.setPen(muted)
            y = areas[-1].bottom() + 4
            for v, text in zip(across, texts, strict=True):
                p.drawText(QRectF(self._to_x(v) - 40, y, 80, 16), Qt.AlignmentFlag.AlignHCenter, text)
            p.drawText(QRectF(LEFT, y + 15, areas[-1].width(), 16), Qt.AlignmentFlag.AlignHCenter, self.x_label)
        p.end()
        self._image = image
        return image

    def _x_ticks(self) -> tuple[list[float], list[str]]:
        a, b = self.view
        width = self.width() - LEFT - RIGHT
        if self.log and b / a > 9:
            powers = range(math.ceil(math.log10(a) - 1e-9), math.floor(math.log10(b) + 1e-9) + 1)
            found = [10.0**k for k in powers]
            found = found[:: max(1, math.ceil(len(found) * 60 / max(60, width)))]
            return found, [format_quantity(v, self.x_unit) for v in found]
        found = ticks(a, b, max(2, int(width / 90)))
        return found, tick_texts(found, self.x_unit)

    def _thinned(self, line: Line) -> list[tuple[float, float]]:
        """At most the lowest and highest value for every column of pixels."""
        a, b = self.view
        first, last = max(0, bisect_left(line.x, a) - 1), min(len(line.x), bisect_right(line.x, b) + 1)
        if last - first <= 4 * self.width():
            return [(self._to_x(line.x[k]), line.y[k]) for k in range(first, last)]
        points = []
        start = first
        for column in range(LEFT, self.width() - RIGHT + 1):
            end = bisect_right(line.x, self._from_x(column + 1), start, last)
            if end > start:
                part = line.y[start:end]
                points += [(column, part[0]), (column, min(part)), (column, max(part)), (column, part[-1])]
                start = end
        return points

    def paintEvent(self, _event: QPaintEvent) -> None:
        p = QPainter(self)
        p.drawPixmap(0, 0, self._paint_image())
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        if not self.panes:
            return
        theme = self.palette_.theme
        top, bottom = TOP, self.height() - BOTTOM
        if self._drag and abs(self._drag[1] - self._drag[0]) > 5:
            shade = QColor(theme.accent)
            shade.setAlphaF(0.18)
            a, b = sorted(self._drag)
            p.fillRect(QRectF(a, top, b - a, bottom - top), shade)
        if self.marker is not None and self.view[0] <= self.marker <= self.view[1]:
            x = self._to_x(self.marker)
            p.setPen(QPen(QColor(theme.accent), 1, Qt.PenStyle.DashLine))
            p.drawLine(QPointF(x, top), QPointF(x, bottom))
        if self.at is None:
            return
        x = self._to_x(self.at)
        p.setPen(QPen(QColor(theme.muted), 1))
        p.drawLine(QPointF(x, top), QPointF(x, bottom))
        rows = self._readings()
        for pane, area in zip(self.panes, self._areas(), strict=False):
            low, high = self._range(pane)
            for line in pane.lines:
                y = area.bottom() - area.height() * (interpolate(line.x, line.y, self.at) - low) / (high - low)
                if area.top() - 2 <= y <= area.bottom() + 2:
                    p.setPen(QPen(QColor(theme.field), 2))
                    p.setBrush(self.color(line.slot))
                    p.drawEllipse(QPointF(x, y), 5, 5)
        self._paint_box(p, x, rows)

    def _readings(self) -> list[tuple[int | None, str, str]]:
        assert self.at is not None
        rows: list[tuple[int | None, str, str]] = [(None, self.x_label, format_quantity(self.at, self.x_unit, 4))]
        if self.marker is not None and self.at != self.marker:
            gap = abs(self.at - self.marker)
            text = format_quantity(gap, self.x_unit, 4)
            if self.x_unit == "s":
                text += f" ({format_quantity(1 / gap, 'Hz', 4)})"
            rows.append((None, "From the marker", text))
        for pane in self.panes:
            for line in pane.lines:
                name = f"{line.name} phase" if pane.unit == "°" else line.name
                rows.append((line.slot, name, value_text(interpolate(line.x, line.y, self.at), pane.unit)))
        return rows

    def _paint_box(self, p: QPainter, x: float, rows: list[tuple[int | None, str, str]]) -> None:
        theme, metrics = self.palette_.theme, p.fontMetrics()
        names = max(metrics.horizontalAdvance(r[1]) for r in rows)
        width = names + max(metrics.horizontalAdvance(r[2]) for r in rows) + 46
        step = metrics.height() + 2
        box = QRectF(x + 12, TOP + 6, width, step * len(rows) + 10)
        if box.right() > self.width() - 4:
            box.moveRight(x - 12)
        box.moveLeft(max(2.0, box.left()))
        p.setPen(QPen(QColor(theme.border), 1))
        p.setBrush(QColor(theme.panel))
        p.drawRoundedRect(box, 5, 5)
        for k, (slot, name, value) in enumerate(rows):
            y = box.top() + 5 + k * step
            if slot is not None:
                p.setPen(QPen(self.color(slot), 3))
                p.drawLine(QPointF(box.left() + 8, y + step / 2), QPointF(box.left() + 18, y + step / 2))
            p.setPen(QColor(theme.muted))
            p.drawText(QRectF(box.left() + 24, y, names + 4, step), Qt.AlignmentFlag.AlignVCenter, name)
            p.setPen(QColor(theme.text))
            right = QRectF(box.left(), y, box.width() - 8, step)
            p.drawText(right, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignRight, value)
