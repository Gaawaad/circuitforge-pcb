"""Schematic editing tools. They follow the same rules as the board tools."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter

from ..core import sheet_ops
from ..core.geometry import Point
from ..core.netlist import on_wire
from ..core.ops import OperationError
from ..core.schematic import GRID, Label, Schematic, SymbolDef, Wire
from .sheet_render import pin_direction
from .tools import SelectTool, Tool

if TYPE_CHECKING:
    from .base_canvas import ToolEvent
    from .sheet_canvas import SheetCanvas


def touches_something(sch: Schematic, p: Point) -> bool:
    """Whether a wire ending here would connect."""
    if any(s.pin_position(pin) == p for s in sch.symbols for pin in s.symbol.pins):
        return True
    return any(on_wire(p, w) for w in sch.wires) or any(x.position == p for x in sch.labels)


class SheetSelectTool(SelectTool):
    canvas: SheetCanvas
    _last: tuple[object, sheet_ops.SheetChanges] | None = None

    def _drag_origin(self, e: ToolEvent) -> Point:
        for hit in self.canvas.hits(e.raw):
            obj = self.model.design.objects[hit.id]
            if hit.id in self.model.selection and hasattr(obj, "position"):
                return obj.position
        return self.canvas.to_grid(e.raw)

    def _moved(self, dx: int, dy: int) -> sheet_ops.SheetChanges:
        # Keeping wires attached takes a while on large sheets, so only work it out for new places.
        design = self.model.design
        key = (id(design), design.revision, frozenset(self.model.selection), dx, dy, self.state.follow)
        if self._last is None or self._last[0] != key:
            self._last = (key, sheet_ops.move(design, self.model.selection, dx, dy, self.state.follow))
        return self._last[1]

    def _run_move(self, label: str, dx: int, dy: int) -> None:
        self.model.rearrange(label, lambda: self._moved(dx, dy))

    def double_click(self, e: ToolEvent) -> None:
        """Double-click on a label changes its text."""
        hits = self.canvas.hits(e.raw)
        label = self.model.design.objects.get(hits[0].id) if hits else None
        if not isinstance(label, Label):
            return self.press(e)
        text = self.canvas.ask_text("Net label", "Net name:", label.text)
        if text is not None:
            self.model.run("Rename label", lambda: sheet_ops.set_label(self.model.design, label.id, text))
        return None


class SheetTool(Tool):
    canvas: SheetCanvas

    def __init__(self, canvas: SheetCanvas) -> None:
        super().__init__(canvas)
        self.sheet = canvas.sheet

    def cursor_now(self) -> Point:
        return self.canvas.to_grid(self.canvas.cursor_board_point())


class SymbolTool(SheetTool):
    name = "place"
    hint = "Click to place. R rotates, F mirrors, Esc stops."

    def __init__(self, canvas: SheetCanvas, symbol: SymbolDef, properties: tuple[tuple[str, str], ...] = ()) -> None:
        super().__init__(canvas)
        self.symbol, self.properties = symbol, properties
        self.rotation = 0
        self.mirrored = False
        self._refresh(self.cursor_now())

    def _new(self, at: Point) -> tuple[str, sheet_ops.SheetChanges]:
        return sheet_ops.add_symbol(
            self.sheet.design,
            self.symbol,
            at,
            self.rotation,
            self.mirrored,
            self.sheet.number_parts,
            self.properties,
            self.sheet.page,
        )

    def _refresh(self, at: Point) -> None:
        self.at = at
        self.preview = self._new(at)[1]

    def move(self, e: ToolEvent) -> None:
        self._refresh(e.point)

    def press(self, e: ToolEvent) -> None:
        key, changes = self._new(e.point)
        if self.sheet.run(f"Place {self.symbol.name}", changes):
            self.sheet.select({key})
        self._refresh(e.point)

    def double_click(self, e: ToolEvent) -> None:
        pass  # avoids stacking a second part on the first

    def command(self, name: str) -> bool:
        if name in ("rotate", "rotate_cw"):
            self.rotation = (self.rotation + (90 if name == "rotate" else 270)) % 360
        elif name == "flip":
            self.mirrored = not self.mirrored
        else:
            return False
        self._refresh(self.at)
        return True


class WireTool(SheetTool):
    name = "wire"
    hint = (
        "Click a pin or wire to start. Click to add corners, / swaps the corner, Backspace steps back. "
        "The wire ends on a pin or wire, or with Enter or a double-click."
    )

    def __init__(self, canvas: SheetCanvas) -> None:
        super().__init__(canvas)
        self._reset()

    def _reset(self) -> None:
        self.corners: list[list[Point]] = []  # the points added by each click
        self.at: Point | None = None
        self.swap = False

    @property
    def busy(self) -> bool:
        return bool(self.corners)

    def _fixed(self) -> list[Point]:
        return [p for step in self.corners for p in step]

    def _next(self, end: Point) -> list[Point]:
        """Points from the last corner to the cursor, around one bend."""
        points = self._fixed()
        start = points[-1]
        if start == end:
            return []
        if start[0] == end[0] or start[1] == end[1]:
            return [end]
        horizontal = True
        if len(points) > 1:
            horizontal = points[-2][0] == start[0]  # turn at each corner
        elif inward := self._inward(start):
            # Leave a pin along its own direction, but never back through the symbol.
            horizontal = bool(inward[0])
            if inward[0] * (end[0] - start[0]) + inward[1] * (end[1] - start[1]) > 0:
                horizontal = not horizontal
        ways = {True: [(end[0], start[1]), end], False: [(start[0], end[1]), end]}
        if len(self.pins_on([start, *ways[horizontal]])) > len(self.pins_on([start, *ways[not horizontal]])):
            horizontal = not horizontal
        return ways[horizontal != self.swap]

    def _inward(self, at: Point) -> tuple[int, int] | None:
        """Direction from a pin at this point to its symbol."""
        for s in self.sheet.shown.symbols:
            for pin in s.symbol.pins:
                if s.pin_position(pin) == at:
                    return pin_direction(s, pin)
        return None

    def pins_on(self, path: list[Point]) -> list[Point]:
        """Pins that a path would touch between its two ends."""
        wires = [w for w in sheet_ops.add_wires(path).values() if isinstance(w, Wire)]
        pins = {s.pin_position(p) for s in self.sheet.shown.symbols for p in s.symbol.pins}
        return [p for p in pins - {path[0], path[-1]} if any(on_wire(p, w) for w in wires)]

    def press(self, e: ToolEvent) -> None:
        self.at = e.point
        if not self.corners:
            self.corners = [[e.point]]
            return
        step = self._next(e.point)
        if not step:
            return
        self.corners.append(step)
        self.swap = False
        if touches_something(self.sheet.shown, e.point):
            self._finish()

    def _finish(self) -> None:
        points = self._fixed()
        self._reset()
        if len(points) > 1:
            self.sheet.run("Draw wire", sheet_ops.add_wires(points, self.sheet.page))

    def move(self, e: ToolEvent) -> None:
        self.at = e.point

    def double_click(self, e: ToolEvent) -> None:
        if self.busy:
            self._finish()

    def key(self, key: int) -> bool:
        if not self.busy:
            return False
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if self.at:
                self.corners.append(self._next(self.at))
            self._finish()
        elif key == Qt.Key.Key_Backspace:
            self.corners.pop()
        elif key == Qt.Key.Key_Slash:
            self.swap = not self.swap
        else:
            return False
        return True

    def command(self, name: str) -> bool:
        if self.busy and name in ("undo", "delete"):
            self.corners.pop()
            return True
        return self.busy

    def cancel(self) -> bool:
        busy = self.busy
        self._reset()
        return busy

    def reference_point(self) -> Point | None:
        return self._fixed()[-1] if self.busy else None

    def paint(self, p: QPainter) -> None:
        if self.at is None:
            return
        if self.busy:
            points = self._fixed()
            path = [*points, *self._next(self.at)]
            self._path(p, path, self.canvas.renderer.color("wire"), 2)
            for pin in self.pins_on(path):
                self._marker(p, pin, self._color("warning"))
        if touches_something(self.sheet.shown, self.at):
            self._marker(p, self.at, self._color("accent"))


class LabelTool(SheetTool):
    name = "label"
    hint = "Click a wire or pin to name its net. R rotates, Esc stops."

    def __init__(self, canvas: SheetCanvas, text: str) -> None:
        super().__init__(canvas)
        self.text = sheet_ops.clean_name(text)
        self.rotation = 0
        self._refresh(self.cursor_now())

    def _refresh(self, at: Point) -> None:
        self.at = at
        self.preview = {"ghost": Label("ghost", at, self.text, self.rotation)}

    def move(self, e: ToolEvent) -> None:
        self._refresh(e.point)

    def press(self, e: ToolEvent) -> None:
        self.sheet.run(f"Label {self.text}", sheet_ops.add_label(e.point, self.text, self.rotation, self.sheet.page))

    def double_click(self, e: ToolEvent) -> None:
        pass

    def command(self, name: str) -> bool:
        if name not in ("rotate", "rotate_cw", "flip"):
            return False
        self.rotation = (self.rotation + {"rotate": 90, "rotate_cw": 270, "flip": 180}[name]) % 360
        self._refresh(self.at)
        return True


class _MarkTool(SheetTool):
    """Adds a mark at a point, or takes it away again."""

    def __init__(self, canvas: SheetCanvas) -> None:
        super().__init__(canvas)
        self.at: Point | None = None

    def move(self, e: ToolEvent) -> None:
        self.at = e.point

    def double_click(self, e: ToolEvent) -> None:
        pass

    def _change(self, at: Point) -> sheet_ops.SheetChanges:
        raise NotImplementedError

    def press(self, e: ToolEvent) -> None:
        self.sheet.run(self.label, lambda: self._change(e.point))

    label = ""

    def paint(self, p: QPainter) -> None:
        if self.at is None:
            return
        try:
            self._change(self.at)
            self._marker(p, self.at, self._color("accent"))
        except OperationError:
            self._marker(p, self.at, self._color("muted"))


class JunctionTool(_MarkTool):
    name = "junction"
    label = "Junction"
    hint = "Click where two wires cross to join them, or click a junction to remove it. Esc stops."

    def _change(self, at: Point) -> sheet_ops.SheetChanges:
        return sheet_ops.toggle_junction(self.sheet.design, at, self.sheet.page)


class NoConnectTool(_MarkTool):
    name = "no_connect"
    label = "No-connect mark"
    hint = "Click a pin that stays open on purpose. Click it again to remove the mark. Esc stops."

    def _change(self, at: Point) -> sheet_ops.SheetChanges:
        return sheet_ops.toggle_no_connect(self.sheet.design, at, self.sheet.page)


class ProbeTool(SheetTool):
    name = "probe"
    hint = "Click a wire or pin for its voltage, or a part for its current. Click again to remove the probe. Esc stops."

    def press(self, e: ToolEvent) -> None:
        if not self.canvas.probe_clicked(e.raw, max(self.canvas.view.nm(6), GRID / 2)):
            self.sheet.message.emit("Nothing to measure here. Click a wire, a pin or a part", True)

    def double_click(self, e: ToolEvent) -> None:
        pass
