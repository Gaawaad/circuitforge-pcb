"""What the AI services still allow, and how well each of them has been working.

Only counts, times and names of models are kept here, never a question, an answer
or design data.
"""

from __future__ import annotations

import json
import re
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from typing import Any

REMEMBERED = 20  # results that count for a score
SLOW = 15.0  # seconds after which an answer has lost half of the points for speed
MINUTE = 60.0


@dataclass(frozen=True, slots=True)
class Gauge:
    """How much of one limit is left."""

    what: str  # "requests", "tokens" or a unit of the service
    window: str  # "day" or "minute"
    limit: float | None
    left: float
    resets: float | None = None  # seconds since 1970
    source: str = "service"  # "service" when it said so, "counted" when this program counted

    def at(self, now: float) -> Gauge:
        """The same later: a window that is over starts again in full."""
        if self.resets is not None and now >= self.resets and self.limit is not None:
            return replace(self, left=self.limit, resets=None)
        return self

    @property
    def share(self) -> float | None:
        return min(1.0, max(0.0, self.left / self.limit)) if self.limit else None


@dataclass(slots=True)
class Record:
    """How one model of a service has been doing."""

    results: list[bool] = field(default_factory=list)
    times: list[float] = field(default_factory=list)
    gauges: dict[str, Gauge] = field(default_factory=dict)  # "requests/day" -> newest
    day: str = ""  # which day the next two belong to
    requests: int = 0
    units: float = 0.0
    recent: list[float] = field(default_factory=list)  # when the requests of the last minute were sent
    rests_until: float = 0.0
    why: str = ""
    broken: str = ""  # needs the user, such as a wrong key


@dataclass(frozen=True, slots=True)
class Working:
    provider: str
    model: str
    since: float


class Records:
    """Written by the thread that asks and read by the window."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self.working: Working | None = None
        self._lock = threading.RLock()
        self._kept: dict[tuple[str, str], Record] = {}  # an empty model stands for the whole service

    def _of(self, provider: str, model: str = "") -> Record:
        return self._kept.setdefault((provider, model), Record())

    # -- written while asking ---------------------------------------------

    def sending(self, provider: str, model: str, zone: str) -> None:
        with self._lock:
            now = self.clock()
            record = self._of(provider, model)
            _new_day(record, zone, now)
            record.requests += 1
            record.recent = [t for t in record.recent if now - t < MINUTE] + [now]

    def spent(self, provider: str, model: str, units: float, zone: str) -> None:
        with self._lock:
            record = self._of(provider)  # such units are shared by all models
            _new_day(record, zone, self.clock())
            record.units += units

    def told(self, provider: str, model: str, gauges: tuple[Gauge, ...]) -> None:
        with self._lock:
            self._of(provider, model).gauges.update({f"{g.what}/{g.window}": g for g in gauges})

    def worked(self, provider: str, model: str, took: float) -> None:
        with self._lock:
            for record in (self._of(provider, model), self._of(provider)):
                record.rests_until, record.why, record.broken = 0.0, "", ""
            record = self._of(provider, model)
            record.results = [*record.results, True][-REMEMBERED:]
            record.times = [*record.times, took][-REMEMBERED:]

    def failed(self, provider: str, model: str, why: str, rest: float = 0.0, broken: bool = False) -> None:
        """An empty ``model`` means that the whole service is concerned."""
        with self._lock:
            record = self._of(provider, model)
            record.why = why
            if broken:
                record.broken = why
            elif rest > 0:
                record.rests_until = self.clock() + rest

    def missed(self, provider: str, model: str) -> None:
        with self._lock:
            record = self._of(provider, model)
            record.results = [*record.results, False][-REMEMBERED:]

    def forgive(self, provider: str) -> None:
        """The user changed the settings, so earlier trouble says nothing any more."""
        with self._lock:
            for (name, _), record in self._kept.items():
                if name == provider:
                    record.rests_until, record.why, record.broken = 0.0, "", ""

    def forget(self, provider: str) -> None:
        with self._lock:
            self._kept = {k: r for k, r in self._kept.items() if k[0] != provider}

    # -- read by the window and the router ----------------------------------

    def gauges(
        self, provider: str, model: str, zone: str = "UTC", own: int = 0, units: tuple[int, str] | None = None
    ) -> list[Gauge]:
        """The known limits, the one with the least room first. ``own`` is a daily limit that the user entered."""
        with self._lock:
            now = self.clock()
            record, whole = self._of(provider, model), self._of(provider)
            _new_day(record, zone, now)
            _new_day(whole, zone, now)
            found = {k: g.at(now) for k, g in (whole.gauges | record.gauges).items()}
            today = found.get("requests/day")
            if today and today.resets is None and today.limit:  # a new day, or a limit learnt from a refusal
                found["requests/day"] = _counted(today.limit, record.requests, zone, now)
            if own:
                found["requests/day"] = _counted(own, record.requests, zone, now)
            if units:
                left = max(0.0, units[0] - whole.units)
                found["units"] = Gauge(units[1], "day", units[0], left, end_of_day(zone, now), "counted")
            return sorted(found.values(), key=lambda g: 1.0 if g.share is None else g.share)

    def today(self, provider: str, model: str, zone: str = "UTC") -> int:
        with self._lock:
            record = self._of(provider, model)
            _new_day(record, zone, self.clock())
            return record.requests

    def this_minute(self, provider: str, model: str) -> int:
        with self._lock:
            now = self.clock()
            return sum(now - t < MINUTE for t in self._of(provider, model).recent)

    def seconds(self, provider: str, model: str) -> float | None:
        with self._lock:
            times = self._of(provider, model).times
            return sum(times) / len(times) if times else None

    def trouble(self, provider: str, model: str) -> tuple[str, float]:
        """Why a model is not asked at the moment and for how many seconds, or an empty text.

        The time is 0 when waiting does not help."""
        with self._lock:
            now = self.clock()
            records = self._of(provider), self._of(provider, model)
            for record in records:
                if record.broken:
                    return record.broken, 0.0
            record = max(records, key=lambda r: r.rests_until)
            return (record.why, record.rests_until - now) if record.rests_until > now else ("", 0.0)

    def score(self, provider: str, model: str, room: float | None) -> int:
        """0 to 100 from recent success, room left and speed. An unknown value counts half."""
        with self._lock:
            if self.trouble(provider, model)[0]:
                return 0
            record = self._of(provider, model)
            success = (sum(record.results) + 1) / (len(record.results) + 2)
            took = self.seconds(provider, model)
            speed = 0.5 if took is None else SLOW / (SLOW + took)
            return round(100 * (0.5 * success + 0.3 * (0.5 if room is None else room) + 0.2 * speed))

    # -- between sessions ---------------------------------------------------

    def dump(self) -> str:
        with self._lock:
            return json.dumps([[*key, asdict(record)] for key, record in self._kept.items()], separators=(",", ":"))

    def load(self, text: str) -> None:
        """Spoiled entries are left out."""
        try:
            rows = json.loads(text) if text else []
        except ValueError:
            return
        for row in rows if isinstance(rows, list) else []:
            try:
                provider, model, data = row
                record = Record(
                    [bool(r) for r in data["results"]],
                    [float(t) for t in data["times"]],
                    {str(k): _gauge(g) for k, g in data["gauges"].items()},
                    str(data["day"]),
                    int(data["requests"]),
                    float(data["units"]),
                    [float(t) for t in data["recent"]],
                    float(data["rests_until"]),
                    str(data["why"]),
                    str(data["broken"]),
                )
            except (TypeError, ValueError, KeyError, AttributeError):
                continue
            with self._lock:
                self._kept[str(provider), str(model)] = record


def _gauge(data: Mapping[str, Any]) -> Gauge:
    limit, resets = data["limit"], data["resets"]
    if data["window"] not in ("day", "minute"):
        raise ValueError
    return Gauge(
        str(data["what"]),
        data["window"],
        None if limit is None else float(limit),
        float(data["left"]),
        None if resets is None else float(resets),
        str(data["source"]),
    )


def _counted(limit: float, used: int, zone: str, now: float) -> Gauge:
    return Gauge("requests", "day", limit, max(0.0, limit - used), end_of_day(zone, now), "counted")


# -- days and durations ----------------------------------------------------------


def _pacific(now: float) -> timedelta:
    """Pacific time, without needing a time zone database, which Windows does not have."""
    here = datetime.fromtimestamp(now, UTC) - timedelta(hours=8)
    march, november = date(here.year, 3, 1), date(here.year, 11, 1)
    start = datetime(here.year, 3, 8 + (6 - march.weekday()) % 7, 2, tzinfo=UTC)  # second Sunday
    end = datetime(here.year, 11, 1 + (6 - november.weekday()) % 7, 1, tzinfo=UTC)  # first Sunday
    return timedelta(hours=-7 if start <= here < end else -8)


def _local(zone: str, now: float) -> datetime:
    return datetime.fromtimestamp(now, UTC) + (_pacific(now) if zone == "Pacific" else timedelta())


def end_of_day(zone: str, now: float | None = None) -> float:
    now = time.time() if now is None else now
    local = _local(zone, now)
    midnight = local.replace(hour=0, minute=0, second=0, microsecond=0) + timedelta(days=1)
    return now + (midnight - local).total_seconds()


def _new_day(record: Record, zone: str, now: float) -> None:
    day = _local(zone, now).date().isoformat()
    if record.day != day:
        record.day, record.requests, record.units = day, 0, 0.0


def seconds(text: str) -> float | None:
    """Reads "2m59.56s", "120ms" or "7"."""
    if re.fullmatch(r"\d+(?:\.\d+)?", text):
        return float(text)
    parts = re.findall(r"(\d+(?:\.\d+)?)(ms|d|h|m|s)", text)
    if not parts or "".join(a + b for a, b in parts) != text:
        return None
    return sum(float(a) * {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400}[b] for a, b in parts)
