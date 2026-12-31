"""The calculators: values in, results out at once, with the formula and its limits beside them."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QApplication,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QPushButton,
    QScrollArea,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.calculators import CALCULATORS, Calculator, InputError, Row
from ..core.decoupling import advice, supply_pins
from ..core.quantity import parse_quantity
from ..core.units import mm
from .sheet_dialogs import make_table
from .widgets import ChoiceCombo

if TYPE_CHECKING:
    from .main_window import MainWindow

_SCALE = {"mm": 1e-3, "um": 1e-6}
_SHOWN = {"um": "µm"}


class CalculatorPage(QWidget):
    """One calculator. It calculates while values are typed."""

    def __init__(self, calculator: Calculator) -> None:
        super().__init__()
        self.calculator = calculator
        self.rows: list[Row] = []
        self.inputs: dict[str, QLineEdit | ChoiceCombo] = {}
        title = QLabel(calculator.title)
        title.setProperty("role", "heading")
        about = QLabel(calculator.about, wordWrap=True)
        about.setProperty("role", "muted")
        form = QFormLayout()
        for field in calculator.fields:
            if field.choices:
                combo = ChoiceCombo(dict(field.choices), field.choices[int(field.default)][1])
                combo.picked.connect(lambda _v: self.calculate())
                widget: QLineEdit | ChoiceCombo = combo
            else:
                edit = QLineEdit(field.default)
                edit.textChanged.connect(lambda _t: self.calculate())
                widget = edit
            widget.setToolTip(
                field.tip or f"Prefixes such as k, m, u and n are understood{' ' if field.unit else ''}".strip()
            )
            widget.setAccessibleName(field.label)
            widget.setMaximumWidth(220)
            self.inputs[field.key] = widget
            unit = _SHOWN.get(field.unit, field.unit)
            form.addRow(f"{field.label} ({unit})" if unit else field.label, widget)
        self.problem = QLabel(wordWrap=True)
        self.problem.setProperty("role", "error")
        self.table = make_table(["Result", "Value"], 1)
        self.table.setObjectName(calculator.key)
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        self.table.setWordWrap(True)
        self.bar = QHBoxLayout()
        copy = QPushButton("Copy results")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(self.text()))
        self.bar.addWidget(copy)
        self.bar.addStretch(1)
        notes = "\n".join(f"• {t}" for t in calculator.assumptions)
        formula = QLabel(f"{calculator.formula}\n\n{notes}", wordWrap=True)
        formula.setProperty("role", "muted")
        formula.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        inner = QWidget()
        layout = QVBoxLayout(inner)
        layout.addWidget(title)
        layout.addWidget(about)
        layout.addLayout(form)
        layout.addWidget(self.problem)
        layout.addWidget(self.table)
        layout.addLayout(self.bar)
        layout.addWidget(formula)
        layout.addStretch(1)
        area = QScrollArea(widgetResizable=True)
        area.setFrameShape(QScrollArea.Shape.NoFrame)
        area.setWidget(inner)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(area)
        self.calculate()

    def add_button(self, text: str, tip: str, slot: Callable[[], None]) -> QPushButton:
        button = QPushButton(text)
        button.setToolTip(tip)
        button.clicked.connect(slot)
        self.bar.insertWidget(self.bar.count() - 1, button)
        return button

    def set_value(self, key: str, text: str) -> None:
        widget = self.inputs[key]
        assert isinstance(widget, QLineEdit)
        widget.setText(text)

    def _values(self) -> dict[str, float]:
        values = {}
        for field in self.calculator.fields:
            widget = self.inputs[field.key]
            if isinstance(widget, ChoiceCombo):
                values[field.key] = float(widget.value)  # type: ignore[arg-type]
                continue
            wrong = True
            try:
                if field.unit in _SCALE:
                    value = float(widget.text().replace(",", ".")) * _SCALE[field.unit]
                elif field.unit in ("K", "K/W"):
                    value = float(widget.text().replace(",", "."))
                else:
                    value = parse_quantity(widget.text(), field.unit)
                wrong = False
            except ValueError as exc:
                raise InputError(f"{field.label}: type a number such as {field.default}") from exc
            finally:
                widget.setProperty("invalid", wrong)
                widget.style().unpolish(widget)
                widget.style().polish(widget)
            values[field.key] = value
        return values

    def calculate(self) -> None:
        try:
            self.rows, problem = self.calculator.run(self._values()), ""
        except InputError as exc:
            self.rows, problem = [], str(exc)
        self.problem.setText(problem)
        self.problem.setVisible(bool(problem))
        table = self.table
        table.setRowCount(len(self.rows))
        for number, row in enumerate(self.rows):
            for column, text in enumerate((row.label, row.text)):
                item = QTableWidgetItem(f"⚠ {text}" if row.warning and column else text)
                font = item.font()
                font.setBold(row.main)
                item.setFont(font)
                table.setItem(number, column, item)
        self._fit()

    def _fit(self) -> None:
        """The table is as high as its rows, so that only the page scrolls."""
        self.table.resizeRowsToContents()
        height = self.table.horizontalHeader().sizeHint().height() + 4
        self.table.setFixedHeight(height + sum(self.table.rowHeight(r) for r in range(self.table.rowCount())))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def text(self) -> str:
        lines = [self.calculator.title]
        for field in self.calculator.fields:
            widget = self.inputs[field.key]
            value = (
                widget.currentText()
                if isinstance(widget, ChoiceCombo)
                else f"{widget.text()} {_SHOWN.get(field.unit, field.unit)}"
            )
            lines.append(f"{field.label}: {value.strip()}")
        return "\n".join([*lines, "", *(f"{r.label}: {r.text}" for r in self.rows)])

    def main(self) -> float | None:
        return next((r.value for r in self.rows if r.main), None)


class SupplyTable(QWidget):
    """Which capacitors serve the supply pins of the open design."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__()
        self.window_ = window
        title = QLabel("Supply pins of this project")
        title.setProperty("role", "heading")
        about = QLabel(
            "Every supply pin of a part with three or more pins, with the capacitors between its supply and ground. "
            "Distances are measured on the PCB. What a circuit really needs is in its datasheet.",
            wordWrap=True,
        )
        about.setProperty("role", "muted")
        self.table = make_table(["Pin", "Supply", "Capacitors", "What stands out"], 3)
        self.table.setObjectName("Supply pins")
        self.table.setWordWrap(True)
        self.table.cellDoubleClicked.connect(self._show)
        self.empty = QLabel("The schematic has no supply pins yet.")
        layout = QVBoxLayout(self)
        layout.addWidget(title)
        layout.addWidget(about)
        layout.addWidget(self.empty)
        layout.addWidget(self.table, 1)
        hint = QLabel("Double-click a line to see the part in the schematic.")
        hint.setProperty("role", "muted")
        layout.addWidget(hint)

    def refresh(self) -> None:
        state = self.window_.state
        found = supply_pins(state.sheet.design, state.board)
        self.empty.setVisible(not found)
        self.table.setRowCount(len(found))
        for row, pin in enumerate(found):
            caps = [f"{r} {v}" + ("" if d is None else f", {d / 1e6:.1f} mm") for r, v, d in pin.capacitors]
            said, wrong = advice(pin)
            for column, text in enumerate(
                (f"{pin.circuit}.{pin.pin}", pin.net, "\n".join(caps) or "none", f"⚠ {said}" if wrong else said)
            ):
                item = QTableWidgetItem(text)
                item.setData(Qt.ItemDataRole.UserRole, pin.symbol)
                self.table.setItem(row, column, item)
        self.table.resizeRowsToContents()

    def _show(self, row: int, _column: int) -> None:
        key = self.table.item(row, 0).data(Qt.ItemDataRole.UserRole)
        self.window_.show_workspace("schematic", carry_selection=False)
        self.window_.state.sheet.select({key})
        self.window_.sheet.canvas.show_objects((key,))


class CalculatorsWindow(QWidget):
    def __init__(self, window: MainWindow) -> None:
        super().__init__(window, Qt.WindowType.Window)
        self.setWindowTitle("Calculators")
        self.window_ = window
        self.list = QListWidget()
        self.list.setAccessibleName("Calculators")
        self.list.setFixedWidth(190)
        self.stack = QStackedWidget()
        self.pages: dict[str, CalculatorPage] = {}
        for calculator in CALCULATORS:
            page = self.pages[calculator.key] = CalculatorPage(calculator)
            self.list.addItem(calculator.title)
            self.stack.addWidget(page)
        self.supplies = SupplyTable(window)
        self.list.addItem("Supply pins of this project")
        self.stack.addWidget(self.supplies)
        self.list.currentRowChanged.connect(self._page_chosen)
        self.pages["trace-width"].add_button(
            "Use for new traces", "Sets the trace width of the PCB tools to this result", self._use_width
        )
        self.pages["voltage-drop"].add_button(
            "Take the selected net", "Fills in length and width of the traces of the selected net", self._take_net
        )
        layout = QHBoxLayout(self)
        layout.addWidget(self.list)
        layout.addWidget(self.stack, 1)
        self.list.setCurrentRow(0)
        self.resize(820, 700)
        window.state.sheet.checked.connect(self._design_changed)
        window.state.analysisChanged.connect(self._design_changed)

    def open(self, key: str) -> None:
        keys = [c.key for c in CALCULATORS]
        self.list.setCurrentRow(keys.index(key) if key in keys else len(keys))

    def _page_chosen(self, row: int) -> None:
        self.stack.setCurrentIndex(row)
        self._design_changed()

    def showEvent(self, _event) -> None:
        self._design_changed()

    def _design_changed(self) -> None:
        if self.isVisible() and self.stack.currentWidget() is self.supplies:
            self.supplies.refresh()

    def _use_width(self) -> None:
        width = self.pages["trace-width"].main()
        if width is None:
            return
        # Rounded up to a hundredth of a millimetre, so that it is never too narrow.
        value = -(-round(width * 1e9) // 10_000) * 10_000
        value = max(value, mm(0.1))
        if value > mm(20):
            self.window_.show_message("This is wider than a trace should be. Use a copper zone instead", True)
            return
        self.window_.state.set_option(trace_width=value)
        self.window_.show_message(f"New traces are {value / 1e6:g} mm wide", False)

    def _take_net(self) -> None:
        state = self.window_.state
        nets = {o.net for o in state.selected_copper() if o.net} or ({state.active_net} if state.active_net else set())
        traces = [t for t in state.board.traces if t.net in nets]
        if not traces:
            self.window_.show_message("Select a trace on the PCB first", True)
            return
        length = sum(((t.end[0] - t.start[0]) ** 2 + (t.end[1] - t.start[1]) ** 2) ** 0.5 for t in traces)
        page = self.pages["voltage-drop"]
        page.set_value("length", f"{length / 1e6:.4g}")
        page.set_value("width", f"{min(t.width for t in traces) / 1e6:.4g}")
        names = " and ".join(sorted(state.board.net_name(n) for n in nets))
        self.window_.show_message(f"Took all traces of {names} as one line, with their smallest width", False)
