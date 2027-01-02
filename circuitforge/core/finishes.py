"""Which colours of 3D models are metal. Model files only have colours, so those of KiCad's library are recognised."""

from __future__ import annotations

from functools import lru_cache

from .meshes import PLAIN
from .solids import Color

#: Metal is neither dark nor as bright as white plastic.
DARKEST, BRIGHTEST = 0.5, 0.87


@lru_cache(maxsize=4096)
def is_metal(color: Color) -> bool:
    """Light grey is tin or steel, and a pale yellow of the right kind is gold or brass."""
    if all(abs(a - b) < 0.005 for a, b in zip(color, PLAIN, strict=True)):
        return False  # a file without colours says nothing
    r, g, b = color
    high, low = max(color), min(color)
    if not DARKEST <= high <= BRIGHTEST + 0.06:
        return False
    if high - low <= 0.07:
        return high <= BRIGHTEST
    return r >= g > b and 0.62 <= g / r <= 0.9 and 0.3 <= b / r <= 0.72 and r >= 0.8
