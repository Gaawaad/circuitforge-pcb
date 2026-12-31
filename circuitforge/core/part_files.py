"""Parts from files that a user downloaded, such as those of SnapMagic, Ultra Librarian or Component Search Engine.

All of these sites offer their parts for KiCad: a symbol, a footprint and often a 3D model, mostly in one ZIP
file. Nothing is unpacked to the disk; the archive is read in memory, with limits.
"""

from __future__ import annotations

import io
import re
import zipfile
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path, PurePosixPath

from . import kicad, kicad_library, part_models
from .collection import CollectionError, collection
from .converting import Simplified
from .kicad import Node
from .meshes import MODEL_FILES, MeshError, placed, read_model
from .model import FootprintDef
from .output_settings import ModelRef
from .project import ProjectError
from .user_library import CATEGORY, SUFFIX, LibraryError, Parts, clean_name, read_file

SYMBOLS, FOOTPRINT, FOLDER, ARCHIVE = ".kicad_sym", ".kicad_mod", ".pretty", ".zip"
PATTERNS = f"*{SUFFIX} *{SYMBOLS} *{FOOTPRINT} *{ARCHIVE}"
_LARGEST = 300_000_000
_MOST_FILES = 20_000
_MOST_PARTS = 5_000
_OTHERS = {
    ".schlib": "an Altium library",
    ".pcblib": "an Altium library",
    ".intlib": "an Altium library",
    ".lbr": "an EAGLE library",
    ".lib": "a library of an old program version",
    ".dcm": "a library of an old program version",
    ".olb": "an OrCAD library",
    ".dra": "an Allegro footprint",
    ".epw": "a part for the Ultra Librarian program",
}


@dataclass
class Found:
    """What a file holds, ready for the user's library."""

    parts: Parts = field(default_factory=Parts)
    notes: list[str] = field(default_factory=list)
    models: int = 0


@dataclass(slots=True)
class _Files:
    symbols: list[tuple[str, bytes]] = field(default_factory=list)
    footprints: list[tuple[str, bytes]] = field(default_factory=list)
    models: dict[str, tuple[str, bytes]] = field(default_factory=dict)  # by name without its ending
    others: set[str] = field(default_factory=set)

    def add(self, name: str, data: bytes) -> None:
        path = PurePosixPath(name)
        suffix = path.suffix.lower()
        if suffix == SYMBOLS:
            self.symbols.append((name, data))
        elif suffix == FOOTPRINT:
            self.footprints.append((name, data))
        elif suffix in MODEL_FILES:
            known = self.models.get(path.stem.casefold())
            if known is None or known[0].lower().endswith(".stl"):
                self.models[path.stem.casefold()] = (path.name, data)
        elif suffix in _OTHERS:
            self.others.add(_OTHERS[suffix])


def _wanted(name: str) -> bool:
    suffix = PurePosixPath(name).suffix.lower()
    return suffix in (SYMBOLS, FOOTPRINT, *MODEL_FILES) and "__MACOSX" not in name


def _unpack(files: _Files, data: bytes, depth: int = 0) -> None:
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        entries = [e for e in archive.infolist() if not e.is_dir()]
        if len(entries) > _MOST_FILES or sum(e.file_size for e in entries) > _LARGEST:
            raise LibraryError("The archive is too large")
        for entry in sorted(entries, key=lambda e: e.filename):
            name = entry.filename.replace("\\", "/")
            if _wanted(name):
                files.add(name, archive.read(entry))
            elif name.lower().endswith(ARCHIVE) and depth < 2:
                _unpack(files, archive.read(entry), depth + 1)
            else:
                files.add(name, b"")


def _collect(path: Path) -> _Files:
    files = _Files()
    if path.is_dir():
        inside = sorted(p for p in path.rglob("*") if p.is_file() and _wanted(p.name))
        if len(inside) > _MOST_FILES or sum(p.stat().st_size for p in inside) > _LARGEST:
            raise LibraryError("The folder is too large")
        for file in inside:
            files.add(file.relative_to(path).as_posix(), file.read_bytes())
        return files
    if path.stat().st_size > _LARGEST:
        raise LibraryError("The file is too large")
    data = path.read_bytes()
    if path.suffix.lower() == ARCHIVE:
        _unpack(files, data)
    else:
        files.add(path.name, data)
        if path.suffix.lower() == FOOTPRINT:
            # A model that lies beside the footprint belongs to the download.
            for beside in path.parent.iterdir():
                if beside.suffix.lower() in MODEL_FILES and beside.stat().st_size < _LARGEST // 4:
                    files.add(beside.name, beside.read_bytes())
    return files


def read(path: Path) -> Found:
    """The parts of a library file, a ZIP file or a folder. Raises LibraryError with the reason."""
    if path.suffix.lower() == SUFFIX:
        return Found(read_file(path))
    try:
        files = _collect(path)
        found = _convert(files)
    except (ProjectError, CollectionError) as exc:
        raise LibraryError(f"{path.name}: {exc}") from exc
    except LibraryError as exc:
        raise LibraryError(f"{path.name}: {exc}") from exc
    except OSError as exc:
        raise LibraryError(f"Could not open {path}: {exc.strerror or exc}") from exc
    except (zipfile.BadZipFile, NotImplementedError, RuntimeError, EOFError) as exc:  # damaged, or with a password
        raise LibraryError(f"{path.name} cannot be unpacked ({exc})") from exc
    if not len(found.parts):
        text = f"{path.name} has no symbol or footprint that can be imported."
        if files.others:
            text += f" It holds {' and '.join(sorted(files.others))}."
        raise LibraryError(f"{text} Download the part again and choose the format of KiCad 6 or later.")
    return found


def _parse(name: str, data: bytes, expected: Iterable[str]) -> Node:
    try:
        root = kicad.parse(data.decode("utf-8-sig", errors="replace"))
    except ProjectError as exc:
        raise ProjectError(f"{PurePosixPath(name).name}: {exc}") from exc
    if root.name not in expected:
        raise ProjectError(f"{PurePosixPath(name).name} is not a file of the kind its name says")
    return root


def _convert(files: _Files) -> Found:
    found = Found()
    simplified = Simplified()
    unplaced: list[str] = []
    for name, data in files.footprints:
        root = _parse(name, data, ("footprint", "module"))
        footprint, reader = kicad_library.read_footprint(root, CATEGORY)
        called = _name(PurePosixPath(name).stem)
        if not footprint.pads or called in found.parts.footprints:
            continue
        for mine, other in _pairs(simplified, reader.simplified):
            mine |= other
        ref, guessed = _model(files, root, called)
        if ref:
            found.models += 1
        if guessed:
            unplaced.append(called)
        found.parts.footprints[called] = replace(footprint, name=called, model=ref)
    _symbols(files, found)
    count = len(found.parts)
    if count > _MOST_PARTS:
        raise LibraryError(f"It has {count} parts. Import at most {_MOST_PARTS} at a time")
    # The library names each footprint after its symbol's first letter, such as Q or J.
    for symbol in found.parts.symbols.values():
        for wanted in symbol.footprints:
            if own := found.parts.footprints.get(wanted):
                found.parts.footprints[wanted] = replace(own, prefix=symbol.prefix)

    def note(text: str, names: Iterable[str] = ()) -> None:
        listed = list(names)
        more = f" and {len(listed) - 8} more" if len(listed) > 8 else ""
        found.notes.append(f"{text} {', '.join(listed[:8])}{more}".strip())

    simplified.report(note, "KiCad")
    if unplaced:
        note("The file does not say how the 3D model sits on these footprints. Compare them in the 3D view:", unplaced)
    return found


def _pairs(a: Simplified, b: Simplified) -> Iterator[tuple[set[str], set[str]]]:
    return ((getattr(a, k), getattr(b, k)) for k in ("shapes", "slots", "offsets", "paste"))


def _name(text: str) -> str:
    return clean_name("".join(c if c.isprintable() else " " for c in text)[:100])


def _symbols(files: _Files, found: Found) -> None:
    footprints = found.parts.footprints
    empty: list[str] = []
    for file, data in files.symbols:
        root = _parse(file, data, ("kicad_symbol_lib",))
        known = {s.text(): s for s in root.all("symbol")}
        for key in known:
            if kicad_library.is_power(key, known):
                continue
            made = kicad_library.read_symbol(key, known, CATEGORY)
            if made is None:
                empty.append(kicad.readable(key))
                continue
            name = _name(made.symbol.name.rpartition(":")[2])
            if name in found.parts.symbols:
                continue
            symbol = replace(made.symbol, name=name)
            found.parts.symbols[name] = replace(symbol, footprints=_footprints(made, footprints))
    if empty:
        found.notes.append(f"These symbols have no pins and were left out: {', '.join(empty[:8])}")


def _footprints(made: kicad_library.LibrarySymbol, own: dict[str, FootprintDef]) -> tuple[str, ...]:
    """The footprints of the same file that belong to a symbol, best first; else what the collection has."""
    pins = {p.number for p in made.symbol.pins}
    wanted = made.footprint.rpartition(":")[2]
    fits = [n for n, f in own.items() if pins <= set(f.pad_numbers)]
    if wanted in fits:
        return (wanted, *(n for n in fits if n != wanted and _alike(n, wanted)))
    known = collection().footprint_named(wanted) if wanted and wanted not in own else None
    if known and pins <= set(known.pad_numbers):
        return (wanted,)
    by_filter = [n for n in fits if any(kicad_library.suits(f, "", n) for f in made.filters)]
    return tuple(by_filter or (fits if len(own) == 1 else ()))


def _alike(a: str, b: str) -> bool:
    """Variants of one footprint, such as those of Ultra Librarian for loose and tight boards."""
    return re.sub(r"[-_][LMN]$", "", a) == re.sub(r"[-_][LMN]$", "", b)


def _model(files: _Files, root: Node, footprint: str) -> tuple[ModelRef | None, bool]:
    """The 3D model of a footprint, and whether its place had to be guessed."""
    named = kicad_library.model_of(root)
    place = named[1] if named else ModelRef("")
    guessed = False
    file = None
    if named:
        if known := collection().model_named(*named):
            return known, False
        file = files.models.get(PurePosixPath(named[0].replace("\\", "/")).stem.casefold())
    if file is None:
        file = files.models.get(footprint.casefold())
        if file is None and len(files.models) == 1 and len(files.footprints) == 1:
            file = next(iter(files.models.values()))
        guessed = file is not None
        place = ModelRef("") if guessed and not named else place
    if file is None:
        return None, False
    try:
        path = part_models.keep(*file)
        where = part_models.locate(path)
        assert where
        return replace(place, path=path, extent=placed(read_model(where), place).extent()), guessed
    except (MeshError, part_models.ModelError):
        return None, False


__all__ = ["PATTERNS", "Found", "read"]
