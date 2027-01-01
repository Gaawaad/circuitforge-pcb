"""Design operations.

Each function looks at a board and returns the :data:`Changes` that perform
the operation. Nothing here modifies the board; pass the result to
``Document.execute`` so that the operation can be undone.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Iterable, Sequence
from dataclasses import replace
from typing import Any

from .connectivity import copper_items, touching_pairs
from .edge import Radii, problem_of, rounded
from .geometry import Point, bbox_of, normalize_angle, polygon_problem, rotate_about
from .model import (
    INNER_LAYERS,
    SIDES,
    Board,
    Changes,
    Component,
    Cutout,
    FootprintDef,
    Gap,
    LabelPlace,
    Layer,
    Net,
    Outline,
    SilkText,
    Trace,
    Via,
    Zone,
    natural_key,
    net_refs,
    new_id,
    text_problem,
)


class OperationError(ValueError):
    """The request cannot be carried out; the message is meant for the user."""


# -- components ----------------------------------------------------------------


def next_reference(prefix: str, taken: Collection[str]) -> str:
    number = 1
    while f"{prefix}{number}" in taken:
        number += 1
    return f"{prefix}{number}"


def add_component(
    board: Board,
    footprint: FootprintDef,
    position: Point,
    rotation: float = 0.0,
    side: Layer = Layer.TOP,
    value: str = "",
    ref: str | None = None,
) -> tuple[str, Changes]:
    taken = {c.ref for c in board.components}
    comp = Component(
        new_id("cmp"),
        ref or next_reference(footprint.prefix, taken),
        value,
        footprint,
        position,
        normalize_angle(rotation),
        side,
        # A mounting hole needs no name on the board.
        label=LabelPlace.ABOVE if footprint.pad_numbers else LabelPlace.HIDDEN,
    )
    return comp.id, {comp.id: comp}


def set_reference(board: Board, comp_id: str, ref: str) -> Changes:
    ref = ref.strip()
    if not re.fullmatch(r"[^\s.,]+", ref):
        raise OperationError("A reference such as R1 cannot be empty or contain spaces, dots or commas")
    if any(c.ref.casefold() == ref.casefold() and c.id != comp_id for c in board.components):
        raise OperationError(f"{ref} is already used by another component")
    comp = board.objects[comp_id]
    assert isinstance(comp, Component)
    return {comp_id: replace(comp, ref=ref)}


# -- transforming --------------------------------------------------------------


def _moved(obj: object, move) -> Component | Trace | Via | Outline | Cutout | Zone | SilkText | None:
    if isinstance(obj, (Component, Via, SilkText)):
        return replace(obj, position=move(obj.position))
    if isinstance(obj, Trace):
        return replace(obj, start=move(obj.start), end=move(obj.end))
    if isinstance(obj, (Outline, Cutout)):
        return replace(obj, corners=tuple(move(p) for p in obj.corners))
    if isinstance(obj, Zone):
        return replace(obj, points=tuple(move(p) for p in obj.points))
    return None


def _follow(board: Board, changes: Changes) -> Changes:
    """Keep trace ends attached to the pads, vias and traces that moved.

    An end follows when it sits exactly on the anchor point of moved copper,
    on a shared layer, unless something that stays put holds it there.
    """
    joints = board.joints()
    moved: dict[tuple[Point, Layer], Point] = {}
    trace_ends: dict[tuple[Point, Layer], Point] = {}
    for key, new in changes.items():
        old = board.objects.get(key)
        if isinstance(new, Component) and isinstance(old, Component):
            for pad, spec in zip(board.pads(old), new.footprint.pads, strict=True):
                for layer in pad.layers:
                    moved[pad.center, layer] = new.to_board((spec.x, spec.y))
        elif isinstance(new, Via) and isinstance(old, Via):
            for layer in board.layers:
                moved[old.position, layer] = new.position
        elif isinstance(new, Trace) and isinstance(old, Trace):
            trace_ends[old.start, old.layer] = new.start
            trace_ends[old.end, old.layer] = new.end

    def fixed(at: tuple[Point, Layer]) -> bool:
        return any(not isinstance(changes.get(k), (Component, Via)) for k in joints.holders.get(at, ()))

    targets = {**{k: v for k, v in trace_ends.items() if not fixed(k)}, **moved}
    result = dict(changes)
    for key in dict.fromkeys(k for at in targets for k in joints.ends.get(at, ())):
        if key in changes:
            continue
        trace = board.objects[key]
        assert isinstance(trace, Trace)
        start = targets.get((trace.start, trace.layer), trace.start)
        end = targets.get((trace.end, trace.layer), trace.end)
        if (start, end) != (trace.start, trace.end):
            result[key] = None if start == end else replace(trace, start=start, end=end)
    return result


def move(board: Board, ids: Iterable[str], dx: int, dy: int, follow: bool = True) -> Changes:
    if dx == 0 and dy == 0:
        return {}
    changes: Changes = {}
    for key in ids:
        new = _moved(board.objects.get(key), lambda p: (p[0] + dx, p[1] + dy))
        if new is not None:
            changes[key] = new
    return _follow(board, changes) if follow else changes


def pivot(board: Board, ids: Iterable[str]) -> Point | None:
    """Rotation centre: the origin of a single part, else the middle of the group."""
    keys = [k for k in ids if k in board.objects]
    if len(keys) == 1:
        obj = board.objects[keys[0]]
        if isinstance(obj, (Component, Via, SilkText)):
            return obj.position
    points: list[Point] = []
    for key in keys:
        obj = board.objects[key]
        if isinstance(obj, (Component, Via, SilkText)):
            points.append(obj.position)
        elif isinstance(obj, Trace):
            points += [obj.start, obj.end]
        elif isinstance(obj, (Outline, Cutout, Zone)):
            points += obj.points
    if not points:
        return None
    x0, y0, x1, y1 = bbox_of(points)
    return ((x0 + x1) // 2, (y0 + y1) // 2)


def rotate(board: Board, ids: Collection[str], degrees: float, follow: bool = True, grid: int = 1) -> Changes:
    center = pivot(board, ids)
    if center is None:
        return {}
    if len(ids) > 1 and grid > 1:
        center = (round(center[0] / grid) * grid, round(center[1] / grid) * grid)
    changes: Changes = {}
    for key in ids:
        new = _moved(board.objects.get(key), lambda p: rotate_about(p, center, degrees))
        if isinstance(new, (Component, SilkText)):
            new = replace(new, rotation=normalize_angle(new.rotation + degrees))
        if new is not None:
            changes[key] = new
    return _follow(board, changes) if follow else changes


def flip(board: Board, ids: Collection[str]) -> Changes:
    """Turn parts, traces and texts over to the other side, about a vertical axis."""
    ids = [k for k in ids if isinstance(board.objects.get(k), (Component, Trace, Via, Zone, SilkText))]
    center = pivot(board, ids)
    if center is None:
        return {}

    def mirror(p: Point) -> Point:
        return (2 * center[0] - p[0], p[1])

    changes: Changes = {}
    for key in ids:
        new = _moved(board.objects[key], mirror)
        if isinstance(new, (Component, SilkText)):
            new = replace(new, side=new.side.other, rotation=normalize_angle(-new.rotation))
        elif isinstance(new, (Trace, Zone)):
            new = replace(new, layer=opposite(board, new.layer))
        if new is not None:
            changes[key] = new
    # Attached traces stay: on the new side an SMD pad no longer meets them.
    return changes


def opposite(board: Board, layer: Layer) -> Layer:
    """Where a layer is when the board is turned over."""
    return board.layers[-1 - board.layers.index(layer)]


def duplicate(board: Board, ids: Iterable[str], dx: int, dy: int) -> Changes:
    """Copies with new ids and references. Nets are kept."""
    taken = {c.ref for c in board.components}
    changes: Changes = {}
    originals = [board.objects[k] for k in ids if k in board.objects]
    originals.sort(key=lambda o: natural_key(o.ref) if isinstance(o, Component) else ())
    for obj in originals:
        new = _moved(obj, lambda p: (p[0] + dx, p[1] + dy))
        if isinstance(new, Component):
            prefix = re.sub(r"\d+$", "", new.ref) or new.footprint.prefix
            ref = next_reference(prefix, taken)
            taken.add(ref)
            new = replace(new, id=new_id("cmp"), ref=ref, symbol=None)
        elif isinstance(new, Trace):
            new = replace(new, id=new_id("trc"))
        elif isinstance(new, Via):
            new = replace(new, id=new_id("via"))
        elif isinstance(new, Zone):
            new = replace(new, id=new_id("zon"))
        elif isinstance(new, Cutout):
            new = replace(new, id=new_id("cut"))
        elif isinstance(new, SilkText):
            new = replace(new, id=new_id("txt"))
        else:
            continue
        changes[new.id] = new
    return changes


def delete(board: Board, ids: Iterable[str]) -> Changes:
    changes: Changes = {}
    for key in ids:
        obj = board.objects.get(key)
        if isinstance(obj, Net):
            changes.update(delete_net(board, key))
        elif isinstance(obj, (Component, Trace, Via, Outline, Cutout, Zone, SilkText)):
            changes[key] = None
    return changes


# -- text on the silkscreen ----------------------------------------------------


def clean_text(text: str) -> str:
    """Without spaces at the ends of lines and empty lines around the text."""
    return "\n".join(line.rstrip() for line in text.expandtabs(4).splitlines()).strip("\n")


def _usable_text(text: SilkText) -> SilkText:
    text = replace(text, text=clean_text(text.text), rotation=normalize_angle(text.rotation))
    if problem := text_problem(text):
        raise OperationError(problem)
    return text


def add_text(text: SilkText) -> tuple[str, Changes]:
    """Put a text on the board. It gets an id of its own."""
    new = _usable_text(replace(text, id=new_id("txt")))
    return new.id, {new.id: new}


def change_texts(board: Board, ids: Iterable[str], **values: Any) -> Changes:
    """Change what texts say or look like. On the other side they stay in place, and are turned over there."""
    changes: Changes = {}
    for key in ids:
        old = board.objects.get(key)
        if not isinstance(old, SilkText):
            continue
        new = replace(old, **values)
        if new.side is not old.side and "rotation" not in values:
            new = replace(new, rotation=-old.rotation)
        if (new := _usable_text(new)) != old:
            changes[key] = new
    return changes


# -- board outline and cut-outs ------------------------------------------------


def _usable_edge(points: Iterable[Point], radii: Iterable[int], what: str) -> tuple[tuple[Point, ...], Radii]:
    corners, sizes = tuple(points), tuple(radii)
    if sizes and len(sizes) != len(corners):
        raise OperationError("Every corner needs a radius")
    if any(r < 0 for r in sizes):
        raise OperationError("A radius cannot be negative")
    if not any(sizes):
        sizes = ()
    if problem := polygon_problem(corners) or problem_of(rounded(corners, sizes)):
        raise OperationError(f"This is not a usable {what}: {problem}")
    return corners, sizes


def set_outline(points: Iterable[Point], radii: Iterable[int] = ()) -> Changes:
    outline = Outline(*_usable_edge(points, radii, "board outline"))
    return {outline.id: outline}


def add_cutout(points: Iterable[Point], radii: Iterable[int] = ()) -> tuple[str, Changes]:
    cutout = Cutout(new_id("cut"), *_usable_edge(points, radii, "cut-out"))
    return cutout.id, {cutout.id: cutout}


def rectangle(a: Point, b: Point) -> tuple[Point, ...]:
    x0, y0, x1, y1 = bbox_of((a, b))
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def set_corners(board: Board, key: str, points: Iterable[Point], radii: Iterable[int] | None = None) -> Changes:
    """New corners for the outline, a cut-out or a zone. Without ``radii`` the corners stay as round as they are."""
    shape, corners = board.objects[key], tuple(points)
    if isinstance(shape, Zone):
        return {key: replace(shape, points=_usable_zone(corners))}
    assert isinstance(shape, (Outline, Cutout))
    if radii is None:
        radii = shape.radii if len(corners) == len(shape.corners) else ()
    what = "board outline" if isinstance(shape, Outline) else "cut-out"
    corners, sizes = _usable_edge(corners, radii, what)
    return {key: replace(shape, corners=corners, radii=sizes)}


def round_corners(board: Board, key: str, radius: int, which: Collection[int] | None = None) -> Changes:
    """Make all corners of the outline or a cut-out this round, or only some. A radius of zero makes them sharp."""
    shape = board.objects[key]
    assert isinstance(shape, (Outline, Cutout))
    radii = [radius if which is None or i in which else r for i, r in enumerate(shape.radius_list)]
    return set_corners(board, key, shape.corners, radii)


def resize(board: Board, key: str, width: int, height: int) -> Changes:
    """Another size for the outline or a cut-out. The lower left stays, and ends that are half circles stay so."""
    shape = board.objects[key]
    assert isinstance(shape, (Outline, Cutout))
    x0, y0, x1, y1 = bbox_of(shape.corners)
    w, h = max(1, x1 - x0), max(1, y1 - y0)
    corners = [(x0 + round((x - x0) * width / w), y0 + round((y - y0) * height / h)) for x, y in shape.corners]
    full = shape.is_rectangle and shape.radii and 2 * min(shape.radii) >= min(w, h) - 1
    return set_corners(board, key, corners, (min(width, height) // 2,) * 4 if full else shape.radii)


def outline_around(board: Board, margin: int, grid: int = 1) -> tuple[Point, ...]:
    """The corners of a rectangle around all parts and copper."""
    ids = [o.id for o in board.objects.values() if isinstance(o, (Component, Trace, Via))]
    box = board.bbox(ids) if ids else None
    if box is None:
        raise OperationError("There are no parts on the board yet")
    x0, y0 = ((v - margin) // grid * grid for v in box[:2])
    x1, y1 = (-(-(v + margin) // grid) * grid for v in box[2:])
    return rectangle((x0, y0), (x1, y1))


# -- copper zones --------------------------------------------------------------


def _usable_zone(points: Iterable[Point]) -> tuple[Point, ...]:
    polygon = tuple(points)
    if problem := polygon_problem(polygon):
        raise OperationError(f"This is not a usable zone: {problem}")
    return polygon


def add_zone(points: Iterable[Point], layer: Layer, net: str | None) -> tuple[str, Changes]:
    zone = Zone(new_id("zon"), layer, _usable_zone(points), net)
    return zone.id, {zone.id: zone}


def board_zone(board: Board, layer: Layer, net: str | None) -> tuple[str, Changes]:
    """A zone over the whole board, as for a ground plane."""
    outline = board.outline
    if outline is None:
        raise OperationError("Draw the board outline first")
    return add_zone(outline.corners, layer, net)


# -- nets ----------------------------------------------------------------------


def _clean_net_name(board: Board, name: str, ignore: str | None = None) -> str:
    name = name.strip()
    if not name or any(ch.isspace() for ch in name):
        raise OperationError("A net name cannot be empty or contain spaces")
    existing = board.net_by_name(name)
    if existing and existing.id != ignore:
        raise OperationError(f"There is already a net called {existing.name}")
    return name


def create_net(board: Board, name: str) -> tuple[str, Changes]:
    net = Net(new_id("net"), _clean_net_name(board, name))
    return net.id, {net.id: net}


def rename_net(board: Board, net_id: str, name: str) -> Changes:
    net = board.objects[net_id]
    assert isinstance(net, Net)
    return {net_id: replace(net, name=_clean_net_name(board, name, net_id))}


def _replace_net(board: Board, old: str, new: str | None) -> Changes:
    changes: Changes = {}
    for key, obj in board.objects.items():
        if old not in net_refs(obj):
            continue
        if isinstance(obj, (Trace, Via, Zone)):
            changes[key] = replace(obj, net=new)
        elif isinstance(obj, Component):
            pairs = tuple((num, new if net == old else net) for num, net in obj.pad_nets)
            changes[key] = replace(obj, pad_nets=tuple((num, net) for num, net in pairs if net))
    return changes


def delete_net(board: Board, net_id: str) -> Changes:
    return {**_replace_net(board, net_id, None), net_id: None}


def merge_nets(board: Board, keep: str, absorb: str) -> Changes:
    if keep == absorb:
        return {}
    return {**_replace_net(board, absorb, keep), absorb: None}


def assign_pads(board: Board, pads: Iterable[tuple[str, str]], net_id: str | None) -> Changes:
    """Put (component id, pad number) pads on a net, or take them off with None.

    Copper without a net that touches those pads joins the net as well.
    """
    changes: Changes = {}
    wanted = list(pads)
    for comp_id, number in wanted:
        comp = changes.get(comp_id) or board.objects[comp_id]
        assert isinstance(comp, Component)
        if number not in comp.footprint.pad_numbers:
            raise OperationError(f"{comp.ref} has no pad {number}")
        nets = dict(comp.pad_nets)
        if net_id:
            nets[number] = net_id
        else:
            nets.pop(number, None)
        changes[comp_id] = replace(comp, pad_nets=tuple(sorted(nets.items(), key=lambda kv: natural_key(kv[0]))))
    if net_id:
        changes.update(_adopt_loose_copper(board, set(wanted), net_id))
    return changes


def _adopt_loose_copper(board: Board, pads: set[tuple[str, str]], net_id: str) -> Changes:
    copper: list[Trace | Via] = [*board.traces, *board.vias]
    if all(o.net for o in copper):
        return {}
    items = copper_items(board)
    seeds = set()
    for i, item in enumerate(items):
        if item.pad is not None:
            comp = board.objects[item.owner]
            assert isinstance(comp, Component)
            if (comp.id, comp.footprint.pads[item.pad].number) in pads:
                seeds.add(i)
    neighbours: dict[int, list[int]] = {}
    for i, j in touching_pairs(items):
        neighbours.setdefault(i, []).append(j)
        neighbours.setdefault(j, []).append(i)
    changes: Changes = {}
    stack, seen = list(seeds), set(seeds)
    while stack:
        for j in neighbours.get(stack.pop(), []):
            if j in seen or items[j].net is not None or items[j].pad is not None:
                continue
            seen.add(j)
            stack.append(j)
            obj = board.objects[items[j].owner]
            assert isinstance(obj, (Trace, Via))
            changes.update(set_net(board, [obj.id], net_id))
    return changes


def connect_pads(board: Board, a: tuple[str, str], b: tuple[str, str]) -> tuple[str, Changes]:
    """Put two pads on one net. Returns the net id and the changes.

    Raises ``OperationError`` if both are already on different nets; the
    caller decides whether to merge those.
    """
    if a == b:
        raise OperationError("Choose two different pads")
    comps = [board.objects[a[0]], board.objects[b[0]]]
    assert isinstance(comps[0], Component) and isinstance(comps[1], Component)
    net_a, net_b = comps[0].net_of(a[1]), comps[1].net_of(b[1])
    if net_a and net_b:
        if net_a == net_b:
            return net_a, {}
        raise OperationError(f"The pads are on different nets: {board.net_name(net_a)} and {board.net_name(net_b)}")
    net_id = net_a or net_b
    changes: Changes = {}
    if net_id is None:
        base = f"N_{comps[0].ref}_{a[1]}"
        name, n = base, 2
        while board.net_by_name(name):
            name, n = f"{base}_{n}", n + 1
        net_id, changes = create_net(board, name)
    changes.update(assign_pads(board, [a, b], net_id))
    return net_id, changes


# -- routing -------------------------------------------------------------------


def set_net(board: Board, ids: Iterable[str], net_id: str | None) -> Changes:
    """Change the net of traces and vias."""
    changes: Changes = {}
    for key in ids:
        obj = board.objects.get(key)
        if isinstance(obj, (Trace, Via, Zone)):
            changes[key] = replace(obj, net=net_id)
    return changes


def set_layers(board: Board, inner: Sequence[tuple[Layer | None, str]], gaps: Sequence[Gap] | None = None) -> Changes:
    """New inner layers from top to bottom: for each one the layer that it is now, or None for an empty one, and
    its name. Copper goes with its layer, and copper on layers that are not in the list is deleted.

    ``gaps`` is the material between the layers, () for what is usual. None keeps it while the number of layers does
    not change."""
    if len(inner) > len(INNER_LAYERS):
        raise OperationError(f"A board can have up to {len(Layer)} copper layers")
    old = [layer for layer, _ in inner if layer is not None]
    if len(set(old)) != len(old) or not set(old) <= set(board.layers[1:-1]):
        raise OperationError("Every inner layer can be used once")
    place = dict(zip(SIDES, SIDES, strict=True))
    place |= {layer: new for new, (layer, _) in zip(INNER_LAYERS, inner, strict=False) if layer is not None}
    if gaps is None:
        gaps = board.stack.gaps if len(inner) == len(board.stack.inner) else ()
    if gaps and len(gaps) != len(inner) + 1:
        raise OperationError("There has to be one distance between every two copper layers")
    if any(g.height < 1000 or not 1 <= g.er <= 20 for g in gaps):
        raise OperationError("Between layers there has to be some material, with a dielectric constant from 1 to 20")
    stack = replace(board.stack, inner=tuple(" ".join(name.split()) for _, name in inner), gaps=tuple(gaps))
    changes: Changes = {} if stack == board.stack else {stack.id: stack}
    copper: list[Trace | Zone] = [*board.traces, *board.zones]
    for obj in copper:
        new = place.get(obj.layer)
        if new is None:
            changes[obj.id] = None
        elif new is not obj.layer:
            changes[obj.id] = replace(obj, layer=new)
    return changes


def set_trace_layer(board: Board, ids: Iterable[str], layer: Layer) -> Changes:
    return {o.id: replace(o, layer=layer) for k in ids if isinstance(o := board.objects.get(k), Trace)}


def check_via(diameter: int, drill: int) -> None:
    if drill <= 0 or diameter <= 0:
        raise OperationError("Via diameter and drill must be larger than zero")
    if drill >= diameter:
        raise OperationError("The via drill must be smaller than its diameter")


def add_via(position: Point, diameter: int, drill: int, net: str | None) -> tuple[str, Changes]:
    check_via(diameter, drill)
    via = Via(new_id("via"), position, diameter, drill, net)
    return via.id, {via.id: via}
