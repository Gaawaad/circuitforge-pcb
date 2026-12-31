"""Reads the files of Altium Designer, and of programs that share its formats.

A board (``.PcbDoc``) and a sheet (``.SchDoc``) are compound files, see
:mod:`ole`. Most of what they hold is written as records of named values,
``|RECORD=1|LOCATION.X=100|…``. The things there are many of on a board, such
as pads and tracks, are packed numbers instead; :mod:`altium_board` reads
those. A project (``.PrjPcb``) is a text file that lists the other files.

``docs/altium-format.md`` describes what is known about the formats.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path, PureWindowsPath

from .geometry import Point
from .ole import MAGIC, CompoundFile
from .project import ProjectError
from .strokes import swept

PROJECT, BOARD, SHEET = ".prjpcb", ".pcbdoc", ".schdoc"
SUFFIXES = (".PrjPcb", ".PcbDoc", ".SchDoc")
_MOST_BYTES = 400_000_000
_NUMBER = re.compile(r"\s*([-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?)\s*(mil|mm|in)?", re.IGNORECASE)
_NM = {"mil": 25_400.0, "mm": 1_000_000.0, "in": 25_400_000.0}


class Record(dict[str, str]):
    """One record. The names are in capitals, as older versions write them."""

    def text(self, key: str, default: str = "") -> str:
        return self.get(key, default)

    def number(self, key: str, default: float = 0.0) -> float:
        match = _NUMBER.match(self.get(key, ""))
        found = float(match[1]) if match else default
        return found if math.isfinite(found) and abs(found) < 1e12 else default

    def whole(self, key: str, default: int = 0) -> int:
        return round(self.number(key, default))

    def flag(self, key: str, default: bool = False) -> bool:
        return self[key].strip().upper() in ("T", "TRUE") if key in self else default

    def length(self, key: str, default: int = 0) -> int:
        """A length on the board in nanometres, such as ``7.874mil``."""
        match = _NUMBER.match(self.get(key, ""))
        if not match:
            return default
        return board_length(float(match[1]) * _NM[(match[2] or "mil").lower()] / 2.54)


def board_length(units: float) -> int:
    """Nanometres on the board from Altium's unit, 1/10000 mil. In steps of 10 nm, so that ends still meet."""
    if not math.isfinite(units) or abs(units) > 1e10:
        raise ProjectError("The file is damaged")
    return round(units * 0.254) * 10


def parse_record(data: bytes) -> Record:
    """``|NAME=value|…`` as a record. Values in UTF-8 win over their copies in the old character set."""
    found = Record()
    better: dict[str, str] = {}
    for part in data.rstrip(b"\0\r\n").split(b"|"):
        name, equals, value = part.partition(b"=")
        if not equals:
            continue
        key = name.strip().decode("latin-1").upper()
        if key.startswith("%UTF8%"):
            better[key[6:]] = value.decode("utf-8", "replace")
        else:
            found[key] = value.decode("cp1252", "replace")
    found.update(better)
    if found.get("UNICODE") == "EXISTS":
        for key in [k for k in found if k.startswith("UNICODE__")]:
            codes = [c for c in found[key].split(",") if c.strip().isdigit()]
            found[key[9:]] = "".join(chr(int(c)) for c in codes if int(c) < 0x110000)
    return found


def chunks(data: bytes, extra: int = 0) -> Iterator[tuple[int, bytes]]:
    """The records of a stream: a mark that is 0 for records of names and values, and the content.

    Some streams have ``extra`` bytes before each record.
    """
    at = extra
    while at + 4 <= len(data):
        size = int.from_bytes(data[at : at + 4], "little")
        size, mark = size & 0xFFFFFF, size >> 24
        at += 4
        if at + size > len(data):
            raise ProjectError("The file is damaged or incomplete")
        yield mark, data[at : at + size]
        at += size + extra


def records(data: bytes, extra: int = 0) -> list[Record]:
    return [parse_record(chunk) for mark, chunk in chunks(data, extra) if mark == 0]


def readable(name: str) -> str:
    r"""A name as it is shown. ``R\S\T\`` has a bar over it, which is written /RST here, as for KiCad."""
    if "\\" in name and (match := re.fullmatch(r"\\?((?:[^\\]\\)+)(.*)", name)):
        name = "/" + match[1].replace("\\", "") + match[2]
    return " ".join(name.replace("\\", "").split())


def outline(record: Record) -> list[Point]:
    """The corners of a board edge or a copper area. Arcs become short lines."""
    corners: list[tuple[Point, bool, Point, int, float, float]] = []
    while f"VX{len(corners)}" in record and len(corners) < 100_000:
        i = len(corners)
        corners.append(
            (
                (record.length(f"VX{i}"), record.length(f"VY{i}")),
                record.whole(f"KIND{i}") == 1,
                (record.length(f"CX{i}"), record.length(f"CY{i}")),
                record.length(f"R{i}"),
                record.number(f"SA{i}"),
                record.number(f"EA{i}"),
            )
        )
    points: list[Point] = []
    for i, (here, bent, center, radius, first, last) in enumerate(corners):
        after = corners[(i + 1) % len(corners)][0]
        points += bow(here, after, center, radius, first, last)[:-1] if bent and radius > 0 else [here]
    return points


def bow(a: Point, b: Point, center: Point, radius: int, first: float, last: float) -> list[Point]:
    """An edge from ``a`` to ``b`` along an arc that Altium gives counter-clockwise, in degrees."""
    sweep = (last - first) % 360 or 360.0

    def end(angle: float) -> tuple[float, float]:
        return (
            center[0] + radius * math.cos(math.radians(angle)),
            center[1] + radius * math.sin(math.radians(angle)),
        )

    if math.dist(a, end(first)) > math.dist(a, end(last)):  # runs the other way
        first, sweep = last, -sweep
    return swept(center, radius, math.radians(first), math.radians(sweep), a, b)


def open_compound(path: Path) -> CompoundFile:
    return CompoundFile(_read(path))


def _read(path: Path) -> bytes:
    try:
        if path.stat().st_size > _MOST_BYTES:
            raise ProjectError(f"{path.name} is too large")
        return path.read_bytes()
    except OSError as error:
        raise ProjectError(f"{path.name} cannot be read: {error.strerror or error}") from error


# -- sheets ------------------------------------------------------------------------------------


@dataclass(slots=True)
class SheetFile:
    """The records of a schematic sheet, without the header, so that ``OWNERINDEX`` counts from the first."""

    path: Path
    records: list[Record]
    #: records about signal harnesses, which count for themselves
    more: list[Record]


def read_sheet(path: Path) -> SheetFile:
    data = _read(path)
    try:
        if data.startswith(MAGIC):
            file = CompoundFile(data)
            found = records(file.read("FILEHEADER"))
            more = records(file.read("ADDITIONAL"))[1:]
        else:
            lines = data.removeprefix(b"\xef\xbb\xbf").splitlines()
            found = [parse_record(line) for line in lines if line.startswith(b"|")]
            more = []
            for i, record in enumerate(found[1:], 1):  # a second header starts the harnesses
                if "HEADER" in record:
                    found, more = found[:i], found[i + 1 :]
                    break
    except ProjectError as error:
        raise ProjectError(f"{path.name}: {error}") from error
    if not found or "SCHEMATIC" not in found[0].text("HEADER").upper():
        raise ProjectError(f"{path.name} is not an Altium schematic, or it is damaged")
    return SheetFile(path, found[1:], more)


# -- the files of a project ----------------------------------------------------------------------


@dataclass(slots=True)
class Files:
    name: str
    folder: Path
    board: Path | None = None
    sheets: list[Path] = field(default_factory=list)
    settings: Record = field(default_factory=Record)
    #: names in the project whose files are not there
    missing: list[str] = field(default_factory=list)
    boards: list[Path] = field(default_factory=list)
    #: names of parts on the board where the sheets have others, by the ids that lead to the part
    names: dict[str, str] = field(default_factory=dict)
    #: name of the file that was chosen, when it is only a part of the project
    chosen: str = ""


def is_altium(path: Path) -> bool:
    """Told by the content. The name only separates boards from sheets."""
    try:
        with path.open("rb") as file:
            start = file.read(4096)
    except OSError:
        return False
    ending = path.suffix.lower()
    if start.startswith(MAGIC):
        return ending in (BOARD, SHEET, ".cmpcbdoc", ".cspcbdoc")
    text = start.removeprefix(b"\xef\xbb\xbf").lstrip()
    if ending == PROJECT:
        return b"[Design]" in text
    if text.startswith(b"|HEADER=") and b"Schematic" in text.split(b"\n", 1)[0]:
        return True
    return ending == BOARD and text.startswith(b"|RECORD=")


def find_files(path: Path) -> Files:
    """The whole project that a file belongs to, whichever of its files was chosen."""
    ending = path.suffix.lower()
    if ending == PROJECT:
        files = _project(path)
        if not files.board and not files.sheets:
            raise ProjectError(
                f"{path.name} only lists the files of the project. The schematic and the board belong beside it, but"
                " none of them is there."
            )
        return files
    if ending != SHEET:
        ending = BOARD
    real = path.resolve()
    owners = []
    for folder in (path.parent, path.parent.parent):
        for project in sorted(_beside(folder, PROJECT)):
            files = _project(project)
            listed = [*files.sheets, *files.boards]
            if real in [p.resolve() for p in listed]:
                owners.append(files)
        if owners:
            break
    if len(owners) == 1:
        files = owners[0]
        if ending == BOARD:
            files.board = path
        elif len(files.sheets) > 1:
            files.chosen = path.name
        return files
    files = Files(path.stem, path.parent)
    partner = next((p for p in _beside(path.parent, SHEET if ending == BOARD else BOARD) if p.stem == path.stem), None)
    files.board, sheet = (path, partner) if ending == BOARD else (partner, path)
    files.sheets = [sheet] if sheet else []
    return files


def _beside(folder: Path, ending: str) -> list[Path]:
    try:
        return [p for p in folder.iterdir() if p.suffix.lower() == ending and p.is_file()]
    except OSError:
        return []


def _project(path: Path) -> Files:
    files = Files(path.stem, path.parent)
    section = ""
    names: list[str] = []
    for line in _lines(path):
        if line.startswith("["):
            section = line.strip("[]").upper()
            continue
        key, _, value = line.partition("=")
        if section == "DESIGN":
            files.settings.setdefault(key.strip().upper(), value.strip())
        elif section.startswith(("DOCUMENT", "DEVICESHEET")) and key.strip().upper() == "DOCUMENTPATH":
            names.append(value.strip())
    for name in dict.fromkeys(names):
        ending = PureWindowsPath(name).suffix.lower()
        if ending == ".annotation" and (found := _listed(path.parent, name)):
            files.names.update(_annotation(found))
        if ending not in (SHEET, BOARD):
            continue
        found = _listed(path.parent, name)
        if found is None:
            files.missing.append(PureWindowsPath(name).name)
        elif ending == SHEET:
            files.sheets.append(found)
        else:
            files.boards.append(found)
    if files.boards:
        files.board = files.boards[0]
    return files


def _lines(path: Path) -> list[str]:
    data = _read(path).removeprefix(b"\xef\xbb\xbf")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        text = data.decode("cp1252", "replace")
    return [line.strip() for line in text.splitlines()]


def _annotation(path: Path) -> dict[str, str]:
    """``UniqueID3`` and ``PhysicalDesignator3`` belong together."""
    found: dict[str, dict[str, str]] = {"UNIQUEID": {}, "PHYSICALDESIGNATOR": {}}
    for line in _lines(path):
        if match := re.match(r"(UniqueID|PhysicalDesignator)(\d+)=(.*)$", line, re.IGNORECASE):
            found[match[1].upper()][match[2]] = match[3].strip()
    names = found["PHYSICALDESIGNATOR"]
    return {key.strip("\\"): names[n] for n, key in found["UNIQUEID"].items() if names.get(n)}


def _listed(folder: Path, name: str) -> Path | None:
    """A file of the project. One from another drive or computer is looked for beside the project only."""
    wanted = PureWindowsPath(name)
    parts = (wanted.name,) if wanted.drive or wanted.root else wanted.parts
    for tail in (parts, parts[-1:]):
        at: Path | None = folder
        for part in tail:
            assert at is not None
            if part == "..":
                at = at.parent
                continue
            try:
                exact = at / part
                at = exact if exact.exists() else next(p for p in at.iterdir() if p.name.lower() == part.lower())
            except (OSError, StopIteration):
                at = None
                break
        if at is not None and at.is_file():
            return at
    return None
