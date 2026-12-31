"""Find parts: the window that searches the parts collection, and what happens with the part that is chosen."""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Iterable
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QAbstractListModel, QModelIndex, QObject, QRect, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QFont, QFontMetrics, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSplitter,
    QStyle,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from ..core import part_models, sheet_ops
from ..core.collection import CollectionError, Entry, Part, Print, collection
from ..core.meshes import Mesh, MeshError, read_model
from ..core.model import Board, Component, FootprintDef, Outline
from ..core.schematic import SymbolDef
from ..core.shapes import ShapeStore
from ..core.user_library import CATEGORY, LibraryError, Parts
from .panels import FootprintPreview
from .sheet_panels import SymbolPreview
from .view3d import View3D, board_scene
from .widgets import plural

if TYPE_CHECKING:
    from .main_window import MainWindow

SETTING = "parts/fetch_models"
#: Larger models are only fetched for a preview when the button is pressed.
QUICK_BYTES = 3_000_000
ENTRY_ROLE = Qt.ItemDataRole.UserRole


class ModelFetcher(QObject):
    """Fetches 3D models beside the window, one after the other."""

    #: path of the model, its shape or None, and what went wrong
    arrived = Signal(str, object, str)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._queue: list[str] = []
        self._busy = False

    def waiting(self, path: str) -> bool:
        with self._lock:
            return path in self._queue

    def want(self, paths: Iterable[str], first: bool = False) -> None:
        with self._lock:
            new = [p for p in dict.fromkeys(paths) if p not in self._queue[:1] or not self._busy]
            rest = [p for p in self._queue if p not in new]
            if first and self._busy:
                self._queue = [*rest[:1], *new, *rest[1:]]
            else:
                self._queue = [*new, *rest] if first else [*rest, *new]
            if self._busy or not self._queue:
                return
            self._busy = True
        threading.Thread(target=self._run, name="3D models", daemon=True).start()

    def forget(self) -> None:
        """Drop what was not started yet."""
        with self._lock:
            self._queue = self._queue[:1] if self._busy else []

    def _run(self) -> None:
        while True:
            with self._lock:
                if not self._queue:
                    self._busy = False
                    return
                path = self._queue[0]
            mesh, problem = self._get(path)
            with self._lock:
                self._queue = [p for p in self._queue if p != path]
            try:
                self.arrived.emit(path, mesh, problem)
            except RuntimeError:
                return  # the window was closed meanwhile

    @staticmethod
    def _get(path: str) -> tuple[Mesh | None, str]:
        try:
            known = collection().model_file(path)
            if known is None:
                return None, "KiCad's library has no such 3D model"
            return read_model(part_models.download(path, *known)), ""
        except (part_models.ModelError, MeshError, CollectionError) as exc:
            return None, str(exc)


# -- the list -------------------------------------------------------------------------------


class EntryList(QAbstractListModel):
    def __init__(self) -> None:
        super().__init__()
        self.entries: list[Entry] = []

    def show(self, entries: list[Entry]) -> None:
        self.beginResetModel()
        self.entries = entries
        self.endResetModel()

    def rowCount(self, parent: QModelIndex | None = None) -> int:
        return 0 if parent and parent.isValid() else len(self.entries)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        entry = self.entries[index.row()]
        if role == ENTRY_ROLE:
            return entry
        if role == Qt.ItemDataRole.DisplayRole:
            return entry.name
        if role == Qt.ItemDataRole.ToolTipRole:
            return f"{entry.name}\n{entry.description}" if entry.description else entry.name
        return None


class EntryPainter(QStyledItemDelegate):
    """The name, and below it what the part is."""

    def __init__(self, muted: QColor) -> None:
        super().__init__()
        self.muted = muted

    def sizeHint(self, option: QStyleOptionViewItem, _index: QModelIndex) -> QSize:
        return QSize(100, 2 * QFontMetrics(option.font).height() + 10)

    def paint(self, p: QPainter, option: QStyleOptionViewItem, index: QModelIndex) -> None:
        self.initStyleOption(option, index)
        option.text = ""
        style = option.widget.style() if option.widget else QApplication.style()
        style.drawControl(QStyle.ControlElement.CE_ItemViewItem, option, p, option.widget)
        entry: Entry = index.data(ENTRY_ROLE)
        chosen = bool(option.state & QStyle.StateFlag.State_Selected)
        color = option.palette.highlightedText().color() if chosen else option.palette.text().color()
        box = option.rect.adjusted(8, 4, -8, -4)
        half = box.height() // 2
        bold = QFont(option.font)
        bold.setWeight(QFont.Weight.DemiBold)
        lines = (
            (bold, color, QRect(box.x(), box.y(), box.width(), half), entry.name),
            (
                option.font,
                color if chosen else self.muted,
                QRect(box.x(), box.y() + half, box.width(), half),
                entry.description or entry.group,
            ),
        )
        p.save()
        for font, ink, place, text in lines:
            p.setFont(font)
            p.setPen(ink)
            shown = QFontMetrics(font).elidedText(text, Qt.TextElideMode.ElideRight, place.width())
            p.drawText(place, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, shown)
        p.restore()


# -- the window -----------------------------------------------------------------------------


class PartFinder(QDialog):
    """Search on the left, the chosen part on the right."""

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.window_, self.state = window, window.state
        self.setWindowTitle("Find parts")
        self.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        self.fetcher = window.model_fetcher
        self.fetcher.arrived.connect(self._model_arrived)
        self.store = ShapeStore()
        self.part: Part | None = None  # chosen in the list of parts
        self.print: Print | None = None  # the footprint that is shown
        #: symbols of the design that wait for another footprint: ids, their names, and the pins
        self.users: tuple[tuple[str, ...], str, frozenset[str]] | None = None
        self._fitting: Part | None = None  # the list shows all footprints that fit this part
        self._loaded = False
        self._failed_models: dict[str, str] = {}

        self.kinds = QTabBar(drawBase=False, expanding=False)
        self.kinds.addTab("Parts")
        self.kinds.addTab("Footprints")
        self.search = QLineEdit(clearButtonEnabled=True)
        self.search.setPlaceholderText("Search by name or purpose, such as LM358, buck converter or usb c")
        self.context = QLabel(wordWrap=True)
        self.back = QPushButton("Back to the parts")
        self.back.clicked.connect(self.leave_choice)
        self.groups = QListWidget()
        self.groups.setMinimumWidth(170)
        self.groups.setAccessibleName("Kinds of parts")
        self.model = EntryList()
        self.list = QListView()
        self.list.setUniformItemSizes(True)
        self.list.setVerticalScrollMode(QListView.ScrollMode.ScrollPerPixel)
        self.list.setModel(self.model)
        self.list.setMinimumWidth(260)
        self.list.setAccessibleName("Parts found")
        self.painter = EntryPainter(QColor(window.colors.theme.muted))
        self.list.setItemDelegate(self.painter)
        self.count = QLabel(wordWrap=True)
        self.count.setProperty("role", "muted")

        layout = QVBoxLayout(self)
        top = QHBoxLayout()
        top.addWidget(self.kinds)
        top.addWidget(self.search, 1)
        layout.addLayout(top)
        choice = QHBoxLayout()
        choice.addWidget(self.context, 1)
        choice.addWidget(self.back)
        layout.addLayout(choice)
        middle = QWidget()
        column = QVBoxLayout(middle)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.list, 1)
        column.addWidget(self.count)
        self.splitter = QSplitter()
        self.splitter.setChildrenCollapsible(False)
        for widget in (self.groups, middle, self._details()):
            self.splitter.addWidget(widget)
        self.splitter.setStretchFactor(1, 2)
        self.splitter.setStretchFactor(2, 3)
        layout.addWidget(self.splitter, 1)
        self.credit = QLabel()
        self.credit.setProperty("role", "muted")
        self.credit.setOpenExternalLinks(True)
        self.credit.setWordWrap(True)
        layout.addWidget(self.credit)

        self._typing = QTimer(self, singleShot=True, interval=120)
        self._typing.timeout.connect(self.find)
        self._resting = QTimer(self, singleShot=True, interval=350)
        self._resting.timeout.connect(self._fetch_shown)
        self.search.textChanged.connect(lambda _t: self._typing.start())
        self.kinds.currentChanged.connect(self._kind_changed)
        self.groups.currentItemChanged.connect(lambda *_a: self._list_group())
        self.list.selectionModel().currentChanged.connect(lambda *_a: self._picked())
        self.list.doubleClicked.connect(lambda _i: self.place())
        self.search.returnPressed.connect(self._enter)
        screen = window.screen().availableGeometry()
        self.resize(min(1180, screen.width() - 40), min(780, screen.height() - 80))
        self.splitter.setSizes([200, 360, 600])

    def _details(self) -> QWidget:
        side = QWidget()
        layout = QVBoxLayout(side)
        layout.setContentsMargins(0, 0, 0, 0)
        self.title = QLabel(wordWrap=True, textInteractionFlags=Qt.TextInteractionFlag.TextSelectableByMouse)
        font = self.title.font()
        font.setPointSizeF(font.pointSizeF() * 1.3)
        self.title.setFont(font)
        self.title.setProperty("role", "heading")
        self.about = QLabel(wordWrap=True)
        self.sheet = QPushButton("Open datasheet")
        self.sheet.clicked.connect(self._open_datasheet)
        head = QHBoxLayout()
        head.addWidget(self.title, 1)
        head.addWidget(self.sheet, 0, Qt.AlignmentFlag.AlignTop)
        self.symbol_view = SymbolPreview(self.window_.sheet.renderer)
        self.print_view = FootprintPreview(self.window_.pcb.renderer)
        for view in (self.symbol_view, self.print_view):
            view.setMinimumSize(180, 150)
            view.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        pictures = QSplitter()
        pictures.setChildrenCollapsible(False)
        pictures.addWidget(self.symbol_view)
        pictures.addWidget(self.print_view)
        self.solid: View3D | None = None  # made when it is first needed
        self.solid_place = QVBoxLayout()
        self.solid_place.setContentsMargins(0, 0, 0, 0)
        lower = QWidget()
        lower.setLayout(self.solid_place)
        lower.setMinimumHeight(150)
        self.solid_box = lower
        halves = QSplitter(Qt.Orientation.Vertical)
        halves.setChildrenCollapsible(False)
        halves.addWidget(pictures)
        halves.addWidget(lower)
        halves.setStretchFactor(0, 1)
        halves.setStretchFactor(1, 1)
        halves.setSizes([290, 290])
        self.fit = QLabel(wordWrap=True)
        self.packages = QComboBox()
        self.packages.setMaxVisibleItems(20)
        self.packages.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.packages.setMinimumContentsLength(16)
        self.packages.setAccessibleName("Footprint")
        self.packages.activated.connect(lambda _i: self._package_chosen())
        self.others = QPushButton("Other footprints…")
        self.others.setToolTip("Search all footprints that have a pad for every pin")
        self.others.clicked.connect(self._choose_other)
        self.package_label = QLabel("Footprint")
        choice = QHBoxLayout()
        choice.addWidget(self.package_label)
        choice.addWidget(self.packages, 1)
        choice.addWidget(self.others)
        self.solid_note = QLabel(wordWrap=True)
        self.solid_note.setProperty("role", "muted")
        self.fetch = QPushButton("Get 3D model")
        self.fetch.clicked.connect(lambda: self._fetch_shown(asked=True))
        solid_row = QHBoxLayout()
        solid_row.addWidget(self.solid_note, 1)
        solid_row.addWidget(self.fetch)
        self.always = QCheckBox(f"Get the 3D models of parts I look at or place from {part_models.HOST}")
        self.always.setToolTip(
            f"KiCad's library of 3D models is on {part_models.HOST}. Only the name of the model file is sent."
        )
        self.always.setChecked(self.fetching)
        self.always.toggled.connect(self._always_changed)
        self.keep = QPushButton("Add to my library")
        self.keep.setToolTip("Keep the symbol and this footprint in the Library panel, for all projects")
        self.keep.clicked.connect(self.add_to_library)
        self.go = QPushButton("Place in schematic")
        self.go.setDefault(True)
        self.go.clicked.connect(self.place)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        buttons.addWidget(self.keep)
        buttons.addWidget(self.go)
        layout.addLayout(head)
        layout.addWidget(self.about)
        layout.addWidget(halves, 1)
        layout.addLayout(choice)
        layout.addWidget(self.fit)
        layout.addLayout(solid_row)
        layout.addWidget(self.always)
        layout.addLayout(buttons)
        return side

    # -- opening --------------------------------------------------------------------------

    def open_with(self, text: str | None = None, footprints: bool = False) -> None:
        """Show the window. ``text`` replaces what was searched last."""
        self.users = self._fitting = None
        self._show_choice()
        if text is not None:
            self.search.setText(text)
        self.kinds.setCurrentIndex(int(footprints))
        self._present()

    def choose_for(self, ids: Iterable[str]) -> None:
        """Look for another footprint for parts of the schematic."""
        symbols = [s for s in self.state.sheet.design.parts if s.id in set(ids)]
        if not symbols:
            return
        pins = frozenset(s.pad_for(p.number) for s in symbols for p in s.symbol.pins)
        names = ", ".join(s.ref for s in symbols[:4]) + ("…" if len(symbols) > 4 else "")
        self._fitting, self.users = None, (tuple(s.id for s in symbols), names, pins)
        self._show_choice()
        self.search.clear()
        self.kinds.setCurrentIndex(1)
        self._present()

    def _present(self) -> None:
        self.show()
        self.raise_()
        self.activateWindow()
        self.search.setFocus()
        self.search.selectAll()
        if not self._loaded:
            QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
            try:
                collection().load()
                self._loaded = True
            except CollectionError as exc:
                self.count.setText(str(exc))
                self.window_.log_error(str(exc))
                return
            finally:
                QApplication.restoreOverrideCursor()
            self.credit.setText(
                f"{len(collection().parts):,} parts and {len(collection().footprints):,} footprints from the"
                f' <a href="https://www.kicad.org/libraries/license/">KiCad libraries</a>'
                f" {collection().version}, converted, under CC BY-SA 4.0. Your own designs are free of that licence."
                " Compare a part with its datasheet before you order."
            )
        self.find()

    # -- searching ------------------------------------------------------------------------

    @property
    def footprints_shown(self) -> bool:
        return self.kinds.currentIndex() == 1

    @property
    def needed(self) -> frozenset[str]:
        """The pads that a footprint must have at the moment."""
        if self.users:
            return self.users[2]
        if self._fitting:
            return frozenset(p.number for p in collection().symbol(self._fitting).pins)
        return frozenset()

    def _kind_changed(self) -> None:
        if not self.footprints_shown and (self.users or self._fitting):
            self.users = self._fitting = None
            self._show_choice()
        self.find()

    def _show_choice(self) -> None:
        name = self.users[1] if self.users else self._fitting.name if self._fitting else ""
        self.context.setVisible(bool(name))
        self.back.setVisible(self._fitting is not None)
        self.context.setText(f"Footprints with a pad for every pin of <b>{name}</b>")

    def find(self) -> None:
        """Search again, and count what is found of every kind."""
        self._typing.stop()
        if not self._loaded:
            return
        needed = self.needed
        text = self.search.text()
        self.found = collection().search(text, self.footprints_shown, pins=needed or None)
        self._hint = ""
        if not self.found and not self.footprints_shown and (near := collection().similar(text)):
            self.found, self._hint = near, f"Nothing is called {text.strip()}. These have the same number: "
        # The other list may have it, such as a battery holder, which is only a footprint.
        free = not self.users and not self._fitting
        for index, noun in enumerate(("Parts", "Footprints")):
            here = index == self.kinds.currentIndex()
            count = len(self.found) if here else len(collection().search(text, index == 1)) if free else 0
            self.kinds.setTabText(index, f"{noun} ({count:,})" if text.strip() and (here or free) else noun)
        chosen = self.groups.currentItem()
        wanted = chosen.data(ENTRY_ROLE) if chosen else ""
        self.groups.blockSignals(True)
        self.groups.clear()
        counts = Counter(e.group for e in self.found)
        for name in ("", *sorted(counts, key=str.casefold)):
            item = QListWidgetItem(f"{name or 'All kinds'} ({counts[name] if name else len(self.found):,})")
            item.setData(ENTRY_ROLE, name)
            self.groups.addItem(item)
            if name == wanted:
                self.groups.setCurrentItem(item)
        if self.groups.currentRow() < 0:
            self.groups.setCurrentRow(0)
        self.groups.blockSignals(False)
        self._list_group()

    def _list_group(self) -> None:
        item = self.groups.currentItem()
        group = item.data(ENTRY_ROLE) if item else ""
        entries = [e for e in self.found if not group or e.group == group]
        self.model.show(entries)
        noun = "footprint" if self.footprints_shown else "part"
        self.count.setText(f"{self._hint}{len(entries):,} {noun}{'' if len(entries) == 1 else 's'}")
        if entries:
            self.list.setCurrentIndex(self.model.index(0))
            self.list.scrollToTop()
        else:
            self.count.setText(
                "Nothing found. Try fewer words, or a part of the name. A part that a website offers for KiCad"
                " can be added with Library > Import parts."
            )
            self._show(None, None)

    def _enter(self) -> None:
        if self._typing.isActive():
            self.find()
        self.list.setFocus()

    # -- the chosen part ------------------------------------------------------------------

    def _picked(self) -> None:
        entry = self.list.currentIndex().data(ENTRY_ROLE)
        if isinstance(entry, Part):
            prints = [collection().footprints[i] for i in entry.footprints]
            self._show(entry, prints[0] if prints else None)
        else:
            self._show(self._fitting, entry)

    def _show(self, part: Part | None, print_: Print | None) -> None:
        listing = not self.footprints_shown
        self.part, self.print = part, print_
        shown: Entry | None = part if listing else print_
        self.title.setText(shown.name if shown else "")
        self.about.setText(shown.description if shown else "")
        self.sheet.setVisible(bool(part and part.datasheet))
        self.sheet.setToolTip(part.datasheet if part else "")
        self.symbol_view.setVisible(listing or self._fitting is not None)
        self.symbol_view.show_symbol(collection().symbol(part) if part else None)
        self.packages.clear()
        for widget in (self.packages, self.others, self.package_label):
            widget.setVisible(listing and part is not None)
        if part and listing:
            for index in part.footprints:
                self.packages.addItem(collection().footprints[index].name, index)
            if print_ and self.packages.findData(print_.index) < 0:
                self.packages.insertItem(0, print_.name, print_.index)
            self.packages.setCurrentIndex(self.packages.findData(print_.index) if print_ else -1)
            self.packages.setEnabled(self.packages.count() > 0)
            self.packages.setPlaceholderText("None is suggested")
        self._show_print()
        self.keep.setEnabled(shown is not None)
        self.go.setEnabled(shown is not None)
        if self.users:
            self.go.setText(f"Use for {self.users[1]}")
        elif self._fitting:
            self.go.setText("Use this footprint")
        else:
            self.go.setText("Place in schematic" if listing else "Place on board")
        self.keep.setVisible(not self.users and not self._fitting)

    def _show_print(self) -> None:
        """The footprint, how it fits, and its 3D model."""
        entry, part = self.print, self.part
        footprint = collection().footprint(entry) if entry else None
        self.print_view.show_footprint(footprint)
        texts = []
        if part and entry:
            pins = {p.number for p in collection().symbol(part).pins}
            extra = sorted(entry.pads - pins - {""})
            texts.append(f"Each of the {len(pins)} pins has its pad." if len(pins) > 1 else "The pin has its pad.")
            if extra:
                more = "…" if len(extra) > 4 else ""
                texts.append(f"{plural(len(extra), 'pad')} without a pin: {', '.join(extra[:4])}{more}.")
        elif part:
            texts.append("KiCad suggests no footprint for this part. Look for one with Other footprints.")
        elif entry:
            texts.append(f"{plural(len(entry.pads - {''}), 'pad')}, {entry.group}.")
        if entry and entry.long_holes:
            texts.append(
                "<b>Some holes are long in reality.</b> CircuitForge has only round ones, so the part will not fit"
                " without changing them."
            )
        if entry and entry.special_pads:
            texts.append("Some pads have a shape of their own and became rectangles.")
        self.fit.setText(" ".join(texts))
        self.fit.setVisible(bool(texts))
        self._show_solid(footprint)

    # -- the 3D model ---------------------------------------------------------------------

    @property
    def fetching(self) -> bool:
        return bool(self.window_.settings.value(SETTING, False, type=bool))

    def _always_changed(self, on: bool) -> None:
        self.window_.settings.setValue(SETTING, on)
        if on:
            self._fetch_shown()

    def _show_solid(self, footprint: FootprintDef | None) -> None:
        self._resting.stop()
        ref = footprint.model if footprint else None
        self.fetch.setVisible(False)
        if footprint is None or ref is None:
            self.solid_note.setText("There is no 3D model of this footprint." if footprint else "")
        elif not part_models.missing(ref.path):
            self.solid_note.setText("3D model from KiCad's library.")
        else:
            size = (collection().model_file(ref.path) or (0, ""))[0]
            large = f"{size / 1e6:.1f} MB" if size >= 1e5 else f"{max(1, size // 1000)} KB"
            if self.fetcher.waiting(ref.path):
                self.solid_note.setText("Getting the 3D model…")
            else:
                problem = self._failed_models.get(ref.path)
                self.solid_note.setText(problem or "The box has the size of the part.")
                self.fetch.setText(f"Get 3D model ({large})")
                self.fetch.setVisible(True)
                if self.fetching and not problem and size <= QUICK_BYTES:
                    self._resting.start()
        self._draw_solid(footprint)

    def _draw_solid(self, footprint: FootprintDef | None) -> None:
        if footprint is None or footprint.model is None:
            self.solid_box.hide()
            return
        if not self.isVisible():
            return
        if self.solid is None:
            self.solid = View3D()
            self.solid.setMinimumSize(200, 140)
            self.solid.failed.connect(lambda _t: self.solid_box.hide())
            self.solid_place.addWidget(self.solid)
        if self.solid.problem:
            return
        self.solid_box.show()
        x0, y0, x1, y1 = footprint.courtyard
        rim = 1_000_000
        board = Board()
        comp = Component("part", "", "", footprint, (0, 0))
        edge = ((x0 - rim, y0 - rim), (x1 + rim, y0 - rim), (x1 + rim, y1 + rim), (x0 - rim, y1 + rim))
        board.apply({"outline": Outline(edge), comp.id: comp})
        scene = board_scene(board)
        shape = self.store.shape(footprint, footprint.model)
        scene.shapes = {footprint.name: shape.mesh}
        scene.parts = [(comp, footprint.name, False)]
        self.solid.background = QColor(self.window_.colors.theme.canvas)
        self.solid.set_scene(scene, refit=True)

    def _fetch_shown(self, asked: bool = False) -> None:
        footprint = self._footprint()
        if footprint is None or footprint.model is None or not part_models.missing(footprint.model.path):
            return
        path = footprint.model.path
        if asked:
            self._failed_models.pop(path, None)
        if path not in self._failed_models:
            self.fetcher.want([path], first=True)
            self.fetch.setVisible(False)
            self.solid_note.setText("Getting the 3D model…")

    def _model_arrived(self, path: str, mesh: object, problem: str) -> None:
        if isinstance(mesh, Mesh):
            self._failed_models.pop(path, None)
            self.store.remember(path, mesh)
        else:
            self._failed_models[path] = problem
        footprint = self._footprint()
        if self.isVisible() and footprint and footprint.model and footprint.model.path == path:
            self._show_solid(footprint)

    # -- choosing a footprint -------------------------------------------------------------

    def _footprint(self) -> FootprintDef | None:
        return collection().footprint(self.print) if self.print else None

    def _package_chosen(self) -> None:
        index = self.packages.currentData()
        if index is not None:
            self.print = collection().footprints[index]
            self._show_print()

    def _choose_other(self) -> None:
        self._fitting = self.part
        self._before = (self.search.text(), self.list.currentIndex().row())
        self._show_choice()
        self.search.blockSignals(True)
        self.search.clear()
        self.search.blockSignals(False)
        self.kinds.setCurrentIndex(1)

    def leave_choice(self, chosen: Print | None = None) -> None:
        """Back to the list of parts, with the same part as before."""
        part = self._fitting
        text, row = self._before
        self._fitting = None
        self._show_choice()
        self.search.blockSignals(True)
        self.search.setText(text)
        self.search.blockSignals(False)
        self.kinds.setCurrentIndex(0)
        if part and (index := self.model.index(row)).isValid() and index.data(ENTRY_ROLE) is part:
            self.list.setCurrentIndex(index)
            if isinstance(chosen, Print):
                self._show(part, chosen)

    # -- what the buttons do --------------------------------------------------------------

    def _open_datasheet(self) -> None:
        if self.part and self.part.datasheet:
            QDesktopServices.openUrl(QUrl(self.part.datasheet))

    def place(self) -> None:
        """What the main button says."""
        window = self.window_
        footprint = self._footprint()
        if self._fitting:
            self.leave_choice(self.print)
            return
        if self.users and footprint:
            ids, names, _ = self.users
            self._want_model(footprint)
            name = self.state.bring_footprint(footprint)
            self.hide()
            sheet = self.state.sheet
            if sheet.run("Change footprint", lambda: sheet_ops.set_footprint(sheet.design, ids, name)):
                window.show_message(f"{names} has the footprint {name} now", False)
            return
        if self.footprints_shown:
            if footprint:
                self._want_model(footprint)
                self.hide()
                window.show_workspace("pcb")
                window.pcb.place_footprint(footprint)
            return
        if self.part is None:
            return
        symbol = collection().symbol(self.part, self.print)
        if footprint:
            self._want_model(footprint)
            name = self.state.bring_footprint(footprint)
            rest = tuple(n for n in symbol.footprints if n not in (footprint.name, name))
            symbol = replace(symbol, footprints=(name, *rest))
        self.hide()
        window.show_workspace("schematic")
        properties = (("Datasheet", self.part.datasheet),) if self.part.datasheet else ()
        window.sheet.place_symbol(symbol, properties)

    def _want_model(self, footprint: FootprintDef) -> None:
        """Get the 3D model of a part that is placed. The first time, ask whether that is wanted."""
        ref = footprint.model
        if ref is None or not part_models.missing(ref.path):
            return
        settings = self.window_.settings
        if not settings.contains(SETTING):
            box = QMessageBox(self)
            box.setWindowTitle("3D models")
            box.setIcon(QMessageBox.Icon.Question)
            box.setText(f"Get the 3D models of the parts you use from {part_models.HOST}?")
            box.setInformativeText(
                "KiCad's 3D models take several gigabytes together, so each one is fetched when you need it. Only the"
                " name of the model file is sent. Without it, the 3D view shows a box of the right size. You can"
                " change this in Find parts."
            )
            yes = box.addButton("Get 3D models", QMessageBox.ButtonRole.AcceptRole)
            box.addButton("Not now", QMessageBox.ButtonRole.RejectRole)
            box.exec()
            # The box sets the setting too when it changes, but not when it was off already.
            settings.setValue(SETTING, box.clickedButton() is yes)
            self.always.setChecked(self.fetching)
        if self.fetching:
            self.fetcher.want([ref.path])

    def add_to_library(self) -> None:
        footprint = self._footprint()
        new = Parts()
        if footprint:
            self._want_model(footprint)
            new.footprints[footprint.name] = replace(footprint, category=CATEGORY)
        title = footprint.name if footprint else ""
        if self.part and not self.footprints_shown:
            symbol: SymbolDef = collection().symbol(self.part, self.print)
            title = symbol.name
            new.symbols[symbol.name] = replace(symbol, category=CATEGORY)
        own = self.window_.own_parts
        try:
            renamed = own.library.take_in(new)
        except LibraryError as exc:
            own._failed(exc, self)
            return
        own._changed()
        called = renamed.get(title, title)
        self.count.setText(f"{called} is in your library now")
        self.window_.show_message(f"Added {called} to your library", False)

    # -- window ---------------------------------------------------------------------------

    def restyle(self) -> None:
        self.painter.muted = QColor(self.window_.colors.theme.muted)
        self.list.viewport().update()
        if self.isVisible():
            self._draw_solid(self._footprint())

    def closing(self) -> None:
        if self.solid is not None:
            self.solid.closing()


def data_folder(recovery: Path) -> Path:
    """Where fetched and imported 3D models are kept."""
    return recovery.parent / "models"
