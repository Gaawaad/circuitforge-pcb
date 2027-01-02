"""The edits by hand that the assistant may propose: copper, the board, its rules, names and the drawing.

Each one takes a proposed change and the design, and returns what it would do. The repairs, the
routing and the wiring of the schematic are in :mod:`proposals`.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from typing import Any

from ..core import ops, rule_ops, sheet_ops
from ..core.conversion import convert, foreign
from ..core.corners import is_sharp
from ..core.counterparts import NoCounterpart, counterpart_of
from ..core.edge import circle
from ..core.fitting import fit_board, fit_changes
from ..core.geometry import Point, bbox_of, dist, point_in_polygon, segment_distance
from ..core.impedance import differential, width_for
from ..core.lettering import FONTS
from ..core.library import footprint_library
from ..core.model import (
    SIDES,
    Board,
    Changes,
    Component,
    Cutout,
    Islands,
    LabelPlace,
    Layer,
    PadConnection,
    SilkText,
    Trace,
    Via,
    Zone,
    natural_key,
    new_id,
    short_text,
)
from ..core.netlist import build_netlist
from ..core.ops import OperationError
from ..core.pairs import expected, likely_pairs
from ..core.part_search import find
from ..core.routing import CornerMode, ObstacleMap, corner_path, path_shapes
from ..core.rules import LIMIT_LABELS, NET_LIMITS, NetClass
from ..core.schematic import Schematic
from ..core.sheet_edits import UnknownPart, find_part, same_connections
from ..core.sheet_ops import SheetChanges
from ..core.units import mm
from ..core.widths import best_width, usual_width
from .answers import Change

NARROWEST, WIDEST = mm(0.05), mm(20)
FARTHEST = 2000  # millimetres
EVERY = ("*", "all", "everything", "all nets", "board", "the board", "whole board")
NO_NET = (
    "no net",
    "(no net)",
    "none",
    "null",
    "unconnected",
    "floating",
    "without net",
    "without a net",
    "not connected",
)
SELECTED = ("selected", "selection", "the selection", "selected objects")
Copper = Trace | Via | Zone
NOUNS: dict[type, tuple[str, str]] = {Zone: ("zone", "zones"), Trace: ("trace", "traces"), Via: ("via", "vias")}


@dataclass(slots=True)
class Edit:
    board: Changes = field(default_factory=dict)
    sheet: SheetChanges = field(default_factory=dict)
    text: str = ""  # better than what is known before trying
    #: The objects that it changes, as they were. With this, the edit is also used when other steps
    #: before it are left out, as long as they did not touch the same objects.
    before: dict[str, object] | None = None

    def fits(self, board: Board, sheet: Schematic) -> bool:
        return all(
            (board.objects.get(k) if k in self.board else sheet.objects.get(k)) == v
            for k, v in (self.before or {}).items()
        )


# -- finding what is meant -----------------------------------------------------


def find_net(board: Board, name: str) -> str | None:
    folded = name.strip().casefold()
    return next((n.id for n in board.nets if n.name.casefold() == folded), None)


def need_net(board: Board, name: str) -> str:
    found = find_net(board, name)
    if found is None:
        raise OperationError(f"There is no net {name or '(missing)'} on the board")
    return found


def find_comp(board: Board, ref: str) -> Component:
    folded = ref.casefold()
    found = next((c for c in board.components if c.ref.casefold() == folded), None)
    if found is None:
        raise OperationError(f"There is no part {ref} on the board")
    return found


def layer_in(text: str | None, board: Board) -> Layer | None:
    """The copper layer that a text names, or None when it names none. Raises when the board does not have it."""
    said = " ".join((text or "").casefold().split())
    words, inner = set(re.findall(r"[a-z]+", said)), board.layers[1:-1]
    top, bottom = words & {"top", "front", "f"}, words & {"bottom", "back", "b"}
    named = [layer for layer, name in zip(inner, board.stack.inner, strict=True) if name and name.casefold() == said]
    if found := re.search(r"\bin(?:(?:ner|ternal)?(?:[ ._-]*(?:layer|copper|cu))?[ ._-]*)?(\d+)", said):
        number = int(found[1])
        if 1 <= number <= len(inner):
            return inner[number - 1]
    elif top or bottom:
        return None if top and bottom else Layer.TOP if top else Layer.BOTTOM
    elif len(named) == 1:
        return named[0]
    elif found := re.search(r"\bl(?:ayer)? ?(\d+)\b", said):  # counted from the top, as manufacturers do
        number = int(found[1])
        if 1 <= number <= len(board.layers):
            return board.layers[number - 1]
    elif not words & {"inner", "internal"}:
        return None
    elif len(inner) == 1:
        return inner[0]
    raise OperationError(f"{text} is not a copper layer of this board. {layers_text(board)}")


def layers_text(board: Board) -> str:
    names = [layer.value for layer in board.layers]
    return f"Possible are {', '.join(names[:-1])} and {names[-1]}"


def layer_text(layer: Layer, board: Board) -> str:
    """For example "top layer", or "inner layer 1 (GND)"."""
    if not layer.number:
        return f"{layer.value} layer"
    return board.layer_name(layer).replace("Inner copper", "inner layer")


def find_copper(change: Change, board: Board, kinds: tuple[type, ...], noun: str) -> list[Copper]:
    """The zones, traces or vias that a change is about. Raises when there are none."""
    copper: list[Copper] = [*board.zones, *board.traces, *board.vias]
    every = [o for o in copper if isinstance(o, kinds)]
    if change.objects:
        found = [o for o in every if o.id in change.objects]
        if not found:
            raise OperationError(f"{change.target} is not a {noun}, or it is no longer on the board")
        return found
    where = layer_in(change.value, board)
    here = [o for o in every if where is None or isinstance(o, Via) or o.layer is where]
    if change.x is not None and change.y is not None and change.action.startswith("remove"):
        at = _point(change.x, change.y)
        here = [o for o in here if _distance(o, at) <= mm(0.1)]
        if not here:
            raise OperationError(f"There is no {noun} at {change.x:g}, {change.y:g} mm")
        return here
    name = " ".join(change.target.split())
    folded = name.casefold()
    if folded in SELECTED:
        raise OperationError(f"No {noun} is selected")
    if folded in ("", noun, f"{noun}s", f"copper {noun}", f"the {noun}"):
        if len(here) != 1:
            raise OperationError(f"Say which {noun} is meant" if here else f"The board has no such {noun}")
        return here
    if folded in EVERY:
        found = here
    elif folded in NO_NET:
        found = [o for o in here if o.net is None]
    elif folded.startswith("not "):
        # What is on no net at all is meant first. The copper of other nets has a purpose.
        keep = need_net(board, name[4:])
        found = [o for o in here if o.net is None] or [o for o in here if o.net != keep]
    elif net := find_net(board, name):
        found = [o for o in here if o.net == net]
    else:
        nets = {need_net(board, part) for part in re.split(r"\s*,\s*|\s+and\s+", name)}
        found = [o for o in here if o.net in nets]
    if not found:
        side = f" on the {layer_text(where, board)}" if where else ""
        raise OperationError(
            f"There is no {noun} of {name}{side}" if folded not in NO_NET else f"Every {noun} has a net"
        )
    return found


def _distance(obj: Copper, at: Point) -> float:
    if isinstance(obj, Via):
        return max(0.0, dist(obj.position, at) - obj.diameter / 2)
    if isinstance(obj, Trace):
        return max(0.0, segment_distance(at, at, obj.start, obj.end) - obj.width / 2)
    return 0.0 if _inside(at, obj.points) else float("inf")


def _inside(at: Point, corners: Sequence[Point]) -> bool:
    inside = False
    for (ax, ay), (bx, by) in zip(corners, (*corners[1:], corners[0]), strict=True):
        if (ay > at[1]) != (by > at[1]) and at[0] < (bx - ax) * (at[1] - ay) / (by - ay) + ax:
            inside = not inside
    return inside


def _named(objects: Iterable[Copper], board: Board) -> str:
    """For example "2 zones without a net on the bottom layer"."""
    found = list(objects)
    counts = [(sum(isinstance(o, kind) for o in found), words) for kind, words in NOUNS.items()]
    what = " and ".join(f"{n} {words[n != 1]}" for n, words in counts if n)
    nets = sorted({board.net_name(o.net) for o in found if o.net})
    owner = [", ".join(nets[:4]) + (f" and {len(nets) - 4} more nets" if len(nets) > 4 else "")] if nets else []
    if any(o.net is None for o in found):
        owner.append("no net")
    layers = {o.layer for o in found if not isinstance(o, Via)}
    side = f" on the {layer_text(layers.pop(), board)}" if len(layers) == 1 else ""
    return f"{what} of {' and '.join(owner)}{side}".replace("of no net", "without a net")


# -- reading numbers -----------------------------------------------------------


def _point(x: float, y: float) -> Point:
    if max(abs(x), abs(y)) > FARTHEST:
        raise OperationError("The position is far outside the board")
    return (round(x * 100) * 10_000, round(y * 100) * 10_000)


def _length(text: str) -> int:
    match = re.fullmatch(r"\s*(-?\d+(?:[.,]\d+)?)\s*(?:mm)?\s*", text)
    if not match or not 0 <= (value := float(match[1].replace(",", "."))) <= FARTHEST:
        raise OperationError(f"“{text.strip()}” is not a length in mm")
    return mm(value)


def _settings(change: Change) -> dict[str, str]:
    """The settings of a change, "clearance=0.3" as {"clearance": "0.3"}."""
    found = {}
    for text in change.settings:
        name, sep, value = text.partition("=" if "=" in text else ":")
        if not sep or not name.strip():
            raise OperationError(f"“{text}” does not have the form name=value")
        found[name.strip()] = value.strip()
    return found


def _keys(settings: Mapping[str, str]) -> dict[str, str]:
    return {re.sub(r"[\s-]+", "_", name.casefold()): value for name, value in settings.items()}


def _unknown(name: str, known: Iterable[str]) -> OperationError:
    return OperationError(f"There is no setting {name}. Possible are {', '.join(known)}")


def _corners(change: Change, board: Board) -> list[Point]:
    """Points such as "12.5,3" in mm, or pins such as "R1.2"."""
    found = []
    for text in change.points:
        if match := re.fullmatch(r"[\[(]?\s*(-?\d+(?:\.\d+)?)\s*[,; ]\s*(-?\d+(?:\.\d+)?)\s*[\])]?", text):
            found.append(_point(float(match[1]), float(match[2])))
            continue
        ref, _, number = text.strip().rpartition(".")
        pads = [p for p in board.pads(find_comp(board, ref)) if p.number == number] if ref else []
        if not pads:
            raise OperationError(f"“{text}” is neither a position such as 12.5,3 nor a pin")
        found.append(pads[0].center)
    return found


# -- copper --------------------------------------------------------------------


def _remove_zone(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    found = find_copper(change, board, (Zone,), "zone")
    text = f"Remove {_named(found, board)}"
    gone = {o.id for o in found}
    if change.target.casefold().startswith("not ") and (
        kept := sorted({board.net_name(z.net) for z in board.zones if z.id not in gone and z.net})
    ):
        text += f". Kept: zones of {', '.join(kept)}"
    return Edit(ops.delete(board, gone), {}, text)


def _remove_traces(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    # On one layer, or at one place, the vias are not meant.
    both = layer_in(change.value, board) is None and change.x is None
    found = find_copper(change, board, (Trace, Via) if both else (Trace,), "trace")
    return Edit(ops.delete(board, [o.id for o in found]), {}, f"Remove {_named(found, board)}")


def _remove_vias(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    found = find_copper(change, board, (Via,), "via")
    return Edit(ops.delete(board, [o.id for o in found]), {}, f"Remove {_named(found, board)}")


def _remove_selected(change: Change, board: Board, sheet: Schematic, _follow: bool) -> Edit:
    if not change.objects:
        raise OperationError("Nothing is selected")
    on_board, on_sheet = ops.delete(board, change.objects), sheet_ops.delete(sheet, change.objects)
    if not on_board and not on_sheet:
        raise OperationError("What was selected is no longer there")
    count = len(on_board) + len(on_sheet)
    return Edit(on_board, on_sheet, f"Delete {count} selected object{'' if count == 1 else 's'}")


ZONE_LENGTHS = ("clearance", "min_width", "thermal_gap", "spoke_width")
ZONE_CHOICES: dict[str, type[StrEnum]] = {"connection": PadConnection, "islands": Islands}


def _change_zone(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    found = find_copper(replace(change, value=None), board, (Zone,), "zone")
    new: dict[str, object] = {}
    said: list[str] = []
    if change.net is not None:
        off = change.net.strip().casefold() in ("", *NO_NET)
        new["net"] = None if off else need_net(board, change.net)
        said.append("without a net" if off else f"net {change.net.strip()}")
    if change.value is not None:
        if (layer := layer_in(change.value, board)) is None:
            raise OperationError(f"{change.value} is not a copper layer. {layers_text(board)}")
        new["layer"] = layer
        said.append(layer_text(layer, board))
    for name, value in _keys(_settings(change)).items():
        if name in ZONE_LENGTHS:
            length = _length(value)
            if length > WIDEST or (name != "clearance" and length < 1000):
                raise OperationError(f"{value} is not usable for {name}")
            new[name] = length
        elif name in ZONE_CHOICES:
            kind = ZONE_CHOICES[name]
            if value.casefold() not in {str(k) for k in kind}:
                raise OperationError(f"{name} can be {', '.join(kind)}")
            new[name] = kind(value.casefold())
        elif name == "priority" and re.fullmatch(r"-?\d{1,3}", value):
            new[name] = int(value)
        else:
            raise _unknown(f"{name}={value}", (*ZONE_LENGTHS, *ZONE_CHOICES, "priority"))
        said.append(f"{name.replace('_', ' ')} {value}")
    if change.points:
        if len(found) != 1:
            raise OperationError("New corners can only be given to one zone")
        shaped = ops.set_corners(board, found[0].id, _corners(change, board))[found[0].id]
        assert isinstance(shaped, Zone)
        new["points"] = shaped.points
        said.append(f"{len(change.points)} new corners")
    changes: Changes = {}
    for zone in found:
        changed = replace(zone, **new)  # type: ignore[arg-type]
        if changed != zone:
            changes[zone.id] = changed
    if not changes:
        raise OperationError("It says nothing that is different from now")
    return Edit(changes, {}, f"Change {_named(found, board)}: {', '.join(said)}")


def _add_zone(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    net = need_net(board, change.target)
    layer = layer_in(change.value, board) or Layer.BOTTOM
    if change.points:
        key, changes = ops.add_zone(_corners(change, board), layer, net)
        # Above a zone that covers the board already, or it would stay empty.
        over = [z.priority for z in board.zones if z.layer is layer and z.net != net]
        zone = changes[key]
        assert isinstance(zone, Zone)
        return Edit({key: replace(zone, priority=max(over, default=-1) + 1)})
    if any(z.net == net and z.layer is layer for z in board.zones):
        raise OperationError(f"{board.net_name(net)} already has a zone on that layer")
    return Edit(ops.board_zone(board, layer, net)[1])


def _width(change: Change) -> int:
    if change.width is None:
        raise OperationError("The new width is missing")
    width = mm(change.width)
    if not NARROWEST <= width <= WIDEST:
        raise OperationError("The new width is not usable")
    return width


def _widen(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    width = None if change.width is None else _width(change)
    if (net := find_net(board, change.target)) and not any(t.net == net for t in board.traces):
        raise OperationError(f"{board.net_name(net)} has no traces yet")
    found = [t for t in find_copper(change, board, (Trace,), "trace") if isinstance(t, Trace)]
    if width is not None:
        return Edit({t.id: replace(t, width=width) for t in found})
    # Without a width, the program chooses the one that suits each net.
    best = {n: best_width(board, n) for n in {t.net for t in found if t.net}}
    thin = [t for t in found if t.net and t.width < best[t.net]]
    if not thin:
        raise OperationError("These traces are as wide as is usual for their nets already")
    obstacles = ObstacleMap(board)
    changes: Changes = {}
    for trace in thin:
        wide = replace(trace, width=best[trace.net or ""])
        if not any(
            find(shape, (wide.layer,), wide.net)
            for shape in path_shapes((wide.start, wide.end), wide.width)
            for find in (obstacles.blocking, obstacles.crowding)
        ):
            changes[wide.id] = wide
    if not changes:
        raise OperationError("There is no room for wider traces. Move parts or other traces to make room")
    nets = {t.net for t in thin if t.id in changes and t.net}
    said = sorted((f"{board.net_name(n)} {best[n] / 1e6:g} mm" for n in nets), key=natural_key)
    return Edit(changes, {}, f"Make traces as wide as suits their nets: {', '.join(said)}")


def _trace_layer(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    layer = layer_in(change.value, board)
    if layer is None:
        raise OperationError(f"The new layer is missing. {layers_text(board)}")
    every = find_copper(replace(change, value=None), board, (Trace,), "trace")
    found = [t for t in every if isinstance(t, Trace) and t.layer is not layer]
    if not found:
        raise OperationError(f"They are on the {layer_text(layer, board)} already")
    text = f"Move {_named(found, board)} to the {layer_text(layer, board)}"
    return Edit(ops.set_trace_layer(board, [t.id for t in found], layer), {}, text)


def _copper_net(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    if change.net is None:
        raise OperationError("The new net is missing")
    off = change.net.strip().casefold() in ("", *NO_NET)
    net = None if off else need_net(board, change.net)
    found = [o for o in find_copper(change, board, (Trace, Via, Zone), "copper object") if o.net != net]
    if not found:
        raise OperationError("It is on that net already")
    text = f"Put {_named(found, board)} on {'no net' if off else board.net_name(net)}"
    return Edit(ops.set_net(board, [o.id for o in found], net), {}, text)


def _add_trace(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    net = need_net(board, change.target)
    points = _corners(change, board)
    if len(points) < 2:
        raise OperationError("A trace needs at least two points")
    width = usual_width(board, net) if change.width is None else _width(change)
    layer = layer_in(change.value, board) or Layer.TOP
    points = _at_45(board, points, width, layer, net)
    traces = [Trace(new_id("trc"), layer, a, b, width, net) for a, b in zip(points, points[1:], strict=False) if a != b]
    if not traces:
        raise OperationError("The points of the trace are all the same")
    text = f"Draw a trace of {board.net_name(net)}, {width / 1e6:g} mm wide, on the {layer_text(layer, board)}"
    return Edit({t.id: t for t in traces}, {}, text)


def _at_45(board: Board, points: list[Point], width: int, layer: Layer, net: str) -> list[Point]:
    """The same line with a 45° corner in each piece that would run at an odd angle, on the side that is free."""
    obstacles = ObstacleMap(board)
    line = points[:1]
    for a, b in zip(points, points[1:], strict=False):

        def trouble(way: list[Point], line: list[Point] = line) -> tuple[bool, bool, bool]:
            shapes = path_shapes(way, width)
            return (
                any(obstacles.blocking(s, (layer,), net) for s in shapes),
                any(obstacles.crowding(s, (layer,), net) for s in shapes),
                len(line) > 1 and len(way) > 1 and is_sharp(line[-2], way[0], way[1]),
            )

        line += min((corner_path(a, b, CornerMode.DIAGONAL, swap) for swap in (False, True)), key=trouble)[1:]
    return line


def _via_size(change: Change, old: tuple[int, int]) -> tuple[int, int]:
    settings = _keys(_settings(change))
    if extra := [k for k in settings if k not in ("diameter", "drill")]:
        raise _unknown(extra[0], ("diameter", "drill"))
    size = tuple(_length(settings[k]) if k in settings else v for k, v in zip(("diameter", "drill"), old, strict=True))
    ops.check_via(*size)
    if size[0] > WIDEST:
        raise OperationError("The via would be too large")
    return size[0], size[1]


def _add_via(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    net = need_net(board, change.target)
    if change.x is None or change.y is None:
        raise OperationError("The position is missing")
    limits = board.net_limits(net)
    least = (limits.via_diameter or board.rules.limits.via_diameter, limits.via_drill or board.rules.limits.via_drill)
    changes = ops.add_via(_point(change.x, change.y), *_via_size(change, least), net)[1]
    return Edit(changes, {}, f"Add a via of {board.net_name(net)} at {change.x:g}, {change.y:g} mm")


def _change_via(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    if not change.settings:
        raise OperationError("The new diameter or drill is missing")
    changes: Changes = {}
    found = find_copper(change, board, (Via,), "via")
    for via in found:
        assert isinstance(via, Via)
        diameter, drill = _via_size(change, (via.diameter, via.drill))
        changes[via.id] = replace(via, diameter=diameter, drill=drill)
    return Edit(changes, {}, f"Change {_named(found, board)}: {', '.join(change.settings)} mm")


# -- the board and its parts ---------------------------------------------------


def _outline(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    settings = _keys(_settings(change))
    if change.points:
        points = _corners(change, board)
    elif settings:
        if extra := [k for k in settings if k not in ("width", "height", "radius")]:
            raise _unknown(extra[0], ("width", "height", "radius"))
        old = board.outline
        if old and "width" not in settings and "height" not in settings:
            radius = _length(settings["radius"])
            text = f"Round the corners of the board, radius {radius / 1e6:g} mm" if radius else "Make the corners sharp"
            return Edit(ops.round_corners(board, old.id, radius), {}, text)
        x0, y0, x1, y1 = bbox_of(board.outline.points) if board.outline else (0, 0, 0, 0)
        w = _length(settings["width"]) if "width" in settings else x1 - x0
        h = _length(settings["height"]) if "height" in settings else y1 - y0
        points = list(ops.rectangle((x0, y0), (x0 + w, y0 + h)))
    else:
        raise OperationError("The new corners, or the width and height, are missing")
    radius = _length(settings["radius"]) if "radius" in settings else 0
    x0, y0, x1, y1 = bbox_of(points)
    if (old := board.outline) and old.is_rectangle and not change.points and "radius" not in settings:
        changes = ops.resize(board, old.id, x1 - x0, y1 - y0)  # the corners stay as round as they are
    else:
        changes = ops.set_outline(points, (radius,) * len(points))
    corners = f", corners with a radius of {radius / 1e6:g} mm" if radius else ""
    return Edit(changes, {}, f"Make the board {(x1 - x0) / 1e6:g} × {(y1 - y0) / 1e6:g} mm{corners}")


def _fit(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    if change.target.strip().casefold() not in ("", *EVERY, "outline", "parts", "components", "all parts"):
        raise OperationError("The board can only be fitted to all of its parts together")
    settings = _keys(_settings(change))
    allowed = ("margin", "radius", "smallest_cut")
    if extra := [k for k in settings if k not in allowed]:
        raise _unknown(extra[0], allowed)
    old = board.outline
    kept = max(old.radius_list) if old and not old.is_circle else 0
    margin, radius, smallest = (
        _length(settings[key]) if key in settings else usual
        for key, usual in zip(allowed, (2_000_000, kept, 5_000_000), strict=True)
    )
    fit = fit_board(board, margin, radius, smallest, follow=(change.value or "").casefold() != "rectangle")
    x0, y0, x1, y1 = bbox_of(fit.corners)
    text = f"Fit the board to its parts: {(x1 - x0) / 1e6:g} × {(y1 - y0) / 1e6:g} mm"
    if fit.cuts:
        text += ", with empty areas along the sides cut away"
    if fit.before:
        text += f". Its area changes from {fit.before / 1e14:.1f} to {fit.after / 1e14:.1f} cm²"
    return Edit(fit_changes(board, fit), {}, text)


def _cutout(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    settings = _keys(_settings(change))
    allowed = ("width", "height", "radius", "diameter")
    if extra := [k for k in settings if k not in allowed]:
        raise _unknown(extra[0], allowed)
    radius = _length(settings["radius"]) if "radius" in settings else 0
    if change.points:
        points = tuple(_corners(change, board))
        radii: tuple[int, ...] = (radius,) * len(points)
    elif change.x is None or change.y is None:
        raise OperationError("The middle of the cut-out is missing")
    elif "diameter" in settings:
        points, radii = circle(_point(change.x, change.y), _length(settings["diameter"]) // 2)
    elif "width" in settings and "height" in settings:
        (x, y), w, h = _point(change.x, change.y), _length(settings["width"]), _length(settings["height"])
        points = ops.rectangle((x - w // 2, y - h // 2), (x - w // 2 + w, y - h // 2 + h))
        radii = (radius,) * 4
    else:
        raise OperationError("The width and height, the diameter, or the corners of the cut-out are missing")
    key, changes = ops.add_cutout(points, radii)
    made = changes[key]
    assert isinstance(made, Cutout)
    if (rim := board.rim) and not all(point_in_polygon(p, rim.outer) for p in made.points):
        raise OperationError("The cut-out has to be inside the board")
    x0, y0, x1, y1 = bbox_of(made.points)
    size = f"{(x1 - x0) / 1e6:g} × {(y1 - y0) / 1e6:g} mm"
    return Edit(changes, {}, f"Cut {size} out of the board at {(x0 + x1) / 2e6:g}, {(y0 + y1) / 2e6:g} mm")


def _remove_cutouts(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    found = board.cutouts
    if change.x is not None and change.y is not None:
        at = _point(change.x, change.y)
        found = [c for c in found if point_in_polygon(at, c.points)]
    elif change.target.casefold() not in EVERY and len(found) > 1:
        raise OperationError("Say which cut-out, by a place in it, or all of them")
    if not found:
        raise OperationError("There is no such cut-out")
    return Edit(
        {c.id: None for c in found}, {}, "Remove a cut-out" if len(found) == 1 else f"Remove {len(found)} cut-outs"
    )


def _board_part(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    folded = (change.symbol or change.target).strip().casefold()
    library = board.footprints | footprint_library()
    footprint = next((f for n, f in library.items() if n.casefold() == folded), None)
    if footprint is None:
        raise OperationError(f"Footprint {change.symbol or change.target or '(missing)'} is not in the library")
    if change.x is None or change.y is None:
        raise OperationError("The position is missing")
    at = _point(change.x, change.y)
    key, changes = ops.add_component(board, footprint, at, change.rotation or 0.0, value=(change.value or "").strip())
    comp = changes[key]
    assert isinstance(comp, Component)
    return Edit(changes, {}, f"Add {comp.ref}, footprint {footprint.name}, at {change.x:g}, {change.y:g} mm")


def _label(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    word = (change.value or "").strip().casefold()
    if word not in {str(p) for p in LabelPlace}:
        raise OperationError(f"The printed name can be {', '.join(LabelPlace)}")
    every = change.target.casefold() in EVERY
    parts = board.components if every else [find_comp(board, change.target)]
    changes: Changes = {c.id: replace(c, label=LabelPlace(word)) for c in parts if c.label != word}
    if not changes:
        raise OperationError("It is there already")
    owner = "all parts" if every else parts[0].ref
    return Edit(changes, {}, f"Printed name of {owner}: {word}")


_TEXT_SETTINGS = ("layer", "font", "height", "line_width")


def _text_looks(change: Change, board: Board) -> dict[str, Any]:
    """The values of a text that the settings of a change name."""
    settings = _keys(_settings(change))
    found: dict[str, Any] = {}
    if extra := [k for k in settings if k not in _TEXT_SETTINGS]:
        raise _unknown(extra[0], _TEXT_SETTINGS)
    if "layer" in settings:
        side = layer_in(settings["layer"], board)
        if side not in SIDES:
            raise OperationError("Text is printed on the top or the bottom")
        found["side"] = side
    if "font" in settings:
        folded = re.sub(r"[\s_]+", "-", settings["font"].strip().casefold())
        if folded not in FONTS:
            raise OperationError(f"There is no font {settings['font']}. Possible are {', '.join(FONTS)}")
        found["font"] = folded
    for name, key in (("height", "height"), ("line_width", "thickness")):
        if name in settings:
            found[key] = _length(settings[name])
    return found


def _find_texts(change: Change, board: Board) -> list[SilkText]:
    if change.objects:
        found = [t for t in board.texts if t.id in change.objects]
    else:
        name = " ".join(change.target.split()).strip('"“”').casefold()
        said = [t for t in board.texts if " ".join(t.text.split()).casefold() == name]
        found = said or (board.texts if name in EVERY or (name in ("", "text") and len(board.texts) == 1) else [])
    if not found:
        raise OperationError(f"There is no text “{change.target}” on the silkscreen")
    return found


def _texts_named(texts: Sequence[SilkText]) -> str:
    return f"the text “{short_text(texts[0].text)}”" if len(texts) == 1 else f"{len(texts)} texts"


def _add_text(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    if change.x is None or change.y is None:
        raise OperationError("The position is missing")
    text = SilkText("", change.value or change.target, _point(change.x, change.y), rotation=change.rotation or 0.0)
    key, changes = ops.add_text(replace(text, **_text_looks(change, board)))
    made = changes[key]
    assert isinstance(made, SilkText)
    where = f"the {made.side.value} silkscreen at {change.x:g}, {change.y:g} mm"
    return Edit(changes, {}, f"Write “{short_text(made.text)}” on {where}")


def _change_text(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    found, values = _find_texts(change, board), _text_looks(change, board)
    if (change.value or "").strip():
        values["text"] = change.value
    if change.rotation is not None:
        values["rotation"] = change.rotation
    if change.x is not None and change.y is not None:
        if len(found) > 1:
            raise OperationError("Only one text can be put at a place")
        values["position"] = _point(change.x, change.y)
    changes = ops.change_texts(board, [t.id for t in found], **values)
    if not changes:
        raise OperationError("The text is like that already")
    new = [f"“{short_text(str(values['text']))}”"] if "text" in values else []
    new += list(change.settings)
    new += [f"turned to {change.rotation:g}°"] if change.rotation is not None else []
    new += [f"at {change.x:g}, {change.y:g} mm"] if "position" in values else []
    return Edit(changes, {}, f"Change {_texts_named(found)}: {', '.join(new)}")


def _remove_text(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    found = _find_texts(change, board)
    return Edit({t.id: None for t in found}, {}, f"Remove {_texts_named(found)}")


def short_list(names: Sequence[str], most: int = 4) -> str:
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def _library_parts(change: Change, board: Board, sheet: Schematic, _follow: bool) -> Edit:
    """Library parts in the place of those that another program drew."""
    target = change.target.strip()
    if target.casefold() in (*EVERY, "", "all parts", "schematic", "circuit"):
        parts = foreign(sheet)
        if not parts:
            raise OperationError("All parts of the schematic are from the library already")
    else:
        parts = [find_part(sheet, ref) for ref in re.split(r"[,;\s]+", target) if ref]
    pads = {c.symbol: c.footprint.pad_numbers for c in board.components if c.symbol}
    chosen = {}
    if change.value and len(parts) == 1:
        symbol = find(change.value)
        if symbol is None:
            raise UnknownPart(change.value)
        try:
            chosen = {parts[0].id: counterpart_of(parts[0], symbol, pads.get(parts[0].id))}
        except NoCounterpart as exc:
            raise OperationError(f"{symbol.name} cannot take the place of {parts[0].ref}: {exc}") from exc
    found = convert(sheet, {p.id for p in parts}, lambda s: pads.get(s.id), chosen)
    kept = "; ".join(f"{ref} stays, because {why}" for ref, why in found.kept[:5])
    if not found.done:
        raise OperationError(kept or "There is nothing to exchange")
    kinds: dict[str, list[str]] = {}
    for ref, name in found.done:
        kinds.setdefault(name.replace("_", " "), []).append(ref)
    rows = [f"{name} for {short_list(refs)}" for name, refs in sorted(kinds.items(), key=lambda k: len(k[1]))]
    text = f"Use library parts, with the same connections: {short_list(rows, 10)}"
    if found.missing:
        text += f". Connect {', '.join(found.missing[:6])} yourself"
    return Edit(sheet=found.changes, text=f"{text}. {kept}" if kept else text)


def _rename_part(change: Change, board: Board, sheet: Schematic, _follow: bool) -> Edit:
    new, folded = (change.value or "").strip(), change.target.casefold()
    if not new:
        raise OperationError("The new name is missing")
    symbols = [s for s in sheet.parts if s.ref.casefold() == folded]
    comps = [c for c in board.components if c.ref.casefold() == folded]
    if not symbols and not comps:
        raise OperationError(f"There is no part {change.target}")
    edit = Edit(text=f"Rename {change.target} to {new}")
    if symbols:
        edit.sheet = sheet_ops.set_reference(sheet, find_part(sheet, change.target).id, new)
    if comps:
        edit.board = ops.set_reference(board, comps[0].id, new)
    return edit


def _rename_net(change: Change, board: Board, sheet: Schematic, _follow: bool) -> Edit:
    new, folded = (change.value or "").strip(), change.target.casefold()
    if not new:
        raise OperationError("The new name is missing")
    edit = Edit(text=f"Rename the net {change.target} to {new}")
    netlist = build_netlist(sheet)
    if any(n.name.casefold() == new.casefold() for n in netlist.nets) and new.casefold() != folded:
        raise OperationError(f"There is already a net called {new}")
    on_sheet = next((n for n in netlist.nets if n.name and n.name.casefold() == folded), None)
    if on_sheet:
        for label in sheet.labels:
            if label.text.casefold() == folded:
                edit.sheet |= sheet_ops.set_label(sheet, label.id, new)
        for symbol in on_sheet.power:
            if symbol.value.casefold() == folded:
                edit.sheet |= sheet_ops.set_value(sheet, symbol.id, new)
        if not edit.sheet:
            raise OperationError(f"{change.target} has no name of its own in the schematic. Put a label on it there")
        same_connections(sheet, edit.sheet)
    if net := find_net(board, change.target):
        edit.board = ops.rename_net(board, net, new)
    if not edit.board and not edit.sheet:
        raise OperationError(f"There is no net {change.target}")
    return edit


def _remove_net(change: Change, board: Board, sheet: Schematic, _follow: bool) -> Edit:
    net = need_net(board, change.target)
    if any(n.name.casefold() == change.target.strip().casefold() for n in build_netlist(sheet).nets):
        raise OperationError("It comes from the schematic. Disconnect its pins there")
    return Edit(ops.delete_net(board, net), {}, f"Remove the net {board.net_name(net)} from the board")


# -- rules and data ------------------------------------------------------------


def _limits(settings: Mapping[str, str], known: Sequence[str]) -> dict[str, int | None]:
    names = {**{k: k for k in known}, **{re.sub(r"\s+", "_", LIMIT_LABELS[k].casefold()): k for k in known}}
    found: dict[str, int | None] = {}
    for name, value in settings.items():
        if name not in names:
            raise _unknown(name, known)
        length = None if value.casefold() in ("", "none", "inherited") else _length(value)
        if length is not None and length > WIDEST:
            raise OperationError(f"{value} mm is not usable for {name}")
        found[names[name]] = length
    return found


def _rules(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    settings, rules, target = _keys(_settings(change)), board.rules, change.target.strip()
    if not settings:
        raise OperationError("The new limits are missing")
    said = ", ".join(change.settings)
    if not target or target.casefold() in (*EVERY, "rules", "design rules"):
        new = _limits(settings, tuple(LIMIT_LABELS))
        if None in new.values():
            raise OperationError("The board needs a value for every limit")
        limits = replace(rules.limits, **new)  # type: ignore[arg-type]
        changes = rule_ops.change_rules(board, replace(rules, limits=limits))
        text = f"Change the design rules of the board: {said}"
    elif net_id := find_net(board, target):
        net = next(n for n in board.nets if n.id == net_id)
        chosen = net.net_class
        if (name := settings.pop("class", None)) is not None:
            chosen = next((c.id for c in rules.classes if c.name.casefold() == name.casefold()), None)
            if chosen is None and name.casefold() not in ("", "none"):
                raise OperationError(f"There is no net class {name}")
        own = replace(net.limits, **_limits(settings, NET_LIMITS))
        changes = rule_ops.change_rules(board, rules, {net_id: (chosen, own)})
        text = f"Change the rules of {net.name}: {said}"
    else:
        named = re.sub(r"^(?:new )?(?:net )?class\s+", "", target, flags=re.I)
        own_limits = _limits(settings, NET_LIMITS)
        old = next((c for c in rules.classes if c.name.casefold() == named.casefold()), None)
        if old is None and named == target:
            raise OperationError(f"{target} is neither the board nor a net or net class")
        made = replace(
            old or NetClass(new_id("cls"), named), limits=replace((old or NetClass("", "")).limits, **own_limits)
        )
        classes = tuple(made if c is old else c for c in rules.classes) + (() if old else (made,))
        changes = rule_ops.change_rules(board, replace(rules, classes=classes))
        text = f"{'Change' if old else 'Add'} the net class {named}: {said}"
    if not changes:
        raise OperationError("It says nothing that is different from now")
    return Edit(changes, {}, text)


def _pair(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    settings, target = _keys(_settings(change)), change.target.strip()
    allowed = ("impedance", "gap", "width", "layer", "tolerance", "apart")
    if extra := [k for k in settings if k not in allowed]:
        raise _unknown(extra[0], allowed)
    copy, name = Board(dict(board.objects)), (change.value or "").strip()
    pair = next((p for p in board.rules.pairs if p.name.casefold() == target.casefold()), None)
    if pair is None:
        nets = [need_net(board, n) for n in target.replace(",", " ").split()]
        if len(nets) != 2:
            raise OperationError("A differential pair needs its positive and its negative net")
        pair = next((p for p in board.rules.pairs if set(p.nets) == set(nets)), None)
    if pair is None:
        guess = next((found for found, *both in likely_pairs(board) if set(both) == set(nets)), "")
        key, changes = rule_ops.add_pair(board, nets[0], nets[1], name or guess)
        copy.apply(changes)
        pair = copy.rules.pair(key)
        assert pair
    elif name:
        pair = replace(pair, name=name)
    values: dict[str, Any] = {k: _length(settings[k]) for k in ("gap", "width", "tolerance", "apart") if k in settings}
    layer = layer_in(settings.get("layer", "top"), board)
    if layer is None:
        raise OperationError(f"The board has no layer {settings['layer']}")
    if "impedance" in settings:
        try:
            values["impedance"] = float(re.sub(r"(?i)\s*(ω|ohms?)\s*$", "", settings["impedance"]))
        except ValueError as exc:
            raise OperationError("The impedance has to be a number such as 90") from exc
    pair = replace(pair, **values)
    where, _ = expected(board, layer)
    if "width" not in values and pair.impedance:
        least = board.rules.limits.trace_width
        exact = width_for(pair.impedance, pair.gap, where, least, max(5_000_000, 2 * least))
        if exact is None:
            raise OperationError(f"No usual width gives {pair.impedance:g} Ω with a gap of {pair.gap / 1e6:g} mm")
        pair = replace(pair, width=max(least, int(round(exact, -4))))
    changes = rule_ops.change_pair(copy, pair)
    text = f"Differential pair {pair.name}: {board.net_name(pair.positive)} and {board.net_name(pair.negative)}, "
    text += f"{pair.width / 1e6:g} mm wide with a gap of {pair.gap / 1e6:g} mm"
    ohms = differential(pair.width, pair.gap, where)
    return Edit(changes, {}, f"{text}, about {ohms:.0f} Ω on the {layer_text(layer, board)}")


def _accept(change: Change, board: Board, sheet: Schematic, _follow: bool) -> Edit:
    issue = change.issue
    if issue is None:
        raise OperationError(f"There is no reported problem {change.target}")
    text = f"Accept as it is: {issue.text}"
    if change.on_board:
        return Edit(rule_ops.accept(board, issue, change.reason), {}, text)
    return Edit({}, sheet_ops.add_exception(sheet, issue.key, issue.text, change.reason), text)


def _properties(change: Change, _board: Board, sheet: Schematic, _follow: bool) -> Edit:
    part, new = find_part(sheet, change.target), _settings(change)
    if not new:
        raise OperationError("The properties are missing")
    if any(len(k) > 60 or len(v) > 300 for k, v in new.items()):
        raise OperationError("The properties are too long")
    given = {k.casefold() for k in new}
    kept = [(k, v) for k, v in part.properties if k.casefold() not in given]
    changes = sheet_ops.set_properties(sheet, part.id, [*kept, *((k, v) for k, v in new.items() if v)])
    return Edit({}, changes, f"Set for {part.ref}: {', '.join(change.settings)}")


def _info(change: Change, board: Board, _sheet: Schematic, _follow: bool) -> Edit:
    new = _keys(_settings(change))
    known = ("title", "revision", "author")
    if extra := [k for k in new if k not in known]:
        raise _unknown(extra[0], known)
    if not new or any(len(v) > 200 for v in new.values()):
        raise OperationError("The new title, revision or author is missing or too long")
    return Edit({board.info.id: replace(board.info, **new)}, {}, f"Set for the project: {', '.join(change.settings)}")


# -- the drawing of the schematic ----------------------------------------------


def _redrawn(sheet: Schematic, changes: SheetChanges, text: str) -> Edit:
    if not changes:
        raise OperationError("It is like that already")
    same_connections(sheet, changes)
    return Edit({}, changes, text)


def _move_symbol(change: Change, _board: Board, sheet: Schematic, follow: bool) -> Edit:
    part = find_part(sheet, change.target)
    if change.x is None or change.y is None:
        raise OperationError("The new position is missing")
    at = sheet_ops.snap(_point(change.x, change.y))
    moved = sheet_ops.move(sheet, [part.id], at[0] - part.position[0], at[1] - part.position[1], follow)
    return _redrawn(sheet, moved, f"Move the symbol of {part.ref} to {at[0] / 1e6:g}, {at[1] / 1e6:g} mm on the sheet")


def _turn_symbol(change: Change, _board: Board, sheet: Schematic, follow: bool) -> Edit:
    part = find_part(sheet, change.target)
    if change.rotation is None or change.rotation % 90:
        raise OperationError("A symbol can be turned to 0, 90, 180 or 270 degrees")
    turn = int(change.rotation - part.rotation) % 360
    changes = sheet_ops.rotate(sheet, [part.id], turn, follow) if turn else {}
    return _redrawn(sheet, changes, f"Turn the symbol of {part.ref} to {change.rotation:g}°")


def _mirror_symbol(change: Change, _board: Board, sheet: Schematic, follow: bool) -> Edit:
    part = find_part(sheet, change.target)
    return _redrawn(sheet, sheet_ops.mirror(sheet, [part.id], follow), f"Mirror the symbol of {part.ref}")


def _move_to_sheet(change: Change, _board: Board, sheet: Schematic, _follow: bool) -> Edit:
    names = [n for n in re.split(r"[\s,;]+(?:and\s+)?", change.target.strip()) if n]
    if not names:
        raise OperationError("The parts are missing")
    parts = [find_part(sheet, name) for name in names]
    wanted = " ".join((change.value or "").split())
    if not wanted:
        raise OperationError("The name of the sheet is missing")
    made: SheetChanges = {}
    if there := sheet.pages.named(wanted):
        key, name = there.id, there.name
    else:
        key, made = sheet_ops.add_sheet(sheet, wanted)
        name = wanted
    trial = sheet_ops.preview(sheet, made)
    changes = made | sheet_ops.move_to_sheet(trial, [p.id for p in parts], key)
    refs = ", ".join(sorted((p.ref for p in parts), key=natural_key))
    return _redrawn(sheet, changes, f"Move {refs} to the {'new ' if made else ''}sheet {name}")


def _rename_sheet(change: Change, _board: Board, sheet: Schematic, _follow: bool) -> Edit:
    found = sheet.pages.named(change.target.strip())
    if found is None:
        raise OperationError(f"There is no sheet {change.target or '(missing)'}")
    changes = sheet_ops.rename_sheet(sheet, found.id, change.value or "")
    return Edit({}, changes, f"Rename the sheet {found.name} to {(change.value or '').strip()}")


Work = Callable[[Change, Board, Schematic, bool], Edit]
EDITS: dict[str, Work] = {
    "add_zone": _add_zone,
    "change_zone": _change_zone,
    "remove_zone": _remove_zone,
    "add_trace": _add_trace,
    "remove_traces": _remove_traces,
    "set_trace_width": _widen,
    "set_trace_layer": _trace_layer,
    "add_via": _add_via,
    "change_via": _change_via,
    "remove_vias": _remove_vias,
    "set_copper_net": _copper_net,
    "remove_selected": _remove_selected,
    "set_board_outline": _outline,
    "fit_board": _fit,
    "add_cutout": _cutout,
    "remove_cutouts": _remove_cutouts,
    "add_board_part": _board_part,
    "set_label": _label,
    "add_text": _add_text,
    "change_text": _change_text,
    "remove_text": _remove_text,
    "rename_part": _rename_part,
    "rename_net": _rename_net,
    "remove_net": _remove_net,
    "set_rules": _rules,
    "make_pair": _pair,
    "accept_problem": _accept,
    "set_properties": _properties,
    "set_project_info": _info,
    "move_symbol": _move_symbol,
    "rotate_symbol": _turn_symbol,
    "mirror_symbol": _mirror_symbol,
    "move_to_sheet": _move_to_sheet,
    "rename_sheet": _rename_sheet,
    "use_library_parts": _library_parts,
}
