"""Repairs for problems that the rule checks report.

Nothing here guesses what a circuit is for. Every repair is tried on a copy, the
check runs again, and only a repair that removes the problem without causing
another one is offered. What needs a decision by an engineer has no repair.
"""

from __future__ import annotations

import time
from collections import Counter
from collections.abc import Callable, Collection, Iterable, Iterator
from dataclasses import dataclass, field, replace
from difflib import get_close_matches

from . import ops, sheet_ops
from .autoroute import route_missing, via_sizes
from .checks import Issue, Severity
from .drc import trace_ends
from .drc_rules import RULES as BOARD_RULES
from .effects import Checked, Effect, check_board, check_sheet, compare_boards, compare_sheets
from .geometry import Point, bbox_of, dist, point_in_polygon, polygon_problem
from .library import builtin_library
from .model import (
    Board,
    Changes,
    Component,
    IntegrityError,
    Islands,
    LabelPlace,
    Outline,
    PadConnection,
    Trace,
    Via,
    Zone,
)
from .netlist import PinRef, build_netlist
from .ops import OperationError
from .placing import find_spot, neighbourhood, place_new_parts
from .schematic import Label, PinType, Schematic, Symbol
from .sheet_edits import GROUNDS, connect_pin, is_connected, mark_unused, supplies
from .sheet_ops import SheetChanges
from .sync import plan_board_update
from .units import mm

MARGIN = mm(5)
REROUTE = "Route a piece of "

Edit = tuple[Changes, SheetChanges]
Way = tuple[str, Callable[[], Edit]]


@dataclass(slots=True)
class Repair:
    text: str
    board: Changes = field(default_factory=dict)
    sheet: SheetChanges = field(default_factory=dict)
    effect: Effect = field(default_factory=Effect)
    issue: Issue | None = None  # None for missing connections, which are routed together


@dataclass(slots=True)
class Repairs:
    done: list[Repair]
    board: Board  # with everything done
    sheet: Schematic
    left: list[Issue]  # errors and warnings that need a person
    unfinished: bool = False  # time was up, so another run may do more


def repair(
    issue: Issue, board: Board, sheet: Schematic, seconds: float = 15.0, now: Checked | None = None
) -> Repair | None:
    """The best repair for one problem, or None."""
    stop = time.monotonic() + seconds
    if (issue.code in _SHEET and issue.code not in BOARD_RULES) or not _is_on_board(issue, board, sheet):
        return _best(issue, _sheet_ways(issue, sheet), board, sheet, None, stop)
    now = now or check_board(board)
    return _best(issue, _board_ways(issue, board, now, stop), board, sheet, now, stop)


def _is_on_board(issue: Issue, board: Board, sheet: Schematic) -> bool:
    if issue.code not in BOARD_RULES:
        return False
    return issue.code not in _SHEET or not any(k in sheet.objects for k in issue.objects)


def update_board(board: Board, sheet: Schematic) -> Changes:
    """Bring changes of the schematic to the board, with new parts next to what they connect to."""
    plan = plan_board_update(sheet, board, skip_problems=True)
    if not plan.changes:
        return {}
    return plan.changes | place_new_parts(_applied(board, plan.changes), plan.added)


def repair_all(
    board: Board,
    sheet: Schematic,
    seconds: float = 45.0,
    wanted: Callable[[], bool] = lambda: True,
    sides: Collection[str] = ("schematic", "pcb"),
    linked: bool = False,
) -> Repairs:
    """Repair whatever can be repaired. Errors and warnings only; hints are left alone.

    With ``linked``, repairs of the schematic also reach the board."""
    stop = time.monotonic() + seconds
    result = Repairs([], Board(dict(board.objects)), Schematic(dict(sheet.objects)), [])
    tried: set[str] = set()

    def going() -> bool:
        return wanted() and time.monotonic() < stop

    def take(found: Repair | None) -> None:
        if found:
            result.board.apply(found.board)
            result.sheet.apply(found.sheet)
            result.done.append(found)

    while going() and "schematic" in sides:
        waiting = [
            i for i in check_sheet(result.sheet, board).issues if i.key not in tried and i.severity is not Severity.INFO
        ]
        if not waiting:
            break
        tried.add(waiting[0].key)
        # Leaving a pin open can be right, but only the user can say so.
        if waiting[0].code not in ("pin-unconnected",):
            found = repair(waiting[0], result.board, result.sheet, 5)
            take(found)
            if found and linked and board.components:
                found.board = update_board(result.board, result.sheet)
                result.board.apply(found.board)

    tried.clear()
    while going() and "pcb" in sides:
        now = check_board(result.board)
        waiting = [i for i in now.result.issues if i.key not in tried and i.severity is not Severity.INFO]
        if not waiting:
            break
        # Parts first, copper next and missing connections last, because each can upset the ones after it.
        issue = min(waiting, key=lambda i: _ORDER.index(i.code) if i.code in _ORDER else len(_ORDER) // 2)
        if issue.code == "unrouted":
            tried |= {i.key for i in waiting if i.code == "unrouted"}
            take(_route_everything(result.board, now, stop - time.monotonic()))
        else:
            tried.add(issue.key)
            found = repair(issue, result.board, result.sheet, min(10.0, stop - time.monotonic()), now)
            take(found)
            if found:  # there may be a way now where there was none
                tried = {k for k in tried if not k.startswith("unrouted|")}
    problems = [*check_sheet(result.sheet, board).issues] if "schematic" in sides else []
    problems += check_board(result.board).result.issues if "pcb" in sides else []
    result.left = [i for i in problems if i.severity is not Severity.INFO]
    result.unfinished = bool(result.left) and time.monotonic() >= stop
    return result


def route_nets(board: Board, nets: Collection[str], seconds: float = 20.0) -> Repair:
    """Route what is missing on some nets. Raises :class:`OperationError` when nothing could be done."""
    found = route_missing(board, nets, seconds)
    names = ", ".join(sorted(board.net_name(n) for n in nets))
    if not found.done:
        if not found.failed:
            raise OperationError(f"{names} is already routed completely")
        raise OperationError(f"No way was found for {names}. Move parts or other traces to make room")
    return Repair(_routed_text(board, found.changes, found.done), found.changes)


def _route_everything(board: Board, now: Checked, seconds: float) -> Repair | None:
    found = route_missing(board, None, max(1.0, seconds))
    if not found.done:
        return None
    after = _applied(board, found.changes)
    effect = compare_boards(now, check_board(after))
    if effect.count(Severity.ERROR):  # then one by one, so that only the bad ones are left out
        result = Repair("")
        for net in sorted({r.net for r in now.conn.rats}):
            trial = _applied(board, result.board)
            one = route_missing(trial, {net}, max(1.0, seconds / 4))
            step = compare_boards(now, check_board(_applied(trial, one.changes)))
            if one.done and not step.count(Severity.ERROR):
                result.board |= one.changes
                result.effect = step
        result.text = _routed_text(board, result.board, result.effect.missing[0] - result.effect.missing[1])
        return result if result.board else None
    return Repair(_routed_text(board, found.changes, found.done), found.changes, effect=effect)


def _routed_text(board: Board, changes: Changes, count: int) -> str:
    traces = [o for o in changes.values() if isinstance(o, Trace)]
    vias = sum(isinstance(o, Via) for o in changes.values())
    names = sorted({board.net_name(t.net) for t in traces})
    shown = ", ".join(names[:6]) + (f" and {len(names) - 6} more" if len(names) > 6 else "")
    what = "1 missing connection" if count == 1 else f"{count} missing connections"
    return f"Route {what} on {shown}" + (f", with {vias} via{'s' if vias > 1 else ''}" if vias else "")


# -- trying --------------------------------------------------------------------


def _applied(board: Board, changes: Changes) -> Board:
    copy = Board(dict(board.objects))
    copy.apply(changes)
    return copy


def _best(
    issue: Issue, ways: Iterable[Way], board: Board, sheet: Schematic, now: Checked | None, stop: float
) -> Repair | None:
    """The first way without side effects, or else the one with the fewest new warnings."""
    good: list[tuple[int, int, Repair]] = []
    for number, (text, make) in enumerate(ways):
        if time.monotonic() > stop:
            break
        try:
            on_board, on_sheet = make()
            if not on_board and not on_sheet:
                continue
            if now is not None:
                effect = compare_boards(now, check_board(_applied(board, on_board)))
            else:
                after = Schematic(dict(sheet.objects))
                after.apply(on_sheet)
                effect = compare_sheets(sheet, after, board)
        except (OperationError, IntegrityError):
            continue
        if not any(i.key == issue.key or _same_net(i, issue) for i in effect.solved) or effect.count(Severity.ERROR):
            continue
        found = Repair(_wording(text, board, on_board), on_board, on_sheet, effect, issue)
        warnings = effect.count(Severity.WARNING)
        if not warnings:
            return found
        good.append((warnings, number, found))
    if not good or (issue.severity is not Severity.ERROR):
        return None
    return min(good, key=lambda g: g[:2])[2]


def _wording(text: str, board: Board, changes: Changes) -> str:
    if not text:
        return _routed_text(board, changes, 1)
    if text.startswith(REROUTE) and not any(
        isinstance(o, Trace) and k not in board.objects for k, o in changes.items()
    ):
        return f"Remove copper of {text.removeprefix(REROUTE).removesuffix(' another way')} that is in the way"
    return text


def _same_net(a: Issue, b: Issue) -> bool:
    return a.code == b.code == "unrouted" and a.key.split("|")[1] == b.key.split("|")[1]


# -- the board -----------------------------------------------------------------

_ORDER = (
    "outline-missing",
    "outline-invalid",
    "duplicate-reference",
    "outside-board",
    "courtyard-overlap",
    "body-overlap",
    "zone-net",
    "trace-width",
    "via-diameter",
    "drill",
    "annular-ring",
    "short",
    "clearance",
    "hole-clearance",
    "hole-spacing",
    "edge-clearance",
    "pad-without-net",
    "unrouted",
    "zone-spokes",
    "zone-island",
    "zone-empty",
    "trace-end",
    "silk-overlap",
    "silk-over-pad",
)


def _board_ways(issue: Issue, board: Board, now: Checked, stop: float) -> Iterator[Way]:
    things = [board.objects[k] for k in issue.objects if k in board.objects]
    parts = [o for o in things if isinstance(o, Component)]
    copper: list[Trace | Via] = [o for o in things if isinstance(o, (Trace, Via))]
    zones = [o for o in things if isinstance(o, Zone)]
    match issue.code:
        case "unrouted":
            net = issue.key.split("|")[1]
            yield "", lambda: (route_missing(board, {net}, _left(stop)).changes, {})
        case "trace-width":
            yield from _wider(board, now, copper, stop)
        case "via-diameter" | "drill" | "annular-ring" if copper:
            yield from _bigger_vias(board, now, copper, stop)
        case "short" | "clearance" | "hole-clearance" | "hole-spacing" | "edge-clearance":
            yield from _rerouted(board, now, copper, stop)
            yield from _moved(board, now, parts, stop)
        case "outside-board":
            yield from _rerouted(board, now, copper, stop)
            yield from _moved(board, now, parts, stop)
        case "courtyard-overlap" | "body-overlap" | "body-pins":
            yield from _moved(board, now, parts, stop)
        case "trace-end":
            yield (
                "Remove a piece of trace that leads nowhere",
                lambda: (_pruned(board, now, dict.fromkeys(issue.objects), ()), {}),
            )
        case "pad-without-net":
            yield from _pads(board, issue, parts, copper)
        case "zone-net":
            yield from _zone_nets(board, zones)
        case "zone-spokes":
            for zone in zones:
                name = board.net_name(zone.net)
                yield (
                    f"Use two spokes that fit on the {name} zone",
                    lambda: (
                        {zone.id: replace(zone, spoke_width=max(zone.min_width, mm(0.25)))},
                        {},
                    ),
                )
                yield (
                    f"Join pads to the {name} zone without spokes",
                    lambda: (
                        {zone.id: replace(zone, connection=PadConnection.SOLID)},
                        {},
                    ),
                )
        case "zone-island":
            yield (
                "Leave out parts of the zone that reach nothing",
                lambda: (
                    {z.id: replace(z, islands=Islands.REMOVE) for z in zones},
                    {},
                ),
            )
        case "zone-empty":
            yield "Remove a zone that has no copper", lambda: ({z.id: None for z in zones}, {})
        case "outline-missing" | "outline-invalid":
            yield from _outline(board)
        case "duplicate-reference":
            yield from _renumbered(board, parts)
        case "silk-over-pad" | "silk-overlap" | "silk-edge":
            yield from _labels(parts)
            if issue.code == "silk-overlap":
                yield from _moved(board, now, parts, stop)


def _left(stop: float) -> float:
    return max(0.5, stop - time.monotonic())


def _names_of(board: Board, objects: Iterable[Trace | Via]) -> str:
    return ", ".join(sorted({board.net_name(o.net) for o in objects}))


def _rerouted(board: Board, now: Checked, copper: list[Trace | Via], stop: float) -> Iterator[Way]:
    """Take out the copper that is in the way and find another path for its net."""
    by_net = Counter(o.net for o in copper if o.net)
    for net in sorted(by_net, key=lambda n: (now.conn.nets[n].pads, n)):
        own = [o for o in copper if o.net == net]
        yield (
            f"{REROUTE}{board.net_name(net)} another way",
            lambda: (
                _replaced(board, now, own, {net}, stop),
                {},
            ),
        )
    if len(by_net) == 1:
        [net] = by_net
        if now.conn.nets[net].pads <= 12:
            every = [o for o in board.objects.values() if isinstance(o, (Trace, Via)) and o.net == net]
            yield f"Route {board.net_name(net)} again", lambda: (_replaced(board, now, every, {net}, stop), {})
    if loose := [o for o in copper if o.net is None]:
        yield "Remove copper that belongs to no net", lambda: (dict.fromkeys(o.id for o in loose), {})


def _replaced(
    board: Board,
    now: Checked,
    gone: Iterable[Trace | Via],
    nets: Collection[str],
    stop: float,
    also: Changes | None = None,
) -> Changes:
    changes = _pruned(board, now, {**(also or {}), **{o.id: None for o in gone}}, nets)
    found = route_missing(_applied(board, changes), nets, _left(stop))
    return changes | found.changes


def _pruned(board: Board, now: Checked, changes: Changes, nets: Collection[str]) -> Changes:
    """``changes``, and without the pieces of trace that would lead nowhere because of them."""
    known = trace_ends(board, now.conn)
    for _ in range(60):
        after = _applied(board, changes)
        extra = trace_ends(after) - known
        if nets:
            extra = {k for k in extra if getattr(after.objects[k], "net", None) in nets}
        if not extra:
            break
        changes = changes | dict.fromkeys(extra)
    return changes


def _wider(board: Board, now: Checked, copper: list[Trace | Via], stop: float) -> Iterator[Way]:
    traces = [o for o in copper if isinstance(o, Trace)]
    for net in {t.net for t in traces}:
        need = board.net_limits(net).trace_width or 0
        name = board.net_name(net)
        thin = [t for t in board.traces if t.net == net and t.width < need]
        text = f"Make the traces of {name} {need / 1e6:g} mm wide"
        yield text, lambda: ({t.id: replace(t, width=need) for t in thin}, {})
        own = [t for t in traces if t.net == net]
        yield f"Widen a trace of {name}", lambda: ({t.id: replace(t, width=need) for t in own}, {})
        if net:
            yield (
                f"Route {name} again with wider traces",
                lambda: (
                    _replaced(board, now, own, {net}, stop),
                    {},
                ),
            )


def _bigger_vias(board: Board, now: Checked, copper: list[Trace | Via], stop: float) -> Iterator[Way]:
    for via in (o for o in copper if isinstance(o, Via)):
        name = board.net_name(via.net)
        for diameter, drill in reversed(via_sizes(board, via.net)):
            size = f"{diameter / 1e6:g} mm with a {drill / 1e6:g} mm hole"
            yield (
                f"Make a via of {name} {size}",
                lambda: (
                    {via.id: replace(via, diameter=diameter, drill=drill)},
                    {},
                ),
            )
        if via.net:
            net = via.net
            yield f"{REROUTE}{name} another way", lambda: (_replaced(board, now, [via], {net}, stop), {})


def _moved(board: Board, now: Checked, parts: list[Component], stop: float) -> Iterator[Way]:
    """Move one part to the closest free place, small parts before large ones."""
    for part in sorted(parts, key=lambda c: (len(c.footprint.pads), c.ref))[:3]:
        near = _touching(board, now, part)
        at = part.position
        if board.outline and not point_in_polygon(at, board.outline.points):
            x0, y0, x1, y1 = bbox_of(board.outline.points)
            # Back to what it connects to, or else to the closest edge.
            at = neighbourhood(board, part) or (min(max(at[0], x0), x1), min(max(at[1], y0), y1))
        for turn in (0, 90):
            turned = replace(part, rotation=(part.rotation + turn) % 360)

            def make(
                turned: Component = turned, part: Component = part, near: list[Trace | Via] = near, at: Point = at
            ) -> Edit:
                spot = find_spot(board, turned, at, [o.id for o in near])
                if spot is None or (spot == part.position and turned == part):
                    return {}, {}
                nets = {o.net for o in near if o.net}
                there = replace(turned, position=spot)
                return _replaced(board, now, near, nets, stop, {part.id: there}), {}

            what = f"Move {part.ref} to a free place" + (" and turn it" if turn else "")
            yield what + (" and route it again" if near else ""), make


def _touching(board: Board, now: Checked, part: Component) -> list[Trace | Via]:
    found: dict[str, Trace | Via] = {}
    items = now.conn.items
    for i, j, gap in now.conn.near:
        if gap > 0:
            continue
        for a, b in ((items[i], items[j]), (items[j], items[i])):
            other = board.objects[b.owner]
            if a.owner == part.id and isinstance(other, (Trace, Via)):
                found[other.id] = other
    return list(found.values())


def _pads(board: Board, issue: Issue, parts: list[Component], copper: list[Trace | Via]) -> Iterator[Way]:
    nets = {o.net for o in copper if o.net} | {n for c in parts for _, n in c.pad_nets}
    touching = {o.net for o in copper if o.net}
    for net in sorted(touching or (nets if len(nets) == 1 else set())):
        free = [
            (p.component_id, p.number)
            for c in parts
            if c.symbol is None  # what a symbol connects is decided in the schematic
            for p in board.pads(c)
            if p.net is None and p.number and f"{p.label}" in issue.text
        ]
        if free:
            yield (
                f"Assign the pads to {board.net_name(net)}",
                lambda: (
                    ops.assign_pads(board, free, net),
                    {},
                ),
            )


def _zone_nets(board: Board, zones: list[Zone]) -> Iterator[Way]:
    ground = next((n for name in GROUNDS if (n := board.net_by_name(name))), None)
    if ground:
        yield f"Join the zone to {ground.name}", lambda: ({z.id: replace(z, net=ground.id) for z in zones}, {})


def _outline(board: Board) -> Iterator[Way]:
    old = board.outline
    if old and polygon_problem(old.points):
        x0, y0, x1, y1 = bbox_of(old.points)
        text = "Replace the board outline with a rectangle of the same size"
    else:
        ids = [o.id for o in board.objects.values() if isinstance(o, (Component, Trace, Via))]
        box = board.bbox(ids) if ids else None
        if box is None:
            return
        grid = mm(0.5)
        x0, y0 = ((v - MARGIN) // grid * grid for v in box[:2])
        x1, y1 = (-(-(v + MARGIN) // grid) * grid for v in box[2:])
        text = "Draw a rectangular board outline around everything"
    outline = Outline(((x0, y0), (x1, y0), (x1, y1), (x0, y1)))
    yield text, lambda: ({outline.id: outline}, {})


def _renumbered(board: Board, parts: list[Component]) -> Iterator[Way]:
    taken = {c.ref for c in board.components}
    for part in parts[1:]:
        if part.symbol is None:
            ref = ops.next_reference(part.ref.rstrip("0123456789?") or "X", taken)
            yield f"Call the second {part.ref} {ref}", lambda: (ops.set_reference(board, part.id, ref), {})


def _labels(parts: list[Component]) -> Iterator[Way]:
    for part in parts:
        for place in LabelPlace:
            if place not in (part.label, LabelPlace.HIDDEN):
                text = f"Print the name of {part.ref} {_PLACES[place]}"
                yield text, lambda: ({part.id: replace(part, label=place)}, {})


_PLACES = {
    LabelPlace.ABOVE: "above it",
    LabelPlace.BELOW: "below it",
    LabelPlace.LEFT: "to its left",
    LabelPlace.RIGHT: "to its right",
    LabelPlace.CENTER: "on its middle",
}


# -- the schematic -------------------------------------------------------------

_SHEET = {
    "input-unconnected",
    "pin-unconnected",
    "power-missing",
    "duplicate-reference",
    "not-annotated",
    "footprint-missing",
    "footprint-unknown",
    "pin-map-invalid",
    "name-conflict",
    "name-case",
    "label-single",
    "wire-loose",
    "mark-floating",
    "no-connect-used",
}


def _sheet_ways(issue: Issue, sheet: Schematic) -> Iterator[Way]:
    netlist = build_netlist(sheet)
    things = [sheet.objects[k] for k in issue.objects if k in sheet.objects]
    parts = [o for o in things if isinstance(o, Symbol) and not o.symbol.power]
    pins = [PinRef(p, pin) for p in parts for pin in p.symbol.pins]
    here = [p for p in pins if p.position == issue.location]
    match issue.code:
        case "input-unconnected" | "power-missing":
            for pin in here:
                if pin.pin.type is PinType.POWER_IN and (name := _supply_for(pin, sheet)):
                    if issue.code == "input-unconnected":
                        text = f"Connect {pin.label} ({pin.pin.name}) to {name}"
                        yield text, lambda: ({}, connect_pin(sheet, pin.label, str(name)))
                    elif not any(n.name.casefold() == name.casefold() for n in netlist.nets):
                        yield f"Name the net of {pin.label} {name}", lambda: ({}, _name_net(sheet, pin, name))
        case "pin-unconnected":
            for pin in here:
                if pin.pin.type in (PinType.OUTPUT, PinType.OPEN_COLLECTOR, PinType.TRI_STATE, PinType.POWER_OUT):
                    text = f"Mark {pin.label} as unused"
                    yield text, lambda: ({}, mark_unused(sheet, pin.label))
        case "duplicate-reference":
            taken = {s.ref for s in sheet.parts}
            for part in parts[1:]:
                ref = ops.next_reference(part.ref.rstrip("0123456789?") or part.symbol.prefix, taken)
                yield (
                    f"Call the second {part.ref} {ref}",
                    lambda: (
                        {},
                        sheet_ops.set_reference(sheet, part.id, ref),
                    ),
                )
        case "not-annotated":
            yield "Number the parts that have no number", lambda: ({}, sheet_ops.annotate(sheet))
        case "footprint-missing" | "footprint-unknown" | "pin-map-invalid":
            for part in parts:
                if part.pin_map:
                    yield f"Reset the pin assignment of {part.ref}", lambda: ({}, {part.id: replace(part, pin_map=())})
                for name in part.symbol.footprints[:1]:
                    if name in builtin_library():
                        yield (
                            f"Give {part.ref} the footprint {name}",
                            lambda: (
                                {},
                                {part.id: replace(part, footprint=name, pin_map=())},
                            ),
                        )
        case "name-conflict" | "name-case":
            labels = [o for o in things if isinstance(o, Label)]
            net = netlist.by_object.get(labels[0].id) if labels else None
            if net:
                name = net.name
                if issue.code == "name-case" and not net.power:
                    name = Counter(x.text for x in net.labels).most_common(1)[0][0] or net.name
                yield (
                    f"Use the name {name} everywhere on its net",
                    lambda: (
                        {},
                        {x.id: replace(x, text=str(name)) for x in net.labels if x.text != name},
                    ),
                )
        case "label-single":
            for label in (o for o in things if isinstance(o, Label)):
                names = {n.name for n in netlist.nets if n.named and n.name != label.text}
                for name in get_close_matches(label.text, names, 1, 0.75):
                    text = f"Correct the label {label.text} to {name}"
                    yield text, lambda: ({}, {label.id: replace(label, text=name)})
        case "wire-loose":
            yield from _loose_wire(issue, sheet)
        case "mark-floating" | "no-connect-used":
            gone = [k for k in issue.objects if k in sheet.objects and not isinstance(sheet.objects[k], Symbol)]
            what = "mark that touches nothing" if issue.code == "mark-floating" else "no-connect mark from a pin in use"
            yield f"Remove a {what}", lambda: ({}, dict.fromkeys(gone))


def _supply_for(pin: PinRef, sheet: Schematic) -> str | None:
    """The supply a pin plainly belongs to, going by its name and what the sheet uses."""
    netlist = build_netlist(sheet)
    name = pin.pin.name.upper()
    used = {s.value for net in netlist.nets for s in net.power}
    if name in GROUNDS:
        return next((g for g in (name, *GROUNDS) if g in used), "GND")
    if same := next((n for n in used if n.upper() == name), None):
        return same
    if any(p.type is PinType.POWER_OUT for p in pin.symbol.symbol.pins):
        return None  # the input of a regulator is not what it supplies
    names = supplies(netlist)
    return names[0] if len(names) == 1 else None


def _name_net(sheet: Schematic, pin: PinRef, name: str | None) -> SheetChanges:
    from .symbols import symbol_library

    symbol = next((s for s in symbol_library().values() if s.power and s.value == name), None)
    if symbol is None:
        raise OperationError(f"There is no power symbol {name}")
    _, changes = sheet_ops.add_symbol(sheet, symbol, pin.position)
    return changes


def _loose_wire(issue: Issue, sheet: Schematic) -> Iterator[Way]:
    end = issue.location
    if end is None:
        return
    netlist = build_netlist(sheet)
    own = netlist.by_object.get(issue.objects[0])
    free = [
        PinRef(s, p)
        for s in sheet.parts
        for p in s.symbol.pins
        if not is_connected(n := netlist.by_pin.get((s.id, p.number))) and n is not own
    ]
    for pin in sorted(free, key=lambda p: dist(p.position, end))[:1]:
        if dist(pin.position, end) <= mm(7.62):  # it plainly was meant to reach it
            corner = (pin.position[0], end[1])
            path = (end, corner, pin.position)
            yield f"Extend a wire to {pin.label}", lambda: ({}, sheet_ops.add_wires(path))
    yield "Remove a wire that leads nowhere", lambda: ({}, _without_tail(sheet, issue.objects[0]))


def _without_tail(sheet: Schematic, key: str) -> SheetChanges:
    before = build_netlist(sheet)
    after = Schematic({k: o for k, o in sheet.objects.items() if k != key})
    if before.partition() != build_netlist(after).partition():
        raise OperationError("The wire also joins other things")
    return {key: None}


__all__ = ["Repair", "Repairs", "repair", "repair_all", "route_nets", "update_board"]
