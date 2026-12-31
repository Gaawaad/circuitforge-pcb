"""Geometry, model, history, connectivity and file format."""

from __future__ import annotations

import json
import math
import random
from dataclasses import replace
from pathlib import Path

import pytest

from circuitforge.core import ops, project
from circuitforge.core.connectivity import analyse, copper_items
from circuitforge.core.document import HISTORY_LIMIT, Document
from circuitforge.core.drc import run_drc
from circuitforge.core.example import build_example
from circuitforge.core.geometry import (
    Shape,
    local_to_board,
    point_in_polygon,
    polygon_area,
    polygon_problem,
    rotate,
    segment_distance,
    segments_intersect,
)
from circuitforge.core.library import builtin_library, search
from circuitforge.core.model import (
    SIDES,
    Board,
    BoardInfo,
    Component,
    IntegrityError,
    Layer,
    Net,
    PadKind,
    Trace,
    Via,
    natural_key,
    new_id,
)
from circuitforge.core.ops import OperationError
from circuitforge.core.routing import CornerMode, ObstacleMap, corner_path
from circuitforge.core.units import Unit, format_length, mil, mm, parse_length

LIB = builtin_library()

# -- units ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "expected"),
    [("1", mm(1)), ("10mil", 254_000), ("0.1 in", 2_540_000), ("-0,5", mm(-0.5)), ("250um", mm(0.25)), (".5", mm(0.5))],
)
def test_parse_length(text, expected):
    assert parse_length(text) == expected


@pytest.mark.parametrize("text", ["", "abc", "1..2", "5 furlongs", "1e9", "99999999", "nan"])
def test_parse_length_rejects(text):
    with pytest.raises(ValueError):
        parse_length(text)


def test_units_round_trip():
    assert parse_length("10", Unit.MIL) == mil(10)
    for value in (1, 12_700, 254_000, 1_234_600):
        assert parse_length(format_length(value * 100, Unit.MM)) == value * 100
    assert format_length(-1) == "0 mm"
    assert format_length(mil(25), Unit.MIL) == "25 mil"


# -- geometry ------------------------------------------------------------------


def test_rotation_quarter_turns_are_exact():
    p = (123_457, -987_653)
    q = p
    for _ in range(4):
        q = rotate(q, 90)
    assert q == p
    assert rotate((10, 0), 90) == (0, 10)  # counter-clockwise, Y up
    assert rotate((10, 0), -90) == (0, -10)


def test_bottom_side_mirrors_then_rotates():
    assert local_to_board((10, 5), (100, 100), 0, True) == (90, 105)
    assert local_to_board((10, 5), (100, 100), 90, True) == (95, 90)


def test_segments():
    assert segments_intersect((0, 0), (10, 10), (0, 10), (10, 0))
    assert segments_intersect((0, 0), (10, 0), (10, 0), (10, 10))  # touching ends
    assert segments_intersect((0, 0), (10, 0), (5, 0), (20, 0))  # overlapping
    assert not segments_intersect((0, 0), (10, 0), (11, 0), (20, 0))
    assert not segments_intersect((0, 0), (10, 0), (0, 1), (10, 1))
    assert segment_distance((0, 0), (10, 0), (13, 4), (13, 20)) == 5


def test_shape_distance():
    a = Shape(((0, 0),), 100)
    assert a.distance(Shape(((300, 0),), 100)) == 100
    assert a.distance(Shape(((200, 0),), 100)) == 0
    square = Shape(((0, 0), (1000, 0), (1000, 1000), (0, 1000)))
    assert square.distance(Shape(((500, 500),), 10)) < 0  # fully inside
    assert Shape(((500, 500),), 10).distance(square) < 0
    assert square.distance(Shape(((1300, 1400),), 0)) == 500
    assert square.distance(Shape(((-500, 500), (1500, 500)), 1)) < 0  # passes through


def test_shape_distance_matches_sampling():
    rng = random.Random(4)
    for _ in range(60):
        pad = LIB["SOIC-8"].pads[0].local_shape()
        pts = tuple(
            local_to_board(p, (rng.randrange(mm(3)), rng.randrange(mm(3))), rng.uniform(0, 360), False)
            for p in pad.points
        )
        a = Shape(pts, pad.radius)
        b = Shape(((rng.randrange(mm(3)), rng.randrange(mm(3))), (rng.randrange(mm(3)), rng.randrange(mm(3)))), mm(0.1))
        (x0, y0), (x1, y1) = b.points
        samples = [(x0 + (x1 - x0) * i // 400, y0 + (y1 - y0) * i // 400) for i in range(401)]
        nearest = min(a.distance(Shape((s,), b.radius)) for s in samples)
        exact = a.distance(b)
        if exact > 0:
            assert math.isclose(exact, nearest, abs_tol=mm(0.02))
        else:
            assert nearest <= mm(0.02)


def test_polygons():
    square = ((0, 0), (10, 0), (10, 10), (0, 10))
    assert polygon_area(square) == 100
    assert point_in_polygon((5, 5), square) and point_in_polygon((10, 5), square)
    assert not point_in_polygon((11, 5), square)
    notch = ((0, 0), (10, 0), (10, 10), (5, 2), (0, 10))
    assert point_in_polygon((1, 5), notch) and not point_in_polygon((5, 5), notch)
    assert polygon_problem(square) is None and polygon_problem(notch) is None
    assert polygon_problem(((0, 0), (10, 10), (10, 0), (0, 10)))  # bow tie
    assert polygon_problem(((0, 0), (10, 0)))
    assert polygon_problem(((0, 0), (10, 0), (5, 0)))  # folds back
    assert polygon_problem(((0, 0), (10, 0), (10, 0), (0, 10)))  # repeated corner


# -- library -------------------------------------------------------------------


def test_library_covers_the_requested_categories():
    categories = {fp.category for fp in LIB.values()}
    assert {"Resistors", "Capacitors", "LEDs", "Diodes", "Connectors", "Pin headers", "IC packages"} <= categories
    assert [f.name for f in search("header 2x05")] == ["PinHeader_2x05_P2.54"]


@pytest.mark.parametrize("fp", LIB.values(), ids=lambda fp: fp.name)
def test_footprint_is_sound(fp):
    x0, y0, x1, y1 = fp.courtyard
    pads = fp.pads
    for i, pad in enumerate(pads):
        box = pad.local_shape().bbox
        assert x0 <= box[0] and y0 <= box[1] and x1 >= box[2] and y1 >= box[3]
        if pad.kind is PadKind.THROUGH:
            assert 0 < pad.drill < min(pad.width, pad.height) - mm(0.4), "annular ring under 0.2 mm"
        if pad.kind is PadKind.SMD:
            assert pad.drill == 0
        for other in pads[:i]:
            assert pad.local_shape().distance(other.local_shape()) >= mm(0.19)
    for silk in fp.silk:
        if silk.radius:
            continue
        for a, b in zip(silk.points, silk.points[1:], strict=False):
            assert all(Shape((a, b), mm(0.06)).distance(p.local_shape()) > 0 for p in pads), "silkscreen on a pad"


def test_pin_order_is_counter_clockwise():
    dip = LIB["DIP-8_W7.62"].pads
    assert (dip[0].x, dip[0].y) == (mm(-3.81), mm(3.81))
    assert (dip[3].x, dip[3].y) == (mm(-3.81), mm(-3.81))
    assert (dip[4].x, dip[4].y) == (mm(3.81), mm(-3.81))
    assert (dip[7].x, dip[7].y) == (mm(3.81), mm(3.81))
    for name in ("LQFP-48_7x7_P0.5", "SOIC-14", "TSSOP-20"):
        ring = tuple((p.x, p.y) for p in LIB[name].pads)
        assert polygon_area(ring) > 0


# -- helpers -------------------------------------------------------------------


def place(doc: Document, name: str, x: float, y: float, rotation: float = 0, side: Layer = Layer.TOP) -> str:
    key, changes = ops.add_component(doc.design, LIB[name], (mm(x), mm(y)), rotation, side)
    doc.execute("Place", changes)
    return key


def net(doc: Document, name: str) -> str:
    key, changes = ops.create_net(doc.design, name)
    doc.execute("Net", changes)
    return key


def trace(doc: Document, a, b, net_id=None, layer=Layer.TOP, width=0.25) -> str:
    obj = Trace(new_id("trc"), layer, a, b, mm(width), net_id)
    doc.execute("Trace", {obj.id: obj})
    return obj.id


def center(doc: Document, comp: str, number: str):
    return next(p.center for p in doc.design.pads(doc.design.objects[comp]) if p.number == number)


def two_resistors():
    doc = Document(Board())
    r1, r2 = place(doc, "R_0805", 10, 10), place(doc, "R_0805", 20, 10)
    sig = net(doc, "SIG")
    doc.execute("Assign", ops.assign_pads(doc.design, [(r1, "2"), (r2, "1")], sig))
    return doc, r1, r2, sig


# -- model and history ---------------------------------------------------------


def test_undo_redo_restores_exact_state():
    doc, r1, _, _ = two_resistors()
    after = dict(doc.design.objects)
    steps = 0
    while doc.undo():
        steps += 1
    assert steps == 4 and doc.design.objects.keys() == {"info", "layers", "rules", "output"}
    while doc.redo():
        pass
    assert doc.design.objects == after
    doc.execute("Move", ops.move(doc.design, [r1], 5, 5))
    doc.undo()
    assert doc.design.objects == after
    assert not doc.execute("Nothing", {r1: doc.design.objects[r1]})


def test_random_edits_undo_to_every_earlier_state():
    rng = random.Random(7)
    doc = Document(build_example().board)
    states = [dict(doc.design.objects)]
    for _ in range(150):
        board = doc.design
        movable = [k for k, o in board.objects.items() if not isinstance(o, (Net, BoardInfo))]
        picked = rng.sample(movable, min(len(movable), rng.randint(1, 4)))
        nets = [n.id for n in board.nets]
        action = rng.randrange(7)
        if action == 0:
            changes = ops.move(
                board, picked, rng.randrange(-9, 9) * 1000, rng.randrange(-9, 9) * 1000, rng.random() < 0.7
            )
        elif action == 1:
            changes = ops.rotate(board, picked, rng.choice([90, 45, 270]))
        elif action == 2:
            changes = ops.flip(board, picked)
        elif action == 3:
            changes = ops.duplicate(board, picked, 100, 100)
        elif action == 4:
            changes = ops.delete(board, picked[:1])
        elif action == 5 and len(nets) > 3:
            changes = ops.merge_nets(board, *rng.sample(nets, 2))
        elif nets:
            changes = ops.set_net(board, picked, rng.choice(nets))
        else:
            continue
        if doc.execute("edit", changes):
            states.append(dict(board.objects))
        text = json.dumps(project.to_dict(project.Project(board)))
        assert project.loads(text).board.objects == board.objects
    for expected in reversed(states):
        assert doc.design.objects == expected
        doc.undo()


def test_merge_key_makes_one_step():
    doc, r1, _, _ = two_resistors()
    start = doc.design.objects[r1]
    for _ in range(5):
        doc.execute("Nudge", ops.move(doc.design, [r1], 10, 0), merge_key="nudge")
    assert doc.design.objects[r1].position[0] == start.position[0] + 50
    doc.undo()
    assert doc.design.objects[r1] == start


def test_dirty_tracking():
    doc, r1, _, _ = two_resistors()
    assert doc.dirty
    doc.mark_saved()
    assert not doc.dirty
    doc.execute("Move", ops.move(doc.design, [r1], 5, 0), merge_key="m")
    assert doc.dirty
    doc.undo()
    assert not doc.dirty
    doc.undo()
    assert doc.dirty
    doc.execute("Other", ops.move(doc.design, [r1], 7, 0))  # the saved state is gone for good
    doc.undo()
    assert doc.dirty


def test_dirty_after_history_overflow():
    doc = Document(Board())
    r1 = place(doc, "R_0805", 0, 0)
    doc.mark_saved()
    for _ in range(HISTORY_LIMIT + 5):
        doc.execute("Move", ops.move(doc.design, [r1], 1, 0))
    while doc.undo():
        pass
    assert doc.dirty


def test_integrity_is_enforced_and_rolled_back():
    doc, _, _, sig = two_resistors()
    before = dict(doc.design.objects)
    with pytest.raises(IntegrityError):
        doc.execute("Bad", {sig: None})
    with pytest.raises(IntegrityError):
        doc.execute("Bad", {"t": Trace("t", Layer.TOP, (0, 0), (1, 1), 10, "missing")})
    with pytest.raises(IntegrityError):
        doc.execute("Bad", {"n": Net("n", "sig")})
    assert doc.design.objects == before


# -- operations ----------------------------------------------------------------


def test_references():
    doc, r1, r2, _ = two_resistors()
    assert doc.design.objects[r2].ref == "R2"
    with pytest.raises(OperationError):
        ops.set_reference(doc.design, r2, "r1")
    with pytest.raises(OperationError):
        ops.set_reference(doc.design, r2, " ")
    copies = ops.duplicate(doc.design, [r1, r2], 0, 100)
    assert sorted(c.ref for c in copies.values()) == ["R3", "R4"]
    assert sorted(["R10", "R2", "C1", "10", "9"], key=natural_key) == ["9", "10", "C1", "R2", "R10"]


def test_traces_follow_moved_and_rotated_parts():
    doc, r1, r2, sig = two_resistors()
    t = trace(doc, center(doc, r1, "2"), center(doc, r2, "1"), sig)
    assert not analyse(doc.design).rats
    doc.execute("Move", ops.move(doc.design, [r1], mm(1), mm(3)))
    doc.execute("Rotate", ops.rotate(doc.design, [r2], 90))
    assert doc.design.objects[t].start == center(doc, r1, "2")
    assert doc.design.objects[t].end == center(doc, r2, "1")
    assert not analyse(doc.design).rats
    doc.execute("Move", ops.move(doc.design, [r1], mm(3), 0, follow=False))
    assert len(analyse(doc.design).rats) == 1


def test_trace_on_other_layer_does_not_follow_smd_pad():
    doc, r1, _, _ = two_resistors()
    t = trace(doc, center(doc, r1, "2"), (mm(30), mm(30)), layer=Layer.BOTTOM)
    before = doc.design.objects[t]
    doc.execute("Move", ops.move(doc.design, [r1], mm(1), 0))
    assert doc.design.objects[t] == before


def test_moving_a_trace_keeps_neighbours_on_fixed_pads():
    doc, r1, _, sig = two_resistors()
    pad = center(doc, r1, "2")
    a = trace(doc, pad, (mm(15), mm(10)), sig)
    b = trace(doc, (mm(15), mm(10)), (mm(15), mm(15)), sig)
    c = trace(doc, pad, (mm(11), mm(15)), sig)
    doc.execute("Move", ops.move(doc.design, [a], 0, mm(1)))
    assert doc.design.objects[b].start == (mm(15), mm(11))  # free corner follows
    assert doc.design.objects[c].start == pad  # held by the pad


def test_flip_twice_is_identity():
    doc = Document(Board())
    key = place(doc, "SOIC-8", 12.7, 8, rotation=37.5)
    before = doc.design.objects[key]
    pads = {p.number: p.center for p in doc.design.pads(before)}
    doc.execute("Flip", ops.flip(doc.design, [key]))
    flipped = doc.design.objects[key]
    assert flipped.side is Layer.BOTTOM
    for p in doc.design.pads(flipped):
        assert p.layers == {Layer.BOTTOM}
        x, y = pads[p.number]
        assert abs(p.center[0] - (2 * before.position[0] - x)) <= 1 and abs(p.center[1] - y) <= 1
    doc.execute("Flip", ops.flip(doc.design, [key]))
    assert doc.design.objects[key] == before


def test_net_operations():
    doc, r1, r2, sig = two_resistors()
    t = trace(doc, center(doc, r1, "2"), center(doc, r2, "1"), sig)
    with pytest.raises(OperationError):
        ops.create_net(doc.design, "sig")
    with pytest.raises(OperationError):
        ops.create_net(doc.design, "a b")
    other, changes = ops.connect_pads(doc.design, (r1, "1"), (r2, "2"))
    doc.execute("Connect", changes)
    assert doc.design.objects[r1].net_of("1") == other == doc.design.objects[r2].net_of("2")
    with pytest.raises(OperationError):
        ops.connect_pads(doc.design, (r1, "1"), (r1, "2"))
    doc.execute("Merge", ops.merge_nets(doc.design, sig, other))
    assert [n.id for n in doc.design.nets] == [sig]
    assert doc.design.objects[r1].net_of("1") == sig
    doc.execute("Delete", ops.delete(doc.design, [sig]))
    assert not doc.design.nets and doc.design.objects[t].net is None and not doc.design.objects[r1].pad_nets


def test_assigning_a_pad_adopts_loose_copper():
    doc = Document(Board())
    r1, r2 = place(doc, "R_0805", 10, 10), place(doc, "R_0805", 20, 10)
    t = trace(doc, center(doc, r1, "2"), center(doc, r2, "1"))
    _, changes = ops.connect_pads(doc.design, (r1, "2"), (r2, "1"))
    doc.execute("Connect", changes)
    assert doc.design.objects[t].net == doc.design.nets[0].id


def test_outline_and_via_validation():
    with pytest.raises(OperationError):
        ops.set_outline([(0, 0), (10, 10), (10, 0), (0, 10)])
    with pytest.raises(OperationError):
        ops.set_outline(ops.rectangle((0, 0), (0, 10)))
    with pytest.raises(OperationError):
        ops.add_via((0, 0), mm(0.4), mm(0.4), None)


# -- connectivity --------------------------------------------------------------


def test_route_through_a_via():
    doc, r1, r2, sig = two_resistors()
    conn = analyse(doc.design)
    assert len(conn.rats) == 1 and {conn.rats[0].a, conn.rats[0].b} == {center(doc, r1, "2"), center(doc, r2, "1")}
    mid = (mm(15), mm(10))
    trace(doc, center(doc, r1, "2"), mid, sig)
    trace(doc, mid, center(doc, r2, "1"), sig, Layer.BOTTOM)
    assert len(analyse(doc.design).rats) == 1  # layers are not joined, and r2 is on top
    _, changes = ops.add_via(mid, mm(0.8), mm(0.4), sig)
    doc.execute("Via", changes)
    assert len(analyse(doc.design).rats) == 1
    doc.execute("Flip", {r2: replace(doc.design.objects[r2], side=Layer.BOTTOM, rotation=180.0)})
    assert not analyse(doc.design).rats


def test_shorts():
    doc, r1, r2, sig = two_resistors()
    other = net(doc, "OTHER")
    doc.execute("Assign", ops.assign_pads(doc.design, [(r2, "2")], other))
    trace(doc, center(doc, r1, "2"), center(doc, r2, "2"), sig)  # runs over both pads of R2
    conn = analyse(doc.design)
    assert [set(s.nets) for s in conn.shorts] == [{sig, other}]
    assert "R2.2" in conn.shorts[0].labels


def test_short_through_copper_without_net():
    doc, r1, r2, sig = two_resistors()
    other = net(doc, "OTHER")
    doc.execute("Assign", ops.assign_pads(doc.design, [(r1, "1")], other))
    mid = (mm(9), mm(14))
    trace(doc, center(doc, r1, "1"), mid)
    assert not analyse(doc.design).shorts
    trace(doc, mid, center(doc, r2, "1"))
    conn = analyse(doc.design)
    assert len(conn.shorts) == 1 and set(conn.shorts[0].nets) == {sig, other}


def test_loose_copper_can_complete_a_net():
    doc, r1, r2, _ = two_resistors()
    trace(doc, center(doc, r1, "2"), center(doc, r2, "1"))
    conn = analyse(doc.design)
    assert not conn.rats and not conn.shorts and not conn.unassigned


def test_rats_form_a_spanning_tree():
    doc = Document(Board())
    parts = [place(doc, "R_0603", x, y) for x, y in ((0, 0), (10, 0), (20, 0), (20, 30), (50, 5))]
    gnd = net(doc, "GND")
    doc.execute("Assign", ops.assign_pads(doc.design, [(p, "1") for p in parts], gnd))
    conn = analyse(doc.design)
    assert conn.nets[gnd].missing == 4 and conn.nets[gnd].pads == 5
    total = sum(math.dist(r.a, r.b) for r in conn.rats)
    assert total == pytest.approx(mm(10 + 10 + 30) + math.dist((mm(20), 0), (mm(50), mm(5))))


def test_pads_with_the_same_number_are_one_terminal_but_still_need_copper():
    doc = Document(Board())
    reg = place(doc, "SOT-223", 0, 0)
    out = net(doc, "OUT")
    doc.execute("Assign", ops.assign_pads(doc.design, [(reg, "2")], out))
    conn = analyse(doc.design)
    assert conn.nets[out].pads == 1 and conn.nets[out].missing == 1


def test_example_is_complete():
    board = build_example().board
    conn = analyse(board)
    assert not conn.rats and not conn.shorts and not conn.unassigned
    assert run_drc(board).issues == []
    assert board.vias and {t.layer for t in board.traces} == set(SIDES)
    items = copper_items(board)
    gap = min(a.shape.distance(b.shape) for a in items for b in items if a.net != b.net and a.layers & b.layers)
    assert gap >= mm(0.3)
    unrouted = analyse(build_example(routed=False).board)
    assert len(unrouted.rats) == sum(s.pads - 1 for s in unrouted.nets.values())


# -- checks --------------------------------------------------------------------


def codes(doc: Document) -> set[str]:
    return {i.code for i in run_drc(doc.design).issues} - {"pad-open", "trace-end", "silk-edge"}


def test_issue_messages():
    doc, r1, r2, _ = two_resistors()
    assert codes(doc) == {"outline-missing", "unrouted"}
    doc.execute("Outline", ops.set_outline(ops.rectangle((0, 0), (mm(20), mm(20)))))
    assert "outside-board" in codes(doc)  # R2 sits on the edge
    doc.execute("Move", ops.move(doc.design, [r2], mm(-4), 0))
    assert codes(doc) == {"unrouted"}
    doc.execute("Ref", {r2: replace(doc.design.objects[r2], ref="R1")})
    assert "duplicate-reference" in codes(doc)
    trace(doc, center(doc, r1, "1"), (mm(5), mm(25)))
    assert "outside-board" in codes(doc)


def test_part_in_a_notch_is_outside():
    doc = Document(Board())
    place(doc, "R_0402", 5, 8)
    doc.execute("Outline", ops.set_outline([(0, 0), (mm(10), 0), (mm(10), mm(10)), (mm(5), mm(2)), (0, mm(10))]))
    assert codes(doc) == {"outside-board"}


# -- routing helpers -----------------------------------------------------------


def test_corner_paths():
    a, b = (0, 0), (100, 30)
    assert corner_path(a, b, CornerMode.DIAGONAL) == [a, (70, 0), b]
    assert corner_path(a, b, CornerMode.DIAGONAL, swap=True) == [a, (30, 30), b]
    assert corner_path(a, b, CornerMode.RIGHT_ANGLE) == [a, (100, 0), b]
    assert corner_path(a, b, CornerMode.FREE) == [a, b]
    assert corner_path(a, (50, -50), CornerMode.DIAGONAL) == [a, (50, -50)]
    assert corner_path(a, a, CornerMode.DIAGONAL) == [a]


def test_obstacles():
    doc, _, r2, sig = two_resistors()
    other = net(doc, "OTHER")
    doc.execute("Assign", ops.assign_pads(doc.design, [(r2, "2")], other))
    place(doc, "MountingHole_M3", 40, 40)
    obstacles = ObstacleMap(doc.design)
    over_r2 = Shape(((mm(15), mm(10)), (mm(30), mm(10))), mm(0.1))
    hit = obstacles.blocking(over_r2, {Layer.TOP}, sig)
    assert hit and hit.label == "R2.2" and hit.net == other
    assert obstacles.blocking(over_r2, {Layer.BOTTOM}, sig) is None
    assert obstacles.blocking(Shape(((mm(40), mm(40)),), 1), {Layer.TOP}, None)


# -- project files -------------------------------------------------------------


def test_save_and_reopen_is_lossless(tmp_path):
    original = build_example()
    path = tmp_path / "نموذج board" / "blinker.cforge"
    project.save(original, path)
    loaded = project.load(path)
    assert loaded.board.objects == original.board.objects
    assert (loaded.id, loaded.created, loaded.editor) == (original.id, original.created, original.editor)
    assert analyse(loaded.board).nets == analyse(original.board).nets
    project.save(loaded, path)
    assert path.with_name("blinker.cforge.bak").exists()
    assert not list(path.parent.glob("*.tmp"))


def test_modified_footprints_with_one_name_stay_distinct():
    doc = Document(Board())
    a, b = place(doc, "R_0805", 0, 0), place(doc, "R_0805", 10, 0)
    comp = doc.design.objects[b]
    assert isinstance(comp, Component)
    doc.execute("Edit", {b: replace(comp, footprint=replace(comp.footprint, description="changed"))})
    loaded = project.from_dict(project.to_dict(project.Project(doc.design)))
    assert loaded.board.objects[a].footprint.description != "changed"
    assert loaded.board.objects[b].footprint.description == "changed"


def _broken(edit):
    raw = json.loads(json.dumps(project.to_dict(build_example())))
    edit(raw)
    return raw


@pytest.mark.parametrize(
    "edit",
    [
        lambda r: r.update(format="other"),
        lambda r: r.update(format_version=99),
        lambda r: r.update(format_version="1"),
        lambda r: r.pop("board"),
        lambda r: r["board"].pop("vias"),
        lambda r: r["board"]["traces"][0].update(net="nope"),
        lambda r: r["board"]["traces"][0].update(net=["x"]),
        lambda r: r["board"]["traces"][0].update(width=-5),
        lambda r: r["board"]["traces"][0].update(layer="inner"),
        lambda r: r["board"]["traces"][0].update(start=[1.5, 2]),
        lambda r: r["board"]["components"][0].update(footprint="nope"),
        lambda r: r["board"]["components"][0].update(rotation="x"),
        lambda r: r["board"]["components"][0]["pad_nets"].update({"77": "x"}),
        lambda r: r["board"]["components"][0].update(id=r["board"]["components"][1]["id"]),
        lambda r: r["board"]["vias"][0].update(drill=10**7),
        lambda r: r["board"].update(outline=[[0, 0]]),
        lambda r: r["board"].update(nets=None),
    ],
)
def test_damaged_files_are_refused_with_a_message(edit):
    with pytest.raises(project.ProjectError) as error:
        project.from_dict(_broken(edit))
    assert str(error.value)


def test_unreadable_files(tmp_path):
    path = tmp_path / "x.cforge"
    for content in (b"", b"not json", b"[1, 2]", b"\xff\xfe\x00"):
        path.write_bytes(content)
        with pytest.raises(project.ProjectError):
            project.load(path)
    with pytest.raises(project.ProjectError):
        project.load(tmp_path / "missing.cforge")


def test_failed_save_leaves_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "x.cforge"
    project.save(build_example(), path)
    good = path.read_bytes()

    def fail(*_args):
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("circuitforge.core.project.os.replace", fail)
    with pytest.raises(project.ProjectError):
        project.save(project.Project(), path)
    assert path.read_bytes() == good
    assert not list(tmp_path.glob(".*tmp"))


def test_via_type_is_preserved():
    board = build_example().board
    via = next(o for o in board.objects.values() if isinstance(o, Via))
    assert project.from_dict(project.to_dict(project.Project(board))).board.objects[via.id] == via


def test_core_does_not_depend_on_qt():
    folder = Path(project.__file__).parent
    assert not [f.name for f in folder.glob("*.py") if "PySide6" in f.read_text(encoding="utf-8")]


def test_shipped_example_file_opens():
    path = Path(__file__).parent.parent / "examples" / "555-led-blinker.cforge"
    board = project.load(path).board
    assert run_drc(board).issues == [] and len(board.traces) == len(build_example().board.traces)
