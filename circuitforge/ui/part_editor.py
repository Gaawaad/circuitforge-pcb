"""The windows in which symbols and footprints are drawn."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QSignalBlocker, Qt, QTimer, Signal
from PySide6.QtGui import QAction, QActionGroup, QCloseEvent, QColor, QKeySequence
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QStyledItemDelegate,
    QTableWidget,
    QTableWidgetItem,
    QToolBar,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from ..core import part_model as pm
from ..core.checks import Severity
from ..core.library import footprint_library
from ..core.model import FootprintDef, PadKind, PadShape
from ..core.ops import OperationError
from ..core.part_model import DrawItem, FootprintModel, PadItem, PinItem, SymbolModel
from ..core.schematic import GRID, PinType, SymbolDef
from ..core.units import mil, mm
from ..core.user_library import Part
from .panels import ID_ROLE, FormPanel
from .part_canvas import FootprintCanvas, PartCanvas, PartState, SymbolCanvas
from .part_dialogs import RepeatDialog
from .part_tools import PART_TOOLS
from .theme import icon
from .widgets import ChoiceCombo, plural

if TYPE_CHECKING:
    from .main_window import MainWindow

PAD_KINDS = {
    "Surface mount": PadKind.SMD,
    "Through hole": PadKind.THROUGH,
    "Surface mount, other side": PadKind.BACK,
    "Hole without copper": PadKind.HOLE,
}
PAD_SHAPES = {
    "Rounded rectangle": PadShape.ROUNDRECT,
    "Rectangle": PadShape.RECT,
    "Oval": PadShape.OVAL,
    "Circle": PadShape.CIRCLE,
}
#: The side of the symbol that a pin is on, by the direction in which it points.
PIN_SIDES = {"Left of the body": 0, "Right of the body": 180, "Above the body": 270, "Below the body": 90}
FOOTPRINT_GRIDS = [mm(v) for v in (0.05, 0.1, 0.25, 0.5, 1.0)] + [mil(v) for v in (25, 50, 100)]
SYMBOL_GRIDS = [GRID // 4, GRID // 2, GRID]
SEVERAL = object()


def common(values: list) -> Any:
    """The value that all have, or SEVERAL."""
    return values[0] if all(v == values[0] for v in values) else SEVERAL


class PartForm(FormPanel):
    """Edits what is selected, or the description of the part while nothing is."""

    def __init__(self, editor: PartEditor) -> None:
        self.editor, self.model = editor, editor.model
        super().__init__(editor.state, (self.model.changed, self.model.selectionChanged, editor.state.optionsChanged))

    def _run(self, label: str, action: Any) -> None:
        self.model.run(label, action)
        self._timer.start()  # shows the old value again when the new one was refused

    def _info_edit(self, **values: Any) -> None:
        self._run("Change description", pm.edit_info(self.model.design, **values))

    def _fill(self) -> None:
        chosen = self.model.selected()
        kinds = {type(i) for i in chosen}
        if not chosen:
            self._description()
        elif kinds == {PadItem}:
            self._pads([i.pad for i in chosen])
        elif kinds == {PinItem}:
            self._pins([i.pin for i in chosen])
        elif kinds == {DrawItem}:
            self._drawings(chosen)
        else:
            self._heading(f"{len(chosen)} objects selected", "Select only one kind to change its properties.")

    # -- fields for one or several objects --------------------------------

    def _shared_length(self, name: str, values: list[int], apply: Callable[[int], None], minimum: int | None = None):
        value = common(values)
        edit = self._length(name, values[0], apply, minimum)
        if value is SEVERAL:
            edit.show_text("(several)")
        return edit

    def _shared_choice(self, name: str, options: dict, values: list, apply: Callable) -> ChoiceCombo:
        return self._choice(name, options, common(values), apply)

    def _check(self, text: str, on: bool, apply: Callable[[bool], None]) -> QCheckBox:
        box = QCheckBox(text)
        box.setObjectName(text)
        box.setChecked(on)
        box.toggled.connect(apply)
        self._form.addRow(box)
        return box

    # -- the part ---------------------------------------------------------

    def _description(self) -> None:
        info = self.model.design.info
        self._heading("Description")
        self._text("Name", info.name, lambda t: self._info_edit(name=t))
        self._text("Category", info.category, lambda t: self._info_edit(category=t))
        self._text("Description", info.description, lambda t: self._info_edit(description=t))
        if isinstance(self.model.design, FootprintModel):
            self._reference(info.prefix)
            self._courtyard()
        else:
            self._symbol(info)

    def _reference(self, prefix: str) -> None:
        edit = self._text("Reference letter", prefix, lambda t: self._info_edit(prefix=t))
        edit.setToolTip("What references of such parts begin with, such as R, C, U or J")

    def _courtyard(self) -> None:
        info, box = self.model.design.info, self.model.design.courtyard()
        self._check(
            "Work out the courtyard from the drawing",
            info.courtyard is None,
            lambda on: self._info_edit(courtyard=None if on else box),
        ).setToolTip("The courtyard is the room that the part needs. Other parts may not reach into it")
        for i, name in enumerate(("Left edge", "Lower edge", "Right edge", "Upper edge")):
            if info.courtyard is None:
                self._info(name, self.state.fmt(box[i]))
                continue

            def change(value: int, i: int = i) -> None:
                new = [*box[:i], value, *box[i + 1 :]]
                if new[0] >= new[2] or new[1] >= new[3]:
                    self.model.message.emit("The courtyard would have no area", True)
                    self._timer.start()
                    return
                self._info_edit(courtyard=tuple(new))

            self._length(name, box[i], change)

    def _symbol(self, info: pm.SymbolInfo) -> None:
        if not info.power:
            self._reference(info.prefix)
        value = self._text("Value", info.value, lambda t: self._info_edit(value=t))
        value.setToolTip("The net that a power symbol names" if info.power else "The value that new parts start with")
        self._check("Power symbol", info.power, lambda on: self._info_edit(power=on)).setToolTip(
            "Names its net after its value, as GND and VCC do, and is not a part"
        )
        if info.power:
            return
        self._check("Show pin numbers and names", info.show_pins, lambda on: self._info_edit(show_pins=on))
        if info.show_pins:
            shown = self.model.design.build().names_shown
            self._check("Show pin names", shown, lambda on: self._info_edit(show_names=on))
        self._footprints(info.footprints)

    def _footprints(self, names: tuple[str, ...]) -> None:
        note = QLabel("Footprints for this symbol, the usual one first", wordWrap=True)
        note.setProperty("role", "muted")
        self._form.addRow(note)
        for name in names:
            row = QHBoxLayout()
            label = QLabel(name, wordWrap=True)
            first, remove = QPushButton("First"), QPushButton("Remove")
            first.setEnabled(name != names[0])
            others = tuple(n for n in names if n != name)
            first.clicked.connect(lambda _c=False, n=name, o=others: self._info_edit(footprints=(n, *o)))
            remove.clicked.connect(lambda _c=False, o=others: self._info_edit(footprints=o))
            row.addWidget(label, 1)
            row.addWidget(first)
            row.addWidget(remove)
            self._form.addRow(row)
        pins = {i.pin.number for i in self.model.design.pins}
        library = footprint_library()
        fits = [n for n, f in library.items() if pins and pins <= set(f.pad_numbers) and n not in names]
        fits.sort(key=lambda n: len(library[n].pad_numbers) - len(pins))
        rest = [n for n in library if n not in fits and n not in names]
        options: dict[str, object] = {"Add a footprint…": None, **{n: n for n in fits}}
        options.update((f"{n}  (pins differ)", n) for n in rest)
        combo = self._choice("Add", options, None, lambda n: self._info_edit(footprints=(*names, n)) if n else None)
        combo.setMaxVisibleItems(24)
        combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        combo.setMinimumContentsLength(10)

    # -- objects ----------------------------------------------------------

    def _pads(self, pads: list) -> None:
        def edit(**values: Any) -> None:
            ids = set(self.model.selection)
            self._run(
                "Change pad" if len(ids) == 1 else "Change pads", lambda: pm.edit_pads(self.model.design, ids, **values)
            )

        one = pads[0] if len(pads) == 1 else None
        self._heading(f"Pad {one.number}".strip() if one else f"{len(pads)} pads selected")
        kinds = {p.kind for p in pads}
        if one and one.kind is not PadKind.HOLE:
            self._text("Number", one.number, lambda t: edit(number=t.strip()))
            self._text("Name", one.name, lambda t: edit(name=t.strip()))
        self._shared_choice("Type", PAD_KINDS, [p.kind for p in pads], lambda k: edit(kind=k))
        self._shared_length("X", [p.x for p in pads], lambda v: edit(x=v))
        self._shared_length("Y", [p.y for p in pads], lambda v: edit(y=v))
        if PadKind.HOLE not in kinds:
            self._shared_choice("Shape", PAD_SHAPES, [p.shape for p in pads], lambda s: edit(shape=s))
            self._shared_length("Width", [p.width for p in pads], lambda v: edit(width=v), 1)
            self._shared_length("Height", [p.height for p in pads], lambda v: edit(height=v), 1)
        if kinds <= {PadKind.HOLE, PadKind.THROUGH}:
            self._shared_length("Hole", [p.drill for p in pads], lambda v: edit(drill=v), 1)
        if PadKind.HOLE not in kinds:
            turn = common([p.rotation for p in pads])

            def rotate(text: str) -> None:
                try:
                    angle = float(text.replace("°", "").replace(",", "."))
                    if not -360 <= angle <= 360:
                        raise ValueError
                except ValueError:
                    self.model.message.emit("Type an angle in degrees", True)
                    self._timer.start()
                    return
                edit(rotation=round(angle % 360, 3) % 360)

            self._text("Rotation", "(several)" if turn is SEVERAL else f"{turn:g}°", rotate)

    def _pins(self, pins: list) -> None:
        def edit(**values: Any) -> None:
            ids = set(self.model.selection)
            self._run(
                "Change pin" if len(ids) == 1 else "Change pins", lambda: pm.edit_pins(self.model.design, ids, **values)
            )

        one = pins[0] if len(pins) == 1 else None
        self._heading(f"Pin {one.number}" if one else f"{len(pins)} pins selected")
        if one:
            self._text("Number", one.number, lambda t: edit(number=t.strip()))
            self._text("Name", one.name, lambda t: edit(name=t.strip()))
        self._shared_choice(
            "Type", {t.value.capitalize(): t for t in PinType}, [p.type for p in pins], lambda t: edit(type=t)
        )
        self._shared_choice("Side", PIN_SIDES, [p.angle for p in pins], lambda a: edit(angle=a))
        self._shared_length("Length", [p.length for p in pins], lambda v: edit(length=v), 0)

        def on_grid(value: int) -> int:
            return round(value / GRID) * GRID

        self._shared_length("X", [p.x for p in pins], lambda v: edit(x=on_grid(v)))
        self._shared_length("Y", [p.y for p in pins], lambda v: edit(y=on_grid(v)))

    def _drawings(self, items: list[DrawItem]) -> None:
        def edit(**values: Any) -> None:
            ids = set(self.model.selection)
            self._run("Change drawing", lambda: pm.edit_drawings(self.model.design, ids, **values))

        one = items[0] if len(items) == 1 else None
        if one and one.radius:
            x, y = one.points[0]
            self._heading("Circle")
            self._length("X", x, lambda v: edit(points=((v, y),)))
            self._length("Y", y, lambda v: edit(points=((x, v),)))
            self._length("Radius", one.radius, lambda v: edit(radius=v), 1)
        elif one:
            closed = len(one.points) > 3 and one.points[0] == one.points[-1]
            self._heading("Closed shape" if closed else "Line", "Drag a corner to move it.")
        else:
            self._heading(f"{plural(len(items), 'drawing')} selected")
        if isinstance(self.model.design, SymbolModel):
            box = self._check("Filled", all(i.filled for i in items), lambda on: edit(filled=on))
            box.setToolTip("Filled with the colour of the lines, as the arrow of a transistor")


class _TypeDelegate(QStyledItemDelegate):
    """Offers the types of pins as a list."""

    def createEditor(self, parent, _option, _index) -> QWidget:
        combo = QComboBox(parent)
        combo.addItems([t.value for t in PinType])
        combo.activated.connect(lambda _i: self.commitData.emit(combo))
        return combo

    def setEditorData(self, editor, index) -> None:
        editor.setCurrentText(index.data())

    def setModelData(self, editor, model, index) -> None:
        model.setData(index, editor.currentText())


class PartTable(QTableWidget):
    """All pads or pins, to number and name them quickly."""

    def __init__(self, model: PartState, pins: bool) -> None:
        headers = ["Pin", "Name", "Type"] if pins else ["Pad", "Name"]
        super().__init__(0, len(headers))
        self.model_, self.pins = model, pins
        self.setObjectName("Parts")
        self.setHorizontalHeaderLabels(headers)
        self.verticalHeader().hide()
        self.verticalHeader().setDefaultSectionSize(24)
        self.setShowGrid(False)
        self.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        if pins:
            self.setItemDelegateForColumn(2, _TypeDelegate(self))
        self.itemSelectionChanged.connect(self._selected)
        self.cellChanged.connect(self._edited)
        model.changed.connect(self.sync)
        model.selectionChanged.connect(self._show_selection)
        self.sync()

    def _items(self) -> list:
        design = self.model_.design
        return design.pins if self.pins else [i for i in design.pads if i.pad.kind is not PadKind.HOLE]

    def sync(self) -> None:
        items = self._items()
        with QSignalBlocker(self):
            if self.rowCount() != len(items):
                self.setRowCount(len(items))
            for row, item in enumerate(items):
                part = item.pin if self.pins else item.pad
                texts = [part.number, part.name, *([part.type.value] if self.pins else [])]
                for column, text in enumerate(texts):
                    cell = self.item(row, column)
                    if cell is None:
                        cell = QTableWidgetItem()
                        self.setItem(row, column, cell)
                    if cell.text() != text:
                        cell.setText(text)
                    cell.setData(ID_ROLE, item.id)
        self._show_selection()

    def _show_selection(self) -> None:
        with QSignalBlocker(self):
            for row in range(self.rowCount()):
                on = self.item(row, 0).data(ID_ROLE) in self.model_.selection
                for column in range(self.columnCount()):
                    self.item(row, column).setSelected(on)

    def _selected(self) -> None:
        self.model_.select({i.data(ID_ROLE) for i in self.selectedItems()})

    def _edited(self, row: int, column: int) -> None:
        cell = self.item(row, column)
        field = ("number", "name", "type")[column]
        text = cell.text().strip()
        value: object = PinType(text) if field == "type" else text
        edit = pm.edit_pins if self.pins else pm.edit_pads
        self.model_.run(
            "Change pin" if self.pins else "Change pad",
            edit(self.model_.design, [cell.data(ID_ROLE)], **{field: value}),
        )
        self.sync()


class PartEditor(QWidget):
    """A window for one symbol or one footprint. Nothing reaches the library before Save."""

    #: the part, and the parts of the design that it was opened from
    saveRequested = Signal(object, object)
    kind: type = FootprintDef
    noun = "footprint"
    tools: tuple[str, ...] = ()

    canvas: PartCanvas

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window, Qt.WindowType.Window)
        self.state, self.colors = window.state, window.colors
        self.original: str | None = None  # name in the library of the part that is being changed
        self.users: tuple[str, ...] = ()
        self.model = PartState(self._empty())
        self._icons: list[tuple[str, QAction]] = []
        self.actions_: dict[str, QAction] = {}
        self._build(window)
        self.model.message.connect(self.show_message)
        self.state.message.connect(self._other_message)
        self.model.changed.connect(self._refresh)
        self.model.selectionChanged.connect(self._refresh)
        self.canvas.toolChanged.connect(self._tool_changed)
        self.canvas.cursorMoved.connect(self._show_position)
        self.canvas.menuRequested.connect(self._menu)
        self.resize(1120, 740)
        self.restyle()
        self._refresh()

    # -- for the two kinds ------------------------------------------------

    def _empty(self) -> pm.PartModel:
        raise NotImplementedError

    def _model_of(self, part: Any) -> pm.PartModel:
        raise NotImplementedError

    def _canvas(self, window: MainWindow) -> PartCanvas:
        raise NotImplementedError

    def _grids(self) -> list[int]:
        raise NotImplementedError

    # -- construction -----------------------------------------------------

    def _build(self, window: MainWindow) -> None:
        self.canvas = self._canvas(window)
        self.bar = QToolBar()
        self.group = QActionGroup(self)
        add = self._action
        add("save", "Save to my library", self.save, "Ctrl+S", "save").setIconText("Save to my library")
        button = self.bar.widgetForAction(self.actions_["save"])
        if isinstance(button, QToolButton):
            button.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.bar.addSeparator()
        add("undo", "Undo", self.model.undo, "Ctrl+Z", "undo")
        add("redo", "Redo", self.model.redo, ["Ctrl+Y", "Ctrl+Shift+Z"], "redo")
        self.bar.addSeparator()
        for key, text, shortcut in (
            ("select", "Select and move", "S"),
            ("pad", "Place pads", "P"),
            ("pin", "Place pins", "P"),
            ("line", "Draw lines", "L"),
            ("rect", "Draw a rectangle", "B"),
            ("circle", "Draw a circle", "C"),
            ("arc", "Draw an arc", "A"),
        ):
            if key in self.tools:
                action = add(f"tool_{key}", text, lambda k=key: self.use_tool(k), shortcut, key)
                action.setCheckable(True)
                self.group.addAction(action)
        self.actions_["tool_select"].setChecked(True)
        self.bar.addSeparator()
        add("rotate", "Rotate 90° left", lambda: self.rotate(90), "R", "rotate")
        add("mirror", "Mirror left to right", self.mirror, "F", "flip")
        add("repeat", "Repeat at equal distances…", self.repeat, "Ctrl+D", "repeat")
        add("delete", "Delete", self.delete, "Del", "delete")
        self.bar.addSeparator()
        add("fit", "Fit to window", self.canvas.zoom_fit, ["Home", "Ctrl+0"], "fit")
        self.bar.addWidget(QLabel("  Grid "))
        self.grid = ChoiceCombo({}, None)
        self.grid.setToolTip(
            "Distance of the points that the mouse snaps to. Pins always stay on the grid of the schematic"
        )
        self.grid.picked.connect(self.canvas.set_grid)
        self._fill_grids()
        self.state.optionsChanged.connect(self._fill_grids)
        self.bar.addWidget(self.grid)
        for key, slot, shortcut in (
            ("rotate_cw", lambda: self.rotate(-90), "Shift+R"),
            ("select_all", self.select_all, "Ctrl+A"),
            ("cancel", self.canvas.escape, "Esc"),
            ("zoom_in", lambda: self.canvas.zoom(1.4), "+"),
            ("zoom_out", lambda: self.canvas.zoom(1 / 1.4), "-"),
        ):
            add(key, key, slot, shortcut, None, False)
        for name, dx, dy in (("Left", -1, 0), ("Right", 1, 0), ("Up", 0, 1), ("Down", 0, -1)):
            # Only on the drawing, because tables and fields need the arrows themselves.
            action = add(f"nudge_{name}", name, lambda x=dx, y=dy: self.nudge(x, y), name, None, False)
            action.setShortcutContext(Qt.ShortcutContext.WidgetShortcut)
            self.removeAction(action)
            self.canvas.addAction(action)

        self.form = PartForm(self)
        self.table = PartTable(self.model, self.kind is SymbolDef)
        self.issues = QListWidget()
        self.issues.setAccessibleName("Problems")
        self.issues.setWordWrap(True)
        self.issues.setMaximumHeight(110)
        self.issues.itemClicked.connect(lambda i: self.model.select(i.data(ID_ROLE)))
        side = QSplitter(Qt.Orientation.Vertical)
        side.addWidget(self.form)
        side.addWidget(self.table)
        side.addWidget(self.issues)
        side.setSizes([380, 220, 90])
        split = QSplitter()
        split.addWidget(self.canvas)
        split.addWidget(side)
        split.setStretchFactor(0, 1)
        split.setSizes([780, 340])
        self.hint, self.position = QLabel(), QLabel()
        self.hint.setMinimumWidth(10)
        foot = QHBoxLayout()
        foot.setContentsMargins(8, 3, 8, 3)
        foot.addWidget(self.hint, 1)
        foot.addWidget(self.position)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self.bar)
        layout.addWidget(split, 1)
        layout.addLayout(foot)
        self._check_timer = QTimer(self, singleShot=True, interval=0)
        self._check_timer.timeout.connect(self.check_now)

    def _action(self, key: str, text: str, slot, shortcut=None, icon_name=None, on_bar: bool = True) -> QAction:
        action = QAction(text, self)
        keys = [shortcut] if isinstance(shortcut, str) else shortcut or []
        action.setShortcuts([QKeySequence(k) for k in keys])
        action.setToolTip(f"{text.rstrip('…')}{f' ({keys[0]})' if keys else ''}")
        action.triggered.connect(lambda _c=False: slot())
        if icon_name:
            self._icons.append((icon_name, action))
        self.actions_[key] = action
        self.addAction(action)
        if on_bar:
            self.bar.addAction(action)
        return action

    def _fill_grids(self) -> None:
        with QSignalBlocker(self.grid):
            self.grid.set_options({self.state.fmt(g): g for g in self._grids()}, self.canvas.grid)

    def restyle(self) -> None:
        for name, action in self._icons:
            action.setIcon(icon(name, self.colors.theme))
        self.canvas.restyle()
        self._check_timer.start()

    # -- the open part ----------------------------------------------------

    def open(self, part: Part | None, original: str | None = None, users: tuple[str, ...] = ()) -> None:
        """Show a part. ``original`` is its name if it is in the user's library already."""
        self.original, self.users = original, users
        self.model.open(self._model_of(part) if part else self._empty())
        self.canvas.reset()
        self.show()
        self.raise_()
        self.activateWindow()
        self.canvas.setFocus()

    @property
    def dirty(self) -> bool:
        return self.model.doc.dirty

    def mark_new(self) -> None:
        """The part is not in the library yet, so closing the window would lose it."""
        self.model.doc.mark_unsaved()
        self._refresh()

    def saved(self, name: str) -> None:
        self.original = name
        self.model.doc.mark_saved()
        self._refresh()

    def _leave_field(self) -> None:
        """Takes over what is being typed in a field."""
        self.canvas.setFocus()

    def save(self) -> bool:
        self._leave_field()
        self.canvas.tool.cancel()
        errors = [p for p in self.model.design.problems() if p.severity is Severity.ERROR]
        if errors:
            self.model.select(errors[0].objects)
            self.show_message(f"Not saved: {errors[0].text}", True)
            return False
        self.saveRequested.emit(self.model.design.build(), self.users)
        return not self.dirty

    def confirm_discard(self) -> bool:
        """Offer to save unsaved work. False means the user wants to stay."""
        self._leave_field()
        if not self.dirty or not self.isVisible():
            return True
        buttons = QMessageBox.StandardButton
        answer = QMessageBox.question(
            self,
            "Unsaved changes",
            f"Save the {self.noun} {self.model.design.info.name} to your library?",
            buttons.Save | buttons.Discard | buttons.Cancel,
            buttons.Save,
        )
        if answer == buttons.Save:
            return self.save()
        return answer == buttons.Discard

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.confirm_discard():
            event.accept()
        else:
            event.ignore()

    # -- editing ----------------------------------------------------------

    def use_tool(self, key: str) -> None:
        self.canvas.set_tool(PART_TOOLS[key](self.canvas))
        self.canvas.setFocus()

    def _tool_takes(self, name: str) -> bool:
        taken = self.canvas.tool.command(name)
        if taken:
            self.canvas.update()
        return taken

    def _step(self) -> int:
        pins = any(isinstance(i, PinItem) for i in self.model.selected())
        return GRID if pins else self.canvas.grid

    def rotate(self, degrees: int) -> None:
        if not self._tool_takes("rotate" if degrees > 0 else "rotate_cw") and self.model.selection:
            self.model.run("Rotate", pm.rotate(self.model.design, self.model.selection, degrees, self._step()))

    def mirror(self) -> None:
        if not self._tool_takes("flip") and self.model.selection:
            self.model.run("Mirror", pm.mirror(self.model.design, self.model.selection, self._step()))

    def delete(self) -> None:
        if not self._tool_takes("delete") and self.model.selection:
            self.model.run("Delete", pm.delete(self.model.design, self.model.selection))

    def nudge(self, x: int, y: int) -> None:
        if not self._tool_takes("nudge") and self.model.selection:
            step = self._step()
            key = f"nudge {sorted(self.model.selection)}"
            self.model.run("Nudge", pm.move(self.model.design, self.model.selection, x * step, y * step), key)

    def select_all(self) -> None:
        if not self._tool_takes("select_all"):
            self.model.select(self.model.design.objects)

    def repeat(self) -> None:
        if self._tool_takes("repeat"):
            return
        if not self.model.selection:
            self.show_message("Select what should be repeated first", True)
            return
        dialog = RepeatDialog(self.state, self._step(), self.kind is SymbolDef, self)
        if dialog.exec():
            self.repeat_by(*dialog.values)

    def repeat_by(self, times: int, dx: int, dy: int) -> None:
        try:
            ids, changes = pm.repeat(self.model.design, self.model.selection, times, dx, dy)
        except OperationError as exc:
            self.show_message(str(exc), True)
            return
        if self.model.run("Repeat", changes):
            self.model.select(self.model.selection | set(ids))
            self.canvas.zoom_fit()

    def _menu(self, e, at) -> None:
        hits = self.canvas.hits(e.raw)
        if hits and not any(h.id in self.model.selection for h in hits):
            self.model.select({hits[0].id})
        menu = QMenu(self)
        keys = ("rotate", "mirror", "repeat", "delete") if self.model.selection else ("fit",)
        for key in keys:
            menu.addAction(self.actions_[key])
        menu.exec(at)
        menu.deleteLater()

    # -- keeping the window in step ---------------------------------------

    def _refresh(self) -> None:
        name = self.model.design.info.name or f"New {self.noun}"
        self.setWindowTitle(f"{name}[*] – {self.noun.capitalize()} editor")
        self.setWindowModified(self.dirty)
        doc, some = self.model.doc, bool(self.model.selection)
        for key, label in (("undo", doc.undo_label), ("redo", doc.redo_label)):
            self.actions_[key].setEnabled(label is not None)
        for key in ("mirror", "repeat", "delete"):
            self.actions_[key].setEnabled(some)
        self._check_timer.start()

    def check_now(self) -> None:
        self._check_timer.stop()
        found = self.model.design.problems()
        self.issues.clear()
        theme = self.colors.theme
        for problem in found:
            item = QListWidgetItem(problem.text)
            error = problem.severity is Severity.ERROR
            item.setForeground(QColor(theme.error if error else theme.warning))
            item.setToolTip("Has to be solved before the part can be saved" if error else "Worth a look")
            item.setData(ID_ROLE, list(problem.objects))
            self.issues.addItem(item)
        if not found:
            item = QListWidgetItem("No problems found")
            item.setForeground(QColor(theme.muted))
            item.setData(ID_ROLE, [])
            self.issues.addItem(item)

    def _tool_changed(self, name: str) -> None:
        self.actions_[f"tool_{name}"].setChecked(True)
        self.show_message(self.canvas.tool.hint, False)

    def _show_position(self, point, reference) -> None:
        if point is None:
            self.position.clear()
            return
        f = self.state.fmt
        text = f"X {f(point[0])}   Y {f(point[1])}"
        if reference:
            text = f"ΔX {f(point[0] - reference[0])}   ΔY {f(point[1] - reference[1])}   {text}"
        self.position.setText(text)

    def _other_message(self, text: str, error: bool) -> None:
        """Fields report wrong input to the program; here it belongs to this window."""
        if error and self.isActiveWindow():
            self.show_message(text, True)

    def show_message(self, text: str, error: bool) -> None:
        color = self.colors.theme.error if error else self.colors.theme.muted
        self.hint.setStyleSheet(f"color: {color};")
        self.hint.setText(text)
        self.hint.setToolTip(text)


class FootprintEditor(PartEditor):
    kind = FootprintDef
    noun = "footprint"
    tools = ("select", "pad", "line", "rect", "circle", "arc")

    def _empty(self) -> FootprintModel:
        return FootprintModel()

    def _model_of(self, part: FootprintDef) -> FootprintModel:
        return FootprintModel.of(part)

    def _canvas(self, window: MainWindow) -> PartCanvas:
        return FootprintCanvas(self.state, self.model, window.pcb.renderer, mm(0.1))

    def _grids(self) -> list[int]:
        return FOOTPRINT_GRIDS


class SymbolEditor(PartEditor):
    kind = SymbolDef
    noun = "symbol"
    tools = ("select", "pin", "line", "rect", "circle", "arc")

    def _empty(self) -> SymbolModel:
        return SymbolModel()

    def _model_of(self, part: SymbolDef) -> SymbolModel:
        return SymbolModel.of(part)

    def _canvas(self, window: MainWindow) -> PartCanvas:
        return SymbolCanvas(self.state, self.model, window.sheet.renderer, GRID // 2)

    def _grids(self) -> list[int]:
        return SYMBOL_GRIDS
