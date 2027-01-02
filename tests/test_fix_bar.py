"""The search for repairs beside the window: the bar, the marks in the list and edits made meanwhile."""

from __future__ import annotations

import threading
import time
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMessageBox
from test_ui import app, ui  # noqa: F401  (fixtures)

from circuitforge.core import pacing
from circuitforge.core.checks import Severity
from circuitforge.core.connectivity import analyse
from circuitforge.core.example import build_example
from circuitforge.core.model import Via
from circuitforge.core.repairs import refit, repair_all, still_open
from circuitforge.core.rule_ops import change_rules
from circuitforge.core.units import mm
from circuitforge.ui import fixing
from circuitforge.ui.issue_panel import Mark

LEFT = Qt.MouseButton.LeftButton
YES, NO = QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected


def small_vias(board, count=12):
    """Vias that are too small, on a free strip of a board that is made larger for them."""
    outline = board.outline
    right = max(x for x, _ in outline.corners)
    points = tuple((x + mm(40) if x == right else x, y) for x, y in outline.corners)
    low, net = min(y for _, y in points), board.net_by_name("GND").id
    vias = {
        f"v{n}": Via(f"v{n}", (right + mm(4 + 5 * (n % 6)), low + mm(4 + 5 * (n // 6))), mm(0.5), mm(0.25), net)
        for n in range(count)
    }
    return {outline.id: replace(outline, corners=points), **vias}


def unrouted(board, *names):
    nets = {board.net_by_name(n).id for n in names}
    return {t.id: None for t in board.traces if t.net in nets}


@pytest.fixture
def desk(ui, monkeypatch):  # noqa: F811
    monkeypatch.setattr(fixing, "QUICK", -1.0)  # nothing opens by itself
    ui.w.open_example()
    ui.w.show_workspace("pcb")
    ui.settle()
    return ui


def wait(done, seconds=30):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "took too long"
        QTest.qWait(5)


def marks(desk):
    """The problems in the list, with what is said about their repair."""
    tree = desk.w.pcb.messages.tree
    column = tree.columnCount() - 1
    assert not tree.isColumnHidden(column)
    return {i.text(1): i.text(column) for i in desk.w.pcb.messages.items()}


def found(desk):
    wait(lambda: desk.w.fixer.busy and not desk.w.fixer._job)


def test_the_window_stays_usable_and_shows_every_step(desk, monkeypatch):
    state, fixer, bar = desk.state, desk.w.fixer, desk.w.fixer.bar
    state.run("Break", {**small_vias(state.board), **unrouted(state.board, "TIMING", "OUT")})
    state.check_now()
    total = 36 + len(state.conn.rats)
    gate, go = threading.Event(), threading.Event()
    real = fixing.repair_all

    def slow(*args, tell, **more):
        def heard(progress):
            tell(progress)
            if progress.solved and not gate.is_set():
                gate.set()
                go.wait(20)

        return real(*args, tell=heard, **more)

    monkeypatch.setattr(fixing, "repair_all", slow)
    QTest.mouseClick(desk.w.pcb.messages.fix_all_button, LEFT)
    wait(gate.is_set)
    fixer._show_progress()
    seen = set(marks(desk).values())
    assert {Mark.WORKING.value, Mark.FOUND.value} <= seen
    assert bar.isVisible() and bar.progress.value() >= 36 and "Now: Routing" in bar.text
    assert "36 found" in bar.count.text()
    assert desk.w.isEnabled() and not desk.w.pcb.messages.fix_all_button.isEnabled()
    # The user goes on working: a part is renamed and it is in the list of edits at once.
    part = state.board.components[0]
    assert state.run("Value", {part.id: replace(part, value="mine")})
    go.set()
    found(desk)
    assert f"Repairs were found for {total} of {total} problems" in bar.text
    assert set(marks(desk).values()) == {Mark.FOUND.value}

    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: YES)
    QTest.mouseClick(bar.buttons[0], LEFT)
    wait(lambda: not fixer.busy)
    assert state.board.objects[part.id].value == "mine"
    assert not [i for i in state.drc.issues if i.severity is Severity.ERROR]
    assert set(marks(desk).values()) == {Mark.CORRECTED.value} and len(fixer._corrected) == total
    assert f"{total} problems corrected" in bar.text
    state.undo()  # then they are reported again
    desk.settle()
    assert desk.w.pcb.messages.marks is None


def test_stopping_keeps_what_was_found(desk, monkeypatch):
    state, fixer, bar = desk.state, desk.w.fixer, desk.w.fixer.bar
    state.run("Break", {**small_vias(state.board), **unrouted(state.board, "TIMING")})
    state.check_now()
    waiting = threading.Event()
    real = fixing.repair_all

    def slow(*args, tell, **more):
        def heard(progress):
            tell(progress)
            while progress.solved:
                waiting.set()
                pacing.breathe()

        return real(*args, tell=heard, **more)

    monkeypatch.setattr(fixing, "repair_all", slow)
    fixer.fix_all(("pcb",))
    wait(waiting.is_set)
    QTest.mouseClick(bar.buttons[0], LEFT)
    found(desk)
    assert f"Stopped. Repairs were found for 36 of {36 + len(state.conn.rats)} problems" in bar.text
    assert sorted(set(marks(desk).values())) == [Mark.SKIPPED.value, Mark.FOUND.value]
    before = dict(state.board.objects)
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: NO)
    QTest.mouseClick(bar.buttons[0], LEFT)
    wait(lambda: not fixer._job)
    assert fixer.busy and state.board.objects == before  # closing the preview does not throw them away
    QTest.mouseClick(bar.buttons[1], LEFT)
    assert not fixer.busy and not bar.progress.isVisible() and state.board.objects == before


def test_the_reason_is_shown_for_what_is_not_repaired(desk):
    state = desk.state
    part = next(c for c in state.board.components if c.ref == "J1")
    tiny = replace(part.footprint, pads=tuple(replace(p, drill=mm(0.1)) if p.drill else p for p in part.footprint.pads))
    state.run("Break", {part.id: replace(part, footprint=tiny)})
    state.check_now()
    desk.w.fixer.fix_all(("pcb",))
    wait(lambda: not desk.w.fixer.busy)
    panel = desk.w.pcb.messages
    assert Mark.LEFT.value in marks(desk).values() and "not repaired" in desk.w.fixer.bar.text
    rows = zip(panel.items(), panel._rows, strict=True)
    panel.tree.setCurrentItem(next(item for item, r in rows if r and r.issue and r.issue.code == "drill"))
    assert "needs a decision from you" in panel.advice.text()
    assert not panel.force_button.isEnabled()  # nothing that moves makes the holes of a footprint larger


def test_another_project_ends_the_search(desk, monkeypatch):
    def endless(*_a, **_k):
        while True:
            pacing.breathe()

    monkeypatch.setattr(fixing, "repair_all", endless)
    desk.w.fixer.fix_all()
    thread = desk.w.fixer._job.thread
    desk.state.open_project(build_example(), None, "Other")
    assert not desk.w.fixer.busy and not desk.w.fixer.bar.isVisible()
    wait(lambda: not thread.is_alive())


def test_the_sizes_of_the_vias_can_become_the_rules(desk, monkeypatch):
    state, bar = desk.state, desk.w.fixer.bar
    state.run("Vias", small_vias(state.board))
    state.check_now()
    assert bar.isVisible() and "12 vias are smaller" in bar.text
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.No)
    before = state.board.rules
    QTest.mouseClick(bar.buttons[0], LEFT)
    assert state.board.rules is before
    monkeypatch.setattr(QMessageBox, "question", lambda *_a: QMessageBox.StandardButton.Yes)
    QTest.mouseClick(bar.buttons[0], LEFT)
    desk.settle()
    assert state.board.rules.limits.via_diameter == mm(0.5) and not state.drc.count(Severity.ERROR)
    assert not bar.isVisible()
    state.undo()
    desk.settle()
    QTest.mouseClick(bar.buttons[1], LEFT)
    state.check_now()
    assert not bar.isVisible()  # declined for this board


# -- without a window ----------------------------------------------------------


def broken():
    project = build_example()
    project.board.apply({**small_vias(project.board), **unrouted(project.board, "TIMING", "OUT")})
    return project.board, project.schematic


def test_many_small_vias_are_one_repair():
    board, sheet = broken()
    news = []
    result = repair_all(board, sheet, tell=news.append)
    assert not result.left and not result.unfinished
    vias = next(r for r in result.done if r.issues)
    assert vias.text == "Make 12 vias as large as the rules ask" and len(vias.issues) == 36
    assert len(news) < 15  # and not one step for each
    assert all(len(p.start) == 36 + len(analyse(board).rats) and not p.solved & p.working for p in news)


def test_vias_without_room_get_new_routes():
    board, sheet = broken()
    limits = replace(board.rules.limits, via_diameter=mm(0.6))
    board.apply(change_rules(board, replace(board.rules, limits=limits)))
    # Two of them stand so close that they cannot both grow.
    other = board.net_by_name("OUT").id
    at = board.objects["v0"].position
    board.apply({"near": Via("near", (at[0] + mm(0.75), at[1]), mm(0.5), mm(0.25), other)})
    result = repair_all(board, sheet)
    assert not [i for i in result.left if i.severity is Severity.ERROR]


def test_repairs_are_fitted_to_a_changed_design():
    board, sheet = broken()
    result = repair_all(board, sheet)
    now = board.snapshot()
    out = now.net_by_name("OUT").id
    # The user deleted one via, resized another and drew a wall of copper across everything of one route.
    route = next(t for r in result.done for t in r.board.values() if getattr(t, "net", None) == out)
    wall = replace(route, id="wall", net=now.net_by_name("VCC").id)
    own = replace(now.objects["v1"], diameter=mm(1), drill=mm(0.5))
    now.apply({"v0": None, "v1": own, "wall": wall})
    fitted, lost = refit(result, board, sheet, now, sheet)
    texts = [r.text for r in fitted.done]
    assert "Make 10 vias as large as the rules ask" in texts and lost
    copy = now.snapshot()
    for step in fitted.done:
        copy.apply(step.board)
    assert copy.objects["v1"] == own and "v0" not in copy.objects and copy.objects["wall"] == wall
    assert any(t.net == now.net_by_name("TIMING").id for t in copy.traces)
    assert route.id not in copy.objects


def test_nothing_changes_for_an_unchanged_design():
    board, sheet = broken()
    result = repair_all(board, sheet)
    fitted, lost = refit(result, board, sheet, board, sheet)
    assert [r.text for r in fitted.done] == [r.text for r in result.done] and not lost


def test_missing_connections_are_counted_per_net():
    board, _sheet = broken()
    from circuitforge.core.drc import run_drc

    start = [i for i in run_drc(board).issues if i.code == "unrouted"]
    assert still_open(start, start) == {i.key for i in start}
    net = start[0].key.split("|")[1]
    assert len(still_open(start, start, {net: 1})) == len(start) - 1
