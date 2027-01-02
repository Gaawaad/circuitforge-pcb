"""Turns a KiCad project into a new CircuitForge project. KiCad's files are only read."""

from __future__ import annotations

import os
import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

from . import kicad
from .collection import CollectionError, collection
from .converting import Converter, sorted_names
from .imported import Imported
from .kicad import Files, Node
from .kicad_board import BoardReader, FootprintReader
from .kicad_library import placement
from .kicad_sheet import SheetReader
from .model import FootprintDef
from .output_settings import TYPICAL, ModelRef
from .project import Project, ProjectError
from .schematic import Symbol
from .shapes import set_model
from .sync import plan_board_update

SUFFIXES = kicad.SUFFIXES
recognises = kicad.is_kicad


def load(path: Path) -> Imported:
    """Read the whole project that a file belongs to, as a new project that has not been saved yet."""
    return _Converter(kicad.find_files(path)).run()


class _Converter(Converter):
    program = "KiCad"

    def __init__(self, files: Files) -> None:
        super().__init__(files.name)
        self.files = files
        self.version = ""

    def run(self) -> Imported:
        files = self.files
        reader = None
        if files.board:
            root = kicad.read(files.board, "kicad_pcb")
            self._made_by(root)
            reader = BoardReader(self, root, files.settings)
            reader.run()
        sheets = None
        if files.sheets:
            sheets = SheetReader(self, files.sheets, files.settings, reader.paths if reader else {})
            self._made_by(sheets.pages[0].root)
            sheets.run()
        if files.chosen_sheet:
            self.note(
                f"{files.chosen_sheet} is one sheet of {files.name}, so the whole project was opened.", check=False
            )
        self._link(reader, sheets)
        if reader:
            self._models(reader.models)
        self.notes.sort(key=lambda n: not n.check)
        counts = {
            "parts": len(self.sheet.parts),
            "wires": len(self.sheet.wires),
            "sheets": len(sheets.pages) if sheets else 0,
            "placed": sum(bool(c.footprint.pads) for c in self.board.components),
            "tracks": len(self.board.traces),
            "vias": len(self.board.vias),
            "zones": len(self.board.zones),
        }
        return Imported(Project(self.board, self.sheet), f"KiCad {self.version}".strip(), self.notes, counts)

    def _made_by(self, root: Node) -> None:
        self.version = self.version or root.value("generator_version")

    # -- both together ------------------------------------------------------------------------

    def _link(self, reader: BoardReader | None, sheets: SheetReader | None) -> None:
        """Tie the board parts to their symbols and bring the two in step."""
        by_ref = {s.ref.casefold(): s for s in self.sheet.parts}
        taken: set[str] = set()
        changes: dict[str, Any] = {}
        paths = reader.paths if reader else {}
        symbols = sheets.symbols if sheets else {}
        for comp in self.board.components:
            symbol = self.sheet.objects.get(symbols.get(paths.get(comp.id, ""), ""))
            if not isinstance(symbol, Symbol) and comp.ref:
                symbol = by_ref.get(comp.ref.casefold())
            if isinstance(symbol, Symbol) and symbol.id not in taken:
                taken.add(symbol.id)
                changes[comp.id] = replace(comp, symbol=symbol.id, ref=symbol.ref)
        self._tie(changes)
        if sheets:
            library = {**self.library, **self._missing_footprints(sheets, reader)}
            if self.board.components:
                self._bring_in_step(library)
            else:
                plan = plan_board_update(self.sheet, self.board, False, library, skip_problems=True)
                self.board.apply(plan.changes)

    def _missing_footprints(self, sheets: SheetReader, reader: BoardReader | None) -> dict[str, FootprintDef]:
        """Footprints of parts that are not on the PCB, from the project's or KiCad's own libraries."""
        footprints = reader.footprints if reader else FootprintReader(self.library)
        found: dict[str, FootprintDef] = {}
        read: dict[str, FootprintDef | None] = {}
        waiting: list[str] = []
        absent: list[str] = []
        folders = list(_library_folders(self.files.folder))
        for symbol in self.sheet.parts:
            if symbol.footprint or symbol.id not in sheets.wanted:
                if not symbol.footprint and symbol.ref not in sheets.off_board:
                    absent.append(symbol.ref)
                continue
            name = sheets.wanted[symbol.id]
            if name not in read:
                read[name] = _library_footprint(folders, name, footprints, symbol.symbol.prefix) or _collected(name)
            footprint = read[name]
            if footprint is None:
                absent.append(f"{symbol.ref} ({name.rpartition(':')[2]})")
                continue
            found[footprint.name] = footprint
            waiting.append(symbol.ref)
            self.sheet.apply({symbol.id: replace(symbol, footprint=footprint.name)})
        if waiting:
            self.note(
                "These parts are not on the PCB in KiCad. They are beside the board, ready to be placed.",
                sorted_names(waiting),
                check=False,
            )
        if absent:
            self.note(
                "These parts have no footprint, or one that was not found on this computer. Choose one before you place"
                " them.",
                sorted_names(absent),
                check=not self.board.components,
            )
        return found

    def _models(self, models: dict[str, list[Node]]) -> None:
        """Use the 3D models of KiCad where they are on this computer. Each part can have a model of its own there."""
        roots = list(_model_folders(self.files.folder))
        known: dict[tuple[str, ModelRef], ModelRef | None] = {}

        def of(nodes: list[Node]) -> ModelRef | None:
            if not nodes or nodes[0].flag("hide"):
                return None
            key = (nodes[0].text(), placement(nodes[0]))
            if key not in known:
                known[key] = self._model(nodes[0], roots)
            return known[key]

        found: dict[str, list[ModelRef | None]] = {}
        for comp in self.board.components:
            found.setdefault(comp.footprint.name, []).append(of(models.get(comp.id, [])))
        # What most parts with a footprint have is for all of them.
        shared = {name: max(refs, key=refs.count) for name, refs in found.items()}
        for name, ref in shared.items():
            if ref:
                self.board.apply(set_model(self.board, name, ref))
        for comp in self.board.components:
            nodes = models.get(comp.id, [])
            usual, ref = shared[comp.footprint.name], of(nodes)
            if ref is not None and ref != usual:
                self.board.apply({comp.id: replace(comp, model=ref)})
            elif usual and not nodes:
                self.board.apply({comp.id: replace(comp, model=TYPICAL)})

    def _model(self, node: Node, roots: list[Path]) -> ModelRef | None:
        path = _model_file(node.text(), self.files.folder, roots)
        if path is None:
            return _collected_model(node)
        offset, turn, scale = (
            [(part.get("xyz") or Node()).number(i, default) for i in range(3)]
            for part, default in (
                (node.get("offset") or Node(), 0.0),
                (node.get("rotate") or Node(), 0.0),
                (node.get("scale") or Node(), 1.0),
            )
        )
        if len(set(scale)) != 1 or not 0 < scale[0] < 1000:
            return None
        return ModelRef(
            str(path),
            (offset[0], offset[1], offset[2]),
            (-turn[0], -turn[1], -turn[2]),
            scale[0],
        )


# -- libraries on this computer ---------------------------------------------------------------


def _installations() -> Iterator[Path]:
    """Folders with KiCad's shared files, newest version first."""
    places = [Path(value) for key in ("ProgramFiles", "LOCALAPPDATA") if (value := os.environ.get(key))]
    bases = [base for place in places for base in (place / "KiCad", place / "Programs" / "KiCad")]
    found = [version for base in bases if base.is_dir() for version in base.iterdir() if version.is_dir()]
    found.sort(key=lambda p: [int(n) for n in re.findall(r"\d+", p.name)], reverse=True)
    yield from (p / "share" / "kicad" for p in found)
    yield Path("/usr/share/kicad")
    yield Path("/Applications/KiCad/KiCad.app/Contents/SharedSupport")


def _library_folders(project: Path) -> Iterator[Path]:
    """Folders that hold ``.pretty`` libraries."""
    yield project
    yield from (p for p in (project / "footprints", project / "lib", project / "library") if p.is_dir())
    yield from (p for root in _installations() if (p := root / "footprints").is_dir())


def _model_folders(project: Path) -> Iterator[Path]:
    yield from (p for root in _installations() if (p := root / "3dmodels").is_dir())


def _library_footprint(folders: list[Path], name: str, reader: FootprintReader, prefix: str) -> FootprintDef | None:
    library, _, item = name.rpartition(":")
    if not library or not item or {"/", "\\", ".."} & {library, item} or re.search(r"[/\\]|\.\.", library + item):
        return None
    for folder in folders:
        path = folder / f"{library}.pretty" / f"{item}.kicad_mod"
        try:
            if path.is_file():
                root = kicad.parse(path.read_text(encoding="utf-8", errors="replace"))
                if root.name in ("footprint", "module"):
                    return reader.read(root, prefix)[0]
        except (OSError, ProjectError):
            continue
    return None


def _collected(name: str) -> FootprintDef | None:
    """The footprint of KiCad's own library that comes with the program."""
    try:
        return collection().footprint_named(name.rpartition(":")[2])
    except CollectionError:
        return None


def _collected_model(node: Node) -> ModelRef | None:
    try:
        return collection().model_named(node.text(), placement(node))
    except CollectionError:
        return None


def _model_file(name: str, project: Path, roots: list[Path]) -> Path | None:
    """The STEP file that belongs to a model. KiCad names it with a variable and often as ``.wrl``."""
    if not name:
        return None
    rest = re.sub(r"^\$[({]\w+[)}][/\\]?", "", name)
    folders = [project] if "KIPRJMOD" in name else roots if rest != name else [project]
    for folder in folders:
        base = folder / rest.replace("\\", "/")
        for suffix in (".step", ".stp", ".STEP", ".stl"):
            if (path := base.with_suffix(suffix)).is_file():
                return path
    return None


__all__ = ["SUFFIXES", "load", "recognises"]
