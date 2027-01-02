"""Priorities of reported problems, and repairs that may move more than the problem itself."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PySide6.QtCore import QEventLoop, Qt, QTimer
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog
from test_ui import app, ui  # noqa: F401  (fixtures)

from circuitforge.core.autoroute import route_missing
from circuitforge.core.checks import Priority, Severity, priority_of
from circuitforge.core.drc_rules import RULES
from circuitforge.core.effects import check_board
from circuitforge.core.example import build_example
from circuitforge.core.forcing import can_force, force, force_all, widened
from circuitforge.core.model import Board, Component, Trace, Via
from circuitforge.core.repairs import repair, repair_all
from circuitforge.core.rule_ops import change_rules
from circuitforge.ui import fixing

LEFT = Qt.MouseButton.LeftButton
MIL = 25_400
SIDE = 1050
#: The 555 example on a small board, in mil: x, y from the top, angle. C2 lies on pin 5 of U1, on the same net.
PLACES = {
    "U1": (433, 322, 180),
    "C2": (200, 174, 180),
    "R1": (157, 322, 90),
    "C3": (117, 479, 180),
    "C1": (807, 164, 180),
    "R3": (750, 376, 270),
    "J1": (260, 800, 0),
    "D1": (860, 800, 90),
    "R2": (560, 640, 180),
}


def small_board(width: int = SIDE, **places) -> Board:
    """Routed, as far as that is possible."""
    board = build_example().board.snapshot()
    spots = PLACES | places
    changes = {o.id: None for o in board.objects.values() if isinstance(o, (Trace, Via))}
    changes |= {c.id: None for c in board.components if c.ref not in spots}
    for comp in board.components:
        if comp.ref in spots:
            x, y, turn = spots[comp.ref]
            changes[comp.id] = replace(comp, position=(x * MIL, (SIDE - y) * MIL), rotation=turn)

    def square(gap: int):
        low, right, top = gap * MIL, (width - gap) * MIL, (SIDE - gap) * MIL
        return ((low, low), (right, low), (right, top), (low, top))

    changes[board.outline.id] = replace(board.outline, corners=square(0), radii=(75 * MIL,) * 4)
    changes |= {z.id: replace(z, points=square(12)) for z in board.zones}
    board.apply(changes)
    board.apply(route_missing(board, None, 10).changes)
    return board


def errors(board: Board) -> list[str]:
    return [i.code for i in check_board(board).result.issues if i.severity is Severity.ERROR]


def part(board: Board, ref: str) -> Component:
    return next(c for c in board.components if c.ref == ref)


# -- repairs -------------------------------------------------------------------


def test_parts_whose_pads_lay_on_each_other_are_moved_apart_and_joined_by_a_trace():
    board = small_board()
    issue = next(i for i in check_board(board).result.issues if i.code == "courtyard-overlap")
    assert issue.text == "U1 and C2 overlap"
    found = repair(issue, board, build_example().schematic)
    assert found and not errors(found.after.board)
    assert part(found.after.board, "U1") == part(board, "U1")


def test_a_part_without_room_is_forced_to_fit():
    """C1 sticks out of a board that is too narrow. Careful repairs find no place for it."""
    sheet = build_example().schematic
    careful = repair_all(small_board(850), sheet, sides=("pcb",))
    assert "outside-board" in {i.code for i in careful.left}
    forced = force_all(careful.board, sheet)
    assert forced.done and not errors(forced.board) and not forced.why
    assert {c.ref for c in forced.board.components} == set(PLACES)


def test_only_the_chosen_problem_is_forced():
    board = small_board(950, R3=(840, 164, 270))
    issues = [i for i in check_board(board).result.issues if i.severity is Severity.ERROR]
    chosen = next(i for i in issues if i.text == "U1 and C2 overlap")
    result = force_all(board, build_example().schematic, {chosen.key})
    assert result.start == [chosen] and not result.left
    assert part(result.board, "C1") == part(board, "C1")
    assert "courtyard-overlap" in errors(result.board)  # of C1 and R3


def test_a_board_gets_larger_on_one_side_only():
    board = small_board()
    changes = widened(board, 2, 1_000_000)
    after = board.snapshot()
    after.apply(changes)
    (x0, y0, x1, y1), (a, b, c, d) = board.rim.box, after.rim.box
    assert (a, b, c, d) == (x0, y0, x1 + 1_000_000, y1)
    assert set(changes) == {board.outline.id, *(z.id for z in board.zones)}


def test_what_needs_a_decision_is_not_forced():
    board = small_board()
    issue = next(i for i in check_board(board).result.issues if i.code == "silk-edge")
    why: dict[str, str] = {}
    assert not can_force(issue, board) and force(issue, board, why=why) is None and "decision" in why[issue.key]


# -- priorities ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("rule", "severity", "priority"),
    [
        ("short", Severity.ERROR, Priority.CRITICAL),
        ("courtyard-overlap", Severity.ERROR, Priority.HIGH),
        ("trace-end", Severity.WARNING, Priority.MEDIUM),
        ("silk-overlap", Severity.WARNING, Priority.LOW),
        ("silk-edge", Severity.INFO, Priority.LOW),
        ("short", Severity.INFO, Priority.LOW),  # as the user chose
        ("silk-overlap", Severity.ERROR, Priority.HIGH),
    ],
)
def test_priority(rule, severity, priority):
    assert priority_of(RULES[rule], severity) is priority


@pytest.fixture
def desk(ui):  # noqa: F811
    ui.w.open_example()
    ui.w.show_workspace("pcb")
    ui.settle()
    return ui


def show(desk, board: Board) -> None:
    state = desk.state
    gone = {k: None for k in state.board.objects if k not in board.objects}
    assert state.run("Load", {**gone, **{k: o for k, o in board.objects.items() if state.board.objects.get(k) != o}})
    state.check_now()
    desk.settle()


def groups(panel) -> list[str]:
    heads = [panel.tree.topLevelItem(i) for i in range(panel.tree.topLevelItemCount())]
    return [h.text(0) for h in heads if h.childCount()]


def test_the_list_is_divided_by_priority_and_remembers_closed_groups(desk):
    panel, state = desk.w.pcb.messages, desk.state
    board = small_board(950, C1=(880, 164, 180))
    show(desk, board)
    assert [g.split()[0] for g in groups(panel)] == ["Critical", "High", "Low"]
    head = panel.tree.topLevelItem(2)
    assert head.text(0) == f"Low ({head.childCount()})" and "without changing" in head.toolTip(0)
    head.setExpanded(False)
    panel.tree.setCurrentItem(head)
    assert panel.current() is None and not panel.fix_button.isEnabled() and not panel.force_button.isEnabled()
    rules = state.board.rules
    state.run("Rules", change_rules(state.board, replace(rules, severities=(("courtyard-overlap", "Warning"),))))
    state.check_now()
    desk.settle()
    assert [g.split()[0] for g in groups(panel)] == ["Critical", "Medium", "Low"]
    assert [panel.tree.topLevelItem(i).isExpanded() for i in range(3)] == [True, True, False]
    panel._copy()
    assert "Medium\tWarning\tU1 and C2 overlap" in QApplication.clipboard().text()


def wait_for(desk, seconds=60):
    """In a real event loop, which lets the work beside the window go on while the window has nothing to do."""
    loop, stop = QEventLoop(), QTimer(interval=20)
    stop.timeout.connect(lambda: desk.w.fixer.busy or loop.quit())
    stop.start()
    QTimer.singleShot(seconds * 1000, loop.quit)
    loop.exec()
    assert not desk.w.fixer.busy, "took too long"


def test_force_is_offered_for_what_fix_all_leaves(desk, monkeypatch):
    panel, fixer, state = desk.w.pcb.messages, desk.w.fixer, desk.state
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: QDialog.DialogCode.Accepted)
    show(desk, small_board(850))
    QTest.mouseClick(panel.fix_all_button, LEFT)
    wait_for(desk)
    assert "not repaired" in fixer.bar.text and fixer.bar.buttons[0].text() == "Force repair…"
    QTest.mouseClick(fixer.bar.buttons[0], LEFT)
    wait_for(desk)
    assert not errors(state.board) and "corrected" in fixer.bar.text
    state.undo()
    assert errors(state.board)


def test_one_problem_can_be_forced_from_the_list(desk, monkeypatch):
    panel, state = desk.w.pcb.messages, desk.state
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: QDialog.DialogCode.Accepted)
    show(desk, small_board())
    panel.tree.setCurrentItem(next(i for i in panel.items() if "U1 and C2" in i.text(1)))
    assert panel.force_button.isVisible() and panel.force_button.isEnabled()
    QTest.mouseClick(panel.force_button, LEFT)
    wait_for(desk)
    assert not errors(state.board) and state.doc.last.label == "Forced repair"
    assert not desk.w.workspaces["schematic"].messages.force_button.isVisibleTo(desk.w)
