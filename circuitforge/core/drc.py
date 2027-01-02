"""Design rules check for the board.

The check is deterministic: the same board gives the same result, and it uses
the exact outlines of pads, traces, vias and holes. It never changes anything.

Limits come from :class:`DesignRules`. For a pair of nets the larger of the two
clearances applies.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field, replace

from . import mechanics
from .checks import CheckResult, Issue, judge
from .connectivity import Connectivity, CopperItem, analyse
from .drc_rules import RULES
from .edge import Rim, problem_of
from .geometry import (
    Point,
    Shape,
    bbox_of,
    between,
    convex_overlap,
    edges,
    near_pairs,
    point_in_polygon,
)
from .lengths import group_status
from .model import SIDES, Board, Component, Cutout, Layer, Pad, PadKind, Trace, Via, short_text
from .pacing import breathe
from .pairs import IMPEDANCE_TOLERANCE, pair_status
from .routing import TOLERANCE


@dataclass(slots=True)
class _Findings:
    """Collects violations. Repeats of one key are merged, and the worst one is described."""

    found: dict[str, Issue] = field(default_factory=dict)

    def add(
        self,
        rule: str,
        text: str,
        objects: Iterable[str],
        at: Point | None,
        *key: str,
        measured: float | None = None,
        required: int | None = None,
        found: str = "",
        needed: str = "",
    ) -> None:
        ids = tuple(dict.fromkeys(objects))
        name = "|".join((rule, *(key or sorted(ids))))
        value = None if measured is None else int(measured)
        issue = Issue(RULES[rule].severity, rule, text, ids, at, name, value, required, found, needed)
        old = self.found.get(name)
        if old is not None:
            if old.measured is not None and value is not None and value < old.measured:
                old, issue = issue, old
            # The better one only contributes its objects.
            issue = replace(old, objects=tuple(dict.fromkeys((*old.objects, *issue.objects))))
        self.found[name] = issue


def run_drc(board: Board, conn: Connectivity | None = None) -> CheckResult:
    """Check everything. ``conn`` must have been made with :func:`reach_for` if it is given."""
    conn = conn or analyse(board, reach_for(board))
    out = _Findings()
    for check in (_shorts, _clearance, _connections, _lengths, _pairs, _zones, _parts, _bodies):
        check(board, conn, out)
    _sizes(board, out)
    holes = list(_holes(board))
    _hole_rules(board, conn, holes, out)
    _outline(board, conn, holes, out)
    _silkscreen(board, holes, out)
    rules = board.rules
    return judge(out.found.values(), RULES, rules.severities, rules.accepted)


def body_issues(board: Board) -> list[Issue]:
    """Only what is wrong with the room that parts take, and what the user has not accepted."""
    out = _Findings()
    _bodies(board, None, out)
    found = [i for i in out.found.values() if i.code != "body-edge"]  # usual for connectors
    return judge(found, RULES, board.rules.severities, board.rules.accepted).issues


def reach_for(board: Board) -> int:
    """Largest clearance that can apply on this board."""
    own = [board.net_limits(net.id).clearance or 0 for net in board.nets]
    return max([_board_clearance(board), *own])


def _board_clearance(board: Board) -> int:
    return board.rules.limits.clearance


# -- copper --------------------------------------------------------------------


def _item_key(item: CopperItem) -> str:
    return item.owner if item.pad is None else f"{item.owner}.{item.pad}"


def _name(board: Board, item: CopperItem) -> str:
    net = f" ({board.net_name(item.net)})" if item.net else ""
    return (item.label if item.pad is not None else f"a {item.label}") + net


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def _shorts(board: Board, conn: Connectivity, out: _Findings) -> None:
    for short in conn.shorts:
        names = " and ".join(board.net_name(n) for n in short.nets)
        where = f" at {', '.join(short.labels[:4])}" if short.labels else ""
        out.add(
            "short",
            f"Short circuit between {names}{where}",
            short.owners,
            short.location,
            *sorted(short.owners),
            *sorted(short.nets),
            found="touching",
            needed="separate",
        )
    for loose in conn.unassigned:
        pads = ", ".join(loose.labels[:6]) + (" …" if len(loose.labels) > 6 else "")
        if loose.nets:
            text = f"Copper on {board.net_name(loose.nets[0])} reaches a pad that has no net ({pads})"
        else:
            text = f"Pads {pads} are joined by copper but have no net"
        out.add("pad-without-net", text, loose.owners, loose.location, found="no net", needed="a net")


def _clearance(board: Board, conn: Connectivity, out: _Findings) -> None:
    default = _board_clearance(board)
    wanted = {net.id: board.net_limits(net.id).clearance or 0 for net in board.nets}
    partners = {frozenset(p.nets) for p in board.rules.pairs}
    for i, j, gap in conn.near:
        breathe()
        if gap <= 0 or conn.identity[i] == conn.identity[j]:
            continue
        need = max(wanted.get(conn.identity[i], default), wanted.get(conn.identity[j], default))
        if need > default and frozenset((conn.identity[i], conn.identity[j])) in partners:
            need = default  # they are close on purpose
        if gap >= need - TOLERANCE:
            continue
        a, b = conn.items[i], conn.items[j]
        if a.owner == b.owner and a.pad is not None:
            if a.label == b.label:
                continue  # pads with one number are one terminal
            text = f"{a.label} and {b.label} are too close. The footprint itself is this narrow"
            key: tuple[str, ...] = (a.owner, "own pads")
        else:
            text = _sentence(f"{_name(board, a)} and {_name(board, b)} are too close")
            key = tuple(sorted((_item_key(a), _item_key(b))))
        out.add("clearance", text, (a.owner, b.owner), between(a.shape, b.shape), *key, measured=gap, required=need)


def _connections(board: Board, conn: Connectivity, out: _Findings) -> None:
    for rat in conn.rats:
        breathe()
        ends = " to ".join(_end_name(board, owner, at) for owner, at in ((rat.a_owner, rat.a), (rat.b_owner, rat.b)))
        # Two parts can miss several connections on one net, so the ends are part of the key.
        out.add(
            "unrouted",
            f"{board.net_name(rat.net)}: not routed from {ends}",
            (rat.a_owner, rat.b_owner),
            ((rat.a[0] + rat.b[0]) // 2, (rat.a[1] + rat.b[1]) // 2),
            rat.net,
            *sorted((_end_key(board, rat.a_owner, rat.a), _end_key(board, rat.b_owner, rat.b))),
            found="open",
            needed="joined",
        )
    first_pads: dict[str | None, Pad] = {}
    for pad in board.all_pads():
        first_pads.setdefault(pad.net, pad)
    for net in board.nets:
        if conn.nets[net.id].pads == 1:
            pad = first_pads[net.id]
            out.add(
                "single-pad-net",
                f"{net.name} has only one pad, {pad.label}",
                (pad.component_id,),
                pad.center,
                net.id,
                found="1 pad",
                needed="2 pads",
            )
    for comp in board.components:
        free = [p for p in board.pads(comp) if p.net is None and p.kind is not PadKind.HOLE and p.number]
        if free:
            names = ", ".join(dict.fromkeys(p.number for p in free[:8])) + (" …" if len(free) > 8 else "")
            text = f"{comp.ref} has {'a pad' if len(free) == 1 else 'pads'} without a net: {names}"
            out.add("pad-open", text, (comp.id,), free[0].center, found="no net", needed="a net or nothing")

    touching: dict[int, list[int]] = defaultdict(list)
    for i, j, gap in conn.near:
        if gap <= 0:
            touching[i].append(j)
            touching[j].append(i)
    poured: dict[int, list[int]] = defaultdict(list)
    for i, k in conn.covered:
        poured[i].append(k)
    for i, item in enumerate(conn.items):
        breathe()
        trace = board.objects[item.owner]
        if not isinstance(trace, Trace):
            continue
        for end, point in (("start", trace.start), ("end", trace.end)):
            tip = Shape((point,), trace.width // 2)
            if any(conn.areas[k].piece.touches(tip) for k in poured[i]):
                continue
            if not any(conn.items[j].shape.touches(tip) for j in touching[i]):
                text = f"A trace on {board.net_name(trace.net)} ends without reaching anything"
                out.add("trace-end", text, (trace.id,), point, trace.id, end, found="open", needed="joined")


def trace_ends(board: Board, conn: Connectivity | None = None) -> set[str]:
    """Ids of the traces that have an end in the open."""
    out = _Findings()
    _connections(board, conn or analyse(board), out)
    return {i.objects[0] for i in out.found.values() if i.code == "trace-end"}


def _end_name(board: Board, owner: str, at: Point) -> str:
    obj = board.objects.get(owner)
    if isinstance(obj, Component):
        return next((p.label for p in board.pads(obj) if p.center == at), obj.ref)
    return "a via" if isinstance(obj, Via) else "a trace end"


def _end_key(board: Board, owner: str, at: Point) -> str:
    obj = board.objects.get(owner)
    if isinstance(obj, Component):
        return next((f"{owner}.{p.index}" for p in board.pads(obj) if p.center == at), owner)
    return owner


def _lengths(board: Board, conn: Connectivity, out: _Findings) -> None:
    for group in board.rules.length_groups:
        status = group_status(board, group, conn)
        for row in status.rows:
            if row.route is None or row.fits:
                continue
            shorter = row.difference < 0
            than = "the length set for" if group.target else "the longest trace of"
            trace = board.objects[row.route.traces[len(row.route.traces) // 2]] if row.route.traces else None
            at = (
                ((trace.start[0] + trace.end[0]) // 2, (trace.start[1] + trace.end[1]) // 2)
                if isinstance(trace, Trace)
                else row.route.ends[0]
            )
            out.add(
                "length-mismatch",
                f"{row.net.name} is {'shorter' if shorter else 'longer'} than {than} the group {group.name}",
                row.route.traces or row.route.pads,
                at,
                row.net.id,
                measured=round(row.route.length),
                required=round(status.target) - group.tolerance if shorter else round(status.target) + group.tolerance,
            )


def _pairs(board: Board, conn: Connectivity, out: _Findings) -> None:
    for pair in board.rules.pairs:
        status = pair_status(board, pair, conn)
        a, b = status.routes
        if not a or not b:
            continue
        traces = (*a.traces, *b.traces)
        run = status.main
        at = run.at if run else a.ends[0]
        if not status.equal:
            longer, shorter = (pair.positive, pair.negative) if a.length > b.length else (pair.negative, pair.positive)
            out.add(
                "pair-skew",
                f"{board.net_name(longer)} is longer than {board.net_name(shorter)}, its partner in {pair.name}",
                traces,
                at,
                pair.id,
                measured=abs(a.length - b.length),
                required=pair.tolerance,
            )
        if status.apart > pair.apart:
            text = f"The traces of {pair.name} are apart for a part of their way"
            out.add("pair-apart", text, traces, at, pair.id, measured=status.apart, required=pair.apart)
        for run in status.runs if pair.impedance else ():
            name = board.layer_name(run.layer)
            key = (pair.id, run.layer.value)
            wanted = f"{pair.impedance:g} Ω"
            if run.impedance is None or run.bare > 0.1:
                share = "no plane" if run.impedance is None else f"no plane under {run.bare:.0%}"
                text = f"{pair.name} has no continuous copper plane under it on {name.lower()}"
                out.add("pair-impedance", text, traces, run.at, *key, found=share, needed="a plane")
            elif abs(status.off(run)) > IMPEDANCE_TOLERANCE:
                text = (
                    f"The impedance of {pair.name} on {name.lower()} is too {'high' if status.off(run) > 0 else 'low'}"
                )
                out.add("pair-impedance", text, traces, run.at, *key, found=f"{run.impedance:.0f} Ω", needed=wanted)


def _zones(board: Board, conn: Connectivity, out: _Findings) -> None:
    for zone in board.zones:
        fill = conn.fills[zone.id]
        name = f"The zone on {board.net_name(zone.net)}" if zone.net else "A zone"
        x0, y0, x1, y1 = bbox_of(zone.points)
        middle = ((x0 + x1) // 2, (y0 + y1) // 2)
        if zone.net is None:
            out.add("zone-net", "A copper zone has no net", (zone.id,), middle, found="no net", needed="a net")
        if not fill.pieces:
            out.add("zone-empty", f"{name} has no copper", (zone.id,), middle, found="empty", needed="copper")
        if zone.net is not None:
            for n, piece in enumerate(fill.islands):
                text = f"{name} has a part that reaches nothing"
                at = piece.outer[0]
                out.add("zone-island", text, (zone.id,), at, zone.id, str(n), found="isolated", needed="joined")
        for owner, label, at, count in fill.starved:
            text = f"{label} is joined to its zone by a single spoke"
            key = (zone.id, owner, label)
            out.add("zone-spokes", text, (zone.id, owner), at, *key, found=f"{count} spoke", needed="2 spokes")


# -- parts ---------------------------------------------------------------------


def _parts(board: Board, _conn: Connectivity, out: _Findings) -> None:
    refs: dict[str, list[Component]] = defaultdict(list)
    for comp in board.components:
        refs[comp.ref.casefold()].append(comp)
    for group in refs.values():
        if len(group) > 1:
            out.add(
                "duplicate-reference",
                f"{len(group)} components are called {group[0].ref}",
                (c.id for c in group),
                group[1].position,
                found=f"{len(group)} parts",
                needed="1 part",
            )
    comps = board.components
    yards = [c.courtyard() for c in comps]
    for i, j in near_pairs([bbox_of(y) for y in yards]):
        a, b = comps[i], comps[j]
        if a.side is b.side and (depth := convex_overlap(yards[i], yards[j])) >= TOLERANCE:
            p, q = bbox_of(yards[i]), bbox_of(yards[j])
            at = ((max(p[0], q[0]) + min(p[2], q[2])) // 2, (max(p[1], q[1]) + min(p[3], q[3])) // 2)
            text = f"{a.ref} and {b.ref} overlap"
            out.add("courtyard-overlap", text, (a.id, b.id), at, measured=-depth, required=0)


def _bodies(board: Board, _conn: Connectivity | None, out: _Findings) -> None:
    found = mechanics.bodies(board)
    for a, b, depth in mechanics.collisions(found):
        p, q = bbox_of(a.corners), bbox_of(b.corners)
        at = ((max(p[0], q[0]) + min(p[2], q[2])) // 2, (max(p[1], q[1]) + min(p[3], q[3])) // 2)
        text = f"{a.comp.ref} and {b.comp.ref} occupy the same space"
        out.add("body-overlap", text, (a.comp.id, b.comp.id), at, measured=-round(depth), required=0)
    for comp, label, at, other in mechanics.pin_conflicts(board, found):
        text = f"The lead of {label} comes out under {other.comp.ref}"
        out.add("body-pins", text, (comp.id, other.comp.id), at, found="lead", needed="free space")
    for b in mechanics.overhang(board, found):
        text = f"{b.comp.ref} reaches past the board edge"
        out.add("body-edge", text, (b.comp.id,), b.comp.position, found="outside", needed="inside")
    for b, limit in mechanics.too_tall(board, found):
        text = f"{b.comp.ref} is too tall for its side of the board"
        out.add("body-height", text, (b.comp.id,), b.comp.position, measured=round(b.top * 1e6), required=limit)


def _sizes(board: Board, out: _Findings) -> None:
    limits = board.rules.limits
    for obj in board.objects.values():
        breathe()
        if isinstance(obj, Trace):
            need = board.net_limits(obj.net).trace_width or 0
            if obj.width < need:
                middle = ((obj.start[0] + obj.end[0]) // 2, (obj.start[1] + obj.end[1]) // 2)
                text = f"A trace on {board.net_name(obj.net)} is too narrow"
                out.add("trace-width", text, (obj.id,), middle, measured=obj.width, required=need)
        elif isinstance(obj, Via):
            net = board.net_limits(obj.net)
            ring = (obj.diameter - obj.drill) // 2
            for rule, what, value, need in (
                ("via-diameter", "is too small", obj.diameter, net.via_diameter or 0),
                ("drill", "has too small a hole", obj.drill, net.via_drill or 0),
                ("annular-ring", "has too thin a copper ring", ring, limits.via_ring),
            ):
                if value < need:
                    text = f"A via on {board.net_name(obj.net)} {what}"
                    out.add(rule, text, (obj.id,), obj.position, measured=value, required=need)
        elif isinstance(obj, Component):
            for pad in board.pads(obj):
                _pad_sizes(obj, pad, limits.pad_drill, limits.pad_ring, out)


def _pad_sizes(comp: Component, pad: Pad, drill: int, ring: int, out: _Findings) -> None:
    if not pad.drill:
        return
    if pad.drill < drill:
        text = f"{pad.label} has too small a hole"
        out.add("drill", text, (comp.id,), pad.center, measured=pad.drill, required=drill)
    if pad.kind is PadKind.THROUGH:
        spec = comp.footprint.pads[pad.index]
        actual = (min(spec.width, spec.height) - pad.drill) // 2
        if actual < ring:
            text = f"{pad.label} has too thin a copper ring"
            out.add("annular-ring", text, (comp.id,), pad.center, measured=actual, required=ring)


# -- holes ---------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Hole:
    owner: str
    pad: int | None
    label: str
    center: Point
    shape: Shape
    net: str | None
    plated: bool


def _holes(board: Board) -> Iterator[_Hole]:
    for p in board.all_pads():
        if p.drill:
            shape = Shape((p.center,), p.drill // 2)
            plated = p.kind is not PadKind.HOLE
            name = p.label if plated else f"mounting hole {p.label}"
            yield _Hole(p.component_id, p.index, name, p.center, shape, p.net, plated)
    for v in board.vias:
        yield _Hole(v.id, None, "a via", v.position, Shape((v.position,), v.drill // 2), v.net, True)


def _hole_rules(board: Board, conn: Connectivity, holes: list[_Hole], out: _Findings) -> None:
    limits = board.rules.limits
    for i, j in near_pairs([h.shape.bbox for h in holes], limits.hole_spacing):
        a, b = holes[i], holes[j]
        gap = max(0.0, a.shape.distance(b.shape))
        if gap < limits.hole_spacing - TOLERANCE:
            if a.owner == b.owner:
                text, key = f"Holes of {a.label} and {b.label} are too close", (a.owner, "own holes")
            else:
                text = f"The holes of {a.label} and {b.label} are too close"
                key = tuple(sorted(f"{h.owner}.{h.pad}" for h in (a, b)))  # type: ignore[assignment]
            at = between(a.shape, b.shape)
            out.add("hole-spacing", text, (a.owner, b.owner), at, *key, measured=gap, required=limits.hole_spacing)

    # Copper that is already too close to the pad or via around a hole is not reported twice.
    reported = {k for k in out.found if k.startswith(("clearance|", "short|"))}
    identity = {(item.owner, item.pad): conn.identity[i] for i, item in enumerate(conn.items)}
    count = len(holes)
    boxes = [h.shape.bbox for h in holes] + [item.shape.bbox for item in conn.items]
    for i, k in near_pairs(boxes, limits.hole_clearance):
        if i >= count or k < count:
            continue
        hole, item = holes[i], conn.items[k - count]
        if (hole.owner, hole.pad) == (item.owner, item.pad):
            continue
        if hole.plated:
            if identity[hole.owner, hole.pad] == conn.identity[k - count]:
                continue
            around = hole.owner if hole.pad is None else f"{hole.owner}.{hole.pad}"
            if "|".join(("clearance", *sorted((around, _item_key(item))))) in reported or hole.owner == item.owner:
                continue
        gap = max(0.0, hole.shape.distance(item.shape))
        if gap < limits.hole_clearance - TOLERANCE:
            where = "runs into" if gap == 0 else "is too close to"
            what = "" if not hole.plated else "the hole of "
            text = _sentence(f"{_name(board, item)} {where} {what}{hole.label}")
            key = (_item_key(item), f"{hole.owner}.{hole.pad}")
            at = between(hole.shape, item.shape)
            out.add(
                "hole-clearance",
                text,
                (item.owner, hole.owner),
                at,
                *key,
                measured=gap,
                required=limits.hole_clearance,
            )


# -- board edge ----------------------------------------------------------------


def _outline(board: Board, conn: Connectivity, holes: list[_Hole], out: _Findings) -> None:
    outline = board.outline
    if outline is None:
        text = "The board has no outline yet"
        out.add("outline-missing", text, (), None, found="none", needed="an outline")
        return
    if problem := problem_of(outline.points):
        text = f"The board outline is not usable: {problem}"
        out.add("outline-invalid", text, (outline.id,), outline.points[0], found="invalid", needed="one closed shape")
        return
    rim = board.rim
    assert rim
    _cutouts(board, out)
    need = board.rules.limits.edge_clearance
    outside: set[str] = set()
    things = [(i.owner, i.label, i.shape) for i in conn.items]
    things += [(h.owner, h.label, h.shape) for h in holes if not h.plated]
    for owner, label, shape in things:
        if owner in outside:
            continue
        obj = board.objects[owner]
        gap, side = rim.gap(shape, need)
        crosses = gap < 0 or (side is not None and gap + shape.radius <= 0)
        if crosses or not rim.contains(shape.points[0]):
            outside.add(owner)
            name = obj.ref if isinstance(obj, Component) else f"A {label}"
            at = obj.position if isinstance(obj, (Component, Via)) else shape.points[0]
            within = all(point_in_polygon(p, rim.outer) for p in shape.points) and not any(
                shape.distance(Shape(line)) < 0 for line in edges(rim.outer)
            )
            text = f"{name} reaches into a cut-out" if within else f"{name} is not completely inside the board outline"
            out.add("outside-board", text, (owner,), at, found="outside", needed="inside")
        elif gap < need - TOLERANCE and side is not None:
            text = _sentence(f"{label if isinstance(obj, Component) else f'a {label}'} is too close to the board edge")
            out.add("edge-clearance", text, (owner,), between(shape, side), measured=gap, required=need)
    for owner in outside:
        out.found.pop(f"edge-clearance|{owner}", None)


def _cutouts(board: Board, out: _Findings) -> None:
    """Cut-outs that cannot be made, or that would change the edge of the board."""
    assert board.outline
    outer = board.outline.points
    good: list[tuple[Cutout, tuple[Point, ...]]] = []
    for cutout in board.cutouts:
        points = cutout.points
        if problem := problem_of(points):
            text = f"A cut-out is not usable: {problem}"
        elif _meet(points, outer):
            text = "A cut-out reaches the board edge. Make it part of the outline instead"
        elif not point_in_polygon(points[0], outer):
            text = "A cut-out is outside the board"
        else:
            good.append((cutout, points))
            continue
        out.add("cutout-invalid", text, (cutout.id,), points[0], found="invalid", needed="a closed shape on the board")
    for i, j in near_pairs([bbox_of(p) for _, p in good]):
        (a, p), (b, q) = good[i], good[j]
        if _meet(p, q) or point_in_polygon(p[0], q) or point_in_polygon(q[0], p):
            at = p[0] if point_in_polygon(p[0], q) else q[0]
            text = "Two cut-outs overlap. Draw them as one"
            out.add("cutout-invalid", text, (a.id, b.id), at, found="overlapping", needed="separate")


def _meet(a: tuple[Point, ...], b: tuple[Point, ...]) -> bool:
    """Whether two closed lines touch."""
    sides = [Shape(s) for s in (*edges(a), *edges(b))]
    n = len(a)
    return any((i < n) != (j < n) and sides[i].touches(sides[j]) for i, j in near_pairs([s.bbox for s in sides]))


# -- silkscreen ----------------------------------------------------------------


#: Something printed: the id of its owner, what messages call the owner and the thing itself, and one line of it.
_Ink = tuple[str, str, str, Shape]


def _ink(board: Board, side: Layer) -> Iterator[_Ink]:
    parts = [c for c in board.components if c.side is side]
    for c in parts:
        yield from ((c.id, f"The printed marking of {c.ref}", c.ref, s) for s in board.silk(c))
    for c in parts:
        yield from ((c.id, f"The printed name of {c.ref}", c.ref, s) for s in board.label(c))
    for t in board.texts:
        if t.side is side:
            name = f"“{short_text(t.text)}”"
            yield from ((t.id, f"The text {name}", name, s) for s in t.strokes())


def _silkscreen(board: Board, holes: list[_Hole], out: _Findings) -> None:
    need = board.rules.limits.silk_clearance
    rim = board.rim
    for side in SIDES:
        ink = list(_ink(board, side))
        boxes = [s.bbox for *_, s in ink]
        # Silkscreen against bare pads of this side, and holes from any side.
        targets = [(p.component_id, p.label, p.shape) for p in board.all_pads() if side in p.layers]
        targets += [(h.owner, h.label, h.shape) for h in holes if not h.plated]
        count = len(ink)
        for i, k in near_pairs(boxes + [t[2].bbox for t in targets], need):
            if i >= count:
                continue
            mine, what, name, stroke = ink[i]
            if k < count:
                other, _, its_name, line = ink[k]
                if other != mine and stroke.distance(line) < 0:
                    text = f"The printed markings of {name} and {its_name} overlap"
                    at = between(stroke, line)
                    out.add("silk-overlap", text, (mine, other), at, found="overlapping", needed="separate")
                continue
            owner, label, shape = targets[k - count]
            gap = max(0.0, stroke.distance(shape))
            if gap < need - TOLERANCE:
                key = (mine, owner, _kind(what))
                at = between(stroke, shape)
                out.add(
                    "silk-over-pad",
                    f"{what} is too close to {label}",
                    (mine, owner),
                    at,
                    *key,
                    measured=gap,
                    required=need,
                )
        if rim:
            _silk_edge(ink, rim, out)


def _kind(what: str) -> str:
    """ "marking", "name" or "text": a part of the keys under which violations are accepted."""
    return what.split()[2] if what.startswith("The printed") else "text"


def _silk_edge(ink: list[_Ink], rim: Rim, out: _Findings) -> None:
    for mine, what, _, stroke in ink:
        if rim.gap(stroke, 0)[1] is not None or not rim.contains(stroke.points[0]):
            text, at = f"{what} crosses the board edge", stroke.points[0]
            out.add("silk-edge", text, (mine,), at, mine, _kind(what), found="outside", needed="inside")


__all__ = ["RULES", "reach_for", "run_drc", "trace_ends"]
