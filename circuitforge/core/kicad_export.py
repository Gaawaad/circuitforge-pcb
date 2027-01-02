"""Writes a project as a KiCad project: schematic, board, limits, and libraries with all symbols and footprints.

KiCad 7 and later open it. The result is a folder of its own, because KiCad keeps a project in several files, and
nothing that exists is written over.
"""

from __future__ import annotations

import json
import re
import tempfile
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import part_models
from .imported import Note
from .kicad_board_out import BoardWriter, library_footprint, limits_for
from .kicad_sheet_out import SheetWriter
from .kicad_write import Expr, Names, Text, dump
from .library import footprint_library
from .model import natural_key
from .output_settings import ModelRef
from .project import Project

_STEP = (".step", ".stp", ".wrl")


@dataclass(slots=True)
class Exported:
    """The files of the project by name, folders with ``/``, and what is different in KiCad."""

    stem: str
    files: dict[str, bytes] = field(default_factory=dict)
    notes: list[Note] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    def note(self, text: str, places: Iterable[str] = (), check: bool = True) -> None:
        self.notes.append(Note(text, sorted(places, key=natural_key), check))

    @property
    def project_file(self) -> str:
        return f"{self.stem}.kicad_pro"


def file_stem(name: str) -> str:
    """A name for the files that every computer accepts."""
    return re.sub(r"[^\w-]+", "-", name).strip("-_")[:80] or "board"


class _Models:
    """Finds the 3D models. Those of KiCad's library are named by their place there, others are taken along."""

    def __init__(self, result: Exported) -> None:
        self.result = result
        self.names = Names()
        self.known: dict[str, str] = {}
        self.missing: set[str] = set()

    def path(self, ref: ModelRef) -> str:
        if ref.path not in self.known:
            self.known[ref.path] = self._find(ref.path)
        return self.known[ref.path]

    def _find(self, path: str) -> str:
        if path.startswith(part_models.KICAD):
            return "${KICAD7_3DMODEL_DIR}/" + path.removeprefix(part_models.KICAD)
        file = part_models.locate(path) if part_models.is_library_path(path) else Path(path)
        name = Path(path.partition(":")[2] or path).name if part_models.is_library_path(path) else Path(path).name
        try:
            if file is None or file.suffix.lower() not in _STEP:
                raise OSError
            data = file.read_bytes()
        except OSError:
            self.missing.add(name)
            return ""
        folder = f"{self.result.stem}.3dshapes"
        kept = self.names.give(file.stem, "Model") + file.suffix.lower()
        self.result.files[f"{folder}/{kept}"] = data
        return f"${{KIPRJMOD}}/{folder}/{kept}"


def export(project: Project, name: str) -> Exported:
    stem = file_stem(name)
    result = Exported(stem)
    board, design = project.board, project.schematic
    library = {**footprint_library(), **project.footprints, **board.footprints}
    wanted = {**board.footprints, **{s.footprint: library[s.footprint] for s in design.parts if s.footprint in library}}
    given = Names()
    names = {key: given.give(key, "Footprint") for key in wanted}
    models = _Models(result)

    sheets = SheetWriter(project, stem, names).run() if not design.empty else None
    writer = BoardWriter(
        project,
        stem,
        names,
        sheets.paths if sheets else {},
        sheets.nets if sheets else {},
        models.path,
    )
    made = writer.run()
    for key, fp in wanted.items():
        if names[key] not in made.footprints:
            ref = board.output.model(key) or fp.model
            path = models.path(ref) if ref else ""
            made.footprints[names[key]] = library_footprint(fp, names[key], (path, ref) if ref and path else None)

    def put(file: str, expr: Expr) -> None:
        result.files[file] = dump(expr).encode("utf-8")

    put(f"{stem}.kicad_pcb", made.board)
    for key, footprint in sorted(made.footprints.items()):
        put(f"{stem}.pretty/{key}.kicad_mod", footprint)
    put("fp-lib-table", _table("fp_lib_table", stem, f"{stem}.pretty"))
    if sheets:
        for file, sheet in sheets.files.items():
            put(file, sheet)
        assert sheets.library
        put(f"{stem}.kicad_sym", sheets.library)
        put("sym-lib-table", _table("sym_lib_table", stem, f"{stem}.kicad_sym"))
    settings: dict[str, Any] = {
        "meta": {"filename": result.project_file, "version": 1},
        **limits_for(board, made.nets),
        "sheets": [list(s) for s in sheets.sheets] if sheets else [],
        "text_variables": {},
    }
    result.files[result.project_file] = json.dumps(settings, indent=2, ensure_ascii=False).encode("utf-8")
    result.counts = {
        "parts": len(design.parts),
        "wires": len(design.wires),
        "sheets": len(design.sheets) if sheets else 0,
        "placed": sum(bool(c.footprint.pads) for c in board.components),
        "tracks": len(board.traces),
        "vias": len(board.vias),
        "zones": len(board.zones),
    }
    _notes(project, result, models, made.drawn_texts, made.board_only)
    if sheets and sheets.flags:
        result.note(
            "KiCad's electrical rules check wants to be told where supplies come from. Flags below the drawing do that.",
            check=False,
        )
    if sheets and sheets.respelled:
        result.note(
            "These names had several spellings, which KiCad would take for different nets.", sheets.respelled, False
        )
    result.notes.sort(key=lambda n: not n.check)
    return result


def _notes(project: Project, result: Exported, models: _Models, drawn: int, board_only: list[str]) -> None:
    board, design = project.board, project.schematic
    if models.missing:
        result.note("These 3D models were not found or have a form that KiCad does not read.", models.missing)
    lost = [
        s.ref
        for s in design.parts
        if s.footprint and s.footprint not in {*board.footprints, *footprint_library(), *project.footprints}
    ]
    if lost:
        result.note("The footprints of these parts were not found, so choose one in KiCad.", lost)
    if board.rules.length_groups:
        result.note(
            "KiCad has no groups of nets with equal lengths. The traces keep their lengths, but KiCad does not check them.",
            [g.name for g in board.rules.length_groups],
        )
    if board.rules.pairs:
        odd = []
        for pair in board.rules.pairs:
            names = [board.net_name(n) for n in pair.nets if n in board.objects]
            if len(names) == 2 and not _is_pair(*names):
                odd.append(pair.name)
        if odd:
            result.note(
                "KiCad knows the two nets of a differential pair by their names, which end in + and − or in P and N."
                " Rename the nets of these pairs to work on them as pairs there.",
                odd,
            )
    if board.rules.accepted or design.erc.exceptions:
        result.note("Violations that you accepted are not marked as accepted in KiCad.")
    if board.zones:
        result.note(
            "Copper areas are filled as they are here. KiCad fills them anew when you press B, a little differently.",
            check=False,
        )
    if board.texts:
        result.note(
            "Texts on the silkscreen have KiCad's own letters, which are a little different in width."
            + (f" {drawn} in a font with serifs or in script became lines." if drawn else ""),
            check=False,
        )
    if board_only and not design.empty:
        result.note("These parts are on the PCB only, as they are here.", board_only, False)
    if any(s.symbol.virtual for s in design.parts):
        result.note(
            "Sources for the simulation are in the schematic, but without settings for KiCad's simulation.", check=False
        )


def _is_pair(a: str, b: str) -> bool:
    ends = ({"+", "-"}, {"P", "N"})
    return any(a[:-1] == b[:-1] and {a[-1:], b[-1:]} == end for end in ends)


def _table(kind: str, stem: str, file: str) -> Expr:
    row = [
        "lib",
        ["name", Text(stem)],
        ["type", Text("KiCad")],
        ["uri", Text("${KIPRJMOD}/" + file)],
        ["options", Text("")],
        ["descr", Text("Made by CircuitForge")],
    ]
    return [kind, ["version", "7"], row]


def write_new(parent: Path, stem: str, files: Mapping[str, bytes]) -> Path:
    """Write the files into a new folder, which gets a number when the name is taken. All of them, or none."""
    parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=parent, prefix=".export-") as draft:
        made = Path(draft) / "project"
        for name, data in files.items():
            path = made / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        folder, n = parent / f"{stem}-kicad", 2
        while folder.exists():
            folder, n = parent / f"{stem}-kicad-{n}", n + 1
        made.rename(folder)
    return folder


__all__ = ["Exported", "export", "file_stem", "write_new"]
