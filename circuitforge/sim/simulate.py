"""One simulation from the schematic to results that carry the names of the design."""

from __future__ import annotations

import math
import re
import threading
from array import array
from bisect import bisect_left
from dataclasses import dataclass, field
from pathlib import Path

from ..core.netlist import Netlist, build_netlist
from ..core.schematic import Schematic, Symbol
from ..core.simulation import Analysis, Probe, SimSettings
from .deck import Deck, PinKey, build_deck, sweepable
from .engine import SimulationError, run_engine
from .models import kind_of


@dataclass(slots=True)
class Curve:
    """One quantity over time, frequency or a swept value."""

    label: str
    unit: str  # "V" or "A"
    x: array
    y: array
    imaginary: array | None = None

    def magnitude(self) -> array:
        if self.imaginary is None:
            return self.y
        return array("d", map(math.hypot, self.y, self.imaginary))

    def decibels(self) -> array:
        return array("d", (20 * math.log10(max(m, 1e-15)) for m in self.magnitude()))

    def phase(self) -> array:
        """In degrees, without jumps."""
        assert self.imaginary is not None
        found, turns, last = array("d"), 0, 0.0
        for re_, im in zip(self.y, self.imaginary, strict=True):
            angle = math.degrees(math.atan2(im, re_)) + 360 * turns
            if found and abs(angle - last) > 180:
                turn = round((last - angle) / 360)
                turns += turn
                angle += 360 * turn
            found.append(angle)
            last = angle
        return found

    def at(self, x: float) -> float:
        """The value at a place between two points."""
        return interpolate(self.x, self.y, x)


def interpolate(xs: array, ys: array, x: float) -> float:
    rising = len(xs) < 2 or xs[-1] >= xs[0]
    if not rising:
        xs, ys = xs[::-1], ys[::-1]
    k = bisect_left(xs, x)
    if k <= 0:
        return ys[0]
    if k >= len(xs):
        return ys[-1]
    span = xs[k] - xs[k - 1]
    return ys[k] if span == 0 else ys[k - 1] + (ys[k] - ys[k - 1]) * (x - xs[k - 1]) / span


@dataclass(slots=True)
class Measured:
    low: float
    high: float
    mean: float
    rms: float
    frequency: float | None = None

    @property
    def swing(self) -> float:
        return self.high - self.low


def measure(curve: Curve, begin: float | None = None, end: float | None = None) -> Measured:
    """Numbers about a curve over time. The points are not evenly spaced, so areas are used."""
    xs, ys = curve.x, curve.y
    first = 0 if begin is None else max(0, bisect_left(xs, begin))
    last = len(xs) if end is None else min(len(xs), bisect_left(xs, end) + 1)
    xs, ys = xs[first:last], ys[first:last]
    if len(xs) < 2 or xs[-1] <= xs[0]:
        value = ys[0] if ys else math.nan
        return Measured(value, value, value, abs(value))
    area = square = 0.0
    for a, b, p, q in zip(xs, xs[1:], ys, ys[1:], strict=False):
        width = b - a
        area += (p + q) / 2 * width
        square += (p * p + p * q + q * q) / 3 * width
    span = xs[-1] - xs[0]
    low, high = min(ys), max(ys)
    return Measured(low, high, area / span, math.sqrt(max(0.0, square / span)), _frequency(xs, ys, low, high))


def _frequency(xs: array, ys: array, low: float, high: float) -> float | None:
    """From rising crossings of the middle, when they are regular."""
    if high - low <= 1e-9 + 1e-3 * max(abs(low), abs(high)):
        return None
    half = ys[bisect_left(xs, (xs[0] + xs[-1]) / 2) :]  # the start can reach further than what follows
    low, high = min(half), max(half)
    if high - low <= 1e-9 + 1e-3 * max(abs(low), abs(high)):
        return None
    middle, upper, lower = (low + high) / 2, low + 0.6 * (high - low), low + 0.4 * (high - low)
    crossings: list[float] = []
    ready, before = False, 0.0
    for k, y in enumerate(ys):
        if k and ys[k - 1] < middle <= y:
            share = (middle - ys[k - 1]) / (y - ys[k - 1])
            before = xs[k - 1] + share * (xs[k] - xs[k - 1])
        if y < lower:
            ready = True
        elif ready and y > upper:
            crossings.append(before)
            ready = False
    gaps = [b - a for a, b in zip(crossings, crossings[1:], strict=False)]
    gaps = gaps[len(gaps) // 2 :] if len(gaps) > 2 else gaps  # the start is often different
    if not gaps:
        return None
    mean = sum(gaps) / len(gaps)
    return 1 / mean if mean > 0 and max(gaps) - min(gaps) < 0.1 * mean else None


@dataclass(slots=True)
class PartPoint:
    ref: str
    model: str
    current: float | None  # into the first pin, for parts with two pins
    power: float | None  # turned into heat, or delivered when negative


@dataclass(slots=True)
class Results:
    settings: SimSettings
    deck: Deck
    x: array
    x_label: str
    x_unit: str
    columns: dict[str, array]
    imaginary: dict[str, array] | None
    symbols: dict[str, Symbol] = field(default_factory=dict)
    seconds: float = 0.0
    log: str = ""

    @property
    def analysis(self) -> Analysis:
        return self.settings.analysis

    def _column(self, key: PinKey, kind: str) -> tuple[str, float]:
        if kind == "v":
            return f"v({self.deck.node_of[key]})", 1.0
        meter, sign = self.deck.meter_of[key]
        return f"i({meter})", sign

    def has(self, probe: Probe) -> bool:
        return (probe.symbol, probe.pin) in (self.deck.node_of if probe.kind == "v" else self.deck.meter_of)

    def label(self, probe: Probe) -> str:
        symbol = self.symbols[probe.symbol]
        if probe.kind == "v":
            return self.deck.net_of[self.deck.node_of[probe.symbol, probe.pin]]
        return f"I({symbol.ref})" if len(symbol.symbol.pins) == 2 else f"I({symbol.ref}.{probe.pin})"

    def curve(self, probe: Probe) -> Curve:
        name, sign = self._column((probe.symbol, probe.pin), probe.kind)
        unit = "V" if probe.kind == "v" else "A"
        y = self._values(self.columns, name, sign)
        imaginary = self._values(self.imaginary, name, sign) if self.imaginary is not None else None
        return Curve(self.label(probe), unit, self.x, y, imaginary)

    def _values(self, columns: dict[str, array], name: str, sign: float) -> array:
        if name == "v(0)":
            return array("d", bytes(8 * len(self.x)))
        values = columns[name]
        return values if sign > 0 else array("d", (-v for v in values))

    def voltage(self, key: PinKey, at: int = -1) -> float:
        return self._values(self.columns, *self._column(key, "v"))[at]

    # -- tables -----------------------------------------------------------

    def net_voltages(self) -> list[tuple[str, float]]:
        return [
            (name, 0.0 if node == "0" else self.columns[f"v({node})"][-1]) for node, name in self.deck.net_of.items()
        ]

    def part_points(self) -> list[PartPoint]:
        """Current and power of every part at the last point."""
        found = []
        for symbol in self.symbols.values():
            keys = [(symbol.id, p.number) for p in symbol.symbol.pins]
            if any(k not in self.deck.meter_of for k in keys):
                continue
            currents = [self._values(self.columns, *self._column(k, "i"))[-1] for k in keys]
            power = sum(i * self.voltage(k) for i, k in zip(currents, keys, strict=True))
            model = self.deck.used.get(symbol.ref, "")
            found.append(PartPoint(symbol.ref, model, currents[0] if len(keys) == 2 else None, power))
        return found


_AXES = {
    Analysis.OP: ("", ""),
    Analysis.TRAN: ("Time", "s"),
    Analysis.AC: ("Frequency", "Hz"),
}


def simulate(
    engine: Path,
    sheet: Schematic,
    settings: SimSettings,
    netlist: Netlist | None = None,
    stop: threading.Event | None = None,
    limit: float = 120.0,
) -> Results:
    """Calculate the circuit. Raises :class:`SimulationError` with an explanation."""
    deck = build_deck(sheet, settings, netlist or build_netlist(sheet))
    if deck.problems:
        raise SimulationError("\n".join(p.text for p in deck.problems))
    try:
        moving = settings.analysis is Analysis.TRAN
        run = run_engine(engine, deck.text, stop, limit, bool(settings.models.strip()), moving)
    except SimulationError as exc:
        if exc.log and type(exc) is SimulationError:
            raise SimulationError(explain(exc.log, deck, str(exc)), exc.log) from exc
        raise
    raw = run.raw
    columns = dict(zip(raw.names, raw.columns, strict=True))
    x = raw.columns[0] if settings.analysis is not Analysis.OP else array("d", [0.0])
    wanted = [f"v({n})" for n in deck.net_of if n != "0"] + [f"i({m})" for m, _ in deck.meter_of.values()]
    for name in wanted:
        # Some versions write currents as vm1#branch.
        if name not in columns and (other := f"{name[2:-1]}#branch") in columns:
            columns[name] = columns[other]
    missing = [name for name in wanted if name not in columns]
    if missing or not all(math.isfinite(v) for name in wanted for v in columns[name][-1:]):
        raise SimulationError("The simulator gave no usable result. " + explain(run.log, deck, ""), run.log)
    end = {Analysis.TRAN: settings.duration, Analysis.AC: settings.ac_stop, Analysis.DC: settings.dc_stop}
    if settings.analysis in end:
        short = abs(x[-1] - end[settings.analysis])
        room = settings.dc_step if settings.analysis is Analysis.DC else 0.13 * settings.ac_stop
        if short > (1e-3 * settings.duration if settings.analysis is Analysis.TRAN else abs(room) * 1.01):
            raise SimulationError(explain(run.log, deck, "The calculation ended early"), run.log)
    if settings.analysis in (Analysis.OP, Analysis.DC) and (part := _charging(deck, sheet, columns)):
        raise SimulationError(
            f"There is no steady state: {part} would still be charging. An oscillator has none, so calculate it over time.",
            run.log,
        )
    imaginary = dict(zip(raw.names, raw.imaginary, strict=True)) if raw.imaginary is not None else None
    if imaginary is not None:
        for name in wanted:
            if name not in imaginary:
                imaginary[name] = imaginary[f"{name[2:-1]}#branch"]
    parts = {p.id: p for p in sheet.parts}
    if settings.analysis is Analysis.DC:
        options = sweepable(deck, sheet.parts)
        key = settings.source if settings.source in options else next(iter(options))
        label, unit = options[key][1], "A" if options[key][0].startswith("I") else "V"
    else:
        label, unit = _AXES[settings.analysis]
    return Results(settings, deck, x, label, unit, columns, imaginary, parts, run.seconds, run.log)


def _charging(deck: Deck, sheet: Schematic, columns: dict[str, array]) -> str:
    """A capacitor that carries current although nothing should change any more. Guards against false steady states."""
    for part in sheet.parts:
        if kind_of(part.symbol) == "c" and deck.used.get(part.ref, "").startswith("Capacitor"):
            meter, _ = deck.meter_of[part.id, part.symbol.pins[0].number]
            if any(abs(i) > 1e-6 for i in columns[f"i({meter})"]):
                return part.ref
    return ""


# -- explaining failures -------------------------------------------------------

_REASONS = (
    (
        r"timestep too small",
        "The simulator could not follow the circuit in time. Something changes faster than it can calculate, "
        "or a loop without any resistance is switched. Try a shorter time step, or add a small resistance in series "
        "with capacitors and switches.",
    ),
    (
        r"singular matrix",
        "The equations of the circuit have no single solution. Usual reasons are two voltage sources side by side, "
        "an inductor straight across a voltage source, or a net without a connection to ground.",
    ),
    (
        r"voltage source.*loop|loop.*voltage source|inductor/voltage",
        "Two voltage sources, or a voltage source and an inductor, are connected straight to each other. "
        "Add a small resistance between them.",
    ),
    (
        r"no convergence|operating point could not|iteration limit|gmin stepping failed|source stepping failed|convergence problem",
        "The simulator found no steady state. An oscillator has none, so calculate it over time with the supplies "
        "switched on at the start. Otherwise check for loops that amplify themselves and for unusual values.",
    ),
    (
        r"can't find model|unknown model|unknown subckt|unable to find definition of model|no such model",
        "A model text uses another model that is missing. Add that one as well.",
    ),
    (
        r"unknown parameter|unrecognized parameter|syntax error|undefined parameter",
        "A model text contains something that ngspice does not understand.",
    ),
)


def explain(log: str, deck: Deck, otherwise: str) -> str:
    """What the messages of ngspice mean for the circuit, with the names of the design."""
    text = next((said for pattern, said in _REASONS if re.search(pattern, log, re.IGNORECASE)), otherwise)
    names = []
    for word in re.findall(
        r"\b(?:vm|vs|[rcldqmjbvixfh])?(p\d+)(?:x\d+|[a-z])?\b|\b(n\d+)\b", _blamed(log), re.IGNORECASE
    ):
        part, node = word[0].lower(), word[1].lower()
        name = deck.part_of.get(part) if part else deck.net_of.get(node)
        if name and name not in names:
            names.append(name)
    if names:
        text += f"\nIt happened at {', '.join(names[:4])}."
    return text or "The simulator could not calculate this circuit."


def _blamed(log: str) -> str:
    """The lines that name what caused the trouble."""
    pattern = r"trouble|check node|singular|too small|error on line|unknown"
    lines = log.splitlines()
    found = [k for k, line in enumerate(lines) if re.search(pattern, line, re.IGNORECASE)]
    return "\n".join(line for k in found[:6] for line in lines[k : k + 2])
