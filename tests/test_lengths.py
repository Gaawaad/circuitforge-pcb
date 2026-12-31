"""Groups of nets whose traces are to be equally long."""

from __future__ import annotations

import json
import math
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from test_simulation_ui import accept, wait, window  # noqa: F401
from test_ui import app, ui  # noqa: F401

from circuitforge.ai.answers import Change
from circuitforge.ai.proposals import plan
from circuitforge.core import project, rule_ops
from circuitforge.core.checks import Severity
from circuitforge.core.effects import check_board
from circuitforge.core.geometry import dist, rotate_about
from circuitforge.core.lengths import group_status, measure
from circuitforge.core.library import builtin_library
from circuitforge.core.matching import match_group, remove_waves
from circuitforge.core.model import Board, Component, IntegrityError, Layer, Net, Outline, Trace, Via
from circuitforge.core.ops import OperationError
from circuitforge.core.repairs import repair_all
from circuitforge.core.rules import LengthGroup
from circuitforge.core.schematic import Schematic
from circuitforge.core.units import mm
from circuitforge.ui import lengths_panel

LIB = builtin_library()
HEADER = LIB[next(n for n in LIB if n.startswith("PinHeader_1x04"))]
NETS = ["n0", "n1", "n2", "n3"]


def bus(angle: float = 0, group: LengthGroup | None = None, detour: float = 5) -> Board:
    """Four nets between two pin headers. The first one takes a way around, so it is longer."""
    board, middle = Board(), (mm(30), mm(30))
    group = group or LengthGroup("g", "Bus")
    pins = tuple((str(i + 1), key) for i, key in enumerate(NETS))
    board.apply(
        {
            "rules": replace(board.rules, length_groups=(group,)),
            "outline": Outline(((0, 0), (mm(60), 0), (mm(60), mm(60)), (0, mm(60)))),
            **{key: Net(key, f"D{i}", length_group=group.id) for i, key in enumerate(NETS)},
        }
    )
    for ref, x in (("J1", 9), ("J2", 51)):
        at = rotate_about((mm(x), mm(30)), middle, angle)
        board.apply({ref: Component(ref, ref, "", HEADER, at, angle % 360, pad_nets=pins)})
    pads = {p.label: p.center for p in board.all_pads()}
    for i, net in enumerate(NETS):
        points = [pads[f"J1.{i + 1}"], pads[f"J2.{i + 1}"]]
        if i == 0:
            a, b = (rotate_about(p, middle, -angle) for p in points)
            way = mm(detour)
            points[1:1] = [rotate_about(p, middle, angle) for p in ((a[0] + way, a[1] + way), (b[0] - way, a[1] + way))]
        for k, (a, b) in enumerate(zip(points, points[1:], strict=False)):
            key = f"t{i}{k}"
            board.apply({key: Trace(key, Layer.TOP, a, b, mm(0.2), net)})
    return board


def after(board: Board, changes) -> Board:
    copy = Board(dict(board.objects))
    copy.apply(changes)
    return copy


def the_group(board: Board) -> LengthGroup:
    return board.rules.length_groups[0]


def lengths(board: Board) -> list[float]:
    return [r.route.length / 1e6 for r in group_status(board, the_group(board)).rows if r.route]


def problems(board: Board) -> list[str]:
    return [i.code for i in check_board(board).result.issues if i.severity is not Severity.INFO]


# -- measuring -----------------------------------------------------------------


def test_length_runs_from_pad_to_pad_without_branches_and_through_vias():
    board = bus()
    assert lengths(board) == pytest.approx([32 + 2 * math.hypot(5, 5), 42, 42, 42])
    # A short branch does not count, wherever it leaves.
    branch = Trace("b", Layer.TOP, (mm(30), board.objects["t10"].start[1]), (mm(31), mm(29)), mm(0.2), "n1")
    assert lengths(after(board, {"b": branch}))[1] == pytest.approx(42)
    # Through the board and back again.
    t = board.objects["t30"]
    p, q = (mm(20), t.start[1]), (mm(40), t.start[1])
    changed = after(
        board,
        {
            "t30": replace(t, end=p),
            "x": Trace("x", Layer.BOTTOM, p, q, mm(0.2), "n3"),
            "y": Trace("y", Layer.TOP, q, t.end, mm(0.2), "n3"),
            "v": Via("v", p, mm(0.8), mm(0.4), "n3"),
            "w": Via("w", q, mm(0.8), mm(0.4), "n3"),
        },
    )
    assert lengths(changed)[3] == pytest.approx(42 + 2 * board.output.thickness / 1e6)


def test_what_is_not_routed_has_no_length():
    board = after(bus(), {"t10": None})
    status = group_status(board, the_group(board))
    assert [r.route is None for r in status.rows] == [False, True, False, False] and not status.matched
    assert not measure(board, ["n1"])
    issues = [i for i in check_board(board).result.issues if i.code == "length-mismatch"]
    assert {i.key for i in issues} == {"length-mismatch|n2", "length-mismatch|n3"}
    found = match_group(board, the_group(board))
    assert found.left == {"D1": "not completely routed"} and set(found.longer) == {"D2", "D3"}


# -- matching ------------------------------------------------------------------


@pytest.mark.parametrize("angle", [0, 45, 90, 17, 205])
def test_traces_get_the_same_length_and_no_rule_is_broken(angle):
    board = bus(angle)
    assert problems(board) == ["length-mismatch"] * 3
    found = match_group(board, the_group(board))
    done = after(board, found.changes)
    assert not found.left and problems(done) == []
    assert max(lengths(done)) - min(lengths(done)) < 0.002
    assert done.objects["t00"] == board.objects["t00"], "the longest one stays as it is"
    # What is right already is left alone, and the waves can be taken out without a trace.
    with pytest.raises(OperationError, match="equally long already"):
        match_group(done, the_group(done))
    again = after(done, remove_waves(done, NETS))
    assert sorted(lengths(again)) == pytest.approx(sorted(lengths(board))) and len(again.traces) == len(board.traces)
    with pytest.raises(OperationError, match="no waves"):
        remove_waves(again, NETS)


def test_waves_have_corners_of_45_degrees():
    board = bus()
    done = after(board, match_group(board, the_group(board)).changes)
    for t in done.traces:
        dx, dy = abs(t.end[0] - t.start[0]), abs(t.end[1] - t.start[1])
        assert min(dx, dy) <= 2 or abs(dx - dy) <= 2


def test_a_chosen_length_and_matching_once_more():
    board = bus(group=LengthGroup("g", "Bus", target=mm(70), tolerance=mm(0.02)))
    assert problems(board) == ["length-mismatch"] * 4
    done = after(board, match_group(board, the_group(board)).changes)
    assert lengths(done) == pytest.approx([70] * 4, abs=0.02) and problems(done) == []
    # A shorter length later: the old waves go, so nothing piles up.
    shorter = replace(the_group(done), target=mm(47))
    done = after(done, rule_ops.change_length_group(done, shorter))
    assert problems(done) == ["length-mismatch"] * 4
    less = after(done, match_group(done, shorter).changes)
    assert lengths(less) == pytest.approx([47] * 4, abs=0.02) and len(less.traces) < len(done.traces)


def test_waves_keep_away_from_other_copper_and_the_edge():
    board = bus()
    walls = {}
    for k in range(4):  # vias of another net between the traces
        at = (mm(16 + 8 * k), board.objects["t20"].start[1] + mm(1.27))
        walls[f"v{k}"] = Via(f"v{k}", at, mm(0.6), mm(0.3), "other")
    board = after(board, {"other": Net("other", "OTHER"), **walls})
    before = [i for i in problems(board) if i != "length-mismatch"]
    done = after(board, match_group(board, the_group(board)).changes)
    assert problems(done) == before
    assert max(lengths(done)) - min(lengths(done)) < 0.1


def test_too_little_room_is_said():
    board = bus(group=LengthGroup("g", "Bus", target=mm(400)))
    found = match_group(board, the_group(board))
    done = after(board, found.changes)
    assert set(found.left) == {"D0", "D1", "D2", "D3"} and "too short" in found.left["D1"]
    assert min(lengths(done)) > 50 and problems(done) == ["length-mismatch"] * 4, "it goes as far as there is room"
    short = bus(group=LengthGroup("g", "Bus", target=mm(44)))
    assert "too long" in match_group(short, the_group(short)).left["D0"]


def test_ways_around_something_are_not_taken_for_waves():
    board = bus()
    with pytest.raises(OperationError, match="no waves"):
        remove_waves(board, NETS)


def test_other_copper_in_the_way_keeps_the_waves():
    board = bus()
    done = after(board, match_group(board, the_group(board)).changes)
    line = board.objects["t10"]
    waves = [t for t in done.traces if t.net == "n1" and dist(t.start, t.end) > 0]
    open_ = next(
        x
        for x in range(line.start[0], line.end[0], mm(0.01))
        if all(t.shape().distance(Via("", (x, line.start[1]), mm(0.1), 1).shape()) > mm(0.1) for t in waves)
    )
    via = Via("v", (open_, line.start[1]), mm(0.1), mm(0.05), "other")
    with pytest.raises(OperationError, match="in the way"):
        remove_waves(after(done, {"other": Net("other", "OTHER"), "v": via}), NETS)


def test_fix_all_matches_lengths():
    board = bus()
    found = repair_all(board, Schematic())
    assert not found.left and len(found.done) == 3
    assert max(lengths(found.board)) - min(lengths(found.board)) < 0.1


# -- groups --------------------------------------------------------------------


def test_groups_are_edited_saved_and_deleted():
    board = bus()
    key, changes = rule_ops.add_length_group(board, ["n2", "n3"], "Pair")
    board = after(board, changes)
    assert [n.name for n in board.nets if n.length_group == key] == ["D2", "D3"]
    with pytest.raises(OperationError, match="already"):
        rule_ops.add_length_group(board, [], "pair")
    board = after(board, rule_ops.set_group_nets(board, ["n0", "n3"], key))
    assert [n.length_group for n in board.nets] == [key, "g", None, key]
    raw = json.loads(json.dumps(project.to_dict(project.Project(board=board))))
    assert project.from_dict(raw).board.objects == board.objects
    with pytest.raises(IntegrityError):
        after(board, {"rules": replace(board.rules, length_groups=())})
    board = after(board, rule_ops.delete_length_group(board, key))
    assert [n.length_group for n in board.nets] == [None, "g", None, None]


def test_projects_from_before_open_without_groups():
    raw = project.to_dict(project.Project(board=bus()))
    raw["format_version"] = 6
    raw["board"]["outline"] = raw["board"]["outline"] and raw["board"]["outline"]["corners"]
    del raw["board"]["cutouts"]
    del raw["board"]["rules"]["length_groups"]
    for net in raw["board"]["nets"]:
        del net["length_group"]
    board = project.from_dict(raw).board
    assert not board.rules.length_groups and all(n.length_group is None for n in board.nets)


def test_the_assistant_can_match_lengths():
    board = bus()
    result = plan([Change("match_lengths", "bus")], board, Schematic())
    assert not result.steps[0].problem and problems(after(board, result.board)) == []
    bare = after(board, rule_ops.delete_length_group(board, "g"))
    result = plan([Change("match_lengths", "D0, D1", value="Pair")], bare, Schematic())
    done = after(bare, result.board)
    assert the_group(done).name == "Pair" and lengths(done)[0] == pytest.approx(lengths(done)[1], abs=0.1)
    assert "no net D9" in plan([Change("match_lengths", "D9")], bare, Schematic()).steps[0].problem


# -- the window ----------------------------------------------------------------


def test_from_selected_traces_to_equal_lengths(window, monkeypatch):  # noqa: F811
    board = bus()
    board = after(board, rule_ops.delete_length_group(board, "g"))
    window.state.open_project(project.Project(board=board), None, "Bus")
    window.show_workspace("pcb")
    state, panel = window.state, window.pcb.lengths
    window.actions_["match_lengths"].trigger()
    assert "in a group" in window.hint.text(), "without a group it says what to do"

    state.select({"t00", "t10", "t20"})

    def fill(dialog):
        assert dialog.nets() == ["n0", "n1", "n2"], "it starts with what is selected"
        dialog.name.setText("Data")
        dialog.list.item(3).setCheckState(Qt.CheckState.Checked)
        dialog.fields["tolerance"].setText("nonsense")
        dialog.accept()
        assert not dialog.result() and "nonsense" in dialog.problem.text()
        dialog.fields["tolerance"].setText("4 mil")
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(lengths_panel.GroupDialog, "exec", fill)
    panel.new_button.click()
    state.analyse_now()
    top = panel.tree.topLevelItem(0)
    assert top.text(0) == "Data" and top.childCount() == 4
    assert top.child(0).text(2) == "✓" and top.child(1).text(2).startswith("-4.14")

    assert the_group(state.board).tolerance == 101_600

    def longer(dialog):
        dialog.fields["target"].setText("50")
        dialog.accept()
        return dialog.result()

    monkeypatch.setattr(lengths_panel.GroupDialog, "exec", longer)
    panel.edit_button.click()
    assert the_group(state.board).target == mm(50) and the_group(state.board).name == "Data"

    seen = accept(monkeypatch)
    panel.match_button.click()
    wait(lambda: not window.fixer.busy, 60)
    assert seen and seen[0][0].startswith("Match lengths: D0") and state.doc.undo_label == "Match lengths"
    assert lengths(state.board) == pytest.approx([50] * 4, abs=0.1) and not state.issues
    assert panel.tree.topLevelItem(0).text(2) == "equal"
    panel.straight_button.click()
    assert lengths(state.board)[1] == pytest.approx(42)
    window.active.undo()
    assert lengths(state.board)[1] == pytest.approx(50, abs=0.1)
    panel.delete_button.click()
    assert not state.board.rules.length_groups and not panel.match_button.isEnabled()
