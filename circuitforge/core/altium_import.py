"""Turns an Altium project into a new CircuitForge project. Altium's files are only read."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from typing import Any

from . import altium
from .altium import Files
from .altium_board import BoardReader
from .altium_sheet import SheetReader
from .converting import Converter, sorted_names
from .imported import Imported
from .ole import MAGIC
from .project import Project, ProjectError
from .schematic import Symbol

SUFFIXES = altium.SUFFIXES
recognises = altium.is_altium


def load(path: Path) -> Imported:
    """Read the whole project that a file belongs to, as a new project that has not been saved yet."""
    return _Converter(altium.find_files(path)).run()


class _Converter(Converter):
    program = "Altium"

    def __init__(self, files: Files) -> None:
        super().__init__(files.name)
        self.files = files

    def run(self) -> Imported:
        files = self.files
        board = None
        if files.board:
            board = self._board(files.board)
        sheets = None
        if files.sheets:
            sheets = SheetReader(self, files, board.paths if board else {})
            sheets.run()
        if files.chosen:
            self.note(f"{files.chosen} is one sheet of {files.name}, so the whole project was opened.", check=False)
        if len(files.boards) > 1 and files.board:
            others = [p.name for p in files.boards if p != files.board]
            self.note(
                f"The project has more than one PCB. {files.board.name} was opened. To see another one, open its file.",
                others,
            )
        self._link(sheets)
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
        return Imported(Project(self.board, self.sheet), "Altium Designer", self.notes, counts)

    def _board(self, path: Path) -> BoardReader:
        with_text = path.suffix.lower() == ".cspcbdoc"
        try:
            file = altium.open_compound(path)
        except ProjectError as error:
            if self._is_text(path):
                raise ProjectError(
                    f"{path.name} was saved as text. In Altium, choose File, Save As, and the type “PCB Binary Files”."
                ) from error
            raise ProjectError(f"{path.name}: {error}") from error
        if with_text or "BOARD6/DATA" not in file:
            raise ProjectError(
                f"{path.name} keeps its data in another way than Altium Designer does, so CircuitForge cannot read it."
                " CircuitStudio can save the board for Altium Designer."
            )
        try:
            reader = BoardReader(self, file)
            reader.run()
        except ProjectError as error:
            raise ProjectError(f"{path.name}: {error}") from error
        return reader

    @staticmethod
    def _is_text(path: Path) -> bool:
        with path.open("rb") as file:
            return not file.read(8).startswith(MAGIC) and path.stat().st_size > 8

    # -- both together ------------------------------------------------------------------------

    def _link(self, sheets: SheetReader | None) -> None:
        """Tie the board parts to their symbols and bring the two in step."""
        changes: dict[str, Any] = {}
        for comp in self.board.components:
            symbol = self.sheet.objects.get(sheets.linked.get(comp.id, "")) if sheets else None
            if isinstance(symbol, Symbol):
                changes[comp.id] = replace(comp, symbol=symbol.id, ref=symbol.ref)
        self._tie(changes)
        if not sheets:
            return
        placed = {c.symbol for c in self.board.components}
        absent = []
        for symbol in self.sheet.parts:
            if symbol.id not in placed:
                name = sheets.wanted.get(symbol.id)
                absent.append(f"{symbol.ref} ({name})" if name else symbol.ref)
        if absent:
            self.note(
                "These parts are not on the PCB in Altium. Their footprints are in Altium's own libraries, so choose one"
                " here before you place them.",
                sorted_names(absent),
                check=not self.board.components,
            )
        if self.board.components:
            self._bring_in_step(self.library)
