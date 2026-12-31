"""Finds out what a file is, for files that CircuitForge cannot open.

Many programs share extensions: a ``.sch`` may come from KiCad, EAGLE, gEDA,
Xschem, Qucs and others. So the content decides, and the name only counts for
formats whose content says nothing. Nothing here is needed to open a file; it
gives the user a useful answer instead of "unknown file".
"""

from __future__ import annotations

import re
import zipfile
from dataclasses import dataclass
from pathlib import Path

_START = 6_000
OLE = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"


@dataclass(frozen=True, slots=True)
class Known:
    #: "EAGLE", or "" when many programs write such files
    program: str
    #: what it holds, as in "an EAGLE board" or "a 3D model"
    what: str
    #: what the user can do instead
    advice: str = ""


_THROUGH_KICAD = (
    "KiCad is free and can open it: use File, Import Non-KiCad Project there, save the result, and open the KiCad"
    " project here."
)
_WHOLE = "Open the project (.PrjPcb), the board (.PcbDoc) or the schematic (.SchDoc) instead."
_DAMAGED = "It seems to be damaged. Open it in Altium, save it, and try again."
_NO_WAY = "CircuitForge cannot open these files yet."

# (pattern in the first bytes, program, what, advice). The first match wins.
_CONTENT: tuple[tuple[bytes, str, str, str], ...] = (
    (rb"^\s*\(kicad_symbol_lib|^EESchema-LIBRARY", "KiCad", "symbol library", "Open the project that uses it."),
    (rb"^\s*\((?:footprint|module)\s|^PCBNEW-LibModule", "KiCad", "footprint", "Open the project that uses it."),
    (rb"^EESchema Schematic File", "KiCad 5 or older", "schematic", "Open it in a newer KiCad, save it, and try again."),
    (rb"^PCBNEW-BOARD", "KiCad 4 or older", "board", "Open it in a newer KiCad, save it, and try again."),
    (rb"<eagle\s", "EAGLE or Fusion", "design", _THROUGH_KICAD),
    (rb"^\|RECORD=|^\s*\[Design\]\s+Version=", "Altium Designer", "file", _WHOLE),
    (rb"^PCB FILE \d", "Protel Autotrax", "board", _NO_WAY),
    (rb"^ACCEL_ASCII", "P-CAD", "design", _NO_WAY),
    (rb"^\s*\(CADSTAR(?:PCB|SCM)", "CADSTAR", "design", _THROUGH_KICAD),
    (rb"^!PADS-", "PADS", "board", _NO_WAY),
    (rb"^\*PADS-LOGIC", "PADS Logic", "schematic", _NO_WAY),
    (rb"^\s*\(ExpressProject", "OrCAD Capture", "project", _NO_WAY),
    (rb"^\s*\(pcb\s", "", "a Specctra file for autorouters", "It has no complete design. Open the project it was made from."),
    (rb"^\s*\(librepcb", "LibrePCB", "design", _NO_WAY),
    (rb"^v \{xschem", "Xschem", "schematic", _NO_WAY),
    (rb"^v 20\d{6} \d", "gEDA or Lepton EDA", "schematic", _NO_WAY),
    (rb"(?m)^PCB\s*[\[(]\s*\"", "gEDA PCB", "board", _NO_WAY),
    (rb"ha:pcb-rnd-board", "pcb-rnd", "board", _NO_WAY),
    (rb"^Version 4\r?\nSHEET ", "LTspice", "schematic", _NO_WAY),
    (rb"^Version 4\r?\nSymbolType", "LTspice", "symbol", _NO_WAY),
    (rb"^<Qucs", "Qucs", "schematic", _NO_WAY),
    (rb"<TinyCAD", "TinyCAD", "schematic", _NO_WAY),
    (rb"<module[^>]+fritzingVersion", "Fritzing", "design", _NO_WAY),
    (rb"<Source Type=\"DipTrace", "DipTrace", "design", _NO_WAY),
    (rb"ElectronicsWorkbenchXML", "NI Multisim or Ultiboard", "design", _NO_WAY),
    (rb"^\x06\x33\xaa\xff", "Sprint Layout", "board", "Export Gerber files there. CircuitForge can show those."),
    (rb"<IPC-2581", "", "an IPC-2581 production file", _NO_WAY),
    (rb"^(?:C[^\n]*\n)*C\s+IPC-D-356|^P\s+JOB\s", "", "a net list for electrical tests (IPC-D-356)", ""),
    (rb"^ISO-10303-21", "", "a 3D model (STEP)", "In the 3D view, choose a part and use it with “Choose model file”."),
    (rb"^#VRML", "", "a 3D model (VRML)", "The 3D view uses STEP and STL models."),
    (rb"^\s*0\s*\r?\nSECTION", "", "a DXF drawing", _NO_WAY),
    (rb"^%PDF", "", "a PDF document", "It is a picture of a design, not the design itself."),
    (rb"<svg[\s>]", "", "a drawing (SVG)", "It is a picture of a design, not the design itself."),
    (rb"\"editorVersion\"|\"docType\"\s*:\s*\"?[1-9]", "EasyEDA", "design", _THROUGH_KICAD),
)  # fmt: skip

# Extensions of formats whose content does not say what they are.
_NAMES: dict[str, tuple[str, str, str]] = {
    ".pcbdoc": ("Altium Designer", "board", _DAMAGED),
    ".cmpcbdoc": ("CircuitMaker", "board", _THROUGH_KICAD),
    ".cspcbdoc": ("CircuitStudio", "board", _THROUGH_KICAD),
    ".schdoc": ("Altium Designer", "schematic", _DAMAGED),
    ".prjpcb": ("Altium Designer", "project", _DAMAGED),
    ".pcblib": ("Altium Designer", "footprint library", _WHOLE),
    ".schlib": ("Altium Designer", "symbol library", _WHOLE),
    ".intlib": ("Altium Designer", "library", _WHOLE),
    ".epro": ("EasyEDA Pro", "project", _THROUGH_KICAD),
    ".epro2": ("EasyEDA Pro", "project", _NO_WAY),
    ".eprj2": ("EasyEDA Pro", "project", _NO_WAY),
    ".eprj3": ("EasyEDA Pro", "project", _NO_WAY),
    ".epcb": ("EasyEDA Pro", "board", _NO_WAY),
    ".esch": ("EasyEDA Pro", "schematic", _NO_WAY),
    ".dip": ("DipTrace", "board", _NO_WAY),
    ".dch": ("DipTrace", "schematic", _NO_WAY),
    ".eli": ("DipTrace", "library", _NO_WAY),
    ".opj": ("OrCAD Capture", "project", _NO_WAY),
    ".olb": ("OrCAD Capture", "library", _NO_WAY),
    ".dra": ("Cadence Allegro", "footprint", _NO_WAY),
    ".psm": ("Cadence Allegro", "footprint", _NO_WAY),
    ".cpa": ("CADSTAR", "board", _THROUGH_KICAD),
    ".csa": ("CADSTAR", "schematic", _THROUGH_KICAD),
    ".fzz": ("Fritzing", "design", _NO_WAY),
    ".fz": ("Fritzing", "design", _NO_WAY),
    ".fzp": ("Fritzing", "part", _NO_WAY),
    ".lay": ("Sprint Layout", "board", "Export Gerber files there. CircuitForge can show those."),
    ".lay6": ("Sprint Layout", "board", "Export Gerber files there. CircuitForge can show those."),
    ".t3001": ("Target 3001!", "project", _NO_WAY),
    ".lpp": ("LibrePCB", "project", _NO_WAY),
    ".lpz": ("LibrePCB", "project", _NO_WAY),
    ".hprj": ("Horizon EDA", "project", _NO_WAY),
    ".fpc": ("FreePCB", "board", _NO_WAY),
    ".asy": ("LTspice", "symbol", _NO_WAY),
    ".ewprj": ("NI Ultiboard", "board", _NO_WAY),
    ".ewprjz": ("NI Ultiboard", "board", _NO_WAY),
    ".ppr": ("Pulsonix", "project", _NO_WAY),
    ".gerberset": ("gerbonara", "list of production files", "Open the folder with the Gerber files instead."),
}
_NAMES |= {f".ms{n}": ("NI Multisim", "schematic", _NO_WAY) for n in range(7, 15)}
_CODE = "It holds a program, not a circuit. CircuitForge does not work with programs."
_PROGRAMS = {
    "Arduino": (".ino", ".pde"),
    "PlatformIO": ("platformio.ini",),
    "STM32CubeIDE": (".ioc", ".cproject"),
    "Keil µVision": (".uvproj", ".uvprojx", ".uvoptx"),
    "IAR Embedded Workbench": (".ewp", ".eww"),
    "MPLAB X": (".mc3",),
    "ESP-IDF": ("sdkconfig",),
    "Quartus Prime": (".qpf", ".qsf"),
    "Vivado": (".xpr",),
    "Lattice Diamond": (".ldf", ".lpf"),
    "ModelSim": (".mpf", ".mti"),
    "MATLAB or Simulink": (".m", ".mlx", ".slx", ".mdl"),
    "LabVIEW": (".lvproj", ".vi"),
}
_NAMES |= {ending: (program, "project", _CODE) for program, endings in _PROGRAMS.items() for ending in endings}
_NAMES |= dict.fromkeys((".v", ".sv", ".vhd"), ("", "a hardware description", _CODE))
_NAMES |= dict.fromkeys((".hex", ".elf"), ("", "a program for a microcontroller", _CODE))
_NAMES |= dict.fromkeys((".igs", ".iges"), ("", "a 3D model (IGES)", "The 3D view uses STEP and STL models."))
_NAMES |= dict.fromkeys(
    (".csv", ".xlsx", ".xls", ".bom", ".pos", ".pnp"),
    ("", "a list, such as parts or placements", "It has no circuit in it. Open the project it was made from."),
)

# What is in an archive: (pattern for a member's name, program, what, advice)
_INSIDE: tuple[tuple[str, str, str, str], ...] = (
    (r"\.fz$", "Fritzing", "design", _NO_WAY),
    (r"\.lpp$|(?:^|/)\.librepcb-project$", "LibrePCB", "project", _NO_WAY),
    (r"\.epcb$|\.esch$|(?:^|/)project\.json$", "EasyEDA Pro", "project", _THROUGH_KICAD),
    (r"\.kicad_(?:pro|sch|pcb)$", "KiCad", "project in an archive", "Extract the archive, and open the .kicad_pro file."),
    (r"\.pdsprj$", "Proteus", "project in an archive", "Extract the archive, and open the .pdsprj file."),
    (r"\.(?:PrjPcb|PcbDoc|SchDoc)$", "Altium Designer", "project in an archive", "Extract the archive, and open the .PrjPcb file."),
    (r"(?:^|/)matrix/matrix$", "", "ODB++ production data", "Ask for Gerber files. CircuitForge can show those."),
    (r"^xl/workbook\.xml$", "", "a list, such as parts or placements", ""),
)  # fmt: skip


def recognise(path: Path) -> Known | None:
    """What the file is, or None. Only reads its beginning."""
    try:
        with path.open("rb") as file:
            start = file.read(_START)
            found = _archive(path) if start.startswith(b"PK") else None
    except (OSError, zipfile.BadZipFile, ValueError, NotImplementedError):
        return None
    if found:
        return found
    name, ending = path.name.lower(), path.suffix.lower()
    text = start.removeprefix(b"\xef\xbb\xbf")
    if start[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = start.decode("utf-16", "ignore").encode()
    elif re.match(rb"(?:[ -~]\0){8}", start):  # newer LTspice, without the mark at the beginning
        text = start.decode("utf-16-le", "ignore").encode()
    if ending in (".dsn", ".lyt", ".pwi") and (b"ISIS" in start or b"ARES" in start):
        return Known("Proteus 7 or older", "design", "Open it in Proteus 8, save it as a project, and open that here.")
    for pattern, program, what, advice in _CONTENT:
        if re.search(pattern, text):
            return Known(program, what, advice)
    if start.startswith(OLE) and ending in (".dsn", ".olb"):
        return Known("OrCAD Capture", "schematic", _NO_WAY)
    if start[:1] == b"\x10" and ending in (".brd", ".sch", ".lbr"):
        return Known("EAGLE 5 or older", "design", "Open it in EAGLE 6 or later and save it. " + _THROUGH_KICAD)
    if ending == ".brd" and re.match(rb"^..[\x10-\x1f]\x00", start, re.DOTALL):
        return Known("Cadence Allegro", "board", _NO_WAY)
    if ending in (".kicad_pro", ".pro") and b"{" in start[:20]:
        return Known("KiCad", "project", "Its schematic and board files are missing or damaged.")
    key = ending if ending in _NAMES else name
    return Known(*_NAMES[key]) if key in _NAMES else None


def _archive(path: Path) -> Known | None:
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()[:5000]
    for pattern, program, what, advice in _INSIDE:
        if any(re.search(pattern, n, re.IGNORECASE) for n in names):
            return Known(program, what, advice)
    return None


def explain(path: Path) -> str | None:
    """A sentence or two for the user, or None when nothing is known about the file."""
    known = recognise(path)
    if known is None:
        return None
    if known.program:
        what = f"a file of {known.program} ({known.what})"
    else:
        what = known.what
    return f"{path.name} is {what}. {known.advice}".strip()
