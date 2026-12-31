"""Earlier conversations: kept as files on this computer, listed, and opened again."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Sequence
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

from PySide6.QtCore import QLocale, Qt
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from ..ai.prompts import Exchange
from .chat import Answer, Author, Block, Row, Said, Steps, Told

log = logging.getLogger("circuitforge")
MOST_CHATS = 100
VERSION = 1
KEY = Qt.ItemDataRole.UserRole
_LINK = re.compile(r'<a href="(cf:[^"]*)">(.*?)</a>', re.S)
_LASTING = ("cf:notes", "cf:settings")


@dataclass(slots=True)
class Chat:
    """A conversation with what is needed to go on with it."""

    project: str
    id: str = field(default_factory=lambda: uuid4().hex)
    when: str = ""
    blocks: list[Block] = field(default_factory=list)
    history: list[Exchange] = field(default_factory=list)

    @property
    def title(self) -> str:
        first = next((b.text for b in self.blocks if isinstance(b, Said)), "")
        words = " ".join(first.split())
        return words if len(words) <= 90 else f"{words[:89]}…"


class ChatStore:
    """One file for each conversation. The oldest go when there are too many."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder

    def _files(self) -> list[Path]:
        return list(self.folder.glob("*.json")) if self.folder.is_dir() else []

    def save(self, chat: Chat) -> None:
        if not chat.title:
            return
        chat.when = datetime.now().isoformat(timespec="microseconds")
        data = {
            "version": VERSION,
            "project": chat.project,
            "when": chat.when,
            "blocks": [_packed(b) for b in chat.blocks],
            "history": [[e.question, e.answer] for e in chat.history],
        }
        try:
            self.folder.mkdir(parents=True, exist_ok=True)
            half = self.folder / f"{chat.id}.part"
            half.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
            half.replace(self.folder / f"{chat.id}.json")
            for old in sorted(self._files(), key=lambda f: f.stat().st_mtime)[:-MOST_CHATS]:
                old.unlink(missing_ok=True)
        except OSError as exc:  # a chat is not worth a message in the way of the work
            log.warning("The conversation could not be kept: %s", type(exc).__name__)

    def load(self) -> list[Chat]:
        """All that can be read, the newest first."""
        found = []
        for file in self._files():
            try:
                found.append(_chat(file.stem, json.loads(file.read_text(encoding="utf-8"))))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                log.warning("An earlier conversation could not be read")
        return sorted((c for c in found if c.title), key=lambda c: c.when, reverse=True)

    def delete(self, ids: Sequence[str]) -> None:
        for file in self._files():
            if file.stem in ids:
                file.unlink(missing_ok=True)

    def delete_all(self) -> None:
        for file in self._files():
            file.unlink(missing_ok=True)


def _without_links(html: str) -> str:
    """Links to parts and proposals only mean something while the design is as it was."""

    def plain(link: re.Match) -> str:
        if link[1] in _LASTING:
            return link[0]
        return link[2] if link[1].startswith("cf:show:") else ""

    return _LINK.sub(plain, html)


def _packed(block: Block) -> dict[str, Any]:
    if isinstance(block, Answer):
        return {
            "kind": "answer",
            "html": _without_links(block.html),
            "author": asdict(block.author),
            "used": block.used,
            "liked": block.liked,
            "exchange": block.exchange,
        }
    if isinstance(block, Told):
        return {"kind": "told", "html": _without_links(block.html), "tone": block.tone}
    if isinstance(block, Steps):
        return {"kind": "steps", "rows": [asdict(r) for r in block.rows], "plan": block.plan}
    return {"kind": "said", "text": block.text, "more": block.more}


def _unpacked(data: dict[str, Any]) -> Block:
    match data["kind"]:
        case "answer":
            exchange = data["exchange"]
            return Answer(
                str(data["html"]),
                Author(**data["author"]),
                tuple(map(str, data["used"])),
                liked=data["liked"],
                exchange=(str(exchange[0]), str(exchange[1])) if exchange else None,
            )
        case "told":
            tone = data["tone"]
            return Told(str(data["html"]), tone if tone in ("muted", "text", "error") else "text")
        case "steps":
            rows = tuple(Row(**{**r, "lines": tuple(map(str, r["lines"]))}) for r in data["rows"])
            return Steps(rows, tuple((str(mark), str(text)) for mark, text in data["plan"]))
        case "said":
            return Said(str(data["text"]), str(data["more"]))
    raise ValueError("unknown part of a conversation")


def _chat(name: str, data: dict[str, Any]) -> Chat:
    if data["version"] != VERSION:
        raise ValueError("another version")
    history = [Exchange(str(q), str(a)) for q, a in data["history"]]
    return Chat(str(data["project"]), name, str(data["when"]), [_unpacked(b) for b in data["blocks"]], history)


class ChatsDialog(QDialog):
    def __init__(self, store: ChatStore, keeping: bool, current: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.store, self.chosen = store, None
        self.setWindowTitle("Earlier chats")
        self.resize(520, 480)
        self.find = QLineEdit()
        self.find.setPlaceholderText("Search")
        self.find.setClearButtonEnabled(True)
        self.find.textChanged.connect(self._filter)
        self.list = QListWidget()
        self.list.setWordWrap(True)
        self.list.setSelectionMode(QListWidget.SelectionMode.ExtendedSelection)
        self.list.itemActivated.connect(lambda _item: self._open())
        self.list.itemSelectionChanged.connect(self._changed)
        self.chats = {c.id: c for c in store.load() if c.id != current}
        for chat in self.chats.values():
            item = QListWidgetItem(f"{chat.title}\n{chat.project}, {_when(chat.when)}")
            item.setData(KEY, chat.id)
            self.list.addItem(item)
        self.empty = QLabel("There are no earlier chats yet.")
        self.empty.setProperty("role", "muted")
        self.keep = QCheckBox("Keep chats on this computer")
        self.keep.setToolTip("Without this, a chat is gone when you start a new one or close the program")
        self.keep.setChecked(keeping)
        hint = QLabel(
            "Chats are stored on this computer only. When you go on with one, its last questions and answers go along "
            "with your next question to the AI service.",
            wordWrap=True,
        )
        hint.setProperty("role", "muted")
        self.delete = QPushButton("Delete")
        self.delete.clicked.connect(self._delete)
        close = QPushButton("Close")
        close.clicked.connect(self.reject)
        self.open_button = QPushButton("Open")
        self.open_button.setDefault(True)
        self.open_button.clicked.connect(self._open)
        row = QHBoxLayout()
        row.addWidget(self.delete)
        row.addStretch(1)
        row.addWidget(close)
        row.addWidget(self.open_button)
        column = QVBoxLayout(self)
        column.addWidget(self.find)
        column.addWidget(self.list, 1)
        column.addWidget(self.empty)
        column.addWidget(self.keep)
        column.addWidget(hint)
        column.addLayout(row)
        if self.list.count():
            self.list.setCurrentRow(0)
        self._changed()

    def _changed(self) -> None:
        count = len(self.list.selectedItems())
        self.open_button.setEnabled(count == 1)
        self.delete.setEnabled(count > 0)
        self.empty.setVisible(not self.chats)

    def _filter(self, text: str) -> None:
        words = text.casefold().split()
        for number in range(self.list.count()):
            item = self.list.item(number)
            chat = self.chats[item.data(KEY)]
            said = " ".join([item.text(), *(f"{e.question} {e.answer}" for e in chat.history)]).casefold()
            item.setHidden(not all(w in said for w in words))
            if item.isHidden():
                item.setSelected(False)

    def _delete(self) -> None:
        ids = [i.data(KEY) for i in self.list.selectedItems()]
        self.store.delete(ids)
        for item in self.list.selectedItems():
            self.chats.pop(item.data(KEY), None)
            self.list.takeItem(self.list.row(item))
        self._changed()

    def _open(self) -> None:
        if len(items := self.list.selectedItems()) == 1:
            self.chosen = self.chats[items[0].data(KEY)]
            self.accept()


def _when(text: str) -> str:
    try:
        return QLocale().toString(datetime.fromisoformat(text), QLocale.FormatType.ShortFormat)
    except (ValueError, TypeError):
        return text
