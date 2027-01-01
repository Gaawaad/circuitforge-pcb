"""Routes the dense boards of the examples.

The router of the program never moves traces that are there. On a board with fine pins, this takes more patience
than a user would have: whatever finds no way here gets it by taking up the traces around it and drawing them
again afterwards, until everything has its place.
"""

from __future__ import annotations

import math
import random
import time
from collections import Counter
from collections.abc import Collection, Iterable
from dataclasses import replace
from functools import partial
from itertools import pairwise

from example_form import Pair

from circuitforge.core import autoroute
from circuitforge.core.autoroute import _Room, route_missing
from circuitforge.core.checks import Issue
from circuitforge.core.connectivity import analyse
from circuitforge.core.drc import run_drc
from circuitforge.core.geometry import Shape, dist
from circuitforge.core.impedance import width_for
from circuitforge.core.model import (
    SIDES,
    Board,
    Changes,
    LabelPlace,
    Layer,
    Pad,
    PadKind,
    Point,
    Trace,
    Via,
    natural_key,
    new_id,
)
from circuitforge.core.pairs import End, as_traces, draw, expected
from circuitforge.core.rule_ops import add_pair, change_pair
from circuitforge.core.units import mm
from circuitforge.core.widths import dressed, narrow_side


def draw_pairs(board: Board, pairs: Iterable[Pair]) -> Board:
    """A copy with the differential pairs, as wide as their impedance asks for."""
    now = board.snapshot()
    nets = {n.name: n.id for n in board.nets}
    for spec in pairs:
        where, _ = expected(now, Layer.TOP)
        gap = mm(0.15)
        width = width_for(spec.ohms, gap, where, mm(0.1), mm(1))
        assert width, spec.name
        key, changes = add_pair(now, *(nets[n] for n in spec.nets), spec.name)
        now.apply(changes)
        pair = next(p for p in now.rules.pairs if p.id == key)
        size = round(width / 10_000) * 10_000
        pair = replace(pair, width=size, gap=gap, impedance=spec.ohms, tolerance=mm(spec.tolerance))
        now.apply(change_pair(now, pair))
        ends = [_end(now, text) if text else None for text in (spec.start, spec.end)]
        centre = [(mm(x), mm(y)) for x, y in spec.way]
        if ends[0]:
            centre.insert(0, ends[0].middle)
        if ends[1]:
            centre.append(ends[1].middle)
        traces = as_traces(pair, draw(pair, centre, ends[0], ends[1]), Layer.TOP)
        now.apply({t.id: t for t in traces})
    return now


def draw_traces(board: Board, drawn: Iterable[tuple[str, float, tuple[str | tuple[float, float], ...]]]) -> Board:
    """A copy with the traces that an example states by itself."""
    now = board.snapshot()
    nets = {n.name: n.id for n in board.nets}
    pads = {p.label: p.center for p in board.all_pads()}
    for name, width, way in drawn:
        points = [pads[p] if isinstance(p, str) else (mm(p[0]), mm(p[1])) for p in way]
        for a, b in pairwise(points):
            trace = Trace(new_id("trc"), Layer.TOP, a, b, mm(width), nets[name])
            now.apply({trace.id: trace})
    return now


def _end(board: Board, text: str) -> End:
    positive, negative = (next(p for p in board.all_pads() if p.label == label) for label in text.split())
    return End(positive.center, negative.center, positive.layers, (positive.shape, negative.shape))


def fan_out(board: Board, belly: Collection[str], strong: Collection[str] = ()) -> Board:
    """A copy where every surface-mount pad has its own via to the plane of its net, as close as possible."""
    limits = board.rules.limits
    size = (limits.via_diameter, limits.via_drill)
    now = board.snapshot()
    planes = {z.net for z in board.zones if z.layer not in SIDES}
    poured = {(z.net, z.layer) for z in board.zones}
    todo = []
    for comp in board.components:
        pads = board.pads(comp)
        holes = [p for p in pads if p.kind is PadKind.THROUGH]
        for pad in pads:
            if pad.kind is not PadKind.SMD or pad.net not in planes or (pad.net, comp.side) in poured:
                continue
            if pad.label in belly and narrow_side(pad.shape) < mm(1):
                if dist(pad.center, comp.position) < mm(6):  # the pads in the middle of a module
                    via = Via(new_id("via"), pad.center, *size, pad.net)
                    now.apply({via.id: via})
            elif pad.label in belly:
                new = [Via(new_id("via"), spot, *size, pad.net) for spot in _grid(pad, size[0])]
                now.apply({v.id: v for v in new})
            elif not any(h.net == pad.net and h.shape.distance(pad.shape) <= 0 for h in holes):
                todo += [(narrow_side(pad.shape), pad.label, pad, comp, len(pads))] * (5 if pad.label in strong else 1)
    for narrow, _, pad, comp, count in sorted(todo, key=lambda t: t[:2]):
        x, y = pad.center
        width = max(min(mm(0.3), narrow), now.net_limits(pad.net or "").trace_width or 0)
        reach = mm(5)
        room = _Room(now, analyse(now), pad.net or "", width, size, (x - reach, y - reach, x + reach, y + reach))
        box = board.object_bbox(comp)
        assert box
        middle = ((box[0] + box[2]) // 2, (box[1] + box[3]) // 2)
        found = []
        for step in range(4, 90):
            for turn in range(16):
                angle = turn * math.pi / 8
                spot = (x + round(step * mm(0.05) * math.cos(angle)), y + round(step * mm(0.05) * math.sin(angle)))
                inward = dist(pad.center, middle) - dist(spot, middle)
                # Under a chip, a via is in nobody's way. At a small part, it belongs on the outside.
                cost = step * mm(0.05) - (0.6 * inward if count > 8 else -0.3 * inward) + (turn % 2) * mm(0.05)
                found.append((cost, spot))
        for _, spot in sorted(found):
            way = Shape((pad.center, spot), width // 2)
            apart = all(v.net != pad.net or dist(v.position, spot) > mm(1) for v in now.vias)
            if (pad.label not in strong or apart) and room.via_fits(spot) and room.fits(way, (comp.side,)):
                trace = Trace(new_id("trc"), comp.side, pad.center, spot, width, pad.net)
                via = Via(new_id("via"), spot, *size, pad.net)
                now.apply({trace.id: trace, via.id: via})
                break
    return now


def _grid(pad: Pad, diameter: int) -> list[Point]:
    """Places for vias in a large pad."""
    free = narrow_side(pad.shape) - diameter - mm(0.2)
    count = max(3, free // mm(1) + 1)
    steps = [round(free * (k / (count - 1) - 0.5)) for k in range(count)]
    return [(pad.center[0] + a, pad.center[1] + b) for a in steps for b in steps]


def refill(board: Board, belly: Collection[str]) -> Board:
    """A copy with the vias in large pads that had to go for a trace which now runs elsewhere."""
    limits = board.rules.limits
    size = (limits.via_diameter, limits.via_drill)
    now = board.snapshot()
    for pad in (p for p in board.all_pads() if p.label in belly and narrow_side(p.shape) >= mm(1)):
        for spot in _grid(pad, size[0]):
            if any(dist(v.position, spot) < size[0] + mm(0.15) for v in now.vias):
                continue
            x, y = spot
            room = _Room(
                now, analyse(now), pad.net or "", size[0], size, (x - size[0], y - size[0], x + size[0], y + size[0])
            )
            if room.via_fits(spot):
                via = Via(new_id("via"), spot, *size, pad.net)
                now.apply({via.id: via})
    return now


def route(
    board: Board, signal: int, seconds: float, belly: Collection[str] = (), strong: Collection[str] = ()
) -> Board:
    """A copy with all traces that were found. ``signal`` is the width for nets without a zone."""
    limits = board.rules.limits
    autoroute.USUAL_VIA = (
        limits.via_diameter,
        limits.via_drill,
    )  # the larger usual one blocks the way between fine pins
    planes = {z.net for z in board.zones}
    widths = {n.id: max(signal, board.net_limits(n.id).trace_width or 0) for n in board.nets if n.id not in planes}
    chance = random.Random(1)
    stop = time.monotonic() + seconds
    kept = {t.net for t in board.traces}  # what was drawn by hand stays
    now = fan_out(board, belly, strong)
    now.apply(route_missing(now, None, seconds / 2, widths=widths).changes)
    tried: Counter[str] = Counter()
    count = fewest = len(analyse(now).rats)
    best = now
    while count and time.monotonic() < stop:
        rats = analyse(now).rats
        rat = min(rats, key=lambda r: (tried[r.net], chance.random()))
        tried[rat.net] += 1
        reach = mm(1.0) + mm(0.5) * min(tried[rat.net], 8)
        spots = Shape((rat.a,)), Shape((rat.b,))
        near = [
            o
            for o in (*now.traces, *now.vias)
            if o.net != rat.net and any(o.shape().distance(s) < reach for s in spots)
        ]
        near = [o for o in near if o.net not in kept]
        lifted = {o.net for o in near} - planes
        below = [p.shape for p in now.all_pads() if p.label in belly]
        gone = {o.id for o in near if o.net in planes and not any(s.distance(o.shape()) <= 0 for s in below)}
        gone |= {o.id for o in (*now.traces, *now.vias) if o.net in lifted}
        trial = now.snapshot()
        trial.apply(dict.fromkeys(gone))
        trial.apply(route_missing(trial, {rat.net}, 20, widths=widths).changes)
        trial.apply(route_missing(trial, None, 60, widths=widths).changes)
        found = len(analyse(trial).rats)
        print(f"  {board.info.title}: {count} connections missing, now {found}", flush=True)
        # One more missing connection now and then is the way out of a dead end.
        if found <= count or (found == count + 1 and chance.random() < 0.25):
            now, count = trial, found
        if count <= fewest:
            best, fewest = now, count
    return refill(best, belly)


def widen(board: Board, net: str, width: int) -> Changes:
    """Makes the traces of a net as wide as there is room for, up to ``width``."""
    changes: Changes = {}
    copy = board.snapshot()
    for trace in sorted((t for t in board.traces if t.net == net), key=lambda t: -dist(t.start, t.end)):
        conn = analyse(copy)
        x0, y0, x1, y1 = trace.shape().bbox
        room = _Room(copy, conn, net, width, (0, 0), (x0, y0, x1, y1))
        pads = [i.shape for i in conn.items if i.pad is not None and i.net == net and trace.layer in i.layers]
        pieces = dressed(
            [trace.start, trace.end], trace.width, width, trace.width, pads, partial(room.fits, layers=(trace.layer,))
        )
        new = [replace(trace, id=new_id("trc"), start=p, end=q, width=w) for p, q, w in pieces]
        step: Changes = {trace.id: None, **{t.id: t for t in new}}
        copy.apply(step)
        changes |= step
    return changes


def place_names(board: Board) -> Board:
    """A copy where the printed references are readable, or left out where there is no room for them."""
    now = board.snapshot()

    def faults() -> list[Issue]:
        return [i for i in run_drc(now).issues if i.code.startswith("silk")]

    for part in sorted(now.components, key=lambda c: natural_key(c.ref)):
        found = faults()
        if not any(part.id in i.objects for i in found):
            continue
        ways = {}
        for place in LabelPlace:
            now.apply({part.id: replace(part, label=place)})
            ways[place] = len(faults())
        best = min(ways, key=lambda p: ways[p])  # the first of equals; hidden is the last one
        now.apply({part.id: replace(part, label=best)})
    return now
