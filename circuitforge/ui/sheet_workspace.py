"""The schematic workspace: tools, editing commands and the update of the PCB."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtGui import QActionGroup, QCursor
from PySide6.QtWidgets import QDialog, QMenu, QMenuBar, QToolBar, QToolButton

from ..core import sheet_ops
from ..core.checks import Issue, Severity
from ..core.document import Document
from ..core.ops import OperationError
from ..core.schematic import GRID, Symbol, SymbolDef
from ..core.symbols import symbol_library
from ..core.sync import SyncPlan, plan_board_update, plan_schematic_update
from .base_canvas import ToolEvent
from .sheet_canvas import SheetCanvas
from .sheet_dialogs import RulesDialog, UpdateDialog
from .sheet_panels import ErcPanel, SheetExplorer, SheetProperties, SymbolLibrary
from .sheet_render import SheetRenderer
from .sheet_tools import JunctionTool, LabelTool, NoConnectTool, ProbeTool, SheetSelectTool, SymbolTool, WireTool
from .tools import Tool
from .widgets import plural
from .workspace import Workspace

if TYPE_CHECKING:
    from .main_window import MainWindow

SHEET_TOOLS: dict[str, type[Tool]] = {
    "select": SheetSelectTool,
    "wire": WireTool,
    "junction": JunctionTool,
    "no_connect": NoConnectTool,
    "probe": ProbeTool,
}


class SheetWorkspace(Workspace):
    key = "schematic"
    title = "Schematic"
    flip_label = "Mirror left to right"

    canvas: SheetCanvas

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        state, colors = self.state, window.colors
        self.sheet = state.sheet
        self.renderer = SheetRenderer(colors)
        self.canvas = SheetCanvas(state, self.renderer)
        self.explorer = SheetExplorer(state)
        self.library = SymbolLibrary(self.renderer)
        self.properties = SheetProperties(state)
        self.messages = ErcPanel(state, colors)
        self.last_power = "GND"
        self.canvas.toolChanged.connect(self._tool_changed)
        self.canvas.menuRequested.connect(self.context_menu)
        self.library.placeRequested.connect(self.place_symbol)
        self.properties.findRequested.connect(lambda ids: self.window.finder.choose_for(ids))
        self.explorer.showRequested.connect(self._show_from_explorer)
        self.messages.showRequested.connect(self.show_issue)
        self.messages.acceptRequested.connect(self.accept_issue)
        self.messages.restoreRequested.connect(
            lambda key: self.sheet.run("Stop accepting", lambda: sheet_ops.remove_exception(self.sheet.design, key))
        )
        self.messages.rulesRequested.connect(self.edit_rules)

    @property
    def doc(self) -> Document:
        return self.sheet.doc

    def counts(self) -> str:
        return self.messages.counts()

    # -- actions and toolbars ---------------------------------------------

    def build(self, bar: QMenuBar) -> None:
        menu = bar.addMenu("S&chematic")
        self.menus.append(menu)
        add = self.action
        self.tool_group = QActionGroup(self.window)
        for key, text, shortcut, tip in (
            ("select", "&Select and move", "S", "Select and move objects"),
            ("wire", "Draw &wire", "W", "Connect pins with wires"),
            ("label", "Net &label…", "L", "Name a net; equal names are connected"),
            ("junction", "&Junction", "J", "Join two wires where they cross"),
            ("no_connect", "&No-connect mark", "Q", "Mark a pin that stays open on purpose"),
        ):
            action = add(f"sheet_{key}", text, lambda k=key: self.use_tool(k), shortcut, key, tip)
            action.setCheckable(True)
            self.tool_group.addAction(action)
            menu.addAction(action)
        probe = add("sheet_probe", "Simulation &probe", self.probe, "V", "probe", "Pick voltages and currents to plot")
        probe.setCheckable(True)
        self.tool_group.addAction(probe)
        menu.addSeparator()
        menu.addAction(add("sheet_symbol", "Find a s&ymbol…", self.focus_library, "A", "symbol"))
        self.power_menu = menu.addMenu("&Power symbol")
        self.power_menu.aboutToShow.connect(self._fill_power_menu)
        self._fill_power_menu()
        self.power = add(
            "sheet_power", "Place GND", lambda: self.place_power(self.last_power), "P", "power", "Place a power symbol"
        )
        menu.addAction(self.power)
        menu.addSeparator()
        number = add(
            "sheet_auto_number",
            "Number parts while placing",
            lambda on: setattr(self.sheet, "number_parts", on),
            checkable=True,
        )
        number.setChecked(True)
        menu.addAction(number)
        menu.addAction(
            add(
                "sheet_annotate",
                "Number parts without a number",
                self.annotate,
                None,
                "annotate",
                "Give every R? a number",
            )
        )
        menu.addAction(add("sheet_renumber", "Number all parts again", lambda: self.annotate(True)))
        menu.addSeparator()
        menu.addAction(probe)
        menu.addAction(
            add(
                "sheet_run",
                "Run the &simulation",
                self.window.run_simulation,
                "F9",
                "run",
                "Calculate the circuit with ngspice",
            )
        )
        menu.addSeparator()
        menu.addAction(add("sheet_rules", "Electrical &rules…", self.edit_rules, None, "rules"))
        menu.addSeparator()
        menu.addAction(
            add(
                "update_pcb",
                "&Update PCB from schematic…",
                self.update_board,
                "F8",
                "update_pcb",
                "Compare with the PCB and take over parts and connections",
            )
        )
        menu.addAction(
            add(
                "update_sheet",
                "Take over names and values from the PCB…",
                self.update_schematic,
                tip="Bring references and values that were changed on the PCB back into the schematic",
            )
        )
        automatic = add(
            "link",
            "Keep the PCB and schematic in step",
            self.window.link.set_automatic,
            tip="Parts and connections appear on the PCB as soon as you open its tab",
            checkable=True,
        )
        automatic.setChecked(self.window.link.automatic)
        menu.addAction(automatic)
        # These work from the PCB as well.
        shared = {self.window.actions_[key] for key in ("update_pcb", "update_sheet", "link")}
        self.actions = [a for a in self.actions if a not in shared]
        menu.addAction(add("show_on_pcb", "Show selection on the P&CB", self.show_on_board, "Ctrl+Shift+P"))

    def _fill_power_menu(self) -> None:
        self.power_menu.clear()
        for name, symbol in symbol_library().items():
            if symbol.power:
                self.power_menu.addAction(name, lambda n=name: self.place_power(n))

    def build_toolbars(self) -> None:
        bar = QToolBar("Schematic tools", objectName="toolbar_schematic")
        actions = self.window.actions_
        bar.addAction(actions["sheet_select"])
        bar.addAction(actions["sheet_symbol"])
        button = QToolButton()
        button.setDefaultAction(self.power)
        button.setMenu(self.power_menu)
        button.setPopupMode(QToolButton.ToolButtonPopupMode.MenuButtonPopup)
        bar.addWidget(button)
        for key in ("wire", "label", "junction", "no_connect"):
            bar.addAction(actions[f"sheet_{key}"])
        bar.addSeparator()
        for key in ("sheet_probe", "sheet_run"):
            bar.addAction(actions[key])
        bar.addSeparator()
        for key in ("sheet_annotate", "sheet_rules", "update_pcb"):
            bar.addAction(actions[key])
        update = bar.widgetForAction(actions["update_pcb"])
        if isinstance(update, QToolButton):  # the step people look for deserves its name
            update.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            update.setText("Update PCB")
            actions["update_pcb"].setIconText("Update PCB")
        self.window.addToolBar(bar)
        self.bars.append(bar)

    def refresh(self) -> None:
        self.window.actions_["show_on_pcb"].setEnabled(bool(self.sheet.selected_symbols()))

    def _tool_changed(self, name: str) -> None:
        self.window.check_tool(self.tool_group, self.window.actions_.get(f"sheet_{name}"))
        self.window.show_message(self.canvas.tool.hint, False)

    # -- tools ------------------------------------------------------------

    def use_tool(self, key: str) -> None:
        if key == "label":
            self._label_tool()
        else:
            self.canvas.set_tool(SHEET_TOOLS[key](self.canvas))
        self.canvas.setFocus()

    def probe(self) -> None:
        self.window.show_simulation()
        self.use_tool("probe")

    def _label_tool(self) -> None:
        text = self.canvas.ask_text("Net label", "Net name:", "")
        try:
            tool: Tool = LabelTool(self.canvas, text) if text is not None else SheetSelectTool(self.canvas)
        except OperationError as exc:
            self.canvas.set_tool(SheetSelectTool(self.canvas))
            self.window.show_message(str(exc), True)
            return
        self.canvas.set_tool(tool)

    def place_symbol(self, symbol: SymbolDef, properties: tuple[tuple[str, str], ...] = ()) -> None:
        if symbol.footprints:
            self.state.ensure_footprint(symbol.footprints[0])
        self.canvas.set_tool(SymbolTool(self.canvas, symbol, properties))
        self.canvas.setFocus()

    def place_power(self, name: str) -> None:
        library = symbol_library()
        if name not in library:  # an own one that was deleted meanwhile
            name = "GND"
        self.last_power = name
        self.power.setText(f"Place {name}")
        self.power.setToolTip(f"Place {name} (P)")
        self.place_symbol(library[name])

    # -- editing ----------------------------------------------------------

    def rotate(self, degrees: int) -> None:
        sheet = self.sheet
        if not self.tool_takes("rotate" if degrees > 0 else "rotate_cw") and sheet.selection:
            sheet.rearrange(
                "Rotate", lambda: sheet_ops.rotate(sheet.design, sheet.selection, degrees, self.state.follow)
            )

    def flip(self) -> None:
        sheet = self.sheet
        if not self.tool_takes("flip") and sheet.selection:
            sheet.rearrange("Mirror", lambda: sheet_ops.mirror(sheet.design, sheet.selection, self.state.follow))

    def delete(self) -> None:
        sheet = self.sheet
        if not self.tool_takes("delete") and sheet.selection:
            count = len(sheet.selection)
            sheet.run(
                "Delete" if count == 1 else f"Delete {count} objects",
                lambda: sheet_ops.delete(sheet.design, sheet.selection),
            )

    def duplicate(self) -> None:
        sheet = self.sheet
        if self.tool_takes("duplicate"):
            return
        box = sheet.design.bbox(sheet.selection)
        if box is None:
            return
        step = -(-(box[3] - box[1]) // GRID + 6) * GRID  # below the original, with room for its texts
        changes = sheet_ops.duplicate(sheet.design, sheet.selection, 0, -step)
        if sheet.rearrange("Duplicate", lambda: changes):
            sheet.select(changes)

    def nudge(self, x: int, y: int) -> None:
        sheet = self.sheet
        if not self.tool_takes("nudge") and sheet.selection:
            key = f"nudge {sorted(sheet.selection)}"
            sheet.rearrange(
                "Nudge",
                lambda: sheet_ops.move(sheet.design, sheet.selection, x * GRID, y * GRID, self.state.follow),
                key,
            )

    def select_all(self) -> None:
        if not self.tool_takes("select_all"):
            self.sheet.select(self.sheet.design.objects)

    def _selected_net(self):
        by_object, by_pin = self.sheet.netlist.by_object, self.sheet.netlist.by_pin
        for key in sorted(self.sheet.selection):
            if net := by_object.get(key):
                return net
        for symbol in self.sheet.selected_symbols():
            for pin in symbol.symbol.pins:
                if net := by_pin.get((symbol.id, pin.number)):
                    return net
        return None

    def select_net(self) -> None:
        net = self._selected_net()
        if net is None:
            self.window.show_message("Select a wire, label or power symbol first", True)
            return
        parts = {p.symbol.id for p in net.pins}
        self.sheet.select(net.owners() - parts)

    def toggle_highlight(self) -> None:
        net = self._selected_net()
        self.sheet.set_highlight(net.name if net and net.name != self.sheet.highlight else None)

    def zoom_selection(self) -> None:
        self.canvas.show_objects(tuple(self.sheet.selection))

    def annotate(self, everything: bool = False) -> None:
        if not self.sheet.run("Number parts", lambda: sheet_ops.annotate(self.sheet.design, everything)):
            self.window.show_message("Every part has its number already", False)

    # -- rules check ------------------------------------------------------

    def show_issue(self, issue: Issue) -> None:
        if not isinstance(self.canvas.tool, SheetSelectTool):
            self.use_tool("select")
        self.sheet.select(issue.objects)
        self.canvas.show_issue(issue)

    def accept_issue(self, issue: Issue) -> None:
        reason = self.canvas.ask_text("Accept a violation", f"{issue.text}\n\nWhy is this acceptable?", "")
        if reason is not None:
            self.sheet.run(
                "Accept violation",
                lambda: sheet_ops.add_exception(self.sheet.design, issue.key, issue.text, reason),
            )

    def edit_rules(self) -> None:
        settings = self.sheet.design.erc
        dialog = RulesDialog(settings, self.window)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.sheet.run("Change rules", {settings.id: replace(settings, severities=dialog.severities)})

    # -- schematic and board ----------------------------------------------

    def board_dialog(self) -> UpdateDialog:
        design, board = self.sheet.design, self.state.board
        self.sheet.check_now()
        errors = self.sheet.erc.count(Severity.ERROR)
        warning = f"The electrical rules check still reports {plural(errors, 'error')}." if errors else ""

        def note(plan: SyncPlan) -> str:
            lines = []
            if plan.added:
                lines.append("New parts are placed beside the board. Drag them into position afterwards.")
            if plan.board_only:
                count = plural(len(plan.board_only), "board part")
                lines.append(f"{count} without a symbol will be left alone.")
            return " ".join(lines)

        return UpdateDialog(
            "Update PCB from schematic",
            lambda remove: plan_board_update(design, board, remove),
            note,
            warning,
            self.window,
        )

    def update_board(self) -> None:
        if self.sheet.design.empty and not any(c.symbol for c in self.state.board.components):
            self.window.show_message("Draw a schematic first", True)
            return
        dialog = self.board_dialog()
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.apply_to_board(dialog.plan)

    def apply_to_board(self, plan: SyncPlan) -> None:
        if not self.state.run("Update from schematic", plan.changes):
            return
        self.window.link.mark()
        self.window.show_workspace("pcb", carry_selection=False)
        if plan.added:
            self.state.select(plan.added)
            self.window.pcb.canvas.zoom_fit()
        self.window.show_message(
            f"Updated the PCB: {plural(len(plan.differences), 'change')}. Undo takes it back.", False
        )

    def update_schematic(self) -> None:
        def plan(_remove: bool) -> SyncPlan:
            differences, changes = plan_schematic_update(self.sheet.design, self.state.board)
            return SyncPlan(differences, dict(changes))  # type: ignore[arg-type]

        dialog = UpdateDialog(
            "Take over names and values from the PCB",
            plan,
            lambda _p: "Connections are only changed in the schematic.",
            parent=self.window,
        )
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self.sheet.run("Update from PCB", dialog.plan.changes)  # type: ignore[arg-type]

    def show_on_board(self) -> None:
        ids = {s.id for s in self.sheet.selected_symbols()}
        self.window.link.show_board()
        found = [c.id for c in self.state.board.components if c.symbol in ids]
        if not found:
            self.window.show_message("This part is not on the PCB yet. Update the PCB first", True)
            return
        self.window.show_workspace("pcb")
        self.state.select(found)
        self.window.pcb.canvas.show_objects(tuple(found))

    # -- navigation and menu ----------------------------------------------

    def _show_from_explorer(self, key: str) -> None:
        if key.startswith("net:"):
            self.sheet.set_highlight(key[4:])
            self.canvas.show_objects(tuple(self.sheet.highlighted_ids()))
        elif key in self.sheet.design.objects:
            self.sheet.select({key})
            self.canvas.show_objects((key,))
        elif key == "project":
            self.canvas.zoom_fit()

    def context_menu(self, e: ToolEvent, at) -> None:
        sheet, window = self.sheet, self.window
        hits = self.canvas.hits(e.raw)
        if hits and not any(h.id in sheet.selection for h in hits):
            sheet.select({hits[0].id})
        menu = QMenu(window)
        if sheet.selection:
            for key in ("rotate", "flip", "duplicate", "delete"):
                menu.addAction(window.actions_[key])
            menu.addSeparator()
            menu.addAction(window.actions_["highlight"])
            menu.addAction(window.actions_["select_net"])
            if sheet.selected_symbols():
                menu.addAction(window.actions_["show_on_pcb"])
            if len(sheet.selection) == 1 and sheet.selected_symbols():
                menu.addAction("Edit symbol…", window.own_parts.edit_selected)
            parts: list[Symbol] = [s for s in sheet.selected_symbols() if not s.symbol.power]
            if parts and parts[0].symbol.footprints:
                sub = menu.addMenu("Footprint")
                ids = [p.id for p in parts if p.symbol.name == parts[0].symbol.name]
                for name in parts[0].symbol.footprints:
                    action = sub.addAction(name)
                    action.setCheckable(True)
                    action.setChecked(name == parts[0].footprint)
                    action.triggered.connect(
                        lambda _c=False, n=name: sheet.run(
                            "Change footprint", lambda: sheet_ops.set_footprint(sheet.design, ids, n)
                        )
                    )
        else:
            for key in ("sheet_wire", "sheet_symbol", "sheet_power", "sheet_label", "fit"):
                menu.addAction(window.actions_[key])
        menu.exec(at or QCursor.pos())
        menu.deleteLater()
