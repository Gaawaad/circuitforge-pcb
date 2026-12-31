"""The drawing areas of the symbol and footprint editors."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from typing import Any

from PySide6.QtCore import QObject, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen, QPolygonF

from ..core.document import Document
from ..core.geometry import BBox, Point, Shape, bbox_contains, bbox_of, point_in_polygon, point_segment_distance
from ..core.model import Component, IntegrityError, Layer, PadDef
from ..core.ops import OperationError
from ..core.part_model import (
    INFO,
    DrawItem,
    FootprintModel,
    Item,
    ItemChanges,
    PadItem,
    PartModel,
    PinItem,
    circle_points,
    item_box,
    pin_end,
)
from ..core.schematic import GRID, PinDef, Symbol
from ..core.units import mm
from .base_canvas import BaseCanvas
from .part_tools import PartSelectTool
from .render import Handle, Renderer, shape_path
from .sheet_render import SheetRenderer
from .state import LAYERS, AppState

PICK_PIXELS = 5


class PartState(QObject):
    """The part that is open in an editor: its history and what is selected."""

    changed = Signal()
    selectionChanged = Signal()
    message = Signal(str, bool)

    def __init__(self, model: PartModel) -> None:
        super().__init__()
        self.selection: set[str] = set()
        self.focus_pad = None
        self.doc: Document = Document(model)
        self.open(model)

    @property
    def design(self) -> Any:
        return self.doc.design

    def open(self, model: PartModel) -> None:
        self.doc = Document(model)
        self.doc.on_change = self._changed
        self.selection = set()
        self.changed.emit()
        self.selectionChanged.emit()

    def run(self, label: str, action: Callable[[], ItemChanges] | ItemChanges, merge_key: str | None = None) -> bool:
        try:
            return self.doc.execute(label, action() if callable(action) else action, merge_key)
        except (OperationError, IntegrityError) as exc:
            self.message.emit(str(exc), True)
            return False

    def undo(self) -> None:
        if label := self.doc.undo():
            self.message.emit(f"Undid: {label}", False)

    def redo(self) -> None:
        if label := self.doc.redo():
            self.message.emit(f"Redid: {label}", False)

    def _changed(self) -> None:
        kept = {k for k in self.selection if k in self.design.objects}
        fewer = kept != self.selection
        self.selection = kept  # first, because whoever hears of the change looks at the selection
        self.changed.emit()
        if fewer:
            self.selectionChanged.emit()

    def select(self, ids: Iterable[str], _pad: object = None) -> None:
        new = {k for k in ids if k in self.design.objects and k != INFO}
        if new != self.selection:
            self.selection = new
            self.selectionChanged.emit()

    def selected(self) -> list[Item]:
        return [self.design.objects[k] for k in sorted(self.selection)]


@dataclass(slots=True)
class PartHit:
    id: str
    pad: None = None


class PartCanvas(BaseCanvas):
    select_tool = PartSelectTool
    model: PartState
    empty: BBox = (-mm(5), -mm(4), mm(5), mm(4))
    room = mm(1)  # around the part when the whole of it is shown

    def __init__(self, state: AppState, model: PartState, palette, grid: int) -> None:
        self.grid = grid
        self.last_pad: PadDef | None = None  # new pads and pins are like the last one
        self.last_pin: PinDef | None = None
        self._built: tuple[object, object] = (None, None)
        super().__init__(state, model, palette)
        for signal in (model.changed, model.selectionChanged):
            signal.connect(self.update)
        model.selectionChanged.connect(self._learn)
        model.changed.connect(self._learn)

    def _learn(self) -> None:
        for item in self.model.selected():
            if isinstance(item, PadItem):
                self.last_pad = item.pad
            elif isinstance(item, PinItem):
                self.last_pin = item.pin

    def set_grid(self, grid: int) -> None:
        self.grid = grid
        self.update()

    def content_box(self) -> BBox:
        box = self.model.design.bbox()
        if box is None:
            return self.empty
        return (box[0] - self.room, box[1] - self.room, box[2] + self.room, box[3] + self.room)

    def to_grid(self, p: Point) -> Point:
        return (round(p[0] / self.grid) * self.grid, round(p[1] / self.grid) * self.grid)

    def snap_point(self, p: Point) -> Point:
        return self.to_grid(p)

    def reset(self) -> None:
        self.last_pad = self.last_pin = None
        super().reset()

    # -- picking ----------------------------------------------------------

    def _distance(self, item: Item, p: Point) -> float:
        """How far a point is from an object; 0 on it."""
        if isinstance(item, PadItem):
            shape = item.pad.local_shape()
            return 0.0 if shape.contains(p) else Shape((p,), 0).distance(shape)
        if isinstance(item, PinItem):
            return point_segment_distance(p, (item.pin.x, item.pin.y), pin_end(item.pin))
        points = item.points if len(item.points) > 1 else circle_points(item.points[0], item.radius)
        if item.filled and len(points) > 3 and point_in_polygon(p, points[:-1]):
            return 0.0
        return min(point_segment_distance(p, a, b) for a, b in zip(points, points[1:], strict=False))

    def hits(self, p: Point) -> list[PartHit]:
        reach = self.view.nm(PICK_PIXELS)
        found = []
        for item in self.model.design.items:
            away = self._distance(item, p)
            if away <= reach:
                box = item_box(item)
                size = (box[2] - box[0]) + (box[3] - box[1])  # small ones first, so that they stay reachable
                found.append((isinstance(item, DrawItem), away > 0, size, item.id))
        return [PartHit(f[3]) for f in sorted(found)]

    def selection_in(self, a: Point, b: Point) -> set[str]:
        area = bbox_of((a, b))
        x0, y0, x1, y1 = area
        window = Shape(((x0, y0), (x1, y0), (x1, y1), (x0, y1)))
        found = set()
        for item in self.model.design.items:
            inside = bbox_contains(area, item_box(item))
            if inside or (b[0] < a[0] and any(window.touches(s) for s in self._shapes(item))):
                found.add(item.id)
        return found

    @staticmethod
    def _shapes(item: Item) -> list[Shape]:
        if isinstance(item, PadItem):
            return [item.pad.local_shape()]
        if isinstance(item, PinItem):
            return [Shape(((item.pin.x, item.pin.y), pin_end(item.pin)))]
        points = item.points if len(item.points) > 1 else circle_points(item.points[0], item.radius)
        return [Shape(pair) for pair in zip(points, points[1:], strict=False)]

    def handle_at(self, screen: QPointF) -> Any:
        """The corner of the one selected line under the cursor."""
        chosen = self.model.selected()
        if len(chosen) != 1 or not isinstance(chosen[0], DrawItem) or not 1 < len(chosen[0].points) <= 24:
            return None
        for i, point in enumerate(chosen[0].points):
            point_at = self.view.to_screen(point)
            if (point_at - screen).manhattanLength() < 9:
                return chosen[0], Handle("corner", i, QPointF(point_at))
        return None

    # -- painting ---------------------------------------------------------

    def shown(self) -> Any:
        """The definition with the change that a tool is working on."""
        design, preview = self.model.design, self.tool.preview
        key = (id(design), design.revision, tuple(preview.items()))
        if self._built[0] != key:
            merged = {k: v for k, v in {**design.objects, **preview}.items() if v is not None}
            self._built = (key, type(design)(merged).build())
        return self._built[1]

    def paint_part(self, p: QPainter) -> None:
        raise NotImplementedError

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        self.paint_part(p)
        self._paint_selection(p)
        self.tool.paint(p)
        p.end()

    def _paint_selection(self, p: QPainter) -> None:
        objects, preview = self.model.design.objects, self.tool.preview
        chosen = [preview.get(k) or objects[k] for k in sorted(self.model.selection) if k in objects]
        accent = QColor(self.palette_.theme.accent)
        for item in chosen:
            p.setBrush(Qt.BrushStyle.NoBrush)
            if isinstance(item, PadItem):
                p.save()
                p.setTransform(self.view.transform(), True)
                pen = QPen(QColor(self.palette_.theme.selection), 2)
                pen.setCosmetic(True)
                p.setPen(pen)
                p.drawPath(shape_path(item.pad.local_shape()))
                p.restore()
                continue
            p.setPen(QPen(accent, 3, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            if isinstance(item, PinItem):
                at = self.view.to_screen((item.pin.x, item.pin.y))
                p.drawLine(at, self.view.to_screen(pin_end(item.pin)))
                p.drawEllipse(at, 5, 5)
            elif len(item.points) == 1:
                r = self.view.pixels(item.radius)
                p.drawEllipse(self.view.to_screen(item.points[0]), r, r)
            else:
                p.drawPolyline(QPolygonF([self.view.to_screen(q) for q in item.points]))
        if len(chosen) == 1 and isinstance(chosen[0], DrawItem) and 1 < len(chosen[0].points) <= 24:
            p.setPen(QPen(accent, 1.5))
            p.setBrush(QColor(self.palette_.theme.panel))
            for point in chosen[0].points:
                at = self.view.to_screen(point)
                p.drawRect(QRectF(at.x() - 4, at.y() - 4, 8, 8))


class FootprintCanvas(PartCanvas):
    room = mm(1.2)

    def __init__(self, state: AppState, model: PartState, renderer: Renderer, grid: int) -> None:
        # Its own renderer: the one of the board remembers parts by id.
        self.renderer = Renderer(renderer.palette)
        self._part: Component | None = None
        super().__init__(state, model, renderer.palette, grid)
        self.setAccessibleName("Footprint drawing")

    def paint_part(self, p: QPainter) -> None:
        p.fillRect(self.rect(), QColor(self.palette_.theme.canvas))
        self.renderer.draw_grid(p, self.view, self.grid, self.width(), self.height())
        shown = self.shown()
        if not shown.pads and not shown.silk:
            return
        if self._part is None or self._part.footprint is not shown:
            self._part = Component("part", "", "", shown, (0, 0))
        clip = self.view.visible_box(self.width(), self.height())
        everything = dict.fromkeys(LAYERS, True)
        self.renderer.draw_objects(p, self.view, [self._part], everything, Layer.TOP, clip, None, {})
        self._paint_back(p, shown)

    def _paint_back(self, p: QPainter, shown) -> None:
        """Pads on the other side, which the board shows from the other side only."""
        path = QPainterPath()
        for pad in shown.pads:
            if pad.kind.value == "back":
                path.addPath(shape_path(pad.local_shape()))
        if path.isEmpty():
            return
        p.save()
        p.setTransform(self.view.transform(), True)
        color = self.palette_.layer("bottom")
        color.setAlphaF(0.6)
        p.fillPath(path, color)
        p.restore()


class SymbolCanvas(PartCanvas):
    empty = (-10 * GRID, -8 * GRID, 10 * GRID, 8 * GRID)
    room = mm(4)

    def __init__(self, state: AppState, model: PartState, renderer: SheetRenderer, grid: int) -> None:
        self.renderer = renderer
        super().__init__(state, model, renderer.palette, grid)
        self.setAccessibleName("Symbol drawing")

    def paint_part(self, p: QPainter) -> None:
        p.fillRect(self.rect(), self.renderer.color("paper"))
        view = self.view
        step = 2 * GRID
        while view.pixels(step) < 9:
            step *= 5
        a, b, c, d = view.visible_box(self.width(), self.height())
        columns, rows = range(a // step, c // step + 2), range(b // step, d // step + 2)
        p.setPen(QPen(self.palette_.layer("grid"), 1.6))
        p.drawPoints(QPolygonF([view.to_screen((i * step, j * step)) for i in columns for j in rows]))
        origin = view.to_screen((0, 0))
        p.setPen(QPen(QColor(self.palette_.theme.muted), 1))
        p.drawLine(QPointF(origin.x() - 8, origin.y()), QPointF(origin.x() + 8, origin.y()))
        p.drawLine(QPointF(origin.x(), origin.y() - 8), QPointF(origin.x(), origin.y() + 8))
        shown = self.shown()
        if not shown.pins:
            shown = replace(shown, power=False)  # there is no pin yet that says where the name goes
        symbol = Symbol("part", f"{shown.prefix}?" if shown.prefix else "", shown.value, shown, (0, 0))
        self.renderer.draw_objects(p, view, [symbol])
        for pin in shown.pins:
            self.renderer.open_end(p, view, (pin.x, pin.y))


__all__ = ["FootprintCanvas", "FootprintModel", "PartCanvas", "PartState", "SymbolCanvas"]
