"""Draws board objects with QPainter. Holds no design state of its own."""

from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass

from PySide6.QtCore import QLineF, QPointF, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QImage,
    QPainter,
    QPainterPath,
    QPainterPathStroker,
    QPen,
    QPolygonF,
    QTransform,
)

from ..core.edge import fitted
from ..core.geometry import BBox, BoxIndex, Point, Shape, bbox_of, bbox_overlap, bbox_union
from ..core.model import (
    SIDES,
    SILK_WIDTH,
    Board,
    BoardObject,
    Component,
    Cutout,
    LabelPlace,
    Layer,
    Outline,
    Pad,
    PadKind,
    SilkText,
    Trace,
    Via,
    Zone,
    place_label,
    place_pads,
)
from ..core.zones import Piece, ZoneFill
from .theme import Palette

#: Zones with more holes than this in sight are painted hole by hole.
MANY_HOLES = 300
#: How much is left of the other layers while one is in focus.
DIMMED = 0.22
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


@dataclass(frozen=True, slots=True)
class Handle:
    """Something on a selected outline, cut-out or zone that can be dragged."""

    kind: str  # "corner", "side" or "round"
    index: int  # of the corner, or of the corner where the side begins
    at: QPointF


#: Shapes with more corners, and sides shorter than this on the screen, only have handles at their corners.
MOST_HANDLES = 40
ROOM = 44
#: Where the handle for the radius of a sharp corner is, in pixels from the corner.
INWARD = 20


def handles(shape: Outline | Cutout | Zone, view: View) -> list[Handle]:
    if isinstance(shape, Zone):
        return [Handle("corner", i, view.to_screen(p)) for i, p in enumerate(shape.points)]
    spots = [view.to_screen(p) for p in shape.corners]
    n = len(spots)
    if shape.is_circle:  # it only has a size
        return [Handle("side", i, (p + spots[(i + 1) % n]) / 2) for i, p in enumerate(spots)]
    found = [Handle("corner", i, p) for i, p in enumerate(spots)]
    if n > MOST_HANDLES:
        return found
    lengths = [math.hypot(b.x() - a.x(), b.y() - a.y()) for a, b in zip(spots, spots[1:] + spots[:1], strict=True)]
    fits = fitted(shape.corners, shape.radius_list)
    for i, at in enumerate(spots):
        after = spots[(i + 1) % n]
        if lengths[i] >= ROOM:
            found.append(Handle("side", i, (at + after) / 2))
        if min(lengths[i], lengths[i - 1]) < ROOM:
            continue
        a, b = (spots[i - 1] - at) / lengths[i - 1], (after - at) / lengths[i]
        way = a + b
        size = math.hypot(way.x(), way.y())
        if size < 0.1:
            continue
        # In the middle of the curve, or a little inside a corner that is not very round.
        half = math.sqrt(max(1e-6, 1 - (size / 2) ** 2))  # sine of half the angle
        far = max(INWARD, view.pixels(fits[i]) * (1 / half - 1) + 12)
        found.append(Handle("round", i, at + way / size * far))
    return found


def polygon(points: Iterable[Point]) -> QPolygonF:
    return QPolygonF([qpoint(p) for p in points])


def edge_path(edge: Outline | Cutout) -> QPainterPath:
    path = QPainterPath()
    path.addPolygon(polygon(edge.points))
    path.closeSubpath()
    return path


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


def ring_path(ring: Iterable[Point]) -> QPainterPath:
    path = QPainterPath()
    path.addPolygon(polygon(ring))
    path.closeSubpath()
    return path


def strokes_path(strokes: Iterable[Shape]) -> QPainterPath:
    path = QPainterPath()
    for s in strokes:
        path.moveTo(qpoint(s.points[0]))
        path.lineTo(qpoint(s.points[-1]))
    return path


def _size(box: BBox) -> tuple[int, int]:
    return box[2] - box[0], box[3] - box[1]


def _label_size(width: float, height: float) -> float:
    """Height of the number in a pad of this size."""
    return min(height * 0.42, width * 0.45)


@dataclass(slots=True)
class _PartGraphics:
    source: Component
    pads: list[tuple[Pad, QPainterPath]]
    smd: QPainterPath  # all pads without a hole
    plated: QPainterPath  # all pads with a plated hole
    drills: list[tuple[int, QPointF]]  # plated holes
    print: QPainterPath  # silkscreen and reference
    courtyard: QPolygonF
    box: BBox  # the courtyard
    extent: BBox  # with everything that is drawn, except the value
    widest: float  # room for a pad number, in nm


class _FillGraphics:
    """The copper of one zone, prepared for drawing any part of it."""

    def __init__(self, fill: ZoneFill, rings: dict[tuple[Point, ...], QPainterPath]) -> None:
        self.source = fill
        self.rings = [rings.get(r) or ring_path(r) for piece in fill.pieces for r in piece.rings()]
        self.used = {r: path for piece in fill.pieces for r, path in zip(piece.rings(), self.rings, strict=False)}
        self.outer: set[int] = set()  # rings that are the edge of a piece; the others are holes
        count = 0
        for piece in fill.pieces:
            self.outer.add(count)
            count += 1 + len(piece.holes)
        boxes = [bbox_of(r) for piece in fill.pieces for r in piece.rings()]
        self.index = BoxIndex(boxes, 4_000_000)
        self._last: tuple[tuple[int, ...], QPainterPath] | None = None

    def paint(self, p: QPainter, clip: BBox, color: QColor) -> None:
        """Paint the copper that shows in ``clip``. Holes that lie elsewhere make no difference there."""
        near = tuple(self.index.near(clip))
        if len(near) < MANY_HOLES:
            p.fillPath(self._path(near), color)
            return
        # Qt needs very long for one path with thousands of holes. On a picture
        # of their own the holes can be cut out one by one.
        ratio = p.device().devicePixelRatio()
        whole = QRectF(0, 0, p.device().width(), p.device().height())
        area = p.combinedTransform().mapRect(p.clipBoundingRect()) if p.hasClipping() else whole
        area = area.intersected(whole)
        left, top = math.floor(area.left() * ratio), math.floor(area.top() * ratio)
        width, height = math.ceil(area.right() * ratio) - left, math.ceil(area.bottom() * ratio) - top
        if width <= 0 or height <= 0:
            return
        layer = QImage(width, height, QImage.Format.Format_ARGB32_Premultiplied)
        layer.fill(Qt.GlobalColor.transparent)
        q = QPainter(layer)
        q.setRenderHint(QPainter.RenderHint.Antialiasing)
        q.setTransform(p.combinedTransform() * QTransform(ratio, 0, 0, ratio, -left, -top))
        brush = QBrush(color)
        copy, cut = QPainter.CompositionMode.CompositionMode_SourceOver, QPainter.CompositionMode.CompositionMode_Clear
        # An edge comes before its holes, and a piece inside a hole after both.
        for k in near:
            q.setCompositionMode(copy if k in self.outer else cut)
            q.fillPath(self.rings[k], brush)
        q.end()
        layer.setDevicePixelRatio(ratio)
        p.save()
        p.resetTransform()
        p.drawImage(QPointF(left / ratio, top / ratio), layer)
        p.restore()

    def _path(self, near: tuple[int, ...]) -> QPainterPath:
        if self._last and self._last[0] == near:
            return self._last[1]
        path = QPainterPath()
        for k in near:
            path.addPath(self.rings[k])
        self._last = (near, path)
        return path


class Renderer:
    def __init__(self, palette: Palette) -> None:
        self.palette = palette
        self._parts: dict[str, _PartGraphics] = {}
        self._fills: dict[str, _FillGraphics] = {}
        self._lines: dict[str, tuple[Trace, QLineF]] = {}
        self._texts: dict[str, tuple[SilkText, QPainterPath]] = {}
        self._chosen: tuple[tuple[int, ...], tuple[BoardObject, ...], QPainterPath] | None = None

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
        silk.addPath(strokes_path(place_label(comp, outer)))
        smd, plated = QPainterPath(), QPainterPath()
        for pad, path in pads:
            if pad.kind is PadKind.SMD:
                smd.addPath(path)
            elif pad.kind is PadKind.THROUGH:
                plated.addPath(path)
        for path in (smd, plated):
            path.setFillRule(Qt.FillRule.WindingFill)
        drills = [(p.drill, qpoint(p.center)) for p, _ in pads if p.drill and p.kind is PadKind.THROUGH]
        ink = silk.boundingRect()
        extent = outer
        if not ink.isEmpty():
            drawn = [round(v / NM) for v in (ink.left(), ink.top(), ink.right(), ink.bottom())]
            wide = (drawn[0] - SILK_WIDTH, drawn[1] - SILK_WIDTH, drawn[2] + SILK_WIDTH, drawn[3] + SILK_WIDTH)
            extent = bbox_union([outer, wide]) or outer
        widest = max((_label_size(*_size(p.shape.bbox)) for p, _ in pads if p.kind is not PadKind.HOLE), default=0.0)
        graphics = _PartGraphics(comp, pads, smd, plated, drills, silk, polygon(yard), bbox_of(yard), extent, widest)
        self._parts[comp.id] = graphics
        return graphics

    def forget_missing(self, board: Board) -> None:
        for cache in (self._parts, self._fills, self._lines, self._texts):
            for key in [k for k in cache if k not in board.objects]:
                del cache[key]

    def _draw_fill(self, p: QPainter, fill: ZoneFill, clip: BBox, color: QColor) -> None:
        cached = self._fills.get(fill.zone.id)
        if cached is None or cached.source is not fill:
            # Most of the copper is the same after an edit.
            cached = self._fills[fill.zone.id] = _FillGraphics(fill, cached.used if cached else {})
        cached.paint(p, clip, color)

    def _line(self, trace: Trace) -> QLineF:
        cached = self._lines.get(trace.id)
        if cached is None or cached[0] is not trace:
            cached = self._lines[trace.id] = (trace, QLineF(qpoint(trace.start), qpoint(trace.end)))
        return cached[1]

    def _text(self, text: SilkText) -> QPainterPath:
        cached = self._texts.get(text.id)
        if cached is None or cached[0] is not text:
            cached = self._texts[text.id] = (text, strokes_path(text.strokes()))
        return cached[1]

    # -- painting ---------------------------------------------------------

    def draw_board_area(self, p: QPainter, view: View, outline: Outline | None, cutouts: Iterable[Cutout] = ()) -> None:
        if outline:
            area = edge_path(outline)
            for cutout in cutouts:
                area = area.subtracted(edge_path(cutout))
            p.save()
            p.setTransform(view.transform(), True)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(self.palette.theme.board))
            p.drawPath(area)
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
        text_clip: BBox | None = None,
        layers: Sequence[Layer] = SIDES,
        focus: bool = False,
    ) -> None:
        """Draw objects in layer order: other copper from the bottom up, active copper, holes, silkscreen, outline.

        With ``focus``, all but the active layer and the holes is faint.
        Values reach far out of their parts. Those of parts in ``text_clip`` are drawn as well.
        """
        valued = []
        parts, traces, vias, board_edges = [], [], [], []
        texts: list[SilkText] = []
        zones: list[Zone] = []
        for obj in objects:
            if isinstance(obj, Component):
                g = self.part(obj)
                if bbox_overlap(g.extent, clip):
                    parts.append(g)
                if bbox_overlap(g.extent, text_clip or clip):
                    valued.append(g)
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
            elif isinstance(obj, SilkText):
                if bbox_overlap(bbox_of(obj.frame()), clip):
                    texts.append(obj)
            elif isinstance(obj, Zone):
                if visible["zones"]:
                    zones.append(obj)
            elif isinstance(obj, (Outline, Cutout)):
                board_edges.append(obj)

        def tint(color: QColor, net: str | None) -> QColor:
            if highlight is None:
                return color
            result = QColor(color)
            if net == highlight:
                return result.lighter(135)
            result.setAlphaF(min(0.25, color.alphaF()))
            return result

        def faint(color: QColor, layer: Layer) -> QColor:
            if focus and layer is not active:
                color.setAlphaF(color.alphaF() * DIMMED)
            return color

        p.save()
        p.setTransform(view.transform(), True)
        for layer in (*(x for x in reversed(layers) if x is not active), active):
            if not visible[layer.value]:
                continue
            base = self.palette.layer(layer.value)
            base.setAlphaF(0.92 if layer is active else 0.7)
            faint(base, layer)
            for zone in zones:
                if zone.layer is layer and fills and zone.id in fills:
                    copper = QColor(base)
                    copper.setAlphaF(0.42 if layer is active else 0.3)
                    faint(copper, layer)
                    self._draw_fill(p, fills[zone.id], clip, tint(copper, zone.net))
            groups: dict[tuple[int, bool], list[QLineF]] = {}
            for t in traces:
                if t.layer is layer:
                    groups.setdefault((t.width, t.net == highlight), []).append(self._line(t))
            for (width, lit), lines in groups.items():
                pen = QPen(tint(base, highlight if lit else "?"), width * NM)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                p.setPen(pen)
                p.drawLines(lines)
            p.setPen(Qt.PenStyle.NoPen)
            for g in parts:
                if g.source.side is not layer:
                    continue
                if highlight is None:
                    p.fillPath(g.smd, base)
                    continue
                for pad, path in g.pads:
                    if pad.kind is PadKind.SMD:
                        p.fillPath(path, tint(base, pad.net))
        if holes_show := any(visible[layer.value] for layer in layers):
            plated = self.palette.layer("through")
            for g in parts:
                if highlight is None:
                    p.fillPath(g.plated, plated)
                    continue
                for pad, path in g.pads:
                    if pad.kind is PadKind.THROUGH:
                        p.fillPath(path, tint(plated, pad.net))
            rings: dict[tuple[int, bool], list[QPointF]] = {}
            for v in vias:
                rings.setdefault((v.diameter, v.net == highlight), []).append(qpoint(v.position))
            for (diameter, lit), points in rings.items():
                self._draw_discs(p, points, diameter, tint(plated, highlight if lit else "?"))
        drills: dict[int, list[QPointF]] = {}
        for g in parts:
            for size, point in g.drills:
                drills.setdefault(size, []).append(point)
        for v in vias:
            drills.setdefault(v.drill, []).append(qpoint(v.position))
        for size, points in drills.items():
            self._draw_discs(p, points, size, QColor(self.palette.theme.canvas))
        p.setBrush(QColor(self.palette.theme.canvas))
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
                pen = QPen(faint(tint(self.palette.layer(key), None), side), SILK_WIDTH * NM)
                pen.setCapStyle(Qt.PenCapStyle.RoundCap)
                pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
                p.setPen(pen)
                for g in parts:
                    if g.source.side is side:
                        p.drawPath(g.print)
                for text in texts:
                    if text.side is side:
                        pen.setWidthF(text.thickness * NM)
                        p.setPen(pen)
                        p.drawPath(self._text(text))
        for zone in zones:
            if visible[zone.layer.value]:
                line = faint(tint(self.palette.layer("zones"), zone.net), zone.layer)
                p.setPen(self._cosmetic(line, 1.4, Qt.PenStyle.DashLine))
                p.drawPolygon(polygon(zone.points))
        if visible["outline"]:
            p.setPen(self._cosmetic(self.palette.layer("outline"), 2))
            for edge in board_edges:
                p.drawPolygon(polygon(edge.points))
        p.restore()

        if visible["text"]:
            self._draw_values(p, view, valued, active if focus else None)
        if net_names is not None:
            sides = {side: visible[side.value] and not (focus and side is not active) for side in SIDES}
            self._draw_pad_labels(p, view, parts, net_names, sides, holes_show)

    @staticmethod
    def _draw_discs(p: QPainter, centers: list[QPointF], diameter: int, color: QColor) -> None:
        """Many equal filled circles in one go."""
        pen = QPen(color, diameter * NM)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        p.drawPoints(centers)

    @staticmethod
    def _cosmetic(color: QColor, width: float, style: Qt.PenStyle = Qt.PenStyle.SolidLine) -> QPen:
        pen = QPen(color, width, style)
        pen.setCosmetic(True)
        return pen

    def _draw_values(self, p: QPainter, view: View, parts: list[_PartGraphics], focus: Layer | None) -> None:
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
        behind = QColor(color)
        behind.setAlphaF(0.6 * DIMMED)
        for g in parts:
            if not g.source.value or not any(pad.kind is not PadKind.HOLE for pad, _ in g.pads):
                continue
            x0, y0, x1, y1 = g.box
            p.setPen(faded if focus in (None, g.source.side) else behind)
            # On the side where the reference is not.
            above = g.source.label is LabelPlace.BELOW
            at = view.to_screen(((x0 + x1) / 2, y1 if above else y0))
            side = Qt.AlignmentFlag.AlignBottom if above else Qt.AlignmentFlag.AlignTop
            box = QRectF(at.x() - 200, at.y() - (size * 1.3 if above else 0), 400, size * 1.3)
            p.drawText(box, Qt.AlignmentFlag.AlignHCenter | side, g.source.value)
        p.restore()

    def _draw_pad_labels(
        self,
        p: QPainter,
        view: View,
        parts: list[_PartGraphics],
        names: dict[str, str],
        sides: dict[Layer, bool],
        holes_show: bool,
    ) -> None:
        p.save()
        font = QFont(p.font())
        for g in parts:
            if view.pixels(g.widest) < 7:
                continue
            for pad, _ in g.pads:
                shown = sides[g.source.side] if pad.kind is PadKind.SMD else holes_show
                if pad.kind is PadKind.HOLE or not shown:
                    continue
                x0, y0, x1, y1 = pad.shape.bbox
                a, b = view.to_screen((x0, y1)), view.to_screen((x1, y0))
                rect = QRectF(a, b)
                size = min(_label_size(rect.width(), rect.height()), 22)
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

    def _selection_path(self, objects: tuple[Component | Trace | Via | SilkText, ...]) -> QPainterPath:
        """The outlines of the selected objects; kept, because the selection is drawn in every frame."""
        ids = tuple(map(id, objects))
        if self._chosen and self._chosen[0] == ids:
            return self._chosen[2]
        path = QPainterPath()
        for obj in objects:
            if isinstance(obj, Component):
                g = self.part(obj)
                path.addPolygon(g.courtyard)
                path.closeSubpath()
                for _, pad in g.pads:
                    path.addPath(pad)
            elif isinstance(obj, SilkText):
                path.addPolygon(polygon(obj.frame()))
                path.closeSubpath()
            else:
                path.addPath(shape_path(obj.shape()))
        self._chosen = (ids, objects, path)  # holding the objects keeps their ids from being used again
        return path

    def draw_selection(
        self, p: QPainter, view: View, objects: Sequence[BoardObject], color: QColor | None = None
    ) -> None:
        p.save()
        p.setTransform(view.transform(), True)
        p.setBrush(Qt.BrushStyle.NoBrush)
        line = color or QColor(self.palette.theme.selection)
        p.setPen(self._cosmetic(line, 1.6))
        shapes = tuple(o for o in objects if isinstance(o, (Component, Trace, Via, SilkText)))
        if shapes:
            p.drawPath(self._selection_path(shapes))
        p.setPen(self._cosmetic(line, 3))
        for obj in objects:
            if isinstance(obj, (Outline, Cutout, Zone)):
                p.drawPolygon(polygon(obj.points))
        p.restore()
        for obj in objects:
            if isinstance(obj, (Outline, Cutout, Zone)):
                p.save()
                p.setPen(QPen(line, 1.5))
                p.setBrush(QColor(self.palette.theme.accent))
                for handle in handles(obj, view):
                    c = handle.at
                    if handle.kind == "corner":
                        p.drawRect(QRectF(c.x() - 4, c.y() - 4, 8, 8))
                    elif handle.kind == "side":
                        p.drawRect(QRectF(c.x() - 2.5, c.y() - 2.5, 5, 5))
                    else:
                        p.drawEllipse(c, 4, 4)
                p.restore()
