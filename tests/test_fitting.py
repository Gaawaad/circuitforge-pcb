"""A board edge that follows the parts, and leaves out what nothing uses."""

from __future__ import annotations

import math
import random

import pytest
from test_ai_edits import example, one  # noqa: F401
from test_ui import app, ui  # noqa: F401

from circuitforge.ai.commands import asks_for_edit
from circuitforge.core import examples, ops
from circuitforge.core.drc import run_drc
from circuitforge.core.fitting import fit_board, fit_changes
from circuitforge.core.geometry import Shape, bbox_of, edges, polygon_area, polygon_problem, segment_distance
from circuitforge.core.library import builtin_library
from circuitforge.core.model import Board, Layer, Trace, Via, Zone
from circuitforge.core.ops import OperationError
from circuitforge.core.units import mm
from circuitforge.ui.fit_dialog import FitBoardDialog

LIB = builtin_library()


def board_of(*parts, size=(80, 60)) -> Board:
    """Parts as (footprint, x, y, turn) on a rectangular board."""
    board = Board()
    if size:
        board.apply(ops.set_outline(ops.rectangle((0, 0), (mm(size[0]), mm(size[1])))))
    for name, x, y, *turn in parts:
        key, changes = ops.add_component(board, LIB[name], (mm(x), mm(y)))
        board.apply(changes)
        if turn:
            board.apply(ops.rotate(board, [key], turn[0]))
    return board


def shapes(board):
    """All that has to keep its distance."""
    for comp in board.components:
        yield Shape(comp.courtyard())
        yield from (p.shape for p in board.pads(comp))
    for obj in board.objects.values():
        if isinstance(obj, (Trace, Via)):
            yield obj.shape()


def least_gap(board) -> float:
    rim = board.rim
    sides = [Shape(side) for side in edges(rim.outer)]
    found = list(shapes(board))
    assert all(rim.contains(p) for s in found for p in s.points)
    return min(s.distance(side) for s in found for side in sides)


def near(corners):
    return [(round(x / 1e6, 1), round(y / 1e6, 1)) for x, y in corners]


def test_an_l_is_cut_out_of_a_rectangle():
    board = board_of(("R_0805", 10, 10), ("R_0805", 60, 10), ("R_0805", 10, 50))
    fit = fit_board(board, mm(2))
    assert len(fit.corners) == 6 and fit.after < 0.4 * fit.before
    board.apply(fit_changes(board, fit))
    assert mm(2) <= least_gap(board) <= mm(2.5)
    box = fit_board(board, mm(2), follow=False)
    assert len(box.corners) == 4 and bbox_of(box.corners) == bbox_of(fit.corners) and not box.cuts


def test_the_board_stays_in_one_piece_with_a_bridge():
    board = board_of(("SOIC-8", 10, 20), ("SOIC-8", 70, 20))
    fit = fit_board(board, mm(1), smallest=mm(4))
    assert polygon_problem(fit.corners) is None and fit.cuts
    across = [segment_distance(a, b, c, d) for a, b in edges(fit.corners) for c, d in edges(fit.corners)]
    assert min(d for d in across if d) >= mm(4) - 10
    board.apply(fit_changes(board, fit))
    assert least_gap(board) >= mm(1)


@pytest.mark.parametrize("seed", range(6))
def test_everything_keeps_its_distance(seed):
    rng = random.Random(seed)
    names = ("R_0805", "SOIC-8", "LED_THT_D5.0", "SOT-23", "MountingHole_M3")
    parts = [(rng.choice(names), rng.uniform(5, 90), rng.uniform(5, 70), rng.choice((0, 30, 45, 90))) for _ in range(9)]
    board = board_of(*parts, size=(100, 80))
    for i in range(4):
        ends = [(mm(rng.uniform(5, 95)), mm(rng.uniform(5, 75))) for _ in range(2)]
        board.apply({f"t{i}": Trace(f"t{i}", Layer.TOP, *ends, mm(0.5))})
    hole = ops.rectangle((mm(40), mm(30)), (mm(48), mm(36)))
    board.apply(ops.add_cutout(hole)[1])
    margin, smallest = mm(rng.choice((1, 2, 3.3))), mm(rng.choice((4, 8)))
    before = {i.key for i in run_drc(board).issues}
    fit = fit_board(board, margin, 0, smallest)
    assert polygon_problem(fit.corners) is None and polygon_area(fit.corners) > 0
    assert all(math.dist(a, b) >= smallest for a, b in edges(fit.corners))
    board.apply(fit_changes(board, fit))
    assert least_gap(board) >= margin
    assert not [i.text for i in run_drc(board).issues if i.key not in before]


def test_curves_do_not_come_too_close():
    board = board_of(("MountingHole_M3", 10, 10), ("MountingHole_M3", 60, 40))
    fit = fit_board(board, mm(1), mm(10))
    assert max(fit.radii) > min(fit.radii) > 0
    board.apply(fit_changes(board, fit))
    assert least_gap(board) >= board.rules.limits.edge_clearance


@pytest.mark.parametrize("key", [e.key for e in examples.EXAMPLES])
def test_examples_have_no_new_problems(key):
    board = examples.open_example(key).board
    before = {i.key for i in run_drc(board).issues}
    board.apply(fit_changes(board, fit_board(board, mm(1.5), mm(2))))
    assert not [i.text for i in run_drc(board).issues if i.key not in before]


def test_a_connector_over_the_edge_stays_there():
    board = board_of(("R_0805", 30, 30), size=None)
    key, changes = ops.add_component(board, LIB["PinHeader_1x02_P2.54"], (mm(10), mm(30)))
    board.apply(changes)
    x0, y0, _x1, y1 = bbox_of(board.objects[key].courtyard())
    left = x0 + 200_000
    board.apply(ops.set_outline(ops.rectangle((left, y0 - mm(20)), (mm(90), y1 + mm(20)))))
    fit = fit_board(board, mm(2), follow=False)
    assert bbox_of(fit.corners)[0] == left and bbox_of(fit.corners)[2] < mm(40)


def test_zones():
    board = board_of(("R_0805", 10, 10), ("R_0805", 30, 10))
    ground = ops.board_zone(board, Layer.BOTTOM, None)
    board.apply(ground[1])
    board.apply({"cool": Zone("cool", Layer.TOP, ops.rectangle((mm(20), mm(20)), (mm(30), mm(30))), None)})
    fit = fit_board(board, mm(2))
    assert bbox_of(fit.corners)[3] == mm(32)  # the small area is there on purpose
    board.apply(fit_changes(board, fit))
    assert board.objects[ground[0]].points == fit.corners
    # A ground area under the parts does not hold the edge, however large the board around it is.
    board = board_of(("R_0805", 10, 10), ("R_0805", 30, 10), size=(200, 200))
    board.apply({"gnd": Zone("gnd", Layer.TOP, ops.rectangle((0, 0), (mm(60), mm(60))), None)})
    assert bbox_of(fit_board(board, mm(2)).corners)[3] < mm(20)


def test_nothing_to_fit():
    with pytest.raises(OperationError, match="no parts"):
        fit_board(board_of(), mm(2))
    with pytest.raises(OperationError, match="not usable"):
        fit_board(board_of(("R_0805", 10, 10)), -1)


def test_the_dialog_shows_and_makes_it(ui):  # noqa: F811
    ui.state.run("board", ops.set_outline(ops.rectangle((0, 0), (mm(90), mm(70)))))
    dialog = FitBoardDialog(ui.state, ui.w.colors)
    ok = dialog.buttons.button(dialog.buttons.StandardButton.Ok)
    assert not ok.isEnabled() and "no parts" in dialog.note.text()
    for x, y in ((10, 10), (60, 10), (10, 50)):
        ui.place("R_0805", x, y)
    dialog = FitBoardDialog(ui.state, ui.w.colors)
    ok = dialog.buttons.button(dialog.buttons.StandardButton.Ok)
    assert "% less" in dialog.note.text() and dialog.after.board.outline.corners == dialog.fit.corners
    assert len(ui.board.outline.corners) == 4  # nothing has changed yet
    dialog.margin.setText("x")
    dialog.refresh()
    assert not ok.isEnabled()
    dialog.margin.setText("3")
    dialog.refresh()
    assert ui.state.run("fit", dialog.changes) and len(ui.board.outline.corners) > 4
    ui.state.undo()
    assert len(ui.board.outline.corners) == 4
    dialog.kind.setCurrentIndex(1)
    assert not dialog.form.isRowVisible(dialog.smallest) and not dialog.fit.cuts


def test_the_assistant_can_do_it(one):  # noqa: F811
    assert asks_for_edit("fit the board to the components") and asks_for_edit("Please shrink the board")
    done = one("fit_board", settings=("margin=1.5",))
    assert len(done.after.outline.corners) > 4 and "cut away" in done.steps[0].text
    assert len(one("fit_board", value="rectangle").after.outline.corners) == 4
    assert "margin" in one("fit_board", settings=("width=3",))
