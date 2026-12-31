"""Settings of the AI assistant, and work beside the window."""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Callable, Sequence
from dataclasses import replace
from datetime import date
from typing import Any

from PySide6.QtCore import QObject, QSettings, Signal

from ..ai.answers import LONGEST_NOTE
from ..ai.experience import Experience, load
from ..ai.http import Transport, send
from ..ai.keys import KeyStore
from ..ai.limits import Records
from ..ai.prompts import LEARNED
from ..ai.providers import (
    PROVIDERS,
    QUICK,
    SEEING,
    STRONG,
    AIError,
    Connection,
    Trouble,
    Usage,
    automatic_model,
    seeing_model,
)
from ..ai.router import DEFAULT_ROUTES, Candidate, Kind, Step, parse_route
from ..core import pacing

log = logging.getLogger("circuitforge")

LEAST_DATA, MOST_DATA = 2_000, 400_000
MOST_NOTES = 40
MODEL_NAMES = {STRONG: "model", QUICK: "model_quick", SEEING: "model_seeing"}  # in the settings file


class Job(QObject):
    """Runs one function beside the window, which stays usable meanwhile."""

    done = Signal(object)
    failed = Signal(object)  # AIError
    said = Signal(str)  # what it is doing at the moment
    news = Signal(object)  # a part of the result, for work in several steps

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
        self._experience: Experience | None = None
        self.transport = transport
        self.records = Records()
        self.records.load(self._get("records", "", str))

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

    # -- what the user wants to be remembered -----------------------------

    @property
    def notes(self) -> list[str]:
        """Rules in the user's words that go along with every question."""
        try:
            found = json.loads(self._get("notes", "[]", str))
        except ValueError:
            return []
        return [n for n in found if isinstance(n, str)] if isinstance(found, list) else []

    def set_notes(self, notes: Sequence[str]) -> None:
        short = (" ".join(n.split())[:LONGEST_NOTE] for n in notes)
        self._set("notes", json.dumps(list(dict.fromkeys(n for n in short if n))[:MOST_NOTES], ensure_ascii=False))

    # -- what the program learns from the user's decisions ------------------

    @property
    def learning(self) -> bool:
        return self._get("learning", True, bool)

    def set_learning(self, on: bool) -> None:
        self._set("learning", on)

    @property
    def experience(self) -> Experience:
        if self._experience is None:
            self._experience = load(self._get("learned", "", str))
        return self._experience

    def save_experience(self) -> None:
        self._set("learned", self.experience.dump())

    def forget_experience(self) -> None:
        self._experience = Experience()
        self.save_experience()

    def guidance(self, drafting: bool = False) -> list[str]:
        """Everything that goes along with a question: the user's own rules, then what was learned."""
        notes = self.notes
        if not self.learning:
            return notes
        known = {n.casefold() for n in notes}
        learned = self.experience.told(drafting)
        return notes + [LEARNED + t for t in learned if t.casefold() not in known]

    # -- services ---------------------------------------------------------

    def enabled(self, provider: str) -> bool:
        # Up to version 2.4 there was one chosen provider. Only that one stays switched on.
        return self._get(f"{provider}/on", provider == self._get("provider", "", str), bool)

    def switch(self, provider: str, on: bool) -> None:
        self._set(f"{provider}/on", on)

    @property
    def connected(self) -> bool:
        return any(self.enabled(p) for p in PROVIDERS)

    @property
    def local_only(self) -> bool:
        return self._get("local_only", False, bool)

    def set_local_only(self, on: bool) -> None:
        self._set("local_only", on)

    def paid(self, provider: str) -> bool:
        return self._get(f"{provider}/paid", False, bool)

    def trains(self, provider: str) -> bool:
        """Whether the terms allow the service to learn from what is sent."""
        info = PROVIDERS[provider].info
        return info.trains_paid if self.paid(provider) else info.trains

    def offered(self, provider: str) -> list[str]:
        """The models that the service listed when it was asked last."""
        return self._get(f"{provider}/offered", "", str).split()

    def set_offered(self, provider: str, models: list[str]) -> None:
        self._set(f"{provider}/offered", " ".join(models))

    def chosen_model(self, provider: str, grade: str) -> str:
        """Empty while the choice is left to the application."""
        return self._get(f"{provider}/{MODEL_NAMES[grade]}", "", str)

    def connection(self, provider: str, grade: str = STRONG, with_key: bool = True) -> Connection:
        """``with_key`` False saves a look into the credential storage where only the settings matter."""
        info = PROVIDERS[provider].info
        model = self.chosen_model(provider, grade)
        if not model and grade == SEEING:
            model = seeing_model(info, self.connection(provider, STRONG, False).model, self.offered(provider))
        elif not model:
            model = automatic_model(info, grade, self.offered(provider))
        timeout = self._get(f"{provider}/timeout", 90, int)
        return Connection(
            provider,
            model,
            self._get(f"{provider}/url", "", str) if info.url_editable else "",
            self._get(f"{provider}/account", "", str) if info.account_label else "",
            float(min(900, max(5, timeout))),
            self.keys.get(provider) if with_key else "",
        )

    def data_limit(self, provider: str) -> int:
        value = self._get(f"{provider}/data_limit", PROVIDERS[provider].info.data_limit, int)
        return min(MOST_DATA, max(LEAST_DATA, value))

    def own_limit(self, provider: str) -> int:
        """Requests a day that the user entered, 0 when not known."""
        return max(0, self._get(f"{provider}/day_limit", 0, int))

    def store(
        self, connection: Connection, quick: str, data_limit: int, own_limit: int, paid: bool, seeing: str = ""
    ) -> None:
        """Everything but the key. Empty models leave the choice to the application."""
        info = PROVIDERS[connection.provider].info
        self._set(f"{info.id}/{MODEL_NAMES[STRONG]}", connection.model)
        self._set(f"{info.id}/{MODEL_NAMES[QUICK]}", quick)
        self._set(f"{info.id}/{MODEL_NAMES[SEEING]}", seeing)
        self._set(f"{info.id}/url", "" if connection.url.rstrip("/") == info.url else connection.url)
        self._set(f"{info.id}/account", connection.account)
        self._set(f"{info.id}/timeout", int(connection.timeout))
        self._set(f"{info.id}/data_limit", data_limit)
        self._set(f"{info.id}/day_limit", own_limit)
        self._set(f"{info.id}/paid", paid)

    # -- which one is asked -----------------------------------------------

    def route(self, kind: Kind) -> list[Step]:
        if not self._settings.contains(f"ai/route/{kind.value}"):
            return list(DEFAULT_ROUTES[kind])
        return parse_route(self._get(f"route/{kind.value}", "", str))

    def set_route(self, kind: Kind, steps: Sequence[Step]) -> None:
        if tuple(steps) == DEFAULT_ROUTES[kind]:  # so that a better order of a later version is taken over
            self._settings.remove(f"ai/route/{kind.value}")
        else:
            self._set(f"route/{kind.value}", " ".join(map(str, steps)))

    @property
    def healthiest(self) -> bool:
        return self._get("healthiest", False, bool)

    def set_healthiest(self, on: bool) -> None:
        self._set("healthiest", on)

    def candidates(self, kind: Kind, with_key: bool = True) -> list[Candidate]:
        """The switched-on models for a kind of question, in the user's order."""
        keys: dict[str, str] = {}
        ready: list[Candidate] = []
        unfinished: list[Candidate] = []
        seen = set()
        for step in self.route(kind):
            if not self.enabled(step.provider):
                continue
            link = self.connection(step.provider, step.grade, with_key=False)
            if (self.local_only and not link.local) or (step.provider, link.model) in seen:
                continue
            seen.add((step.provider, link.model))
            if with_key and step.provider not in keys:
                keys[step.provider] = self.keys.get(step.provider)
            link = replace(link, key=keys.get(step.provider, ""))
            info = PROVIDERS[step.provider].info
            found = Candidate(link, step.grade, self.data_limit(step.provider), self.own_limit(step.provider))
            lacks_key = with_key and info.needs_key and not link.key and not link.url
            lacks_account = bool(info.account_label) and not link.account
            (unfinished if lacks_key or lacks_account or not link.model else ready).append(found)
        return ready or unfinished[:1]  # one of these says what is missing

    def readers(self, pictures: bool, with_key: bool = True) -> list[Candidate]:
        """The models for documents. With pictures only those that can see, otherwise the best for text."""
        found = self.candidates(Kind.READ, with_key)
        if pictures:
            return [c for c in found if c.model == self.connection(c.provider, SEEING, False).model]
        return [c for c in found if c.grade != SEEING] or found

    def save_records(self) -> None:
        self._set("records", self.records.dump())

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
