"""The Messages panel, shared by the electrical and the design rules check."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from enum import Enum

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QFontMetrics
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMenu,
    QPushButton,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from ..core.checks import CheckResult, Issue, Rule, Severity
from .theme import Palette
from .widgets import Shrinkable


@dataclass(slots=True)
class _Row:
    key: str
    issue: Issue | None  # None for an accepted violation that no longer occurs
    accepted: bool


class Mark(Enum):
    """How far the search for repairs is with an issue."""

    WAITING = "Waiting"
    WORKING = "Working on it…"
    FOUND = "Repair found"
    LEFT = "Not repaired"
    SKIPPED = "Not tried"
    CORRECTED = "Corrected"


@dataclass(slots=True)
class Marks:
    """What the Messages panel shows about a search for repairs."""

    of: dict[str, Mark] = field(default_factory=dict)  # key of an issue -> how far it is
    why: Mapping[str, str] = field(default_factory=dict)  # key -> why there is no repair
    corrected: list[Issue] = field(default_factory=list)  # no longer reported, but still listed for now


class IssuePanel(QWidget):
    """Lists violations. What to list, and in which columns, is up to the subclass."""

    showRequested = Signal(object)  # Issue
    acceptRequested = Signal(object)  # Issue
    restoreRequested = Signal(str)  # key of an accepted violation
    rulesRequested = Signal()
    explainRequested = Signal(object)  # Issue
    fixRequested = Signal(object)  # Issue
    fixAllRequested = Signal()

    #: Headers after Type, Message and Rule.
    extra_columns: tuple[str, ...] = ()

    def __init__(self, palette: Palette, rules: Mapping[str, Rule]) -> None:
        super().__init__()
        self.palette_ = palette
        self.rules = rules
        self.events: list[str] = []  # recent application errors
        self._rows: list[_Row | None] = []
        self.marks: Marks | None = None
        self.repairing = False  # one search at a time
        self.tree = QTreeWidget()
        self.tree.setHeaderLabels(["Type", "Message", "Rule", *self.extra_columns, "Repair"])
        self._mark_column = self.tree.columnCount() - 1
        self.tree.setRootIsDecorated(False)
        self.tree.setUniformRowHeights(True)
        header = self.tree.header()
        header.setStretchLastSection(False)
        for column in range(self.tree.columnCount()):
            mode = QHeaderView.ResizeMode.Stretch if column == 1 else QHeaderView.ResizeMode.ResizeToContents
            header.setSectionResizeMode(column, mode)
        header.moveSection(self._mark_column, 1)
        header.setSectionResizeMode(self._mark_column, QHeaderView.ResizeMode.Interactive)
        bold = QFont(self.tree.font())
        bold.setBold(True)
        width = max(QFontMetrics(bold).horizontalAdvance(m.value) for m in Mark)
        self.tree.setColumnWidth(self._mark_column, width + 24)
        self.tree.setColumnHidden(self._mark_column, True)
        self.tree.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.advice = QLabel(wordWrap=True)
        self.advice.setProperty("role", "muted")
        self.advice.setContentsMargins(8, 2, 8, 4)
        self.advice.hide()
        self.accept_button = QPushButton("Accept…")
        self.accept_button.setToolTip("Keep this violation and note the reason")
        self.restore_button = QPushButton("Stop accepting")
        self.restore_button.setToolTip("Report this violation again")
        self.rules_button = QPushButton("Rules…")
        self.rules_button.setToolTip("Choose how serious each rule is")
        self.explain_button = QPushButton("Explain")
        self.explain_button.setToolTip("Explain this problem in the Assistant panel")
        self.explain_button.clicked.connect(self._explain)
        self.fix_button = QPushButton("Fix…")
        self.fix_button.setToolTip("Look for a repair of this problem and show it before anything changes")
        self.fix_button.clicked.connect(self._fix)
        self.fix_all_button = QPushButton("Fix all…")
        self.fix_all_button.setToolTip(
            "Look for repairs of all errors and warnings and show them before anything changes"
        )
        self.fix_all_button.clicked.connect(self.fixAllRequested)
        buttons = QWidget()
        self.column = QVBoxLayout(buttons)
        self.column.setContentsMargins(0, 0, 0, 0)
        for button in (
            self.fix_button,
            self.fix_all_button,
            self.explain_button,
            self.accept_button,
            self.restore_button,
            self.rules_button,
        ):
            self.column.addWidget(button)
        self.column.addStretch()
        left = QVBoxLayout()
        left.setSpacing(0)
        left.addWidget(self.tree, 1)
        left.addWidget(self.advice)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 8, 0)
        layout.addLayout(left, 1)
        layout.addWidget(Shrinkable(buttons, 64))
        self.tree.itemClicked.connect(self._activated)
        self.tree.itemActivated.connect(self._activated)
        self.tree.currentItemChanged.connect(lambda *_: self._sync())
        self.tree.customContextMenuRequested.connect(self._menu)
        self.accept_button.clicked.connect(self._accept)
        self.restore_button.clicked.connect(self._restore)
        self.rules_button.clicked.connect(self.rulesRequested)

    # -- for subclasses ---------------------------------------------------

    def result(self) -> CheckResult:
        raise NotImplementedError

    def accepted_keys(self) -> Collection[str]:
        raise NotImplementedError

    def empty_text(self) -> str:
        raise NotImplementedError

    def notes(self) -> list[str]:
        """Remarks shown above the violations."""
        return []

    def extra(self, _issue: Issue) -> tuple[str, ...]:
        return ()

    # -- the search for repairs -------------------------------------------

    def set_marks(self, marks: Marks | None) -> None:
        """Show how far the search for repairs is with every issue."""
        old, self.marks = self.marks, marks
        listed = (old.corrected if old else []), (marks.corrected if marks else [])
        if listed[0] != listed[1]:
            self.rebuild()
            return
        self._show_marks(old)

    def set_repairing(self, on: bool) -> None:
        self.repairing = on
        self._sync()

    def _show_marks(self, old: Marks | None = None) -> None:
        self.tree.setColumnHidden(self._mark_column, self.marks is None)
        # Told about single cells, the view would measure its columns again for every one of them.
        with QSignalBlocker(self.tree.model()):
            first = self._mark_rows(old)
        self.tree.viewport().update()
        if first and not self.tree.underMouse():  # do not pull the list away from under the pointer
            self.tree.scrollToItem(first)
        self._advise()

    def _mark_rows(self, old: Marks | None) -> QTreeWidgetItem | None:
        """Returns the first one that is worked on."""
        first: QTreeWidgetItem | None = None
        for index, row in enumerate(self._rows):
            mark = self.marks.of.get(row.key) if row and self.marks else None
            item = self.tree.topLevelItem(index)
            if row is None or item is None:
                continue
            if mark is Mark.WORKING and first is None:
                first = item
            if old and mark is old.of.get(row.key) and item.text(self._mark_column) == (mark.value if mark else ""):
                continue
            self._mark(item, row.key, mark)
        return first

    def _mark(self, item: QTreeWidgetItem, key: str, mark: Mark | None) -> None:
        theme, column = self.palette_.theme, self._mark_column
        colors = {
            Mark.WORKING: theme.accent,
            Mark.FOUND: theme.success,
            Mark.CORRECTED: theme.success,
            Mark.LEFT: theme.warning,
        }
        item.setText(column, mark.value if mark else "")
        item.setToolTip(column, self.marks.why.get(key, "") if self.marks and mark is Mark.LEFT else "")
        item.setForeground(column, QBrush(QColor(colors.get(mark, theme.muted) if mark else theme.muted)))
        font = item.font(column)
        font.setBold(mark is Mark.WORKING)
        for each in (1, column):
            item.setFont(each, font)

    # -- contents ---------------------------------------------------------

    def log_error(self, text: str) -> None:
        self.events = [text, *self.events][:20]
        self.rebuild()

    def rebuild(self) -> None:
        theme, result = self.palette_.theme, self.result()
        colors = {Severity.ERROR: theme.error, Severity.WARNING: theme.warning, Severity.INFO: theme.muted}
        current = self.current()
        self._rows = []
        items: list[QTreeWidgetItem] = []
        chosen: QTreeWidgetItem | None = None
        muted = QBrush(QColor(theme.muted))

        def add(texts: list[str], color: str, row: _Row | None) -> None:
            nonlocal chosen
            item = QTreeWidgetItem(texts)
            item.setForeground(0, QBrush(QColor(color)))
            item.setForeground(2, muted)
            item.setToolTip(1, texts[1])
            self._rows.append(row)
            items.append(item)
            if row and current and row.key == current.key:
                chosen = item

        for text in self.events:
            add(["Error", text, "Application"], theme.error, None)
        for text in self.notes():
            add(["Note", text, ""], theme.warning, None)
        for issue in result.issues:
            texts = [issue.severity.value, issue.text, self.rules[issue.code].title, *self.extra(issue)]
            add(texts, colors[issue.severity], _Row(issue.key, issue, issue.key in self.accepted_keys()))
        reported = {i.key for i in result.issues}
        for issue in self.marks.corrected if self.marks else []:
            if issue.code in self.rules and issue.key not in reported:
                add(["", issue.text, self.rules[issue.code].title], theme.muted, _Row(issue.key, None, False))
                items[-1].setForeground(1, muted)
        for issue, entry in result.excluded:
            texts = ["Accepted", f"{issue.text}. Reason: {entry.reason}", self.rules[issue.code].title]
            add([*texts, *self.extra(issue)], theme.muted, _Row(issue.key, issue, True))
        for entry in result.unused:
            text = f"No longer occurs: {entry.text}. Reason given: {entry.reason}"
            add(["Accepted", text, ""], theme.muted, _Row(entry.key, None, True))
        if not items:
            add(["", self.empty_text(), ""], theme.muted, None)
        with QSignalBlocker(self.tree):
            self.tree.clear()
            self.tree.addTopLevelItems(items)
            if chosen:
                self.tree.setCurrentItem(chosen)
        self._show_marks()
        self._sync()

    def current(self) -> _Row | None:
        return self._row(self.tree.currentItem())

    def _row(self, item: QTreeWidgetItem | None) -> _Row | None:
        index = self.tree.indexOfTopLevelItem(item) if item else -1
        return self._rows[index] if 0 <= index < len(self._rows) else None

    def _sync(self) -> None:
        now = self.current()
        # Something accepted that became worse can be accepted again as it is now.
        self.accept_button.setEnabled(bool(now and now.issue and self._reported(now)))
        self.restore_button.setEnabled(bool(now and now.accepted))
        self.explain_button.setEnabled(bool(now and now.issue))
        free = not self.repairing
        self.fix_button.setEnabled(bool(free and now and now.issue and self._reported(now)))
        self.fix_all_button.setEnabled(free and any(i.severity is not Severity.INFO for i in self.result().issues))
        self._advise()

    def _advise(self) -> None:
        now = self.current()
        advice = self.rules[now.issue.code].explanation if now and now.issue else ""
        if now and self.marks and self.marks.of.get(now.key) is Mark.LEFT and (why := self.marks.why.get(now.key)):
            advice = f"{why} {advice}"
        self.advice.setText(advice)
        self.advice.setVisible(bool(advice))

    def _reported(self, row: _Row) -> bool:
        return any(i.key == row.key for i in self.result().issues)

    def _activated(self, item: QTreeWidgetItem) -> None:
        row = self._row(item)
        if row and row.issue:
            self.showRequested.emit(row.issue)

    def _accept(self) -> None:
        now = self.current()
        if now and now.issue:
            self.acceptRequested.emit(now.issue)

    def _explain(self) -> None:
        if (now := self.current()) and now.issue:
            self.explainRequested.emit(now.issue)

    def _fix(self) -> None:
        if (now := self.current()) and now.issue:
            self.fixRequested.emit(now.issue)

    def _restore(self) -> None:
        if now := self.current():
            self.restoreRequested.emit(now.key)

    def _menu(self, at) -> None:
        menu = QMenu(self)
        for button in (self.fix_button, self.explain_button, self.accept_button, self.restore_button):
            if button.isEnabled():
                menu.addAction(button.text(), button.click)
        menu.addAction("Rules…", self.rulesRequested)
        menu.addSeparator()
        menu.addAction("Copy all messages", self._copy)
        if self.events:
            menu.addAction("Clear application errors", lambda: (self.events.clear(), self.rebuild()))
        menu.exec(self.tree.viewport().mapToGlobal(at))
        menu.deleteLater()

    def _copy(self) -> None:
        rows = [self.tree.topLevelItem(i) for i in range(self.tree.topLevelItemCount())]
        columns = [c for c in range(self.tree.columnCount()) if not self.tree.isColumnHidden(c)]
        QApplication.clipboard().setText("\n".join("\t".join(r.text(c) for c in columns) for r in rows if r))
