"""The main window: menus, toolbars, docks and project handling."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDockWidget,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMenu,
    QMessageBox,
    QToolBar,
)

from .. import APP_NAME, __version__
from ..core import ops, project
from ..core.checks import Issue
from ..core.example import build_example
from ..core.model import BoardInfo, Component, FootprintDef, Layer, Net
from ..core.project import SUFFIX, Project, ProjectError
from ..core.routing import CornerMode
from ..core.units import Unit
from .canvas import BoardCanvas, ToolEvent
from .dialogs import GuideDialog, NewProjectDialog, ShortcutsDialog, StartDialog
from .panels import ExplorerPanel, LayersPanel, LibraryPanel, MessagesPanel, NetsPanel, PropertiesPanel
from .recovery import RecoveryStore
from .render import Renderer
from .state import GRIDS_MIL, GRIDS_MM, TRACE_WIDTHS, TRACE_WIDTHS_MIL, VIA_SIZES, AppState
from .theme import Palette, apply_style, icon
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

AUTOSAVE_SECONDS = 20
FILE_FILTER = f"{APP_NAME} projects (*{SUFFIX});;All files (*)"
TOOLS: dict[str, type[Tool]] = {
    "select": SelectTool,
    "route": RouteTool,
    "via": ViaTool,
    "connect": ConnectTool,
    "outline_rect": OutlineRectTool,
    "outline_polygon": OutlinePolygonTool,
    "measure": MeasureTool,
}


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings, recovery_folder: Path) -> None:
        super().__init__()
        self.settings = settings
        self.colors = Palette(settings)
        self.state = AppState(settings)
        self.renderer = Renderer(self.colors)
        self.recovery = RecoveryStore(recovery_folder)
        self._autosaved: object = None
        self.canvas = BoardCanvas(self.state, self.renderer)
        self.setCentralWidget(self.canvas)
        self.actions_: dict[str, QAction] = {}
        self._icons: dict[str, QAction] = {}

        self.explorer = ExplorerPanel(self.state)
        self.library = LibraryPanel(self.renderer)
        self.nets = NetsPanel(self.state)
        self.properties = PropertiesPanel(self.state)
        self.layers = LayersPanel(self.state, self.colors)
        self.messages = MessagesPanel(self.state, self.colors)
        self._build_docks()
        self._build_actions()
        self._build_toolbars()
        self._build_status()
        self._connect()
        self.resize(1380, 860)
        self._default_layout = self.saveState()
        if geometry := settings.value("window/geometry"):
            self.restoreGeometry(geometry)
        if layout := settings.value("window/state"):
            self.restoreState(layout)
        self._timer = QTimer(self, interval=AUTOSAVE_SECONDS * 1000)
        self._timer.timeout.connect(self.autosave)
        self._timer.start()
        self.apply_theme()
        self._refresh()
        self._tool_changed("select")

    # -- construction -----------------------------------------------------

    def _build_docks(self) -> None:
        self.setDockNestingEnabled(True)
        self.setCorner(Qt.Corner.BottomRightCorner, Qt.DockWidgetArea.RightDockWidgetArea)
        self.docks: dict[str, QDockWidget] = {}
        left, right = Qt.DockWidgetArea.LeftDockWidgetArea, Qt.DockWidgetArea.RightDockWidgetArea
        for key, title, widget, area in (
            ("explorer", "Project", self.explorer, left),
            ("nets", "Nets", self.nets, left),
            ("library", "Library", self.library, left),
            ("properties", "Properties", self.properties, right),
            ("layers", "Layers", self.layers, right),
            ("messages", "Messages", self.messages, Qt.DockWidgetArea.BottomDockWidgetArea),
        ):
            dock = QDockWidget(title, self)
            dock.setObjectName(f"dock_{key}")
            dock.setWidget(widget)
            self.addDockWidget(area, dock)
            self.docks[key] = dock
        self.tabifyDockWidget(self.docks["explorer"], self.docks["nets"])
        self.docks["explorer"].raise_()
        self.resizeDocks([self.docks["explorer"], self.docks["library"]], [260, 420], Qt.Orientation.Vertical)
        self.resizeDocks([self.docks["explorer"], self.docks["properties"]], [270, 290], Qt.Orientation.Horizontal)
        self.resizeDocks([self.docks["properties"], self.docks["layers"]], [440, 320], Qt.Orientation.Vertical)
        self.resizeDocks([self.docks["messages"]], [130], Qt.Orientation.Vertical)

    def _action(
        self,
        key: str,
        text: str,
        slot: Callable[[], object],
        shortcut: str | list[str] | None = None,
        icon_name: str | None = None,
        tip: str = "",
        checkable: bool = False,
    ) -> QAction:
        action = QAction(text, self, checkable=checkable)
        keys = [shortcut] if isinstance(shortcut, str) else shortcut or []
        action.setShortcuts([QKeySequence(k) for k in keys])
        label = text.replace("&", "").rstrip("…")
        action.setToolTip(f"{tip or label}{f' ({keys[0]})' if keys else ''}")
        action.setStatusTip(tip)
        if checkable:
            action.toggled.connect(slot)
        else:
            action.triggered.connect(lambda _checked=False: slot())
        if icon_name:
            self._icons[icon_name] = action
        self.actions_[key] = action
        self.addAction(action)
        return action

    def _build_actions(self) -> None:
        bar = self.menuBar()
        add = self._action

        file = bar.addMenu("&File")
        file.addAction(add("new", "&New project…", self.new_project, "Ctrl+N", "new"))
        file.addAction(add("open", "&Open…", self.open_dialog, "Ctrl+O", "open"))
        self.recent_menu = file.addMenu("Open &recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        file.addAction(add("example", "Open &example board", self.open_example))
        file.addSeparator()
        file.addAction(add("save", "&Save", self.save, "Ctrl+S", "save"))
        file.addAction(add("save_as", "Save &As…", self.save_as, "Ctrl+Shift+S"))
        file.addSeparator()
        file.addAction(add("quit", "E&xit", self.close, "Ctrl+Q"))

        edit = bar.addMenu("&Edit")
        edit.addAction(add("undo", "&Undo", self.undo, "Ctrl+Z", "undo"))
        edit.addAction(add("redo", "&Redo", self.redo, ["Ctrl+Y", "Ctrl+Shift+Z"], "redo"))
        edit.addSeparator()
        edit.addAction(add("duplicate", "&Duplicate", self.duplicate, "Ctrl+D"))
        edit.addAction(add("delete", "De&lete", self.delete, "Del", "delete"))
        edit.addAction(add("rotate", "&Rotate 90° left", lambda: self.rotate(90), "R", "rotate"))
        edit.addAction(add("rotate_cw", "Rotate 90° right", lambda: self.rotate(-90), "Shift+R"))
        edit.addAction(add("flip", "&Flip to other side", self.flip, "F", "flip"))
        edit.addSeparator()
        edit.addAction(add("select_all", "Select &all", self.select_all, "Ctrl+A"))
        edit.addAction(
            add(
                "select_net",
                "Select whole &net",
                self.select_net,
                "Ctrl+Shift+N",
                tip="Select all traces and vias on the net of the selected trace or via",
            )
        )
        edit.addAction(add("cancel", "Cancel or deselect", self.canvas.escape, "Esc"))
        edit.addSeparator()
        follow = add("follow", "Traces follow moved parts", lambda on: self.state.set_option(follow=on), checkable=True)
        follow.setChecked(True)
        edit.addAction(follow)
        nudge = edit.addMenu("Nu&dge")
        for name, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, 1), ("Down", 0, -1)):
            nudge.addAction(add(f"nudge_{name}", f"{name} one grid step", lambda x=dx, y=dy: self.nudge(x, y), name))
            nudge.addAction(
                add(
                    f"nudge10_{name}",
                    f"{name} ten grid steps",
                    lambda x=dx, y=dy: self.nudge(10 * x, 10 * y),
                    f"Shift+{name}",
                )
            )

        view = bar.addMenu("&View")
        view.addAction(add("fit", "&Fit board", self.canvas.zoom_fit, ["Home", "Ctrl+0"], "fit"))
        view.addAction(
            add("zoom_in", "Zoom &in", lambda: self.canvas.zoom(1.4), ["+", "=", "Ctrl++", "Ctrl+="], "zoom_in")
        )
        view.addAction(add("zoom_out", "Zoom &out", lambda: self.canvas.zoom(1 / 1.4), ["-", "Ctrl+-"], "zoom_out"))
        view.addAction(add("zoom_selection", "Zoom to &selection", self.zoom_selection, "Z"))
        view.addSeparator()
        grid = add("grid", "Show &grid", lambda on: self.state.set_visible("grid", on), "Shift+G", checkable=True)
        view.addAction(grid)
        snap = add(
            "snap",
            "S&nap to grid and pads",
            lambda on: self.state.set_option(snap=on),
            "Ctrl+G",
            "snap",
            checkable=True,
        )
        snap.setChecked(True)
        view.addAction(snap)
        view.addAction(add("next_grid", "Next grid size", lambda: self.step_grid(1), "G"))
        view.addAction(add("units", "Switch &units (mm / mil)", self.toggle_units, "U"))
        view.addAction(
            add(
                "highlight",
                "&Highlight net",
                self.toggle_highlight,
                "H",
                tip="Highlight the net of the selected copper or pad, or the active net",
            )
        )
        view.addSeparator()
        themes = view.addMenu("&Theme")
        group = QActionGroup(self)
        for name in ("dark", "light"):
            action = QAction(name.capitalize(), self, checkable=True)
            action.setChecked(self.colors.theme.name == name)
            action.triggered.connect(lambda _c=False, n=name: self.set_theme(n))
            group.addAction(action)
            themes.addAction(action)
        panels = view.addMenu("&Panels")
        for dock in self.docks.values():
            panels.addAction(dock.toggleViewAction())
        panels.addSeparator()
        panels.addAction(add("reset_layout", "Reset panel layout", lambda: self.restoreState(self._default_layout)))

        board = bar.addMenu("&Board")
        self.tool_group = QActionGroup(self)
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

        help_ = bar.addMenu("&Help")
        help_.addAction(add("guide", "&Getting started", lambda: GuideDialog(self).show(), "F1"))
        help_.addAction(add("shortcuts", "&Keyboard shortcuts", self.show_shortcuts, "F2"))
        help_.addSeparator()
        help_.addAction(add("about", f"&About {APP_NAME}", self.about))

    def _build_toolbars(self) -> None:
        main = QToolBar("Main", objectName="toolbar_main")
        for key in (
            "new",
            "open",
            "save",
            None,
            "undo",
            "redo",
            None,
            "tool_select",
            "tool_connect",
            "tool_route",
            "tool_via",
            "tool_outline_rect",
            "tool_outline_polygon",
            "tool_measure",
            None,
            "rotate",
            "flip",
            "delete",
            None,
            "fit",
            "zoom_in",
            "zoom_out",
            "snap",
        ):
            if key:
                main.addAction(self.actions_[key])
            else:
                main.addSeparator()
        self.addToolBar(main)
        self.addToolBarBreak()

        bar = QToolBar("Routing options", objectName="toolbar_options")
        state = self.state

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
        self.addToolBar(bar)

    def _build_status(self) -> None:
        bar = self.statusBar()
        self.hint = QLabel()
        self.position = QLabel()
        self.position.setMinimumWidth(190)
        self.distance = QLabel()
        self.counts = QLabel()
        bar.addWidget(self.hint, 1)
        for widget in (self.distance, self.position, self.counts):
            bar.addPermanentWidget(widget)

    def _connect(self) -> None:
        state = self.state
        state.message.connect(self.show_message)
        for signal in (
            state.boardChanged,
            state.selectionChanged,
            state.projectChanged,
            state.optionsChanged,
            state.viewChanged,
        ):
            signal.connect(self._refresh)
        state.analysisChanged.connect(lambda: self.counts.setText(self.messages.counts()))
        self.counts.setText(self.messages.counts())
        self.canvas.cursorMoved.connect(self._show_position)
        self.canvas.toolChanged.connect(self._tool_changed)
        self.canvas.menuRequested.connect(self.context_menu)
        self.library.placeRequested.connect(self.place_footprint)
        self.layers.colorChanged.connect(self._restyle)
        self.layers.layerClicked.connect(self.set_layer)
        self.explorer.showRequested.connect(self._show_from_explorer)
        self.messages.showRequested.connect(self._show_issue)

    # -- keeping the window in step with the state ------------------------

    def _refresh(self) -> None:
        state, doc = self.state, self.state.doc
        self.setWindowTitle(f"{state.display_name}[*] – {APP_NAME}")
        self.setWindowModified(doc.dirty)
        for key, label in (("undo", doc.undo_label), ("redo", doc.redo_label)):
            action = self.actions_[key]
            action.setEnabled(label is not None)
            action.setText(f"&{key.capitalize()}{f' “{label}”' if label else ''}")
        some = bool(state.selection)
        for key in ("duplicate", "zoom_selection"):
            self.actions_[key].setEnabled(some)
        self.actions_["grid"].setChecked(state.visible["grid"])
        self.actions_["snap"].setChecked(state.snap)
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
        action = self.actions_.get(f"tool_{name}")
        if action:
            action.setChecked(True)
        elif checked := self.tool_group.checkedAction():
            self.tool_group.setExclusive(False)
            checked.setChecked(False)
            self.tool_group.setExclusive(True)
        self.show_message(self.canvas.tool.hint, False)

    def _show_position(self, point, reference) -> None:
        if point is None:
            self.position.clear()
            self.distance.clear()
            return
        f = self.state.fmt
        self.position.setText(f"X {f(point[0])}   Y {f(point[1])}")
        if reference:
            dx, dy = point[0] - reference[0], point[1] - reference[1]
            self.distance.setText(f"ΔX {f(dx)}   ΔY {f(dy)}   Distance {f((dx * dx + dy * dy) ** 0.5)}")
        else:
            self.distance.clear()

    def show_message(self, text: str, error: bool) -> None:
        color = self.colors.theme.error if error else self.colors.theme.muted
        self.hint.setStyleSheet(f"color: {color};")
        self.hint.setText(text)
        self.hint.setToolTip(text)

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
            self.show_message(str(exc), True)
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
            self.show_message(str(exc) if known else "Type a via size as diameter / drill, for example 0.8 / 0.4", True)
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

    def toggle_units(self) -> None:
        self.state.set_option(units=Unit.MIL if self.state.units is Unit.MM else Unit.MM)

    # -- editing ----------------------------------------------------------

    def use_tool(self, key: str) -> None:
        if key == "via" and self.canvas.tool.busy and self.canvas.tool.command("via"):
            self.actions_[f"tool_{self.canvas.tool.name}"].setChecked(True)
            self.canvas.update()
            return
        self.canvas.set_tool(TOOLS[key](self.canvas))
        self.canvas.setFocus()

    def set_layer(self, layer: Layer) -> None:
        if layer is self.state.active_layer:
            self._refresh()
            return
        if isinstance(self.canvas.tool, RouteTool) and self.canvas.tool.busy:
            self.canvas.tool.command("layer")
            self._refresh()
        else:
            self.state.set_option(active_layer=layer)

    def place_footprint(self, footprint: FootprintDef) -> None:
        self.canvas.set_tool(PlaceTool(self.canvas, footprint))
        self.canvas.setFocus()

    def focus_library(self) -> None:
        self.docks["library"].show()
        self.docks["library"].raise_()
        self.library.search.setFocus()
        self.library.search.selectAll()

    def _tool_takes(self, name: str) -> bool:
        taken = self.canvas.tool.command(name)
        if taken:
            self.canvas.update()
        return taken

    def undo(self) -> None:
        if not self._tool_takes("undo"):
            self.state.undo()

    def redo(self) -> None:
        if not self._tool_takes("redo"):
            self.state.redo()

    def rotate(self, degrees: float) -> None:
        state = self.state
        if not self._tool_takes("rotate" if degrees > 0 else "rotate_cw") and state.selection:
            grid = state.grid if state.snap else 1
            state.run("Rotate", lambda: ops.rotate(state.board, state.selection, degrees, state.follow, grid))

    def flip(self) -> None:
        state = self.state
        if not self._tool_takes("flip") and state.selection:
            state.run("Flip", lambda: ops.flip(state.board, state.selection))

    def delete(self) -> None:
        state = self.state
        if not self._tool_takes("delete") and state.selection:
            count = len(state.selection)
            state.run(
                "Delete" if count == 1 else f"Delete {count} objects", lambda: ops.delete(state.board, state.selection)
            )

    def duplicate(self) -> None:
        state = self.state
        if self._tool_takes("duplicate"):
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
        if self._tool_takes("nudge") or not state.selection:
            return
        key = f"nudge {sorted(state.selection)}"
        state.run(
            "Nudge", lambda: ops.move(state.board, state.selection, x * state.grid, y * state.grid, state.follow), key
        )

    def select_all(self) -> None:
        if not self._tool_takes("select_all"):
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
            self.show_message("Select a trace, via or pad with a net first", True)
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
        net = ask_new_net(self.state, self)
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
        menu = QMenu(self)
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
                menu.addAction(self.actions_[key_])
            if self._selected_net():
                menu.addSeparator()
                menu.addAction(self.actions_["highlight"])
                menu.addAction(self.actions_["select_net"])
        else:
            for key_ in ("tool_route", "tool_connect", "tool_via", "place", "fit"):
                menu.addAction(self.actions_[key_])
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

    def _show_issue(self, issue: Issue) -> None:
        if not isinstance(self.canvas.tool, SelectTool):
            self.use_tool("select")
        self.state.select(issue.objects)
        if issue.objects:
            self.canvas.show_objects(issue.objects)

    # -- appearance -------------------------------------------------------

    def set_theme(self, name: str) -> None:
        self.colors.set_theme(name)
        self.apply_theme()

    def apply_theme(self) -> None:
        app = QApplication.instance()
        assert isinstance(app, QApplication)
        apply_style(app, self.colors.theme)
        for name, action in self._icons.items():
            action.setIcon(icon(name, self.colors.theme))
        self._restyle()

    def _restyle(self) -> None:
        self.canvas.restyle()
        self.layers.sync()
        self.messages.rebuild()
        self.library.preview.update()

    # -- projects ---------------------------------------------------------

    def _error(self, title: str, text: str) -> None:
        self.messages.log_error(text)
        QMessageBox.warning(self, title, text)

    def confirm_discard(self) -> bool:
        """Offer to save unsaved work. False means the user wants to stay."""
        if not self.state.doc.dirty:
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self,
            "Unsaved changes",
            f"Save the changes to {self.state.display_name}?",
            buttons.Save | buttons.Discard | buttons.Cancel,
            buttons.Save,
        )
        if answer == buttons.Save:
            return self.save()
        return answer == buttons.Discard

    def _projects_folder(self) -> Path:
        stored = self.settings.value("projects_folder")
        if stored and Path(str(stored)).is_dir():
            return Path(str(stored))
        documents = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.DocumentsLocation)
        return Path(documents or Path.home()) / APP_NAME

    def new_project(self) -> None:
        if not self.confirm_discard():
            return
        dialog = NewProjectDialog(self._projects_folder(), self.state.units, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.create_project(dialog.path, dialog.size_nm)
            self.settings.setValue("projects_folder", str(dialog.path.parent.parent))

    def create_project(self, path: Path, size: tuple[int, int] | None) -> bool:
        new = Project(editor={"units": self.state.units.value, "grid": self.state.grid})
        changes = {"info": BoardInfo(title=path.stem)}
        if size:
            changes.update(ops.set_outline(ops.rectangle((0, 0), size)))
        new.board.apply(changes)
        try:
            project.save(new, path)
        except ProjectError as exc:
            self._error("New project", str(exc))
            return False
        self._opened(new, path, path.stem)
        self.show_message("Project created. Pick a footprint in the Library panel to begin.", False)
        return True

    def _opened(self, new: Project, path: Path | None, name: str) -> None:
        self.recovery.clear()
        self._autosaved = None
        self.state.open_project(new, path, name)
        if path:
            self._remember(path)

    def open_dialog(self) -> None:
        folder = self.state.path.parent if self.state.path else self._projects_folder()
        name, _ = QFileDialog.getOpenFileName(self, "Open project", str(folder), FILE_FILTER)
        if name:
            self.open_path(Path(name))

    def open_path(self, path: Path) -> bool:
        if not self.confirm_discard():
            return False
        try:
            opened = project.load(path)
        except ProjectError as exc:
            self._error("Open project", str(exc))
            return False
        self._opened(opened, path, path.stem)
        self.show_message(f"Opened {path}", False)
        return True

    def open_example(self) -> None:
        if self.confirm_discard():
            self._opened(build_example(), None, "555 blinker example")
            self.show_message("This is the example board. Save it to keep your own copy.", False)

    def save(self) -> bool:
        return self._save_to(self.state.path) if self.state.path else self.save_as()

    def save_as(self) -> bool:
        start = self.state.path or self._projects_folder() / f"{self.state.display_name}{SUFFIX}"
        start.parent.mkdir(parents=True, exist_ok=True)
        name, _ = QFileDialog.getSaveFileName(self, "Save project as", str(start), FILE_FILTER)
        if not name:
            return False
        path = Path(name)
        return self._save_to(path if path.suffix else path.with_suffix(SUFFIX))

    def _save_to(self, path: Path) -> bool:
        self.state.write_editor()
        try:
            project.save(self.state.project, path)
        except ProjectError as exc:
            self._error("Save project", str(exc))
            return False
        self.state.doc.mark_saved()
        self.recovery.clear()
        self.state.path, self.state.display_name = path, path.stem
        self._remember(path)
        self.state.projectChanged.disconnect(self.canvas._project_changed)  # keep the view and the tool
        self.state.projectChanged.emit()
        self.state.projectChanged.connect(self.canvas._project_changed)
        self.show_message(f"Saved {path}", False)
        return True

    # recent files

    def recent(self) -> list[Path]:
        stored = self.settings.value("recent", [])
        names = [stored] if isinstance(stored, str) else list(stored or [])
        return [Path(n) for n in names if Path(n).is_file()]

    def _remember(self, path: Path) -> None:
        paths = [str(path.resolve())] + [str(p) for p in self.recent()]
        self.settings.setValue("recent", list(dict.fromkeys(paths))[:8])

    def _fill_recent(self) -> None:
        self.recent_menu.clear()
        for path in self.recent():
            action = self.recent_menu.addAction(path.stem, lambda p=path: self.open_path(p))
            action.setToolTip(str(path))
        if self.recent_menu.isEmpty():
            self.recent_menu.addAction("No recent projects").setEnabled(False)

    # -- autosave and recovery --------------------------------------------

    def autosave(self) -> None:
        state = self.state
        if not state.doc.dirty:
            self.recovery.clear()
            return
        mark = (id(state.doc), state.board.revision)
        if mark == self._autosaved:
            return
        state.write_editor()
        try:
            self.recovery.write(state.project, state.path, state.display_name)
            self._autosaved = mark
        except OSError as exc:
            self.messages.log_error(f"Autosave failed: {exc}")

    def offer_recovery(self) -> bool:
        """Ask about work left by a crash. Returns True if some was restored."""
        for found in self.recovery.find():
            when = found.saved_at.strftime("%d %B %Y, %H:%M")
            box = QMessageBox(
                QMessageBox.Icon.Question,
                "Recover unsaved work",
                f"{APP_NAME} closed unexpectedly while {found.name} had unsaved changes.\n\n"
                f"The last automatic copy is from {when}.",
                parent=self,
            )
            restore = box.addButton("Recover", QMessageBox.ButtonRole.AcceptRole)
            discard = box.addButton("Delete the copy", QMessageBox.ButtonRole.DestructiveRole)
            box.addButton("Ask me later", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            if box.clickedButton() is discard:
                found.file.unlink(missing_ok=True)
            elif box.clickedButton() is restore:
                self.restore(found)
                return True
        return False

    def restore(self, found) -> None:
        self._opened(found.project, found.original, found.name)
        self.state.doc.mark_unsaved()
        self.autosave()  # the work is safe in this session's copy before the old one goes
        found.file.unlink(missing_ok=True)
        self._refresh()
        self.show_message("Recovered. Save the project to keep it.", False)

    # -- help and closing -------------------------------------------------

    def show_start(self) -> None:
        dialog = StartDialog(self.recent(), self)
        dialog.exec()
        choice, path = dialog.choice
        if choice == "new":
            self.new_project()
        elif choice == "open":
            self.open_dialog()
        elif choice == "example":
            self.open_example()
        elif choice == "guide":
            self.open_example()
            GuideDialog(self).show()
        elif choice == "recent" and path:
            self.open_path(path)

    def show_shortcuts(self) -> None:
        rows = []
        for action in self.actions_.values():
            keys = [s.toString(QKeySequence.SequenceFormat.NativeText) for s in action.shortcuts()]
            if keys:
                text = action.text().split(" “")[0].replace("&", "").rstrip("…")
                rows.append((text, ", ".join(keys)))
        rows += [
            ("Pan", "Right or middle drag, Space + drag"),
            ("Zoom", "Mouse wheel"),
            ("While routing: swap the corner", "/"),
            ("While routing: step back", "Backspace"),
            ("While routing: finish", "Enter or double-click"),
        ]
        ShortcutsDialog(rows, self).exec()

    def about(self) -> None:
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<b>{APP_NAME} {__version__}</b><p>A PCB editor that keeps your work on your own computer.</p>"
            "<p>This version does not check clearances or export manufacturing files. "
            "Do not order boards from it yet.</p><p>Uses Qt for Python under the LGPL v3.</p>",
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        self.canvas.tool.cancel()
        if not self.confirm_discard():
            event.ignore()
            return
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.setValue("window/state", self.saveState())
        self._timer.stop()
        self.recovery.close()
        event.accept()
