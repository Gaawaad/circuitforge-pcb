"""Suggestions for placement and tidier traces: measurably better, and never worse for the rule checks."""

from __future__ import annotations

from dataclasses import replace

import pytest

from circuitforge.core import ops
from circuitforge.core.arrange import arrange, connection_length, traces_length
from circuitforge.core.autoroute import route_again, without_copper
from circuitforge.core.decoupling import supply_pins
from circuitforge.core.effects import check_board, compare_boards
from circuitforge.core.example import build_example
from circuitforge.core.model import Board, Component
from circuitforge.core.ops import OperationError
from circuitforge.core.tidy import tidy
from circuitforge.core.units import mm


def changed(board, changes):
    copy = Board(dict(board.objects))
    copy.apply(changes)
    return copy


def places(board):
    return {c.ref: (c.position, c.rotation) for c in board.components}


@pytest.fixture(scope="module")
def example():
    project = build_example()
    return project, arrange(project.board, project.schematic)


def test_a_better_arrangement_that_passes_the_checks(example):
    project, found = example
    after = changed(project.board, found.changes)
    effect = compare_boards(check_board(project.board), check_board(after))
    assert not effect.new and effect.missing == (0, 0) and found.missing == 0
    assert connection_length(after) < 0.97 * connection_length(project.board)
    assert found.length == pytest.approx((connection_length(project.board), connection_length(after)))
    old, new = places(project.board), places(after)
    assert all(old[r] == new[r] for r in ("J1", "H1", "H2", "H3", "H4"))
    assert supply_pins(project.schematic, after)[0].closest < supply_pins(project.schematic, project.board)[0].closest


def test_the_same_board_gives_the_same_places(example):
    project, found = example
    again = arrange(project.board, project.schematic)
    assert places(changed(project.board, again.changes)) == places(changed(project.board, found.changes))


def test_only_the_chosen_parts_move():
    project = build_example()
    ids = {c.id for c in project.board.components if c.ref in ("R1", "C3")}
    try:
        found = arrange(project.board, project.schematic, ids)
    except OperationError:
        pytest.skip("they are at good places already")
    old, new = places(project.board), places(changed(project.board, found.changes))
    assert {r for r in old if old[r] != new[r]} <= {"R1", "C3"}


def test_parts_beside_the_board_are_placed():
    project = build_example(routed=False)
    board = project.board
    board.apply({c.id: replace(c, position=(mm(200), mm(5) * k)) for k, c in enumerate(board.components) if c.pad_nets})
    found = arrange(board, project.schematic)
    after = changed(board, found.changes)
    assert not found.improved and found.text.startswith("Place ")
    bad = {i.code for i in check_board(after).result.issues} - {"unrouted"}
    assert not bad


def test_what_cannot_be_arranged_is_said():
    project = build_example()
    with pytest.raises(OperationError, match="outline"):
        arrange(Board({k: o for k, o in project.board.objects.items() if k != "outline"}))
    small = Board(dict(project.board.objects))
    small.apply(ops.set_outline(ops.rectangle((0, 0), (mm(12), mm(8)))))
    with pytest.raises(OperationError, match="do not fit"):
        arrange(small)
    with pytest.raises(OperationError, match="no parts"):
        arrange(project.board, None, set())


def test_tidied_traces_are_shorter_and_as_wide():
    board = build_example().board
    found = tidy(board)
    after = changed(board, found.changes)
    assert not compare_boards(check_board(board), check_board(after)).new
    assert traces_length(after) < traces_length(board)
    for net in board.nets:
        assert {t.width for t in after.traces if t.net == net.id} <= {t.width for t in board.traces if t.net == net.id}
    assert places(after) == places(board)
    with pytest.raises(OperationError, match="no traces"):
        tidy(without_copper(board, {n.id for n in board.nets}))


def test_new_routes_keep_the_width_of_the_net():
    board = build_example().board
    net = board.net_by_name("VCC")
    bare = without_copper(board, {net.id})
    result = route_again(bare, board, {net.id}, 10)
    after = changed(bare, result.changes)
    assert not result.failed and {t.width for t in after.traces if t.net == net.id} == {mm(0.6)}
    assert after.objects[net.id] == net, "the limits of the net are only lent to the router"
    assert all(isinstance(c, Component) for c in after.components)
