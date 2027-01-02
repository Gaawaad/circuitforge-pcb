"""Finds the library part that a part from another program stands for.

A part is only exchanged when it is clear what it is: by its name, such as 74LS47, or by its kind, such as a
resistor with two pins. Which pin is which has to be certain too. Everything else stays as it was drawn, with
the reason, because a wrong pin is worse than a strange symbol.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Sequence
from dataclasses import dataclass, replace

from .collection import CollectionError, Part, collection
from .library import footprint_library
from .schematic import PinDef, Symbol, SymbolDef
from .symbols import BLOCKS, is_ground, is_supply, symbol_library


@dataclass(frozen=True, slots=True)
class Counterpart:
    """A part of the library that takes the place of a drawn one."""

    symbol: SymbolDef
    #: pin of the old symbol -> pin of the library part
    pins: dict[str, str]
    #: (pin, pad) of the library part where the two differ
    pin_map: tuple[tuple[str, str], ...]
    footprint: str | None
    #: pins that the old symbol did not have and that are open on purpose, such as the decimal point of a display
    unused: tuple[str, ...] = ()
    #: pins that the old symbol did not have and that may need a connection
    missing: tuple[str, ...] = ()
    #: pins of the old symbol that the user left without a place, so that they lose their connections
    dropped: tuple[str, ...] = ()


class NoCounterpart(Exception):
    """Says why a part has none, in words for the user."""


_Found = tuple[SymbolDef, dict[str, str]]


def counterpart(part: Symbol, pads: Collection[str] | None = None) -> Counterpart:
    """The library part for a symbol. ``pads`` are those of its footprint, which stays as it is."""
    if part.footprint and pads is None and (known := footprint_library().get(part.footprint)):
        pads = known.pad_numbers
    if part.symbol.power or not part.symbol.pins:
        raise NoCounterpart("it has no pins")
    what = _What(part)
    reason = "the library has no such part"
    for way in (_simple, _by_name, _diode, _transistor, _display, _dip_switch, _connector, _others):
        try:
            found = way(what)
        except CollectionError:
            found = None
        except NoCounterpart as exc:
            reason = str(exc)
            continue
        if found:
            try:
                return _fitted(part, *found, pads, way in (_by_name,))
            except NoCounterpart as exc:
                reason = str(exc)
    raise NoCounterpart(reason)


def counterpart_of(part: Symbol, symbol: SymbolDef, pads: Collection[str] | None = None) -> Counterpart:
    """What it takes to use ``symbol``, which the user picked, in the place of a part."""
    if part.footprint and pads is None and (known := footprint_library().get(part.footprint)):
        pads = known.pad_numbers
    pins = same_pins(part.symbol.pins, symbol.pins)
    if not pins:
        raise NoCounterpart("its pins are not those of this part")
    return _fitted(part, symbol, pins, pads, True)


def _fitted(
    part: Symbol, symbol: SymbolDef, pins: dict[str, str], pads: Collection[str] | None, strict: bool
) -> Counterpart:
    """Settle which pad each pin has."""
    if set(pins) != {p.number for p in part.symbol.pins} or len(set(pins.values())) != len(pins):
        raise NoCounterpart("its pins are not those of the library part")
    free = [p for p in symbol.pins if p.number not in pins.values()]
    if not part.footprint:
        names = tuple(p.number for p in free)
        unused, missing = ((), names) if strict else (names, ())
        return Counterpart(symbol, pins, (), _package(part, symbol), unused, missing)
    pad_of = {new: part.pad_for(old) for old, new in pins.items()}
    if pads is not None and not set(pad_of.values()) <= set(pads):
        raise NoCounterpart("its pins do not fit its footprint")
    left = [p for p in pads or () if p not in pad_of.values()]
    dropped = set()
    for pin in free:
        name = _stem(pin.name)
        pad = next((p for p in left if p == pin.number), None) or next(
            (p for p in left if name and _stem(p) == name), None
        )
        if pad:
            pad_of[pin.number] = pad
            left.remove(pad)
        elif strict:
            raise NoCounterpart("the library part has more pins than its footprint has pads")
        else:
            dropped.add(pin.number)
    if dropped:  # this one has fewer pins than the usual part, for example one common pin instead of two
        symbol = replace(symbol, name=part.symbol.name, pins=tuple(p for p in symbol.pins if p.number not in dropped))
    rest = tuple(p.number for p in free if p.number not in dropped)
    differing = tuple(sorted((n, p) for n, p in pad_of.items() if n != p))
    return Counterpart(symbol, pins, differing, part.footprint, () if strict else rest, rest if strict else ())


# -- what a part says about itself ---------------------------------------------------------------------


def _plain(text: str) -> str:
    return re.sub(r"[^A-Z0-9+-]", "", text.upper())


def _stem(text: str) -> str:
    """``CA1`` and ``CA`` are two pads of one kind."""
    return re.sub(r"\d+$", "", _plain(text))


class _What:
    """A part, with what the different ways of telling what it is need."""

    def __init__(self, part: Symbol) -> None:
        self.part = part
        self.name = part.symbol.name.strip().upper()
        self.value = part.value.strip().upper()
        self.text = f"{self.name} {part.symbol.description}".upper()
        self.prefix = re.sub(r"[\d_]+$", "", part.ref).upper() or part.symbol.prefix.upper()
        self.pins = part.symbol.pins
        self.numbers = [p.number for p in self.pins]
        self.listed = part.symbol.category == BLOCKS  # made from a list of pins, so their places say nothing

    def says(self, pattern: str) -> bool:
        return bool(re.search(rf"(?<![A-Z]){pattern}", self.text))

    def role(self, pin: PinDef) -> set[str]:
        return {_plain(pin.name), _plain(pin.number)} - {""}

    def one(self, *roles: str) -> str | None:
        """The only pin with one of these names."""
        found = [p.number for p in self.pins if self.role(p) & set(roles)]
        return found[0] if len(found) == 1 else None

    def in_order(self) -> list[str]:
        """The pins by number, or as they are read when they have none."""
        if set(self.numbers) == {str(n) for n in range(1, len(self.pins) + 1)}:
            return sorted(self.numbers, key=int)
        placed = {p.number: self.part.pin_position(p) for p in self.pins}
        return sorted(self.numbers, key=lambda n: (-placed[n][1], placed[n][0]))


def _library(name: str) -> SymbolDef | None:
    """A part by its exact name, from the library or the parts collection."""
    if found := symbol_library().get(name):
        return None if found.power else found
    parts = collection()
    parts.load()
    return next((parts.symbol(p) for p in parts.parts if p.name == name), None)


def _need(name: str) -> SymbolDef:
    found = _library(name)
    if found is None:
        raise NoCounterpart("the library has no such part")
    return found


def _two(what: _What, name: str) -> _Found:
    """A part whose two pins are alike."""
    return _need(name), dict(zip(what.in_order(), ("1", "2"), strict=True))


_PLUS = ("+", "A", "ANODE", "POS", "P", "VCC", "+VE")
_MINUS = ("-", "K", "C", "CATHODE", "NEG", "N", "GND", "-VE")


def _polar(what: _What, name: str, plus: str, minus: str) -> _Found:
    """A part with a positive and a negative pin."""
    first, second = what.one(*_PLUS), what.one(*_MINUS)
    if first is None and second is None:
        raise NoCounterpart("it does not say which pin is positive")
    first = first or next(n for n in what.numbers if n != second)
    second = second or next(n for n in what.numbers if n != first)
    if first == second:
        raise NoCounterpart("it does not say which pin is positive")
    return _need(name), {first: plus, second: minus}


# -- the ways, one after another -----------------------------------------------------------------------


def _simple(what: _What) -> _Found | None:
    """Resistors, capacitors and coils."""
    if len(what.pins) != 2:
        return None
    special = r"(?:POT|LDR|TORCH|NTC|PTC|THERM|VARI|MOV|RT\b|FUSE|LED|CRYSTAL|SPEAK|RELAY|BATT|CELL)"
    if what.says(special):
        return None
    if what.prefix == "R":
        return _two(what, "Resistor")
    if what.prefix == "L" and not what.says("LAMP"):
        return _two(what, "Inductor")
    if what.prefix == "C":
        if what.says(r"(?:CAP-?)?(?:ELEC|POL\b|TANT)") or what.says("ELECTROLYTIC") or what.one("+"):
            return _polar(what, "Capacitor_Polarised", "1", "2")
        return _two(what, "Capacitor")
    return None


def spellings(name: str) -> list[str]:
    """A part number as the library may write it, the closest first."""
    name = re.sub(r"\.(?:IEC|DM|BUS)$", "", name.strip())
    found = [name]
    if re.fullmatch(r"4(?:LS|HCT?|ALS|ACT?|F|S)\d{2,4}", name):
        found.append(f"7{name}")  # the first character is often lost when a picture is read
    if match := re.fullmatch(r"(?:SN|DM|HD|MC|MM|CD|M)?[75]4([A-Z]{0,4}?)(\d{2,4})[A-Z]{0,2}", name):
        found += [f"74{f}{match[2]}" for f in dict.fromkeys((match[1], "LS", "HC", "HCT", "")) if f is not None]
    if match := re.fullmatch(r"(?:CD|HEF|HCF|MC1|TC)?(4\d{3})[A-Z]{0,3}", name):
        found.append(match[1])
    if match := re.fullmatch(r"(?:LM|L|MC|UA|KA)?(7[89])(\d\d)[A-Z]{0,2}", name):
        found += [f"LM{match[1]}{match[2]}", f"L{match[1]}{match[2]}"]
    if (short := re.sub(r"(?<=\d)[A-Z]{1,2}$", "", name)) != name and len(re.sub(r"\D", "", short)) >= 3:
        found.append(short)  # the last letters often name the package
    return list(dict.fromkeys(found))


def _by_name(what: _What) -> _Found | None:
    """A real part with this number."""
    names = [n for n in dict.fromkeys((what.name, what.value)) if re.search(r"[A-Z]*\d{2}", n) and " " not in n]
    if what.says("7SEG"):
        return None
    for given in names:
        for spelled in spellings(given):
            fits: list[tuple[int, int, int, SymbolDef, dict[str, str]]] = []
            for symbol in _candidates(spelled):
                if pins := same_pins(what.pins, symbol.pins):
                    agree = sum(_alike(p.name, q.name) is True for p, q in _pairs(what.pins, symbol.pins, pins))
                    fits.append((len(symbol.pins) - len(pins), -agree, len(fits), symbol, pins))
            if fits:
                best = min(fits, key=lambda f: f[:3])
                return best[3], best[4]
    return None


def _candidates(name: str) -> Iterable[SymbolDef]:
    for known in symbol_library().values():
        if known.name.upper() == name and not known.power:
            yield known
    parts = collection()
    parts.load()
    plain = re.sub(r"[-_/. ]", "", name)
    exact: list[Part] = []
    variants: list[Part] = []
    for part in parts.parts:
        called = part.name.upper()
        if called == name or re.sub(r"[-_/. ]", "", called) == plain:
            exact.append(part)
        elif called.startswith(name) and called[len(name)] in "-_/" and len(called) <= len(name) + 10:
            variants.append(part)  # the same part in one of its packages
    for part in (*exact, *variants)[:12]:
        yield parts.symbol(part)


def _pairs(old: Sequence[PinDef], new: Sequence[PinDef], pins: dict[str, str]) -> list[tuple[PinDef, PinDef]]:
    there = {p.number: p for p in new}
    return [(p, there[pins[p.number]]) for p in old]


def _words(name: str) -> set[str]:
    """What a pin is called: ``~{BI}/RBO`` is both BI and RBO."""
    found = {re.sub(r"[^A-Z0-9+-]", "", w) for w in re.split(r"[/,()\s]+", name.upper())}
    return {w for w in found if w and not w.isdigit()}


def _alike(a: str, b: str) -> bool | None:
    """Whether two names can mean the same pin. Nothing when one of them says nothing."""
    one, two = _words(a), _words(b)
    if not one or not two:
        return None
    for ours, theirs in ((a, b), (b, a)):
        if is_ground(ours) and is_supply(theirs) and not is_ground(theirs):
            return False
    if is_supply(a) and is_supply(b):
        return is_ground(a) == is_ground(b) or {a.upper(), b.upper()} & {"V-", "VEE"} != set()
    return any(x == y or x.endswith(y) or y.endswith(x) or x.startswith(y) or y.startswith(x) for x in one for y in two)


def same_pins(old: Sequence[PinDef], new: Sequence[PinDef]) -> dict[str, str] | None:
    """Which pins belong together: by their numbers when the names agree, else by their names."""
    numbers = {p.number for p in new}
    if all(p.number in numbers for p in old):
        pins = {p.number: p.number for p in old}
        said = [_alike(p.name, q.name) for p, q in _pairs(old, new, pins)]
        wrong = said.count(False)
        if not wrong or (wrong * 5 <= len(old) and wrong <= said.count(True)):
            return pins
    names = Counter(_plain(p.name) for p in new)
    by_name = {_plain(p.name): p.number for p in new}
    exact: dict[str, list[str]] = {}
    for pin in new:
        exact.setdefault(pin.name, []).append(pin.number)
    found: dict[str, str] = {}
    for pin in old:
        words = [n for n in (pin.name, pin.number) if n]
        there = next(
            (exact[n][0] for n in words if len(exact.get(n, ())) == 1), None
        )  # inputs A to G and outputs a to g
        there = there or next((by_name[_plain(n)] for n in words if names[_plain(n)] == 1), None)
        if there is None or there in found.values():
            return None
        found[pin.number] = there
    return found


def _diode(what: _What) -> _Found | None:
    if len(what.pins) != 2 or (what.prefix not in ("D", "LED", "DZ", "ZD") and not what.says(r"(?:LED|DIODE)\b")):
        return None
    if what.says(r"(?:TVS|TRANSIL|DIAC|VARI|TUNNEL|SCR|PHOTO)"):
        return None
    name = "Diode"
    if what.says(r"(?:LED\b|LED-)"):
        name = "LED"
    elif what.says(r"(?:ZENER|BZX|BZV|1N47\d\d|1N52\d\d)"):
        name = "Diode_Zener"
    elif what.says(r"(?:SCHOTTKY|1N58[12]\d|BAT\d)"):
        name = "Diode_Schottky"
    return _polar(what, name, "2", "1")


_NPN = (
    r"(?:NPN|2N2222|2N3904|2N3055|2N4401|BC1[04][789]|BC33[78]|BC54[6-9]|BD13[579]|TIP(?:29|31|41|12[012])|2SC\d|S8050)"
)
_PNP = r"(?:PNP|2N2907|2N3906|2N4403|BC32[78]|BC55[6-9]|BD1(?:36|38|40)|TIP(?:30|32|42|12[567])|2SA\d|S8550)"


def _transistor(what: _What) -> _Found | None:
    if len(what.pins) != 3:
        return None
    for roles, kinds in (
        (("B", "E", "C"), ((_NPN, "Transistor_NPN"), (_PNP, "Transistor_PNP"))),
        (("G", "S", "D"), ((r"(?:NMOS|N-?CH)", "MOSFET_NMOS"), (r"(?:PMOS|P-?CH)", "MOSFET_PMOS"))),
    ):
        found = [what.one(r) for r in roles]
        if None in found:
            continue
        for pattern, name in kinds:
            if what.says(pattern):
                return _need(name), {n: str(i) for i, n in enumerate(found, 1) if n}
        raise NoCounterpart("it does not say which type of transistor it is")
    return None


def _display(what: _What) -> _Found | None:
    """A display with one digit of seven segments."""
    if not what.says(r"(?:7|SEVEN)[- ]?SEG") or not 8 <= len(what.pins) <= 10:
        return None
    anode, cathode = (
        what.says(r"(?:COM-?)?(?:AN|ANODE)\b|COMMON ANODE|COM-AN"),
        what.says(r"(?:COM-?)?CAT|COMMON CATHODE"),
    )
    if anode == cathode:
        raise NoCounterpart("it does not say whether the anode or the cathode is common")
    symbol = _need("Display_7Segment_Anode" if anode else "Display_7Segment_Cathode")
    pins: dict[str, str] = {}
    segments = {p.name.upper(): p.number for p in symbol.pins}
    for letter in "ABCDEFG":
        found = what.one(letter, f"SEG{letter}")
        if found is None:
            raise NoCounterpart("it does not say which pin lights which segment")
        pins[found] = segments[letter]
    commons = [p.number for p in symbol.pins if p.name.upper() in ("CA", "CC")]
    for pin in what.pins:
        if pin.number in pins:
            continue
        if what.role(pin) & {"DP", "P", "H", "DOT"}:
            pins[pin.number] = segments["DP"]
        elif commons:
            pins[pin.number] = commons.pop(0)
        else:
            raise NoCounterpart("its pins are not those of the library part")
    return symbol, pins


def _dip_switch(what: _What) -> _Found | None:
    """Switches in a row. Those that are drawn opposite each other belong to one switch, whatever their numbers."""
    count, odd = divmod(len(what.pins), 2)
    if not what.says(r"(?:DIP[- ]?SW|SW-?DIP)") or odd or not count:
        return None
    symbol = _library(f"Switch_DIP_{count:02d}") or _need(f"SW_DIP_x{count:02d}")
    if what.listed:
        if set(what.numbers) != {p.number for p in symbol.pins}:
            raise NoCounterpart("it does not say which pins belong to one switch")
        return symbol, {n: n for n in what.numbers}
    sides: dict[int, list[tuple[int, str]]] = {}
    for pin in what.pins:
        sides.setdefault(pin.angle % 360, []).append((pin.x if pin.angle % 180 else pin.y, pin.number))
    rows = [sorted(s, reverse=True) for s in sides.values()]
    if len(rows) != 2 or len(rows[0]) != len(rows[1]) or [a for a, _ in rows[0]] != [a for a, _ in rows[1]]:
        raise NoCounterpart("it does not say which pins belong to one switch")
    pairs = [(a, b) for (_, a), (_, b) in zip(*rows, strict=True)]
    last = 2 * count + 1
    if all(a.isdigit() and b.isdigit() and int(a) + int(b) == last for a, b in pairs):
        return symbol, {n: n for n in what.numbers}
    if 180 in sides and rows[0] == sorted(sides[180], reverse=True):  # the left column of the library part is first
        pairs = [(b, a) for a, b in pairs]
    return symbol, {n: str(k) for i, (a, b) in enumerate(pairs, 1) for n, k in ((a, i), (b, last - i))}


def _connector(what: _What) -> _Found | None:
    """Terminal blocks and pin headers with one row."""
    count = len(what.pins)
    block = what.says(r"(?:TBLOCK|TERMINAL BLOCK|SCREW)")
    known = block or what.says(r"(?:CONN-(?:SIL|H)|SIL-|HEADER|PINHEAD)")
    if not known and what.prefix not in ("J", "P", "CN", "CONN"):
        return None
    one_row = what.listed or len({p.angle % 360 for p in what.pins}) == 1
    plain = all(not p.name or re.fullmatch(r"(?:PIN|P)?_?\d+", p.name.upper()) for p in what.pins)
    if not one_row or not (known or plain):
        return None
    wanted = [f"Screw_Terminal_01x{count:02d}"] if block else [f"Connector_{count:02d}", f"Conn_01x{count:02d}"]
    symbol = next((s for n in wanted if (s := _library(n))), None)
    if symbol is None:
        return None
    return symbol, {n: str(i) for i, n in enumerate(what.in_order(), 1)}


def _lonely(what: _What) -> list[str] | None:
    """Of three pins the one that stands alone on its side, then the others from the top down or left to right."""
    sides: dict[int, list[PinDef]] = {}
    for pin in what.pins:
        sides.setdefault(pin.angle % 360, []).append(pin)
    alone = [s[0] for s in sides.values() if len(s) == 1]
    if len(what.pins) != 3 or not alone or what.listed:
        return None
    # On a potentiometer all three are on different sides, and the two ends face each other.
    first = next((p for p in alone if (p.angle + 180) % 360 not in sides or len(sides) == 2), None)
    if first is None:
        return None
    rest = sorted((p for p in what.pins if p is not first), key=lambda p: (-p.y, p.x))
    return [first.number, *(p.number for p in rest)]


def _others(what: _What) -> _Found | None:
    two: list[tuple[str, Callable[[], _Found]]] = [
        (r"CRYSTAL", lambda: _two(what, "Crystal")),
        (r"(?:BUTTON|SW-PB|PUSH)", lambda: _two(what, "Button")),
        (r"(?:SW-SPST|SWITCH|SPST)", lambda: _two(what, "Switch_SPST")),
        (r"FUSE", lambda: _two(what, "Fuse")),
        (r"(?:LDR|TORCH_LDR|PHOTORES)", lambda: _two(what, "Photoresistor")),
        (r"NTC", lambda: _two(what, "Thermistor")),
        (r"PTC", lambda: _two(what, "Thermistor")),
        (r"(?:BUZZER)", lambda: _polar(what, "Buzzer", "1", "2")),
        (r"(?:SPEAKER)", lambda: _two(what, "Speaker")),
        (r"(?:LAMP)", lambda: _two(what, "Lamp")),
        (r"(?:BATTERY)", lambda: _polar(what, "Battery", "1", "2")),
        (r"(?:CELL)", lambda: _polar(what, "Battery", "1", "2")),
        (r"(?:MOTOR)", lambda: _polar(what, "Motor", "1", "2")),
    ]
    if len(what.pins) == 2:
        for pattern, make in two:
            if what.says(pattern):
                return make()
    if len(what.pins) == 3 and (order := _lonely(what)):
        alone, first, second = order
        if what.says(r"(?:POT\b|POT-|POTENTIOMETER|TRIM)"):
            return _need("Potentiometer"), {alone: "2", first: "1", second: "3"}
        if what.says(r"(?:SW-SPDT|SPDT)"):
            return _need("Switch_SPDT"), {alone: "2", first: "1", second: "3"}
    return None


# -- packages ------------------------------------------------------------------------------------------

#: How packages are called elsewhere, and the footprints of the library that they mean.
_PACKAGES = (
    (r"RES\d+", "R_Axial_P10.16"),
    (r"CAP(?:10|20)", "C_Disc_P5.00"),
    (r"ELEC-RAD.*", "CP_Radial_D6.3_P2.50"),
    (r"LED", "LED_THT_D5.0"),
    (r"DIODE(?:25|30)", "D_DO-35_P7.62"),
    (r"DIODE\d+", "D_DO-41_P10.16"),
    (r"XTAL.*", "Crystal_HC49_P4.88"),
    (r"TO92.*", "TO-92_Wide"),
    (r"TBLOCK-I(\d)", r"TerminalBlock_\1P_P5.08"),
)


def _package(part: Symbol, symbol: SymbolDef) -> str | None:
    """A footprint for a part that has none yet. The package that the other program names comes first."""
    from .drafting import footprint_for  # which draws with the symbols, so it is loaded late

    wanted = dict(part.properties).get(PACKAGE, "").strip().upper()
    pins, library = {p.number for p in symbol.pins}, footprint_library()
    for pattern, name in _PACKAGES:
        if match := re.fullmatch(pattern, wanted):
            name = match.expand(name)
            if name in library and set(library[name].pad_numbers) >= pins:
                return name
    if match := re.fullmatch(r"(?:DIL|DIP)0?(\d+)", wanted):
        wanted = f"DIP-{match[1]}"
    if wanted and (found := footprint_for(symbol, wanted)):
        return found
    return usual_footprint(symbol)


def usual_footprint(symbol: SymbolDef) -> str | None:
    """What a symbol suggests. The library's own version of a footprint comes before that of the collection."""
    library = footprint_library()
    if (match := re.fullmatch(r"Screw_Terminal_01x(\d\d)", symbol.name)) and (
        name := f"TerminalBlock_{int(match[1])}P_P5.08"
    ) in library:
        return name
    return next((n.removesuffix("mm") for n in symbol.footprints if n.removesuffix("mm") in library), None) or (
        symbol.footprints[0] if symbol.footprints else None
    )


#: Property with the name of the package in the other program.
PACKAGE = "Package"

__all__ = [
    "PACKAGE",
    "Counterpart",
    "NoCounterpart",
    "counterpart",
    "counterpart_of",
    "same_pins",
    "spellings",
    "usual_footprint",
]
