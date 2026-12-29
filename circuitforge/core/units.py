"""Length units.

Every length in the model is an integer number of nanometres. Integers make
save/load and undo exact, and both 1 mm and 1 mil are whole numbers of nm.
"""

from __future__ import annotations

import math
import re
from enum import StrEnum

NM_PER_MM = 1_000_000
NM_PER_MIL = 25_400
NM_PER_INCH = 25_400_000

#: Largest coordinate accepted anywhere (2 m), a guard against typos and bad files.
MAX_COORD = 2_000 * NM_PER_MM


class Unit(StrEnum):
    MM = "mm"
    MIL = "mil"


_PER_UNIT = {
    "mm": NM_PER_MM,
    "mil": NM_PER_MIL,
    "mils": NM_PER_MIL,
    "th": NM_PER_MIL,
    "thou": NM_PER_MIL,
    "in": NM_PER_INCH,
    "inch": NM_PER_INCH,
    '"': NM_PER_INCH,
    "um": 1_000,
    "µm": 1_000,
    "nm": 1,
}
_LENGTH = re.compile(r"^\s*([+-]?(?:\d+(?:[.,]\d*)?|[.,]\d+))\s*([a-zµ\"]*)\s*$", re.IGNORECASE)


def mm(value: float) -> int:
    """Convert millimetres to internal units."""
    return round(value * NM_PER_MM)


def mil(value: float) -> int:
    """Convert mils (thousandths of an inch) to internal units."""
    return round(value * NM_PER_MIL)


def to_unit(nm: float, unit: Unit) -> float:
    return nm / _PER_UNIT[unit.value]


def parse_length(text: str, default: Unit = Unit.MM) -> int:
    """Parse ``"0.25"``, ``"10 mil"``, ``"1.6mm"`` or ``"0.1in"``.

    A bare number is read in ``default`` units. Raises ``ValueError``.
    """
    match = _LENGTH.match(text)
    if not match:
        raise ValueError(f"“{text}” is not a length")
    suffix = match[2].lower() or default.value
    if suffix not in _PER_UNIT:
        raise ValueError(f"Unknown unit “{match[2]}”")
    result = float(match[1].replace(",", ".")) * _PER_UNIT[suffix]
    if not math.isfinite(result) or abs(result) > MAX_COORD:
        raise ValueError(f"“{text}” is outside the supported range")
    return round(result)


def format_length(nm: float, unit: Unit = Unit.MM, suffix: bool = True) -> str:
    """Format a length for display, without trailing zeros."""
    digits = 4 if unit is Unit.MM else 2
    text = f"{to_unit(nm, unit):.{digits}f}".rstrip("0").rstrip(".")
    if text in ("-0", ""):
        text = "0"
    return f"{text} {unit.value}" if suffix else text
