"""State of the open schematic: document, selection, nets and check results."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable

from PySide6.QtCore import QObject, QTimer, Signal, SignalInstance

from ..core.checks import CheckResult
from ..core.document import Document
from ..core.erc import run_erc
from ..core.library import footprint_library
from ..core.model import FootprintDef, IntegrityError
from ..core.netlist import Netlist, SheetNet, build_netlist
from ..core.ops import OperationError
from ..core.schematic import Schematic, Symbol
from ..core.sheet_ops import SheetChanges


class SheetState(QObject):
    changed = Signal()
    selectionChanged = Signal()
    checked = Signal()  # nets and rule check results are up to date again
    highlightChanged = Signal()

    def __init__(self, schematic: Schematic, message: SignalInstance) -> None:
        super().__init__()
        self.message = message
        self.selection: set[str] = set()
        self.highlight: str | None = None  # name of the highlighted net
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

    def library(self) -> dict[str, FootprintDef]:
        """Every footprint a part can have: those of the PCB and of the library."""
        return self.placed_footprints() | footprint_library()

    def open(self, schematic: Schematic) -> None:
        self.doc = Document(schematic)
        self.doc.on_change = self._changed
        self.selection = set()
        self.highlight = None
        self.check_now()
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
        if label := self.doc.undo():
            self.message.emit(f"Undid: {label}", False)

    def redo(self) -> None:
        if label := self.doc.redo():
            self.message.emit(f"Redid: {label}", False)

    def _changed(self) -> None:
        kept = {k for k in self.selection if k in self.design.objects}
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
        new = {k for k in ids if k in self.design.objects and k != self.design.erc.id}
        if new != self.selection:
            self.selection = new
            self.selectionChanged.emit()

    def set_highlight(self, net: str | None) -> None:
        self.highlight = net
        self.highlightChanged.emit()

    def selected_symbols(self) -> list[Symbol]:
        return [s for s in self.design.symbols if s.id in self.selection]

    def highlighted_ids(self) -> set[str]:
        net = next((n for n in self.netlist.nets if n.name == self.highlight), None)
        return net.owners() if net else set()
