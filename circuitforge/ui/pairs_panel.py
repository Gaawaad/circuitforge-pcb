"""The panel for differential pairs, and the window with the settings of one."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from itertools import chain

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import rule_ops
from ..core.impedance import differential, width_for
from ..core.model import Board, Layer, Net
from ..core.pairs import IMPEDANCE_TOLERANCE, PairStatus, expected, likely_pairs, pair_status
from ..core.rules import RULES_ID, DiffPair
from ..core.units import mm
from .lengths_panel import selected_nets
from .state import AppState
from .widgets import ChoiceCombo, plural

ID_ROLE = Qt.ItemDataRole.UserRole
#: Impedances that common connections ask for.
USUAL = {"Not fixed": None, "USB: 90 Ω": 90.0, "Ethernet, HDMI, LVDS: 100 Ω": 100.0, "CAN, RS-485: 120 Ω": 120.0}


class PairDialog(QDialog):
    """The nets of a pair, and how its traces are drawn."""

    def __init__(self, state: AppState, parent: QWidget, pair: DiffPair) -> None:
        super().__init__(parent)
        self.state, self.pair = state, pair
        board = state.board
        known = board.rules.pair(pair.id) is not None
        self.setWindowTitle("Differential pair" if known else "New differential pair")
        self.name = QLineEdit(pair.name)
        self.nets = [self._net_list(net, label) for net, label in zip(pair.nets, ("Positive", "Negative"), strict=True)]
        self.impedance = QComboBox(editable=True)
        self.impedance.setAccessibleName("Impedance")
        self.impedance.addItems([*USUAL])
        text = next((k for k, v in USUAL.items() if v == pair.impedance), f"{pair.impedance or 0:g} Ω")
        self.impedance.setEditText(text)
        self.impedance.setToolTip("What the datasheet or the standard of the connection asks for, in ohms")
        layers = {board.layer_name(x): x for x in board.layers}
        self.layer = ChoiceCombo(layers, state.active_layer)
        self.layer.setAccessibleName("Layer for the calculation")
        self.layer.setToolTip("The impedance depends on the layer that the pair is routed on")
        self.fields: dict[str, QLineEdit] = {}
        for key, label, tip in (
            ("width", "Trace width", "Width of both traces"),
            ("gap", "Gap", "Free space between the two traces"),
            ("tolerance", "Length tolerance", "How much longer one of them may be"),
            ("apart", "May be apart for", "How much of the way the traces may be wider apart, as at the pads"),
        ):
            edit = self.fields[key] = QLineEdit(state.fmt(getattr(pair, key)))
            edit.setToolTip(tip)
            edit.setAccessibleName(label)
        self.work_out = QPushButton("Work out width")
        self.work_out.setToolTip("Find the width that gives this impedance with this gap on this layer")
        self.work_out.clicked.connect(self.find_width)
        self.result = QLabel(wordWrap=True)
        self.result.setProperty("role", "muted")
        self.problem = QLabel(wordWrap=True)
        self.problem.setProperty("role", "error")
        self.problem.hide()
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)

        form = QFormLayout()
        form.addRow("Name", self.name)
        form.addRow("Positive net", self.nets[0])
        form.addRow("Negative net", self.nets[1])
        form.addRow("Impedance", self.impedance)
        form.addRow("Layer", self.layer)
        form.addRow("Gap", self.fields["gap"])
        width = QHBoxLayout()
        width.addWidget(self.fields["width"])
        width.addWidget(self.work_out)
        form.addRow("Trace width", width)
        form.addRow("", self.result)
        form.addRow("Length tolerance", self.fields["tolerance"])
        form.addRow("May be apart for", self.fields["apart"])
        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.problem)
        layout.addWidget(self.buttons)
        for edit in (self.fields["width"], self.fields["gap"]):
            edit.textChanged.connect(lambda _t: self._calculate())
        self.impedance.editTextChanged.connect(lambda _t: self._calculate())
        self.layer.picked.connect(lambda _v: self._calculate())
        self.resize(430, 380)
        self._calculate()

    def _net_list(self, chosen: str, label: str) -> QComboBox:
        combo = QComboBox()
        combo.setAccessibleName(f"{label} net")
        for net in self.state.board.nets:
            combo.addItem(net.name, net.id)
        combo.setCurrentIndex(combo.findData(chosen))
        return combo

    def _length(self, key: str) -> int:
        text, old = self.fields[key].text().strip(), getattr(self.pair, key)
        if text == self.state.fmt(old):
            return old  # keep exact values that the display rounds
        value = self.state.parse(text)
        if value < (0 if key in ("tolerance", "apart") else 1000):
            raise ValueError(f"{self.fields[key].accessibleName()}: {text} is too small")
        return value

    def _ohms(self) -> float | None:
        text = self.impedance.currentText().strip()
        if text in USUAL:
            return USUAL[text]
        text = text.casefold().replace("ω", "").replace("ohms", "").replace("ohm", "").strip().replace(",", ".")
        try:
            value = float(text) if text else 0.0
        except ValueError as exc:
            raise ValueError("Impedance: type a number such as 90") from exc
        return value or None

    def _calculate(self) -> None:
        """Say what impedance these values give."""
        board, layer = self.state.board, self.layer.value
        assert isinstance(layer, Layer)
        try:
            width, gap, wanted = self._length("width"), self._length("gap"), self._ohms()
        except ValueError as exc:
            self.result.setText(str(exc))
            self.work_out.setEnabled(False)
            return
        self.work_out.setEnabled(wanted is not None)
        where, real = expected(board, layer)
        ohms = differential(width, gap, where)
        text = f"About {ohms:.0f} Ω on {board.layer_name(layer).lower()}"
        if wanted:
            off = ohms / wanted - 1
            text += ", as wanted" if abs(off) <= IMPEDANCE_TOLERANCE else f", which is {abs(off):.0%} too "
            text += "" if abs(off) <= IMPEDANCE_TOLERANCE else "high" if off > 0 else "low"
        text += f". The plane is {self.state.fmt(round(where.height, -4))} away."
        if not real:
            text += " This needs a copper zone, usually ground, on the next layer, which the board does not have yet."
        self.result.setText(text)

    def find_width(self) -> None:
        layer, limits = self.layer.value, self.state.board.rules.limits
        assert isinstance(layer, Layer)
        try:
            gap, wanted = self._length("gap"), self._ohms()
        except ValueError:
            return
        if not wanted:
            return
        where, _ = expected(self.state.board, layer)
        least = limits.trace_width
        width = width_for(wanted, gap, where, least, max(mm(5), 2 * least))
        if width is None:
            thin = differential(least, gap, where) < wanted
            self.problem.setText(
                f"The traces would have to be narrower than {self.state.fmt(least)}. Use a larger gap, or a layer "
                "that is farther from its plane."
                if thin
                else "The traces would be wider than 5 mm. Use a smaller gap, or a layer that is closer to its plane."
            )
            self.problem.show()
            return
        self.problem.hide()
        self.fields["width"].setText(self.state.fmt(max(least, round(width, -4))))

    def accept(self) -> None:
        try:
            changed = replace(
                self.pair,
                name=self.name.text().strip(),
                positive=self.nets[0].currentData() or "",
                negative=self.nets[1].currentData() or "",
                impedance=self._ohms(),
                **{key: self._length(key) for key in self.fields},
            )
            rule_ops.change_pair(self.state.board, changed)  # tells what is wrong
        except ValueError as exc:
            self.problem.setText(str(exc))
            self.problem.show()
            return
        self.pair = changed
        super().accept()


class PairsPanel(QWidget):
    matchRequested = Signal(str)  # name of a pair
    routeRequested = Signal(str)  # id of a pair
    showRequested = Signal(str)  # id of a net

    def __init__(self, state: AppState) -> None:
        super().__init__()
        self.state = state
        self.status: dict[str, PairStatus] = {}
        self.tree = QTreeWidget()
        self.tree.setAccessibleName("Differential pairs")
        self.tree.setHeaderLabels(["Pair", "Length", "Ω"])
        self.tree.setIndentation(12)
        self.tree.setMinimumHeight(96)  # a pair with both nets
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column in (1, 2):
            header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self.hint = QLabel(
            "Fast signals such as USB, Ethernet and HDMI use two nets that run side by side. Find looks for "
            "nets with names such as USB_D+ and USB_D-.",
            wordWrap=True,
        )
        self.hint.setProperty("role", "muted")

        def button(text: str, tip: str, action) -> QPushButton:
            made = QPushButton(text)
            made.setToolTip(tip)
            made.setMinimumWidth(40)
            made.clicked.connect(action)
            return made

        self.find_button = button("Find", "Make pairs of nets whose names belong together", self.find)
        self.new_button = button("New…", "Starts with the nets of the selected traces", lambda: self.new_pair())
        self.route_button = button("Route", "Draw both traces together (D)", self._route)
        self.edit_button = button("Edit…", "Nets, width, gap and impedance", self.edit_pair)
        self.match_button = button("Match…", "Add waves to the shorter trace until both are equally long", self._match)
        self.delete_button = button("Delete", "The nets and their traces stay", self.delete_pair)
        buttons = QGridLayout()
        rows = (
            (self.find_button, self.new_button, self.edit_button),
            (self.route_button, self.match_button, self.delete_button),
        )
        for k, made in enumerate(chain.from_iterable(rows)):
            buttons.addWidget(made, k // 3, k % 3)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(self.hint)
        layout.addWidget(self.tree, 1)
        layout.addLayout(buttons)
        self.tree.currentItemChanged.connect(lambda *_: self._picked())
        self.tree.itemDoubleClicked.connect(self._double_clicked)
        state.boardChanged.connect(self.rebuild)
        state.analysisChanged.connect(self.rebuild)
        state.optionsChanged.connect(self.rebuild)
        self._shown: object = None  # what the list was made from
        self._board: object = None
        self._conn: object = None
        self.rebuild()

    # -- content ----------------------------------------------------------

    def rebuild(self) -> None:
        board, fmt = self.state.board, self.state.fmt
        pairs = board.rules.pairs
        now = (board.revision, self.state.units)
        same = self._shown == now and self._board is board and self._conn is self.state.conn
        if same or (not pairs and not self.tree.topLevelItemCount()):
            self._enable()
            return
        self._shown, self._board, self._conn = now, board, self.state.conn
        current = self._current_key()
        with QSignalBlocker(self.tree):
            closed = {
                i.data(0, ID_ROLE)
                for k in range(self.tree.topLevelItemCount())
                if (i := self.tree.topLevelItem(k)) and not i.isExpanded()
            }
            self.tree.clear()
            self.status = {p.id: self._look_at(p) for p in pairs}
            chosen: QTreeWidgetItem | None = None
            for pair in pairs:
                status = self.status[pair.id]
                top = QTreeWidgetItem(self.tree, [pair.name, self._length_text(status), self._impedance_text(status)])
                top.setToolTip(0, f"{fmt(pair.width)} wide, {fmt(pair.gap)} apart")
                top.setToolTip(1, "How much longer one of them is, or ✓ when that is within the tolerance")
                top.setToolTip(2, self._runs_text(status))
                top.setData(0, ID_ROLE, pair.id)
                top.setExpanded(pair.id not in closed)
                chosen = top if pair.id == current or chosen is None else chosen
                for key, route in zip(pair.nets, status.routes, strict=True):
                    known = isinstance(board.objects.get(key), Net)
                    length = fmt(round(route.length, -4)) if route else "not routed" if known else ""
                    item = QTreeWidgetItem(top, [board.net_name(key) if known else "net is missing", length, ""])
                    item.setData(0, ID_ROLE, key)
                    chosen = item if key == current else chosen
            if chosen:
                self.tree.setCurrentItem(chosen)
        self.hint.setVisible(not pairs)
        self._enable()

    def _look_at(self, pair: DiffPair) -> PairStatus:
        try:
            return pair_status(self.state.board, pair, self.state.conn)
        except KeyError:  # traces went just now, and the analysis without them comes in a moment
            return PairStatus(pair, (None, None))

    def _length_text(self, status: PairStatus) -> str:
        if status.difference is None:
            return ""
        return "✓" if status.equal else f"Δ {self.state.fmt(round(abs(status.difference), -4))}"

    @staticmethod
    def _impedance_text(status: PairStatus) -> str:
        wanted = f"{status.pair.impedance:g}" if status.pair.impedance else ""
        run = status.main
        if run is None:
            return wanted
        if run.impedance is None:
            return "no plane"
        return f"{run.impedance:.0f} of {wanted}" if wanted else f"{run.impedance:.0f}"

    def _runs_text(self, status: PairStatus) -> str:
        fmt, board = self.state.fmt, self.state.board
        return "\n".join(
            f"{board.layer_name(r.layer)}: {fmt(round(r.length, -4))} side by side, {fmt(r.width)} wide, "
            f"{fmt(r.gap)} apart, " + (f"{r.impedance:.0f} Ω" if r.impedance else "no copper plane below or above")
            for r in status.runs
        )

    def _current_key(self) -> str | None:
        item = self.tree.currentItem()
        return item.data(0, ID_ROLE) if item else None

    def current(self) -> DiffPair | None:
        """The pair that is selected, or the one of the selected net."""
        item = self.tree.currentItem()
        if item and item.parent():
            item = item.parent()
        return self.state.board.rules.pair(item.data(0, ID_ROLE)) if item else None

    def _enable(self) -> None:
        pair = self.current()
        for button in (self.route_button, self.edit_button, self.delete_button):
            button.setEnabled(pair is not None)
        status = self.status.get(pair.id) if pair else None
        self.match_button.setEnabled(bool(status and status.routed and not status.equal))

    def _picked(self) -> None:
        self._enable()
        item = self.tree.currentItem()
        self.state.set_highlight(self._current_key() if item and item.parent() else None)

    def _double_clicked(self, item: QTreeWidgetItem) -> None:
        if item.parent():
            self.showRequested.emit(item.data(0, ID_ROLE))
        else:
            self.edit_pair()

    def select(self, key: str) -> None:
        for k in range(self.tree.topLevelItemCount()):
            if (item := self.tree.topLevelItem(k)) and item.data(0, ID_ROLE) == key:
                self.tree.setCurrentItem(item)

    # -- changes ----------------------------------------------------------

    def find(self) -> None:
        board = self.state.board
        found = likely_pairs(board)
        if not found:
            self.state.message.emit("No more nets have names that belong together, such as USB_D+ and USB_D-", False)
            return
        copy, keys = Board(dict(board.objects)), []
        for name, positive, negative in found:
            key, changes = rule_ops.add_pair(copy, positive, negative, name)
            copy.apply(changes)
            keys.append(key)
        if self.state.run("Find differential pairs", {RULES_ID: copy.rules}):
            self.select(keys[0])
            names = ", ".join(name for name, _, _ in found[:6])
            self.state.message.emit(f"Found {plural(len(found), 'pair')}: {names}. Edit sets the impedance", False)

    def new_pair(self, nets: Sequence[str] | None = None) -> None:
        board = self.state.board
        chosen = list(nets or selected_nets(self.state))[:2]
        if len(board.nets) < 2:
            self.state.message.emit("A pair needs two nets", True)
            return
        likely = next((p for p in likely_pairs(board) if not chosen or set(chosen) <= {p[1], p[2]}), None)
        name = ""
        if likely:
            name, *chosen = likely
        free = [n.id for n in board.nets if n.id not in chosen and not board.rules.pair_of(n.id)]
        chosen = (chosen + free + [n.id for n in board.nets if n.id not in chosen])[:2]
        taken = {p.name.casefold() for p in board.rules.pairs}
        name = name if name and name.casefold() not in taken else ""
        name = name or next(f"Pair {k}" for k in range(1, len(taken) + 2) if f"pair {k}" not in taken)
        limits = board.rules.limits
        plain = DiffPair("", name, *chosen)
        pair = replace(plain, width=max(plain.width, limits.trace_width), gap=max(plain.gap, limits.clearance))
        self._ask(pair, "New differential pair")

    def edit_pair(self) -> None:
        if pair := self.current():
            self._ask(pair, "Change differential pair")

    def _ask(self, pair: DiffPair, label: str) -> None:
        dialog = PairDialog(self.state, self, pair)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        changed = dialog.pair
        dialog.deleteLater()
        if not accepted:
            return
        if not changed.id:
            changed = replace(changed, id=rule_ops.new_id("pair"))
        if self.state.run(label, lambda: rule_ops.change_pair(self.state.board, changed)):
            self.select(changed.id)

    def delete_pair(self) -> None:
        if pair := self.current():
            self.state.run(f"Delete pair {pair.name}", lambda: rule_ops.delete_pair(self.state.board, pair.id))

    def _match(self) -> None:
        if pair := self.current():
            self.matchRequested.emit(pair.name)

    def _route(self) -> None:
        if pair := self.current():
            self.routeRequested.emit(pair.id)


__all__ = ["PairDialog", "PairsPanel"]
