"""What the board and schematic canvases share: view control, events and tools."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from typing import Any

from PySide6.QtCore import QEvent, QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QPainter, QPen, QPixmap, QWheelEvent
from PySide6.QtWidgets import QMessageBox, QWidget

from ..core import pacing
from ..core.checks import Issue, Severity
from ..core.geometry import BBox, Point
from .render import View
from .state import AppState
from .theme import Palette
from .tools import SelectTool, Tool


@dataclass(slots=True)
class ToolEvent:
    raw: Point  # exact cursor position
    point: Point  # snapped to something useful, else to the grid
    screen: QPointF
    modifiers: Qt.KeyboardModifier

    @property
    def extend(self) -> bool:
        return bool(self.modifiers & (Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier))


class BaseCanvas(QWidget):
    cursorMoved = Signal(object, object)  # snapped point, reference point or None
    toolChanged = Signal(str)
    menuRequested = Signal(object, object)  # ToolEvent, global position

    select_tool: type[SelectTool] = SelectTool

    def __init__(self, state: AppState, model: Any, palette: Palette) -> None:
        super().__init__()
        self.state = state
        self.model = model  # holds the selection and carries out edits
        self.palette_ = palette
        self.view = View()
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setMinimumSize(320, 240)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.ask: Callable[[str, str], bool] = self._ask
        self._static: QPixmap | None = None
        self._static_key: object = None
        self._style_serial = 0
        self._pan_from: QPointF | None = None
        self._pan_moved = False
        self._space = False
        self._fit_pending = True
        self._fitted: object = None  # the view as zoom_fit left it
        self._last_screen = QPointF(0, 0)
        self.lit: frozenset[str] = frozenset()  # objects that stand out while all others are dimmed
        self.tool: Tool = self.select_tool(self)
        self.setCursor(self.tool.cursor)

    # -- for subclasses ---------------------------------------------------

    def content_box(self) -> BBox:
        raise NotImplementedError

    def show_objects(self, ids: tuple[str, ...]) -> None:
        raise NotImplementedError

    def snap_point(self, p: Point) -> Point:
        raise NotImplementedError

    def to_grid(self, p: Point) -> Point:
        raise NotImplementedError

    def hits(self, p: Point) -> list:
        raise NotImplementedError

    def selection_in(self, a: Point, b: Point) -> set[str]:
        raise NotImplementedError

    def pickable(self, hits: list) -> list:
        """Those of the objects under the cursor that a click may select."""
        return hits

    def pick(self, ids: set[str], add: bool) -> None:
        """Select what a selection box found."""
        self.model.select(self.model.selection | ids if add else ids)

    def corner_at(self, screen: QPointF) -> Any:
        return None

    def deselect(self) -> None:
        self.model.select(())

    def reset(self) -> None:
        """Start afresh after another project was opened."""
        self.restyle()
        self.set_tool(self.select_tool(self))
        self.zoom_fit()

    def _ask(self, title: str, question: str) -> bool:
        return QMessageBox.question(self, title, question) == QMessageBox.StandardButton.Yes

    def restyle(self) -> None:
        self._style_serial += 1
        self.update()

    # -- tools ------------------------------------------------------------

    def set_tool(self, tool: Tool) -> None:
        self.end_spotlight()
        self.tool.cancel()
        self.tool = tool
        self.setCursor(tool.cursor)
        self.toolChanged.emit(tool.name)
        self.update()

    def escape(self) -> None:
        """Cancel the current action; a second press leaves the tool, a third deselects."""
        if self.tool.cancel():
            self.update()
        elif not isinstance(self.tool, self.select_tool):
            self.set_tool(self.select_tool(self))
        else:
            self.deselect()

    # -- view -------------------------------------------------------------

    def zoom_fit(self) -> None:
        if self.width() < 50 or not self.isVisible():
            self._fit_pending = True
            return
        self._fit_pending = False
        self.view.fit(self.content_box(), self.width(), self.height())
        self._fitted = self.view.key()
        self.update()

    def pan(self, dx: float, dy: float) -> None:
        """Move the view, by whole pixels of the screen so that the picture on it can be used again."""
        ratio = self.devicePixelRatioF()
        self.view.x += round(dx * ratio) / ratio
        self.view.y += round(dy * ratio) / ratio
        self.update()

    def zoom(self, factor: float, at: QPointF | None = None) -> None:
        self.view.zoom_at(at or QPointF(self.width() / 2, self.height() / 2), factor)
        self.update()

    def show_box(self, box: BBox, margin: int = 6_000_000) -> None:
        """Bring an area into view, zooming only as far as is useful."""
        x0, y0, x1, y1 = box
        self.view.fit((x0 - margin, y0 - margin, x1 + margin, y1 + margin), self.width(), self.height())
        self.end_spotlight()
        self.update()

    def spotlight(self, ids: Iterable[str]) -> None:
        """Select objects, bring them into view and dim everything else until the next click, edit or Esc."""
        if not isinstance(self.tool, self.select_tool):
            self.set_tool(self.select_tool(self))
        self.model.select(ids)
        self.show_objects(tuple(self.model.selection))
        self.lit = frozenset(self.model.selection)
        self.update()

    def end_spotlight(self) -> None:
        if self.lit:
            self.lit = frozenset()
            self.update()

    def dim(self, p: QPainter, color: str) -> None:
        veil = QColor(color)
        veil.setAlphaF(0.65)
        p.fillRect(self.rect(), veil)

    def issue_marker(self, p: QPainter, issue: Issue, current: bool, size: float = 6.0) -> None:
        """A ring where a rule is broken; larger for the one being looked at."""
        if issue.location is not None:
            self.draw_marker(p, self.view.to_screen(issue.location), issue.severity, current, size)

    def draw_marker(self, p: QPainter, at: QPointF, severity: Severity, current: bool, size: float = 6.0) -> None:
        theme = self.palette_.theme
        colors = {Severity.ERROR: theme.error, Severity.WARNING: theme.warning, Severity.INFO: theme.muted}
        color = QColor(colors[severity])
        if not current:
            color.setAlphaF(0.75)
        p.setPen(QPen(color, 3 if current else 1.4))
        fill = QColor(color)
        fill.setAlphaF(0.18)
        p.setBrush(fill)
        r = 13 if current else size
        p.drawEllipse(at, r, r)

    def showEvent(self, _event) -> None:
        if self._fit_pending:
            self.zoom_fit()

    def resizeEvent(self, event) -> None:
        if self._fit_pending or self._fitted == self.view.key():
            self.zoom_fit()
        elif event.oldSize().isValid():
            self.view.x += (event.size().width() - event.oldSize().width()) / 2
            self.view.y += (event.size().height() - event.oldSize().height()) / 2

    # -- events -----------------------------------------------------------

    def event(self, event: QEvent) -> bool:
        if self.state.giving_way:
            pacing.hold()  # painting and the mouse go first, until the window is idle again
        return super().event(event)

    def _event(self, event: QMouseEvent) -> ToolEvent:
        raw = self.view.to_board(event.position())
        return ToolEvent(raw, self.snap_point(raw), event.position(), event.modifiers())

    def mousePressEvent(self, event: QMouseEvent) -> None:
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        button = event.button()
        pan = button in (Qt.MouseButton.MiddleButton, Qt.MouseButton.RightButton)
        if pan or (button == Qt.MouseButton.LeftButton and self._space):
            self._pan_from, self._pan_moved = event.position(), False
        elif button == Qt.MouseButton.LeftButton:
            self.end_spotlight()
            self.tool.press(self._event(event))
            self.update()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        self._last_screen = event.position()
        if self._pan_from is not None:
            delta = event.position() - self._pan_from
            if self._pan_moved or delta.manhattanLength() > 4:
                if not self._pan_moved:
                    self._pan_moved = True
                    self.setCursor(Qt.CursorShape.ClosedHandCursor)
                self.pan(delta.x(), delta.y())
                self._pan_from = event.position()
            return
        e = self._event(event)
        self.tool.move(e)
        self.cursorMoved.emit(self.tool.cursor_point(e), self.tool.reference_point())
        self.update()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._pan_from is not None and event.button() != Qt.MouseButton.NoButton:
            moved, self._pan_from = self._pan_moved, None
            self.setCursor(self.tool.cursor)
            if event.button() == Qt.MouseButton.RightButton and not moved and not self.tool.busy:
                self.menuRequested.emit(self._event(event), event.globalPosition().toPoint())
            return
        if event.button() == Qt.MouseButton.LeftButton:
            self.tool.release(self._event(event))
            self.update()

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self._space:
            self.tool.double_click(self._event(event))
            self.update()
        else:
            self.mousePressEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        pixels, angle = event.pixelDelta(), event.angleDelta()
        if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
            self.pan((angle.y() or angle.x()) / 2, 0)
        elif (
            not pixels.isNull()
            and event.phase() != Qt.ScrollPhase.NoScrollPhase
            and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier)
        ):
            self.pan(pixels.x(), pixels.y())  # two-finger scrolling
        else:
            self.view.zoom_at(event.position(), 1.0015 ** angle.y())
        self.update()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space = True
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        elif not self.tool.key(event.key()):
            super().keyPressEvent(event)
        self.update()

    def keyReleaseEvent(self, event: QKeyEvent) -> None:
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat():
            self._space = False
            self.setCursor(self.tool.cursor)
        else:
            super().keyReleaseEvent(event)

    def focusOutEvent(self, event) -> None:
        self._space = False
        self.setCursor(self.tool.cursor)
        super().focusOutEvent(event)

    def leaveEvent(self, _event: QEvent) -> None:
        self.cursorMoved.emit(None, None)

    def cursor_board_point(self) -> Point:
        return self.view.to_board(self._last_screen)

    # -- helpers for tools ------------------------------------------------

    def label(self, p: QPainter, at: QPointF, text: str, color: str | None = None) -> None:
        """A small readable text box near the cursor."""
        theme = self.palette_.theme
        metrics = p.fontMetrics()
        rows = text.split("\n")
        w = max(metrics.horizontalAdvance(r) for r in rows) + 14
        h = metrics.height() * len(rows) + 8
        x = min(at.x() + 16, self.width() - w - 4)
        y = min(at.y() + 16, self.height() - h - 4)
        p.save()
        p.setPen(QPen(QColor(color or theme.border), 1))
        p.setBrush(QColor(theme.panel))
        rect = QRectF(x, y, w, h)
        p.drawRoundedRect(rect, 4, 4)
        p.setPen(QColor(color or theme.text))
        p.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        p.restore()
