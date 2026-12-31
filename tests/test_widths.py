"""Widths and angles of the traces that repairs and routing draw."""

from __future__ import annotations

from dataclasses import replace

import pytest

from circuitforge.ai.answers import Change
from circuitforge.ai.proposals import plan
from circuitforge.core.autoroute import Routed, _missing, _straighter, route_missing, without_copper
from circuitforge.core.checks import Severity
from circuitforge.core.corners import is_odd, poor_angles, without_sharp_corners
from circuitforge.core.effects import check_board
from circuitforge.core.example import build_example
from circuitforge.core.geometry import Shape, dist
from circuitforge.core.library import builtin_library
from circuitforge.core.model import Board, Component, Layer, Net, Outline, Trace
from circuitforge.core.repairs import repair, repair_all
from circuitforge.core.rules import NetClass, NetLimits
from circuitforge.core.schematic import Schematic
from circuitforge.core.tidy import tidy
from circuitforge.core.units import mm
from circuitforge.core.widths import SIGNAL, SUPPLY, best_width, dressed, is_supply, narrow_side, usual_width


def changed(board: Board, changes) -> Board:
    copy = Board(dict(board.objects))
    copy.apply(changes)
    return copy


def problems(board: Board) -> list[str]:
    return [i.code for i in check_board(board).result.issues if i.severity is not Severity.INFO]


def two_parts(name: str = "GND", footprint: str = "R_0805", **net) -> Board:
    """A net between two chip resistors on a board of 40 x 20 mm."""
    board = Board()
    found = next(f for n, f in builtin_library().items() if n.startswith(footprint))
    board.apply({"outline": Outline(((0, 0), (mm(40), 0), (mm(40), mm(20)), (0, mm(20)))), "n": Net("n", name, **net)})
    for ref, x, y, pad in (("R1", 10, 7, "2"), ("R2", 30, 12.3, "1")):
        board.apply({ref: Component(ref, ref, "", found, (mm(x), mm(y)), pad_nets=((pad, "n"),))})
    return board


@pytest.mark.parametrize(
    "name", ["GND", "AGND", "VSS", "0V", "+5V", "-12V", "3V3", "5V_USB", "VCC", "VDDIO", "VBAT", "V+"]
)
def test_supplies_are_known_by_name(name):
    assert is_supply(name) and is_supply("/power/" + name)


@pytest.mark.parametrize("name", ["OUT", "D5", "VREF", "VBAT_SENSE", "SDA", "V", "GNDTEST", "ENABLE", "5V_EN", ""])
def test_signals_are_not_taken_for_supplies(name):
    assert not is_supply(name)


def test_the_width_comes_from_the_rules_then_the_traces_then_the_kind_of_net():
    assert best_width(two_parts("GND"), "n") == SUPPLY
    assert best_width(two_parts("OUT"), "n") == SIGNAL
    assert best_width(two_parts("GND", limits=NetLimits(trace_width=mm(0.3))), "n") == mm(0.3)
    board = two_parts("GND")
    board.apply(
        {
            "n": Net("n", "GND", net_class="p"),
            "rules": replace(board.rules, classes=(NetClass("p", "Power", NetLimits(trace_width=mm(0.8))),)),
        }
    )
    assert usual_width(board, "n") == mm(0.8)
    board = two_parts("GND")
    # One long trace counts for more than several short ones, and one that is too thin does not count.
    short = [Trace(f"s{k}", Layer.TOP, (mm(1), mm(k)), (mm(2), mm(k)), mm(0.3), "n") for k in range(1, 4)]
    board.apply({t.id: t for t in short} | {"l": Trace("l", Layer.TOP, (mm(5), mm(1)), (mm(25), mm(1)), mm(0.7), "n")})
    assert usual_width(board, "n") == mm(0.7)
    board.apply({"l": replace(board.objects["l"], width=mm(0.1))})
    assert usual_width(board, "n") == mm(0.3)


@pytest.mark.parametrize(("name", "width"), [("GND", SUPPLY), ("OUT", SIGNAL)])
def test_a_new_connection_has_a_suitable_width_and_clean_angles(name, width):
    board = two_parts(name)
    found = repair_all(board, Schematic(), 20, sides=("pcb",))
    assert {t.width for t in found.board.traces} == {width}
    assert found.board.traces and not poor_angles(found.board)
    assert any(f"on {name}, {width / 1e6:g} mm wide" in r.text for r in found.done)


def test_a_whole_board_has_clean_angles():
    board = build_example().board
    bare = without_copper(board, {n.id for n in board.nets})
    found = route_missing(bare)
    after = changed(bare, found.changes)
    assert not found.failed and not poor_angles(after) and not problems(after)


def test_sharp_corners_are_cut_where_there_is_room():
    line = [(0, 0), (mm(4), 0), (mm(4), mm(4))]
    cut = without_sharp_corners(line, lambda p, q: True)
    assert cut == [(0, 0), (mm(2.5), 0), (mm(4), mm(1.5)), (mm(4), mm(4))]
    assert without_sharp_corners(line, lambda p, q: False) == line
    hairpin = without_sharp_corners([(0, 0), (mm(4), 0), (0, mm(4))], lambda p, q: True)
    assert hairpin[0] == (0, 0) and hairpin[-1] == (0, mm(4))
    board = Board(
        {
            f"t{k}": Trace(f"t{k}", Layer.TOP, a, b, SIGNAL, None)
            for k, (a, b) in enumerate(zip(hairpin, hairpin[1:], strict=False))
        }
    )
    assert not poor_angles(board)


def test_traces_are_narrower_at_small_pads_and_wider_where_there_is_room():
    pad = Shape(((0, 0),), mm(0.15))
    assert narrow_side(pad) == mm(0.3)
    line = [(0, 0), (mm(10), 0)]
    pieces = dressed(line, mm(0.5), mm(0.5), mm(0.2), [pad], lambda s: True)
    assert [w for *_, w in pieces] == [mm(0.3), mm(0.5)]
    assert mm(0.6) <= pieces[0][1][0] <= mm(0.8)
    # Something is in the way between 4 and 5 mm.
    tight = dressed(
        line, mm(0.2), mm(0.5), mm(0.2), [], lambda s: s.bbox[2] < mm(4) or s.bbox[0] > mm(5) or s.radius <= mm(0.1)
    )
    assert tight[0][0] == line[0] and tight[-1][1] == line[1]
    assert all(a[1] == b[0] for a, b in zip(tight, tight[1:], strict=False))
    wide = sum(dist(p, q) for p, q, w in tight if w == mm(0.5))
    assert wide > mm(6) and {mm(0.2), mm(0.5)} <= {w for *_, w in tight}


def test_a_supply_reaches_a_fine_pitch_part():
    board = two_parts("GND", "TSSOP")
    found = route_missing(board)
    after = changed(board, found.changes)
    assert found.done and not found.failed and "clearance" not in problems(after) and "short" not in problems(after)
    lengths = {}
    for t in after.traces:
        lengths[t.width] = lengths.get(t.width, 0) + dist(t.start, t.end)
    side = min(narrow_side(p.shape) for p in board.all_pads())
    assert max(lengths, key=lengths.get) == SUPPLY and min(lengths) == max(mm(0.2), side) < SUPPLY


def test_a_thin_supply_becomes_as_wide_as_suits_it():
    board = two_parts("GND")
    done = changed(board, route_missing(board).changes)
    done.apply({t.id: replace(t, width=mm(0.1)) for t in done.traces})
    issue = next(i for i in check_board(done).result.issues if i.code == "trace-width")
    fixed = changed(done, repair(issue, done, Schematic()).board)
    assert {t.width for t in fixed.traces} == {SUPPLY}
    fixed = repair_all(done, Schematic(), 20, sides=("pcb",)).board
    assert {t.width for t in fixed.traces} == {SUPPLY}


def test_a_net_that_is_routed_again_keeps_its_width():
    board = two_parts("GND")
    done = changed(board, route_missing(board, widths={"n": mm(0.7)}).changes)
    assert {t.width for t in done.traces} == {mm(0.7)}
    trace = max(done.traces, key=lambda t: dist(t.start, t.end))
    middle = ((trace.start[0] + trace.end[0]) // 2, (trace.start[1] + trace.end[1]) // 2)
    done.apply(
        {"x": Net("x", "X"), "wall": Trace("wall", trace.layer, middle, (middle[0], middle[1] + mm(1)), mm(0.3), "x")}
    )
    issue = next(i for i in check_board(done).result.issues if i.code == "short")
    found = repair(issue, done, Schematic())
    after = changed(done, found.board)
    assert {t.width for t in after.traces if t.net == "n"} == {mm(0.7)}


def test_direct_ways_are_drawn_at_45_degrees_where_there_is_room():
    board = two_parts("OUT")
    direct = Routed({"t": Trace("t", Layer.TOP, *(p.center for p in board.all_pads() if p.net), mm(0.25), "n")}, 1)
    assert poor_angles(changed(board, direct.changes))
    better = _straighter(board, direct)
    after = changed(board, better.changes)
    assert _missing(better) == 0 and not problems(after)
    assert not any(is_odd(t.start, t.end) for t in after.traces)


def test_tidying_replaces_odd_angles():
    board = two_parts("OUT")
    pads = [p.center for p in board.all_pads() if p.net]
    board.apply({"t": Trace("t", Layer.TOP, *pads, mm(0.3), "n")})
    assert not problems(board) and poor_angles(board) == 1
    found = tidy(board)
    after = changed(board, found.changes)
    assert not poor_angles(after) and {t.width for t in after.traces} == {mm(0.3)}
    assert "none instead of 1 at odd angles" in found.text


def test_the_assistant_can_leave_width_and_corners_to_the_program():
    board = two_parts("GND")
    drawn = plan([Change("add_trace", "GND", points=("R1.2", "R2.1"), value="top")], board, Schematic(), seconds=5)
    assert drawn.board and not poor_angles(changed(board, drawn.board))
    assert {t.width for t in drawn.board.values()} == {SUPPLY}
    done = changed(board, drawn.board)
    done.apply({t.id: replace(t, width=mm(0.2)) for t in done.traces})
    wider = plan([Change("set_trace_width", "all")], done, Schematic(), seconds=5)
    assert {t.width for t in wider.board.values()} == {SUPPLY} and "GND 0.5 mm" in wider.steps[0].text
    again = plan([Change("set_trace_width", "GND")], changed(done, wider.board), Schematic(), seconds=5)
    assert "as wide as is usual" in again.steps[0].problem
