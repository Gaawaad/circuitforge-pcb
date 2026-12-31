"""Chooses which AI service answers, and moves on to the next one when a service cannot.

Every kind of question has an ordered list of steps. A step names a service and a
grade of model. Only services that the caller hands over are ever asked, so the
user's switches and permissions are settled before anything here runs.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, TypeVar

from .context import Context
from .http import HttpRequest, HttpResponse, Transport, send
from .limits import Gauge, Records, Working
from .prompts import LONGEST_WAIT, Exchange, Result, Review, Task, converse
from .providers import (
    NEURONS,
    PROVIDERS,
    QUICK,
    SEEING,
    STRONG,
    AIError,
    Connection,
    Provider,
    Trouble,
    Usage,
    connect,
    duration,
)

T = TypeVar("T")


class Kind(StrEnum):
    """Questions that share a list."""

    CHAT = "chat"
    EXPLAIN = "explain"
    REVIEW = "review"
    FIX = "fix"
    TASK = "task"
    READ = "read"


KINDS = {
    Kind.CHAT: ("Questions", "What you type in the assistant"),
    Kind.EXPLAIN: ("Explain a problem", "Short answers about one reported problem"),
    Kind.REVIEW: ("Reviews", "Whole schematics and boards, so room for much data comes first"),
    Kind.FIX: ("Fixes", "Proposals for problems that the program cannot repair by itself"),
    Kind.TASK: ("Tasks in steps", "Work in several steps. Each step is one request, so room for many of them helps"),
    Kind.READ: (
        "Documents and pictures",
        "Circuits from datasheets, pictures and notes. Pictures only go to models that can see them",
    ),
}
KIND_OF = {
    Task.CHAT: Kind.CHAT,
    Task.EXPLAIN: Kind.EXPLAIN,
    Task.SCHEMATIC: Kind.REVIEW,
    Task.LAYOUT: Kind.REVIEW,
    Task.FIX: Kind.FIX,
}
GRADES = {STRONG: "Best", QUICK: "Fast", SEEING: "Pictures"}


@dataclass(frozen=True, slots=True)
class Step:
    provider: str
    grade: str = STRONG

    def __str__(self) -> str:
        return f"{self.provider}:{self.grade}"


def parse_route(text: str) -> list[Step]:
    """Reads "groq:strong groq:quick", and leaves out what is not known."""
    found: list[Step] = []
    for word in text.split():
        provider, _, grade = word.partition(":")
        step = Step(provider, grade)
        if provider in PROVIDERS and grade in GRADES and step not in found:
            found.append(step)
    return found


def _steps(text: str) -> tuple[Step, ...]:
    return tuple(parse_route(text))


#: Services whose terms rule out training come before the others of the same strength.
DEFAULT_ROUTES: dict[Kind, tuple[Step, ...]] = {
    Kind.CHAT: _steps(
        "groq:strong zai:strong cloudflare:strong gemini:strong mistral:strong nvidia:strong groq:quick gemini:quick "
        "mistral:quick openrouter:strong ollama:strong"
    ),
    Kind.EXPLAIN: _steps(
        "ollama:quick groq:quick zai:quick cloudflare:quick groq:strong gemini:quick mistral:quick nvidia:quick "
        "openrouter:quick"
    ),
    Kind.REVIEW: _steps(
        "zai:strong cloudflare:strong gemini:strong mistral:strong nvidia:strong groq:strong gemini:quick "
        "openrouter:strong ollama:strong"
    ),
    Kind.FIX: _steps(
        "groq:strong zai:strong cloudflare:strong gemini:strong mistral:strong nvidia:strong gemini:quick "
        "openrouter:strong ollama:strong"
    ),
    Kind.TASK: _steps(
        "groq:strong zai:strong cloudflare:strong gemini:strong mistral:strong nvidia:strong gemini:quick "
        "mistral:quick openrouter:strong ollama:strong"
    ),
    Kind.READ: _steps(
        "groq:strong groq:seeing zai:strong zai:seeing cloudflare:strong cloudflare:seeing gemini:seeing "
        "mistral:seeing nvidia:strong nvidia:seeing openrouter:seeing ollama:strong ollama:seeing"
    ),
}


@dataclass(frozen=True, slots=True)
class Candidate:
    """A model that may be asked, with what the user has set for it."""

    connection: Connection
    grade: str = STRONG
    data_limit: int = 40_000
    own_limit: int = 0  # requests a day that the user entered, 0 when not known

    @property
    def provider(self) -> str:
        return self.connection.provider

    @property
    def model(self) -> str:
        return self.connection.model

    @property
    def name(self) -> str:
        return PROVIDERS[self.provider].info.name

    def gauges(self, records: Records) -> list[Gauge]:
        info = PROVIDERS[self.provider].info
        units = info.daily_units if self.model in NEURONS else None
        return records.gauges(self.provider, self.model, info.day_zone, self.own_limit, units)

    def room(self, records: Records) -> float | None:
        """The share left of the tightest limit."""
        if self.connection.local:
            return 1.0
        shares = [g.share for g in self.gauges(records) if g.share is not None]
        return min(shares, default=None)

    def score(self, records: Records) -> int:
        return records.score(self.provider, self.model, self.room(records))

    def obstacle(self, records: Records) -> tuple[str, float]:
        """Why it is not worth asking now, and for how many seconds (0: until the user does something)."""
        why, wait = records.trouble(self.provider, self.model)
        if why:
            return why, wait
        now = records.clock()
        for gauge in self.gauges(records):
            if gauge.left <= 0 and gauge.resets is not None and gauge.resets > now:
                when = "today" if gauge.window == "day" else "this minute"
                return f"no {gauge.what} left {when}", gauge.resets - now
        return "", 0.0


@dataclass(frozen=True, slots=True)
class Skipped:
    name: str
    why: str


@dataclass(frozen=True, slots=True)
class Routed:
    result: Any  # with .usage
    candidate: Candidate
    skipped: tuple[Skipped, ...] = ()


@dataclass(slots=True)
class _Try:
    candidate: Candidate
    error: AIError | None = None


def line_up(candidates: Sequence[Candidate], records: Records, healthiest: bool = False) -> list[Candidate]:
    """The order in which they would be asked now. Those that have to rest come last, the shortest rest first."""
    ready = [c for c in candidates if not c.obstacle(records)[0]]
    if healthiest:
        ready.sort(key=lambda c: -c.score(records))  # equal scores keep the user's order
    resting = [c for c in candidates if c not in ready]
    resting.sort(key=lambda c: c.obstacle(records)[1] or float("inf"))
    return ready + resting


_SHORT = {
    Trouble.KEY: "its key was not accepted",
    Trouble.RATE: "it is at its limit",
    Trouble.CREDIT: "its account has no credit",
    Trouble.TOO_LARGE: "the request is too large for it",
    Trouble.MODEL: "it does not offer the model",
    Trouble.REFUSED: "it refused the request",
    Trouble.SERVER: "it has a problem",
    Trouble.NETWORK: "it could not be reached",
    Trouble.TIMEOUT: "it took too long",
    Trouble.ANSWER: "its answer could not be used",
    Trouble.SETTINGS: "its settings are not complete",
    Trouble.BLIND: "its model cannot see pictures",
}
#: Seconds before a service is asked again after a failure. A limit usually brings its own time.
_REST = {
    Trouble.RATE: 60.0,
    Trouble.CREDIT: 3600.0,
    Trouble.SERVER: 60.0,
    Trouble.NETWORK: 20.0,
    Trouble.TIMEOUT: 120.0,
}
_WHOLE_SERVICE = (Trouble.KEY, Trouble.CREDIT, Trouble.SERVER, Trouble.NETWORK, Trouble.SETTINGS)
_NEEDS_USER = (Trouble.KEY, Trouble.MODEL, Trouble.SETTINGS)


class Measured:
    """A service whose requests, limits, speed and failures are written down."""

    def __init__(self, candidate: Candidate, records: Records, transport: Transport = send) -> None:
        def counted(request: HttpRequest) -> HttpResponse:
            if request.method == "POST":
                records.sending(candidate.provider, candidate.model, info.day_zone)
            return transport(request)

        info = PROVIDERS[candidate.provider].info
        self.candidate, self.records = candidate, records
        self.service: Provider = connect(candidate.connection, counted)

    def run(self, work: Callable[[Provider], T]) -> T:
        """Does ``work`` and passes its result or its AIError on."""
        records, c = self.records, self.candidate
        started = records.clock()
        records.working = Working(c.provider, c.model, started)
        try:
            result = work(self.service)
        except AIError as exc:
            self._failed(exc)
            raise
        else:
            records.worked(c.provider, c.model, records.clock() - started)
            return result
        finally:
            records.working = None
            if self.service.gauges:
                records.told(c.provider, c.model, self.service.gauges)

    def _failed(self, exc: AIError) -> None:
        records, c, trouble = self.records, self.candidate, exc.trouble
        model = "" if trouble in _WHOLE_SERVICE else c.model
        if trouble in (Trouble.SERVER, Trouble.NETWORK, Trouble.TIMEOUT, Trouble.ANSWER, Trouble.REFUSED):
            records.missed(c.provider, c.model)
        rest = exc.retry_after or _REST.get(trouble, 0.0)
        if rest or trouble in _NEEDS_USER:
            records.failed(c.provider, model, _SHORT[trouble], rest, trouble in _NEEDS_USER)

    def look_up_limits(self) -> None:
        """For services whose answers do not mention them. It does no harm when this fails."""
        if self.service.reports_limits:
            try:
                found = self.service.look_up_limits()
            except AIError:
                return
            self.records.told(self.candidate.provider, self.candidate.model, found)

    def spent(self, usage: Usage) -> None:
        c = self.candidate
        if c.model in NEURONS and PROVIDERS[c.provider].info.daily_units:
            into, out = NEURONS[c.model]
            units = ((usage.sent or 0) * into + (usage.received or 0) * out) / 1e6
            self.records.spent(c.provider, c.model, units, PROVIDERS[c.provider].info.day_zone)


@dataclass(slots=True)
class Router:
    candidates: Sequence[Candidate]
    records: Records
    transport: Transport = send
    healthiest: bool = False
    #: Tells the user what happens.
    say: Callable[[str], None] = lambda _text: None
    #: Waits, and returns False when the user no longer wants the answer.
    pause: Callable[[float], bool] = lambda _seconds: False
    wanted: Callable[[], bool] = lambda: True

    def ask(
        self,
        task: Task,
        question: str,
        context: Context,
        history: Sequence[Exchange] = (),
        review: Review | None = None,
        notes: Sequence[str] = (),
    ) -> Routed:
        """Ask one after the other until one of them answers.

        ``context`` fits the service that takes the most. The others get a part of it.
        """
        most = max((c.data_limit for c in self.candidates), default=0)

        def work(provider: Provider, c: Candidate, shrink: bool) -> Result:
            mine = context
            if c.data_limit < most and len(context.text) > c.data_limit:
                mine = context.shorter(c.data_limit)
            return converse(provider, task, question, mine, history, review, shrink=shrink, notes=notes)

        return self.run(work)

    def run(self, work: Callable[[Provider, Candidate, bool], Any]) -> Routed:
        """Let one service after the other do some ``work``, until one of them can.

        The last argument of ``work`` says whether to send less when the request is too large. Until the
        service with the most room has been asked, it is better to pass such a request on.
        """
        if not self.candidates:
            raise AIError(Trouble.SETTINGS, "No AI service is switched on for this. Open the AI settings.")
        order = line_up(self.candidates, self.records, self.healthiest)
        ready = [c for c in order if not c.obstacle(self.records)[0]]
        resting = [c for c in order if c not in ready]
        # What was written down can be out of date, so when all have to rest they are asked all the same.
        waiting = [_Try(c) for c in ready or resting]
        tried: list[_Try] = []
        passed = {c.name: c.obstacle(self.records)[0] for c in resting} if ready else {}
        down: set[str] = set()
        paused = False
        while True:
            while waiting:
                now = waiting.pop(0)
                if now.candidate.provider in down:
                    continue
                bigger = any(
                    o.candidate.data_limit > now.candidate.data_limit and o.candidate.provider not in down
                    for o in waiting
                )
                try:
                    result, service = self._ask_one(now, work, shrink=not bigger)
                    service.spent(result.usage)
                    failures = {t.candidate.name: _SHORT[t.error.trouble] for t in tried if t.error}
                    failures = {n: w for n, w in (passed | failures).items() if n != now.candidate.name}
                    return Routed(result, now.candidate, tuple(Skipped(n, w) for n, w in failures.items()))
                except AIError as exc:
                    if exc.trouble is Trouble.STOPPED:
                        raise
                    now.error = exc
                    if now not in tried:
                        tried.append(now)
                    if exc.trouble is Trouble.TOO_LARGE and bigger:
                        waiting.append(now)  # with less data, when no other service can take all of it
                    elif exc.trouble in _WHOLE_SERVICE:
                        down.add(now.candidate.provider)
            again = None if paused else self._shortest_wait(tried, resting if ready else [])
            if again is None or not self.pause(again[1] + 1):
                raise self._summary(tried, passed)
            paused = True
            waiting = [again[0]]

    def _ask_one(
        self, now: _Try, work: Callable[[Provider, Candidate, bool], Any], shrink: bool
    ) -> tuple[Any, Measured]:
        c = now.candidate
        self.say(f"Waiting for an answer from {c.name}…")
        service = Measured(c, self.records, self._send)
        return service.run(lambda provider: work(provider, c, shrink)), service

    def _send(self, request: HttpRequest) -> HttpResponse:
        if not self.wanted():
            raise AIError(Trouble.STOPPED, "Stopped.")  # nothing more leaves after that
        return self.transport(request)

    def _shortest_wait(self, tried: list[_Try], resting: Sequence[Candidate]) -> tuple[_Try, float] | None:
        """The service that allows more soonest, when that is worth waiting for."""
        found = [
            (t, t.error.retry_after)
            for t in tried
            if t.error and t.error.trouble is Trouble.RATE and t.error.retry_after
        ]
        found += [(_Try(c), wait) for c in resting if (wait := c.obstacle(self.records)[1])]
        found = [(t, wait) for t, wait in found if wait <= LONGEST_WAIT]
        return min(found, key=lambda f: f[1]) if found else None

    def _summary(self, tried: list[_Try], passed: dict[str, str]) -> AIError:
        errors = [(t.candidate, t.error) for t in tried if t.error]
        last = errors[-1][1]
        if len({c.provider for c, _ in errors}) == 1:
            if not passed:
                return last
            others = ", ".join(f"{name} ({why})" for name, why in passed.items() if name != errors[0][0].name)
            return AIError(last.trouble, f"{last} Not asked: {others}." if others else str(last), last.retry_after)
        if all(e.trouble is Trouble.NETWORK for _, e in errors):
            return AIError(
                Trouble.NETWORK, "None of your AI services could be reached. Check your internet connection."
            )
        said = {c.name: _SHORT[e.trouble] for c, e in errors}
        for c, e in errors:
            if e.trouble is Trouble.RATE and e.retry_after:
                said[c.name] = f"{_SHORT[Trouble.RATE]}, and allows more in {duration(e.retry_after)}"
        rows = "; ".join(f"{name}: {why}" for name, why in (passed | said).items())
        first = next((e for _, e in errors if e.trouble in _NEEDS_USER), last)
        return AIError(first.trouble, f"None of your AI services could answer. {rows}.", last.retry_after)
