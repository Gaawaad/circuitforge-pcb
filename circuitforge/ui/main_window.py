"""The main window: menus, toolbars, docks, workspaces and project handling."""

from __future__ import annotations

import logging
import re
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QSettings, QStandardPaths, Qt, QTimer
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QKeySequence
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDockWidget,
    QFileDialog,
    QLabel,
    QMainWindow,
    QMessageBox,
    QStackedWidget,
    QTabBar,
    QTabWidget,
    QToolBar,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..core import examples, importers, kicad_export, ops, project
from ..core.conversion import foreign
from ..core.gerber_set import looks_like_fabrication
from ..core.imported import REPORT, Note
from ..core.model import BoardInfo, FootprintDef
from ..core.part_models import set_model_folder
from ..core.project import SUFFIX, Project, ProjectError, write_atomic
from ..core.recognise import explain
from ..core.units import Unit
from .ai_settings import AISettings
from .assistant import AssistantPanel
from .board_link import BoardLink
from .board_workspace import BoardWorkspace
from .calculators_window import CalculatorsWindow
from .chat_window import ChatWindow
from .dialogs import GuideDialog, NewProjectDialog, ShortcutsDialog, StartDialog
from .documents import schematic_pdf
from .earlier_chats import ChatStore
from .examples_dialog import ExamplesDialog
from .export_dialog import ExportDialog
from .fab_view import FabPage
from .fixing import Fixer
from .import_report import ImportReportDialog, has_report
from .kicad_report import KicadReportDialog
from .library_parts import use_library_parts
from .own_parts import OwnParts
from .panels import LIBRARY_SIZES
from .part_finder import ModelFetcher, PartFinder, data_folder
from .recovery import RecoveryStore
from .shape_finder import ShapeFinder
from .sheet_workspace import SheetWorkspace
from .sim_panel import SimPanel
from .state import AppState
from .theme import Palette, apply_style, icon
from .view3d_window import TAB_SETTING, View3DWindow
from .widgets import Shrinkable, plural
from .workspace import Workspace

log = logging.getLogger(__name__)
AUTOSAVE_SECONDS = 20
FILE_FILTER = f"{APP_NAME} projects (*{SUFFIX});;All files (*)"
_PATTERNS = " ".join(i.patterns for i in importers.IMPORTERS)
_PROGRAMS = [f"{i.program} projects ({i.patterns})" for i in importers.IMPORTERS]
IMPORT_FILTER = ";;".join([f"Projects of other programs ({_PATTERNS})", *_PROGRAMS, "All files (*)"])
OPEN_FILTER = ";;".join(
    [f"All projects (*{SUFFIX} {_PATTERNS})", FILE_FILTER.split(";;")[0], *_PROGRAMS, "All files (*)"]
)
LAYOUT_KEY = "window/state-3.2"  # changes when panels or toolbars are rearranged


Page = View3DWindow | FabPage
#: What works on the design and rests while a tab is shown that is not part of it.
_DESIGN_ACTIONS = (
    *("undo", "redo", "duplicate", "delete", "rotate", "rotate_cw", "flip", "select_all", "select_none"),
    *("select_net", "invert", "zoom_selection", "highlight"),
    *(f"nudge{many}_{name}" for many in ("", "10") for name in ("Left", "Right", "Up", "Down")),
)
#: Height below which the content of a panel is not squeezed any further.
_LEAST_HEIGHT = 110
_DESIGN_DOCKS = ("explorer", "library", "properties", "messages")


class MainWindow(QMainWindow):
    def __init__(self, settings: QSettings, recovery_folder: Path) -> None:
        super().__init__()
        self.settings = settings
        self.colors = Palette(settings)
        self.state = AppState(settings)
        self.recovery = RecoveryStore(recovery_folder)
        self.chats = ChatStore(recovery_folder.parent / "chats")
        self.own_parts = OwnParts(self, recovery_folder.parent / "library")
        set_model_folder(data_folder(recovery_folder))
        self.model_fetcher = ModelFetcher(self)
        self.model_fetcher.arrived.connect(self._model_arrived)
        self._finder: PartFinder | None = None
        self._shape_finder: ShapeFinder | None = None
        self._autosaved: object = None
        self.actions_: dict[str, QAction] = {}
        self._icons: list[tuple[str, QAction]] = []

        self.link = BoardLink(self)
        self.fixer = Fixer(self)
        # Tabs beside the workspaces, made when they are first asked for.
        self._view3d: View3DWindow | None = None
        self._fab: FabPage | None = None
        self.page: Page | None = None  # the one that is shown, if any
        self._hidden_docks: list[QDockWidget] = []
        # Sizes of the panels, because Qt shares the room out anew whenever some of them come or go.
        self._widths: dict[str, int] = {}  # the same in both workspaces
        self._heights: dict[str, dict[str, int]] = {}  # of each workspace, which have different panels
        self.sheet = SheetWorkspace(self)
        self.pcb = BoardWorkspace(self)
        self.workspaces: dict[str, Workspace] = {w.key: w for w in (self.sheet, self.pcb)}
        self.active: Workspace = self.pcb
        self.tabs = QTabWidget(documentMode=True, tabsClosable=True)
        self.tabs.tabCloseRequested.connect(self._close_tab)
        self.tabs.tabBar().setDrawBase(False)
        for workspace in self.workspaces.values():
            index = self.tabs.addTab(workspace.area, workspace.title)
            for side in (QTabBar.ButtonPosition.LeftSide, QTabBar.ButtonPosition.RightSide):
                self.tabs.tabBar().setTabButton(index, side, None)  # these two stay
        # The 3D view itself is made when it is first looked at, so that the program starts as quickly as before.
        self._view3d_tab = QWidget()
        if settings.value(TAB_SETTING, True, type=bool):
            self.tabs.addTab(self._view3d_tab, View3DWindow.title)
        self.tabs.setCurrentWidget(self.pcb.area)
        self.setCentralWidget(self.tabs)

        self.ai = AISettings(settings)
        self.assistant = AssistantPanel(self, self.ai)
        self.simulation = SimPanel(self, self.state, self.colors, settings)
        self.sheet.canvas.probe_clicked = self._probe
        self._calculators: CalculatorsWindow | None = None
        self._build_status()
        self._build_docks()
        self.chat = ChatWindow(self, self.assistant)
        self._build_actions()
        self._build_toolbars()
        self._connect()
        self.resize(1380, 860)
        self._default_layout = self.saveState()
        if geometry := settings.value("window/geometry"):
            self.restoreGeometry(geometry)
        for key, workspace in self.workspaces.items():
            if sizes := settings.value(f"window/library_{key}"):
                workspace.library.split.restoreState(sizes)
        self._restore_layout(settings.value(LAYOUT_KEY), start=True)
        self._timer = QTimer(self, interval=AUTOSAVE_SECONDS * 1000)
        self._timer.timeout.connect(self.autosave)
        self._timer.start()
        self.apply_theme()
        self.show_message(self.active.canvas.tool.hint, False)

    # -- workspaces -------------------------------------------------------

    def show_workspace(self, key: str, carry_selection: bool = True) -> None:
        """Switch between the schematic and the PCB, keeping the same parts selected."""
        new = self.workspaces[key]
        page = self.page
        if new is not self.active:
            self._remember_sizes()
        self._leave_page()
        if new is self.active:
            if page:
                self._activate(new)
            return
        if carry_selection:
            self._carry_selection(new)
        self.active.remember_bars()
        self.active.canvas.tool.cancel()
        news = self.link.show_board() if new is self.pcb else self.link.show_schematic()
        self._activate(new)
        if news:
            self.show_message(*news)

    def _activate(self, new: Workspace) -> None:
        self._leave_page()
        self.active = new
        self.tabs.setCurrentWidget(new.area)
        for stack, name in self._stacks:
            stack.setCurrentWidget(getattr(new, name))
        for workspace in self.workspaces.values():
            if workspace is not new:
                workspace.set_active(False)
        new.set_active(True)
        self.actions_["flip"].setText(new.flip_label)
        self.actions_["flip"].setToolTip(f"{new.flip_label} (F)")
        self.state.project.editor["workspace"] = new.key
        self._refresh()
        self._restore_sizes(new.key)
        self.counts.setText(new.counts())
        self.show_message(new.canvas.tool.hint, False)
        new.canvas.setFocus()

    def _remember_sizes(self, key: str = "") -> None:
        if self.page is not None:
            return  # some panels are hidden, and the sizes were noted before
        # Qt keeps panels behind others of the same group outside the window.
        docks = {k: d for k, d in self.docks.items() if self._placed(d) and d.geometry().right() > 0}
        below = self._docks_below()
        self._widths = {k: d.width() for k, d in docks.items() if d not in below}
        self._heights[key or self.active.key] = {k: d.height() + self._tabs_height(d) for k, d in docks.items()}

    @staticmethod
    def _placed(dock: QDockWidget) -> bool:
        return not dock.isHidden() and not dock.isFloating()

    def _docks_below(self) -> list[QDockWidget]:
        return [d for d in self.docks.values() if self.dockWidgetArea(d) == Qt.DockWidgetArea.BottomDockWidgetArea]

    def _tabs_height(self, dock: QDockWidget) -> int:
        """Height of the tabs below a panel that shares its place with others. It counts as part of the panel."""
        if not any(self._placed(d) for d in self.tabifiedDockWidgets(dock)):
            return 0
        bars = self.findChildren(QTabBar, options=Qt.FindChildOption.FindDirectChildrenOnly)
        return max((bar.sizeHint().height() for bar in bars), default=0)

    def _restore_sizes(self, key: str) -> None:
        self.layout().activate()  # with the toolbars and panels of now, or what follows would be fitted once more
        for sizes, way in (
            (self._widths, Qt.Orientation.Horizontal),
            (self._heights.get(key, {}), Qt.Orientation.Vertical),
        ):
            sizes = {k: size for k, size in sizes.items() if self._placed(self.docks[k])}
            if sizes:
                self.resizeDocks([self.docks[k] for k in sizes], list(sizes.values()), way)

    def _show_tab(self, index: int) -> None:
        widget = self.tabs.widget(index)
        for key, workspace in self.workspaces.items():
            if workspace.area is widget:
                self.show_workspace(key)
                return
        if widget is self._view3d_tab:
            self.show_3d()
        elif isinstance(widget, View3DWindow | FabPage):
            self.show_page(widget)

    def show_page(self, page: Page) -> None:
        """Show a tab that is not a workspace. Commands that change the design rest meanwhile."""
        if self.page is page:
            return
        if self.page is None:
            if isinstance(page, View3DWindow) and self.active is self.sheet:
                self._carry_selection(self.pcb)
            self._remember_sizes()
            self.active.remember_bars()
            self.active.canvas.tool.cancel()
        self._leave_page()
        self.active.set_active(False)
        self._hidden_docks = [d for k, d in self.docks.items() if k in _DESIGN_DOCKS and not d.isHidden()]
        for dock in self._hidden_docks:
            dock.hide()
        self.page = page
        if self.tabs.indexOf(page) < 0:
            # Always in the same order, wherever the user opened them first.
            last = self.tabs.count()
            self.tabs.insertTab(last if isinstance(page, FabPage) else len(self.workspaces), page, page.title)
        self.tabs.setCurrentWidget(page)
        if page is self._view3d and (empty := self.tabs.indexOf(self._view3d_tab)) >= 0:
            self.tabs.removeTab(empty)  # the real one took its place
        self._refresh()
        self.counts.clear()
        self._show_position(None, None)
        self.show_message(page.hint, False)
        page.setFocus()

    def _leave_page(self) -> None:
        if self.page is None:
            return
        self.page = None
        for dock in self._hidden_docks:
            dock.show()
        self._hidden_docks = []
        for key in _DESIGN_ACTIONS:
            self.actions_[key].setEnabled(True)
        self.active.set_active(True)

    def _close_tab(self, index: int) -> None:
        page = self.tabs.widget(index)
        if page is self.page:
            self.show_workspace(self.active.key)
        self.tabs.removeTab(self.tabs.indexOf(page))
        if page is not self._fab:
            self.settings.setValue(TAB_SETTING, False)  # closed is closed, also at the next start

    def _carry_selection(self, new: Workspace) -> None:
        pairs = [(c.symbol, c.id) for c in self.state.board.components if c.symbol]
        if new is self.sheet:
            matches = [symbol for symbol, part in pairs if part in self.state.selection]
        else:
            matches = [part for symbol, part in pairs if symbol in self.state.sheet.selection]
        if matches:
            new.model.select(matches)

    def _restore_layout(self, layout, start: bool = False) -> None:
        """Toolbars and panels of the inactive workspace are hidden, but not forgotten."""
        self._leave_page()
        self._heights = {}
        for workspace in self.workspaces.values():
            workspace.show_bars()
        if layout:
            self.restoreState(layout)
        self.layout().activate()
        self._remember_sizes(self.pcb.key)  # some of its panels are hidden when the program starts with the schematic
        for workspace in self.workspaces.values():
            workspace.remember_bars()
        self.chat.layout_restored(start)
        self._activate(self.active)

    def _layout(self):
        self._remember_sizes()
        self._leave_page()
        self.active.remember_bars()
        for workspace in self.workspaces.values():
            workspace.show_bars()
        self._restore_sizes(self.pcb.key)  # it has the most panels
        layout = self.saveState()
        self._activate(self.active)
        return layout

    def reset_layout(self) -> None:
        for workspace in self.workspaces.values():
            workspace.library.split.setSizes(LIBRARY_SIZES)
        self._restore_layout(self._default_layout)

    # -- construction -----------------------------------------------------

    # -- parts collection -------------------------------------------------

    @property
    def finder(self) -> PartFinder:
        if self._finder is None:
            self._finder = PartFinder(self)
        return self._finder

    def find_parts(self, text: str | None = None, footprints: bool = False) -> None:
        self.finder.open_with(text, footprints)

    def find_shape(self, footprint: FootprintDef, now: str, who: str = "") -> None:
        """Look for the 3D shape of a footprint on the board."""
        if self._shape_finder is None:
            self._shape_finder = ShapeFinder(self)
            self._shape_finder.chosen.connect(lambda *a: self._view3d and self._view3d.use_library_shape(*a))
        self._shape_finder.open_for(footprint, now, who)

    def _model_arrived(self, path: str, mesh: object, problem: str) -> None:
        if self._view3d is not None:
            self._view3d.model_arrived(path, mesh, problem)
        if problem and not any(f is not None and f.isVisible() for f in (self._finder, self._shape_finder)):
            self.show_message(problem, True)

    def _build_docks(self) -> None:
        self.setDockNestingEnabled(True)
        self.setCorner(Qt.Corner.BottomRightCorner, Qt.DockWidgetArea.RightDockWidgetArea)
        self.docks: dict[str, QDockWidget] = {}
        self._stacks: list[tuple[QStackedWidget, str]] = []
        left, right = Qt.DockWidgetArea.LeftDockWidgetArea, Qt.DockWidgetArea.RightDockWidgetArea
        for key, title, area in (
            ("explorer", "Project", left),
            ("nets", "Nets", left),
            ("lengths", "Lengths", left),
            ("pairs", "Pairs", left),
            ("library", "Library", left),
            ("properties", "Properties", right),
            ("layers", "Layers", right),
            ("messages", "Messages", Qt.DockWidgetArea.BottomDockWidgetArea),
            ("assistant", "Assistant", right),
            ("simulation", "Simulation", Qt.DockWidgetArea.BottomDockWidgetArea),
        ):
            dock = QDockWidget(title, self)
            dock.setObjectName(f"dock_{key}")
            if key in ("nets", "lengths", "pairs", "layers"):  # only of use for the PCB
                dock.setWidget(Shrinkable(getattr(self.pcb, key), _LEAST_HEIGHT))
                self.pcb.bars.append(dock)
            elif key == "simulation":
                dock.setWidget(Shrinkable(self.simulation, _LEAST_HEIGHT))
                self.sheet.bars.append(dock)
            elif key == "assistant":
                pass  # filled by the ChatWindow, when the chat is pinned to the side
            else:
                stack = QStackedWidget()
                for workspace in self.workspaces.values():
                    stack.addWidget(getattr(workspace, key))
                self._stacks.append((stack, key))
                dock.setWidget(self._below_fix_bar(stack) if key == "messages" else Shrinkable(stack, _LEAST_HEIGHT))
            self.addDockWidget(area, dock)
            self.docks[key] = dock
        self.tabifyDockWidget(self.docks["explorer"], self.docks["nets"])
        self.tabifyDockWidget(self.docks["nets"], self.docks["lengths"])
        self.tabifyDockWidget(self.docks["lengths"], self.docks["pairs"])
        # The assistant has the full height of a column of its own, opened when it is wanted.
        self.splitDockWidget(self.docks["properties"], self.docks["assistant"], Qt.Orientation.Horizontal)
        self.splitDockWidget(self.docks["properties"], self.docks["layers"], Qt.Orientation.Vertical)
        self.docks["assistant"].hide()
        self.tabifyDockWidget(self.docks["messages"], self.docks["simulation"])
        self.docks["simulation"].hide()
        self.docks["explorer"].raise_()
        self.resizeDocks([self.docks["explorer"], self.docks["library"]], [210, 470], Qt.Orientation.Vertical)
        self.resizeDocks([self.docks["explorer"], self.docks["properties"]], [270, 290], Qt.Orientation.Horizontal)
        self.resizeDocks([self.docks["properties"], self.docks["layers"]], [440, 320], Qt.Orientation.Vertical)
        self.resizeDocks([self.docks["messages"]], [240], Qt.Orientation.Vertical)

    def _below_fix_bar(self, stack: QWidget) -> QWidget:
        box = QWidget()
        column = QVBoxLayout(box)
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self.fixer.bar)
        column.addWidget(stack, 1)
        return box

    def add_action(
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
            self._icons.append((icon_name, action))
        self.actions_[key] = action
        self.addAction(action)
        return action

    def _build_actions(self) -> None:
        bar = self.menuBar()
        add = self.add_action

        file = bar.addMenu("&File")
        file.addAction(add("new", "&New project…", self.new_project, "Ctrl+N", "new"))
        file.addAction(add("open", "&Open…", self.open_dialog, "Ctrl+O", "open"))
        self.recent_menu = file.addMenu("Open &recent")
        self.recent_menu.aboutToShow.connect(self._fill_recent)
        file.addAction(
            add(
                "import",
                "&Import a project…",
                self.import_dialog,
                tip="Open a project of another program as a new project",
            )
        )
        file.addAction(
            add(
                "open_fab",
                "Open &Gerber and drill files…",
                self.open_fab_dialog,
                tip="Look at production files of any program, and compare them with the board",
            )
        )
        file.addAction(add("import_report", "Import re&port…", self.show_import_report))
        file.aboutToShow.connect(
            lambda: self.actions_["import_report"].setEnabled(has_report(self.state.project.editor))
        )
        file.addAction(add("example", "Open an &example…", self.choose_example))
        file.addSeparator()
        file.addAction(add("save", "&Save", self.save, "Ctrl+S", "save"))
        file.addAction(add("save_as", "Save &As…", self.save_as, "Ctrl+Shift+S"))
        file.addSeparator()
        file.addAction(
            add(
                "export",
                "&Export manufacturing files…",
                self.export_files,
                "Ctrl+Shift+E",
                "export",
                "Gerber and drill files, parts list, placement file and drawings",
            )
        )
        file.addAction(
            add(
                "export_kicad",
                "Export to &KiCad…",
                self.export_to_kicad,
                tip="Write the schematic and the PCB as a KiCad project, to go on with it there or to pass it on",
            )
        )
        file.addAction(
            add(
                "schematic_pdf",
                "Save schematic as &PDF…",
                self.save_schematic_pdf,
                tip="One page for every sheet, to print or to pass on",
            )
        )
        file.addSeparator()
        file.addAction(add("quit", "E&xit", self.close, "Ctrl+Q"))

        edit = bar.addMenu("&Edit")
        edit.addAction(add("undo", "&Undo", lambda: self.active.undo(), "Ctrl+Z", "undo"))
        edit.addAction(add("redo", "&Redo", lambda: self.active.redo(), ["Ctrl+Y", "Ctrl+Shift+Z"], "redo"))
        edit.addSeparator()
        edit.addAction(add("duplicate", "&Duplicate", lambda: self.active.duplicate(), "Ctrl+D"))
        edit.addAction(add("delete", "De&lete", lambda: self.active.delete(), "Del", "delete"))
        edit.addAction(add("rotate", "&Rotate 90° left", lambda: self.active.rotate(90), "R", "rotate"))
        edit.addAction(add("rotate_cw", "Rotate 90° right", lambda: self.active.rotate(-90), "Shift+R"))
        edit.addAction(add("flip", "&Flip to other side", lambda: self.active.flip(), "F", "flip"))
        edit.addSeparator()
        edit.addAction(add("select_all", "Select &all", lambda: self.active.select_all(), "Ctrl+A"))
        edit.addAction(add("select_none", "&Unselect all", lambda: self.active.canvas.deselect(), "Ctrl+Shift+A"))
        edit.addAction(
            add(
                "invert",
                "&Invert selection",
                lambda: self.active.invert_selection(),
                tip="Select what is not selected, and unselect the rest",
            )
        )
        edit.addAction(
            add(
                "select_net",
                "Select whole &net",
                lambda: self.active.select_net(),
                "Ctrl+Shift+N",
                tip="Select everything drawn on the net of the selection",
            )
        )
        edit.addAction(add("cancel", "Cancel or deselect", self._escape, "Esc"))
        edit.addSeparator()
        follow = add(
            "follow", "Traces and wires follow moved parts", lambda on: self.state.set_option(follow=on), checkable=True
        )
        follow.setChecked(True)
        edit.addAction(follow)
        nudge = edit.addMenu("Nu&dge")
        for name, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, 1), ("Down", 0, -1)):
            nudge.addAction(
                add(f"nudge_{name}", f"{name} one grid step", lambda x=dx, y=dy: self.active.nudge(x, y), name)
            )
            nudge.addAction(
                add(
                    f"nudge10_{name}",
                    f"{name} ten grid steps",
                    lambda x=dx, y=dy: self.active.nudge(10 * x, 10 * y),
                    f"Shift+{name}",
                )
            )

        view = bar.addMenu("&View")
        view.addAction(add("fit", "&Fit to window", self._fit, ["Home", "Ctrl+0"], "fit"))
        view.addAction(add("zoom_in", "Zoom &in", lambda: self._zoom(1.4), ["+", "=", "Ctrl++", "Ctrl+="], "zoom_in"))
        view.addAction(add("zoom_out", "Zoom &out", lambda: self._zoom(1 / 1.4), ["-", "Ctrl+-"], "zoom_out"))
        view.addAction(add("zoom_selection", "Zoom to &selection", lambda: self.active.zoom_selection(), "Z"))
        view.addSeparator()
        for number, workspace in enumerate(self.workspaces.values(), 1):
            view.addAction(
                add(
                    f"show_{workspace.key}",
                    f"Show {workspace.title}",
                    lambda k=workspace.key: self.show_workspace(k),
                    f"Ctrl+{number}",
                )
            )
        view.addAction(add("view3d", "&3D view", self.show_3d, "Ctrl+3", "view3d", "The finished board with its parts"))
        view.addAction(
            add(
                "fab_view",
                "Production &files",
                self.show_fab,
                "Ctrl+7",
                "layers",
                "Look at Gerber and drill files, also of other programs",
            )
        )
        view.addAction(
            add(
                "assistant",
                "&Assistant",
                self.show_assistant,
                "Ctrl+4",
                "assistant",
                "Ask an AI service of your choice",
            )
        )
        view.addAction(
            add(
                "simulation",
                "S&imulation",
                self.show_simulation,
                "Ctrl+5",
                "simulation",
                "Voltages and currents of the circuit",
            )
        )
        view.addAction(
            add(
                "calculators",
                "&Calculators",
                self.show_calculators,
                "Ctrl+6",
                "calculator",
                "Trace width, resistors, filters and more",
            )
        )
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
        view.addAction(add("next_grid", "Next grid size", lambda: self.pcb.step_grid(1), "G"))
        view.addAction(add("units", "Switch &units (mm / mil)", self.toggle_units, "U"))
        view.addAction(
            add(
                "highlight",
                "&Highlight net",
                lambda: self.active.toggle_highlight(),
                "H",
                tip="Highlight the net of the selection, or the active net",
            )
        )
        self.pcb.actions += [self.actions_["snap"], self.actions_["next_grid"]]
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
        for key, dock in self.docks.items():
            if key != "assistant":  # opened with its own command, because it need not be a panel
                panels.addAction(dock.toggleViewAction())
        panels.addSeparator()
        panels.addAction(add("reset_layout", "Reset panel layout", self.reset_layout))

        for workspace in (self.sheet, self.pcb):
            workspace.build(bar)

        self.own_parts.build(bar)

        ai_menu = bar.addMenu("&Assistant")
        ai_menu.addAction(self.actions_["assistant"])
        ai_menu.addAction(
            add(
                "ai_character",
                "Show the character on the &design",
                self.chat.set_opener,
                tip="A click on it opens the chat",
                checkable=True,
            )
        )
        self.actions_["ai_character"].setChecked(self.chat.show_opener)
        ai_menu.addSeparator()
        for key, text, slot in (
            ("ai_fix", "&Fix the reported problems", self.assistant.fix_problems),
            ("ai_explain", "&Explain the selected problem", self.assistant.explain_selected),
            ("ai_schematic", "Review the &schematic", self.assistant.review_schematic),
            ("ai_layout", "Review the &PCB", self.assistant.review_layout),
        ):
            ai_menu.addAction(add(key, text, lambda s=slot: self._ask_assistant(s)))
        ai_menu.addSeparator()
        ai_menu.addAction(
            add(
                "ai_draft",
                "&Circuit from a document or picture…",
                lambda: self._ask_assistant(self.assistant.drafter.open),
                "Ctrl+Shift+I",
            )
        )
        ai_menu.addAction(
            add("ai_task", "&Work on a task in steps", lambda: self._ask_assistant(self.assistant.work_typed))
        )
        ai_menu.addSeparator()
        ai_menu.addAction(
            add("ai_notes", "What the assistant &remembers…", lambda: self._ask_assistant(self.assistant.edit_notes))
        )
        ai_menu.addAction(add("ai_chats", "Earlier c&hats…", lambda: self._ask_assistant(self.assistant.open_earlier)))
        ai_menu.addAction(add("ai_settings", "AI se&ttings…", self.assistant.edit_settings))

        help_ = bar.addMenu("&Help")
        help_.addAction(add("guide", "&Getting started", lambda: GuideDialog(self).show(), "F1"))
        help_.addAction(add("shortcuts", "&Keyboard shortcuts", self.show_shortcuts, "F2"))
        help_.addSeparator()
        help_.addAction(add("about", f"&About {APP_NAME}", self.about))

    def _build_toolbars(self) -> None:
        main = QToolBar("Main", objectName="toolbar_main")
        groups = (
            ("new", "open", "save"),
            ("undo", "redo"),
            ("rotate", "flip", "delete"),
            ("fit", "zoom_in", "zoom_out"),
            ("view3d", "fab_view", "export"),
            ("simulation", "calculators", "assistant"),
        )
        for i, group in enumerate(groups):
            if i:
                main.addSeparator()
            for key in group:
                main.addAction(self.actions_[key])
        self.addToolBar(main)
        for workspace in self.workspaces.values():
            workspace.build_toolbars()

    def _build_status(self) -> None:
        bar = self.statusBar()
        self.hint = QLabel()
        self.position = QLabel()
        self.position.setMinimumWidth(190)
        self.distance = QLabel()
        self.counts = QLabel()
        bar.addWidget(self.hint, 1)
        for widget in (self.pcb.placements.chip, self.assistant.meter.chip, self.distance, self.position, self.counts):
            bar.addPermanentWidget(widget)

    def _connect(self) -> None:
        state, sheet = self.state, self.state.sheet
        state.message.connect(self.show_message)
        for signal in (
            state.boardChanged,
            state.selectionChanged,
            state.projectChanged,
            state.optionsChanged,
            state.viewChanged,
            sheet.changed,
            sheet.selectionChanged,
        ):
            signal.connect(self._refresh)
        self.fixer.connect_panels()
        self.own_parts.connect()
        for signal in (state.analysisChanged, sheet.checked):
            signal.connect(lambda: self.counts.setText("" if self.page else self.active.counts()))
        for workspace in self.workspaces.values():
            workspace.canvas.cursorMoved.connect(self._show_position)
            workspace.messages.fixRequested.connect(self.fixer.fix)
            workspace.messages.forceRequested.connect(lambda issue: self.fixer.force([issue]))
            workspace.messages.fixAllRequested.connect(lambda key=workspace.key: self.fixer.fix_all((key,)))
            workspace.messages.explainRequested.connect(
                lambda issue: self._ask_assistant(lambda: self.assistant.explain(issue))
            )
        self.tabs.currentChanged.connect(self._show_tab)

    # -- keeping the window in step with the state ------------------------

    def _refresh(self) -> None:
        state, doc = self.state, self.active.doc
        self.setWindowTitle(f"{state.display_name}[*] – {APP_NAME}")
        self.setWindowModified(state.dirty)
        for key, label in (("undo", doc.undo_label), ("redo", doc.redo_label)):
            action = self.actions_[key]
            action.setEnabled(label is not None)
            action.setText(f"&{key.capitalize()}{f' “{label}”' if label else ''}")
        some = bool(self.active.model.selection)
        for key in ("duplicate", "zoom_selection"):
            self.actions_[key].setEnabled(some)
        self.actions_["grid"].setChecked(state.visible["grid"])
        self.actions_["snap"].setChecked(state.snap)
        self.active.refresh()
        if self.page:
            for key in _DESIGN_ACTIONS:
                self.actions_[key].setEnabled(False)
            for action in self.active.actions:
                action.setEnabled(False)

    def _escape(self) -> None:
        if not self.page:
            self.active.canvas.escape()
        elif isinstance(self.page, View3DWindow):
            self.page.escape()

    def _fit(self) -> None:
        self.page.fit() if self.page else self.active.canvas.zoom_fit()

    def _zoom(self, factor: float) -> None:
        self.page.zoom(factor) if self.page else self.active.canvas.zoom(factor)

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

    def toggle_units(self) -> None:
        self.state.set_option(units=Unit.MIL if self.state.units is Unit.MM else Unit.MM)

    # -- editing ----------------------------------------------------------

    # -- appearance -------------------------------------------------------

    def set_theme(self, name: str) -> None:
        self.colors.set_theme(name)
        self.apply_theme()

    def apply_theme(self) -> None:
        app = QApplication.instance()
        assert isinstance(app, QApplication)
        apply_style(app, self.colors.theme)
        for name, action in self._icons:
            action.setIcon(icon(name, self.colors.theme))
        self.restyle()

    def restyle(self) -> None:
        for workspace in self.workspaces.values():
            workspace.canvas.restyle()
            workspace.messages.rebuild()
            workspace.library.preview.update()
        self.assistant.restyle()
        self.chat.restyle()
        self.own_parts.restyle()
        if self._finder is not None:
            self._finder.restyle()
        if self._shape_finder is not None:
            self._shape_finder.restyle()
        self.simulation.rebuild()
        self.pcb.layers.sync()
        for page in (self._view3d, self._fab):
            if page is not None:
                page.restyle()

    def log_error(self, text: str) -> None:
        """Keep an application error visible in the Messages panel."""
        for workspace in self.workspaces.values():
            workspace.messages.log_error(text)

    @staticmethod
    def check_tool(group: QActionGroup, action: QAction | None) -> None:
        """Show which tool is in use; none of the buttons for tools without one."""
        if action:
            action.setChecked(True)
        elif checked := group.checkedAction():
            group.setExclusive(False)
            checked.setChecked(False)
            group.setExclusive(True)

    # -- projects ---------------------------------------------------------

    def _error(self, title: str, text: str) -> None:
        self.log_error(text)
        QMessageBox.warning(self, title, text)

    def confirm_discard(self) -> bool:
        """Offer to save unsaved work. False means the user wants to stay."""
        if not self.state.dirty:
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
            self.create_project(dialog.path, dialog.size_nm, dialog.radius_nm)
            self.settings.setValue("projects_folder", str(dialog.path.parent.parent))

    def create_project(self, path: Path, size: tuple[int, int] | None, radius: int = 0) -> bool:
        new = Project(editor={"units": self.state.units.value, "grid": self.state.grid, "workspace": "schematic"})
        changes = {"info": BoardInfo(title=path.stem)}
        if size:
            changes.update(ops.set_outline(ops.rectangle((0, 0), size), (radius,) * 4))
        new.board.apply(changes)
        try:
            project.save(new, path)
        except ProjectError as exc:
            self._error("New project", str(exc))
            return False
        self._opened(new, path, path.stem)
        self.show_message(
            "Project created. Pick a symbol in the Library panel, or switch to PCB to place footprints directly.", False
        )
        return True

    def _opened(self, new: Project, path: Path | None, name: str) -> None:
        self.recovery.clear()
        self._autosaved = None
        self.state.open_project(new, path, name)
        for workspace in self.workspaces.values():
            workspace.canvas.reset()
        self._activate(self.workspaces.get(str(new.editor.get("workspace")), self.pcb))
        if path:
            self._remember(path)

    def open_dialog(self) -> None:
        folder = self.state.path.parent if self.state.path else self._projects_folder()
        name, _ = QFileDialog.getOpenFileName(self, "Open project", str(folder), OPEN_FILTER)
        if name:
            self.open_path(Path(name))

    def import_dialog(self) -> None:
        stored = str(self.settings.value("import_folder") or "")
        folder = stored if stored and Path(stored).is_dir() else str(self._projects_folder().parent)
        name, _ = QFileDialog.getOpenFileName(self, "Import a project", folder, IMPORT_FILTER)
        if name:
            self.import_path(Path(name))

    def import_path(self, path: Path) -> bool:
        """Open a project of another program as a new project that has not been saved yet. The file itself is only read."""
        importer = importers.find_importer(path)
        if importer is None and looks_like_fabrication(path):
            self.show_fab().open([path])
            return True
        if importer is None:
            able = " and ".join(i.program for i in importers.IMPORTERS)
            self._error(
                "Import a project",
                explain(path)
                or f"{path.name} is damaged, or not a project that {APP_NAME} can open. It opens projects of {able}, and Gerber and drill files.",
            )
            return False
        if not self.confirm_discard():
            return False
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            found = importer.load(path)
        except ProjectError as exc:
            QApplication.restoreOverrideCursor()
            self._error("Import a project", str(exc))
            return False
        except Exception:  # a file nobody has seen yet; the open project must survive it
            QApplication.restoreOverrideCursor()
            log.exception("Import failed")
            self._error("Import a project", f"{path.name} contains something that {APP_NAME} cannot read yet.")
            return False
        QApplication.restoreOverrideCursor()
        self.settings.setValue("import_folder", str(path.parent))
        new = found.project
        new.editor = {
            "units": self.state.units.value,
            "grid": self.state.grid,
            "workspace": "pcb" if new.schematic.empty else "schematic",
            REPORT: found.report(path.name),
        }
        self._opened(new, None, path.stem.strip() or "Imported project")
        self.state.doc.mark_unsaved()
        self._refresh()
        self.show_message(f"Imported {path.name}. Save it to keep it as a {APP_NAME} project.", False)
        self.show_import_report()
        return True

    def show_import_report(self) -> None:
        if has_report(self.state.project.editor):
            dialog = ImportReportDialog(self.state.project.editor, self)
            dialog.library.setVisible(bool(foreign(self.state.sheet.design)))
            dialog.library.clicked.connect(lambda: (dialog.close(), use_library_parts(self)))
            dialog.show()

    def open_path(self, path: Path) -> bool:
        if path.suffix.lower() != SUFFIX and (
            importers.find_importer(path) or looks_like_fabrication(path) or explain(path)
        ):
            return self.import_path(path)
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

    def choose_example(self) -> None:
        dialog = ExamplesDialog(self.colors, self)
        if dialog.exec():
            self.open_example(dialog.example.key)

    def open_example(self, key: str = examples.BLINKER) -> None:
        if self.confirm_discard():
            example = examples.find(key)
            self._opened(examples.open_example(key), None, f"{example.title} example")
            hint = " Press F9 to simulate it." if example.simulated else ""
            self.show_message(
                f"This is an example. The Schematic and PCB tabs show both sides of it.{hint} "
                "Save it to keep your own copy.",
                False,
            )

    def save(self) -> bool:
        return self._save_to(self.state.path) if self.state.path else self.save_as()

    def show_assistant(self) -> None:
        self.chat.show()
        self.assistant.input.setFocus()

    def _ask_assistant(self, question: Callable[[], None]) -> None:
        self.chat.show()
        question()

    def show_simulation(self) -> None:
        self.show_workspace("schematic")
        dock = self.docks["simulation"]
        opening = dock.isHidden()
        dock.show()
        dock.raise_()
        if opening and not dock.isFloating():
            self.resizeDocks([dock], [max(300, self.height() * 2 // 5)], Qt.Orientation.Vertical)

    def run_simulation(self) -> None:
        self.show_simulation()
        self.simulation.run()

    def _probe(self, at, reach: float) -> bool:
        probe = self.simulation.probe_at(at, reach)
        if probe:
            self.simulation.toggle_probe(probe)
        return probe is not None

    def explain_simulation(self, report: str) -> None:
        self._ask_assistant(lambda: self.assistant.explain_simulation(report))

    def show_calculators(self, key: str = "") -> None:
        if self._calculators is None:
            self._calculators = CalculatorsWindow(self)
        if key:
            self._calculators.open(key)
        self._calculators.show()
        self._calculators.raise_()
        self._calculators.activateWindow()

    def show_3d(self) -> None:
        self.link.show_board()
        if self._view3d is None:
            self._view3d = View3DWindow(self.state, self.colors, self.settings)
            self._view3d.modelsWanted.connect(self.model_fetcher.want)
            self._view3d.searchWanted.connect(self.find_shape)
        self.settings.setValue(TAB_SETTING, True)
        self.show_page(self._view3d)

    def show_fab(self) -> FabPage:
        if self._fab is None:
            self._fab = FabPage(self.state, self.colors, self.settings)
            self._fab.canvas.cursorMoved.connect(self._show_position)
        self.show_page(self._fab)
        return self._fab

    def open_fab_dialog(self) -> None:
        self.show_fab().open_dialog()

    def save_schematic_pdf(self) -> None:
        if self.state.sheet.design.empty:
            self.show_message("Draw a schematic first", True)
            return
        self.state.sheet.check_now()
        folder = self.state.path.parent if self.state.path else self._projects_folder()
        start = folder / f"{self.state.display_name}-schematic.pdf"
        name, _ = QFileDialog.getSaveFileName(self, "Save schematic as PDF", str(start), "PDF (*.pdf)")
        if not name:
            return
        path = Path(name) if name.lower().endswith(".pdf") else Path(f"{name}.pdf")
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(path, schematic_pdf(self.state.project, self.state.display_name))
        except OSError as exc:
            self.show_message(f"Could not save {path}: {exc.strerror or exc}", True)
            return
        self.show_message(f"Saved {path.name} with {plural(len(self.state.sheet.design.sheets), 'sheet')}.", False)

    def export_files(self) -> None:
        self.show_workspace("pcb")  # also brings the latest schematic changes
        state = self.state
        stem = state.path.stem if state.path else state.display_name
        stem = re.sub(r"[^\w.-]+", "-", stem, flags=re.ASCII).strip("-.") or "board"
        base = state.path.parent if state.path else self._projects_folder()
        ExportDialog(state, self.colors, stem, base / "manufacturing", self.link.open_points(), self).exec()

    def export_to_kicad(self) -> None:
        state = self.state
        if state.sheet.design.empty and not state.board.components and not state.board.outline:
            self.show_message("There is nothing to export yet. Draw a schematic or a PCB first", True)
            return
        self.link.show_board()  # brings the latest schematic changes
        base = state.path.parent if state.path else self._projects_folder()
        start = Path(str(self.settings.value("kicad_folder", "") or base))
        name = QFileDialog.getExistingDirectory(
            self, "Where to put the folder with the KiCad project", str(start if start.is_dir() else base)
        )
        if not name:
            return
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            made = kicad_export.export(state.project, state.path.stem if state.path else state.display_name)
            made.notes[:0] = [Note(finding.text) for finding in self.link.open_points()]
            folder = kicad_export.write_new(Path(name), made.stem, made.files)
        except OSError as exc:
            self.show_message(f"Could not write to {name}: {exc.strerror or exc}", True)
            return
        finally:
            QApplication.restoreOverrideCursor()
        self.settings.setValue("kicad_folder", name)
        self.show_message(f"Exported to {folder}", False)
        KicadReportDialog(made, folder, self).show()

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
        self.state.mark_saved()
        self.recovery.clear()
        self.state.path, self.state.display_name = path, path.stem
        self._remember(path)
        self.state.projectChanged.emit()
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
        if not state.dirty:
            self.recovery.clear()
            return
        mark = (id(state.doc), state.board.revision, state.sheet.design.revision)
        if mark == self._autosaved:
            return
        state.write_editor()
        try:
            self.recovery.write(state.project, state.path, state.display_name)
            self._autosaved = mark
        except OSError as exc:
            self.log_error(f"Autosave failed: {exc}")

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
        elif choice == "import":
            self.import_dialog()
        elif choice == "example":
            self.choose_example()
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
            ("While drawing traces or wires: swap the corner", "/"),
            ("While drawing traces or wires: step back", "Backspace"),
            ("While drawing traces or wires: finish", "Enter or double-click"),
        ]
        ShortcutsDialog(rows, self).exec()

    def about(self) -> None:
        QMessageBox.about(
            self,
            f"About {APP_NAME}",
            f"<b>{APP_NAME} {__version__}</b><p>A schematic and PCB editor that keeps your work on your own computer.</p>"
            "<p>Uses Qt for Python (LGPL v3), pyclipper (MIT), cascadio (MIT), "
            "Open CASCADE Technology (LGPL v2.1), pypdfium2 and PDFium (Apache 2.0 and BSD).</p>",
        )

    def closeEvent(self, event: QCloseEvent) -> None:
        for workspace in self.workspaces.values():
            workspace.canvas.tool.cancel()
        if not self.own_parts.confirm_close() or not self.confirm_discard():
            event.ignore()
            return
        self.settings.setValue("window/geometry", self.saveGeometry())
        self.settings.setValue(LAYOUT_KEY, self._layout())
        for key, workspace in self.workspaces.items():
            self.settings.setValue(f"window/library_{key}", workspace.library.split.saveState())
        self.chat.closing()
        self._timer.stop()
        self.pcb.placements.close()
        self.state.close()
        self.recovery.close()
        self.assistant.learner.end_project()
        self.assistant.clear()
        self.assistant.quiet()
        self.simulation.closing()
        self.fixer.close()
        self.own_parts.close()
        self.model_fetcher.forget()
        if self._finder is not None:
            self._finder.closing()
            self._finder.close()
        if self._shape_finder is not None:
            self._shape_finder.closing()
            self._shape_finder.close()
        if self._calculators is not None:
            self._calculators.close()
        if self._view3d is not None:
            self._view3d.view.closing()
            self._view3d.preview.view.closing()
        if self._fab is not None:
            self._fab.closing()
        event.accept()
