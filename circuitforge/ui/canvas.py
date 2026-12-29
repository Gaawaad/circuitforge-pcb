"""The board canvas: view control, picking, snapping and tool dispatch."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QLineF, QPoint, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPaintEvent, QPen, QPixmap, QWheelEvent
from PySide6.QtWidgets import QMessageBox, QWidget

from ..core.geometry import (
    Point,
    Shape,
    bbox_contains,
    bbox_of,
    edges,
    point_in_polygon,
    point_segment_distance,
    polygon_area,
)
from ..core.model import Changes, Component, Layer, Outline, Pad, PadKind, Trace, Via
from .render import Renderer, View
from .state import AppState
from .tools import SelectTool, Tool

SNAP_PIXELS = 11
PICK_PIXELS = 4


@dataclass(slots=True)
class ToolEvent:
    raw: Point  # exact cursor position
    point: Point  # snapped to copper anchors, else to the grid
    screen: QPointF
    modifiers: Qt.KeyboardModifier

    @property
    def extend(self) -> bool:
        return bool(self.modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier))


@dataclass(slots=True)
class Hit:
    id: str
    pad: Pad | None = None


class BoardCanvas(QWidget):
    cursorMoved = Signal(object, object)  # snapped point, reference point or None
    toolChanged = Signal(str)
    menuRequested = Signal(object, object)  # ToolEvent, global position

    def __init__(self, state: AppState, renderer: Renderer) -> None:
        super().__init__()
        self.state = state
        self.renderer = renderer
        self.view = View()
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 240)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setAccessibleName("Board canvas")
        self.ask: Callable[[str, str], bool] = self._ask
        self._static: QPixmap | None = None
        self._static_key: object = None
        self._style_serial = 0
        self._pan_from: QPointF | None = None
        self._pan_moved = False
        self._space = False
        self._fit_pending = True
        self._anchors: tuple[int, list[tuple[Point, frozenset[Layer]]]] = (-1, [])
        self._last_screen = QPointF(0, 0)
        self.tool: Tool = SelectTool(self)
        self.setCursor(self.tool.cursor)
        for signal in (state.boardChanged, state.analysisChanged, state.selectionChanged, state.optionsChanged):
            signal.connect(self.update)
        state.viewChanged.connect(self.restyle)
        state.projectChanged.connect(self._project_changed)

    def _ask(self, title: str, question: str) -> bool:
        return QMessageBox.question(self, title, question) == QMessageBox.StandardButton.Yes

    def _project_changed(self) -> None:
        self._anchors = (-1, [])
        self.renderer.forget_missing(self.state.board)
        self.restyle()
        self.set_tool(SelectTool(self))
        self.zoom_fit()

    def restyle(self) -> None:
        self._style_serial += 1
        self.update()

    # -- tools ------------------------------------------------------------

    def set_tool(self, tool: Tool) -> None:
        self.tool.cancel()
        self.tool = tool
        self.setCursor(tool.cursor)
        self.toolChanged.emit(tool.name)
        self.update()

    def escape(self) -> None:
        """Cancel the current action; a second press leaves the tool, a third deselects."""
        if self.tool.cancel():
            self.update()
        elif not isinstance(self.tool, SelectTool):
            self.set_tool(SelectTool(self))
        else:
            self.state.select(())
            if self.state.highlight_net:
                self.state.set_highlight(None)

    # -- view -------------------------------------------------------------

    def zoom_fit(self) -> None:
        if self.width() < 50 or not self.isVisible():
            self._fit_pending = True
            return
        self._fit_pending = False
        self.view.fit(self.state.board.bbox() or (0, 0, 100_000_000, 80_000_000), self.width(), self.height())
        self.update()

    def zoom(self, factor: float, at: QPointF | None = None) -> None:
        self.view.zoom_at(at or QPointF(self.width() / 2, self.height() / 2), factor)
        self.update()

    def show_objects(self, ids: tuple[str, ...], location: Point | None = None) -> None:
        """Bring objects into view, zooming only as far as is useful."""
        box = self.state.board.bbox(ids) if ids else None
        if location:
            box = (location[0], location[1], location[0], location[1])
        if box is None:
            return
        pad = 6_000_000
        self.view.fit((box[0] - pad, box[1] - pad, box[2] + pad, box[3] + pad), self.width(), self.height())
        self.update()

    def showEvent(self, _event) -> None:
        if self._fit_pending:
            self.zoom_fit()

    def resizeEvent(self, event) -> None:
        if self._fit_pending:
            self.zoom_fit()
        elif event.oldSize().isValid():
            self.view.x += (event.size().width() - event.oldSize().width()) / 2
            self.view.y += (event.size().height() - event.oldSize().height()) / 2

    # -- snapping and picking ---------------------------------------------

    def to_grid(self, p: Point) -> Point:
        if not self.state.snap:
            return p
        g = self.state.grid
        return (round(p[0] / g) * g, round(p[1] / g) * g)

    def anchors(self) -> list[tuple[Point, frozenset[Layer]]]:
        board = self.state.board
        if self._anchors[0] != board.revision:
            both = frozenset(Layer)
            found: list[tuple[Point, frozenset[Layer]]] = [
                (p.center, p.layers) for p in board.all_pads() if p.kind is not PadKind.HOLE
            ]
            found += [(v.position, both) for v in board.vias]
            for t in board.traces:
                found += [(t.start, frozenset((t.layer,))), (t.end, frozenset((t.layer,)))]
            self._anchors = (board.revision, found)
        return self._anchors[1]

    def snap_point(self, p: Point) -> Point:
        if not self.state.snap:
            return p
        reach = self.view.nm(SNAP_PIXELS)
        best, best_distance = None, reach * reach
        for q, layers in self.anchors():
            dx, dy = q[0] - p[0], q[1] - p[1]
            if abs(dx) > reach or abs(dy) > reach or not self._layers_visible(layers):
                continue
            d = dx * dx + dy * dy
            if d <= best_distance:
                best, best_distance = q, d
        return best or self.to_grid(p)

    def _layers_visible(self, layers: frozenset[Layer]) -> bool:
        return any(self.state.visible[layer.value] for layer in layers)

    def pad_at(self, p: Point) -> Pad | None:
        """The pad under a point, preferring the active layer."""
        found = None
        for comp in self.state.board.components:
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
        for via in board.vias:
            if self._layers_visible(frozenset(Layer)) and via.shape().contains(p, margin / 2):
                result.append((0, Hit(via.id)))
        for trace in board.traces:
            if state.visible[trace.layer.value] and trace.shape().contains(p, margin):
                result.append((1 if trace.layer is state.active_layer else 3, Hit(trace.id)))
        for comp in board.components:
            pad = next(
                (
                    q
                    for q in board.pads(comp)
                    if q.shape.contains(p) and (q.kind is PadKind.HOLE or self._layers_visible(q.layers))
                ),
                None,
            )
            if pad:
                near = state.active_layer in pad.layers or pad.kind is PadKind.HOLE
                result.append((0.5 if near else 2, Hit(comp.id, pad if pad.kind is not PadKind.HOLE else None)))
            elif point_in_polygon(p, comp.courtyard()):
                # Small parts first, so that they stay reachable on top of large ones.
                result.append((4 + abs(polygon_area(comp.courtyard())) * 1e-20, Hit(comp.id)))
        outline = board.outline
        if (
            outline
            and state.visible["outline"]
            and any(point_segment_distance(p, a, b) <= margin * 1.5 for a, b in edges(outline.points))
        ):
            result.append((9, Hit(outline.id)))
        result.sort(key=lambda r: r[0])
        return [hit for _, hit in result]

    def copper_at(self, p: Point, layer: Layer | None = None) -> tuple[str | None, str, frozenset[Layer]] | None:
        """(net, owner id, layers) of copper at a point; assigned copper is preferred."""
        board = self.state.board
        found: list[tuple[str | None, str, frozenset[Layer]]] = []
        both = frozenset(Layer)
        for pad in board.all_pads():
            if pad.kind is not PadKind.HOLE and pad.shape.contains(p):
                found.append((pad.net, pad.component_id, pad.layers))
        found += [(v.net, v.id, both) for v in board.vias if v.shape().contains(p)]
        found += [(t.net, t.id, frozenset((t.layer,))) for t in board.traces if t.shape().contains(p)]
        found = [f for f in found if layer is None or layer in f[2]]
        found.sort(key=lambda f: f[0] is None)
        return found[0] if found else None

    # -- events -----------------------------------------------------------

    def _event(self, event: QMouseEvent) -> ToolEvent:
        raw = self.view.to_board(event.position())
        return ToolEvent(raw, self.snap_point(raw), event.position(), event.modifiers())

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        button = event.button()
        pan = button in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton)
        if pan or (button == Qt.MouseButton.LeftButton and self._space):
            self._pan_from, self._pan_moved = event.position(), False
        elif button == Qt.MouseButton.LeftButton:
            self.tool.press(self._event(event))
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._last_screen = event.position()
        if self._pan_from is not None:
            delta = event.position() - self._pan_from
            if self._pan_moved or delta.manhattanLength() > 4:
                if not self._pan_moved:
                    self._pan_moved = True
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.view.x += delta.x()
                self.view.y += delta.y()
                self._pan_from = event.position()
                self.update()
            return
        e = self._event(event)
        self.tool.move(e)
        self.cursorMoved.emit(self.tool.cursor_point(e), self.tool.reference_point())
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._pan_from is not None and event.button() != Qt.MouseButton.NoButton:
            moved, self._pan_from = self._pan_moved, None
            self.setCursor(self.tool.cursor)
            if event.button() == Qt.MouseButton.RightButton and not moved and not self.tool.busy:
                self.menuRequested.emit(self._event(event), event.globalPosition().toPoint())
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.tool.release(self._event(event))
            self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._space:
            self.tool.double_click(self._event(event))
            self.update()
        else:
            self.mousePressEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        pixels, angle = event.pixelDelta(), event.angleDelta()
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.view.x += (angle.y() or angle.x()) / 2
        elif (
            not pixels.isNull()
            and event.phase() != Qt.ScrollPhase.NoScrollPhase
            and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        ):
            self.view.x += pixels.x()  # two-finger scrolling pans
            self.view.y += pixels.y()
        else:
            self.view.zoom_at(event.position(), 1.0015 ** angle.y())
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space = True
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif not self.tool.key(event.key()):
            super().keyPressEvent(event)
        self.update()

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space = False
            self.setCursor(self.tool.cursor)
        else:
            super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:
        self._space = False
        self.setCursor(self.tool.cursor)
        super().focusOutEvent(event)

    def leaveEvent(self, _event: QEvent) -> None:
        self.cursorMoved.emit(None, None)

    def cursor_board_point(self) -> Point:
        return self.view.to_board(self._last_screen)

    # -- painting ---------------------------------------------------------

    def _paint_static(self, hidden: Changes) -> QPixmap:
        """Everything that does not change while the mouse moves, cached."""
        state, ratio = self.state, self.devicePixelRatioF()
        key = (
            id(state.doc),
            state.board.revision,
            self.view.key(),
            self.size().toTuple(),
            ratio,
            self._style_serial,
            state.active_layer,
            state.grid,
            frozenset(hidden),
        )
        if self._static is not None and self._static_key == key:
            return self._static
        pixmap = QPixmap(self.size() * ratio)
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(QColor(self.renderer.palette.theme.canvas))
        p = QPainter(pixmap)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        outline = state.board.outline
        self.renderer.draw_board_area(p, self.view, None if outline and outline.id in hidden else outline)
        if state.visible["grid"]:
            self.renderer.draw_grid(p, self.view, state.grid, self.width(), self.height())
        names = {n.id: n.name for n in state.board.nets}
        objects = [o for k, o in state.board.objects.items() if k not in hidden]
        self.renderer.draw_objects(
            p,
            self.view,
            objects,
            state.visible,
            state.active_layer,
            self.view.visible_box(self.width(), self.height()),
            state.highlight_net,
            names,
        )
        p.end()
        self._static, self._static_key = pixmap, key
        return pixmap

    def paintEvent(self, _event: QPaintEvent) -> None:
        state, preview = self.state, self.tool.preview
        p = QPainter(self)
        p.drawPixmap(QPoint(0, 0), self._paint_static(preview))
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        moving = [o for o in preview.values() if o is not None]
        if moving:
            clip = self.view.visible_box(self.width(), self.height())
            self.renderer.draw_objects(p, self.view, moving, state.visible, state.active_layer, clip)
        self._paint_rats(p, preview)
        objects = state.board.objects
        chosen = [preview.get(k) or objects.get(k) for k in state.selection]
        self.renderer.draw_selection(p, self.view, [o for o in chosen if o is not None])
        self.tool.paint(p)
        p.end()

    def _paint_rats(self, p: QPainter, preview: Changes) -> None:
        state = self.state
        if not state.visible["rats"]:
            return
        color = self.renderer.palette.layer("rats")
        faint = QColor(color)
        faint.setAlphaF(0.2)
        lines, dim = [], []
        for rat in state.conn.rats:
            line = QLineF(
                self.view.to_screen(self._moved(rat.a_owner, rat.a, preview)),
                self.view.to_screen(self._moved(rat.b_owner, rat.b, preview)),
            )
            (lines if state.highlight_net in (None, rat.net) else dim).append(line)
        for group, tint in ((dim, faint), (lines, color)):
            if group:
                p.setPen(QPen(tint, 1.1))
                p.drawLines(group)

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

    # -- helpers for tools ------------------------------------------------

    def label(self, p: QPainter, at: QPointF, text: str, color: str | None = None) -> None:
        """A small readable text box near the cursor."""
        theme = self.renderer.palette.theme
        metrics = p.fontMetrics()
        rows = text.split("\n")
        w = max(metrics.horizontalAdvance(r) for r in rows) + 14
        h = metrics.height() * len(rows) + 8
        x = min(at.x() + 16, self.width() - w - 4)
        y = min(at.y() + 16, self.height() - h - 4)
        p.save()
        p.setPen(QPen(QColor(color or theme.border), 1))
        p.setBrush(QColor(theme.panel))
        rect = QRectF(x, y, w, h)
        p.drawRoundedRect(rect, 4, 4)
        p.setPen(QColor(color or theme.text))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        p.restore()

    def selection_in(self, a: Point, b: Point) -> set[str]:
        """Objects in a window: enclosed when dragged rightwards, touched otherwise."""
        board = self.state.board
        x0, y0, x1, y1 = bbox_of((a, b))
        enclosed = b[0] >= a[0]
        window = ((x0, y0), (x1, y0), (x1, y1), (x0, y1))
        area = Shape(window)
        found = set()
        for key, obj in board.objects.items():
            if isinstance(obj, Component):
                shapes = [p.shape for p in board.pads(obj)] + [Shape(obj.courtyard())]
                if not (state_visible := any(self._layers_visible(p.layers) for p in board.pads(obj))):
                    state_visible = all(p.kind is PadKind.HOLE for p in board.pads(obj))
            elif isinstance(obj, Trace):
                shapes, state_visible = [obj.shape()], self.state.visible[obj.layer.value]
            elif isinstance(obj, Via):
                shapes, state_visible = [obj.shape()], self._layers_visible(frozenset(Layer))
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

    def outline_corner(self, screen: QPointF) -> int | None:
        """Index of the selected outline's corner under the cursor."""
        outline = self.state.board.outline
        if not isinstance(outline, Outline) or outline.id not in self.state.selection:
            return None
        for i, corner in enumerate(outline.points):
            if (self.view.to_screen(corner) - screen).manhattanLength() <= 9:
                return i
        return None
