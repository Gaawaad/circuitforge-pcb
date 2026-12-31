"""Schematic operations, returning changes for ``Document.execute``."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import replace

from .geometry import Point, bbox_of, rotate_about
from .model import natural_key, new_id
from .netlist import build_netlist, on_wire
from .ops import OperationError, next_reference
from .rules import AcceptedIssue
from .schematic import (
    GRID,
    SETTINGS,
    Junction,
    Label,
    NoConnect,
    Schematic,
    SheetObject,
    Symbol,
    SymbolDef,
    Wire,
)

SheetChanges = dict[str, SheetObject | None]


def snap(p: Point) -> Point:
    return (round(p[0] / GRID) * GRID, round(p[1] / GRID) * GRID)


# -- adding --------------------------------------------------------------------


def add_symbol(
    sch: Schematic,
    symbol: SymbolDef,
    position: Point,
    rotation: int = 0,
    mirrored: bool = False,
    number: bool = True,
    properties: tuple[tuple[str, str], ...] = (),
) -> tuple[str, SheetChanges]:
    """Place a symbol. ``number`` gives it the next free reference, else it gets "R?"."""
    if symbol.power:
        ref = ""
    elif number:
        ref = next_reference(symbol.prefix, {s.ref for s in sch.symbols})
    else:
        ref = f"{symbol.prefix}?"
    placed = Symbol(
        new_id("sym"),
        ref,
        symbol.value,
        symbol,
        snap(position),
        rotation % 360,
        mirrored,
        symbol.footprints[0] if symbol.footprints else None,
        properties=properties,
    )
    return placed.id, {placed.id: placed}


def add_wires(points: Iterable[Point]) -> SheetChanges:
    """Wires along a path, joining steps that continue straight on."""
    path: list[Point] = []
    for p in points:
        if path and p == path[-1]:
            continue
        if len(path) > 1:
            (ax, ay), (bx, by) = path[-2], path[-1]
            straight = (bx - ax) * (p[1] - by) == (by - ay) * (p[0] - bx)
            forward = (bx - ax) * (p[0] - bx) + (by - ay) * (p[1] - by) > 0
            if straight and forward:
                path.pop()
        path.append(p)
    wires = [Wire(new_id("wir"), a, b) for a, b in zip(path, path[1:], strict=False)]
    return {w.id: w for w in wires}


def clean_name(text: str) -> str:
    """Net names must also be valid on the board."""
    text = text.strip()
    if not text or any(ch.isspace() for ch in text):
        raise OperationError("A net name cannot be empty or contain spaces")
    return text


def add_label(position: Point, text: str, rotation: int = 0) -> SheetChanges:
    label = Label(new_id("lbl"), position, clean_name(text), rotation % 360)
    return {label.id: label}


def set_label(sch: Schematic, key: str, text: str) -> SheetChanges:
    label = sch.objects[key]
    assert isinstance(label, Label)
    return {key: replace(label, text=clean_name(text))}


def toggle_junction(sch: Schematic, position: Point) -> SheetChanges:
    if found := [j.id for j in sch.junctions if j.position == position]:
        return dict.fromkeys(found)
    if sum(on_wire(position, w) for w in sch.wires) < 2:
        raise OperationError("A junction belongs where two wires cross")
    junction = Junction(new_id("jun"), position)
    return {junction.id: junction}


def toggle_no_connect(sch: Schematic, position: Point) -> SheetChanges:
    if found := [m.id for m in sch.no_connects if m.position == position]:
        return dict.fromkeys(found)
    if not any(s.pin_position(p) == position for s in sch.symbols if not s.symbol.power for p in s.symbol.pins):
        raise OperationError("A no-connect mark belongs on a pin")
    mark = NoConnect(new_id("ncm"), position)
    return {mark.id: mark}


# -- transforming --------------------------------------------------------------


def _moved(obj: SheetObject | None, f: Callable[[Point], Point]) -> SheetObject | None:
    if isinstance(obj, (Symbol, Label, Junction, NoConnect)):
        return replace(obj, position=f(obj.position))
    if isinstance(obj, Wire):
        return replace(obj, start=f(obj.start), end=f(obj.end))
    return None


def _anchors(obj: SheetObject | None) -> list[Point]:
    if isinstance(obj, Symbol):
        return [obj.pin_position(p) for p in obj.symbol.pins]
    if isinstance(obj, Wire):
        return [obj.start, obj.end]
    if isinstance(obj, (Label, Junction, NoConnect)):
        return [obj.position]
    return []


def _paths(start: Point, end: Point, horizontal: bool) -> Iterable[list[Point]]:
    """Ways to draw a wire between two points, the neatest first."""
    corners = [(end[0], start[1]), (start[0], end[1])]
    for corner in corners if horizontal else reversed(corners):
        yield [start, corner, end]
    # Straight ways can run through a foreign pin, so go around at growing distances.
    for steps in (2, -2, 4, -4, 6, -6):
        d = steps * GRID
        yield [start, (start[0], start[1] + d), (end[0], start[1] + d), end]
        yield [start, (start[0] + d, start[1]), (start[0] + d, end[1]), end]
    yield [start, end]


def _wrong_joins(sch: Schematic, group_of: dict[tuple[str, str], int]) -> int:
    """How many pin groups were joined that used to be separate nets."""
    count = 0
    for group in build_netlist(sch).partition():
        count += len({group_of[pin] for pin in group}) - 1
    return count


def _transform(
    sch: Schematic,
    ids: Collection[str],
    f: Callable[[Point], Point],
    turn: Callable[[SheetObject], SheetObject] = lambda o: o,
    follow: bool = True,
) -> SheetChanges:
    changes: SheetChanges = {}
    moves: dict[Point, Point] = {}
    solid: set[Point] = set()  # moved points that carry a connection by themselves
    for key in ids:
        old = sch.objects.get(key)
        new = _moved(old, f)
        if new is not None:
            changes[key] = new = turn(new)
            points = _anchors(old)
            moves.update(zip(points, _anchors(new), strict=True))
            if isinstance(old, (Symbol, Wire)):
                solid.update(points)
    if not follow or not solid:
        return changes
    return _with_followers(sch, changes, moves, solid, f)


def _with_followers(
    sch: Schematic,
    changes: SheetChanges,
    moves: dict[Point, Point],
    solid: set[Point],
    f: Callable[[Point], Point],
) -> SheetChanges:
    """Keep everything connected that was connected to the moved objects.

    Wire ends, labels and marks follow. Where something that stays put holds
    the old position, a new wire bridges the gap instead.
    """
    changes = dict(changes)
    for sym in sch.symbols:
        # A supply symbol drawn right on a pin belongs to that pin.
        if sym.symbol.power and sym.id not in changes and (p := _anchors(sym)[0]) in solid:
            q = moves[p]
            changes[sym.id] = replace(sym, position=(sym.position[0] + q[0] - p[0], sym.position[1] + q[1] - p[1]))
    still = [o for o in sch.objects.values() if o.id not in changes]
    wires = [o for o in still if isinstance(o, Wire)]
    contacts = {p for o in sch.objects.values() for p in _anchors(o)}
    for key in changes:
        wire = sch.objects[key]
        if isinstance(wire, Wire):
            inside = {p for p in contacts if on_wire(p, wire) and p not in moves}
            moves.update((p, f(p)) for p in inside)
            solid |= inside
    held = {p for o in still if isinstance(o, Symbol) for p in _anchors(o)}
    held |= {p for p in moves for w in wires if p not in (w.start, w.end) and on_wire(p, w)}

    result = dict(changes)
    links: list[tuple[str, Point, Point, bool]] = []  # wires to draw: id, from, to, first step horizontal
    for p in sorted(held & solid):
        if moves[p] != p:
            links.append((new_id("wir"), p, moves[p], abs(moves[p][0] - p[0]) >= abs(moves[p][1] - p[1])))
    moves = {p: q for p, q in moves.items() if p not in held and p != q}

    for obj in still:
        if isinstance(obj, (Label, NoConnect, Junction)) and obj.position in moves:
            result[obj.id] = replace(obj, position=moves[obj.position])
    for wire in wires:
        if wire.start not in moves and wire.end not in moves:
            continue
        horizontal = wire.start[1] == wire.end[1]
        slanted = not horizontal and wire.start[0] != wire.end[0]
        # A wire that others join along the way only gives up its outer pieces.
        joints = [p for p in contacts if p not in (wire.start, wire.end) and on_wire(p, wire)]
        joints.sort(key=lambda p: abs(p[0] - wire.start[0]) + abs(p[1] - wire.start[1]))
        points = [wire.start, *joints, wire.end]
        first = points[1] if wire.start in moves else wire.start
        last = points[-2] if wire.end in moves else wire.end
        pieces: list[tuple[Point, Point]] = []
        if not joints:
            pieces = [(wire.start, wire.end)]
        else:
            if wire.start in moves:
                pieces.append((wire.start, first))
            if first != last:
                pieces.append((first, last))
            if wire.end in moves:
                pieces.append((last, wire.end))
        result[wire.id] = None
        for a, b in pieces:
            key = wire.id if result[wire.id] is None else new_id("wir")
            start, end = moves.get(a, a), moves.get(b, b)
            if start == end:
                continue
            if (start, end) == (a, b) or slanted or (a in moves and b in moves and _parallel(a, b, start, end)):
                result[key] = Wire(key, start, end)
                continue
            # Bend next to the end that moved, so the far end keeps its direction.
            result[key] = Wire(key, start, end)
            links.append((key, start, end, horizontal != (a in moves)))

    group_of = {pin: i for i, group in enumerate(build_netlist(sch).partition()) for pin in group}
    for key, *_ in links:
        result.pop(key, None)
        if key in sch.objects:
            result[key] = None
    allowed = _wrong_joins(_preview(sch, result), group_of) if links else 0
    for key, start, end, horizontal in links:
        best: tuple[int, SheetChanges] | None = None
        for path in _paths(start, end, horizontal):
            drawn = list(add_wires(path).values())
            candidate = {**result}
            for i, w in enumerate(drawn):
                assert isinstance(w, Wire)
                candidate[key if i == 0 else w.id] = replace(w, id=key) if i == 0 else w
            wrong = _wrong_joins(_preview(sch, candidate), group_of)
            if best is None or wrong < best[0]:
                best = (wrong, candidate)
            if wrong <= allowed:
                break
        assert best
        allowed, result = best
    return result


def _parallel(a: Point, b: Point, c: Point, d: Point) -> bool:
    """Whether a wire moved as a whole, without changing direction."""
    return (b[0] - a[0], b[1] - a[1]) == (d[0] - c[0], d[1] - c[1])


def _preview(sch: Schematic, changes: SheetChanges) -> Schematic:
    objects = {**sch.objects, **changes}
    return Schematic({k: o for k, o in objects.items() if o is not None})


def move(sch: Schematic, ids: Collection[str], dx: int, dy: int, follow: bool = True) -> SheetChanges:
    if dx == 0 and dy == 0:
        return {}
    return _transform(sch, ids, lambda p: (p[0] + dx, p[1] + dy), follow=follow)


def pivot(sch: Schematic, ids: Collection[str]) -> Point | None:
    objects = [sch.objects[k] for k in ids if k in sch.objects]
    if len(objects) == 1 and isinstance(objects[0], (Symbol, Label)):
        return objects[0].position
    points = [q for o in objects for q in ([o.position] if isinstance(o, Symbol) else _anchors(o))]
    if not points:
        return None
    x0, y0, x1, y1 = bbox_of(points)
    return snap(((x0 + x1) // 2, (y0 + y1) // 2))


def rotate(sch: Schematic, ids: Collection[str], degrees: int, follow: bool = True) -> SheetChanges:
    center = pivot(sch, ids)
    if center is None:
        return {}

    def turn(obj: SheetObject) -> SheetObject:
        if isinstance(obj, (Symbol, Label)):
            return replace(obj, rotation=(obj.rotation + degrees) % 360)
        return obj

    return _transform(sch, ids, lambda p: rotate_about(p, center, degrees), turn, follow)


def mirror(sch: Schematic, ids: Collection[str], follow: bool = True) -> SheetChanges:
    """Mirror left to right."""
    center = pivot(sch, ids)
    if center is None:
        return {}

    def turn(obj: SheetObject) -> SheetObject:
        if isinstance(obj, Symbol):
            return replace(obj, mirrored=not obj.mirrored, rotation=-obj.rotation % 360)
        if isinstance(obj, Label):
            return replace(obj, rotation={0: 180, 180: 0}.get(obj.rotation, obj.rotation))
        return obj

    return _transform(sch, ids, lambda p: (2 * center[0] - p[0], p[1]), turn, follow)


def duplicate(sch: Schematic, ids: Iterable[str], dx: int, dy: int) -> SheetChanges:
    taken = {s.ref for s in sch.symbols}
    changes: SheetChanges = {}
    originals = [sch.objects[k] for k in ids if k in sch.objects]
    originals.sort(key=lambda o: natural_key(o.ref) if isinstance(o, Symbol) else ())
    for obj in originals:
        new = _moved(obj, lambda p: (p[0] + dx, p[1] + dy))
        if new is None:
            continue
        new = replace(new, id=new_id(obj.id.split("_")[0]))
        if isinstance(new, Symbol) and not new.symbol.power and not new.ref.endswith("?"):
            ref = next_reference(re.sub(r"\d+$", "", new.ref) or new.symbol.prefix, taken)
            taken.add(ref)
            new = replace(new, ref=ref)
        changes[new.id] = new
    return changes


def delete(sch: Schematic, ids: Iterable[str]) -> SheetChanges:
    return {k: None for k in ids if k in sch.objects and k not in SETTINGS}


# -- part data -----------------------------------------------------------------


def set_reference(sch: Schematic, key: str, ref: str) -> SheetChanges:
    part = sch.objects[key]
    assert isinstance(part, Symbol)
    ref = ref.strip()
    if not re.fullmatch(r"[^\s.,?]+(\d|\?)|\?", ref) or ref == "?":
        raise OperationError("A reference is letters followed by a number, such as R1. R? leaves it open")
    if not ref.endswith("?") and any(s.ref.casefold() == ref.casefold() and s.id != key for s in sch.symbols):
        raise OperationError(f"{ref} is already used by another part")
    return {key: replace(part, ref=ref)}


def annotate(sch: Schematic, everything: bool = False) -> SheetChanges:
    """Number parts from left to right in rows from the top.

    Only parts without a number are changed, unless ``everything`` is set.
    """

    def position(s: Symbol) -> tuple[int, int, str]:
        return (-round(s.position[1] / (20 * GRID)), s.position[0], s.id)

    parts = sorted(sch.parts, key=position)
    open_ = [s for s in parts if everything or not s.ref[-1:].isdigit()]
    chosen = {s.id for s in open_}
    taken = {s.ref for s in parts if s.id not in chosen}
    changes: SheetChanges = {}
    for part in open_:
        prefix = re.sub(r"[\d?]+$", "", part.ref) or part.symbol.prefix
        ref = next_reference(prefix, taken)
        taken.add(ref)
        if ref != part.ref:
            changes[part.id] = replace(part, ref=ref)
    return changes


def set_value(sch: Schematic, key: str, value: str) -> SheetChanges:
    part = sch.objects[key]
    assert isinstance(part, Symbol)
    return {key: replace(part, value=clean_name(value) if part.symbol.power else value.strip())}


def set_footprint(sch: Schematic, ids: Iterable[str], footprint: str | None) -> SheetChanges:
    parts = [o for k in ids if isinstance(o := sch.objects.get(k), Symbol) and not o.symbol.power]
    return {p.id: replace(p, footprint=footprint or None) for p in parts}


def set_pin_pad(sch: Schematic, key: str, pin: str, pad: str) -> SheetChanges:
    part = sch.objects[key]
    assert isinstance(part, Symbol)
    pairs = dict(part.pin_map)
    pairs[pin] = pad.strip() or pin
    kept = sorted(((p, q) for p, q in pairs.items() if p != q), key=lambda kv: natural_key(kv[0]))
    return {key: replace(part, pin_map=tuple(kept))}


def set_properties(sch: Schematic, key: str, properties: Iterable[tuple[str, str]]) -> SheetChanges:
    part = sch.objects[key]
    assert isinstance(part, Symbol)
    cleaned = [(name.strip(), value.strip()) for name, value in properties if name.strip()]
    names = [name.casefold() for name, _ in cleaned]
    if len(set(names)) != len(names):
        raise OperationError("Two properties cannot have the same name")
    return {key: replace(part, properties=tuple(cleaned))}


# -- rule settings -------------------------------------------------------------


def set_rule(sch: Schematic, rule: str, severity: str | None) -> SheetChanges:
    """Change a rule's severity; None returns it to the default."""
    chosen = dict(sch.erc.severities)
    if severity is None:
        chosen.pop(rule, None)
    else:
        chosen[rule] = severity
    return {sch.erc.id: replace(sch.erc, severities=tuple(sorted(chosen.items())))}


def add_exception(sch: Schematic, key: str, text: str, reason: str) -> SheetChanges:
    if not reason.strip():
        raise OperationError("Give a reason, so that others can follow the decision")
    kept = tuple(e for e in sch.erc.exceptions if e.key != key)
    return {sch.erc.id: replace(sch.erc, exceptions=(*kept, AcceptedIssue(key, text, reason.strip())))}


def remove_exception(sch: Schematic, key: str) -> SheetChanges:
    return {sch.erc.id: replace(sch.erc, exceptions=tuple(e for e in sch.erc.exceptions if e.key != key))}
