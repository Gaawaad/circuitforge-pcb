"""Shows what is sent to an AI service, and what proposed changes would do."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Collection, Sequence
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QSignalBlocker, QSize, QSizeF, Qt
from PySide6.QtGui import QColor, QFontDatabase, QImage, QPainter, QPen
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QPlainTextEdit,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..ai.answers import Change
from ..ai.context import Context
from ..ai.drafts import Material
from ..ai.proposals import Cache, Plan, Step, changed_zones, moved_parts, plan
from ..ai.providers import Message, Picture
from ..core.checks import Severity
from ..core.model import Board, Layer
from ..core.schematic import SETTINGS, Schematic, sheet_of
from ..core.units import mm
from ..core.zones import fill_board
from .render import Renderer, View
from .sheet_render import SheetRenderer
from .state import EVERY_LAYER, AppState
from .theme import Palette
from .widgets import plural


def reading_pane(text: str) -> QPlainTextEdit:
    pane = QPlainTextEdit(text, readOnly=True)
    pane.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
    pane.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
    return pane


@dataclass(frozen=True, slots=True)
class Receiver:
    """A service on another computer that may get design data."""

    key: tuple[str, str]  # provider and address
    name: str
    trains: bool = False  # its terms allow it to learn from what it gets


class DataDialog(QDialog):
    """Exactly what goes to the services. Asks which of them may have it when ``ask`` is set."""

    def __init__(
        self,
        context: Context | Material,
        messages: Sequence[Message],
        receivers: Sequence[Receiver],
        ask: bool,
        parent: QWidget | None = None,
        local_first: bool = False,
        steps: int = 1,
    ) -> None:
        """``context`` is design data, or the pages that the user picked. ``steps`` is how often it is sent at most."""
        super().__init__(parent)
        papers = isinstance(context, Material)
        size = sum(len(m.text) for m in messages)
        receiver = receivers[0].name
        several = ask and (len(receivers) > 1 or local_first)
        self.choices: dict[tuple[str, str], QCheckBox] = {}
        title = "Send these documents?" if papers else "Send design data?"
        if several:
            self.setWindowTitle(title)
            text = f"The services that you tick may get this over the internet: {context.summary}."
        elif ask:
            self.setWindowTitle(title)
            text = f"This will be sent to {receiver} over the internet: {context.summary}."
        else:
            self.setWindowTitle("Data for the assistant")
            text = f"With your next question, {receiver} gets: {context.summary}."
        head = QLabel(text, wordWrap=True)
        head.setProperty("role", "heading")
        details = [f"{size:,} characters in all. File names, the title and the author are not included."]
        if papers:
            details = [
                "Only what you see here is sent, with the names of the files. Nothing of your design goes along."
            ]
        if context.left_out:
            details.append(f"Left out to keep it short: {', '.join(context.left_out)}.")
        if steps > 1:
            details.append(
                f"The assistant works in up to {steps} steps. With each one, the design data after its changes and the "
                "results of checks, calculations and simulations go to the same services."
            )
        elif ask:
            details.append(
                "If the list has mistakes, it is sent back once."
                if papers
                else "If a proposed change does not work, the reason is sent back once."
            )
        if several:
            details.append("A service that takes less at a time gets a shortened version.")
        note = QLabel(" ".join(details), wordWrap=True)
        note.setProperty("role", "muted")
        tabs = QTabWidget()
        if isinstance(context, Material):
            for picture in context.pictures:
                tabs.addTab(_Shown(picture), picture.name)
            tabs.setUsesScrollButtons(True)
        else:
            self.data = reading_pane(json.dumps(context.data, ensure_ascii=False, indent=2))
            tabs.addTab(self.data, "Design data")
        everything = "\n\n".join(
            f"=== {m.role} ===\n{m.text}"
            + "".join(f"\n[picture: {p.name}, {len(p.data) // 1000:,} kB]" for p in m.pictures)
            for m in messages
        )
        self.everything = reading_pane(everything)
        tabs.addTab(self.everything, "Whole message")
        who = "these services" if several else receiver
        self.remember = QCheckBox(f"Do not ask again for {who} while this project is open")
        self.remember.setVisible(ask)
        if ask:
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
            self.send = buttons.addButton("Send", QDialogButtonBox.ButtonRole.AcceptRole)
        else:
            buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(head)
        layout.addWidget(note)
        for number, one in enumerate(receivers if several else ()):
            first = number == 0 and not local_first
            when = "asked first" if first else "only if the ones before it cannot answer"
            terms = "its terms allow training with your data" if one.trains else "no training with your data"
            box = QCheckBox(f"{one.name}: {when}, {terms}")
            box.setChecked(first or not one.trains)
            box.toggled.connect(self._choice_made)
            self.choices[one.key] = box
            layout.addWidget(box)
        self._local_first = local_first
        self._asked = [r.key for r in receivers]
        layout.addWidget(tabs, 1)
        layout.addWidget(self.remember)
        layout.addWidget(buttons)
        self.resize(640, 560)
        if ask:
            self._choice_made()

    @property
    def chosen(self) -> set[tuple[str, str]]:
        """The services that may have the data."""
        return {k for k, box in self.choices.items() if box.isChecked()} if self.choices else set(self._asked)

    def _choice_made(self) -> None:
        self.send.setEnabled(bool(self.chosen) or self._local_first)


class _Shown(QWidget):
    """A picture, as large as there is room."""

    def __init__(self, picture: Picture) -> None:
        super().__init__()
        self.image = QImage.fromData(picture.data)

    def paintEvent(self, _event) -> None:
        room = QRectF(self.rect()).adjusted(4, 4, -4, -4)
        size = QSizeF(self.image.size()).scaled(room.size(), Qt.AspectRatioMode.KeepAspectRatio)
        frame = QRectF(QPointF(), size)
        frame.moveCenter(room.center())
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        p.drawImage(frame, self.image)
        p.end()


class BoardPicture(QWidget):
    """A small picture of a board with some parts marked."""

    def __init__(self, palette: Palette, board: Board, marked: Sequence[str], title: str) -> None:
        super().__init__()
        self.palette_, self.title = palette, title
        self.renderer = Renderer(palette)
        self.setMinimumSize(260, 200)
        self.set_board(board, marked)

    def set_board(self, board: Board, marked: Sequence[str], zones: Collection[str] = ()) -> None:
        self.board, self.marked, self.zones = board, set(marked), set(zones)
        self.fills = fill_board(board)
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(380, 290)

    def draw_notes(self, p: QPainter, view: View) -> None:
        """Whatever a window wants to show on top of the board."""

    def paintEvent(self, _event) -> None:
        theme = self.palette_.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.canvas))
        box = self.board.bbox()
        if box:
            view = View()
            view.fit(box, self.width(), self.height() - 20, 12)
            view.y += 20
            visible = {key: key not in ("courtyard", "text", "grid") for key in EVERY_LAYER}
            self.renderer.draw_board_area(p, view, self.board.outline, self.board.cutouts)
            area = view.visible_box(self.width(), self.height())
            self.renderer.draw_objects(
                p,
                view,
                self.board.objects.values(),
                visible,
                Layer.TOP,
                area,
                fills=self.fills,
                layers=self.board.layers,
            )
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QPen(QColor(theme.accent), 2))
            for comp in self.board.components:
                if comp.ref in self.marked and (at := self.board.object_bbox(comp)):
                    a, b = view.to_screen((at[0], at[3])), view.to_screen((at[2], at[1]))
                    p.drawRoundedRect(QRectF(a - QPointF(3, 3), b + QPointF(3, 3)), 4, 4)
            for zone in self.board.zones:
                if zone.id in self.zones:
                    p.drawPolygon([view.to_screen(at) for at in zone.points])
            self.draw_notes(p, view)
        p.setPen(QColor(theme.muted))
        p.drawText(QRectF(8, 4, self.width() - 16, 18), Qt.AlignmentFlag.AlignLeft, self.title)
        p.end()


class SheetPicture(QWidget):
    """The part of a schematic around some objects, which are marked."""

    def __init__(self, palette: Palette, title: str) -> None:
        super().__init__()
        self.palette_, self.title = palette, title
        self.renderer = SheetRenderer(palette)
        self.sheet, self.marked, self.page = Schematic(), set[str](), ""
        self.setMinimumSize(260, 200)

    def set_sheet(self, sheet: Schematic, marked: Sequence[str]) -> None:
        # One sheet at a time: the one where most of it is.
        known = [sheet_of(sheet.objects[k]) for k in marked if k in sheet.objects and k not in SETTINGS]
        page = Counter(known).most_common(1)[0][0] if known else sheet.sheets[0].id
        self.sheet, self.marked = sheet.on(page), set(marked)
        self.page = sheet.sheet_name(page) if len(sheet.sheets) > 1 else ""
        self.update()

    def sizeHint(self) -> QSize:
        return QSize(380, 290)

    def paintEvent(self, _event) -> None:
        theme = self.palette_.theme
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.fillRect(self.rect(), QColor(theme.canvas))
        said = f"{self.title}, sheet {self.page}" if self.page else self.title
        box = self.sheet.bbox(self.marked or None) or self.sheet.bbox()
        if box:
            # Enough around it to recognise the place.
            grow = max(mm(25), (mm(90) - (box[2] - box[0])) // 2)
            box = (box[0] - grow, box[1] - mm(20), box[2] + grow, box[3] + mm(20))
            view = View()
            view.fit(box, self.width(), self.height() - 20, 12)
            view.y += 20
            objects = self.sheet.objects
            self.renderer.draw_objects(p, view, objects.values(), view.visible_box(self.width(), self.height()))
            self.renderer.draw_selection(p, view, self.sheet, [objects[k] for k in self.marked if k in objects])
        p.fillRect(QRectF(0, 0, self.width(), 22), QColor(theme.canvas))
        p.setPen(QColor(theme.muted))
        p.drawText(QRectF(8, 4, self.width() - 16, 18), Qt.AlignmentFlag.AlignLeft, said)
        p.end()


class ProposalDialog(QDialog):
    """Proposed changes with their effect. The user picks which ones to make."""

    def __init__(
        self,
        state: AppState,
        colors: Palette,
        changes: Sequence[Change],
        parent: QWidget | None = None,
        *,
        cache: Cache | None = None,
        ready: Plan | None = None,
        linked: bool = False,
        intro: str | None = None,
    ) -> None:
        """``ready`` is the plan with all changes, and ``cache`` what was worked out for it."""
        super().__init__(parent)
        self.setWindowTitle("Proposed changes")
        self.state, self.changes = state, list(changes)
        self._cache: Cache = {} if cache is None else cache
        self._linked = linked
        head = QLabel(intro or "The assistant proposes these changes. Nothing has been changed yet.", wordWrap=True)
        head.setProperty("role", "heading")
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.plan = ready or self._make(None)
        self._offered = ["" if s.problem else s.text for s in self.plan.steps]
        for step in self.plan.steps:
            item = QListWidgetItem(_row_text(step))
            flags = Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled
            item.setFlags(Qt.ItemFlag.NoItemFlags if step.problem else flags)
            item.setCheckState(Qt.CheckState.Unchecked if step.problem else Qt.CheckState.Checked)
            self.list.addItem(item)
        self.before = BoardPicture(colors, state.board, (), "Now")
        self.after = BoardPicture(colors, self.plan.after, (), "After the changes")
        self.sheet_before = SheetPicture(colors, "Now")
        self.sheet_after = SheetPicture(colors, "After the changes")
        self.pictures = QTabWidget()
        for title, pair in (
            ("Schematic", (self.sheet_before, self.sheet_after)),
            ("PCB", (self.before, self.after)),
        ):
            page = QWidget()
            row = QHBoxLayout(page)
            row.setContentsMargins(0, 6, 0, 0)
            for picture in pair:
                row.addWidget(picture, 1)
            self.pictures.addTab(page, title)
        self.pictures.setCurrentIndex(1 if self.plan.board else 0)
        self.effect = QLabel(wordWrap=True)
        self.effect.setTextFormat(Qt.TextFormat.PlainText)
        hint = QLabel(
            "The result of the rule checks is exact. Whether the changes are good engineering is for you to judge.",
            wordWrap=True,
        )
        hint.setProperty("role", "muted")
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Cancel)
        self.apply = buttons.addButton("Apply", QDialogButtonBox.ButtonRole.AcceptRole)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(head)
        layout.addWidget(self.list, 1)
        layout.addWidget(self.pictures, 2)
        layout.addWidget(self.effect)
        layout.addWidget(hint)
        layout.addWidget(buttons)
        self.resize(820, 680)
        self.list.itemChanged.connect(lambda _i: self._refresh())
        self._show()

    def _make(self, chosen: set[int] | None) -> Plan:
        state = self.state
        QApplication.setOverrideCursor(Qt.CursorShape.WaitCursor)
        try:
            return plan(
                self.changes,
                state.board,
                state.sheet.design,
                state.follow,
                chosen,
                self._linked,
                self._cache,
                seconds=8,  # the window waits meanwhile
            )
        finally:
            QApplication.restoreOverrideCursor()

    @property
    def count(self) -> int:
        """How many changes are to be made."""
        return len(self.chosen_steps)

    @property
    def chosen_steps(self) -> list[str]:
        chosen = self._chosen()
        return [s.text for n, s in enumerate(self.plan.steps) if n in chosen and not s.problem]

    @property
    def declined_steps(self) -> list[str]:
        """Changes that would work, but that the user left out."""
        chosen = self._chosen()
        return [t for n, t in enumerate(self._offered) if t and n not in chosen]

    def decisions(self, accepted: bool) -> list[tuple[str, frozenset[str], bool]]:
        """For every change that would work: its action, the objects it touches, and whether it is to be made."""
        chosen = self._chosen() if accepted else set()
        objects: dict[int, set[str]] = {}
        for (number, _), (edit, _step) in self._cache.items():
            if edit:
                objects.setdefault(number, set()).update(edit.board, edit.sheet)
        return [
            (self.changes[n].action, frozenset(objects.get(n, ())), n in chosen)
            for n, text in enumerate(self._offered)
            if text
        ]

    def _chosen(self) -> set[int]:
        rows = range(self.list.count())
        return {i for i in rows if self.list.item(i).checkState() == Qt.CheckState.Checked}

    def _refresh(self) -> None:
        self.plan = self._make(self._chosen())
        self._show()

    def _show(self) -> None:
        result = self.plan
        with QSignalBlocker(self.list):
            for number, step in enumerate(result.steps):
                self.list.item(number).setText(_row_text(step))
        marked = moved_parts(self.state.board, result.after)
        zones = changed_zones(self.state.board, result.after)
        self.before.set_board(self.state.board, marked, zones)
        self.after.set_board(result.after, marked, zones)
        sheet = self.state.sheet.design
        self.sheet_before.set_sheet(sheet, [k for k in result.sheet if k in sheet.objects])
        self.sheet_after.set_sheet(result.sheet_after, [k for k, v in result.sheet.items() if v is not None])
        self.pictures.setTabEnabled(0, bool(result.sheet))
        self.pictures.setTabEnabled(1, bool(result.board))
        self.pictures.setVisible(not result.empty)
        self.effect.setText(describe_effect(result))
        serious = any(i.severity is Severity.ERROR for i in result.new)
        self.effect.setProperty("role", "error" if serious else "")
        self.effect.style().unpolish(self.effect)
        self.effect.style().polish(self.effect)
        self.apply.setEnabled(not result.empty)
        self.apply.setText(f"Apply {plural(self.count, 'change')}" if self.count else "Apply")


def _row_text(step: Step) -> str:
    if step.problem:
        return f"{step.text}\nNot possible: {step.problem}"
    return f"{step.text}\n{step.change.reason}" if step.change.reason else step.text


def describe_effect(result: Plan) -> str:
    """What the rule checks say about a plan."""
    if result.empty:
        return "Nothing would change."
    lines = []
    if result.new:
        lines.append(f"The rule checks would report {plural(len(result.new), 'new problem')}:")
        lines += [f"  • {i.severity.value}: {i.text}" for i in result.new[:5]]
        if len(result.new) > 5:
            lines.append(f"  • and {len(result.new) - 5} more")
    else:
        lines.append("The rule checks find no new problems.")
    if result.solved:
        lines.append(f"{plural(len(result.solved), 'reported problem')} would be solved.")
    before, after = result.missing
    if before != after:
        lines.append(f"Connections still to route: {after} instead of {before}.")
    if result.routed:
        lines.append(f"{plural(result.routed, 'new connection')} routed on the PCB.")
    return "\n".join(lines)
