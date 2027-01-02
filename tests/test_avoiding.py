"""Traces that are drawn by hand go around obstacles."""

from __future__ import annotations

import random
import time

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication
from test_ui import app, ui  # noqa: F401

from circuitforge.core import ops
from circuitforge.core.autoroute import without_copper
from circuitforge.core.avoiding import Avoider, Search, Surroundings
from circuitforge.core.checks import Severity
from circuitforge.core.corners import is_odd, is_sharp
from circuitforge.core.drc import run_drc
from circuitforge.core.example import build_example
from circuitforge.core.geometry import Shape, dist
from circuitforge.core.model import Board, Layer, Trace, Via, new_id
from circuitforge.core.routing import CornerMode, ObstacleMap, path_shapes
from circuitforge.core.units import mil, mm

TOP, BOTTOM = Layer.TOP, Layer.BOTTOM
WIDTH = mm(0.25)


def pairs(line):
    return list(zip(line, line[1:], strict=False))


def check(board, net, line, width=WIDTH, layer=TOP):
    """Measured by other code than the one that found the way."""
    around = ObstacleMap(board)
    edge = board.rules.limits.edge_clearance
    for shape in path_shapes(line, width):
        assert not around.blocking(shape, {layer}, net)
        assert not around.crowding(shape, {layer}, net)
        assert not board.rim or board.rim.gap(shape, edge)[0] >= edge - 500


@pytest.fixture
def walls():
    """A board with two nets: a wall of one, and nothing yet of the other."""
    board = Board()
    board.apply(ops.set_outline(ops.rectangle((0, 0), (mm(40), mm(30)))))
    board.apply(ops.create_net(board, "A")[1])
    board.apply(ops.create_net(board, "WALL")[1])

    def wall(a, b, layer=TOP, net="WALL"):
        owner = board.net_by_name(net).id if net else None
        trace = Trace(new_id("trc"), layer, (mm(a[0]), mm(a[1])), (mm(b[0]), mm(b[1])), mm(0.3), owner)
        board.apply({trace.id: trace})

    return board, board.net_by_name("A").id, wall


def find(board, net, a, b, mode=CornerMode.DIAGONAL, width=WIDTH, seconds=5.0):
    a, b = (mm(a[0]), mm(a[1])), (mm(b[0]), mm(b[1]))
    return Avoider(Surroundings(board, net), width, (TOP,), (a, b)).way(a, b, mode, seconds=seconds)


@pytest.mark.parametrize("mode", list(CornerMode))
def test_around_a_wall_at_the_distance_of_the_rules(walls, mode):
    board, net, wall = walls
    wall((20, 5), (20, 20))
    line = find(board, net, (10, 15), (30, 15), mode)
    check(board, net, line)
    gap = min(s.distance(board.traces[0].shape()) for s in path_shapes(line, WIDTH))
    assert gap == pytest.approx(board.rules.limits.clearance, abs=1000)  # not further away than needed
    assert max(y for _, y in line) < mm(21)  # over the end that is closer
    if mode is CornerMode.DIAGONAL:
        assert not any(is_odd(p, q) for p, q in pairs(line))
        assert not any(is_sharp(*corner) for corner in zip(line, line[1:], line[2:], strict=False))
    if mode is CornerMode.RIGHT_ANGLE:
        assert all(p[0] == q[0] or p[1] == q[1] for p, q in pairs(line))


def test_out_of_a_dead_end_and_not_through_a_closed_ring(walls):
    board, net, wall = walls
    for a, b in (((15, 8), (25, 8)), ((25, 8), (25, 22)), ((25, 22), (15, 22))):
        wall(a, b)
    line = find(board, net, (20, 15), (35, 15))
    check(board, net, line)
    wall((15, 22), (15, 8))
    began = time.perf_counter()
    assert find(board, net, (20, 15), (35, 15)) is None
    assert time.perf_counter() - began < 2
    assert find(board, net, (20, 15), (22, 15))  # inside it there is room


def test_other_layers_and_own_copper_are_no_obstacles(walls):
    board, net, wall = walls
    wall((20, 5), (20, 20), BOTTOM)
    wall((22, 5), (22, 20), net="A")
    assert len(find(board, net, (10, 15), (30, 15))) == 2
    wall((24, 5), (24, 20), net=None)  # copper without a net could belong to anything
    assert len(find(board, net, (10, 15), (30, 15))) > 2


def test_around_a_cutout_and_within_the_board(walls):
    board, net, _ = walls
    board.apply(ops.add_cutout(ops.rectangle((mm(15), mm(-5)), (mm(25), mm(20))))[1])
    line = find(board, net, (5, 10), (35, 10))
    assert line
    check(board, net, line)
    assert all(board.rim.contains(p) for p in line)


def test_ways_on_a_real_board_keep_the_rules():
    """Each net of the example is drawn again with its other copper in place."""
    full = build_example().board
    rng, found = random.Random(3), 0
    for net in full.nets:
        board = without_copper(full, [net.id])
        pads = [p for p in board.all_pads() if p.net == net.id and TOP in p.layers]
        a, b = (p.center for p in rng.sample(pads, 2))
        line = Avoider(Surroundings(board, net.id), WIDTH, (TOP,), (a, b)).way(a, b, CornerMode.DIAGONAL, seconds=5)
        if line:
            found += 1
            check(board, net.id, line)
            assert (line[0], line[-1]) == (a, b)
    assert found >= 6


def test_a_search_goes_on_where_it_stopped(walls):
    board, net, wall = walls
    for x in range(8, 32, 2):  # a long way in zigzag
        wall((x, 0.5 if x % 4 else 3), (x, 27 if x % 4 else 29.5))
    a, b = (mm(5), mm(15)), (mm(35), mm(15))
    room = Avoider(Surroundings(board, net), WIDTH, (TOP,), (a, b))
    search, parts = Search(room, a, b, CornerMode.DIAGONAL), 0
    while not search.go_on(0.0005):
        parts += 1
        assert parts < 20_000
    assert parts > 2
    check(board, net, search.found)


def test_the_closest_free_place(walls):
    board, net, wall = walls
    wall((20, 5), (20, 20))
    need = mm(0.15) + board.rules.limits.clearance + WIDTH // 2
    spot = Avoider(Surroundings(board, net), WIDTH, (TOP,)).spot((mm(20.1), mm(12)))
    assert spot[1] == mm(12) and spot[0] - mm(20) == pytest.approx(need, abs=200)
    wall((20, 5), (20, 20), BOTTOM)
    at = Avoider(Surroundings(board, net), mm(0.8), (TOP, BOTTOM)).spot((mm(20), mm(12)), drill=mm(0.4))
    assert Shape((at,), mm(0.4)).distance(board.traces[0].shape()) >= board.rules.limits.clearance - 500


# -- with the mouse ------------------------------------------------------------


@pytest.fixture
def blinker(ui):  # noqa: F811
    ui.w.open_example()
    ui.w.pcb.use_tool("route")
    ui.settle()
    # As in the report of the user: VCC from the timer to the connector is not drawn yet, and R3 is in the way.
    vcc = ui.board.net_by_name("VCC").id
    ui.state.run("Away", {t.id: None for t in ui.board.traces if t.net == vcc and t.layer is BOTTOM})
    ui.state.set_option(snap=True, grid=mil(25), active_layer=TOP)
    ui.settle()
    return ui


def errors(ui):  # noqa: F811
    return [i for i in run_drc(ui.board).issues if i.severity is Severity.ERROR]


def rest(ui):  # noqa: F811
    """Leave the mouse where it is until the trace is there."""
    for _ in range(3000):
        if not ui.canvas.tool.search:
            return
        QApplication.processEvents()
    raise AssertionError("the search does not end")


def test_from_pad_to_pad_past_a_resistor(blinker):
    ui = blinker  # noqa: F811
    before = set(ui.board.objects)
    ui.click(*ui.pad("U1.4"))
    x, y = ui.pad("J1.1")
    r3 = ui.pad("R3.2")
    ui.hover(*r3)  # over the pad of another net the trace stops beside it
    tool = ui.canvas.tool
    assert not tool.blocked and not tool.crowded and len(tool.pending) > 1
    ui.canvas.grab()
    ui.click(*r3)
    assert tool.busy and not tool.steps and "would touch R3.2" in ui.w.hint.text()
    ui.click(x, y)
    assert not ui.canvas.tool.busy
    new = [ui.board.objects[k] for k in set(ui.board.objects) - before]
    assert new and all(isinstance(t, Trace) and t.layer is TOP for t in new)
    assert not errors(ui) and not ui.state.conn.rats
    ui.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)  # one step
    assert set(ui.board.objects) == before


def test_a_via_moves_to_where_it_fits(blinker):
    ui = blinker  # noqa: F811
    ui.click(*ui.pad("U1.4"))
    x, y = ui.pad("R3.2")
    ui.hover(x, y)
    ui.key(Qt.Key.Key_V)
    assert ui.state.active_layer is BOTTOM
    via = next(o for step in ui.canvas.tool.steps for o in step if isinstance(o, Via))
    assert 0 < dist(via.position, (mm(x), mm(y))) < mm(3)
    ui.click(*ui.pad("J1.1"))
    ui.settle()
    assert not ui.canvas.tool.busy and not errors(ui) and not ui.state.conn.rats


def test_no_way_is_said_and_drawn(blinker):
    ui = blinker  # noqa: F811
    x, y = ui.pad("J1.1")
    gnd = ui.board.net_by_name("GND").id
    ring = [(mm(x + dx), mm(y + dy)) for dx, dy in ((-3, -2), (3, -2), (3, 2), (-3, 2), (-3, -2))]
    traces = [Trace(new_id("trc"), TOP, a, b, mm(0.3), gnd) for a, b in pairs(ring)]
    ui.state.run("Ring", {t.id: t for t in traces})
    ui.settle()
    ui.click(*ui.pad("U1.4"))
    ui.click(x, y)
    assert ui.canvas.tool.busy and not ui.canvas.tool.steps
    assert "no way around" in ui.w.hint.text()
    ui.canvas.grab()


def test_it_can_be_switched_off_and_is_remembered(blinker):
    ui = blinker  # noqa: F811
    ui.click(*ui.pad("U1.4"))
    ui.hover(*ui.pad("J1.1"))
    rest(ui)
    around = list(ui.canvas.tool.pending)
    ui.key(Qt.Key.Key_X, Qt.KeyboardModifier.ShiftModifier)
    assert not ui.state.go_around and len(ui.canvas.tool.pending) <= 3
    assert ui.state.settings.value("go_around", type=bool) is False
    ui.key(Qt.Key.Key_X, Qt.KeyboardModifier.ShiftModifier)
    rest(ui)
    assert ui.state.go_around and ui.canvas.tool.pending == around


def test_a_long_search_goes_on_while_the_mouse_rests(blinker, monkeypatch):
    from circuitforge.ui import tools

    ui = blinker  # noqa: F811
    monkeypatch.setattr(tools, "SEARCH_MOVE", 0.0)
    monkeypatch.setattr(tools, "SEARCH_PART", 0.0001)
    ui.click(*ui.pad("J1.1"))
    target = next(p for p in ui.board.all_pads() if p.label == "R1.1")
    tool = ui.canvas.tool
    tool._aim(target.center)
    assert tool.search and not tool.blocked
    ui.canvas.grab()
    rest(ui)
    assert not tool.blocked and tool.pending[-1] == target.center
    tool.cancel()
    assert not tool._timer.isActive()
