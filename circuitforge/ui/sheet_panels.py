"""Dock panels of the schematic workspace."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace

from PySide6.QtCore import QSize, Signal
from PySide6.QtGui import QPainter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidgetItem,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import sheet_ops
from ..core.checks import CheckResult, Severity
from ..core.erc import RULES, pin_map_problems
from ..core.library import footprint_library
from ..core.schematic import Junction, Label, NoConnect, Symbol, SymbolDef, Wire, sheet_of
from ..core.symbols import own_symbols, search_symbols, symbol_library
from ..core.units import mm
from .issue_panel import IssuePanel
from .panels import GROUP_ROLE, ID_ROLE, FormPanel, OwnPartsRow, more_parts, refill
from .render import View
from .sheet_render import SheetRenderer
from .sheet_state import SheetState
from .state import AppState
from .theme import Palette
from .widgets import plural

#: Stands for the search in the list of footprints.
FIND = object()


class SheetExplorer(QTreeWidget):
    """Parts and nets of the schematic as a tree."""

    showRequested = Signal(str)  # object id, or "net:" and a name

    def __init__(self, state: AppState) -> None:
        super().__init__()
        self.state, self.sheet = state, state.sheet
        self.setHeaderHidden(True)
        self.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self._open = {"project", "sheets", "parts"}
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
        design = self.sheet.design
        parts = design.parts
        several = len(design.sheets) > 1
        if several:
            node = add(root, "sheets", f"Sheets ({len(design.sheets)})")
            for page in design.sheets:
                count = sum(s.sheet == page.id for s in parts)
                add(node, f"page:{page.id}", f"{page.name} ({count})", "Double-click to show this sheet")
        node = add(root, "parts", f"Parts ({len(parts)})")
        for s in parts:
            where = f", on {design.sheet_name(s.sheet)}" if several else ""
            tip = f"{s.symbol.name}, {s.footprint or 'no footprint'}{where}"
            add(node, s.id, f"{s.ref}   {s.value or s.symbol.name}", tip)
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
        self.sheet.select(k for k in keys if not k.startswith(("net:", "page:")))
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
    newRequested = Signal()
    editRequested = Signal(object)
    deleteRequested = Signal(object)
    findRequested = Signal(str)
    kind = SymbolDef
    wanted = ""

    def refill(self) -> None:
        refill(self)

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
        layout.addWidget(more_parts(self))
        layout.addWidget(self.preview)
        layout.addWidget(self.details)
        layout.addWidget(self.button)
        self.own = OwnPartsRow(self, "symbol")
        layout.addLayout(self.own)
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
                group.setData(0, GROUP_ROLE, symbol.category)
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
        own = symbol is not None and symbol.name in own_symbols()
        self.own.show_part(symbol, own)
        texts = [symbol.description if symbol else "", "Your own symbol" if own else ""]
        self.details.setText(". ".join(t for t in texts if t))

    def _place(self) -> None:
        if symbol := self.current():
            self.placeRequested.emit(symbol)


class SheetProperties(FormPanel):
    """Edits the selected symbols, labels or marks."""

    findRequested = Signal(object)  # ids of the parts that want another footprint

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
        if len(design.sheets) > 1:
            page = self.sheet.page
            self._text(
                "Sheet",
                design.sheet_name(page),
                lambda t: self._run("Rename sheet", lambda: sheet_ops.rename_sheet(self.sheet.design, page, t)),
            )
            here = sum(s.sheet == page for s in design.parts)
            self._info("On this sheet", plural(here, "part"))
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

    def _on_sheet(self, ids: list[str], page: str) -> None:
        """Which sheet parts are on, and moving them to another one."""
        design = self.sheet.design
        if len(design.sheets) == 1:
            return
        self._choice(
            "Sheet",
            {s.name: s.id for s in design.sheets},
            page,
            lambda key: key != page and self._move(ids, key),
        )

    def _move(self, ids: list[str], key: str) -> None:
        self._run("Move to another sheet", lambda: sheet_ops.move_to_sheet(self.sheet.design, ids, key))
        objects = self.sheet.design.objects
        self.sheet.select(k for k in ids if sheet_of(objects.get(k)) == key)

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
        self._on_sheet([part.id], part.sheet)
        self._placement(part)
        self._pins(part)
        self._extra(part)

    def _footprint(self, parts: list[Symbol]) -> None:
        symbol = parts[0].symbol
        chosen = {p.footprint for p in parts}
        options: dict[str, object] = {"(none)": None}
        options.update((name, name) for name in symbol.footprints)
        fits = set(symbol.footprints)
        for name, footprint in self.sheet.library().items():
            if name not in fits and not pin_map_problems(parts[0], footprint):
                options[name] = name
        fits = {str(v) for v in options.values() if v}
        options.update((f"{name}  (pins differ)", name) for name in footprint_library() if name not in fits)
        for name in chosen - {None}:
            if name not in options.values():
                options[f"{name}  (not in the library)"] = name
        options["Find another footprint…"] = FIND
        combo = self._choice(
            "Footprint",
            options,
            chosen.pop() if len(chosen) == 1 else "several",
            lambda name: self._change_footprint(parts, name),
        )
        combo.setMaxVisibleItems(24)
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(10)

    def _change_footprint(self, parts: list[Symbol], name: object) -> None:
        ids = [p.id for p in parts]
        if name is FIND:
            self.rebuild()  # the box shows the footprint again, whatever is chosen in the other window
            self.findRequested.emit(ids)
            return
        if isinstance(name, str):
            self.state.ensure_footprint(name)
        self._run("Change footprint", lambda: sheet_ops.set_footprint(self.sheet.design, ids, name))

    def _pins(self, part: Symbol) -> None:
        footprint = self.sheet.library().get(part.footprint or "")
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
        self._heading(
            f"Power symbol {symbol.value}",
            "All power symbols and labels with the same name are connected, on all sheets.",
        )
        self._text(
            "Net",
            symbol.value,
            lambda t: self._run("Change supply", lambda: sheet_ops.set_value(self.sheet.design, symbol.id, t)),
        )
        self._placement(symbol)

    def _label(self, label: Label) -> None:
        self._heading("Net label", "Labels with the same text are connected, on all sheets.")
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
        if parts:
            self._on_sheet([o.id for o in objects], parts[0].sheet)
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


class ErcPanel(IssuePanel):
    """Results of the electrical rules check."""

    def __init__(self, state: AppState, palette: Palette) -> None:
        self.sheet = state.sheet
        super().__init__(palette, RULES)
        self.force_button.hide()  # nothing has to make room in a schematic
        self.sheet.checked.connect(self.rebuild)
        self.rebuild()

    def result(self) -> CheckResult:
        return self.sheet.erc

    def accepted_keys(self) -> Collection[str]:
        return {e.key for e in self.sheet.design.erc.exceptions}

    def empty_text(self) -> str:
        if self.sheet.design.empty:
            return "Place symbols from the library to begin."
        return "The electrical rules check found nothing."

    def counts(self) -> str:
        erc = self.sheet.erc
        return f"{plural(erc.count(Severity.ERROR), 'error')}, {plural(erc.count(Severity.WARNING), 'warning')}"
