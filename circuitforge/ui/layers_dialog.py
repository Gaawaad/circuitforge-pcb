"""How many copper layers a board has, their order and their names."""

from __future__ import annotations

from collections import Counter

from PySide6.QtCore import QSignalBlocker, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.model import INNER_LAYERS, SIDES, Layer
from .sheet_dialogs import make_table
from .state import AppState
from .widgets import ChoiceCombo, plural

NAME = 1  # the column that can be edited


class CopperLayersDialog(QDialog):
    """Only describes the change: ``layers()`` is what ``ops.set_layers`` takes."""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Copper layers")
        self.board = state.board
        inner = self.board.layers[1:-1]
        #: The inner layers from top to bottom: where each one is now, and its name.
        self.inner: list[tuple[Layer | None, str]] = list(zip(inner, self.board.stack.inner, strict=True))
        # Boards are made with an even number of layers. An imported one can still have an odd number.
        counts = sorted({*range(2, len(Layer) + 1, 2), len(self.board.layers)})
        self.count = ChoiceCombo({plural(n, "layer"): n for n in counts}, len(self.board.layers))
        self.count.setAccessibleName("Number of copper layers")
        self.count.picked.connect(self.set_count)
        self.table = make_table(["Layer", "Name", "Copper on it"], 2)
        self.table.horizontalHeader().setMinimumSectionSize(130)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.SelectedClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
        )
        self.table.itemChanged.connect(self._named)
        self.table.itemSelectionChanged.connect(self._offer_moves)
        self.up, self.down = QPushButton("Move up"), QPushButton("Move down")
        self.up.clicked.connect(lambda: self.move_layer(-1))
        self.down.clicked.connect(lambda: self.move_layer(1))
        self.warning = QLabel(wordWrap=True)
        self.warning.setProperty("role", "error")
        note = QLabel(
            "Give inner layers a name such as GND by double-clicking. Copper moves with its layer. To make a plane, "
            "work on the layer and use Board > Cover the board with a copper zone. Vias go through all layers.",
            wordWrap=True,
        )
        note.setProperty("role", "muted")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        top = QHBoxLayout()
        top.addWidget(QLabel("Copper"))
        top.addWidget(self.count)
        top.addStretch()
        top.addWidget(self.up)
        top.addWidget(self.down)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.warning)
        layout.addWidget(note)
        layout.addWidget(buttons)
        self.resize(560, 420)
        self._show()

    def layers(self) -> list[tuple[Layer | None, str]]:
        return list(self.inner)

    def _contents(self, layer: Layer | None) -> str:
        board = self.board
        traces = sum(t.layer is layer for t in board.traces)
        zones = Counter(board.net_name(z.net) if z.net else "no net" for z in board.zones if z.layer is layer)
        found = [plural(traces, "trace")] if traces else []
        if zones:
            found.append(f"{plural(zones.total(), 'zone')} ({', '.join(zones)})")
        return ", ".join(found) or "Empty"

    def set_count(self, count: object) -> None:
        """Add empty layers above the bottom, or take layers away: empty ones first, then the lowest."""
        assert isinstance(count, int)
        wanted = count - len(SIDES)
        while len(self.inner) < wanted:
            self.inner.append((None, ""))
        while len(self.inner) > wanted:
            empty = [i for i, (layer, _) in enumerate(self.inner) if self._contents(layer) == "Empty"]
            del self.inner[empty[-1] if empty else -1]
        self._show()

    def move_layer(self, by: int) -> None:
        row = self.table.currentRow() - 1
        if 0 <= row < len(self.inner) and 0 <= row + by < len(self.inner):
            self.inner[row], self.inner[row + by] = self.inner[row + by], self.inner[row]
            self._show()
            self.table.selectRow(row + by + 1)

    def _named(self, item: QTableWidgetItem) -> None:
        row = item.row() - 1
        if item.column() == NAME and 0 <= row < len(self.inner):
            self.inner[row] = (self.inner[row][0], item.text().strip())

    def _offer_moves(self) -> None:
        row = self.table.currentRow() - 1
        self.up.setEnabled(0 < row < len(self.inner))
        self.down.setEnabled(0 <= row < len(self.inner) - 1)

    def _show(self) -> None:
        rows = [
            (Layer.TOP.label, None, Layer.TOP),
            *((INNER_LAYERS[i].label, name, layer) for i, (layer, name) in enumerate(self.inner)),
            (Layer.BOTTOM.label, None, Layer.BOTTOM),
        ]
        fixed = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(rows))
            for row, (label, name, layer) in enumerate(rows):
                for column, text in enumerate((label, name or "", self._contents(layer))):
                    item = QTableWidgetItem(text)
                    editable = column == NAME and name is not None
                    item.setFlags(fixed | Qt.ItemFlag.ItemIsEditable if editable else fixed)
                    self.table.setItem(row, column, item)
        self._offer_moves()
        kept = {layer for layer, _ in self.inner}
        lost = [
            f"{self.board.layer_name(layer)}: {self._contents(layer)}"
            for layer in self.board.layers[1:-1]
            if layer not in kept and self._contents(layer) != "Empty"
        ]
        self.warning.setText(f"This deletes the copper of {'; '.join(lost)}." if lost else "")
        self.warning.setVisible(bool(lost))
