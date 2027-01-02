"""Editing tools. A tool turns mouse and keyboard input into undoable edits.

A tool never changes the board while the user is still deciding: work in
progress lives in the tool, and :attr:`Tool.preview` shows it on the canvas.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Iterable
from dataclasses import replace
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QPointF, QRectF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPen, QPolygonF

from ..core import ops
from ..core.avoiding import Avoider, Search, Surroundings
from ..core.edge import circle, fitted, slot
from ..core.geometry import Point, Shape, bbox_of, dist, normalize_angle, point_segment_distance
from ..core.model import (
    OUTLINE_ID,
    Changes,
    Component,
    Cutout,
    FootprintDef,
    Layer,
    Outline,
    SilkText,
    Trace,
    Via,
    Zone,
    new_id,
)
from ..core.routing import Crowding, ObstacleMap, corner_path, path_shapes

if TYPE_CHECKING:
    from .base_canvas import ToolEvent
    from .canvas import BoardCanvas
    from .render import Handle
    from .state import AppState

CLOSE_PIXELS = 10
#: Seconds that the search for a way may take while the mouse moves, in each part after that, and altogether.
SEARCH_MOVE, SEARCH_PART, SEARCH_MOST = 0.03, 0.02, 2.0


class Tool:
    name = ""
    hint = ""
    cursor = Qt.CursorShape.CrossCursor

    def __init__(self, canvas: BoardCanvas) -> None:
        self.canvas = canvas
        self.state = canvas.state
        self.model = canvas.model
        self.preview: Changes = {}

    @property
    def busy(self) -> bool:
        """Whether an operation is half finished."""
        return False

    def press(self, e: ToolEvent) -> None: ...
    def move(self, e: ToolEvent) -> None: ...
    def release(self, e: ToolEvent) -> None: ...

    def double_click(self, e: ToolEvent) -> None:
        self.press(e)

    def key(self, key: int) -> bool:
        return False

    def cancel(self) -> bool:
        """Drop work in progress. Returns False if there was none."""
        return False

    def command(self, name: str) -> bool:
        """Offer an editing command to the tool first. True means it was handled."""
        return self.busy

    def paint(self, p: QPainter) -> None: ...

    def cursor_point(self, e: ToolEvent) -> Point:
        return e.point

    def reference_point(self) -> Point | None:
        """Start of the distance shown in the status bar."""
        return None

    # shared drawing helpers

    def _color(self, role: str) -> QColor:
        return QColor(getattr(self.canvas.palette_.theme, role))

    def _path(
        self,
        p: QPainter,
        points: list[Point],
        color: QColor,
        width: float = 1.5,
        closed: bool = False,
        style: Qt.PenStyle = Qt.PenStyle.SolidLine,
    ) -> None:
        p.setPen(QPen(color, width, style, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        p.setBrush(Qt.BrushStyle.NoBrush)
        poly = QPolygonF([self.canvas.view.to_screen(q) for q in points])
        if closed:
            p.drawPolygon(poly)
        else:
            p.drawPolyline(poly)

    def _marker(self, p: QPainter, at: Point, color: QColor) -> None:
        c = self.canvas.view.to_screen(at)
        p.setPen(QPen(color, 1.5))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(c, 6, 6)


class SelectTool(Tool):
    name = "select"
    hint = "Click to select, drag to move, drag on empty space to select an area. Shift adds to the selection."
    cursor = Qt.CursorShape.ArrowCursor

    def __init__(self, canvas: BoardCanvas) -> None:
        super().__init__(canvas)
        self.mode = ""  # "", "pressed", "drag", "window", "handle"
        self.start: ToolEvent | None = None
        self.now: ToolEvent | None = None
        self.was_selected = False
        self.anchor: Point = (0, 0)
        self.handle: Handle | None = None
        self.shape: Outline | Cutout | Zone | None = None  # whose handle is being moved
        self.valid = True

    @property
    def busy(self) -> bool:
        return self.mode in ("drag", "window", "handle")

    def press(self, e: ToolEvent) -> None:
        self.start = self.now = e
        grabbed = self.canvas.handle_at(e.screen)
        if grabbed is not None and (not e.extend or grabbed[1].kind == "round"):
            (self.shape, self.handle), self.mode = grabbed, "handle"
            return
        under = self.canvas.hits(e.raw)
        hits = self.canvas.pickable(under)
        if under and not hits:
            self.state.message.emit(self.state.left_out_text, False)
        # The outline and zones only move when they were selected on purpose.
        current = next((h for h in hits if h.id in self.model.selection), None)
        target = current or (hits[0] if hits else None)
        self.was_selected = current is not None
        self.mode = "pressed" if target else "window"
        if target and not self.was_selected:
            pad = (target.id, target.pad.number) if target.pad else None
            self.model.select(self.model.selection | {target.id} if e.extend else {target.id}, pad)

    def _drag_origin(self, e: ToolEvent) -> Point:
        """The point of the dragged group that lands on the grid."""
        hits = self.canvas.hits(e.raw)
        for hit in hits:
            obj = self.state.board.objects[hit.id]
            if hit.id in self.model.selection and isinstance(obj, (Component, Via, SilkText)):
                return obj.position
            if hit.id in self.model.selection and isinstance(obj, Trace):
                return min((obj.start, obj.end), key=lambda q: dist(q, e.raw))
        return self.canvas.to_grid(e.raw)

    def _moved(self, dx: int, dy: int) -> Changes:
        return ops.move(self.state.board, self.model.selection, dx, dy, follow=self.state.follow)

    def _run_move(self, label: str, dx: int, dy: int) -> None:
        self.model.run(label, lambda: self._moved(dx, dy))

    def _delta(self) -> tuple[int, int]:
        assert self.start and self.now
        x = self.anchor[0] + self.now.raw[0] - self.start.raw[0]
        y = self.anchor[1] + self.now.raw[1] - self.start.raw[1]
        gx, gy = self.canvas.to_grid((x, y))
        dx, dy = gx - self.anchor[0], gy - self.anchor[1]
        if self.now.modifiers & Qt.KeyboardModifier.ShiftModifier:  # lock to one axis
            dx, dy = (dx, 0) if abs(dx) >= abs(dy) else (0, dy)
        return dx, dy

    def move(self, e: ToolEvent) -> None:
        self.now = e
        if self.mode == "pressed":
            assert self.start
            if (e.screen - self.start.screen).manhattanLength() < 5:
                return
            chosen = [self.state.board.objects.get(k) for k in self.model.selection]
            if not self.was_selected and all(isinstance(o, (Outline, Zone)) for o in chosen):
                # Dragging across a zone selects what lies on it.
                if any(isinstance(o, Zone) for o in chosen):
                    self.model.select(())
                    self.mode = "window"
                return
            self.anchor = self._drag_origin(self.start)
            self.mode = "drag"
        if self.mode == "drag":
            self.preview = self._moved(*self._delta())
        elif self.mode == "handle":
            changed = self._pulled(e)
            self.preview = {changed.id: changed}

    def _pulled(self, e: ToolEvent) -> Any:
        """The shape with its handle where the mouse is."""
        shape, handle, at = self.shape, self.handle, self.canvas.to_grid(e.raw)
        assert shape and handle and self.start
        i = handle.index
        if isinstance(shape, Zone):
            return replace(shape, points=(*shape.points[:i], at, *shape.points[i + 1 :]))
        if shape.is_circle:
            x0, y0, x1, y1 = bbox_of(shape.corners)
            middle = ((x0 + x1) // 2, (y0 + y1) // 2)
            radius = max(abs(at[0] - middle[0]), abs(at[1] - middle[1]))
            corners, radii = circle(middle, max(radius, 1))
            return replace(shape, corners=corners, radii=radii)
        if handle.kind == "round":
            return replace(shape, radii=self._radii(shape, i, e))
        corners = list(shape.corners)
        if handle.kind == "corner":
            corners[i] = at
        else:
            k = (i + 1) % len(corners)
            (ax, ay), (bx, by) = corners[i], corners[k]
            size = dist(corners[i], corners[k])
            nx, ny = (ay - by) / size, (bx - ax) / size  # straight away from the side
            far = (at[0] - ax) * nx + (at[1] - ay) * ny
            corners[i] = (ax + round(far * nx), ay + round(far * ny))
            corners[k] = (bx + round(far * nx), by + round(far * ny))
        return replace(shape, corners=tuple(corners))

    def _radii(self, shape: Outline | Cutout, i: int, e: ToolEvent) -> tuple[int, ...]:
        """The radius that belongs to this place of the mouse: for all corners, or with Shift for one."""
        assert self.handle and self.start
        corner = self.canvas.view.to_screen(shape.corners[i])
        way = self.handle.at - corner
        size = math.hypot(way.x(), way.y())
        moved = e.screen - self.start.screen
        far = (moved.x() * way.x() + moved.y() * way.y()) / size
        n = len(shape.corners)
        a, b = (dist(shape.corners[i], shape.corners[k % n]) for k in (i - 1, i + 1))
        (px, py), (cx, cy), (qx, qy) = shape.corners[i - 1], shape.corners[i], shape.corners[(i + 1) % n]
        cosine = ((px - cx) * (qx - cx) + (py - cy) * (qy - cy)) / (a * b)
        half = math.sqrt(max(1e-6, (1 - cosine) / 2))
        old = fitted(shape.corners, shape.radius_list)[i]
        step = min(self.state.grid, 500_000)
        # The handle follows the curve, which moves away from the corner by this much.
        wanted = max(0, round((old + self.canvas.view.nm(far) / max(0.2, 1 / half - 1)) / step) * step)
        one = bool(e.modifiers & Qt.KeyboardModifier.ShiftModifier)
        radii = tuple(wanted if k == i or not one else r for k, r in enumerate(shape.radius_list))
        most = int(max(fitted(shape.corners, radii)))
        return tuple(min(r, most) if r == wanted else r for r in radii)

    def release(self, e: ToolEvent) -> None:
        self.now = e
        mode, self.mode, self.preview = self.mode, "", {}
        state = self.model
        if self.start is None:
            return
        moved = (e.screen - self.start.screen).manhattanLength() >= 5
        if mode == "drag":
            delta = self._delta()
            count = len(state.selection)
            self._run_move("Move" if count == 1 else f"Move {count} objects", *delta)
        elif mode == "handle" and moved:
            changed = self._pulled(e)
            assert self.handle
            what = {Outline: "outline", Cutout: "cut-out", Zone: "zone"}[type(changed)]
            label = f"Round {what} corners" if self.handle.kind == "round" else f"Move {what} {self.handle.kind}"
            points = changed.points if isinstance(changed, Zone) else changed.corners
            radii = None if isinstance(changed, Zone) else changed.radii
            self.state.run(label, lambda: ops.set_corners(self.state.board, changed.id, points, radii))
        elif mode == "window":
            if moved:
                self.canvas.pick(self.canvas.selection_in(self.start.raw, e.raw), e.extend)
            elif not e.extend:
                state.select(())
        elif mode == "pressed" and not moved and self.was_selected:
            self._click_again(e)
        self.start = None

    def _click_again(self, e: ToolEvent) -> None:
        """Click on something already selected: toggle, narrow down, or step to what lies beneath."""
        hits = self.canvas.pickable(self.canvas.hits(e.raw))
        state = self.model
        index = next((i for i, h in enumerate(hits) if h.id in state.selection), None)
        if index is None:
            return
        if e.extend:
            state.select(state.selection - {hits[index].id})
            return
        if len(state.selection) == 1:
            pad = hits[index].pad
            if pad and state.focus_pad != (hits[index].id, pad.number):
                state.select(state.selection, (hits[index].id, pad.number))
                return
            index = (index + 1) % len(hits)
        hit = hits[index]
        state.select({hit.id}, (hit.id, hit.pad.number) if hit.pad else None)

    def double_click(self, e: ToolEvent) -> None:
        if text := self.canvas.text_at(e.raw):
            self.canvas.textRequested.emit(text)
        else:
            self.press(e)

    def cancel(self) -> bool:
        busy = self.busy
        self.mode, self.preview, self.start = "", {}, None
        return busy

    def cursor_point(self, e: ToolEvent) -> Point:
        if self.mode == "drag":
            dx, dy = self._delta()
            return (self.anchor[0] + dx, self.anchor[1] + dy)
        return self.canvas.to_grid(e.raw)

    def reference_point(self) -> Point | None:
        return self.anchor if self.mode == "drag" else None

    def paint(self, p: QPainter) -> None:
        if self.mode == "window" and self.start and self.now:
            a, b = self.start.screen, self.now.screen
            enclosed = b.x() >= a.x()
            color = self._color("accent")
            fill = QColor(color)
            fill.setAlphaF(0.12)
            p.setPen(QPen(color, 1, Qt.PenStyle.SolidLine if enclosed else Qt.PenStyle.DashLine))
            p.setBrush(fill)
            p.drawRect(QRectF(a, b).normalized())
        elif self.mode == "drag" and self.now:
            dx, dy = self._delta()
            self.canvas.label(p, self.now.screen, f"ΔX {self.state.fmt(dx)}\nΔY {self.state.fmt(dy)}")
        elif self.mode == "handle" and self.now and self.handle and self.preview:
            (changed,) = self.preview.values()
            if isinstance(changed, (Outline, Cutout)):
                if self.handle.kind == "round":
                    text = f"R {self.state.fmt(changed.radius_list[self.handle.index])}"
                else:
                    text = size_text(changed, self.state)
                self.canvas.label(p, self.now.screen, text)


class PlaceTool(Tool):
    name = "place"
    hint = "Click to place. R rotates, F changes side, Esc stops."

    def __init__(self, canvas: BoardCanvas, footprint: FootprintDef) -> None:
        super().__init__(canvas)
        self.footprint = footprint
        self.rotation = 0.0
        self.side = self.state.active_layer
        self.at: Point | None = None
        self._refresh(canvas.to_grid(canvas.cursor_board_point()))

    def _refresh(self, at: Point) -> None:
        self.at = at
        taken = {c.ref for c in self.state.board.components}
        ghost = Component(
            "ghost",
            ops.next_reference(self.footprint.prefix, taken),
            "",
            self.footprint,
            at,
            normalize_angle(self.rotation),
            self.side,
        )
        self.preview = {"ghost": ghost}

    def move(self, e: ToolEvent) -> None:
        self._refresh(self.canvas.to_grid(e.raw))

    def press(self, e: ToolEvent) -> None:
        at = self.canvas.to_grid(e.raw)
        key, changes = ops.add_component(self.state.board, self.footprint, at, self.rotation, self.side)
        if self.state.run(f"Place {self.footprint.name}", changes):
            self.state.select({key})
        self._refresh(at)

    def double_click(self, e: ToolEvent) -> None:
        pass  # avoids stacking a second part on the first

    def command(self, name: str) -> bool:
        if name in ("rotate", "rotate_cw"):
            self.rotation += 90 if name == "rotate" else -90
        elif name == "flip":
            self.side = self.side.other
        else:
            return False
        if self.at:
            self._refresh(self.at)
        return True


class RouteTool(Tool):
    name = "route"
    hint = (
        "Click a pad to start. Click to add corners, V adds a via, / swaps the corner, "
        "Backspace steps back, Enter or double-click ends, Esc cancels."
    )

    def __init__(self, canvas: BoardCanvas) -> None:
        super().__init__(canvas)
        self._timer = QTimer(canvas, singleShot=True, interval=0)
        self._timer.timeout.connect(self._search_on)
        self._pads_of: tuple[object, list[tuple[Point, int]]] = (None, [])
        self._reset()

    def _reset(self) -> None:
        self.net: str | None = None
        self.steps: list[list[Trace | Via]] = []  # copper added by each click
        self.origins: list[tuple[Point, Layer]] = []  # where each step began
        self.last: Point | None = None
        self.start_owner: str | None = None
        self.start_shape: list[Shape] = []
        self.target: Point | None = None
        self.pending: list[Point] = []
        self.blocked: str | None = None
        self.crowded: Crowding | None = None
        self.swap = False
        self.obstacles: ObstacleMap | None = None
        self.search: Search | None = None  # for a way around obstacles, while it takes longer
        self.searched = 0.0  # seconds
        self.lost = False  # whether there is no way around
        self.around: tuple[str | None, Surroundings] | None = None
        self.room: tuple[object, Avoider] | None = None
        self._timer.stop()

    @property
    def busy(self) -> bool:
        return self.last is not None

    @property
    def layer(self) -> Layer:
        return self.state.active_layer

    @property
    def width(self) -> int:
        """The chosen width, or more where the net's rules ask for it."""
        return max(self.state.trace_width, self.state.board.net_limits(self.net).trace_width or 0)

    @property
    def via_size(self) -> tuple[int, int]:
        return via_for(self.state, self.net)

    def _look(self) -> None:
        """Find out what the pending trace would touch or come too close to."""
        shapes = path_shapes(self.pending, self.width)
        self.blocked = self._obstacle(shapes, {self.layer})
        self.crowded = None
        if not self.blocked and self.obstacles:
            found = [c for s in shapes if (c := self.obstacles.crowding(s, {self.layer}, self.net))]
            self.crowded = min(found, key=lambda c: c.gap - c.needed, default=None)

    def _say(self, text: str, error: bool = True) -> None:
        self.state.message.emit(text, error)

    def move(self, e: ToolEvent) -> None:
        self.target = e.point
        if self.last is None:
            return
        self._aim(e.point)

    def _aim(self, at: Point) -> None:
        """Work out the trace from the last corner to a point, around obstacles if that is wanted."""
        assert self.last is not None
        self.search, self.lost = None, False
        self._timer.stop()
        self.pending = corner_path(self.last, at, self.state.corner_mode, self.swap)
        if not self.state.go_around:
            self._look()
            return
        on_copper = self._may_end(at)
        room = self._room(self.width, (self.layer,), (self.last, at) if on_copper else (self.last,))
        goal = at if on_copper else room.spot(at)
        if goal is None:
            self.lost = True
            self._look()
            return
        self.search, self.searched = Search(room, self.last, goal, self.state.corner_mode, self.swap), 0.0
        self._go_on(SEARCH_MOVE)

    def _room(self, width: int, layers: tuple[Layer, ...], ends: tuple[Point, ...] = ()) -> Avoider:
        """Where the trace or a via can be. Kept, because it remembers what it has looked at."""
        if self.around is None or self.around[0] != self.net:
            self.around, self.room = (self.net, Surroundings(self.state.board, self.net)), None
        key = (width, layers, ends)
        if self.room is None or self.room[0] != key:
            self.room = key, Avoider(self.around[1], width, layers, ends)
        return self.room[1]

    def _may_end(self, at: Point) -> bool:
        """Whether there is copper at a point that the trace can join."""
        found = self.canvas.copper_at(at, self.layer)
        return bool(found) and (found[0] == self.net or found[0] is None or self.net is None)

    def _go_on(self, seconds: float) -> None:
        """Search for a way for a while, and go on later if that was not enough."""
        assert self.search
        over = self.search.go_on(seconds)
        self.searched += seconds
        if not over and self.searched < SEARCH_MOST:
            self.blocked = self.crowded = None
            self._timer.start()
            return
        if self.search.found:
            self.pending = self.search.found
        else:
            self.lost = True
        self.search = None
        self._look()

    def _search_on(self) -> None:
        if self.search:
            self._go_on(SEARCH_PART)
            self.canvas.update()

    def _obstacle(self, shapes: list[Shape], layers: set[Layer]) -> str | None:
        assert self.obstacles
        for shape in shapes:
            hit = self.obstacles.blocking(shape, layers, self.net)
            if hit:
                return f"{hit.label} ({self.state.board.net_name(hit.net)})" if hit.net else hit.label
        return None

    def press(self, e: ToolEvent) -> None:
        if self.last is None:
            self._begin(e)
            return
        self.move(e)
        if self.search:
            self._go_on(SEARCH_MOST)
        if self.state.go_around and (hit := self._obstacle([Shape((e.point,))], {self.layer})):
            self._say(f"That trace would touch {hit}")
            return
        if len(self.pending) < 2:
            return
        end = self.canvas.copper_at(e.point, self.layer)
        if end and self._own(end[1]):
            end = None
        if end and self.net is None and end[0] is not None and not self._adopt(end[0]):
            return
        if self.blocked:
            way = f". There is no way around it on {self._name(self.layer)}" if self.lost else ""
            self._say(f"That trace would touch {self.blocked}{way}")
            return
        crowded = self.crowded
        self._commit_pending()
        if crowded:
            self._say(f"This trace is {self._too_close(crowded)}")
        if end and not self._near_start(e.point):
            if end[0] is None and self.net:
                self._say("The trace ends on copper without a net. Use Connect to put the pad on this net.", False)
            self.finish()
        elif end is None and self.net:
            other = self.canvas.copper_at(e.point)
            if other and other[0] == self.net and not self._own(other[1]) and self.layer not in other[2]:
                there = next(layer for layer in self.state.board.layers if layer in other[2])
                how = "Press V to change layer" if there is self.state.other_layer else "Choose that layer"
                self._say(f"This pad or trace is on {self._name(there)}. {how} first.")

    def _name(self, layer: Layer) -> str:
        name = self.state.board.layer_name(layer)
        return name[0].lower() + name[1:]

    def _too_close(self, crowded: Crowding) -> str:
        fmt = self.state.fmt
        return f"{fmt(crowded.gap)} from {crowded.label}, but the rules ask for {fmt(crowded.needed)}"

    def _own(self, owner: str) -> bool:
        return any(obj.id == owner for step in self.steps for obj in step)

    def _near_start(self, p: Point) -> bool:
        return any(s.contains(p) for s in self.start_shape)

    def _adopt(self, net: str) -> bool:
        """A route begun on copper without a net joins the net it arrives at."""
        self.net = net
        copper = [o for step in self.steps for o in step]
        for obj in copper:
            layers = set(self.state.board.layers) if isinstance(obj, Via) else {obj.layer}
            if hit := self._obstacle([obj.shape()], layers):
                self.net = None
                self._say(f"This route cannot join {self.state.board.net_name(net)}: it touches {hit}")
                return False
        self.steps = [[_with_net(o, net) for o in step] for step in self.steps]
        self.retarget()
        if self.search:
            self._go_on(SEARCH_MOST)
        return True

    def _begin(self, e: ToolEvent) -> None:
        found = self.canvas.copper_at(e.point, self.layer) or self.canvas.copper_at(e.point)
        if found:
            self.net, owner, layers = found
            if self.layer not in layers:
                self.state.set_option(active_layer=next(x for x in self.state.board.layers if x in layers))
            obj = self.state.board.objects[owner]
            if isinstance(obj, Component):
                self.start_shape = [p.shape for p in self.state.board.pads(obj) if p.shape.contains(e.point)]
            elif isinstance(obj, (Trace, Via)):
                self.start_shape = [obj.shape()]
        else:
            self.net = self.state.active_net
        self.obstacles = ObstacleMap(self.state.board)
        if not found and (hit := self._obstacle([Shape((e.point,), self.width // 2)], {self.layer})):
            self._reset()
            self._say(f"A trace cannot start here: it would touch {hit}")
            return
        self.last = e.point
        self.move(e)
        name = self.state.board.net_name(self.net)
        wider = self.width > self.state.trace_width
        rule = f", {self.state.fmt(self.width)} wide as its rules ask" if wider else ""
        self._say(f"Routing {name} on {self._name(self.layer)}{rule}", False)

    def _commit_pending(self) -> None:
        assert self.last is not None
        step: list[Trace | Via] = [
            Trace(new_id("trc"), self.layer, a, b, self.width, self.net)
            for a, b in zip(self.pending, self.pending[1:], strict=False)
            if a != b
        ]
        self.steps.append(step)
        self.origins.append((self.last, self.layer))
        self.last = self.pending[-1]
        self.pending = []
        self.swap = False

    def add_via(self, to: Layer | None = None) -> bool:
        """Drop a via at the cursor and continue on another layer, by default the one worked on before."""
        if self.last is None or self.target is None:
            return False
        at = self.target
        diameter, drill = self.via_size
        if self.state.go_around and not self._may_end(at):
            spot = self._room(diameter, self.state.board.layers).spot(at, drill=drill)
            if spot is None:
                self._say("There is no room for a via here")
                return True
            at = spot
        self._aim(at)
        if self.search:
            self._go_on(SEARCH_MOST)
        hit = self._obstacle(path_shapes(self.pending, self.width), {self.layer}) or self._obstacle(
            [Shape((at,), diameter // 2)], set(self.state.board.layers)
        )
        if hit:
            self._say(f"A via here would touch {hit}")
            return True
        existing = any(isinstance(o, Via) and o.position == at for step in self.steps for o in step) or any(
            v.position == at for v in self.state.board.vias
        )
        self._commit_pending()
        if not existing:
            self.steps[-1].append(Via(new_id("via"), at, diameter, drill, self.net))
        self.state.set_option(active_layer=to or self.state.other_layer)
        self.pending = [at]
        self.blocked = self.crowded = None
        return True

    def _step_back(self) -> None:
        if not self.steps:
            self.cancel()
            return
        self.steps.pop()
        self.last, layer = self.origins.pop()
        if layer is not self.layer:
            self.state.set_option(active_layer=layer)
        self.retarget()

    def retarget(self) -> None:
        if self.last is not None and self.target is not None:
            self._aim(self.target)

    def finish(self) -> None:
        copper = _merge_straight([o for step in self.steps for o in step])
        net = self.net
        self._reset()
        if copper:
            self.state.run(f"Route {self.state.board.net_name(net)}", {o.id: o for o in copper})

    def double_click(self, e: ToolEvent) -> None:
        # The first click of the pair has already added the corner.
        if self.busy:
            self.finish()
        else:
            self.press(e)

    def key(self, key: int) -> bool:
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.busy:
            self.finish()
        elif key == Qt.Key.Key_Backspace and self.busy:
            self._step_back()
        elif key == Qt.Key.Key_Slash:
            self.swap = not self.swap
            self.retarget()
        else:
            return False
        return True

    def command(self, name: str) -> bool:
        if not self.busy:
            return False
        if name == "via":
            self.add_via()
        elif name in ("undo", "delete"):
            self._step_back()
        return True

    def cancel(self) -> bool:
        busy = self.busy
        self._reset()
        return busy

    def reference_point(self) -> Point | None:
        return self.last

    def _net_pads(self) -> list[tuple[Point, int]]:
        """Centre and width of the pads on the net that is being routed."""
        board = self.state.board
        key = (id(board), board.revision, self.net)
        if self._pads_of[0] != key:
            pads = [(p.center, p.shape.bbox[2] - p.shape.bbox[0]) for p in board.all_pads() if p.net == self.net]
            self._pads_of = (key, pads)
        return self._pads_of[1]

    def paint(self, p: QPainter) -> None:
        view, state = self.canvas.view, self.state
        if self.last is None:
            if self.target:
                self._marker(p, self.target, self._color("accent"))
            return
        for step in self.steps:
            for obj in step:
                if isinstance(obj, Trace):
                    self._path(
                        p,
                        [obj.start, obj.end],
                        self.canvas.renderer.palette.layer(obj.layer.value),
                        max(1.5, view.pixels(obj.width)),
                    )
        if len(self.pending) > 1:
            color = self._color("error") if self.blocked else self.canvas.renderer.palette.layer(self.layer.value)
            if self.search:  # only the direction, until the way is known
                self._path(p, self.pending, color, 1.5, style=Qt.PenStyle.DashLine)
            else:
                self._path(p, self.pending, color, max(1.5, view.pixels(self.width)))
        for step in self.steps:
            for obj in step:
                if isinstance(obj, Via):
                    p.setPen(QPen(self._color("text"), 1))
                    p.setBrush(self.canvas.renderer.palette.layer("through"))
                    r = view.pixels(obj.diameter / 2)
                    p.drawEllipse(view.to_screen(obj.position), r, r)
        if self.net:  # show where this net still wants to go
            p.setPen(QPen(self._color("accent"), 2))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for center, width in self._net_pads():
                r = max(7.0, view.pixels(width / 2) + 3)
                p.drawEllipse(view.to_screen(center), r, r)
        if self.target:
            length = sum(dist(o.start, o.end) for s in self.steps for o in s if isinstance(o, Trace))
            length += sum(dist(a, b) for a, b in zip(self.pending, self.pending[1:], strict=False))
            text = f"{state.board.net_name(self.net)}   {state.fmt(length)}"
            if self.search:
                text += "\nLooking for a way…"
            elif self.blocked:
                text += f"\nTouches {self.blocked}" + ("\nNo way around on this layer" if self.lost else "")
            elif self.crowded:
                text += f"\nToo close to {self.crowded.label}: {state.fmt(self.crowded.gap)}"
            tint = "error" if self.blocked else "warning"
            self.canvas.label(
                p,
                view.to_screen(self.target),
                text,
                self._color(tint).name() if self.blocked or self.crowded else None,
            )


def via_for(state: AppState, net: str | None) -> tuple[int, int]:
    """The chosen via size, or a larger one where the net's rules ask for it."""
    limits, (diameter, drill) = state.board.net_limits(net), state.via_size
    ring = max((diameter - drill) // 2, state.board.rules.limits.via_ring)
    drill = max(drill, limits.via_drill or 0)
    return max(diameter, limits.via_diameter or 0, drill + 2 * ring), drill


def _with_net(obj: Trace | Via, net: str) -> Trace | Via:
    if isinstance(obj, Via):
        return Via(obj.id, obj.position, obj.diameter, obj.drill, net)
    return Trace(obj.id, obj.layer, obj.start, obj.end, obj.width, net)


def _merge_straight(copper: list[Trace | Via]) -> list[Trace | Via]:
    """Join consecutive segments that continue in the same direction."""
    result: list[Trace | Via] = []
    for obj in copper:
        prev = result[-1] if result else None
        if (
            isinstance(obj, Trace)
            and isinstance(prev, Trace)
            and prev.end == obj.start
            and (prev.layer, prev.width) == (obj.layer, obj.width)
        ):
            ux, uy = prev.end[0] - prev.start[0], prev.end[1] - prev.start[1]
            vx, vy = obj.end[0] - obj.start[0], obj.end[1] - obj.start[1]
            if ux * vy == uy * vx and ux * vx + uy * vy > 0:
                result[-1] = Trace(prev.id, prev.layer, prev.start, obj.end, prev.width, prev.net)
                continue
        result.append(obj)
    return result


class ViaTool(Tool):
    name = "via"
    hint = "Click to place a via. It takes the net of the copper under it, else the active net."

    def __init__(self, canvas: BoardCanvas) -> None:
        super().__init__(canvas)
        self.at: Point | None = None

    def move(self, e: ToolEvent) -> None:
        self.at = e.point

    def press(self, e: ToolEvent) -> None:
        found = self.canvas.copper_at(e.point)
        net = found[0] if found else self.state.active_net or self.canvas.zone_net_at(e.point)
        diameter, drill = via_for(self.state, net)
        if any(v.position == e.point for v in self.state.board.vias):
            self.state.message.emit("There is already a via here", True)
            return
        hit = ObstacleMap(self.state.board).blocking(
            Shape((e.point,), diameter // 2), set(self.state.board.layers), net
        )
        if hit:
            self.state.message.emit(f"A via here would touch {hit.label}", True)
            return
        self.state.run("Place via", lambda: ops.add_via(e.point, diameter, drill, net)[1])

    def double_click(self, e: ToolEvent) -> None:
        pass

    def command(self, name: str) -> bool:
        return False

    def paint(self, p: QPainter) -> None:
        if self.at:
            c = self.canvas.view.to_screen(self.at)
            diameter, drill = self.state.via_size
            p.setPen(QPen(self._color("accent"), 1.5))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for size in (diameter, drill):
                r = self.canvas.view.pixels(size / 2)
                p.drawEllipse(c, r, r)


class ConnectTool(Tool):
    name = "connect"
    hint = "Click two pads to put them on the same net. Esc cancels."

    def __init__(self, canvas: BoardCanvas) -> None:
        super().__init__(canvas)
        self.first: tuple[str, str, Point, str] | None = None
        self.now: ToolEvent | None = None

    @property
    def busy(self) -> bool:
        return self.first is not None

    def move(self, e: ToolEvent) -> None:
        self.now = e

    def press(self, e: ToolEvent) -> None:
        pad = self.canvas.pad_at(e.raw)
        state = self.state
        if pad is None:
            state.message.emit("Click on a pad", True)
            return
        if self.first is None:
            self.first = (pad.component_id, pad.number, pad.center, pad.label)
            return
        a, b = self.first[:2], (pad.component_id, pad.number)
        first_label = self.first[3]
        self.first = None
        comp_a = state.board.objects.get(a[0])
        net_a = comp_a.net_of(a[1]) if isinstance(comp_a, Component) else None
        if net_a and pad.net and net_a != pad.net:
            names = state.board.net_name(net_a), state.board.net_name(pad.net)
            if self.canvas.ask(
                "Merge nets",
                f"{first_label} is on {names[0]} and {pad.label} is on {names[1]}.\n\n"
                f"Merge {names[1]} into {names[0]}?",
            ):
                state.run("Merge nets", lambda: ops.merge_nets(state.board, net_a, pad.net or ""))
            return
        if net_a and net_a == pad.net:
            state.message.emit(f"{first_label} and {pad.label} are already on {state.board.net_name(net_a)}", False)
            return
        if state.run("Connect pads", lambda: ops.connect_pads(state.board, a, b)[1]):
            comp = state.board.objects[a[0]]
            assert isinstance(comp, Component)
            state.message.emit(f"{first_label} and {pad.label} are on {state.board.net_name(comp.net_of(a[1]))}", False)

    def double_click(self, e: ToolEvent) -> None:
        pass

    def cancel(self) -> bool:
        busy, self.first = self.busy, None
        return busy

    def reference_point(self) -> Point | None:
        return self.first[2] if self.first else None

    def paint(self, p: QPainter) -> None:
        if self.now is None:
            return
        pad = self.canvas.pad_at(self.now.raw)
        color = self._color("accent")
        if self.first:
            self._marker(p, self.first[2], color)
            end = pad.center if pad else self.now.raw
            self._path(p, [self.first[2], end], color, 1.5, style=Qt.PenStyle.DashLine)
        if pad:
            self._marker(p, pad.center, color)
            self.canvas.label(
                p,
                self.now.screen,
                f"{pad.label}{' ' + pad.name if pad.name else ''}\n{self.state.board.net_name(pad.net)}",
            )


def size_text(shape: Outline | Cutout, state: AppState) -> str:
    """Such as "40 × 30 mm" or "Ø 5 mm"."""
    x0, y0, x1, y1 = bbox_of(shape.points)
    if shape.is_circle:
        return f"Ø {state.fmt(x1 - x0)}"
    return f"{state.fmt(x1 - x0)} × {state.fmt(y1 - y0)}"


def add_cutout(state: AppState, points: Iterable[Point], radii: Iterable[int] = ()) -> str:
    """Add a cut-out. Returns its id, or nothing when it cannot be made."""
    key = ""

    def action() -> Changes:
        nonlocal key
        key, changes = ops.add_cutout(points, radii)
        return changes

    return key if state.run("Draw cut-out", action) else ""


class RectTool(Tool):
    """Draws a shape from two points."""

    def __init__(self, canvas: BoardCanvas) -> None:
        super().__init__(canvas)
        self.first: Point | None = None
        self.now: ToolEvent | None = None
        self.pressed_at = QPointF()

    @property
    def busy(self) -> bool:
        return self.first is not None

    def press(self, e: ToolEvent) -> None:
        self.now = e
        if self.first is None:
            self.first, self.pressed_at = self.canvas.to_grid(e.raw), e.screen
        else:
            self._finish(self.canvas.to_grid(e.raw))

    def move(self, e: ToolEvent) -> None:
        self.now = e

    def release(self, e: ToolEvent) -> None:
        if self.first is not None and (e.screen - self.pressed_at).manhattanLength() > 8:
            self._finish(self.canvas.to_grid(e.raw))

    def _finish(self, corner: Point) -> None:
        first, self.first = self.first, None
        assert first
        if key := self.complete(first, corner):
            self.canvas.escape()
            self.state.select({key})  # with the handles to change it

    def complete(self, first: Point, second: Point) -> str:
        """Make the change, and return the id of what was drawn."""
        raise NotImplementedError

    def shape(self, first: Point, second: Point) -> Outline:
        """What the two points stand for, as it will be drawn."""
        return Outline(ops.rectangle(first, second))

    def double_click(self, e: ToolEvent) -> None:
        pass

    def cancel(self) -> bool:
        busy, self.first = self.busy, None
        return busy

    def cursor_point(self, e: ToolEvent) -> Point:
        return self.canvas.to_grid(e.raw)

    def reference_point(self) -> Point | None:
        return self.first

    def paint(self, p: QPainter) -> None:
        if self.first and self.now:
            shape = self.shape(self.first, self.canvas.to_grid(self.now.raw))
            self._path(p, list(shape.points), self.canvas.renderer.palette.layer("outline"), 2, True)
            self.canvas.label(p, self.now.screen, size_text(shape, self.state))


class OutlineRectTool(RectTool):
    name = "outline_rect"
    hint = "Click or drag from one corner of the board to the opposite corner."

    def complete(self, first: Point, second: Point) -> str:
        done = self.state.run("Draw board outline", lambda: ops.set_outline(ops.rectangle(first, second)))
        return OUTLINE_ID if done else ""


class CutoutRectTool(RectTool):
    name = "cutout_rect"
    hint = "Click or drag from one corner of the cut-out to the opposite corner."

    def complete(self, first: Point, second: Point) -> str:
        return add_cutout(self.state, ops.rectangle(first, second))


class _CircleTool(RectTool):
    def shape(self, first: Point, second: Point) -> Outline:
        return Outline(*circle(first, round(dist(first, second))))


class OutlineCircleTool(_CircleTool):
    name = "outline_circle"
    hint = "Click the middle of the round board, then its edge."

    def complete(self, first: Point, second: Point) -> str:
        shape = self.shape(first, second)
        done = self.state.run("Draw board outline", lambda: ops.set_outline(shape.corners, shape.radii))
        return OUTLINE_ID if done else ""


class CutoutCircleTool(_CircleTool):
    name = "cutout_circle"
    hint = "Click the middle of the round cut-out, then its edge."

    def complete(self, first: Point, second: Point) -> str:
        shape = self.shape(first, second)
        return add_cutout(self.state, shape.corners, shape.radii)


class CutoutSlotTool(Tool):
    """Two clicks for the middle line, one for the width."""

    name = "cutout_slot"
    hint = "Click where the slot begins and where it ends, then move away from the line and click to set its width."

    def __init__(self, canvas: BoardCanvas) -> None:
        super().__init__(canvas)
        self.ends: list[Point] = []
        self.now: ToolEvent | None = None

    @property
    def busy(self) -> bool:
        return bool(self.ends)

    def move(self, e: ToolEvent) -> None:
        self.now = e

    def _width(self, e: ToolEvent) -> int:
        step = min(self.state.grid, 500_000)
        return max(step, round(2 * point_segment_distance(e.raw, *self.ends) / step) * step)

    def press(self, e: ToolEvent) -> None:
        self.now = e
        at = self.canvas.to_grid(e.raw)
        if len(self.ends) < 2:
            if at not in self.ends:
                self.ends.append(at)
            return
        points, radii = slot(self.ends[0], self.ends[1], self._width(e))
        if key := add_cutout(self.state, points, radii):
            self.ends = []
            self.canvas.escape()
            self.state.select({key})

    def double_click(self, e: ToolEvent) -> None:
        pass

    def cancel(self) -> bool:
        busy, self.ends = self.busy, []
        return busy

    def cursor_point(self, e: ToolEvent) -> Point:
        return self.canvas.to_grid(e.raw)

    def reference_point(self) -> Point | None:
        return self.ends[0] if len(self.ends) == 1 else None

    def paint(self, p: QPainter) -> None:
        if not self.ends or not self.now:
            return
        color = self.canvas.renderer.palette.layer("outline")
        if len(self.ends) == 1:
            end = self.canvas.to_grid(self.now.raw)
            self._path(p, [self.ends[0], end], color, 2)
            text = self.state.fmt(dist(self.ends[0], end))
        else:
            width = self._width(self.now)
            shape = Outline(*slot(self.ends[0], self.ends[1], width))
            self._path(p, list(shape.points), color, 2, True)
            text = f"{self.state.fmt(width)} wide"
        self.canvas.label(p, self.now.screen, text)


class PolygonTool(Tool):
    """Draws a closed shape corner by corner."""

    hint = "Click each corner. Click the first corner again or press Enter to close. Backspace removes the last corner."
    color = "outline"

    def __init__(self, canvas: BoardCanvas) -> None:
        super().__init__(canvas)
        self.points: list[Point] = []
        self.now: ToolEvent | None = None
        self.made = ""  # what to select afterwards

    @property
    def busy(self) -> bool:
        return bool(self.points)

    def _closing(self, e: ToolEvent) -> bool:
        if len(self.points) < 3:
            return False
        return (self.canvas.view.to_screen(self.points[0]) - e.screen).manhattanLength() <= CLOSE_PIXELS

    def move(self, e: ToolEvent) -> None:
        self.now = e

    def press(self, e: ToolEvent) -> None:
        self.now = e
        if self._closing(e):
            self._finish()
            return
        corner = self.canvas.to_grid(e.raw)
        if not self.points or self.points[-1] != corner:
            self.points.append(corner)

    def _finish(self) -> None:
        points = list(self.points)
        if self.complete(points):
            self.points = []
            self.canvas.escape()
            if self.made:
                self.state.select({self.made})

    def complete(self, points: list[Point]) -> bool:
        raise NotImplementedError

    def double_click(self, e: ToolEvent) -> None:
        if self.busy:
            self._finish()

    def key(self, key: int) -> bool:
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.busy:
            self._finish()
        elif key == Qt.Key.Key_Backspace and self.points:
            self.points.pop()
        else:
            return False
        return True

    def command(self, name: str) -> bool:
        if name in ("undo", "delete") and self.points:
            self.points.pop()
            return True
        return self.busy

    def cancel(self) -> bool:
        busy, self.points = self.busy, []
        return busy

    def cursor_point(self, e: ToolEvent) -> Point:
        return self.canvas.to_grid(e.raw)

    def reference_point(self) -> Point | None:
        return self.points[-1] if self.points else None

    def paint(self, p: QPainter) -> None:
        if not self.points or not self.now:
            return
        color = self.canvas.renderer.palette.layer(self.color)
        closing = self._closing(self.now)
        end = self.points[0] if closing else self.canvas.to_grid(self.now.raw)
        self._path(p, [*self.points, end], color, 2)
        if len(self.points) >= 2 and not closing:
            self._path(p, [end, self.points[0]], color, 1, style=Qt.PenStyle.DashLine)
        self._marker(p, self.points[0], self._color("accent") if closing else color)
        self.canvas.label(p, self.now.screen, self.state.fmt(dist(self.points[-1], end)))


class OutlinePolygonTool(PolygonTool):
    name = "outline_polygon"

    def complete(self, points: list[Point]) -> bool:
        self.made = OUTLINE_ID
        return self.state.run("Draw board outline", lambda: ops.set_outline(points))


class CutoutPolygonTool(PolygonTool):
    name = "cutout_polygon"
    hint = "Click each corner of the cut-out. Click the first corner or press Enter to close."

    def complete(self, points: list[Point]) -> bool:
        self.made = add_cutout(self.state, points)
        return bool(self.made)


class ZoneTool(PolygonTool):
    name = "zone"
    hint = "Click each corner of the copper zone. Click the first corner or press Enter to close."

    @property
    def color(self) -> str:  # type: ignore[override]
        return self.state.active_layer.value

    def complete(self, points: list[Point]) -> bool:
        state = self.state
        return add_zone(state, lambda: ops.add_zone(points, state.active_layer, zone_net(state)))


def zone_net(state: AppState) -> str | None:
    """The net for a new zone: the active one, or else ground."""
    if state.active_net:
        return state.active_net
    return next((n.id for n in state.board.nets if n.name.upper() in ("GND", "GROUND", "0V", "AGND")), None)


def add_zone(state: AppState, make: Callable[[], tuple[str, Changes]]) -> bool:
    """Add a zone and select it, so that its properties can be set."""
    key = ""

    def action() -> Changes:
        nonlocal key
        key, changes = make()
        return changes

    if not state.run("Draw copper zone", action):
        return False
    state.select({key})
    return True


class MeasureTool(Tool):
    name = "measure"
    hint = "Click two points to measure between them. Pads, vias and trace ends attract the cursor."

    def __init__(self, canvas: BoardCanvas) -> None:
        super().__init__(canvas)
        self.first: Point | None = None
        self.second: Point | None = None
        self.now: Point | None = None

    @property
    def busy(self) -> bool:
        return self.first is not None

    def press(self, e: ToolEvent) -> None:
        if self.first is None or self.second is not None:
            self.first, self.second = e.point, None
        else:
            self.second = e.point
            self.state.message.emit(self.text().replace("\n", "   "), False)

    def move(self, e: ToolEvent) -> None:
        self.now = e.point

    def text(self) -> str:
        end = self.second or self.now
        if self.first is None or end is None:
            return ""
        dx, dy = end[0] - self.first[0], end[1] - self.first[1]
        f = self.state.fmt
        angle = math.degrees(math.atan2(dy, dx)) % 360
        return f"{f(math.hypot(dx, dy))}   {angle:.1f}°\nΔX {f(dx)}   ΔY {f(dy)}"

    def command(self, name: str) -> bool:
        return False

    def cancel(self) -> bool:
        busy = self.busy
        self.first = self.second = None
        return busy

    def reference_point(self) -> Point | None:
        return self.first if self.second is None else None

    def paint(self, p: QPainter) -> None:
        color = self._color("accent")
        end = self.second or self.now
        if self.first and end:
            self._path(p, [self.first, end], color, 1.5)
            self._marker(p, self.first, color)
            self._marker(p, end, color)
            self.canvas.label(p, self.canvas.view.to_screen(end), self.text(), color.name())
        elif end:
            self._marker(p, end, color)


def insert_corner(shape: Outline | Cutout | Zone, at: Point) -> tuple[tuple[Point, ...], tuple[int, ...]]:
    """Corners and radii with a new, sharp corner on the side nearest to ``at``."""
    corners = shape.points if isinstance(shape, Zone) else shape.corners
    radii = (0,) * len(corners) if isinstance(shape, Zone) else shape.radius_list
    n = len(corners)
    side = min(range(n), key=lambda i: point_segment_distance(at, corners[i], corners[(i + 1) % n])) + 1
    return (*corners[:side], at, *corners[side:]), (*radii[:side], 0, *radii[side:])
