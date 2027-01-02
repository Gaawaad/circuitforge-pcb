"""Dock panels: explorer, library, nets, properties, layers and messages."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Collection, Iterable
from dataclasses import replace
from typing import Any

from PySide6.QtCore import QSignalBlocker, QSize, Qt, QTimer, Signal, SignalInstance
from PySide6.QtGui import QColor, QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QColorDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QScrollArea,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import ops
from ..core.checks import CheckResult, Issue, Severity
from ..core.drc_rules import RULES
from ..core.forcing import can_force
from ..core.geometry import bbox_of, dist
from ..core.library import footprint_library, own_footprints, search
from ..core.model import (
    BoardInfo,
    Component,
    Cutout,
    FootprintDef,
    Islands,
    LabelPlace,
    Layer,
    Outline,
    PadConnection,
    PadKind,
    SilkText,
    Trace,
    Via,
    Zone,
    natural_key,
    short_text,
)
from ..core.report import values
from .issue_panel import IssuePanel
from .render import Renderer, View
from .state import LAYERS, AppState
from .text_tool import FONT_NAMES, SILK_LAYERS, change_texts, parse_angle
from .theme import Palette
from .tools import size_text
from .widgets import ChoiceCombo, CommitEdit, LengthEdit, NetCombo, ask_new_net, plural

ID_ROLE = Qt.ItemDataRole.UserRole
GROUP_ROLE = Qt.ItemDataRole.UserRole + 1  # name of a group in a library


def _swatch(color: QColor) -> QIcon:
    pixmap = QPixmap(16, 16)
    pixmap.fill(Qt.GlobalColor.transparent)
    p = QPainter(pixmap)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(color)
    p.drawRoundedRect(1, 1, 14, 14, 3, 3)
    p.end()
    return QIcon(pixmap)


class ExplorerPanel(QTreeWidget):
    """Everything on the board as a tree."""

    showRequested = Signal(str)

    def __init__(self, state: AppState) -> None:
        super().__init__()
        self.state = state
        self.setHeaderHidden(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._open = {"components"}
        self._items: dict[str, QTreeWidgetItem] = {}
        self._updating = False
        self.itemExpanded.connect(lambda i: self._open.add(i.data(0, ID_ROLE)))
        self.itemCollapsed.connect(lambda i: self._open.discard(i.data(0, ID_ROLE)))
        self.itemSelectionChanged.connect(self._selected)
        self.itemDoubleClicked.connect(self._double_clicked)
        state.boardChanged.connect(self.rebuild)
        state.projectChanged.connect(self.rebuild)
        state.optionsChanged.connect(self._retitle)
        state.selectionChanged.connect(self.sync)
        self.rebuild()

    def _board_text(self) -> str:
        outline = self.state.board.outline
        if not outline:
            return "Board: no outline"
        shape = "" if outline.is_rectangle else f", {len(outline.corners)} corners"
        return f"Board: {size_text(outline, self.state)}{shape}"

    def _retitle(self) -> None:
        if item := self._items.get("outline"):
            item.setText(0, self._board_text())
        for cutout in self.state.board.cutouts:
            if item := self._items.get(cutout.id):
                item.setText(0, f"Cut-out: {size_text(cutout, self.state)}")

    def rebuild(self) -> None:
        self._updating = True
        board = self.state.board
        scroll = self.verticalScrollBar().value()
        self.clear()
        self._items = {}

        def add(parent, key: str, text: str, tip: str = "") -> QTreeWidgetItem:
            item = QTreeWidgetItem(parent, [text])
            item.setData(0, ID_ROLE, key)
            item.setToolTip(0, tip)
            self._items[key] = item
            return item

        root = add(self, "project", self.state.display_name, str(self.state.path or "Not saved yet"))
        edge = add(root, "outline", self._board_text(), "The board outline")
        for cutout in board.cutouts:
            add(edge, cutout.id, f"Cut-out: {size_text(cutout, self.state)}", "A hole or slot through the board")
        edge.setExpanded(True)
        parts = sorted(board.components, key=lambda c: natural_key(c.ref))
        node = add(root, "components", f"Components ({len(parts)})")
        for c in parts:
            add(
                node, c.id, f"{c.ref}   {c.value or c.footprint.name}", f"{c.footprint.name}: {c.footprint.description}"
            )
        if texts := sorted(board.texts, key=lambda t: natural_key(t.text)):
            node = add(root, "texts", f"Texts ({len(texts)})")
            for t in texts:
                add(node, t.id, f"{short_text(t.text)}   {t.side.value}", t.text)
        nets = board.nets
        pads: dict[str, list[str]] = defaultdict(list)
        for pad in board.all_pads():
            if pad.net and pad.label not in pads[pad.net]:
                pads[pad.net].append(pad.label)
        node = add(root, "nets", f"Nets ({len(nets)})")
        for n in nets:
            add(node, n.id, f"{n.name} ({len(pads[n.id])})", ", ".join(sorted(pads[n.id], key=natural_key)))
        copper = board.traces
        node = add(root, "copper", f"Copper ({plural(len(copper), 'trace')}, {plural(len(board.vias), 'via')})")
        for layer in board.layers:
            count = [t for t in copper if t.layer is layer]
            length = sum(dist(t.start, t.end) for t in count)
            for zone in (z for z in board.zones if z.layer is layer):
                name = board.net_name(zone.net) if zone.net else "no net"
                add(node, zone.id, f"Zone on {layer.label.lower()} ({name})")
            add(
                node,
                f"layer:{layer.value}",
                f"{board.layer_name(layer)}: {plural(len(count), 'trace')}, {self.state.fmt(length)}",
            )
        root.setExpanded(True)
        for key in self._open:
            if key in self._items:
                self._items[key].setExpanded(True)
        self.verticalScrollBar().setValue(scroll)
        self._updating = False
        self.sync()

    def sync(self) -> None:
        self._updating = True
        for key, item in self._items.items():
            item.setSelected(key in self.state.selection)
        self._updating = False

    def _selected(self) -> None:
        if self._updating:
            return
        keys = {i.data(0, ID_ROLE) for i in self.selectedItems()}
        nets = [n.id for n in self.state.board.nets if n.id in keys]
        self.state.select(keys)
        if nets:
            self.state.set_highlight(nets[0])
        elif self.state.highlight_net:
            self.state.set_highlight(None)

    def _double_clicked(self, item: QTreeWidgetItem) -> None:
        self.showRequested.emit(item.data(0, ID_ROLE))


class FootprintPreview(QWidget):
    def __init__(self, renderer: Renderer) -> None:
        super().__init__()
        self.palette_ = renderer.palette
        self.footprint: FootprintDef | None = None
        self.setMinimumHeight(130)
        self.setAccessibleName("Footprint preview")

    def sizeHint(self) -> QSize:
        return QSize(220, 170)

    def show_footprint(self, fp: FootprintDef | None) -> None:
        self.footprint = fp
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(self.palette_.theme.canvas))
        if self.footprint:
            view = View()
            view.fit(self.footprint.courtyard, self.width(), self.height(), 12)
            comp = Component("preview", "", "", self.footprint, (0, 0))
            everything = dict.fromkeys(LAYERS, True)
            Renderer(self.palette_).draw_objects(
                p, view, [comp], everything, Layer.TOP, view.visible_box(self.width(), self.height()), None, {}
            )


class OwnPartsRow(QHBoxLayout):
    """Buttons for the user's own parts, below the library."""

    def __init__(self, panel: Any, noun: str) -> None:
        super().__init__()
        self.new, self.edit, self.delete = QPushButton("New…"), QPushButton("Edit"), QPushButton("Delete")
        self.new.setToolTip(f"Draw a {noun} of your own")
        self.new.clicked.connect(lambda: panel.newRequested.emit())
        self.edit.clicked.connect(lambda: panel.editRequested.emit(panel.current()))
        self.delete.clicked.connect(lambda: panel.deleteRequested.emit(panel.current()))
        for button in (self.new, self.edit, self.delete):
            self.addWidget(button)
        self.show_part(None, False)

    def show_part(self, part: object | None, own: bool) -> None:
        self.edit.setEnabled(part is not None)
        self.edit.setText("Edit" if own or part is None else "Edit a copy")
        for button in (self.new, self.edit, self.delete):  # room for all words, also in a narrow panel
            button.setMinimumWidth(button.fontMetrics().horizontalAdvance(button.text()) + 16)
        self.delete.setEnabled(own)
        self.delete.setToolTip("Delete from my library" if own or part is None else "Built-in parts stay")


def more_parts(panel: Any) -> QPushButton:
    """The way from the short list to the parts collection, with the same words."""
    button = QPushButton("Find more parts…")
    button.setToolTip("Search thousands of parts with symbol, footprint and 3D model (Ctrl+L)")
    button.clicked.connect(lambda: panel.findRequested.emit(panel.search.text().strip()))
    return button


#: Heights of the list and the picture at first. Only their ratio counts.
LIBRARY_SIZES = [260, 200]


def arrange_library(panel: Any, noun: str) -> None:
    """The list above and the picture below, with a handle between them. Dragged to the end, it hides the picture."""
    panel.tree.setMinimumHeight(60)
    panel.preview.setMinimumHeight(50)
    picture = QWidget()
    column = QVBoxLayout(picture)
    column.setContentsMargins(0, 0, 0, 0)
    column.addWidget(panel.preview, 1)
    column.addWidget(panel.details)
    panel.split = QSplitter(Qt.Orientation.Vertical)
    panel.split.setHandleWidth(8)
    panel.split.addWidget(panel.tree)
    panel.split.addWidget(picture)
    panel.split.setCollapsible(0, False)
    panel.split.setStretchFactor(0, 1)
    panel.split.setStretchFactor(1, 0)
    panel.split.setSizes(LIBRARY_SIZES)
    panel.split.handle(1).setToolTip("Drag to give the list or the picture more room")
    layout = QVBoxLayout(panel)
    layout.setContentsMargins(8, 8, 8, 8)
    layout.addWidget(panel.search)
    layout.addWidget(panel.split, 1)
    layout.addWidget(more_parts(panel))
    layout.addWidget(panel.button)
    panel.own = OwnPartsRow(panel, noun)
    layout.addLayout(panel.own)


def refill(panel: Any) -> None:
    """Show the library as it is now, with the same part picked."""
    part = panel.current()
    name, panel.wanted = panel.wanted or (part.name if part else ""), ""
    opened = {panel.tree.topLevelItem(i).data(0, GROUP_ROLE) for i in range(panel.tree.topLevelItemCount()) if panel.tree.topLevelItem(i).isExpanded()}  # fmt: skip
    panel.fill(panel.search.text())
    for i in range(panel.tree.topLevelItemCount()):
        group = panel.tree.topLevelItem(i)
        if group.data(0, GROUP_ROLE) in opened:
            group.setExpanded(True)
        for k in range(group.childCount()):
            if name and group.child(k).data(0, ID_ROLE) == name:
                panel.tree.setCurrentItem(group.child(k))


class LibraryPanel(QWidget):
    placeRequested = Signal(object)
    newRequested = Signal()
    editRequested = Signal(object)
    deleteRequested = Signal(object)
    findRequested = Signal(str)
    kind = FootprintDef
    wanted = ""  # the part to pick after the next refill

    def refill(self) -> None:
        refill(self)

    def __init__(self, renderer: Renderer) -> None:
        super().__init__()
        self.search = QLineEdit(placeholderText="Search footprints", clearButtonEnabled=True)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.preview = FootprintPreview(renderer)
        self.details = QLabel(wordWrap=True)
        self.details.setProperty("role", "muted")
        self.button = QPushButton("Place on board")
        self.button.setEnabled(False)
        arrange_library(self, "footprint")
        self.search.textChanged.connect(self.fill)
        self.tree.currentItemChanged.connect(self._changed)
        self.tree.itemActivated.connect(lambda _i: self._place())
        self.button.clicked.connect(self._place)
        self.fill("")

    def fill(self, text: str) -> None:
        self.tree.clear()
        groups: dict[str, QTreeWidgetItem] = {}
        for fp in search(text):
            group = groups.get(fp.category)
            if group is None:
                group = groups[fp.category] = QTreeWidgetItem(self.tree, [fp.category])
                group.setData(0, GROUP_ROLE, fp.category)
            item = QTreeWidgetItem(group, [fp.name])
            item.setData(0, ID_ROLE, fp.name)
            item.setToolTip(0, fp.description)
        for name, group in groups.items():
            group.setText(0, f"{name} ({group.childCount()})")
            group.setExpanded(bool(text.strip()))
        if text.strip() and groups:
            self.tree.setCurrentItem(next(iter(groups.values())).child(0))

    def current(self) -> FootprintDef | None:
        item = self.tree.currentItem()
        name = item.data(0, ID_ROLE) if item else None
        return footprint_library().get(name) if name else None

    def _changed(self) -> None:
        fp = self.current()
        self.button.setEnabled(fp is not None)
        self.preview.show_footprint(fp)
        own = fp is not None and fp.name in own_footprints()
        self.own.show_part(fp, own)
        if fp is None:
            self.details.clear()
        elif own:
            self.details.setText(". ".join(t for t in (fp.description, "Your own footprint") if t) + ".")
        else:
            self.details.setText(f"{fp.description}. Generic land pattern; check it against the part's datasheet.")

    def _place(self) -> None:
        if fp := self.current():
            self.placeRequested.emit(fp)


class NetsPanel(QWidget):
    def __init__(self, state: AppState) -> None:
        super().__init__()
        self.state = state
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["Net", "Pads", "Routing"])
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(24)
        self.table.setShowGrid(False)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.new_button = QPushButton("New")
        self.rename_button = QPushButton("Rename")
        self.delete_button = QPushButton("Delete")
        self.highlight_button = QPushButton("Highlight", checkable=True)
        row = QHBoxLayout()
        for b in (self.new_button, self.rename_button, self.delete_button, self.highlight_button):
            b.setMinimumWidth(40)
            row.addWidget(b)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(self.table, 1)
        layout.addLayout(row)
        self.new_button.clicked.connect(self._new)
        self.rename_button.clicked.connect(self._rename)
        self.delete_button.clicked.connect(self._delete)
        self.highlight_button.toggled.connect(self._highlight)
        self.table.itemSelectionChanged.connect(self._selected)
        self.table.itemDoubleClicked.connect(lambda _i: self._rename())
        state.analysisChanged.connect(self.rebuild)
        state.optionsChanged.connect(self._sync)
        state.viewChanged.connect(self._sync)
        self.rebuild()

    def rebuild(self) -> None:
        nets = self.state.board.nets
        header = self.table.horizontalHeader()
        with QSignalBlocker(self.table):
            # Columns that fit their contents would be measured again after every single cell.
            for column in (1, 2):
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.table.setRowCount(len(nets))
            for row, net in enumerate(nets):
                status = self.state.conn.nets.get(net.id)
                pads = status.pads if status else 0
                missing = status.missing if status else 0
                state = f"{missing} left" if missing else ("Done" if pads > 1 else "–")
                for column, text in enumerate((net.name, str(pads), state)):
                    item = QTableWidgetItem(text)
                    item.setData(ID_ROLE, net.id)
                    if column == 1:
                        item.setTextAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
                    self.table.setItem(row, column, item)
            for column in (1, 2):
                header.setSectionResizeMode(column, QHeaderView.ResizeMode.ResizeToContents)
        self._sync()

    def current(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        return rows[0].data(ID_ROLE) if rows else None

    def _sync(self) -> None:
        with QSignalBlocker(self.table):
            self.table.clearSelection()
            for row in range(self.table.rowCount()):
                item = self.table.item(row, 0)
                if item and item.data(ID_ROLE) == self.state.active_net:
                    self.table.selectRow(row)
        with QSignalBlocker(self.highlight_button):
            self.highlight_button.setChecked(self.state.highlight_net is not None)
        has = self.current() is not None
        self.rename_button.setEnabled(has)
        self.delete_button.setEnabled(has)
        self.highlight_button.setEnabled(has or self.state.highlight_net is not None)

    def _selected(self) -> None:
        net = self.current()
        self.state.set_option(active_net=net)
        if self.highlight_button.isChecked():
            self.state.set_highlight(net)

    def _new(self) -> None:
        if net := ask_new_net(self.state, self):
            self.state.set_option(active_net=net)

    def _rename(self) -> None:
        net = self.current()
        if not net:
            return
        name, ok = QInputDialog.getText(self, "Rename net", "Net name:", text=self.state.board.net_name(net))
        if ok:
            self.state.run("Rename net", lambda: ops.rename_net(self.state.board, net, name))

    def _delete(self) -> None:
        if net := self.current():
            self.state.run(
                f"Delete net {self.state.board.net_name(net)}", lambda: ops.delete_net(self.state.board, net)
            )

    def _highlight(self, on: bool) -> None:
        self.state.set_highlight(self.current() if on else None)


class LayersPanel(QWidget):
    colorChanged = Signal()

    def __init__(self, state: AppState, palette: Palette) -> None:
        super().__init__()
        self.state = state
        self.palette_ = palette
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Layer", "Active"])
        self.tree.setRootIsDecorated(False)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.header().setStretchLastSection(False)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tree.customContextMenuRequested.connect(self._menu)
        self.items: dict[str, QTreeWidgetItem] = {}
        self._labels: dict[str, str] = {}
        change = QPushButton("Copper layers…", toolTip="How many copper layers the board has, and their names")
        change.clicked.connect(lambda: self.layersRequested.emit())
        self.focus = QCheckBox("Dim the other layers", toolTip="Only the layer you work on is clear (Ctrl+H)")
        self.focus.toggled.connect(state.set_focus_layer)
        note = QLabel(
            "Tick to show. Click a copper layer to work on it. Double-click to change a colour.", wordWrap=True
        )
        note.setProperty("role", "muted")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(self.focus)
        layout.addWidget(self.tree, 1)
        layout.addWidget(note)
        layout.addWidget(change)
        self.tree.itemChanged.connect(self._changed)
        self.tree.itemClicked.connect(self._clicked)
        self.tree.itemDoubleClicked.connect(lambda item, _c: self._pick_color(item.data(0, ID_ROLE)))
        state.viewChanged.connect(self.sync)
        state.optionsChanged.connect(self.sync)
        state.boardChanged.connect(self._layers_changed)
        self.sync()

    def _wanted(self) -> dict[str, str]:
        """What the list shows: the inner layers of this board stand between the outer two."""
        board, labels = self.state.board, dict(LAYERS)
        del labels["top"]
        copper = {layer.value: board.layer_name(layer).replace("Inner copper", "Inner") for layer in board.layers}
        return copper | labels

    def _layers_changed(self) -> None:
        if self._labels != self._wanted():
            self.sync()

    def _fill(self) -> None:
        self._labels = self._wanted()
        self.tree.clear()
        self.items = {}
        for key, label in self._labels.items():
            item = QTreeWidgetItem(self.tree, [label, ""])
            item.setData(0, ID_ROLE, key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            self.items[key] = item

    def sync(self) -> None:
        with QSignalBlocker(self.focus):
            self.focus.setChecked(self.state.focus_layer)
        with QSignalBlocker(self.tree):
            if self._labels != self._wanted():
                self._fill()
            for key, item in self.items.items():
                item.setCheckState(0, Qt.CheckState.Checked if self.state.visible[key] else Qt.CheckState.Unchecked)
                item.setIcon(0, _swatch(self.palette_.layer(key)))
                item.setText(1, "●" if key == self.state.active_layer.value else "")
                item.setTextAlignment(1, Qt.AlignmentFlag.AlignCenter)

    def _changed(self, item: QTreeWidgetItem) -> None:
        self.state.set_visible(item.data(0, ID_ROLE), item.checkState(0) == Qt.CheckState.Checked)

    layerClicked = Signal(object)
    layersRequested = Signal()

    def _clicked(self, item: QTreeWidgetItem) -> None:
        key = item.data(0, ID_ROLE)
        if key in {layer.value for layer in self.state.board.layers}:
            self.layerClicked.emit(Layer(key))

    def _show_alone(self, layer: Layer) -> None:
        self.state.show_copper([layer])
        self.layerClicked.emit(layer)

    def _pick_color(self, key: str) -> None:
        color = QColorDialog.getColor(self.palette_.layer(key), self, f"Colour of {self._labels[key]}")
        if color.isValid():
            self.palette_.set_layer(key, color)
            self.colorChanged.emit()

    def _menu(self, at) -> None:
        item = self.tree.itemAt(at)
        menu = QMenu(self)
        if item:
            key = item.data(0, ID_ROLE)
            menu.addAction("Change colour…", lambda: self._pick_color(key))
            menu.addAction("Default colour", lambda: (self.palette_.set_layer(key, None), self.colorChanged.emit()))
            menu.addSeparator()
            for layer in self.state.board.layers:
                if layer.value == key:
                    menu.addAction("Show no other copper", lambda x=layer: self._show_alone(x))
            menu.addAction("Show all copper", lambda: self.state.show_copper(self.state.board.layers))
        menu.addAction("Show all", lambda: [self.state.set_visible(k, True) for k in self.items])
        menu.exec(self.tree.viewport().mapToGlobal(at))


class DrcPanel(IssuePanel):
    """Results of the design rules check."""

    checkRequested = Signal()
    reportRequested = Signal()

    extra_columns = ("Measured", "Required")

    def __init__(self, state: AppState, palette: Palette) -> None:
        self.state = state
        super().__init__(palette, RULES)
        self.rules_button.setToolTip("Limits, net classes and how serious each rule is")
        self.check_button = QPushButton("Check now")
        self.check_button.setToolTip("Check the whole board (F7)")
        self.report_button = QPushButton("Report…")
        self.report_button.setToolTip("Save the results as a web page or a table")
        self.column.insertWidget(0, self.check_button)
        self.column.insertWidget(5, self.report_button)
        self.check_button.clicked.connect(self.checkRequested)
        self.report_button.clicked.connect(self.reportRequested)
        state.analysisChanged.connect(self.rebuild)
        state.optionsChanged.connect(self._units_changed)
        self._shown_units = state.units
        self.rebuild()

    def _units_changed(self) -> None:
        if self.state.units is not self._shown_units:
            self._shown_units = self.state.units
            self.rebuild()

    def result(self) -> CheckResult:
        return self.state.drc

    def accepted_keys(self) -> Collection[str]:
        return {a.key for a in self.state.board.rules.accepted}

    def notes(self) -> list[str]:
        if self.state.drc_current:
            return []
        if self.state.analysing and self.state.live_check:
            return ["The board is being checked."]
        return ["The board has changed since it was last checked. Press F7 to check it again."]

    def can_force(self, issue: Issue) -> bool:
        return can_force(issue, self.state.board)

    def empty_text(self) -> str:
        return "The design rules check found nothing."

    def extra(self, issue: Issue) -> tuple[str, ...]:
        return values(issue, self.state.fmt)

    def counts(self) -> str:
        left = sum(s.missing for s in self.state.conn.nets.values())
        if not self.state.drc_current:
            return f"Not checked, {left} unrouted"
        issues = [i for i in self.state.issues if i.code != "unrouted"]
        errors = sum(i.severity is Severity.ERROR for i in issues)
        warnings = sum(i.severity is Severity.WARNING for i in issues)
        return f"{plural(errors, 'error')}, {plural(warnings, 'warning')}, {left} unrouted"


class FormPanel(QScrollArea):
    """A form about the selection that is rebuilt whenever something changes."""

    def __init__(self, state: AppState, signals: Iterable[SignalInstance]) -> None:
        super().__init__()
        self.state = state
        self.setWidgetResizable(True)
        self.setFrameShape(QScrollArea.Shape.NoFrame)
        # Rebuilding is deferred: a field must not be destroyed inside its own signal.
        self._timer = QTimer(self, singleShot=True, interval=0)
        self._timer.timeout.connect(self.rebuild)
        self._form: QFormLayout
        for signal in signals:
            signal.connect(self._timer.start)
        self.rebuild()

    def rebuild(self) -> None:
        body = QWidget()
        self._form = QFormLayout(body)
        self._form.setContentsMargins(10, 10, 10, 10)
        self._form.setFieldGrowthPolicy(QFormLayout.FieldGrowthPolicy.AllNonFixedFieldsGrow)
        self._fill()
        self.setWidget(body)

    def _fill(self) -> None:
        raise NotImplementedError

    # form helpers

    def _heading(self, text: str, detail: str = "") -> None:
        label = QLabel(text, wordWrap=True)
        label.setProperty("role", "heading")
        self._form.addRow(label)
        if detail:
            note = QLabel(detail, wordWrap=True)
            note.setProperty("role", "muted")
            self._form.addRow(note)

    def _length(self, name: str, value: int, apply: Callable[[int], None], minimum: int | None = None) -> LengthEdit:
        edit = LengthEdit(self.state, value, minimum)
        edit.setObjectName(name)
        edit.changed.connect(apply)
        self._form.addRow(name, edit)
        return edit

    def _text(self, name: str, value: str, apply: Callable[[str], None]) -> CommitEdit:
        edit = CommitEdit(value)
        edit.setObjectName(name)
        edit.committed.connect(apply)
        self._form.addRow(name, edit)
        return edit

    def _choice(self, name: str, options: dict[str, object], current: object, apply: Callable) -> ChoiceCombo:
        combo = ChoiceCombo(options, current)
        combo.setObjectName(name)
        combo.picked.connect(apply)
        self._form.addRow(name, combo)
        return combo

    def _info(self, name: str, value: str) -> None:
        label = QLabel(value, wordWrap=True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        self._form.addRow(name, label)

    def _table(self, rows: int, headers: list[str], stretch: int) -> QTableWidget:
        table = QTableWidget(rows, len(headers))
        table.setHorizontalHeaderLabels(headers)
        table.verticalHeader().hide()
        table.setShowGrid(False)
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        for column in range(len(headers)):
            mode = QHeaderView.ResizeMode.Stretch if column == stretch else QHeaderView.ResizeMode.ResizeToContents
            table.horizontalHeader().setSectionResizeMode(column, mode)
        table.setMinimumHeight(min(420, 32 * (rows + 1)))
        return table


LABEL_PLACES = {
    "Above": LabelPlace.ABOVE,
    "Below": LabelPlace.BELOW,
    "Left": LabelPlace.LEFT,
    "Right": LabelPlace.RIGHT,
    "In the middle": LabelPlace.CENTER,
    "Not printed": LabelPlace.HIDDEN,
}
PAD_CONNECTIONS = {
    "Thermal spokes": PadConnection.THERMAL,
    "Spokes on holes only": PadConnection.THERMAL_HOLES,
    "Solid": PadConnection.SOLID,
}


class PropertiesPanel(FormPanel):
    """Edits the selected objects, or the board when nothing is selected."""

    editTextRequested = Signal(object)

    def __init__(self, state: AppState) -> None:
        super().__init__(
            state, (state.boardChanged, state.selectionChanged, state.optionsChanged, state.projectChanged)
        )
        state.analysisChanged.connect(self._filled)

    def _filled(self) -> None:
        """The amount of copper in a zone is only known after the analysis."""
        if any(isinstance(self.state.board.objects.get(k), Zone) for k in self.state.selection):
            self._timer.start()

    def _edit(self, label: str, obj, /, **changes) -> None:
        current = self.state.board.objects.get(obj.id)
        if current is not None:
            self.state.run(label, {obj.id: replace(current, **changes)})
            self._timer.start()

    # content

    def _fill(self) -> None:
        objects = [o for k in self.state.selection if (o := self.state.board.objects.get(k)) is not None]
        if not objects:
            self._board()
        elif len(objects) == 1:
            obj = objects[0]
            if isinstance(obj, Component):
                self._component(obj)
            elif isinstance(obj, Trace):
                self._copper([obj])
                self._trace(obj)
            elif isinstance(obj, Via):
                self._copper([obj])
                self._via(obj)
            elif isinstance(obj, (Outline, Cutout)):
                self._edge(obj)
            elif isinstance(obj, Zone):
                self._copper([obj])
                self._zone(obj)
            elif isinstance(obj, SilkText):
                self._text_object(obj)
        else:
            self._several(objects)

    def _board(self) -> None:
        info: BoardInfo = self.state.board.info
        self._heading("Board", "Nothing is selected.")
        self._text("Title", info.title, lambda t: self._edit("Change title", info, title=t.strip()))
        self._text("Revision", info.revision, lambda t: self._edit("Change revision", info, revision=t.strip()))
        self._text("Author", info.author, lambda t: self._edit("Change author", info, author=t.strip()))
        if outline := self.state.board.outline:
            self._size_fields(outline)
        else:
            self._info("Outline", "Not drawn yet")
        self._info("Copper", plural(len(self.state.board.layers), "layer"))
        self._info(
            "Contents",
            ", ".join(
                plural(len(items), noun)
                for items, noun in (
                    (self.state.board.components, "component"),
                    (self.state.board.nets, "net"),
                    (self.state.board.traces, "trace"),
                    (self.state.board.vias, "via"),
                    (self.state.board.zones, "zone"),
                    (self.state.board.cutouts, "cut-out"),
                    (self.state.board.texts, "text"),
                )
            ),
        )

    def _size_fields(self, shape: Outline | Cutout) -> None:
        state = self.state
        x0, y0, x1, y1 = bbox_of(shape.points)
        what = "board" if isinstance(shape, Outline) else "cut-out"

        def resize(w: int, h: int) -> None:
            state.run(f"Resize {what}", lambda: ops.resize(state.board, shape.id, w, h))
            self._timer.start()

        if shape.is_circle:
            self._length("Diameter", x1 - x0, lambda d: resize(d, d), 1)
            return
        if shape.is_rectangle:
            self._length("Width", x1 - x0, lambda w: resize(w, y1 - y0), 1)
            self._length("Height", y1 - y0, lambda h: resize(x1 - x0, h), 1)
        else:
            self._info("Size", size_text(shape, state))

        def round_all(radius: int) -> None:
            state.run("Round corners", lambda: ops.round_corners(state.board, shape.id, radius))
            self._timer.start()

        radii = set(shape.radius_list)
        edit = self._length("Corner radius", max(radii), round_all, 0)
        edit.setToolTip(
            "How round all corners are. 0 makes them sharp"
            + ("" if isinstance(shape, Outline) else ". Cut-outs are milled, so sharp corners come out a little round")
        )
        if len(radii) > 1:
            edit.show_text("(several)")

    def _edge(self, shape: Outline | Cutout) -> None:
        """The board outline or a cut-out."""
        state = self.state
        if isinstance(shape, Outline):
            heading, detail = "Board outline", ""
        else:
            heading, detail = "Cut-out", ""
        if shape.is_circle:
            detail += "Drag its edge to change the size."
        else:
            detail += (
                "Drag a square to move a corner or a side, or a round handle to round all corners (with Shift only one)."
                " Right-click a side to add a corner."
            )
        self._heading(heading, detail)
        self._size_fields(shape)
        x0, y0, x1, y1 = bbox_of(shape.points)

        def shift(dx: int, dy: int) -> None:
            state.run("Move", lambda: ops.move(state.board, [shape.id], dx, dy, state.follow))
            self._timer.start()

        if isinstance(shape, Cutout):
            x, y = (x0 + x1) // 2, (y0 + y1) // 2
            self._length("Middle X", x, lambda v: shift(v - x, 0))
            self._length("Middle Y", y, lambda v: shift(0, v - y))
        if shape.is_circle:
            return
        rows = [(*corner, radius) for corner, radius in zip(shape.corners, shape.radius_list, strict=True)]
        table = QTableWidget(len(rows), 3)
        table.setObjectName("Corners")
        table.verticalHeader().hide()
        table.setHorizontalHeaderLabels(["X", "Y", "Radius"])
        table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        for row, corner in enumerate(rows):
            for column, value in enumerate(corner):
                edit = LengthEdit(state, value, 0 if column == 2 else None)
                edit.setFrame(False)
                edit.changed.connect(lambda v, r=row, c=column: self._change_corner(shape.id, r, c, v))
                table.setCellWidget(row, column, edit)
        table.setMinimumHeight(min(300, 32 * (len(rows) + 1)))
        self._form.addRow(table)

    def _change_corner(self, key: str, row: int, column: int, value: int) -> None:
        state = self.state
        shape = state.board.objects.get(key)
        if not isinstance(shape, (Outline, Cutout)) or row >= len(shape.corners):
            return
        if column == 2:
            state.run("Round corner", lambda: ops.round_corners(state.board, key, value, {row}))
        else:
            points = [list(p) for p in shape.corners]
            points[row][column] = value
            state.run("Move corner", lambda: ops.set_corners(state.board, key, ((p[0], p[1]) for p in points)))
        self._timer.start()

    def _component(self, comp: Component) -> None:
        state = self.state
        self._heading(f"{comp.ref}  {comp.footprint.name}", comp.footprint.description)

        def rename(text: str) -> None:
            state.run("Change reference", lambda: ops.set_reference(state.board, comp.id, text))
            self._timer.start()

        self._text("Reference", comp.ref, rename)
        self._text("Value", comp.value, lambda t: self._edit("Change value", comp, value=t.strip()))
        x, y = comp.position

        def shift(dx: int, dy: int) -> None:
            state.run("Move", lambda: ops.move(state.board, [comp.id], dx, dy, state.follow))

        self._length("X", x, lambda v: shift(v - x, 0))
        self._length("Y", y, lambda v: shift(0, v - y))

        def turn(text: str) -> None:
            try:
                angle = parse_angle(text)
            except ValueError as exc:
                state.message.emit(str(exc), True)
            else:
                state.run("Rotate", lambda: ops.rotate(state.board, [comp.id], angle - comp.rotation, state.follow))
            self._timer.start()

        self._text("Rotation", f"{comp.rotation:g}°", turn)
        self._choice(
            "Side",
            {"Top": Layer.TOP, "Bottom": Layer.BOTTOM},
            comp.side,
            lambda side: side is not comp.side and state.run("Flip", lambda: ops.flip(state.board, [comp.id])),
        )
        self._choice(
            "Printed name",
            LABEL_PLACES,
            comp.label,
            lambda place: self._edit("Move printed name", comp, label=place),
        )
        numbers = comp.footprint.pad_numbers
        if not numbers:
            return
        if comp.symbol:
            self._info("Schematic", "Has a symbol. Connections come from the schematic at the next update.")
        table = self._table(len(numbers), ["Pad", "Name", "Net"], 2)
        table.setObjectName("Pads")
        names = {p.number: p.name for p in comp.footprint.pads if p.kind is not PadKind.HOLE}
        if not any(names.values()):
            table.hideColumn(1)
        for row, number in enumerate(numbers):
            table.setItem(row, 0, QTableWidgetItem(number))
            table.setItem(row, 1, QTableWidgetItem(names[number]))
            combo = NetCombo(state, comp.net_of(number))
            combo.chosen.connect(lambda net, n=number: self._assign(comp.id, n, net))
            table.setCellWidget(row, 2, combo)
        if state.focus_pad and state.focus_pad[0] == comp.id and state.focus_pad[1] in numbers:
            row = numbers.index(state.focus_pad[1])
            table.selectRow(row)
            QTimer.singleShot(0, table, lambda: table.scrollTo(table.model().index(row, 0)))
        self._form.addRow(table)

    def _text_object(self, text: SilkText) -> None:
        state = self.state
        self._heading("Text", "Double-click the text on the board to edit it there.")

        def change(**values: Any) -> None:
            change_texts(state, [text.id], **values)
            self._timer.start()

        if "\n" in text.text:
            self._info("Text", text.text)
        else:
            self._text("Text", text.text, lambda t: change(text=t))
        self._text_looks([text])

        def turn(typed: str) -> None:
            try:
                change(rotation=parse_angle(typed))
            except ValueError as exc:
                state.message.emit(str(exc), True)
                self._timer.start()

        self._text("Rotation", f"{text.rotation:g}°", turn)
        x, y = text.position
        self._length("X", x, lambda v: change(position=(v, y)))
        self._length("Y", y, lambda v: change(position=(x, v)))
        button = QPushButton("Edit text…")
        button.clicked.connect(lambda: self.editTextRequested.emit(text))
        self._form.addRow(button)

    def _text_looks(self, texts: list[SilkText], layer: str = "Layer") -> None:
        """The layer, font and size of one text, or of several at once."""
        ids = [t.id for t in texts]

        def shared(name: str) -> Any:
            values = {getattr(t, name) for t in texts}
            return values.pop() if len(values) == 1 else None

        def change(**values: Any) -> None:
            change_texts(self.state, ids, **values)
            self._timer.start()

        self._choice(layer, SILK_LAYERS, shared("side"), lambda side: change(side=side))
        self._choice("Font", FONT_NAMES, shared("font"), lambda font: change(font=font))
        height = self._length("Height", max(t.height for t in texts), lambda v: change(height=v), 1)
        line = self._length("Line width", max(t.thickness for t in texts), lambda v: change(thickness=v), 1)
        for edit, name in ((height, "height"), (line, "thickness")):
            if shared(name) is None:
                edit.show_text("(several)")

    def _assign(self, comp_id: str, number: str, net: str | None) -> None:
        self.state.run("Assign net", lambda: ops.assign_pads(self.state.board, [(comp_id, number)], net))
        self._timer.start()

    def _copper(self, objects: list[Trace | Via | Zone]) -> None:
        state = self.state
        ids = [o.id for o in objects]
        traces = [o for o in objects if isinstance(o, Trace)]
        if len(objects) == 1:
            self._heading({Trace: "Trace", Via: "Via", Zone: "Copper zone"}[type(objects[0])])
        nets = {o.net for o in objects}
        combo = NetCombo(state, next(iter(nets)), mixed=len(nets) > 1)
        combo.setObjectName("Net")
        combo.chosen.connect(
            lambda net: (state.run("Change net", lambda: ops.set_net(state.board, ids, net)), self._timer.start())
        )
        self._form.addRow("Net", combo)
        if traces:
            layers = {t.layer for t in traces}
            self._choice(
                "Layer",
                {state.board.layer_name(layer): layer for layer in state.board.layers},
                layers.pop() if len(layers) == 1 else None,
                lambda layer: state.run("Change layer", lambda: ops.set_trace_layer(state.board, ids, layer)),
            )
            widths = {t.width for t in traces}

            def widen(width: int) -> None:
                state.run("Change width", lambda: {t.id: replace(t, width=width) for t in state.selected(Trace)})

            edit = self._length("Width", max(widths), widen, 1000)
            if len(widths) > 1:
                edit.show_text("(several)")

    def _trace(self, trace: Trace) -> None:
        f = self.state.fmt
        self._info("Length", f(dist(trace.start, trace.end)))
        self._info("From", f"{f(trace.start[0])}, {f(trace.start[1])}")
        self._info("To", f"{f(trace.end[0])}, {f(trace.end[1])}")

    def _via(self, via: Via) -> None:
        state = self.state

        def size(diameter: int, drill: int) -> None:
            def change():
                ops.check_via(diameter, drill)
                return {via.id: replace(via, diameter=diameter, drill=drill)}

            state.run("Change via size", change)
            self._timer.start()

        self._length("Diameter", via.diameter, lambda v: size(v, via.drill), 1)
        self._length("Drill", via.drill, lambda v: size(via.diameter, v), 1)
        x, y = via.position
        self._length(
            "X", x, lambda v: state.run("Move", lambda: ops.move(state.board, [via.id], v - x, 0, state.follow))
        )
        self._length(
            "Y", y, lambda v: state.run("Move", lambda: ops.move(state.board, [via.id], 0, v - y, state.follow))
        )

    def _zone(self, zone: Zone) -> None:
        def change(name: str) -> Callable[[object], None]:
            return lambda value: self._edit("Change zone", zone, **{name: value})

        board = self.state.board
        self._choice("Layer", {board.layer_name(x): x for x in board.layers}, zone.layer, change("layer"))
        self._length("Clearance", zone.clearance, change("clearance"), 0)
        self._length("Thinnest copper", zone.min_width, change("min_width"), 1000)
        self._choice("Pads", PAD_CONNECTIONS, zone.connection, change("connection"))
        if zone.connection is not PadConnection.SOLID:
            self._length("Thermal gap", zone.thermal_gap, change("thermal_gap"), 1000)
            self._length("Spoke width", zone.spoke_width, change("spoke_width"), 1000)
        self._choice(
            "Isolated parts", {"Remove": Islands.REMOVE, "Keep": Islands.KEEP}, zone.islands, change("islands")
        )

        def rank(text: str) -> None:
            if text.strip().lstrip("-").isdecimal() and abs(int(text)) <= 1000:
                self._edit("Change zone", zone, priority=int(text))
            else:
                self.state.message.emit(f"“{text}” is not a whole number up to 1000", True)
            self._timer.start()

        self._text("Priority", str(zone.priority), rank).setToolTip(
            "Where zones overlap, the one with the higher number is filled first"
        )
        fill = self.state.fills.get(zone.id)
        if fill:
            text = f"{fill.area / 1e12:.1f} mm² in {plural(len(fill.pieces), 'piece')}" if fill.pieces else "Empty"
            self._info("Copper", text)

    def _several(self, objects: list) -> None:
        counts = [
            (sum(isinstance(o, kind) for o in objects), name)
            for kind, name in (
                (Component, "component"),
                (Trace, "trace"),
                (Via, "via"),
                (Zone, "zone"),
                (Outline, "outline"),
                (Cutout, "cut-out"),
                (SilkText, "text"),
            )
        ]
        detail = ", ".join(plural(n, name) for n, name in counts if n)
        self._heading(f"{len(objects)} objects selected", detail)
        copper = [o for o in objects if isinstance(o, (Trace, Via))]
        if copper:
            self._copper(copper)
        if texts := [o for o in objects if isinstance(o, SilkText)]:
            self._text_looks(texts, "Text layer" if copper else "Layer")
