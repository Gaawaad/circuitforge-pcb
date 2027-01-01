"""Several placements of a whole board: where inputs and outputs belong, on boards of any shape."""

from __future__ import annotations

from dataclasses import replace
from functools import cache

import pytest

from circuitforge.core import ops, placements
from circuitforge.core.autoroute import without_copper
from circuitforge.core.edge import circle
from circuitforge.core.effects import check_board
from circuitforge.core.example import build_example
from circuitforge.core.examples import open_example
from circuitforge.core.geometry import bbox_of, point_in_polygon
from circuitforge.core.model import Board, Layer
from circuitforge.core.ops import OperationError
from circuitforge.core.placements import Kind, compare_placements, moved_ports, placement_of
from circuitforge.core.ports import EDGES, Role, Side, edge_places, find_ports, opening, side_of
from circuitforge.core.units import mm


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(placements, "SEEDS", 1)


@cache
def opened(name: str):
    return open_example(name)


def example(name: str):
    project = opened(name)
    return project.board.snapshot(), project.schematic


def part(board: Board, ref: str):
    return next(c for c in board.components if c.ref == ref)


def beside(board: Board, corners, radii=()) -> Board:
    """The same parts beside an empty board of another shape."""
    bare = without_copper(board, {n.id for n in board.nets})
    bare.apply({c.id: None for c in bare.components if not c.pad_nets} | {z.id: None for z in bare.zones})
    bare.apply(ops.set_outline(corners, radii))
    bare.apply({c.id: replace(c, position=(mm(150), mm(8) * i)) for i, c in enumerate(bare.components)})
    return bare


def roles(name: str) -> dict[str, Role]:
    return {p.ref: p.role for p in find_ports(*example(name))}


# -- what connectors are for ---------------------------------------------------


def test_connectors_are_understood():
    assert roles("lm386-amplifier") == {
        "J1": Role.POWER,
        "J2": Role.INPUT,
        "J3": Role.JUMPER,
        "J4": Role.OUTPUT,
        "RV1": Role.CONTROL,
    }
    # The circuit itself makes the voltages that this connector gives.
    assert roles("power-supply") == {"J1": Role.POWER, "J2": Role.OUTPUT}
    found = roles("arduino-board")
    assert found["J3"] is Role.BOTH and found["SW1"] is Role.CONTROL and found["J6"] is Role.POWER


def test_the_circuit_tells_when_the_name_does_not():
    board, sheet = example("low-pass-filter")
    board.apply({c.id: replace(c, value="") for c in board.components})
    board.apply({n.id: replace(n, name=f"X{i}") for i, n in enumerate(board.nets) if n.name in ("IN", "OUT")})
    found = {p.ref: p.role for p in find_ports(board, sheet)}
    assert found == {"J1": Role.POWER, "J2": Role.INPUT, "J3": Role.OUTPUT}
    # Without a schematic, unknown signals can go both ways.
    assert {p.ref: p.role for p in find_ports(board)}["J2"] is Role.BOTH


def test_a_row_of_lights_stays_together():
    board, sheet = example("led-chaser")
    row = find_ports(board, sheet)[-1]
    assert (row.ref, row.role, row.side, len(row.ids)) == ("D1 to D10", Role.LIGHTS, Side.STAY, 10)


def test_a_connector_over_the_edge_stays():
    board, sheet = example("low-pass-filter")
    plug = part(board, "J2")
    board.apply({plug.id: replace(plug, position=(mm(1.1), plug.position[1]))})
    assert next(p for p in find_ports(board, sheet) if p.ref == "J2").side is Side.STAY


# -- edges ---------------------------------------------------------------------


def test_wires_enter_from_outside():
    board, _ = example("lm386-amplifier")
    plug = part(board, "J4")
    assert opening(plug) == (1, 0) and side_of(board, plug) is Side.RIGHT
    assert opening(replace(plug, rotation=plug.rotation + 90)) == (0, 1)
    assert opening(part(board, "J2")) is None, "a pin header is plugged in from above"
    inside_out = replace(plug, rotation=plug.rotation + 180)
    assert side_of(board, inside_out) is None


@pytest.mark.parametrize("layer", [Layer.TOP, Layer.BOTTOM])
@pytest.mark.parametrize("shape", ["rectangle", "round", "step"])
def test_places_at_every_edge(shape, layer):
    board, _ = example("lm386-amplifier")
    corners, radii = {
        "rectangle": (ops.rectangle((0, 0), (mm(50), mm(40))), ()),
        "round": circle((mm(30), mm(30)), mm(30)),
        "step": (tuple((mm(x), mm(y)) for x, y in ((0, 0), (60, 0), (60, 25), (28, 25), (28, 55), (0, 55))), ()),
    }[shape]
    bare = beside(board, corners, radii)
    plug = replace(part(bare, "J4"), side=layer)
    bare.apply({plug.id: plug})
    assert bare.outline
    for side in EDGES:
        places = edge_places(bare, plug, [side])
        assert places, side
        for x, y, turn in places:
            there = replace(plug, position=(x, y), rotation=(plug.rotation + 90 * turn) % 360)
            assert all(point_in_polygon(p, bare.outline.points) for p in there.courtyard())
            assert opening(there) == {"Left": (-1, 0), "Right": (1, 0), "Top": (0, 1), "Bottom": (0, -1)}[side]


# -- placements ----------------------------------------------------------------


def test_inputs_and_outputs_at_opposite_ends():
    board, sheet = example("lm386-amplifier")
    flow = placement_of(board, sheet, Kind.FLOW, lambda: True)
    sides = {p.ref: flow.sides[p.key] for p in find_ports(board, sheet)}
    assert sides["J1"] is sides["J2"] is Side.LEFT and sides["J4"] is Side.RIGHT
    after = board.snapshot()
    after.apply(flow.changes)
    checked = check_board(after)
    assert not checked.result.issues and not checked.conn.rats
    for hole in ("H1", "H2", "H3", "H4"):
        assert part(after, hole) == part(board, hole)
    assert flow.changes and part(after, "J4") == part(flow.board, "J4")


def test_a_tall_board_is_used_from_top_to_bottom():
    board, sheet = example("low-pass-filter")
    tall = beside(board, ops.rectangle((0, 0), (mm(32), mm(70))))
    result = compare_placements(tall, sheet, kinds=(Kind.POWER,))
    one = result.found[0]
    sides = {p.ref: one.sides[p.key] for p in find_ports(tall, sheet)}
    assert sides["J2"] is Side.TOP and sides["J3"] is Side.BOTTOM and sides["J1"] in (Side.LEFT, Side.RIGHT)
    assert not result.fits_now and result.best is one and not one.measures.errors


def test_the_end_of_a_board_with_a_step():
    board, sheet = example("low-pass-filter")
    corners = tuple((mm(x), mm(y)) for x, y in ((0, 0), (60, 0), (60, 25), (28, 25), (28, 55), (0, 55)))
    one = placement_of(beside(board, corners), sheet, Kind.FLOW, lambda: True)
    assert part(one.board, "J3").position[0] > mm(50), "not at the step, which is in the middle"


def test_a_round_board():
    board, sheet = example("low-pass-filter")
    one = placement_of(beside(board, *circle((mm(25), mm(25)), mm(25))), sheet, Kind.FLOW, lambda: True)
    assert one.measures.at_edge == (3, 3) and not one.measures.errors


def test_all_connectors_on_one_side():
    board, sheet = example("low-pass-filter")
    one = placement_of(without_copper(board, {n.id for n in board.nets}), sheet, Kind.ONE_SIDE, lambda: True)
    assert len(set(one.sides.values())) == 1 and None not in one.sides.values()


def test_what_the_user_says_comes_first():
    board, sheet = example("low-pass-filter")
    bare = without_copper(board, {n.id for n in board.nets})
    ports = {p.ref: p for p in find_ports(bare, sheet)}
    wishes = moved_ports(list(ports.values()), ports["J2"].key, side=Side.TOP)
    wishes = moved_ports(wishes, ports["J1"].key, side=Side.STAY)
    result = compare_placements(bare, sheet, wishes, kinds=(Kind.FLOW, Kind.SHORT))
    assert len(result.found) == 2
    for one in result.found:
        assert one.sides[ports["J2"].key] is Side.TOP
        assert part(one.board, "J1") == part(bare, "J1")


def test_comparing_and_recommending():
    project = build_example()
    heard = []
    result = compare_placements(
        project.board, project.schematic, tell=lambda so_far, coming: heard.append((len(so_far.found), coming))
    )
    assert heard[0] == (0, "From input to output") and heard[-1][1] == ""
    assert len(result.found) >= 3 and result.routed
    order = [(p.measures.errors, p.measures.missing, -p.score) for p in result.found]
    assert order == sorted(order)
    assert all(p.good and not p.measures.missing for p in result.found)
    places = [{c.ref: c.position for c in p.board.components} for p in result.found]
    assert all(a != b for i, a in enumerate(places) for b in places[i + 1 :])
    if best := result.best:
        assert best.score > result.now.score and best.name in result.advice
    # A board that is as good as the suggestions is not to be changed for nothing.
    result.now.score = 100.0
    assert result.best is None and result.advice.startswith("None of these")


def test_without_traces_nothing_is_called_routed():
    board, sheet = example("low-pass-filter")
    result = compare_placements(board, sheet, route=False, kinds=(Kind.KEEP,))
    one = result.found[0]
    assert not result.routed and one.measures.missing and not any(one.board.traces)
    assert not any("routed" in text or "no way" in text for text in (*one.good, *one.weak))


def test_what_cannot_be_placed_is_said():
    board, sheet = example("low-pass-filter")
    with pytest.raises(OperationError, match="outline"):
        compare_placements(Board({k: o for k, o in board.objects.items() if k != "outline"}), sheet)
    with pytest.raises(OperationError, match="no parts"):
        compare_placements(Board({k: o for k, o in board.objects.items() if k == "outline"}))
    with pytest.raises(OperationError, match=r"no room|do not fit|more room"):
        compare_placements(beside(board, ops.rectangle((0, 0), (mm(14), mm(12)))), sheet)
    with pytest.raises(OperationError, match="Stopped"):
        compare_placements(board, sheet, wanted=lambda: False)


def test_the_same_board_gives_the_same_places():
    board, sheet = example("low-pass-filter")
    bare = without_copper(board, {n.id for n in board.nets})
    a, b = (placement_of(bare, sheet, Kind.SHORT, lambda: True) for _ in range(2))
    assert {c.ref: c.position for c in a.board.components} == {c.ref: c.position for c in b.board.components}
    assert bbox_of(a.board.outline.points) == bbox_of(board.outline.points)
