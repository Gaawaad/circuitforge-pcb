"""Helps a user to put any library part in the place of another: which pin is likely which, and what each is joined to.

``counterparts.py`` exchanges parts on its own and has to be certain. Here the user decides, so a good guess for
some of the pins is enough to start from.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace

from .counterparts import Counterpart, NoCounterpart, _alike, _fitted, _plain, _words, same_pins
from .drafting import Circuit
from .netlist import Netlist
from .schematic import PinDef, PinType, Symbol, SymbolDef
from .symbols import is_ground, is_supply

#: (name of the net, its pins as reference and pin number)
Joined = tuple[str, Sequence[tuple[str, str]]]
_COMMON = frozenset(["CA", "CC", "COM", "COMMON", "ANODE", "CATHODE"])


@dataclass(frozen=True, slots=True)
class Link:
    """What a pin is joined to."""

    text: str = ""
    far: str = ""  # name of the chip pin at the other end, also behind a resistor
    supply: str = ""


def links_in_circuit(circuit: Circuit, ref: str) -> dict[str, Link]:
    return _links(ref, [(n.name, n.pins) for n in circuit.nets], {p.ref: p.symbol for p in circuit.parts})


def links_in_sheet(nets: Netlist, parts: Iterable[Symbol], part: Symbol) -> dict[str, Link]:
    rows = [(n.name if n.named else "", [(r.symbol.ref, r.pin.number) for r in n.pins]) for n in nets.nets]
    return _links(part.ref, rows, {p.ref: p.symbol for p in parts})


def _links(ref: str, nets: Sequence[Joined], symbols: Mapping[str, SymbolDef]) -> dict[str, Link]:
    at = {pin: net for net in nets for pin in net[1]}

    def called(pin: tuple[str, str]) -> str:
        symbol = symbols.get(pin[0])
        return next((p.name for p in symbol.pins if p.number == pin[1]), "") if symbol else ""

    def chip(net: Joined, but: Collection[str]) -> tuple[str, str] | None:
        """The only pin with a name of its own that a net leads to."""
        there = [p for p in net[1] if p[0] not in but and p[0] in symbols and len(symbols[p[0]].pins) > 3]
        return there[0] if len(there) == 1 else None

    found = {}
    for (own, number), net in at.items():
        if own != ref:
            continue
        others = [p for p in net[1] if p[0] != ref]
        if is_supply(net[0]):
            found[number] = Link(net[0], supply=net[0])
            continue
        end, text = chip(net, {ref}), ", ".join(f"{r}.{n}" for r, n in others[:3])
        for other, pin in others:
            if end or other not in symbols or len(symbols[other].pins) != 2:
                continue
            behind = next((at.get((other, p.number)) for p in symbols[other].pins if p.number != pin), None)
            if behind and not is_supply(behind[0]) and (end := chip(behind, {ref, other})):
                text += f", then {end[0]}.{end[1]}"
        far = called(end) if end else ""
        found[number] = Link(text + (f" ({far})" if far and far != end[1] else "") if end else text, far)
    return found


def guess_pins(old: Sequence[PinDef], new: Sequence[PinDef], links: Mapping[str, Link] | None = None) -> dict[str, str]:
    """Which pin of the new part each old one probably is. Pins without a good guess are left out."""
    links = links or {}
    nameless = not any(_words(p.name) or _words(p.number) for p in old)
    far = {p.number: links[p.number].far for p in old if p.number in links and links[p.number].far}
    names = {_short(p.name) for p in new}
    behind = nameless and sum(_short(n) in names for n in far.values()) >= 3
    if not behind and (certain := same_pins(old, new)):
        return certain
    found: dict[str, str] = {}

    def take(fits: Callable[[PinDef, PinDef], bool]) -> None:
        """Join the pairs where each fits only the other."""
        ours = [p for p in old if p.number not in found]
        theirs = [q for q in new if q.number not in found.values()]
        pairs = [(p.number, q.number) for p in ours for q in theirs if fits(p, q)]
        for a, b in pairs:
            if sum(x == a for x, _ in pairs) == 1 and sum(y == b for _, y in pairs) == 1:
                found[a] = b

    def supplies(p: PinDef, q: PinDef) -> bool:
        net = links[p.number].supply if p.number in links else ""
        return bool(net) and is_supply(q.name) and is_ground(net) == is_ground(q.name)

    def said(p: PinDef) -> list[str]:
        return [n for n in (p.name, p.number) if _words(n)]

    take(lambda p, q: q.name in said(p))
    take(lambda p, q: _plain(q.name) in map(_plain, said(p)) and bool(_words(q.name)))
    take(lambda p, q: _short(q.name) in map(_short, said(p)) and bool(_words(q.name)))
    take(lambda p, q: any(_alike(n, q.name) for n in said(p)))
    signal = [q.number for q in new if q.type not in (PinType.POWER_IN, PinType.POWER_OUT)]
    take(lambda p, q: q.number in signal and p.number in far and far[p.number] == q.name)
    take(lambda p, q: q.number in signal and p.number in far and _short(far[p.number]) == _short(q.name) != "")
    take(supplies)
    # One common pin stands for all of them.
    common = [q.number for q in new if _plain(q.name) in _COMMON and q.number not in found.values()]
    for pin in old:
        joined = pin.number in links and links[pin.number].supply
        if common and pin.number not in found and (joined or {_plain(n) for n in said(pin)} & _COMMON):
            found[pin.number] = common.pop(0)
    if not behind:
        free = {q.number: q for q in new if q.number not in found.values()}
        for pin in old:
            there = free.get(pin.number)
            if there and pin.number not in found and _alike(pin.name, there.name) is not False:
                found[pin.number] = there.number
    return found


def _short(name: str) -> str:
    """``QA``, ``SEG A`` and ``a`` are all segment A."""
    plain = _plain(name)
    return re.sub(r"^(?:SEGMENT|SEG|Q|O|Y)(?=[A-G]$)", "", plain)


def matched(
    part: Symbol, symbol: SymbolDef, pins: Mapping[str, str], pads: Collection[str] | None = None
) -> Counterpart:
    """Use ``symbol`` in the place of a part, with the pins as the user matched them.

    Pins that are not in ``pins`` lose their connections. The part gets another footprint when its own one has
    no pads for the new pins.
    """
    there = {p.number for p in symbol.pins}
    pins = {k: v for k, v in pins.items() if v in there and any(p.number == k for p in part.symbol.pins)}
    if not pins:
        raise NoCounterpart("none of its pins is matched")
    if len(set(pins.values())) != len(pins):
        raise NoCounterpart("two pins are matched with the same one")
    left = tuple(p.number for p in part.symbol.pins if p.number not in pins)
    some = replace(part, symbol=replace(part.symbol, pins=tuple(p for p in part.symbol.pins if p.number in pins)))
    try:
        found = _fitted(some, symbol, dict(pins), pads, True)
    except NoCounterpart:
        found = _fitted(replace(some, footprint=None, pin_map=()), symbol, dict(pins), None, True)
    return replace(found, dropped=left)
