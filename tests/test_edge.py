"""Rounded corners and cut-outs: their geometry, and everything that has to respect them."""

from __future__ import annotations

import json
import math
import random
from dataclasses import replace

import pytest

from circuitforge.core import ops, project
from circuitforge.core.autoroute import route_missing
from circuitforge.core.connectivity import analyse
from circuitforge.core.drc import run_drc
from circuitforge.core.edge import circle, fitted, rounded, slot, with_curves
from circuitforge.core.fabrication import Fab, layer_art
from circuitforge.core.geometry import Shape, bbox_of, point_in_polygon, polygon_area
from circuitforge.core.gerber_set import board_rings
from circuitforge.core.library import builtin_library
from circuitforge.core.model import Board, Cutout, Layer, Net, Outline, Trace, Via
from circuitforge.core.ops import OperationError
from circuitforge.core.placing import find_spot
from circuitforge.core.units import mm
from circuitforge.core.zones import fill_board

SQUARE = ops.rectangle((0, 0), (mm(40), mm(30)))


def board_with(*changes) -> Board:
    board = Board()
    board.apply(ops.set_outline(SQUARE))
    for change in changes:
        board.apply(change)
    return board


def codes(board) -> set[str]:
    return {i.code for i in run_drc(board).issues}


# -- geometry ------------------------------------------------------------------


def test_rounded_corners_have_the_right_size():
    points = rounded(SQUARE, (mm(5), 0, 0, mm(2)))
    assert bbox_of(points) == bbox_of(SQUARE)
    missing = polygon_area(SQUARE) - polygon_area(points)
    assert missing == pytest.approx((1 - math.pi / 4) * (mm(5) ** 2 + mm(2) ** 2), rel=5e-3)
    assert all(math.dist(p, (mm(5), mm(5))) == pytest.approx(mm(5), abs=2) for p in points if max(p) < mm(5))
    assert (mm(40), 0) in points and rounded(SQUARE, ()) == SQUARE


def test_corners_without_room_get_smaller():
    assert max(fitted(SQUARE, (mm(100),) * 4)) <= mm(15) + 1
    points = rounded(SQUARE, (mm(100),) * 4)
    assert len(points) > 20 and bbox_of(points) == bbox_of(SQUARE)
    lopsided = fitted(SQUARE, (mm(3), mm(29), 0, 0))
    assert lopsided[0] + lopsided[1] <= mm(40) and lopsided[0] == pytest.approx(mm(3))


def test_inner_corners_are_rounded_outwards():
    corner = ((0, 0), (mm(20), 0), (mm(20), mm(10)), (mm(10), mm(10)), (mm(10), mm(20)), (0, mm(20)))
    points = rounded(corner, (0, 0, 0, mm(4), 0, 0))
    assert polygon_area(points) - polygon_area(corner) == pytest.approx((1 - math.pi / 4) * mm(4) ** 2, rel=5e-3)


def test_circles_and_slots():
    points = rounded(*circle((mm(3), mm(4)), mm(2)))
    assert all(math.dist(p, (mm(3), mm(4))) == pytest.approx(mm(2), abs=2) for p in points)
    assert Cutout("c", *circle((0, 0), mm(2))).is_circle and not Outline(SQUARE).is_circle
    corners, radii = slot((0, 0), (mm(6), mm(8)), mm(2))
    ring = rounded(corners, radii)
    assert abs(polygon_area(ring)) == pytest.approx(mm(10) * mm(2) + math.pi * mm(1) ** 2, rel=2e-3)
    line = Shape(((0, 0), (mm(6), mm(8))), mm(1))
    assert all(abs(math.dist(p, _nearest(p, *line.points)) - mm(1)) < 2_500 for p in ring)


def _nearest(p, a, b):
    t = ((p[0] - a[0]) * (b[0] - a[0]) + (p[1] - a[1]) * (b[1] - a[1])) / math.dist(a, b) ** 2
    t = max(0.0, min(1.0, t))
    return (a[0] + t * (b[0] - a[0]), a[1] + t * (b[1] - a[1]))


def test_curves_of_other_programs_become_round_corners():
    """Whatever is drawn as short lines comes back as few corners that draw the same line."""
    shapes = [
        (SQUARE, (mm(5),) * 4),
        (SQUARE, (mm(5), 0, mm(3), 0)),
        slot((mm(1), mm(1)), (mm(9), mm(4)), mm(3)),
        circle((mm(7), mm(7)), mm(3)),
        (((0, 0), (mm(20), 0), (mm(20), mm(10)), (mm(10), mm(10)), (mm(10), mm(20)), (0, mm(20))), (mm(1),) * 6),
    ]
    for corners, radii in shapes:
        points = rounded(corners, radii)
        for start in (0, 3, len(points) // 2):
            found, sizes = with_curves(points[start:] + points[:start])
            assert len(found) <= 2 * len(corners), (corners, len(found))
            assert polygon_area(rounded(found, sizes)) == pytest.approx(polygon_area(points), rel=1e-4)
            assert bbox_of(rounded(found, sizes)) == pytest.approx(bbox_of(points), abs=20)


def test_lines_that_are_no_curves_stay_as_they_are():
    rng = random.Random(4)
    for _ in range(200):
        n = rng.randint(3, 30)
        turns = sorted(rng.uniform(0, 2 * math.pi) for _ in range(n))
        points = tuple(
            (round(rng.uniform(3e6, 9e6) * math.cos(t)), round(rng.uniform(3e6, 9e6) * math.sin(t))) for t in turns
        )
        found, radii = with_curves(points)
        if not radii:
            assert found == points
        else:
            assert polygon_area(rounded(found, radii)) == pytest.approx(polygon_area(points), rel=0.02)
    octagon = tuple(
        (round(mm(5) * math.cos(k * math.pi / 4)), round(mm(5) * math.sin(k * math.pi / 4))) for k in range(8)
    )
    assert with_curves(octagon) == (octagon, ())


# -- editing and saving --------------------------------------------------------


def test_editing_the_edge():
    board = board_with(ops.set_outline(SQUARE, (mm(3),) * 4))
    key, change = ops.add_cutout(*slot((mm(10), mm(10)), (mm(20), mm(10)), mm(2)))
    board.apply(change)
    board.apply(ops.resize(board, key, mm(20), mm(4)))
    assert board.objects[key].radii == (mm(2),) * 4  # the ends stay half circles
    board.apply(ops.resize(board, "outline", mm(50), mm(30)))
    assert board.outline.radii == (mm(3),) * 4 and board.bbox(["outline"]) == (0, 0, mm(50), mm(30))
    board.apply(ops.round_corners(board, "outline", 0, {1}))
    assert board.outline.radii == (mm(3), 0, mm(3), mm(3))
    board.apply(ops.move(board, [key], mm(1), 0))
    board.apply(ops.rotate(board, [key], 90))
    assert board.bbox([key])[3] - board.bbox([key])[1] == mm(20)
    assert len(ops.duplicate(board, [key], mm(5), 0)) == 1 and ops.delete(board, [key]) == {key: None}
    with pytest.raises(OperationError, match="cut-out"):
        ops.add_cutout([(0, 0), (10, 10), (10, 0), (0, 10)])
    with pytest.raises(OperationError, match="negative"):
        ops.round_corners(board, "outline", -1)
    with pytest.raises(OperationError, match="no parts"):
        ops.outline_around(board, mm(5))


def test_saving_keeps_corners_and_cutouts(tmp_path):
    made = project.Project()
    made.board.apply(ops.set_outline(SQUARE, (mm(3), 0, 0, 0)))
    made.board.apply(ops.add_cutout(*circle((mm(9), mm(9)), mm(2)))[1])
    path = tmp_path / "a.cforge"
    project.save(made, path)
    again = project.load(path)
    assert again.board.objects == made.board.objects
    raw = json.loads(path.read_text("utf-8"))
    raw["board"]["cutouts"][0]["radii"] = [1]
    with pytest.raises(project.ProjectError, match="without a radius"):
        project.loads(json.dumps(raw))


# -- everything that respects the edge -----------------------------------------


def test_copper_keeps_away_from_cutouts_and_round_corners():
    gnd = Net("gnd", "GND")
    board = board_with(
        {"gnd": gnd},
        ops.set_outline(SQUARE, (mm(8),) * 4),
        ops.add_cutout(*slot((mm(15), mm(15)), (mm(25), mm(15)), mm(3)))[1],
        ops.add_cutout(tuple(reversed(ops.rectangle((mm(5), mm(20)), (mm(9), mm(24))))))[1],  # turns the other way
        {"v": Via("v", (mm(20), mm(25)), mm(1), mm(0.4), "gnd")},
    )
    board.apply(ops.board_zone(board, Layer.TOP, "gnd")[1])
    (fill,) = fill_board(board).values()
    (piece,) = fill.pieces
    need = board.rules.limits.edge_clearance
    assert len(piece.holes) == 2
    for ring in piece.rings():
        for p in ring:
            assert board.rim.contains(p) and board.rim.gap(Shape((p,)), need)[0] >= need - 500
    assert not piece.contains((mm(1), mm(1))) and not piece.contains((mm(20), mm(15)))


def test_copper_and_markings_in_a_cutout_are_reported():
    r1 = ops.add_component(Board(), builtin_library()["R_0805"], (mm(20), mm(15)))[1]
    hole = ops.add_cutout(ops.rectangle((mm(20.6), mm(14)), (mm(24), mm(16))))[1]
    near = {"t": Trace("t", Layer.TOP, (mm(5), mm(13.8)), (mm(23), mm(13.8)), mm(0.2))}
    board = board_with(r1, hole)
    (issue,) = [i for i in run_drc(board).issues if i.code == "outside-board"]
    assert "R1 reaches into a cut-out" in issue.text
    assert "silk-edge" in codes(board_with(r1, ops.add_cutout(ops.rectangle((mm(18), mm(16)), (mm(22), mm(18))))[1]))
    assert "edge-clearance" in codes(board_with(hole, near))
    assert "outside-board" in codes(board_with(hole, {"v": Via("v", (mm(22), mm(15)), mm(0.6), mm(0.3))}))
    assert not codes(board_with(hole)) - {"unrouted"}


def test_copper_in_a_cut_off_corner_is_reported():
    via = {"v": Via("v", (mm(1), mm(1)), mm(0.6), mm(0.3))}
    assert "outside-board" not in codes(board_with(via))
    assert "outside-board" in codes(board_with(via, ops.set_outline(SQUARE, (mm(8),) * 4)))


@pytest.mark.parametrize(
    ("ring", "words"),
    [
        (ops.rectangle((mm(35), mm(5)), (mm(45), mm(9))), "reaches the board edge"),
        (ops.rectangle((mm(50), mm(5)), (mm(55), mm(9))), "outside the board"),
        (((mm(5), mm(5)), (mm(9), mm(9)), (mm(9), mm(5)), (mm(5), mm(9))), "cross"),
        (ops.rectangle((mm(12), mm(12)), (mm(13), mm(13))), "overlap"),
        (ops.rectangle((mm(18), mm(12)), (mm(23), mm(13))), "overlap"),
    ],
)
def test_cutouts_that_cannot_be_made(ring, words):
    board = board_with(ops.add_cutout(ops.rectangle((mm(10), mm(10)), (mm(20), mm(20))))[1])
    board.apply({"bad": Cutout("bad", ring)})
    (issue,) = [i for i in run_drc(board).issues if i.code == "cutout-invalid"]
    assert words in issue.text and "bad" in issue.objects


def test_traces_go_around_a_cutout():
    r = builtin_library()["R_0805"]
    board = board_with(ops.add_cutout(ops.rectangle((mm(18), mm(3)), (mm(22), mm(27))))[1])
    ends = []
    for x in (8, 32):
        key, change = ops.add_component(board, r, (mm(x), mm(15)))
        board.apply(change)
        ends.append((key, "1"))
    board.apply(ops.connect_pads(board, *ends)[1])
    board.apply(route_missing(board).changes)
    assert not analyse(board).rats
    assert not codes(board) & {"edge-clearance", "outside-board", "unrouted"}


def test_parts_are_not_placed_over_a_cutout():
    board = board_with(ops.add_cutout(ops.rectangle((mm(10), mm(5)), (mm(30), mm(25))))[1])
    _, change = ops.add_component(board, builtin_library()["R_0805"], (mm(20), mm(15)))
    (comp,) = change.values()
    spot = find_spot(board, comp, (mm(20), mm(15)))
    assert spot and not board.rim.over_cutout(replace(comp, position=spot).courtyard())


def test_production_files_hold_every_edge():
    board = board_with(ops.set_outline(SQUARE, (mm(5),) * 4), ops.add_cutout(*circle((mm(20), mm(15)), mm(4)))[1])
    lines = [item.shape.points for item in layer_art(board, Fab.PROFILE).items]
    starts, ends = [a for a, _ in lines], [b for _, b in lines]
    assert sorted(starts) == sorted(ends)  # closed
    assert len(starts) == len(board.outline.points) + len(board.cutouts[0].points)
    assert len(board_rings(board, Fab.PROFILE)) == 4  # two lines, each with an inner and an outer side


def test_a_point_on_the_edge_of_a_cutout_is_on_the_board():
    board = board_with(ops.add_cutout(ops.rectangle((mm(10), mm(10)), (mm(20), mm(20))))[1])
    assert board.rim.contains((mm(10), mm(15))) and not board.rim.contains((mm(10) + 1, mm(15)))
    assert not board.rim.contains((-1, 0)) and point_in_polygon((0, 0), board.rim.outer)
