"""Shared state of the open project, and the signals that tell the UI about it."""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, QSettings, QTimer, Signal

from ..core import ops
from ..core.checks import CheckResult, Issue
from ..core.connectivity import Connectivity, analyse
from ..core.document import Document
from ..core.drc import reach_for, run_drc
from ..core.model import SETTINGS, Changes, IntegrityError, Layer, Net, Trace, Via
from ..core.project import Project
from ..core.routing import CornerMode
from ..core.units import MAX_COORD, Unit, format_length, mil, mm, parse_length
from ..core.zones import ZoneFill
from .sheet_state import SheetState

TRACE_WIDTHS = [mm(w) for w in (0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0, 1.5, 2.0, 3.0)]
TRACE_WIDTHS_MIL = [mil(w) for w in (6, 8, 10, 12, 16, 20, 25, 30, 40, 50, 80, 100)]
VIA_SIZES = [(mm(d), mm(h)) for d, h in ((0.5, 0.25), (0.6, 0.3), (0.8, 0.4), (1.0, 0.5), (1.2, 0.6), (1.6, 0.8))]
GRIDS_MM = [mm(g) for g in (0.05, 0.1, 0.25, 0.5, 1.0, 1.27, 2.54)]
GRIDS_MIL = [mil(g) for g in (1, 5, 10, 25, 50, 100)]

#: Things the Layers panel can show or hide: key -> label.
LAYERS = {
    "top": "Top copper",
    "bottom": "Bottom copper",
    "zones": "Copper zones",
    "silk_top": "Top silkscreen",
    "silk_bottom": "Bottom silkscreen",
    "text": "Values",
    "courtyard": "Courtyards",
    "outline": "Board outline",
    "rats": "Unrouted connections",
    "markers": "Rule markers",
    "grid": "Grid",
}


class AppState(QObject):
    boardChanged = Signal()
    analysisChanged = Signal()
    selectionChanged = Signal()
    optionsChanged = Signal()  # grid, units, widths, active layer or net
    viewChanged = Signal()  # visibility, colours, highlighted net
    projectChanged = Signal()  # another project was opened, or its path changed
    message = Signal(str, bool)  # text, is it an error

    def __init__(self, settings: QSettings) -> None:
        super().__init__()
        self.settings = settings
        self.project = Project()
        self.doc = Document(self.project.board)
        self.sheet = SheetState(self.project.schematic, self.message)
        self.sheet.placed_footprints = lambda: self.board.footprints
        self.path: Path | None = None
        self.display_name = "Untitled"
        self.conn = Connectivity()
        self.analysis_serial = 0
        self.drc = CheckResult()
        self.drc_current = False  # whether the results belong to the board as it is now
        self.live_check = bool(settings.value("drc/live", True, type=bool))
        self.selection: set[str] = set()
        self.focus_pad: tuple[str, str] | None = None
        self.highlight_net: str | None = None
        self.active_layer = Layer.TOP
        self.active_net: str | None = None
        self.trace_width = mm(0.25)
        self.via_size = (mm(0.8), mm(0.4))
        self.grid = mm(0.5)
        self.snap = True
        self.units = Unit.MM
        self.follow = True
        self.corner_mode = CornerMode.DIAGONAL
        self.visible = {key: settings.value(f"visible/{key}", key != "courtyard", type=bool) for key in LAYERS}
        self._timer = QTimer(self, singleShot=True, interval=0)
        self._timer.timeout.connect(self.analyse_now)
        self.open_project(self.project, None, "Untitled")

    @property
    def board(self):
        return self.doc.design

    @property
    def issues(self) -> list[Issue]:
        return self.drc.issues

    # -- project ----------------------------------------------------------

    @property
    def dirty(self) -> bool:
        return self.doc.dirty or self.sheet.doc.dirty

    def mark_saved(self) -> None:
        self.doc.mark_saved()
        self.sheet.doc.mark_saved()

    def open_project(self, project: Project, path: Path | None, name: str) -> None:
        self.project = project
        self.doc = Document(project.board)
        self.doc.on_change = self._board_changed
        self.sheet.open(project.schematic)
        self.path = path
        self.display_name = name
        self.selection = set()
        self.focus_pad = self.highlight_net = self.active_net = None
        self._read_editor(project.editor)
        self.check_now()
        self.projectChanged.emit()
        self.boardChanged.emit()
        self.selectionChanged.emit()
        self.optionsChanged.emit()

    def _read_editor(self, editor: dict[str, Any]) -> None:
        """Editor preferences are a convenience: anything odd in them is ignored."""

        def length(key: str, default: int) -> int:
            value = editor.get(key)
            return value if type(value) is int and 0 < value < MAX_COORD else default

        self.units = Unit.MIL if editor.get("units") == Unit.MIL.value else Unit.MM
        self.grid = length("grid", mm(0.5))
        self.trace_width = length("trace_width", mm(0.25))
        diameter, drill = length("via_diameter", mm(0.8)), length("via_drill", mm(0.4))
        self.via_size = (diameter, drill) if drill < diameter else (mm(0.8), mm(0.4))
        self.active_layer = Layer.TOP

    def write_editor(self) -> None:
        self.project.editor = {
            **self.project.editor,
            "units": self.units.value,
            "grid": self.grid,
            "trace_width": self.trace_width,
            "via_diameter": self.via_size[0],
            "via_drill": self.via_size[1],
        }

    # -- editing ----------------------------------------------------------

    def run(self, label: str, action: Callable[[], Changes] | Changes, merge_key: str | None = None) -> bool:
        """Carry out an undoable edit; problems are reported, not raised."""
        try:
            changes = action() if callable(action) else action
            return self.doc.execute(label, changes, merge_key)
        except (ops.OperationError, IntegrityError) as exc:
            self.message.emit(str(exc), True)
            return False

    def undo(self) -> None:
        if label := self.doc.undo():
            self.message.emit(f"Undid: {label}", False)

    def redo(self) -> None:
        if label := self.doc.redo():
            self.message.emit(f"Redid: {label}", False)

    def _board_changed(self) -> None:
        objects = self.board.objects
        kept = {k for k in self.selection if k in objects}
        if self.active_net not in objects:
            self.active_net = None
        if self.highlight_net not in objects:
            self.highlight_net = None
        self.drc_current = False
        self.boardChanged.emit()
        if kept != self.selection:
            self.select(kept)
        self._timer.start()

    def set_live_check(self, on: bool) -> None:
        self.live_check = on
        self.settings.setValue("drc/live", on)
        if on and not self.drc_current:
            self.analyse_now()

    def check_now(self) -> None:
        """Check the whole board, also when live checking is off."""
        self.analyse_now(check=True)

    def close(self) -> None:
        """Forget postponed checks, which would report to a window that is gone."""
        self._timer.stop()
        self.sheet.close()

    def analyse_now(self, check: bool | None = None) -> None:
        """Recompute connectivity and, when live, the design rules. Large boards get a longer pause between runs."""
        self._timer.stop()
        started = time.perf_counter()
        self.conn = analyse(self.board, reach_for(self.board))
        self.analysis_serial += 1
        if self.live_check if check is None else check:
            self.drc, self.drc_current = run_drc(self.board, self.conn), True
        elapsed = (time.perf_counter() - started) * 1000
        self._timer.setInterval(0 if elapsed < 30 else min(1500, int(elapsed * 3)))
        self.analysisChanged.emit()

    @property
    def fills(self) -> dict[str, ZoneFill]:
        """The copper of the zones, as of the last analysis."""
        return self.conn.fills

    # -- selection and options --------------------------------------------

    def select(self, ids: Iterable[str], pad: tuple[str, str] | None = None) -> None:
        new = {k for k in ids if k in self.board.objects and not isinstance(self.board.objects[k], (Net, *SETTINGS))}
        if new == self.selection and pad == self.focus_pad:
            return
        self.selection, self.focus_pad = new, pad
        self.selectionChanged.emit()

    def set_option(self, **values: Any) -> None:
        for name, value in values.items():
            assert hasattr(self, name), name
            setattr(self, name, value)
        self.optionsChanged.emit()

    def set_highlight(self, net: str | None) -> None:
        self.highlight_net = net
        self.viewChanged.emit()

    def set_visible(self, key: str, on: bool) -> None:
        self.visible[key] = on
        self.settings.setValue(f"visible/{key}", on)
        self.viewChanged.emit()

    def selected(self, kind: type | tuple[type, ...]) -> list:
        return [o for k in sorted(self.selection) if isinstance(o := self.board.objects.get(k), kind)]

    def selected_copper(self) -> list[Trace | Via]:
        return self.selected((Trace, Via))

    # -- text -------------------------------------------------------------

    def fmt(self, nm: float, suffix: bool = True) -> str:
        return format_length(nm, self.units, suffix)

    def parse(self, text: str) -> int:
        return parse_length(text, self.units)
