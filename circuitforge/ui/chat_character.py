"""The face of the assistant: a small chip that blinks, looks around while it works and listens."""

from __future__ import annotations

import math
import time
from enum import Enum, auto
from typing import TYPE_CHECKING

from PySide6.QtCore import QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter, QPen, QRadialGradient
from PySide6.QtWidgets import QStyle, QWidget

if TYPE_CHECKING:
    from .theme import Palette

BODY, LEG, EYE = "#1f4d3f", "#e0a050", "#f6ead2"  # those of the program's icon
BLINK_EVERY, BLINK = 4.2, 0.16  # seconds
MOVING = 40  # milliseconds between two pictures


class Mood(Enum):
    IDLE = auto()
    WORKING = auto()
    LISTENING = auto()


class Character(QWidget):
    clicked = Signal()

    def __init__(self, palette: Palette, size: int, clickable: bool = False, halo: bool = False) -> None:
        super().__init__()
        self.palette_, self._halo, self._clickable = palette, halo, clickable
        self.setFixedSize(QSize(size, size))
        self.mood = Mood.IDLE
        self._timer = QTimer(self)
        self._timer.timeout.connect(self._next)
        if clickable:
            self.setCursor(Qt.CursorShape.PointingHandCursor)
            self.setFocusPolicy(Qt.FocusPolicy.TabFocus)

    def feel(self, mood: Mood) -> None:
        if mood is not self.mood:
            self.mood = mood
            self._pace()
            self.update()

    def _pace(self) -> None:
        still = self.style().styleHint(QStyle.StyleHint.SH_Widget_Animation_Duration, None, self) == 0
        if self.isVisible() and not still:
            self._timer.start(self._pause())
        else:
            self._timer.stop()

    def _pause(self) -> int:
        """Milliseconds to the next picture. At rest only a blink changes something, and each picture costs the
        window around it a new one too."""
        if self.mood is not Mood.IDLE:
            return MOVING
        since = time.monotonic() % BLINK_EVERY
        return math.ceil(((BLINK if since < BLINK else BLINK_EVERY) - since) * 1000) + 5

    def _next(self) -> None:
        self.update()
        self._timer.start(self._pause())

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._pace()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._timer.stop()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._clickable and self.rect().contains(event.position().toPoint()):
            self.clicked.emit()

    def keyPressEvent(self, event) -> None:
        if self._clickable and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self.clicked.emit()
        else:
            super().keyPressEvent(event)

    def paintEvent(self, _event) -> None:
        now = time.monotonic() if self._timer.isActive() else 1.0
        accent = QColor(self.palette_.theme.accent)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(self.width() / 100, self.height() / 100)
        p.setPen(Qt.PenStyle.NoPen)
        listening, working = self.mood is Mood.LISTENING, self.mood is Mood.WORKING
        if self._halo or listening:
            strength = 0.55 + 0.45 * math.sin(now * 5) if listening else 0.6
            glow = QRadialGradient(QPointF(50, 50), 50)
            for place, alpha in ((0.55, 0.75 * strength), (1.0, 0.0)):
                color = QColor(accent)
                color.setAlphaF(alpha)
                glow.setColorAt(place, color)
            p.setBrush(glow)
            p.drawEllipse(QRectF(0, 0, 100, 100))
        # Legs, which light up one after the other while it works.
        for number in range(8):
            side, row = divmod(number, 4)
            order = row if side == 0 else 7 - row
            lit = working and int(now * 9) % 8 == order
            p.setBrush(QColor("#ffe2a8") if lit else QColor(LEG))
            p.drawRoundedRect(QRectF(13 if side == 0 else 75, 28 + row * 12.5, 12, 6.5), 2.5, 2.5)
        p.setPen(QPen(accent if self.hasFocus() else QColor("#2f6d5a"), 2.5))
        p.setBrush(QColor(BODY))
        p.drawRoundedRect(QRectF(22, 20, 56, 60), 13, 13)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(LEG))
        p.drawEllipse(QPointF(31.5, 29), 2.6, 2.6)  # the mark of pin 1
        since = now % BLINK_EVERY
        lid = 0.12 if since < BLINK and self._timer.isActive() else 1.0
        look = 3.2 * math.sin(now * 2.6) if working else 0.0
        for x in (40, 60):
            p.setBrush(QColor(EYE))
            p.drawEllipse(QPointF(x, 47), 7.2, 8.6 * lid)
            if lid == 1.0:
                p.setBrush(QColor("#14211c"))
                p.drawEllipse(QPointF(x + look, 47 - (1.5 if working else 0)), 3.6, 4.4)
                p.setBrush(QColor("#ffffff"))
                p.drawEllipse(QPointF(x + look + 1.3, 45 - (1.5 if working else 0)), 1.2, 1.2)
        if listening:
            p.setBrush(QColor(EYE))
            p.drawEllipse(QPointF(50, 66), 3.2, 3.8)
        else:
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(EYE), 2.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            p.drawArc(QRectF(43, 57, 14, 11), 200 * 16, 140 * 16)
