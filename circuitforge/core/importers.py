"""The programs whose projects CircuitForge can open.

To add a format, write a module that reads it into an :class:`Imported` and add
a line to :data:`IMPORTERS`. The menu, the file dialog, **Open**, the command
line and the report take everything from here.

Files are told apart by their content. Names only choose what a dialog shows,
because several programs share extensions such as ``.brd`` and ``.sch``. Files of
programs that are not here yet are named by :mod:`recognise`.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import altium_import, kicad_import, proteus, proteus_import
from .imported import Imported


@dataclass(frozen=True, slots=True)
class Importer:
    program: str
    suffixes: tuple[str, ...]
    recognises: Callable[[Path], bool]
    #: Reads the file without changing it; raises ProjectError with a text for the user.
    load: Callable[[Path], Imported]

    @property
    def patterns(self) -> str:
        return " ".join(f"*{s}" for s in self.suffixes)


IMPORTERS: tuple[Importer, ...] = (
    Importer("KiCad", kicad_import.SUFFIXES, kicad_import.recognises, kicad_import.load),
    Importer("Altium Designer", altium_import.SUFFIXES, altium_import.recognises, altium_import.load),
    Importer("Proteus 8", (proteus.SUFFIX,), proteus.is_proteus, proteus_import.load),
)


def find_importer(path: Path) -> Importer | None:
    return next((i for i in IMPORTERS if i.recognises(path)), None)
