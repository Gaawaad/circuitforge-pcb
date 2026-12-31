"""Dialogs of the symbol and footprint editors."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QSize
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPlainTextEdit,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..core.library import footprint_library
from ..core.model import FootprintDef
from ..core.ops import OperationError
from ..core.part_templates import MOST_PINS, TEMPLATES, read_pins, symbol_for, symbol_from_pins
from ..core.schematic import GRID, SymbolDef
from ..core.units import Unit, format_length, mm, parse_length
from ..core.user_library import CATEGORY
from .panels import FootprintPreview
from .render import Renderer
from .sheet_panels import SymbolPreview
from .sheet_render import SheetRenderer
from .state import AppState
from .widgets import ChoiceCombo, plural

EMPTY = "Empty"
Buttons = QDialogButtonBox.StandardButton


class RepeatDialog(QDialog):
    """How many copies, and how far apart."""

    def __init__(self, state: AppState, step: int, on_grid: bool, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("Repeat")
        self.state, self.on_grid = state, on_grid
        self.values: tuple[int, int, int] = (1, 0, 0)
        self.times = QSpinBox(minimum=1, maximum=500, value=3)
        self.dx = QLineEdit(state.fmt(0))
        self.dy = QLineEdit(state.fmt(-2 * GRID if on_grid else -max(step, mm(1.27))))
        form = QFormLayout()
        form.addRow("Copies", self.times)
        form.addRow("To the right", self.dx)
        form.addRow("Upwards", self.dy)
        note = QLabel(
            "A negative distance goes to the left or down. The numbers count on by themselves.", wordWrap=True
        )
        note.setProperty("role", "muted")
        self.problem = QLabel(wordWrap=True)
        self.problem.setProperty("role", "error")
        buttons = QDialogButtonBox(Buttons.Ok | Buttons.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(note)
        layout.addWidget(self.problem)
        layout.addWidget(buttons)

    def accept(self) -> None:
        try:
            dx, dy = self.state.parse(self.dx.text()), self.state.parse(self.dy.text())
        except ValueError as exc:
            self.problem.setText(str(exc))
            return
        if self.on_grid:
            dx, dy = round(dx / GRID) * GRID, round(dy / GRID) * GRID
        if not dx and not dy:
            self.problem.setText("The copies need a distance")
            return
        self.values = (self.times.value(), dx, dy)
        super().accept()


class NewPartDialog(QDialog):
    """A list of starting points, their settings, and what comes out of them."""

    title = ""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle(self.title)
        self.name = QLineEdit(placeholderText="Such as the part number")
        self.name.setObjectName("Name")
        self.problem = QLabel(wordWrap=True)
        self.problem.setProperty("role", "error")
        self.buttons = QDialogButtonBox(Buttons.Ok | Buttons.Cancel)
        self.buttons.button(Buttons.Ok).setText("Open in the editor")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

    def sizeHint(self) -> QSize:
        return QSize(860, 520)


class NewFootprintDialog(NewPartDialog):
    title = "New footprint"

    def __init__(self, state: AppState, renderer: Renderer, parent: QWidget) -> None:
        super().__init__(parent)
        self.state = state
        self.part: FootprintDef | None = None
        self.kinds = QListWidget()
        self.kinds.addItems([t.title for t in TEMPLATES.values()] + [EMPTY])
        self.kinds.setMaximumWidth(150)
        self.about = QLabel(wordWrap=True)
        self.about.setProperty("role", "muted")
        self.inputs: dict[str, QLineEdit | QSpinBox] = {}
        self.fields = QWidget()
        self.preview = FootprintPreview(renderer)
        self.middle = QVBoxLayout()
        top = QFormLayout()
        top.addRow("Name", self.name)
        self.middle.addLayout(top)
        self.middle.addWidget(self.about)
        self.middle.addWidget(self.fields)
        self.middle.addWidget(self.problem)
        self.middle.addStretch(1)
        note = QLabel("Take the dimensions from the land pattern in the datasheet of the part.", wordWrap=True)
        note.setProperty("role", "muted")
        self.middle.addWidget(note)
        row = QHBoxLayout()
        row.addWidget(self.kinds)
        row.addLayout(self.middle, 2)
        row.addWidget(self.preview, 3)
        layout = QVBoxLayout(self)
        layout.addLayout(row, 1)
        layout.addWidget(self.buttons)
        self.kinds.currentRowChanged.connect(self._kind_changed)
        self.kinds.setCurrentRow(0)

    @property
    def template(self):
        row = self.kinds.currentRow()
        known = list(TEMPLATES.values())
        return known[row] if row < len(known) else None

    def _kind_changed(self) -> None:
        template = self.template
        self.about.setText(template.about if template else "Draw everything yourself.")
        fields = QWidget()
        form = QFormLayout(fields)
        form.setContentsMargins(0, 0, 0, 0)
        self.inputs = {}
        for d in template.dimensions if template else ():
            if d.count:
                spin = QSpinBox(minimum=1, maximum=MOST_PINS, value=int(d.default))
                spin.valueChanged.connect(self.rebuild)
                self.inputs[d.key] = spin
            else:
                edit = QLineEdit(format_length(mm(d.default), Unit.MM))
                edit.textChanged.connect(self.rebuild)
                self.inputs[d.key] = edit
            self.inputs[d.key].setObjectName(d.key)
            self.inputs[d.key].setToolTip(d.tip)
            form.addRow(d.label, self.inputs[d.key])
        self.middle.replaceWidget(self.fields, fields)
        self.fields.hide()
        self.fields.deleteLater()
        self.fields = fields
        self.rebuild()

    def rebuild(self) -> None:
        self.part = None
        self.problem.clear()
        template = self.template
        if template:
            try:
                values = {}
                for d in template.dimensions:
                    field = self.inputs[d.key]
                    if isinstance(field, QSpinBox):
                        values[d.key] = field.value()
                    else:
                        try:
                            values[d.key] = parse_length(field.text(), Unit.MM) / 1e6
                        except ValueError as exc:
                            raise OperationError(f"{d.label}: {exc}") from exc
                self.part = template.build(values)
            except OperationError as exc:
                self.problem.setText(str(exc))
        self.preview.show_footprint(self.part)
        self.buttons.button(Buttons.Ok).setEnabled(self.part is not None or template is None)

    def result_part(self) -> FootprintDef | None:
        """What to open; None for an empty drawing."""
        if self.part is None:
            return None
        return replace(self.part, name=self.name.text().strip(), category=CATEGORY)


class NewSymbolDialog(NewPartDialog):
    title = "New symbol"

    def __init__(self, renderer: SheetRenderer, parent: QWidget) -> None:
        super().__init__(parent)
        self.part: SymbolDef | None = None
        self.prefix = QLineEdit("U")
        self.prefix.setObjectName("Reference letter")
        options: dict[str, object] = {"(none)": None, **{n: n for n in footprint_library()}}
        self.footprint = ChoiceCombo(options, None)
        self.footprint.setMaxVisibleItems(24)
        self.pins = QPlainTextEdit()
        self.pins.setPlaceholderText("1 VCC\n2 IN input\n3 GND\n4 OUT output")
        self.preview = SymbolPreview(renderer)
        form = QFormLayout()
        form.addRow("Name", self.name)
        form.addRow("Reference letter", self.prefix)
        form.addRow("Footprint", self.footprint)
        about = QLabel(
            "Write one pin on each line: number, name and, if you like, the type. You can paste a table from a "
            "datasheet or a spreadsheet. Pins are sorted to the sides by their names, and you can move them "
            "afterwards. Leave this empty to draw everything yourself, or to get a pin for every pad of the footprint.",
            wordWrap=True,
        )
        about.setProperty("role", "muted")
        left = QVBoxLayout()
        left.addLayout(form)
        left.addWidget(about)
        left.addWidget(self.pins, 1)
        left.addWidget(self.problem)
        row = QHBoxLayout()
        row.addLayout(left, 1)
        row.addWidget(self.preview, 1)
        layout = QVBoxLayout(self)
        layout.addLayout(row, 1)
        layout.addWidget(self.buttons)
        self.pins.textChanged.connect(self.rebuild)
        self.name.textChanged.connect(self.rebuild)
        self.prefix.textChanged.connect(self.rebuild)
        self.footprint.picked.connect(self._footprint_picked)
        self.rebuild()

    def _footprint_picked(self, name: object) -> None:
        if name:
            self.prefix.setText(footprint_library()[str(name)].prefix)
        self.rebuild()

    def rebuild(self) -> None:
        self.part = None
        self.problem.clear()
        fine = True
        chosen = footprint_library().get(str(self.footprint.value or ""))
        try:
            pins = read_pins(self.pins.toPlainText())
            if pins:
                self.part = symbol_from_pins(pins)
                if chosen:
                    self.part = replace(self.part, footprints=(chosen.name,))
                    if missing := [n for n, _, _ in pins if n not in chosen.pad_numbers]:
                        self.problem.setText(
                            f"{chosen.name} has no pad for {plural(len(missing), 'pin')}: {', '.join(missing[:8])}"
                        )
            elif chosen and chosen.pad_numbers:
                self.part = symbol_for(chosen)
        except OperationError as exc:
            self.problem.setText(str(exc))
            fine = False
        if self.part:
            name = " ".join(self.name.text().split())
            self.part = replace(self.part, name=name, value=name, prefix=self.prefix.text().strip(), category=CATEGORY)
        self.preview.show_symbol(self.part)
        self.buttons.button(Buttons.Ok).setEnabled(fine)

    def result_part(self) -> SymbolDef | None:
        return self.part
