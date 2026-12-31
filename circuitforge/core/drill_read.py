"""Reads Excellon drill files of any program.

The format has no real standard. Many programs do not say how their numbers are
written, and explain it only in a comment or not at all. What was assumed is in
:attr:`DrillFile.guessed`, and :func:`read_drill` can be told to read the file
in another way, which ``gerber_set`` uses to make the holes fit the board.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, field
from itertools import pairwise

from .geometry import BBox, Point, bbox_of, bbox_union
from .gerber_read import INCH, MM, FileProblem

_FAR = 10_000_000_000
_MOST_HOLES = 500_000
_LEAST, _MOST = 50_000, 12_000_000  # sizes of real drills


@dataclass(frozen=True, slots=True)
class Hit:
    """A hole. A long hole has a path of more than one point."""

    path: tuple[Point, ...]
    diameter: int
    plated: bool | None = None

    @property
    def slot(self) -> bool:
        return len(self.path) > 1

    @property
    def bbox(self) -> BBox:
        return bbox_of(self.path, self.diameter // 2)


@dataclass(frozen=True, slots=True)
class NumberFormat:
    unit: int
    whole: int
    places: int
    #: zeros at the end of a number are left out, so it is read from the left
    trailing: bool


@dataclass(slots=True)
class DrillFile:
    hits: list[Hit] = field(default_factory=list)
    attributes: dict[str, tuple[str, ...]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    #: The file does not say how to read its numbers.
    guessed: bool = False
    format: NumberFormat = NumberFormat(INCH, 2, 4, False)

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    @property
    def bbox(self) -> BBox | None:
        return bbox_union(h.bbox for h in self.hits)


def is_drill(text: str) -> bool:
    lines = [line.strip() for line in text[:20_000].splitlines()]
    lines = [line for line in lines if line and not line.startswith(";")]
    if "M48" in lines[:20]:
        return True
    tool = any(re.fullmatch(r"T\d+(?:[CFSBHZ][\d.+-]+)*", line) for line in lines)
    place = any(re.fullmatch(r"(?:X[+-]?[\d.]+)?(?:Y[+-]?[\d.]+)?", line) for line in lines)
    return tool and place and not any("*" in line for line in lines)


def read_drill(text: str, use: NumberFormat | None = None) -> DrillFile:
    reader = _Reader(use)
    try:
        for line in text.splitlines():
            if not reader.line(line.strip()):
                break
        reader.end_rout()
    except (ValueError, IndexError, OverflowError) as error:
        raise FileProblem("The file is damaged, or it is not a drill file.") from error
    out = reader.out
    out.format = reader.format()
    # Decimal points answer how to read the numbers, and a unit is all that is needed then.
    out.guessed = use is None and (not reader.unit_known or (reader.bare and not reader.zeros_known))
    if reader.unknown:
        names = ", ".join(f"T{t}" for t in sorted(reader.unknown))
        out.note(f"The file does not say how large these drills are: {names}. Their holes are shown very small.")
    return out


class _Reader:
    def __init__(self, use: NumberFormat | None) -> None:
        self.out = DrillFile()
        self.use = use
        self.unit = INCH
        self.unit_known = self.zeros_known = False
        self.digits: tuple[int, int] | None = None
        self.trailing = False
        self.bare = False  # numbers without a decimal point were found
        self.relative = False
        self.tools: dict[int, tuple[float, bool | None]] = {}
        self.unknown: set[int] = set()
        self.tool: int | None = None
        self.plated: bool | None = None
        self.at: Point = (0, 0)
        self.routing = self.down = False
        self.mode = 1
        self.path: list[Point] = []

    def format(self) -> NumberFormat:
        if self.use:
            return self.use
        whole, places = self.digits or ((3, 3) if self.unit == MM else (2, 4))
        return NumberFormat(self.unit, whole, places, self.trailing)

    def line(self, line: str) -> bool:
        """False at the end of the file."""
        if not line:
            return True
        if line.startswith(";"):
            self._comment(line[1:].strip())
            return True
        line = line.upper()
        if line.startswith(("METRIC", "INCH", "M71", "M72")):
            self.unit = MM if line.startswith(("METRIC", "M71")) else INCH
            self.unit_known = True
            if "LZ" in line or "TZ" in line:
                self.trailing, self.zeros_known = "LZ" in line, True
            if found := re.search(r",(0+)\.(0+)", line):
                self.digits, self.zeros_known = (len(found[1]), len(found[2])), True
            return True
        if line.startswith(("FMAT", "ICI", "VER", "DETECT", "ATC", "M47", "M97", "M98")):
            if line.startswith("ICI"):
                self.relative = line.endswith("ON")
            return True
        if line.startswith("T") and (found := re.match(r"T(\d+)(.*)", line)):
            self._tool(int(found[1]), found[2])
            return True
        if line in ("M30", "M00", "M0", "M02", "M2"):
            return False
        self._move(line)
        return True

    def _comment(self, text: str) -> None:
        if found := re.search(r"FILE_FORMAT\s*=\s*(\d+)[:.](\d+)", text, re.IGNORECASE):  # Altium
            self.digits, self.zeros_known = (int(found[1]), int(found[2])), True
        elif found := re.search(r"FORMAT\s*=?\s*\{?\s*(\d+)[:.](\d+)", text, re.IGNORECASE):  # KiCad
            self.digits, self.zeros_known = (int(found[1]), int(found[2])), True
            if "suppress trailing" in text.lower():
                self.trailing = True
        elif found := re.match(r"TYPE\s*=\s*(NON_)?PLATED", text, re.IGNORECASE):
            self.plated = found[1] is None
        elif found := re.match(r"#@!\s*TF\.(\w+),(.*)", text):
            self.out.attributes[found[1]] = tuple(p.strip() for p in found[2].split(","))
        elif re.match(r"#@!\s*TA\.AperFunction,(Non)?Plated", text):
            self.plated = "NonPlated" not in text

    def _tool(self, number: int, rest: str) -> None:
        if size := re.search(r"C([\d.]+)", rest):
            value = size[1]
            nm = float(value) * self.format().unit
            # Sizes nearly always have a decimal point. Without one they follow the numbers of the file,
            # unless only the plain number is the size of a drill.
            if "." not in value and _LEAST <= (scaled := self._length(value)) <= _MOST:
                nm = scaled
            self.tools[number] = (nm, self.plated)
            self.unknown.discard(number)
        self.end_rout()
        if number:
            self.tool = number
        if place := re.search(r"[XY].*", rest):
            self._move(place[0])

    def _length(self, text: str) -> int:
        f = self.format()
        if "." in text:
            value = float(text)
        else:
            self.bare = True
            sign, digits = (-1 if text[0] == "-" else 1), text.lstrip("+-")
            if f.trailing:
                digits = digits.ljust(f.whole + f.places, "0")
            value = sign * int(digits) / 10**f.places
        made = round(value * f.unit)
        if abs(made) > _FAR:
            raise ValueError(text)
        return made

    def _place(self, text: str) -> Point:
        x, y = (re.search(axis + r"([+-]?[\d.]+)", text) for axis in "XY")
        if self.relative:
            return (
                self.at[0] + (self._length(x[1]) if x else 0),
                self.at[1] + (self._length(y[1]) if y else 0),
            )
        return (self._length(x[1]) if x else self.at[0], self._length(y[1]) if y else self.at[1])

    def _move(self, line: str) -> None:
        for code in re.findall(r"G(\d+)", line):
            number = int(code)
            if number in (0, 1, 2, 3):
                if number == 0:
                    self.end_rout()
                self.routing, self.mode = True, number
            elif number in (5, 81):
                self.end_rout()
                self.routing = False
            elif number in (90, 91):
                self.relative = number == 91
            elif number == 93 and self._place(line) != self.at:
                self.out.note("The file moves its zero point, which was ignored.")
        if re.match(r"M1[4-9]", line):
            if line.startswith(("M14", "M15")):
                self.down, self.path = True, [self.at]
            else:
                self.end_rout()
            return
        if "G93" in line or not re.search(r"[XY]", line):
            return
        if repeat := re.match(r"R(\d+)M?0?2?(.*)", line):
            by = self._offset(repeat[2])
            for _ in range(min(int(repeat[1]), _MOST_HOLES)):
                self.at = (self.at[0] + by[0], self.at[1] + by[1])
                self._hit((self.at,))
            return
        if "G85" in line:
            first, _, second = line.partition("G85")
            start = self._place(first)
            self.at = start
            self.at = self._place(second)
            self._hit((start, self.at) if start != self.at else (start,))
            return
        to = self._place(line)
        if self.routing:
            if self.mode and (self.down or self.path):
                self.path = self.path or [self.at]
                self.path += self._arc(to, line) if self.mode in (2, 3) else [to]
        else:
            self._hit((to,))
        self.at = to

    def _offset(self, text: str) -> Point:
        x, y = (re.search(axis + r"([+-]?[\d.]+)", text) for axis in "XY")
        return (self._length(x[1]) if x else 0, self._length(y[1]) if y else 0)

    def _arc(self, to: Point, line: str) -> list[Point]:
        (ax, ay), (bx, by) = self.at, to
        sign = 1 if self.mode == 3 else -1
        i, j, a = (re.search(k + r"([+-]?[\d.]+)", line) for k in "IJA")
        if i or j:
            cx, cy = ax + (self._length(i[1]) if i else 0), ay + (self._length(j[1]) if j else 0)
        elif a and to != self.at:
            r, half = self._length(a[1]), math.dist(self.at, to) / 2
            up = math.sqrt(max(0.0, r * r - half * half))
            ux, uy = (bx - ax) / (2 * half), (by - ay) / (2 * half)
            cx, cy = round((ax + bx) / 2 - sign * uy * up), round((ay + by) / 2 + sign * ux * up)
        else:
            return [to]
        radius = math.hypot(ax - cx, ay - cy)
        first = math.atan2(ay - cy, ax - cx)
        sweep = sign * ((sign * (math.atan2(by - cy, bx - cx) - first)) % (2 * math.pi)) or sign * 2 * math.pi
        count = max(2, min(360, math.ceil(abs(sweep) * math.sqrt(radius / 8_000 + 1))))
        turns = (first + sweep * k / count for k in range(1, count))
        return [*((round(cx + radius * math.cos(t)), round(cy + radius * math.sin(t))) for t in turns), to]

    def end_rout(self) -> None:
        path, self.path, self.down = self.path, [], False
        kept = path[:1] + [b for a, b in pairwise(path) if a != b]
        if kept:
            self._hit(tuple(kept))

    def _hit(self, path: tuple[Point, ...]) -> None:
        if len(self.out.hits) >= _MOST_HOLES:
            raise FileProblem("The file has more than half a million holes, which is more than CircuitForge can show.")
        size, plated = self.tools.get(self.tool or 0, (0.0, self.plated))
        if size <= 0:
            self.unknown.add(self.tool or 0)
            size = 100_000
        self.out.hits.append(Hit(path, round(size), plated))
