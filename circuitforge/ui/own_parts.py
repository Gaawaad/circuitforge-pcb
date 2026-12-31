"""The user's own parts in the window: making, changing, removing and exchanging them."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QMenuBar, QMessageBox

from ..core import part_files
from ..core import part_updates as updates
from ..core.library import set_project_footprints
from ..core.model import Component, FootprintDef
from ..core.part_model import edit_info
from ..core.schematic import Symbol, SymbolDef
from ..core.user_library import (
    CATEGORY,
    SUFFIX,
    LibraryError,
    Part,
    UserLibrary,
    free_name,
    is_builtin,
    write_file,
)
from .part_dialogs import NewFootprintDialog, NewSymbolDialog
from .part_editor import FootprintEditor, PartEditor, SymbolEditor
from .widgets import plural

if TYPE_CHECKING:
    from .main_window import MainWindow

FILTER = f"Parts libraries (*{SUFFIX});;All files (*)"
IMPORT_FILTER = f"Parts ({part_files.PATTERNS});;All files (*)"


def listed(names: list[str], most: int = 6) -> str:
    rest = len(names) - most
    return ", ".join(names[:most]) + (f" and {rest} more" if rest > 0 else "")


class OwnParts:
    def __init__(self, window: MainWindow, folder: Path) -> None:
        self.window, self.state = window, window.state
        self.library = UserLibrary(folder)
        self.library.load()
        self._editors: dict[type, PartEditor] = {}

    # -- set-up -----------------------------------------------------------

    def connect(self) -> None:
        for panel in self._panels():
            panel.newRequested.connect(lambda k=panel.kind: self.new(k))
            panel.editRequested.connect(self.edit)
            panel.deleteRequested.connect(self.delete)
            panel.findRequested.connect(lambda text, k=panel.kind: self.window.find_parts(text, k is FootprintDef))
        self._refresh_panels()
        if self.library.problem:
            self.window.log_error(self.library.problem)

    def _panels(self) -> list:
        return [self.window.sheet.library, self.window.pcb.library]

    def build(self, bar: QMenuBar) -> None:
        menu, add = bar.addMenu("&Library"), self.window.add_action
        menu.addAction(
            add(
                "find_parts",
                "Find &parts…",
                self.window.find_parts,
                "Ctrl+Shift+P",
                tip="Search thousands of parts with symbol, footprint and 3D model",
            )
        )
        menu.addSeparator()
        menu.addAction(add("new_symbol", "New &symbol…", lambda: self.new(SymbolDef), tip="Draw a symbol of your own"))
        menu.addAction(
            add("new_footprint", "New &footprint…", lambda: self.new(FootprintDef), tip="Draw a footprint of your own")
        )
        menu.addSeparator()
        menu.addAction(
            add(
                "edit_part",
                "&Edit the selected part",
                self.edit_selected,
                "Ctrl+Shift+L",
                tip="Open the symbol or footprint of the selected part, or the one picked in the Library panel",
            )
        )
        menu.addSeparator()
        menu.addAction(
            add(
                "import_parts",
                "&Import parts…",
                self.import_dialog,
                tip="Add parts that you downloaded for KiCad, or those of another library",
            )
        )
        menu.addAction(
            add("export_parts", "E&xport my parts…", self.export_dialog, tip="Save your parts to share them")
        )

    def _refresh_panels(self) -> None:
        for panel in self._panels():
            panel.refill()

    def _changed(self) -> None:
        """The library has other parts now."""
        self._refresh_panels()
        self.window.sheet.properties.rebuild()
        self.state.sheet.check_now()
        for editor in self._editors.values():
            editor.form.rebuild()
            editor.check_now()

    def _failed(self, exc: LibraryError, parent: Any = None) -> None:
        self.window.log_error(str(exc))
        QMessageBox.warning(parent or self.window, "Library", str(exc))

    # -- editors ----------------------------------------------------------

    def editor(self, kind: type) -> PartEditor:
        if kind not in self._editors:
            made = (SymbolEditor if kind is SymbolDef else FootprintEditor)(self.window)
            made.saveRequested.connect(lambda part, users, e=made: self.save(e, part, users))
            self._editors[kind] = made
        return self._editors[kind]

    def new(self, kind: type) -> None:
        editor = self.editor(kind)
        if not editor.confirm_discard():
            return
        dialog: Any
        if kind is SymbolDef:
            dialog = NewSymbolDialog(self.window.sheet.renderer, self.window)
        else:
            dialog = NewFootprintDialog(self.state, self.window.pcb.renderer, self.window)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        part, name = dialog.result_part(), " ".join(dialog.name.text().split())
        editor.open(part)
        if part is None and name:
            editor.model.run("Name", edit_info(editor.model.design, name=name))
        if part is not None:
            editor.mark_new()

    def edit(self, part: Part, users: tuple[str, ...] = ()) -> None:
        """Change an own part, or a copy of one that is not in the user's library."""
        kind = type(part)
        editor = self.editor(kind)
        if editor.isVisible() and editor.original == part.name and not users and editor.dirty:
            editor.raise_()  # it is being worked on
            editor.activateWindow()
            return
        if not editor.confirm_discard():
            return
        own = self.library.existing(kind, part.name)
        if own:
            editor.open(part, own, users)
            if part != self.library.parts.of(part)[own]:
                editor.mark_new()  # a design holds another version of it
            return
        copy = part
        if is_builtin(kind, part.name):
            copy = replace(part, name=free_name(kind, f"{part.name}_own", self.library.names(kind)), category=CATEGORY)
            if isinstance(part, SymbolDef):
                copy = replace(copy, show_names=part.names_shown)
        editor.open(copy, None, users)
        editor.mark_new()
        text = f"This is a copy of the {'built-in ' if copy is not part else ''}{editor.noun} {part.name}."
        editor.show_message(f"{text} Save it to add it to your library.", False)

    def edit_selected(self) -> None:
        """What is selected in the design comes first, then the choice in the library panel."""
        window = self.window
        if window.active is window.sheet:
            symbols = window.state.sheet.selected_symbols()
            if len(symbols) == 1:
                self.edit(symbols[0].symbol, (symbols[0].id,))
                return
        else:
            parts = window.state.selected(Component)
            if len(parts) == 1:
                self.edit(parts[0].footprint, (parts[0].id,))
                return
        if part := window.active.library.current():
            self.edit(part)
        else:
            window.show_message("Select one part, or pick one in the Library panel", True)

    def save(self, editor: PartEditor, part: Part, users: tuple[str, ...]) -> None:
        kind = type(part)
        clash = self.library.existing(kind, part.name)
        if clash and clash != editor.original:
            question = f"Your library already has a {editor.noun} {clash}. Replace it?"
            if QMessageBox.question(editor, "Save to my library", question) != QMessageBox.StandardButton.Yes:
                return
        try:
            self.library.save(part)
        except LibraryError as exc:
            self._failed(exc, editor)
            return
        former = editor.original
        editor.saved(part.name)
        for panel in self._panels():
            if panel.kind is kind:
                panel.wanted = part.name
        self._changed()
        text = f"Saved {part.name} to your library."
        if former and former.casefold() != part.name.casefold():
            text += f" {former} is still there as well."
        used = self._update_design(editor, part, users)
        editor.users = ()  # from now on parts are found by the name of what they use
        editor.show_message(" ".join(t for t in (text, used) if t), False)

    # -- parts that are in use --------------------------------------------

    def _update_design(self, editor: PartEditor, part: Part, users: tuple[str, ...]) -> str:
        """Offer to give the parts of the open design the new version."""
        sheet, board = self.state.sheet, self.state.board
        outdated: list[Any]
        if isinstance(part, SymbolDef):
            outdated = updates.outdated_symbols(sheet.design, part)
            chosen = [s for s in sheet.design.symbols if s.id in users and s.symbol != part and s not in outdated]
        else:
            outdated = updates.outdated_parts(board, part)
            chosen = [c for c in board.components if c.id in users and c.footprint != part and c not in outdated]
        parts: list[Symbol | Component] = [*outdated, *chosen]
        if not parts:
            return ""
        ids = {p.id for p in parts}
        names = listed([p.ref or p.value for p in parts])
        many = "it" if len(parts) == 1 else "them"
        text = f"{names} in this design {'uses' if len(parts) == 1 else 'use'} another version. Update {many}?"
        if isinstance(part, FootprintDef) and (lost := updates.lost_pads(board, ids, part)):
            text += f"\n\nThese pads are gone and lose their connection: {listed(lost)}."
        if QMessageBox.question(editor, "Update the design", text) != QMessageBox.StandardButton.Yes:
            return ""
        if isinstance(part, SymbolDef):
            return self._update_symbols(ids, part)
        if self.state.run(f"Update footprint {part.name}", updates.replace_footprint(board, ids, part)):
            symbols = {c.symbol for c in parts if isinstance(c, Component) and c.symbol}
            sheet.run("Change footprint", updates.name_footprint(sheet.design, symbols, part.name))
        return f"Updated {plural(len(ids), 'part')} on the PCB."

    def _update_symbols(self, ids: set[str], symbol: SymbolDef) -> str:
        sheet = self.state.sheet
        changes = updates.replace_symbol(sheet.design, ids, symbol)
        rewired = updates.rewired_pins(sheet.design, changes)
        if not sheet.run(f"Update symbol {symbol.name}", changes):
            return ""
        text = f"Updated {plural(len(ids), 'part')} in the schematic."
        if rewired:
            text += f" Check the wires at {listed(rewired)}: their connections changed."
            self.window.show_message(text, True)
        return text

    def _keep_for_design(self, part: FootprintDef) -> None:
        """A footprint that leaves the library stays with the project whose schematic names it."""
        if any(s.footprint == part.name for s in self.state.sheet.design.symbols):
            self.state.project.footprints[part.name] = part
            set_project_footprints(self.state.project.footprints)

    # -- library ----------------------------------------------------------

    def delete(self, part: Part) -> None:
        kind = type(part)
        name = self.library.existing(kind, part.name)
        if name is None:
            return
        noun = "symbol" if kind is SymbolDef else "footprint"
        question = f"Delete the {noun} {name} from your library?\n\nDesigns that use it keep their copy."
        if QMessageBox.question(self.window, "Delete from my library", question) != QMessageBox.StandardButton.Yes:
            return
        try:
            self.library.delete(kind, name)
        except LibraryError as exc:
            self._failed(exc)
            return
        if isinstance(part, FootprintDef):
            self._keep_for_design(part)
        editor = self._editors.get(kind)
        if editor and editor.original == name:
            editor.original = None
            editor.mark_new()
        self._changed()
        self.window.show_message(f"Deleted {name} from your library", False)

    def _folder(self) -> str:
        stored = str(self.window.settings.value("parts_folder") or "")
        return stored if stored and Path(stored).is_dir() else str(self.window._projects_folder().parent)

    def import_dialog(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self.window, "Import parts", self._folder(), IMPORT_FILTER)
        if name:
            self.import_file(Path(name))

    def import_file(self, path: Path) -> None:
        before = len(self.library.parts)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            found = part_files.read(path)
            renamed = self.library.take_in(found.parts)
            trouble = None
        except LibraryError as exc:
            trouble = exc
        finally:
            QApplication.restoreOverrideCursor()
        if trouble:
            self._failed(trouble)
            return
        self.window.settings.setValue("parts_folder", str(path.parent))
        self._changed()
        added = len(self.library.parts) - before
        text = f"Added {plural(added, 'part')} to your library" if added else "Your library has these parts already"
        if renamed:
            changes = listed([f"{old} as {new}" for old, new in renamed.items()], 3)
            text += f". The names were taken, so some are called differently: {changes}"
        self.window.show_message(text, False)
        if added:
            self._show_imported(found, renamed)

    def _show_imported(self, found: part_files.Found, renamed: dict[str, str]) -> None:
        """Pick the first new part in the Library panel, and say what to look at."""
        for panel, names in zip(self._panels(), (found.parts.symbols, found.parts.footprints), strict=True):
            if names:
                panel.search.clear()
                panel.wanted = renamed.get(first := next(iter(names)), first)
                panel.refill()
        lonely = [n for n, s in found.parts.symbols.items() if not s.footprints]
        notes = list(found.notes)
        if lonely and found.parts.footprints:
            notes.append(f"No footprint of the file has a pad for every pin of {listed(lonely)}. Choose one yourself.")
        if notes:
            QMessageBox.information(self.window, "Import parts", "Look at these points:\n\n" + "\n\n".join(notes))

    def export_dialog(self) -> None:
        if not len(self.library.parts):
            self.window.show_message("Your library is empty. Draw a symbol or a footprint first", True)
            return
        start = str(Path(self._folder()) / f"parts{SUFFIX}")
        name, _ = QFileDialog.getSaveFileName(self.window, "Export my parts", start, FILTER)
        if name:
            path = Path(name)
            self.export_file(path if path.suffix else path.with_suffix(SUFFIX))

    def export_file(self, path: Path) -> None:
        if path.resolve() == self.library.path.resolve():
            self.window.show_message("This is the file of your library itself. Choose another name", True)
            return
        try:
            write_file(path, self.library.parts)
        except LibraryError as exc:
            self._failed(exc)
            return
        self.window.settings.setValue("parts_folder", str(path.parent))
        self.window.show_message(f"Saved {plural(len(self.library.parts), 'part')} to {path}", False)

    # -- window -----------------------------------------------------------

    def restyle(self) -> None:
        for editor in self._editors.values():
            editor.restyle()

    def confirm_close(self) -> bool:
        return all(editor.confirm_discard() for editor in self._editors.values())

    def close(self) -> None:
        for editor in self._editors.values():
            editor.hide()
            editor.deleteLater()
        self._editors.clear()
