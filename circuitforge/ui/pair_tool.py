"""The tool that routes both traces of a differential pair together."""

from __future__ import annotations

from collections.abc import Iterator
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QPainter, QPen

from ..core.geometry import Point, Shape, dist
from ..core.model import Layer, Trace, Via
from ..core.ops import OperationError
from ..core.pairs import End, as_traces, as_vias, draw, end_at, turned, via_end, way_from
from ..core.routing import ObstacleMap, corner_path
from ..core.rules import DiffPair
from .tools import Tool, via_for

if TYPE_CHECKING:
    from .base_canvas import ToolEvent
    from .canvas import BoardCanvas

Lines = tuple[list[Point], list[Point]]


class _Section:
    """A part of the pair on one layer: where it begins, and the corners of the line in its middle."""

    def __init__(self, layer: Layer, start: End) -> None:
        self.layer, self.start = layer, start
        self.before: list[list[Point]] = []  # the corners before each click
        self.centre: list[Point] = [start.middle]


class PairTool(Tool):
    name = "pair"
    hint = (
        "Click a pad of a pair to start. Click to add corners, V adds two vias, / swaps the corner, "
        "Backspace steps back, Enter or double-click ends, Esc cancels."
    )

    def __init__(self, canvas: BoardCanvas) -> None:
        super().__init__(canvas)
        self._reset()

    def _reset(self) -> None:
        self.pair: DiffPair | None = None
        self.sections: list[_Section] = []
        self.done: list[Trace | Via] = []  # the sections before the last one
        self.made: list[int] = []  # how much of ``done`` belongs to each of them
        self.obstacles: ObstacleMap | None = None
        self.target: Point | None = None
        self.swap = False
        self.end: End | None = None  # what the mouse is over
        self.lines: Lines | None = None  # of the last section, up to the mouse
        self.centre: list[Point] = []
        self.problem: str | None = None  # why the pair cannot be drawn this way
        self.warning: str | None = None

    @property
    def busy(self) -> bool:
        return bool(self.sections)

    @property
    def layer(self) -> Layer:
        return self.state.active_layer

    def _say(self, text: str, error: bool = True) -> None:
        self.state.message.emit(text, error)

    # -- beginning --------------------------------------------------------

    def _begin(self, e: ToolEvent) -> None:
        board = self.state.board
        found = (
            self.canvas.copper_at(e.point, self.layer) or self.canvas.copper_at(e.raw) or self.canvas.copper_at(e.point)
        )
        if not found or not found[0]:
            self._say("Start on a pad of a differential pair")
            return
        net, owner, _ = found
        pair = board.rules.pair_of(net)
        if pair is None:
            self._say(f"{board.net_name(net)} is in no differential pair. Make one in the Pairs panel first")
            return
        start = end_at(board, pair, e.raw if self.canvas.copper_at(e.raw) == found else e.point, owner)
        if start is None:
            other = board.net_name(pair.other(net))
            self._say(f"There is nothing of {other} near this place, so the pair cannot start here")
            return
        layer = self.layer if self.layer in start.layers else next(x for x in board.layers if x in start.layers)
        if layer is not self.layer:
            self.state.set_option(active_layer=layer)
        self.pair, self.obstacles = pair, ObstacleMap(board)
        self.sections = [_Section(layer, start)]
        fmt = self.state.fmt
        self._say(f"Routing {pair.name}: {fmt(pair.width)} wide with a gap of {fmt(pair.gap)}", False)
        self.move(e)

    # -- looking for a way ------------------------------------------------

    def move(self, e: ToolEvent) -> None:
        self.target = e.point
        if not self.sections:
            return
        self.end = self._end_under(e)
        self._look()

    def _end_under(self, e: ToolEvent) -> End | None:
        assert self.pair
        for at in (e.raw, e.point):
            found = self.canvas.copper_at(at, self.layer)
            if not found or found[0] not in self.pair.nets:
                continue
            end = end_at(self.state.board, self.pair, at, found[1])
            start = self.sections[0].start
            if (
                end
                and self.layer in end.layers
                and {end.positive, end.negative}.isdisjoint((start.positive, start.negative))
            ):
                return end
        return None

    def _look(self) -> None:
        """Draw the last section to the mouse, in the first way that works."""
        assert self.pair and self.target
        section, self.lines, self.warning = self.sections[-1], None, None
        self.problem = "The pair needs more room here"
        reasons: list[OperationError] = []
        for centre in self._ways(section, self.end.middle if self.end else self.target):
            try:
                lines = draw(self.pair, centre, section.start, self.end)
            except OperationError as exc:
                if self.lines is None and not reasons:  # of the corner that the user chose
                    self.problem = str(exc)
                reasons.append(exc)
                continue
            blocked = self._blocked(lines, section.layer)
            if self.lines is None or not blocked:
                self.lines, self.centre, self.problem = lines, centre, blocked
            if not blocked:
                break
        if self.problem and reasons and "wrong way" in str(reasons[0]):
            self.problem = str(reasons[0])  # says more than what is in the way of a detour
        if self.lines and not self.problem:
            self.warning = self._crowded(self.lines, section.layer)

    def _ways(self, section: _Section, to: Point) -> Iterator[list[Point]]:
        """Lines for the middle of the pair. The corner that the user chose comes first."""
        mode, known = self.state.corner_mode, section.centre
        last = known[-1]
        plain = [corner_path(last, to, mode, swap) for swap in (self.swap, not self.swap)]
        if self.end is None and not (len(known) == 1 and section.start.shapes):
            yield [*known, *plain[0][1:]]
            return
        for path in plain:
            yield [*known, *path[1:]]
        # Straight out of the pads, and straight into them, for a while.
        assert self.pair
        for far in (2, 4, 7):
            out = far * self.pair.spacing
            begins = [(last, [])]
            if len(known) == 1 and section.start.shapes:
                begins += [(_along(last, way, out), [last]) for way in way_from(section.start, to)]
            stops = [(to, [])]
            if self.end and self.end.shapes:
                stops += [(_along(to, way, out), [to]) for way in way_from(self.end, last)]
            for a, before in begins:
                for b, after in stops:
                    if before or after:
                        for swap in (self.swap, not self.swap):
                            yield [*known[:-1], *before, *corner_path(a, b, mode, swap), *after]

    def _shapes(self, lines: Lines) -> Iterator[tuple[str, Shape]]:
        assert self.pair
        for net, line in zip(self.pair.nets, lines, strict=True):
            for a, b in zip(line, line[1:], strict=False):
                yield net, Shape((a, b), self.pair.width // 2)

    def _blocked(self, lines: Lines, layer: Layer) -> str | None:
        """What the traces would touch, each other included."""
        assert self.obstacles and self.pair
        shapes = list(self._shapes(lines))
        for net, shape in shapes:
            if hit := self.obstacles.blocking(shape, {layer}, net, loose=True):
                return f"Touches {hit.label}" + (f" ({self.state.board.net_name(hit.net)})" if hit.net else "")
        least = min(self.pair.gap, self.state.board.rules.limits.clearance) - 1_000
        other = [s for net, s in shapes if net == self.pair.negative]
        if any(s.distance(o) < least for net, s in shapes if net == self.pair.positive for o in other):
            return "Its two traces would come too close to each other"
        return None

    def _crowded(self, lines: Lines, layer: Layer) -> str | None:
        assert self.obstacles
        found = [c for net, s in self._shapes(lines) if (c := self.obstacles.crowding(s, {layer}, net))]
        if not found:
            return None
        worst, fmt = min(found, key=lambda c: c.gap - c.needed), self.state.fmt
        return f"{fmt(worst.gap)} from {worst.label}, but the rules ask for {fmt(worst.needed)}"

    # -- clicks and keys --------------------------------------------------

    def press(self, e: ToolEvent) -> None:
        if not self.sections:
            self._begin(e)
            return
        self.move(e)
        if self.lines is None or self.problem:
            self._say(self.problem or "The pair cannot be drawn this way")
            return
        if self.warning:
            self._say(f"This pair is {self.warning}")
        section = self.sections[-1]
        section.before.append(section.centre)
        section.centre = list(self.centre)
        if self.end:
            self._finish(self.lines)
        else:
            self.swap = False

    def _finish(self, lines: Lines | None) -> None:
        """Keep what is drawn. ``lines`` is the last section, or None when it has nothing yet."""
        assert self.pair
        copper = list(self.done)
        if lines:
            copper += as_traces(self.pair, lines, self.sections[-1].layer)
        name = self.pair.name
        self._reset()
        if copper:
            self.state.run(f"Route pair {name}", {o.id: o for o in copper})

    def finish(self) -> None:
        """End in the open, after the last corner that was clicked."""
        section, lines = self.sections[-1], None
        assert self.pair
        if len(section.centre) > 1:
            lines = draw(self.pair, section.centre, section.start)
        self._finish(lines)

    def double_click(self, e: ToolEvent) -> None:
        if self.busy:
            self.finish()
        else:
            self.press(e)

    def add_via(self, to: Layer | None = None) -> bool:
        """Two vias at the mouse, and on with another layer."""
        if not self.sections or self.target is None:
            return False
        assert self.pair and self.obstacles
        board, section = self.state.board, self.sections[-1]
        sizes = [via_for(self.state, net) for net in self.pair.nets]
        size = max(s[0] for s in sizes), max(s[1] for s in sizes)
        reasons = []
        for centre in self._ways(section, self.target):
            if len(centre) < 2 or dist(centre[-2], centre[-1]) < 1:
                continue
            vias = via_end(board, self.pair, self.target, centre[-2], size)
            for end in (vias, turned(vias)):
                try:
                    lines = draw(self.pair, centre, section.start, end)
                except OperationError as exc:
                    reasons.append(str(exc))
                    continue
                assert end.shapes
                hits = [
                    f"Touches {hit.label}"
                    for net, shape in zip(self.pair.nets, end.shapes, strict=True)
                    if (hit := self.obstacles.blocking(shape, board.copper, net, loose=True))
                ]
                if problem := self._blocked(lines, section.layer) or (hits[0] if hits else None):
                    reasons.append(problem)
                    continue
                copper = [*as_traces(self.pair, lines, section.layer), *as_vias(self.pair, end, size)]
                self.done += copper
                self.made.append(len(copper))
                layer = to or self.state.other_layer
                self.sections.append(_Section(layer, end))
                self.swap = False
                self.state.set_option(active_layer=layer)
                self.lines, self.end, self.problem = None, None, None
                return True
        wrong = "wrong way"  # only one of both orders can fit, so that is never the reason
        reason = next((r for r in reasons if wrong not in r), "The pair needs more room here")
        self._say(f"No room for two vias here. {reason}")
        return True

    def _step_back(self) -> None:
        section = self.sections[-1]
        if section.before:
            section.centre = section.before.pop()
        elif len(self.sections) > 1:
            self.sections.pop()
            count = self.made.pop()
            del self.done[len(self.done) - count :]
            self.state.set_option(active_layer=self.sections[-1].layer)
        else:
            self.cancel()
            return
        if self.target:
            self._look()

    def key(self, key: int) -> bool:
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and self.busy:
            self.finish()
        elif key == Qt.Key.Key_Backspace and self.busy:
            self._step_back()
        elif key == Qt.Key.Key_Slash and self.busy:
            self.swap = not self.swap
            if self.target:
                self._look()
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
        return self.sections[-1].centre[-1] if self.sections else None

    # -- painting ---------------------------------------------------------

    def paint(self, p: QPainter) -> None:
        view, state = self.canvas.view, self.state
        if not self.sections or not self.pair:
            if self.target:
                self._marker(p, self.target, self._color("accent"))
            return
        palette = self.canvas.renderer.palette
        for obj in self.done:
            if isinstance(obj, Trace):
                width = max(1.5, view.pixels(obj.width))
                self._path(p, [obj.start, obj.end], palette.layer(obj.layer.value), width)
        for obj in self.done:
            if isinstance(obj, Via):
                p.setPen(QPen(self._color("text"), 1))
                p.setBrush(palette.layer("through"))
                r = view.pixels(obj.diameter / 2)
                p.drawEllipse(view.to_screen(obj.position), r, r)
        section = self.sections[-1]
        if self.lines:
            color = self._color("error") if self.problem else palette.layer(section.layer.value)
            for line in self.lines:
                self._path(p, line, color, max(1.5, view.pixels(self.pair.width)))
        elif self.target:
            self._path(p, [section.centre[-1], self.target], self._color("error"), 1.5, style=Qt.PenStyle.DashLine)
        p.setPen(QPen(self._color("accent"), 2))  # the pads that the pair still has to reach
        p.setBrush(Qt.BrushStyle.NoBrush)
        for pad in state.board.all_pads():
            if pad.net in self.pair.nets:
                r = max(7.0, view.pixels((pad.shape.bbox[2] - pad.shape.bbox[0]) / 2) + 3)
                p.drawEllipse(view.to_screen(pad.center), r, r)
        if self.target:
            text, tint = self.pair.name, None
            if self.lines:
                a, b = (sum(dist(q, r) for q, r in zip(line, line[1:], strict=False)) for line in self.lines)
                text += f"   {state.fmt(round(a, -4))} / {state.fmt(round(b, -4))}"
            if self.problem or self.warning:
                text += f"\n{self.problem or self.warning}"
                tint = self._color("error" if self.problem else "warning").name()
            self.canvas.label(p, view.to_screen(self.target), text, tint)


def _along(at: Point, way: Point, far: int) -> Point:
    """A place away from another one in one of eight directions. ``way`` has thousandths."""
    step = far if not (way[0] and way[1]) else round(far * 0.7071)
    return at[0] + step * ((way[0] > 0) - (way[0] < 0)), at[1] + step * ((way[1] > 0) - (way[1] < 0))


__all__ = ["PairTool"]
