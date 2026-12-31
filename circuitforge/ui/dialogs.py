"""Dialogs: new project, start screen and help."""

from __future__ import annotations

import re
from importlib import resources
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from .. import APP_NAME, __version__
from ..core import ops
from ..core.edge import circle
from ..core.geometry import bbox_of
from ..core.model import Changes, Component, Trace, Via
from ..core.project import SUFFIX
from ..core.units import Unit, mm, parse_length

if TYPE_CHECKING:
    from .state import AppState

_FORBIDDEN = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


def name_problem(name: str) -> str | None:
    """Why a project name cannot be a file name on Windows, macOS or Linux."""
    if not name.strip():
        return "Enter a project name"
    if _FORBIDDEN.search(name) or name.endswith((".", " ")):
        return 'The name cannot contain < > : " / \\ | ? * or end with a dot'
    if name.split(".")[0].casefold() in _RESERVED:
        return f"{name} is a reserved name on Windows"
    return None


class NewProjectDialog(QDialog):
    def __init__(self, folder: Path, units: Unit, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("New project")
        self.units = units
        self.name = QLineEdit("My board")
        self.name.selectAll()
        self.folder = QLineEdit(str(folder))
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(self.folder, 1)
        row.addWidget(browse)
        self.rectangle = QCheckBox("Start with a rectangular board")
        self.rectangle.setChecked(True)
        mm_mode = units is Unit.MM
        self.board_width = QLineEdit("80 mm" if mm_mode else "3000 mil")
        self.board_height = QLineEdit("60 mm" if mm_mode else "2000 mil")
        self.board_radius = QLineEdit("0 mm" if mm_mode else "0 mil")
        for edit in (self.board_width, self.board_height, self.board_radius):
            self.rectangle.toggled.connect(edit.setEnabled)
        self.note = QLabel(wordWrap=True)
        self.note.setProperty("role", "muted")
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Create")
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form = QFormLayout(self)
        form.addRow("Name", self.name)
        form.addRow("Folder", row)
        form.addRow("", self.rectangle)
        form.addRow("Width", self.board_width)
        form.addRow("Height", self.board_height)
        form.addRow("Corner radius", self.board_radius)
        form.addRow(self.note)
        form.addRow(self.buttons)
        self.setMinimumWidth(460)
        for edit in (self.name, self.folder, self.board_width, self.board_height, self.board_radius):
            edit.textChanged.connect(self._check)
        self.rectangle.toggled.connect(self._check)
        self._check()

    def _browse(self) -> None:
        if chosen := QFileDialog.getExistingDirectory(self, "Folder for the project", self.folder.text()):
            self.folder.setText(chosen)

    @property
    def path(self) -> Path:
        name = self.name.text().strip()
        return Path(self.folder.text().strip()).expanduser() / name / f"{name}{SUFFIX}"

    @property
    def size_nm(self) -> tuple[int, int] | None:
        if not self.rectangle.isChecked():
            return None
        size = (parse_length(self.board_width.text(), self.units), parse_length(self.board_height.text(), self.units))
        if min(size) < mm(1):
            raise ValueError("A board side must be at least 1 mm")
        return size

    @property
    def radius_nm(self) -> int:
        """How round the corners of the board are."""
        if not self.rectangle.isChecked():
            return 0
        return _radius(self.board_radius.text(), self.units)

    def _check(self) -> None:
        problem = name_problem(self.name.text().strip())
        if not problem and not self.folder.text().strip():
            problem = "Choose a folder"
        if not problem:
            try:
                _ = self.size_nm, self.radius_nm
            except ValueError as exc:
                problem = str(exc)
        if not problem and self.path.exists():
            problem = f"{self.path} already exists"
        self.note.setText(problem or f"Creates {self.path}")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(problem is None)


def _radius(text: str, units: Unit) -> int:
    radius = parse_length(text, units)
    if radius < 0:
        raise ValueError("A radius cannot be negative")
    return radius


class BoardShapeDialog(QDialog):
    """The size of the board and its corners, typed instead of drawn."""

    def __init__(self, state: AppState, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Board size and corners")
        self.state = state
        outline = state.board.outline
        x0, y0, x1, y1 = bbox_of(outline.points) if outline else (0, 0, mm(80), mm(60))
        self.corner = (x0, y0)
        self.kind = QComboBox()
        self.kind.addItems(["Rectangle", "Circle"])
        self.kind.setCurrentIndex(int(bool(outline and outline.is_circle)))
        self.width_ = QLineEdit(state.fmt(x1 - x0))
        self.height_ = QLineEdit(state.fmt(y1 - y0))
        self.radius = QLineEdit(state.fmt(max(outline.radius_list) if outline and not outline.is_circle else 0))
        self.around = QPushButton("Fit around the parts")
        self.around.setToolTip("The smallest rectangle that leaves 5 mm around all parts and traces")
        self.around.setEnabled(any(isinstance(o, (Component, Trace, Via)) for o in state.board.objects.values()))
        self.around.clicked.connect(self.fit_parts)
        self.note = QLabel(wordWrap=True)
        self.note.setProperty("role", "muted")
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.form = form = QFormLayout(self)
        form.addRow("Shape", self.kind)
        form.addRow("Width", self.width_)
        form.addRow("Height", self.height_)
        form.addRow("Corner radius", self.radius)
        form.addRow("", self.around)
        form.addRow(self.note)
        form.addRow(self.buttons)
        self.setMinimumWidth(380)
        self.kind.currentIndexChanged.connect(self._check)
        for edit in (self.width_, self.height_, self.radius):
            edit.textChanged.connect(self._check)
        self._check()

    def fit_parts(self) -> None:
        x0, y0, x1, y1 = bbox_of(ops.outline_around(self.state.board, mm(5), mm(0.5)))
        self.corner = (x0, y0)
        self.kind.setCurrentIndex(0)
        self.width_.setText(self.state.fmt(x1 - x0))
        self.height_.setText(self.state.fmt(y1 - y0))

    def changes(self) -> Changes:
        x, y = self.corner
        width = self.state.parse(self.width_.text())
        if self.kind.currentIndex() == 1:
            if width < mm(1):
                raise ValueError("The board must be at least 1 mm wide")
            return ops.set_outline(*circle((x + width // 2, y + width // 2), width // 2))
        height = self.state.parse(self.height_.text())
        if min(width, height) < mm(1):
            raise ValueError("A board side must be at least 1 mm")
        radius = _radius(self.radius.text(), self.state.units)
        if 2 * radius > min(width, height):
            raise ValueError(f"The radius can be at most {self.state.fmt(min(width, height) // 2)}")
        return ops.set_outline(ops.rectangle((x, y), (x + width, y + height)), (radius,) * 4)

    def _check(self) -> None:
        round_ = self.kind.currentIndex() == 1
        self.form.labelForField(self.width_).setText("Diameter" if round_ else "Width")
        for edit in (self.height_, self.radius):
            self.form.setRowVisible(edit, not round_)
        try:
            self.changes()
            problem = ""
        except ValueError as exc:
            problem = str(exc)
        outline = self.state.board.outline
        replaces = outline is not None and not outline.is_rectangle
        self.note.setText(problem or ("This replaces the present shape of the board." if replaces else ""))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(not problem)


class StartDialog(QDialog):
    """First screen: new, open, example or a recent project."""

    def __init__(self, recent: list[Path], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle(APP_NAME)
        self.choice: tuple[str, Path | None] = ("", None)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)
        title = QLabel(f"{APP_NAME} {__version__}")
        title.setProperty("role", "heading")
        font = title.font()
        font.setPointSizeF(font.pointSizeF() * 1.5)
        title.setFont(font)
        layout.addWidget(title)
        for key, text in (
            ("new", "New project"),
            ("open", "Open a project"),
            ("import", "Open a project of another program"),
            ("example", "Open an example"),
            ("guide", "Read the getting-started guide"),
        ):
            button = QPushButton(text)
            button.setMinimumHeight(34)
            button.clicked.connect(lambda _c=False, k=key: self._choose(k))
            layout.addWidget(button)
        if recent:
            layout.addWidget(QLabel("Recent projects"))
            items = QListWidget()
            for path in recent:
                item = QListWidgetItem(path.stem)
                item.setToolTip(str(path))
                item.setData(Qt.ItemDataRole.UserRole, str(path))
                items.addItem(item)
            items.itemActivated.connect(lambda i: self._choose("recent", Path(i.data(Qt.ItemDataRole.UserRole))))
            items.itemClicked.connect(lambda i: self._choose("recent", Path(i.data(Qt.ItemDataRole.UserRole))))
            items.setMaximumHeight(150)
            layout.addWidget(items)
        self.setMinimumWidth(380)

    def _choose(self, key: str, path: Path | None = None) -> None:
        self.choice = (key, path)
        self.accept()


def guide_text() -> str:
    return resources.files("circuitforge").joinpath("resources/getting-started.md").read_text(encoding="utf-8")


class GuideDialog(QDialog):
    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Getting started")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        browser = QTextBrowser()
        browser.setMarkdown(guide_text())
        browser.document().setDocumentMargin(16)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(browser)
        self.resize(640, 680)


class ShortcutsDialog(QDialog):
    def __init__(self, rows: list[tuple[str, str]], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Keyboard shortcuts")
        table = QTableWidget(len(rows), 2)
        table.setHorizontalHeaderLabels(["Action", "Keys"])
        table.verticalHeader().hide()
        table.setShowGrid(False)
        table.setEditTriggers(QTableWidget.EditTrigger.NoEditTriggers)
        table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        for i, (name, keys) in enumerate(rows):
            table.setItem(i, 0, QTableWidgetItem(name))
            table.setItem(i, 1, QTableWidgetItem(keys))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(table)
        self.resize(460, 620)
