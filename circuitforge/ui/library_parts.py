"""Library parts in the place of drawn ones: what fits, recommendations for the rest, and the exchange."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from html import escape
from typing import TYPE_CHECKING

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.conversion import Converted, convert, foreign
from ..core.counterparts import Counterpart, NoCounterpart, counterpart, counterpart_of
from ..core.part_search import Recommendation, recommend, web_searches
from ..core.schematic import Symbol
from .sheet_panels import SymbolPreview
from .widgets import plural

if TYPE_CHECKING:
    from .main_window import MainWindow


def called(name: str) -> str:
    return name.replace("_", " ")


def described(part: Symbol) -> str:
    """What to search for: the name that says the most, which usually is the one with letters and digits."""
    names = [n for n in (part.value, part.symbol.name) if any(c.isalpha() for c in n) and any(c.isdigit() for c in n)]
    return called(names[0] if names else part.symbol.name)


def web_links(text: str) -> str:
    """Links to websites where a part can be downloaded."""
    return ", ".join(f'<a href="{escape(link)}">{name}</a>' for name, link in web_searches(text))


class PartChooser(QDialog):
    """Recommends library parts for one part that the library does not have under its name."""

    def __init__(self, window: MainWindow, part: Symbol, pads: Collection[str] | None, parent: QWidget) -> None:
        super().__init__(parent)
        self.window_, self.part, self.pads = window, part, pads
        self.match: Counterpart | None = None
        self.more = ""  # what the user wants to look for in Find parts
        self.setWindowTitle(f"Library part for {part.ref}")
        count = plural(len(part.symbol.pins), "pin")
        about = QLabel(f"{part.ref} is called {described(part)} and has {count}. These parts may be what you need.")
        about.setWordWrap(True)
        self.search = QLineEdit(described(part), clearButtonEnabled=True)
        self.search.setPlaceholderText("Name or purpose, such as 74LS47 or 7 segment display")
        self.list = QListWidget()
        self.list.setMinimumWidth(300)
        self.list.setAccessibleName("Recommended parts")
        self.preview = SymbolPreview(window.sheet.renderer)
        self.preview.setMinimumSize(300, 260)
        self.fit = QLabel(wordWrap=True)
        self.web = QLabel(wordWrap=True)
        self.web.linkActivated.connect(lambda link: QDesktopServices.openUrl(QUrl(link)))
        middle, right = QHBoxLayout(), QVBoxLayout()
        right.addWidget(self.preview, 1)
        right.addWidget(self.fit)
        middle.addWidget(self.list, 2)
        middle.addLayout(right, 3)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.use = buttons.addButton("Use this part", QDialogButtonBox.ButtonRole.AcceptRole)
        find = buttons.addButton("Look in Find parts…", QDialogButtonBox.ButtonRole.ActionRole)
        find.clicked.connect(self._find)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        for widget in (about, self.search):
            layout.addWidget(widget)
        layout.addLayout(middle, 1)
        layout.addWidget(self.web)
        layout.addWidget(buttons)
        self._typing = QTimer(self, singleShot=True, interval=200)
        self._typing.timeout.connect(self.find)
        self.search.textChanged.connect(lambda _t: self._typing.start())
        self.list.currentItemChanged.connect(lambda *_a: self._picked())
        self.list.itemDoubleClicked.connect(lambda _i: self.match and self.accept())
        self.resize(760, 520)
        self.find()

    def find(self) -> None:
        text = self.search.text().strip()
        self.list.clear()
        for entry in recommend(text, self.part.symbol.pins, 12):
            item = QListWidgetItem(f"{called(entry.name)}\n{entry.description or entry.group}")
            item.setData(Qt.ItemDataRole.UserRole, entry)
            item.setToolTip(entry.description)
            self.list.addItem(item)
        self.web.setText(
            f"Not here? Get it for KiCad from {web_links(text or described(self.part))}, then add it with Library &gt; "
            "Import parts. The link opens your browser and searches there for this name."
        )
        self.list.setCurrentRow(0)
        if not self.list.count():
            self._picked()

    def _picked(self) -> None:
        item = self.list.currentItem()
        entry: Recommendation | None = item.data(Qt.ItemDataRole.UserRole) if item else None
        self.match = None
        if entry is None:
            self.preview.show_symbol(None)
            self.fit.setText("Nothing found. Try another name, or what the part does.")
        else:
            symbol = entry.symbol()
            self.preview.show_symbol(symbol)
            try:
                self.match = counterpart_of(self.part, symbol, self.pads)
                open_ = ", ".join(self.match.missing[:8])
                more = f" Its pins {open_} are not in the drawing, so connect them afterwards." if open_ else ""
                self.fit.setText(f"Every pin of {self.part.ref} has its place here.{more}")
            except NoCounterpart as exc:
                self.fit.setText(f"It cannot take the place of {self.part.ref} by itself: {exc}.")
        self.use.setEnabled(self.match is not None)

    def _find(self) -> None:
        self.more = self.search.text().strip() or described(self.part)
        self.reject()


class LibraryPartsDialog(QDialog):
    """The parts that another program drew, and the library part for each."""

    def __init__(self, window: MainWindow, parts: Iterable[Symbol]) -> None:
        super().__init__(window)
        self.window_ = window
        self.parts = list(parts)
        self.chosen: dict[str, Counterpart] = {}
        self.reasons: dict[str, str] = {}
        self.more = ""
        self.setWindowTitle("Use library parts")
        for part in self.parts:
            try:
                self.chosen[part.id] = counterpart(part, self.pads(part))
            except NoCounterpart as exc:
                self.reasons[part.id] = str(exc)
        self.head = QLabel(wordWrap=True)
        self.table = QTableWidget(len(self.parts), 4)
        self.table.setHorizontalHeaderLabels(("Part", "Now", "Library part", ""))
        self.table.verticalHeader().hide()
        self.table.setSelectionMode(QTableWidget.SelectionMode.NoSelection)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.go = buttons.addButton("", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.head)
        layout.addWidget(self.table, 1)
        layout.addWidget(buttons)
        # Parts that need a decision come first.
        self.parts.sort(key=lambda p: p.id in self.chosen)
        for row, part in enumerate(self.parts):
            box = QTableWidgetItem(part.ref)
            box.setFlags(Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsUserCheckable)
            self.table.setItem(row, 0, box)
            self._text(row, 1, called(part.symbol.name))
            button = QPushButton("Choose…")
            button.setAccessibleName(f"Choose a library part for {part.ref}")
            button.clicked.connect(lambda _c=False, r=row: self.choose(r))
            self.table.setCellWidget(row, 3, button)
            self._show(row)
        self.table.itemChanged.connect(lambda _i: self._count())
        self._count()
        self.resize(720, 480)

    def pads(self, part: Symbol) -> Collection[str] | None:
        return pads_of(self.window_, part)

    def _text(self, row: int, column: int, text: str) -> None:
        item = QTableWidgetItem(text)
        item.setFlags(Qt.ItemFlag.ItemIsEnabled)
        item.setToolTip(text)
        self.table.setItem(row, column, item)

    def _show(self, row: int) -> None:
        part = self.parts[row]
        match, box = self.chosen.get(part.id), self.table.item(row, 0)
        box.setCheckState(Qt.CheckState.Checked if match else Qt.CheckState.Unchecked)
        if match:
            self._text(row, 2, called(match.symbol.name))
            return
        near = ", ".join(called(r.name) for r in recommend(described(part), part.symbol.pins, 3))
        self._text(
            row, 2, f"Recommended: {near}" if near else f"None, because {self.reasons.get(part.id, 'it is unknown')}"
        )

    def choose(self, row: int) -> None:
        part = self.parts[row]
        dialog = PartChooser(self.window_, part, self.pads(part), self)
        if dialog.exec() == QDialog.DialogCode.Accepted and dialog.match:
            self.chosen[part.id] = dialog.match
            self._show(row)
        elif dialog.more:
            self.more = dialog.more
            self.reject()
        dialog.deleteLater()

    @property
    def wanted(self) -> dict[str, Counterpart]:
        """The parts that are ticked, as far as there is a library part for them."""
        ticked = [p.id for r, p in enumerate(self.parts) if self.table.item(r, 0).checkState() == Qt.CheckState.Checked]
        return {k: self.chosen[k] for k in ticked if k in self.chosen}

    def _count(self) -> None:
        open_ = sum(p.id not in self.chosen for p in self.parts)
        text = "The library parts take the place of the drawn ones. Connections, names and values stay the same."
        if open_:
            text += f" For {plural(open_, 'part')} it is not certain which part of the library is meant. Choose one."
        self.head.setText(text)
        self.go.setText(f"Exchange {plural(len(self.wanted), 'part')}")
        self.go.setEnabled(bool(self.wanted))


def pads_of(window: MainWindow, part: Symbol) -> Collection[str] | None:
    """The pads that a part has on the board."""
    return next((c.footprint.pad_numbers for c in window.state.board.components if c.symbol == part.id), None)


def use_library_parts(window: MainWindow, ids: Collection[str] = ()) -> bool:
    """Exchange parts of the schematic that another program drew. Without ``ids`` all of them."""
    sheet = window.state.sheet
    parts = [p for p in foreign(sheet.design) if not ids or p.id in ids]
    if not parts:
        window.show_message("All parts of this schematic are from the library already", False)
        return False
    dialog = LibraryPartsDialog(window, parts)
    accepted = dialog.exec() == QDialog.DialogCode.Accepted
    wanted, more = dialog.wanted, dialog.more
    dialog.deleteLater()
    if more:
        window.find_parts(more)
    return accepted and bool(wanted) and exchange_parts(window, wanted)


def exchange_parts(window: MainWindow, wanted: dict[str, Counterpart]) -> bool:
    sheet = window.state.sheet
    QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
    try:
        found: Converted = convert(sheet.design, wanted, chosen=wanted)
        for name in {m.footprint for m in wanted.values() if m.footprint}:
            window.state.ensure_footprint(name)
    finally:
        QApplication.restoreOverrideCursor()
    if not found.done:
        window.show_message(
            f"{found.kept[0][0]} stays as it is, because {found.kept[0][1]}" if found.kept else "", True
        )
        return False
    if not sheet.run("Use library parts", found.changes):
        return False
    sheet.check_now()
    text = f"{plural(len(found.done), 'part')} of the library took the place of the drawn ones"
    if found.kept:
        text += f". {', '.join(r for r, _ in found.kept)} had no room and stay as they were"
    if found.missing:
        text += f". Connect {', '.join(found.missing[:6])}"
    window.show_message(text, bool(found.kept or found.missing))
    return True
