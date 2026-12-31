"""Production files of a board: finds, reads and names the layers of a set.

The files may be separate, in a folder, or in a ZIP or TAR archive, which is
never unpacked to the disk. A layer is recognised by what the file says about
itself (Gerber X2, the Gerber job file) and otherwise by its name, because
every program has its own names.
"""

from __future__ import annotations

import gzip
import io
import json
import re
import tarfile
import zipfile
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from itertools import pairwise
from pathlib import Path, PurePosixPath

from . import areas
from .areas import Ring
from .drill_read import DrillFile, Hit, NumberFormat, is_drill, read_drill
from .fabrication import COPPER, Fab, layer_art
from .fabrication import holes as board_holes
from .geometry import BBox, Point, Shape, bbox_of, bbox_union, point_in_polygon, swept_outline
from .gerber_read import INCH, MM, Drawing, FileProblem, Mark, circle, is_gerber, read_gerber
from .model import INNER_LAYERS, Board
from .ops import OperationError
from .zones import Piece

#: Files that are read from one archive or folder. The limits keep a prepared archive from filling the memory.
_MOST_FILES = 400
_LARGEST = 100_000_000
_LARGEST_SET = 400_000_000
ARCHIVES = (".zip", ".tgz", ".tar", ".tar.gz", ".gz")


@dataclass(frozen=True, slots=True)
class Role:
    """What a layer is for."""

    kind: str  # "copper", "mask", "paste", "silk", "outline", "drill", "drawing" or "unknown"
    side: str = ""  # "top", "bottom" or "inner"
    number: int = 0  # of an inner layer, counted from the top copper as 1
    plated: bool | None = None

    @property
    def title(self) -> str:
        side = self.side.capitalize()
        if self.kind == "copper":
            return (
                f"Inner copper {self.number - 1 if self.number > 1 else ''}".strip()
                if self.side == "inner"
                else f"{side} copper"
            )
        if self.kind == "drill":
            return {None: "Holes", True: "Plated holes", False: "Holes without copper"}[self.plated]
        names = {"mask": "solder mask", "paste": "solder paste", "silk": "silkscreen", "outline": "board outline"}
        name = names.get(self.kind, "drawing" if self.kind == "drawing" else "unknown layer")
        return f"{side} {name}".strip().capitalize() if side else name.capitalize()

    @property
    def order(self) -> tuple[int, int]:
        """From the top of the board to the bottom."""
        places = [
            ("drill", ""), ("outline", ""), ("silk", "top"), ("paste", "top"), ("mask", "top"), ("copper", "top"),
            ("copper", "inner"), ("copper", "bottom"), ("mask", "bottom"), ("paste", "bottom"), ("silk", "bottom"),
        ]  # fmt: skip
        key = (self.kind, self.side)
        return (places.index(key) if key in places else len(places), self.number)

    @property
    def fab(self) -> Fab | None:
        """The layer of a CircuitForge board that it corresponds to."""
        if self.kind == "copper" and self.side == "inner":
            return COPPER[INNER_LAYERS[self.number - 2]] if 2 <= self.number < len(INNER_LAYERS) + 2 else None
        return _FABS.get((self.kind, self.side))


_FABS = {
    ("copper", "top"): Fab.TOP_COPPER,
    ("copper", "bottom"): Fab.BOTTOM_COPPER,
    ("mask", "top"): Fab.TOP_MASK,
    ("mask", "bottom"): Fab.BOTTOM_MASK,
    ("paste", "top"): Fab.TOP_PASTE,
    ("paste", "bottom"): Fab.BOTTOM_PASTE,
    ("silk", "top"): Fab.TOP_SILK,
    ("silk", "bottom"): Fab.BOTTOM_SILK,
    ("outline", ""): Fab.PROFILE,
}
UNKNOWN, DRAWING, OUTLINE = Role("unknown"), Role("drawing"), Role("outline")


@dataclass(slots=True)
class FabLayer:
    name: str  # of the file
    role: Role
    drawing: Drawing | None = None
    holes: list[Hit] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    _pieces: list[Piece] | None = None

    @property
    def bbox(self) -> BBox | None:
        if self.drawing:
            return self.drawing.bbox
        return bbox_union(h.bbox for h in self.holes)

    def pieces(self) -> list[Piece]:
        """What to show: the dark areas, or the holes."""
        if self._pieces is None:
            if self.drawing and self.role.kind != "drill":
                self._pieces = self.drawing.pieces()
                if self.role.kind == "outline" or not self._pieces:
                    # Outlines are often drawn with a pen without width.
                    thin = [m.path for m in self.drawing.marks if m.kind == "line" and m.width < 50_000]
                    if thin:
                        self._pieces = areas.pieces(areas.union(self.drawing.rings(), areas.lines(thin, 50_000)))
            else:
                self._pieces = areas.pieces(hole_rings(self.holes))
        return self._pieces

    def mark_at(self, p: Point) -> Mark | Hit | None:
        """What was drawn last at a place."""
        shape = Shape((p,), 0)
        if self.role.kind == "drill":
            return next((h for h in self.holes if Shape(h.path[:2], h.diameter // 2).contains(p)), None)
        for mark in reversed(self.drawing.marks if self.drawing else []):
            x0, y0, x1, y1 = mark.bbox
            if not (x0 <= p[0] <= x1 and y0 <= p[1] <= y1):
                continue
            if mark.rings:
                hit = sum(point_in_polygon(p, ring) for ring in mark.rings) % 2 == 1
            else:
                pairs = pairwise(mark.path) if len(mark.path) > 1 else [(mark.path[0], mark.path[0])]
                hit = any(shape.distance(Shape(pair, mark.width // 2)) <= 0 for pair in pairs)
            if hit:
                return mark if mark.dark else None
        return None

    def summary(self) -> str:
        if self.role.kind == "drill":
            slots = sum(h.slot for h in self.holes)
            sizes = sorted({h.diameter for h in self.holes})
            text = _count(len(self.holes) - slots, "hole")
            if slots:
                text += f", {_count(slots, 'slot')}"
            if sizes:
                low, high = sizes[0] / MM, sizes[-1] / MM
                text += f", {low:.2f} mm" if low == high else f", {low:.2f} to {high:.2f} mm"
            return text
        assert self.drawing
        marks = [m for m in self.drawing.marks if m.dark]
        if not marks:
            return "empty"
        if self.role.kind not in ("copper", "mask", "paste"):
            return _count(len(marks), "line") if all(m.kind == "line" for m in marks) else _count(len(marks), "shape")
        text = _count(sum(m.kind != "line" for m in marks), "pad" if self.role.kind != "copper" else "pad or area")
        widths = [m.width for m in marks if m.kind == "line" and m.width]
        if widths and self.role.kind == "copper":
            text += f", thinnest line {min(widths) / MM:.3g} mm"
        return text.replace("pad or areas", "pads and areas")


def _count(n: int, what: str) -> str:
    return f"{n:,} {what}" + ("" if n == 1 else "s")


def hole_rings(hits: Iterable[Hit]) -> list[Ring]:
    round_ones: list[Ring] = [circle(h.diameter, h.path[0]) for h in hits if not h.slot]
    slots: dict[int, list[Ring]] = {}
    for h in hits:
        if h.slot:
            slots.setdefault(h.diameter, []).append(h.path)
    for width, paths in slots.items():
        round_ones += areas.lines(paths, width)
    return round_ones


@dataclass(slots=True)
class FabSet:
    title: str
    layers: list[FabLayer] = field(default_factory=list)
    #: files that were left alone, with the reason
    skipped: list[tuple[str, str]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def layer(self, kind: str, side: str = "") -> FabLayer | None:
        return next((x for x in self.layers if (x.role.kind, x.role.side) == (kind, side)), None)

    @property
    def bbox(self) -> BBox | None:
        known = [x for x in self.layers if x.role.kind not in ("drawing", "unknown")]
        return bbox_union(b for x in known or self.layers if (b := x.bbox))

    def outline_box(self) -> BBox | None:
        """The size of the board, measured in the middle of the outline."""
        layer = self.layer("outline")
        if not layer or not layer.drawing:
            return None
        points = [p for m in layer.drawing.marks if m.dark for p in (m.path if m.kind == "line" else m.rings[0])]
        return bbox_of(points) if points else None


# -- finding files -------------------------------------------------------------------------


def _members(name: str, data: bytes, depth: int = 0) -> Iterator[tuple[str, bytes]]:
    """The file itself, or what is in the archive."""
    if zipfile.is_zipfile(io.BytesIO(data)):
        if depth > 1:
            return
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            total = 0
            for info in archive.infolist()[:_MOST_FILES]:
                total += info.file_size
                if info.is_dir() or _junk(info.filename) or info.file_size > _LARGEST or total > _LARGEST_SET:
                    continue
                with archive.open(info) as member:  # a header may lie about the size
                    inner = member.read(_LARGEST + 1)
                if len(inner) <= _LARGEST:
                    yield from _members(info.filename, inner, depth + 1)
        return
    if data[:2] == b"\x1f\x8b" and depth < 3:
        with gzip.open(io.BytesIO(data)) as packed:
            inner = packed.read(_LARGEST + 1)
        if len(inner) <= _LARGEST:
            shorter = re.sub(r"\.gz$", "", re.sub(r"\.tgz$", ".tar", name, flags=re.IGNORECASE), flags=re.IGNORECASE)
            yield from _members(shorter, inner, depth + 1)
        return
    if data[257:262] == b"ustar" and depth < 3:
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            for count, entry in enumerate(tar):
                if count >= _MOST_FILES:
                    break
                if entry.isfile() and entry.size <= _LARGEST and not _junk(entry.name):
                    content = tar.extractfile(entry)
                    if content:
                        yield from _members(entry.name, content.read(), depth + 1)
        return
    yield name, data


def _junk(name: str) -> bool:
    path = PurePosixPath(name.replace("\\", "/"))
    return path.name.startswith(".") or "__MACOSX" in path.parts


def _found(paths: Sequence[Path]) -> Iterator[tuple[str, bytes]]:
    total = 0
    for path in paths:
        chosen = [path]
        if path.is_dir():
            inside = sorted(p for p in path.iterdir() if not p.name.startswith("."))
            chosen = [p for p in inside if p.is_file()]
            for folder in inside:
                if folder.is_dir() and not folder.is_symlink():
                    chosen += sorted(p for p in folder.iterdir() if p.is_file() and not _junk(p.name))
        for file in chosen[:_MOST_FILES]:
            size = file.stat().st_size
            total += size
            if size > _LARGEST or total > _LARGEST_SET:
                continue
            shown = (
                file.name if file.parent == path.parent or file.parent == path else f"{file.parent.name}/{file.name}"
            )
            yield from _members(shown, file.read_bytes())


def looks_like_fabrication(path: Path) -> bool:
    """True for a Gerber or drill file, and for an archive or folder with one."""
    try:
        if path.is_file() and not (zipfile.is_zipfile(path) or path.name.lower().endswith(ARCHIVES)):
            with path.open("rb") as file:
                text = _text(file.read(40_000))
            return text is not None and (is_gerber(text) or is_drill(text))
        return any((text := _text(data[:40_000])) and (is_gerber(text) or is_drill(text)) for _, data in _found([path]))
    except (OSError, ValueError, EOFError, zipfile.BadZipFile, tarfile.TarError, RuntimeError, NotImplementedError):
        return False


def _text(data: bytes) -> str | None:
    if b"\0" in data[:4000]:
        return None
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("latin-1")


def read_set(paths: Sequence[Path], stopped: Callable[[], bool] = lambda: False) -> FabSet:
    """Reads all layers. Raises :class:`FileProblem` when there is not one."""
    result = FabSet(paths[0].name if len(paths) == 1 else paths[0].parent.name)
    job: dict[str, Role] = {}
    drills: list[tuple[FabLayer, str, DrillFile]] = []
    try:
        for name, data in _found(paths):
            if stopped():
                raise FileProblem("Stopped.")
            short = PurePosixPath(name.replace("\\", "/")).name
            if any(x.name == short for x in result.layers):
                short = name.replace("\\", "/")  # the same name in another folder
            text = _text(data)
            if text is None:
                result.skipped.append((short, "not a Gerber or drill file"))
            elif short.lower().endswith(".gbrjob"):
                job |= _job(text)
            else:
                try:
                    _read_one(result, short, text, drills)
                except FileProblem as error:
                    result.skipped.append((short, str(error)))
    except (OSError, EOFError, zipfile.BadZipFile, tarfile.TarError, RuntimeError, NotImplementedError) as error:
        raise FileProblem(f"The files could not be read: {error}") from error
    if not result.layers:
        reason = next((r for _, r in result.skipped if r != "not a Gerber or drill file"), "")
        raise FileProblem(reason or "There are no Gerber or drill files in here.")
    for layer in result.layers:
        if layer.name in job:
            layer.role = job[layer.name]
    _settle(result)
    _fit_drills(result, drills)
    result.layers.sort(key=lambda x: (x.role.order, x.name.lower()))
    return result


def _read_one(result: FabSet, name: str, text: str, drills: list[tuple[FabLayer, str, DrillFile]]) -> None:
    if is_gerber(text):
        drawing = read_gerber(text)
        if not drawing.marks and not re.search(r"M0?[02]\*", text):
            result.skipped.append((name, "a list of shapes without a drawing"))
            return
        role = role_of(name, drawing.attributes.get("FileFunction", ()))
        layer = FabLayer(name, role, drawing, notes=drawing.notes)
        if role.kind == "drill":
            layer.holes = _stamped(drawing, role)
            if not layer.holes:
                layer.role = DRAWING if drawing.marks else role
        result.layers.append(layer)
    elif is_drill(text):
        found = read_drill(text)
        role = role_of(name, found.attributes.get("FileFunction", ()))
        if role.kind != "drill":
            role = Role("drill", plated=_plating(_words(name)))
        plating = {h.plated for h in found.hits}
        if role.plated is None and len(plating) == 1:
            role = replace(role, plated=plating.pop())
        layer = FabLayer(name, role, holes=found.hits, notes=found.notes)
        result.layers.append(layer)
        drills.append((layer, text, found))
    else:
        result.skipped.append((name, "not a Gerber or drill file"))


def _stamped(drawing: Drawing, role: Role) -> list[Hit]:
    """The holes of a drill file in Gerber form. Empty when it is a drawing with text and symbols."""
    hits = []
    for mark in drawing.marks:
        if mark.kind == "area" or not mark.dark or not mark.width:
            return []
        hits.append(_milled(Hit(mark.path, mark.width, role.plated)))
    return hits


def _milled(hit: Hit) -> Hit:
    """Proteus draws a long hole as a small rectangle that the cutter follows. This makes it one long hole."""
    path = hit.path
    if len(path) != 5 or path[0] != path[-1] or len({x for x, _ in path}) != 2 or len({y for _, y in path}) != 2:
        return hit
    x0, y0, x1, y1 = hit.bbox
    width = min(x1 - x0, y1 - y0)
    r = width // 2
    return Hit(tuple(dict.fromkeys(((x0 + r, y0 + r), (x1 - r, y1 - r)))), width, hit.plated)


def _fit_drills(result: FabSet, drills: list[tuple[FabLayer, str, DrillFile]]) -> None:
    """Reads drill files that do not explain their numbers so that the holes are on the board."""
    others = [x.bbox for x in result.layers if x.drawing and x.role.kind in ("copper", "mask", "outline")]
    board = bbox_union(b for b in others if b)
    for layer, text, found in drills:
        if not found.guessed or not found.hits:
            continue
        if board is None or not _misfit(found.bbox, board):
            if board is None:
                layer.notes.append("The file does not say how its numbers are written, so check the size.")
            continue
        units = {found.format.unit, INCH, MM}
        choices = [(unit, w, p, t) for unit in units for w, p in _FORMATS for t in (False, True)]
        best: tuple[float, DrillFile] = (_misfit(found.bbox, board), found)
        for unit, whole, places, trailing in choices:
            try:
                other = read_drill(text, NumberFormat(unit, whole, places, trailing))
            except FileProblem:
                continue
            if (off := _misfit(other.bbox, board)) < best[0]:
                best = (off, other)
        if best[1] is not found:
            layer.holes = best[1].hits
            layer.notes = [
                *best[1].notes,
                "The file does not say how its numbers are written. They were read so that the holes fit the board.",
            ]


_FORMATS = ((2, 4), (3, 3), (2, 5), (3, 5), (4, 4), (4, 2), (2, 3), (4, 3), (3, 2))


def _misfit(box: BBox | None, board: BBox) -> float:
    """0 when the holes are on the board and spread over it; larger when they are not."""
    if box is None:
        return 1e9
    w, h = max(1, board[2] - board[0]), max(1, board[3] - board[1])
    outside = max(board[0] - box[0], box[2] - board[2], board[1] - box[1], box[3] - board[3], 0) / max(w, h)
    spread = max((box[2] - box[0]) / w, (box[3] - box[1]) / h)
    return (outside if outside > 0.02 else 0.0) + (0.2 - spread if spread < 0.2 else 0.0)


# -- which layer a file is -----------------------------------------------------------------


def role_of(name: str, function: Sequence[str] = ()) -> Role:
    named = _by_name(name)
    stated = _by_function(function) if function else None
    if stated == Role("drill", plated=False) and named == OUTLINE:
        return OUTLINE  # Proteus calls the edge of the board a route without copper
    return stated or named


def _by_function(function: Sequence[str]) -> Role | None:
    kind, *rest = function
    side = next((s for r in rest if (s := {"top": "top", "bot": "bottom", "inr": "inner"}.get(r.lower(), ""))), "")
    match kind.lower():
        case "copper":
            number = int(rest[0][1:]) if rest and rest[0][1:].isdigit() else 0
            return Role("copper", side or "top", number if side == "inner" else 0)
        case "soldermask":
            return Role("mask", side)
        case "paste":
            return Role("paste", side)
        case "legend":
            return Role("silk", side)
        case "profile":
            return OUTLINE
        case "plated" | "nonplated" | "mixedplating":
            return Role("drill", plated={"plated": True, "nonplated": False}.get(kind.lower()))
        case "other" if rest and rest[0].lower() in ("", "user"):
            return None
    return DRAWING


def _job(text: str) -> dict[str, Role]:
    try:
        entries = json.loads(text)["FilesAttributes"]
        found = {}
        for entry in entries:
            role = _by_function(str(entry["FileFunction"]).split(","))
            if role:
                found[PurePosixPath(str(entry["Path"])).name] = role
    except (ValueError, KeyError, TypeError, RecursionError):
        return {}
    return found


#: Extensions that mean the same in most programs.
_ENDINGS: dict[str, Role] = {
    "gtl": Role("copper", "top"), "gbl": Role("copper", "bottom"),
    "gts": Role("mask", "top"), "gbs": Role("mask", "bottom"),
    "gto": Role("silk", "top"), "gbo": Role("silk", "bottom"),
    "gtp": Role("paste", "top"), "gbp": Role("paste", "bottom"),
    "gko": OUTLINE, "gm1": OUTLINE, "gml": OUTLINE, "oln": OUTLINE, "gdd": DRAWING, "gdl": DRAWING, "gpt": DRAWING,
    "gpb": DRAWING, "gd1": DRAWING, "gg1": DRAWING, "gtd": DRAWING,
    # EAGLE
    "cmp": Role("copper", "top"), "sol": Role("copper", "bottom"),
    "stc": Role("mask", "top"), "sts": Role("mask", "bottom"),
    "plc": Role("silk", "top"), "pls": Role("silk", "bottom"),
    "crc": Role("paste", "top"), "crs": Role("paste", "bottom"),
    "dim": OUTLINE, "mil": OUTLINE,
}  # fmt: skip

#: File names without an ending that some programs use.
_SHORT = {
    "tl": "gtl", "bl": "gbl", "ts": "gts", "bs": "gbs", "to": "gto", "bo": "gbo", "tp": "gtp", "bp": "gbp", "ko": "gko"
}  # fmt: skip
_TOP = r"top|front|(?<![a-z])f(?=[. _-]|$)|component|comp|primary|prm|(?<![a-z])t(?=silk|slk|mask|paste)"
_BOTTOM = r"bottom|bot(?![a-z])|bot(?=silk|mask|paste|copper|solder)|back|(?<![a-z])b(?=[. _-]|$)|solder side|secondary|(?<![a-z])sec(?![a-z])|(?<![a-z])b(?=silk|slk|mask|paste)"
_KINDS: tuple[tuple[str, str], ...] = (
    # "drill" comes late, because the copper of "drill top-bot" is not meant.
    (
        "drawing",
        r"assembly|assy|courtyard|fab(?![a-z])|drawing|drill ?map|drl ?map|drill ?guide|document|dwg|keep ?out",
    ),
    ("paste", r"paste|stencil|cream|metal ?mask"),
    ("mask", r"mask|resist|stop(?![a-z])"),
    ("silk", r"silk|legend|overlay|screen|slk|symbol|ident|posi(?![a-z])"),
    ("drill", r"drill|drl|pth|holes?(?![a-z])|via"),
    ("outline", r"outl+ine|edge|contour|profile|border|dimension|board ?shape|routing|milling|mechanical ?1(?!\d)"),
    ("drawing", r"mech|user|(?<![a-z])eco|margin|comment|adhes|glue"),
)


def _by_name(name: str) -> Role:
    stem, _, ending = name.rpartition(".")
    ending = ending.lower()
    if not stem:
        stem, ending = name, ""
        if name.lower() in _SHORT:
            return _ENDINGS[_SHORT[name.lower()]]
    if ending in _ENDINGS:
        return _ENDINGS[ending]
    if found := re.fullmatch(r"g(?:p|l)?(\d{1,2})l?", ending):  # G1 and G2L are inner layers
        shift = 0 if ending.endswith("l") or ending.startswith("gl") else 1
        return Role("copper", "inner", int(found[1]) + shift)
    if re.fullmatch(r"gm\d+", ending):
        return DRAWING
    if ending in ("drl", "xln", "exc", "drd", "ncd", "fdr"):
        return Role("drill", plated=_plating(_words(stem)))
    text = _words(stem if ending in _PLAIN_ENDINGS else name)
    side = _side(text)
    for kind, pattern in _KINDS:
        if re.search(pattern, text):
            if kind == "drill":
                return Role("drill", plated=_plating(text))
            if kind == "outline":
                return OUTLINE
            if kind == "drawing":
                return DRAWING
            if not side and (found := re.search(r" ([ab])$", _words(stem))):  # Zuken: "Resist-A"
                side = "top" if found[1] == "a" else "bottom"
            return Role(kind, side) if side else DRAWING
    if found := re.search(r"(?<![a-z])s([msp])([tbcs])(?![a-z])", text):  # solder mask, silkscreen, paste
        return Role({"m": "mask", "s": "silk", "p": "paste"}[found[1]], "top" if found[2] in "tc" else "bottom")
    if found := re.search(
        r"(?:inner|(?<![a-z])in|internal|mid(?:layer)?|plane|gnd|vcc|pwr|group|conductive|(?<![a-z])l(?:ayer|yr)?) ?(\d+)",
        text,
    ):
        number = int(found[1])
        # "In1" is the second layer, but "L2" counts from the top.
        counted = re.search(r"(?<![a-z])(?:l|layer|lyr|gnd|vcc|pwr|group|conductive) ?\d", text) is not None
        if side and "in" not in text:
            return Role("copper", side)
        return Role("copper", "inner", number if counted else number + 1)
    if side:
        return Role("copper", side)
    if re.search(r"(?<![a-z])(?:gnd|ground|vcc|pwr|power|inner|signal)(?![a-z])", text):
        return Role("copper", "inner")
    return UNKNOWN


def _words(name: str) -> str:
    """One form for all names: "F.Cu", "TopSilkS" and "silk_screen_top" become words with spaces."""
    return re.sub(r"[_\-.,()\[\]+]+", " ", re.sub(r"(?<=[a-z])(?=[A-Z])", " ", name)).lower()


def _plating(text: str) -> bool | None:
    if re.search(r"npth|non ?plated|unplated|nplt", text):
        return False
    return True if re.search(r"pth|plated|plt", text) else None


_PLAIN_ENDINGS = ("gbr", "ger", "gerber", "gbx", "pho", "art", "txt", "gb", "gdo", "xln", "exc", "nc", "tap", "out")


def _side(text: str) -> str:
    top, bottom = re.search(_TOP, text), re.search(_BOTTOM, text)
    if top and bottom:
        # The later word decides: names often begin with the name of the project.
        return "top" if top.start() > bottom.start() else "bottom"
    return "top" if top else "bottom" if bottom else ""


def _settle(result: FabSet) -> None:
    """Decides between files that claim the same place, and finds what is missing."""
    outlines = [x for x in result.layers if x.role == OUTLINE]
    if len(outlines) > 1:
        # The one that goes all the way round is the edge; the others are drawings.
        def span(x: FabLayer) -> tuple[bool, float]:
            box = x.bbox
            lines = bool(x.drawing) and any(m.kind == "line" for m in x.drawing.marks if m.dark)  # type: ignore[union-attr]
            return (lines, -len(x.drawing.marks) if box and x.drawing else float("-inf"))

        best = max(outlines, key=span)
        for x in outlines:
            if x is not best:
                x.role = DRAWING
    copper = [x for x in result.layers if x.role.kind == "copper" and x.role.side == "inner"]
    # Layers that are called 1 to n include the outer ones.
    if copper and not result.layer("copper", "top") and not result.layer("copper", "bottom"):
        copper.sort(key=lambda x: x.role.number)
        copper[0].role = Role("copper", "top")
        if len(copper) > 1:
            copper[-1].role = Role("copper", "bottom")
    elif copper and any(x.role.number == 1 for x in copper):
        # Here "Layer 1" is the first one below the top.
        for x in copper:
            x.role = replace(x.role, number=x.role.number + 1)
    if not outlines:
        result.notes.append("No board outline was found in the files.")
    if not any(x.role.kind == "drill" for x in result.layers) and any(x.role.kind == "copper" for x in result.layers):
        result.notes.append("There is no drill file, so the holes are missing.")


# -- comparing with a board ----------------------------------------------------------------


@dataclass(slots=True)
class Difference:
    """What a layer has more or less than the board that is open."""

    layer: FabLayer
    missing: list[Piece] = field(default_factory=list)  # on the board, but not in the file
    extra: list[Piece] = field(default_factory=list)  # in the file, but not on the board

    @property
    def same(self) -> bool:
        return not self.missing and not self.extra


@dataclass(slots=True)
class Comparison:
    #: add this to a place in the files to get the place on the board
    offset: Point
    layers: list[Difference] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def compare(files: FabSet, board: Board, tolerance: int = 30_000) -> Comparison:
    """Compares every layer that both have. Raises FileProblem when they cannot be laid over each other."""
    result = Comparison((0, 0))
    pairs = list(_boxes(files, board))
    if not pairs:
        raise FileProblem("The files and the board have nothing in common to lay them over each other.")

    def off(pair: tuple[BBox, BBox]) -> int:
        a, b = pair
        return max(abs((a[2] - a[0]) - (b[2] - b[0])), abs((a[3] - a[1]) - (b[3] - b[1])))

    # The outline counts first, then the holes, then the copper: whatever has the same size on both sides.
    ours, theirs = next((p for p in pairs if off(p) <= 200_000), pairs[0])
    if off(pairs[0]) > 200_000:
        a, b = (f"{(x[2] - x[0]) / MM:.1f} x {(x[3] - x[1]) / MM:.1f} mm" for x in pairs[0])
        result.notes.append(f"The board is {a}, but the files are {b}. They may belong to another board.")
    dx, dy = result.offset = (
        round((ours[0] + ours[2] - theirs[0] - theirs[2]) / 2),
        round((ours[1] + ours[3] - theirs[1] - theirs[3]) / 2),
    )
    for layer in files.layers:
        if layer.role.kind == "drill":
            continue
        fab = layer.role.fab
        if fab is None or layer.drawing is None:
            continue
        if fab.side not in (None, *board.layers):
            result.notes.append(f"{layer.name} is {layer.role.title.lower()}, which the board does not have.")
        moved: list[Ring] = [[(x + dx, y + dy) for x, y in ring] for piece in layer.pieces() for ring in piece.rings()]
        slack = tolerance
        if fab is Fab.PROFILE:
            # Only the middle of the line matters, and programs draw it with any width.
            paths = [m.path for m in layer.drawing.marks if m.kind == "line" and m.dark]
            moved = areas.lines([[(x + dx, y + dy) for x, y in p] for p in paths], 100_000) if paths else moved
        result.layers.append(Difference(layer, *_differences(board_rings(board, fab), moved, slack)))
    found = {layer.role.fab for layer in files.layers}
    if absent := [board.layer_name(n) for n in board.layers[1:-1] if COPPER[n] not in found]:
        result.notes.append(f"The files do not have these layers of the board: {', '.join(absent)}.")
    drills = [x for x in files.layers if x.role.kind == "drill"]
    if drills:
        there = [replace(h, path=tuple((x + dx, y + dy) for x, y in h.path)) for d in drills for h in d.holes]
        here = [Hit((h.position,), h.diameter, h.plated) for h in board_holes(board)]
        whole = FabLayer(", ".join(d.name for d in drills), Role("drill"), holes=there)
        missing, extra = _differences(hole_rings(here), hole_rings(there), tolerance)
        result.layers.append(Difference(whole, missing, extra))
    return result


def _boxes(files: FabSet, board: Board) -> Iterator[tuple[BBox, BBox]]:
    """Pairs of the same thing on the board and in the files."""
    if board.outline and (theirs := files.outline_box()):
        yield bbox_of(board.outline.points), theirs
    here = [bbox_of((h.position,), h.diameter // 2) for h in board_holes(board)]
    there = [h.bbox for x in files.layers if x.role.kind == "drill" for h in x.holes]
    if here and there and (a := bbox_union(here)) and (b := bbox_union(there)):
        yield a, b
    for side in ("top", "bottom"):
        layer = files.layer("copper", side)
        if layer and (b := layer.bbox) and (rings := board_rings(board, _FABS["copper", side])):
            yield bbox_of(p for ring in rings for p in ring), b


def _differences(ours: Sequence[Ring], theirs: Sequence[Ring], slack: int) -> tuple[list[Piece], list[Piece]]:
    ours, theirs = areas.union(ours), areas.union(theirs)
    return (
        areas.pieces(areas.minus(ours, areas.grown(theirs, slack))),
        areas.pieces(areas.minus(theirs, areas.grown(ours, slack))),
    )


def board_rings(board: Board, fab: Fab) -> list[Ring]:
    """What CircuitForge would write to its own file for this layer."""
    try:
        art = layer_art(board, fab)
    except OperationError as error:
        raise FileProblem(str(error)) from error
    rings: list[Ring] = []
    for piece, _ in art.areas:
        rings += areas.union(piece.rings())
    rings += [areas.left_turning(swept_outline(item.shape)) for item in art.items]
    done = areas.union(rings)
    return areas.minus(done, [areas.left_turning(swept_outline(s)) for s in art.cleared])
