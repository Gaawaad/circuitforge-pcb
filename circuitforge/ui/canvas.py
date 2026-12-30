"""The board canvas: picking, snapping and painting."""

from __future__ import annotations

from dataclasses import dataclass

from PySide6.QtCore import QLineF, QPoint, QPointF
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen, QPixmap

from ..core.checks import Issue, Severity
from ..core.geometry import (
    BBox,
    Point,
    Shape,
    bbox_contains,
    bbox_of,
    edges,
    point_in_polygon,
    point_segment_distance,
    polygon_area,
)
from ..core.model import Changes, Component, Layer, Outline, Pad, PadKind, Trace, Via, Zone
from .base_canvas import BaseCanvas
from .render import Renderer
from .state import AppState

SNAP_PIXELS = 11
PICK_PIXELS = 4


@dataclass(slots=True)
class Hit:
    id: str
    pad: Pad | None = None


class BoardCanvas(BaseCanvas):
    def __init__(self, state: AppState, renderer: Renderer) -> None:
        self.renderer = renderer
        self.marked: str | None = None  # key of the rule violation being looked at
        self._anchors: tuple[int, list[tuple[Point, frozenset[Layer]]]] = (-1, [])
        super().__init__(state, state, renderer.palette)
        self.setAccessibleName("Board canvas")
        for signal in (state.boardChanged, state.analysisChanged, state.selectionChanged, state.optionsChanged):
            signal.connect(self.update)
        state.viewChanged.connect(self.restyle)

    def reset(self) -> None:
        self.marked = None
        self._anchors = (-1, [])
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

    def zone_net_at(self, p: Point) -> str | None:
        """The net of the zone that fills a point, preferring the active layer."""
        nets = [
            (f.zone.layer is not self.state.active_layer, f.zone.net)
            for f in self.state.fills.values()
            if f.zone.net and any(piece.contains(p) for piece in f.pieces)
        ]
        return min(nets, key=lambda n: n[0])[1] if nets else None

    # -- painting ---------------------------------------------------------

    def _paint_static(self, hidden: Changes) -> QPixmap:
        """Everything that does not change while the mouse moves, cached."""
        state, ratio = self.state, self.devicePixelRatioF()
        key = (
            id(state.doc),
            state.board.revision,
            state.analysis_serial if state.board.zones else 0,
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
            state.fills,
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
        if state.visible["markers"] and not preview:
            self._paint_markers(p)
        objects = state.board.objects
        chosen = [preview.get(k) or objects.get(k) for k in state.selection]
        self.renderer.draw_selection(p, self.view, [o for o in chosen if o is not None])
        self.tool.paint(p)
        p.end()

    def _paint_markers(self, p: QPainter) -> None:
        if not self.state.drc_current:
            return
        for issue in self.state.issues:
            # Unrouted connections already have their own lines.
            if issue.code != "unrouted" and issue.severity is not Severity.INFO:
                self.issue_marker(p, issue, issue.key == self.marked)
        if self.marked:
            chosen = [i for i, _ in self.state.drc.excluded] + [
                i for i in self.state.issues if i.code == "unrouted" or i.severity is Severity.INFO
            ]
            for issue in chosen:
                if issue.key == self.marked:
                    self.issue_marker(p, issue, True)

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
            elif isinstance(obj, Zone):
                shown = self.state.visible["zones"] and self.state.visible[obj.layer.value]
                if enclosed and shown and bbox_contains(area.bbox, bbox_of(obj.points)):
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

    def on_edge(self, shape: Outline | Zone, p: Point) -> bool:
        return any(point_segment_distance(p, a, b) <= self.view.nm(PICK_PIXELS) * 1.5 for a, b in edges(shape.points))

    def corner_at(self, screen: QPointF) -> tuple[Outline | Zone, int] | None:
        """The corner of a selected outline or zone under the cursor."""
        for key in self.state.selection:
            obj = self.state.board.objects.get(key)
            if isinstance(obj, (Outline, Zone)):
                for i, corner in enumerate(obj.points):
                    if (self.view.to_screen(corner) - screen).manhattanLength() <= 9:
                        return obj, i
        return None
