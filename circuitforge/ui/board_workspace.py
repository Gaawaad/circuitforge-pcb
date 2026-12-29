"""The PCB workspace: board tools, routing options and editing commands."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtGui import QActionGroup
from PySide6.QtWidgets import QComboBox, QLabel, QMenu, QMenuBar, QToolBar

from ..core import ops
from ..core.checks import Issue
from ..core.document import Document
from ..core.model import BoardInfo, Component, FootprintDef, Layer, Net
from ..core.routing import CornerMode
from ..core.units import Unit
from .base_canvas import ToolEvent
from .canvas import BoardCanvas
from .panels import ExplorerPanel, LayersPanel, LibraryPanel, MessagesPanel, NetsPanel, PropertiesPanel
from .render import Renderer
from .state import GRIDS_MIL, GRIDS_MM, TRACE_WIDTHS, TRACE_WIDTHS_MIL, VIA_SIZES
from .tools import (
    ConnectTool,
    MeasureTool,
    OutlinePolygonTool,
    OutlineRectTool,
    PlaceTool,
    RouteTool,
    SelectTool,
    Tool,
    ViaTool,
    insert_corner,
)
from .widgets import ask_new_net, value_combo
from .workspace import Workspace

if TYPE_CHECKING:
    from .main_window import MainWindow

TOOLS: dict[str, type[Tool]] = {
    "select": SelectTool,
    "route": RouteTool,
    "via": ViaTool,
    "connect": ConnectTool,
    "outline_rect": OutlineRectTool,
    "outline_polygon": OutlinePolygonTool,
    "measure": MeasureTool,
}


class BoardWorkspace(Workspace):
    key = "pcb"
    title = "PCB"
    flip_label = "Flip to other side"

    canvas: BoardCanvas

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        state, colors = self.state, window.colors
        self.renderer = Renderer(colors)
        self.canvas = BoardCanvas(state, self.renderer)
        self.explorer = ExplorerPanel(state)
        self.library = LibraryPanel(self.renderer)
        self.nets = NetsPanel(state)
        self.properties = PropertiesPanel(state)
        self.layers = LayersPanel(state, colors)
        self.messages = MessagesPanel(state, colors)
        self.canvas.toolChanged.connect(self._tool_changed)
        self.canvas.menuRequested.connect(self.context_menu)
        self.library.placeRequested.connect(self.place_footprint)
        self.layers.colorChanged.connect(window.restyle)
        self.layers.layerClicked.connect(self.set_layer)
        self.explorer.showRequested.connect(self._show_from_explorer)
        self.messages.showRequested.connect(self.show_issue)

    @property
    def doc(self) -> Document:
        return self.state.doc

    def counts(self) -> str:
        return self.messages.counts()

    # -- actions and toolbars ---------------------------------------------

    def build(self, bar: QMenuBar) -> None:
        board = bar.addMenu("&Board")
        self.menus.append(board)
        add = self.action
        self.tool_group = QActionGroup(self.window)
        for key, text, shortcut, tip in (
            ("select", "&Select and move", "S", "Select and move objects"),
            ("connect", "&Connect pads", "C", "Put two pads on the same net"),
            ("route", "&Route trace", "X", "Draw copper traces"),
            ("via", "Place &via", "V", "Place a via, or change layer while routing"),
            ("outline_rect", "Rectangular &outline", "B", "Draw a rectangular board outline"),
            ("outline_polygon", "&Polygon outline", "P", "Draw a board outline corner by corner"),
            ("measure", "&Measure distance", "M", "Measure between two points"),
        ):
            action = add(f"tool_{key}", text, lambda k=key: self.use_tool(k), shortcut, key, tip)
            action.setCheckable(True)
            self.tool_group.addAction(action)
            board.addAction(action)
        board.addSeparator()
        board.addAction(add("top", "Work on &top copper", lambda: self.set_layer(Layer.TOP), "PgUp"))
        board.addAction(add("bottom", "Work on &bottom copper", lambda: self.set_layer(Layer.BOTTOM), "PgDown"))
        board.addAction(add("next_width", "Next trace width", lambda: self.step_width(1), "W"))
        board.addAction(add("prev_width", "Previous trace width", lambda: self.step_width(-1), "Shift+W"))
        board.addSeparator()
        board.addAction(add("new_net", "New &net…", lambda: self._new_net(), "Ctrl+E"))
        board.addAction(add("place", "Find a &footprint…", self.focus_library, "A"))

    def build_toolbars(self) -> None:
        state = self.state
        tools = QToolBar("PCB tools", objectName="toolbar_pcb")
        for key in TOOLS:
            tools.addAction(self.window.actions_[f"tool_{key}"])
        self.window.addToolBar(tools)
        self.window.addToolBarBreak()

        bar = QToolBar("Routing options", objectName="toolbar_options")
        self.bars += [tools, bar]

        def label(text: str) -> None:
            widget = QLabel(f" {text} ")
            widget.setProperty("role", "muted")
            bar.addWidget(widget)

        self.layer_combo = QComboBox(toolTip="Copper layer to work on (PgUp, PgDown)")
        for layer in Layer:
            self.layer_combo.addItem(layer.label, layer)
        self.layer_combo.activated.connect(lambda i: self.set_layer(self.layer_combo.itemData(i)))
        label("Layer")
        bar.addWidget(self.layer_combo)

        self.net_combo = QComboBox(
            toolTip="Active net: used for traces and vias that do not start on copper with a net"
        )
        self.net_combo.setMinimumWidth(110)
        self.net_combo.activated.connect(lambda i: state.set_option(active_net=self.net_combo.itemData(i)))
        label("Net")
        bar.addWidget(self.net_combo)

        self.width_combo = value_combo(
            TRACE_WIDTHS,
            state.fmt,
            self._parse_width,
            lambda w: state.set_option(trace_width=w),
            "Width of new traces (W)",
            96,
        )
        label("Trace")
        bar.addWidget(self.width_combo)

        self.via_combo = value_combo(
            VIA_SIZES,
            self._via_text,
            self._parse_via,
            lambda v: state.set_option(via_size=v),
            "Diameter / drill of new vias",
            124,
        )
        label("Via")
        bar.addWidget(self.via_combo)

        self.corner_combo = QComboBox(toolTip="How traces turn corners")
        for mode in CornerMode:
            self.corner_combo.addItem(mode.value, mode)
        self.corner_combo.activated.connect(lambda i: state.set_option(corner_mode=self.corner_combo.itemData(i)))
        label("Corners")
        bar.addWidget(self.corner_combo)

        self.grid_combo = value_combo(
            GRIDS_MM, state.fmt, self._parse_grid, lambda g: state.set_option(grid=g), "Grid spacing (G)", 96
        )
        label("Grid")
        bar.addWidget(self.grid_combo)

        self.unit_combo = QComboBox(toolTip="Display units (U)")
        for unit in Unit:
            self.unit_combo.addItem(unit.value, unit)
        self.unit_combo.activated.connect(lambda i: state.set_option(units=self.unit_combo.itemData(i)))
        label("Units")
        bar.addWidget(self.unit_combo)
        self.window.addToolBar(bar)

    def refresh(self) -> None:
        state = self.state
        self.layer_combo.setCurrentIndex(self.layer_combo.findData(state.active_layer))
        self.corner_combo.setCurrentIndex(self.corner_combo.findData(state.corner_mode))
        self.unit_combo.setCurrentIndex(self.unit_combo.findData(state.units))
        nets = [("(no net)", None), *((n.name, n.id) for n in state.board.nets)]
        if nets != [(self.net_combo.itemText(i), self.net_combo.itemData(i)) for i in range(self.net_combo.count())]:
            self.net_combo.clear()
            for name, key in nets:
                self.net_combo.addItem(name, key)
        self.net_combo.setCurrentIndex(max(0, self.net_combo.findData(state.active_net)))
        self.width_combo.fill(state.trace_width, self._widths())
        self.via_combo.fill(state.via_size)
        self.grid_combo.fill(state.grid, self._grids())

    def _widths(self) -> list[int]:
        return TRACE_WIDTHS if self.state.units is Unit.MM else TRACE_WIDTHS_MIL

    def _grids(self) -> list[int]:
        return GRIDS_MM if self.state.units is Unit.MM else GRIDS_MIL

    def _tool_changed(self, name: str) -> None:
        self.window.check_tool(self.tool_group, self.window.actions_.get(f"tool_{name}"))
        self.window.show_message(self.canvas.tool.hint, False)

    # -- toolbar values ---------------------------------------------------

    def _via_text(self, size: tuple[int, int]) -> str:
        return f"{self.state.fmt(size[0], False)} / {self.state.fmt(size[1])}"

    def _parse_width(self, text: str) -> int:
        return self._positive(text, self.state.trace_width)

    def _parse_grid(self, text: str) -> int:
        return self._positive(text, self.state.grid)

    def _positive(self, text: str, current: int) -> int:
        if text == self.state.fmt(current):
            return current  # keep exact values that the display rounds
        try:
            value = self.state.parse(text)
            if value < 1000:
                raise ValueError("The value must be at least 1 µm")
            return value
        except ValueError as exc:
            self.window.show_message(str(exc), True)
            return current

    def _parse_via(self, text: str) -> tuple[int, int]:
        current = self.state.via_size
        if text == self._via_text(current):
            return current
        try:
            left, right = text.split("/")
            size = (self.state.parse(left), self.state.parse(right))
            ops.check_via(*size)
            return size
        except ValueError as exc:
            known = isinstance(exc, ops.OperationError)
            self.window.show_message(
                str(exc) if known else "Type a via size as diameter / drill, for example 0.8 / 0.4", True
            )
            return current

    @staticmethod
    def _step(values: list[int], current: int, direction: int) -> int:
        if direction > 0:
            return next((v for v in values if v > current), values[0])
        return next((v for v in reversed(values) if v < current), values[-1])

    def step_width(self, direction: int) -> None:
        self.state.set_option(trace_width=self._step(self._widths(), self.state.trace_width, direction))

    def step_grid(self, direction: int) -> None:
        self.state.set_option(grid=self._step(self._grids(), self.state.grid, direction))

    # -- editing ----------------------------------------------------------

    def use_tool(self, key: str) -> None:
        if key == "via" and self.canvas.tool.busy and self.canvas.tool.command("via"):
            self.window.actions_[f"tool_{self.canvas.tool.name}"].setChecked(True)
            self.canvas.update()
            return
        self.canvas.set_tool(TOOLS[key](self.canvas))
        self.canvas.setFocus()

    def set_layer(self, layer: Layer) -> None:
        if layer is self.state.active_layer:
            self.refresh()
            return
        if isinstance(self.canvas.tool, RouteTool) and self.canvas.tool.busy:
            self.canvas.tool.command("layer")
            self.refresh()
        else:
            self.state.set_option(active_layer=layer)

    def place_footprint(self, footprint: FootprintDef) -> None:
        self.canvas.set_tool(PlaceTool(self.canvas, footprint))
        self.canvas.setFocus()

    def rotate(self, degrees: float) -> None:
        state = self.state
        if not self.tool_takes("rotate" if degrees > 0 else "rotate_cw") and state.selection:
            grid = state.grid if state.snap else 1
            state.run("Rotate", lambda: ops.rotate(state.board, state.selection, degrees, state.follow, grid))

    def flip(self) -> None:
        state = self.state
        if not self.tool_takes("flip") and state.selection:
            state.run("Flip", lambda: ops.flip(state.board, state.selection))

    def delete(self) -> None:
        state = self.state
        if not self.tool_takes("delete") and state.selection:
            count = len(state.selection)
            state.run(
                "Delete" if count == 1 else f"Delete {count} objects", lambda: ops.delete(state.board, state.selection)
            )

    def duplicate(self) -> None:
        state = self.state
        if self.tool_takes("duplicate"):
            return
        box = state.board.bbox(state.selection - {"outline"})
        if box is None:
            return
        # Put the copy just below the original, on the grid.
        step = -(-(box[3] - box[1] + 500_000) // state.grid) * state.grid
        changes = ops.duplicate(state.board, state.selection, 0, -step)
        if state.run("Duplicate", changes):
            state.select(changes)

    def nudge(self, x: int, y: int) -> None:
        state = self.state
        if self.tool_takes("nudge") or not state.selection:
            return
        key = f"nudge {sorted(state.selection)}"
        state.run(
            "Nudge", lambda: ops.move(state.board, state.selection, x * state.grid, y * state.grid, state.follow), key
        )

    def select_all(self) -> None:
        if not self.tool_takes("select_all"):
            self.state.select(
                k for k, o in self.state.board.objects.items() if not isinstance(o, BoardInfo) and k != "outline"
            )

    def _selected_net(self) -> str | None:
        state = self.state
        if state.focus_pad:
            comp = state.board.objects.get(state.focus_pad[0])
            if isinstance(comp, Component):
                return comp.net_of(state.focus_pad[1])
        return next((o.net for o in state.selected_copper() if o.net), None)

    def select_net(self) -> None:
        net = self._selected_net() or self.state.active_net
        if net is None:
            self.window.show_message("Select a trace, via or pad with a net first", True)
            return
        board = self.state.board
        self.state.select(o.id for o in (*board.traces, *board.vias) if o.net == net)

    def toggle_highlight(self) -> None:
        net = self._selected_net() or self.state.active_net
        if (self.state.highlight_net and self.state.highlight_net == net) or net is None:
            self.state.set_highlight(None)
        else:
            self.state.set_highlight(net)

    def zoom_selection(self) -> None:
        self.canvas.show_objects(tuple(self.state.selection))

    def _new_net(self, pad: tuple[str, str] | None = None) -> None:
        net = ask_new_net(self.state, self.window)
        if net and pad:
            self.state.run("Assign net", lambda: ops.assign_pads(self.state.board, [pad], net))
        elif net:
            self.state.set_option(active_net=net)

    def context_menu(self, e: ToolEvent, at) -> None:
        state, board = self.state, self.state.board
        hits = self.canvas.hits(e.raw)
        if hits and not any(h.id in state.selection for h in hits):
            pad = hits[0].pad
            state.select({hits[0].id}, (hits[0].id, pad.number) if pad else None)
        menu = QMenu(self.window)
        pad = next((h.pad for h in hits if h.pad), None)
        if pad:
            key = (pad.component_id, pad.number)
            sub = menu.addMenu(f"Net of {pad.label}")
            choices: list[tuple[str, str | None]] = [("(no net)", None), *((n.name, n.id) for n in board.nets)]
            for name, net in choices:
                action = sub.addAction(name)
                action.setCheckable(True)
                action.setChecked(net == pad.net)
                action.triggered.connect(
                    lambda _c=False, n=net: state.run("Assign net", lambda: ops.assign_pads(state.board, [key], n))
                )
            sub.addSeparator()
            sub.addAction("New net…", lambda: self._new_net(key))
        if hits and hits[0].id == "outline" and board.outline:
            outline = board.outline
            corner = self.canvas.to_grid(e.raw)
            menu.addAction(
                "Add corner here",
                lambda: state.run("Add outline corner", lambda: ops.set_outline(insert_corner(outline, corner))),
            )
            index = self.canvas.outline_corner(e.screen)
            if index is not None and len(outline.points) > 3:
                rest = outline.points[:index] + outline.points[index + 1 :]
                menu.addAction(
                    "Remove this corner", lambda: state.run("Remove outline corner", lambda: ops.set_outline(rest))
                )
        if state.selection:
            if menu.actions():
                menu.addSeparator()
            for key_ in ("rotate", "flip", "duplicate", "delete"):
                menu.addAction(self.window.actions_[key_])
            if self._selected_net():
                menu.addSeparator()
                menu.addAction(self.window.actions_["highlight"])
                menu.addAction(self.window.actions_["select_net"])
        else:
            for key_ in ("tool_route", "tool_connect", "tool_via", "place", "fit"):
                menu.addAction(self.window.actions_[key_])
        menu.exec(at)
        menu.deleteLater()

    # -- navigation from panels -------------------------------------------

    def _show_from_explorer(self, key: str) -> None:
        board = self.state.board
        obj = board.objects.get(key)
        if isinstance(obj, Net):
            ids = [o.id for o in (*board.traces, *board.vias) if o.net == key]
            ids += [p.component_id for p in board.all_pads() if p.net == key]
            self.canvas.show_objects(tuple(ids))
        elif key == "outline" or obj is not None:
            self.state.select({key})
            self.canvas.show_objects((key,))
        elif key == "project":
            self.canvas.zoom_fit()
        elif key.startswith("layer:"):
            self.set_layer(Layer(key.split(":")[1]))
            self.state.select(t.id for t in board.traces if t.layer.value == key.split(":")[1])

    def show_issue(self, issue: Issue) -> None:
        if not isinstance(self.canvas.tool, SelectTool):
            self.use_tool("select")
        self.state.select(issue.objects)
        if issue.objects:
            self.canvas.show_objects(issue.objects)
