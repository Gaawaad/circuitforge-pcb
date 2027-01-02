"""Circuits from documents, pictures and notes: picking the pages, asking a service, and checking the draft."""

from __future__ import annotations

import contextlib
import re
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from html import escape
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QBuffer, QIODevice, QMimeData, QPointF, QRectF, QSignalBlocker, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QDragEnterEvent,
    QDropEvent,
    QGuiApplication,
    QIcon,
    QImage,
    QImageReader,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QPushButton,
    QSplitter,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..ai.drafts import (
    Material,
    Reading,
    Sheet,
    as_symbol,
    as_text,
    ask,
    clean_net,
    exchange_part,
    find_pin,
    is_block,
    open_points,
)
from ..ai.prompts import Exchange
from ..ai.providers import PROVIDERS, AIError, Picture, Provider, Trouble, duration
from ..ai.router import Candidate, Routed, Router, line_up
from ..core import papers, sheet_ops
from ..core.checks import Severity
from ..core.counterparts import NoCounterpart, counterpart_of
from ..core.drafting import Circuit, Draft, DraftNet, draw
from ..core.erc import run_erc
from ..core.netlist import Spot, build_netlist
from ..core.ops import OperationError
from ..core.papers import WHOLE, Area, Drawings, Page, PaperError
from ..core.part_search import recommend
from ..core.pin_matching import links_in_circuit, matched
from ..core.schematic import Schematic, Symbol, SymbolDef
from .ai_dialogs import DataDialog, Receiver
from .chat import Answer
from .library_parts import PartChooser, called, described
from .render import View
from .sheet_render import SheetRenderer
from .theme import Palette
from .widgets import plural

if TYPE_CHECKING:
    from .assistant import AssistantPanel

LONGEST_SIDE = 1600  # pixels of a picture that is sent; models make larger ones smaller anyway
THUMBNAIL = QSize(64, 84)
MOST_CHOSEN = 20
PATIENCE = 300.0  # seconds; pictures take a model on this computer much longer than a question
FILTER = f"Documents and pictures (*{' *'.join(papers.ALL)});;All files (*)"


# -- pictures ------------------------------------------------------------------


def picture_of(page: Page, drawings: Drawings, longest: int = LONGEST_SIDE, part: Area = WHOLE) -> QImage:
    """A page, or a part of it, as a picture on white."""
    if page.path:
        width, height, line, pixels = drawings.draw(page, longest, part)
        return QImage(pixels, width, height, line, QImage.Format.Format_RGB32).copy()
    buffer = QBuffer()
    buffer.setData(page.picture)
    buffer.open(QIODevice.OpenModeFlag.ReadOnly)
    reader = QImageReader(buffer)
    reader.setAutoTransform(True)  # photos are often stored lying on their side
    found = reader.read()
    if found.isNull():
        raise PaperError(f"{page.name} is damaged, or a kind of picture that cannot be read.")
    if part != WHOLE:
        w, h = found.width(), found.height()
        found = found.copy(QRectF(part[0] * w, part[1] * h, (part[2] - part[0]) * w, (part[3] - part[1]) * h).toRect())
    if max(found.width(), found.height()) > longest:
        keep, smooth = Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
        found = found.scaled(longest, longest, keep, smooth)
    white = QImage(found.size(), QImage.Format.Format_RGB32)
    white.fill(Qt.GlobalColor.white)
    painter = QPainter(white)
    painter.drawImage(0, 0, found)
    painter.end()
    return white


def packed(name: str, image: QImage) -> Picture:
    """Drawings stay exact as PNG; photos are much smaller as JPEG."""

    def written(kind: str, quality: int) -> bytes:
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, kind, quality)  # type: ignore[call-overload]
        return bytes(buffer.data().data())

    png, jpeg = written("PNG", -1), written("JPEG", 88)
    return (
        Picture(name, png) if len(png) < 2 * len(jpeg) and len(png) < 1_500_000 else Picture(name, jpeg, "image/jpeg")
    )


@dataclass(eq=False)
class Choice:
    """A page in the window, and what of it is to be sent."""

    page: Page
    chosen: bool = True
    part: Area = WHOLE


class PageView(QWidget):
    """A page. Dragging over it picks the part to send."""

    picked = Signal()

    def __init__(self, palette: Palette, can_pick: bool) -> None:
        super().__init__()
        self.palette_, self.can_pick = palette, can_pick
        self.image: QImage | None = None
        self.text = ""
        self.part: Area = WHOLE
        self._start: QPointF | None = None
        self.setMinimumSize(280, 260)
        if can_pick:
            self.setCursor(Qt.CursorShape.CrossCursor)

    def show_page(self, image: QImage | None, text: str, part: Area = WHOLE) -> None:
        self.image, self.text, self.part = image, text, part
        self.update()

    def _frame(self) -> QRectF:
        assert self.image
        room = QRectF(self.rect()).adjusted(6, 6, -6, -6)
        scale = min(room.width() / self.image.width(), room.height() / self.image.height())
        w, h = self.image.width() * scale, self.image.height() * scale
        return QRectF(room.center().x() - w / 2, room.center().y() - h / 2, w, h)

    def _area(self, a: QPointF, b: QPointF) -> Area:
        frame = self._frame()

        def share(p: QPointF) -> tuple[float, float]:
            x, y = (p.x() - frame.left()) / frame.width(), (p.y() - frame.top()) / frame.height()
            return min(1.0, max(0.0, x)), min(1.0, max(0.0, y))

        (x0, y0), (x1, y1) = share(a), share(b)
        return min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if self.can_pick and self.image and event.button() == Qt.MouseButton.LeftButton:
            self._start = event.position()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._start:
            self.part = self._area(self._start, event.position())
            self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if not self._start:
            return
        self.part = self._area(self._start, event.position())
        self._start = None
        if self.part[2] - self.part[0] < 0.03 or self.part[3] - self.part[1] < 0.03:
            self.part = WHOLE  # a click takes the whole page again
        self.update()
        self.picked.emit()

    def paintEvent(self, _event) -> None:
        theme = self.palette_.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.fillRect(self.rect(), QColor(theme.field))
        if self.image:
            frame = self._frame()
            p.drawImage(frame, self.image)
            if self.part != WHOLE:
                a, b, c, d = self.part
                box = QRectF(
                    frame.left() + a * frame.width(),
                    frame.top() + b * frame.height(),
                    (c - a) * frame.width(),
                    (d - b) * frame.height(),
                )
                shade = QColor(0, 0, 0, 130)
                p.fillRect(QRectF(frame.left(), frame.top(), frame.width(), box.top() - frame.top()), shade)
                p.fillRect(QRectF(frame.left(), box.bottom(), frame.width(), frame.bottom() - box.bottom()), shade)
                p.fillRect(QRectF(frame.left(), box.top(), box.left() - frame.left(), box.height()), shade)
                p.fillRect(QRectF(box.right(), box.top(), frame.right() - box.right(), box.height()), shade)
                p.setPen(QPen(QColor(theme.accent), 2))
                p.drawRect(box)
        elif self.text:
            p.setPen(QColor(theme.text))
            flags = Qt.TextFlag.TextWordWrap | Qt.AlignmentFlag.AlignTop
            p.drawText(QRectF(self.rect()).adjusted(12, 12, -12, -12), int(flags), self.text[:6000])
        p.end()


# -- picking what to send --------------------------------------------------------


class SourceDialog(QDialog):
    """The documents, pictures and notes that a circuit is to be made from."""

    def __init__(self, drafter: Drafter, notes: str = "") -> None:
        super().__init__(drafter.window)
        self.drafter = drafter
        self.setWindowTitle("Circuit from a document or picture")
        self.setAcceptDrops(True)
        self.choices: list[Choice] = []
        self.drawings = Drawings()
        intro = QLabel(
            "Add a datasheet, a picture of a circuit or a Word file, or only describe the circuit. The assistant drafts a "
            "schematic, and you check it before anything is added to your project.",
            wordWrap=True,
        )
        self.notes = QPlainTextEdit(notes)
        self.notes.setPlaceholderText(
            "What do you want? For example: draw the typical application circuit for 5 V output. "
            "Or: a blinker with an NE555, one LED and a 9 V supply."
        )
        self.notes.setFixedHeight(70)
        self.notes.setTabChangesFocus(True)
        self.notes.textChanged.connect(self._renew)
        self.list = QListWidget()
        self.list.setIconSize(THUMBNAIL)
        self.list.setWordWrap(True)
        self.list.itemChanged.connect(self._ticked)
        self.list.currentRowChanged.connect(self._show)
        self.view = PageView(drafter.window.colors, True)
        self.view.picked.connect(self._picked)
        self.add = QPushButton("Add files…")
        self.add.clicked.connect(self.pick_files)
        self.paste = QPushButton("Paste picture")
        self.paste.setToolTip("A picture that you copied, for example a part of the screen")
        self.paste.clicked.connect(self.paste_picture)
        self.remove = QPushButton("Remove")
        self.remove.clicked.connect(self._remove)
        self.hint = QLabel(wordWrap=True)
        self.hint.setProperty("role", "muted")
        self.status = QLabel(wordWrap=True)
        self.status.linkActivated.connect(lambda _l: self._settings())
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.go = buttons.addButton("Draft the circuit", QDialogButtonBox.ButtonRole.AcceptRole)
        self.go.setDefault(True)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        for button in (self.add, self.paste, self.remove):
            button.setAutoDefault(False)

        files = QHBoxLayout()
        for button in (self.add, self.paste, self.remove):
            files.addWidget(button)
        files.addStretch(1)
        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.addLayout(files)
        column.addWidget(self.list, 1)
        right = QWidget()
        column = QVBoxLayout(right)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.view, 1)
        column.addWidget(self.hint)
        split = QSplitter()
        split.addWidget(left)
        split.addWidget(right)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addWidget(self.notes)
        layout.addWidget(split, 1)
        layout.addWidget(self.status)
        layout.addWidget(buttons)
        self.resize(900, 680)
        self._thumbs = QTimer(self, interval=0)
        self._thumbs.timeout.connect(self._draw_thumbnail)
        self._show(-1)
        self._renew()

    # -- adding -----------------------------------------------------------

    def pick_files(self) -> None:
        settings = self.drafter.window.settings
        folder = str(settings.value("papers_folder") or "")
        names, _ = QFileDialog.getOpenFileNames(self, "Add documents and pictures", folder, FILTER)
        if names:
            settings.setValue("papers_folder", str(Path(names[0]).parent))
            self.add_files([Path(n) for n in names])

    def add_files(self, paths: Sequence[Path]) -> None:
        problems = []
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            for path in paths:
                try:
                    pages = papers.read(path)
                    if not pages[0].path:
                        for page in pages:
                            if page.picture:
                                picture_of(page, self.drawings, 64)  # says at once when it cannot be read
                except PaperError as exc:
                    problems.append(str(exc))
                    continue
                self._add_pages(pages)
        finally:
            QApplication.restoreOverrideCursor()
        self._renew(" ".join(problems))

    def add_mime(self, data: QMimeData) -> None:
        paths = files_in(data)
        if paths:
            self.add_files(paths)
        elif data.hasImage() and isinstance(image := data.imageData(), (QImage, QPixmap)):
            self.add_image(image.toImage() if isinstance(image, QPixmap) else image)

    def add_image(self, image: QImage) -> None:
        if image.isNull():
            return
        number = sum(c.page.name.startswith("pasted picture") for c in self.choices) + 1
        buffer = QBuffer()
        buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        image.save(buffer, "PNG")  # type: ignore[call-overload]
        self._add_pages([Page(f"pasted picture {number}", picture=bytes(buffer.data().data()))])
        self._renew()

    def paste_picture(self) -> None:
        data = QGuiApplication.clipboard().mimeData()
        if self.drafter.takes(data):
            self.add_mime(data)
        else:
            self._renew("There is no picture on the clipboard. Copy one first, for example with Windows+Shift+S.")

    def _add_pages(self, pages: list[Page]) -> None:
        wanted = papers.suggested(pages, self.notes.toPlainText())
        first = len(self.choices)
        with QSignalBlocker(self.list):
            for number, page in enumerate(pages):
                choice = Choice(page, number in wanted)
                self.choices.append(choice)
                item = QListWidgetItem(page.name)
                item.setFlags(
                    Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
                )
                item.setCheckState(Qt.CheckState.Checked if choice.chosen else Qt.CheckState.Unchecked)
                blank = QPixmap(THUMBNAIL)
                blank.fill(QColor(self.drafter.window.colors.theme.field))
                item.setIcon(QIcon(blank))
                self.list.addItem(item)
        self._thumbs.start()
        best = max(wanted, key=lambda n: papers.interest(pages[n], self.notes.toPlainText()), default=0)
        self.list.setCurrentRow(first + best)
        self.list.scrollToItem(self.list.item(first + best))

    def _remove(self) -> None:
        row = self.list.currentRow()
        if row >= 0:
            del self.choices[row]
            self.list.takeItem(row)
            self._show(self.list.currentRow())
            self._renew()

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        if self.drafter.takes(event.mimeData()):
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent) -> None:
        event.acceptProposedAction()
        self.add_mime(event.mimeData())

    # -- showing ----------------------------------------------------------

    def _draw_thumbnail(self) -> None:
        """One at a time, so that a long document does not hold up the window."""
        for row, choice in enumerate(self.choices):
            item = self.list.item(row)
            if item.data(Qt.ItemDataRole.UserRole):
                continue
            item.setData(Qt.ItemDataRole.UserRole, True)
            if choice.page.visible:
                with contextlib.suppress(PaperError), QSignalBlocker(self.list):
                    image = picture_of(choice.page, self.drawings, THUMBNAIL.height())
                    page = QPixmap(THUMBNAIL)
                    page.fill(Qt.GlobalColor.transparent)
                    painter = QPainter(page)
                    keep, smooth = Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation
                    small = image.scaled(THUMBNAIL, keep, smooth)
                    painter.drawImage((page.width() - small.width()) // 2, (page.height() - small.height()) // 2, small)
                    painter.end()
                    item.setIcon(QIcon(page))
            return
        self._thumbs.stop()

    def _show(self, row: int) -> None:
        self.remove.setEnabled(row >= 0)
        if not 0 <= row < len(self.choices):
            self.view.show_page(None, "Drop files here, or add them on the left." if not self.choices else "")
            self.hint.setText("")
            return
        choice = self.choices[row]
        image, text = None, choice.page.text
        if choice.page.visible:
            try:
                image = picture_of(choice.page, self.drawings, 1100)
            except PaperError as exc:
                text = str(exc)
        self.view.show_page(image, text, choice.part)
        self._show_hint(choice)

    def _show_hint(self, choice: Choice) -> None:
        if not choice.page.visible:
            self.hint.setText("Only text")
        elif choice.part == WHOLE:
            self.hint.setText("Drag over the circuit to send only that part. It is then sharper, too.")
        else:
            self.hint.setText("Only the marked part is sent. Click the page to take all of it again.")

    def _picked(self) -> None:
        choice = self.choices[self.list.currentRow()]
        choice.part = self.view.part
        self._show_hint(choice)
        if choice.part != WHOLE:
            self.list.currentItem().setCheckState(Qt.CheckState.Checked)

    def _ticked(self, item: QListWidgetItem) -> None:
        self.choices[self.list.row(item)].chosen = item.checkState() == Qt.CheckState.Checked
        self._renew()

    @property
    def chosen(self) -> list[Choice]:
        return [c for c in self.choices if c.chosen]

    def _renew(self, problem: str = "") -> None:
        """Say who would read it, or what is missing."""
        chosen = self.chosen
        ready = bool(chosen or self.notes.toPlainText().strip())
        text, able = self.drafter.outlook([c.page for c in chosen])
        role = "muted" if able else "error"
        if len(chosen) > MOST_CHOSEN:
            text, able, role = f"Choose {MOST_CHOSEN} pages at most. Now there are {len(chosen)}.", False, "error"
        if problem:
            text, role = f"{escape(problem)}<br>{text}", "error"
        self.status.setText(text)
        self.status.setProperty("role", role)
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.go.setEnabled(ready and able)

    def _settings(self) -> None:
        self.drafter.panel.edit_settings()
        self._renew()

    def material(self) -> Material:
        """The chosen pages in the form in which they are sent."""
        sheets = []
        for choice in self.chosen:
            page, picture = choice.page, None
            if page.visible:
                image = picture_of(page, self.drawings, LONGEST_SIDE, choice.part)
                picture = packed(page.name, image)
            sheets.append(Sheet(page.name, papers.text_in(page, choice.part), picture))
        return Material(
            self.notes.toPlainText().strip(), sheets, preferences=tuple(self.drafter.panel.ai.guidance(drafting=True))
        )

    def done(self, result: int) -> None:
        self._thumbs.stop()
        super().done(result)
        self.drawings.close()


# -- checking the draft ------------------------------------------------------------


class DraftView(QWidget):
    """The drawing of a draft. The wheel zooms, dragging moves."""

    def __init__(self, palette: Palette) -> None:
        super().__init__()
        self.palette_, self.renderer = palette, SheetRenderer(palette)
        self.sheet = Schematic()
        self.dots: set[Spot] = set()
        self.marked: set[str] = set()
        self.doubtful: set[str] = set()
        self.view = View()
        self._fitted = False
        self._drag: QPointF | None = None
        self.setMinimumSize(320, 260)
        self.setToolTip("Turn the wheel to zoom, drag to move, double-click to see all of it")

    def show_sheet(self, sheet: Schematic, doubtful: set[str]) -> None:
        old = self.sheet.bbox()
        self.sheet, self.doubtful = sheet, doubtful
        self.dots = build_netlist(sheet).dots
        self._fitted = self._fitted and old == sheet.bbox()
        self.update()

    def mark(self, ids: set[str]) -> None:
        self.marked = ids
        self.update()

    def resizeEvent(self, _event) -> None:
        self._fitted = False

    def wheelEvent(self, event: QWheelEvent) -> None:
        self.view.zoom_at(event.position(), 1.0015 ** event.angleDelta().y())
        self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self._drag = event.position()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._drag is not None:
            step = event.position() - self._drag
            self.view.x, self.view.y = self.view.x + step.x(), self.view.y + step.y()
            self._drag = event.position()
            self.update()

    def mouseReleaseEvent(self, _event) -> None:
        self._drag = None

    def mouseDoubleClickEvent(self, _event) -> None:
        self._fitted = False
        self.update()

    def paintEvent(self, _event) -> None:
        theme = self.palette_.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), self.renderer.color("paper"))
        box = self.sheet.bbox()
        if box:
            if not self._fitted:
                self.view.fit(box, self.width(), self.height(), 36)
                self._fitted = True
            objects = self.sheet.objects
            self.renderer.draw_objects(p, self.view, objects.values())
            for _, dot in self.dots:
                self.renderer.dot(p, self.view, dot, self.renderer.color("wire"))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.warning), 1.6, Qt.PenStyle.DashLine))
            for key in self.doubtful:
                if (obj := objects.get(key)) and (at := self.sheet.object_bbox(obj)):
                    a, b = self.view.to_screen((at[0], at[3])), self.view.to_screen((at[2], at[1]))
                    p.drawRoundedRect(QRectF(a, b).adjusted(-6, -6, 6, 6), 5, 5)
            self.renderer.draw_selection(p, self.view, self.sheet, [objects[k] for k in self.marked if k in objects])
        p.end()


class DraftDialog(QDialog):
    """A draft beside its source. The user corrects it, and only then is it added."""

    def __init__(self, drafter: Drafter, draft: Found) -> None:
        super().__init__(drafter.window)
        self.drafter, self.found = drafter, draft
        reading = draft.reading
        self.setWindowTitle("Check the draft")
        colors = drafter.window.colors
        self._warning = QColor(colors.theme.warning)
        self.out: set[str] = set()  # references that the user does not want
        self.wish = ""  # what the assistant should correct
        self.search = ""  # what the user wants to look for in Find parts
        self.drawing: Draft | None = None
        head = QLabel(reading.title or "Draft of a circuit", wordWrap=True)
        head.setProperty("role", "heading")
        text = f"{reading.summary} Nothing has been added yet. Compare the draft with the source, because AI can misread it."
        note = QLabel(text.strip(), wordWrap=True)

        # Left: what it was made from.
        self.source = PageView(colors, False)
        self.pages = QComboBox()
        self._sheets = draft.material.sheets
        for sheet in self._sheets:
            self.pages.addItem(sheet.name)
        self.pages.currentIndexChanged.connect(self._show_source)
        self.pages.setVisible(len(self._sheets) > 1)
        left = QWidget()
        column = QVBoxLayout(left)
        column.setContentsMargins(0, 0, 0, 0)
        column.addWidget(self.pages)
        column.addWidget(self.source, 1)
        left.setVisible(bool(self._sheets))
        self.view = DraftView(colors)
        top = QSplitter()
        top.addWidget(left)
        top.addWidget(self.view)
        top.setStretchFactor(0, 2)
        top.setStretchFactor(1, 3)

        # Below: the lists.
        self.parts = self._table(("Part", "Kind", "Value", "Footprint", "Found in"))
        self.nets = self._table(("Net", "Joins", "Found in"))
        self.points = QListWidget()
        self.points.setWordWrap(True)
        self.tabs = QTabWidget()
        self.tabs.addTab(self.points, "")
        self.tabs.addTab(self.parts, "")
        self.tabs.addTab(self.nets, "")
        self.parts.itemChanged.connect(self._part_changed)
        self.parts.cellDoubleClicked.connect(lambda row, column: self.choose(row) if column == 1 else None)
        self.nets.itemChanged.connect(self._net_changed)
        self.parts.currentCellChanged.connect(lambda *_: self._mark())
        self.nets.currentCellChanged.connect(lambda *_: self._mark())
        self.tabs.currentChanged.connect(lambda _i: self._mark())
        split = QSplitter(Qt.Orientation.Vertical)
        split.addWidget(top)
        split.addWidget(self.tabs)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 2)
        split.setSizes([500, 200])

        self.correction = QLineEdit()
        self.correction.setPlaceholderText("Tell the assistant what is wrong, for example: R3 goes to pin 7, not 6")
        self.correct = QPushButton("Correct with AI")
        self.correct.setEnabled(False)
        self.correct.setAutoDefault(False)
        self.correction.textChanged.connect(lambda t: self.correct.setEnabled(bool(t.strip())))
        self.correction.returnPressed.connect(self._ask_again)
        self.correct.clicked.connect(self._ask_again)
        line = QHBoxLayout()
        line.addWidget(self.correction, 1)
        line.addWidget(self.correct)
        design = drafter.panel.state.sheet.design
        self.own_sheet = QCheckBox("Put it on a new sheet")
        self.own_sheet.setVisible(not design.empty)
        self.own_sheet.setChecked(not design.empty)
        self.own_sheet.toggled.connect(lambda _on: self.renew())
        self.state = QLabel(wordWrap=True)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.add = buttons.addButton("Add to the schematic", QDialogButtonBox.ButtonRole.AcceptRole)
        self.add.setAutoDefault(False)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(head)
        layout.addWidget(note)
        layout.addWidget(split, 1)
        layout.addLayout(self._recommend_row())
        layout.addLayout(line)
        layout.addWidget(self.own_sheet)
        layout.addWidget(self.state)
        layout.addWidget(buttons)
        self.resize(1080, 820)
        found = [self._sheet_of(p.source) for p in reading.circuit.parts]
        found = [i for i in found if i is not None] or [0]
        self.pages.setCurrentIndex(max(set(found), key=found.count))
        self._show_source(self.pages.currentIndex())
        self._fill()
        self.renew()

    @staticmethod
    def _table(titles: tuple[str, ...]) -> QTableWidget:
        table = QTableWidget(0, len(titles))
        table.setHorizontalHeaderLabels(titles)
        table.verticalHeader().hide()
        table.setSelectionBehavior(QTableWidget.SelectionBehavior.SelectRows)
        table.setSelectionMode(QTableWidget.SelectionMode.SingleSelection)
        header = table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1 if len(titles) == 3 else 2, QHeaderView.ResizeMode.Stretch)
        return table

    @property
    def reading(self) -> Reading:
        return self.found.reading

    @property
    def circuit(self) -> Circuit:
        """What is left after the user's choice."""
        return self.reading.circuit.without(self.out)

    # -- parts that the library does not have ---------------------------------

    def _recommend_row(self) -> QHBoxLayout:
        self.unknown = QLabel(wordWrap=True)
        self.pick = QPushButton("Choose library parts…")
        self.pick.setAutoDefault(False)
        self.pick.clicked.connect(self.choose_all)
        self.change = QPushButton("Change part…")
        self.change.setToolTip("Use another library part for the one that is picked in the list of parts")
        self.change.setAutoDefault(False)
        self.change.clicked.connect(lambda: self.choose(self.parts.currentRow()))
        row = QHBoxLayout()
        row.addWidget(self.unknown, 1)
        row.addWidget(self.pick)
        row.addWidget(self.change)
        return row

    @property
    def blocks(self) -> list[int]:
        """Rows of the parts that are only rectangles, because the library has nothing that surely fits."""
        rows = enumerate(self.reading.circuit.parts)
        return [n for n, p in rows if p.ref not in self.out and is_block(p.symbol)]

    def _show_unknown(self) -> None:
        parts = [self.reading.circuit.parts[n] for n in self.blocks]
        self.unknown.setVisible(bool(parts))
        self.pick.setVisible(bool(parts))
        if [p.ref for p in parts] == getattr(self, "_told", None):
            return
        self._told = [p.ref for p in parts]
        said = []
        for part in parts[:4]:
            symbol = as_symbol(part)
            near = ", ".join(called(r.name) for r in recommend(described(symbol), part.symbol.pins, 3))
            said.append(f"{part.ref} ({described(symbol)}): {f'perhaps {near}' if near else 'nothing similar found'}")
        self.unknown.setText(f"Not in the library, so drawn as a plain block. {'; '.join(said)}.")

    def choose_all(self) -> None:
        for row in self.blocks:
            if not self.choose(row):
                break

    def choose(self, row: int) -> bool:
        """Let the user pick a library part for one of the list. Returns False to stop."""
        circuit = self.reading.circuit
        if not 0 <= row < len(circuit.parts):
            return False
        part = circuit.parts[row]
        links, old = links_in_circuit(circuit, part.ref), as_symbol(part)
        if not is_block(part.symbol) and links:  # pins that the circuit does not use need no place
            used = tuple(p for p in old.symbol.pins if p.number in links)
            old = replace(old, symbol=replace(old.symbol, pins=used))
        dialog = PartChooser(self.drafter.window, old, None, self, links)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        match, more = dialog.match, dialog.more
        dialog.deleteLater()
        if accepted and match:
            self.drafter.chosen[described(as_symbol(part)).casefold()] = (match.symbol, match.pins)
            self.found.reading.circuit = exchange_part(circuit, part.ref, match)
            self._fill()
            self.renew()
        elif more:
            self.search = more
            self.reject()
        return accepted

    def _sheet_of(self, source: str) -> int | None:
        """The page that "page 3" means."""
        wanted = re.search(r"(?:page|picture) \d+", source.casefold())
        for index, sheet in enumerate(self._sheets):
            if wanted and sheet.name.casefold().endswith(wanted[0]):
                return index
        return None

    def _show_source(self, index: int) -> None:
        if 0 <= index < len(self._sheets):
            sheet = self._sheets[index]
            image = QImage.fromData(sheet.picture.data) if sheet.picture else None
            self.source.show_page(image, sheet.text)

    # -- the lists ----------------------------------------------------------

    def _cell(self, text: str, editable: bool = False, sure: bool = True) -> QTableWidgetItem:
        item = QTableWidgetItem(text)
        flags = Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable
        item.setFlags(flags | Qt.ItemFlag.ItemIsEditable if editable else flags)
        if not sure:
            item.setForeground(self._warning)
            item.setToolTip("The assistant is not sure about this")
        return item

    def _fill(self) -> None:
        circuit = self.reading.circuit
        with QSignalBlocker(self.parts), QSignalBlocker(self.nets):
            self.parts.setRowCount(len(circuit.parts))
            for row, part in enumerate(circuit.parts):
                name = self._cell(part.ref, sure=part.sure)
                name.setFlags(name.flags() | Qt.ItemFlag.ItemIsUserCheckable)
                name.setCheckState(Qt.CheckState.Unchecked if part.ref in self.out else Qt.CheckState.Checked)
                where = part.source + ("" if part.sure else " (not sure)")
                self.parts.setItem(row, 0, name)
                self.parts.setItem(row, 1, self._cell(part.symbol.name.replace("_", " "), sure=part.sure))
                self.parts.setItem(row, 2, self._cell(part.value, True, part.sure))
                self.parts.setItem(row, 3, self._cell(part.footprint or "none", sure=bool(part.footprint)))
                self.parts.setItem(row, 4, self._cell(where, sure=part.sure))
            self.nets.setRowCount(len(circuit.nets))
            for row, net in enumerate(circuit.nets):
                self._fill_net(row, net)

    def _fill_net(self, row: int, net: DraftNet) -> None:
        self.nets.setItem(row, 0, self._cell(net.name, True, net.sure))
        self.nets.setItem(row, 1, self._cell(", ".join(f"{r}.{p}" for r, p in net.pins), True, net.sure))
        self.nets.setItem(row, 2, self._cell(net.source + ("" if net.sure else " (not sure)"), sure=net.sure))

    def _part_changed(self, item: QTableWidgetItem) -> None:
        circuit = self.reading.circuit
        part = circuit.parts[item.row()]
        if item.column() == 0:
            (self.out.discard if item.checkState() == Qt.CheckState.Checked else self.out.add)(part.ref)
        elif item.column() == 2:
            circuit.parts[item.row()] = replace(part, value=" ".join(item.text().split())[:60], sure=True)
            self._fill()
        self.renew()

    def _net_changed(self, item: QTableWidgetItem) -> None:
        """Take over a typed name or list of pins. What cannot be right is said and put back."""
        circuit, row = self.reading.circuit, item.row()
        old, problem = circuit.nets[row], ""
        others = [n for i, n in enumerate(circuit.nets) if i != row]
        new = old
        if item.column() == 0:
            name = clean_net(item.text())
            if not name or any(n.name.casefold() == name.casefold() for n in others):
                problem = "Every net needs a name of its own."
            else:
                new = replace(old, name=name, sure=True)
        else:
            pins: list[tuple[str, str]] = []
            for word in re.split(r"[,;\s]+", item.text().strip()):
                pin, why = find_pin(circuit, word) if word else (None, "")
                if why:
                    problem = f"{why[:1].upper()}{why[1:]}."
                elif pin and pin not in pins:
                    pins.append(pin)
            if not problem:
                new = replace(old, pins=tuple(pins), sure=True)
                # A pin has one net, so it leaves the one it was in.
                for i, net in enumerate(circuit.nets):
                    if i != row and set(net.pins) & set(pins):
                        circuit.nets[i] = replace(net, pins=tuple(p for p in net.pins if p not in pins))
                circuit.unused = [p for p in circuit.unused if p not in pins]
        circuit.nets[row] = new
        self._fill()
        self.renew(problem)

    # -- the drawing --------------------------------------------------------

    def renew(self, problem: str = "") -> None:
        circuit, state = self.circuit, self.drafter.panel.state
        self.drawing, errors, warnings = None, 0, 0
        rows: list[tuple[str, str]] = []
        self._ids: dict[str, str] = {}
        try:
            design = state.sheet.design
            if self.own_sheet.isChecked():
                page, added = sheet_ops.add_sheet(design, _sheet_name(design, self.reading.title), state.sheet.page)
                made = draw(circuit, design, page)
                made.changes |= added
            else:
                made = draw(circuit, design, state.sheet.page)
            self.drawing = made
        except OperationError as exc:
            problem = problem or f"{exc}."
            self.view.show_sheet(Schematic(), set())
        else:
            self._ids = made.ids
            unsure = {made.ids[p.ref] for p in circuit.parts if not p.sure}
            self.view.show_sheet(Schematic({k: o for k, o in made.changes.items() if o is not None}), unsure)
            after = Schematic(state.sheet.design.objects | made.changes)  # type: ignore[arg-type]
            for issue in run_erc(after, None, state.sheet.library()).issues:
                if issue.severity in (Severity.ERROR, Severity.WARNING) and set(issue.objects) & set(made.changes):
                    errors += issue.severity is Severity.ERROR
                    warnings += issue.severity is Severity.WARNING
                    rows.append((f"Rule check, {issue.severity.value}", issue.text))
            if made.joined:
                rows.append(("Your schematic", f"Joins the {' and '.join(made.joined)} that is there already"))
            rows += [
                ("Your schematic", f"{text[:1].upper()}{text[1:]}, because the name is taken") for text in made.renamed
            ]
        reading = self.reading
        first = [("Not clear", t) for t in reading.unclear]
        first += [("Does not fit", t) for t in open_points(circuit)]
        first += [("Chosen by the assistant", t) for t in reading.assumptions]
        first += [("Library", t) for t in reading.exchanged]
        if reading.left_out:
            first.append(("Not seen", f"Left out because of the size: {', '.join(reading.left_out)}"))
        if self.found.old_doubts:
            first += [("Left out", t) for t in reading.doubts if t not in open_points(reading.circuit)]
        self.points.clear()
        for kind, text in first + rows:
            entry = QListWidgetItem(f"{kind}: {text}")
            if kind in ("Not clear", "Does not fit", "Left out", "Not seen") or "error" in kind.casefold():
                entry.setForeground(self._warning)
            self.points.addItem(entry)
        if not first + rows:
            self.points.addItem("Nothing stands out. The rule checks find no problems in the draft.")
        self.tabs.setTabText(0, f"To check ({len(first + rows)})")
        self.tabs.setTabText(1, f"Parts ({len(circuit.parts)})")
        self.tabs.setTabText(2, f"Connections ({len(circuit.nets)})")
        unsure_count = sum(not p.sure for p in circuit.parts) + sum(not n.sure for n in circuit.nets)
        said = f"{plural(errors, 'error')} and {plural(warnings, 'warning')} from the rule checks"
        if unsure_count:
            said += f", {plural(unsure_count, 'entry').replace('entrys', 'entries')} the assistant is not sure about"
        self.state.setText(problem or f"{said}.")
        self.state.setProperty("role", "error" if problem else "muted")
        self.state.style().unpolish(self.state)
        self.state.style().polish(self.state)
        self._show_unknown()
        self.add.setEnabled(self.drawing is not None)
        self.add.setText(f"Add {plural(len(circuit.parts), 'part')} to the schematic")
        self._mark()

    def _mark(self) -> None:
        """Show in the drawing what is selected in the list."""
        table, circuit = self.tabs.currentWidget(), self.reading.circuit
        ids: set[str] = set()
        if table is self.parts and 0 <= (row := self.parts.currentRow()) < len(circuit.parts):
            ids = {self._ids.get(circuit.parts[row].ref, "")}
            self._turn_to(circuit.parts[row].source)
        elif table is self.nets and 0 <= (row := self.nets.currentRow()) < len(circuit.nets):
            self._turn_to(circuit.nets[row].source)
            wanted = {(self._ids.get(r, ""), p) for r, p in circuit.nets[row].pins}
            for net in build_netlist(self.view.sheet).nets:
                if any(p.key in wanted for p in net.pins):
                    ids |= net.owners()
        self.view.mark(ids)

    def _turn_to(self, source: str) -> None:
        if (index := self._sheet_of(source)) is not None:
            self.pages.setCurrentIndex(index)

    def _ask_again(self) -> None:
        if text := self.correction.text().strip():
            self.wish = text
            self.reject()


# -- everything together -------------------------------------------------------------


@dataclass(eq=False)
class Found:
    """A draft, with what it was made from."""

    reading: Reading
    material: Material
    old_doubts: bool = True


@dataclass
class Drafter:
    """From the documents to parts on the schematic, one step after the other."""

    panel: AssistantPanel
    readings: list[Found] = field(default_factory=list)
    #: Which services may get documents while this project is open. Apart from the design, which is another matter.
    decided: dict[tuple[str, str], bool] = field(default_factory=dict)
    #: Library parts that the user picked, by what the drafts call them. A corrected draft then uses them again.
    chosen: dict[str, tuple[SymbolDef, dict[str, str]]] = field(default_factory=dict)

    @property
    def window(self):
        return self.panel.window_

    def forget(self) -> None:
        self.decided.clear()

    # -- what is given ------------------------------------------------------

    def takes(self, data: QMimeData) -> bool:
        return bool(files_in(data)) or (data.hasImage() and not data.hasText())

    def open_later(self, data: QMimeData) -> None:
        """After the drop is over, because the program that the files come from waits for that."""
        paths, image = files_in(data), None
        if not paths and data.hasImage():
            image = data.imageData()

        def go() -> None:
            self.open(paths, image if isinstance(image, QImage) else None)

        QTimer.singleShot(0, self.panel, go)

    def open(self, paths: Sequence[Path] = (), image: QImage | None = None) -> None:
        if self.panel.busy or self.window.fixer.busy:
            self.panel._note("Something else is still being worked out. Try again when it is finished.")
            return
        dialog = SourceDialog(self, self.panel.input.toPlainText().strip())
        if paths:
            dialog.add_files(paths)
        if image is not None:
            dialog.add_image(image)
        if dialog.exec() == QDialog.DialogCode.Accepted:
            try:
                material = dialog.material()
            except PaperError as exc:
                self.panel._note(str(exc))
                return
            if self.ask(material):
                self.panel.input.clear()
        dialog.deleteLater()

    # -- who reads it -------------------------------------------------------

    def _candidates(self, pictures: bool, with_key: bool = True) -> list[Candidate]:
        found = self.panel.ai.readers(pictures, with_key)
        return [
            replace(c, connection=replace(c.connection, timeout=max(PATIENCE, c.connection.timeout))) for c in found
        ]

    def _readers(self, pictures: bool, text: bool, with_key: bool = True) -> list[Candidate]:
        """Those that can see come first. Where there is text, the others can still read that."""
        found = self._candidates(True, with_key) if pictures else []
        if text or not pictures:
            found += [c for c in self._candidates(False, with_key) if c not in found]
        return found

    def outlook(self, pages: Sequence[Page]) -> tuple[str, bool]:
        """Who would read these pages, in words with links, and whether anyone can."""
        ai, link = self.panel.ai, '<a href="settings">AI settings</a>'
        if not ai.connected:
            return f"No AI service is connected. Choose one in the {link}.", False
        visible = any(p.visible for p in pages)
        seeing = self._candidates(True, False) if visible else []
        everyone = self._readers(visible, any(p.text for p in pages) or not pages, False)
        if not everyone:
            if visible:
                return (
                    f"None of your services can see pictures. In the {link}, switch on Groq or Gemini, or choose a "
                    "model that can see, such as gemma4:e4b in Ollama.",
                    False,
                )
            why = "do not allow other computers" if ai.local_only else "have no service for documents"
            return f"The {link} {why}.", False
        first = line_up(everyone, ai.records, ai.healthiest)[0]
        text = f"Read by {escape(first.model)} on {escape(first.name)}"
        others = list(dict.fromkeys(c.name for c in everyone if c.name != first.name))
        if others:
            text += f", or by {escape(' or '.join(others[:3]))} if that does not answer"
        text += "." if first.connection.local and not others else ". You see what is sent first."
        if visible and not seeing:
            text += f" None of your services can see pictures, so only the text of these pages is read. {link}"
        most = PROVIDERS[first.provider].info.most_pictures
        if visible and seeing and sum(p.visible for p in pages) > most:
            text += f" It takes {most} pictures at a time, so of the other pages it only gets the text."
        if first.connection.local:
            text += f" A model on your computer can take up to {duration(first.connection.timeout)}, and small ones misread drawings more often."
        return text, True

    def ask(self, material: Material) -> bool:
        """Send it to the services that the user allows. Returns False when nothing was sent."""
        panel = self.panel
        seen = bool(material.pictures)
        candidates = self._readers(seen, any(s.text for s in material.sheets) or not material.sheets)
        if not candidates:
            panel._note(re.sub(r"<[^>]+>", "", self.outlook([])[0]) or "No service can read this.")
            return False
        blind = {c for c in candidates if seen} - set(self._candidates(True)) if seen else set()

        def fitted(c: Candidate) -> Material:
            most = 0 if c in blind else PROVIDERS[c.provider].info.most_pictures
            return material.fitted(c.data_limit, most)

        def show(allowed: list[Candidate], receivers: list[Receiver], local_first: bool) -> DataDialog:
            return DataDialog(material, material.messages(), receivers, True, self.window, local_first=local_first)

        allowed = panel.allow(candidates, self.decided, show)
        if allowed is None:
            return False
        said = material.notes or "Draft the circuit in these documents."
        names = ", ".join(s.name for s in material.sheets[:4]) + (" and more" if len(material.sheets) > 4 else "")
        panel._say(said, names)

        text = any(s.text for s in material.sheets)

        def read(provider: Provider, c: Candidate, shrink: bool) -> Reading:
            try:
                return ask(provider, fitted(c), shrink)
            except AIError as exc:
                if exc.trouble is Trouble.BLIND:
                    blind.add(c)
                raise

        def work(router: Router) -> Routed:
            # Models that cannot see are only asked when none of the others can answer, and then get the text.
            able = [c for c in allowed if c not in blind]
            if able:
                router.candidates = able
                try:
                    return router.run(read)
                except AIError:
                    if not (text and blind and router.wanted()):
                        raise
            router.candidates = [c for c in allowed if c in blind]
            return router.run(read)

        panel.work(allowed, work, lambda routed: self._drafted(routed, material))
        return True

    # -- what came back -----------------------------------------------------

    def _drafted(self, routed: Routed, material: Material) -> None:
        reading: Reading = routed.result
        panel = self.panel
        for part in [p for p in reading.circuit.parts if is_block(p.symbol)]:
            symbol = as_symbol(part)
            if known := self.chosen.get(described(symbol).casefold()):
                used = links_in_circuit(reading.circuit, part.ref)
                with contextlib.suppress(NoCounterpart):
                    match = matched(symbol, *known) if set(used) <= set(known[1]) else counterpart_of(symbol, known[0])
                    reading.circuit = exchange_part(reading.circuit, part.ref, match)
        self.readings.append(Found(reading, material))
        number, circuit = len(self.readings) - 1, reading.circuit
        what = f"{plural(len(circuit.parts), 'part')} and {plural(len(circuit.nets), 'connection')}"
        rows = [f"<p>{escape(reading.summary)}</p>"] if reading.summary else []
        rows.append(f'<p><b><a href="cf:draft:{number}">Check the draft with {what}…</a></b></p>')
        if reading.unclear:
            rows.append(f"<p>Not clear:</p><ul>{''.join(f'<li>{escape(t)}</li>' for t in reading.unclear[:6])}</ul>")
        rows.append(f'<p style="color:{panel._theme.muted}">AI can be wrong, so compare the draft with the source.</p>')
        notes = [f"{plural(len(material.sheets), 'page')} and your notes."] if material.sheets else ["Your notes."]
        if routed.skipped:
            notes.append(f"Not used: {'; '.join(f'{s.name}, because {s.why}' for s in routed.skipped)}.")
        if reading.left_out:
            notes.append(f"It did not see: {', '.join(reading.left_out)}.")
        panel._show_answer(Answer("".join(rows), panel.author(routed.candidate), tuple(notes)))
        panel.history.append(
            Exchange(material.notes or "Draft a circuit from documents.", f"Drafted {what}. {reading.summary}"[:600])
        )
        if QApplication.activeModalWidget() is None:  # else the user is busy, and the link waits
            self.review(number)

    def review(self, number: int) -> None:
        if not 0 <= number < len(self.readings) or self.panel.busy:
            return
        found, state = self.readings[number], self.panel.state
        dialog = DraftDialog(self, found)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        drawing, wish, circuit, search = dialog.drawing, dialog.wish, dialog.circuit, dialog.search
        dialog.deleteLater()
        if search:
            self.panel._note("The draft waits above. Open it again when the part is in your library.")
            self.window.find_parts(search)
            return
        if wish:
            old = replace(found.reading, circuit=circuit)
            self.ask(replace(found.material, notes=_with_wish(found.material.notes, wish), earlier=as_text(old)))
            return
        if not accepted or drawing is None:
            return
        for name in {p.footprint for p in circuit.parts if p.footprint}:
            state.ensure_footprint(name)
        self.window.show_workspace("schematic", carry_selection=False)
        if not state.sheet.run("Add drafted circuit", drawing.changes):
            return
        state.sheet.check_now()
        state.sheet.select(k for k, o in drawing.changes.items() if isinstance(o, Symbol))
        self.window.sheet.canvas.zoom_fit()
        parts = plural(len(drawing.ids), "part")
        self.panel._note(f"Added {parts} to the schematic. Ctrl+Z takes them back. {self.panel._still_reported()}")


def _sheet_name(design: Schematic, title: str) -> str:
    """The title of a draft as the name of its sheet, as far as it suits one."""
    name = " ".join(title.split())
    name = name if len(name) <= 30 else ""
    return "" if design.pages.named(name) else name


def _with_wish(notes: str, wish: str) -> str:
    return f"{notes}\nCorrection: {wish}".strip()


def files_in(data: QMimeData) -> list[Path]:
    found = [Path(u.toLocalFile()) for u in data.urls() if u.isLocalFile()]
    return [p for p in found if p.suffix.lower() in papers.ALL or p.suffix.lower() == ".doc"]


def about_papers(text: str) -> bool:
    """Whether a message asks for a circuit from something that has to be added first."""
    low = text.casefold()
    source = re.search(
        r"\b(?:pdf|datasheet|data sheet|pictures?|images?|photos?|screenshots?|documents?|word file|scan)\b", low
    )
    wish = re.search(r"\b(?:draw|draft|make|create|build|implement|read|import|convert|turn|generate|design)\b", low)
    return (
        bool(source and wish and re.search(r"\b(?:circuits?|schematics?|curcuits?)\b", low)) and len(low.split()) < 40
    )
