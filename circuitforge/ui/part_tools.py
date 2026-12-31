"""Tools of the symbol and footprint editors."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QPainter

from ..core import part_model as pm
from ..core.geometry import Point, dist
from ..core.model import PadDef, PadKind, PadShape
from ..core.part_model import DrawItem, PadItem, PinItem
from ..core.schematic import GRID, PinDef
from ..core.units import mm
from .tools import CLOSE_PIXELS, SelectTool, Tool

if TYPE_CHECKING:
    from .base_canvas import ToolEvent
    from .part_canvas import PartCanvas

GHOST = "zz-ghost"  # sorts after every real object


class PartSelectTool(SelectTool):
    canvas: PartCanvas

    def _drag_origin(self, e: ToolEvent) -> Point:
        for hit in self.canvas.hits(e.raw):
            item = self.model.design.objects[hit.id]
            if hit.id in self.model.selection:
                if isinstance(item, PadItem):
                    return (item.pad.x, item.pad.y)
                if isinstance(item, PinItem):
                    return (item.pin.x, item.pin.y)
                return min(item.points, key=lambda q: dist(q, e.raw))
        return self.canvas.to_grid(e.raw)

    def _delta(self) -> tuple[int, int]:
        assert self.start and self.now
        raw = tuple(self.anchor[i] + self.now.raw[i] - self.start.raw[i] for i in (0, 1))
        # Pins have to stay on the grid of the schematic, whatever the drawing grid is.
        objects = self.model.design.objects
        pins = any(isinstance(objects.get(k), PinItem) for k in self.model.selection)
        step = GRID if pins else self.canvas.grid
        dx, dy = (round(raw[i] / step) * step - self.anchor[i] for i in (0, 1))
        if self.now.modifiers & Qt.KeyboardModifier.ShiftModifier:
            dx, dy = (dx, 0) if abs(dx) >= abs(dy) else (0, dy)
        return dx, dy

    def _moved(self, dx: int, dy: int) -> pm.ItemChanges:
        return pm.move(self.model.design, self.model.selection, dx, dy)

    def _pulled(self, e: ToolEvent) -> DrawItem:
        assert isinstance(self.shape, DrawItem) and self.handle
        i = self.handle.index
        points = list(self.shape.points)
        closed = len(points) > 2 and points[0] == points[-1]
        points[i] = self.canvas.to_grid(e.raw)
        if closed and i in (0, len(points) - 1):
            points[0] = points[-1] = points[i]
        return replace(self.shape, points=tuple(points))

    def release(self, e: ToolEvent) -> None:
        if self.mode != "handle":
            super().release(e)
            return
        self.mode, self.preview = "", {}
        if self.start and (e.screen - self.start.screen).manhattanLength() >= 5:
            changed = self._pulled(e)
            self.model.run("Move corner", {changed.id: changed})
        self.start = None

    def double_click(self, e: ToolEvent) -> None:
        self.press(e)


class PartTool(Tool):
    canvas: PartCanvas

    def cursor_now(self) -> Point:
        return self.canvas.to_grid(self.canvas.cursor_board_point())


class PadTool(PartTool):
    name = "pad"
    hint = "Click to place pads. They count on by themselves. R rotates, Esc stops."

    def __init__(self, canvas: PartCanvas) -> None:
        super().__init__(canvas)
        self.at = self.cursor_now()
        self.turned = False
        self._refresh()

    def _refresh(self) -> None:
        design = self.model.design
        base = self.canvas.last_pad or PadDef("", 0, 0, mm(1.5), mm(1.5), PadShape.ROUNDRECT, PadKind.SMD)
        if self.turned:
            base = replace(base, width=base.height, height=base.width)
        number = "" if base.kind is PadKind.HOLE else pm.next_number(i.pad.number for i in design.pads)
        self.pad = replace(base, number=number, name="", x=self.at[0], y=self.at[1])
        self.preview = {GHOST: PadItem(GHOST, self.pad)}

    def move(self, e: ToolEvent) -> None:
        self.at = e.point
        self._refresh()

    def press(self, e: ToolEvent) -> None:
        self.move(e)
        ids, changes = pm.add(self.model.design, PadItem("", self.pad))
        if self.model.run(f"Place pad {self.pad.number}".strip(), changes):
            self.model.select(ids)
        self._refresh()

    def double_click(self, e: ToolEvent) -> None:
        pass  # avoids a second pad on the first

    def command(self, name: str) -> bool:
        if name not in ("rotate", "rotate_cw"):
            return False
        self.turned = not self.turned
        self._refresh()
        return True


class PinTool(PartTool):
    name = "pin"
    hint = "Click where wires will connect. The pin points to the body. R rotates, Esc stops."

    def __init__(self, canvas: PartCanvas) -> None:
        super().__init__(canvas)
        self.at = self.cursor_now()
        self._refresh()

    def _refresh(self) -> None:
        self.at = tuple(round(v / GRID) * GRID for v in self.at)
        base = self.canvas.last_pin or PinDef("", "", 0, 0, 0, 2 * GRID)
        number = pm.next_number(i.pin.number for i in self.model.design.pins)
        self.pin = replace(base, number=number, name="", x=self.at[0], y=self.at[1])
        self.preview = {GHOST: PinItem(GHOST, self.pin)}

    def move(self, e: ToolEvent) -> None:
        self.at = e.raw
        self._refresh()

    def press(self, e: ToolEvent) -> None:
        self.move(e)
        ids, changes = pm.add(self.model.design, PinItem("", self.pin))
        if self.model.run(f"Place pin {self.pin.number}", changes):
            self.model.select(ids)
        self._refresh()

    def double_click(self, e: ToolEvent) -> None:
        pass

    def command(self, name: str) -> bool:
        if name not in ("rotate", "rotate_cw"):
            return False
        turn = 90 if name == "rotate" else 270
        self.canvas.last_pin = replace(self.pin, angle=(self.pin.angle + turn) % 360)
        self._refresh()
        return True

    def cursor_point(self, e: ToolEvent) -> Point:
        return self.at


class DrawTool(PartTool):
    """Collects points until they make a shape."""

    label = ""

    def __init__(self, canvas: PartCanvas) -> None:
        super().__init__(canvas)
        self.points: list[Point] = []

    @property
    def busy(self) -> bool:
        return bool(self.points)

    def shape(self, points: list[Point]) -> DrawItem | None:
        """What the points make, or None while something is missing."""
        raise NotImplementedError

    def complete(self, points: list[Point]) -> bool:
        raise NotImplementedError

    def move(self, e: ToolEvent) -> None:
        shape = self.shape([*self.points, e.point]) if self.points else None
        self.preview = {GHOST: replace(shape, id=GHOST)} if shape else {}

    def press(self, e: ToolEvent) -> None:
        if self.points and e.point == self.points[-1]:
            return
        self.points.append(e.point)
        if self.complete(self.points):
            self.finish()

    def finish(self) -> None:
        shape = self.shape(self.points)
        self.points, self.preview = [], {}
        if shape:
            ids, changes = pm.add(self.model.design, shape)
            if self.model.run(f"Draw {self.label}", changes):
                self.model.select(ids)

    def cancel(self) -> bool:
        busy = self.busy
        self.points, self.preview = [], {}
        return busy

    def key(self, key: int) -> bool:
        if key == Qt.Key.Key_Backspace and self.points:
            self.points.pop()
            self.preview = {}
            return True
        return False

    def reference_point(self) -> Point | None:
        return self.points[-1] if self.points else None


class LineTool(DrawTool):
    name = "line"
    label = "line"
    hint = "Click corner by corner. Click the first corner to close the shape. Enter or a double-click ends, Backspace steps back."

    def shape(self, points: list[Point]) -> DrawItem | None:
        kept = [p for i, p in enumerate(points) if i == 0 or p != points[i - 1]]
        return DrawItem("", tuple(kept)) if len(kept) > 1 else None

    def complete(self, points: list[Point]) -> bool:
        return len(points) > 2 and points[-1] == points[0]

    def _near_start(self, at: QPointF) -> bool:
        if len(self.points) < 3:
            return False
        return (self.canvas.view.to_screen(self.points[0]) - at).manhattanLength() < CLOSE_PIXELS

    def press(self, e: ToolEvent) -> None:
        if self._near_start(e.screen):
            self.points.append(self.points[0])
            self.finish()
        else:
            super().press(e)

    def double_click(self, e: ToolEvent) -> None:
        if self.points:
            super().press(e)
            if self.points:
                self.finish()

    def key(self, key: int) -> bool:
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.points:
            self.finish()
            return True
        return super().key(key)

    def paint(self, p: QPainter) -> None:
        if len(self.points) > 2:
            self._marker(p, self.points[0], self._color("accent"))


class RectTool(DrawTool):
    name = "rect"
    label = "rectangle"
    hint = "Click one corner, then the opposite one."

    def shape(self, points: list[Point]) -> DrawItem | None:
        if len(points) < 2:
            return None
        (x0, y0), (x1, y1) = points[0], points[-1]
        if x0 == x1 or y0 == y1:
            return None
        return DrawItem("", ((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)))

    def complete(self, points: list[Point]) -> bool:
        return len(points) == 2

    def release(self, e: ToolEvent) -> None:
        """Dragging from corner to corner works as well."""
        if len(self.points) == 1 and self.shape([*self.points, e.point]):
            self.press(e)


class CircleTool(DrawTool):
    name = "circle"
    label = "circle"
    hint = "Click the middle, then a point on the circle."

    def shape(self, points: list[Point]) -> DrawItem | None:
        radius = round(dist(points[0], points[-1]))
        return DrawItem("", (points[0],), radius) if radius else None

    def complete(self, points: list[Point]) -> bool:
        return len(points) == 2

    def release(self, e: ToolEvent) -> None:
        if len(self.points) == 1 and e.point != self.points[0]:
            self.press(e)


class ArcTool(DrawTool):
    name = "arc"
    label = "arc"
    hint = "Click both ends of the arc, then a point on it."

    def shape(self, points: list[Point]) -> DrawItem | None:
        if len(points) == 2:
            return DrawItem("", tuple(points)) if points[0] != points[1] else None
        if len(points) < 3 or points[0] == points[1]:
            return None
        return DrawItem("", pm.arc_through(points[0], points[1], points[2]))

    def complete(self, points: list[Point]) -> bool:
        return len(points) == 3


PART_TOOLS: dict[str, type[PartTool] | type[PartSelectTool]] = {
    "select": PartSelectTool,
    "pad": PadTool,
    "pin": PinTool,
    "line": LineTool,
    "rect": RectTool,
    "circle": CircleTool,
    "arc": ArcTool,
}
