"""The simulation panel: what to calculate, with which models, and the results."""

from __future__ import annotations

import csv
import io
import threading
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QSettings, Qt, QTimer
from PySide6.QtGui import QColor, QIcon, QPixmap
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QScrollArea,
    QSplitter,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core import sheet_ops
from ..core.geometry import Point, dist, point_segment_distance
from ..core.model import natural_key
from ..core.netlist import SheetNet
from ..core.project import write_atomic
from ..core.quantity import format_quantity, parse_quantity
from ..core.schematic import SIM_ID, Symbol
from ..core.simulation import Analysis, Probe, SimSettings
from ..sim.deck import Deck, build_deck, find_supplies, sweepable
from ..sim.engine import MISSING, SimulationError, Stopped, engine_version, find_engine
from ..sim.library import Library, ModelError, read_library
from ..sim.models import MODEL, PINS, choices, property_of
from ..sim.simulate import Results, measure, simulate
from .ai_settings import Job
from .plot import CURVE_COLORS, Line, Pane, Plot, value_text
from .sheet_dialogs import make_table
from .state import AppState
from .theme import Palette
from .widgets import ChoiceCombo, CommitEdit, plural

if TYPE_CHECKING:
    from .main_window import MainWindow

ENGINE_SETTING = "sim/engine"
MOST_PROBES = len(CURVE_COLORS["dark"])
AUTOMATIC = "Automatic"

#: field of the settings, label, unit, tip
_FIELDS: dict[Analysis, tuple[tuple[str, str, str, str], ...]] = {
    Analysis.OP: (),
    Analysis.TRAN: (
        ("duration", "Duration", "s", "How much time to calculate, for example 10m or 5s"),
        ("step", "Longest step", "s", "0 chooses one. Smaller steps show fast changes better and take longer"),
    ),
    Analysis.DC: (
        ("dc_start", "From", "", "The first voltage or current of the source"),
        ("dc_stop", "To", "", "The last one"),
        ("dc_step", "Step", "", "Between two points"),
    ),
    Analysis.AC: (
        ("ac_start", "From", "Hz", "The lowest frequency"),
        ("ac_stop", "To", "Hz", "The highest frequency"),
        ("ac_points", "Points per decade", "", "More points give a smoother curve"),
    ),
}


class SimPanel(QWidget):
    def __init__(self, window: MainWindow, state: AppState, colors: Palette, settings: QSettings) -> None:
        super().__init__()
        self.window_, self.state, self.sheet, self.colors, self.settings = window, state, state.sheet, colors, settings
        self.results: Results | None = None
        self._of: tuple[object, int] | None = None  # schematic and revision that the results belong to
        self._job: Job | None = None
        self._stop = threading.Event()
        self._slots: dict[Probe, int] = {}  # colours stay with their probes
        self._library = Library((), "")
        self._deck: Deck | None = None
        self._filling = False

        self.run_button = QPushButton("Run")
        self.run_button.setToolTip("Calculate the circuit (F9)")
        self.run_button.clicked.connect(self.run_or_stop)
        self.probe_button = QPushButton("Add probe")
        self.probe_button.setToolTip("Then click a wire or pin for its voltage, or a part for its current")
        self.probe_button.clicked.connect(lambda: window.sheet.use_tool("probe"))
        self.status = QLabel(wordWrap=True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)

        self.analysis = ChoiceCombo({a.label: a for a in (Analysis.TRAN, Analysis.OP, Analysis.DC, Analysis.AC)})
        self.analysis.setAccessibleName("Kind of simulation")
        self.analysis.picked.connect(lambda a: self._change(analysis=a))
        self.pages = QStackedWidget()
        self.edits: dict[str, CommitEdit] = {}
        self.sources: dict[Analysis, ChoiceCombo] = {}
        for kind, fields in _FIELDS.items():
            page = QWidget()
            form = QFormLayout(page)
            form.setContentsMargins(0, 0, 0, 0)
            if kind in (Analysis.DC, Analysis.AC):
                combo = ChoiceCombo({})
                combo.setAccessibleName("Source to vary" if kind is Analysis.DC else "Input")
                combo.picked.connect(lambda key: self._change(source=key))
                form.addRow("Vary" if kind is Analysis.DC else "Input", combo)
                self.sources[kind] = combo
            for name, label, unit, tip in fields:
                edit = CommitEdit()
                edit.setToolTip(tip)
                edit.setAccessibleName(label)
                edit.committed.connect(lambda text, n=name, u=unit: self._typed(n, u, text))
                form.addRow(label, edit)
                self.edits[name] = edit
            if kind is Analysis.TRAN:
                self.power_on = QCheckBox("Switch the supplies on at the start")
                self.power_on.setToolTip("Off: start from the steady state, as if the supplies had been on for ever")
                self.power_on.clicked.connect(lambda on: self._change(power_on=on))
                form.addRow(self.power_on)
            self.pages.addWidget(page)
        self.temperature = CommitEdit()
        self.temperature.setAccessibleName("Temperature")
        self.temperature.committed.connect(lambda text: self._typed("temperature", "°C", text))

        self.supplies = make_table(["Supply", "Voltage", "From"], 2)
        self.supplies.setObjectName("Supplies")
        self.supplies.setEditTriggers(QTableWidget.EditTrigger.AllEditTriggers)
        self.supplies.setMinimumHeight(74)
        self.supplies.cellChanged.connect(self._supply_typed)

        form = QFormLayout()
        form.addRow("Calculate", self.analysis)
        buttons = QHBoxLayout()
        buttons.addWidget(self.run_button, 1)
        buttons.addWidget(self.probe_button, 1)
        general = QFormLayout()
        general.addRow("Temperature", self.temperature)
        inner = QWidget()
        column = QVBoxLayout(inner)
        column.setContentsMargins(8, 8, 8, 8)
        column.addLayout(form)
        column.addWidget(self.pages)
        column.addLayout(buttons)
        column.addWidget(self.status)
        column.addWidget(self.supplies, 1)
        column.addLayout(general)
        left = QScrollArea(widgetResizable=True)
        left.setFrameShape(QScrollArea.Shape.NoFrame)
        left.setWidget(inner)
        left.setMinimumWidth(270)

        self.plot = Plot(colors)
        self.legend = make_table(["Curve", "Low", "High", "Mean", "Frequency", ""], 0)
        self.legend.setObjectName("Curves")
        self.legend.verticalHeader().setDefaultSectionSize(22)
        fit = QPushButton("Show all")
        fit.setToolTip("Drag in the plot or use the wheel to zoom. Double-click shows everything again")
        fit.clicked.connect(self.plot.zoom_fit)
        self.save_button = QPushButton("Save values…")
        self.save_button.setToolTip("The points of the curves as a CSV file for a spreadsheet")
        self.save_button.clicked.connect(self.save_values)
        self.picture_button = QPushButton("Save picture…")
        self.picture_button.clicked.connect(self.save_picture)
        self.explain_button = QPushButton("Ask the assistant")
        self.explain_button.setToolTip(
            "Let the AI service explain these results. The numbers stay those of the simulator"
        )
        self.explain_button.clicked.connect(self.explain)
        corner = QWidget()
        bar = QHBoxLayout(corner)
        bar.setContentsMargins(0, 0, 4, 2)
        for button in (fit, self.save_button, self.picture_button, self.explain_button):
            bar.addWidget(button)
        curves = QWidget()
        layout = QVBoxLayout(curves)
        layout.setContentsMargins(0, 0, 0, 0)
        hint = QLabel("Click sets a marker, drag zooms, double-click shows everything.", wordWrap=True)
        hint.setProperty("role", "muted")
        beside = QWidget()
        side = QVBoxLayout(beside)
        side.setContentsMargins(4, 4, 4, 4)
        side.addWidget(self.legend, 1)
        side.addWidget(hint)
        both = QSplitter()
        both.addWidget(self.plot)
        both.addWidget(beside)
        both.setStretchFactor(0, 3)
        both.setStretchFactor(1, 2)
        both.setSizes([560, 380])
        layout.addWidget(both)

        self.nets = make_table(["Net", "Voltage"], 0)
        self.nets.setObjectName("Net voltages")
        self.parts = make_table(["Part", "Current", "Power", "Model"], 3)
        self.parts.setObjectName("Part currents")
        self.values_note = QLabel(wordWrap=True)
        self.values_note.setProperty("role", "muted")
        values = QWidget()
        layout = QVBoxLayout(values)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addWidget(self.values_note)
        tables = QHBoxLayout()
        tables.addWidget(self.nets, 1)
        tables.addWidget(self.parts, 2)
        layout.addLayout(tables, 1)

        self.models = make_table(["Part", "Value", "Model", "Choice", "Pin order"], 2)
        self.models.setObjectName("Models")
        self.models.setEditTriggers(QTableWidget.EditTrigger.AllEditTriggers)
        self.models.cellChanged.connect(self._pins_typed)
        add = QPushButton("SPICE models of this project…")
        add.setToolTip("Paste or load the models that makers of parts publish")
        add.clicked.connect(self.edit_models)
        about = QLabel(
            "A symbol is only a drawing. The model decides how a part behaves in the simulation.", wordWrap=True
        )
        about.setProperty("role", "muted")
        row = QHBoxLayout()
        row.addWidget(about, 1)
        row.addWidget(add)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addLayout(row)
        layout.addWidget(self.models, 1)

        self.notes = QPlainTextEdit(readOnly=True)
        self.engine = QLabel(wordWrap=True)
        choose = QPushButton("Choose ngspice…")
        choose.clicked.connect(self.choose_engine)
        row = QHBoxLayout()
        row.addWidget(self.engine, 1)
        row.addWidget(choose)
        details = QWidget()
        layout = QVBoxLayout(details)
        layout.setContentsMargins(0, 6, 0, 0)
        layout.addWidget(self.notes, 1)
        layout.addLayout(row)

        self.tabs = QTabWidget(documentMode=True)
        for title, widget in (("Plot", curves), ("Values", values), ("Models", page), ("Assumptions", details)):
            self.tabs.addTab(widget, title)
        self.tabs.setCornerWidget(corner)
        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(self.tabs)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([310, 900])
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(splitter)

        self._timer = QTimer(self, singleShot=True, interval=0)
        self._timer.timeout.connect(self.refresh)
        self.sheet.checked.connect(self._soon)
        state.projectChanged.connect(self._project_changed)
        self._project = state.project

    # -- keeping up with the schematic ------------------------------------

    @property
    def sim(self) -> SimSettings:
        return self.sheet.design.sim

    def showEvent(self, _event) -> None:
        self._soon()

    def _soon(self) -> None:
        if self.isVisible():
            self._timer.start()
        self._mark_probes()

    def _project_changed(self) -> None:
        if self.state.project is not self._project:
            self._project = self.state.project
            self._drop_job()
            self.results, self._of = None, None
            self._slots.clear()
            self._say("")
            self._show_results()
            self._soon()

    def refresh(self) -> None:
        """Show the settings, and what stands in the way of a calculation."""
        sim, design = self.sim, self.sheet.design
        try:
            self._library, trouble = read_library(sim.models), ""
        except ModelError as exc:
            self._library, trouble = Library((), ""), str(exc)
        # It works out the nets itself, because those of the sheet can be a moment behind.
        deck = self._deck = build_deck(design, sim)
        self._filling = True
        try:
            self.analysis.show_value(sim.analysis)
            self.pages.setCurrentIndex(list(_FIELDS).index(sim.analysis))
            self.pages.setMaximumHeight(self.pages.currentWidget().sizeHint().height())
            options = {label: key for key, (_, label) in sweepable(deck, design.parts).items()}
            for combo in self.sources.values():
                combo.set_options(options, sim.source or next(iter(options.values()), None))
            for fields in _FIELDS.values():
                for name, _, unit, _ in fields:
                    if name == "ac_points":
                        text = str(sim.ac_points)
                    elif name == "step" and not sim.step:
                        text = "automatic"
                    else:
                        text = format_quantity(getattr(sim, name), unit, 6)
                    if not self.edits[name].hasFocus():
                        self.edits[name].show_text(text)
            self.power_on.setChecked(sim.power_on)
            self.temperature.show_text(f"{sim.temperature:g} °C")
            self._fill_supplies()
            self._fill_models(deck)
        finally:
            self._filling = False
        self._fill_notes(deck, trouble)
        self._mark_probes()
        self._show_results()

    def _fill_supplies(self) -> None:
        found = find_supplies(self.sheet.netlist, self.sim)
        off = [name for name, volts in self.sim.supplies if volts is None]
        table = self.supplies
        table.setRowCount(len(found) + len(off))
        rows = [(s.net, "" if s.volts is None else format_quantity(s.volts, "V", 6), s.why) for s in found]
        rows += [(name, "none", "you set it") for name in off]
        for row, texts in enumerate(rows):
            for column, text in enumerate(texts):
                item = QTableWidgetItem(text)
                if column == 1:
                    item.setToolTip(
                        "Type a voltage. Empty goes back to the automatic value, “none” leaves the net alone"
                    )
                else:
                    item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                table.setItem(row, column, item)

    def _supply_typed(self, row: int, column: int) -> None:
        if self._filling or column != 1:
            return
        net, text = self.supplies.item(row, 0).text(), self.supplies.item(row, 1).text().strip()
        kept = [(n, v) for n, v in self.sim.supplies if n.casefold() != net.casefold()]
        try:
            if text.casefold() in ("none", "-", "–"):
                kept.append((net, None))
            elif text:
                kept.append((net, parse_quantity(text, "V")))
        except ValueError as exc:
            self.state.message.emit(str(exc), True)
            self._timer.start()
            return
        if not self._change(supplies=tuple(sorted(kept))):
            self._timer.start()

    def _fill_models(self, deck: Deck) -> None:
        parts = sorted((p for p in self.sheet.design.parts if p.symbol.pins), key=lambda p: natural_key(p.ref))
        problems = {p.symbol: p.text for p in deck.problems if p.symbol}
        table = self.models
        table.setRowCount(len(parts))
        for row, part in enumerate(parts):
            used = deck.used.get(part.ref)
            text = problems.get(part.id) or used or "not fitted"
            for column, value in enumerate((part.ref, part.value, text)):
                item = QTableWidgetItem(value)
                item.setFlags(Qt.ItemFlag.ItemIsEnabled)
                item.setData(Qt.ItemDataRole.UserRole, part.id)
                item.setToolTip(value)
                if column == 2 and part.id in problems:
                    item.setForeground(QColor(self.colors.theme.error))
                table.setItem(row, column, item)
            chosen = property_of(part, MODEL)
            options: dict[str, object] = {AUTOMATIC: "", **{n: n for n in choices(part, self._library)}}
            if chosen and chosen.casefold() not in {n.casefold() for n in options}:
                options[f"{chosen} (missing)"] = chosen
            combo = ChoiceCombo(
                options, next((v for n, v in options.items() if n.casefold() == chosen.casefold()), chosen)
            )
            combo.setAccessibleName(f"Model of {part.ref}")
            combo.picked.connect(lambda name, key=part.id: self._set_property(key, MODEL, name))
            table.setCellWidget(row, 3, combo)
            item = QTableWidgetItem(property_of(part, PINS))
            item.setToolTip(
                "Only for added models: the pin numbers of the symbol in the order of the model, such as 1 3 2"
            )
            table.setItem(row, 4, item)

    def _pins_typed(self, row: int, column: int) -> None:
        if not self._filling and column == 4:
            key = self.models.item(row, 0).data(Qt.ItemDataRole.UserRole)
            self._set_property(key, PINS, " ".join(self.models.item(row, 4).text().replace(",", " ").split()))

    def _set_property(self, key: str, name: str, value: str) -> None:
        part = self.sheet.design.objects.get(key)
        if isinstance(part, Symbol):
            pairs = [(k, v) for k, v in part.properties if k.casefold() != name.casefold()]
            pairs += [(name, value)] if value else []
            self.sheet.run("Change simulation model", lambda: sheet_ops.set_properties(self.sheet.design, key, pairs))

    def _fill_notes(self, deck: Deck, trouble: str) -> None:
        lines = []
        if problems := [p.text for p in deck.problems]:
            lines += ["To be solved before a calculation:", *(f"• {t}" for t in dict.fromkeys(problems)), ""]
        lines += ["What the calculation assumes:"]
        lines += [f"• {t}" for t in dict.fromkeys(deck.notes)]
        lines += [
            "• Generic models show how a circuit works in principle. For exact values, add the model of the maker.",
            "• Traces, wires and temperature differences between parts are not part of the calculation.",
        ]
        self.notes.setPlainText("\n".join(lines))
        engine = self._engine()
        name = (engine_version(engine) or "This program is not ngspice:") if engine else ""
        self.engine.setText(f"Engine: {name} {engine}" if engine else MISSING)
        if self._job is None:
            if trouble:
                self._say(trouble, True)
            elif problems and not (self.results and self._current()):
                more = (
                    f"\nand {plural(len(problems) - 3, 'more problem')}, see Assumptions" if len(problems) > 3 else ""
                )
                self._say("\n".join(problems[:3]) + more, True)
            elif self.results is None:
                self._say("Ready to run" if engine else MISSING, engine is None)
            elif not self._current():
                self._say("The schematic was changed since. Run again for new results")
            else:
                self._say(self._summary())

    def _say(self, text: str, error: bool = False) -> None:
        self.status.setText(text)
        self.status.setProperty("role", "error" if error else "muted")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)

    # -- changing the settings --------------------------------------------

    def _change(self, **values: object) -> bool:
        new = replace(self.sim, **values)
        return new != self.sim and self.sheet.run("Change simulation", {SIM_ID: new})

    def _typed(self, name: str, unit: str, text: str) -> None:
        try:
            if name == "step" and text.strip().casefold() in ("", "0", "automatic", "auto"):
                value: float = 0.0
            elif name == "ac_points":
                value = int(text)
            else:
                value = parse_quantity(text, unit)
            low = -273.15 if name == "temperature" else -1e12 if name.startswith("dc") else 0
            if not low <= value <= 1e12:
                raise ValueError("This value is outside the possible range")
            if name in ("duration", "ac_start", "ac_stop", "ac_points") and value <= 0:
                raise ValueError("This value must be more than zero")
        except ValueError as exc:
            self.state.message.emit(str(exc), True)
            self._timer.start()
            return
        if not self._change(**{name: value}):
            self._timer.start()

    # -- probes -----------------------------------------------------------

    def probe_at(self, p: Point, reach: float) -> Probe | None:
        """What a click on the schematic measures: the voltage of a pin or wire, or the current of a part."""
        design, netlist = self.sheet.design, self.sheet.netlist
        pins = [(dist(p, s.pin_position(pin)), s, pin.number) for s in design.parts for pin in s.symbol.pins]
        near = min(pins, key=lambda f: f[0], default=None)
        if near and near[0] <= reach:
            return self._voltage(netlist.by_pin.get((near[1].id, near[2])))
        for wire in design.wires:
            if point_segment_distance(p, wire.start, wire.end) <= reach:
                return self._voltage(netlist.by_object.get(wire.id), p)
        for part in design.parts:
            x0, y0, x1, y1 = part.body()
            if part.symbol.pins and x0 - reach <= p[0] <= x1 + reach and y0 - reach <= p[1] <= y1 + reach:
                own = part.symbol.pins
                if len(own) == 2:
                    return Probe("i", part.id, own[0].number)
                return Probe("i", part.id, min(own, key=lambda q: dist(p, part.pin_position(q))).number)
        return None

    @staticmethod
    def _voltage(net: SheetNet | None, near: Point | None = None) -> Probe | None:
        if net is None or not net.pins:
            return None
        pin = min(net.pins, key=lambda r: dist(r.position, near)) if near else net.pins[0]
        return Probe("v", *pin.key)

    def toggle_probe(self, probe: Probe) -> None:
        """Add a probe, or take away the one that measures the same."""
        by_pin = self.sheet.netlist.by_pin

        def same(other: Probe) -> bool:
            if probe.kind != other.kind:
                return False
            if probe.kind == "i":
                return (probe.symbol, probe.pin) == (other.symbol, other.pin)
            net = by_pin.get((probe.symbol, probe.pin))
            return net is not None and net is by_pin.get((other.symbol, other.pin))

        kept = tuple(p for p in self.sim.probes if not same(p))
        if len(kept) == len(self.sim.probes):
            if len(kept) >= MOST_PROBES:
                self.state.message.emit(
                    f"More than {MOST_PROBES} curves cannot be told apart. Remove a probe first", True
                )
                return
            kept += (probe,)
        self._change(probes=kept)

    def shown_probes(self) -> list[Probe]:
        """The probes that still have their pin, or the nets with a name while there are none."""
        by_pin = self.sheet.netlist.by_pin
        own = [p for p in self.sim.probes if (p.symbol, p.pin) in by_pin]
        if own or self.sim.probes:
            return own
        nets = [n for n in self.sheet.netlist.nets if n.labels and len(n.pins) > 1]
        return [Probe("v", *n.pins[0].key) for n in sorted(nets, key=lambda n: natural_key(n.name))[:4]]

    def _slot(self, probe: Probe) -> int:
        shown = self.shown_probes()
        self._slots = {p: s for p, s in self._slots.items() if p in shown}
        if probe not in self._slots:
            taken = set(self._slots.values())
            self._slots[probe] = next(k for k in range(MOST_PROBES + 1) if k not in taken)
        return self._slots[probe]

    def _mark_probes(self) -> None:
        """Show on the schematic where the curves come from."""
        marks = []
        design = self.sheet.design
        if self.isVisible():
            for probe in self.shown_probes():
                part = design.objects.get(probe.symbol)
                if isinstance(part, Symbol):
                    pin = next(p for p in part.symbol.pins if p.number == probe.pin)
                    text = "V" if probe.kind == "v" else "I"
                    marks.append((part.pin_position(pin), self.plot.color(self._slot(probe)), text))
        self.window_.sheet.canvas.set_probe_marks(marks)

    def hideEvent(self, _event) -> None:
        self._mark_probes()

    # -- running ----------------------------------------------------------

    def _engine(self) -> Path | None:
        return find_engine(str(self.settings.value(ENGINE_SETTING) or "")) or find_engine()

    def run_or_stop(self) -> None:
        if self._job is not None:
            self._stop.set()
            self._drop_job()
            self._say("Stopped")
        else:
            self.run()

    def run(self) -> None:
        if self._job is not None:
            return
        self.sheet.check_now()
        self.refresh()
        engine = self._engine()
        if engine is None:
            self._say(MISSING, True)
            return
        if self._deck is None or self._deck.problems:
            return  # already said
        design = self.sheet.design
        copy, sim, stop = type(design)(dict(design.objects)), self.sim, self._stop
        of = (design, design.revision)

        def work() -> Results | SimulationError:
            try:
                return simulate(engine, copy, sim, stop=stop)
            except SimulationError as exc:
                return exc

        job = self._job = Job(work, self, "calculating the circuit")

        def done(result: object) -> None:
            if self._job is not job:
                return
            self._drop_job()
            if isinstance(result, Results):
                # Results stay valid when only probes were added meanwhile.
                self.results, self._of = result, of
                self._say(self._summary())
                self._show_results()
                self.tabs.setCurrentIndex(1 if result.analysis is Analysis.OP else 0)
            elif not isinstance(result, Stopped):
                self.results, self._of = None, None
                self._show_results()
                self._say(str(result), True)
                self.state.message.emit("The simulation did not work. The reason is in the Simulation panel", True)

        job.done.connect(done)
        job.failed.connect(lambda exc: (self._drop_job(), self._say(str(exc), True)) if self._job is job else None)
        self.run_button.setText("Stop")
        self._say("Calculating…")
        job.start()

    def _drop_job(self) -> None:
        if self._job is not None:
            self._job.abandon()
            self._stop.set()
            self._job = None
        self._stop = threading.Event()
        self.run_button.setText("Run")

    def closing(self) -> None:
        self._drop_job()

    def _current(self) -> bool:
        """Whether the results still belong to the circuit. Other probes do not change it."""
        if self.results is None or self._of is None or self._of[0] is not self.sheet.design:
            return False
        if self._of[1] == self.sheet.design.revision:
            return True
        old = build_deck(self.sheet.design, self.sim)
        return old.text == self.results.deck.text

    def _summary(self) -> str:
        assert self.results
        points = len(self.results.x)
        said = f"{plural(points, 'point')} in {self.results.seconds:.2f} s"
        if self.results.analysis is Analysis.OP:
            said = "Steady state found"
        count = len(set(self.results.deck.notes))
        return f"{said}. {plural(count, 'assumption')} made, see Assumptions" if count else said

    # -- showing results --------------------------------------------------

    def _show_results(self) -> None:
        results = self.results
        for button in (self.save_button, self.picture_button, self.explain_button):
            button.setEnabled(results is not None)
        panes = self._panes() if results else []
        op = results is not None and results.analysis is Analysis.OP
        self.plot.empty_text = (
            "An operating point has no curves. Its voltages and currents are under Values"
            if op
            else "Press Add probe, then click a wire or a part"
            if results
            else "Press Run to calculate the circuit"
        )
        log = results is not None and results.analysis is Analysis.AC
        self.plot.show_panes(panes, results.x_label if results else "", results.x_unit if results else "", log, True)
        self._fill_legend()
        self._fill_values()

    def _curves(self):
        if self.results is None or self.results.analysis is Analysis.OP:
            return []
        return [(p, self.results.curve(p)) for p in self.shown_probes() if self.results.has(p)]

    def _panes(self) -> list[Pane]:
        curves = self._curves()
        if self.results and self.results.analysis is Analysis.AC:
            volts, amps, phase = Pane("Voltage gain", "dB"), Pane("Current for 1 V or 1 A in", "dB"), Pane("Phase", "°")
            for probe, curve in curves:
                slot = self._slot(probe)
                (volts if curve.unit == "V" else amps).lines.append(Line(curve.label, slot, curve.x, curve.decibels()))
                phase.lines.append(Line(curve.label, slot, curve.x, curve.phase()))
            return [volts, amps, phase]
        volts, amps = Pane("Voltage", "V"), Pane("Current", "A")
        for probe, curve in curves:
            x, y = curve.x, curve.y
            if len(x) > 1 and x[0] > x[-1]:  # a sweep downwards
                x, y = x[::-1], y[::-1]
            (volts if curve.unit == "V" else amps).lines.append(Line(curve.label, self._slot(probe), x, y))
        return [volts, amps]

    def _fill_legend(self) -> None:
        curves = self._curves()
        ac = self.results is not None and self.results.analysis is Analysis.AC
        over_time = self.results is not None and self.results.analysis is Analysis.TRAN
        self.legend.setRowCount(len(curves))
        for column in (3, 4):
            self.legend.setColumnHidden(column, not over_time)
        for row, (probe, curve) in enumerate(curves):
            if ac:
                values = curve.decibels()
                texts = [value_text(min(values), "dB"), value_text(max(values), "dB"), "", ""]
            else:
                m = measure(curve)
                noise = 1e-5 * max(abs(m.low), abs(m.high))
                texts = [value_text(0.0 if abs(v) < noise else v, curve.unit) for v in (m.low, m.high, m.mean)]
                texts.append(format_quantity(m.frequency, "Hz", 4) if m.frequency else "–")
            name = QTableWidgetItem(curve.label)
            name.setToolTip(curve.label if ac else f"{curve.label}, RMS {value_text(m.rms, curve.unit)}")
            name.setIcon(_swatch(self.plot.color(self._slot(probe))))
            self.legend.setItem(row, 0, name)
            for column, text in enumerate(texts, 1):
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                self.legend.setItem(row, column, item)
            if probe in self.sim.probes:
                button = QPushButton("✕")
                button.setToolTip(f"Remove {curve.label}")
                button.setFixedWidth(28)
                button.setFlat(True)
                button.setAccessibleName(f"Remove {curve.label}")
                button.clicked.connect(lambda _c=False, p=probe: self.toggle_probe(p))
                self.legend.setCellWidget(row, 5, button)
            else:
                self.legend.removeCellWidget(row, 5)

    def _fill_values(self) -> None:
        results = self.results
        usable = results is not None and results.analysis is not Analysis.AC
        nets = results.net_voltages() if usable and results else []
        parts = results.part_points() if usable and results else []
        texts = {
            Analysis.OP: "The steady state. Negative power is delivered, positive power becomes heat.",
            Analysis.TRAN: "The values at the end of the calculated time. Negative power is delivered.",
            Analysis.DC: "The values at the end of the sweep. Negative power is delivered.",
            Analysis.AC: "An AC response gives ratios, not values. Calculate the operating point for those.",
        }
        self.values_note.setText(texts[results.analysis] if results else "Press Run to calculate the circuit.")
        self.nets.setRowCount(len(nets))
        for row, (name, volts) in enumerate(sorted(nets, key=lambda n: natural_key(n[0]))):
            self._put(self.nets, row, (name, format_quantity(_rounded(volts), "V", 4)))
        self.parts.setRowCount(len(parts))
        for row, p in enumerate(parts):
            current = "–" if p.current is None else format_quantity(_rounded(p.current), "A", 4)
            power = "–" if p.power is None else format_quantity(_rounded(p.power), "W", 3)
            self._put(self.parts, row, (p.ref, current, power, p.model))

    @staticmethod
    def _put(table: QTableWidget, row: int, texts: tuple[str, ...]) -> None:
        for column, text in enumerate(texts):
            table.setItem(row, column, QTableWidgetItem(text))

    def rebuild(self) -> None:
        """After a change of the theme."""
        self.plot.redraw()
        self._soon()

    # -- output -----------------------------------------------------------

    def values_csv(self) -> str:
        """Every curve as a column, or the tables of an operating point."""
        assert self.results
        out = io.StringIO()
        writer = csv.writer(out, lineterminator="\n")
        results = self.results
        if results.analysis is Analysis.OP:
            writer.writerow(["Net", "Voltage (V)"])
            writer.writerows((_safe(n), repr(v)) for n, v in results.net_voltages())
            writer.writerow([])
            writer.writerow(["Part", "Current (A)", "Power (W)"])
            rows = results.part_points()
            writer.writerows((_safe(p.ref), "" if p.current is None else repr(p.current), repr(p.power)) for p in rows)
            return out.getvalue()
        head, columns = [f"{results.x_label} ({results.x_unit})"], [results.x]
        for _, curve in self._curves():
            if results.analysis is Analysis.AC:
                head += [f"{_safe(curve.label)} (dB)", f"{_safe(curve.label)} (°)"]
                columns += [curve.decibels(), curve.phase()]
            else:
                head.append(f"{_safe(curve.label)} ({curve.unit})")
                columns.append(curve.y)
        writer.writerow(head)
        writer.writerows(map(repr, row) for row in zip(*columns, strict=True))
        return out.getvalue()

    def _save(self, title: str, name: str, kinds: str, write: Callable[[Path], None]) -> None:
        folder = self.state.path.parent if self.state.path else Path.home()
        chosen, _ = QFileDialog.getSaveFileName(self, title, str(folder / name), kinds)
        if not chosen:
            return
        try:
            write(Path(chosen))
        except OSError as exc:
            self.state.message.emit(f"Could not save {chosen}: {exc.strerror or exc}", True)
            return
        self.state.message.emit(f"Saved {chosen}", False)

    def save_values(self) -> None:
        if self.results:
            # The mark at the start tells spreadsheets that this is UTF-8.
            text = "\ufeff" + self.values_csv()
            self._save("Save values", "simulation.csv", "CSV files (*.csv)", lambda p: write_atomic(p, text))

    def save_picture(self) -> None:
        def write(path: Path) -> None:
            if not self.plot.grab().save(str(path)):
                raise OSError("this kind of picture is not supported")

        self._save("Save picture", "simulation.png", "PNG pictures (*.png)", write)

    def report(self) -> str:
        """The results in words, for the assistant."""
        results = self.results
        assert results
        lines = [f"Simulation with ngspice: {results.analysis.label}."]
        if results.analysis is Analysis.TRAN:
            lines[0] += f" {format_quantity(results.settings.duration, 's')} were calculated."
        for _, curve in self._curves():
            if results.analysis is Analysis.AC:
                values = curve.decibels()
                picks = [0, len(values) // 4, len(values) // 2, 3 * len(values) // 4, -1]
                shown = ", ".join(f"{format_quantity(curve.x[k], 'Hz')}: {values[k]:.1f} dB" for k in picks)
            else:
                m = measure(curve)
                shown = ", ".join(
                    f"{n} {format_quantity(v, curve.unit)}"
                    for n, v in (("low", m.low), ("high", m.high), ("mean", m.mean))
                )
                if results.analysis is Analysis.TRAN and m.frequency:
                    shown += f", frequency {format_quantity(m.frequency, 'Hz')}"
            lines.append(f"{curve.label}: {shown}")
        if results.analysis is not Analysis.AC:
            volts = ", ".join(f"{n} {format_quantity(_rounded(v), 'V')}" for n, v in results.net_voltages()[:40])
            lines.append(f"Voltages at the end: {volts}")
            hot = sorted((p for p in results.part_points() if p.power), key=lambda p: -abs(p.power or 0))[:15]
            lines.append("Power at the end: " + ", ".join(f"{p.ref} {format_quantity(p.power or 0, 'W')}" for p in hot))
        lines += ["Assumptions: " + "; ".join(dict.fromkeys(results.deck.notes))]
        return "\n".join(lines)

    def explain(self) -> None:
        if self.results:
            self.window_.explain_simulation(self.report())

    # -- models and engine ------------------------------------------------

    def edit_models(self) -> None:
        dialog = ModelsDialog(self.sim.models, self)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._change(models=dialog.text())

    def choose_engine(self) -> None:
        name, _ = QFileDialog.getOpenFileName(self, "Choose the ngspice program", "")
        if not name:
            return
        if not engine_version(Path(name)):
            self.state.message.emit("This program is not ngspice", True)
            return
        self.settings.setValue(ENGINE_SETTING, name)
        self.refresh()


class ModelsDialog(QDialog):
    """The SPICE models that belong to the project."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("SPICE models of this project")
        about = QLabel(
            "Paste .model lines and .subckt blocks, or load a file from the maker of the part. A part uses a model with "
            "the same name as its value by itself. Otherwise choose it in the Models tab. Commands and references to "
            "other files are refused.",
            wordWrap=True,
        )
        self.edit = QPlainTextEdit(text)
        self.edit.setPlaceholderText(".model 1N4148 D(Is=2.52n Rs=0.568 N=1.752 Cjo=4p M=0.4 tt=20n)")
        self.edit.setLineWrapMode(QPlainTextEdit.LineWrapMode.NoWrap)
        font = self.edit.font()
        font.setFamilies(["Consolas", "DejaVu Sans Mono", "monospace"])
        self.edit.setFont(font)
        self.found = QLabel(wordWrap=True)
        load = QPushButton("Load a file…")
        load.clicked.connect(self._load)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(load)
        row.addWidget(self.buttons, 1)
        layout = QVBoxLayout(self)
        layout.addWidget(about)
        layout.addWidget(self.edit, 1)
        layout.addWidget(self.found)
        layout.addLayout(row)
        self.resize(720, 520)
        self.edit.textChanged.connect(self._check)
        self._check()

    def text(self) -> str:
        return self.edit.toPlainText().strip()

    def _check(self) -> None:
        try:
            models = read_library(self.text()).models
            names = ", ".join(m.name for m in models[:12]) + (" and more" if len(models) > 12 else "")
            said, wrong = f"{plural(len(models), 'model')}: {names}" if models else "No models yet", False
        except ModelError as exc:
            said, wrong = str(exc), True
        self.found.setText(said)
        self.found.setProperty("role", "error" if wrong else "muted")
        self.found.style().unpolish(self.found)
        self.found.style().polish(self.found)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not wrong)

    def _load(self) -> None:
        kinds = "SPICE models (*.lib *.mod *.sub *.subckt *.cir *.ckt *.sp *.spice *.txt);;All files (*)"
        name, _ = QFileDialog.getOpenFileName(self, "Load models", "", kinds)
        if name:
            self.add_file(Path(name))

    def add_file(self, path: Path) -> None:
        try:
            if path.stat().st_size > 2_000_000:
                raise OSError("it is larger than 2 MB")
            data = path.read_bytes()
        except OSError as exc:
            self.found.setText(f"Could not load {path.name}: {exc.strerror or exc}")
            return
        text = data.decode("utf-8-sig", "replace") if b"\0" not in data[:4] else data.decode("utf-16", "replace")
        self.edit.setPlainText("\n\n".join(t for t in (self.text(), f"* {path.name}\n{text.strip()}") if t))


def _rounded(value: float) -> float:
    """Leaves out what is only an error of the calculation."""
    return 0.0 if abs(value) < 2e-11 else value


def _safe(text: str) -> str:
    """A name that a spreadsheet does not take for a formula."""
    return f"'{text}" if text[:1] in "=+-@" else text


def _swatch(color: QColor) -> QIcon:
    pixmap = QPixmap(12, 12)
    pixmap.fill(color)
    return QIcon(pixmap)
