"""Shows what the AI services still allow, live while the assistant works."""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING

from PySide6.QtCore import QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QMouseEvent, QPainter
from PySide6.QtWidgets import QHBoxLayout, QLabel, QSizePolicy, QToolButton, QVBoxLayout, QWidget

from ..ai.limits import Gauge, Records
from ..ai.providers import PROVIDERS, duration
from ..ai.router import Candidate, Kind, line_up
from .ai_settings import AISettings
from .widgets import plural

if TYPE_CHECKING:
    from .theme import Palette

GOOD = "#5fae78"
FEW = 0.2  # the share from which a limit is shown as nearly used up
FIRST = 3  # models shown while working, the one at work among them
LIVE, IDLE = 400, 5000  # milliseconds between two looks


def number(value: float) -> str:
    """1000 as 1,000 and 12,345 as 12.3k, because the place is small."""
    return f"{value / 1000:,.1f}k".replace(".0k", "k") if value >= 10_000 else f"{value:,.0f}"


def gauge_text(gauge: Gauge) -> str:
    when = "today" if gauge.window == "day" else "this minute"
    about = "about " if gauge.source == "counted" else ""
    if gauge.limit is None:
        return f"{about}{number(gauge.left)} {gauge.what} {when}"
    return f"{about}{number(gauge.left)} of {number(gauge.limit)} {gauge.what} {when}"


def state_text(candidate: Candidate, records: Records) -> tuple[str, str]:
    """What a model is doing at the moment, and "error", "warning" or nothing."""
    working = records.working
    if working and (working.provider, working.model) == (candidate.provider, candidate.model):
        return f"answering, {max(0, records.clock() - working.since):.0f} s", ""
    why, wait = candidate.obstacle(records)
    why = why.removeprefix("it is ")
    if why:
        return (f"{why}, {duration(wait)}", "warning") if wait else (why, "error")
    return "", ""


def limits_text(candidate: Candidate, records: Records) -> str:
    gauges = candidate.gauges(records)
    if gauges:
        return "left: " + " · ".join(gauge_text(g) for g in gauges)
    if candidate.connection.local:
        return "on this computer, no limit"
    info = PROVIDERS[candidate.provider].info
    used = records.today(candidate.provider, candidate.model, info.day_zone)
    return f"{plural(used, 'request')} today, limit not reported"


class LimitRow(QWidget):
    """One model: its name, what is left and a bar."""

    def __init__(self, candidate: Candidate, records: Records, palette: Palette) -> None:
        super().__init__()
        self.candidate, self.records, self.palette_ = candidate, records, palette
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.renew()

    def sizeHint(self) -> QSize:
        return QSize(220, 2 * self.fontMetrics().height() + 9)

    minimumSizeHint = sizeHint

    def renew(self) -> None:
        c, records = self.candidate, self.records
        self.state, self.tone = state_text(c, records)
        self.limits = limits_text(c, records)
        self.share = c.room(records)
        working = records.working
        self.active = bool(working and (working.provider, working.model) == (c.provider, c.model))
        lines = [f"{c.name}, {c.model or 'no model chosen'}", *([self.state] if self.state else []), self.limits]
        for g in c.gauges(records):
            if g.resets is not None and g.resets > records.clock():
                lines.append(f"The {g.what} are renewed in {duration(g.resets - records.clock())}.")
            if g.source == "counted":
                lines.append(f"The {g.what} are counted by this program, so use elsewhere is not included.")
        self.setToolTip("\n".join(lines))
        self.setAccessibleName(". ".join(lines))
        self.update()

    def paintEvent(self, _event) -> None:
        theme = self.palette_.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        fm, w = self.fontMetrics(), self.width()
        h = fm.height()
        dot = {"error": theme.error, "warning": theme.warning}.get(
            self.tone, theme.accent if self.active else theme.muted
        )
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(dot))
        p.drawEllipse(QRectF(1, 1 + h / 2 - 3.5, 7, 7))
        left, elide = 14, Qt.TextElideMode.ElideRight
        name = self.candidate.name
        bold = p.font()
        bold.setBold(self.active)
        p.setFont(bold)
        p.setPen(QColor(theme.text))
        state = fm.elidedText(self.state, elide, int(w * 0.55))
        room = w - left - (fm.horizontalAdvance(state) + 8 if state else 0)
        shown = p.fontMetrics().elidedText(name, elide, room)
        p.drawText(left, 1 + fm.ascent(), shown)
        used = p.fontMetrics().horizontalAdvance(shown) + 6
        bold.setBold(False)
        p.setFont(bold)
        p.setPen(QColor(theme.muted))
        model = self.candidate.model.rsplit("/", 1)[-1]
        if room - used > 30:
            p.drawText(left + used, 1 + fm.ascent(), fm.elidedText(model, elide, room - used))
        if state:
            p.setPen(QColor(dot if self.tone or self.active else theme.muted))
            p.drawText(w - fm.horizontalAdvance(state), 1 + fm.ascent(), state)
        p.setPen(QColor(theme.muted))
        p.drawText(left, 1 + h + fm.ascent(), fm.elidedText(self.limits, elide, w - left))
        track = QRectF(left, 2 * h + 3, w - left, 3)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(theme.border))
        p.drawRoundedRect(track, 1.5, 1.5)
        if self.share is not None and not self.candidate.connection.local:
            color = theme.error if self.share <= 0 else theme.warning if self.share < FEW else GOOD
            p.setBrush(QColor(color))
            p.drawRoundedRect(
                QRectF(track.x(), track.y(), max(3.0, track.width() * self.share), 3),
                1.5,
                1.5,
            )


class StatusChip(QLabel):
    """The model at work, in the status bar, for when the assistant panel is closed."""

    clicked = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setToolTip("The AI service at work and what it still allows. Click to open the assistant.")
        self.hide()

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        self.clicked.emit()
        super().mouseReleaseEvent(event)


class LimitsPanel(QWidget):
    """The next service while nothing happens, and all that may be asked while one works."""

    def __init__(self, ai: AISettings, palette: Palette) -> None:
        super().__init__()
        self.ai, self.palette_ = ai, palette
        self.chip = StatusChip()
        self.rows: list[LimitRow] = []
        self._asked: Sequence[Candidate] | None = None
        self._every = False
        self._names: list[tuple[str, str]] = []
        self.title = QLabel("Limits")
        self.title.setProperty("role", "muted")
        self.more = QToolButton()
        self.more.clicked.connect(self._toggle)
        head = QHBoxLayout()
        head.setContentsMargins(0, 0, 0, 0)
        head.addWidget(self.title, 1)
        head.addWidget(self.more)
        self._list = QVBoxLayout()
        self._list.setContentsMargins(0, 0, 0, 0)
        self._list.setSpacing(4)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(2)
        layout.addLayout(head)
        layout.addLayout(self._list)
        self._timer = QTimer(self, interval=IDLE)
        self._timer.timeout.connect(self.renew)
        self._timer.start()
        ai.changed.connect(self.renew)
        self.renew()

    def work_on(self, candidates: Sequence[Candidate] | None) -> None:
        """Show these until called with None."""
        self._asked = candidates
        self._timer.setInterval(LIVE if candidates else IDLE)
        self.renew()

    def _toggle(self) -> None:
        self._every = not self._every
        self.renew()

    def renew(self) -> None:
        records, working = self.ai.records, self._asked is not None
        found = self._asked if self._asked is not None else self.ai.candidates(Kind.CHAT, with_key=False)
        if not working:  # and otherwise in the user's order, so that those at their limit stay in view
            found = line_up(found, records, self.ai.healthiest)
        shown = list(found if self._every else found[: FIRST if working else 1])
        at_work = records.working
        if working and at_work:
            active = [c for c in found if (c.provider, c.model) == (at_work.provider, at_work.model)]
            if active and active[0] not in shown:
                shown[-1] = active[0]
        names = [(c.provider, c.model) for c in shown]
        if working and sorted(names) == sorted(self._names):  # rows that change places are hard to read
            shown = [row.candidate for row in self.rows]
        elif names != self._names or any(a.candidate != b for a, b in zip(self.rows, shown, strict=False)):
            self._fill(shown)
        for row in self.rows:
            row.renew()
        self.setVisible(bool(found))
        self.title.setText("Limits while working" if working else "Limits")
        rest = len(found) - (FIRST if working else 1)
        self.more.setVisible(rest > 0)
        self.more.setText("Show less" if self._every else f"Show {rest} more")
        self._show_chip()

    def _fill(self, shown: Sequence[Candidate]) -> None:
        while item := self._list.takeAt(0):
            if widget := item.widget():
                widget.hide()
                widget.deleteLater()
        self.rows = [LimitRow(c, self.ai.records, self.palette_) for c in shown]
        self._names = [(c.provider, c.model) for c in shown]
        for row in self.rows:
            self._list.addWidget(row)

    def _show_chip(self) -> None:
        row = next((r for r in self.rows if r.active), None)
        if row:
            gauges = row.candidate.gauges(self.ai.records)
            left = f"left: {gauge_text(gauges[0])}" if gauges else row.limits
            self.chip.setText(f"AI: {row.candidate.name}, {left}")
        elif self._asked:
            self.chip.setText("AI: waiting")
        self.chip.setVisible(self._asked is not None)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        QTimer.singleShot(0, self.renew)
