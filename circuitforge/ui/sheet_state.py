"""State of the open schematic: document, selection, nets and check results."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable

from PySide6.QtCore import QObject, QTimer, Signal, SignalInstance

from ..core.checks import CheckResult
from ..core.document import Document, Edit
from ..core.erc import run_erc
from ..core.library import footprint_library
from ..core.model import FootprintDef, IntegrityError
from ..core.netlist import Netlist, SheetNet, build_netlist
from ..core.ops import OperationError
from ..core.schematic import SETTINGS, Schematic, Symbol, sheet_of
from ..core.sheet_ops import SheetChanges


class SheetState(QObject):
    changed = Signal()
    selectionChanged = Signal()
    checked = Signal()  # nets and rule check results are up to date again
    highlightChanged = Signal()
    pageChanged = Signal()  # another sheet is shown
    sheetsChanged = Signal()  # sheets were added, removed, renamed or put in another order

    def __init__(self, schematic: Schematic, message: SignalInstance) -> None:
        super().__init__()
        self.message = message
        self.selection: set[str] = set()
        self.highlight: str | None = None  # name of the highlighted net
        self.page = schematic.sheets[0].id  # the sheet that is shown
        self._shown: tuple[object, Schematic] | None = None
        self._sheets = schematic.sheets
        self.number_parts = True  # number parts while placing them
        self.netlist = Netlist()
        self.erc = CheckResult()
        #: footprints that the PCB brings along, besides those of the library
        self.placed_footprints: Callable[[], dict[str, FootprintDef]] = dict
        self._timer = QTimer(self, singleShot=True, interval=0)
        self._timer.timeout.connect(self.check_now)
        self.doc = Document(schematic)
        self.open(schematic)

    @property
    def design(self) -> Schematic:
        return self.doc.design

    @property
    def shown(self) -> Schematic:
        """What is on the sheet that is shown."""
        key = (id(self.design), self.design.revision, self.page)
        if self._shown is None or self._shown[0] != key:
            self._shown = key, self.design.on(self.page)
        return self._shown[1]

    def library(self) -> dict[str, FootprintDef]:
        """Every footprint a part can have: those of the PCB and of the library."""
        return self.placed_footprints() | footprint_library()

    def open(self, schematic: Schematic) -> None:
        self.doc = Document(schematic)
        self.doc.on_change = self._changed
        self.selection = set()
        self.highlight = None
        self.page = schematic.sheets[0].id
        self._sheets = schematic.sheets
        self._shown = None
        self.check_now()
        self.pageChanged.emit()
        self.sheetsChanged.emit()
        self.changed.emit()
        self.selectionChanged.emit()

    # -- editing ----------------------------------------------------------

    def run(self, label: str, action: Callable[[], SheetChanges] | SheetChanges, merge_key: str | None = None) -> bool:
        """Carry out an undoable edit; problems are reported, not raised."""
        try:
            changes = action() if callable(action) else action
            return self.doc.execute(label, changes, merge_key)
        except (OperationError, IntegrityError) as exc:
            self.message.emit(str(exc), True)
            return False

    def rearrange(self, label: str, action: Callable[[], SheetChanges], merge_key: str | None = None) -> bool:
        """Like :meth:`run`, for edits that should not alter connections. Says so when they do."""
        before = {pin: n.name for n in build_netlist(self.design).nets for pin in self._members(n)}
        if not self.run(label, action, merge_key):
            return False
        for net in build_netlist(self.design).nets:
            joined = sorted({before[m] for m in self._members(net) if m in before} - {""})
            if len(joined) > 1:
                self.message.emit(f"This connected {' and '.join(joined)}. Undo if that was not intended.", True)
                break
        return True

    @staticmethod
    def _members(net: SheetNet) -> list[tuple[str, str]]:
        return [p.key for p in net.pins] + [(s.id, "") for s in net.power]

    def undo(self) -> None:
        edit = self.doc.last
        if label := self.doc.undo():
            self._show_edit(edit)
            self.message.emit(f"Undid: {label}", False)

    def redo(self) -> None:
        if label := self.doc.redo():
            self._show_edit(self.doc.last)
            self.message.emit(f"Redid: {label}", False)

    def _show_edit(self, edit: Edit | None) -> None:
        """Nobody should have to guess on which sheet something changed."""
        if edit:
            there = {sheet_of(o) for o in (*edit.before.values(), *edit.after.values())} - {""}
            if there and self.page not in there:
                self.show_page(next((s.id for s in self.design.sheets if s.id in there), self.page))

    def show_page(self, page: str) -> None:
        """Show another sheet. What was selected stays behind."""
        if page != self.page and self.design.pages.find(page):
            self.page = page
            self.selection = {k for k in self.selection if sheet_of(self.design.objects.get(k)) == page}
            self.pageChanged.emit()
            self.selectionChanged.emit()

    def page_of(self, ids: Iterable[str]) -> str | None:
        """The sheet to show for some objects: the present one if any of them is there, else the first that has one."""
        there = {sheet_of(self.design.objects.get(k)) for k in ids}
        return self.page if self.page in there else next((s.id for s in self.design.sheets if s.id in there), None)

    def _follow_sheets(self) -> None:
        """After an edit, or after undoing one, the sheet that is shown may be gone."""
        if self.design.sheets == self._sheets:
            return
        old, self._sheets = self._sheets, self.design.sheets
        if not self.design.pages.find(self.page):
            place = next((n for n, s in enumerate(old) if s.id == self.page), 0)
            self.page = self._sheets[min(place, len(self._sheets) - 1)].id
            self.pageChanged.emit()
        self.sheetsChanged.emit()

    def _changed(self) -> None:
        self._follow_sheets()
        kept = {k for k in self.selection if sheet_of(self.design.objects.get(k)) == self.page}
        self.changed.emit()
        if kept != self.selection:
            self.select(kept)
        self._timer.start()

    def close(self) -> None:
        self._timer.stop()

    def check_now(self) -> None:
        """Work out nets and run the rules check. Large sheets get a longer pause between runs."""
        self._timer.stop()
        started = time.perf_counter()
        self.netlist = build_netlist(self.design)
        self.erc = run_erc(self.design, self.netlist, self.library())
        elapsed = (time.perf_counter() - started) * 1000
        self._timer.setInterval(0 if elapsed < 30 else min(1500, int(elapsed * 3)))
        if self.highlight and not any(n.name == self.highlight for n in self.netlist.nets):
            self.highlight = None
        self.checked.emit()

    # -- selection --------------------------------------------------------

    def select(self, ids: Iterable[str], _pad: object = None) -> None:
        """Select objects of one sheet, and show that sheet."""
        new = {k for k in ids if k in self.design.objects and k not in SETTINGS}
        if new and (page := self.page_of(new)):
            new = {k for k in new if sheet_of(self.design.objects[k]) == page}
            if page != self.page:
                self.page, self.selection = page, new
                self.pageChanged.emit()
                self.selectionChanged.emit()
                return
        if new != self.selection:
            self.selection = new
            self.selectionChanged.emit()

    def set_highlight(self, net: str | None) -> None:
        self.highlight = net
        if net and (page := self.page_of(self.highlighted_ids())):
            self.show_page(page)
        self.highlightChanged.emit()

    def selected_symbols(self) -> list[Symbol]:
        return [s for s in self.design.symbols if s.id in self.selection]

    def highlighted_ids(self) -> set[str]:
        net = next((n for n in self.netlist.nets if n.name == self.highlight), None)
        return net.owners() if net else set()
