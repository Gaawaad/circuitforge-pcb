"""Draws board objects with QPainter. Holds no design state of its own."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFont, QPainter, QPainterPath, QPainterPathStroker, QPen, QPolygonF, QTransform

from ..core.geometry import BBox, Point, Shape, bbox_of, bbox_overlap, bbox_union
from ..core.model import (
    SILK_WIDTH,
    Board,
    BoardObject,
    Component,
    LabelPlace,
    Layer,
    Outline,
    Pad,
    PadKind,
    Trace,
    Via,
    Zone,
    place_label,
    place_pads,
)
from ..core.zones import Piece, ZoneFill
from .theme import Palette

NM = 1e-6  # nanometres to the millimetres used while painting


class View:
    """Maps board coordinates (nm, Y up) to widget pixels (Y down)."""

    MIN_SCALE, MAX_SCALE = 0.05, 20_000.0  # pixels per mm

    def __init__(self) -> None:
        self.scale = 10.0
        self.x = 0.0
        self.y = 0.0

    def to_screen(self, p: tuple[float, float]) -> QPointF:
        return QPointF(p[0] * NM * self.scale + self.x, -p[1] * NM * self.scale + self.y)

    def to_board(self, q: QPointF) -> Point:
        return (round((q.x() - self.x) / self.scale / NM), round(-(q.y() - self.y) / self.scale / NM))

    def pixels(self, nm: float) -> float:
        return nm * NM * self.scale

    def nm(self, pixels: float) -> float:
        return pixels / self.scale / NM

    def transform(self) -> QTransform:
        return QTransform(self.scale, 0, 0, -self.scale, self.x, self.y)

    def zoom_at(self, q: QPointF, factor: float) -> None:
        new = max(self.MIN_SCALE, min(self.MAX_SCALE, self.scale * factor))
        factor = new / self.scale
        self.x = q.x() - (q.x() - self.x) * factor
        self.y = q.y() - (q.y() - self.y) * factor
        self.scale = new

    def fit(self, box: BBox, width: float, height: float, margin: float = 40) -> None:
        w, h = max(box[2] - box[0], 1_000_000) * NM, max(box[3] - box[1], 1_000_000) * NM
        self.scale = max(
            self.MIN_SCALE, min(self.MAX_SCALE, max(width - 2 * margin, 20) / w, max(height - 2 * margin, 20) / h)
        )
        self.x = width / 2 - (box[0] + box[2]) / 2 * NM * self.scale
        self.y = height / 2 + (box[1] + box[3]) / 2 * NM * self.scale

    def visible_box(self, width: float, height: float) -> BBox:
        a, b = self.to_board(QPointF(0, height)), self.to_board(QPointF(width, 0))
        return (a[0], a[1], b[0], b[1])

    def key(self) -> tuple[float, float, float]:
        return (self.scale, self.x, self.y)


def qpoint(p: Point) -> QPointF:
    return QPointF(p[0] * NM, p[1] * NM)


def polygon(points: Iterable[Point]) -> QPolygonF:
    return QPolygonF([qpoint(p) for p in points])


def shape_path(shape: Shape) -> QPainterPath:
    """Outline of a swept shape, in mm."""
    path = QPainterPath()
    r = shape.radius * NM
    if len(shape.points) == 1:
        path.addEllipse(qpoint(shape.points[0]), r, r)
        return path
    path.addPolygon(polygon(shape.points))
    if len(shape.points) > 2:
        path.closeSubpath()
    if r <= 0:
        return path
    stroker = QPainterPathStroker()
    stroker.setWidth(2 * r)
    stroker.setCapStyle(Qt.PenCapStyle.RoundCap)
    stroker.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
    stroker.setCurveThreshold(0.02)
    outline = stroker.createStroke(path)
    return outline.united(path).simplified() if len(shape.points) > 2 else outline.simplified()


def piece_path(piece: Piece) -> QPainterPath:
    path = QPainterPath()
    for ring in piece.rings():
        path.addPolygon(polygon(ring))
        path.closeSubpath()
    return path


def strokes_path(strokes: Iterable[Shape]) -> QPainterPath:
    path = QPainterPath()
    for s in strokes:
        path.moveTo(qpoint(s.points[0]))
        path.lineTo(qpoint(s.points[-1]))
    return path


@dataclass(slots=True)
class _PartGraphics:
    source: Component
    pads: list[tuple[Pad, QPainterPath]]
    silk: QPainterPath
    label: QPainterPath
    courtyard: QPolygonF
    box: BBox


class Renderer:
    def __init__(self, palette: Palette) -> None:
        self.palette = palette
        self._parts: dict[str, _PartGraphics] = {}
        self._fills: dict[str, tuple[ZoneFill, QPainterPath]] = {}

    def part(self, comp: Component) -> _PartGraphics:
        cached = self._parts.get(comp.id)
        if cached and cached.source is comp:
            return cached
        silk = QPainterPath()
        for s in comp.footprint.silk:
            if s.radius:
                silk.addEllipse(qpoint(comp.to_board(s.points[0])), s.radius * NM, s.radius * NM)
            else:
                silk.addPolygon(polygon(comp.to_board(p) for p in s.points))
        pads = [(p, shape_path(p.shape)) for p in place_pads(comp)]
        yard = comp.courtyard()
        outer = bbox_union([p.shape.bbox for p, _ in pads] + [bbox_of(yard)]) or bbox_of(yard)
        label = strokes_path(place_label(comp, outer))
        graphics = _PartGraphics(comp, pads, silk, label, polygon(yard), bbox_of(yard))
        self._parts[comp.id] = graphics
        return graphics

    def forget_missing(self, board: Board) -> None:
        for key in [k for k in self._parts if k not in board.objects]:
            del self._parts[key]
        self._fills = {k: v for k, v in self._fills.items() if k in board.objects}

    def _fill_path(self, fill: ZoneFill) -> QPainterPath:
        cached = self._fills.get(fill.zone.id)
        if cached and cached[0] is fill:
            return cached[1]
        path = QPainterPath()
        for piece in fill.pieces:
            path.addPath(piece_path(piece))
        self._fills[fill.zone.id] = (fill, path)
        return path

    # -- painting ---------------------------------------------------------

    def draw_board_area(self, p: QPainter, view: View, outline: Outline | None) -> None:
        if outline:
            p.save()
            p.setTransform(view.transform(), True)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self.palette.theme.board))
            p.drawPolygon(polygon(outline.points))
            p.restore()

    def draw_grid(self, p: QPainter, view: View, grid: int, width: int, height: int) -> int:
        """Draw grid lines, thinning them out when zoomed out. Returns the step."""
        step = grid
        while view.pixels(step) < 9:
            step *= 10 if step == grid and view.pixels(step * 5) < 9 else 5
        x0, y0, x1, y1 = view.visible_box(width, height)
        color = self.palette.layer("grid")
        minor, major = [], []
        for i in range(x0 // step, x1 // step + 1):
            x = view.to_screen((i * step, 0)).x()
            (major if i % 10 == 0 else minor).append(QLineF(x, 0, x, height))
        for i in range(y0 // step, y1 // step + 1):
            y = view.to_screen((0, i * step)).y()
            (major if i % 10 == 0 else minor).append(QLineF(0, y, width, y))
        p.save()
        p.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        faint = QColor(color)
        faint.setAlphaF(0.5)
        p.setPen(QPen(faint, 1))
        p.drawLines(minor)
        p.setPen(QPen(color, 1))
        p.drawLines(major)
        origin = view.to_screen((0, 0))
        p.setPen(QPen(QColor(self.palette.theme.muted), 1))
        p.drawLines(
            [
                QLineF(origin.x() - 8, origin.y(), origin.x() + 8, origin.y()),
                QLineF(origin.x(), origin.y() - 8, origin.x(), origin.y() + 8),
            ]
        )
        p.restore()
        return step

    def draw_objects(
        self,
        p: QPainter,
        view: View,
        objects: Iterable[BoardObject],
        visible: dict[str, bool],
        active: Layer,
        clip: BBox,
        highlight: str | None = None,
        net_names: dict[str, str] | None = None,
        fills: dict[str, ZoneFill] | None = None,
    ) -> None:
        """Draw objects in layer order: far copper, active copper, holes, silkscreen, outline."""
        parts, traces, vias, outline = [], [], [], None
        zones: list[Zone] = []
        for obj in objects:
            if isinstance(obj, Component):
                g = self.part(obj)
                if bbox_overlap(g.box, clip):
                    parts.append(g)
            elif isinstance(obj, Trace):
                r = obj.width
                box = (
                    min(obj.start[0], obj.end[0]) - r,
                    min(obj.start[1], obj.end[1]) - r,
                    max(obj.start[0], obj.end[0]) + r,
                    max(obj.start[1], obj.end[1]) + r,
                )
                if bbox_overlap(box, clip):
                    traces.append(obj)
            elif isinstance(obj, Via):
                x, y, r = *obj.position, obj.diameter
                if bbox_overlap((x - r, y - r, x + r, y + r), clip):
                    vias.append(obj)
            elif isinstance(obj, Zone):
                if visible["zones"]:
                    zones.append(obj)
            elif isinstance(obj, Outline):
                outline = obj

        def tint(color: QColor, net: str | None) -> QColor:
            if highlight is None:
                return color
            result = QColor(color)
            if net == highlight:
                return result.lighter(135)
            result.setAlphaF(0.25)
            return result

        p.save()
        p.setTransform(view.transform(), True)
        for layer in (active.other, active):
            if not visible[layer.value]:
                continue
            base = self.palette.layer(layer.value)
            base.setAlphaF(0.92 if layer is active else 0.7)
            for zone in zones:
                if zone.layer is layer and fills and zone.id in fills:
                    copper = QColor(base)
                    copper.setAlphaF(0.42 if layer is active else 0.3)
                    p.fillPath(self._fill_path(fills[zone.id]), tint(copper, zone.net))
            groups: dict[tuple[int, bool], list[QLineF]] = {}
            for t in traces:
                if t.layer is layer:
                    groups.setdefault((t.width, t.net == highlight), []).append(QLineF(qpoint(t.start), qpoint(t.end)))
            for (width, lit), lines in groups.items():
                pen = QPen(tint(base, highlight if lit else "?"), width * NM)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.drawLines(lines)
            p.setPen(Qt.PenStyle.NoPen)
            for g in parts:
                for pad, path in g.pads:
                    if pad.kind is PadKind.SMD and layer in pad.layers:
                        p.fillPath(path, tint(base, pad.net))
        if visible["top"] or visible["bottom"]:
            plated = self.palette.layer("through")
            for g in parts:
                for pad, path in g.pads:
                    if pad.kind is PadKind.THROUGH:
                        p.fillPath(path, tint(plated, pad.net))
            p.setPen(Qt.PenStyle.NoPen)
            for v in vias:
                p.setBrush(tint(plated, v.net))
                r = v.diameter / 2 * NM
                p.drawEllipse(qpoint(v.position), r, r)
        hole = QColor(self.palette.theme.canvas)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(hole)
        for g in parts:
            for pad, _ in g.pads:
                if pad.drill and pad.kind is PadKind.THROUGH:
                    p.drawEllipse(qpoint(pad.center), pad.drill / 2 * NM, pad.drill / 2 * NM)
        for v in vias:
            p.drawEllipse(qpoint(v.position), v.drill / 2 * NM, v.drill / 2 * NM)
        p.setPen(self._cosmetic(self.palette.layer("outline"), 1.2))
        for g in parts:
            for pad, _ in g.pads:
                if pad.kind is PadKind.HOLE:
                    p.drawEllipse(qpoint(pad.center), pad.drill / 2 * NM, pad.drill / 2 * NM)

        p.setBrush(Qt.BrushStyle.NoBrush)
        if visible["courtyard"]:
            p.setPen(self._cosmetic(self.palette.layer("courtyard"), 1))
            for g in parts:
                p.drawPolygon(g.courtyard)
        for side, key in ((Layer.BOTTOM, "silk_bottom"), (Layer.TOP, "silk_top")):
            if visible[key]:
                pen = QPen(tint(self.palette.layer(key), None), SILK_WIDTH * NM)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                for g in parts:
                    if g.source.side is side:
                        p.drawPath(g.silk)
                        p.drawPath(g.label)
        for zone in zones:
            if visible[zone.layer.value]:
                line = tint(self.palette.layer("zones"), zone.net)
                p.setPen(self._cosmetic(line, 1.4, Qt.PenStyle.DashLine))
                p.drawPolygon(polygon(zone.points))
        if outline and visible["outline"]:
            p.setPen(self._cosmetic(self.palette.layer("outline"), 2))
            p.drawPolygon(polygon(outline.points))
        p.restore()

        if visible["text"]:
            self._draw_values(p, view, parts)
        if net_names is not None:
            self._draw_pad_labels(p, view, parts, net_names, visible)

    @staticmethod
    def _cosmetic(color: QColor, width: float, style: Qt.PenStyle = Qt.PenStyle.SolidLine) -> QPen:
        pen = QPen(color, width, style)
        pen.setCosmetic(True)
        return pen

    def _draw_values(self, p: QPainter, view: View, parts: list[_PartGraphics]) -> None:
        size = min(view.pixels(1_100_000), 40)
        if size < 6:
            return
        p.save()
        font = QFont(p.font())
        font.setPixelSize(int(size))
        p.setFont(font)
        color = self.palette.layer("text")
        faded = QColor(color)
        faded.setAlphaF(0.6)
        p.setPen(faded)
        for g in parts:
            if not g.source.value or not any(pad.kind is not PadKind.HOLE for pad, _ in g.pads):
                continue
            x0, y0, x1, y1 = g.box
            # On the side where the reference is not.
            above = g.source.label is LabelPlace.BELOW
            at = view.to_screen(((x0 + x1) / 2, y1 if above else y0))
            side = Qt.AlignmentFlag.AlignBottom if above else Qt.AlignmentFlag.AlignTop
            box = QRectF(at.x() - 200, at.y() - (size * 1.3 if above else 0), 400, size * 1.3)
            p.drawText(box, Qt.AlignmentFlag.AlignHCenter | side, g.source.value)
        p.restore()

    def _draw_pad_labels(
        self, p: QPainter, view: View, parts: list[_PartGraphics], names: dict[str, str], visible: dict[str, bool]
    ) -> None:
        p.save()
        font = QFont(p.font())
        for g in parts:
            for pad, _ in g.pads:
                if pad.kind is PadKind.HOLE or not any(visible[layer.value] for layer in pad.layers):
                    continue
                x0, y0, x1, y1 = pad.shape.bbox
                a, b = view.to_screen((x0, y1)), view.to_screen((x1, y0))
                rect = QRectF(a, b)
                size = min(rect.height() * 0.42, rect.width() * 0.45, 22)
                if size < 7:
                    continue
                font.setPixelSize(int(size))
                p.setFont(font)
                p.setPen(QColor("#ffffff"))
                net = names.get(pad.net or "", "")
                text = pad.number + (f"\n{net}" if net and rect.height() > 2.3 * size else "")
                if net and p.fontMetrics().horizontalAdvance(net) > rect.width():
                    text = pad.number
                p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        p.restore()

    def draw_selection(
        self, p: QPainter, view: View, objects: Iterable[BoardObject], color: QColor | None = None
    ) -> None:
        p.save()
        p.setTransform(view.transform(), True)
        p.setBrush(Qt.BrushStyle.NoBrush)
        line = color or QColor(self.palette.theme.selection)
        p.setPen(self._cosmetic(line, 1.6))
        for obj in objects:
            if isinstance(obj, Component):
                g = self.part(obj)
                p.drawPolygon(g.courtyard)
                for _, path in g.pads:
                    p.drawPath(path)
            elif isinstance(obj, (Trace, Via)):
                p.drawPath(shape_path(obj.shape()))
            elif isinstance(obj, (Outline, Zone)):
                p.setPen(self._cosmetic(line, 3))
                p.drawPolygon(polygon(obj.points))
                p.setPen(self._cosmetic(line, 1.6))
        p.restore()
        for obj in objects:
            if isinstance(obj, (Outline, Zone)):
                p.save()
                p.setPen(QPen(line, 1.5))
                p.setBrush(QColor(self.palette.theme.accent))
                for corner in obj.points:
                    c = view.to_screen(corner)
                    p.drawRect(QRectF(c.x() - 4, c.y() - 4, 8, 8))
                p.restore()
