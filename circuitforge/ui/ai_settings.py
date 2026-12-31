"""Settings of the AI assistant, and the dialog that changes them."""

from __future__ import annotations

import logging
import threading
from collections.abc import Callable
from dataclasses import replace
from datetime import date
from typing import Any

from PySide6.QtCore import QObject, QSettings, Qt, QUrl, Signal
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from ..ai.http import Transport, send
from ..ai.keys import KeyStore
from ..ai.providers import PROVIDERS, AIError, Connection, Message, Trouble, Usage, connect
from ..core import pacing
from .widgets import ChoiceCombo, plural

log = logging.getLogger("circuitforge")

LEAST_DATA, MOST_DATA = 2_000, 400_000


class Job(QObject):
    """Runs one function beside the window, which stays usable meanwhile."""

    done = Signal(object)
    failed = Signal(object)  # AIError
    said = Signal(str)  # what it is doing at the moment

    def __init__(
        self, work: Callable[[], object], parent: QObject | None = None, doing: str = "asking the AI service"
    ) -> None:
        super().__init__(parent)
        self._work, self._doing = work, doing
        self._wanted = True
        self.thread = threading.Thread(target=self._run, name="Background work", daemon=True)

    def start(self) -> None:
        self.thread.start()

    def abandon(self) -> None:
        """Ignore whatever comes. A request that was sent cannot be called back."""
        self._wanted = False
        self.cancel()

    def cancel(self) -> None:
        """Ask a calculation to end. It may still have a result."""
        pacing.cancel(self.thread)

    def _run(self) -> None:
        pacing.finished()  # the number of an earlier thread may be in use again
        try:
            result, signal = self._work(), self.done
        except pacing.Cancelled:
            result, signal = AIError(Trouble.ANSWER, "Stopped."), self.failed
        except AIError as exc:
            result, signal = exc, self.failed
        except Exception as exc:  # shown to the user instead of vanishing with the thread
            # Only the kind: the text of an unforeseen error might hold a header.
            log.error("Unexpected error while %s: %s", self._doing, type(exc).__name__)
            text = f"Something unexpected went wrong while {self._doing} ({type(exc).__name__})."
            result, signal = AIError(Trouble.ANSWER, text), self.failed
        finally:
            pacing.finished()
        try:
            if self._wanted:
                signal.emit(result)
        except RuntimeError:
            pass  # the window was closed meanwhile


class AISettings(QObject):
    """What is remembered between sessions. Keys are kept apart, by the operating system."""

    changed = Signal()

    def __init__(self, settings: QSettings, keys: KeyStore | None = None, transport: Transport = send) -> None:
        super().__init__()
        self._settings = settings
        self._keys = keys
        self.transport = transport

    @property
    def keys(self) -> KeyStore:
        if self._keys is None:  # asking the operating system takes a moment, so not at start-up
            self._keys = KeyStore()
        return self._keys

    def _get(self, name: str, default: Any, kind: type) -> Any:
        try:
            return self._settings.value(f"ai/{name}", default, type=kind)
        except (TypeError, ValueError, SystemError):
            return default

    def _set(self, name: str, value: Any) -> None:
        self._settings.setValue(f"ai/{name}", value)

    @property
    def provider(self) -> str:
        """The chosen provider, or an empty string while the assistant is not connected."""
        found = self._get("provider", "", str)
        return found if found in PROVIDERS else ""

    @property
    def local_only(self) -> bool:
        return self._get("local_only", False, bool)

    def choose(self, provider: str, local_only: bool) -> None:
        self._set("provider", provider)
        self._set("local_only", local_only)
        self.changed.emit()

    def connection(self, provider: str, with_key: bool = True) -> Connection:
        """``with_key`` False saves a look into the credential storage where only the settings matter."""
        timeout = self._get(f"{provider}/timeout", 90, int)
        return Connection(
            provider,
            self._get(f"{provider}/model", "", str),
            self._get(f"{provider}/url", "", str) if PROVIDERS[provider].info.url_editable else "",
            float(min(900, max(5, timeout))),
            self.keys.get(provider) if with_key else "",
        )

    def data_limit(self, provider: str) -> int:
        value = self._get(f"{provider}/data_limit", PROVIDERS[provider].info.data_limit, int)
        return min(MOST_DATA, max(LEAST_DATA, value))

    def store(self, connection: Connection, data_limit: int) -> None:
        """Everything but the key."""
        info = PROVIDERS[connection.provider].info
        self._set(f"{info.id}/model", connection.model)
        self._set(f"{info.id}/url", "" if connection.url.rstrip("/") == info.url else connection.url)
        self._set(f"{info.id}/timeout", int(connection.timeout))
        self._set(f"{info.id}/data_limit", data_limit)

    # -- usage ------------------------------------------------------------

    def count(self, provider: str, usage: Usage) -> None:
        for when in (date.today().isoformat(), "total"):
            old = self.usage(provider, when)
            new = (old[0] + 1, old[1] + (usage.sent or 0), old[2] + (usage.received or 0))
            self._set(f"{provider}/usage/{when}", " ".join(map(str, new)))
        self._forget_old_days(provider)

    def usage(self, provider: str, when: str) -> tuple[int, int, int]:
        """Questions, tokens sent and tokens received, on a day or in ``total``."""
        try:
            a, b, c = (int(n) for n in self._get(f"{provider}/usage/{when}", "0 0 0", str).split())
            return a, b, c
        except ValueError:
            return 0, 0, 0

    def reset_usage(self, provider: str) -> None:
        self._settings.remove(f"ai/{provider}/usage")

    def _forget_old_days(self, provider: str) -> None:
        self._settings.beginGroup(f"ai/{provider}/usage")
        days = [k for k in self._settings.childKeys() if k not in ("total", date.today().isoformat())]
        self._settings.endGroup()
        for day in days:
            self._settings.remove(f"ai/{provider}/usage/{day}")


_TINY = {
    "type": "object",
    "properties": {"ok": {"type": "boolean"}},
    "required": ["ok"],
    "additionalProperties": False,
}


class AISettingsDialog(QDialog):
    def __init__(self, ai: AISettings, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("AI settings")
        self.ai = ai
        self.drafts = {p: ai.connection(p, with_key=False) for p in PROVIDERS}
        self.limits = {p: ai.data_limit(p) for p in PROVIDERS}
        self.new_keys: dict[str, str] = {}  # typed or removed here, stored on OK
        self._job: Job | None = None
        self._shown = ""

        intro = QLabel(
            "The assistant is optional. It uses a service of your choice with your own account, and it never changes "
            "your design without asking.",
            wordWrap=True,
        )
        self.local_only = QCheckBox("Never send design data to other computers")
        self.local_only.setToolTip("Only a model on this computer can be used then")
        self.local_only.setChecked(ai.local_only)
        self.provider = ChoiceCombo({"None": "", **{c.info.name: p for p, c in PROVIDERS.items()}}, ai.provider)
        self.provider.setObjectName("provider")
        self.provider.picked.connect(lambda _v: self._show())

        self.box = QWidget()
        form = QFormLayout(self.box)
        form.setContentsMargins(0, 0, 0, 0)
        self.note = QLabel(wordWrap=True)
        self.note.setProperty("role", "muted")
        self.url = QLineEdit()
        self.url.setObjectName("url")
        self.key = QLineEdit(echoMode=QLineEdit.EchoMode.Password)
        self.key.setObjectName("key")
        self.key.textEdited.connect(self._key_typed)
        self.get_key = QPushButton("Get a key…")
        self.get_key.clicked.connect(self._open_key_page)
        self.remove_key = QPushButton("Remove")
        self.remove_key.setToolTip("Delete the stored key")
        self.remove_key.clicked.connect(self._remove_key)
        self.key_row = QWidget()
        row = QHBoxLayout(self.key_row)
        row.setContentsMargins(0, 0, 0, 0)
        row.addWidget(self.key, 1)
        row.addWidget(self.remove_key)
        row.addWidget(self.get_key)
        self.model = QComboBox(editable=True)
        self.model.setObjectName("model")
        self.model.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.load = QPushButton("Load list")
        self.load.setToolTip("Ask the service which models you can use")
        self.load.clicked.connect(self.load_models)
        models = QHBoxLayout()
        models.addWidget(self.model, 1)
        models.addWidget(self.load)
        self.timeout = QSpinBox(minimum=5, maximum=900, suffix=" s")
        self.timeout.setObjectName("timeout")
        self.limit = QSpinBox(minimum=LEAST_DATA, maximum=MOST_DATA, singleStep=2_000, suffix=" characters")
        self.limit.setObjectName("limit")
        self.limit.setGroupSeparatorShown(True)
        self.limit.setToolTip("Larger designs are shortened to this size, and the assistant is told what is missing")
        self.usage = QLabel(wordWrap=True)
        self.reset = QPushButton("Reset")
        self.reset.clicked.connect(self._reset_usage)
        used = QHBoxLayout()
        used.addWidget(self.usage, 1)
        used.addWidget(self.reset)
        form.addRow(self.note)
        form.addRow("Address", self.url)
        form.addRow("API key", self.key_row)
        form.addRow("Model", models)
        form.addRow("Give up after", self.timeout)
        form.addRow("Design data", self.limit)
        form.addRow("Used so far", used)
        self.form = form
        self.test = QPushButton("Test connection")
        self.test.clicked.connect(self.test_connection)
        self.status = QLabel(wordWrap=True)
        self.status.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        testing = QHBoxLayout()
        testing.addWidget(self.test, 0, Qt.AlignmentFlag.AlignTop)
        testing.addWidget(self.status, 1)
        form.addRow(testing)

        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        top = QFormLayout()
        top.addRow("Service", self.provider)
        layout = QVBoxLayout(self)
        layout.addWidget(intro)
        layout.addLayout(top)
        layout.addWidget(self.box, 1)
        layout.addWidget(self.local_only)
        layout.addWidget(buttons)
        self.resize(560, 470)
        self._show()

    # -- one provider at a time -------------------------------------------

    @property
    def current(self) -> str:
        return str(self.provider.value or "")

    def _show(self) -> None:
        self._keep()
        if self._job:
            self._finish("", False)
        self._shown = provider = self.current
        self.box.setVisible(bool(provider))
        self.status.clear()
        if not provider:
            return
        info, draft = PROVIDERS[provider].info, self.drafts[provider]
        self.note.setText(info.note)
        self.form.setRowVisible(self.url, info.url_editable)
        self.url.setText(draft.address)
        self.form.setRowVisible(self.key_row, info.needs_key)
        self.get_key.setToolTip(info.key_page)
        self.key.setText(self.new_keys.get(provider, ""))
        self._show_key_state()
        self.model.clear()
        self.model.setEditText(draft.model)
        self.timeout.setValue(int(draft.timeout))
        self.limit.setValue(self.limits[provider])
        self._show_usage()

    def _keep(self) -> None:
        """Remember what was typed for the provider that was shown."""
        if not self._shown:
            return
        info = PROVIDERS[self._shown].info
        self.drafts[self._shown] = replace(
            self.drafts[self._shown],
            model=self.model.currentText().strip(),
            url=self.url.text().strip() if info.url_editable else "",
            timeout=float(self.timeout.value()),
        )
        self.limits[self._shown] = self.limit.value()

    def _key(self) -> str:
        return self.new_keys.get(self.current, "") if self.current in self.new_keys else self.ai.keys.get(self.current)

    def _show_key_state(self) -> None:
        stored = bool(self._key())
        self.remove_key.setEnabled(stored)
        if not PROVIDERS[self.current].info.needs_key:
            return
        if not self.ai.keys.lasting:
            text = "Kept until you close the application"
            self.key.setToolTip("This computer offers no credential storage, so the key has to be entered every time")
        else:
            text = "Stored by your operating system" if stored else "Paste your key here"
        self.key.setPlaceholderText(text)

    def _key_typed(self, text: str) -> None:
        if text.strip():
            self.new_keys[self.current] = text.strip()
        else:
            self.new_keys.pop(self.current, None)
        self._show_key_state()

    def _remove_key(self) -> None:
        self.new_keys[self.current] = ""
        self.key.clear()
        self._show_key_state()
        self.key.setPlaceholderText("The key is deleted when you choose OK")

    def _open_key_page(self) -> None:
        QDesktopServices.openUrl(QUrl(PROVIDERS[self.current].info.key_page))

    def _show_usage(self) -> None:
        def said(numbers: tuple[int, int, int]) -> str:
            return f"{plural(numbers[0], 'request')}, {numbers[1] + numbers[2]:,} tokens"

        today = self.ai.usage(self.current, date.today().isoformat())
        total = self.ai.usage(self.current, "total")
        self.usage.setText(f"Today {said(today)}. In all {said(total)}.")
        self.usage.setToolTip("Counted by this application. The service's own page shows what it charges.")
        self.reset.setEnabled(total[0] > 0)

    def _reset_usage(self) -> None:
        self.ai.reset_usage(self.current)
        self._show_usage()

    # -- asking the service -----------------------------------------------

    def _connection(self) -> Connection:
        self._keep()
        return replace(self.drafts[self.current], key=self._key())

    def _start(self, work: Callable[[], object], done: Callable[[Any], None], text: str) -> None:
        self._say(text, None)
        self.load.setEnabled(False)
        self.test.setEnabled(False)
        self._job = job = Job(work, self)
        job.done.connect(done)
        job.failed.connect(lambda error: self._finish(str(error), False))
        job.start()

    def _finish(self, text: str, good: bool) -> None:
        if self._job:
            self._job.abandon()
            self._job = None
        self.load.setEnabled(True)
        self.test.setEnabled(True)
        self._say(text, good)

    def _say(self, text: str, good: bool | None) -> None:
        self.status.setProperty("role", "error" if good is False else "")
        self.status.style().unpolish(self.status)
        self.status.style().polish(self.status)
        self.status.setText(text)

    def load_models(self) -> None:
        provider = connect(self._connection(), self.ai.transport)

        def done(names: list[str]) -> None:
            text = self.model.currentText()
            self.model.clear()
            self.model.addItems(names)
            self.model.setCurrentIndex(-1)
            self.model.setEditText(text)
            self._finish(f"{plural(len(names), 'model')} to choose from." if names else "No model was found.", True)
            if names and not text:
                self.model.showPopup()

        self._start(provider.models, done, "Asking for the list of models…")

    def test_connection(self) -> None:
        connection = self._connection()
        if not connection.model:
            self._say("Choose a model first. “Load list” shows what you can use.", False)
            return
        provider = connect(connection, self.ai.transport)
        question = [
            Message("system", "Answer only with JSON."),
            Message("user", 'This is a connection test. Answer with {"ok": true}.'),
        ]

        def done(reply: Any) -> None:
            self.ai.count(connection.provider, reply.usage)
            self._show_usage()
            self._finish(f"{connection.model} answered. No design data was sent for this test.", True)

        self._start(lambda: provider.complete(question, _TINY), done, "Waiting for an answer…")

    # -- closing ----------------------------------------------------------

    def accept(self) -> None:
        self._keep()
        provider, local_only = self.current, self.local_only.isChecked()
        if provider and local_only and not self.drafts[provider].local:
            self._say(
                "This service is on another computer. Choose Ollama, or allow sending design data.",
                False,
            )
            return
        for name, connection in self.drafts.items():
            self.ai.store(connection, self.limits[name])
        lasting = all([self.ai.keys.set(name, key) for name, key in self.new_keys.items()])
        self.lasting = lasting
        self.ai.choose(provider, local_only)
        super().accept()

    def done(self, result: int) -> None:
        if self._job:
            self._job.abandon()
            self._job = None
        super().done(result)
