"""Reads the files of KiCad 6 and later.

KiCad writes nested lists in brackets, called s-expressions. This module turns
them into :class:`Node` trees, finds the files that belong together, and knows
the few notations that KiCad puts into names. What the elements mean is in
``kicad_board`` and ``kicad_sheet``.

Written from the published description of the format
(https://dev-docs.kicad.org/en/file-formats/) and from files of KiCad 6 to 10.
"""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .geometry import Point
from .project import ProjectError
from .units import MAX_COORD, mm

PROJECT, BOARD, SHEET = ".kicad_pro", ".kicad_pcb", ".kicad_sch"
SUFFIXES = (PROJECT, BOARD, SHEET)
#: Larger files are not from this world.
_LARGEST = 400_000_000
_DEEPEST = 200

_TOKEN = re.compile(r'"((?:[^"\\]|\\.)*)"|([()])|([^\s()"]+)', re.DOTALL)
_ESCAPE = re.compile(r"\\(.)", re.DOTALL)
_CODES = {"n": "\n", "r": "\r", "t": "\t"}


class Node:
    """``(name value value (child …) …)``"""

    __slots__ = ("children", "name", "values")

    def __init__(self) -> None:
        self.name = ""
        self.values: list[str] = []
        self.children: list[Node] = []

    def get(self, name: str) -> Node | None:
        return next((c for c in self.children if c.name == name), None)

    def all(self, *names: str) -> Iterator[Node]:
        return (c for c in self.children if c.name in names)

    def text(self, index: int = 0, default: str = "") -> str:
        return self.values[index] if index < len(self.values) else default

    def value(self, name: str, default: str = "") -> str:
        """The first value of a child."""
        child = self.get(name)
        return child.text(0, default) if child else default

    def flag(self, name: str, default: bool = False) -> bool:
        """``(hide yes)``, or the bare word ``hide`` of older versions."""
        child = self.get(name)
        if child is not None:
            return child.text(0, "yes") not in ("no", "false")
        return name in self.values or default

    def number(self, index: int = 0, default: float = 0.0) -> float:
        if index >= len(self.values):
            return default
        try:
            value = float(self.values[index])
        except ValueError:
            raise ProjectError(f"The file is damaged: “{self.values[index][:40]}” is not a number") from None
        if not math.isfinite(value):
            raise ProjectError("The file is damaged: it has a number without a limit")
        return value

    def length(self, index: int = 0, default: int = 0) -> int:
        if index >= len(self.values):
            return default
        value = mm(self.number(index))
        if abs(value) > MAX_COORD:
            raise ProjectError("The file is damaged: something lies far outside the board")
        return value

    def child_length(self, name: str, default: int = 0) -> int:
        child = self.get(name)
        return child.length(0, default) if child else default

    def point(self) -> Point:
        """A position with Y up; KiCad counts it downwards."""
        return (self.length(0), -self.length(1))

    def child_point(self, name: str) -> Point | None:
        child = self.get(name)
        return child.point() if child else None


def parse(text: str) -> Node:
    root = Node()
    stack = [root]
    fresh = False
    for match in _TOKEN.finditer(text):
        quoted, bracket, word = match.groups()
        if bracket == "(":
            node = Node()
            stack[-1].children.append(node)
            stack.append(node)
            if len(stack) > _DEEPEST:
                raise ProjectError("The file is damaged: its brackets are nested too deeply")
            fresh = True
            continue
        if bracket == ")":
            stack.pop()
            if not stack:
                raise ProjectError("The file is damaged: it has a closing bracket too many")
        else:
            if quoted is not None:
                word = _ESCAPE.sub(lambda m: _CODES.get(m[1], m[1]), quoted) if "\\" in quoted else quoted
            if fresh:
                stack[-1].name = word
            else:
                stack[-1].values.append(word)
        fresh = False
    if len(stack) != 1 or len(root.children) != 1:
        raise ProjectError("The file is damaged or incomplete: its brackets do not match")
    return root.children[0]


def read(path: Path, expected: str) -> Node:
    try:
        if path.stat().st_size > _LARGEST:
            raise ProjectError(f"{path.name} is too large")
        node = parse(path.read_text(encoding="utf-8-sig", errors="replace"))
    except OSError as exc:
        raise ProjectError(f"Could not open {path}: {exc.strerror or exc}") from exc
    except ProjectError as exc:
        raise ProjectError(f"{path.name}: {exc}") from exc
    if node.name != expected:
        raise ProjectError(f"{path.name} is not a KiCad file of the kind its name says")
    return node


def is_kicad(path: Path) -> bool:
    try:
        with path.open("rb") as file:
            start = file.read(2000).removeprefix(b"\xef\xbb\xbf").lstrip()
    except OSError:
        return False
    if re.match(rb"\(\s*(kicad_pcb|kicad_sch)\b", start):
        return True
    return path.suffix.lower() == PROJECT and start.startswith(b"{")


# -- the files of a project -----------------------------------------------------------------


@dataclass(slots=True)
class Files:
    """What belongs together. A project may have only a schematic or only a board."""

    name: str
    folder: Path
    settings: dict[str, Any] = field(default_factory=dict)
    board: Path | None = None
    #: root sheets; KiCad 10 allows several
    sheets: list[Path] = field(default_factory=list)
    #: set when the chosen file is one sheet of a larger project
    chosen_sheet: str = ""


def find_files(path: Path) -> Files:
    """The whole project that a file belongs to, whichever of its files was chosen."""
    folder, stem = path.parent, path.stem
    chosen = ""
    if path.suffix.lower() == SHEET and not (folder / f"{stem}{PROJECT}").is_file():
        projects = sorted(folder.glob(f"*{PROJECT}"))
        if len(projects) == 1 and path.resolve() in _all_sheets(folder / f"{projects[0].stem}{SHEET}"):
            stem, chosen = projects[0].stem, path.name
    files = Files(stem, folder, chosen_sheet=chosen)
    files.settings = _settings(folder / f"{stem}{PROJECT}")
    board, sheet = folder / f"{stem}{BOARD}", folder / f"{stem}{SHEET}"
    files.board = board if board.is_file() else None
    roots = setting(files.settings, "schematic", "top_level_sheets")
    names = [r.get("filename") for r in roots if isinstance(r, dict)] if isinstance(roots, list) else []
    files.sheets = [p for n in names if isinstance(n, str) and n.endswith(SHEET) and (p := folder / n).is_file()]
    if sheet.is_file() and sheet not in files.sheets:
        files.sheets.insert(0, sheet)
    if path.suffix.lower() == BOARD:
        files.board = path
    elif path.suffix.lower() == SHEET and not chosen and path not in files.sheets:
        files.sheets = [path]
    if not files.board and not files.sheets:
        raise ProjectError(
            f"{path.name} holds only settings. The schematic ({stem}{SHEET}) and the board ({stem}{BOARD}) belong"
            " beside it, but neither is there."
        )
    return files


def _settings(path: Path) -> dict[str, Any]:
    """A project without readable settings is still worth opening."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, RecursionError):
        return {}
    return raw if isinstance(raw, dict) else {}


def setting(settings: dict[str, Any], *path: str) -> Any:
    found: Any = settings
    for key in path:
        found = found.get(key) if isinstance(found, dict) else None
    return found


def _all_sheets(root: Path) -> set[Path]:
    """Every sheet file reached from a root, without reading more than the names."""
    found: set[Path] = set()
    todo = [root]
    while todo and len(found) < 500:
        path = todo.pop()
        try:
            real = path.resolve()
            if real in found:
                continue
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        found.add(real)
        for name in re.findall(r'\(property\s+"[^"]+"\s+"([^"]+\.kicad_sch)"', text):
            todo.append(path.parent / name)
    return found


# -- names ----------------------------------------------------------------------------------

_BRACES = {
    "slash": "/",
    "backslash": "\\",
    "lt": "<",
    "gt": ">",
    "colon": ":",
    "dblquote": '"',
    "quote": "'",
    "space": " ",
    "tab": " ",
    "return": " ",
    "bar": "|",
    "brace": "{",
}


def plain(name: str) -> str:
    """``A{slash}B`` is A/B."""
    return re.sub(r"\{(\w+)\}", lambda m: _BRACES.get(m[1], m[0]), name) if "{" in name else name


def readable(name: str) -> str:
    """The name as it is shown. ``A{slash}B`` is A/B, and ``~{RESET}`` has a bar over it, written /RESET here."""
    if name == "~":
        return ""
    name = plain(name)
    name = re.sub(r"~\{([^{}]*)\}", r"/\1", name)
    name = re.sub(r"[_^]\{([^{}]*)\}", r"\1", name)  # lowered and raised letters
    return " ".join(name.split())


_VECTOR = re.compile(r"^(.*)\[(\d+)\.\.(\d+)\](.*)$")
_GROUP = re.compile(r"^([^\s{}~]*)\{((?:[^{}]|~\{[^{}]*\})*)\}$")


def bus_members(name: str, aliases: dict[str, list[str]], depth: int = 0) -> list[str] | None:
    """The nets of a bus such as ``D[0..7]`` or ``USB{DP DM}``, or None for the name of a single net."""
    group = _GROUP.match(name)
    if group is None and (vector := _VECTOR.match(name)):
        first, last = int(vector[2]), int(vector[3])
        if abs(last - first) > 4096:
            return None
        step = 1 if last >= first else -1
        numbers = sorted(range(first, last + step, step))
        return [f"{vector[1]}{n}{vector[4]}" for n in numbers]
    if group is None or group[2] in _BRACES or depth > 5:
        return None
    prefix = f"{group[1]}." if group[1] else ""
    members: list[str] = []
    for part in re.split(r"[\s,]+", group[2].strip(" ,")):
        for item in aliases.get(part, [part]):
            members += [prefix + m for m in bus_members(item, aliases, depth + 1) or [item]]
    return members


def pin_numbers(text: str) -> list[str]:
    """``[1-3,A5]`` are the pads 1, 2, 3 and A5 on one pin."""
    if not (text.startswith("[") and text.endswith("]")):
        return [text]
    found: list[str] = []
    for part in text[1:-1].split(","):
        part = part.strip()
        span = re.match(r"^([A-Za-z]*)(\d+)-\1(\d+)$", part)
        if span and 0 <= int(span[3]) - int(span[2]) < 2000:
            found += [f"{span[1]}{n}" for n in range(int(span[2]), int(span[3]) + 1)]
        elif part:
            found.append(part)
    return found or [text]


# -- drawings -------------------------------------------------------------------------------

#: How far a line may leave the curve it stands for.
_CURVE = 500


def arc_points(start: Point, mid: Point, end: Point) -> list[Point]:
    """An arc through three points as a line. The ends are exact."""
    (ax, ay), (bx, by), (cx, cy) = start, mid, end
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    if d == 0:
        return [start, end] if start != end else [start]
    a2, b2, c2 = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    ux = (a2 * (by - cy) + b2 * (cy - ay) + c2 * (ay - by)) / d
    uy = (a2 * (cx - bx) + b2 * (ax - cx) + c2 * (bx - ax)) / d
    radius = math.hypot(ax - ux, ay - uy)
    if radius > 100 * MAX_COORD:
        return [start, end]
    first, middle, last = (math.atan2(y - uy, x - ux) for x, y in (start, mid, end))
    sweep = (last - first) % (2 * math.pi)
    if (middle - first) % (2 * math.pi) > sweep:
        sweep -= 2 * math.pi
    return _swept((ux, uy), radius, first, sweep, start, end)


def _swept(center: tuple[float, float], radius: float, first: float, sweep: float, a: Point, b: Point) -> list[Point]:
    step = 2 * math.acos(max(0.0, 1 - _CURVE / radius)) if radius > _CURVE else math.pi / 2
    count = max(2, min(360, math.ceil(abs(sweep) / step)))
    turns = (first + sweep * k / count for k in range(1, count))
    between = [(round(center[0] + radius * math.cos(t)), round(center[1] + radius * math.sin(t))) for t in turns]
    return [a, *between, b]


def arc_of(node: Node) -> list[Point]:
    start, end = node.child_point("start"), node.child_point("end")
    if start is None or end is None:
        return []
    if mid := node.child_point("mid"):
        return arc_points(start, mid, end)
    # Before KiCad 6: "start" is the centre, "end" the first point, and the angle runs clockwise.
    if angle := node.get("angle"):
        center, turn = start, -math.radians(angle.number())
        first = math.atan2(end[1] - center[1], end[0] - center[0])
        radius = math.dist(center, end)
        last = tuple(round(c + radius * f(first + turn)) for c, f in zip(center, (math.cos, math.sin), strict=True))
        return _swept(center, radius, first, turn, end, (last[0], last[1])) if radius else []
    return [start, end]


def curve_points(points: list[Point]) -> list[Point]:
    """A cubic Bézier curve as a line."""
    if len(points) != 4:
        return points
    found = []
    for k in range(17):
        t = k / 16
        weights = ((1 - t) ** 3, 3 * t * (1 - t) ** 2, 3 * t * t * (1 - t), t**3)
        x, y = (round(sum(w * p[i] for w, p in zip(weights, points, strict=True))) for i in (0, 1))
        found.append((x, y))
    return found


def point_list(node: Node | None) -> list[Point]:
    """The corners inside ``(pts …)``; arcs may stand between them."""
    found: list[Point] = []
    for child in node.children if node else ():
        found += [child.point()] if child.name == "xy" else arc_of(child) if child.name == "arc" else []
    return found


@dataclass(frozen=True, slots=True)
class Stroke:
    """A line, or a circle when there is one point and a radius."""

    points: tuple[Point, ...]
    radius: int = 0
    filled: bool = False


def stroke_of(node: Node) -> Stroke | None:
    """The shape of a drawing such as ``gr_line`` or ``fp_circle``. None for other elements."""
    kind = node.name.removeprefix("gr_").removeprefix("fp_")
    filled = node.value("fill") in ("solid", "yes") or (
        (fill := node.get("fill")) is not None and fill.value("type") == "outline"
    )
    if kind == "arc":
        points = arc_of(node)
    elif kind in ("poly", "polyline", "line", "bezier", "curve"):
        points = point_list(node.get("pts"))
        if kind in ("bezier", "curve"):
            points = curve_points(points)
        elif kind == "line":
            ends = (node.child_point("start"), node.child_point("end"))
            points = [p for p in ends if p is not None]
        elif kind == "poly" and points:
            points.append(points[0])
    elif kind in ("rect", "rectangle"):
        start, end = node.child_point("start") or (0, 0), node.child_point("end") or (0, 0)
        points = [start, (end[0], start[1]), end, (start[0], end[1]), start]
    elif kind == "circle":
        center = node.child_point("center") or (0, 0)
        if size := node.get("radius"):
            radius = size.length()
        else:
            radius = round(math.dist(center, node.child_point("end") or center))
        return Stroke((center,), radius, filled) if radius > 0 else None
    else:
        return None
    points = [p for i, p in enumerate(points) if i == 0 or p != points[i - 1]]
    return Stroke(tuple(points), 0, filled) if len(points) > 1 else None
