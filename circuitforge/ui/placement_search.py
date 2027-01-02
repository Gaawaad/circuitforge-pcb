"""Works out recommended placements beside the window, and keeps the results for the next time."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QPushButton

from ..core.forms import Shape
from ..core.model import Board, Changes, Component
from ..core.noise import Noise, guess_fast, guess_noise
from ..core.ops import OperationError
from ..core.placement_store import load_results, save_results
from ..core.placements import Comparison, Placement, changes_for, compare_placements, layers_of
from ..core.ports import Port, Role, Side, find_ports
from ..core.schematic import Schematic
from ..core.units import Unit, mm
from ..core.wishes import Goal, Heat, Wishes, guess_heat
from .ai_settings import Job
from .state import AppState

log = logging.getLogger(__name__)
NAME = "placements"
MIL_GRID = 1_270_000  # 50 mil


@dataclass
class Choices:
    """What the user said for this project."""

    goal: Goal = Goal.BALANCED
    layers: int | None = None
    shapes: bool = True  # whether other sizes and shapes of the board are suggested too
    largest: tuple[int, int] | None = None
    route: bool | None = None  # None while the user has not said anything
    ports: dict[str, tuple[Role, Side]] = field(default_factory=dict)
    heat: dict[str, Heat] = field(default_factory=dict)  # only where it is not as guessed
    currents: dict[str, float] = field(default_factory=dict)
    locked: set[str] = field(default_factory=set)
    both: bool = True  # whether parts on both sides are tried, when the size of the board may change
    noise: dict[str, Noise] = field(default_factory=dict)  # only where it is not as guessed
    fast: dict[str, bool] = field(default_factory=dict)  # by net, the same

    def corrected(self, port: Port) -> Port:
        role, side = self.ports.get(port.key, (port.role, port.side))
        return replace(port, role=role, side=side)

    def heat_of(self, board: Board) -> dict[str, Heat]:
        found = guess_heat(board) | {k: h for k, h in self.heat.items() if k in board.objects}
        return {k: h for k, h in found.items() if h is not Heat.COOL}

    def noise_of(self, board: Board) -> dict[str, Noise]:
        found = guess_noise(board) | {k: n for k, n in self.noise.items() if k in board.objects}
        return {k: n for k, n in found.items() if n is not Noise.NONE}

    def fast_of(self, board: Board, ports: Sequence[Port]) -> set[str]:
        said = {n: on for n, on in self.fast.items() if n in board.objects}
        return {n for n in guess_fast(board, ports) | said.keys() if said.get(n, True)}

    def wishes(self, board: Board, unit: Unit, ports: Sequence[Port] = ()) -> Wishes:
        return Wishes(
            self.goal,
            tuple(s for s in Shape if self.both or s is not Shape.BOTH) if self.shapes else (),
            self.largest,
            MIL_GRID if unit is Unit.MIL else mm(1),
            self.layers,
            True,
            frozenset(k for k in self.locked if isinstance(board.objects.get(k), Component)),
            self.heat_of(board),
            {n: a for n, a in self.currents.items() if n in board.objects and a > 0},
            self.noise_of(board),
            frozenset(self.fast_of(board, ports)),
        )

    def out(self) -> dict[str, Any]:
        return asdict(self) | {"locked": sorted(self.locked)}

    @staticmethod
    def read(raw: dict[str, Any]) -> Choices:
        largest = raw["largest"]
        return Choices(
            Goal(raw["goal"]),
            raw["layers"],
            bool(raw["shapes"]),
            (int(largest[0]), int(largest[1])) if largest else None,
            raw["route"],
            {k: (Role(r), Side(s)) for k, (r, s) in raw["ports"].items()},
            {k: Heat(h) for k, h in raw["heat"].items()},
            {k: float(a) for k, a in raw["currents"].items()},
            set(raw["locked"]),
            # These came with 3.14, so older results do not have them.
            bool(raw.get("both", True)),
            {k: Noise(n) for k, n in raw.get("noise", {}).items()},
            {n: bool(on) for n, on in raw.get("fast", {}).items()},
        )


class PlacementSearch(QObject):
    """The search for one project. It goes on while its dialog is closed."""

    changed = Signal()  # there are new results, or something else to say
    ended = Signal(bool)  # the search is over; whether there is a result

    def __init__(self, state: AppState, folder: Path) -> None:
        super().__init__()
        self.state, self.folder = state, folder
        self.choices = Choices()
        self.result: Comparison | None = None
        self.ports: list[Port] = []  # that the results are made for
        self.status = ""
        self.stopped = False
        self._job: Job | None = None
        self._doc: object = state.doc
        self._looked = False  # whether earlier results were looked for on disk
        self.chip = QPushButton(flat=True)
        self.chip.setToolTip("Show the recommended placements")
        self.chip.hide()
        state.projectChanged.connect(self._project_changed)

    @property
    def busy(self) -> bool:
        return self._job is not None

    # -- between sessions --------------------------------------------------

    def _project_changed(self) -> None:
        if self.state.doc is self._doc:  # only its path is new
            self._save()
            return
        self.close()
        self._doc, self._looked = self.state.doc, False
        self.choices, self.result, self.ports, self.status = Choices(), None, [], ""
        self.chip.hide()
        self.changed.emit()

    def recall(self) -> None:
        """Fetch the results of an earlier session, once for each project."""
        if self._looked or self.result or self.busy or self.state.path is None:
            return
        self._looked = True
        found = load_results(self.folder, self.state.path)
        if found is None:
            return
        try:
            choices = Choices.read(found[2])
        except (KeyError, TypeError, ValueError):
            return
        self.result, self.ports, self.choices = found[0], found[1], choices

    def _save(self) -> None:
        """On another thread, because a large board takes a moment."""
        result, path = self.result, self.state.path
        if result is None or path is None or self.busy:
            return
        ports, choices, folder = list(self.ports), self.choices.out(), self.folder

        def work() -> None:
            try:
                save_results(folder, path, result, ports, choices)
            except OSError as exc:
                log.warning("Could not keep the placements: %s", type(exc).__name__)

        threading.Thread(target=work, name="Keeping placements").start()

    # -- searching ---------------------------------------------------------

    @property
    def route(self) -> bool:
        wanted = self.choices.route
        return any(True for _ in self.state.board.traces) if wanted is None else wanted

    def start(self) -> None:
        self.close()
        board, sheet = self.state.board.snapshot(), Schematic(dict(self.state.sheet.design.objects))
        ports = [self.choices.corrected(p) for p in find_ports(board, sheet)]
        wishes, route = self.choices.wishes(board, self.state.units, ports), self.route
        self.result, self.ports, self._looked = None, ports, True

        def work() -> Comparison:
            return compare_placements(
                board,
                sheet,
                ports,
                route,
                wanted=lambda: self._job is job and not self.stopped,
                tell=lambda so_far, coming: job.news.emit((replace(so_far, found=list(so_far.found)), coming)),
                wishes=wishes,
            )

        job = self._job_for(work, self._done)
        job.news.connect(lambda news: self._job is job and self._heard(*news))
        self._begin(job, "Looking for placements…")

    def look_at_layers(self, one: Placement) -> None:
        """Work out the copper layers for a suggestion, or for the board as it is."""
        result = self.result
        if self.busy or result is None:
            return
        origin, ports, wishes = result.now.board, list(self.ports), result.wishes

        def work() -> Comparison:
            layers_of(one, origin, ports, wishes, lambda: self._job is job and not self.stopped)
            return result

        job = self._job_for(work, self._done)
        self._begin(job, f"Working out the copper layers: {one.name}…")

    def _job_for(self, work: Callable[[], object], done: Callable[[object], None]) -> Job:
        def safe() -> object:
            try:
                return work()
            except OperationError as exc:
                return exc

        job = Job(safe, self, "working out placements")
        job.done.connect(lambda result: self._job is job and done(result))
        job.failed.connect(lambda error: self._job is job and done(error))
        return job

    def _begin(self, job: Job, text: str) -> None:
        self._job, self.stopped, self.status = job, False, text
        self.chip.setText("Placements: working…")
        self.chip.show()
        self.state.give_way(NAME, True)
        job.start()
        self.changed.emit()

    def stop(self) -> None:
        """Keep what is there."""
        if self._job:
            self.stopped = True
            self._job.cancel()
            self.status = "Stopping…"
            self.changed.emit()

    def close(self) -> None:
        """Give up what is being worked out."""
        if self._job:
            self._job.abandon()
            self._job = None
        self.state.give_way(NAME, False)

    def _heard(self, so_far: Comparison, coming: str) -> None:
        self.result = so_far if so_far.found else self.result
        done, count = so_far.step
        if coming and not self.stopped:
            self.status = f"Working on {coming[:1].lower()}{coming[1:]} ({done + 1} of {count})…"
        self.chip.setText(f"Placements: {done} of {count}")
        self.changed.emit()

    def _done(self, result: object) -> None:
        self._job = None
        self.state.give_way(NAME, False)
        if isinstance(result, Comparison):
            self.result = result
            self.status = "\n".join(f"Left out: {line}" for line in result.details)
        else:
            self.status = "Stopped." if self.stopped else str(result)
        self.chip.setText("Placements: ready" if self.result else "Placements: nothing found")
        self._save()
        self.changed.emit()
        self.ended.emit(self.result is not None)

    # -- using a result ----------------------------------------------------

    def changes(self, target: Board) -> Changes | None:
        """What turns the present board into a suggested one, or None when the suggestion is out of date."""
        result = self.result
        if result is None:
            return None
        every = [result.now, *result.found]
        bases = [b for p in every for b in (p.board, *(q.board for q in (p.layers.plans if p.layers else ())))]
        return changes_for(target, bases, self.state.board)
