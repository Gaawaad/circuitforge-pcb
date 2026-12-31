"""The tab that shows Gerber and drill files, and compares them with the board."""

from __future__ import annotations

import logging
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPainterPath, QPen, QPixmap, QWheelEvent
from PySide6.QtWidgets import (
    QComboBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QPushButton,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.drill_read import Hit
from ..core.geometry import BBox, Point, bbox_overlap, bbox_union
from ..core.gerber_read import FileProblem, Mark
from ..core.gerber_set import DRAWING, OUTLINE, Comparison, Difference, FabLayer, FabSet, Role, compare, read_set
from ..core.model import Board
from ..core.zones import Piece
from .ai_settings import Job
from .render import NM, View
from .state import AppState
from .theme import Palette
from .widgets import plural

log = logging.getLogger("circuitforge")

FAB_FILTER = (
    "Production files (*.zip *.tgz *.gz *.tar *.gbr *.ger *.gerber *.gbx *.pho *.art *.gdo *.g?? *.cmp *.sol *.stc *.sts"
    " *.plc *.pls *.crc *.crs *.drl *.xln *.exc *.drd *.ncd *.nc *.tap *.txt *.gbrjob);;All files (*)"
)
#: What a file can be, for files whose name says nothing.
CHOICES = [
    *(Role(kind, side) for kind in ("copper", "mask", "paste", "silk") for side in ("top", "bottom")),
    OUTLINE,
    DRAWING,
]


@dataclass(slots=True)
class _Shown:
    layer: FabLayer
    on: bool = True
    paths: list[tuple[QPainterPath, BBox]] = field(default_factory=list)


def _path(piece: Piece) -> QPainterPath:
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.OddEvenFill)
    for ring in piece.rings():
        points = [QPointF(x * NM, y * NM) for x, y in ring]
        if points:
            path.moveTo(points[0])
            for q in points[1:]:
                path.lineTo(q)
            path.closeSubpath()
    return path


class FabCanvas(QWidget):
    """Drag to move, wheel to zoom, click to ask what is there."""

    cursorMoved = Signal(object, object)
    clicked = Signal(object)

    def __init__(self, colors: Palette) -> None:
        super().__init__()
        self.colors = colors
        self.view = View()
        self.layers: list[_Shown] = []
        self.box: BBox | None = None
        self.differences: list[tuple[bool, QPainterPath, BBox]] = []
        self.text = ""  # shown instead of layers
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 240)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self._from: QPointF | None = None
        self._moved = False
        self._fit_pending = True
        self._kept: tuple[object, QPixmap] | None = None

    def color(self, role: Role) -> QColor:
        name = {
            "copper": {"top": "top", "bottom": "bottom", "inner": "zones"}.get(role.side, "zones"),
            "mask": "courtyard",
            "paste": "text",
            "silk": "silk_bottom" if role.side == "bottom" else "silk_top",
            "outline": "outline",
            "drill": "rats",
        }.get(role.kind, "text")
        color = self.colors.layer(name)
        if role.kind == "copper" and role.side == "inner":
            color = QColor.fromHsv((color.hsvHue() + 47 * max(0, role.number - 2)) % 360, 150, color.value())
        return color

    def changed(self) -> None:
        self._kept = None
        self.update()

    # -- view

    def fit(self) -> None:
        if self.width() < 50 or not self.isVisible():
            self._fit_pending = True
            return
        self._fit_pending = False
        if self.box:
            self.view.fit(self.box, self.width(), self.height())
        self.update()

    def zoom(self, factor: float) -> None:
        self.view.zoom_at(QPointF(self.width() / 2, self.height() / 2), factor)
        self.update()

    def show_box(self, box: BBox) -> None:
        margin = 3_000_000
        x0, y0, x1, y1 = box
        self.view.fit((x0 - margin, y0 - margin, x1 + margin, y1 + margin), self.width(), self.height())
        self.update()

    def showEvent(self, _event) -> None:
        if self._fit_pending:
            self.fit()

    def resizeEvent(self, _event) -> None:
        if self._fit_pending:
            self.fit()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self._from, self._moved = event.position(), False

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._from is not None:
            d = event.position() - self._from
            if self._moved or d.manhattanLength() > 4:
                self._moved = True
                self.view.x += d.x()
                self.view.y += d.y()
                self._from = event.position()
                self.update()
            return
        self.cursorMoved.emit(self.view.to_board(event.position()), None)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        pressed, self._from = self._from, None
        if pressed is not None and not self._moved and event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self.view.to_board(event.position()))

    def mouseDoubleClickEvent(self, _event: QMouseEvent) -> None:
        self.fit()

    def wheelEvent(self, event: QWheelEvent) -> None:
        self.view.zoom_at(event.position(), 1.0015 ** event.angleDelta().y())
        self.update()

    def leaveEvent(self, _event) -> None:
        self.cursorMoved.emit(None, None)

    # -- drawing

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        ratio = self.devicePixelRatioF()
        key = (self.view.key(), self.width(), self.height(), ratio)
        if self._kept is None or self._kept[0] != key:
            picture = QPixmap(round(self.width() * ratio), round(self.height() * ratio))
            picture.setDevicePixelRatio(ratio)
            q = QPainter(picture)
            self._draw(q)
            q.end()
            self._kept = (key, picture)
        p.drawPixmap(0, 0, self._kept[1])
        p.end()

    def _draw(self, p: QPainter) -> None:
        theme = self.colors.theme
        p.fillRect(self.rect(), QColor(theme.canvas))
        if self.text or not self.layers:
            p.setPen(QColor(theme.muted))
            p.drawText(
                QRectF(self.rect()).adjusted(30, 0, -30, 0), int(Qt.AlignmentFlag.AlignCenter) | 0x1000, self.text
            )
            return
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        seen = self.view.visible_box(self.width(), self.height())
        least = self.view.nm(0.35)
        p.setTransform(self.view.transform(), True)
        p.setPen(Qt.PenStyle.NoPen)
        dim = 0.35 if self.differences else 1.0
        # From the bottom of the board to the top; holes and the outline last.
        for shown in reversed(self.layers):
            if not shown.on:
                continue
            color = self.color(shown.layer.role)
            solid = shown.layer.role.kind in ("drill", "outline")
            color.setAlphaF((0.95 if solid else 0.72) * dim)
            p.setBrush(color)
            for path, box in shown.paths:
                if bbox_overlap(box, seen) and max(box[2] - box[0], box[3] - box[1]) > least:
                    p.drawPath(path)
        for missing, path, box in self.differences:
            if bbox_overlap(box, seen):
                color = QColor(theme.error if missing else theme.warning)
                pen = QPen(color, 2)
                pen.setCosmetic(True)
                p.setPen(pen)
                p.setBrush(color)
                p.drawPath(path)


class FabPage(QWidget):
    """Layers of a set of production files, and what differs from the board that is open."""

    title = "Production files"
    hint = "Drag to move, wheel to zoom, double-click to fit, click to see what is there"

    def __init__(self, state: AppState, colors: Palette, settings: QSettings) -> None:
        super().__init__()
        self.state, self.settings = state, settings
        self.files: FabSet | None = None
        self.paths: list[Path] = []
        self.comparison: Comparison | None = None
        self._job: Job | None = None
        self._stop = [False]
        self._turn = -1  # the difference that was looked at last
        self.canvas = FabCanvas(colors)
        self.canvas.clicked.connect(self._ask)

        bar = QHBoxLayout()
        self.buttons: dict[str, QPushButton] = {}
        for key, text, tip, slot in (
            ("open", "Open files…", "Gerber and drill files, or a ZIP file with them", self.open_dialog),
            ("folder", "Open folder…", "All production files of a folder", self.open_folder),
            ("top", "Top", "Copper and silkscreen of the top side", lambda: self.show_side("top")),
            ("bottom", "Bottom", "Copper and silkscreen of the bottom side", lambda: self.show_side("bottom")),
            ("all", "All", "Copper and silkscreen of both sides", lambda: self.show_side("")),
            ("compare", "Compare with my board", "Show what differs from the board in the PCB tab", self.compare),
        ):
            button = QPushButton(text)
            button.setToolTip(tip)
            button.clicked.connect(lambda _c=False, s=slot: s())
            if key in ("top", "compare"):
                bar.addSpacing(12)
            bar.addWidget(button)
            self.buttons[key] = button
        bar.addStretch(1)
        self.found = QLabel(self.hint)
        self.found.setProperty("role", "muted")
        self.found.setWordWrap(True)
        left = QWidget()
        layout = QVBoxLayout(left)
        layout.addLayout(bar)
        layout.addWidget(self.canvas, 1)
        layout.addWidget(self.found)
        splitter = QSplitter()
        splitter.addWidget(left)
        splitter.addWidget(self._side_panel())
        splitter.setStretchFactor(0, 1)
        splitter.setSizes([760, 380])
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(splitter)
        self._show_files()

    def _side_panel(self) -> QWidget:
        panel = QWidget()
        layout = QVBoxLayout(panel)
        self.heading = QLabel(wordWrap=True)
        self.heading.setProperty("role", "heading")
        self.list = QTreeWidget()
        self.list.setHeaderLabels(["Layer", "File"])
        self.list.setRootIsDecorated(False)
        self.list.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.list.itemChanged.connect(self._toggled)
        self.list.currentItemChanged.connect(lambda *_: self._show_current())
        self.role = QComboBox()
        self.role.activated.connect(self._set_role)
        self.about = QLabel(wordWrap=True, textInteractionFlags=Qt.TextInteractionFlag.TextSelectableByMouse)
        form = QFormLayout()
        form.addRow("This file is", self.role)
        self.notes = QLabel(wordWrap=True)
        self.notes.setProperty("role", "muted")
        self.result_heading = QLabel("Compared with the board")
        self.result_heading.setProperty("role", "heading")
        self.results = QTreeWidget()
        self.results.setHeaderLabels(["Layer", "Result"])
        self.results.setRootIsDecorated(False)
        self.results.header().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.results.itemClicked.connect(lambda item, _c: self.show_difference(item.data(0, Qt.ItemDataRole.UserRole)))
        self.legend = QLabel(wordWrap=True)
        self.legend.setProperty("role", "muted")
        layout.addWidget(self.heading)
        layout.addWidget(self.list, 3)
        layout.addLayout(form)
        layout.addWidget(self.about)
        layout.addWidget(self.notes)
        for widget in (self.result_heading, self.results, self.legend):
            layout.addWidget(widget, 2 if widget is self.results else 0)
            widget.hide()
        return panel

    # -- commands of the window

    def fit(self) -> None:
        self.canvas.fit()

    def zoom(self, factor: float) -> None:
        self.canvas.zoom(factor)

    def restyle(self) -> None:
        self.canvas.changed()
        self._show_files()

    def closing(self) -> None:
        self._abandon()

    # -- opening

    def open_dialog(self) -> None:
        names, _ = QFileDialog.getOpenFileNames(self, "Open production files", self._folder(), FAB_FILTER)
        if names:
            self.open([Path(n) for n in names])

    def open_folder(self) -> None:
        name = QFileDialog.getExistingDirectory(self, "Open a folder with production files", self._folder())
        if name:
            self.open([Path(name)])

    def _folder(self) -> str:
        stored = str(self.settings.value("fab_folder") or "")
        if stored and Path(stored).is_dir():
            return stored
        return str(self.state.path.parent if self.state.path else Path.home())

    def _abandon(self) -> None:
        self._stop[0] = True
        if self._job:
            self._job.abandon()
            self._job = None

    def _run(self, work, done, doing: str) -> None:
        """Works beside the window. A FileProblem comes back as a value, with its text for the user."""
        self._abandon()
        stop = self._stop = [False]

        def guarded() -> object:
            try:
                return work(lambda: stop[0])
            except FileProblem as problem:
                return problem

        job = self._job = Job(guarded, self, doing)

        def finished(result: object) -> None:
            if self._job is job:
                self._job = None
                self._busy(False)
                done(result)

        job.done.connect(finished)
        job.failed.connect(lambda error: finished(FileProblem(str(error))))
        self._busy(True)
        job.start()

    def _busy(self, on: bool) -> None:
        for key, button in self.buttons.items():
            button.setEnabled(not on and (key in ("open", "folder") or self.files is not None))

    def open(self, paths: Sequence[Path]) -> None:
        paths = list(paths)
        self.settings.setValue("fab_folder", str(paths[0] if paths[0].is_dir() else paths[0].parent))
        self.found.setText(f"Reading {paths[0].name if len(paths) == 1 else plural(len(paths), 'file')}…")

        def work(stopped: Callable[[], bool]) -> FabSet:
            files = read_set(paths, stopped)
            for layer in files.layers:
                layer.pieces()
            return files

        def done(result: object) -> None:
            if isinstance(result, FabSet):
                self.paths = paths
                self.show_set(result)
            else:
                self.found.setText(self.hint)
                self.state.message.emit(str(result), True)
                if self.files is None:
                    self.canvas.text = str(result)
                    self.canvas.changed()

        self._run(work, done, "reading the files")

    def show_set(self, files: FabSet) -> None:
        self.files = files
        self.comparison = None
        self.canvas.differences = []
        self.canvas.layers = [_Shown(x, x.role.kind in ("copper", "silk", "outline", "drill")) for x in files.layers]
        if not any(x.on for x in self.canvas.layers):
            for shown in self.canvas.layers:
                shown.on = True
        for shown in self.canvas.layers:
            shown.paths = [(_path(piece), piece.bbox) for piece in shown.layer.pieces()]
        self.canvas.box = files.outline_box() or files.bbox or bbox_union(x.bbox for x in files.layers if x.bbox)
        self._busy(False)
        self._show_files()
        self.canvas.changed()
        self.canvas.fit()
        self.found.setText(self.hint)

    # -- the list of layers

    def _show_files(self) -> None:
        files = self.files
        self.canvas.text = (
            "" if files else "Open Gerber and drill files, or the ZIP file that you sent to a manufacturer."
        )
        self._busy(self._job is not None)
        self.list.blockSignals(True)
        chosen = self.list.indexOfTopLevelItem(self.list.currentItem()) if self.list.currentItem() else 0
        self.list.clear()
        for shown in self.canvas.layers:
            layer = shown.layer
            item = QTreeWidgetItem([layer.role.title, layer.name])
            item.setCheckState(0, Qt.CheckState.Checked if shown.on else Qt.CheckState.Unchecked)
            swatch = QPixmap(12, 12)
            swatch.fill(self.canvas.color(layer.role))
            item.setIcon(0, swatch)
            item.setToolTip(1, layer.name)
            if layer.notes:
                item.setForeground(0, QColor(self.canvas.colors.theme.warning))
            self.list.addTopLevelItem(item)
        if self.list.topLevelItemCount():
            self.list.setCurrentItem(self.list.topLevelItem(max(0, chosen)))
        self.list.blockSignals(False)
        if files is None:
            self.heading.setText("No files opened")
            self.notes.setText("")
        else:
            box = files.outline_box()
            f = self.state.fmt
            size = f", {f(box[2] - box[0])} x {f(box[3] - box[1])}" if box else ""
            self.heading.setText(f"{files.title}: {plural(len(files.layers), 'layer')}{size}")
            notes = list(files.notes)
            if files.skipped:
                names = ", ".join(n for n, _ in files.skipped[:6])
                more = f" and {len(files.skipped) - 6} more" if len(files.skipped) > 6 else ""
                notes.append(f"Not shown: {names}{more}.")
            self.notes.setText("\n".join(notes))
        self._show_current()

    def current(self) -> _Shown | None:
        row = self.list.indexOfTopLevelItem(self.list.currentItem()) if self.list.currentItem() else -1
        return self.canvas.layers[row] if 0 <= row < len(self.canvas.layers) else None

    def _show_current(self) -> None:
        shown = self.current()
        self.role.clear()
        self.role.setEnabled(shown is not None and shown.layer.drawing is not None)
        if shown is None:
            self.about.setText("")
            return
        role = shown.layer.role
        choices = CHOICES if role in CHOICES else [role, *CHOICES]
        for choice in choices:
            self.role.addItem(choice.title)
        self.role.setCurrentIndex(choices.index(role))
        self._choices = choices
        self.about.setText("\n".join([shown.layer.summary().capitalize() + ".", *shown.layer.notes]))

    def _set_role(self, index: int) -> None:
        shown = self.current()
        if shown is None or self.files is None or self._choices[index] == shown.layer.role:
            return
        shown.layer.role = self._choices[index]
        self.files.layers.sort(key=lambda x: (x.role.order, x.name.lower()))
        self.canvas.layers.sort(key=lambda x: (x.layer.role.order, x.layer.name.lower()))
        self.list.setCurrentItem(self.list.topLevelItem(self.canvas.layers.index(shown)))
        self._clear_comparison()
        self._show_files()
        self.canvas.changed()

    def _toggled(self, item: QTreeWidgetItem, _column: int) -> None:
        row = self.list.indexOfTopLevelItem(item)
        self.canvas.layers[row].on = item.checkState(0) == Qt.CheckState.Checked
        self.canvas.changed()

    def show_side(self, side: str) -> None:
        for shown in self.canvas.layers:
            role = shown.layer.role
            chosen = role.kind in ("copper", "silk") and role.side in ((side,) if side else ("top", "bottom", "inner"))
            shown.on = chosen or role.kind in ("outline", "drill")
        self._clear_marks()
        self._show_files()
        self.canvas.changed()

    # -- questions

    def _ask(self, point: Point) -> None:
        found = []
        for shown in sorted(self.canvas.layers, key=lambda x: x.layer.role.kind not in ("drill", "copper")):
            if shown.on and (mark := shown.layer.mark_at(point)):
                found.append(f"{shown.layer.role.title}: {self._describe(mark)}")
        self.found.setText(". ".join(found[:4]) or "Nothing is drawn here on the layers that are shown.")

    def _describe(self, mark: Mark | Hit) -> str:
        f = self.state.fmt
        if isinstance(mark, Hit):
            return f"{'long hole' if mark.slot else 'hole'}, {f(mark.diameter)}"
        x0, y0, x1, y1 = mark.bbox
        if mark.kind == "line":
            text = f"line, {f(mark.width)} wide" if mark.width else "line"
        else:
            text = f"{'pad' if mark.kind == 'flash' else 'area'}, {f(x1 - x0)} x {f(y1 - y0)}"
        if mark.ref:
            text += f", {mark.ref}" + (f" pin {mark.pin}" if mark.pin else "")
        return text + (f", net {mark.net}" if mark.net else "")

    # -- comparing

    def _clear_marks(self) -> None:
        self.canvas.differences = []

    def _clear_comparison(self) -> None:
        self.comparison = None
        self._clear_marks()
        for widget in (self.result_heading, self.results, self.legend):
            widget.hide()

    def compare(self) -> None:
        files = self.files
        if files is None:
            return
        board = Board(dict(self.state.board.objects))  # stays as it is while the work goes on
        self.found.setText("Comparing with the board…")

        def done(result: object) -> None:
            self.found.setText(self.hint)
            if isinstance(result, Comparison):
                self._show_comparison(result)
            else:
                self._clear_comparison()
                self.canvas.changed()
                self.found.setText(str(result))
                self.state.message.emit(str(result), True)

        self._run(lambda _stopped: compare(files, board), done, "comparing the files")

    def _show_comparison(self, result: Comparison) -> None:
        self.comparison = result
        self.results.clear()
        for index, one in enumerate(result.layers):
            count = len(one.missing) + len(one.extra)
            item = QTreeWidgetItem(
                [one.layer.role.title, "the same" if one.same else f"{plural(count, 'place')} differ"]
            )
            item.setData(0, Qt.ItemDataRole.UserRole, index)
            if not one.same:
                item.setForeground(1, QColor(self.canvas.colors.theme.warning))
            self.results.addTopLevelItem(item)
        differ = [i for i, one in enumerate(result.layers) if not one.same]
        if not result.layers:
            text = "The files have no layer that the board has too."
        elif differ:
            text = "Click a layer to see the places. Red is only on your board, and yellow is only in the files."
        else:
            text = "All layers are the same as on your board."
        self.legend.setText("\n".join([*result.notes, text]))
        for widget in (self.result_heading, self.results, self.legend):
            widget.show()
        if differ:
            self.show_difference(differ[0], jump=False)
        else:
            self._clear_marks()
            self.canvas.changed()

    def show_difference(self, index: int, jump: bool = True) -> None:
        """Marks what differs on a layer. Each further click goes to the next place, largest first."""
        if self.comparison is None or self.files is None:
            return
        one: Difference = self.comparison.layers[index]
        dx, dy = self.comparison.offset
        found = []
        for missing, pieces in ((True, one.missing), (False, one.extra)):
            for piece in pieces:
                path = _path(piece).translated(-dx * NM, -dy * NM)
                x0, y0, x1, y1 = piece.bbox
                found.append((missing, path, (x0 - dx, y0 - dy, x1 - dx, y1 - dy)))
        found.sort(key=lambda f: -(f[2][2] - f[2][0]) * (f[2][3] - f[2][1]))
        same = self.canvas.differences and [f[2] for f in self.canvas.differences] == [f[2] for f in found]
        self._turn = ((self._turn + 1) % len(found) if same else 0) if found and jump else -1
        self.canvas.differences = found
        kind = one.layer.role
        for shown in self.canvas.layers:
            role = shown.layer.role
            shown.on = replace(role, plated=None) == replace(kind, plated=None) or role.kind == "outline"
        self._show_files()
        self.canvas.changed()
        if found and jump:
            self.canvas.show_box(found[self._turn][2])
            self.found.setText(f"Place {self._turn + 1} of {len(found)}. Click the layer again for the next one.")
        elif not found:
            self.found.setText("This layer is the same as on your board.")
