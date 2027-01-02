"""Shows recommended placements, sizes, shapes and layers of the board side by side, and what speaks for each.

The work itself is done by :class:`PlacementSearch`, which goes on while this window is closed.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from html import escape

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, QSize, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QIcon, QPainter, QPen
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QProgressBar,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.layering import INNER, WHY, LayerPlan
from ..core.model import Board, Changes, Component, natural_key
from ..core.noise import Noise, nets_named
from ..core.placements import Kind, Placement
from ..core.ports import Port, Role, Side, find_ports
from ..core.schematic import Schematic
from ..core.symbols import is_ground
from ..core.units import Unit
from ..core.widths import is_supply, usual_width
from ..core.wishes import Goal, Heat, width_for
from .ai_dialogs import BoardPicture
from .placement_search import PlacementSearch
from .render import View
from .state import AppState
from .theme import Palette
from .widgets import ChoiceCombo, plural

#: How each kind of port is marked on the pictures. The word is always there, so the colour is only a help.
TAGS = {
    Role.POWER: ("POWER", "#e5484d"),
    Role.INPUT: ("IN", "#3b9eff"),
    Role.OUTPUT: ("OUT", "#f5a524"),
    Role.BOTH: ("IN/OUT", "#a78bfa"),
    Role.CONTROL: ("CONTROL", "#46a758"),
}
THUMB = QSize(138, 100)
ALL, HERE, OTHER = "Everything", "For my board as it is", "Other sizes and shapes"
GOALS = {
    Goal.BALANCED: "Everything counts a little.",
    Goal.SMALL: "The size of the board counts most.",
    Goal.CHEAP: "A small board with few layers and vias. The price itself depends on the maker.",
    Goal.SOLDER: "More room around every part for a soldering iron.",
    Goal.SIGNALS: "Short traces, close capacitors, inputs far from outputs, and whole ground beside the signals.",
}


class PlacementPicture(BoardPicture):
    """A board with its inputs, outputs and supplies marked."""

    def __init__(self, palette: Palette, board: Board, title: str, small: bool = False) -> None:
        self.ports: Sequence[Port] = ()
        self.lines: Sequence[tuple] = ()
        self.small = small
        super().__init__(palette, board, (), title)

    def show_placement(self, one: Placement, ports: Sequence[Port], title: str, board: Board | None = None) -> None:
        """``board`` is another version of it, with other layers."""
        self.ports, self.title = ports, title
        self.lines = one.measures.open if board is None else ()
        self.set_board(board or one.board, ())

    def draw_notes(self, p: QPainter, view: View) -> None:
        line = QColor(self.palette_.theme.muted)
        line.setAlpha(150)
        p.setPen(QPen(line, 0.8))
        for a, b in self.lines:
            p.drawLine(view.to_screen(a), view.to_screen(b))
        font = QFont(p.font())
        font.setPixelSize(11)
        font.setBold(True)
        p.setFont(font)
        for port in self.ports:
            comp = self.board.objects.get(port.key)
            if port.role not in TAGS or not isinstance(comp, Component) or not (at := self.board.object_bbox(comp)):
                continue
            word, name = TAGS[port.role]
            color = QColor(name)
            box = QRectF(view.to_screen((at[0], at[3])), view.to_screen((at[2], at[1]))).adjusted(-2, -2, 2, 2)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(color, 1.5 if self.small else 2))
            p.drawRoundedRect(box, 3, 3)
            if self.small:  # no room for words
                color.setAlpha(190)
                p.fillRect(box, color)
                continue
            metrics = QFontMetricsF(font)
            tag = QRectF(QPointF(), metrics.size(0, word)).adjusted(-4, -1, 4, 1)
            tag.moveCenter(box.center())
            tag.moveLeft(max(2.0, min(tag.left(), self.width() - tag.width() - 2)))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(color)
            p.drawRoundedRect(tag, 3, 3)
            p.setPen(QColor("#101418"))
            p.drawText(tag, Qt.AlignmentFlag.AlignCenter, word)
        p.setFont(QFont())


def _plain_table(rows: int, titles: list[str]) -> QTableWidget:
    table = QTableWidget(rows, len(titles))
    table.setHorizontalHeaderLabels(titles)
    table.verticalHeader().hide()
    table.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    header = table.horizontalHeader()
    header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
    for column in range(1, len(titles)):
        header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
    return table


def _hint(text: str) -> QLabel:
    label = QLabel(text, wordWrap=True)
    label.setProperty("role", "muted")
    return label


class PlacementsDialog(QDialog):
    """Asks what matters, suggests placements for that, and lets the user pick one."""

    def __init__(
        self, state: AppState, colors: Palette, search: PlacementSearch, parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Recommended placements")
        self.state, self.colors, self.search = state, colors, search
        search.recall()
        self.board = state.board.snapshot()
        found = find_ports(self.board, Schematic(dict(state.sheet.design.objects)))
        self.ports = [search.choices.corrected(p) for p in found]
        self._edits = False  # whether the choices differ from those that the results are made for
        self._picked: str | None = None  # once the user has chosen one, new results do not change that
        self._shown: list[Placement] = []
        self._icons: dict[int, tuple[Board, QIcon]] = {}

        self.tabs = QTabWidget()
        self.tabs.addTab(self._goal_page(), "Goal")
        self.tabs.addTab(self._port_page(), "Connectors")
        self.tabs.addTab(self._load_page(), "Heat, current")
        self.tabs.addTab(self._signal_page(), "Signals")
        self.tabs.addTab(self._lock_page(), "Keep")
        self.again = QPushButton("Suggest again")
        self.again.clicked.connect(self.start)
        side = QWidget()
        left = QVBoxLayout(side)
        left.setContentsMargins(0, 0, 0, 0)
        left.addWidget(self.tabs, 1)
        left.addWidget(self.again)

        split = QSplitter(Qt.Orientation.Horizontal)
        split.addWidget(side)
        split.addWidget(self._results())
        split.setStretchFactor(1, 1)
        split.setSizes([360, 920])
        split.setChildrenCollapsible(False)
        buttons = QDialogButtonBox()
        self.apply = buttons.addButton("Use this placement", QDialogButtonBox.ButtonRole.AcceptRole)
        self.leave = buttons.addButton("Close", QDialogButtonBox.ButtonRole.RejectRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(split, 1)
        layout.addWidget(buttons)
        self.resize(1300, 860)
        search.changed.connect(self.refresh)
        self.finished.connect(lambda _r: search.changed.disconnect(self.refresh))
        if search.result is None and not search.busy:
            self.start()
        else:
            self.refresh()

    # -- what the user wants -----------------------------------------------

    def _goal_page(self) -> QWidget:
        choices, now = self.search.choices, len(self.board.layers)
        self.goal = ChoiceCombo({g.value: g for g in Goal}, choices.goal)
        self.goal.setAccessibleName("Goal")
        self.goal.picked.connect(self._set_goal)
        self.goal_hint = _hint(GOALS[choices.goal])
        counts = {"Recommend the number": None} | {plural(n, "layer"): n for n in sorted({*INNER, now})}
        self.layers = ChoiceCombo(counts, choices.layers)
        self.layers.setAccessibleName("Copper layers")
        self.layers.setToolTip("With a number, every suggestion gets this many layers, and what belongs on each")
        self.layers.picked.connect(lambda n: self._set(layers=n))
        self.sizes = QCheckBox("Suggest other sizes and shapes too")
        self.sizes.setChecked(choices.shapes)
        self.sizes.toggled.connect(lambda on: (self._set(shapes=on), self.largest.setEnabled(on)))
        self.both = QCheckBox("Try parts on both sides")
        self.both.setToolTip("Small surface-mount parts move to the bottom. You learn how much smaller the board gets")
        self.both.setChecked(choices.both)
        self.both.setEnabled(choices.shapes)
        self.both.toggled.connect(lambda on: self._set(both=on))
        self.sizes.toggled.connect(self.both.setEnabled)
        self.largest = QLineEdit(" × ".join(self.state.fmt(v) for v in choices.largest or ()))
        self.largest.setPlaceholderText(f"Any size, or for example {self._example_size()}")
        self.largest.setToolTip("Width and height that the board must not exceed, for example because of a housing")
        self.largest.setAccessibleName("Largest size")
        self.largest.setEnabled(choices.shapes)
        self.largest.editingFinished.connect(self._set_largest)
        self.route = QCheckBox("Draw the traces too")
        self.route.setChecked(self.search.route)
        self.route.setToolTip("Every suggestion is then compared by the traces that really find a way. Takes longer")
        self.route.toggled.connect(lambda on: self._set(route=on))
        page = QWidget()
        form = QFormLayout(page)
        form.addRow("What matters most", self.goal)
        form.addRow(self.goal_hint)
        form.addRow("Copper layers", self.layers)
        form.addRow(self.sizes)
        form.addRow(self.both)
        form.addRow("Not larger than", self.largest)
        form.addRow(self.route)
        return page

    def _set(self, **what: object) -> None:
        for key, value in what.items():
            if getattr(self.search.choices, key) != value:
                setattr(self.search.choices, key, value)
                self._edited()

    def _set_goal(self, goal: Goal) -> None:
        self.goal_hint.setText(GOALS[goal])
        self._set(goal=goal)

    def _example_size(self) -> str:
        return "80 × 50" if self.state.units is Unit.MM else "3000 × 2000"

    def _set_largest(self) -> None:
        text = self.largest.text().strip()
        if not text:
            self._set(largest=None)
            return
        try:
            wide, high = (self.state.parse(v) for v in text.lower().replace("×", "x").replace("*", "x").split("x"))
            if min(wide, high) <= 0:
                raise ValueError
        except ValueError:
            self.status.setText(f"Type the largest size as width × height, for example {self._example_size()}.")
            return
        self.largest.setText(f"{self.state.fmt(wide)} × {self.state.fmt(high)}")
        self._set(largest=(wide, high))

    def _port_page(self) -> QWidget:
        self.table = table = _plain_table(len(self.ports), ["Part", "What it is", "Side"])
        for row, port in enumerate(self.ports):
            item = QTableWidgetItem(f"{port.ref}  {port.text}".rstrip())
            item.setToolTip(f"{port.ref}  {port.text}\n{port.why}.")
            table.setItem(row, 0, item)
            lights = port.role is Role.LIGHTS
            roles = [Role.LIGHTS] if lights else [r for r in Role if r is not Role.LIGHTS]
            sides = (Side.STAY, Side.ANYWHERE) if lights else tuple(Side)
            what = ChoiceCombo({r.value: r for r in roles}, port.role)
            what.setToolTip(f"{port.why}.")
            what.setAccessibleName(f"What {port.ref} is")
            what.picked.connect(lambda value, n=row: self._set_port(n, role=value))
            where = ChoiceCombo({s.value: s for s in sides}, port.side)
            where.setAccessibleName(f"Side of {port.ref}")
            where.picked.connect(lambda value, n=row: self._set_port(n, side=value))
            table.setCellWidget(row, 1, what)
            table.setCellWidget(row, 2, where)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(
            _hint(
                "Correct what was not understood, or choose a side because of your housing."
                if self.ports
                else "This board has no connectors or controls, so only the other parts are placed."
            )
        )
        layout.addWidget(table, 1)
        return page

    def _set_port(self, row: int, **what: object) -> None:
        port = replace(self.ports[row], **what)  # type: ignore[arg-type]
        if port != self.ports[row]:
            self.ports[row] = port
            self.search.choices.ports[port.key] = (port.role, port.side)
            self._edited()

    def _load_page(self) -> QWidget:
        """Parts that get hot, and nets with strong currents."""
        board, choices = self.board, self.search.choices
        heat = choices.heat_of(board)
        parts = [c for c in board.components if c.pad_nets and c.ref[:1].upper() in "UQDLRT"]
        parts.sort(key=lambda c: (c.id not in heat, c.ref[:1] in "RL", natural_key(c.ref)))
        self.heat_table = _plain_table(len(parts), ["Part", "Heat"])
        for row, comp in enumerate(parts):
            self.heat_table.setItem(row, 0, QTableWidgetItem(f"{comp.ref}  {comp.value}".rstrip()))
            combo = ChoiceCombo({h.value: h for h in Heat}, heat.get(comp.id, Heat.COOL))
            combo.setAccessibleName(f"Heat of {comp.ref}")
            combo.picked.connect(lambda value, key=comp.id: self._set_heat(key, value))
            self.heat_table.setCellWidget(row, 1, combo)
        pins = [n for c in board.components for _, n in c.pad_nets]
        strong = {n for p in self.ports for k, n in self._nets_of(p) if p.role in (Role.POWER, Role.OUTPUT)}
        nets = [n for n in board.nets if pins.count(n.id) > 1 and not is_ground(n.name)]
        nets.sort(
            key=lambda n: (n.id not in choices.currents, not is_supply(n.name), n.id not in strong, natural_key(n.name))
        )
        self.current_table = _plain_table(len(nets), ["Net", "Current in A", "Least width"])
        for row, net in enumerate(nets):
            amps = choices.currents.get(net.id, 0.0)
            self.current_table.setItem(row, 0, QTableWidgetItem(net.name))
            edit = QLineEdit(f"{amps:g}" if amps else "")
            edit.setPlaceholderText("usual")
            edit.setMaximumWidth(80)
            edit.setAccessibleName(f"Current of {net.name}")
            edit.editingFinished.connect(lambda n=net.id, r=row, e=edit: self._set_current(n, r, e))
            self.current_table.setCellWidget(row, 1, edit)
            self.current_table.setItem(row, 2, QTableWidgetItem(self._width_text(net.id, amps)))
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(
            _hint(
                "Guessed from the package and type. Hot parts keep away from what heat can harm, and surface-mount ones "
                "get a copper area. Check the datasheets."
            )
        )
        layout.addWidget(self.heat_table, 1)
        layout.addWidget(_hint("Type the current where it is strong. The traces then get the width for 10 °C warming."))
        layout.addWidget(self.current_table, 1)
        return page

    def _signal_page(self) -> QWidget:
        """Parts that make noise or are disturbed by it, and nets with fast signals."""
        board, choices = self.board, self.search.choices
        noise, fast = choices.noise_of(board), choices.fast_of(board, self.ports)
        parts = [c for c in board.components if c.pad_nets]
        parts.sort(key=lambda c: (c.id not in noise, c.ref[:1] in "RC", natural_key(c.ref)))
        self.noise_table = _plain_table(len(parts), ["Part", "Noise"])
        for row, comp in enumerate(parts):
            self.noise_table.setItem(row, 0, QTableWidgetItem(f"{comp.ref}  {comp.value}".rstrip()))
            combo = ChoiceCombo({n.value: n for n in Noise}, noise.get(comp.id, Noise.NONE))
            combo.setAccessibleName(f"Noise of {comp.ref}")
            combo.picked.connect(lambda value, key=comp.id: self._set_noise(key, value))
            self.noise_table.setCellWidget(row, 1, combo)
        pins = [n for c in board.components for _, n in c.pad_nets]
        nets = [n for n in board.nets if pins.count(n.id) > 1 and not is_ground(n.name) and not is_supply(n.name)]
        nets.sort(key=lambda n: (n.id not in fast, natural_key(n.name)))
        self.fast_list = QListWidget()
        self.fast_list.setAccessibleName("Nets with fast signals")
        for net in nets:
            item = QListWidgetItem(net.name)
            item.setData(Qt.ItemDataRole.UserRole, net.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if net.id in fast else Qt.CheckState.Unchecked)
            self.fast_list.addItem(item)
        self.fast_list.itemChanged.connect(self._set_fast)
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(
            _hint(
                "Guessed from the type and the connections. Parts that make noise, such as switching supplies and "
                "motor drivers, keep away from sensitive ones."
            )
        )
        layout.addWidget(self.noise_table, 1)
        found = f"Found: {nets_named(board, fast)}." if fast else "None were found."
        layout.addWidget(_hint(f"Ticked nets have fast signals, such as USB or Ethernet, and get short ways. {found}"))
        layout.addWidget(self.fast_list, 1)
        return page

    def _set_noise(self, key: str, noise: Noise) -> None:
        self.search.choices.noise[key] = noise
        self._edited()

    def _set_fast(self, item: QListWidgetItem) -> None:
        on = item.checkState() is Qt.CheckState.Checked
        self.search.choices.fast[item.data(Qt.ItemDataRole.UserRole)] = on
        self._edited()

    def _nets_of(self, port: Port) -> Sequence[tuple[str, str]]:
        comp = self.board.objects.get(port.key)
        return comp.pad_nets if isinstance(comp, Component) else ()

    def _width_text(self, net: str, amps: float) -> str:
        return self.state.fmt(max(usual_width(self.board, net), width_for(amps)))

    def _set_heat(self, key: str, heat: Heat) -> None:
        self.search.choices.heat[key] = heat
        self._edited()

    def _set_current(self, net: str, row: int, edit: QLineEdit) -> None:
        currents, old = self.search.choices.currents, self.search.choices.currents.get(net, 0.0)
        try:
            amps = float(edit.text().strip().rstrip("aA").replace(",", ".") or 0)
            if not 0 <= amps <= 100:
                raise ValueError
        except ValueError:
            self.status.setText("Type the current in ampere, from 0 to 100.")
            edit.setText(f"{old:g}" if old else "")
            return
        if amps == old:
            return
        if amps:
            currents[net] = amps
        else:
            currents.pop(net, None)
        self.current_table.item(row, 2).setText(self._width_text(net, amps))
        self._edited()

    def _lock_page(self) -> QWidget:
        locked = self.search.choices.locked
        self.find = QLineEdit(placeholderText="Find a part", clearButtonEnabled=True)
        self.find.textChanged.connect(self._filter_parts)
        self.parts = QListWidget()
        self.parts.setAccessibleName("Parts that stay")
        for comp in sorted(self.board.components, key=lambda c: (c.id not in locked, natural_key(c.ref))):
            what = comp.value or ("mounting hole" if not comp.pad_nets else comp.footprint.name)
            item = QListWidgetItem(f"{comp.ref}  {what}")
            item.setData(Qt.ItemDataRole.UserRole, comp.id)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked if comp.id in locked else Qt.CheckState.Unchecked)
            self.parts.addItem(item)
        self.parts.itemChanged.connect(self._lock)
        self.keep_selected = QPushButton("Keep the selected parts")
        self.keep_selected.setToolTip("Those that are selected on the board")
        picked = [c.id for c in self.state.selected(Component)]
        self.keep_selected.setEnabled(bool(picked))
        self.keep_selected.clicked.connect(lambda: self._keep(picked))
        self.keep_size = QCheckBox("Keep the size and shape of the board")
        self.keep_size.setChecked(not self.sizes.isChecked())
        self.keep_size.toggled.connect(lambda on: self.sizes.setChecked(not on))
        self.sizes.toggled.connect(lambda on: self.keep_size.setChecked(not on))
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.addWidget(_hint("Ticked parts and holes keep their exact place. All others are arranged around them."))
        layout.addWidget(self.keep_size)
        layout.addWidget(self.find)
        layout.addWidget(self.parts, 1)
        layout.addWidget(self.keep_selected)
        return page

    def _filter_parts(self, text: str) -> None:
        for i in range(self.parts.count()):
            item = self.parts.item(i)
            item.setHidden(text.strip().lower() not in item.text().lower())

    def _lock(self, item: QListWidgetItem) -> None:
        key, locked = item.data(Qt.ItemDataRole.UserRole), self.search.choices.locked
        (locked.add if item.checkState() is Qt.CheckState.Checked else locked.discard)(key)
        self._edited()

    def _keep(self, ids: list[str]) -> None:
        for i in range(self.parts.count()):
            if self.parts.item(i).data(Qt.ItemDataRole.UserRole) in ids:
                self.parts.item(i).setCheckState(Qt.CheckState.Checked)

    def _edited(self) -> None:
        self._edits = True
        self.again.setDefault(True)
        self.status.setText("Press Suggest again to use your changes.")

    # -- the results -------------------------------------------------------

    def _results(self) -> QWidget:
        self.advice = QLabel(wordWrap=True)
        self.advice.setProperty("role", "heading")
        self.before = PlacementPicture(self.colors, self.board, "Now")
        self.after = PlacementPicture(self.colors, self.board, "")
        pictures = QHBoxLayout()
        pictures.addWidget(self.before, 1)
        pictures.addWidget(self.after, 1)
        self.show_what = ChoiceCombo({t: t for t in (ALL, HERE, OTHER)}, ALL)
        self.show_what.setAccessibleName("Which suggestions are shown")
        self.show_what.picked.connect(lambda _w: self._show_result())
        above = QHBoxLayout()
        above.addWidget(QLabel("Suggestions, the best first"))
        above.addStretch(1)
        above.addWidget(self.show_what)
        self.list = QListWidget()
        self.list.setViewMode(QListView.ViewMode.IconMode)
        self.list.setFlow(QListView.Flow.LeftToRight)
        self.list.setWrapping(False)
        self.list.setMovement(QListView.Movement.Static)
        self.list.setIconSize(THUMB)
        self.list.setGridSize(QSize(THUMB.width() + 24, THUMB.height() + 62))
        self.list.setFixedHeight(THUMB.height() + 82)
        self.list.setWordWrap(True)
        self.list.setAccessibleName("Suggestions")
        self.list.currentRowChanged.connect(self._show_chosen)
        self.list.itemClicked.connect(self._pick)
        self.list.itemDoubleClicked.connect(lambda _i: self.apply.isEnabled() and self.accept())
        self.details = QLabel(wordWrap=True)
        self.details.setTextFormat(Qt.TextFormat.RichText)
        self.details.setAlignment(Qt.AlignmentFlag.AlignTop)
        self.pages = QTabWidget()
        self.pages.addTab(self.details, "Reasons")
        self.pages.addTab(self._layer_page(), "Copper layers")
        self.pages.setFixedHeight(205)
        self.progress = QProgressBar(textVisible=False)
        self.progress.setFixedHeight(6)
        self.status = QLabel(wordWrap=True)
        self.status.setProperty("role", "muted")
        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("Keep the suggestions that are there already")
        self.stop_button.clicked.connect(self.search.stop)
        working = QHBoxLayout()
        working.addWidget(self.status, 1)
        working.addWidget(self.stop_button)
        main = QWidget()
        right = QVBoxLayout(main)
        right.setContentsMargins(0, 0, 0, 0)
        right.addWidget(self.advice)
        right.addLayout(pictures, 1)
        right.addLayout(above)
        right.addWidget(self.list)
        right.addWidget(self.pages)
        right.addWidget(self.progress)
        right.addLayout(working)
        return main

    def _layer_page(self) -> QWidget:
        self.plans = QListWidget()
        self.plans.setAccessibleName("Numbers of copper layers")
        self.plans.setFixedWidth(210)
        self.plans.currentRowChanged.connect(self._show_plan)
        self.stack = _plain_table(0, ["Layer", "What belongs there", "Nets"])
        header = self.stack.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.plan_text = QLabel(wordWrap=True)
        self.work_layers = QPushButton("Work out the layers for this suggestion")
        self.work_layers.clicked.connect(lambda: self.chosen and self.search.look_at_layers(self.chosen))
        right = QVBoxLayout()
        right.addWidget(self.stack, 1)
        right.addWidget(self.plan_text)
        right.addWidget(self.work_layers, 0, Qt.AlignmentFlag.AlignLeft)
        page = QWidget()
        layout = QHBoxLayout(page)
        layout.addWidget(self.plans)
        layout.addLayout(right, 1)
        return page

    def start(self) -> None:
        self._picked, self._edits = None, False
        self.search.start()

    def refresh(self) -> None:
        """Show what the search has now."""
        search, busy = self.search, self.search.busy
        self.progress.setVisible(busy)
        done, count = search.result.step if search.result else (0, 0)
        self.progress.setRange(0, count)  # it only shows that something goes on while the count is unknown
        self.progress.setValue(done)
        self.stop_button.setVisible(busy)
        self.stop_button.setEnabled(busy and not search.stopped)
        self.again.setText("Start again" if busy else "Suggest again")
        self.leave.setText("Go on in the background" if busy else "Close")
        self._show_result()
        self.status.setText("Press Suggest again to use your changes." if self._edits and not busy else search.status)

    @property
    def chosen(self) -> Placement | None:
        row = self.list.currentRow()
        return self._shown[row] if 0 <= row < len(self._shown) else None

    @property
    def plan(self) -> LayerPlan | None:
        """The layers that the user picked for the chosen placement."""
        one, row = self.chosen, self.plans.currentRow()
        return one.layers.plans[row] if one and one.layers and 0 <= row < len(one.layers.plans) else None

    @property
    def target(self) -> Board | None:
        """The board that the user would get."""
        one, plan = self.chosen, self.plan
        return (plan.board if plan else one.board) if one else None

    def changes(self) -> Changes | None:
        return self.search.changes(self.target) if self.target else None

    def _pick(self) -> None:
        if one := self.chosen:
            self._picked = one.key

    def _show_result(self) -> None:
        result = self.search.result
        here = self.show_what.currentText()
        found = result.found if result else []
        found = [p for p in found if here == ALL or (p.shape is None) == (here == HERE)]
        # The board as it is can get other layers too.
        self._shown = [*found, result.now] if result and here != OTHER else found
        best = result.best if result else None
        with QSignalBlocker(self.list):
            self.list.clear()
            for one in self._shown:
                item = QListWidgetItem(self._thumbnail(one), self._caption(one, one is best))
                item.setTextAlignment(Qt.AlignmentFlag.AlignHCenter)
                item.setToolTip(one.suits)
                if one is best:
                    font = item.font()
                    font.setBold(True)
                    item.setFont(font)
                self.list.addItem(item)
            keys = [one.key for one in self._shown]
            if keys:
                self.list.setCurrentRow(keys.index(self._picked) if self._picked in keys else 0)
        self.advice.setText(result.advice if result else "Several placements are being worked out.")
        if result:
            self.before.show_placement(result.now, self.search.ports, "Before")
        else:
            self.before.ports = self.ports
            self.before.set_board(self.board, ())
        self._show_chosen()

    def _thumbnail(self, one: Placement) -> QIcon:
        known = self._icons.get(id(one))
        if known and known[0] is one.board:
            return known[1]
        picture = PlacementPicture(self.colors, one.board, "", small=True)
        picture.setMinimumSize(THUMB)
        picture.resize(THUMB)
        picture.show_placement(one, self.search.ports, "")
        icon = QIcon(picture.grab())
        picture.deleteLater()
        self._icons[id(one)] = one.board, icon
        return icon

    def _caption(self, one: Placement, best: bool) -> str:
        m, result = one.measures, self.search.result
        size = f"{self.state.fmt(m.size[0])} × {self.state.fmt(m.size[1])}"
        if result and result.routed:
            fact = f"{m.missing} missing" if m.missing else plural(m.vias, "via")
        else:
            fact = plural(m.crossings, "crossing") if m.crossings is not None else ""
        facts = ", ".join(t for t in (f"{m.length / 1e6:.0f} mm", fact) if t)
        return f"{'★ ' if best else ''}{one.name}\n{size}\n{facts}"

    def _show_chosen(self, _row: int = -1) -> None:
        one = self.chosen
        self.after.setVisible(one is not None)
        with QSignalBlocker(self.plans):
            self.plans.clear()
            plans = one.layers.plans if one and one.layers else []
            for plan in plans:
                self.plans.addItem(f"{'★ ' if plan.best else ''}{plan.name}")
            own = [k for k, p in enumerate(plans) if p.own]
            self.plans.setCurrentRow(own[0] if own else -1)
        self._show_plan()

    def _show_plan(self, _row: int = -1) -> None:
        one, plan = self.chosen, self.plan
        rows = plan.rows if plan else []
        self.stack.setRowCount(len(rows))
        for i, row in enumerate(rows):
            nets = [n for _, names in row.groups for n in names]
            tip = "\n".join(f"{g.value}: {WHY[g]}.\n{', '.join(names)}" for g, names in row.groups)
            for column, text in enumerate((row.name, row.text, ", ".join(nets))):
                item = QTableWidgetItem(text)
                item.setToolTip(tip)
                self.stack.setItem(i, column, item)
        self.work_layers.setVisible(one is not None and one.layers is None)
        self.work_layers.setEnabled(not self.search.busy)
        self.plan_text.setVisible(one is not None and one.layers is not None)
        if one and one.layers:
            self.plan_text.setText(self._plan_text(one, plan))
        changes = self.changes() if one else None
        self.apply.setEnabled(bool(changes))
        more = f" with {plural(plan.count, 'layer')}" if plan and not plan.own else ""
        self.apply.setText(f"Use this placement{more}")
        if one is None:
            self.details.setText("")
            return
        title = f"{one.name}, {plural(plan.count, 'layer')}" if plan else one.name
        self.after.show_placement(one, self.search.ports, title, plan.board if plan and not plan.own else None)
        self.details.setText(self._reasons(one, changes))

    def _plan_text(self, one: Placement, plan: LayerPlan | None) -> str:
        assert one.layers
        lines = []
        if plan:
            lines = [". ".join(plan.good) + "." if plan.good else ""]
            lines += ["Against it: " + ". ".join(plan.weak) + "."] if plan.weak else []
        elif one.layers.best:
            lines = [one.layers.text + " Choose it on the left to see and use it."]
        lines += [f"{note}." for note in one.layers.notes]
        return " ".join(t for t in lines if t)

    def _reasons(self, one: Placement, changes: Changes | None) -> str:
        rows = []
        if one.kind is Kind.NOW:
            rows.append("<b>As it is now.</b> Under Copper layers you can see which number of layers suits this board.")
        else:
            rows.append(f"<b>{escape(one.name)}</b>. {escape(one.suits)}")
        if one.good:
            rows.append("<b>For it:</b> " + escape(". ".join(one.good)) + ".")
        if one.weak:
            rows.append("<b>Against it:</b> " + escape(". ".join(one.weak)) + ".")
        if changes is None:
            rows.append(
                "<b>The board has changed since this was worked out, so it cannot be used any more.</b> "
                "Press Suggest again."
            )
        elif not changes:
            rows.append("This is what the board looks like now.")
        elif note := self._note():
            rows.append(escape(note))
        return "<br>".join(rows)

    def _note(self) -> str:
        """What using a placement does to the traces that are there."""
        if not any(True for _ in self.board.traces):
            return ""
        if self.search.result and not self.search.result.routed:
            return "The traces of the moved parts are removed. Use Route missing connections afterwards."
        rules = self.board.rules
        if rules.length_groups or rules.pairs:
            return "Differential pairs and equal lengths are drawn as ordinary traces, so route and match them again."
        return ""
