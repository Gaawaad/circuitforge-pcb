"""Sizes, shapes and layers of a recommended board, and what the user wants from it."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from test_placements import example, part

from circuitforge.core import ops, placements
from circuitforge.core.autoroute import route_again, without_copper
from circuitforge.core.edge import circle
from circuitforge.core.forms import Shape, carried, cut_to_fit, edge_of, sizes_for, usual_area
from circuitforge.core.geometry import bbox_of, dist, point_in_polygon
from circuitforge.core.layering import INNER, Group, advise_layers, net_groups, with_layers
from circuitforge.core.model import Layer, SilkText, Zone
from circuitforge.core.ops import OperationError, rectangle
from circuitforge.core.placement_store import load_results, save_results
from circuitforge.core.placements import Kind, changes_for, compare_placements
from circuitforge.core.ports import Role, Side, find_ports
from circuitforge.core.units import mm
from circuitforge.core.wishes import (
    Goal,
    Heat,
    Wishes,
    cooling_areas,
    far_apart,
    guess_heat,
    too_thin,
    width_for,
    zones_along,
)


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(placements, "SEEDS", 1)


def compared(name: str, *shapes: Shape, kinds=(Kind.FLOW,), **wishes):
    board, sheet = example(name)
    return board, compare_placements(board, sheet, kinds=kinds, wishes=Wishes(shapes=shapes, **wishes))


def net(board, name: str) -> str:
    return board.net_by_name(name).id


# -- sizes and shapes ----------------------------------------------------------


def test_smaller_boards_of_other_shapes():
    board, result = compared("low-pass-filter", Shape.SQUARE, Shape.ROUND)
    found = {p.key: p for p in result.found}
    square, round_ = found[Shape.SQUARE], found[Shape.ROUND]
    assert square.measures.size[0] == square.measures.size[1] and square.measures.size[0] % mm(1) == 0
    assert round_.board.outline.is_circle
    for one in (square, round_):
        assert usual_area(one.board) < usual_area(board)
        assert one.measures.errors == one.measures.missing == 0
        edge = one.board.outline.points
        assert all(point_in_polygon(p, edge) for c in one.board.components for p in c.courtyard())
        zone = next(iter(one.board.zones))
        assert set(zone.points) == set(one.board.outline.corners)  # the ground covers the new board
    assert result.best.shape and "smaller" in result.advice and "present size" in result.advice
    assert result.best_here is None or result.best_here.shape is None


def test_the_largest_size_is_kept():
    board, _ = example("lm386-amplifier")
    edges = sizes_for(Shape.SQUARE, board, True, True, (mm(44), mm(60)), mm(1))
    sizes = [bbox_of(corners) for corners, _ in edges]
    assert sizes and all(b[2] - b[0] <= mm(44) for b in sizes)
    with pytest.raises(OperationError, match="largest size"):
        sizes_for(Shape.SQUARE, board, True, True, (mm(10), mm(10)), mm(1))
    with pytest.raises(OperationError, match="this shape already"):
        sizes_for(Shape.WIDE, board, True, True, None, mm(1))
    board.apply(ops.add_cutout(rectangle((mm(20), mm(20)), (mm(25), mm(25))))[1])
    with pytest.raises(OperationError, match="cut-outs"):
        sizes_for(Shape.SQUARE, board, True, True, None, mm(1))


def test_holes_go_with_their_corners():
    board, sheet = example("lm386-amplifier")
    ports = find_ports(board, sheet)
    x, y, _, _ = bbox_of(board.outline.points)
    board.apply({"note": SilkText("note", "Rev 2", (x + mm(8), y + mm(3)))})
    made = carried(board, ports, (rectangle((x, y), (x + mm(80), y + mm(70))), ()))
    old, new = bbox_of(board.outline.points), bbox_of(made.outline.points)
    for ref in ("H1", "H2", "H3", "H4"):
        before, after = part(board, ref).position, part(made, ref).position
        for i in (0, 1):
            near = min(before[i] - old[i], old[i + 2] - before[i])
            assert min(after[i] - new[i], new[i + 2] - after[i]) == near
    assert made.objects["note"].position == board.objects["note"].position
    assert not any(True for _ in made.traces)
    inside = carried(board, ports, circle((x + mm(35), y + mm(35)), mm(35)))
    assert all(point_in_polygon(p, inside.outline.points) for p in part(inside, "H1").courtyard())
    # Four holes do not fit on a tiny board.
    assert carried(board, ports, (rectangle((x, y), (x + mm(9), y + mm(9))), ())) is None


def test_empty_corners_are_cut_away():
    board, _ = example("led-chaser")
    corner = part(board, "H1")
    board.apply({c.id: None for c in board.components if not c.pad_nets})
    made = cut_to_fit(board)
    assert made is None or usual_area(made) < usual_area(board)
    x0, y0, x1, y1 = bbox_of(board.outline.points)
    board.apply(ops.set_outline(rectangle((x0, y0), (x1, y1 + mm(40)))))
    board.apply({corner.id: replace(corner, position=(x0 + mm(4), y1 + mm(36)))})
    made = cut_to_fit(board)
    assert len(made.outline.corners) > 4
    assert all(point_in_polygon(p, made.outline.points) for c in made.components for p in c.courtyard())


# -- what the user wants -------------------------------------------------------


def test_locked_parts_keep_their_exact_place():
    board, _ = example("lm386-amplifier")
    locked = frozenset(part(board, ref).id for ref in ("J4", "H1", "U1"))
    _, result = compared("lm386-amplifier", Shape.SQUARE, locked=locked, kinds=(Kind.FLOW, Kind.SHORT))
    assert result.found
    for one in result.found:
        assert all(one.board.objects[k] == board.objects[k] for k in locked)


def test_the_goal_decides_what_is_best():
    _, small = compared("led-flasher", Shape.SAME, goal=Goal.SMALL, kinds=(Kind.KEEP,))
    _, easy = compared("led-flasher", Shape.SAME, goal=Goal.SOLDER, kinds=(Kind.KEEP,))
    space = {p.key: p.measures.space for p in small.found}
    assert all(p.measures.space > space[p.key] for p in easy.found)
    assert small.found[0].measures.area < easy.found[0].measures.area
    assert "Smallest board" in small.advice


def test_heat_is_guessed_and_gets_room():
    board, sheet = example("power-supply")
    heat = guess_heat(board)
    assert {board.objects[k].ref: h for k, h in heat.items()} == {"U1": Heat.HOT, "U2": Heat.HOT, "D1": Heat.WARM}
    names = {frozenset((board.objects[a].ref, board.objects[b].ref)) for a, b, _ in far_apart(board.components, heat)}
    assert {"U1", "C1"} in names and {"U1", "U2"} in names and {"U1", "C2"} not in names
    plain = compare_placements(board, sheet, kinds=(Kind.FLOW,))
    warm = compare_placements(board, sheet, kinds=(Kind.FLOW,), wishes=Wishes(heat=heat))
    assert plain.now.measures.heat is None and warm.found[0].measures.heat > warm.now.measures.heat
    # The part with a large pad has copper around it now, on the net of that pad.
    new = [z for z in warm.found[0].board.zones if z.id not in board.objects]
    assert [(z.layer, board.net_name(z.net)) for z in new] == [(Layer.TOP, "+3V3")]
    assert warm.found[0].measures.errors == 0
    assert not cooling_areas(warm.found[0].board, heat)  # it is there already


def test_strong_currents_get_wide_traces():
    assert width_for(0) == 0 and mm(0.25) <= width_for(1) <= mm(0.35) and mm(1.2) <= width_for(3) <= mm(1.5)
    board, sheet = example("power-supply")
    key = net(board, "+5V")
    currents = {key: 3.0}
    assert too_thin(board, currents, ()) and not too_thin(board, currents, {key})
    result = compare_placements(board, sheet, kinds=(Kind.FLOW,), wishes=Wishes(currents=currents))
    one = result.found[0]
    wide = [t.width for t in one.board.traces if t.net == key]
    assert max(wide) >= width_for(3) > max(t.width for t in board.traces if t.net == key)
    assert (not one.measures.thin) == any("wide enough" in t for t in one.good)
    bare = without_copper(board, {key})
    routed = route_again(bare, board, {key}, 20, least={key: mm(1)})
    assert max(t.width for t in routed.changes.values() if hasattr(t, "width")) >= mm(1)


def test_a_small_copper_area_follows_its_part():
    board, _ = example("power-supply")
    chip = part(board, "U2")
    pad = max(board.pads(chip), key=lambda p: p.shape.bbox[2] - p.shape.bbox[0])
    x, y = pad.center
    corners = rectangle((x - mm(3), y - mm(4)), (x + mm(5), y + mm(4)))
    board.apply({"cool": Zone("cool", Layer.TOP, corners, pad.net)})
    moved = board.snapshot()
    moved.apply({chip.id: replace(chip, position=(chip.position[0] + mm(7), chip.position[1]), rotation=90)})
    zone = zones_along(board, moved, 0.5 * usual_area(board))["cool"]
    after = next(p for p in moved.pads(part(moved, "U2")) if p.number == pad.number and p.center != pad.center)
    gaps = sorted(round(dist(after.center, p) / 1000) for p in zone.points)
    assert gaps == sorted(round(dist((x, y), p) / 1000) for p in corners)


# -- layers --------------------------------------------------------------------


def test_nets_are_grouped():
    board, sheet = example("esp32-board")
    groups = net_groups(board, find_ports(board, sheet))
    assert groups[net(board, "GND")] is Group.GROUND and groups[net(board, "+3V3")] is Group.SUPPLY
    assert groups[net(board, "VBUS")] is Group.SUPPLIES and groups[net(board, "USB_D+")] is Group.FAST
    board, sheet = example("lm386-amplifier")
    assert net_groups(board, find_ports(board, sheet))[net(board, "AUDIO")] is Group.SENSITIVE


def test_few_layers_are_enough_for_a_simple_board():
    board, sheet = example("lm386-amplifier")
    advice = advise_layers(board, ports=find_ports(board, sheet))
    assert [(p.count, p.own, p.best) for p in advice.plans] == [(2, True, True), (4, False, False)]
    assert "2 are enough" in advice.notes[0]
    four = advice.plans[1]
    assert [[g for g, _ in r.groups] for r in four.rows[1:3]] == [[Group.GROUND], [Group.SUPPLY]]
    assert four.missing == four.errors == 0 and any("costs more" in t for t in four.weak)


def test_good_signals_ask_for_a_layer_of_ground():
    board, sheet = example("lm386-amplifier")
    advice = advise_layers(board, ports=find_ports(board, sheet), quiet=True)
    assert advice.best.count == 4


@pytest.mark.parametrize("count", [2, 4, 6, 8, 10])
def test_every_signal_layer_is_beside_an_area(count):
    board, _ = example("lm386-amplifier")
    made = with_layers(board, count)
    assert len(made.layers) == count and (made is board) == (count == 2)
    whole = ["S", *INNER[count], "G"]
    assert all("G" in whole[max(0, i - 1) : i + 2] or "P" in whole[max(0, i - 1) : i + 2] for i in range(count))
    ground = net(board, "GND")
    assert {z.layer for z in made.zones if z.net == ground} >= {Layer.BOTTOM}


def test_a_chosen_number_of_layers_counts_for_every_suggestion():
    board, result = compared("low-pass-filter", Shape.SQUARE, layers=4, advise=True)
    assert result.found and all(len(p.board.layers) == 4 for p in result.found)
    assert all(p.measures.missing == p.measures.errors == 0 for p in result.found)
    looked = result.best or result.now
    assert [p.count for p in looked.layers.plans if p.best] == [4] and "as you chose" in result.advice
    made = board.snapshot()
    made.apply(result.found[0].changes)
    assert made.objects == result.found[0].board.objects


def test_a_finished_dense_board_is_not_given_up(monkeypatch):
    monkeypatch.setattr(placements, "DENSE", -1)  # as if nothing found a way
    _, result = compared("led-flasher", kinds=(Kind.SHORT,))
    assert result.dense and not result.routed and result.found and result.best is None
    assert "too dense" in result.advice


# -- keeping and using results -------------------------------------------------


def test_results_are_kept_on_disk(tmp_path):
    board, sheet = example("power-supply")
    ports = find_ports(board, sheet)
    wishes = Wishes(
        Goal.SMALL,
        (Shape.SQUARE,),
        (mm(70), mm(70)),
        advise=True,
        locked=frozenset([part(board, "H1").id]),
        heat=guess_heat(board),
        currents={net(board, "+5V"): 2.0},
    )
    result = compare_placements(board, sheet, ports, kinds=(Kind.FLOW,), wishes=wishes)
    file = tmp_path / "a.cforge"
    save_results(tmp_path / "kept", file, result, ports, {"any": [1]})
    again, known, choices = load_results(tmp_path / "kept", file)
    assert known == ports and choices == {"any": [1]} and again.wishes == wishes
    assert again.advice == result.advice and again.left_out == result.left_out
    for a, b in zip([result.now, *result.found], [again.now, *again.found], strict=True):
        assert a.board.objects == b.board.objects and a.measures == b.measures and a.changes == b.changes
        assert (a.key, a.good, a.weak, a.sides) == (b.key, b.good, b.weak, b.sides)
    plans = [(p.count, p.best, p.rows) for p in (result.best or result.now).layers.plans]
    assert plans == [(p.count, p.best, p.rows) for p in (again.best or again.now).layers.plans]
    assert load_results(tmp_path / "kept", Path(tmp_path / "b.cforge")) is None
    next((tmp_path / "kept").iterdir()).write_bytes(b"broken")
    assert load_results(tmp_path / "kept", file) is None


def test_a_result_can_be_used_as_long_as_the_circuit_is_the_same():
    board, result = compared("led-flasher", kinds=(Kind.SHORT, Kind.KEEP))
    first, second = result.found[:2]
    bases = [board, *(p.board for p in result.found)]
    assert changes_for(first.board, bases, board) == first.changes
    # After one was used, another one can take its place.
    used = board.snapshot()
    used.apply(first.changes)
    used.apply(changes_for(second.board, bases, used))
    assert used.objects == second.board.objects
    # A trace that is gone and a text that is new do not matter, and the text stays.
    now = board.snapshot()
    now.apply({next(iter(now.traces)).id: None, "note": SilkText("note", "Rev 2", (mm(10), mm(10)))})
    changes = changes_for(first.board, bases, now)
    assert changes and "note" not in changes
    moving = next(c for c in board.components if c.ref in first.moved)
    now.apply({moving.id: replace(moving, position=(moving.position[0] + mm(1), moving.position[1]))})
    assert changes_for(first.board, bases, now)
    now.apply({moving.id: replace(moving, value="other")})
    assert changes_for(first.board, bases, now) is None


def test_a_side_and_a_role_still_count_on_a_new_shape():
    board, sheet = example("low-pass-filter")
    ports = [replace(p, side=Side.TOP) if p.role is Role.INPUT else p for p in find_ports(board, sheet)]
    key = next(p.key for p in ports if p.role is Role.INPUT)
    result = compare_placements(
        board, sheet, ports, kinds=(Kind.FLOW,), wishes=Wishes(shapes=(Shape.LONG, Shape.SQUARE))
    )
    assert all(p.sides[key] is Side.TOP for p in result.found)
    assert edge_of(result.now.board) == edge_of(board)
