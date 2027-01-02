"""The window that finds a 3D shape for a package on the board, and compares several beside each other."""

from __future__ import annotations

import math
from typing import TYPE_CHECKING

from PySide6.QtCore import QItemSelection, QItemSelectionModel, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QResizeEvent
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from ..core import part_models
from ..core.collection import CollectionError, collection
from ..core.meshes import Mesh
from ..core.model import FootprintDef
from ..core.shape_search import EXACT, LIMIT, Fit, Match, find_shapes, first_search
from ..core.shapes import ShapeStore
from .part_finder import QUICK_BYTES, SETTING, EntryList, EntryPainter, file_size
from .view3d import View3D, part_scene
from .widgets import plural

if TYPE_CHECKING:
    from .main_window import MainWindow

#: Shapes beside each other, unless the user wants another number.
CARDS = 4
MOST_CARDS = 16
CARDS_SETTING = "shapes/compare"
#: A card is not made narrower than this, in pixels.
CARD_WIDTH = 198


def fit_text(fit: Fit) -> str:
    if fit.error == math.inf:
        return "The pads have other numbers. Check how it lies on them."
    texts = ["All pads match" if fit.error <= EXACT else f"Pads are up to {fit.error:.2f} mm apart"]
    if fit.unmatched:
        texts.append(f"{plural(fit.unmatched, 'pad')} without a partner")
    return ", ".join(texts)


class ShapeCard(QFrame):
    """One shape on the pads of the board's footprint, with what there is to compare."""

    def __init__(self, finder: ShapeFinder) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.finder = finder
        self.match: Match | None = None
        self.title = QLabel(wordWrap=True)
        self.title.setProperty("role", "heading")
        self.view = View3D()
        self.view.setMinimumSize(170, 120)
        self.view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self.view.failed.connect(lambda _t: QTimer.singleShot(0, self.view, self.view.hide))
        self.facts = QLabel(wordWrap=True)
        self.note = QLabel(wordWrap=True)
        self.note.setProperty("role", "muted")
        self.use = QPushButton()
        self.use.setAutoDefault(False)
        self.use.clicked.connect(lambda: finder.take(self.match))
        layout = QVBoxLayout(self)
        layout.addWidget(self.title)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.facts)
        layout.addWidget(self.note)
        layout.addWidget(self.use)

    def show_match(self, match: Match, footprint: FootprintDef, best: bool) -> None:
        new = self.match is not match
        self.match = match
        self.title.setText(match.entry.name.replace("_", "_\u200b"))  # long names may break there
        self.title.setToolTip(match.entry.description)
        box = match.ref.extent
        size = f"{box[3] - box[0]:.2f} × {box[4] - box[1]:.2f} mm, {box[5]:.2f} mm high" if box else "Size not known"
        lead = "<b>Best match.</b> " if best else ""
        self.facts.setText(f"{lead}{fit_text(match.fit)}.<br>{size}")
        path = match.ref.path
        missing = part_models.missing(path)
        problem = self.finder.failed.get(path, "")
        if not missing:
            self.note.setText("")
        elif self.finder.fetcher.waiting(path):
            self.note.setText("Getting the 3D model…")
        else:
            self.note.setText(problem or "The box has the size of the part.")
        self.note.setVisible(bool(self.note.text()))
        bytes_ = file_size(self.finder.size_of(match))
        self.use.setText(f"Get and use ({bytes_})" if missing else "Use this shape")
        self.use.setToolTip(f"The model comes from {part_models.HOST}" if missing else "")
        self.view.background = QColor(self.finder.window_.colors.theme.canvas)
        self.view.set_scene(part_scene(footprint, self.finder.store.shape(footprint, match.ref).mesh), refit=new)


class CardGrid(QScrollArea):
    """Cards in as many columns as suit their number and the width. It scrolls when they need more height."""

    def __init__(self) -> None:
        super().__init__()
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setMinimumWidth(CARD_WIDTH + self.verticalScrollBar().sizeHint().width())
        content = QWidget()
        self._grid = QGridLayout(content)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self.setWidget(content)
        self._cards: list[ShapeCard] = []
        self.columns = 0

    def arrange(self, cards: list[ShapeCard]) -> None:
        bar = self.verticalScrollBar().sizeHint().width()
        # With a wide font, the texts and the button of a card need more than usual.
        width = max([CARD_WIDTH, *(c.minimumSizeHint().width() + self._grid.horizontalSpacing() for c in cards)])
        room = max(1, (self.maximumViewportSize().width() - bar) // width)
        columns = min(room, math.ceil(math.sqrt(len(cards)))) or 1
        if cards == self._cards and columns == self.columns:
            return
        for card in self._cards:
            self._grid.removeWidget(card)
        self._cards, self.columns = list(cards), columns
        for i, card in enumerate(cards):
            self._grid.addWidget(card, i // columns, i % columns)

    def resizeEvent(self, event: QResizeEvent) -> None:
        super().resizeEvent(event)
        self.arrange(self._cards)


class ShapeFinder(QDialog):
    chosen = Signal(str, object)  # name of the footprint, and its new model

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.window_ = window
        self.setWindowTitle("Search 3D shapes")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.fetcher = window.model_fetcher
        self.fetcher.arrived.connect(self._model_arrived)
        self.store = ShapeStore()
        self.failed: dict[str, str] = {}
        self.footprint: FootprintDef | None = None
        self.found: list[Match] = []

        self.context = QLabel(wordWrap=True)
        self.search = QLineEdit(clearButtonEnabled=True)
        self.search.setPlaceholderText("Name of the package. Empty: everything with the same pads")
        self.model = EntryList()
        self.list = QListView()
        self.list.setUniformItemSizes(True)
        self.list.setSelectionMode(QListView.SelectionMode.ExtendedSelection)
        self.list.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.list.setModel(self.model)
        self.list.setMinimumWidth(240)
        self.list.setAccessibleName("Shapes found")
        self.painter = EntryPainter(QColor(window.colors.theme.muted))
        self.list.setItemDelegate(self.painter)
        self.count = QLabel(wordWrap=True)
        self.count.setProperty("role", "muted")
        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.list, 1)
        column.addWidget(self.count)
        self.most = QSpinBox(minimum=1, maximum=MOST_CARDS)
        self.most.setValue(window.settings.value(CARDS_SETTING, CARDS, type=int))
        self.most.setToolTip(f"The most shapes that are shown beside each other, 1 to {MOST_CARDS}")
        self.most.valueChanged.connect(self._most_changed)
        label = QLabel("Shapes to compare at most")
        label.setBuddy(self.most)
        number = QHBoxLayout()
        number.addWidget(label, 1)
        number.addWidget(self.most)
        column.addLayout(number)

        self.cards: list[ShapeCard] = []
        self.grid = CardGrid()
        self._picked: list[int] = []  # rows that the search selected by itself
        self.get = QPushButton()
        self.get.setAutoDefault(False)
        self.get.clicked.connect(lambda: self._fetch(asked=True))
        self.always = QCheckBox(f"Get the 3D models of parts I look at or place from {part_models.HOST}")
        self.always.setToolTip(
            f"KiCad's library of 3D models is on {part_models.HOST}. Only the name of the model file is sent."
        )
        self.always.toggled.connect(self._always_changed)
        row = QHBoxLayout()
        row.addWidget(self.always, 1)
        row.addWidget(self.get)
        right = QWidget()
        side = QVBoxLayout(right)
        side.setContentsMargins(0, 0, 0, 0)
        side.addWidget(self.grid, 1)
        side.addLayout(row)
        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setStretchFactor(1, 1)
        layout = QVBoxLayout(self)
        layout.addWidget(self.context)
        layout.addWidget(self.search)
        layout.addWidget(splitter, 1)
        screen = window.screen().availableGeometry()
        self.resize(min(1180, screen.width() - 40), min(800, screen.height() - 80))
        splitter.setSizes([330, 830])

        self._typing = QTimer(self, singleShot=True, interval=150)
        self._typing.timeout.connect(self.find)
        self._resting = QTimer(self, singleShot=True, interval=350)
        self._resting.timeout.connect(self._fetch)
        self.search.textChanged.connect(lambda _t: self._typing.start())
        self.search.returnPressed.connect(self.find)
        self.list.selectionModel().selectionChanged.connect(lambda *_a: self._show_cards())
        self.list.doubleClicked.connect(lambda index: self.take(self.found[index.row()]))
        window.state.projectChanged.connect(self.hide)

    # -- searching ------------------------------------------------------------------------

    def open_for(self, footprint: FootprintDef, now: str, who: str = "") -> None:
        self.footprint = footprint
        whom = f" for {who}" if who else ""
        self.context.setText(
            f"3D shapes{whom} with the footprint <b>{footprint.name}</b>. Now: {now[:1].lower()}{now[1:]}."
        )
        self.always.setChecked(self.fetching)
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        text, problem = "", ""
        try:
            text = first_search(footprint)
        except CollectionError as exc:
            problem = str(exc)
        finally:
            QApplication.restoreOverrideCursor()
        if problem:
            self.window_.show_message(problem, True)
            return
        self.search.setText(text)
        self.show()
        self.raise_()
        self.activateWindow()
        self.search.setFocus()
        self.search.selectAll()
        self.find()

    def find(self) -> None:
        self._typing.stop()
        if self.footprint is None:
            return
        self.found = find_shapes(self.search.text(), self.footprint)
        self.list.selectionModel().blockSignals(True)
        self.model.show([m.entry for m in self.found])
        self.list.selectionModel().blockSignals(False)
        self._pick()
        self.list.scrollToTop()

    def _pick(self) -> None:
        """Select those that fit, which are compared at once. The best one is shown in any case."""
        most = self.most.value()
        good = [i for i, m in enumerate(self.found[:most]) if not m.fit.unmatched and m.fit.error <= 5 * EXACT]
        self._picked = good or ([0] if self.found else [])
        rows = QItemSelection()
        for row in self._picked:
            rows.select(self.model.index(row), self.model.index(row))
        pick = self.list.selectionModel()
        pick.blockSignals(True)
        pick.select(rows, QItemSelectionModel.SelectionFlag.ClearAndSelect)
        pick.blockSignals(False)
        self.list.viewport().update()
        self._show_cards()

    def _most_changed(self, most: int) -> None:
        self.window_.settings.setValue(CARDS_SETTING, most)
        if self._rows() == self._picked:
            self._pick()
        else:  # what the user has selected stays
            self._show_cards()

    def _rows(self) -> list[int]:
        return sorted(i.row() for i in self.list.selectionModel().selectedIndexes())

    def shown(self) -> list[Match]:
        return [self.found[r] for r in self._rows()[: self.most.value()] if r < len(self.found)]

    def _show_cards(self) -> None:
        self._resting.stop()
        shown = self.shown()
        before = [card.match for card in self.cards if not card.isHidden()]
        while len(self.cards) < len(shown):
            self.cards.append(ShapeCard(self))
        self.grid.arrange(self.cards[: len(shown)])
        for card in self.cards[len(shown) :]:
            card.hide()
        for card, match in zip(self.cards, shown, strict=False):
            card.show()
            if self.footprint:
                card.show_match(match, self.footprint, len(self.found) > 1 and match is self.found[0])
        self.grid.arrange(self.cards[: len(shown)])  # again, as new cards only have their texts now
        if before != shown:
            QTimer.singleShot(0, self, self._fit_cards)  # when the cards have their new sizes
        chosen, most = len(self._rows()), self.most.value()
        if not self.found:
            text = "Nothing found. Try fewer words, or leave the line empty to see every shape for the same pads."
        else:
            count = f"The best {LIMIT} shapes" if len(self.found) == LIMIT else plural(len(self.found), "shape")
            text = f"{count}, the best match first."
            if chosen > most:
                text += f" The first {most} of {chosen} selected ones are shown."
            elif len(self.found) > 1 and most > 1:
                text += f" Hold Ctrl and click to compare up to {most}."
        self.count.setText(text)
        wanted = self._wanted()
        self.get.setVisible(bool(wanted))
        total = file_size(sum(self.size_of(m) for m in wanted))
        self.get.setText(f"Get {plural(len(wanted), '3D model')} to compare ({total})")
        if self.fetching and any(self._quick(m) for m in wanted):
            self._resting.start()

    def _fit_cards(self) -> None:
        for card in self.cards:
            if not card.isHidden():
                card.view.fit()

    # -- the models -----------------------------------------------------------------------

    @property
    def fetching(self) -> bool:
        return bool(self.window_.settings.value(SETTING, False, type=bool))

    def _always_changed(self, on: bool) -> None:
        self.window_.settings.setValue(SETTING, on)
        if on:
            self._fetch()

    @staticmethod
    def size_of(match: Match) -> int:
        return (collection().model_file(match.ref.path) or (0, ""))[0]

    def _quick(self, match: Match) -> bool:
        return match.ref.path not in self.failed and self.size_of(match) <= QUICK_BYTES

    def _wanted(self) -> list[Match]:
        paths = ((m, m.ref.path) for m in self.shown())
        return [m for m, path in paths if part_models.missing(path) and not self.fetcher.waiting(path)]

    def _fetch(self, asked: bool = False) -> None:
        wanted = [m for m in self._wanted() if asked or self._quick(m)]
        if not wanted or not self.isVisible():
            return
        for match in wanted:
            self.failed.pop(match.ref.path, None)
        self.fetcher.want([m.ref.path for m in wanted], first=True)
        self._show_cards()

    def _model_arrived(self, path: str, mesh: object, problem: str) -> None:
        if isinstance(mesh, Mesh):
            self.failed.pop(path, None)
            self.store.remember(path, mesh)
        else:
            self.failed[path] = problem
        if self.isVisible() and any(m.ref.path == path for m in self.shown()):
            self._show_cards()

    # -- choosing -------------------------------------------------------------------------

    def take(self, match: Match | None) -> None:
        if match is None or self.footprint is None:
            return
        self.hide()
        self.chosen.emit(self.footprint.name, match.ref)

    def restyle(self) -> None:
        self.painter.muted = QColor(self.window_.colors.theme.muted)
        self.list.viewport().update()
        if self.isVisible():
            self._show_cards()

    def closing(self) -> None:
        for card in self.cards:
            card.view.closing()
