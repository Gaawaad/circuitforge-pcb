"""How a conversation looks: bubbles, cards for steps, and the line below an answer."""

from __future__ import annotations

import re
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from html import escape
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QEvent, QPoint, QRect, QSize, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QFontMetricsF, QPainter, QTextDocument, QTextOption
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from .chat_character import Character
from .theme import icon

if TYPE_CHECKING:
    from .theme import Palette, Theme


# -- what a conversation consists of ------------------------------------------


@dataclass(frozen=True, slots=True)
class Said:
    """A message of the user."""

    text: str
    more: str = ""  # such as names of files


@dataclass(frozen=True, slots=True)
class Told:
    """Something the program says by itself."""

    html: str
    tone: str = "muted"  # "muted", "text" or "error"


@dataclass(frozen=True, slots=True)
class Row:
    """A step of the work, or something that was done."""

    title: str
    why: str = ""
    lines: tuple[str, ...] = ()
    good: bool = True


@dataclass(frozen=True, slots=True)
class Steps:
    """Cards for the steps of a task, with its plan above them."""

    rows: tuple[Row, ...]
    plan: tuple[tuple[str, str], ...] = ()  # "✓", "▸" or "○", and what is to be done


@dataclass(frozen=True, slots=True)
class Author:
    """Who wrote an answer, and how long that took."""

    service: str
    model: str
    local: bool
    seconds: float
    grade: str = ""


@dataclass(frozen=True, slots=True)
class Answer:
    html: str
    author: Author
    used: tuple[str, ...] = ()  # what went into it, one fact each
    again: bool = False  # whether the question can be asked once more
    liked: bool | None = None
    exchange: Any = field(default=None, compare=False)  # its place in what the model is reminded of

    @property
    def plain(self) -> str:
        document = QTextDocument()
        document.setHtml(self.html)
        return document.toPlainText().strip()


Block = Said | Told | Steps | Answer


# -- small parts ---------------------------------------------------------------


class Words(QTextBrowser):
    """Text that is as high as it needs to be. It opens nothing by itself and loads nothing."""

    def __init__(self, hug: bool = False) -> None:
        super().__init__()
        self._hug, self._most = hug, 10_000
        self._heights: dict[int, int] = {}
        self._copy: QTextDocument | None = None
        self.setOpenLinks(False)
        self.setOpenExternalLinks(False)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.document().setDocumentMargin(0)
        self.viewport().setAutoFillBackground(False)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def loadResource(self, _kind: int, _name: QUrl) -> None:
        return None

    def show_html(self, html: str) -> None:
        self.setHtml(f"<style>li {{ margin-bottom: 3px; }}</style>{html}")
        # The distance between paragraphs is for between them only.
        for block, side in ((self.document().begin(), "top"), (self.document().lastBlock(), "bottom")):
            shape = block.blockFormat()
            shape.setTopMargin(0) if side == "top" else shape.setBottomMargin(0)
            cursor = self.textCursor()
            cursor.setPosition(block.position())
            cursor.setBlockFormat(shape)
        self._forget()

    def show_text(self, text: str) -> None:
        self.setPlainText(text)
        self._forget()

    def at_most(self, width: int) -> None:
        if width != self._most:
            self._most = width
            self.updateGeometry()

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        if width not in self._heights:
            copy = self._measured()
            copy.setTextWidth(width)
            self._heights[width] = int(copy.size().height() + 0.99)
        return self._heights[width]

    def _measured(self) -> QTextDocument:
        """A copy to measure. The text itself may be in the middle of being laid out when its height is asked for."""
        if self._copy is None:
            self._copy = self.document().clone()
            self._copy.setDefaultFont(self.font())
            option = self._copy.defaultTextOption()
            option.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
            self._copy.setDefaultTextOption(option)
        return self._copy

    def _forget(self) -> None:
        self._heights.clear()
        self._copy = None

    def sizeHint(self) -> QSize:
        width = 200
        if self._hug:
            copy = self._measured()
            copy.setTextWidth(-1)
            width = min(int(copy.idealWidth()) + 2, self._most)
        return QSize(width, self.heightForWidth(width))

    def minimumSizeHint(self) -> QSize:
        return QSize(40, 10)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        self._forget()

    def wheelEvent(self, event) -> None:
        event.ignore()  # the whole conversation scrolls


class Elided(QLabel):
    """One line that is cut off with dots where there is no room."""

    def __init__(self, text: str = "") -> None:
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setText(text)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Fixed)

    def minimumSizeHint(self) -> QSize:
        return QSize(20, super().minimumSizeHint().height())

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setPen(self.palette().color(self.foregroundRole()))
        text = self.fontMetrics().elidedText(self.text(), Qt.TextElideMode.ElideRight, self.width())
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)


class Tool(QToolButton):
    """A button with a picture only. Its words are for the tooltip and for screen readers."""

    def __init__(
        self, name: str, words: str, slot: Callable[[], object], size: int = 18, checkable: bool = False
    ) -> None:
        super().__init__()
        self.name = name
        self.setCheckable(checkable)
        self.setAutoRaise(True)
        self.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonIconOnly)
        self.setIconSize(QSize(size, size))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.clicked.connect(lambda _on=False: slot())
        self.call(words)

    def call(self, words: str, tip: str = "") -> None:
        self.setText(words)
        self.setAccessibleName(words)
        self.setToolTip(tip or words)

    def restyle(self, theme: Theme, color: str = "") -> None:
        self.setIcon(icon(self.name, theme, color))


class Chips(QWidget):
    """Puts buttons side by side, and goes on in the next line when there is no more room."""

    GAP = 6

    def __init__(self, buttons: Sequence[QWidget]) -> None:
        super().__init__()
        self._buttons = list(buttons)
        for button in self._buttons:
            button.setParent(self)
        self.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Preferred)

    def hasHeightForWidth(self) -> bool:
        return True

    def heightForWidth(self, width: int) -> int:
        return self._place(width, False)

    def sizeHint(self) -> QSize:
        return QSize(200, self.heightForWidth(max(200, self.width())))

    def minimumSizeHint(self) -> QSize:
        return QSize(max(b.sizeHint().width() for b in self._buttons), self._buttons[0].sizeHint().height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place(self.width(), True)

    def event(self, event: QEvent) -> bool:
        if event.type() == QEvent.Type.LayoutRequest:  # a button has other words
            self.updateGeometry()
            self._place(self.width(), True)
        return super().event(event)

    def _place(self, width: int, really: bool) -> int:
        x = y = high = 0
        for button in self._buttons:
            size = button.sizeHint()
            if x and x + size.width() > width:
                x, y, high = 0, y + high + self.GAP, 0
            if really:
                button.setGeometry(QRect(QPoint(x, y), size))
            x, high = x + size.width() + self.GAP, max(high, size.height())
        return y + high


def _label(text: str, role: str = "muted") -> QLabel:
    label = QLabel()
    label.setTextFormat(Qt.TextFormat.PlainText)
    label.setText(text)
    label.setProperty("role", role)
    return label


# -- the parts of a conversation ------------------------------------------------


class _Part(QWidget):
    """Shows one block."""

    def __init__(self, view: Conversation, block: Any) -> None:
        super().__init__()
        self.view, self.block = view, block
        self.column = QVBoxLayout(self)
        self.column.setContentsMargins(0, 0, 0, 0)
        self.column.setSpacing(5)

    def words(self, html: str, hug: bool = False) -> Words:
        words = Words(hug)
        if html:
            words.show_html(html)
        words.anchorClicked.connect(self.view.anchorClicked)
        return words

    def frame(self, name: str) -> tuple[QFrame, QVBoxLayout]:
        box = QFrame(objectName=name)
        inner = QVBoxLayout(box)
        inner.setContentsMargins(13, 9, 13, 10)
        inner.setSpacing(4)
        return box, inner

    def narrow(self, width: int) -> None:
        """Told whenever the width of the conversation changes."""


class _SaidPart(_Part):
    def __init__(self, view: Conversation, block: Said) -> None:
        super().__init__(view, block)
        box, inner = self.frame("said")
        self.text = self.words("", hug=True)
        self.text.show_text(block.text)
        self.text.setAccessibleName("You")
        inner.addWidget(self.text)
        if block.more:
            inner.addWidget(_label(block.more))
        row = QHBoxLayout()
        row.addStretch(1)
        row.addWidget(box)
        self.column.addLayout(row)

    def narrow(self, width: int) -> None:
        self.text.at_most(int(width * 0.82) - 26)


class _ToldPart(_Part):
    def __init__(self, view: Conversation, block: Told) -> None:
        super().__init__(view, block)
        tone = getattr(view.theme, block.tone)
        self.column.setContentsMargins(4, 0, 4, 0)
        self.column.addWidget(self.words(f'<div style="color:{tone}">{block.html}</div>'))


class _Card(QFrame):
    """One step: what was done and why, and the result on a click."""

    def __init__(self, part: _StepsPart, row: Row) -> None:
        super().__init__(objectName="step")
        self.row = row
        theme = part.view.theme
        line = QHBoxLayout()
        line.setSpacing(8)
        mark = _label("✓" if row.good else "!", "good" if row.good else "bad")
        line.addWidget(mark, 0, Qt.AlignmentFlag.AlignTop)
        why = f' &nbsp;<i style="color:{theme.muted}">{escape(row.why)}</i>' if row.why else ""
        line.addWidget(part.words(f"{escape(row.title)}{why}"), 1)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(11, 7, 8, 7)
        layout.setSpacing(4)
        layout.addLayout(line)
        if row.lines:
            tone = theme.muted if row.good else theme.warning
            self.result = part.words(f'<span style="color:{tone}">{"<br>".join(map(escape, row.lines))}</span>')
            self.more = Tool("right", "Show the result", self.toggle, 14)
            self.more.setFixedSize(20, 18)
            line.addWidget(self.more, 0, Qt.AlignmentFlag.AlignTop)
            layout.addWidget(self.result)
            self.open = row.good  # so that this closes it, and shows what went wrong
            self.theme = theme
            self.toggle()

    def toggle(self) -> None:
        self.open = not self.open
        self.result.setVisible(self.open)
        self.more.name = "down" if self.open else "right"
        self.more.call("Hide the result" if self.open else "Show the result")
        self.more.restyle(self.theme, self.theme.muted)


class _StepsPart(_Part):
    def __init__(self, view: Conversation, block: Steps) -> None:
        super().__init__(view, block)
        self.plan: QFrame | None = None
        self.cards: list[_Card] = []
        self.renew(block)

    def renew(self, block: Steps) -> None:
        """Add what is new. Cards that are there keep their place, and stay open when the user opened them."""
        theme = self.view.theme
        if self.plan:
            self.plan.hide()
            self.plan.deleteLater()
            self.plan = None
        if block.plan:
            self.plan, inner = self.frame("step")
            tones = {"✓": theme.success, "▸": theme.accent}
            rows = [
                f'<span style="color:{tones.get(mark, theme.muted)}">{mark}</span> '
                f'<span style="color:{theme.muted if mark == "✓" else theme.text}">{escape(text)}</span>'
                for mark, text in block.plan
            ]
            inner.addWidget(self.words("<br>".join(rows)))
            self.column.insertWidget(0, self.plan)
        same = 0
        while same < min(len(self.cards), len(block.rows)) and self.cards[same].row == block.rows[same]:
            same += 1
        for card in self.cards[same:]:
            card.hide()
            card.deleteLater()
        self.cards = self.cards[:same]
        for row in block.rows[same:]:
            card = _Card(self, row)
            self.cards.append(card)
            self.column.addWidget(card)
        self.block = block


class _AnswerPart(_Part):
    def __init__(self, view: Conversation, block: Answer) -> None:
        super().__init__(view, block)
        theme, author = view.theme, block.author
        box, inner = self.frame("answer")
        inner.addWidget(self.words(block.html))
        self.column.addWidget(box)

        line = QHBoxLayout()
        line.setContentsMargins(4, 0, 0, 0)
        line.setSpacing(6)
        where = QLabel()
        where.setPixmap(
            icon("computer" if author.local else "cloud", theme, theme.accent if author.local else theme.muted).pixmap(
                14, 14
            )
        )
        line.addWidget(where)
        place = _label("Private" if author.local else "Online", "private" if author.local else "online")
        place.setToolTip("Written on this computer" if author.local else "Written by a service on the internet")
        line.addWidget(place)
        name = Elided(f"{author.service} · {author.model.rsplit('/', 1)[-1]}")
        name.setProperty("role", "muted")
        name.setToolTip(escape(f"{author.model} on {author.service}"))
        line.addWidget(name, 1)
        line.addWidget(_label(f"{author.seconds:.1f} s", "pill"))
        if author.grade:
            line.addWidget(_label(author.grade, "pill"))
        self.column.addLayout(line)

        under = QHBoxLayout()
        under.setContentsMargins(0, 0, 0, 0)
        under.setSpacing(0)
        self.column.addLayout(under)
        self.used: Words | None = None
        if block.used:
            self.opener = QPushButton(objectName="disclosure")
            self.opener.setCursor(Qt.CursorShape.PointingHandCursor)
            self.opener.clicked.connect(self.toggle)
            under.addWidget(self.opener)
            items = "".join(f"<li>{escape(u)}</li>" for u in block.used)
            self.used = self.words(f'<ul style="color:{theme.muted}; margin-left:-22px">{items}</ul>')
            self.column.addWidget(self.used)
            self.used.show()
            self.toggle()
        under.addStretch(1)
        act = view.acted.emit
        for name_, words, tip, shown in (
            ("copy", "Copy", "Copy this answer", True),
            ("speaker", "Read aloud", "Read this answer aloud, or stop reading", True),
            ("again", "Ask again", "Ask the same question once more", block.again),
            ("thumb_up", "Helpful", "Helpful. The assistant hears this with your next question", True),
            ("thumb_down", "Not helpful", "Not helpful. The assistant hears this with your next question", True),
        ):
            if shown:
                button = Tool(name_, words, lambda n=name_: act(n, self), 15)
                button.setToolTip(tip)
                chosen = {"thumb_up": True, "thumb_down": False}.get(name_, 0) is block.liked
                if name_.startswith("thumb"):
                    button.setCheckable(True)
                    button.setChecked(chosen)
                button.restyle(theme, theme.accent if chosen else theme.muted)
                under.addWidget(button)

    def toggle(self) -> None:
        assert self.used
        # isHidden, because nothing is visible while the chat is closed
        opening = self.used.isHidden()
        self.used.setVisible(opening)
        self.opener.setText(f"{'⌄' if opening else '›'}  What was used ({len(self.block.used)})")


class _Waiting(QWidget):
    """Three dots that move, and what is being waited for."""

    def __init__(self, palette: Palette) -> None:
        super().__init__()
        self.palette_ = palette
        self.text = _label("")
        self.text.setWordWrap(True)
        row = QHBoxLayout(self)
        row.setContentsMargins(38, 4, 4, 4)
        row.addWidget(self.text, 1)
        self._timer = QTimer(self, interval=60)
        self._timer.timeout.connect(self.update)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self._timer.start()

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        self._timer.stop()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        step = time.monotonic() * 2.2
        middle = 4 + QFontMetricsF(self.font()).height() / 2
        for number in range(3):
            color = QColor(self.palette_.theme.accent)
            near = abs((step - number * 0.35) % 1.6 - 0.4)
            color.setAlphaF(max(0.25, 1 - 1.6 * near))
            p.setBrush(color)
            p.drawEllipse(QRect(6 + number * 9, int(middle) - 2, 6, 6))


class _Welcome(QWidget):
    """What is shown before the first question."""

    def __init__(self, view: Conversation, head: str, lead: str, examples: Sequence[str]) -> None:
        super().__init__()
        column = QVBoxLayout(self)
        column.setContentsMargins(6, 14, 6, 6)
        column.setSpacing(8)
        middle = Qt.AlignmentFlag.AlignHCenter
        column.addWidget(Character(view.palette_, 84, halo=True), 0, middle)
        title = _label(head, "greeting")
        title.setWordWrap(True)
        title.setAlignment(middle)
        column.addWidget(title)
        text = _label(lead)
        text.setWordWrap(True)
        text.setAlignment(middle)
        column.addWidget(text)
        column.addSpacing(6)
        for example in examples:
            button = QPushButton(example.replace("&", "&&"), objectName="example")
            button.setCursor(Qt.CursorShape.PointingHandCursor)
            button.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            button.setToolTip(f"{example} Click to put it into the message")
            button.clicked.connect(lambda _c=False, e=example: view.exampleChosen.emit(e))
            column.addWidget(button)


_PARTS: dict[type, type[_Part]] = {Said: _SaidPart, Told: _ToldPart, Steps: _StepsPart, Answer: _AnswerPart}


class Conversation(QScrollArea):
    anchorClicked = Signal(QUrl)
    acted = Signal(str, object)  # the name of a button below an answer, and the part it belongs to
    exampleChosen = Signal(str)

    def __init__(self, palette: Palette, head: str, lead: str, examples: Sequence[str]) -> None:
        super().__init__()
        self.palette_, self._greeting = palette, (head, lead, examples)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setObjectName("conversation")
        self.body = QWidget(objectName="conversation_body")
        self.column = QVBoxLayout(self.body)
        self.column.setContentsMargins(12, 10, 12, 10)
        self.column.setSpacing(12)
        self.parts: list[_Part] = []
        self.welcome: _Welcome | None = None
        self.waiting = _Waiting(palette)
        self.waiting.hide()
        self.column.addWidget(self.waiting)
        self.column.addStretch(1)
        self.setWidget(self.body)
        self._theme: Theme | None = None
        self._goal: QWidget | None = None

    @property
    def theme(self) -> Theme:
        return self.palette_.theme

    def show_blocks(self, blocks: Sequence[Block], waiting: str = "") -> None:
        """Bring what is shown in step with ``blocks``. Only what differs is made anew."""
        if self._theme is not self.theme:
            self._theme = self.theme
            self._cut(0)
        same = 0
        while same < min(len(self.parts), len(blocks)):
            part, block = self.parts[same], blocks[same]
            if part.block == block:
                part.block = block
            elif isinstance(part, _StepsPart) and isinstance(block, Steps):
                part.renew(block)
            elif same < len(blocks) - 1 or len(self.parts) == len(blocks):
                self._put(same, block)
            else:
                break
            same += 1
        added = len(blocks) > same
        self._cut(len(blocks))
        for number in range(same, len(blocks)):
            self._put(number, blocks[number])
        if bool(blocks) or waiting:
            if self.welcome:
                self.welcome.hide()
                self.welcome.deleteLater()
                self.welcome = None
        elif not self.welcome:
            self.welcome = _Welcome(self, *self._greeting)
            self.column.insertWidget(0, self.welcome)
        self.waiting.text.setText(waiting)
        self.waiting.setVisible(bool(waiting))
        if waiting:
            self._scroll_to(self.waiting)
        elif added:
            self._scroll_to(self.parts[-1])  # a long answer is read from its start

    def _put(self, number: int, block: Block) -> None:
        part = _PARTS[type(block)](self, block)
        part.narrow(self._room())
        if number < len(self.parts):
            old = self.parts[number]
            old.hide()
            old.deleteLater()
            self.column.replaceWidget(old, part)
            self.parts[number] = part
        else:
            self.column.insertWidget(len(self.parts), part)
            self.parts.append(part)

    def _cut(self, length: int) -> None:
        for part in self.parts[length:]:
            self.column.removeWidget(part)
            part.hide()
            part.deleteLater()
        del self.parts[length:]

    def _room(self) -> int:
        return self.viewport().width() - 24

    def _scroll_to(self, widget: QWidget) -> None:
        if self._goal is None:
            QTimer.singleShot(0, self, self._scroll)  # when everything has its place
        self._goal = widget

    def _scroll(self) -> None:
        goal, self._goal = self._goal, None
        if goal is not None and (goal is self.waiting or goal in self.parts):
            width = self.viewport().width()  # the scroll area itself would only follow later
            self.column.activate()
            self.body.resize(width, max(self.column.heightForWidth(width), self.viewport().height()))
            self.column.activate()
            bar = self.verticalScrollBar()
            bar.setValue(bar.maximum() if goal is self.waiting else goal.y() - 10)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        for part in self.parts:
            part.narrow(self._room())

    # -- for tests and screen readers ---------------------------------------

    def toPlainText(self) -> str:
        """Everything in it, also what is folded up."""
        shown: list[QWidget] = [self.welcome] if self.welcome else list(self.parts)
        shown.append(self.waiting)
        return "\n".join(_text_of(w) for w in shown)

    def links(self) -> list[tuple[str, str]]:
        """The words and the address of every link."""
        found = []
        for part in self.parts:
            for words in part.findChildren(Words):
                block = words.document().begin()
                while block.isValid():
                    for piece in block:
                        shape = piece.fragment().charFormat()
                        if shape.isAnchor() and shape.anchorHref():
                            found.append((piece.fragment().text(), shape.anchorHref()))
                    block = block.next()
        return found


def _text_of(widget: QWidget) -> str:
    texts = []
    for child in widget.findChildren(QWidget):
        if isinstance(child, Words):
            texts.append(child.toPlainText())
        elif isinstance(child, QLabel) and child.text():
            texts.append(child.text())
        elif isinstance(child, QPushButton):
            texts.append(child.text().replace("&&", "&"))
    return "\n".join(texts)


def style(theme: Theme) -> str:
    """The rounded look of the chat, as a part of the style of the whole application.

    A style of its own on the panel would be a second one to keep in step whenever the application gets a new one.
    """
    quiet, line = theme.panel, theme.border
    said = _mix(theme.accent, theme.window, 0.26)
    rules = f"""
        #conversation, #conversation_body, Words {{ background: transparent; }}
        Words {{ color: {theme.text}; border: none; }}
        QScrollBar:vertical {{ background: transparent; width: 9px; margin: 2px; }}
        QScrollBar::handle:vertical {{ background: {line}; border-radius: 2px; min-height: 28px; }}
        QScrollBar::handle:vertical:hover {{ background: {theme.muted}; }}
        QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
        #answer {{ background: {quiet}; border: 1px solid {line}; border-radius: 14px; border-bottom-left-radius: 4px; }}
        #said {{ background: {said}; border-radius: 14px; border-bottom-right-radius: 4px; }}
        #step {{ background: {quiet}; border: 1px solid {line}; border-radius: 8px; }}
        QLabel[role="pill"] {{ background: {line}; color: {theme.text}; border-radius: 7px; padding: 1px 6px; }}
        QLabel[role="good"] {{ color: {theme.success}; font-weight: 600; }}
        QLabel[role="bad"] {{ color: {theme.warning}; font-weight: 600; }}
        QLabel[role="online"] {{ color: {theme.text}; font-weight: 600; }}
        QLabel[role="private"] {{ color: {theme.accent}; font-weight: 600; }}
        QLabel[role="greeting"] {{ font-size: 13pt; font-weight: 600; }}
        QLabel[role="title"] {{ font-size: 11pt; font-weight: 600; }}
        QPushButton#disclosure {{ border: none; background: transparent; color: {theme.muted}; padding: 2px 4px; text-align: left; }}
        QPushButton#disclosure:hover {{ color: {theme.text}; }}
        QPushButton#chip, QPushButton#example {{ background: {quiet}; border: 1px solid {line}; border-radius: 13px; padding: 5px 11px; }}
        QPushButton#example {{ text-align: left; }}
        QPushButton#chip:hover, QPushButton#example:hover {{ border-color: {theme.accent}; }}
        QPushButton#chip:focus, QPushButton#example:focus, QPushButton#disclosure:focus {{ border: 1px solid {theme.accent}; }}
        QPushButton#chip:disabled {{ color: {theme.muted}; }}
        #entry {{ background: {theme.field}; border: 1px solid {line}; border-radius: 19px; }}
        #entry QPlainTextEdit {{ background: transparent; border: none; }}
        #head {{ border-bottom: 1px solid {line}; }}
        #foot {{ border-top: 1px solid {line}; }}
        QToolButton {{ border-radius: 6px; }}
        QToolButton:focus {{ border: 1px solid {theme.accent}; }}
        QToolButton#send {{ background: {theme.accent}; border: none; border-radius: 19px; }}
        QToolButton#send:hover {{ background: {_mix(theme.accent, theme.text, 0.85)}; }}
        QToolButton#send:focus {{ border: 2px solid {theme.text}; }}
    """
    return re.sub(r"([^{}]+)(\{[^{}]*\})", lambda rule: _inside(rule[1]) + rule[2], rules)


def _inside(selectors: str) -> str:
    """The same selectors, for the chat only."""
    return ", ".join(f"AssistantPanel {s.strip()}" for s in selectors.split(","))


def _mix(one: str, other: str, share: float) -> str:
    a, b = QColor(one), QColor(other)
    parts = ((x * share + y * (1 - share)) for x, y in zip(a.getRgb()[:3], b.getRgb()[:3], strict=True))
    return QColor(*(round(p) for p in parts)).name()
