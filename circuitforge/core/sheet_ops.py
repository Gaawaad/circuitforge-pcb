"""Schematic operations, returning changes for ``Document.execute``."""

from __future__ import annotations

import re
from collections.abc import Callable, Collection, Iterable
from dataclasses import replace

from .geometry import BBox, Point, bbox_of, rotate_about
from .model import natural_key, new_id
from .netlist import Netlist, SheetNet, build_netlist, on_wire
from .ops import OperationError, next_reference
from .rules import AcceptedIssue
from .schematic import (
    FIRST,
    GRID,
    PAGES_ID,
    SETTINGS,
    Junction,
    Label,
    NoConnect,
    Schematic,
    Sheet,
    SheetList,
    SheetObject,
    Symbol,
    SymbolDef,
    Wire,
    sheet_for,
    sheet_of,
)
from .units import mm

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
    sheet: str = FIRST,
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
        sheet=sheet,
    )
    return placed.id, {placed.id: placed}


def add_wires(points: Iterable[Point], sheet: str = FIRST) -> SheetChanges:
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
    wires = [Wire(new_id("wir"), a, b, sheet) for a, b in zip(path, path[1:], strict=False)]
    return {w.id: w for w in wires}


def clean_name(text: str) -> str:
    """Net names must also be valid on the board."""
    text = text.strip()
    if not text or any(ch.isspace() for ch in text):
        raise OperationError("A net name cannot be empty or contain spaces")
    return text


def add_label(position: Point, text: str, rotation: int = 0, sheet: str = FIRST) -> SheetChanges:
    label = Label(new_id("lbl"), position, clean_name(text), rotation % 360, sheet)
    return {label.id: label}


def set_label(sch: Schematic, key: str, text: str) -> SheetChanges:
    label = sch.objects[key]
    assert isinstance(label, Label)
    return {key: replace(label, text=clean_name(text))}


def toggle_junction(sch: Schematic, position: Point, sheet: str = FIRST) -> SheetChanges:
    sch = sch.on(sheet)
    if found := [j.id for j in sch.junctions if j.position == position]:
        return dict.fromkeys(found)
    if sum(on_wire(position, w) for w in sch.wires) < 2:
        raise OperationError("A junction belongs where two wires cross")
    junction = Junction(new_id("jun"), position, sheet)
    return {junction.id: junction}


def toggle_no_connect(sch: Schematic, position: Point, sheet: str = FIRST) -> SheetChanges:
    sch = sch.on(sheet)
    if found := [m.id for m in sch.no_connects if m.position == position]:
        return dict.fromkeys(found)
    if not any(s.pin_position(p) == position for s in sch.symbols if not s.symbol.power for p in s.symbol.pins):
        raise OperationError("A no-connect mark belongs on a pin")
    mark = NoConnect(new_id("ncm"), position, sheet)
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
    """Move objects, each on its own sheet, and what is connected to them there."""
    changes: SheetChanges = {}
    for sheet in {sheet_of(sch.objects.get(k)) for k in ids} - {""}:
        here = sch.on(sheet)
        changes |= _transform_on(here, [k for k in ids if k in here.objects], f, turn, follow)
    return changes


def _transform_on(
    sch: Schematic,
    ids: Collection[str],
    f: Callable[[Point], Point],
    turn: Callable[[SheetObject], SheetObject],
    follow: bool,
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
    sheet = next(sheet_of(sch.objects[k]) for k in changes)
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
                result[key] = Wire(key, start, end, wire.sheet)
                continue
            # Bend next to the end that moved, so the far end keeps its direction.
            result[key] = Wire(key, start, end, wire.sheet)
            links.append((key, start, end, horizontal != (a in moves)))

    group_of = {pin: i for i, group in enumerate(build_netlist(sch).partition()) for pin in group}
    for key, *_ in links:
        result.pop(key, None)
        if key in sch.objects:
            result[key] = None
    allowed = _wrong_joins(preview(sch, result), group_of) if links else 0
    for key, start, end, horizontal in links:
        best: tuple[int, SheetChanges] | None = None
        for path in _paths(start, end, horizontal):
            drawn = list(add_wires(path, sheet).values())
            candidate = {**result}
            for i, w in enumerate(drawn):
                assert isinstance(w, Wire)
                candidate[key if i == 0 else w.id] = replace(w, id=key) if i == 0 else w
            wrong = _wrong_joins(preview(sch, candidate), group_of)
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


def preview(sch: Schematic, changes: SheetChanges) -> Schematic:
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
    """Number parts from left to right in rows from the top, one sheet after the other.

    Only parts without a number are changed, unless ``everything`` is set.
    """

    order = {page.id: n for n, page in enumerate(sch.sheets)}

    def position(s: Symbol) -> tuple[int, int, int, str]:
        return (order[s.sheet], -round(s.position[1] / (20 * GRID)), s.position[0], s.id)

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


# -- sheets --------------------------------------------------------------------


def _sheet_name(sch: Schematic, name: str, key: str = "") -> str:
    name = " ".join(name.split())
    if not name:
        raise OperationError("A sheet needs a name")
    if (there := sch.pages.named(name)) and there.id != key:
        raise OperationError(f"There is already a sheet called {there.name}")
    return name


def free_sheet_name(sch: Schematic) -> str:
    number = len(sch.sheets) + 1
    while sch.pages.named(f"Sheet {number}"):
        number += 1
    return f"Sheet {number}"


def _with_sheets(sch: Schematic, sheets: Iterable[Sheet]) -> SheetChanges:
    return {PAGES_ID: SheetList(tuple(sheets))}


def add_sheet(sch: Schematic, name: str = "", after: str | None = None) -> tuple[str, SheetChanges]:
    """A new sheet behind ``after``, or behind all others."""
    made = Sheet(new_id("sht"), _sheet_name(sch, name or free_sheet_name(sch)))
    sheets = list(sch.sheets)
    place = next((n for n, s in enumerate(sheets, 1) if s.id == after), len(sheets))
    sheets.insert(place, made)
    return made.id, _with_sheets(sch, sheets)


def rename_sheet(sch: Schematic, key: str, name: str) -> SheetChanges:
    name = _sheet_name(sch, name, key)
    return _with_sheets(sch, (replace(s, name=name) if s.id == key else s for s in sch.sheets))


def order_sheets(sch: Schematic, keys: Collection[str]) -> SheetChanges:
    found = {s.id: s for s in sch.sheets}
    if sorted(keys) != sorted(found):
        raise OperationError("The order has to name every sheet once")
    return _with_sheets(sch, (found[k] for k in keys))


def remove_sheet(sch: Schematic, key: str) -> SheetChanges:
    """Delete a sheet with everything on it."""
    if len(sch.sheets) == 1:
        raise OperationError("A schematic needs at least one sheet")
    gone: SheetChanges = {k: None for k, o in sch.objects.items() if k not in SETTINGS and sheet_of(o) == key}
    return gone | _with_sheets(sch, (s for s in sch.sheets if s.id != key))


def place_for(box: BBox, there: BBox | None) -> Point:
    """How far to move a drawing to the middle of an empty sheet, or to the right of what is on it."""
    if there:
        return snap((there[2] + 16 * GRID - box[0], there[3] - box[3]))
    # Above the title block, and never over the left or the upper edge.
    width, height = box[2] - box[0], box[3] - box[1]
    paper = sheet_for(width + mm(20), height + mm(35))
    left = max(mm(15), (paper[0] - width) // 2)
    top = paper[1] - max(mm(15), (paper[1] - mm(20) - height) // 2)
    return snap((left - box[0], top - box[3]))


def _pieces(sch: Schematic) -> Netlist:
    """What is joined by the drawing alone: nets without the names that join them."""
    plain = {
        k: replace(o, text=k) if isinstance(o, Label) else replace(o, value=k) if _is_power(o) else o  # type: ignore[type-var, call-arg, arg-type]
        for k, o in sch.objects.items()
    }
    return build_netlist(Schematic(plain))


def _is_power(obj: object) -> bool:
    return isinstance(obj, Symbol) and obj.symbol.power


def move_to_sheet(sch: Schematic, ids: Collection[str], sheet: str) -> SheetChanges:
    """Move parts to another sheet, with the wires between them. Labels join what the move takes apart."""
    from .sheet_edits import attach, same_connections, without_ends  # which builds on this module

    target = sch.pages.find(sheet)
    if target is None:
        raise OperationError("There is no such sheet")
    chosen = {k for k in ids if k in sch.objects and k not in SETTINGS and sheet_of(sch.objects[k]) != sheet}
    sources = [s.id for s in sch.sheets if any(sheet_of(sch.objects[k]) == s.id for k in chosen)]
    if len(sources) > 1:  # one after the other, because places on different sheets may be the same
        together: SheetChanges = {}
        for source in sources:
            now = preview(sch, together)
            theirs = [k for k in chosen if k in now.objects and sheet_of(now.objects[k]) == source]
            if theirs:
                together |= move_to_sheet(now, theirs, sheet)
        return together
    parts = {k for k in chosen if isinstance(sch.objects[k], Symbol) and not _is_power(sch.objects[k])}
    before = build_netlist(sch)
    moved = set(parts)
    for piece in _pieces(sch).nets:
        things = piece.owners() - {p.symbol.id for p in piece.pins}
        owners = {p.symbol.id for p in piece.pins}
        if owners <= parts if owners else bool(things & chosen):
            moved |= things  # all of its parts go, or it has none and was chosen itself
        elif owners & parts:
            # It is taken apart. Chosen wires go along as far as they hang on a part that goes.
            own = things & chosen
            left = Schematic({k: sch.objects[k] for k in own | owners & parts})
            for end in _pieces(left).nets:
                if end.pins:
                    moved |= end.owners() & own
    moved |= {j.id for j in sch.junctions if _joins_only(j, sch, moved)}
    if not moved:
        raise OperationError("Select the parts that should go to another sheet")
    box = sch.bbox(moved)
    assert box
    dx, dy = place_for(box, sch.on(sheet).bbox() if _is_used(sch, sheet) else None)
    changes: SheetChanges = {}
    for key in moved:
        new = _moved(sch.objects[key], lambda p: (p[0] + dx, p[1] + dy))
        assert new
        changes[key] = replace(new, sheet=sheet)  # type: ignore[call-arg, arg-type]
    changes |= _rejoin(sch, before, changes, attach)
    changes |= without_ends(sch, preview(sch, changes))
    same_connections(sch, changes)
    return changes


def _is_used(sch: Schematic, sheet: str) -> bool:
    return any(k not in SETTINGS and sheet_of(o) == sheet for k, o in sch.objects.items())


def _joins_only(junction: Junction, sch: Schematic, wires: Collection[str]) -> bool:
    """Whether a junction lies on wires that all belong to ``wires``."""
    on = [w.id for w in sch.wires if w.sheet == junction.sheet and on_wire(junction.position, w)]
    return bool(on) and all(k in wires for k in on)


def _rejoin(
    sch: Schematic, before: Netlist, changes: SheetChanges, attach: Callable[..., SheetChanges]
) -> SheetChanges:
    """Names for the pieces of every net that the changes took apart."""
    now = preview(sch, changes)
    after = build_netlist(now)
    pieces = {ref.key: piece for piece in _pieces(now).nets for ref in piece.pins}
    known = set(before.loose_ends)
    loose: dict[int, list[tuple[str, Point]]] = {}
    for wire, end in after.loose_ends:
        if (wire, end) not in known and (net := after.by_object.get(wire)):
            loose.setdefault(id(net), []).append((wire, end))
    extra: SheetChanges = {}
    for net in before.nets:
        parted: dict[int, SheetNet] = {id(n): n for p in net.pins if (n := after.by_pin.get(p.key))}
        if len(parted) < 2:
            continue
        sign = next((s.symbol for s in net.power if s.value == net.name), None)
        for piece in parted.values():
            if net.name in piece.names:
                continue
            ends = loose.get(id(piece), [])
            if ends:
                wire, end = ends[0]
                sheet = sheet_of(now.objects[wire])
                if sign:
                    made = Symbol(new_id("sym"), "", net.name, sign, end, sheet=sheet)
                    extra[made.id] = made
                else:
                    extra |= add_label(end, net.name, _way_out(now, wire, end), sheet)
                continue
            held = {id(pieces[p.key]): p for p in reversed(piece.pins)}
            for ref in held.values():
                extra |= attach(preview(now, extra), ref, net.name, sign)
    return extra


def _way_out(sch: Schematic, key: str, end: Point) -> int:
    """The direction in which a wire runs out at its end, for the label there."""
    wire = sch.objects[key]
    assert isinstance(wire, Wire)
    other = wire.start if wire.end == end else wire.end
    dx, dy = end[0] - other[0], end[1] - other[1]
    return (0 if dx > 0 else 180) if abs(dx) >= abs(dy) else (90 if dy > 0 else 270)
