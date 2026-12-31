"""Reads Gerber files (RS-274X, X2 and X3) of any program.

:func:`read_gerber` turns the text into :class:`Mark` objects in the order in
which the file draws them. :meth:`Drawing.pieces` works out what is left on the
layer at the end, with everything that was drawn "clear" taken away again.
Lengths are whole nanometres, as everywhere in the core.

The commands that the current standard calls deprecated are read too, because
older programs still write them.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from . import areas
from .areas import Ring
from .geometry import BBox, Point, bbox_of, bbox_union
from .zones import Piece

MM, INCH = 1_000_000, 25_400_000
#: How far a line may leave the curve it stands for.
_CURVE = 1_000
_MOST_MARKS = 1_000_000
_FAR = 10_000_000_000  # ten metres: nothing in a real file is out there


class FileProblem(Exception):
    """The file cannot be read. The message is for the user."""


@dataclass(frozen=True, slots=True)
class Mark:
    """One thing that the file draws. ``dark`` is False for what it takes away again."""

    kind: str  # "line", "flash" or "area"
    dark: bool = True
    #: the line that the pen follows, or where the stamp is put
    path: tuple[Point, ...] = ()
    #: of a round pen
    width: int = 0
    #: filled rings; holes run clockwise. Empty for a line of a round pen.
    rings: tuple[tuple[Point, ...], ...] = ()
    net: str = ""
    ref: str = ""
    pin: str = ""
    use: str = ""

    @property
    def bbox(self) -> BBox:
        if self.rings:
            return bbox_of(p for ring in self.rings for p in ring)
        return bbox_of(self.path, self.width // 2)


@dataclass(slots=True)
class Drawing:
    marks: list[Mark] = field(default_factory=list)
    #: file attributes, such as "FileFunction": ("Copper", "L1", "Top")
    attributes: dict[str, tuple[str, ...]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)
    _pieces: list[Piece] | None = None

    def note(self, text: str) -> None:
        if text not in self.notes:
            self.notes.append(text)

    @property
    def bbox(self) -> BBox | None:
        return bbox_union(m.bbox for m in self.marks if m.dark)

    def rings(self) -> list[Ring]:
        """The areas that are dark at the end, as rings; holes run clockwise."""
        done: list[Ring] = []
        for dark, group in _runs(self.marks):
            made = _covered(group)
            done = areas.union(done, made) if dark else areas.minus(done, made)
        return done

    def pieces(self) -> list[Piece]:
        if self._pieces is None:
            self._pieces = areas.pieces(self.rings())
        return self._pieces


def _runs(marks: list[Mark]) -> Iterator[tuple[bool, list[Mark]]]:
    start = 0
    for i in range(1, len(marks) + 1):
        if i == len(marks) or marks[i].dark is not marks[start].dark:
            yield marks[start].dark, marks[start:i]
            start = i


def _covered(marks: list[Mark]) -> list[Ring]:
    pens: dict[int, list[Ring]] = {}
    found: list[Ring] = []
    for mark in marks:
        if mark.rings:
            found += mark.rings
        elif mark.path:
            pens.setdefault(mark.width, []).append(mark.path)
    for width, paths in pens.items():
        found += areas.lines(paths, width)
    return found


# -- shapes of apertures -------------------------------------------------------------------


def circle(diameter: float, center: tuple[float, float] = (0, 0)) -> list[Point]:
    r = diameter / 2
    step = 2 * math.acos(max(0.0, 1 - _CURVE / r)) if r > _CURVE else math.pi / 2
    count = min(180, max(8, math.ceil(2 * math.pi / step)))
    # Half of the error outside and half inside keeps the area right.
    r += min(_CURVE, r) / 2 * (count > 8)
    turns = (2 * math.pi * k / count for k in range(count))
    return [(round(center[0] + r * math.cos(t)), round(center[1] + r * math.sin(t))) for t in turns]


def _box(width: float, height: float, x: float = 0, y: float = 0) -> list[Point]:
    x0, y0, x1, y1 = round(x - width / 2), round(y - height / 2), round(x + width / 2), round(y + height / 2)
    return [(x0, y0), (x1, y0), (x1, y1), (x0, y1)]


def _polygon(diameter: float, corners: int, turn: float, x: float = 0, y: float = 0) -> list[Point]:
    angles = (math.radians(turn) + 2 * math.pi * k / corners for k in range(corners))
    return [(round(x + diameter / 2 * math.cos(a)), round(y + diameter / 2 * math.sin(a))) for a in angles]


def _hull(points: Sequence[Point]) -> list[Point]:
    ordered = sorted(set(points))
    if len(ordered) < 3:
        return ordered

    def half(source: Sequence[Point]) -> list[Point]:
        made: list[Point] = []
        for p in source:
            while len(made) > 1 and (
                (made[-1][0] - made[-2][0]) * (p[1] - made[-2][1]) <= (made[-1][1] - made[-2][1]) * (p[0] - made[-2][0])
            ):
                made.pop()
            made.append(p)
        return made[:-1]

    return half(ordered) + half(ordered[::-1])


@dataclass(slots=True)
class _Aperture:
    rings: list[Ring] = field(default_factory=list)
    #: a solid circle of this size, which draws lines with round ends
    round: float | None = None
    #: a block of marks instead of a shape
    block: list[Mark] | None = None
    use: str = ""


@dataclass(frozen=True, slots=True)
class _Turned:
    """How apertures are placed at the moment: %LM, %LR and %LS."""

    mirror_x: bool = False
    mirror_y: bool = False
    turn: float = 0.0
    scale: float = 1.0

    @property
    def plain(self) -> bool:
        return self == _Turned()

    def place(self, points: Ring, at: Point) -> tuple[Point, ...]:
        if self.plain:
            return tuple((x + at[0], y + at[1]) for x, y in points)
        c, s = math.cos(math.radians(self.turn)), math.sin(math.radians(self.turn))
        made = []
        for x, y in points:
            u = (-x if self.mirror_x else x) * self.scale
            v = (-y if self.mirror_y else y) * self.scale
            made.append((round(u * c - v * s + at[0]), round(u * s + v * c + at[1])))
        # A mirrored ring runs the other way round.
        return tuple(made[::-1]) if self.mirror_x != self.mirror_y else tuple(made)


# -- macros --------------------------------------------------------------------------------

_NUMBER = re.compile(r"\d+\.?\d*|\.\d+")


def _value(text: str, variables: dict[int, float]) -> float:
    """A sum such as ``$1+0.5x$2``."""
    text = re.sub(r"\s", "", text)
    pos = 0

    def atom(depth: int) -> float:
        nonlocal pos
        if depth > 50 or pos >= len(text):
            raise ValueError(text)
        c = text[pos]
        if c in "+-":
            pos += 1
            v = atom(depth + 1)
            return -v if c == "-" else v
        if c == "(":
            pos += 1
            v = total(depth + 1)
            if text[pos : pos + 1] != ")":
                raise ValueError(text)
            pos += 1
            return v
        if c == "$":
            pos += 1
        found = _NUMBER.match(text, pos)
        if not found:
            raise ValueError(text)
        pos = found.end()
        return variables.get(int(found[0]), 0.0) if c == "$" else float(found[0])

    def product(depth: int) -> float:
        nonlocal pos
        v = atom(depth)
        while text[pos : pos + 1] in ("x", "X", "/"):
            divide = text[pos] == "/"
            pos += 1
            w = atom(depth)
            if divide and w == 0:
                raise ValueError(text)
            v = v / w if divide else v * w
        return v

    def total(depth: int) -> float:
        nonlocal pos
        v = product(depth)
        while text[pos : pos + 1] in ("+", "-"):
            sign = 1 if text[pos] == "+" else -1
            pos += 1
            v += sign * product(depth)
        return v

    result = total(0)
    if pos != len(text) or not math.isfinite(result):
        raise ValueError(text)
    return result


def _macro(body: list[str], given: list[float], unit: int) -> list[Ring]:
    variables = dict(enumerate(given, 1))
    done: list[Ring] = []
    for line in body:
        if line.startswith("0"):
            continue  # a comment
        if line.startswith("$"):
            name, _, source = line.partition("=")
            variables[int(name[1:])] = _value(source, variables)
            continue
        code, *rest = line.split(",")
        v = [_value(r, variables) for r in rest if r.strip()]
        for exposure, turn, rings in _primitive(int(code), v, unit):
            if turn:
                rings = [_Turned(turn=turn).place(r, (0, 0)) for r in rings]
            rings = [areas.left_turning(r) for r in rings]
            done = areas.union(done, rings) if exposure else areas.minus(done, rings)
    return done


def _primitive(code: int, v: list[float], unit: int) -> Iterator[tuple[bool, float, list[Ring]]]:
    def mm(i: int) -> float:
        value = v[i] * unit
        if abs(value) > _FAR:
            raise ValueError(value)
        return value

    def turn(i: int) -> float:
        return v[i] if len(v) > i else 0.0

    if code == 1:
        yield bool(v[0]), turn(4), [circle(mm(1), (mm(2), mm(3)))]
    elif code in (2, 20):
        (ax, ay), (bx, by), half = (mm(2), mm(3)), (mm(4), mm(5)), mm(1) / 2
        length = math.hypot(bx - ax, by - ay)
        if length:
            nx, ny = -(by - ay) / length * half, (bx - ax) / length * half
            ring = [(ax + nx, ay + ny), (bx + nx, by + ny), (bx - nx, by - ny), (ax - nx, ay - ny)]
            yield bool(v[0]), turn(6), [[(round(x), round(y)) for x, y in ring]]
    elif code == 21:
        yield bool(v[0]), turn(5), [_box(mm(1), mm(2), mm(3), mm(4))]
    elif code == 22:
        yield bool(v[0]), turn(5), [_box(mm(1), mm(2), mm(3) + mm(1) / 2, mm(4) + mm(2) / 2)]
    elif code == 4:
        count = int(v[1]) + 1
        if not 3 <= count <= 10_000 or len(v) < 2 + 2 * count:
            raise ValueError(count)
        yield bool(v[0]), turn(2 + 2 * count), [[(round(mm(2 + 2 * k)), round(mm(3 + 2 * k))) for k in range(count)]]
    elif code == 5:
        yield bool(v[0]), turn(5), [_polygon(mm(4), max(3, min(100, int(v[1]))), 0, mm(2), mm(3))]
    elif code == 6:
        at, size = (mm(0), mm(1)), mm(2)
        moire: list[Ring]
        for _ in range(max(0, min(100, int(v[5])))):
            if size <= 0:
                break
            inner = size - 2 * mm(3)
            moire = areas.minus([circle(size, at)], [circle(inner, at)] if inner > 0 else [])
            yield True, turn(8), moire
            size = inner - 2 * mm(4)
        yield True, turn(8), [_box(mm(7), mm(6), *at)]
        yield True, turn(8), [_box(mm(6), mm(7), *at)]
    elif code == 7:
        at, outer, gap = (mm(0), mm(1)), mm(2), mm(4)
        away: list[Ring] = [_box(2 * outer, gap, *at), _box(gap, 2 * outer, *at)] if gap > 0 else []
        if mm(3) > 0:
            away.append(circle(mm(3), at))
        yield True, turn(5), areas.minus([circle(outer, at)], areas.union(away))


# -- the file ------------------------------------------------------------------------------

_WORD = re.compile(r"([GDMNXYIJ])\s*([+-]?[\d.]+)")
_START = re.compile(r"%\s*(?:FS|MO|AD|AM|LP|TF|IP|IN)")


def is_gerber(text: str) -> bool:
    head = text[:20_000]
    return "*" in head and bool(
        _START.search(head) or (re.search(r"G04[^*]*\*", head) and re.search(r"D0?[123]\*", head))
    )


def read_gerber(text: str) -> Drawing:
    """Raises :class:`FileProblem` when nothing useful can be read."""
    reader = _Reader()
    try:
        reader.run(text)
    except (ValueError, IndexError, OverflowError, ZeroDivisionError, RecursionError) as error:
        raise FileProblem("The file is damaged, or it is not a Gerber file.") from error
    return reader.out


class _Reader:
    def __init__(self) -> None:
        self.out = Drawing()
        self.marks = self.out.marks
        self.unit = 0
        self.digits: tuple[int, int] | None = None
        self.trailing = False  # trailing zeros are left out
        self.relative = False
        self.apertures: dict[int, _Aperture] = {}
        self.macros: dict[str, list[str]] = {}
        self.aperture: _Aperture | None = None
        self.at: Point = (0, 0)
        self.operation = 0
        self.mode = 1  # G01, G02 or G03
        self.quadrant = False
        self.region: list[list[Point]] | None = None
        self.dark, self.turned = True, _Turned()
        self.negative = False
        self.attributes: dict[str, tuple[str, ...]] = {}
        #: outer lists of marks while a block or a repeated part is open
        self.open: list[tuple[list[Mark], Callable[[list[Mark]], None]]] = []
        self.count = 0
        self.ended = False

    def run(self, text: str) -> None:
        pos = 0
        while pos < len(text) and not self.ended:
            c = text[pos]
            if c.isspace() or c == "*":
                pos += 1
            elif c == "%":
                end = text.find("%", pos + 1)
                end = len(text) if end < 0 else end
                self._extended(text[pos + 1 : end])
                pos = end + 1
            else:
                stop = text.find("*", pos)
                percent = text.find("%", pos)
                if stop < 0 or (0 <= percent < stop and not text.startswith("G04", pos)):
                    stop = percent if percent >= 0 else len(text)
                self._word(text[pos:stop])
                pos = stop + (text[stop : stop + 1] == "*")
        self._end_region()
        while self.open:
            self._close()
        if not self.ended:
            self.out.note("The file ends too early, so a part of the layer may be missing.")
        if self.negative:
            self.out.note("The whole layer is stored as a negative. It is shown as it is drawn.")

    # -- output

    def _add(self, mark: Mark) -> None:
        self.count += 1
        if self.count > _MOST_MARKS:
            raise FileProblem("The file draws more than a million things, which is more than CircuitForge can show.")
        self.marks.append(mark)

    def _begin(self, done: Callable[[list[Mark]], None]) -> None:
        if len(self.open) > 20:
            raise ValueError("too deep")
        self.open.append((self.marks, done))
        self.marks = []

    def _close(self) -> None:
        made = self.marks
        self.marks, done = self.open.pop()
        done(made)

    def _names(self) -> dict[str, Any]:
        get = self.attributes.get
        pin = get(".P", ())
        return {
            "net": ", ".join(n for n in get(".N", ()) if n and n != "N/C"),
            "ref": pin[0] if pin else (get(".C", ("",)) or ("",))[0],
            "pin": pin[1] if len(pin) > 1 else "",
            "use": (self.aperture.use if self.aperture else "") or "",
        }

    # -- %...%

    def _extended(self, body: str) -> None:
        commands = [c.strip().replace("\n", "").replace("\r", "") for c in body.split("*")]
        commands = [c for c in commands if c]
        if commands and commands[0].startswith("AM"):
            self.macros[commands[0][2:].strip()] = commands[1:]
            return
        for command in commands:
            handler = getattr(self, f"_x_{command[:2].lower()}", None)
            if handler:
                handler(command[2:])
            elif command[:1] in "GDXYM":
                self._word(command)

    def _x_fs(self, rest: str) -> None:
        self.trailing = "T" in rest[:2]
        self.relative = "I" in rest[:2]
        found = re.search(r"X(\d)(\d)", rest)
        if not found:
            raise ValueError(rest)
        self.digits = (int(found[1]), int(found[2]))

    def _x_mo(self, rest: str) -> None:
        self.unit = INCH if rest.startswith("IN") else MM

    def _x_ad(self, rest: str) -> None:
        found = re.match(r"D(\d+)([^,]+)(?:,(.*))?$", rest)
        if not found:
            raise ValueError(rest)
        name, unit = found[2].strip(), self._unit()
        v = [float(p) for p in re.split(r"[X,]", found[3])] if found[3] else []
        if any(abs(x * unit) > _FAR or not math.isfinite(x) for x in v):
            raise ValueError(rest)
        made = _Aperture(use=",".join(self.attributes.get(".AperFunction", ())))
        hole: float = 0
        size = [x * unit for x in v]
        if name in self.macros:
            try:
                made.rings = _macro(self.macros[name], v, unit)
            except (ValueError, IndexError):
                self.out.note(f"The shape {name} could not be read. What is drawn with it is missing.")
        elif name == "C":
            hole = size[1] if len(size) > 1 else 0
            made.rings = [circle(size[0])] if size[0] > 0 else []
            made.round = size[0] if not hole else None
        elif name in ("R", "O"):
            w, h = size[0], size[1] if len(size) > 1 else size[0]
            hole = size[2] if len(size) > 2 else 0
            if name == "R":
                made.rings = [_box(w, h)] if w > 0 and h > 0 else []
            elif min(w, h) > 0:
                dx, dy = max(0.0, w - h) / 2, max(0.0, h - w) / 2
                d = min(w, h)
                made.rings = [_hull(circle(d, (-dx, -dy)) + circle(d, (dx, dy)))]
        elif name == "P":
            corners = max(3, min(100, int(v[1])))
            hole = size[3] if len(size) > 3 else 0
            made.rings = [_polygon(size[0], corners, v[2] if len(v) > 2 else 0)]
        else:
            self.out.note(f"The shape {name} is not defined in the file. What is drawn with it is missing.")
        if hole > 0:
            made.rings = areas.minus(made.rings, [circle(hole)])
        self.apertures[int(found[1])] = made

    def _x_ab(self, rest: str) -> None:
        if not rest:
            if self.open:
                self._close()
            return
        code = int(rest.lstrip("D"))

        def done(marks: list[Mark]) -> None:
            self.apertures[code] = _Aperture(block=marks)

        self._begin(done)

    def _x_sr(self, rest: str) -> None:
        if self.open and getattr(self.open[-1][1], "repeats", False):
            self._close()
        found = re.match(r"X(\d+)Y(\d+)(?:I([\d.+-]+))?(?:J([\d.+-]+))?", rest)
        if not found or found[1] == found[2] == "1":
            return
        nx, ny = int(found[1]), int(found[2])
        dx, dy = (round(float(g or 0) * self._unit()) for g in found.groups()[2:])

        def done(marks: list[Mark]) -> None:
            for i in range(nx):
                for j in range(ny):
                    for mark in marks:
                        self._add(_moved(mark, (i * dx, j * dy)))

        done.repeats = True  # type: ignore[attr-defined]
        self._begin(done)

    def _x_lp(self, rest: str) -> None:
        self.dark = not rest.startswith("C")

    def _x_lm(self, rest: str) -> None:
        self.turned = replace(self.turned, mirror_x="X" in rest, mirror_y="Y" in rest)

    def _x_lr(self, rest: str) -> None:
        self.turned = replace(self.turned, turn=float(rest))

    def _x_ls(self, rest: str) -> None:
        scale = float(rest)
        if not 0 < scale < 1e6:
            raise ValueError(rest)
        self.turned = replace(self.turned, scale=scale)

    def _x_ip(self, rest: str) -> None:
        self.negative = rest.startswith("NEG")

    def _x_as(self, rest: str) -> None:
        self._old(rest not in ("AXBY", ""))

    def _x_ir(self, rest: str) -> None:
        self._old(float(rest or 0) != 0)

    def _x_mi(self, rest: str) -> None:
        self._old("1" in rest)

    def _x_of(self, rest: str) -> None:
        self._old(bool(re.search(r"[1-9]", rest)))

    def _x_sf(self, rest: str) -> None:
        self._old(any(float(n) != 1 for n in re.findall(r"[\d.]+", rest)))

    def _old(self, used: bool) -> None:
        if used:
            self.out.note("The file moves, turns or stretches the whole layer in an outdated way, which was ignored.")

    def _x_tf(self, rest: str) -> None:
        name, *values = (_plain(p) for p in rest.split(","))
        self.out.attributes[name.lstrip(".")] = tuple(values)

    def _x_ta(self, rest: str) -> None:
        name, *values = (_plain(p) for p in rest.split(","))
        self.attributes[name] = tuple(values)

    _x_to = _x_ta

    def _x_td(self, rest: str) -> None:
        if rest:
            self.attributes.pop(rest, None)
        else:
            self.attributes.clear()

    # -- words

    def _unit(self) -> int:
        if not self.unit:
            self.unit = INCH
            self.out.note("The file does not say its unit. Inches were assumed, so check the size.")
        return self.unit

    def _length(self, text: str) -> int:
        value: float
        if "." in text:
            value = float(text)
        else:
            if self.digits is None:
                self.digits = (2, 4)
                self.out.note("The file does not say how its numbers are written, so check the size.")
            whole, places = self.digits
            sign, digits = (-1 if text[0] == "-" else 1), text.lstrip("+-")
            if self.trailing:
                digits = digits.ljust(whole + places, "0")
            value = sign * int(digits) / 10**places
        made = round(value * self._unit())
        if abs(made) > _FAR:
            raise ValueError(text)
        return made

    def _word(self, text: str) -> None:
        if text.startswith(("G04", "G4 ")):
            comment = text[3:].strip()
            if comment.startswith("#@!"):  # attributes for programs that do not know X2
                self._extended(comment[3:].strip())
            return
        numbers: dict[str, int] = {}
        operation, moved = 0, False
        for letter, value in _WORD.findall(text):
            if letter == "G":
                self._g(int(float(value)))
            elif letter == "D":
                code = int(float(value))
                if code >= 10:
                    self.aperture = self.apertures.get(code)
                    if self.aperture is None:
                        self.out.note(f"The file uses shape D{code} without saying what it is.")
                else:
                    operation = code
            elif letter == "M":
                self.ended = self.ended or int(float(value)) in (0, 2, 30)
            elif letter in "XYIJ":
                numbers[letter] = self._length(value)
                moved = True
        if operation:
            self.operation = operation
        elif not moved:
            return
        x, y = numbers.get("X"), numbers.get("Y")
        if self.relative:
            to = (self.at[0] + (x or 0), self.at[1] + (y or 0))
        else:
            to = (self.at[0] if x is None else x, self.at[1] if y is None else y)
        if self.operation == 1:
            self._draw(to, numbers.get("I", 0), numbers.get("J", 0))
        elif self.operation == 2 and self.region is not None:
            self.region.append([to])
        elif self.operation == 3:
            self._flash(to)
        self.at = to

    def _g(self, code: int) -> None:
        if code in (1, 2, 3):
            self.mode = code
        elif code == 36:
            self.region = [[self.at]]
        elif code == 37:
            self._end_region()
        elif code in (74, 75):
            self.quadrant = code == 74
        elif code in (70, 71):
            self.unit = INCH if code == 70 else MM
        elif code in (90, 91):
            self.relative = code == 91

    def _end_region(self) -> None:
        contours, self.region = self.region, None
        # Each contour counts, whichever way round it runs.
        rings = [tuple(areas.left_turning(c)) for c in contours or () if len(c) > 2]
        if rings:
            self._add(Mark("area", self.dark, rings=tuple(rings), **self._names()))

    def _draw(self, to: Point, i: int, j: int) -> None:
        path = [self.at, to] if self.mode == 1 else self._arc(to, i, j)
        if self.region is not None:
            self.region[-1] += path[1:]
            return
        pen = self.aperture
        if pen is None:
            self.out.note("Something is drawn without a shape, so it is missing.")
            return
        names = self._names()
        if pen.round is not None:
            # Lines that follow each other become one.
            width = round(pen.round * self.turned.scale)
            last = self.marks[-1] if self.marks else None
            if (
                last is not None
                and last.kind == "line"
                and not last.rings
                and last.path[-1] == path[0]
                and (last.dark, last.width, last.net) == (self.dark, width, names["net"])
                and len(last.path) < 200
            ):
                self.marks[-1] = replace(last, path=last.path + tuple(path[1:]))
                return
            self._add(Mark("line", self.dark, tuple(path), width, **names))
            return
        corners = [p for ring in pen.rings for p in ring]
        if not corners:
            return
        for a, b in zip(path, path[1:], strict=False):
            ring = _hull([*self.turned.place(corners, a), *self.turned.place(corners, b)])
            self._add(Mark("line", self.dark, (a, b), rings=(tuple(ring),), **names))

    def _arc(self, to: Point, i: int, j: int) -> list[Point]:
        (ax, ay), clockwise = self.at, self.mode == 2
        choices = [(i, j)]
        if self.quadrant:
            choices = [(i, j), (-i, j), (i, -j), (-i, -j)]
        best: tuple[float, float, float, float, float] | None = None
        for di, dj in choices:
            cx, cy = ax + di, ay + dj
            first = math.atan2(ay - cy, ax - cx)
            sweep = math.atan2(to[1] - cy, to[0] - cx) - first
            sweep = -(-sweep % (2 * math.pi)) if clockwise else sweep % (2 * math.pi)
            if to == self.at:
                sweep = 0.0 if self.quadrant else (-2 * math.pi if clockwise else 2 * math.pi)
            if self.quadrant and abs(sweep) > math.pi / 2 + 0.01:
                continue
            off = abs(math.hypot(ax - cx, ay - cy) - math.hypot(to[0] - cx, to[1] - cy))
            if best is None or off < best[0]:
                best = (off, cx, cy, first, sweep)
        if best is None:
            return [self.at, to]
        _, mx, my, first, sweep = best
        r0, r1 = math.hypot(ax - mx, ay - my), math.hypot(to[0] - mx, to[1] - my)
        radius = max(r0, r1)
        if min(r0, r1) < 1:
            return [self.at, to]  # an arc without a centre: some files forget to go back to straight lines
        step = 2 * math.acos(max(0.0, 1 - _CURVE / radius)) if radius > _CURVE else math.pi / 2
        count = max(1, min(720, math.ceil(abs(sweep) / step)))
        made = [self.at]
        for k in range(1, count):
            r, t = r0 + (r1 - r0) * k / count, first + sweep * k / count
            made.append((round(mx + r * math.cos(t)), round(my + r * math.sin(t))))
        return [*made, to]

    def _flash(self, at: Point) -> None:
        stamp = self.aperture
        if stamp is None:
            self.out.note("Something is drawn without a shape, so it is missing.")
            return
        if stamp.block is not None:
            for mark in stamp.block:
                rings = tuple(self.turned.place(r, at) for r in mark.rings)
                path = self.turned.place(mark.path, at)
                width = round(mark.width * self.turned.scale)
                # Drawing a block "clear" turns it around.
                self._add(replace(mark, dark=mark.dark is self.dark, rings=rings, path=path, width=width))
            return
        rings = tuple(self.turned.place(r, at) for r in stamp.rings)
        if rings:
            # The size of a round stamp is kept, because drill files in Gerber form need it.
            width = round((stamp.round or 0) * self.turned.scale)
            self._add(Mark("flash", self.dark, (at,), width, rings, **self._names()))


def _moved(mark: Mark, by: Point) -> Mark:
    if by == (0, 0):
        return mark
    x, y = by
    return replace(
        mark,
        path=tuple((px + x, py + y) for px, py in mark.path),
        rings=tuple(tuple((px + x, py + y) for px, py in ring) for ring in mark.rings),
    )


def _plain(text: str) -> str:
    r"""Undoes ``\u00B5`` and the older ``\00B5``."""
    return re.sub(r"\\u?([0-9A-Fa-f]{4})", lambda m: chr(int(m[1], 16)), text.strip())
