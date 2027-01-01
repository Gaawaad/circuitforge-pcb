"""Fonts made of strokes, for text on the silkscreen.

The plain font names parts. Every character is drawn with straight strokes on a grid 4 wide and 6 high, so
the same lines appear on screen, in the rules check and in the Gerber files.
Small letters are drawn as capitals. Characters the font lacks become a box.

The other typefaces are Hershey fonts from ``resources/fonts``, which ``packaging/make_fonts.py`` makes. What they
lack, such as Ω, comes from the plain font.
"""

from __future__ import annotations

import json
from functools import cache
from pathlib import Path

from .geometry import Point

#: Typefaces for free text: key -> name.
FONTS = {
    "plain": "Plain capitals",
    "sans": "Sans",
    "sans-bold": "Sans bold",
    "serif": "Serif",
    "serif-italic": "Serif italic",
    "script": "Script",
}
_FILE = Path(__file__).resolve().parents[1] / "resources" / "fonts" / "hershey.json"
#: Height of capitals in the file, and the distance between lines of text as a part of it.
_CAPITAL = 21
LINE_STEP = 1.6

# Strokes are separated by spaces; each pair of digits is a point (x, y).
_GLYPHS = {
    "A": "002640 1232",
    "B": "00063645443303 3342413000",
    "C": "4536160501103041",
    "D": "00062644422000",
    "E": "46060040 0333",
    "F": "460600 0333",
    "G": "45361605011030414323",
    "H": "0006 4046 0343",
    "I": "1030 1636 2026",
    "J": "4641301001",
    "K": "0006 460340",
    "L": "060040",
    "M": "0006234640",
    "N": "00064046",
    "O": "100105163645413010",
    "P": "00063645443303",
    "Q": "100105163645413010 2240",
    "R": "00063645443303 2340",
    "S": "453616050413334241301001",
    "T": "0646 2026",
    "U": "060110304146",
    "V": "062046",
    "W": "0610233046",
    "X": "0046 0640",
    "Y": "062346 2320",
    "Z": "06460040",
    "0": "100105163645413010 1135",
    "1": "152620 1030",
    "2": "05163645440040",
    "3": "05163645443323 334241301001",
    "4": "30360242",
    "5": "460603334241301001",
    "6": "4536160501103041423303",
    "7": "064610",
    "8": "130405163645443313 1302011030414233",
    "9": "0110304145361605041343",
    "-": "1333",
    "+": "0343 2125",
    ".": "2021",
    ",": "2110",
    "_": "0040",
    "/": "0046",
    "(": "36252130",
    ")": "16252110",
    "[": "36262030",
    "]": "16262010",
    "#": "1016 3036 0242 0444",
    "%": "0046 0516 3041",
    ":": "2122 2425",
    "=": "0242 0444",
    "<": "460340",
    ">": "064300",
    "*": "2125 1234 1432",
    "?": "05163645442322 2021",
    "'": "2624",
    "!": "2622 2021",
    "Ω": "001011040516364544313040",
    "µ": "0004 01102041 4440",
    "°": "1516262515",
    " ": "",
}
_ALIASES = {"μ": "µ", "Ω": "Ω", "–": "-", "−": "-"}
_BOX = "0006464000"
_ADVANCE = 5.5


def known(char: str, font: str = "plain") -> bool:
    if font != "plain" and char in _typeface(font):
        return True
    return _ALIASES.get(char, char) in _GLYPHS or char.upper() in _GLYPHS


def _glyph(char: str) -> str:
    char = _ALIASES.get(char, char)
    return _GLYPHS.get(char) if char in _GLYPHS else _GLYPHS.get(char.upper(), _BOX)  # type: ignore[return-value]


def text_width(text: str, height: int) -> int:
    return round((len(text) * _ADVANCE - (_ADVANCE - 4)) * height / 6) if text else 0


def text_strokes(text: str, height: int, at: Point = (0, 0), mirrored: bool = False) -> list[tuple[Point, ...]]:
    """Lines of a text centred on ``at``."""
    unit = height / 6
    left = -text_width(text, height) / 2
    sign = -1 if mirrored else 1
    lines = []
    for index, char in enumerate(text):
        start = left + index * _ADVANCE * unit
        for stroke in _glyph(char).split():
            lines.append(
                tuple(
                    (
                        at[0] + sign * round(start + int(stroke[i]) * unit),
                        at[1] + round(int(stroke[i + 1]) * unit - height / 2),
                    )
                    for i in range(0, len(stroke), 2)
                )
            )
    return lines


@cache
def _typeface(font: str) -> dict[str, tuple[int, list[list[int]]]]:
    """The characters of a font as their width and strokes."""
    fonts = json.loads(_FILE.read_text(encoding="utf-8"))
    return {char: (width, strokes) for char, (width, strokes) in fonts[font].items()}


def _line(text: str, height: int, font: str) -> tuple[float, list[list[tuple[float, float]]]]:
    """The width of one line, and its strokes from its left end and baseline."""
    face = _typeface(font) if font != "plain" else {}
    x, strokes = 0.0, []
    for char in text:
        if char in face:
            width, lines = face[char]
            unit = height / _CAPITAL
            strokes += [[(x + s[i] * unit, s[i + 1] * unit) for i in range(0, len(s), 2)] for s in lines]
        else:
            width, unit = _ADVANCE, height / 6  # type: ignore[assignment]
            for s in _glyph(char).split():
                strokes.append([(x + int(s[i]) * unit, int(s[i + 1]) * unit) for i in range(0, len(s), 2)])
        x += width * unit
    if text and text[-1] not in face:
        x -= (_ADVANCE - 4) * height / 6  # no gap after the last one
    return x, strokes


def paragraph(text: str, height: int, font: str = "plain") -> list[tuple[Point, ...]]:
    """Strokes of a text with one or more lines, centred on 0, 0. ``height`` is that of capitals."""
    lines = text.split("\n")
    found: list[tuple[Point, ...]] = []
    for index, line in enumerate(lines):
        width, strokes = _line(line, height, font)
        base = ((len(lines) - 1) / 2 - index) * LINE_STEP * height - height / 2
        found += [tuple((round(x - width / 2), round(y + base)) for x, y in s) for s in strokes]
    return found
