"""Electrical values as people write them, such as 4k7, 100n, 10uF 25V or 2.2 MΩ."""

from __future__ import annotations

import math
import re

PREFIXES = {
    "f": 1e-15,
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "µ": 1e-6,  # micro sign
    "μ": 1e-6,  # Greek letter
    "m": 1e-3,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
}
_UNITS = {
    "": "",
    "ohm": "Ω",
    "ohms": "Ω",
    "Ω": "Ω",
    "\u2126": "Ω",  # the sign for ohms, which looks the same
    "R": "Ω",
    "E": "Ω",
    "F": "F",
    "H": "H",
    "V": "V",
    "A": "A",
    "W": "W",
    "Hz": "Hz",
    "HZ": "Hz",
    "hz": "Hz",
    "s": "s",
    "°C": "°C",
}
_VALUE = re.compile(
    r"""^\s*(?P<sign>[+-]?)(?P<whole>\d*)(?:[.,](?P<part>\d+))?(?:[eE](?P<exp>[+-]?\d+))?
        \s*(?P<rest>.*)$""",
    re.VERBOSE,
)
_REST = re.compile(
    r"^(?P<prefix>[Mm][Ee][Gg]|[fpnuµμmkKMG]?)(?P<unit>ohms?|Ω|\u2126|R|E|F|H|V|A|W|Hz|HZ|hz|s|°C)?(?P<after>\d*)"
)


def parse_quantity(text: str, unit: str = "") -> float:
    """Read a value. ``unit`` is what it should be measured in; another unit is refused.

    Only the first value counts, so ``10uF 25V`` is ten microfarads. Raises ``ValueError``.
    """
    match = _VALUE.match(text)
    if not match or not (match["whole"] or match["part"]):
        raise ValueError(f"“{text.strip()}” is not a value")
    rest = _REST.match(match["rest"])
    assert rest  # it may be empty
    digits = match["whole"] or "0"
    fraction = match["part"] or ""
    prefix, found, after = rest["prefix"], rest["unit"] or "", rest["after"]
    end = match["rest"][rest.end() :]
    if end[:1].isalpha():
        raise ValueError(f"“{text.strip()}” is not a value")
    if after:
        if fraction or not (prefix or found):
            raise ValueError(f"“{text.strip()}” is not a value")
        fraction = after  # 4k7, 4R7 or 5V1
    kind = _UNITS[found]
    if unit and kind and kind != unit:
        raise ValueError(f"“{text.strip()}” is not in {unit}")
    factor = 1e6 if len(prefix) == 3 else PREFIXES.get(prefix, 1.0)
    value = float(f"{digits}.{fraction or 0}e{match['exp'] or 0}") * factor
    if not math.isfinite(value):
        raise ValueError(f"“{text.strip()}” is too large")
    return -value if match["sign"] == "-" else value


def has_prefix_or_unit(text: str) -> bool:
    """Whether a value says more than a bare number. ``104`` on a capacitor could mean anything."""
    match = _VALUE.match(text)
    rest = _REST.match(match["rest"]) if match else None
    return bool(match and (match["exp"] or (rest and (rest["prefix"] or rest["unit"]))))


def format_quantity(value: float, unit: str = "", digits: int = 3) -> str:
    """A value with the fitting prefix, for example ``4.7 kΩ``."""
    if value == 0 or not math.isfinite(value):
        return f"{value:g} {unit}".strip() if math.isfinite(value) else "unlimited"
    if unit in ("°C", "%", "mm", "mm²", "mil", "K"):
        return f"{value:.{digits}g} {unit}" if abs(value) < 10**digits else f"{value:.0f} {unit}"
    size = math.floor(math.log10(abs(float(f"{abs(value):.{digits - 1}e}"))) / 3 + 1e-9)
    size = max(-5, min(3, size))
    scaled = value / 1000.0**size
    whole = len(str(int(abs(scaled))))
    text = f"{scaled:.{max(0, digits - whole)}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    sign = {-5: "f", -4: "p", -3: "n", -2: "µ", -1: "m", 0: "", 1: "k", 2: "M", 3: "G"}[size]
    return f"{text} {sign}{unit}".strip()
