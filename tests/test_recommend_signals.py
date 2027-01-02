"""Noise, fast signals and parts on both sides in the recommendations."""

from __future__ import annotations

import pytest
from test_placements import example, part

from circuitforge.core import placements
from circuitforge.core.forms import Shape, usual_area
from circuitforge.core.layering import Group, net_groups
from circuitforge.core.model import Layer
from circuitforge.core.noise import Noise, guess_fast, guess_noise, quiet_pairs, switched_nets
from circuitforge.core.ops import OperationError, set_outline
from circuitforge.core.placement_store import load_results, save_results
from circuitforge.core.placements import Comparison, Kind, Measures, Placement, changes_for, compare_placements
from circuitforge.core.ports import find_ports
from circuitforge.core.sides import spread, two_sided
from circuitforge.core.units import mm
from circuitforge.core.wishes import Goal, Wishes


@pytest.fixture(autouse=True)
def quick(monkeypatch):
    monkeypatch.setattr(placements, "SEEDS", 1)


def refs(board, noise, which: Noise) -> set[str]:
    return {board.objects[k].ref for k, n in noise.items() if n is which}


def names(board, nets) -> set[str]:
    return {board.net_name(n) for n in nets}


# -- noise ---------------------------------------------------------------------


def test_noisy_and_sensitive_parts_are_understood():
    board, _ = example("step-down-converter")
    assert names(board, switched_nets(board)) == {"PH"}
    assert refs(board, guess_noise(board), Noise.NOISY) == {"U1", "L1", "D1", "C3"}
    board, _ = example("arduino-board")
    noise = guess_noise(board)
    assert {"Y1", "C1", "C2"} <= refs(board, noise, Noise.QUIET) and not refs(board, noise, Noise.NOISY)
    board, _ = example("microphone-preamp")
    assert {"U1", "J2"} <= refs(board, guess_noise(board), Noise.QUIET)


def test_parts_that_share_a_signal_belong_together():
    board, _ = example("stepper-driver")
    pairs = quiet_pairs(board, guess_noise(board))
    # The potentiometer sets the current of the driver, so only the motor should be far from it.
    assert [(board.objects[a].ref, board.objects[b].ref) for a, b, _ in pairs] == [("J2", "RV1")]


def test_sensitive_parts_get_away_from_noise():
    board, sheet = example("power-supply")
    noise = {part(board, "U2").id: Noise.NOISY, part(board, "D2").id: Noise.QUIET}
    plain = compare_placements(board, sheet, kinds=(Kind.FLOW,))
    result = compare_placements(board, sheet, kinds=(Kind.FLOW,), wishes=Wishes(noise=noise))
    one = result.found[0]
    assert plain.found[0].measures.noise is None
    assert one.measures.noise == 1.0 and one.measures.noisiest[2] >= mm(10)
    assert any("make noise are far" in t for t in one.good) and one.measures.errors == 0


# -- fast signals --------------------------------------------------------------


def test_fast_nets_are_found_and_can_be_corrected():
    board, sheet = example("esp32-board")
    ports = find_ports(board, sheet)
    fast = guess_fast(board, ports)
    assert names(board, fast) == {"USB_D+", "USB_D-"}
    other = next(n.id for n in board.nets if n.name == "TXD0") if board.net_by_name("TXD0") else next(iter(fast))
    groups = net_groups(board, ports, {other})
    assert [n for n, g in groups.items() if g is Group.FAST] == [other]


def test_fast_signals_get_short_ways():
    board, sheet = example("led-chaser")
    far = max(
        (n for n in board.nets if 1 < sum(p.net == n.id for p in board.all_pads()) < 4),
        key=lambda n: placements.net_lengths(board, [n.id])[n.id],
    )
    plain = compare_placements(board, sheet, kinds=(Kind.SHORT,), route=False)
    result = compare_placements(board, sheet, kinds=(Kind.SHORT,), route=False, wishes=Wishes(fast=frozenset([far.id])))
    one = result.found[0]
    without = placements.net_lengths(plain.found[0].board, [far.id])[far.id]
    assert one.measures.fast <= without and one.measures.fast < result.now.measures.fast
    assert one.measures.longest == (far.name, one.measures.fast)
    assert any(t.startswith("Fast signals are") and "shorter" in t for t in one.good)


# -- both sides ----------------------------------------------------------------


def test_only_small_parts_go_to_the_bottom():
    board, sheet = example("level-shifter")
    ports = find_ports(board, sheet)
    kept, loud = part(board, "R1").id, part(board, "R2").id
    made = spread(board, ports, Wishes(locked=frozenset([kept]), noise={loud: Noise.NOISY}))
    below = {c.ref for c in made.components if c.side is Layer.BOTTOM}
    assert len(below) >= 4 and not below & {"J1", "J2", "R1", "R2"} and two_sided(made) and not two_sided(board)
    with pytest.raises(OperationError, match="both sides already"):
        spread(made, ports, Wishes())
    board, sheet = example("lm386-amplifier")
    with pytest.raises(OperationError, match="Too few"):
        spread(board, find_ports(board, sheet), Wishes())


def test_parts_on_both_sides_make_the_board_smaller(tmp_path):
    board, sheet = example("level-shifter")
    wishes = Wishes(shapes=(Shape.SQUARE, Shape.BOTH), fast=frozenset())
    result = compare_placements(board, sheet, kinds=(Kind.FLOW,), wishes=wishes)
    both = result.both
    assert both and both.measures.errors == both.measures.missing == 0
    square = next(p for p in result.found if p.shape is Shape.SQUARE)
    assert usual_area(both.board) < usual_area(square.board)
    assert any("assembled twice" in t for t in both.weak)
    assert ("cost" in result.advice and "both sides" in result.advice) or "not worth it" in result.advice
    now = board.snapshot()
    now.apply(changes_for(both.board, [board], now))
    assert now.objects == both.board.objects and any(c.side is Layer.BOTTOM for c in now.components)
    file = tmp_path / "a.cforge"
    save_results(tmp_path, file, result, find_ports(board, sheet), {})
    again = load_results(tmp_path, file)[0]
    assert again.wishes == wishes and again.both.board.objects == both.board.objects
    assert [p.measures for p in again.found] == [p.measures for p in result.found]


def sized(board, share: float, shape: Shape | None) -> Placement:
    """A perfect result on a smaller board, without any work."""
    edge = tuple((round(x * share), y) for x, y in board.outline.corners)
    made = board.snapshot()
    made.apply(set_outline(edge))
    x, y = edge[2][0] - edge[0][0], edge[2][1] - edge[0][1]
    return Placement(Kind.FLOW, made, Measures(1e8, 0, 0, 0, 1e8, 0, 0, (1, 1), None, None, size=(x, y)), shape=shape)


@pytest.mark.parametrize(
    ("share", "goal", "worth"),
    [(0.95, Goal.BALANCED, False), (0.6, Goal.BALANCED, True), (0.9, Goal.SMALL, True), (0.7, Goal.SOLDER, False)],
)
def test_whether_both_sides_are_worth_it(share, goal, worth):
    board, _ = example("level-shifter")
    one, both = sized(board, 0.8, Shape.SQUARE), sized(board, 0.8 * share, Shape.BOTH)
    result = Comparison(sized(board, 1, None), routed=True, sized=True, wishes=Wishes(goal))
    placements._judge(result, [one, both])
    assert (result.best is both) == worth
    if worth:
        assert "costs more to assemble" in result.advice
    else:
        assert result.best in (one, None) and ("not worth it" in result.advice or "are possible" in result.advice)
