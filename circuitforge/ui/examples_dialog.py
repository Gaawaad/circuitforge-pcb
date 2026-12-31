"""Shows the example projects, so that one can be chosen."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtWidgets import (
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..core.examples import EXAMPLES, Example, open_example
from ..core.geometry import bbox_of
from ..core.model import Layer
from ..core.project import Project
from .board_image import board_image
from .drafter import DraftView
from .theme import Palette


class _Picture(QWidget):
    """A picture that keeps its proportions."""

    def __init__(self) -> None:
        super().__init__()
        self.picture = QPixmap()
        self.setMinimumSize(200, 120)

    def sizeHint(self) -> QSize:
        return QSize(420, 260)

    def show_picture(self, picture: QPixmap) -> None:
        self.picture = picture
        self.update()

    def paintEvent(self, _event) -> None:
        if self.picture.isNull():
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        size = self.picture.size().scaled(self.size(), Qt.AspectRatioMode.KeepAspectRatio)
        x, y = (self.width() - size.width()) // 2, (self.height() - size.height()) // 2
        p.drawPixmap(x, y, size.width(), size.height(), self.picture)
        p.end()


class ExamplesDialog(QDialog):
    def __init__(self, palette: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Examples")
        self._loaded: dict[str, tuple[Project, QPixmap]] = {}
        self.list = QListWidget()
        self.list.setMinimumWidth(250)
        for example in EXAMPLES:
            item = QListWidgetItem(example.title)
            item.setData(Qt.ItemDataRole.UserRole, example.key)
            self.list.addItem(item)
        self.title, self.about, self.tryout = QLabel(), QLabel(), QLabel()
        self.title.setProperty("role", "heading")
        for label in (self.about, self.tryout):
            label.setWordWrap(True)
        self.sheet = DraftView(palette)
        self.board = _Picture()
        pictures = QSplitter(Qt.Orientation.Vertical)
        pictures.addWidget(self.sheet)
        pictures.addWidget(self.board)
        pictures.setStretchFactor(0, 3)
        pictures.setStretchFactor(1, 2)
        pictures.setChildrenCollapsible(False)
        side = QVBoxLayout()
        side.addWidget(self.title)
        side.addWidget(self.about)
        side.addWidget(self.tryout)
        side.addWidget(pictures, 1)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Open | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        row = QHBoxLayout()
        row.addWidget(self.list)
        row.addLayout(side, 1)
        layout = QVBoxLayout(self)
        layout.addLayout(row, 1)
        layout.addWidget(self.buttons)
        self.list.currentRowChanged.connect(self._show)
        self.list.itemActivated.connect(lambda _item: self.accept())
        self.list.setCurrentRow(0)
        self.resize(980, 720)

    @property
    def example(self) -> Example:
        return EXAMPLES[max(0, self.list.currentRow())]

    def _show(self, _row: int) -> None:
        example = self.example
        if example.key not in self._loaded:
            project = open_example(example.key)
            assert project.board.outline
            picture = board_image(project.board, Layer.TOP, bbox_of(project.board.outline.points), 14)
            self._loaded[example.key] = project, QPixmap.fromImage(picture)
        project, picture = self._loaded[example.key]
        self.title.setText(example.title)
        self.about.setText(example.about)
        self.tryout.setText(example.tryout)
        self.sheet.show_sheet(project.schematic, set())
        self.board.show_picture(picture)
