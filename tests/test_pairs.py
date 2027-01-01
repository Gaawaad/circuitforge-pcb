"""Differential pairs: impedance, drawing, checks and equal lengths."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from itertools import pairwise

import pytest

from circuitforge.core import ops, project, rule_ops
from circuitforge.core.checks import Severity
from circuitforge.core.effects import check_board
from circuitforge.core.geometry import Shape, dist
from circuitforge.core.impedance import Surroundings, around, differential, single, width_for
from circuitforge.core.library import builtin_library
from circuitforge.core.matching import match_pair
from circuitforge.core.model import (
    STACK_ID,
    Board,
    Component,
    Gap,
    IntegrityError,
    Layer,
    LayerStack,
    Net,
    Outline,
    Trace,
    Zone,
    usual_gaps,
)
from circuitforge.core.ops import OperationError
from circuitforge.core.pairs import (
    as_traces,
    as_vias,
    draw,
    end_at,
    expected,
    likely_pairs,
    offset,
    pair_status,
    turned,
    via_end,
)
from circuitforge.core.repairs import repair_all
from circuitforge.core.rules import DiffPair, NetLimits
from circuitforge.core.schematic import Schematic
from circuitforge.core.tidy import tidy
from circuitforge.core.units import mm

LIB = builtin_library()
HEADER = LIB[next(n for n in LIB if n.startswith("PinHeader_1x04"))]
TOP, BOTTOM = Layer.TOP, Layer.BOTTOM
PAIR = DiffPair("pair", "USB", "dp", "dm", mm(0.3), mm(0.2))


def pair_board(pair: DiffPair = PAIR, crossed: bool = False) -> Board:
    """Two pin headers facing each other, with a pair on their middle pins and ground on the bottom."""
    board = Board()
    square = ((0, 0), (mm(60), 0), (mm(60), mm(40)), (0, mm(40)))
    board.apply(
        {
            "rules": replace(board.rules, pairs=(pair,)),
            "outline": Outline(square),
            "gnd": Net("gnd", "GND"),
            "dp": Net("dp", "USB_D+"),
            "dm": Net("dm", "USB_D-"),
            "plane": Zone("plane", BOTTOM, square, "gnd"),
        }
    )
    a, b = (("2", "dp"), ("3", "dm")), (("2", "dm"), ("3", "dp"))
    for ref, x, nets in (("J1", 10, a), ("J2", 50, b if crossed else a)):
        pins = (("1", "gnd"), *nets, ("4", "gnd"))
        board.apply({ref: Component(ref, ref, "", HEADER, (mm(x), mm(20)), pad_nets=pins)})
    return board


def ends(board: Board, pair: DiffPair = PAIR):
    spots = {p.label: p.center for p in board.all_pads()}
    return end_at(board, pair, spots["J1.2"], "J1"), end_at(board, pair, spots["J2.2"], "J2")


def routed(pair: DiffPair = PAIR, bend: int = 0, board: Board | None = None) -> Board:
    board = board or pair_board(pair)
    start, end = ends(board, pair)
    a, b = start.middle, end.middle
    bends = [(mm(25), a[1]), (mm(25) + bend, a[1] + bend), (b[0], a[1] + bend), b] if bend else [b]
    lines = draw(pair, [a, *bends], start, end)
    board.apply({t.id: t for t in as_traces(pair, lines, TOP)})
    return board


def codes(board: Board) -> list[str]:
    return [i.code for i in check_board(board).result.issues if i.severity is not Severity.INFO]


def found(board: Board, code: str):
    return next(i for i in check_board(board).result.issues if i.code == code)


# -- impedance -----------------------------------------------------------------


def hammerstad_jensen(u: float, er: float) -> float:
    """One thin trace on the surface, width over height u. Good to about 0.2 %."""
    f = 6 + (2 * math.pi - 6) * math.exp(-((30.666 / u) ** 0.7528))
    empty = 376.73 / (2 * math.pi) * math.log(f / u + math.sqrt(1 + 4 / u / u))
    a = 1 + math.log((u**4 + (u / 52) ** 2) / (u**4 + 0.432)) / 49 + math.log(1 + (u / 18.1) ** 3) / 18.7
    b = 0.564 * ((er - 0.9) / (er + 3)) ** 0.053
    return empty / math.sqrt((er + 1) / 2 + (er - 1) / 2 * (1 + 10 / u) ** (-a * b))


def cohn(width: float, gap: float, height: float, er: float) -> float:
    """Two thin traces halfway between two planes. Exact."""

    def quarter(k: float) -> float:
        a, b = 1.0, math.sqrt(1 - k * k)
        while abs(a - b) > 1e-13:
            a, b = (a + b) / 2, math.sqrt(a * b)
        return math.pi / 2 / a

    k = math.tanh(math.pi * width / 2 / height) / math.tanh(math.pi * (width + gap) / 2 / height)
    return 376.73 / 2 / math.sqrt(er) * quarter(math.sqrt(1 - k * k)) / quarter(k)


@pytest.mark.parametrize("u", [0.3, 1, 2, 5])
@pytest.mark.parametrize("er", [1, 4.4, 10])
def test_a_trace_on_the_surface_agrees_with_the_usual_formula(u, er):
    assert single(u, Surroundings(1, er, 1e-3)) == pytest.approx(hammerstad_jensen(u, er), rel=0.01)


@pytest.mark.parametrize(("width", "gap"), [(0.3, 0.2), (1, 0.5), (0.5, 2)])
def test_a_pair_between_planes_agrees_with_the_exact_result(width, gap):
    assert differential(width, gap, Surroundings(1, 4, 1e-3, second=1)) == pytest.approx(
        cohn(width, gap, 2, 4), rel=0.01
    )


def test_covered_traces_lie_between_the_surface_and_full_cover():
    surface = single(1, Surroundings(1, 4.4, 0.02))
    values = [single(1, Surroundings(1, 4.4, 0.02, cover=c)) for c in (0.01, 0.3, 1, 300)]
    assert surface > values[0] > values[1] > values[2] > values[3]
    assert values[3] == pytest.approx(single(1, Surroundings(1, 1, 0.02)) / math.sqrt(4.4), rel=0.005)
    assert values[3] == pytest.approx(single(1, Surroundings(1, 4.4, 0.02, second=300)), rel=0.005)


def test_far_apart_a_pair_is_two_single_traces():
    where = Surroundings(0.2, 4.4, 0.035)
    assert differential(0.3, 20, where) == pytest.approx(2 * single(0.3, where), rel=0.002)
    assert differential(0.3, 0.1, where) < differential(0.3, 0.3, where) < 2 * single(0.3, where)


def test_the_width_for_an_impedance():
    where = Surroundings(210_000, 4.4, 35_000)
    width = width_for(90, mm(0.15), where, 50_000, mm(5))
    assert differential(width, mm(0.15), where) == pytest.approx(90, rel=1e-3)
    assert width_for(50, None, where, 50_000, mm(5)) == pytest.approx(mm(0.37), rel=0.05)
    assert width_for(300, mm(0.15), where, 50_000, mm(5)) is None


def test_the_layers_around_a_trace():
    board = Board({STACK_ID: LayerStack(("GND", "", "", "3V3"))})
    assert sum(g.height for g in board.gaps) == pytest.approx(board.output.thickness, abs=3)
    in1, in2, in3, in4 = board.layers[1:-1]
    assert around(board, TOP, {in1}) == Surroundings(210_000, pytest.approx(4.4), 35_000)
    between = around(board, in2, {in1, in4})
    assert between.second == pytest.approx(2 * between.height)
    assert around(board, in2, {in1}).cover > between.second
    assert around(board, in2, {BOTTOM}).cover == pytest.approx(around(board, in3, {TOP}).cover)
    assert around(board, TOP, set()) is None


def test_own_distances_between_layers():
    board = Board({STACK_ID: LayerStack(("GND", ""))})
    own = (Gap(mm(0.1), 4), Gap(mm(1.3), 4.6), Gap(mm(0.1), 4))
    board.apply(ops.set_layers(board, [(Layer.IN1, "GND"), (Layer.IN2, "")], own))
    assert board.gaps == own
    board.apply(ops.set_layers(board, [(Layer.IN2, ""), (Layer.IN1, "GND")]))  # the board stays the same
    assert board.gaps == own
    board.apply(ops.set_layers(board, []))
    assert board.gaps == usual_gaps(mm(1.6), 2) == (Gap(mm(1.6)),)
    with pytest.raises(OperationError):
        ops.set_layers(board, [], (Gap(0),))
    with pytest.raises(IntegrityError):
        board.apply({STACK_ID: LayerStack((), gaps=own)})


# -- finding and editing -------------------------------------------------------


def test_pairs_are_found_by_their_names():
    board = Board()
    names = [
        "USB_D+",
        "USB_D-",
        "CLK_P",
        "CLK_N",
        "rx_dp",
        "rx_dm",
        "TXP",
        "TXN",
        "LOOP",
        "VPP",
        "STEP",
        "A+/X",
        "A-/X",
    ]
    board.apply({f"n{i}": Net(f"n{i}", name) for i, name in enumerate(names)})
    found = likely_pairs(board)
    shown = {(name, board.net_name(a), board.net_name(b)) for name, a, b in found}
    assert {(a, b) for _, a, b in shown} == {
        ("USB_D+", "USB_D-"),
        ("CLK_P", "CLK_N"),
        ("rx_dp", "rx_dm"),
        ("TXP", "TXN"),
        ("A+/X", "A-/X"),
    }
    board.apply(rule_ops.add_pair(board, found[0][1], found[0][2])[1])
    assert len(likely_pairs(board)) == 4


def test_pairs_that_cannot_be():
    board = pair_board()
    board.apply({"x": Net("x", "X")})
    with pytest.raises(OperationError, match="in the pair USB already"):
        rule_ops.add_pair(board, "dp", "x")
    with pytest.raises(OperationError, match="two different nets"):
        rule_ops.change_pair(board, replace(PAIR, negative="dp"))
    with pytest.raises(OperationError, match="clearance"):
        rule_ops.change_pair(board, replace(PAIR, gap=mm(0.1)))
    with pytest.raises(OperationError, match="narrower"):
        rule_ops.change_pair(board, replace(PAIR, width=mm(0.1)))
    with pytest.raises(OperationError, match="impedance"):
        rule_ops.change_pair(board, replace(PAIR, impedance=5))
    board.apply(rule_ops.delete_pair(board, "pair"))
    assert not board.rules.pairs


def test_a_pair_outlives_its_net():
    board = routed()
    board.apply(ops.delete_net(board, "dm"))
    assert not pair_status(board, board.rules.pairs[0]).routed
    check_board(board)
    assert ends(board) == (None, None)


def test_pairs_are_saved_and_older_files_open():
    board = routed(replace(PAIR, impedance=90))
    board.apply(ops.set_layers(board, [], (Gap(mm(1.5), 4.6),)))
    text = json.dumps(project.to_dict(project.Project(board)))
    again = project.loads(text).board
    assert again.rules.pairs == board.rules.pairs and again.gaps == board.gaps
    raw = json.loads(text)
    twice = json.loads(text)
    twice["board"]["rules"]["pairs"].append({**raw["board"]["rules"]["pairs"][0], "id": "other"})
    with pytest.raises(project.ProjectError, match="differential pairs"):
        project.loads(json.dumps(twice))
    raw["format_version"] = 9
    del raw["board"]["layer_gaps"], raw["board"]["rules"]["pairs"]
    old = project.loads(json.dumps(raw)).board
    assert not old.rules.pairs and old.gaps == usual_gaps(mm(1.6), 2)


# -- drawing -------------------------------------------------------------------


@pytest.mark.parametrize("turn", [45, 90, -45, -90, 30])
def test_the_distance_stays_the_same_around_corners(turn):
    way = math.radians(turn)
    line = [(0, 0), (mm(10), 0), (mm(10) + round(mm(10) * math.cos(way)), round(mm(10) * math.sin(way)))]
    a, b = offset(line, mm(0.25)), offset(line, -mm(0.25))
    for k in range(2):
        one, two = Shape((a[k], a[k + 1]), 0), Shape((b[k], b[k + 1]), 0)
        assert one.distance(two) == pytest.approx(mm(0.5), abs=5)


def test_too_short_corners_are_refused():
    with pytest.raises(OperationError, match="close together"):
        offset([(0, 0), (mm(5), 0), (mm(5), mm(0.1)), (0, mm(0.1))], mm(0.5))
    with pytest.raises(OperationError, match="too little"):
        draw(PAIR, [ends(pair_board())[0].middle, (mm(10.5), ends(pair_board())[0].middle[1])], ends(pair_board())[0])


@pytest.mark.parametrize("bend", [0, mm(8), -mm(8)])
def test_a_pair_from_pad_to_pad(bend):
    if bend:  # the pair comes into the second header from above or below, so turn that
        board = pair_board()
        start, _ = ends(board)
        y = start.middle[1]
        lines = draw(PAIR, [start.middle, (mm(20), y), (mm(20) + abs(bend), y + bend), (mm(40), y + bend)], start)
        board.apply({t.id: t for t in as_traces(PAIR, lines, TOP)})
        assert not {"clearance", "short"} & set(codes(board))
        return
    board = routed()
    assert codes(board) == []
    status = pair_status(board, PAIR)
    assert status.routed and status.equal and status.apart < mm(6) and status.together > mm(33)
    (run,) = status.runs
    assert (run.layer, run.width, run.gap, run.planes, run.bare) == (TOP, mm(0.3), mm(0.2), {BOTTOM}, 0)
    where, real = expected(board, TOP)
    assert real and run.impedance == pytest.approx(differential(mm(0.3), mm(0.2), where))
    for trace in board.traces:
        dx, dy = (abs(p - q) for p, q in zip(trace.start, trace.end, strict=True))
        assert min(dx, dy, abs(dx - dy)) <= 2  # only multiples of 45°


def test_crossed_ends_are_told():
    board = pair_board(crossed=True)
    start, end = ends(board)
    with pytest.raises(OperationError, match="wrong way round"):
        draw(PAIR, [start.middle, end.middle], start, end)


def test_through_vias_to_the_other_side():
    board = pair_board()
    board.apply({"plane": None})
    start, end = ends(board)
    a, b = start.middle, end.middle
    at, size = (mm(30), a[1]), (mm(0.8), mm(0.4))
    vias = via_end(board, PAIR, at, a, size)
    first = None
    for choice in (vias, turned(vias)):
        try:
            first, chosen = draw(PAIR, [a, at], start, choice), choice
        except OperationError as exc:
            assert "wrong way round" in str(exc)
    second = draw(PAIR, [at, b], chosen, end)
    copper = [*as_traces(PAIR, first, TOP), *as_vias(PAIR, chosen, size), *as_traces(PAIR, second, BOTTOM)]
    board.apply({o.id: o for o in copper})
    assert set(codes(board)) == {"unrouted"}  # ground lost its plane
    status = pair_status(board, PAIR)
    assert status.equal and [r.layer for r in status.runs] == [TOP, BOTTOM]
    assert {r.impedance for r in status.runs} == {None}


# -- checks --------------------------------------------------------------------


def test_the_gap_of_a_pair_is_no_clearance_problem():
    """A wide clearance holds towards everything else, and not between both halves."""
    board = routed()
    for net in ("dp", "dm"):
        board.apply({net: replace(board.objects[net], limits=NetLimits(clearance=mm(0.5)))})
    assert "clearance" not in codes(board)
    board.apply({"rules": replace(board.rules, pairs=())})
    assert "clearance" in codes(board)


def test_the_impedance_is_checked():
    assert "pair-impedance" not in codes(routed(PAIR))  # nothing is wanted
    board = routed(replace(PAIR, impedance=90))
    issue = found(board, "pair-impedance")
    assert "too high" in issue.text and issue.needed == "90 Ω" and issue.found.endswith("Ω")
    where, _ = expected(board, TOP)
    width = round(width_for(90, PAIR.gap, where, mm(0.1), mm(3)))
    assert width > mm(0.5)
    right = replace(PAIR, impedance=90, width=width)
    assert "pair-impedance" not in codes(routed(right))
    bare = routed(right)
    half = ((0, 0), (mm(25), 0), (mm(25), mm(40)), (0, mm(40)))
    bare.apply({"plane": replace(bare.objects["plane"], points=half)})
    assert "no plane under" in found(bare, "pair-impedance").found
    bare.apply({"plane": None})
    assert found(bare, "pair-impedance").found == "no plane"


def apart() -> Board:
    """The negative trace takes a way of its own."""
    board = routed()
    for trace in [t for t in board.traces if t.net == "dm"]:
        board.apply({trace.id: None})
    a, b = (e.negative for e in ends(board))
    low = a[1] - mm(8)
    points = [a, (mm(18), a[1]), (mm(26), low), (mm(34), low), (mm(42), b[1]), b]
    board.apply({f"m{k}": Trace(f"m{k}", TOP, p, q, mm(0.3), "dm") for k, (p, q) in enumerate(pairwise(points))})
    return board


def test_traces_that_part_are_reported():
    board = apart()
    issue = found(board, "pair-apart")
    assert issue.required == PAIR.apart and issue.measured > mm(30)
    assert found(board, "pair-skew").measured > mm(5)


def skewed() -> Board:
    """The pair goes around one corner to pads beside each other, so the outer trace is longer."""
    board = pair_board()
    board.apply({"J2": replace(board.objects["J2"], position=(mm(40), mm(8)), rotation=270.0)})
    start, end = ends(board)
    a, b = start.middle, end.middle
    way = [a, (b[0] - mm(4), a[1]), (b[0], a[1] - mm(4)), b]
    board.apply({t.id: t for t in as_traces(PAIR, draw(PAIR, way, start, end), TOP)})
    return board


def test_unequal_halves_get_waves():
    board = skewed()
    status = pair_status(board, PAIR)
    assert mm(0.5) < abs(status.difference) < mm(1) and "pair-skew" in codes(board)
    result = match_pair(board, PAIR)
    board.apply(result.changes)
    assert pair_status(board, PAIR).equal and codes(board) == []
    with pytest.raises(OperationError, match="already"):
        match_pair(board, PAIR)


def test_fix_all_makes_a_pair_equal():
    board = skewed()
    for fix in repair_all(board, Schematic()).done:
        board.apply(fix.board)
    assert "pair-skew" not in codes(board)


def test_tidying_leaves_pairs_alone():
    board = apart()
    with pytest.raises(OperationError, match="differential pairs"):
        tidy(board, {"dm"})
    with pytest.raises(OperationError):
        tidy(board)


def test_a_trace_end_finds_its_partner():
    board = pair_board()
    start, _ = ends(board)
    lines = draw(PAIR, [start.middle, (mm(25), start.middle[1])], start)
    traces = as_traces(PAIR, lines, TOP)
    board.apply({t.id: t for t in traces})
    last = next(t for t in reversed(traces) if t.net == "dp")
    end = end_at(board, PAIR, last.end, last.id)
    assert end.shapes is None and dist(end.positive, end.negative) == pytest.approx(PAIR.spacing, abs=5)


def test_an_accepted_difference_is_reported_again_when_it_grows():
    board = skewed()
    issue = found(board, "pair-skew")
    board.apply(rule_ops.accept(board, replace(issue, measured=issue.measured + 1000), "It is slow"))
    assert "pair-skew" not in codes(board)
    board.apply({"rules": replace(board.rules, accepted=())})
    board.apply(rule_ops.accept(board, replace(issue, measured=issue.measured - 1000), "It is slow"))
    assert "become worse" in found(board, "pair-skew").text
