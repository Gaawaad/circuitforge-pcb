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

from ..core.model import INNER_LAYERS, SIDES, Gap, Layer, usual_gaps
from .sheet_dialogs import make_table
from .state import AppState
from .widgets import ChoiceCombo, plural

NAME, DISTANCE, MATERIAL = 1, 3, 4  # the columns that can be edited


class CopperLayersDialog(QDialog):
    """Only describes the change: ``layers()`` is what ``ops.set_layers`` takes."""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Copper layers")
        self.board, self.state = state.board, state
        inner = self.board.layers[1:-1]
        #: The inner layers from top to bottom: where each one is now, and its name.
        self.inner: list[tuple[Layer | None, str]] = list(zip(inner, self.board.stack.inner, strict=True))
        #: What is below each layer but the last. Empty for what is usual.
        self.own: list[Gap] = list(self.board.stack.gaps)
        # Boards are made with an even number of layers. An imported one can still have an odd number.
        counts = sorted({*range(2, len(Layer) + 1, 2), len(self.board.layers)})
        self.count = ChoiceCombo({plural(n, "layer"): n for n in counts}, len(self.board.layers))
        self.count.setAccessibleName("Number of copper layers")
        self.count.picked.connect(self.set_count)
        self.table = make_table(["Layer", "Name", "Copper on it", "To next layer", "εr"], 2)
        self.table.horizontalHeader().setMinimumSectionSize(60)
        self.table.horizontalHeaderItem(DISTANCE).setToolTip("Thickness of the material below this layer")
        self.table.horizontalHeaderItem(MATERIAL).setToolTip(
            "Dielectric constant of the material below this layer, about 4 to 4.6 for FR-4"
        )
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
        self.sum = QLabel(wordWrap=True)
        self.sum.setProperty("role", "muted")
        self.usual = QPushButton("Usual distances")
        self.usual.setToolTip("Forget the distances that were typed, and go by the thickness of the board")
        self.usual.clicked.connect(self.forget_gaps)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        top = QHBoxLayout()
        top.addWidget(QLabel("Copper"))
        top.addWidget(self.count)
        top.addStretch()
        top.addWidget(self.usual)
        top.addWidget(self.up)
        top.addWidget(self.down)
        layout = QVBoxLayout(self)
        layout.addLayout(top)
        layout.addWidget(self.table, 1)
        layout.addWidget(self.warning)
        layout.addWidget(self.sum)
        layout.addWidget(note)
        layout.addWidget(buttons)
        self.resize(680, 460)
        self._show()

    def layers(self) -> list[tuple[Layer | None, str]]:
        return list(self.inner)

    def gaps(self) -> tuple[Gap, ...]:
        """Own distances between the layers, or () for what is usual."""
        return tuple(self.own)

    def forget_gaps(self) -> None:
        self.own = []
        self._show()

    def _shown_gaps(self) -> tuple[Gap, ...]:
        return tuple(self.own) or usual_gaps(self.board.output.thickness, len(self.inner) + 2)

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
        if wanted != len(self.inner):
            self.own = []  # another number of layers has other distances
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
        elif item.column() in (DISTANCE, MATERIAL):
            self._measured(item.row(), item.column(), item.text().strip())

    def _measured(self, row: int, column: int, text: str) -> None:
        gaps = list(self._shown_gaps())
        old, new = gaps[row], None
        try:
            if column == DISTANCE:
                new = old if text == self.state.fmt(old.height) else Gap(self.state.parse(text), old.er)
            else:
                new = old if text == f"{old.er:g}" else Gap(old.height, float(text.replace(",", ".")))
        except ValueError:
            pass
        if new and new != old and new.height >= 1000 and 1 <= new.er <= 20:
            gaps[row] = new
            self.own = gaps
        self._show()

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
        gaps = self._shown_gaps()
        fixed = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        with QSignalBlocker(self.table):
            self.table.setRowCount(len(rows))
            for row, (label, name, layer) in enumerate(rows):
                gap = gaps[row] if row < len(gaps) else None
                between = (self.state.fmt(gap.height), f"{gap.er:g}") if gap else ("", "")
                for column, text in enumerate((label, name or "", self._contents(layer), *between)):
                    item = QTableWidgetItem(text)
                    editable = (column == NAME and name is not None) or (column in (DISTANCE, MATERIAL) and gap)
                    item.setFlags(fixed | Qt.ItemFlag.ItemIsEditable if editable else fixed)
                    self.table.setItem(row, column, item)
        self._offer_moves()
        self._add_up(gaps)
        kept = {layer for layer, _ in self.inner}
        lost = [
            f"{self.board.layer_name(layer)}: {self._contents(layer)}"
            for layer in self.board.layers[1:-1]
            if layer not in kept and self._contents(layer) != "Empty"
        ]
        self.warning.setText(f"This deletes the copper of {'; '.join(lost)}." if lost else "")
        self.warning.setVisible(bool(lost))

    def _add_up(self, gaps: tuple[Gap, ...]) -> None:
        fmt, board = self.state.fmt, self.board.output.thickness
        total = sum(g.height for g in gaps)
        self.usual.setEnabled(bool(self.own))
        if not self.own:
            text = f"Usual distances for a board of {fmt(board)}. They decide the impedance of traces, "
            text += "so type those of your manufacturer if that matters."
        elif abs(total - board) > board / 10:
            text = f"The distances add up to {fmt(total)}, but the board is {fmt(board)} thick (File > Export)."
        else:
            text = f"Own distances, {fmt(total)} in all."
        self.sum.setText(text)
