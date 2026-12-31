"""Automatic routing, placement, edits by name, and repairs of what the rule checks report."""

from __future__ import annotations

import time
from dataclasses import replace

import pytest

from circuitforge.core.autoroute import route_missing, without_copper
from circuitforge.core.checks import Severity
from circuitforge.core.connectivity import analyse
from circuitforge.core.drc import run_drc
from circuitforge.core.effects import check_board, compare_boards, compare_sheets
from circuitforge.core.erc import run_erc
from circuitforge.core.example import build_example
from circuitforge.core.library import builtin_library
from circuitforge.core.model import Board, Component, LabelPlace, Layer, Net, Outline, Trace, Via, Zone
from circuitforge.core.netlist import build_netlist
from circuitforge.core.ops import OperationError
from circuitforge.core.placing import find_spot, place_new_parts
from circuitforge.core.repairs import repair, repair_all, route_nets
from circuitforge.core.schematic import NoConnect, Schematic, Wire
from circuitforge.core.sheet_edits import (
    add_part,
    connect_pin,
    disconnect_pin,
    find_pin,
    mark_unused,
    remove_part,
)
from circuitforge.core.units import mm

EXAMPLE = build_example()


def board_with(changes=None) -> Board:
    board = Board(dict(EXAMPLE.board.objects))
    board.apply(changes(board) if changes else {})
    return board


def sheet_with(changes) -> Schematic:
    sheet = Schematic(dict(EXAMPLE.schematic.objects))
    sheet.apply(changes(sheet))
    return sheet


def after(design, changes):
    copy = type(design)(dict(design.objects))
    copy.apply(changes)
    return copy


def part(board: Board, ref: str) -> Component:
    return next(c for c in board.components if c.ref == ref)


def problems(board: Board) -> list[str]:
    return [i.code for i in run_drc(board).issues if i.severity is not Severity.INFO]


def nets(sheet: Schematic) -> dict[str, list[str]]:
    return {n.name: sorted(p.label for p in n.pins) for n in build_netlist(sheet).nets if n.named}


def smd_board(gap: float = 20) -> Board:
    """Two chip resistors, joined by nets A and B, on a board of 40 x 20 mm."""
    board = Board()
    lib = builtin_library()
    name = next(n for n in lib if n.startswith("R_0805"))
    board.apply({"outline": Outline(((0, 0), (mm(40), 0), (mm(40), mm(20)), (0, mm(20))))})
    board.apply({"a": Net("a", "A"), "b": Net("b", "B")})
    for i, ref in enumerate(("R1", "R2")):
        comp = Component(ref, ref, "1k", lib[name], (mm(10 + gap * i), mm(10)), pad_nets=(("1", "a"), ("2", "b")))
        board.apply({ref: comp})
    return board


# -- routing -------------------------------------------------------------------


def test_routes_the_connection_that_a_user_asked_about():
    board = board_with()
    timing = board.net_by_name("TIMING")
    board = without_copper(board, {timing.id})
    assert analyse(board).rats
    found = route_nets(board, {timing.id})
    assert not analyse(after(board, found.board)).rats
    assert not problems(after(board, found.board))
    assert "TIMING" in found.text
    assert set(found.board).isdisjoint(board.objects)  # existing copper stays as it is
    with pytest.raises(OperationError, match="already routed"):
        route_nets(board_with(), {timing.id})


def test_routes_a_whole_board_with_and_without_a_ground_zone():
    for zones in (True, False):
        board = without_copper(board_with(), {n.id for n in EXAMPLE.board.nets})
        if not zones:
            board.apply({z.id: None for z in board.zones})
        found = route_missing(board)
        done = after(board, found.changes)
        assert found.done and not found.failed
        assert not problems(done)


def test_uses_a_via_where_nets_have_to_cross():
    board = smd_board()
    # B lies between the pads of A, so one of the two has to leave the layer or go around.
    wall = Trace("w", Layer.TOP, (mm(20), mm(1)), (mm(20), mm(19)), mm(0.5), None)
    board.apply({"w": wall})
    found = route_missing(board)
    assert found.done == 2 and not found.failed
    done = after(board, found.changes)
    assert done.vias and not analyse(done).rats
    assert not [i for i in run_drc(done).issues if i.severity is Severity.ERROR]


def test_reports_what_cannot_be_routed():
    board = smd_board()
    walls = {
        k: Trace(k, layer, (mm(20), mm(0.6)), (mm(20), mm(19.4)), mm(0.5), None)
        for k, layer in (("w1", Layer.TOP), ("w2", Layer.BOTTOM))
    }
    board.apply(walls)
    found = route_missing(board)
    assert not found.changes and set(found.failed) == {"a", "b"}
    with pytest.raises(OperationError, match="No way was found for A"):
        route_nets(board, {"a"})


def test_routing_stops_when_time_is_up():
    board = without_copper(board_with(), {n.id for n in EXAMPLE.board.nets})
    start = time.monotonic()
    found = route_missing(board, seconds=0)
    assert time.monotonic() - start < 2
    assert found.failed


# -- placing -------------------------------------------------------------------


def test_free_spots_keep_the_rules():
    board = board_with()
    u1 = part(board, "U1")
    new = replace(part(board, "C1"), id="new", ref="C9", pad_nets=(), symbol=None)
    spot = find_spot(board, new, u1.position)
    assert spot is not None
    assert not problems(after(board, {"new": replace(new, position=spot)}))


def test_no_spot_on_a_full_board():
    board = smd_board()
    big = max(builtin_library().values(), key=lambda f: len(f.pads))
    board.apply({"outline": Outline(((0, 0), (mm(9), 0), (mm(9), mm(5)), (0, mm(5))))})
    assert find_spot(board, Component("u", "U1", "", big, (0, 0)), (mm(5), mm(2))) is None


def test_new_parts_go_next_to_their_connections():
    board = board_with()
    timing = board.net_by_name("TIMING")
    c = replace(part(board, "C1"), id="new", ref="C9", position=(mm(300), 0), symbol=None)
    board.apply({"new": c})
    placed = place_new_parts(board, ["new"])
    pads = [p.center for p in EXAMPLE.board.all_pads() if p.net == timing.id]
    x, y = placed["new"].position
    assert min(abs(x - a) + abs(y - b) for a, b in pads) < mm(30)
    assert "outside-board" not in problems(after(board, placed))


# -- edits by name -------------------------------------------------------------


def test_pins_are_found_by_number_and_by_name():
    sheet = EXAMPLE.schematic
    assert find_pin(sheet, "U1.4").label == "U1.4"
    assert find_pin(sheet, "u1.reset").label == "U1.4"
    for wrong in ("U1", "U1.99", "U77.1", ""):
        with pytest.raises(OperationError):
            find_pin(sheet, wrong)


@pytest.mark.parametrize("pin", ["U1.4", "U1.5", "U1.6", "R1.1", "D1.1"])
def test_pins_can_be_disconnected_and_connected(pin):
    before = nets(EXAMPLE.schematic)
    open_ = after(EXAMPLE.schematic, disconnect_pin(EXAMPLE.schematic, pin))
    assert not any(pin in pins for pins in nets(open_).values())
    assert {n: [p for p in pins if p != pin] for n, pins in before.items()}.items() >= {
        k: v for k, v in nets(open_).items() if k in before
    }.items()
    joined = after(open_, connect_pin(open_, pin, "OUT"))
    assert pin in nets(joined)["OUT"]
    assert set(before["OUT"]) <= set(nets(joined)["OUT"])
    codes = [i.code for i in run_erc(joined).issues]
    assert "wire-loose" not in codes


def test_a_pin_can_be_connected_to_another_pin():
    sheet = after(EXAMPLE.schematic, disconnect_pin(EXAMPLE.schematic, "R1.1"))
    joined = after(sheet, connect_pin(sheet, "R1.1", "U1.8"))
    netlist = build_netlist(joined)
    assert (
        netlist.net_of(find_pin(joined, "R1.1")) is netlist.net_of(find_pin(joined, "U1.8"))
        if hasattr(netlist, "net_of")
        else "R1.1" in nets(joined)["VCC"]
    )


def test_a_part_is_added_with_its_connections():
    sheet = EXAMPLE.schematic
    symbol, changes = add_part(sheet, "Capacitor", "100n", [("1", "VCC"), ("2", "GND")], "U1")
    done = after(sheet, changes)
    assert f"{symbol.ref}.1" in nets(done)["VCC"] and f"{symbol.ref}.2" in nets(done)["GND"]
    assert not [i for i in run_erc(done).issues if i.severity is not Severity.INFO]
    with pytest.raises(OperationError):
        add_part(sheet, "Flux capacitor", "", [], None)
    with pytest.raises(OperationError):
        add_part(sheet, "Capacitor", "", [("7", "VCC")], None)


def test_a_part_is_removed_with_its_own_wires():
    before = nets(EXAMPLE.schematic)
    done = after(EXAMPLE.schematic, remove_part(EXAMPLE.schematic, "C3"))
    assert {n: [p for p in pins if not p.startswith("C3.")] for n, pins in before.items()} == nets(done)
    assert "wire-loose" not in [i.code for i in run_erc(done).issues]


# -- effects -------------------------------------------------------------------


def test_routing_a_part_of_a_net_is_not_counted_as_a_new_problem():
    board = without_copper(board_with(), {n.id for n in EXAMPLE.board.nets})
    vcc = board.net_by_name("VCC")
    some = after(board, route_missing(board, {vcc.id}).changes)
    effect = compare_boards(check_board(board), check_board(some))
    assert effect.solved and not effect.new
    assert effect.missing[1] < effect.missing[0]
    back = compare_boards(check_board(some), check_board(board))
    assert back.count(Severity.ERROR)


# -- repairs of the board ------------------------------------------------------


def _short(board):
    trace = max(board.traces, key=lambda t: abs(t.end[0] - t.start[0]) + abs(t.end[1] - t.start[1]))
    other = next(n for n in board.nets if n.id != trace.net)
    middle = ((trace.start[0] + trace.end[0]) // 2, (trace.start[1] + trace.end[1]) // 2)
    return {"v": Via("v", middle, mm(0.8), mm(0.4), other.id)}


def _stub(board):
    t = board.traces[0]
    return {"t": replace(t, id="t", end=(t.start[0] + mm(0.7), t.start[1] + mm(0.7)))}


BROKEN = {
    "overlap": (lambda b: {part(b, "R1").id: replace(part(b, "R1"), position=part(b, "U1").position)}, "body-overlap"),
    "off the board": (lambda b: {part(b, "C1").id: replace(part(b, "C1"), position=(mm(500), 0))}, "outside-board"),
    "unrouted": (lambda b: {t.id: None for t in b.traces}, "unrouted"),
    "thin": (lambda b: {t.id: replace(t, width=mm(0.05)) for t in b.traces[:3]}, "trace-width"),
    "short": (_short, "short"),
    "no outline": (lambda b: {b.outline.id: None}, "outline-missing"),
    "stub": (_stub, "trace-end"),
    "small via": (lambda b: {"v": Via("v", b.traces[0].start, mm(0.3), mm(0.25), b.traces[0].net)}, "via-diameter"),
    "zone without a net": (lambda b: {z.id: replace(z, net=None) for z in b.zones}, "zone-net"),
    "name on pads": (lambda b: {part(b, "R1").id: replace(part(b, "R1"), label=LabelPlace.LEFT)}, None),
    "two with one name": (
        lambda b: {"x": replace(part(b, "C1"), id="x", symbol=None, position=(mm(500), 0), pad_nets=())},
        "duplicate-reference",
    ),
}


@pytest.mark.parametrize("case", BROKEN)
def test_broken_boards_are_repaired(case):
    change, code = BROKEN[case]
    board = board_with(change)
    before = dict(board.objects)
    assert code is None or code in problems(board)
    result = repair_all(board, EXAMPLE.schematic)
    assert not result.left, [i.text for i in result.left]
    assert board.objects == before  # only a copy was changed
    fixed = board
    for step in result.done:
        assert step.text
        fixed = after(fixed, step.board)
    assert fixed.objects == result.board.objects
    assert not problems(fixed)
    # Parts keep their pads on the same nets.
    assert {(c.ref, c.pad_nets) for c in EXAMPLE.board.components} <= {(c.ref, c.pad_nets) for c in fixed.components}


def test_one_problem_is_repaired_without_touching_the_others():
    board = board_with(lambda b: {**_stub(b), b.outline.id: None})
    issue = next(i for i in run_drc(board).issues if i.code == "trace-end")
    found = repair(issue, board, EXAMPLE.schematic)
    assert found and found.board == {"t": None} and not found.sheet
    assert found.effect.solved and not found.effect.new


def test_a_sound_design_needs_no_repair():
    result = repair_all(board_with(), EXAMPLE.schematic)
    assert not result.done and not result.left


def test_what_cannot_be_repaired_is_reported():
    board = smd_board()
    walls = {
        k: Trace(k, layer, (mm(20), mm(0.6)), (mm(20), mm(19.4)), mm(0.5), "a")
        for k, layer in (("w1", Layer.TOP), ("w2", Layer.BOTTOM))
    }
    board.apply(walls)
    board.apply({"n": Net("n", "N"), "z": Zone("z", Layer.TOP, ((mm(1), mm(1)), (mm(3), mm(1)), (mm(3), mm(3))), None)})
    result = repair_all(board, Schematic())
    assert result.left  # the zone could belong to any net
    assert {i.code for i in result.left} == {"zone-net"}


def test_repairs_stop_when_asked():
    board = board_with(BROKEN["unrouted"][0])
    result = repair_all(board, EXAMPLE.schematic, wanted=lambda: False)
    assert not result.done and result.left and not result.unfinished
    result = repair_all(board, EXAMPLE.schematic, seconds=0)
    assert not result.done and result.unfinished


# -- repairs of the schematic --------------------------------------------------


def _mark(sheet):
    pin = find_pin(sheet, "U1.3")
    return {"m": NoConnect("m", pin.position), "far": NoConnect("far", (mm(500.38), 0))}


SHEETS = {
    "supply pin open": (lambda s: disconnect_pin(s, "U1.8"), "input-unconnected"),
    "ground pin open": (lambda s: disconnect_pin(s, "U1.1"), "input-unconnected"),
    "same reference": (lambda s: {x.id: replace(x, ref="R1") for x in s.parts if x.ref == "R2"}, "duplicate-reference"),
    "no number": (lambda s: {x.id: replace(x, ref="R?") for x in s.parts if x.ref == "R2"}, "not-annotated"),
    "no footprint": (
        lambda s: {x.id: replace(x, footprint=None) for x in s.parts if x.ref == "R2"},
        "footprint-missing",
    ),
    "unknown footprint": (
        lambda s: {x.id: replace(x, footprint="nonsense") for x in s.parts if x.ref == "R2"},
        "footprint-unknown",
    ),
    "wrong marks": (_mark, "mark-floating"),
    "loose wire": (lambda s: {"w": Wire("w", (mm(508), 0), (mm(513.08), 0))}, "wire-loose"),
}


@pytest.mark.parametrize("case", SHEETS)
def test_broken_schematics_are_repaired(case):
    change, code = SHEETS[case]
    sheet = sheet_with(change)
    assert code in [i.code for i in run_erc(sheet).issues]
    result = repair_all(board_with(), sheet)
    assert not result.left, [i.text for i in result.left]
    assert nets(result.sheet) == nets(EXAMPLE.schematic) or case in ("same reference", "no number")


def test_a_misspelt_label_is_corrected():
    sheet = sheet_with(lambda s: disconnect_pin(s, "R1.1"))
    sheet.apply(connect_pin(sheet, "R1.1", "TIMNG"))
    issue = next(i for i in run_erc(sheet).issues if i.code == "label-single")
    found = repair(issue, board_with(), sheet)
    assert found and "R1.1" in nets(after(sheet, found.sheet))["TIMING"]


def test_open_outputs_are_marked_only_when_asked():
    sheet = sheet_with(lambda s: disconnect_pin(s, "U1.3"))
    issues = [i for i in run_erc(sheet).issues if i.code == "pin-unconnected" and "U1.3" in i.text]
    assert issues
    assert issues[0].key in {i.key for i in repair_all(board_with(), sheet).left}
    found = repair(issues[0], board_with(), sheet)
    assert found and "unused" in found.text
    assert not compare_sheets(sheet, after(sheet, found.sheet)).new
    assert after(sheet, mark_unused(sheet, "U1.3"))


def test_inputs_without_a_clear_answer_are_left_to_the_user():
    sheet = sheet_with(lambda s: disconnect_pin(s, "U1.2"))  # a trigger input
    issue = next(i for i in run_erc(sheet).issues if "U1.2" in i.text and i.severity is Severity.ERROR)
    assert repair(issue, board_with(), sheet) is None


def test_pads_take_the_net_of_the_trace_that_reaches_them():
    board = smd_board()
    comp = board.objects["R2"]
    board.apply({"R2": replace(comp, pad_nets=(("2", "b"),))})
    pads = {(p.component_id, p.number): p.center for p in board.all_pads()}
    board.apply({"t": Trace("t", Layer.TOP, pads["R1", "1"], (pads["R1", "1"][0], mm(15)), mm(0.3), "a")})
    board.apply({"u": Trace("u", Layer.TOP, (pads["R1", "1"][0], mm(15)), (pads["R2", "1"][0], mm(15)), mm(0.3), "a")})
    board.apply({"v": Trace("v", Layer.TOP, (pads["R2", "1"][0], mm(15)), pads["R2", "1"], mm(0.3), "a")})
    assert "pad-without-net" in problems(board)
    result = repair_all(board, Schematic())
    assert not result.left and ("1", "a") in result.board.objects["R2"].pad_nets
