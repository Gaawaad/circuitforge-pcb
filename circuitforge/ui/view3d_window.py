"""The 3D tab: the view, and which model each footprint uses."""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QFormLayout,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core import part_models
from ..core.aligning import aligned, kept_in_place, on_the_board, pushed, turned
from ..core.checks import Issue
from ..core.collection import CollectionError
from ..core.drc import body_issues
from ..core.drc_rules import RULES
from ..core.mechanics import without_shape
from ..core.meshes import Mesh, MeshError
from ..core.model import Board, BoardObject, Component, FootprintDef, Layer, natural_key
from ..core.output_settings import MASK_COLORS, OUTPUT_ID, PAD_FINISHES, ModelRef, OutputSettings
from ..core.part_models import HOST, OWN, ModelError, is_library_path
from ..core.shape_memory import ShapeMemory, ShapeMemoryError
from ..core.shape_search import sure_shape
from ..core.shapes import BOX, Shape3D, ShapeStore, change_models, follow_others, own_shapes, users
from .axes3d import AxesCross
from .look3d import BACKGROUNDS, Look, save_look, saved_look
from .part_preview import PartPreview
from .sheet_dialogs import make_table
from .state import AppState
from .theme import Palette
from .view3d import Scene, View3D, board_scene
from .widgets import ChoiceCombo, CommitEdit, LengthEdit, Shrinkable, plural

log = logging.getLogger("circuitforge")

SOFTWARE_SETTING = "view3d/software"
REMEMBER_SETTING = "view3d/remember"
FOCUS_SETTING = "view3d/focus"
AXES_SETTING = "view3d/axes"
MOTION_SETTING = "view3d/motion"
DETAIL_SETTING = "view3d/detail"
FETCH_SETTING = "parts/fetch_models"  # the user agreed to get models from the internet
TAB_SETTING = "view3d/tab"  # whether the tab is there when the program starts
#: Own model files larger than this are not copied for other projects.
KEEP_BYTES = 50_000_000
DETAILS = "Use detailed 3D models"
CHANGE = "Change 3D model"  # what the history calls it
COLOR, FINISH = "Change board colour", "Change pad finish"
UNDOABLE = (CHANGE, DETAILS, COLOR, FINISH)  # with the button of the panel
STEPS = (0.01, 0.05, 0.1, 0.5, 1.0, 5.0)
TOGETHER = 0.6  # seconds between steps that are undone as one
AXES = "XYZ"


def _painted(thing: BoardObject) -> BoardObject:
    """An object without what does not show on the bare board."""
    if isinstance(thing, Component) and thing.model is not None:
        return replace(thing, model=None)
    if isinstance(thing, OutputSettings):
        return replace(thing, models=(), max_height_top=0, max_height_bottom=0)
    return thing


#: From the model of a part now to the one it should have. None is the typical body.
Change = Callable[[ModelRef | None, Component], ModelRef | None]


class View3DWindow(QWidget):
    title = "3D view"
    modelsWanted = Signal(object)  # library models to fetch
    _detailsFound = Signal(object, object)  # for which project, and footprint name -> model
    searchWanted = Signal(object, str, str)  # a footprint to find a shape for, what it has now, and for which parts
    hint = "Click a part to select it, drag to turn, right-drag to move, wheel to zoom, double-click to fit"

    def __init__(self, state: AppState, colors: Palette, settings: QSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state, self.colors, self.settings = state, colors, settings
        self.store = ShapeStore(patient=True)
        folder = part_models.model_folder()
        self.memory = ShapeMemory(folder) if folder else None
        self._asked: set[str] = set()  # footprints of this project whose remembered shape had its turn
        self._searched: set[str] = set()  # and those that were looked up in KiCad's library
        self._told_slow = False
        self._project: object = object()  # another one for each project that is opened
        self._drawn: tuple[dict[str, BoardObject], bool] | None = None  # the board in the picture
        self._detailsFound.connect(self._use_details)
        self._fitted = False
        software = settings.value(SOFTWARE_SETTING, False, type=bool)
        look = saved_look(settings, realistic=not software)
        self.view = View3D(samples=8 if look.rounds else 4)
        self.view.failed.connect(self._failed)
        self.view.clicked.connect(self._part_clicked)
        self.view.slow.connect(self._turns_slowly)
        self.view.plain.connect(self._not_realistic)
        self.view.set_look(look)
        self.view.animated = settings.value(MOTION_SETTING, True, type=bool)
        self.axes = AxesCross(self.view)
        self.axes.setVisible(settings.value(AXES_SETTING, True, type=bool))
        self.shapes: dict[str, Shape3D] = {}  # by footprint, for the parts that have no shape of their own
        self.own: dict[str, Shape3D] = {}  # by part
        self._search_for: tuple[str, set[str]] = ("", set())  # the parts that the search was opened for
        self.trouble_spots: list[Issue] = []
        self._chosen: set[str] = set()  # parts that were picked one by one; empty when the row counts
        self._sharing = False
        self.preview = PartPreview(self.view)
        self._steps = 0  # keeps quick steps of the same button together
        self._stepped = ("", 0.0)
        self.trouble = QLabel(wordWrap=True, alignment=Qt.AlignmentFlag.AlignCenter)
        self.software = QPushButton("Use software rendering from the next start")
        self.software.clicked.connect(self._use_software)
        self.trouble.hide()
        self.software.hide()

        bar = QHBoxLayout()
        self.buttons: dict[str, QPushButton] = {}
        for key, text in (("angle", "Angle"), ("top", "Top"), ("bottom", "Bottom"), ("front", "Front")):
            button = QPushButton(text)
            button.clicked.connect(lambda _c=False, k=key: self.view.look(k))
            bar.addWidget(button)
            self.buttons[key] = button
        self.parts = QCheckBox("Show parts")
        self.parts.setChecked(True)
        self.parts.toggled.connect(self._toggle_parts)
        bar.addSpacing(12)
        bar.addWidget(self.parts)
        self.focus = QCheckBox("Zoom to selected")
        self.focus.setToolTip("Go close to the selected part, and make the others see-through")
        self.focus.setChecked(self.settings.value(FOCUS_SETTING, False, type=bool))
        self.focus.toggled.connect(self._focus_changed)
        bar.addWidget(self.focus)
        bar.addStretch(1)
        self.quality = ChoiceCombo({"Fast": False, "Realistic": True}, self.view.appearance.realistic)
        self.quality.setAccessibleName("Quality")
        self.quality.setToolTip("Realistic has real materials, shadows and reflections. Fast is for slow computers.")
        self.quality.picked.connect(lambda on: self._set_look(realistic=bool(on)))
        bar.addWidget(self.quality)
        self.more = QPushButton("Appearance")
        self.more.setCheckable(True)
        self.more.setToolTip("Materials, light, background, colours of the board, axes and movement")
        bar.addWidget(self.more)
        save = QPushButton("Save picture…")
        save.clicked.connect(self.save_picture)
        bar.addWidget(save)

        left = QWidget()
        layout = QVBoxLayout(left)
        layout.addLayout(bar)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.trouble)
        layout.addWidget(self.software, 0, Qt.AlignmentFlag.AlignHCenter)
        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(Shrinkable(self._side_panel(), 200))
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([760, 320])
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(splitter)
        self._timer = QTimer(self, singleShot=True, interval=250)
        self._timer.timeout.connect(self.refresh)
        state.boardChanged.connect(self._changed)
        state.projectChanged.connect(self._opened)
        state.selectionChanged.connect(self._take_over)

    def _side_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        layout.addWidget(self._look_box())
        self.summary = QLabel(wordWrap=True)
        self.summary.setProperty("role", "heading")
        self.table = make_table(["Footprint", "Shape"], 0)
        self.table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        self.table.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.table.itemSelectionChanged.connect(self._row_chosen)
        self.table.cellClicked.connect(self._row_chosen)
        self.clear = QPushButton("Clear selection")
        self.clear.setToolTip("Nothing is highlighted then. Esc and a click beside the parts do the same.")
        self.clear.clicked.connect(self.clear_selection)
        self.scope = QComboBox()
        self.scope.setAccessibleName("Parts to change")
        self.scope.setToolTip("Change all parts with this footprint, or only one of them")
        self.scope.activated.connect(self._scope_chosen)
        self.same = QPushButton("Same as the others")
        self.same.setToolTip("Take away the shape that only this part has")
        self.same.clicked.connect(self.follow_others)
        self.spread = QPushButton("Use for all")
        self.spread.setToolTip("Give this shape, in its place, to all parts with this footprint")
        self.spread.clicked.connect(self.use_for_all)
        self.note = QLabel(wordWrap=True)
        self.note.setProperty("role", "muted")
        self.find = QPushButton("Search 3D shapes…")
        self.find.setToolTip("Find the 3D shape of this package among the models of KiCad's library")
        self.find.clicked.connect(self.search)
        self.table.cellDoubleClicked.connect(lambda *_a: self.search())
        self.choose = QPushButton("Model file…")
        self.choose.clicked.connect(self.choose_model)
        self.typical = QPushButton("Typical body")
        self.typical.clicked.connect(lambda: self._store(lambda _ref, _part: None))
        self.remember = QCheckBox("Remember my choice for all projects")
        self.remember.setToolTip(
            "The same package gets the same shape in other projects. Typical body forgets what was remembered."
        )
        self.remember.setChecked(self.settings.value(REMEMBER_SETTING, True, type=bool))
        self.remember.toggled.connect(lambda on: self.settings.setValue(REMEMBER_SETTING, on))
        self.remember.setEnabled(self.memory is not None)
        row = QHBoxLayout()
        row.addWidget(self.choose)
        row.addWidget(self.typical)
        self._align_box()
        row.addWidget(self.back)  # also for parts without a model that can be moved
        self.get = QPushButton()
        self.get.clicked.connect(self.get_models)
        self.get.setToolTip(f"The models are in KiCad's library on {HOST}. Only the names of the model files are sent.")
        self._fetching: set[str] = set()
        self._tried: set[str] = set()  # fetched without a press of the button
        layout.addWidget(self.get)
        for widget in (self.summary, self.table):
            layout.addWidget(widget, 1 if widget is self.table else 0)
        which = QHBoxLayout()
        label = QLabel("Change")
        label.setBuddy(self.scope)
        which.addWidget(label)
        which.addWidget(self.scope, 1)
        layout.addLayout(which)
        alone = QHBoxLayout()
        alone.addWidget(self.same)
        alone.addWidget(self.spread)
        layout.addLayout(alone)
        first = QHBoxLayout()
        first.addWidget(self.find, 1)
        first.addWidget(self.clear)
        layout.addLayout(first)
        layout.addLayout(row)
        layout.addWidget(self.remember)
        layout.addWidget(self.form_box)
        layout.addWidget(self.note)
        limits = QFormLayout()
        self.limits: dict[str, LengthEdit] = {}
        for key, label in (("max_height_top", "Tallest part, top"), ("max_height_bottom", "Tallest part, bottom")):
            limit = LengthEdit(self.state, getattr(self.state.board.output, key), 0)
            limit.setObjectName(key)
            limit.setToolTip("Taller parts are reported by the design rules check. 0 means no limit.")
            limit.changed.connect(lambda value, k=key: self._set_limit(k, value))
            limits.addRow(label, limit)
            self.limits[key] = limit
        self.room_text = QLabel(wordWrap=True)
        self.room = QListWidget()
        self.room.setAccessibleName("Parts that touch or are too tall")
        self.room.itemClicked.connect(self._show_trouble_spot)
        self.room.itemActivated.connect(self._show_trouble_spot)
        layout.addWidget(self.room_text)
        layout.addWidget(self.room)
        layout.addLayout(limits)
        return panel

    def _look_box(self) -> QWidget:
        """What can be switched on and off, and the colours. Shown with the button Appearance."""
        box = self.look_box = QWidget()
        column = QVBoxLayout(box)
        column.setContentsMargins(0, 0, 0, 0)
        self.switches: dict[str, QCheckBox] = {}
        grid = QGridLayout()
        column.addLayout(grid)
        look = self.view.appearance
        for key, text, hint in (
            ("materials", "Real materials", "Shiny metal pins and pads, matt plastic and a glossy board"),
            ("shadows", "Soft shadows", "Shadows of the parts on the board"),
            ("reflections", "Reflections", "Metal and the board reflect a bright room"),
            ("smooth", "Smooth surfaces", "Round parts are drawn without edges"),
        ):
            self._switch(grid, key, text, hint, getattr(look, key)).toggled.connect(
                lambda on, k=key: self._set_look(**{k: on})
            )
        self._switch(
            grid,
            "detail",
            "Detailed models",
            f"Parts with a typical body get the model of KiCad's library whose pads are the same. "
            f"The models come from {HOST}, and only the names of the model files are sent.",
            self._wants_detail(),
        ).toggled.connect(self._detail_changed)
        self._switch(
            grid, "motion", "Smooth turning", "The board turns to another view instead of jumping", self.view.animated
        ).toggled.connect(self._motion_changed)
        self._switch(
            grid, "axes", "Show axes", "X, Y and Z at the lower left", not self.axes.isHidden()
        ).toggled.connect(self._axes_changed)
        form = QFormLayout()
        self.background = ChoiceCombo({label: key for key, (label, _, _) in BACKGROUNDS.items()}, look.background)
        self.background.picked.connect(lambda key: self._set_look(background=str(key)))
        output = self.state.board.output
        self.mask = ChoiceCombo({label: key for key, label in MASK_COLORS.items()}, output.mask_color)
        self.mask.setToolTip("The colour of the solder mask, as in the export. It is saved with the project.")
        self.mask.picked.connect(lambda key: self._set_output(COLOR, mask_color=str(key)))
        self.finish = ChoiceCombo({label: key for key, label in PAD_FINISHES.items()}, output.pad_finish)
        self.finish.setToolTip("How the pads look here. Tell the manufacturer yourself which finish you want.")
        self.finish.picked.connect(lambda key: self._set_output(FINISH, pad_finish=str(key)))
        for label, widget in (("Background", self.background), ("Board", self.mask), ("Pads", self.finish)):
            form.addRow(label, widget)
        column.addLayout(form)
        self._show_look()
        self.more.toggled.connect(box.setVisible)
        box.hide()
        return box

    def _switch(self, grid: QGridLayout, key: str, text: str, hint: str, on: bool) -> QCheckBox:
        switch = QCheckBox(text)
        switch.setObjectName(key)
        switch.setToolTip(hint)
        switch.setChecked(on)
        grid.addWidget(switch, len(self.switches) // 2, len(self.switches) % 2)
        self.switches[key] = switch
        return switch

    def _show_look(self) -> None:
        for key in ("materials", "shadows", "reflections", "smooth"):
            self.switches[key].setEnabled(self.view.appearance.realistic)

    def _set_look(self, **values) -> None:
        look: Look = replace(self.view.appearance, **values)
        save_look(self.settings, look)
        self.view.set_look(look)
        self._show_look()
        if look.shows_metal and self.view.scene.faces and not self.view.scene.metal:
            self.refresh()
        else:
            self._show_selection()

    def _set_output(self, what: str, **values) -> None:
        output = self.state.board.output
        self.state.run(what, lambda: {OUTPUT_ID: replace(output, **values)})

    def _motion_changed(self, on: bool) -> None:
        self.settings.setValue(MOTION_SETTING, on)
        self.view.arrive()
        self.view.animated = on

    def _axes_changed(self, on: bool) -> None:
        self.settings.setValue(AXES_SETTING, on)
        self.axes.setVisible(on)

    def _turns_slowly(self) -> None:
        if self.view.appearance.realistic and not self._told_slow:
            self._told_slow = True
            self.state.message.emit(
                "The board turns slowly on this computer. Fast, beside Appearance, is quicker.", False
            )

    def _not_realistic(self, text: str) -> None:
        # Inside a paint event, so the widgets change a moment later.
        QTimer.singleShot(0, self, lambda: self._stay_fast(text))

    def _stay_fast(self, text: str) -> None:
        self.quality.show_value(False)
        self._set_look(realistic=False)
        self.state.message.emit(f"{text}, so the fast one is used", True)

    def _align_box(self) -> None:
        """Buttons and numbers that bring a model into place."""
        self.form_box = QWidget()
        # a low window scrolls instead of cutting the numbers off
        self.form_box.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)
        box = QVBoxLayout(self.form_box)
        box.setContentsMargins(0, 0, 0, 0)
        numbers = QGridLayout()
        self.fields: dict[str, CommitEdit] = {}
        for row, (key, label) in enumerate((("offset", "Move (mm)"), ("rotation", "Turn (°)"))):
            numbers.addWidget(QLabel(label), row, 0)
            for i, axis in enumerate(AXES):
                about = "about " if key == "rotation" else ""
                self._field(numbers, f"{key}{i}", axis, f"{label.split()[0]} {about}{axis}", row, 1 + 2 * i)
        pad = QGridLayout()
        self.step = ChoiceCombo({f"{s:g} mm": s for s in STEPS}, 0.1)
        self.step.setAccessibleName("Step")
        self.step.setToolTip("How far one press of an arrow moves the model")
        self.nudges: dict[str, QPushButton] = {}
        for key, text, hint, row, column in (
            ("left", "◀", "Move to the left, as you see it now", 1, 0),
            ("away", "▲", "Move up in the picture, along the board", 0, 1),
            ("near", "▼", "Move down in the picture, along the board", 1, 1),
            ("right", "▶", "Move to the right, as you see it now", 1, 2),
            ("turn_left", "↺ 90°", "Turn on the board to the left", 0, 0),
            ("turn_right", "↻ 90°", "Turn on the board to the right", 0, 2),
            ("higher", "Higher", "Lift the model off the board", 0, 3),
            ("lower", "Lower", "Push the model into the board", 1, 3),
            ("tip", "Tip over", "Turn a model that lies on its side, a quarter turn towards you", 0, 4),
        ):
            button = QPushButton(text)
            button.setToolTip(hint)
            button.setAccessibleName(hint)
            button.setMinimumWidth(30)
            button.setAutoRepeat(key not in ("turn_left", "turn_right", "tip"))
            button.clicked.connect(lambda _c=False, k=key: self.nudge(k))
            pad.addWidget(button, row, column)
            self.nudges[key] = button
        pad.addWidget(self.step, 1, 4)
        self.auto = QPushButton("Align to pads")
        self.auto.setToolTip("Put the model where its pins meet the pads, or in the middle of the footprint")
        self.auto.clicked.connect(self.align)
        self.rest = QPushButton("On the board")
        self.rest.setToolTip("Let the lowest point of the model touch the board. Not for parts with pins in holes.")
        self.rest.clicked.connect(self.rest_on_board)
        self.back = QPushButton("Undo")
        self.back.setToolTip("Take back the last change of a 3D model or a colour")
        self.back.clicked.connect(self.undo_change)
        row_ = QHBoxLayout()
        for button in (self.auto, self.rest):
            row_.addWidget(button)
        numbers.addWidget(QLabel("Scale"), 2, 0)
        self._field(numbers, "scale", "", "Scale", 2, 1)
        box.addLayout(pad)
        box.addLayout(row_)
        box.addLayout(numbers)

    def _field(self, grid: QGridLayout, key: str, text: str, name: str, row: int, column: int) -> None:
        edit = CommitEdit()
        edit.setObjectName(key)
        edit.setAccessibleName(name)
        edit.setToolTip(name)
        edit.setMinimumWidth(44)
        edit.committed.connect(lambda value: self._edit(key, value))
        grid.addWidget(QLabel(text), row, column)
        grid.addWidget(edit, row, column + 1)
        self.fields[key] = edit

    # -- commands of the window --------------------------------------------

    def fit(self) -> None:
        self.view.fit()

    def zoom(self, factor: float) -> None:
        self.view.zoom(factor)

    def restyle(self) -> None:
        self._changed()

    # -- keeping up with the board ----------------------------------------

    def _opened(self) -> None:
        self._fitted = False
        self._asked, self._searched = set(), set()
        self._project = object()
        self._select_parts(set())
        self._changed()

    def _changed(self) -> None:
        if self.isVisible():
            self._timer.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        self._take_over()
        QTimer.singleShot(1000, self, self._check_context)

    def _check_context(self) -> None:
        # Without a usable driver Qt never calls the view at all.
        context = self.view.context()
        if self.isVisible() and not self.view.problem and (context is None or not context.isValid()):
            self.view.fail("No OpenGL context")

    def refresh(self) -> None:
        self._timer.stop()
        board = self.state.board
        self.store.folder = self.state.path.parent if self.state.path else None
        self._recall()
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._take_details()
            shapes = self.store.shapes(board)
            scene = self._board_scene(board)
        finally:
            QApplication.restoreOverrideCursor()
        self._put_parts(scene, shapes)
        self.view.background = QColor(self.colors.theme.canvas)
        self.view.accent = QColor(self.colors.theme.accent)
        self.view.warning = QColor(self.colors.theme.error)
        self.view.set_scene(scene, refit=not self._fitted)
        self._fitted = True
        for key, edit in self.limits.items():
            edit.value = getattr(board.output, key)
            edit.show_text(self.state.fmt(edit.value))
        for combo, chosen in ((self.mask, board.output.mask_color), (self.finish, board.output.pad_finish)):
            combo.show_value(chosen)
        self._fill_table()
        self._fetch_details()

    def _board_scene(self, board: Board) -> Scene:
        """The bare board. Painting it takes long, so this is done only when something on it changed."""
        objects, metal = {k: _painted(o) for k, o in board.objects.items()}, self.view.appearance.shows_metal
        if self._drawn is None or self._drawn[0] != objects or (metal and not self._drawn[1]):
            scene = board_scene(board, metal)
            self._drawn = (objects, metal)
            return scene
        return replace(self.view.scene)

    def _put_parts(self, scene: Scene, shapes: dict[str, Shape3D]) -> None:
        self.shapes = shapes
        self.own = own_shapes(self.store, self.state.board)
        scene.shapes = {name: s.mesh for name, s in shapes.items()} | {key: s.mesh for key, s in self.own.items()}
        scene.parts = [
            (c, c.id if c.id in self.own else c.footprint.name, bool(self._shape(c).problem))
            for c in self._shown_parts()
        ]

    def _shown_parts(self) -> list[Component]:
        return [c for c in self.state.board.components if c.footprint.name in self.shapes]

    def _shape(self, part: Component) -> Shape3D:
        return self.own.get(part.id) or self.shapes[part.footprint.name]

    def _reshape(self) -> None:
        """Show another model on the same board, which is quicker than everything anew."""
        scene = replace(self.view.scene)
        self._put_parts(scene, self.store.shapes(self.state.board))
        self.view.set_scene(scene)
        self._fill_table()

    def _fill_table(self) -> None:
        chosen = self.current()
        names = sorted(self.shapes, key=natural_key)
        parts: dict[str, list[Component]] = {name: [] for name in names}
        for part in self._shown_parts():
            parts[part.footprint.name].append(part)
        unknown = [c for c in self._shown_parts() if self._shape(c).problem]
        count = len(unknown)
        self.summary.setText(f"{plural(count, 'part')} without a shape" if unknown else "Every part has a shape")
        wanted = [path for path in self._wanted() if part_models.missing(path)]
        if self._fetching:
            self.get.setText(f"Getting {plural(len(self._fetching), '3D model')}…")
        else:
            self.get.setText(f"Get {plural(len(wanted), '3D model')} from {HOST}")
        self.get.setVisible(bool(wanted))
        self.get.setEnabled(not self._fetching)
        self.table.blockSignals(True)
        self.table.setRowCount(len(names))
        for row, name in enumerate(names):
            shape = self.shapes[name]
            own = [c.ref for c in parts[name] if c.id in self.own]
            source = f"{shape.source} +{len(own)}" if len(own) < len(parts[name]) else "Each its own"
            if len(parts[name]) == 1:
                source = self._shape(parts[name][0]).source
            problem = next((t for c in parts[name] if (t := self._shape(c).problem)), "")
            hint = f"Used by {', '.join(c.ref for c in parts[name][:12])}"
            if own:
                hint += f". With a shape of their own: {', '.join(own[:12])}"
            for column, text in enumerate((name, source if own else shape.source)):
                item = QTableWidgetItem(text)
                item.setToolTip(problem or hint)
                if problem:
                    item.setForeground(QColor(self.colors.theme.warning))
                self.table.setItem(row, column, item)
        row = names.index(chosen) if chosen in names else -1
        self._select(row)
        self.table.blockSignals(False)
        self._check_room()
        self._show_model()

    def _select(self, row: int) -> None:
        """Select one row, or none for -1. ``selectRow`` would take the row away again while Ctrl is held."""
        if row < 0:
            self.table.selectionModel().clear()
            return
        flags = QItemSelectionModel.SelectionFlag
        index = self.table.model().index(row, 0)
        self.table.selectionModel().setCurrentIndex(index, flags.ClearAndSelect | flags.Rows)

    def current(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        item = self.table.item(rows[0].row(), 0) if rows else None
        return item.text() if item else None

    # -- what is selected -------------------------------------------------

    def _part_clicked(self, comp: Component | None) -> None:
        self._select_parts({comp.id} if comp else set())
        self._share()

    def _row_chosen(self, *_at: int) -> None:
        """The row stands for all its parts, also after one of them was clicked on the board."""
        self._chosen = set()
        self._show_model()
        self._share()

    def clear_selection(self) -> None:
        self._select_parts(set())
        self._share()

    def escape(self) -> None:
        self.clear_selection()

    def _select_parts(self, ids: set[str]) -> None:
        """Select parts of the board, and their row when all have the same footprint."""
        parts = [c for c in self.state.board.components if c.id in ids and c.footprint.name in self.shapes]
        names = {c.footprint.name for c in parts}
        rows = [r for r in range(self.table.rowCount()) if self.table.item(r, 0).text() in names]
        self._chosen = {c.id for c in parts}
        self.table.blockSignals(True)
        self._select(rows[0] if len(rows) == 1 else -1)
        self.table.blockSignals(False)
        self.table.viewport().update()
        if len(rows) == 1:
            self.table.scrollToItem(self.table.item(rows[0], 0))
        self._show_model()

    def _share(self) -> None:
        """What is selected here is selected on the PCB and in the schematic too."""
        parts = self._selected_parts()
        symbols = {s.id for s in self.state.sheet.design.symbols}
        self._sharing = True
        try:
            self.state.select(c.id for c in parts)
            self.state.sheet.select([c.symbol for c in parts if c.symbol in symbols])
        finally:
            self._sharing = False

    def _take_over(self) -> None:
        """Select what is selected on the PCB."""
        if self._sharing or not self.isVisible():
            return
        ids = {c.id for c in self.state.selected(Component)}
        if ids != {c.id for c in self._selected_parts()}:
            self._select_parts(ids)

    def _selected_parts(self) -> list[Component]:
        """The chosen parts, or all of the chosen row."""
        parts, name = self.state.board.components, self.current()
        if self._chosen:
            return [c for c in parts if c.id in self._chosen]
        return [c for c in parts if c.footprint.name == name] if name else []

    def shown_part(self) -> Component | None:
        """The one that the small picture and the arrows are about. None when several footprints are selected."""
        parts = self._selected_parts()
        return parts[0] if parts and self.current() else None

    def _show_selection(self) -> None:
        name = self.current()
        chosen = self._selected_parts()
        self._chosen &= {c.id for c in chosen}
        self.view.mark({c.id: 0.6 for c in chosen})
        self.view.focus_on({c.id for c in chosen} if self.focus.isChecked() else set())
        part = self.shown_part()
        if part is None or name not in self.shapes:
            self.preview.hide()
            return
        who = part.ref if len(chosen) == 1 else f"{plural(len(chosen), 'part')}, such as {part.ref}"
        shape = self._shape(part)
        self.preview.show_part(
            part, f"{who} · {name}", shape.mesh, bool(shape.problem), self.view, self.state.board.output
        )

    def _focus_changed(self, on: bool) -> None:
        self.settings.setValue(FOCUS_SETTING, on)
        self._show_selection()

    # -- room between the parts -------------------------------------------

    def _check_room(self) -> None:
        """Say which parts touch or are too tall, and colour them."""
        self.trouble_spots = body_issues(self.state.board)
        wrong = {k for issue in self.trouble_spots for k in issue.objects}
        self.view.warn(wrong)
        self.room.setVisible(bool(self.trouble_spots))
        unknown = without_shape(self.state.board)
        text = (
            f"{plural(len(self.trouble_spots), 'problem')} with the room for parts. Click one to see it."
            if self.trouble_spots
            else "No parts touch, and none is too tall."
        )
        if unknown:
            text += f" Not checked, because their size is not known: {', '.join(c.ref for c in unknown[:4])}"
            text += "…" if len(unknown) > 4 else "."
        self.room_text.setText(text)
        color = self.colors.theme.error if self.trouble_spots else self.colors.theme.muted
        self.room_text.setStyleSheet(f"color: {color};")
        self.room.clear()
        for issue in self.trouble_spots:
            item = QListWidgetItem(issue.text)
            item.setToolTip(f"{issue.text}. {RULES[issue.code].explanation}")
            self.room.addItem(item)
        high = self.room.sizeHintForRow(0) * min(3, len(self.trouble_spots)) + 2 * self.room.frameWidth() + 2
        self.room.setFixedHeight(max(20, high))

    def _show_trouble_spot(self, item: QListWidgetItem) -> None:
        self._select_parts(set(self.trouble_spots[self.room.row(item)].objects))
        self._share()

    def _show_model(self) -> None:
        self._show_selection()
        self._show_scope()
        name, part = self.current(), self.shown_part()
        shape = self._shape(part) if part and name in self.shapes else None
        ref = part.shape_ref(self.state.board.output) if part else None
        self.choose.setEnabled(part is not None)
        self.find.setEnabled(part is not None)
        self.clear.setEnabled(bool(self._selected_parts()))
        self.back.setEnabled(self.state.doc.undo_label in UNDOABLE)
        known = bool(self.memory and part and self._all_chosen() and self.memory.find(part.footprint))
        chosen = bool(name) and self.state.board.output.model(name or "") is not None
        own = any(c.model is not None for c in self._selected_parts())
        self.typical.setEnabled(part is not None and (known or own or (chosen if self._all_chosen() else bool(ref))))
        self.form_box.setEnabled(ref is not None)
        for key, edit in self.fields.items():
            edit.show_text(f"{self._value(ref, key):g}" if ref else "")
        if shape is None:
            self.note.setText("Click a part on the board or in the list to see and change its shape.")
        elif shape.problem:
            self.note.setText(shape.problem)
        elif shape.wanted:
            what = "box has the size of the part" if shape.source == BOX else "body is a typical one"
            self.note.setText(f"The {what}. Its 3D model is not on this computer yet.")
        elif ref and is_library_path(ref.path):
            self.note.setText(f"Model of the parts library: {self.store.locate(ref.path).name}")
        elif ref:
            self.note.setText(f"Model: {self.store.locate(ref.path)}")
        else:
            self.note.setText(
                "A typical body of this kind of package. The real part may be larger or smaller. To align a shape, search for one or choose a file."
            )

    # -- one part, or all with the same footprint -------------------------

    def _alike(self) -> list[Component]:
        """All parts with the footprint of the chosen row."""
        name = self.current()
        return [c for c in self.state.board.components if name and c.footprint.name == name]

    def _all_chosen(self) -> bool:
        return len(self._selected_parts()) == len(self._alike())

    def _who(self) -> str:
        """The parts that a change is for, in words."""
        parts = self._selected_parts()
        if len(parts) == 1:
            return parts[0].ref or "one part"
        return f"all {len(parts)} parts" if self._all_chosen() else f"the {len(parts)} selected parts"

    def _show_scope(self) -> None:
        alike = sorted(self._alike(), key=lambda c: natural_key(c.ref))
        chosen = {c.id for c in self._selected_parts()} if alike else set()
        self.scope.clear()
        if len(alike) > 1:
            self.scope.addItem(f"All {len(alike)} parts with this footprint", "")
            if 1 < len(chosen) < len(alike):
                self.scope.addItem(f"The {len(chosen)} selected parts", "some")
        for part in alike:
            self.scope.addItem(f"{part.ref or 'Part'}{', own shape' if part.id in self.own else ''}", part.id)
        key = next(iter(chosen)) if len(chosen) == 1 else "" if len(chosen) == len(alike) else "some"
        self.scope.setCurrentIndex(self.scope.findData(key) if alike else -1)
        self.scope.setEnabled(len(alike) > 1)
        own = any(c.id in self.own for c in alike if c.id in chosen)
        self.same.setVisible(own and len(alike) > 1)
        self.spread.setVisible(own and len(chosen) == 1 and len(alike) > 1)

    def _scope_chosen(self, index: int) -> None:
        key = self.scope.itemData(index)
        if key == "":
            self._row_chosen()
        elif key != "some":
            self._select_parts({key})
            self._share()

    def follow_others(self) -> None:
        ids = {c.id for c in self._selected_parts()}
        if self.state.run(CHANGE, lambda: follow_others(self.state.board, ids)):
            self._reshape()

    def use_for_all(self) -> None:
        part = self.shown_part()
        if part is None:
            return
        ref = part.shape_ref(self.state.board.output)
        self._row_chosen()
        self._put(lambda _ref, _part: ref)
        self._reshape()

    @staticmethod
    def _value(ref: ModelRef, key: str) -> float:
        if key == "scale":
            return ref.scale
        values: tuple[float, float, float] = getattr(ref, key[:-1])
        return values[int(key[-1])]

    def _set_limit(self, key: str, value: int) -> None:
        output = self.state.board.output
        self.state.run("Change height limit", lambda: {OUTPUT_ID: replace(output, **{key: value})})

    # -- models -----------------------------------------------------------

    def _wanted(self) -> list[str]:
        return sorted({s.wanted for c in self._shown_parts() if (s := self._shape(c)).wanted})

    def get_models(self) -> None:
        """Fetch the library models that are not on this computer yet."""
        wanted = self._wanted()
        self._fetching = set(wanted)
        self._fill_table()
        self.modelsWanted.emit(wanted)

    def model_arrived(self, path: str, mesh: object, problem: str) -> None:
        self._fetching.discard(path)
        if isinstance(mesh, Mesh):
            self.store.remember(path, mesh)
        elif not part_models.missing(path):
            self.store.give_up(path)
        if problem:
            self.state.message.emit(problem, True)
        self._changed()

    def _footprint(self, name: str | None) -> FootprintDef | None:
        return next((c.footprint for c in self.state.board.components if c.footprint.name == name), None)

    def search(self) -> None:
        part = self.shown_part()
        if part and part.footprint.name in self.shapes:
            self._search_for = (part.footprint.name, set() if self._all_chosen() else set(self._chosen))
            who = self._who() if len(self._alike()) > 1 else ""
            self.searchWanted.emit(part.footprint, self._shape(part).source, who)

    def use_library_shape(self, name: str, ref: ModelRef) -> None:
        """Take the shape that was found in the collection, and fetch its file unless it is here."""
        if self._footprint(name) is None:
            self.state.message.emit(f"The board has no part with the footprint {name} any more", True)
            return
        # The selection may have changed while the window for the search was open.
        ids = self._search_for[1] if self._search_for[0] == name else set()
        ids &= set(users(self.state.board, name, lambda c: c.id))
        if self._search_for[0] == name and self._search_for[1] and not ids:
            self.state.message.emit("The part that the shape was for is not on the board any more", True)
            return
        asked = self._search_for[0] == name
        self._search_for = ("", set())
        if asked or self.current() != name:
            self._select_parts(ids or set(users(self.state.board, name, lambda c: c.id)))
        if not self._put(lambda _ref, _part: ref):
            return
        self.refresh()
        self._share()
        if part_models.missing(ref.path):
            self._fetching.add(ref.path)
            self._fill_table()
            self.modelsWanted.emit([ref.path])
        who = self._who()
        self.state.message.emit(f"{who[0].upper()}{who[1:]} got the shape {Path(ref.path).stem}", False)

    def _put(self, change: Change, merge_key: str | None = None) -> bool:
        """Change the models of the selected parts. What all with a footprint have is remembered for other projects."""
        name, parts = self.current(), self._selected_parts()
        if name is None or not parts:
            return False
        self._asked.add(name)
        everyone, before = self._all_chosen(), self.state.board.output.model(name)
        changes = change_models(self.state.board, parts, change, say_typical=True)
        if changes and not self.state.run(CHANGE, lambda: changes, merge_key):
            return False
        after = self.state.board.output.model(name)
        # What was remembered can be forgotten on a board that does not use it.
        if after != before or (everyone and not any(c.model for c in self._selected_parts())):
            self._keep(name, after)
        return True

    def _keep(self, name: str, ref: ModelRef | None) -> None:
        """Remember the model of a footprint for other projects, or forget it."""
        footprint = self._footprint(name)
        if self.memory is None or footprint is None:
            return
        try:
            if ref is None:
                self.memory.forget(footprint)
            elif self.remember.isChecked():
                self.memory.remember(footprint, self._kept(ref))
        except (ModelError, ShapeMemoryError) as exc:
            self.state.message.emit(f"The shape is on this board, but was not remembered. {exc}", True)

    def _kept(self, ref: ModelRef) -> ModelRef:
        """A model file of the user is copied, because its folder may not be there for the next project."""
        if is_library_path(ref.path):
            return ref
        path = self.store.locate(ref.path)
        try:
            if path.stat().st_size > KEEP_BYTES:
                raise ModelError(f"{path.name} is larger than {KEEP_BYTES // 1_000_000} MB")
            data = path.read_bytes()
        except OSError as exc:
            raise ModelError(f"Cannot read {path}: {exc.strerror or exc}") from exc
        return replace(ref, path=part_models.keep(path.name, data))

    def _recall(self) -> None:
        """Give packages the shapes that the user chose for them in other projects, each once."""
        if self.memory is None or not self.remember.isChecked():
            return
        board = self.state.board
        new = {c.footprint.name: c.footprint for c in board.components if c.footprint.name not in self._asked}
        self._asked |= new.keys()
        models = dict(board.output.models)
        found = []
        for name, footprint in new.items():
            ref = None if name in models else self.memory.find(footprint)
            gone = ref is not None and ref.path.startswith(OWN) and not self.store.locate(ref.path).is_file()
            if ref and not gone and ref != footprint.model:
                models[name] = ref
                found.append(name)
        if found:
            output = replace(board.output, models=tuple(sorted(models.items())))
            if self.state.run("Use remembered 3D shapes", {OUTPUT_ID: output}):
                names = ", ".join(sorted(found, key=natural_key)[:4]) + ("…" if len(found) > 4 else "")
                self.state.message.emit(f"Used the 3D shapes that you chose earlier for {names}", False)

    # -- detailed models without asking -----------------------------------

    def _wants_detail(self) -> bool:
        """Only after the user agreed to get models from the internet, here or in the parts library."""
        may = self.settings.value(FETCH_SETTING, False, type=bool)
        return bool(may and self.settings.value(DETAIL_SETTING, True, type=bool))

    def _detail_changed(self, on: bool) -> None:
        self.settings.setValue(DETAIL_SETTING, on)
        if on:
            self.settings.setValue(FETCH_SETTING, True)
            self._searched = set()
            self.refresh()

    def _take_details(self) -> None:
        """Give footprints without a model the one of KiCad's library that fits, each once."""
        if not self._wants_detail():
            return
        board = self.state.board
        new = {
            c.footprint.name: c.footprint
            for c in board.components
            if c.footprint.name not in self._searched and not c.footprint.model and c.footprint.pads
        }
        self._searched |= new.keys()
        new = {name: f for name, f in new.items() if not board.output.decided(name)}
        if not new:
            return
        project = self._project

        def look() -> None:
            try:
                found = {name: ref for name, footprint in new.items() if (ref := sure_shape(footprint))}
                self._detailsFound.emit(project, found)
            except CollectionError as exc:
                log.warning("No detailed models: %s", exc)
            except RuntimeError:
                pass  # the window was closed meanwhile

        # The first look into the library takes seconds.
        threading.Thread(target=look, name="Detailed models", daemon=True).start()

    def _use_details(self, project: object, found: dict[str, ModelRef]) -> None:
        board = self.state.board
        names = {c.footprint.name for c in board.components}
        found = {n: ref for n, ref in found.items() if n in names and not board.output.decided(n)}
        if project is not self._project or not found or not self._wants_detail():
            return
        output = replace(board.output, models=tuple(sorted({**dict(board.output.models), **found}.items())))
        if self.state.run(DETAILS, {OUTPUT_ID: output}):
            self.state.message.emit(
                f"{plural(len(found), 'footprint')} got the detailed model of KiCad's library. "
                "Undo in the panel takes them back",
                False,
            )

    def _fetch_details(self) -> None:
        """Get what the board shows as boxes. Each file is asked for once, because a server may not have it."""
        may = self._wants_detail()
        new = [p for p in self._wanted() if p not in self._tried and (may or not part_models.missing(p))]
        if new:
            self._tried |= set(new)
            self._fetching |= set(new)
            self._fill_table()
            self.modelsWanted.emit(new)

    def choose_model(self) -> None:
        folder = str(self.store.folder or Path.home())
        name, _ = QFileDialog.getOpenFileName(self, "Choose a 3D model", folder, "3D models (*.step *.stp *.stl)")
        if name:
            self.use_file(Path(name))

    def use_file(self, path: Path) -> None:
        stored = self.store.stored_path(path)
        self._store(lambda ref, _part: replace(ref or ModelRef(""), path=stored))

    def _store(self, change: Change) -> None:
        """Change models after measuring what they become."""
        if self.current() is None:
            return
        output = self.state.board.output
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            new = {c.id: change(c.shape_ref(output), c) for c in self._selected_parts()}
            measured = {key: self.store.measured(ref) if ref else None for key, ref in new.items()}
        except MeshError as exc:
            self.note.setText(str(exc))
            self.state.message.emit(str(exc), True)
            return
        finally:
            QApplication.restoreOverrideCursor()
        self._put(lambda _ref, part: measured[part.id])
        self._reshape()

    def _edit(self, key: str, text: str) -> None:
        part = self.shown_part()
        if part is None or part.shape_ref(self.state.board.output) is None:
            return
        try:
            value = float(text.replace(",", ".").rstrip("° m"))
            if not abs(value) < 10_000 or (key == "scale" and value <= 0):
                raise ValueError
        except ValueError:
            self.state.message.emit(f"“{text}” is not a usable number", True)
            self._show_model()
            return

        def change(ref: ModelRef | None, _part: Component) -> ModelRef | None:
            if ref is None or key == "scale":
                return ref and replace(ref, scale=value)
            values = list(getattr(ref, key[:-1]))
            values[int(key[-1])] = value
            return replace(ref, **{key[:-1]: tuple(values)})

        self._store(change)

    # -- aligning ---------------------------------------------------------

    def _measured(self, ref: ModelRef) -> ModelRef | None:
        try:
            return self.store.measured(ref)
        except MeshError as exc:
            self.state.message.emit(str(exc), True)
            return None

    def nudge(self, what: str) -> None:
        """A small step: in the picture for the arrows, and straight up or down for the height."""
        if self.shown_part() is None:
            return

        def turn(ref: ModelRef | None, part: Component) -> ModelRef | None:
            axis, degrees = (0, 90.0) if what == "tip" else (2, 90.0 if what == "turn_left" else -90.0)
            if axis == 2 and (part.side is Layer.BOTTOM) == (self.view.pitch > 0):
                degrees = -degrees  # seen through the board
            before = ref and self._measured(ref)
            after = ref and self._measured(replace(ref, rotation=turned(ref.rotation, axis, degrees)))
            return kept_in_place(after, before) if before and after else ref

        def push(ref: ModelRef | None, part: Component) -> ModelRef | None:
            right, up = self.view.directions(part)
            ways = {"right": (right, 1), "left": (right, -1), "away": (up, 1), "near": (up, -1)}
            way, sign = ways.get(what, ((0.0, 0.0, 1.0), 1 if what == "higher" else -1))
            step = sign * self.step.value
            return ref and pushed(ref, (way[0] * step, way[1] * step, way[2] * step))

        if what in ("turn_left", "turn_right", "tip"):
            self._place(turn)
            return
        now = time.monotonic()
        this = f"{sorted(c.id for c in self._selected_parts())} {what}"
        if self._stepped[0] != this or now - self._stepped[1] > TOGETHER:
            self._steps += 1
        self._stepped = (this, now)
        self._place(push, f"nudge {self._steps}")

    def _place(self, change: Change, merge_key: str | None = None) -> None:
        if self._put(change, merge_key):
            self._reshape()

    def align(self) -> None:
        part = self.shown_part()
        if part is None:
            return

        def change(ref: ModelRef | None, part: Component) -> ModelRef | None:
            if ref is None:
                return None
            known = is_library_path(ref.path) and ref.extent
            return aligned(part.footprint, ref if known else self._measured(ref) or ref)

        before = self.state.board.revision
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            self._place(change)
        finally:
            QApplication.restoreOverrideCursor()
        if self.state.board.revision == before:
            self.state.message.emit("The model is where its pads say it belongs already", False)

    def rest_on_board(self) -> None:
        def change(ref: ModelRef | None, _part: Component) -> ModelRef | None:
            found = ref and self._measured(ref)
            return on_the_board(found) if found else ref

        self._place(change)

    def undo_change(self) -> None:
        label = self.state.doc.undo_label
        if label not in UNDOABLE:
            return
        before = dict(self.state.board.output.models)
        self.state.undo()
        after = dict(self.state.board.output.models)
        for name in before.keys() | after.keys():
            if label == CHANGE and before.get(name) != after.get(name):
                self._keep(name, after.get(name))
        self._reshape()

    # -- other controls ---------------------------------------------------

    def _toggle_parts(self, on: bool) -> None:
        self.view.show_parts = on
        self.view.update()

    def save_picture(self) -> None:
        folder = self.store.folder or Path.home()
        name, _ = QFileDialog.getSaveFileName(self, "Save picture", str(folder / "board.png"), "Pictures (*.png)")
        if name:
            path = Path(name) if Path(name).suffix else Path(name).with_suffix(".png")
            ok = self.view.picture().save(str(path))
            self.note.setText(f"Saved {path}" if ok else f"Could not write {path}")

    def _failed(self, _text: str) -> None:
        # Inside a paint event, so the widgets change a moment later.
        QTimer.singleShot(0, self, self._show_trouble)

    def _show_trouble(self) -> None:
        self.view.hide()
        self.trouble.setText(
            "This computer's graphics driver cannot show the 3D view.\n"
            "Software rendering is slower, but works without the driver."
        )
        self.trouble.show()
        self.software.show()

    def _use_software(self) -> None:
        self.settings.setValue(SOFTWARE_SETTING, True)
        self.software.setEnabled(False)
        self.trouble.setText("Software rendering is on from the next start. Save your work and start again.")
