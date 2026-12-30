"""Dialogs: new project, start screen and help."""

from __future__ import annotations

import re
from importlib import resources
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QCheckBox,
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
from ..core.project import SUFFIX
from ..core.units import Unit, mm, parse_length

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
        self.rectangle.toggled.connect(self.board_width.setEnabled)
        self.rectangle.toggled.connect(self.board_height.setEnabled)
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
        form.addRow(self.note)
        form.addRow(self.buttons)
        self.setMinimumWidth(460)
        for edit in (self.name, self.folder, self.board_width, self.board_height):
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

    def _check(self) -> None:
        problem = name_problem(self.name.text().strip())
        if not problem and not self.folder.text().strip():
            problem = "Choose a folder"
        if not problem:
            try:
                _ = self.size_nm
            except ValueError as exc:
                problem = str(exc)
        if not problem and self.path.exists():
            problem = f"{self.path} already exists"
        self.note.setText(problem or f"Creates {self.path}")
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(problem is None)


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
            ("example", "Open the example board"),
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
