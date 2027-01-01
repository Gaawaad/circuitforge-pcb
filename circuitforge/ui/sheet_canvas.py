"""The schematic canvas: picking, snapping and painting."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QPoint, QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen, QPixmap
from PySide6.QtWidgets import QInputDialog

from ..core.checks import Issue, Severity
from ..core.geometry import BBox, Point, bbox_contains, bbox_of, bbox_overlap, bbox_union, point_segment_distance
from ..core.schematic import GRID, Label, SheetObject, Symbol, Wire
from ..core.sheet_ops import SheetChanges, snap
from ..core.units import mm
from .base_canvas import BaseCanvas
from .sheet_render import SHEET, TEXT, SheetRenderer
from .sheet_tools import SheetSelectTool
from .state import AppState

PICK_PIXELS = 5


@dataclass(slots=True)
class SheetHit:
    id: str
    pad: None = None


class SheetCanvas(BaseCanvas):
    select_tool = SheetSelectTool

    def __init__(self, state: AppState, renderer: SheetRenderer) -> None:
        self.renderer = renderer
        self.sheet = state.sheet
        self.marked: Issue | None = None  # the rule violation being looked at
        self.probe_marks: list[tuple[Point, QColor, str]] = []
        #: set by the simulation panel: a click at a point, with how far it may miss
        self.probe_clicked: Callable[[Point, float], bool] = lambda _p, _reach: False
        self.ask_text: Callable[[str, str, str], str | None] = self._ask_text
        super().__init__(state, state.sheet, renderer.palette)
        self.setAccessibleName("Schematic canvas")
        for signal in (self.sheet.changed, self.sheet.checked, self.sheet.selectionChanged):
            signal.connect(self.update)
        for signal in (self.sheet.highlightChanged, state.viewChanged, state.boardChanged, self.sheet.checked):
            signal.connect(self.restyle)
        for signal in (self.sheet.changed, self.sheet.selectionChanged, self.sheet.highlightChanged):
            signal.connect(self.end_spotlight)

    def _ask_text(self, title: str, question: str, text: str = "") -> str | None:
        answer, ok = QInputDialog.getText(self, title, question, text=text)
        return answer if ok else None

    def set_probe_marks(self, marks: list[tuple[Point, QColor, str]]) -> None:
        if marks != self.probe_marks:
            self.probe_marks = marks
            self.update()

    def reset(self) -> None:
        self.marked = None
        super().reset()

    def deselect(self) -> None:
        super().deselect()
        self.marked = None
        if self.sheet.highlight:
            self.sheet.set_highlight(None)

    # -- places -----------------------------------------------------------

    def content_box(self) -> BBox:
        box = self.sheet.design.bbox()
        if box is None:
            return SHEET
        # Room for the texts around the symbols.
        return (box[0] - mm(6), box[1] - mm(6), box[2] + mm(6), box[3] + mm(6))

    def show_objects(self, ids: tuple[str, ...]) -> None:
        if ids and (box := self.sheet.design.bbox(ids)):
            self.show_box(box, mm(18))

    def show_issue(self, issue: Issue) -> None:
        self.marked = issue
        boxes: list[BBox] = [box] if (box := self.sheet.design.bbox(issue.objects)) else []
        if issue.location:
            boxes.append(bbox_of((issue.location,)))
        if whole := bbox_union(boxes):
            self.show_box(whole, mm(18))

    def to_grid(self, p: Point) -> Point:
        return snap(p)

    def snap_point(self, p: Point) -> Point:
        return snap(p)

    # -- picking ----------------------------------------------------------

    def _box(self, obj: SheetObject) -> BBox:
        box = self.sheet.design.object_bbox(obj) or (0, 0, 0, 0)
        if isinstance(obj, Label):  # the text stands beside its line
            x0, y0, x1, y1 = box
            return (x0, y0, x1, y1 + TEXT + mm(0.6)) if obj.rotation in (0, 180) else (x0 - TEXT - mm(0.6), y0, x1, y1)
        return box

    def hits(self, p: Point) -> list[SheetHit]:
        """Objects under a point, most likely target first."""
        margin = self.view.nm(PICK_PIXELS)
        near = (p[0] - margin, p[1] - margin, p[0] + margin, p[1] + margin)
        found: list[tuple[float, SheetHit]] = []
        for obj in self.sheet.design.objects.values():
            if self.sheet.design.object_bbox(obj) is None:
                continue
            box = self._box(obj)
            if not bbox_overlap(box, near):
                continue
            if isinstance(obj, Wire):
                if point_segment_distance(p, obj.start, obj.end) <= margin:
                    found.append((2, SheetHit(obj.id)))
            elif isinstance(obj, Symbol):
                body = obj.body()
                on_pin = any(self._on_pin(p, obj, i, margin) for i in range(len(obj.symbol.pins)))
                inside = bbox_overlap(body, near)
                if inside or on_pin:
                    # Small symbols first, so that they stay reachable on top of large ones.
                    size = (body[2] - body[0]) * (body[3] - body[1]) * 1e-20
                    found.append(((3 if inside else 1.5) + size, SheetHit(obj.id)))
            else:
                found.append((1 if isinstance(obj, Label) else 0, SheetHit(obj.id)))
        found.sort(key=lambda f: f[0])
        return [hit for _, hit in found]

    @staticmethod
    def _on_pin(p: Point, symbol: Symbol, index: int, margin: float) -> bool:
        pin = symbol.symbol.pins[index]
        dx, dy = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[pin.angle]
        inner = symbol.to_sheet((pin.x + dx * pin.length, pin.y + dy * pin.length))
        return point_segment_distance(p, symbol.pin_position(pin), inner) <= margin

    def selection_in(self, a: Point, b: Point) -> set[str]:
        """Objects in a window: enclosed when dragged rightwards, touched otherwise."""
        area = bbox_of((a, b))
        found = set()
        for obj in self.sheet.design.objects.values():
            box = self.sheet.design.object_bbox(obj)
            if box is None:
                continue
            if bbox_contains(area, box) or (b[0] < a[0] and self._crosses(area, obj, box)):
                found.add(obj.id)
        return found

    @staticmethod
    def _crosses(area: BBox, obj: SheetObject, box: BBox) -> bool:
        if not bbox_overlap(area, box):
            return False
        if isinstance(obj, Wire) and obj.start[0] != obj.end[0] and obj.start[1] != obj.end[1]:
            from ..core.geometry import Shape

            x0, y0, x1, y1 = area
            return Shape(((x0, y0), (x1, y0), (x1, y1), (x0, y1))).touches(Shape((obj.start, obj.end)))
        return True

    # -- painting ---------------------------------------------------------

    def _paint_static(self, hidden: SheetChanges) -> QPixmap:
        """Everything that does not change while the mouse moves, cached."""
        sheet, ratio, design = self.sheet, self.devicePixelRatioF(), self.sheet.design
        key = (
            id(sheet.doc),
            design.revision,
            self.view.key(),
            self.size().toTuple(),
            ratio,
            self._style_serial,
            frozenset(k for k in hidden if k in design.objects),
        )
        if self._static is not None and self._static_key == key:
            return self._static
        pixmap = QPixmap(self.size() * ratio)
        pixmap.setDevicePixelRatio(ratio)
        pixmap.fill(QColor(self.palette_.theme.canvas))
        p = QPainter(pixmap)
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        info = self.state.board.info
        self.renderer.draw_sheet(
            p, self.view, info, self.state.display_name, self.width(), self.height(), design.bbox()
        )
        clip = self.view.visible_box(self.width(), self.height())
        objects = [o for k, o in design.objects.items() if k not in hidden]
        self.renderer.draw_objects(p, self.view, objects, clip)
        if not hidden:
            for net in sheet.netlist.nets:
                if len(net.pins) == 1 and not (net.wires or net.power or net.labels or net.marks):
                    self.renderer.open_end(p, self.view, net.pins[0].position)
            for dot in sheet.netlist.dots:
                self.renderer.dot(p, self.view, dot, self.renderer.color("wire"))
        if sheet.highlight:
            self.dim(p, self.renderer.color("paper"))
            bright = [design.objects[k] for k in sheet.highlighted_ids() if k in design.objects]
            accent = QColor(self.palette_.theme.accent)
            self.renderer.draw_objects(p, self.view, [o for o in bright if isinstance(o, Symbol)], clip)
            self.renderer.draw_objects(p, self.view, [o for o in bright if not isinstance(o, Symbol)], clip, accent)
        p.end()
        self._static, self._static_key = pixmap, key
        return pixmap

    def paintEvent(self, _event: QPaintEvent) -> None:
        sheet, preview = self.sheet, self.tool.preview
        p = QPainter(self)
        p.drawPixmap(QPoint(0, 0), self._paint_static(preview))
        p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        self.renderer.draw_objects(p, self.view, [o for o in preview.values() if o is not None])
        objects = sheet.design.objects
        if self.lit:
            self.dim(p, self.renderer.color("paper"))
            self.renderer.draw_objects(p, self.view, [objects[k] for k in self.lit if k in objects])
        chosen = [preview.get(k) or objects.get(k) for k in sheet.selection]
        self.renderer.draw_selection(p, self.view, sheet.design, [o for o in chosen if o is not None])
        if not preview:
            self._paint_issues(p)
        self._paint_probes(p)
        self.tool.paint(p)
        p.end()

    def _paint_probes(self, p: QPainter) -> None:
        """Flags in the colours of the curves."""
        font = p.font()
        font.setBold(True)
        p.setFont(font)
        for at, color, text in self.probe_marks:
            foot = self.view.to_screen(at)
            head = QPointF(foot.x() + 12, foot.y() - 16)
            p.setPen(QPen(color, 2))
            p.drawLine(foot, head)
            p.setBrush(color)
            p.drawEllipse(foot, 3, 3)
            p.drawEllipse(head, 8, 8)
            p.setPen(QColor("#ffffff"))
            p.drawText(QRectF(head.x() - 8, head.y() - 8, 16, 16), Qt.AlignmentFlag.AlignCenter, text)

    def _paint_issues(self, p: QPainter) -> None:
        size = max(3.5, min(6.0, self.view.pixels(GRID) * 0.7))
        for issue in self.sheet.erc.issues:
            if issue.severity is not Severity.INFO:
                self.issue_marker(p, issue, self.marked is not None and issue.key == self.marked.key, size)
