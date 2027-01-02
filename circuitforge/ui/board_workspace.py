"""The PCB workspace: board tools, routing options and editing commands."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QActionGroup, QMouseEvent
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QFileDialog,
    QInputDialog,
    QLabel,
    QMenu,
    QMenuBar,
    QToolBar,
    QToolButton,
)

from ..core import ops, rule_ops
from ..core.checks import Issue, Severity
from ..core.document import Document
from ..core.geometry import Point
from ..core.model import (
    OUTLINE_ID,
    Component,
    Cutout,
    FootprintDef,
    Layer,
    Net,
    Outline,
    SilkText,
    Trace,
    Via,
    Zone,
)
from ..core.model import SIDES as OUTER
from ..core.project import write_atomic
from ..core.report import to_csv, to_html
from ..core.routing import CornerMode
from ..core.units import Unit
from .base_canvas import ToolEvent
from .canvas import BoardCanvas
from .dialogs import BoardShapeDialog
from .fit_dialog import FitBoardDialog
from .fixing import ARRANGED, MATCHED, ROUTED, TIDIED
from .layers_dialog import CopperLayersDialog
from .lengths_panel import LengthsPanel, selected_nets
from .pair_tool import PairTool
from .pairs_panel import PairsPanel
from .panels import DrcPanel, ExplorerPanel, LayersPanel, LibraryPanel, NetsPanel, PropertiesPanel
from .placement_search import PlacementSearch
from .placements_dialog import PlacementsDialog
from .render import Renderer
from .rules_dialog import DesignRulesDialog
from .selection_filter import EVERYTHING, INNER_ONLY, KINDS, NOTHING, PRESETS, SIDES
from .state import GRIDS_MIL, GRIDS_MM, TRACE_WIDTHS, TRACE_WIDTHS_MIL, VIA_SIZES
from .text_tool import FONT_NAMES, TextDialog, TextTool, change_texts, show_side
from .tools import (
    ConnectTool,
    CutoutCircleTool,
    CutoutPolygonTool,
    CutoutRectTool,
    CutoutSlotTool,
    MeasureTool,
    OutlineCircleTool,
    OutlinePolygonTool,
    OutlineRectTool,
    PlaceTool,
    RouteTool,
    SelectTool,
    Tool,
    ViaTool,
    ZoneTool,
    add_zone,
    insert_corner,
    zone_net,
)
from .widgets import ChoiceCombo, ask_new_net, plural, value_combo
from .workspace import Workspace

if TYPE_CHECKING:
    from .main_window import MainWindow

TOOLS: dict[str, type[Tool]] = {
    "select": SelectTool,
    "route": RouteTool,
    "pair": PairTool,
    "via": ViaTool,
    "connect": ConnectTool,
    "zone": ZoneTool,
    "text": TextTool,
    "outline_rect": OutlineRectTool,
    "outline_circle": OutlineCircleTool,
    "outline_polygon": OutlinePolygonTool,
    "cutout_rect": CutoutRectTool,
    "cutout_circle": CutoutCircleTool,
    "cutout_slot": CutoutSlotTool,
    "cutout_polygon": CutoutPolygonTool,
    "measure": MeasureTool,
}


OUTLINE_TOOLS = ("outline_rect", "outline_circle", "outline_polygon")
CUTOUT_TOOLS = ("cutout_rect", "cutout_circle", "cutout_slot", "cutout_polygon")
EDGE_TOOLS = (*OUTLINE_TOOLS, *CUTOUT_TOOLS)


def looks(text: SilkText) -> dict[str, object]:
    """Everything about a text that its dialog can change."""
    return {name: getattr(text, name) for name in ("text", "side", "font", "height", "thickness", "rotation")}


class BoardWorkspace(Workspace):
    key = "pcb"
    title = "PCB"
    flip_label = "Flip to other side"

    canvas: BoardCanvas

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        state, colors = self.state, window.colors
        self.renderer = Renderer(colors)
        self.canvas = self.area = BoardCanvas(state, self.renderer)
        self.explorer = ExplorerPanel(state)
        self.library = LibraryPanel(self.renderer)
        self.nets = NetsPanel(state)
        self.lengths = LengthsPanel(state)
        self.pairs = PairsPanel(state)
        self.properties = PropertiesPanel(state)
        self.layers = LayersPanel(state, colors)
        self.messages = DrcPanel(state, colors)
        self.placements = PlacementSearch(state, window.recovery.folder.parent / "placements")
        self.placements.chip.clicked.connect(self.recommend_placements)
        self.placements.ended.connect(self._placements_ready)
        self._placing = False  # while the window with the suggestions is open
        self.canvas.toolChanged.connect(self._tool_changed)
        self.canvas.menuRequested.connect(self.context_menu)
        # Queued, so that the mouse event is over before the dialog opens.
        self.canvas.textRequested.connect(self.edit_text, Qt.ConnectionType.QueuedConnection)
        self.properties.editTextRequested.connect(self.edit_text, Qt.ConnectionType.QueuedConnection)
        self.library.placeRequested.connect(self.place_footprint)
        self.layers.colorChanged.connect(window.restyle)
        self.layers.layerClicked.connect(self.set_layer)
        self.layers.layersRequested.connect(self.edit_layers)
        self.explorer.showRequested.connect(self._show_from_explorer)
        self.lengths.showRequested.connect(self._show_from_explorer)
        self.lengths.matchRequested.connect(self.match_lengths)
        self.pairs.showRequested.connect(self._show_from_explorer)
        self.pairs.matchRequested.connect(self.match_pair)
        self.pairs.routeRequested.connect(self.route_pair)
        self.messages.showRequested.connect(self.show_issue)
        self.messages.acceptRequested.connect(self.accept_issue)
        self.messages.restoreRequested.connect(
            lambda key: state.run("Stop accepting", lambda: rule_ops.stop_accepting(state.board, key))
        )
        self.messages.rulesRequested.connect(self.edit_rules)
        self.messages.checkRequested.connect(self.check)
        self.messages.reportRequested.connect(self.save_report)

    @property
    def doc(self) -> Document:
        return self.state.doc

    def counts(self) -> str:
        return self.messages.counts()

    # -- actions and toolbars ---------------------------------------------

    def build(self, bar: QMenuBar) -> None:
        state = self.state
        board = bar.addMenu("&Board")
        self.menus.append(board)
        add = self.action
        self.tool_group = QActionGroup(self.window)
        for key, text, shortcut, tip in (
            ("select", "&Select and move", "S", "Select and move objects"),
            ("connect", "&Connect pads", "C", "Put two pads on the same net"),
            ("route", "&Route trace", "X", "Draw copper traces"),
            ("pair", "Route &pair", "D", "Draw both traces of a differential pair together"),
            ("via", "Place &via", "V", "Place a via, or change layer while routing"),
            ("zone", "Copper &zone", "N", "Draw an area that is filled with copper, such as a ground plane"),
            ("text", "&Text on the silkscreen", "T", "Write on the top or bottom of the board"),
            ("outline_rect", "&Rectangular board", "B", "Draw a rectangular board edge"),
            ("outline_circle", "R&ound board", None, "Draw a round board edge"),
            ("outline_polygon", "Board of any &shape", "P", "Draw the board edge corner by corner"),
            ("cutout_rect", "Rectangular &cut-out", "Shift+B", "Cut a rectangle out of the board"),
            ("cutout_circle", "Round c&ut-out", None, "Cut a circle out of the board"),
            ("cutout_slot", "S&lot", None, "Cut a slot with round ends into the board"),
            ("cutout_polygon", "Cut-out of &any shape", None, "Cut a shape out of the board, corner by corner"),
            ("measure", "&Measure distance", "M", "Measure between two points"),
        ):
            action = add(f"tool_{key}", text, lambda k=key: self.use_tool(k), shortcut, key, tip)
            action.setCheckable(True)
            self.tool_group.addAction(action)
            if key == "outline_rect":
                board.addMenu(self._edge_menu())
            if key not in EDGE_TOOLS:
                board.addAction(action)
        self._fill_edge_menu()
        board.addMenu(self._filter_menu())
        board.addAction(
            add(
                "select_similar",
                "Select si&milar",
                self.select_similar,
                tip="Add parts of the same value and footprint, traces of the same width and layer, vias of the same size",
            )
        )
        board.addAction(
            add(
                "select_edges",
                "Select board &edges",
                self.select_edges,
                tip="Select the edge of the board and all cut-outs, whatever the filter says",
            )
        )
        board.addSeparator()
        board.addAction(add("top", "Work on &top copper", lambda: self.set_layer(Layer.TOP), "PgUp"))
        board.addAction(add("bottom", "Work on &bottom copper", lambda: self.set_layer(Layer.BOTTOM), "PgDown"))
        inner = "Inner layers come between the top and the bottom"
        board.addAction(add("layer_down", "Next layer &down", lambda: self.step_layer(1), "Shift+PgDown", tip=inner))
        board.addAction(add("layer_up", "Next layer &up", lambda: self.step_layer(-1), "Shift+PgUp", tip=inner))
        board.addAction(
            add(
                "focus_layer",
                "Dim the other layers",
                state.set_focus_layer,
                "Ctrl+H",
                "focus",
                "Show only the layer you work on clearly. The others stay visible behind it",
                checkable=True,
            )
        )
        board.addAction(
            add("copper_layers", "Copper &layers…", self.edit_layers, tip="Add, name or remove inner layers")
        )
        board.addAction(
            add(
                "go_around",
                "Traces go &around obstacles",
                self.set_go_around,
                "Shift+X",
                "go_around",
                "A trace that you draw finds its way around pads, traces, vias and holes, at the distance that the rules ask for",
                checkable=True,
            )
        )
        board.addAction(add("next_width", "Next trace width", lambda: self.step_width(1), "W"))
        board.addAction(add("prev_width", "Previous trace width", lambda: self.step_width(-1), "Shift+W"))
        board.addSeparator()
        board.addAction(
            add(
                "board_zone",
                "Cover the board with a copper zone",
                self.cover_board,
                tip="Adds a zone on the active layer, for the active net or ground",
            )
        )
        board.addAction(add("new_net", "New &net…", lambda: self._new_net(), "Ctrl+E"))
        board.addAction(add("place", "Find a &footprint…", self.focus_library, "A"))
        board.addSeparator()
        board.addAction(
            add(
                "placements",
                "Recommend &placements…",
                self.recommend_placements,
                None,
                "arrange",
                "Compare several ways to place the connectors and all other parts",
            )
        )
        board.addAction(
            add(
                "arrange",
                "&Arrange parts…",
                self.arrange,
                tip="Suggest places for the selected parts, or for all. Connectors stay where they are",
            )
        )
        board.addAction(
            add("route_missing", "Route &missing connections…", self.route_missing, None, "autoroute", "Suggest traces")
        )
        board.addAction(
            add(
                "tidy",
                "&Tidy traces…",
                self.tidy,
                tip="Suggest shorter ways and cleaner angles for existing traces, of the selected net or of all",
            )
        )
        board.addAction(
            add(
                "match_lengths",
                "&Match lengths…",
                self.match_lengths,
                None,
                "lengths",
                "Make the traces of every length group equally long",
            )
        )
        board.addSeparator()
        board.addAction(add("drc", "&Check design rules", self.check, "F7", "drc", "Check the whole board"))
        live = add(
            "drc_live",
            "Check while &editing",
            self.state.set_live_check,
            tip="Check after every change",
            checkable=True,
        )
        live.setChecked(self.state.live_check)
        board.addAction(live)
        board.addAction(
            add("drc_rules", "&Design rules…", self.edit_rules, None, "rules", "Limits, net classes and severities")
        )
        board.addAction(add("drc_report", "Save check re&port…", self.save_report))
        board.addSeparator()
        for key in ("update_pcb", "update_sheet", "link"):
            board.addAction(self.window.actions_[key])
        board.addAction(
            add(
                "show_in_schematic",
                "Show in s&chematic",
                lambda: self.window.link.show_parts("schematic"),
                "Ctrl+Shift+P",
                tip="Go to the selected parts in the schematic and highlight them",
            )
        )

    def _edge_menu(self) -> QMenu:
        self.edge_menu = QMenu("Board &edge and cut-outs", self.window)
        return self.edge_menu

    def _fill_edge_menu(self) -> None:
        shape = self.action(
            "board_shape", "Board &size and corners…", self.board_shape, tip="Type the size of the board and its radius"
        )
        fit = self.action(
            "fit_board",
            "&Fit board to the parts…",
            self.fit_board,
            tip="Make the board as small as its parts allow, and cut away empty areas",
        )
        self.edge_menu.addActions([shape, fit])
        for group in (OUTLINE_TOOLS, CUTOUT_TOOLS):
            self.edge_menu.addSeparator()
            for key in group:
                self.edge_menu.addAction(self.window.actions_[f"tool_{key}"])

    def fit_board(self) -> None:
        dialog = FitBoardDialog(self.state, self.window.colors, self.window)
        if dialog.exec() == QDialog.DialogCode.Accepted and self.state.run("Fit board to the parts", dialog.changes):
            self.use_tool("select")
            self.state.select({OUTLINE_ID})
            self.canvas.zoom_fit()

    def board_shape(self) -> None:
        dialog = BoardShapeDialog(self.state, self.window)
        if dialog.exec() == QDialog.DialogCode.Accepted and self.state.run("Change board shape", dialog.changes):
            self.use_tool("select")
            self.state.select({OUTLINE_ID})
            self.canvas.zoom_fit()

    def _filter_menu(self) -> QMenu:
        """What can be selected: ready-made choices, then every kind and side by itself."""
        state = self.state
        self.filter_menu = QMenu("Selection &filter", self.window)
        for name, preset in PRESETS.items():
            tip = "Copper of these layers: traces and zones, without vias" if "copper" in name else ""
            self.filter_menu.addAction(
                self.action(f"filter_{name}", name, lambda f=preset: state.set_filter(f), tip=tip)
            )
        self.filter_menu.addSeparator()
        for key, name, preset, tip in (
            ("filter_on", "All on", EVERYTHING, "Let every kind and side be selected"),
            ("filter_off", "All off", NOTHING, "Switch every kind off, then click those that you want"),
        ):
            self.filter_menu.addAction(self.action(key, name, lambda f=preset: state.set_filter(f), tip=tip))
        for group in (KINDS, SIDES):
            self.filter_menu.addSeparator()
            for key, label in group.items():
                if group is KINDS:
                    tip = f"Whether {label.lower()} can be selected"
                else:
                    where = "inner layers" if key == "inner" else f"{key} side"
                    tip = f"Whether what is on the {where} can be selected. Vias need both sides"
                self.filter_menu.addAction(
                    self.action(
                        f"select_{key}",
                        label,
                        lambda on, k=key: state.set_filter(state.filter.switched(k, on)),
                        tip=f"{tip}. Ctrl+click for only this",
                        checkable=True,
                    )
                )
        return self.filter_menu

    def build_toolbars(self) -> None:
        state = self.state
        tools = QToolBar("PCB tools", objectName="toolbar_pcb")
        for key in TOOLS:
            if key in (OUTLINE_TOOLS[0], CUTOUT_TOOLS[0]):
                tools.addWidget(self._tool_button(OUTLINE_TOOLS if key == OUTLINE_TOOLS[0] else CUTOUT_TOOLS))
            elif key not in EDGE_TOOLS:
                tools.addAction(self.window.actions_[f"tool_{key}"])
        tools.addSeparator()
        for key in ("placements", "route_missing", "match_lengths"):
            tools.addAction(self.window.actions_[key])
        tools.addSeparator()
        for key in ("drc", "drc_rules", "update_pcb"):
            tools.addAction(self.window.actions_[key])
        self.window.addToolBar(tools)

        chooser = QToolBar("Selection filter", objectName="toolbar_filter")
        text = QLabel(" Filter ")
        text.setProperty("role", "muted")
        chooser.addWidget(text)
        self.filter_combo = ChoiceCombo(PRESETS)
        self.filter_combo.setPlaceholderText("Custom")
        self.filter_combo.setToolTip("What can be selected. Also applies to what is selected now")
        self.filter_combo.setAccessibleName("Selection filter")
        self.filter_combo.picked.connect(state.set_filter)
        chooser.addWidget(self.filter_combo)
        for key in ("filter_on", "filter_off"):
            chooser.addAction(self.window.actions_[key])
        self._solo: dict[QObject, str] = {}  # buttons that a click with Ctrl switches on alone
        for group in (KINDS, SIDES):
            chooser.addSeparator()
            for key in group:
                action = self.window.actions_[f"select_{key}"]
                chooser.addAction(action)
                button = chooser.widgetForAction(action)
                button.installEventFilter(self)
                self._solo[button] = key
        self.filter_layer = ChoiceCombo({})  # filled in refresh
        self.filter_layer.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.filter_layer.setToolTip("Select only on this copper layer. Vias belong to all layers and are left out")
        self.filter_layer.setAccessibleName("Selection filter layer")
        self.filter_layer.picked.connect(lambda layer: state.set_filter(state.filter.on_layer(layer)))
        self._filter_layer_action = chooser.addWidget(self.filter_layer)
        chooser.addSeparator()
        for key, short in (
            ("select_edges", "Board edges"),
            ("invert", "Invert"),
            ("select_similar", "Similar"),
            ("select_net", "Whole net"),
        ):
            self.window.actions_[key].setIconText(short)  # the bar has to fit on a small screen
        for key in ("select_all", "select_none", "select_edges", "invert", "select_similar", "select_net"):
            chooser.addAction(self.window.actions_[key])
        self.window.addToolBar(Qt.ToolBarArea.BottomToolBarArea, chooser)  # below the board, as wide as it needs
        self.window.addToolBarBreak()

        bar = QToolBar("Routing options", objectName="toolbar_options")
        self.bars += [tools, chooser, bar]

        def label(text: str) -> None:
            widget = QLabel(f" {text} ")
            widget.setProperty("role", "muted")
            bar.addWidget(widget)

        self.layer_combo = ChoiceCombo({})  # filled in refresh
        self.layer_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToContents)
        self.layer_combo.setToolTip("Copper layer to work on (PgUp, PgDown, with Shift one layer at a time)")
        self.layer_combo.picked.connect(self.set_layer)
        label("Layer")
        bar.addWidget(self.layer_combo)
        bar.addAction(self.window.actions_["focus_layer"])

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

        self.corner_combo = ChoiceCombo({mode.value: mode for mode in CornerMode})
        self.corner_combo.setToolTip("How traces turn corners")
        self.corner_combo.picked.connect(lambda mode: state.set_option(corner_mode=mode))
        label("Corners")
        bar.addWidget(self.corner_combo)
        bar.addAction(self.window.actions_["go_around"])

        self.grid_combo = value_combo(
            GRIDS_MM, state.fmt, self._parse_grid, lambda g: state.set_option(grid=g), "Grid spacing (G)", 96
        )
        label("Grid")
        bar.addWidget(self.grid_combo)

        self.unit_combo = ChoiceCombo({unit.value: unit for unit in Unit})
        self.unit_combo.setToolTip("Display units (U)")
        self.unit_combo.picked.connect(lambda unit: state.set_option(units=unit))
        label("Units")
        bar.addWidget(self.unit_combo)
        self.window.addToolBar(bar)

    def _tool_button(self, keys: tuple[str, ...]) -> QToolButton:
        """One button for several tools. It shows the one that was used last."""
        button = QToolButton(popupMode=QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        menu = QMenu(button)
        for key in keys:
            action = self.window.actions_[f"tool_{key}"]
            menu.addAction(action)
            action.toggled.connect(lambda on, a=action: on and button.setDefaultAction(a))
        if keys == OUTLINE_TOOLS:
            menu.addSeparator()
            menu.addActions([self.window.actions_["board_shape"], self.window.actions_["fit_board"]])
        button.setMenu(menu)
        button.setDefaultAction(self.window.actions_[f"tool_{keys[0]}"])
        return button

    def refresh(self) -> None:
        state = self.state
        self.window.actions_["show_in_schematic"].setEnabled(bool(state.selected(Component)))
        layers = {state.board.layer_name(layer): layer for layer in state.board.layers}
        if list(layers) != [self.layer_combo.itemText(i) for i in range(self.layer_combo.count())]:
            self.layer_combo.set_options(layers)
        self.layer_combo.show_value(state.active_layer)
        self.window.actions_["focus_layer"].setChecked(state.focus_layer)
        self._offer_inner(layers)
        self.corner_combo.show_value(state.corner_mode)
        self.window.actions_["go_around"].setChecked(state.go_around)
        self.filter_combo.show_value(state.filter)
        self.filter_combo.setPlaceholderText("Nothing" if state.filter.name == "Nothing" else "Custom")
        self.filter_layer.show_value(state.filter.layer)
        self.window.actions_["select_similar"].setEnabled(bool(state.selection))
        for key in (*KINDS, *SIDES):
            self.window.actions_[f"select_{key}"].setChecked(getattr(state.filter, key))
        self.unit_combo.show_value(state.units)
        nets = [("(no net)", None), *((n.name, n.id) for n in state.board.nets)]
        if nets != [(self.net_combo.itemText(i), self.net_combo.itemData(i)) for i in range(self.net_combo.count())]:
            self.net_combo.clear()
            for name, key in nets:
                self.net_combo.addItem(name, key)
        self.net_combo.setCurrentIndex(max(0, self.net_combo.findData(state.active_net)))
        self.width_combo.fill(state.trace_width, self._widths())
        self.via_combo.fill(state.via_size)
        self.grid_combo.fill(state.grid, self._grids())

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if (
            watched in self._solo
            and isinstance(event, QMouseEvent)
            and event.type() == QEvent.Type.MouseButtonPress
            and event.button() == Qt.MouseButton.LeftButton
            and event.modifiers() & Qt.KeyboardModifier.ControlModifier
        ):
            self.state.set_filter(self.state.filter.alone(self._solo[watched]))
            return True
        return super().eventFilter(watched, event)

    def _offer_inner(self, layers: dict[str, Layer]) -> None:
        """Offer to filter by inner layers where there are some."""
        on = len(layers) > len(OUTER)
        choices = {"All layers": None, **layers}
        if list(choices) != [self.filter_layer.itemText(i) for i in range(self.filter_layer.count())]:
            self.filter_layer.set_options(choices)
            self._filter_layer_action.setVisible(on)
        if (chosen := self.state.filter.layer) and not (on and chosen in layers.values()):
            self.state.set_filter(self.state.filter.on_layer(None))
        presets = {name: preset for name, preset in PRESETS.items() if on or name != INNER_ONLY}
        if len(presets) != self.filter_combo.count():
            self.filter_combo.set_options(presets)
            for key in ("select_inner", f"filter_{INNER_ONLY}"):
                self.window.actions_[key].setVisible(on)
            if not on and self.state.filter == PRESETS[INNER_ONLY]:
                self.state.set_filter(EVERYTHING)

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

    def arrange(self) -> None:
        """Suggest places for the selected parts, or for all when fewer than two are selected."""
        refs = [c.ref for c in self.state.selected(Component)]
        target = ", ".join(refs) if len(refs) > 1 else "all"
        self.canvas.tool.cancel()
        self.window.fixer.ask("arrange_parts", target, ARRANGED, "Looking for a good arrangement…")

    def recommend_placements(self) -> None:
        """Show several placements of the whole board, and use the one that the user picks."""
        self.canvas.tool.cancel()
        board = self.state.board
        if board.outline is None or not any(c.pad_nets for c in board.components):
            self.window.show_message(
                "Draw the board edge first. The parts are placed inside it."
                if board.outline is None
                else "There are no parts with connections to place yet.",
                True,
            )
            return
        if self._placing:
            return
        self._placing = True
        dialog = PlacementsDialog(self.state, self.window.colors, self.placements, self.window)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        self._placing = False
        chosen, changes, plan = dialog.chosen, dialog.changes(), dialog.plan
        dialog.deleteLater()
        if not self.placements.busy:
            self.placements.chip.hide()
        if accepted and chosen and changes and self.state.run("Place parts", changes):
            self.state.check_now()
            self.canvas.zoom_fit()
            more = f", {plural(plan.count, 'layer')}" if plan and not plan.own else ""
            self.window.show_message(f"The board is now: {chosen.name}{more}. Ctrl+Z takes it back.", False)

    def _placements_ready(self, found: bool) -> None:
        if not self._placing:
            text = "Recommended placements are ready. Click Placements at the bottom right to see them."
            self.window.show_message(text if found else self.placements.status, not found)

    def route_missing(self) -> None:
        self.canvas.tool.cancel()
        self.window.fixer.ask("route_net", "all", ROUTED, "Looking for routes…")

    def tidy(self) -> None:
        """Suggest better traces for the net of the selected copper, or for all nets."""
        nets = {o.net for o in self.state.selected_copper() if o.net}
        target = self.state.board.net_name(nets.pop()) if len(nets) == 1 else "all"
        self.canvas.tool.cancel()
        self.window.fixer.ask("tidy_traces", target, TIDIED, "Looking for better ways…")

    def match_lengths(self, group: str = "") -> None:
        """Suggest waves for the shorter traces of a group, or of all groups."""
        if not self.state.board.rules.length_groups:
            self.show_lengths()
            self.window.show_message(
                "First put the nets that belong together in a group: select their traces, then choose New group "
                "in the Lengths panel.",
                True,
            )
            return
        self.canvas.tool.cancel()
        self.window.fixer.ask("match_lengths", group or "all", MATCHED, "Matching the lengths…")

    def match_pair(self, name: str) -> None:
        self.canvas.tool.cancel()
        self.window.fixer.ask("match_lengths", f"pair {name}", MATCHED, "Making the pair equally long…")

    def route_pair(self, key: str) -> None:
        """Show the pads of a pair and take the tool that routes it."""
        if pair := self.state.board.rules.pair(key):
            pads = {p.component_id for p in self.state.board.all_pads() if p.net in pair.nets}
            self.canvas.show_objects(tuple(pads))
        self.use_tool("pair")

    def show_pairs(self) -> None:
        self.window.docks["pairs"].show()
        self.window.docks["pairs"].raise_()

    def _pair_menu(self, menu: QMenu) -> None:
        nets, board = selected_nets(self.state), self.state.board
        known = next((p for n in nets if (p := board.rules.pair_of(n))), None)
        if known:
            menu.addAction(f"Differential pair {known.name}…", lambda: self._edit_pair(known.id))
        elif len(nets) == 2:
            menu.addAction("Make a differential pair…", lambda: self._edit_pair(None, nets))

    def _edit_pair(self, key: str | None, nets: list[str] | None = None) -> None:
        self.show_pairs()
        if key:
            self.pairs.select(key)
            self.pairs.edit_pair()
        else:
            self.pairs.new_pair(nets)

    def show_lengths(self) -> None:
        self.window.docks["lengths"].show()
        self.window.docks["lengths"].raise_()

    def _length_menu(self, menu: QMenu) -> None:
        """Groups for the nets of what is selected."""
        nets = selected_nets(self.state)
        if not nets:
            return
        state, board = self.state, self.state.board
        sub = menu.addMenu("Equal length")

        def put(group: str | None) -> None:
            state.run("Change length group", lambda: rule_ops.set_length_group(state.board, nets, group))
            self.show_lengths()

        def new() -> None:
            if state.run("New length group", lambda: rule_ops.add_length_group(state.board, nets)[1]):
                self.show_lengths()

        text = f"New group of {len(nets)} nets" if len(nets) > 1 else f"New group with {board.net_name(nets[0])}"
        sub.addAction(text, new)
        for group in board.rules.length_groups:
            sub.addAction(f"Add to {group.name}", lambda key=group.id: put(key))
        if any(n.id in nets and n.length_group for n in board.nets):
            sub.addAction("Take out of the group", lambda: put(None))

    def set_layer(self, layer: Layer) -> None:
        if layer is self.state.active_layer:
            self.refresh()
            return
        if isinstance(self.canvas.tool, (RouteTool, PairTool)) and self.canvas.tool.busy:
            self.canvas.tool.add_via(layer)
            self.canvas.update()
            self.refresh()
        else:
            self.state.set_option(active_layer=layer)

    def set_go_around(self, on: bool) -> None:
        self.state.set_go_around(on)
        if isinstance(self.canvas.tool, RouteTool):
            self.canvas.tool.retarget()
            self.canvas.update()

    def step_layer(self, down: int) -> None:
        """Work on the next copper layer below or above this one."""
        layers = self.state.board.layers
        self.set_layer(layers[max(0, min(len(layers) - 1, layers.index(self.state.active_layer) + down))])

    def edit_layers(self) -> None:
        self.canvas.tool.cancel()
        dialog = CopperLayersDialog(self.state, self.window)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.state.run(
                "Change copper layers", lambda: ops.set_layers(self.state.board, dialog.layers(), dialog.gaps())
            )

    def place_footprint(self, footprint: FootprintDef) -> None:
        self.canvas.set_tool(PlaceTool(self.canvas, footprint))
        self.canvas.setFocus()

    def edit_text(self, text: SilkText) -> None:
        """Ask for a new text, or for changes to one. The board shows it while it is typed."""
        state, canvas = self.state, self.canvas
        if text.id and state.board.objects.get(text.id) != text:
            return  # it has changed since
        show_side(state, text.side)
        dialog = TextDialog(state, text, self.window)
        tool = canvas.tool

        def show(new: SilkText) -> None:
            show_side(state, new.side)
            key = text.id or "ghost"
            tool.preview = {key: replace(new, id=key)}
            canvas.update()

        dialog.changed.connect(show)
        show(text)
        dialog.stand_beside(canvas, canvas.view.to_screen(text.position))
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        tool.preview = {}
        canvas.update()
        dialog.deleteLater()
        if not accepted:
            return
        new = dialog.silk
        state.text_style = new
        if text.id:
            state.run("Change text", lambda: ops.change_texts(state.board, [text.id], **looks(new)))
            return
        key, changes = ops.add_text(new)
        if state.run("Add text", changes):
            state.select({key})

    def _text_menu(self, menu: QMenu) -> None:
        state = self.state
        texts: list[SilkText] = state.selected(SilkText)
        if not texts:
            return
        ids = [t.id for t in texts]
        if len(texts) == 1:
            menu.addAction("Edit text…", lambda: self.edit_text(texts[0]))
        for side in OUTER:
            if any(t.side is not side for t in texts):
                menu.addAction(f"Move to {side.value} silkscreen", lambda s=side: change_texts(state, ids, side=s))
        fonts = menu.addMenu("Font")
        for name, font in FONT_NAMES.items():
            action = fonts.addAction(name, lambda f=font: change_texts(state, ids, font=f))
            action.setCheckable(True)
            action.setChecked(all(t.font == font for t in texts))
        menu.addSeparator()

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
            self.state.select_all()

    def select_edges(self) -> None:
        if not self.state.select_edges():
            self.window.show_message(
                "This board has no edge yet. Draw one with B, or use Board > Board edge and cut-outs", True
            )

    def invert_selection(self) -> None:
        self.state.invert_selection()

    def select_similar(self) -> None:
        """Add everything that is like something selected."""

        def look(o: object) -> tuple | None:
            if isinstance(o, Component):
                return Component, o.footprint.name, o.value
            if isinstance(o, Trace):
                return Trace, o.layer, o.width
            if isinstance(o, Via):
                return Via, o.diameter, o.drill
            if isinstance(o, Zone):
                return Zone, o.layer, o.net
            if isinstance(o, SilkText):
                return SilkText, o.side, o.font, o.height
            return Cutout if isinstance(o, Cutout) else None

        state, objects = self.state, self.state.board.objects
        wanted = {look(objects[k]) for k in state.selection} - {None}
        if not wanted:
            self.window.show_message("Select a part, trace, via, zone, text or cut-out first", True)
            return
        state.pick({k for k, o in objects.items() if look(o) in wanted}, add=True)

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
        self.state.pick(o.id for o in (*board.traces, *board.vias) if o.net == net)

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
        picks = self.canvas.pickable(hits)
        grabbed = self.canvas.handle_at(e.screen)  # the handle of a round corner is not on the edge
        if picks and not grabbed and not any(h.id in state.selection for h in picks):
            pad = picks[0].pad
            state.select({picks[0].id}, (picks[0].id, pad.number) if pad else None)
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
        shape = grabbed[0] if grabbed else board.objects[picks[0].id] if picks else None
        if isinstance(shape, (Outline, Cutout, Zone)):
            self._corner_menu(menu, shape, e)
            if isinstance(shape, Outline):
                menu.addAction(self.window.actions_["fit_board"])
        if state.selection:
            if menu.actions():
                menu.addSeparator()
            if state.selected(Component):
                menu.addAction(self.window.actions_["show_in_schematic"])
                menu.addSeparator()
            self._text_menu(menu)
            for key_ in ("rotate", "flip", "duplicate", "delete"):
                menu.addAction(self.window.actions_[key_])
            menu.addAction(self.window.actions_["select_similar"])
            if self._selected_net():
                menu.addSeparator()
                menu.addAction(self.window.actions_["highlight"])
                menu.addAction(self.window.actions_["select_net"])
                self._length_menu(menu)
                self._pair_menu(menu)
            if len(state.selection) == 1 and state.selected(Component):
                menu.addSeparator()
                menu.addAction("Edit footprint…", self.window.own_parts.edit_selected)
        else:
            for key_ in ("tool_route", "tool_pair", "tool_connect", "tool_via", "tool_text", "place", "fit"):
                menu.addAction(self.window.actions_[key_])
        menu.addSeparator()
        menu.addMenu(self.filter_menu)
        menu.exec(at)
        menu.deleteLater()

    def _corner_menu(self, menu: QMenu, shape: Outline | Cutout | Zone, e: ToolEvent) -> None:
        state, corner = self.state, self.canvas.to_grid(e.raw)

        def change(label: str, points: tuple[Point, ...], radii: tuple[int, ...]) -> None:
            state.run(label, lambda: ops.set_corners(state.board, shape.id, points, radii))

        edge = None if isinstance(shape, Zone) else shape
        if self.canvas.on_edge(shape, e.raw) and not (edge and edge.is_circle):
            menu.addAction("Add corner here", lambda: change("Add corner", *insert_corner(shape, corner)))
        found = self.canvas.corner_at(e.screen)
        if found and found[0] is shape:
            i = found[1]
            if edge:
                menu.addAction("Round this corner…", lambda: self.ask_radius(edge, i))
            corners = edge.corners if edge else shape.points
            if len(corners) > 3:
                radii = edge.radius_list if edge else (0,) * len(corners)
                rest = (corners[:i] + corners[i + 1 :], radii[:i] + radii[i + 1 :])
                menu.addAction("Remove this corner", lambda: change("Remove corner", *rest))
        if edge and not edge.is_circle:
            menu.addAction("Round all corners…", lambda: self.ask_radius(edge))
            if edge.radii:
                menu.addAction("Make all corners sharp", lambda: change("Sharp corners", edge.corners, ()))

    def ask_radius(self, shape: Outline | Cutout, corner: int | None = None) -> None:
        """Round one corner, or all of them."""
        state = self.state
        old = shape.radius_list[corner or 0] or 2_000_000
        text, ok = QInputDialog.getText(self.window, "Round corners", "Radius", text=state.fmt(old))
        if not ok:
            return
        try:
            radius = state.parse(text)
        except ValueError as exc:
            state.message.emit(str(exc), True)
            return
        which = None if corner is None else {corner}
        state.run("Round corners", lambda: ops.round_corners(state.board, shape.id, radius, which))

    def cover_board(self) -> None:
        state = self.state
        if add_zone(state, lambda: ops.board_zone(state.board, state.active_layer, zone_net(state))):
            net = state.board.net_name(zone_net(state)) if zone_net(state) else "no net yet"
            self.window.show_message(f"Added a zone on {state.active_layer.label.lower()} for {net}", False)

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
        self.canvas.show_issue(issue)

    # -- design rules check -----------------------------------------------

    def check(self) -> None:
        self.state.check_now()
        self.window.docks["messages"].show()
        self.window.show_message(f"Design rules check: {self.counts()}", bool(self.state.drc.count(Severity.ERROR)))

    def accept_issue(self, issue: Issue) -> None:
        reason, ok = QInputDialog.getText(self.window, "Accept a violation", f"{issue.text}\n\nWhy is this acceptable?")
        if ok:
            self.state.run("Accept violation", lambda: rule_ops.accept(self.state.board, issue, reason))

    def edit_rules(self) -> None:
        dialog = DesignRulesDialog(self.state, self.window)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.state.run(
                "Change design rules", lambda: rule_ops.change_rules(self.state.board, dialog.rules, dialog.nets)
            )

    def save_report(self) -> None:
        state = self.state
        if not state.drc_current:
            state.check_now()
        folder = state.path.parent if state.path else Path.home()
        stem = state.path.stem if state.path else state.display_name
        name, _ = QFileDialog.getSaveFileName(
            self.window,
            "Save check report",
            str(folder / f"{stem} check.html"),
            "Web page (*.html);;Table (*.csv)",
        )
        if not name:
            return
        path = Path(name)
        if path.suffix.lower() == ".csv":
            text = "\ufeff" + to_csv(state.board, state.drc, state.units)  # the mark makes Excel read it as UTF-8
        else:
            path = path if path.suffix else path.with_suffix(".html")
            text = to_html(state.board, state.drc, state.units, state.display_name)
        try:
            write_atomic(path, text)
        except OSError as exc:
            self.window.show_message(f"Could not save {path}: {exc.strerror or exc}", True)
            return
        self.window.show_message(f"Saved {path}", False)
