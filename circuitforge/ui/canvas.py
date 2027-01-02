"""The board canvas: picking, snapping and painting."""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

from PySide6.QtCore import QLineF, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen, QPixmap, QWheelEvent

from ..core.checks import Issue, Severity
from ..core.geometry import (
    BBox,
    BoxIndex,
    Point,
    Shape,
    bbox_contains,
    bbox_of,
    edges,
    point_in_polygon,
    point_segment_distance,
    polygon_area,
)
from ..core.model import (
    BoardObject,
    Changes,
    Component,
    Cutout,
    Layer,
    Outline,
    Pad,
    PadKind,
    SilkText,
    Trace,
    Via,
    Zone,
)
from .base_canvas import BaseCanvas
from .render import Handle, Renderer, View, handles, qpoint
from .scene import Scene
from .state import AppState

SNAP_PIXELS = 11
PICK_PIXELS = 4
#: The value of a part can reach this far from it, in pixels.
TEXT_PIXELS = 200
#: A board that is painted in less than this many seconds is painted anew for every step of the wheel.
QUICK = 0.008


@dataclass(slots=True)
class Hit:
    id: str
    pad: Pad | None = None


@dataclass(slots=True)
class _Anchors:
    source: tuple[int, int]
    points: list[tuple[Point, frozenset[Layer]]]
    index: BoxIndex


class BoardCanvas(BaseCanvas):
    textRequested = Signal(object)  # a SilkText to edit, or a new one without an id

    def __init__(self, state: AppState, renderer: Renderer) -> None:
        self.renderer = renderer
        self.marked: str | None = None  # key of the rule violation being looked at
        self.scene = Scene()
        self._anchors: _Anchors | None = None
        self._shown = View()  # the view that the cached picture was painted with
        self._rat_lines: tuple[object, list[QLineF], list[QLineF]] = (None, [], [])
        self._hurry = False  # whether the wheel is turning
        self._cost = 0.0  # seconds that the last complete picture took
        self._painted = 0.0  # when it was finished
        super().__init__(state, state, renderer.palette)
        self.setAccessibleName("Board canvas")
        for signal in (state.boardChanged, state.analysisChanged, state.selectionChanged, state.optionsChanged):
            signal.connect(self.update)
        state.viewChanged.connect(self.restyle)
        for signal in (state.boardChanged, state.selectionChanged, state.viewChanged):
            signal.connect(self.end_spotlight)
        # The whole board, to put around the stretched picture while zooming out.
        self._overview: tuple[object, object, View, QPixmap] | None = None  # place, contents, view, picture
        self._rest = QTimer(self, singleShot=True, interval=400)
        self._rest.timeout.connect(self._refresh_overview)
        # Shows the exact picture once the wheel comes to rest.
        self._sharpen = QTimer(self, singleShot=True, interval=60)
        self._sharpen.timeout.connect(self._finish_zoom)

    def reset(self) -> None:
        self.marked = None
        self._anchors = self._overview = None
        self.renderer.forget_missing(self.state.board)
        super().reset()

    def deselect(self) -> None:
        super().deselect()
        self.marked = None
        if self.state.highlight_net:
            self.state.set_highlight(None)

    def content_box(self) -> BBox:
        return self.state.board.bbox() or (0, 0, 100_000_000, 80_000_000)

    def show_issue(self, issue: Issue) -> None:
        self.marked = issue.key
        if issue.location:
            # Close enough to see the gap, with the objects involved around it.
            box = self.state.board.bbox(issue.objects)
            x, y = issue.location
            size = min(max(box[2] - box[0], box[3] - box[1]), 12_000_000) // 2 if box else 6_000_000
            self.show_box((x - size, y - size, x + size, y + size), 2_000_000)
        else:
            self.show_objects(issue.objects)
        self.update()

    def show_objects(self, ids: tuple[str, ...]) -> None:
        if ids and (box := self.state.board.bbox(ids)):
            self.show_box(box)

    # -- snapping and picking ---------------------------------------------

    def to_grid(self, p: Point) -> Point:
        if not self.state.snap:
            return p
        g = self.state.grid
        return (round(p[0] / g) * g, round(p[1] / g) * g)

    def nearby(self, p: Point, margin: float = 0) -> list[BoardObject]:
        """Objects whose extent comes within ``margin`` of a point, in the order of the board."""
        self.scene.follow(self.state.board)
        m = math.ceil(margin)
        return self.scene.near((p[0] - m, p[1] - m, p[0] + m, p[1] + m))

    def anchors(self) -> _Anchors:
        """Points that attract the cursor."""
        board = self.state.board
        if self._anchors is None or self._anchors.source != (id(board), board.revision):
            every = board.copper
            found: list[tuple[Point, frozenset[Layer]]] = [
                (p.center, p.layers) for p in board.all_pads() if p.kind is not PadKind.HOLE
            ]
            found += [(v.position, every) for v in board.vias]
            for t in board.traces:
                found += [(t.start, frozenset((t.layer,))), (t.end, frozenset((t.layer,)))]
            self._anchors = _Anchors((id(board), board.revision), found, BoxIndex((*q, *q) for q, _ in found))
        return self._anchors

    def snap_point(self, p: Point) -> Point:
        if not self.state.snap:
            return p
        reach = self.view.nm(SNAP_PIXELS)
        best, best_distance = None, reach * reach
        m, anchors = math.ceil(reach), self.anchors()
        for k in anchors.index.near((p[0] - m, p[1] - m, p[0] + m, p[1] + m)):
            q, layers = anchors.points[k]
            dx, dy = q[0] - p[0], q[1] - p[1]
            if abs(dx) > reach or abs(dy) > reach or not self._layers_visible(layers):
                continue
            d = dx * dx + dy * dy
            if d <= best_distance:
                best, best_distance = q, d
        return best or self.to_grid(p)

    def _layers_visible(self, layers: frozenset[Layer]) -> bool:
        return any(self.state.visible[layer.value] for layer in layers)

    def silk_visible(self, side: Layer) -> bool:
        return self.state.visible["silk_top" if side is Layer.TOP else "silk_bottom"]

    def text_at(self, p: Point) -> SilkText | None:
        """The text that a click here selects, if it is one."""
        hits = self.pickable(self.hits(p))
        found = self.state.board.objects[hits[0].id] if hits else None
        return found if isinstance(found, SilkText) else None

    def pad_at(self, p: Point) -> Pad | None:
        """The pad under a point, preferring the active layer."""
        found = None
        for comp in self.nearby(p):
            if not isinstance(comp, Component):
                continue
            for pad in self.state.board.pads(comp):
                if pad.kind is PadKind.HOLE or not self._layers_visible(pad.layers) or not pad.shape.contains(p):
                    continue
                if self.state.active_layer in pad.layers:
                    return pad
                found = found or pad
        return found

    def hits(self, p: Point) -> list[Hit]:
        """Objects under a point, most likely target first."""
        state, board = self.state, self.state.board
        margin = self.view.nm(PICK_PIXELS)
        result: list[tuple[float, Hit]] = []
        near = self.nearby(p, margin)
        for via in (o for o in near if isinstance(o, Via)):
            if self._layers_visible(board.copper) and via.shape().contains(p, margin / 2):
                result.append((0, Hit(via.id)))
        for trace in (o for o in near if isinstance(o, Trace)):
            if state.visible[trace.layer.value] and trace.shape().contains(p, margin):
                result.append((1 if trace.layer is state.active_layer else 3, Hit(trace.id)))
        for text in (o for o in near if isinstance(o, SilkText)):
            if not self.silk_visible(text.side):
                continue
            if any(stroke.contains(p, margin) for stroke in text.strokes()):
                result.append((0.8, Hit(text.id)))
            elif point_in_polygon(p, text.frame()):
                result.append((3.5, Hit(text.id)))
        for comp in (o for o in near if isinstance(o, Component)):
            pad = next(
                (
                    q
                    for q in board.pads(comp)
                    if q.shape.contains(p) and (q.kind is PadKind.HOLE or self._layers_visible(q.layers))
                ),
                None,
            )
            if pad:
                front = state.active_layer in pad.layers or pad.kind is PadKind.HOLE
                result.append((0.5 if front else 2, Hit(comp.id, pad if pad.kind is not PadKind.HOLE else None)))
            elif point_in_polygon(p, comp.courtyard()):
                # Small parts first, so that they stay reachable on top of large ones.
                result.append((4 + abs(polygon_area(comp.courtyard())) * 1e-20, Hit(comp.id)))
        for shape in (*board.cutouts, board.outline) if state.visible["outline"] else ():
            if shape and self.on_edge(shape, p):
                result.append((8.5 if isinstance(shape, Cutout) else 9, Hit(shape.id)))
            elif isinstance(shape, Cutout) and point_in_polygon(p, shape.points):
                result.append((9.5, Hit(shape.id)))
        for zone in board.zones:
            if not state.visible["zones"] or not state.visible[zone.layer.value]:
                continue
            active = 0 if zone.layer is state.active_layer else 0.1
            if any(point_segment_distance(p, a, b) <= margin * 1.5 for a, b in edges(zone.points)):
                result.append((8 + active, Hit(zone.id)))
            elif (fill := state.fills.get(zone.id)) and any(piece.contains(p) for piece in fill.pieces):
                result.append((10 + active, Hit(zone.id)))
        result.sort(key=lambda r: r[0])
        return [hit for _, hit in result]

    def pickable(self, hits: list[Hit]) -> list[Hit]:
        state = self.state
        return [h for h in hits if h.id in state.selection or state.filter.allows(state.board.objects[h.id])]

    def pick(self, ids: set[str], add: bool) -> None:
        self.state.pick(ids, add)

    def copper_at(self, p: Point, layer: Layer | None = None) -> tuple[str | None, str, frozenset[Layer]] | None:
        """(net, owner id, layers) of copper at a point; assigned copper is preferred."""
        board = self.state.board
        found: list[tuple[str | None, str, frozenset[Layer]]] = []
        every = board.copper
        near = self.nearby(p)
        for comp in (o for o in near if isinstance(o, Component)):
            for pad in board.pads(comp):
                if pad.kind is not PadKind.HOLE and pad.shape.contains(p):
                    found.append((pad.net, pad.component_id, pad.layers))
        found += [(v.net, v.id, every) for v in near if isinstance(v, Via) and v.shape().contains(p)]
        found += [(t.net, t.id, frozenset((t.layer,))) for t in near if isinstance(t, Trace) and t.shape().contains(p)]
        found = [f for f in found if layer is None or layer in f[2]]
        found.sort(key=lambda f: f[0] is None)
        return found[0] if found else None

    def zone_net_at(self, p: Point) -> str | None:
        """The net of the zone that fills a point, preferring the active layer."""
        nets = [
            (f.zone.layer is not self.state.active_layer, f.zone.net)
            for f in self.state.fills.values()
            if f.zone.net and any(piece.contains(p) for piece in f.pieces)
        ]
        return min(nets, key=lambda n: n[0])[1] if nets else None

    # -- painting ---------------------------------------------------------

    def wheelEvent(self, event: QWheelEvent) -> None:
        self._hurry = True
        super().wheelEvent(event)

    def _finish_zoom(self) -> None:
        self._hurry = False
        self.update()

    def _paint_static(self, hidden: Changes) -> QPixmap:
        """Everything that does not change while the mouse moves, cached.

        Moving the view shifts the picture and paints only what comes into
        sight. While the wheel turns on a board that takes long to paint, the
        old picture is stretched in between.
        """
        state, ratio = self.state, self.devicePixelRatioF()
        self.scene.follow(state.board)
        key = (
            id(state.doc),
            state.board.revision,
            state.analysis_serial,
            state.drc_current,
            self.marked,
            self.size().toTuple(),
            ratio,
            self._style_serial,
            state.active_layer,
            state.focus_layer,
            state.grid,
            frozenset(hidden),
        )
        old = self._static if self._static_key == key else None
        view = self.view
        if old is not None and self._shown.key() == view.key():
            return old
        everything = QRect(0, 0, self.width(), self.height())
        if old is not None and self._shown.scale == view.scale:
            dx, dy = (view.x - self._shown.x) * ratio, (view.y - self._shown.y) * ratio
            whole = abs(dx - round(dx)) < 1e-3 and abs(dy - round(dy)) < 1e-3
            if whole and abs(dx) < old.width() * 0.8 and abs(dy) < old.height() * 0.8:
                self._shift(old, round(dx), round(dy), hidden)
                self._remember(old, key)
                return old
        recent = time.perf_counter() - self._painted < 3 * self._cost
        if old is not None and self._hurry and self._cost > QUICK and recent:
            self._sharpen.start()
            return self._stretched(old)
        started = time.perf_counter()
        pixmap = QPixmap(self.size() * ratio)
        pixmap.setDevicePixelRatio(ratio)
        p = QPainter(pixmap)
        self._paint_area(p, everything, hidden)
        p.end()
        self._painted = time.perf_counter()
        self._cost = self._painted - started
        self._hurry = False
        self._remember(pixmap, key)
        return pixmap

    def _remember(self, pixmap: QPixmap, key: object) -> None:
        self._static, self._static_key = pixmap, key
        self._shown.scale, self._shown.x, self._shown.y = self.view.key()
        if self._cost > QUICK:
            self._rest.start()

    def _overview_place(self) -> object:
        """What an overview must share with the view to be of any use, even when it is a little out of date."""
        return (id(self.state.doc), self._style_serial, self.size().toTuple(), self.devicePixelRatioF())

    def _refresh_overview(self) -> None:
        """Paint the overview while nothing else happens."""
        if self.tool.preview or self._pan_from is not None or self._hurry:
            self._rest.start()
        elif self._overview is None or self._overview[:2] != (self._overview_place(), self._static_key):
            self._make_overview()

    def _make_overview(self) -> tuple[View, QPixmap]:
        ratio = self.devicePixelRatioF()
        pixmap = QPixmap(self.size() * ratio)
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(Qt.GlobalColor.transparent)
        view, present = View(), self.view
        view.fit(self.content_box(), self.width(), self.height())
        p = QPainter(pixmap)
        self.view = view
        try:
            self._paint_area(p, self.rect(), {}, background=False)
        finally:
            self.view = present
            p.end()
        self._overview = (self._overview_place(), self._static_key, view, pixmap)
        return view, pixmap

    def _stretched(self, old: QPixmap) -> QPixmap:
        """The cached picture, scaled to where it belongs in the present view."""
        result = QPixmap(old.size())
        result.setDevicePixelRatio(old.devicePixelRatio())
        result.fill(QColor(self.renderer.palette.theme.canvas))
        view, shown = self.view, self._shown
        p = QPainter(result)
        left, top = view.to_screen(shown.to_board(QPointF(0, 0))).toTuple()
        right, bottom = view.to_screen(shown.to_board(QPointF(self.width(), self.height()))).toTuple()
        covered = left <= 0.5 and top <= 0.5 and right >= self.width() - 0.5 and bottom >= self.height() - 0.5
        enough = False
        if not covered:
            if self.state.visible["grid"]:
                self.renderer.draw_grid(p, view, self.state.grid, self.width(), self.height())
            if self._overview and self._overview[0] == self._overview_place():
                around, whole = self._overview[2:]
            else:
                around, whole = self._make_overview()
            self._draw_stretched(p, whole, around)
            enough = view.scale <= around.scale  # it is the sharper one by now, and has no border
        if not enough:
            self._draw_stretched(p, old, shown)
        p.end()
        return result

    def _draw_stretched(self, p: QPainter, picture: QPixmap, source: View) -> None:
        """Draw a picture that was painted for another view."""
        factor = self.view.scale / source.scale
        p.save()
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.translate(self.view.x - source.x * factor, self.view.y - source.y * factor)
        p.scale(factor, factor)
        p.drawPixmap(QPoint(0, 0), picture)
        p.restore()

    def _shift(self, pixmap: QPixmap, dx: int, dy: int, hidden: Changes) -> None:
        """Move the cached picture by whole pixels of the screen and paint the strips that this uncovers."""
        width, height, ratio = pixmap.width(), pixmap.height(), pixmap.devicePixelRatio()
        pixmap.scroll(dx, dy, pixmap.rect())
        strips = []
        if dx:
            strips.append(QRect(0 if dx > 0 else width + dx, 0, abs(dx), height))
        if dy:
            left = max(dx, 0)
            strips.append(QRect(left, 0 if dy > 0 else height + dy, width - abs(dx), abs(dy)))
        for strip in strips:
            p = QPainter(pixmap)
            area = QRectF(strip.x() / ratio, strip.y() / ratio, strip.width() / ratio, strip.height() / ratio)
            p.setClipRect(area)
            self._paint_area(p, area.toAlignedRect(), hidden)
            p.end()

    def _paint_area(self, p: QPainter, area: QRect, hidden: Changes, background: bool = True) -> None:
        """Paint a part of the window, or without background only the board on it."""
        state, view = self.state, self.view
        if background:
            p.fillRect(area, QColor(self.renderer.palette.theme.canvas))
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        outline = state.board.outline
        cutouts = [c for c in state.board.cutouts if c.id not in hidden]
        self.renderer.draw_board_area(p, view, None if outline and outline.id in hidden else outline, cutouts)
        if background and state.visible["grid"]:
            self.renderer.draw_grid(p, view, state.grid, self.width(), self.height())
        clip = self._clip(area, 2)
        text_clip = self._clip(area, TEXT_PIXELS)
        # The scene knows the copper and courtyards of parts, but not how far their references reach.
        m = 10_000_000
        wide = (text_clip[0] - m, text_clip[1] - m, text_clip[2] + m, text_clip[3] + m)
        parts = [o for o in self.scene.near(wide) if isinstance(o, Component)]
        others = [o for o in self.scene.near(clip) if not isinstance(o, Component)]
        objects = [o for o in (*parts, *others) if o.id not in hidden]
        self.renderer.draw_objects(
            p,
            view,
            objects,
            state.visible,
            state.active_layer,
            clip,
            state.highlight_net,
            self.scene.names,
            state.fills,
            text_clip,
            state.board.layers,
            state.focus_layer,
        )
        self._paint_rats(p, hidden)
        if state.visible["markers"] and not hidden:
            self._paint_markers(p, self._clip(area, 20))

    def _clip(self, area: QRect, margin: int) -> BBox:
        """The part of the board in an area of the window, and some pixels around it."""
        a = self.view.to_board(QPointF(area.left() - margin, area.top() + area.height() + margin))
        b = self.view.to_board(QPointF(area.left() + area.width() + margin, area.top() - margin))
        return (a[0], a[1], b[0], b[1])

    def paintEvent(self, _event: QPaintEvent) -> None:
        state, preview = self.state, self.tool.preview
        p = QPainter(self)
        p.drawPixmap(QPoint(0, 0), self._paint_static(preview))
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        moving = [o for o in preview.values() if o is not None]
        if moving:
            clip = self.view.visible_box(self.width(), self.height())
            self.renderer.draw_objects(
                p, self.view, moving, state.visible, state.active_layer, clip, layers=state.board.layers
            )
            self._paint_moving_rats(p, preview)
        objects = state.board.objects
        if self.lit:
            self.dim(p, self.renderer.palette.theme.canvas)
            self.renderer.draw_objects(
                p,
                self.view,
                [objects[k] for k in self.lit if k in objects],
                state.visible,
                state.active_layer,
                self.view.visible_box(self.width(), self.height()),
                net_names=self.scene.names,
                layers=state.board.layers,
            )
        chosen = [preview.get(k) or objects.get(k) for k in state.selection]
        self.renderer.draw_selection(p, self.view, [o for o in chosen if o is not None])
        self.tool.paint(p)
        p.end()

    def _paint_markers(self, p: QPainter, clip: BBox) -> None:
        if not self.state.drc_current:
            return
        stamps: dict[Severity, QPixmap] = {}
        ratio, room = self.devicePixelRatioF(), 8
        for issue in self.state.issues:
            # Unrouted connections already have their own lines.
            if issue.code == "unrouted" or issue.severity is Severity.INFO or issue.location is None:
                continue
            x, y = issue.location
            if not (clip[0] <= x <= clip[2] and clip[1] <= y <= clip[3]):
                continue
            if issue.key == self.marked:
                self.issue_marker(p, issue, True)
                continue
            stamp = stamps.get(issue.severity)
            if stamp is None:
                stamp = stamps[issue.severity] = self._stamp(issue, room, ratio)
            at = self.view.to_screen(issue.location)
            # On whole pixels, where a picture stays sharp.
            left, top = round((at.x() - room) * ratio) / ratio, round((at.y() - room) * ratio) / ratio
            p.drawPixmap(QPointF(left, top), stamp)
        if self.marked:
            chosen = [i for i, _ in self.state.drc.excluded] + [
                i for i in self.state.issues if i.code == "unrouted" or i.severity is Severity.INFO
            ]
            for issue in chosen:
                if issue.key == self.marked:
                    self.issue_marker(p, issue, True)

    def _stamp(self, issue: Issue, room: int, ratio: float) -> QPixmap:
        """A picture of a marker, which is much quicker to draw many times than the marker."""
        side = math.ceil(2 * room * ratio)
        stamp = QPixmap(side, side)
        stamp.setDevicePixelRatio(ratio)
        stamp.fill(Qt.GlobalColor.transparent)
        p = QPainter(stamp)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.draw_marker(p, QPointF(room, room), issue.severity, False)
        p.end()
        return stamp

    def _rat_pens(self) -> tuple[QPen, QPen]:
        color = self.renderer.palette.layer("rats")
        faint = QColor(color)
        faint.setAlphaF(0.2)
        pens = QPen(faint, 1.1), QPen(color, 1.1)
        for pen in pens:
            pen.setCosmetic(True)
        return pens

    def _paint_rats(self, p: QPainter, hidden: Changes) -> None:
        """Connections that are not routed yet, except those of objects that are being moved."""
        state = self.state
        if not state.visible["rats"]:
            return
        key = (state.analysis_serial, state.highlight_net, frozenset(hidden))
        if self._rat_lines[0] != key:
            lines: list[QLineF] = []
            dim: list[QLineF] = []
            for rat in state.conn.rats:
                if rat.a_owner not in hidden and rat.b_owner not in hidden:
                    line = QLineF(qpoint(rat.a), qpoint(rat.b))
                    (lines if state.highlight_net in (None, rat.net) else dim).append(line)
            self._rat_lines = (key, dim, lines)
        p.save()
        p.setTransform(self.view.transform(), True)
        for group, pen in zip(self._rat_lines[1:], self._rat_pens(), strict=True):
            if group:
                p.setPen(pen)
                p.drawLines(group)
        p.restore()

    def _paint_moving_rats(self, p: QPainter, preview: Changes) -> None:
        state = self.state
        if not state.visible["rats"]:
            return
        faint, bright = self._rat_pens()
        for rat in state.conn.rats:
            if rat.a_owner in preview or rat.b_owner in preview:
                p.setPen(bright if state.highlight_net in (None, rat.net) else faint)
                p.drawLine(
                    self.view.to_screen(self._moved(rat.a_owner, rat.a, preview)),
                    self.view.to_screen(self._moved(rat.b_owner, rat.b, preview)),
                )

    def _moved(self, owner: str, at: Point, preview: Changes) -> Point:
        """Where a connection line ends while its owner is being dragged."""
        new, old = preview.get(owner), self.state.board.objects.get(owner)
        if isinstance(new, Component) and isinstance(old, Component):
            for i, pad in enumerate(self.state.board.pads(old)):
                if pad.center == at:
                    d = new.footprint.pads[i]
                    return new.to_board((d.x, d.y))
        elif isinstance(new, Via):
            return new.position
        elif isinstance(new, Trace) and isinstance(old, Trace):
            return new.start if at == old.start else new.end
        return at

    def selection_in(self, a: Point, b: Point) -> set[str]:
        """Objects in a window: enclosed when dragged rightwards, touched otherwise."""
        board = self.state.board
        x0, y0, x1, y1 = bbox_of((a, b))
        enclosed = b[0] >= a[0]
        window = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        area = Shape(window)
        found = set()
        self.scene.follow(board)
        for obj in self.scene.near((x0, y0, x1, y1)):
            key = obj.id
            if isinstance(obj, Component):
                shapes = [p.shape for p in board.pads(obj)] + [Shape(obj.courtyard())]
                if not (state_visible := any(self._layers_visible(p.layers) for p in board.pads(obj))):
                    state_visible = all(p.kind is PadKind.HOLE for p in board.pads(obj))
            elif isinstance(obj, Trace):
                shapes, state_visible = [obj.shape()], self.state.visible[obj.layer.value]
            elif isinstance(obj, SilkText):
                shapes, state_visible = [Shape(obj.frame())], self.silk_visible(obj.side)
            elif isinstance(obj, Via):
                shapes, state_visible = [obj.shape()], self._layers_visible(board.copper)
            elif isinstance(obj, Zone):
                shown = self.state.visible["zones"] and self.state.visible[obj.layer.value]
                if enclosed and shown and bbox_contains(area.bbox, bbox_of(obj.points)):
                    found.add(key)
                continue
            elif isinstance(obj, Cutout):
                if enclosed and self.state.visible["outline"] and bbox_contains(area.bbox, bbox_of(obj.points)):
                    found.add(key)
                continue
            else:
                continue
            if not state_visible:
                continue
            if enclosed:
                if all(bbox_contains(area.bbox, s.bbox) for s in shapes):
                    found.add(key)
            elif any(area.touches(s) for s in shapes):
                found.add(key)
        return found

    def on_edge(self, shape: Outline | Cutout | Zone, p: Point) -> bool:
        return any(point_segment_distance(p, a, b) <= self.view.nm(PICK_PIXELS) * 1.5 for a, b in edges(shape.points))

    def handle_at(self, screen: QPointF) -> tuple[Outline | Cutout | Zone, Handle] | None:
        """The handle of a selected outline, cut-out or zone under the cursor."""
        best = None
        for key in self.state.selection:
            obj = self.state.board.objects.get(key)
            if isinstance(obj, (Outline, Cutout, Zone)):
                for handle in handles(obj, self.view):
                    far = (handle.at - screen).manhattanLength()
                    if far <= 9 and (best is None or far < best[0]):
                        best = far, obj, handle
        return best[1:] if best else None

    def corner_at(self, screen: QPointF) -> tuple[Outline | Cutout | Zone, int] | None:
        """The corner of a selected outline, cut-out or zone under the cursor."""
        found = self.handle_at(screen)
        return (found[0], found[1].index) if found and found[1].kind != "side" else None
