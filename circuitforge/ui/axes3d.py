"""The small cross in the lower left corner of the 3D view that shows where X, Y and Z point."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, QPointF, Qt
from PySide6.QtGui import QColor, QPainter, QPen, QVector3D
from PySide6.QtWidgets import QWidget

SIZE, MARGIN, BALL = 104, 8, 10
AXES = (("X", (1, 0, 0), "#e5484d"), ("Y", (0, 1, 0), "#3fae55"), ("Z", (0, 0, 1), "#3b82f6"))


class AxesCross(QWidget):
    def __init__(self, over) -> None:
        super().__init__(over)
        self.over = over
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(SIZE, SIZE)
        over.turned.connect(self.update)
        over.installEventFilter(self)

    def ends(self) -> list[tuple[float, QPointF, str, QColor, bool]]:
        """The balls, those further away first: depth, place, letter, colour, whether it is the positive end."""
        view, reach = self.over.view_matrix(), SIZE / 2 - BALL - 2
        found = []
        for letter, way, color in AXES:
            at = view.mapVector(QVector3D(*way))
            for sign in (1, -1):
                place = QPointF(SIZE / 2 + sign * at.x() * reach, SIZE / 2 - sign * at.y() * reach)
                found.append((sign * at.z(), place, letter, QColor(color), sign > 0))
        return sorted(found, key=lambda e: e[0])

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        font = p.font()
        font.setBold(True)
        font.setPixelSize(12)
        p.setFont(font)
        for _, place, letter, color, positive in self.ends():
            if positive:
                p.setPen(QPen(color, 2.5))
                p.drawLine(QPointF(SIZE / 2, SIZE / 2), place)
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(color)
                p.drawEllipse(place, BALL, BALL)
                p.setPen(Qt.GlobalColor.white)
                box = self.rect()
                box.setSize(box.size() / 4)
                box.moveCenter(place.toPoint())
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, letter)
            else:
                faint = QColor(color)
                faint.setAlpha(70)
                p.setPen(QPen(color, 1.5))
                p.setBrush(faint)
                p.drawEllipse(place, BALL - 3, BALL - 3)
        p.end()

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in (QEvent.Type.Resize, QEvent.Type.Show):
            self.move(MARGIN, self.over.height() - SIZE - MARGIN)
        return super().eventFilter(watched, event)
