"""Shared state of the open project, and the signals that tell the UI about it."""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QAbstractEventDispatcher, QObject, QSettings, QTimer, Signal

from ..core import ops, pacing
from ..core.checks import CheckResult, Issue
from ..core.collection import CollectionError, collection
from ..core.connectivity import Connectivity, analyse
from ..core.document import Document
from ..core.drc import reach_for, run_drc
from ..core.library import footprint_library, set_project_footprints
from ..core.model import (
    INNER_LAYERS,
    OUTLINE_ID,
    SETTINGS,
    SIDES,
    Board,
    Changes,
    FootprintDef,
    IntegrityError,
    Layer,
    Net,
    SilkText,
    Trace,
    Via,
)
from ..core.project import Project
from ..core.routing import CornerMode
from ..core.units import MAX_COORD, Unit, format_length, mil, mm, parse_length
from ..core.zones import ZoneFill
from .selection_filter import EVERYTHING, SelectionFilter
from .sheet_state import SheetState

TRACE_WIDTHS = [mm(w) for w in (0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0, 1.5, 2.0, 3.0)]
TRACE_WIDTHS_MIL = [mil(w) for w in (6, 8, 10, 12, 16, 20, 25, 30, 40, 50, 80, 100)]
VIA_SIZES = [(mm(d), mm(h)) for d, h in ((0.5, 0.25), (0.6, 0.3), (0.8, 0.4), (1.0, 0.5), (1.2, 0.6), (1.6, 0.8))]
GRIDS_MM = [mm(g) for g in (0.05, 0.1, 0.25, 0.5, 1.0, 1.27, 2.54)]
GRIDS_MIL = [mil(g) for g in (1, 5, 10, 25, 50, 100)]

#: Things the Layers panel can show or hide: key -> label. The inner layers of the board come on top of these.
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
EVERY_LAYER = (*LAYERS, *(layer.value for layer in INNER_LAYERS))


#: An analysis that takes longer than this many milliseconds moves to the background.
SLOW_MS = 50
#: Boards with more objects than this are analysed in the background from the start.
MANY_OBJECTS = 2500


class _Analysis:
    """One analysis of a copy of the board, on a thread of its own."""

    def __init__(self, doc: Document, check: bool) -> None:
        self.doc = doc
        self.revision = doc.design.revision
        self.check = check
        self.conn = Connectivity()
        self.drc: CheckResult | None = None
        self.error: BaseException | None = None
        self.elapsed = 0.0
        # Board objects never change, so a copy of the dictionaries is a copy of the board.
        self.board: Board = doc.design.snapshot()
        # A daemon thread does not keep the program open when its window is closed.
        self.thread = threading.Thread(target=self._run, name="analysis", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        started = time.perf_counter()
        try:
            self.conn = analyse(self.board, reach_for(self.board))
            if self.check:
                self.drc = run_drc(self.board, self.conn)
        except pacing.Cancelled:
            pass
        except BaseException as exc:
            self.error = exc
        finally:
            pacing.finished()
        self.elapsed = (time.perf_counter() - started) * 1000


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
        self.filter = EVERYTHING  # starts afresh with the program, so that nobody wonders about an old one
        # What was picked before the filter took its part of it, as long as that is still the selection.
        self._picked: tuple[frozenset[str], frozenset[str]] | None = None
        self._edge_apart = False  # whether the edge of the board is among the picked only for a filter of edges
        self.highlight_net: str | None = None
        self.active_layer = Layer.TOP
        self.previous_layer = Layer.BOTTOM  # where the other end of a new via goes
        self.active_net: str | None = None
        self.trace_width = mm(0.25)
        self.via_size = (mm(0.8), mm(0.4))
        self.grid = mm(0.5)
        self.snap = True
        self.units = Unit.MM
        self.follow = True
        self.corner_mode = CornerMode.DIAGONAL
        #: Whether a trace that is drawn goes around what is in its way.
        self.go_around = bool(settings.value("go_around", True, type=bool))
        #: What the next text looks like: as the last one.
        self.text_style = SilkText("", "Text", (0, 0))
        self.visible = {key: settings.value(f"visible/{key}", key != "courtyard", type=bool) for key in EVERY_LAYER}
        #: Whether all layers but the active one are faint.
        self.focus_layer = bool(settings.value("focus_layer", False, type=bool))
        self._timer = QTimer(self, singleShot=True, interval=0)
        self._timer.timeout.connect(self._analyse_soon)
        self._job: _Analysis | None = None
        self._slow = False
        self._busy: set[str] = set()  # what is being calculated beside the window
        self._watch = QTimer(self, interval=25)
        self._watch.timeout.connect(self._collect)
        self.open_project(self.project, None, "Untitled")

    @property
    def board(self):
        return self.doc.design

    def bring_footprint(self, footprint: FootprintDef) -> str:
        """Make a footprint of the parts collection known to this project. Returns the name it has here."""
        name, n = footprint.name, 2
        known = footprint_library() | self.board.footprints
        while name in known and known[name] != replace(footprint, name=name, category=known[name].category):
            name, n = f"{footprint.name} (KiCad{'' if n == 2 else f' {n - 1}'})", n + 1
        if name not in known:
            self.project.footprints[name] = replace(footprint, name=name)
            set_project_footprints(self.project.footprints)
        return name

    def ensure_footprint(self, name: str) -> None:
        """Fetch a footprint that a symbol suggests from the parts collection, unless it is there already."""
        if name in footprint_library() or name in self.board.footprints:
            return
        try:
            found = collection().footprint_named(name)
        except CollectionError as exc:
            self.message.emit(str(exc), True)
            return
        if found:
            self.bring_footprint(found)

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
        set_project_footprints(project.footprints)
        self.doc = Document(project.board)
        self.doc.on_change = self._board_changed
        self.sheet.open(project.schematic)
        self.path = path
        self.display_name = name
        self.selection = set()
        self._picked = None
        self.focus_pad = self.highlight_net = self.active_net = None
        self._read_editor(project.editor)
        self.drc_current = False
        self._slow = len(project.board.objects) > MANY_OBJECTS
        if self._slow:
            self._drop_job()
            self.conn, self.drc = Connectivity(), CheckResult()
            self.analysis_serial += 1
            self._start_job(check=True)
            self.analysisChanged.emit()
        else:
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
        self.active_layer, self.previous_layer = SIDES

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
        if self.active_layer not in self.board.layers:
            self.active_layer, self.previous_layer = SIDES
            self.optionsChanged.emit()
        self.drc_current = False
        self.boardChanged.emit()
        if kept != self.selection:
            self.select(kept)
        self._timer.start()

    def set_live_check(self, on: bool) -> None:
        self.live_check = on
        self.settings.setValue("drc/live", on)
        if on and not self.drc_current:
            self._drop_job()
            self._analyse_soon()

    def check_now(self) -> None:
        """Check the whole board, also when live checking is off."""
        self.analyse_now(check=True)

    def close(self) -> None:
        """Forget postponed checks, which would report to a window that is gone."""
        self._timer.stop()
        self._drop_job()
        self.sheet.close()

    @property
    def analysing(self) -> bool:
        """Whether an analysis is running in the background."""
        return self._job is not None

    def _analyse_soon(self) -> None:
        """Analyse after an edit: at once on a small board, in the background on a large one."""
        if self._job is not None:
            return  # it is followed by another one when the board has changed since
        if self._slow:
            self._start_job(self.live_check)
        else:
            self.analyse_now()

    def _start_job(self, check: bool) -> None:
        self._timer.stop()
        self._job = _Analysis(self.doc, check)
        self._watch.start()
        self.give_way("analysis", True)

    def _drop_job(self) -> None:
        if self._job is None:
            return
        pacing.cancel(self._job.thread)
        self._job = None
        self._watch.stop()
        self.give_way("analysis", False)

    @property
    def giving_way(self) -> bool:
        """Whether calculations beside the window have to wait while the window is busy."""
        return bool(self._busy)

    def give_way(self, name: str, on: bool) -> None:
        """Let the calculation called ``name`` run only while the window has nothing to do."""
        loop = QAbstractEventDispatcher.instance()
        if loop is None or on == (name in self._busy):
            return
        before = bool(self._busy)
        (self._busy.add if on else self._busy.discard)(name)
        if bool(self._busy) == before:
            return
        if on:
            loop.awake.connect(pacing.hold)
            loop.aboutToBlock.connect(pacing.release)
        else:
            loop.awake.disconnect(pacing.hold)
            loop.aboutToBlock.disconnect(pacing.release)
            pacing.release()

    def _collect(self) -> None:
        """Take over the results of the background analysis once they are there."""
        job = self._job
        if job is None or job.thread.is_alive():
            return
        self._drop_job()
        if job.error is not None:
            raise job.error
        # Results of a board that was edited meanwhile are still newer than the ones on show.
        self.conn = job.conn
        self.analysis_serial += 1
        current = job.revision == self.board.revision
        if current:
            self.board.fills = job.board.fills
        if job.drc is not None:
            self.drc, self.drc_current = job.drc, current
        self._pace(job.elapsed)
        self.analysisChanged.emit()
        if not current:
            self._timer.start()

    def _pace(self, elapsed: float) -> None:
        self._slow = elapsed > SLOW_MS
        # A short pause, so that a series of quick edits is analysed once.
        self._timer.setInterval(150 if self._slow else 0)

    def analyse_now(self, check: bool | None = None) -> None:
        """Recompute connectivity and, when live, the design rules, and wait for the result."""
        self._timer.stop()
        self._drop_job()
        started = time.perf_counter()
        self.conn = analyse(self.board, reach_for(self.board))
        self.analysis_serial += 1
        if self.live_check if check is None else check:
            self.drc, self.drc_current = run_drc(self.board, self.conn), True
        self._pace((time.perf_counter() - started) * 1000)
        self.analysisChanged.emit()

    @property
    def fills(self) -> dict[str, ZoneFill]:
        """The copper of the zones, as of the last analysis."""
        return self.conn.fills

    # -- selection and options --------------------------------------------

    def select(self, ids: Iterable[str], pad: tuple[str, str] | None = None) -> None:
        self._picked = None
        new = self._selectable(ids)
        if new == self.selection and pad == self.focus_pad:
            return
        self.selection, self.focus_pad = new, pad
        self.selectionChanged.emit()

    def _selectable(self, ids: Iterable[str]) -> set[str]:
        objects = self.board.objects
        return {k for k in ids if k in objects and not isinstance(objects[k], (Net, *SETTINGS))}

    def pick(self, ids: Iterable[str], add: bool = False) -> None:
        """Select what the filter lets through, on top of the present selection when ``add`` is set."""
        found, before = self._selectable(ids), self.selection if add else set()
        allowed = self._allowed(found)
        self.select(allowed | before)
        self._picked = (frozenset(found | before), frozenset(self.selection))
        self._edge_apart = False
        if found and not allowed:
            self.message.emit(self.left_out_text, False)

    def select_all(self) -> None:
        """Select all that the filter lets through."""
        self._pick_most(self._selectable(self.board.objects))

    def invert_selection(self) -> None:
        """Select what the filter lets through and is not selected, and nothing else."""
        self._pick_most(self._selectable(self.board.objects) - self.selection)

    def _pick_most(self, ids: set[str]) -> None:
        """Select many objects, but the edge of the board only when edges are all that is wanted.

        Otherwise moving or deleting everything would take the board along.
        """
        self.pick(ids if self.filter.edges_only else ids - {OUTLINE_ID})
        self._picked = (frozenset(ids), frozenset(self.selection))
        self._edge_apart = OUTLINE_ID in ids

    def select_edges(self) -> bool:
        """Select the edge of the board and all cut-outs, whatever the filter says."""
        board = self.board
        found = [o.id for o in (board.outline, *board.cutouts) if o]
        if found:
            self.select(found)
        return bool(found)

    def _allowed(self, ids: Iterable[str]) -> set[str]:
        objects = self.board.objects
        return {k for k in self._selectable(ids) if self.filter.allows(objects[k])}

    @property
    def left_out_text(self) -> str:
        return f"The selection filter is set to: {self.filter.name}. Choose “Everything” to select the rest."

    def set_filter(self, new: SelectionFilter) -> None:
        """Change what can be selected, and apply it to what is selected already.

        After Select all, or a selection box, the filter can be changed several times:
        it always starts from everything that was picked.
        """
        if new == self.filter:
            return
        self.filter = new
        chosen = frozenset(self.selection)
        if self._picked and self._picked[1] == chosen:
            chosen = self._picked[0]
        else:
            self._edge_apart = False
        kept = self._allowed(chosen)
        total = len(chosen)
        if self._edge_apart and not new.edges_only:
            kept.discard(OUTLINE_ID)
            total -= 1
        self.select(kept, self.focus_pad if kept == self.selection else None)
        self._picked = (chosen, frozenset(kept))
        self.optionsChanged.emit()
        count = f". {len(kept)} of {total} selected" if chosen else ""
        self.message.emit(f"Selection filter: {new.name}{count}", False)

    @property
    def other_layer(self) -> Layer:
        """The layer to change to with a via: the one worked on before this one."""
        if self.previous_layer in self.board.layers and self.previous_layer is not self.active_layer:
            return self.previous_layer
        return Layer.TOP if self.active_layer is not Layer.TOP else Layer.BOTTOM

    def set_option(self, **values: Any) -> None:
        if values.get("active_layer", self.active_layer) is not self.active_layer:
            self.previous_layer = self.active_layer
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

    def set_go_around(self, on: bool) -> None:
        self.settings.setValue("go_around", on)
        self.set_option(go_around=on)

    def set_focus_layer(self, on: bool) -> None:
        self.focus_layer = on
        self.settings.setValue("focus_layer", on)
        self.viewChanged.emit()

    def show_copper(self, layers: Iterable[Layer]) -> None:
        """Show these copper layers of the board, and hide its others."""
        wanted = set(layers)
        for layer in self.board.layers:
            self.visible[layer.value] = layer in wanted
            self.settings.setValue(f"visible/{layer.value}", layer in wanted)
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
