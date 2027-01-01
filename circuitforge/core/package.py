"""Puts the manufacturing files of a project together."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path

from .checks import CheckResult, Severity
from .drc import run_drc
from .fabrication import board_layers, holes, layer_art, origin
from .geometry import dist
from .gerber import FileInfo, excellon, file_name, gerber
from .lettering import known
from .model import SIDES, Board, Layer, natural_key, short_text
from .parts import bom_csv, parts_list, placed_parts, placement_csv
from .project import Project, write_atomic


@dataclass(frozen=True, slots=True)
class Finding:
    """Something to know before the files are sent away. ``blocks`` means that they cannot be made."""

    severity: Severity
    text: str
    blocks: bool = False


def review(board: Board, project: Project, checked: CheckResult | None = None) -> list[Finding]:
    """What the user should know before ordering, most serious first."""
    found: list[Finding] = []
    if board.outline is None:
        found.append(Finding(Severity.ERROR, "The board has no outline. Draw one first.", blocks=True))
    result = checked or run_drc(board)
    open_nets = sum(i.code == "unrouted" for i in result.issues)
    errors = result.count(Severity.ERROR) - sum(
        i.code in ("unrouted", "outline-missing") and i.severity is Severity.ERROR for i in result.issues
    )
    warnings = result.count(Severity.WARNING) - sum(
        i.code == "unrouted" and i.severity is Severity.WARNING for i in result.issues
    )
    if open_nets:
        found.append(Finding(Severity.ERROR, f"{_count(open_nets, 'connection')} not routed. The board will not work."))
    if errors:
        found.append(Finding(Severity.ERROR, f"The design rules check reports {_count(errors, 'error')}."))
    if warnings:
        found.append(Finding(Severity.WARNING, f"The design rules check reports {_count(warnings, 'warning')}."))
    unknown = [c.ref for c in board.components if any(not known(ch) for ch in c.ref)]
    unknown += [
        f"“{short_text(t.text)}”" for t in board.texts if any(not known(ch, t.font) for ch in t.text if ch != "\n")
    ]
    if unknown:
        text = f"The silkscreen font lacks characters in {', '.join(unknown[:5])}. They are printed as boxes."
        found.append(Finding(Severity.WARNING, text))
    incomplete = [line for line in parts_list(board, project.schematic) if line.missing]
    if incomplete:
        text = f"{_count(len(incomplete), 'line')} of the parts list without a value or part number. They are marked."
        found.append(Finding(Severity.INFO, text))
    if not placed_parts(board) and board.components:
        found.append(Finding(Severity.INFO, "The placement file is empty: there are no surface-mount parts."))
    order = [Severity.ERROR, Severity.WARNING, Severity.INFO]
    return sorted(found, key=lambda f: (not f.blocks, order.index(f.severity)))


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}{'' if n == 1 else 's'}"


def file_info(project: Project, name: str, now: datetime) -> FileInfo:
    board = project.board
    title = board.info.title or name
    return FileInfo(title, board.info.revision, now, board.output.export.units, origin(board))


def board_files(project: Project, stem: str, now: datetime) -> dict[str, str]:
    """Everything a board maker needs: Gerber layers and drill files. Empty layers are left out."""
    board = project.board
    export, info = board.output.export, file_info(project, stem, now)
    files: dict[str, str] = {}
    for fab in board_layers(board):
        art = layer_art(board, fab)
        # Copper and mask are always expected, even when nothing is on them.
        if not art.empty or fab.file_name.endswith(("_Cu", "_Mask")):
            files[file_name(stem, fab, export.names)] = gerber(art, info)
    every = holes(board)
    if export.merge_drill:
        kinds = {"MixedPlating": every}
        if every and len({h.plated for h in every}) == 1:
            kinds = {"PTH" if every[0].plated else "NPTH": every}
    else:
        kinds = {"PTH": [h for h in every if h.plated], "NPTH": [h for h in every if not h.plated]}
    for kind, chosen in kinds.items():
        if chosen:
            suffix = "" if export.merge_drill else f"-{kind}"
            files[f"{stem}{suffix}.drl"] = excellon(chosen, info, kind, len(board.layers))
    return files


def zipped(files: Mapping[str, str | bytes], now: datetime) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, content in files.items():
            entry = zipfile.ZipInfo(name, now.timetuple()[:6])
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = 0o644 << 16
            archive.writestr(entry, content)
    return out.getvalue()


@dataclass(slots=True)
class Choice:
    """Which files to write."""

    boards: bool = True  # Gerber and drill files, as one ZIP
    separate: bool = False  # the same files, each by itself
    parts: bool = True
    placement: bool = True
    documents: dict[str, bytes] = field(default_factory=dict)  # PDF files made by the caller


def make_files(project: Project, stem: str, now: datetime, choice: Choice) -> dict[str, bytes]:
    """Name to content of every file for the output folder."""
    result: dict[str, bytes] = {}
    if choice.boards or choice.separate:
        files = {name: text.encode("utf-8") for name, text in board_files(project, stem, now).items()}
        if choice.boards:
            result[f"{stem}-gerbers.zip"] = zipped(files, now)
        if choice.separate:
            result |= {f"gerbers/{name}": data for name, data in files.items()}
    if choice.parts:
        result[f"{stem}-parts.csv"] = bom_csv(project.board, project.schematic).encode("utf-8")
    if choice.placement:
        result[f"{stem}-placement.csv"] = placement_csv(project.board).encode("utf-8")
    result |= {f"{stem}-{name}.pdf": data for name, data in choice.documents.items()}
    return result


def write_files(folder: Path, files: Mapping[str, bytes]) -> list[Path]:
    written = []
    for name, data in files.items():
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, data)
        written.append(path)
    return written


def facts(board: Board) -> list[tuple[str, str]]:
    """What a board maker asks for, measured on the board. Things the project does not say are marked as open."""
    widths = [t.width for t in board.traces]
    drills = [h.diameter for h in holes(board)]
    length = sum(dist(t.start, t.end) for t in board.traces)
    box = board.bbox(["outline"]) if board.outline else None

    def mm_text(nm: float) -> str:
        return f"{nm / 1e6:.3f}".rstrip("0").rstrip(".") + " mm"

    smd = {side: sum(c.side is side for c in placed_parts(board)) for side in SIDES}
    return [
        ("Board size", f"{mm_text(box[2] - box[0])} x {mm_text(box[3] - box[1])}" if box else "No outline"),
        *([("Cut-outs in the board", str(len(board.cutouts)))] if board.cutouts else []),
        ("Copper layers", str(len(board.layers))),
        ("Board thickness", mm_text(board.output.thickness)),
        ("Solder mask colour", board.output.mask_color.capitalize()),
        ("Thinnest trace", mm_text(min(widths)) if widths else "No traces"),
        ("Smallest drill", mm_text(min(drills)) if drills else "No holes"),
        ("Holes", str(len(drills))),
        ("Total trace length", mm_text(round(length, -3))),
        ("Machine-placed parts", f"{smd[Layer.TOP]} on top, {smd[Layer.BOTTOM]} on the bottom"),
        ("Copper thickness", "Not specified in the project"),
        ("Surface finish", "Not specified in the project"),
    ]


def drill_table(board: Board) -> list[tuple[str, int, bool, int]]:
    """(mark, diameter, plated, count), in the order of the marks A, B, C..."""
    groups: dict[tuple[int, bool], int] = {}
    for hole in holes(board):
        key = (hole.diameter, hole.plated)
        groups[key] = groups.get(key, 0) + 1
    return [(_mark(i), d, plated, n) for i, ((d, plated), n) in enumerate(sorted(groups.items()))]


def _mark(index: int) -> str:
    text = ""
    index += 1
    while index:
        index, rest = divmod(index - 1, 26)
        text = chr(65 + rest) + text
    return text


def side_parts(board: Board, side: Layer) -> list[str]:
    return sorted((c.ref for c in board.components if c.side is side), key=natural_key)
