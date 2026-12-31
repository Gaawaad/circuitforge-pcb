"""Voltage and current sources, written as text in the value of a source symbol."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..core.quantity import parse_quantity


class SourceError(ValueError):
    """The text does not describe a source; the message is meant for the user."""


@dataclass(frozen=True, slots=True)
class Shape:
    name: str
    words: tuple[str, ...]  # what each number means
    needed: int  # how many numbers there must be


SHAPES = {
    "DC": Shape("DC", ("value",), 1),
    "SINE": Shape("SIN", ("offset", "amplitude", "frequency", "delay"), 3),
    "PULSE": Shape("PULSE", ("low", "high", "delay", "rise", "fall", "width", "period"), 7),
    "PWL": Shape("PWL", (), 4),
}
_ALIAS = {"SIN": "SINE", "PULSED": "PULSE", "SQUARE": "PULSE"}
HELP = (
    "A number such as 5V, SINE(offset amplitude frequency) such as SINE(0 1 1k), "
    "PULSE(low high delay rise fall width period) such as PULSE(0 5 0 1u 1u 0.5m 1m), "
    "or PWL(time value time value …)"
)
_WAVE = re.compile(r"^\s*([A-Za-z]+)\s*\(?\s*([^()]*)\)?\s*$")


@dataclass(frozen=True, slots=True)
class Source:
    shape: str
    numbers: tuple[float, ...]

    @property
    def dc(self) -> float:
        """The value before anything happens."""
        return self.numbers[1] if self.shape == "PWL" else self.numbers[0]

    def spice(self) -> str:
        if self.shape == "DC":
            return f"DC {self.numbers[0]!r}"
        return f"DC {self.dc!r} {SHAPES[self.shape].name}({' '.join(map(repr, self.numbers))})"


def parse_source(text: str, unit: str) -> Source:
    """Read the value of a source symbol. ``unit`` is V or A."""
    if not text.strip():
        raise SourceError(f"The source needs a value. {HELP}")
    try:
        return Source("DC", (parse_quantity(text, unit),))
    except ValueError:
        pass
    match = _WAVE.match(text)
    name = match[1].upper() if match else ""
    name = _ALIAS.get(name, name)
    if not match or name not in SHAPES:
        raise SourceError(f"“{text.strip()}” is not a source. {HELP}")
    shape = SHAPES[name]
    try:
        numbers = tuple(parse_quantity(word) for word in re.split(r"[\s;]+", match[2].strip()) if word)
    except ValueError as exc:
        raise SourceError(f"{exc}. {HELP}") from exc
    if len(numbers) < shape.needed or (shape.words and len(numbers) > len(shape.words)):
        raise SourceError(f"{name} needs {shape.needed} numbers: {' '.join(shape.words) or 'time value time value'}")
    if name == "PWL":
        times = numbers[::2]
        if len(numbers) % 2 or any(b <= a for a, b in zip(times, times[1:], strict=False)):
            raise SourceError("PWL needs pairs of time and value, with rising times")
    if name == "SINE" and numbers[2] <= 0:
        raise SourceError("The frequency must be more than zero")
    if name == "PULSE":
        if numbers[6] <= 0 or numbers[2] < 0 or min(numbers[3:6]) < 0 or sum(numbers[3:6]) > numbers[6] * 1.000001:
            raise SourceError("Rise, width and fall together must fit into the period")
        # An edge without any duration would be replaced by the time step.
        edge = numbers[6] / 1e5
        numbers = (*numbers[:3], max(numbers[3], edge), max(numbers[4], edge), *numbers[5:])
    return Source(name, numbers)
