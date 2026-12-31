"""The user's own symbols and footprints.

They are kept in one JSON file outside of any project, so that every project
can use them. Designs hold copies of the parts they use, and therefore never
depend on this file. The same format serves for handing parts on to others.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from .library import builtin_library, set_own_footprints
from .model import FootprintDef
from .project import ProjectError, _footprint_in, _footprint_out, _symbol_in, _symbol_out, write_atomic
from .schematic import SymbolDef
from .symbols import builtin_symbols, set_own_symbols

FORMAT = "circuitforge-library"
FORMAT_VERSION = 1
SUFFIX = ".cflib"
FILE_NAME = f"my-parts{SUFFIX}"
#: Category of parts whose author did not choose one.
CATEGORY = "My parts"
LONGEST_NAME = 120  # some footprints of KiCad need that many

Part = SymbolDef | FootprintDef


class LibraryError(Exception):
    """The library cannot be read or written; the message is meant for the user."""


@dataclass
class Parts:
    """A set of own parts, by name."""

    symbols: dict[str, SymbolDef] = field(default_factory=dict)
    footprints: dict[str, FootprintDef] = field(default_factory=dict)

    def of(self, part: Part) -> dict[str, Any]:
        return self.symbols if isinstance(part, SymbolDef) else self.footprints

    def __len__(self) -> int:
        return len(self.symbols) + len(self.footprints)


def clean_name(text: str) -> str:
    """A usable part name, or LibraryError with the reason."""
    name = " ".join(text.split())
    if not name:
        raise LibraryError("The part needs a name")
    if len(name) > LONGEST_NAME:
        raise LibraryError(f"The name is longer than {LONGEST_NAME} characters")
    if not name.isprintable():
        raise LibraryError("The name has characters that cannot be shown")
    return name


def is_builtin(kind: type, name: str) -> bool:
    known: Iterable[str] = builtin_symbols() if kind is SymbolDef else builtin_library()
    return name.casefold() in {n.casefold() for n in known}


def free_name(kind: type, wanted: str, taken: Iterable[str]) -> str:
    """The wanted name, or one like it that no other part has."""
    used = {n.casefold() for n in taken}
    name, n = wanted, 2
    while name.casefold() in used or is_builtin(kind, name):
        end = f"_{n}"
        name, n = wanted[: LONGEST_NAME - len(end)] + end, n + 1
    return name


def dumps(parts: Parts) -> str:
    raw = {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "units": "nm",
        "symbols": [_symbol_out(s) for _, s in sorted(parts.symbols.items())],
        "footprints": [_footprint_out(f) for _, f in sorted(parts.footprints.items())],
    }
    return json.dumps(raw, indent=1, ensure_ascii=False) + "\n"


def loads(text: str) -> Parts:
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise LibraryError(f"The file is not valid JSON ({exc})") from exc
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise LibraryError("This is not a CircuitForge parts library")
    version = raw.get("format_version")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise LibraryError("The library has no valid format version")
    if version > FORMAT_VERSION:
        raise LibraryError(
            "This library was saved by a newer version of CircuitForge. Update the application to use it."
        )
    found = Parts()
    try:
        for item in raw["symbols"]:
            symbol = _symbol_in(str(item["name"]), item)
            found.symbols[clean_name(symbol.name)] = replace(symbol, name=clean_name(symbol.name))
        for item in raw["footprints"]:
            footprint = _footprint_in(str(item["name"]), item)
            found.footprints[clean_name(footprint.name)] = replace(footprint, name=clean_name(footprint.name))
    except ProjectError as exc:
        raise LibraryError(str(exc)) from exc
    except (KeyError, TypeError, ValueError, AttributeError) as exc:
        raise LibraryError(f"The file is damaged: {exc}") from exc
    return found


def read_file(path: Path) -> Parts:
    try:
        return loads(path.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise LibraryError(f"{path.name} is not a text file") from exc
    except OSError as exc:
        raise LibraryError(f"Could not open {path}: {exc.strerror or exc}") from exc
    except LibraryError as exc:
        raise LibraryError(f"{path.name}: {exc}") from exc


def write_file(path: Path, parts: Parts) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        write_atomic(path, dumps(parts))
    except OSError as exc:
        raise LibraryError(f"Could not save {path}: {exc.strerror or exc}") from exc


class UserLibrary:
    """The library file of this user. Every change is written at once."""

    def __init__(self, folder: Path) -> None:
        self.path = folder / FILE_NAME
        self.parts = Parts()
        self.problem = ""  # why the parts could not be read

    def load(self) -> None:
        """Read the file and offer its parts to the program. A damaged file is reported and kept."""
        self.problem = ""
        if self.path.exists():
            try:
                self.parts = read_file(self.path)
            except LibraryError as exc:
                self.problem = f"Your own parts could not be read. {exc}"
                try:
                    self.parts = read_file(self._backup)
                    self.problem += " The version before the last change is used instead."
                except LibraryError:
                    self.parts = Parts()
        else:
            self.parts = Parts()
        self._offer()

    @property
    def _backup(self) -> Path:
        return self.path.with_name(self.path.name + ".bak")

    def _offer(self) -> None:
        # A later version of the program may bring a part with the name of an own one. The built-in one wins then.
        symbols = {n: s for n, s in self.parts.symbols.items() if not is_builtin(SymbolDef, n)}
        footprints = {n: f for n, f in self.parts.footprints.items() if not is_builtin(FootprintDef, n)}
        set_own_symbols(symbols)
        set_own_footprints(footprints)

    def names(self, kind: type) -> list[str]:
        return list(self.parts.symbols if kind is SymbolDef else self.parts.footprints)

    def existing(self, kind: type, name: str) -> str | None:
        """An own part with this name, whatever its capitals."""
        return next((n for n in self.names(kind) if n.casefold() == name.casefold()), None)

    def _change(self, add: Iterable[Part], remove: Iterable[tuple[type, str]] = ()) -> None:
        """Change the file as it is now, because another window may have changed it as well."""
        parts = Parts(dict(self.parts.symbols), dict(self.parts.footprints))
        intact = self.path.exists()
        if intact:
            try:
                parts = read_file(self.path)
            except LibraryError as exc:
                if "newer version" in str(exc):
                    raise
                self._set_aside()
                intact = False
        for kind, name in remove:
            (parts.symbols if kind is SymbolDef else parts.footprints).pop(name, None)
        for part in add:
            known = parts.of(part)
            for other in [n for n in known if n.casefold() == part.name.casefold()]:
                del known[other]
            known[part.name] = part
        try:
            if intact:
                shutil.copyfile(self.path, self._backup)
        except OSError as exc:
            raise LibraryError(f"Could not save {self._backup}: {exc.strerror or exc}") from exc
        write_file(self.path, parts)
        self.parts, self.problem = parts, ""
        self._offer()

    def _set_aside(self) -> None:
        n = 1
        while (kept := self.path.with_name(f"{self.path.stem}-damaged-{n}{SUFFIX}")).exists():
            n += 1
        try:
            self.path.rename(kept)
        except OSError as exc:
            raise LibraryError(f"Could not keep a copy of the damaged {self.path}: {exc.strerror or exc}") from exc

    def save(self, *parts: Part) -> None:
        """Add parts, or replace those with the same name."""
        checked: list[Part] = []
        for part in parts:
            name = clean_name(part.name)
            if is_builtin(type(part), name):
                raise LibraryError(f"{name} is the name of a built-in part. Choose another name")
            checked.append(replace(part, name=name))
        self._change(checked)

    def delete(self, kind: type, name: str) -> None:
        self._change((), [(kind, name)])

    def take_in(self, new: Parts) -> dict[str, str]:
        """Add the parts of another library. Returns the parts that got another name, as old and new name.

        Nothing that is there is replaced. Equal parts are left out, and footprints that
        got another name are followed by the symbols that suggest them.
        """
        self.load_again()
        renamed: dict[str, str] = {}
        follow: dict[str, str] = {}
        added: list[Part] = []
        taken = list(self.parts.footprints)
        for name, footprint in new.footprints.items():
            if self.parts.footprints.get(name) == footprint:
                continue
            free = free_name(FootprintDef, name, taken)
            taken.append(free)
            added.append(replace(footprint, name=free))
            if free != name:
                renamed[name] = follow[name] = free
        taken = list(self.parts.symbols)
        for name, symbol in new.symbols.items():
            symbol = replace(symbol, footprints=tuple(follow.get(f, f) for f in symbol.footprints))
            if self.parts.symbols.get(name) == symbol:
                continue
            free = free_name(SymbolDef, name, taken)
            taken.append(free)
            added.append(replace(symbol, name=free))
            if free != name:
                renamed[name] = free
        if added:
            self._change(added)
        return renamed

    def load_again(self) -> None:
        """Take over what another window changed. What cannot be read leaves the parts as they are."""
        if self.path.exists():
            try:
                self.parts = read_file(self.path)
            except LibraryError:
                return
            self._offer()
