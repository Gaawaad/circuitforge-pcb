"""Changes to a schematic that are described by names, such as "connect U1.4 to VCC".

They are drawn as a short wire with a label or power symbol, so nothing that is
already on the sheet has to move. Every edit is compared with the connections
before it, and refused when anything else would become joined or separated.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import replace

from .counterparts import usual_footprint
from .geometry import BBox, Point, bbox_of, bbox_overlap, bbox_union, dist
from .library import footprint_library
from .model import new_id
from .netlist import Netlist, PinRef, SheetNet, build_netlist, on_wire
from .ops import OperationError
from .part_search import find, recommend
from .schematic import GRID, Label, NoConnect, Schematic, Symbol, SymbolDef, Wire
from .sheet_ops import SheetChanges, add_symbol, add_wires, clean_name, snap
from .symbols import symbol_library

GROUNDS = ("GND", "AGND", "VSS", "0V")


class UnknownPart(OperationError):
    """A part that neither the library nor the parts collection has under this name. Says what is similar."""

    def __init__(self, kind: str) -> None:
        self.kind, self.similar = kind, [r.name for r in recommend(kind, most=5)]
        near = f". Similar parts: {', '.join(self.similar)}" if self.similar else ", and nothing similar was found"
        super().__init__(f"The library has no part called {kind or '(missing)'}{near}")


def find_pin(sch: Schematic, name: str) -> PinRef:
    """The pin called "U1.4", or "U1.RESET" when only one pin has that name."""
    ref, _, number = name.strip().replace(" pin ", ".").replace(" ", ".").partition(".")
    part = find_part(sch, ref)
    folded = number.casefold()
    exact = [p for p in part.symbol.pins if p.number.casefold() == folded]
    exact = exact or [p for p in part.symbol.pins if p.name == number]  # a decoder has inputs A to D and outputs a to g
    exact = exact if len(exact) == 1 else []
    named = [p for p in part.symbol.pins if p.name.casefold() == folded]
    if found := exact or (named if len(named) == 1 else []):
        return PinRef(part, found[0])
    raise OperationError(f"{part.ref} has no pin {number or '(missing)'}")


def find_part(sch: Schematic, ref: str) -> Symbol:
    folded = ref.strip().casefold()
    found = [s for s in sch.parts if s.ref.casefold() == folded]
    if len(found) != 1:
        raise OperationError(f"There is no part {ref} in the schematic" if not found else f"Several parts are {ref}")
    return found[0]


def is_connected(net: SheetNet | None) -> bool:
    return net is not None and (net.named or len(net.pins) > 1)


def supplies(netlist: Netlist) -> list[str]:
    """Names of the supplies in use that are not ground."""
    names = {s.value for net in netlist.nets for s in net.power}
    return sorted(n for n in names if n.upper() not in GROUNDS)


# -- editing -------------------------------------------------------------------


def connect_pin(sch: Schematic, pin: str, to: str) -> SheetChanges:
    """Join a free pin to a net, or to another pin such as "R1.2"."""
    ref = find_pin(sch, pin)
    netlist = build_netlist(sch)
    here = netlist.by_pin.get(ref.key)
    to = to.strip()
    target = next((n for n in netlist.nets if n.name and n.name.casefold() == to.casefold()), None)
    other: PinRef | None = None
    if target is None and "." in to:
        try:
            other = find_pin(sch, to)
        except OperationError:
            other = None
        target = netlist.by_pin.get(other.key) if other else None
    if target is not None and target is here:
        raise OperationError(f"{ref.label} is already connected to {to}")
    if is_connected(here):
        assert here
        raise OperationError(f"{ref.label} is already connected to {here.name}. Disconnect it first")
    changes: SheetChanges = dict.fromkeys(here.marks if here else ())
    name = target.name if target else clean_name(to)
    if target and not target.named:
        # A net that has no name yet gets one, at one of its pins.
        at = other or target.pins[0]
        changes |= attach(_with(sch, changes), at, name, None)
        changes |= dict.fromkeys(target.marks)
    power = next((s.symbol for s in target.power if s.value == name), None) if target else _power_symbol(name)
    changes |= attach(_with(sch, changes), ref, name, power)
    touched = {ref.key} | ({other.key} if other else set())
    _only_these_changed(netlist, sch, changes, touched)
    return changes


def disconnect_pin(sch: Schematic, pin: str) -> SheetChanges:
    ref = find_pin(sch, pin)
    netlist = build_netlist(sch)
    if not is_connected(netlist.by_pin.get(ref.key)):
        raise OperationError(f"{ref.label} is not connected")
    at, here = ref.position, sch.on(ref.symbol.sheet)
    fixed = {x.id: None for x in here.labels if x.position == at}
    fixed |= {x.id: None for x in here.no_connects if x.position == at}
    fixed |= {x.id: None for x in here.junctions if x.position == at}
    gone: SheetChanges = dict(fixed)
    gone |= {s.id: None for s in here.symbols if s.symbol.power and any(s.pin_position(p) == at for p in s.symbol.pins)}
    for wire in here.wires:
        if at in (wire.start, wire.end):
            gone[wire.id] = None
        elif on_wire(at, wire):  # the wire passes the pin, so its two halves have to stay joined
            raise OperationError(f"A wire runs across {ref.label}. Redraw it by hand")
    changes = gone | without_ends(sch, _with(sch, gone))
    if is_connected(build_netlist(_with(sch, changes)).by_pin.get(ref.key)):
        raise OperationError(f"{ref.label} lies directly on another pin. Move the part first")
    changes |= _rejoined(netlist, sch, changes, ref)
    changes |= without_ends(sch, _with(sch, changes))
    _only_these_changed(netlist, sch, changes, {ref.key})
    return changes


def _rejoined(before: Netlist, sch: Schematic, changes: SheetChanges, ref: PinRef) -> SheetChanges:
    """Where the net only held together through the pin, its other pins are joined again by name."""
    net = before.by_pin[ref.key]
    others = [p for p in net.pins if p.key != ref.key]
    if len(others) < 2 and not (others and net.named):
        return {}
    power = next((s.symbol for s in net.power if s.value == net.name), None)
    extra: SheetChanges = {}
    for other in others:
        now = _with(sch, changes | extra)
        here = build_netlist(now).by_pin.get(other.key)
        if here is None or here.name.casefold() != net.name.casefold() or not here.named:
            if here and is_connected(here) and here.named:
                continue
            extra |= attach(now, other, net.name, power)
    return extra


def mark_unused(sch: Schematic, pin: str) -> SheetChanges:
    ref = find_pin(sch, pin)
    net = build_netlist(sch).by_pin.get(ref.key)
    if is_connected(net):
        raise OperationError(f"{ref.label} is connected, so it cannot be marked as unused")
    if net and net.marks:
        raise OperationError(f"{ref.label} is already marked as unused")
    mark = NoConnect(new_id("ncm"), ref.position, ref.symbol.sheet)
    return {mark.id: mark}


def remove_part(sch: Schematic, ref: str) -> SheetChanges:
    part = find_part(sch, ref)
    gone: SheetChanges = {part.id: None}
    return gone | without_ends(sch, _with(sch, gone))


def add_part(
    sch: Schematic,
    kind: str,
    value: str,
    connections: Iterable[tuple[str, str]],
    near: str | None = None,
    footprint: str | None = None,
    sheet: str | None = None,
) -> tuple[Symbol, SheetChanges]:
    """Add a part from the library and connect its pins by name. Without ``sheet`` it goes where its neighbours are."""
    symbol = find(kind)
    if symbol is None or symbol.power:
        raise UnknownPart(kind)
    wanted = [(p.strip(), n.strip()) for p, n in connections]
    numbers = {p.number: p for p in symbol.pins}
    for pin, _ in wanted:
        names = [p.name for p in symbol.pins]
        if pin not in numbers and names.count(pin) != 1 and sum(n.casefold() == pin.casefold() for n in names) != 1:
            raise OperationError(f"{symbol.name} has no pin {pin}")
    if footprint and footprint not in footprint_library():
        raise OperationError(f"Footprint {footprint} is not in the library")
    anchor = None
    if near:
        try:
            anchor = find_part(sch, near.partition(".")[0])
        except OperationError:
            anchor = None
    if anchor is None:
        nets = {n.casefold() for _, n in wanted}
        on = [p for n in build_netlist(sch).nets if n.name.casefold() in nets and not n.power for p in n.pins]
        anchor = next((p.symbol for p in on if sheet in (None, p.symbol.sheet)), None)
    page = sheet or (anchor.sheet if anchor else sch.sheets[0].id)
    beside = anchor.position if anchor and anchor.sheet == page else None
    spot = _free_spot(sch.on(page), symbol, beside)
    key, changes = add_symbol(sch, symbol, spot, sheet=page)
    part = changes[key]
    assert isinstance(part, Symbol)
    part = replace(part, value=value.strip() or part.value, footprint=footprint or usual_footprint(symbol))
    changes[key] = part
    for pin, net in wanted:
        changes |= connect_pin(_with(sch, changes), f"{part.ref}.{pin}", net)
    return part, changes


# -- drawing -------------------------------------------------------------------


def _with(sch: Schematic, changes: SheetChanges) -> Schematic:
    objects = {**sch.objects, **changes}
    return Schematic({k: o for k, o in objects.items() if o is not None})


def _power_symbol(name: str) -> SymbolDef | None:
    return next((s for s in symbol_library().values() if s.power and s.value.casefold() == name.casefold()), None)


def _outward(ref: PinRef) -> Point:
    """One grid step from the end of a pin, away from its part."""
    dx, dy = {0: (-1, 0), 90: (0, -1), 180: (1, 0), 270: (0, 1)}[ref.pin.angle % 360]
    a, b = ref.position, ref.symbol.to_sheet((ref.pin.x + dx * GRID, ref.pin.y + dy * GRID))
    return b[0] - a[0], b[1] - a[1]


def attach(sch: Schematic, ref: PinRef, name: str, power: SymbolDef | None) -> SheetChanges:
    """A short wire from the pin with a power symbol or a label at its end."""
    at, (dx, dy), page = ref.position, _outward(ref), ref.symbol.sheet
    boxes = [b for o in sch.on(page).objects.values() if o.id != ref.symbol.id and (b := sch.object_bbox(o))]
    before = build_netlist(sch)
    best: tuple[int, SheetChanges] | None = None
    for steps in (2, 3, 4, 6, 8, 1, 0):
        end = (at[0] + dx * steps, at[1] + dy * steps)
        changes = add_wires((at, end), page) if steps else {}
        if power:
            sign = Symbol(new_id("sym"), "", name, power, end, sheet=page)
            box: BBox | None = sch.object_bbox(sign)
            changes[sign.id] = sign
        else:
            turn = {(1, 0): 0, (0, 1): 90, (-1, 0): 180, (0, -1): 270}[(dx > 0) - (dx < 0), (dy > 0) - (dy < 0)]
            label = Label(new_id("lbl"), end, name, turn, page)
            box = sch.object_bbox(label)
            changes[label.id] = label
        after = build_netlist(_with(sch, changes))
        if not _same_apart_from(before, after, name, {ref.key}):
            continue  # it would touch something on its way
        assert box
        hidden = sum(_crosses(box, b) for b in boxes)
        if best is None or hidden < best[0]:
            best = (hidden, changes)
        if not hidden:
            break
    if best is None:
        raise OperationError(f"There is no room to connect {ref.label}")
    return best[1]


def _crosses(a: BBox, b: BBox) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


def _same_apart_from(before: Netlist, after: Netlist, name: str, pins: Collection[tuple[str, str]]) -> bool:
    """Whether a pin reached the net ``name`` and nothing else did."""
    nets = {id(n): n for key in pins if (n := after.by_pin.get(key))}
    if any(n.name.casefold() != name.casefold() and name not in n.names for n in nets.values()):
        return False
    return _groups(before, pins) == _groups(after, pins)


def _groups(netlist: Netlist, without: Collection[tuple[str, str]]) -> set[frozenset[tuple[str, str]]]:
    return {frozenset(p.key for p in n.pins if p.key not in without) for n in netlist.nets} - {frozenset()}


def _only_these_changed(
    before: Netlist, sch: Schematic, changes: SheetChanges, pins: Collection[tuple[str, str]]
) -> None:
    if _groups(before, pins) != _groups(build_netlist(_with(sch, changes)), pins):
        raise OperationError("Other connections would change as well. Redraw this by hand")


def same_connections(sch: Schematic, changes: SheetChanges) -> None:
    """Raises when changes that should only affect the drawing would alter a connection."""
    _only_these_changed(build_netlist(sch), sch, changes, ())


def without_ends(before: Schematic, after: Schematic) -> SheetChanges:
    """Removes wires, labels and power symbols that are left over and lead nowhere."""
    old = build_netlist(before)
    known = {w for w, _ in old.loose_ends} | set(old.floating) | _bare_signs(before)
    gone: SheetChanges = {}
    while True:
        now = build_netlist(after)
        for key in ({w for w, _ in now.loose_ends} | set(now.floating) | _bare_signs(after)) - known:
            trial = _with(after, {key: None})
            if _names(build_netlist(trial)) == _names(now):
                gone[key], after = None, trial
                break
            known.add(key)
        else:
            break
    for wire, end in build_netlist(after).loose_ends:
        if (wire, end) not in old.loose_ends and (shorter := _shortened(after, wire, end)):
            gone |= shorter
            after = _with(after, shorter)
    return gone


def _shortened(sch: Schematic, key: str, end: Point) -> SheetChanges:
    """A wire without the tail that leads nowhere."""
    wire = sch.objects[key]
    assert isinstance(wire, Wire)
    sch = sch.on(wire.sheet)
    far = wire.end if wire.start == end else wire.start
    points = {s.pin_position(p) for s in sch.symbols for p in s.symbol.pins}
    points |= {q for w in sch.wires if w.id != key for q in (w.start, w.end)}
    points |= {o.position for o in (*sch.labels, *sch.junctions)}  # type: ignore[attr-defined]
    on = [p for p in points if p != far and on_wire(p, wire)]
    return {key: replace(wire, start=far, end=min(on, key=lambda p: dist(p, end)))} if on else {}


def _names(netlist: Netlist) -> dict[tuple[str, str], str]:
    """The net of every pin that is connected to something."""
    return {key: net.name for key, net in netlist.by_pin.items() if is_connected(net)}


def _bare_signs(sch: Schematic) -> set[str]:
    """Power symbols and labels at a point where nothing else is."""
    signs = [(s.id, s.sheet, s.pin_position(s.symbol.pins[0])) for s in sch.symbols if s.symbol.power]
    signs += [(x.id, x.sheet, x.position) for x in sch.labels]
    taken = {(s.sheet, s.pin_position(p)) for s in sch.parts for p in s.symbol.pins}
    return {
        key
        for key, page, at in signs
        if (page, at) not in taken and not any(w.sheet == page and on_wire(at, w) for w in sch.wires)
    }


def _free_spot(sch: Schematic, symbol: SymbolDef, near: Point | None) -> Point:
    """Room for a part and the names at its pins, close to ``near``."""
    everything = sch.bbox()
    if near is None:
        near = (everything[2], (everything[1] + everything[3]) // 2) if everything else (0, 0)
    near = snap(near)
    pins = bbox_of([(p.x, p.y) for p in symbol.pins])
    own = bbox_union([symbol.body, pins]) or pins
    room = 8 * GRID
    own = (own[0] - room, own[1] - 4 * GRID, own[2] + room, own[3] + 4 * GRID)
    boxes = [b for o in sch.objects.values() if (b := sch.object_bbox(o))]
    step = 4 * GRID
    for ring in range(1, 80):
        around = {(x, y) for x in range(-ring, ring + 1) for y in range(-ring, ring + 1) if max(abs(x), abs(y)) == ring}
        for x, y in sorted(around, key=lambda d: (d[0] ** 2 + d[1] ** 2, d[1], -d[0])):
            at = (near[0] + x * step, near[1] + y * step)
            box = (own[0] + at[0], own[1] + at[1], own[2] + at[0], own[3] + at[1])
            if not any(bbox_overlap(box, b) for b in boxes):
                return at
    raise OperationError("There is no free room on the sheet")


__all__ = [
    "GROUNDS",
    "add_part",
    "attach",
    "connect_pin",
    "disconnect_pin",
    "find_part",
    "find_pin",
    "is_connected",
    "mark_unused",
    "remove_part",
    "same_connections",
    "supplies",
    "without_ends",
]
