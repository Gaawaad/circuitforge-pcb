"""The 3D tab: the view, and which model each footprint uses."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import QSettings, Qt, QTimer, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QSplitter,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.meshes import Mesh, MeshError
from ..core.model import natural_key
from ..core.output_settings import OUTPUT_ID, ModelRef
from ..core.part_models import HOST, is_library_path
from ..core.shapes import ShapeStore, set_model, users
from .sheet_dialogs import make_table
from .state import AppState
from .theme import Palette
from .view3d import View3D, board_scene
from .widgets import CommitEdit, LengthEdit, plural

SOFTWARE_SETTING = "view3d/software"
AXES = "XYZ"


class View3DWindow(QWidget):
    title = "3D view"
    modelsWanted = Signal(object)  # library models to fetch
    hint = "Drag to turn, right-drag to move, wheel to zoom, double-click to fit"

    def __init__(self, state: AppState, colors: Palette, settings: QSettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.state, self.colors, self.settings = state, colors, settings
        self.store = ShapeStore()
        self._fitted = False
        self.view = View3D()
        self.view.failed.connect(self._failed)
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
        bar.addStretch(1)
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
        splitter.addWidget(self._side_panel())
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([760, 320])
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(splitter)
        self._timer = QTimer(self, singleShot=True, interval=250)
        self._timer.timeout.connect(self.refresh)
        state.boardChanged.connect(self._changed)
        state.projectChanged.connect(self._opened)

    def _side_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        self.summary = QLabel(wordWrap=True)
        self.summary.setProperty("role", "heading")
        self.table = make_table(["Footprint", "Shape"], 0)
        self.table.itemSelectionChanged.connect(self._show_model)
        self.note = QLabel(wordWrap=True)
        self.note.setProperty("role", "muted")
        self.choose = QPushButton("Choose model file…")
        self.choose.clicked.connect(self.choose_model)
        self.typical = QPushButton("Use typical body")
        self.typical.clicked.connect(lambda: self._store_model(None))
        row = QHBoxLayout()
        row.addWidget(self.choose)
        row.addWidget(self.typical)
        self.form_box = QWidget()
        form = QFormLayout(self.form_box)
        form.setContentsMargins(0, 0, 0, 0)
        self.fields: dict[str, CommitEdit] = {}
        for key, label in (
            *((f"offset{i}", f"Move {a} (mm)") for i, a in enumerate(AXES)),
            *((f"rotation{i}", f"Turn about {a} (°)") for i, a in enumerate(AXES)),
            ("scale", "Scale"),
        ):
            edit = CommitEdit()
            edit.setObjectName(key)
            edit.committed.connect(lambda text, k=key: self._edit(k, text))
            form.addRow(label, edit)
            self.fields[key] = edit
        self.get = QPushButton()
        self.get.clicked.connect(self.get_models)
        self.get.setToolTip(f"The models are in KiCad's library on {HOST}. Only the names of the model files are sent.")
        self._fetching: set[str] = set()
        layout.addWidget(self.get)
        for widget in (self.summary, self.table):
            layout.addWidget(widget, 1 if widget is self.table else 0)
        layout.addLayout(row)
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
        layout.addLayout(limits)
        return panel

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
        self._changed()

    def _changed(self) -> None:
        if self.isVisible():
            self._timer.start()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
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
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            shapes = self.store.shapes(board)
            scene = board_scene(board)
        finally:
            QApplication.restoreOverrideCursor()
        scene.shapes = {name: s.mesh for name, s in shapes.items()}
        scene.parts = [
            (c, c.footprint.name, bool(shapes[c.footprint.name].problem))
            for c in board.components
            if c.footprint.name in shapes
        ]
        self.shapes = shapes
        self.view.background = QColor(self.colors.theme.canvas)
        self.view.set_scene(scene, refit=not self._fitted)
        self._fitted = True
        for key, edit in self.limits.items():
            edit.value = getattr(board.output, key)
            edit.show_text(self.state.fmt(edit.value))
        self._fill_table()

    def _fill_table(self) -> None:
        chosen = self.current()
        names = sorted(self.shapes, key=natural_key)
        unknown = [n for n in names if self.shapes[n].problem]
        count = sum(len(users(self.state.board, n)) for n in unknown)
        self.summary.setText(f"{plural(count, 'part')} without a shape" if unknown else "Every part has a shape")
        wanted = self._wanted()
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
            for column, text in enumerate((name, shape.source)):
                item = QTableWidgetItem(text)
                item.setToolTip(shape.problem or f"Used by {', '.join(users(self.state.board, name)[:12])}")
                if shape.problem:
                    item.setForeground(QColor(self.colors.theme.warning))
                self.table.setItem(row, column, item)
        row = names.index(chosen) if chosen in names else (0 if names else -1)
        self.table.selectRow(row)
        self.table.blockSignals(False)
        self._show_model()

    def current(self) -> str | None:
        rows = self.table.selectionModel().selectedRows()
        item = self.table.item(rows[0].row(), 0) if rows else None
        return item.text() if item else None

    def _show_model(self) -> None:
        name = self.current()
        ref = self._ref(name)
        chosen = bool(name) and self.state.board.output.model(name or "") is not None
        self.choose.setEnabled(name is not None)
        self.typical.setEnabled(chosen)
        self.form_box.setEnabled(ref is not None)
        for key, edit in self.fields.items():
            edit.show_text(f"{self._value(ref, key):g}" if ref else "")
        if name is None or name not in self.shapes:
            self.note.setText("")
        elif self.shapes[name].problem:
            self.note.setText(self.shapes[name].problem)
        elif self.shapes[name].wanted:
            self.note.setText("The box has the size of the part. Its 3D model is not on this computer yet.")
        elif ref and is_library_path(ref.path):
            self.note.setText(f"Model of the parts library: {self.store.locate(ref.path).name}")
        elif ref:
            self.note.setText(f"Model: {self.store.locate(ref.path)}")
        else:
            self.note.setText("A typical body of this kind of package. The real part may be larger or smaller.")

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
        return sorted({s.wanted for s in self.shapes.values() if s.wanted})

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
        if problem:
            self.state.message.emit(problem, True)
        self._changed()

    def _ref(self, name: str | None) -> ModelRef | None:
        """The model of a footprint: the one chosen for this board, else the one of its library."""
        if name is None:
            return None
        own = next((c.footprint.model for c in self.state.board.components if c.footprint.name == name), None)
        return self.state.board.output.model(name) or own

    def choose_model(self) -> None:
        folder = str(self.store.folder or Path.home())
        name, _ = QFileDialog.getOpenFileName(self, "Choose a 3D model", folder, "3D models (*.step *.stp *.stl)")
        if name:
            self.use_file(Path(name))

    def use_file(self, path: Path) -> None:
        name = self.current()
        old = self._ref(name)
        base = old or ModelRef("")
        self._store_model(replace(base, path=self.store.stored_path(path)))

    def _store_model(self, ref: ModelRef | None) -> None:
        name = self.current()
        if name is None:
            return
        if ref:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                ref = self.store.measured(ref)
            except MeshError as exc:
                self.note.setText(str(exc))
                self.state.message.emit(str(exc), True)
                return
            finally:
                QApplication.restoreOverrideCursor()
        self.state.run("Change 3D model", lambda: set_model(self.state.board, name, ref))
        self.refresh()

    def _edit(self, key: str, text: str) -> None:
        name = self.current()
        ref = self._ref(name)
        if ref is None:
            return
        try:
            value = float(text.replace(",", ".").rstrip("° m"))
            if not abs(value) < 10_000 or (key == "scale" and value <= 0):
                raise ValueError
        except ValueError:
            self.state.message.emit(f"“{text}” is not a usable number", True)
            self._show_model()
            return
        if key == "scale":
            self._store_model(replace(ref, scale=value))
            return
        values = list(getattr(ref, key[:-1]))
        values[int(key[-1])] = value
        self._store_model(replace(ref, **{key[:-1]: tuple(values)}))

    # -- other controls ---------------------------------------------------

    def _toggle_parts(self, on: bool) -> None:
        self.view.show_parts = on
        self.view.update()

    def save_picture(self) -> None:
        folder = self.store.folder or Path.home()
        name, _ = QFileDialog.getSaveFileName(self, "Save picture", str(folder / "board.png"), "Pictures (*.png)")
        if name:
            path = Path(name) if Path(name).suffix else Path(name).with_suffix(".png")
            ok = self.view.grabFramebuffer().save(str(path))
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
