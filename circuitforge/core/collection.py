"""The parts collection: about 23,000 parts of KiCad's libraries, which come with the program.

``resources/parts/kicad.zip`` is made by ``packaging/make_parts.py``. Its index has one line for every part and
every footprint and is read when somebody first searches. The drawings are in chunks, and only the chunk with
the part that is looked at is read.

The data is a modified form of KiCad's libraries under CC BY-SA 4.0; see ``resources/parts/LICENSE.md``.
"""

from __future__ import annotations

import json
import re
import threading
import zipfile
from collections import OrderedDict
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

from .geometry import Point
from .meshes import placed_extent
from .model import FootprintDef
from .output_settings import ModelRef
from .part_models import KICAD
from .project import _footprint_in, _model_in, _symbol_in
from .schematic import SymbolDef

FILE = Path(__file__).resolve().parents[1] / "resources" / "parts" / "kicad.zip"
CHUNK = 64
_KEPT = 24  # chunks in memory
#: Libraries of parts that are no product; they come first among equals.
_BASICS = {"Device": 0, "Connector_Generic": 1, "Switch": 1}


class CollectionError(Exception):
    """The collection cannot be read; the message is meant for the user."""


def squeeze(data: Any) -> bytes:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


@dataclass(frozen=True, slots=True)
class Part:
    """A line of the collection: what is searched, and what the list shows."""

    index: int
    name: str
    library: str
    description: str
    keywords: str
    datasheet: str
    pins: int
    footprints: tuple[int, ...]  # those that fit, best first

    @property
    def group(self) -> str:
        return self.library.replace("_", " ")


@dataclass(frozen=True, slots=True)
class Print:
    """A footprint of the collection."""

    index: int
    name: str
    library: str
    description: str
    pads: frozenset[str]
    #: "l" for long holes that became round, "h" for pads of a special shape
    notes: str

    @property
    def group(self) -> str:
        return self.library.replace("_", " ")

    @property
    def long_holes(self) -> bool:
        return "l" in self.notes

    @property
    def special_pads(self) -> bool:
        return "h" in self.notes


Entry = Part | Print


def _plain(text: str) -> str:
    """For comparing: without capitals, and without the marks that people leave out."""
    return re.sub(r"[-_/. ]", "", text.casefold())


def pad_places(pads: Iterable[tuple[str, int, int]]) -> dict[str, Point]:
    """Where each pad number is. Several pads with one number count as their middle."""
    places: dict[str, list[Point]] = {}
    for number, x, y in pads:
        if number:
            places.setdefault(number, []).append((x, y))
    return {n: (sum(x for x, _ in at) // len(at), sum(y for _, y in at) // len(at)) for n, at in places.items()}


class Collection:
    def __init__(self, path: Path = FILE) -> None:
        self.path = path
        self.version = ""
        self.parts: list[Part] = []
        self.footprints: list[Print] = []
        self._models: dict[str, tuple[int, str, Any]] = {}
        self._texts: dict[int, tuple[str, str, str]] = {}
        self._by_name: dict[str, int] = {}
        self._shaped: dict[int, tuple[ModelRef, dict[str, Point]]] | None = None
        self._lock = threading.RLock()
        self._ready = False
        self._chunks: OrderedDict[str, list[Any]] = OrderedDict()

    def _read(self, name: str) -> Any:
        try:
            with zipfile.ZipFile(self.path) as archive:
                return json.loads(archive.read(name))
        except (OSError, KeyError, ValueError, zipfile.BadZipFile) as exc:
            raise CollectionError(f"The parts collection of the program cannot be read ({exc})") from exc

    def load(self) -> None:
        """Read the index. Takes a fraction of a second, once."""
        with self._lock:
            if self._ready:
                return
            raw = self._read("index.json")
            self.version = raw["version"]
            pads = [frozenset(p) for p in raw["pads"]]
            self.parts = [
                Part(i, name, library, text, words, sheet, pins, tuple(fits))
                for i, (name, library, text, words, sheet, pins, fits) in enumerate(raw["parts"])
            ]
            self.footprints = [
                Print(i, name, library, text, pads[mark], notes)
                for i, (name, library, text, mark, notes) in enumerate(raw["footprints"])
            ]
            self._models = {k: (v[0], v[1], v[2]) for k, v in raw["models"].items()}
            self._by_name = {}
            for entry in self.footprints:
                self._by_name.setdefault(entry.name, entry.index)
            for part in self.parts:
                self._texts[id(part)] = (
                    _plain(part.name),
                    part.name.casefold(),
                    f"{part.name} {part.group} {part.library} {part.description} {part.keywords}".casefold(),
                )
            for entry in self.footprints:
                self._texts[id(entry)] = (
                    _plain(entry.name),
                    entry.name.casefold(),
                    f"{entry.name} {entry.group} {entry.library} {entry.description}".casefold(),
                )
            self._ready = True

    # -- searching ------------------------------------------------------------------------

    def groups(self, footprints: bool = False) -> list[str]:
        self.load()
        entries: Iterable[Entry] = self.footprints if footprints else self.parts
        return sorted({e.group for e in entries}, key=str.casefold)

    def search(
        self, text: str, footprints: bool = False, group: str = "", pins: Iterable[str] | None = None
    ) -> list[Entry]:
        """Everything that contains every word, best first. ``pins`` asks for footprints with these pads."""
        self.load()
        words = text.casefold().split()
        whole, plain = text.casefold().strip(), _plain(text)
        plains = [_plain(w) for w in words]
        needed = frozenset(pins or ())
        entries: Iterable[Entry] = self.footprints if footprints else self.parts
        found: list[tuple[int, int, int, int, str, Entry]] = []
        for entry in entries:
            if group and entry.group != group:
                continue
            if needed and isinstance(entry, Print) and not needed <= entry.pads:
                continue
            short, name, everything = self._texts[id(entry)]
            if not all(w in everything or (p and p in short) for w, p in zip(words, plains, strict=True)):
                continue
            if name == whole or (plain and short == plain):
                rank = 0
            elif plain and short.startswith(plain):
                rank = 1
            elif plain and plain in short:
                rank = 2
            elif words and all(p and p in short for p in plains):
                rank = 3
            else:
                # Parts whose text has the words as whole words come before those that have them inside others.
                rank = 4 if all(re.search(rf"\b{re.escape(w)}\b", everything) for w in words) else 5
            extra = len(entry.pads - needed) if needed and isinstance(entry, Print) else 0
            found.append((rank, extra, _BASICS.get(entry.library, 2), len(name) if words else 0, name, entry))
        found.sort(key=lambda f: f[:5])
        return [f[5] for f in found]

    def similar(self, text: str) -> list[Entry]:
        """Parts with the same number in their name, for a name that is not there: 2N2222 leads to PN2222A."""
        numbers = sorted(re.findall(r"\d{3,}", text), key=len, reverse=True)
        return [e for e in self.search(numbers[0]) if numbers[0] in self._texts[id(e)][0]] if numbers else []

    # -- drawings -------------------------------------------------------------------------

    def _raw(self, kind: str, index: int) -> dict[str, Any]:
        name = f"{kind}/{index // CHUNK}.json"
        with self._lock:
            if name not in self._chunks:
                self._chunks[name] = self._read(name)
                while len(self._chunks) > _KEPT:
                    self._chunks.popitem(last=False)
            self._chunks.move_to_end(name)
            found = self._chunks[name][index % CHUNK]
        assert isinstance(found, dict)
        return found

    def footprint(self, entry: Print) -> FootprintDef:
        return _footprint_in(entry.name, self._raw("footprints", entry.index))

    def footprint_named(self, name: str) -> FootprintDef | None:
        self.load()
        index = self._by_name.get(name)
        return None if index is None else self.footprint(self.footprints[index])

    def shaped(self) -> dict[int, tuple[ModelRef, dict[str, Point]]]:
        """Every footprint with a 3D model: the model, and the place of each pad. Takes a second, once."""
        self.load()
        with self._lock:
            if self._shaped is None:
                found = {}
                for first in range(0, len(self.footprints), CHUNK):
                    for index, raw in enumerate(self._read(f"footprints/{first // CHUNK}.json"), first):
                        if model := raw.get("model"):
                            pads = pad_places((p["number"], p["x"], p["y"]) for p in raw["pads"])
                            found[index] = (_model_in(model), pads)
                self._shaped = found
            return self._shaped

    def symbol(self, part: Part, first: Print | None = None) -> SymbolDef:
        """The symbol of a part, with its footprints as suggestions. ``first`` is the one that was chosen."""
        raw = self._raw("symbols", part.index)
        names = [self.footprints[i].name for i in part.footprints]
        if first:
            names = [first.name, *(n for n in names if n != first.name)]
        return _symbol_in(part.name, {**raw, "footprints": names})

    def model_file(self, path: str) -> tuple[int, str] | None:
        """Size and checksum of a 3D model of KiCad's library."""
        self.load()
        found = self._models.get(path.removeprefix(KICAD))
        return found and found[:2]

    def model_named(self, name: str, place: ModelRef) -> ModelRef | None:
        """The model that a KiCad file means with ``${KICAD9_3DMODEL_DIR}/Package_SO.3dshapes/SOIC-8.wrl``."""
        match = re.match(r"^\$[({]KI\w+[)}][/\\](.+)\.(?:wrl|step|stp)$", name, re.IGNORECASE)
        if match is None:
            return None
        self.load()
        key = match[1].replace("\\", "/") + ".step"
        if (found := self._models.get(key)) is None:
            return None
        return replace(place, path=KICAD + key, extent=placed_extent(found[2], place))


_shared: Collection | None = None


def collection() -> Collection:
    global _shared
    if _shared is None:
        _shared = Collection()
    return _shared
