"""Where the chat is: in a rounded window above the design, or pinned to the side like the other panels."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QEvent, QObject, QPoint, QRect, QRectF, QSize, Qt, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen
from PySide6.QtWidgets import QVBoxLayout, QWidget

from .chat_character import Character

if TYPE_CHECKING:
    from .assistant import AssistantPanel
    from .main_window import MainWindow

SHADOW = 14  # room around the window for its shadow, and for changing its size
RADIUS = 18
USUAL, LEAST = QSize(460, 680), QSize(360, 380)  # without the shadow
OPENER = 62


class Card(QWidget):
    """Moved by its head, and made larger at its edges. It always stays within the design."""

    sized = Signal()

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.window_ = window
        self.wanted = USUAL
        self.shift = QPoint(0, 0)  # from its usual place in the corner at the bottom right
        self._from: tuple[QPoint, QRect, int, int] | None = None  # while the mouse is held down
        self.setMouseTracking(True)
        self.inside = QVBoxLayout(self)
        self.inside.setContentsMargins(SHADOW + 1, SHADOW + 1, SHADOW + 1, SHADOW + 1)
        self.hide()

    def design(self) -> QRect:
        """The part of the window that shows the design."""
        middle = self.window_.centralWidget()
        return QRect(middle.mapTo(self.window_, QPoint(0, 0)), middle.size())

    def room(self) -> QRect:
        """The design and what is below it, because the design alone can be too low for a conversation."""
        room = self.design()
        room.setBottom(self.window_.statusBar().geometry().top() - 1)
        return room

    def place(self) -> None:
        room, edge = self.room(), 2 * SHADOW
        # In a small window it covers the panels beside the design rather than being cut off.
        width = min(max(self.wanted.width(), LEAST.width()) + edge, self.window_.width())
        height = min(max(self.wanted.height(), LEAST.height()) + edge, max(room.height(), LEAST.height()))
        x = room.right() + 1 - width + self.shift.x()
        y = room.bottom() + 1 - height + self.shift.y()
        x = max(0, min(x, self.window_.width() - width))
        y = max(room.top(), min(y, room.bottom() + 1 - height))
        self.setGeometry(x, y, width, height)
        self.raise_()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.place()

    def paintEvent(self, _event) -> None:
        theme = self.window_.colors.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        body = QRectF(self.rect()).adjusted(SHADOW, SHADOW, -SHADOW, -SHADOW)
        p.setPen(Qt.PenStyle.NoPen)
        for step in range(SHADOW, 0, -2):
            p.setBrush(QColor(0, 0, 0, 7 if theme.name == "light" else 16))
            p.drawRoundedRect(
                body.adjusted(-step, -step + 3, step, min(step + 3, SHADOW)), RADIUS + step, RADIUS + step
            )
        edge = QColor(theme.accent)
        edge.setAlphaF(0.55)
        p.setBrush(QColor(theme.window))
        p.setPen(QPen(edge, 1))
        p.drawRoundedRect(body, RADIUS, RADIUS)

    # -- with the mouse -----------------------------------------------------

    def _edges(self, at: QPoint) -> tuple[int, int]:
        """-1 at the left or top, 1 at the right or bottom."""
        near = SHADOW + 4
        across = -1 if at.x() < near else 1 if at.x() > self.width() - near else 0
        down = -1 if at.y() < near else 1 if at.y() > self.height() - near else 0
        return across, down

    def mousePressEvent(self, event: QMouseEvent) -> None:
        at = event.position().toPoint()
        edges = self._edges(at)
        head = SHADOW + self.window_.assistant.head.height()
        if event.button() == Qt.MouseButton.LeftButton and (any(edges) or at.y() <= head):
            self._from = (event.globalPosition().toPoint(), self.geometry(), *edges)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self._from:
            across, down = self._edges(event.position().toPoint())
            shapes = {
                (0, 0): Qt.CursorShape.ArrowCursor,
                (1, 0): Qt.CursorShape.SizeHorCursor,
                (0, 1): Qt.CursorShape.SizeVerCursor,
                (1, 1): Qt.CursorShape.SizeFDiagCursor,
                (1, -1): Qt.CursorShape.SizeBDiagCursor,
            }
            key = (across, down) if (across, down) in shapes else (-across, -down)
            self.setCursor(shapes[key])
            return
        start, old, across, down = self._from
        moved = event.globalPosition().toPoint() - start
        new = QRect(old)
        if across or down:
            least, edge = LEAST, 2 * SHADOW
            if across < 0:
                new.setLeft(min(old.left() + moved.x(), old.right() - least.width() - edge))
            elif across > 0:
                new.setRight(max(old.right() + moved.x(), old.left() + least.width() + edge))
            if down < 0:
                new.setTop(min(old.top() + moved.y(), old.bottom() - least.height() - edge))
            elif down > 0:
                new.setBottom(max(old.bottom() + moved.y(), old.top() + least.height() + edge))
            self.wanted = QSize(new.width() - edge, new.height() - edge)
        else:
            new.translate(moved)
        room = self.room()
        self.shift = new.bottomRight() - room.bottomRight()
        self.place()

    def mouseReleaseEvent(self, _event: QMouseEvent) -> None:
        if self._from:
            self._from = None
            self.shift = self.geometry().bottomRight() - self.room().bottomRight()
            self.sized.emit()


class ChatWindow(QObject):
    """Shows the chat, hides it, and remembers how the user likes it."""

    def __init__(self, window: MainWindow, panel: AssistantPanel) -> None:
        super().__init__(window)
        self.window_, self.panel = window, panel
        self.dock = window.docks["assistant"]
        self.card = Card(window)
        self.card.sized.connect(self._keep)
        self.opener = Character(window.colors, OPENER, clickable=True, halo=True)
        self.opener.setParent(window)
        self.opener.setToolTip("Open the assistant")
        self.opener.setAccessibleName("Open the assistant")
        self.opener.clicked.connect(window.show_assistant)
        self.opener.hide()
        self.pinned = self._get("pinned", False, bool)
        self.show_opener = self._get("character", True, bool)
        size = self._get("size", USUAL, QSize)
        self.card.wanted = size if size.isValid() else USUAL
        self.card.shift = self._get("place", QPoint(0, 0), QPoint)
        self._place_panel()
        window.centralWidget().installEventFilter(self)
        window.installEventFilter(self)
        self.dock.toggleViewAction().triggered.connect(self._dock_wanted)
        self.dock.visibilityChanged.connect(lambda _on: self._show_opener())
        panel.pin_button.clicked.connect(lambda: self.pin(not self.pinned))
        panel.close_button.clicked.connect(self.close)

    def _get(self, name: str, default, kind: type):
        try:
            value = self.window_.settings.value(f"chat/{name}", default, type=kind)
        except (TypeError, ValueError, SystemError):
            return default
        return default if value is None else value

    @property
    def open(self) -> bool:
        return not (self.dock if self.pinned else self.card).isHidden()

    def show(self) -> None:
        if not self.pinned:
            self.card.show()
            self.card.raise_()
        else:
            dock, beside = self.dock, self.window_.docks["properties"]
            opening, width = dock.isHidden(), beside.width()
            dock.show()
            dock.raise_()
            if opening and not dock.isFloating():  # takes its room from the canvas, not from the panel beside it
                self.window_.resizeDocks([beside, dock], [width, 400], Qt.Orientation.Horizontal)
        self._show_opener()

    def close(self) -> None:
        had = self.panel.isAncestorOf(self.window_.focusWidget()) if self.window_.focusWidget() else False
        (self.dock if self.pinned else self.card).hide()
        self._show_opener()
        if had:
            (self.window_.page or self.window_.active.canvas).setFocus()

    def pin(self, on: bool) -> None:
        """Move the chat to the side, or back above the design."""
        if on == self.pinned:
            return
        (self.dock if self.pinned else self.card).hide()
        self.pinned = on
        self.window_.settings.setValue("chat/pinned", on)
        self._place_panel()
        self.show()
        self.panel.input.setFocus()

    def layout_restored(self, start: bool = False) -> None:
        """The window has put its panels back, the one for the pinned chat among them."""
        if not self.pinned:
            wanted = self.card.isVisible() or not self.dock.isHidden() or (start and self._get("open", False, bool))
            self.dock.hide()
            self.card.setVisible(wanted)
        self._show_opener()

    def set_opener(self, on: bool) -> None:
        self.show_opener = on
        self.window_.settings.setValue("chat/character", on)
        self._show_opener()

    def restyle(self) -> None:
        self.card.update()
        self.opener.update()

    def closing(self) -> None:
        self.window_.settings.setValue("chat/open", self.open)

    # -- inside -------------------------------------------------------------

    def _place_panel(self) -> None:
        if self.pinned:
            self.card.inside.removeWidget(self.panel)
            self.dock.setWidget(self.panel)
        else:
            self.dock.setWidget(QWidget())
            self.card.inside.addWidget(self.panel)
        self.panel.show()
        self.panel.pinned_now(self.pinned)

    def _dock_wanted(self, on: bool) -> None:
        """The menu of all panels, which a right click on a toolbar opens, also lists the one of the chat."""
        if on and not self.pinned:
            self.pin(True)

    def _keep(self) -> None:
        self.window_.settings.setValue("chat/size", self.card.wanted)
        self.window_.settings.setValue("chat/place", self.card.shift)

    def _show_opener(self) -> None:
        self.opener.setVisible(self.show_opener and not self.open)
        if self.opener.isVisible():
            self._place_opener()

    def _place_opener(self) -> None:
        room = self.card.design()
        self.opener.move(room.right() - OPENER - 12, room.bottom() - OPENER - 12)
        self.opener.raise_()

    def eventFilter(self, _watched: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Move, QEvent.Type.LayoutRequest, QEvent.Type.Show):
            if self.card.isVisible():
                self.card.place()
            if self.opener.isVisible():
                self._place_opener()
        return False
