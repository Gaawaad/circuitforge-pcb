"""The notation of KiCad's files, for writing them.

An expression is a list: its name, then words, numbers, :class:`Text` and further expressions. The files have
the form of KiCad 7, which every later version opens as well.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Iterable, Sequence
from typing import Any

from .geometry import Point

#: Versions of the form that the files have, as KiCad 7 wrote them.
BOARD_FORM, SHEET_FORM, SYMBOL_FORM = "20221018", "20230121", "20220914"
GENERATOR = "circuitforge"
Expr = list[Any]
_SPACE = uuid.UUID("6b1f3c52-9f0e-5d0b-8a53-3c1f0e7a9d11")


class Text(str):
    """Something that stands in quotes."""

    __slots__ = ()


def length(nm: float) -> str:
    """Millimetres, exact to the nanometre."""
    sign, size = "-" if nm < 0 else "", abs(round(nm))
    whole, rest = divmod(size, 1_000_000)
    return f"{sign}{whole}.{rest:06d}".rstrip("0").rstrip(".") if size else "0"


def number(value: float) -> str:
    text = f"{value:.6f}".rstrip("0").rstrip(".")
    return "0" if text in ("-0", "") else text


def spot(name: str, p: Point, angle: float | None = None) -> Expr:
    """A position that already counts Y downwards."""
    return [name, length(p[0]), length(p[1]), *([] if angle is None else [number(angle)])]


def _quoted(text: str) -> str:
    text = text.replace("\\", "\\\\").replace('"', '\\"').replace("\r", "").replace("\n", "\\n").replace("\t", " ")
    return '"' + re.sub(r"[\x00-\x1f]", "", text) + '"'


def dump(expr: Expr) -> str:
    """The expression as text, with a line for each part that has parts of its own."""
    lines: list[str] = []
    _write(expr, 0, lines)
    return "\n".join(lines) + "\n"


def _flat(expr: Expr) -> str:
    return "(" + " ".join(_flat(e) if isinstance(e, list) else _word(e) for e in expr) + ")"


def _word(item: Any) -> str:
    return _quoted(item) if isinstance(item, Text) else str(item)


def _write(expr: Expr, depth: int, lines: list[str]) -> None:
    pad = "  " * depth
    nested = any(isinstance(e, list) and any(isinstance(x, list) for x in e) for e in expr)
    if not nested:
        lines.append(pad + _flat(expr))
        return
    lines.append(pad + "(")
    for item in expr:  # words stay on the line of what is before them, because the order counts
        if isinstance(item, list):
            _write(item, depth + 1, lines)
        else:
            lines[-1] += _word(item) if lines[-1].endswith("(") else f" {_word(item)}"
    lines.append(pad + ")")


def key_for(project: str, *parts: str) -> str:
    """An id in KiCad's form. The same object gets the same one each time."""
    return str(uuid.uuid5(_SPACE, "/".join((project, *parts))))


def font(size: int, thickness: int = 0, hide: bool = False, justify: Sequence[str] = ()) -> Expr:
    style: Expr = ["font", ["size", length(size), length(size)]]
    if thickness:
        style.append(["thickness", length(thickness)])
    found: Expr = ["effects", style]
    if justify:
        found.append(["justify", *justify])
    if hide:
        found.append("hide")
    return found


# -- names ----------------------------------------------------------------------------------

_VECTOR = re.compile(r"\[(\d+)\.\.(\d+)\]")


def net_text(name: str) -> str:
    """A name of a net. Brackets and slashes mean something in KiCad, so it has words for them."""
    name = _VECTOR.sub(r"(\1-\2)", " ".join(name.split()))  # this would be a bus
    return name.replace("{", "{brace}").replace("/", "{slash}")


class Names:
    """Gives names that KiCad's libraries and all file systems accept, each only once."""

    def __init__(self, taken: Iterable[str] = ()) -> None:
        self.taken = {t.casefold() for t in taken}

    def give(self, wanted: str, other: str = "Part") -> str:
        base = re.sub(r"[^\w.+#()=,-]+", "_", wanted).strip("._ ") or other
        base = base[:100]
        name, n = base, 2
        while name.casefold() in self.taken or re.fullmatch(r"(?i)con|prn|aux|nul|(com|lpt)\d", name):
            name, n = f"{base}_{n}", n + 1
        self.taken.add(name.casefold())
        return name
