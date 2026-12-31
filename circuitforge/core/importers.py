"""The programs whose projects CircuitForge can open.

To add a format, write a module that reads it into an :class:`Imported` and add
a line to :data:`IMPORTERS`. The menu, the file dialog, **Open**, the command
line and the report take everything from here.

Files are told apart by their content. Names only choose what a dialog shows,
because several programs share extensions such as ``.brd`` and ``.sch``.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from . import kicad_import, proteus, proteus_import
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
    Importer("Proteus 8", (proteus.SUFFIX,), proteus.is_proteus, proteus_import.load),
)

_OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


def find_importer(path: Path) -> Importer | None:
    return next((i for i in IMPORTERS if i.recognises(path)), None)


def known_program(path: Path) -> str | None:
    """The program that made a file which CircuitForge knows but cannot open yet."""
    try:
        with path.open("rb") as file:
            start = file.read(400)
    except OSError:
        return None
    suffix = path.suffix.lower()
    if start.lstrip().startswith((b"(kicad_pcb", b"(kicad_sch", b"(kicad_symbol_lib")) or suffix == ".kicad_pro":
        return "KiCad"
    if (start.startswith(_OLE) and suffix in (".pcbdoc", ".schdoc")) or suffix == ".prjpcb":
        return "Altium Designer"
    if b"<eagle" in start:
        return "EAGLE"
    if suffix in (".dsn", ".lyt") and (b"ISIS" in start or b"ARES" in start):
        return "Proteus 7 or older"
    return None
