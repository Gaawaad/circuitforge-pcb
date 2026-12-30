"""Copper zones: what is filled, what is kept clear, and what is connected."""

from __future__ import annotations

import math
import random
from dataclasses import replace

import pytest
from test_drc import BOTTOM, TOP, Bench, footprint, pad

from circuitforge.core import ops, project
from circuitforge.core.connectivity import analyse
from circuitforge.core.document import Document
from circuitforge.core.drc import run_drc
from circuitforge.core.example import build_example
from circuitforge.core.geometry import Shape, polygon_area, rotate, swept_outline
from circuitforge.core.lettering import known, text_strokes, text_width
from circuitforge.core.model import Islands, LabelPlace, PadConnection, PadKind, Zone
from circuitforge.core.ops import OperationError
from circuitforge.core.rules import NetLimits
from circuitforge.core.units import mm
from circuitforge.core.zones import Piece, fill_board


class Pour(Bench):
    def zone(self, x0=5, y0=5, x1=35, y1=35, net=None, layer=BOTTOM, **values) -> str:
        key, changes = ops.add_zone(ops.rectangle((mm(x0), mm(y0)), (mm(x1), mm(y1))), layer, net)
        self.do({key: replace(changes[key], **values)})
        return key

    def fill(self, key):
        return fill_board(self.board)[key]

    def connect(self, part: str, number: str, net: str) -> None:
        self.do(ops.assign_pads(self.board, [(part, number)], net))


@pytest.fixture
def b() -> Pour:
    return Pour()


HOLE = footprint(pad(0, 0, 2, 2, 1))


def covers(fill, x, y) -> bool:
    return any(p.contains((mm(x), mm(y))) for p in fill.pieces)


def test_a_zone_on_empty_board_fills_completely(b):
    gnd = b.net("GND")
    b.via(20, 20, gnd)
    fill = b.fill(b.zone(net=gnd))
    assert len(fill.pieces) == 1 and not fill.pieces[0].holes
    assert fill.area == pytest.approx(mm(30) ** 2, rel=1e-4)


def test_a_zone_keeps_away_from_the_board_edge(b):
    gnd = b.net("GND")
    b.via(20, 20, gnd)
    piece = b.fill(b.zone(-5, -5, 50, 50, net=gnd)).pieces[0]
    edge = b.board.rules.limits.edge_clearance
    assert edge <= piece.bbox[0] <= edge + 5000 and piece.bbox[2] <= mm(40) - edge
    assert not {i.code for i in run_drc(b.board).issues} & {"edge-clearance", "clearance"}


def test_foreign_copper_is_kept_clear(b):
    gnd, sig = b.net("GND"), b.net("SIG")
    b.via(8, 8, gnd)
    b.trace(10, 20, 30, 20, sig, layer=BOTTOM)
    b.trace(10, 25, 30, 25, sig, layer=TOP)
    b.via(20, 12, sig)
    key = b.zone(net=gnd, clearance=mm(0.3))
    fill = b.fill(key)
    assert not covers(fill, 20, 20.4) and covers(fill, 20, 20.45)
    assert covers(fill, 20, 25)  # the other layer does not matter
    for item in (*(t.shape() for t in b.board.traces if t.layer is BOTTOM), b.board.vias[1].shape()):
        gap = min(p.distance(item, mm(1)) for p in fill.pieces)
        assert mm(0.3) <= gap <= mm(0.306)


def test_rules_of_the_other_net_widen_the_gap(b):
    gnd, hv = b.net("GND"), b.net("HV")
    b.via(8, 8, gnd)
    b.trace(10, 20, 30, 20, hv, layer=BOTTOM)
    b.do({hv: replace(b.board.objects[hv], limits=NetLimits(clearance=mm(2)))})
    fill = b.fill(b.zone(net=gnd))
    assert not covers(fill, 20, 22) and covers(fill, 20, 22.2)


def test_thermal_spokes_join_a_pad_and_leave_gaps(b):
    gnd = b.net("GND")
    part = b.part(HOLE, 20, 20, rotation=45)
    b.connect(part, "1", gnd)
    key = b.zone(net=gnd, thermal_gap=mm(0.5), spoke_width=mm(0.4))
    fill = b.fill(key)
    assert len(fill.pieces) == 1 and not fill.starved

    def at(angle, r):
        return covers(fill, 20 + r * math.cos(math.radians(angle)), 20 + r * math.sin(math.radians(angle)))

    # Along the pad's own axes there are spokes, between them a gap. The corner of the pad is at 1.41 mm.
    assert all(at(a, 1.25) for a in (45, 135, 225, 315))
    assert not any(at(a, 1.65) for a in (0, 90, 180, 270))
    b.do({key: replace(b.board.objects[key], connection=PadConnection.SOLID)})
    assert covers(b.fill(key), 21.65, 20)


def test_thermal_only_for_holes(b):
    gnd = b.net("GND")
    smd = b.part(footprint(pad(0, 0, 2, 2, kind=PadKind.SMD)), 12, 20)
    hole = b.part(HOLE, 28, 20)
    b.connect(smd, "1", gnd)
    b.connect(hole, "1", gnd)
    fill = b.fill(b.zone(net=gnd, layer=TOP, connection=PadConnection.THERMAL_HOLES))
    assert covers(fill, 13.1, 20.8) and not covers(fill, 29.1, 20.8)


def test_a_zone_connects_its_net(b):
    gnd = b.net("GND")
    for x in (10, 20, 30):
        b.connect(b.part(HOLE, x, 20), "1", gnd)
    assert len(analyse(b.board).rats) == 2
    key = b.zone(net=gnd)
    assert not analyse(b.board).rats and not b.found("unrouted")
    b.do({key: replace(b.board.objects[key], net=None)})
    assert len(analyse(b.board).rats) == 2


def test_a_zone_split_in_two_does_not_connect(b):
    gnd, sig = b.net("GND"), b.net("SIG")
    for x in (10, 30):
        b.connect(b.part(HOLE, x, 20), "1", gnd)
    b.zone(net=gnd)
    assert not analyse(b.board).rats
    b.trace(20, 1, 20, 39, sig, layer=BOTTOM)
    assert len(b.found("unrouted")) == 1


def test_filling_follows_every_edit(b):
    gnd, sig = b.net("GND"), b.net("SIG")
    b.via(8, 8, gnd)
    key = b.zone(net=gnd)
    before = b.fill(key).area
    b.trace(10, 20, 30, 20, sig, layer=BOTTOM)
    assert b.fill(key).area < before
    b.doc.undo()
    assert b.fill(key).area == before


def test_islands_are_removed_or_kept_and_reported(b):
    gnd, sig = b.net("GND"), b.net("SIG")
    b.via(10, 20, gnd)
    b.trace(20, 1, 20, 39, sig, layer=BOTTOM)
    key = b.zone(net=gnd)
    assert not covers(b.fill(key), 30, 20) and not b.found("zone-island")
    b.do({key: replace(b.board.objects[key], islands=Islands.KEEP)})
    assert covers(b.fill(key), 30, 20)
    assert b.one("zone-island").objects == (key,)


def test_zone_problems_are_reported(b):
    gnd = b.net("GND")
    key = b.zone(net=None)
    assert b.one("zone-net").objects == (key,) and not b.found("zone-empty")
    b.do({key: replace(b.board.objects[key], net=gnd)})
    assert b.one("zone-empty").objects == (key,)


def test_a_pad_with_one_spoke_is_reported(b):
    gnd, sig = b.net("GND"), b.net("SIG")
    part = b.part(HOLE, 20, 20)
    b.connect(part, "1", gnd)
    b.zone(net=gnd)
    assert not b.found("zone-spokes")
    b.trace(18.5, 10, 18.5, 21.5, sig, layer=BOTTOM)
    b.trace(18.5, 21.5, 21.5, 21.5, sig, layer=BOTTOM)
    b.trace(21.5, 21.5, 21.5, 20, sig, layer=BOTTOM)
    b.trace(21.5, 20, 21.5, 19.5, sig, layer=BOTTOM)
    issue = b.one("zone-spokes")
    assert part in issue.objects and issue.found == "1 spoke"
    assert not b.found("clearance") or all(part in i.objects for i in b.found("clearance"))


def test_thin_necks_are_removed(b):
    gnd, sig = b.net("GND"), b.net("SIG")
    b.via(8, 20, gnd)
    # Copper between these traces would be 0.3 mm wide.
    b.trace(20, 1, 20, 39, sig, layer=BOTTOM, width=0.2)
    b.trace(21, 1, 21, 39, sig, layer=BOTTOM, width=0.2)
    key = b.zone(net=gnd, islands=Islands.KEEP, min_width=mm(0.25), clearance=mm(0.25))
    assert covers(b.fill(key), 20.5, 20)
    b.do({key: replace(b.board.objects[key], min_width=mm(0.35))})
    assert not covers(b.fill(key), 20.5, 20)


def test_priority_decides_between_overlapping_zones(b):
    gnd, vcc = b.net("GND"), b.net("VCC")
    b.via(10, 10, gnd)
    b.via(20, 20, vcc)
    outer = b.zone(net=gnd)
    inner = b.zone(15, 15, 25, 25, net=vcc)
    assert covers(b.fill(inner), 17, 17) and not covers(b.fill(outer), 17, 17)
    gap = min(
        math.dist(p, q) for a in b.fill(inner).pieces for p in a.outer for f in b.fill(outer).pieces for q in f.holes[0]
    )
    assert gap >= mm(0.25)
    b.do({outer: replace(b.board.objects[outer], priority=1)})
    assert not b.fill(inner).pieces or not covers(b.fill(inner), 17, 17)


def test_random_boards_keep_every_clearance(b):
    """The filling against an independent measurement of every gap."""
    rng = random.Random(7)
    nets = [b.net(n) for n in ("GND", "A", "B")]
    b.do({nets[1]: replace(b.board.objects[nets[1]], limits=NetLimits(clearance=mm(0.4)))})
    for _ in range(14):
        part = b.part(
            footprint(pad(-1.2, 0, 1.2, 1.8, 0.7), pad(1.2, 0, 1.2, 1.2, 0.7, "2")),
            rng.uniform(6, 34),
            rng.uniform(6, 34),
            rotation=rng.uniform(0, 360),
        )
        b.connect(part, "1", rng.choice(nets))
        b.connect(part, "2", rng.choice(nets))
    for _ in range(12):
        x, y, a = rng.uniform(6, 34), rng.uniform(6, 34), rng.uniform(0, 6.28)
        b.trace(x, y, x + 5 * math.cos(a), y + 5 * math.sin(a), rng.choice(nets), layer=BOTTOM)
    key = b.zone(1, 1, 39, 39, net=nets[0])
    fill = b.fill(key)
    assert fill.pieces
    board = b.board
    others = [(p.shape, p.net) for p in board.all_pads()]
    others += [(t.shape(), t.net) for t in board.traces]
    for shape, net in others:
        if net == nets[0]:
            continue
        need = max(mm(0.25), board.net_limits(net).clearance or 0)
        for piece in fill.pieces:
            corners = min(
                Shape((a, c), 0).distance(shape)
                for ring in piece.rings()
                for a, c in zip(ring, ring[1:] + ring[:1], strict=True)
            )
            assert corners >= need - 2 and piece.distance(shape, mm(5)) == pytest.approx(min(corners, mm(5)), abs=2)
            assert not piece.contains(shape.points[0])
    assert not [i for i in run_drc(board).issues if key in i.objects]


def test_moving_copying_flipping_and_deleting_zones(b):
    gnd = b.net("GND")
    key = b.zone(net=gnd)
    b.do(ops.move(b.board, [key], mm(1), 0))
    zone = b.board.objects[key]
    assert zone.points[0] == (mm(6), mm(5))
    b.do(ops.flip(b.board, [key]))
    assert b.board.objects[key].layer is TOP
    b.do(ops.rotate(b.board, [key], 90))
    b.do(ops.delete(b.board, [gnd]))
    assert b.board.objects[key].net is None
    b.do(ops.delete(b.board, [key]))
    assert not b.board.zones


def test_bad_zones_are_refused(b):
    with pytest.raises(OperationError):
        ops.add_zone([(0, 0), (mm(5), mm(5)), (mm(5), 0), (0, mm(5))], TOP, None)
    with pytest.raises(OperationError):
        ops.board_zone(Document(project.Project().board).design, TOP, None)


def test_zones_survive_saving(b, tmp_path):
    gnd = b.net("GND")
    key = b.zone(
        net=gnd, connection=PadConnection.SOLID, islands=Islands.KEEP, priority=3, clearance=mm(0.4), min_width=mm(0.3)
    )
    b.part("R_0805", 10, 10)
    part = b.board.components[0]
    b.do({part.id: replace(part, label=LabelPlace.LEFT)})
    path = tmp_path / "z.cforge"
    project.save(project.Project(b.board), path)
    again = project.load(path).board
    assert again.objects == b.board.objects and isinstance(again.objects[key], Zone)


def test_swept_outlines_are_never_too_small():
    rng = random.Random(3)
    for _ in range(200):
        n = rng.choice((1, 2, 4))
        w, h = rng.randint(1000, mm(3)), rng.randint(1000, mm(3))
        core = {1: [(0, 0)], 2: [(-w, 0), (w, 0)], 4: [(-w, -h), (w, -h), (w, h), (-w, h)]}[n]
        turn = rng.choice((0, 37, 90))
        shape = Shape(tuple(rotate(p, turn) for p in core), rng.choice((0, 5000, mm(0.5))))
        grow = rng.choice((0, 150_000, mm(1)))
        outline = swept_outline(shape, grow)
        if len(outline) < 3:
            continue
        assert polygon_area(outline) > 0
        for a, c in zip(outline, outline[1:] + outline[:1], strict=True):
            middle = Shape((((a[0] + c[0]) // 2, (a[1] + c[1]) // 2),), 0)
            assert grow - 3 <= middle.distance(shape) <= grow + 2_100
        piece = Piece(outline, ())
        assert all(piece.contains(p) for p in shape.points)


def test_lettering():
    for char in "ABCDEFGHIJKLMNOPQRSTUVWXYZabcxyz0123456789+-._/()#%ΩΩµμ ":
        assert known(char), char
    assert not known("ж") and text_strokes("ж", 1000)
    lines = text_strokes("R10", mm(1))
    xs = [p[0] for line in lines for p in line]
    assert max(xs) - min(xs) <= text_width("R10", mm(1)) <= mm(3)
    mirrored = [p[0] for line in text_strokes("R10", mm(1), mirrored=True) for p in line]
    assert sorted(-x for x in xs) == sorted(mirrored)


def test_equal_boards_fill_equally_whatever_the_order():
    board = build_example().board
    shuffled = build_example(routed=False).board
    objects = [o for o in board.objects.items()]
    random.Random(5).shuffle(objects)
    shuffled.objects.clear()
    shuffled.objects.update(objects)
    shuffled.revision += 1
    assert [[p.rings() for p in f.pieces] for f in fill_board(board).values()] == [
        [p.rings() for p in f.pieces] for f in fill_board(shuffled).values()
    ]
