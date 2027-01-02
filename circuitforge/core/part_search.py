"""Recommends parts of the library and of the parts collection for something that the library lacks.

The readers of files and pictures, the assistant and the window all ask here, so that they recommend the same.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from difflib import get_close_matches
from urllib.parse import quote_plus

from .collection import CollectionError, Part, collection
from .counterparts import same_pins, spellings
from .schematic import PinDef, SymbolDef
from .symbols import symbol_library

#: How people call things, and the words of the library for them.
_SYNONYMS = (
    (r"\b(?:7|seven)[\s-]*seg\w*(?:\s+display)?\b", "7-segment"),
    (r"\bdip[\s-]*sw\w*\b|\bdipsw\w*\b", "dip switch"),
    (
        r"\b(\d+)[\s-]*(?:way|bit|position|pos|pole)s?\b(?=.*\bdip switch\b)|(?<=dip switch )(\d+)[\s-]*(?:way|bit|position|pos)s?\b",
        r"\1\2",
    ),
    (r"\bopto[\s-]*(?:coupler|isolator)\b|\bphotocoupler\b", "optocoupler"),
    (r"\bldr\b|\blight[\s-]dependent resistor\b", "photoresistor"),
    (r"\bpot\b|\btrimmer\b|\btrimpot\b", "potentiometer"),
    (r"\bop[\s-]?amps?\b", "operational amplifier"),
    (r"\b(?:bridge rectifier|diode bridge|rectifier bridge)\b", "bridge rectifier"),
    (r"\b(?:push[\s-]?button|tact(?:ile)? switch)\b", "push button"),
    (r"\bxtal\b", "crystal"),
)
_FILLERS = frozenset(
    [
        "a",
        "an",
        "the",
        "for",
        "with",
        "and",
        "or",
        "of",
        "to",
        "in",
        "on",
        "part",
        "parts",
        "component",
        "components",
        "symbol",
        "symbols",
        "ic",
        "chip",
        "module",
        "generic",
        "common",
        "any",
        "some",
        "input",
        "output",
        "binary",
        "single",
        "one",
        "digit",
        "missing",
        "need",
        "needed",
        "7447-based",
        "based",
        "using",
    ]
)


@dataclass(frozen=True, slots=True)
class Recommendation:
    """A part that may be what is wanted."""

    name: str
    description: str
    group: str  # where it is from
    part: Part | None = None  # its entry in the collection; None for a part of the library

    def symbol(self) -> SymbolDef:
        return collection().symbol(self.part) if self.part else symbol_library()[self.name]

    def fits(self, pins: Sequence[PinDef]) -> dict[str, str] | None:
        """Which of its pins stands for each of ``pins``, or nothing when that is not certain."""
        found = same_pins(pins, self.symbol().pins)
        return found if found and len(set(found.values())) == len(found) else None


def recommend(text: str, pins: Sequence[PinDef] = (), most: int = 8) -> list[Recommendation]:
    """Parts for what somebody calls ``text``, the most likely first. With ``pins``, those that fit go first."""
    words = wanted_words(text)
    if not words:
        return []
    found: dict[str, Recommendation] = {}

    def take(entries: Iterable[Recommendation]) -> None:
        for entry in entries:
            found.setdefault(entry.name.casefold(), entry)

    numbers = [w for w in words if re.search(r"\d{2}", w)]
    for number in numbers:
        for spelled in spellings(number.upper()):
            take(_named(spelled))
    take(_library(words))
    take(_collected(" ".join(words), most))
    for left in range(len(words) - 1, 0, -1):  # fewer words, when nothing has them all
        if found:
            break
        for start in range(len(words) - left + 1):
            some = words[start : start + left]
            if left == 1 and not numbers and len(words) > 2:
                continue  # a single word of many says too little
            take(_library(some))
            take(_collected(" ".join(some), most))
    rows = list(found.values())
    if not rows:
        rows = [_of(p) for p in _similar(text)]
    if pins:
        rows = rows[: 3 * most]
        rows.sort(key=lambda r: r.fits(pins) is None)
    return rows[:most]


def find(name: str) -> SymbolDef | None:
    """The part that a name means without doubt, from the library or the collection."""
    folded = name.strip().casefold().replace(" ", "_")
    known = next((s for n, s in symbol_library().items() if n.casefold().replace(" ", "_") == folded), None)
    if known:
        return known
    if re.search(r"\d{2}", name) and " " not in name.strip():
        for spelled in spellings(name.strip().upper()):
            if exact := _named(spelled):
                return exact[0].symbol()
    try:
        parts = collection()
        parts.load()
    except CollectionError:
        return None
    return next((parts.symbol(p) for p in parts.parts if p.name.casefold() == folded), None)


def mentioned(text: str) -> list[SymbolDef]:
    """Parts of the collection whose numbers are in a text, such as the 74LS47 for "a circuit with a 7447"."""
    found: dict[str, SymbolDef] = {}
    for word in re.findall(r"(?<![\w.])[A-Za-z]{0,6}\d{2,}[A-Za-z0-9-]*(?![\w.])", text):
        if len(re.sub(r"\D", "", word)) < 3 or (re.fullmatch(r"\d+(?:[a-zA-Z]{1,3})?", word) and not _is_number(word)):
            continue
        if (symbol := find(word)) and symbol.name not in symbol_library():
            found.setdefault(symbol.name, symbol)
    return list(found.values())[:6]


def wishes(text: str) -> list[tuple[str, list[Recommendation]]]:
    """The parts that a request names by what they do, such as a 7-segment display, each with recommendations."""
    low = " ".join(text.casefold().split())
    found = []
    for pattern, word in _SYNONYMS:
        if "\\" not in word and (said := re.search(pattern, low)) and (near := recommend(said[0], most=4)):
            found.append((said[0], near))
    return found


def _is_number(word: str) -> bool:
    """Plain digits that are a part number, not a value such as 220 or 1000."""
    return bool(re.fullmatch(r"(?:74\d{2,3}|54\d{2}|40\d{2}|45\d{2}|78\d{2}|79\d{2})[A-Za-z]{0,2}", word))


def web_searches(text: str) -> list[tuple[str, str]]:
    """Where a part can be downloaded for KiCad, which the program imports. Opened only when the user wants to."""
    query = quote_plus(" ".join(text.split())[:80])
    return [
        ("SnapMagic", f"https://www.snapeda.com/search/?q={query}"),
        ("Component Search Engine", f"https://componentsearchengine.com/search?term={query}"),
        ("Ultra Librarian", f"https://app.ultralibrarian.com/search?queryText={query}"),
    ]


def wanted_words(text: str) -> list[str]:
    text = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", text)  # SegmentDisplay
    low = " ".join(re.sub(r"[_,;():]+", " ", text.casefold()).split())
    for pattern, word in _SYNONYMS:
        low = re.sub(pattern, word, low)
    words = [w for w in low.split() if w not in _FILLERS]
    return list(dict.fromkeys(words))[:6]


def _of(part: Part) -> Recommendation:
    return Recommendation(part.name, part.description, part.group, part)


def _named(name: str) -> list[Recommendation]:
    """Parts of this name, in all of its packages."""
    for known in symbol_library().values():
        if known.name.upper() == name and not known.power:
            return [Recommendation(known.name, known.description, known.category)]
    try:
        found = collection().search(name)
    except CollectionError:
        return []
    exact = [p for p in found if isinstance(p, Part) and p.name.upper() == name]
    more = [p for p in found if isinstance(p, Part) and re.match(rf"{re.escape(name)}[-_/]", p.name.upper())]
    # Of several packages, one with leads comes first, because it is the easiest to solder.
    more.sort(key=lambda p: not (p.footprints and re.match(r"DIP-|TO-", collection().footprints[p.footprints[0]].name)))
    return [_of(p) for p in (*exact, *more)[:3]]


def _plain(word: str) -> str:
    return re.sub(r"[-\s]", "", word)


def _library(words: Sequence[str]) -> list[Recommendation]:
    """Parts of the library with every word. A count fits the two digits at the end of a name."""
    found = []
    for known in symbol_library().values():
        if known.power or known.virtual:
            continue
        said = _plain(f"{known.name} {known.description} {known.category}".casefold().replace("_", " "))
        tail = re.search(r"_(?:\dx)?(\d\d)$", known.name)
        if all((tail and int(tail[1]) == int(w)) if w.isdigit() and len(w) < 3 else _plain(w) in said for w in words):
            found.append(Recommendation(known.name, known.description, known.category))
    return found


def _collected(text: str, most: int) -> list[Recommendation]:
    try:
        found = collection().search(text)
    except CollectionError:
        return []
    return [_of(p) for p in found[:most] if isinstance(p, Part)]


def _similar(text: str) -> list[Part]:
    """Parts with the same number, or with a word that is written almost like this."""
    try:
        parts = collection()
        near = [p for p in parts.similar(text) if isinstance(p, Part)]
        if near:
            return near
        known = {w for p in parts.parts for w in re.findall(r"[a-z]{4,}", p.description.casefold())}
        meant = [get_close_matches(w, known, 1, 0.8) for w in wanted_words(text) if len(w) > 3]
        words = [m[0] for m in meant if m]
        return [p for p in parts.search(" ".join(words)) if isinstance(p, Part)] if words else []
    except CollectionError:
        return []


__all__ = ["Recommendation", "find", "mentioned", "recommend", "wanted_words", "web_searches", "wishes"]
