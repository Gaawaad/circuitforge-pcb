"""Dock panels of the schematic workspace."""

from __future__ import annotations

from dataclasses import replace

from PySide6.QtCore import QSignalBlocker, QSize, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMenu,
    QPushButton,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import sheet_ops
from ..core.checks import Issue, Severity
from ..core.erc import RULES, pin_map_problems
from ..core.library import builtin_library
from ..core.schematic import Junction, Label, NoConnect, Symbol, SymbolDef, Wire
from ..core.symbols import search_symbols, symbol_library
from ..core.units import mm
from .panels import ID_ROLE, FormPanel
from .render import View
from .sheet_render import SheetRenderer
from .sheet_state import SheetState
from .state import AppState
from .theme import Palette
from .widgets import plural


class SheetExplorer(QTreeWidget):
    """Parts and nets of the schematic as a tree."""

    showRequested = Signal(str)  # object id, or "net:" and a name

    def __init__(self, state: AppState) -> None:
        super().__init__()
        self.state, self.sheet = state, state.sheet
        self.setHeaderHidden(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._open = {"project", "parts"}
        self._items: dict[str, QTreeWidgetItem] = {}
        self._updating = False
        self.itemExpanded.connect(lambda i: self._open.add(i.data(0, ID_ROLE)))
        self.itemCollapsed.connect(lambda i: self._open.discard(i.data(0, ID_ROLE)))
        self.itemSelectionChanged.connect(self._selected)
        self.itemDoubleClicked.connect(lambda i: self.showRequested.emit(i.data(0, ID_ROLE)))
        self.sheet.checked.connect(self.rebuild)
        state.projectChanged.connect(self.rebuild)
        self.sheet.selectionChanged.connect(self.sync)
        self.rebuild()

    def rebuild(self) -> None:
        self._updating = True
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
        parts = self.sheet.design.parts
        node = add(root, "parts", f"Parts ({len(parts)})")
        for s in parts:
            add(
                node, s.id, f"{s.ref}   {s.value or s.symbol.name}", f"{s.symbol.name}, {s.footprint or 'no footprint'}"
            )
        nets = [n for n in self.sheet.netlist.nets if n.pins and (n.named or len(n.pins) > 1)]
        node = add(root, "nets", f"Nets ({len(nets)})")
        for n in nets:
            add(node, f"net:{n.name}", f"{n.name} ({len(n.pins)})", ", ".join(p.label for p in n.pins))
        for key in self._open:
            if key in self._items:
                self._items[key].setExpanded(True)
        self.verticalScrollBar().setValue(scroll)
        self._updating = False
        self.sync()

    def sync(self) -> None:
        self._updating = True
        for key, item in self._items.items():
            item.setSelected(key in self.sheet.selection)
        self._updating = False

    def _selected(self) -> None:
        if self._updating:
            return
        keys = [i.data(0, ID_ROLE) for i in self.selectedItems()]
        self.sheet.select(k for k in keys if not k.startswith("net:"))
        net = next((k[4:] for k in keys if k.startswith("net:")), None)
        if net or self.sheet.highlight:
            self.sheet.set_highlight(net)


class SymbolPreview(QWidget):
    def __init__(self, renderer: SheetRenderer) -> None:
        super().__init__()
        self.renderer = renderer
        self.symbol: SymbolDef | None = None
        self.setMinimumHeight(130)
        self.setAccessibleName("Symbol preview")

    def sizeHint(self) -> QSize:
        return QSize(220, 170)

    def show_symbol(self, symbol: SymbolDef | None) -> None:
        self.symbol = symbol
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), self.renderer.color("paper"))
        if self.symbol:
            placed = Symbol("preview", f"{self.symbol.prefix}?", self.symbol.value, self.symbol, (0, 0))
            xs = [q.x for q in self.symbol.pins] + [self.symbol.body[0], self.symbol.body[2]]
            ys = [q.y for q in self.symbol.pins] + [self.symbol.body[1], self.symbol.body[3]]
            view = View()
            room = mm(3.5)  # for the reference and value
            view.fit((min(xs) - room, min(ys) - room, max(xs) + room, max(ys) + room), self.width(), self.height(), 6)
            self.renderer.draw_objects(p, view, [placed])


class SymbolLibrary(QWidget):
    placeRequested = Signal(object)

    def __init__(self, renderer: SheetRenderer) -> None:
        super().__init__()
        self.search = QLineEdit(placeholderText="Search symbols", clearButtonEnabled=True)
        self.tree = QTreeWidget()
        self.tree.setHeaderHidden(True)
        self.preview = SymbolPreview(renderer)
        self.details = QLabel(wordWrap=True)
        self.details.setProperty("role", "muted")
        self.button = QPushButton("Place on schematic")
        self.button.setEnabled(False)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(8, 8, 8, 8)
        layout.addWidget(self.search)
        layout.addWidget(self.tree, 1)
        layout.addWidget(self.preview)
        layout.addWidget(self.details)
        layout.addWidget(self.button)
        self.search.textChanged.connect(self.fill)
        self.tree.currentItemChanged.connect(self._changed)
        self.tree.itemActivated.connect(lambda _i: self._place())
        self.button.clicked.connect(self._place)
        self.fill("")

    def fill(self, text: str) -> None:
        self.tree.clear()
        groups: dict[str, QTreeWidgetItem] = {}
        for symbol in search_symbols(text):
            group = groups.get(symbol.category)
            if group is None:
                group = groups[symbol.category] = QTreeWidgetItem(self.tree, [symbol.category])
            item = QTreeWidgetItem(group, [symbol.name.replace("_", " ")])
            item.setData(0, ID_ROLE, symbol.name)
            item.setToolTip(0, symbol.description)
        for name, group in groups.items():
            group.setText(0, f"{name} ({group.childCount()})")
            group.setExpanded(bool(text.strip()))
        if text.strip() and groups:
            self.tree.setCurrentItem(next(iter(groups.values())).child(0))

    def current(self) -> SymbolDef | None:
        item = self.tree.currentItem()
        name = item.data(0, ID_ROLE) if item else None
        return symbol_library().get(name) if name else None

    def _changed(self) -> None:
        symbol = self.current()
        self.button.setEnabled(symbol is not None)
        self.preview.show_symbol(symbol)
        self.details.setText(symbol.description if symbol else "")

    def _place(self) -> None:
        if symbol := self.current():
            self.placeRequested.emit(symbol)


class SheetProperties(FormPanel):
    """Edits the selected symbols, labels or marks."""

    def __init__(self, state: AppState) -> None:
        self.sheet: SheetState = state.sheet
        sheet = state.sheet
        super().__init__(state, (sheet.changed, sheet.selectionChanged, sheet.checked, state.projectChanged))

    def _run(self, label: str, action) -> None:
        self.sheet.run(label, action)
        self._timer.start()  # shows the old value again when the new one was refused

    def _fill(self) -> None:
        objects = [o for k in self.sheet.selection if (o := self.sheet.design.objects.get(k)) is not None]
        if not objects:
            self._sheet()
        elif len(objects) == 1:
            obj = objects[0]
            if isinstance(obj, Symbol):
                self._power(obj) if obj.symbol.power else self._part(obj)
            elif isinstance(obj, Label):
                self._label(obj)
            else:
                self._mark(obj)
        else:
            self._several(objects)

    def _sheet(self) -> None:
        design = self.sheet.design
        info = self.state.board.info
        self._heading("Schematic", "Nothing is selected.")

        def edit(field: str, text: str) -> None:
            now = self.state.board.info
            self.state.run(f"Change {field}", {now.id: replace(now, **{field: text.strip()})})

        for name, field in (("Title", "title"), ("Revision", "revision"), ("Author", "author")):
            self._text(name, getattr(info, field), lambda t, f=field: edit(f, t))
        nets = sum(1 for n in self.sheet.netlist.nets if len(n.pins) > 1)
        self._info("Contents", f"{plural(len(design.parts), 'part')}, {plural(nets, 'net')}")

    def _placement(self, symbol: Symbol) -> None:
        turn = {f"{a}°": a for a in (0, 90, 180, 270)}
        self._choice(
            "Rotation",
            turn,
            symbol.rotation,
            lambda angle: self.sheet.rearrange(
                "Rotate",
                lambda: sheet_ops.rotate(self.sheet.design, [symbol.id], angle - symbol.rotation, self.state.follow),
            ),
        )

    def _part(self, part: Symbol) -> None:
        design = self.sheet.design
        self._heading(f"{part.ref}  {part.symbol.name.replace('_', ' ')}", part.symbol.description)
        self._text(
            "Reference",
            part.ref,
            lambda t: self._run("Change reference", lambda: sheet_ops.set_reference(design, part.id, t)),
        )
        self._text(
            "Value", part.value, lambda t: self._run("Change value", lambda: sheet_ops.set_value(design, part.id, t))
        )
        self._footprint([part])
        self._placement(part)
        self._pins(part)
        self._extra(part)

    def _footprint(self, parts: list[Symbol]) -> None:
        symbol = parts[0].symbol
        chosen = {p.footprint for p in parts}
        options: dict[str, object] = {"(none)": None}
        options.update((name, name) for name in symbol.footprints)
        fits = set(symbol.footprints)
        for name, footprint in builtin_library().items():
            if name not in fits and not pin_map_problems(parts[0], footprint):
                options[name] = name
        fits = {str(v) for v in options.values() if v}
        options.update((f"{name}  (pins differ)", name) for name in builtin_library() if name not in fits)
        for name in chosen - {None}:
            if name not in options.values():
                options[f"{name}  (not in the library)"] = name
        combo = self._choice(
            "Footprint",
            options,
            chosen.pop() if len(chosen) == 1 else "several",
            lambda name: self._run(
                "Change footprint", lambda: sheet_ops.set_footprint(self.sheet.design, [p.id for p in parts], name)
            ),
        )
        combo.setMaxVisibleItems(24)
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(10)

    def _pins(self, part: Symbol) -> None:
        footprint = builtin_library().get(part.footprint or "")
        table = self._table(len(part.symbol.pins), ["Pin", "Name", "Pad", "Net"], 3)
        table.setObjectName("Pins")
        if not any(p.name for p in part.symbol.pins):
            table.hideColumn(1)
        for row, pin in enumerate(part.symbol.pins):
            net = self.sheet.netlist.by_pin.get((part.id, pin.number))
            table.setItem(row, 0, QTableWidgetItem(pin.number))
            name = QTableWidgetItem(pin.name)
            name.setToolTip(f"Pin type: {pin.type.value}")
            table.setItem(row, 1, name)
            joined = net and (net.named or len(net.pins) > 1)
            table.setItem(row, 3, QTableWidgetItem(net.name if net and joined else "–"))
            pad = part.pad_for(pin.number)
            combo = QComboBox()
            combo.setToolTip("Footprint pad that this pin uses")
            pads = list(footprint.pad_numbers) if footprint else []
            combo.addItems(pads if pad in pads else [pad, *pads])
            combo.setCurrentText(pad)
            combo.activated.connect(
                lambda _i, c=combo, n=pin.number: self._run(
                    "Change pin mapping",
                    lambda: sheet_ops.set_pin_pad(self.sheet.design, part.id, n, c.currentText()),
                )
            )
            table.setCellWidget(row, 2, combo)
        self._form.addRow(table)

    def _extra(self, part: Symbol) -> None:
        note = QLabel("Properties such as manufacturer, part number or datasheet", wordWrap=True)
        note.setProperty("role", "muted")
        self._form.addRow(note)
        rows = [*part.properties, ("", "")]
        table = self._table(len(rows), ["Name", "Value"], 1)
        table.setObjectName("Extra")
        table.setEditTriggers(
            QAbstractItemView.EditTrigger.DoubleClicked
            | QAbstractItemView.EditTrigger.EditKeyPressed
            | QAbstractItemView.EditTrigger.AnyKeyPressed
            | QAbstractItemView.EditTrigger.SelectedClicked
        )
        table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectItems)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Interactive)
        for row, pair in enumerate(rows):
            for column, text in enumerate(pair):
                table.setItem(row, column, QTableWidgetItem(text))
        table.setMinimumHeight(32 * (len(rows) + 1))

        def commit(row: int, _column: int) -> None:
            pairs = [
                tuple(item.text() if (item := table.item(r, c)) else "" for c in (0, 1))
                for r in range(table.rowCount())
            ]
            if pairs[row][0].strip() or row < len(part.properties):
                self._run(
                    "Change properties",
                    lambda: sheet_ops.set_properties(self.sheet.design, part.id, [(a, b) for a, b in pairs]),
                )

        table.cellChanged.connect(commit)
        self._form.addRow(table)

    def _power(self, symbol: Symbol) -> None:
        self._heading(f"Power symbol {symbol.value}", "All power symbols and labels with the same name are connected.")
        self._text(
            "Net",
            symbol.value,
            lambda t: self._run("Change supply", lambda: sheet_ops.set_value(self.sheet.design, symbol.id, t)),
        )
        self._placement(symbol)

    def _label(self, label: Label) -> None:
        self._heading("Net label", "Labels with the same text are connected.")
        self._text(
            "Net",
            label.text,
            lambda t: self._run("Rename label", lambda: sheet_ops.set_label(self.sheet.design, label.id, t)),
        )
        self._choice(
            "Reads",
            {"To the right": 0, "Upwards": 90, "To the left": 180, "Downwards": 270},
            label.rotation,
            lambda angle: self._run("Rotate", {label.id: replace(label, rotation=angle)}),
        )

    def _mark(self, obj: object) -> None:
        net = self.sheet.netlist.by_object.get(obj.id)  # type: ignore[attr-defined]
        if isinstance(obj, Wire):
            self._heading("Wire")
            self._info("Net", net.name if net and net.name else "Not connected to a pin")
            if net and net.pins:
                self._info("Pins", ", ".join(p.label for p in net.pins))
        elif isinstance(obj, Junction):
            self._heading("Junction", "Joins the wires that cross here.")
        elif isinstance(obj, NoConnect):
            self._heading("No-connect mark", "The pin is left open on purpose.")

    def _several(self, objects: list) -> None:
        parts = [o for o in objects if isinstance(o, Symbol) and not o.symbol.power]
        rest = len(objects) - len(parts)
        detail = ", ".join(t for t in (plural(len(parts), "part"), plural(rest, "other object")) if t[0] != "0")
        self._heading(f"{len(objects)} objects selected", detail)
        if parts and len({p.symbol.name for p in parts}) == 1:
            values = {p.value for p in parts}
            ids = [p.id for p in parts]

            def change(text: str) -> None:
                self._run(
                    "Change values",
                    lambda: {k: v for i in ids for k, v in sheet_ops.set_value(self.sheet.design, i, text).items()},
                )

            self._text("Value", values.pop() if len(values) == 1 else "(several)", change)
            self._footprint(parts)


class ErcPanel(QWidget):
    """Results of the electrical rules check."""

    showRequested = Signal(object)  # Issue
    acceptRequested = Signal(object)  # Issue
    rulesRequested = Signal()

    def __init__(self, state: AppState, palette: Palette) -> None:
        super().__init__()
        self.sheet = state.sheet
        self.palette_ = palette
        self.events: list[str] = []  # recent application errors
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Type", "Message", "Rule"])
        self.tree.setRootIsDecorated(False)
        header = self.tree.header()
        header.setStretchLastSection(False)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.ResizeToContents)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.accept_button = QPushButton("Accept…")
        self.accept_button.setToolTip("Keep this violation and note the reason")
        self.restore_button = QPushButton("Stop accepting")
        self.restore_button.setToolTip("Report this violation again")
        self.rules_button = QPushButton("Rules…")
        self.rules_button.setToolTip("Choose how serious each rule is")
        column = QVBoxLayout()
        for button in (self.accept_button, self.restore_button, self.rules_button):
            column.addWidget(button)
        column.addStretch()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.addWidget(self.tree, 1)
        layout.addLayout(column)
        self.tree.itemClicked.connect(self._activated)
        self.tree.itemActivated.connect(self._activated)
        self.tree.currentItemChanged.connect(lambda *_: self._sync())
        self.tree.customContextMenuRequested.connect(self._menu)
        self.accept_button.clicked.connect(self._accept)
        self.restore_button.clicked.connect(self._restore)
        self.rules_button.clicked.connect(self.rulesRequested)
        self.sheet.checked.connect(self.rebuild)
        self.rebuild()

    def log_error(self, text: str) -> None:
        self.events = [text, *self.events][:20]
        self.rebuild()

    def rebuild(self) -> None:
        theme, erc = self.palette_.theme, self.sheet.erc
        colors = {Severity.ERROR: theme.error, Severity.WARNING: theme.warning, Severity.INFO: theme.muted}
        current = self.current()
        key = current[1] if current else None

        def add(kind: str, text: str, rule: str, color: str, data: tuple[Issue | None, str] | None) -> None:
            item = QTreeWidgetItem(self.tree, [kind, text, rule])
            item.setForeground(0, QBrush(QColor(color)))
            item.setForeground(2, QBrush(QColor(theme.muted)))
            item.setToolTip(1, text)
            item.setData(0, ID_ROLE, data)
            if data and data[1] == key:
                self.tree.setCurrentItem(item)

        with QSignalBlocker(self.tree):
            self.tree.clear()
            for text in self.events:
                add("Error", text, "Application", theme.error, None)
            for issue in erc.issues:
                add(
                    issue.severity.value,
                    issue.text,
                    RULES[issue.code].title,
                    colors[issue.severity],
                    (issue, issue.key),
                )
            for issue, accepted in erc.excluded:
                text = f"{issue.text}. Reason: {accepted.reason}"
                add("Accepted", text, RULES[issue.code].title, theme.muted, (issue, issue.key))
            for accepted in erc.unused:
                text = f"No longer occurs: {accepted.text}. Reason given: {accepted.reason}"
                add("Accepted", text, "", theme.muted, (None, accepted.key))
            if not self.tree.topLevelItemCount():
                empty = self.sheet.design.empty
                text = (
                    "Place symbols from the library to begin." if empty else "The electrical rules check found nothing."
                )
                add("", text, "", theme.muted, None)
        self._sync()

    def current(self) -> tuple[Issue | None, str] | None:
        item = self.tree.currentItem()
        return item.data(0, ID_ROLE) if item else None

    def _accepted(self, key: str) -> bool:
        return any(e.key == key for e in self.sheet.design.erc.exceptions)

    def _sync(self) -> None:
        now = self.current()
        accepted = bool(now and self._accepted(now[1]))
        self.accept_button.setEnabled(now is not None and not accepted)
        self.restore_button.setEnabled(accepted)

    def _activated(self, item: QTreeWidgetItem) -> None:
        data = item.data(0, ID_ROLE)
        if data and data[0]:
            self.showRequested.emit(data[0])

    def _accept(self) -> None:
        now = self.current()
        if now and now[0]:
            self.acceptRequested.emit(now[0])

    def _restore(self) -> None:
        if now := self.current():
            self.sheet.run("Stop accepting", lambda: sheet_ops.remove_exception(self.sheet.design, now[1]))

    def _menu(self, at) -> None:
        menu = QMenu(self)
        for button in (self.accept_button, self.restore_button):
            if button.isEnabled():
                menu.addAction(button.text(), button.click)
        menu.addAction("Rules…", self.rulesRequested)
        menu.addSeparator()
        menu.addAction("Copy all messages", self._copy)
        if self.events:
            menu.addAction("Clear application errors", lambda: (self.events.clear(), self.rebuild()))
        menu.exec(self.tree.viewport().mapToGlobal(at))
        menu.deleteLater()

    def _copy(self) -> None:
        rows = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        QApplication.clipboard().setText("\n".join("\t".join(r.text(c) for c in range(3)) for r in rows if r))

    def counts(self) -> str:
        issues = self.sheet.erc.issues
        errors = sum(i.severity is Severity.ERROR for i in issues)
        warnings = sum(i.severity is Severity.WARNING for i in issues)
        return f"{plural(errors, 'error')}, {plural(warnings, 'warning')}"
