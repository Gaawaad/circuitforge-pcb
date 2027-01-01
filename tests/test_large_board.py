"""What keeps large boards quick must not change any result."""

from __future__ import annotations

import random
import threading
import time
from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QWheelEvent
from PySide6.QtWidgets import QApplication
from test_ui import Driver, app  # noqa: F401  (a fixture)

from circuitforge.core import ops, pacing
from circuitforge.core.connectivity import analyse
from circuitforge.core.drc import reach_for, run_drc
from circuitforge.core.example import build_example
from circuitforge.core.geometry import BoxIndex, bbox_overlap, point_in_polygon
from circuitforge.core.model import Component, Trace
from circuitforge.core.units import mm
from circuitforge.core.zones import Piece
from circuitforge.ui import state as state_module
from circuitforge.ui.render import Renderer
from circuitforge.ui.scene import Scene


@pytest.fixture
def ui(app, tmp_path):  # noqa: F811
    driver = Driver(tmp_path)
    driver.state.open_project(build_example(), None, "Example")
    driver.w.show_workspace("pcb")
    driver.settle()
    yield driver
    driver.state.mark_saved()
    driver.w.close()


def wait_for(done, seconds=20.0):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "took too long"
        QApplication.processEvents()
        time.sleep(0.002)


def zone_project():
    project = build_example()
    net = next(n for n in project.board.nets if n.name == "GND")
    outline = project.board.outline
    for layer in ("top", "bottom"):
        project.board.apply(ops.add_zone(outline.points, type(project.board.components[0].side)(layer), net.id)[1])
    return project


# -- finding things ------------------------------------------------------------


def test_box_index_finds_what_a_full_search_finds():
    rnd = random.Random(4)

    def box(size):
        x, y = rnd.randrange(-50, 50), rnd.randrange(-50, 50)
        return (x, y, x + rnd.randrange(size), y + rnd.randrange(size))

    boxes = [box(rnd.choice((1, 6, 90))) for _ in range(300)]
    index = BoxIndex(boxes, 5)
    for _ in range(200):
        area = box(rnd.choice((1, 10, 200)))
        assert index.near(area) == [k for k, b in enumerate(boxes) if bbox_overlap(area, b)]
    assert BoxIndex([]).near((0, 0, 1, 1)) == []


def test_points_in_copper_with_holes():
    um = 1000
    outer = [(0, 0), (5000 * um, 0), (5000 * um, 3000 * um), (2500 * um, 1000 * um), (0, 3000 * um)]
    holes = [
        [(x, 200 * um), (x + 300 * um, 200 * um), (x + 150 * um, 700 * um)] for x in range(um, 4000 * um, 500 * um)
    ]
    piece = Piece(outer, holes)
    rnd = random.Random(1)
    points = [(rnd.randrange(-100, 5100) * um, rnd.randrange(-100, 3100) * um) for _ in range(2000)]
    # Corners, and points on level and slanted sides.
    points += [*outer, *holes[0], (2000 * um, 0), (1250 * um, 2000 * um), (5000 * um, 1000 * um)]
    for p in points:
        wanted = point_in_polygon(p, outer) and not any(point_in_polygon(p, h) for h in holes)
        assert piece.contains(p) == wanted, p


def test_the_scene_follows_edits(ui):
    scene, board = ui.canvas.scene, ui.board
    everywhere = (-mm(500), -mm(500), mm(500), mm(500))
    scene.follow(board)
    comp = ui.part("R1")
    ui.state.run("Move", {comp.id: replace(comp, position=(comp.position[0] + mm(20), comp.position[1]))})
    ui.state.run("Delete", ops.delete(board, [board.traces[0].id]))
    ui.state.undo()
    ui.state.run("Delete", ops.delete(board, [board.traces[1].id]))
    scene.follow(board)
    fresh = Scene()
    fresh.follow(board)
    assert scene.near(everywhere) == fresh.near(everywhere)
    x, y = board.objects[comp.id].position
    there = (x, y, x, y)
    assert scene.near(there) == fresh.near(there)
    assert board.objects[comp.id] in scene.near(there)
    x, y = comp.position
    assert board.objects[comp.id] not in scene.near((x, y, x, y))


# -- the picture ---------------------------------------------------------------


def picture(canvas) -> QImage:
    return canvas.grab().toImage().convertToFormat(QImage.Format.Format_RGB32)


def unlike(a: QImage, b: QImage) -> int:
    """Number of pixels that differ visibly."""
    assert a.size() == b.size()
    x, y = bytes(a.constBits()), bytes(b.constBits())
    if x == y:
        return 0
    return sum(any(abs(x[i + k] - y[i + k]) > 24 for k in range(3)) for i in range(0, len(x), 4))


@pytest.mark.parametrize("zoom", [1, 4])
def test_moving_the_view_gives_the_same_picture(ui, zoom, monkeypatch):
    # Qt starts dashes elsewhere when a part of the line is out of sight, and may round the
    # place of a text to the next pixel. Neither can be seen as a seam; everything else is exact.
    cosmetic = Renderer._cosmetic
    monkeypatch.setattr(Renderer, "_cosmetic", staticmethod(lambda color, width, _style=None: cosmetic(color, width)))
    monkeypatch.setattr(Renderer, "_draw_pad_labels", lambda *_: None)
    monkeypatch.setitem(ui.state.visible, "text", False)
    ui.state.open_project(zone_project(), None, "Example")
    ui.settle()
    canvas = ui.canvas
    canvas.zoom_fit()
    canvas.zoom(zoom)
    picture(canvas)
    painted = []
    whole = canvas._paint_area

    def paint(p, area, hidden, background=True):
        if background:  # the overview has none, and a slow machine paints one meanwhile
            painted.append(area)
        whole(p, area, hidden, background)

    canvas._paint_area = paint
    for dx, dy in ((37, 0), (0, -23), (-60, 41), (11, 90)):
        canvas.pan(dx, dy)
        moved = picture(canvas)
    assert painted and all(a.width() * a.height() < canvas.width() * canvas.height() / 2 for a in painted)
    canvas.restyle()
    assert unlike(moved, picture(canvas)) == 0


def test_the_wheel_ends_with_the_exact_picture(ui):
    canvas = ui.canvas
    picture(canvas)
    canvas._cost, canvas._painted = 10.0, time.perf_counter()  # as if painting took very long
    before = canvas._static.cacheKey()
    middle = QPointF(canvas.width() / 2, canvas.height() / 2)
    canvas.wheelEvent(
        QWheelEvent(
            middle, middle, QPoint(), QPoint(0, 240), Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False,
        )
    )  # fmt: skip
    picture(canvas)
    assert canvas._static.cacheKey() == before  # stretched for now
    wait_for(lambda: canvas._shown.key() == canvas.view.key())
    sharp = picture(canvas)
    canvas.restyle()
    assert unlike(sharp, picture(canvas)) == 0


@pytest.mark.parametrize("size", [(829, 507), (958, 475), (640, 600)])
def test_zooming_out_fast_leaves_nothing_empty(ui, size):
    canvas = ui.canvas
    canvas.setFixedSize(*size)
    QApplication.processEvents()
    canvas.zoom_fit()
    canvas.zoom(8)
    picture(canvas)
    exact = canvas._static.cacheKey()
    width, height = canvas.width(), canvas.height()
    middle = QPointF(width / 2, height / 2)
    empty = QColor(canvas.renderer.palette.theme.canvas).name()
    checked = 0
    for _ in range(12):
        canvas._cost, canvas._painted = 10.0, time.perf_counter()  # as if painting took very long
        canvas.wheelEvent(
            QWheelEvent(
                middle, middle, QPoint(), QPoint(0, -120), Qt.MouseButton.NoButton,
                Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False,
            )
        )  # fmt: skip
        quick = picture(canvas)
        assert canvas._static.cacheKey() == exact, "this must be the stretched picture"
        exact_picture = QImage(width, height, QImage.Format.Format_RGB32)
        p = QPainter(exact_picture)
        canvas._paint_area(p, canvas.rect(), {})
        p.end()
        ratio = quick.width() / width
        edge = [(x, y) for x in range(5, width - 5, 20) for y in (5, height - 6)]
        edge += [(x, y) for y in range(5, height - 5, 20) for x in (5, width - 6)]
        for x, y in edge:
            if not point_in_polygon(canvas.view.to_board(QPointF(x, y)), ui.board.outline.points):
                continue
            # Drilled holes have the colour of the empty area, so they do not count.
            around = [(x + dx, y + dy) for dx in (-4, 0, 4) for dy in (-4, 0, 4)]
            if all(exact_picture.pixelColor(*at).name() != empty for at in around):
                assert quick.pixelColor(round(x * ratio), round(y * ratio)).name() != empty
                checked += 1
    assert checked >= 100


def test_dragging_a_part_takes_its_connections_along(ui):
    comp = ui.part("R1")
    centers = {p.center for p in ui.board.pads(comp)}
    attached = [t for t in ui.board.traces if t.start in centers or t.end in centers]
    changes = ops.move(ui.board, [comp.id], mm(1), 0)
    assert attached and changes.keys() == {comp.id, *(t.id for t in attached)}
    for old in attached:
        new = changes[old.id]
        assert isinstance(new, Trace)
        for before, after in ((old.start, new.start), (old.end, new.end)):
            assert after == ((before[0] + mm(1), before[1]) if before in centers else before)


# -- the analysis in the background --------------------------------------------


@pytest.fixture
def slow(monkeypatch):
    """Treat every board as a large one."""
    monkeypatch.setattr(state_module, "SLOW_MS", -1)
    monkeypatch.setattr(state_module, "MANY_OBJECTS", 0)


def test_a_large_board_is_checked_in_the_background(ui, slow):
    state, project = ui.state, zone_project()
    state.open_project(project, None, "Large")
    assert state.analysing and not state.drc_current and not state.conn.rats
    wait_for(lambda: state.drc_current)
    assert not state.analysing
    conn = analyse(state.board, reach_for(state.board))
    assert state.conn.rats == conn.rats and state.issues == run_drc(state.board, conn).issues
    assert state.fills.keys() == {z.id for z in state.board.zones}

    comp = ui.part("R1")
    state.run("Move", {comp.id: replace(comp, position=(comp.position[0] + mm(30), comp.position[1]))})
    assert not state.drc_current
    wait_for(lambda: state.drc_current)
    assert state.issues == run_drc(state.board).issues and state.issues


def test_an_edit_during_the_check_is_checked_as_well(ui, slow):
    state = ui.state
    state.open_project(zone_project(), None, "Large")
    assert state.analysing
    comp = ui.part("R1")
    state.run("Move", {comp.id: replace(comp, position=(comp.position[0] + mm(30), comp.position[1]))})
    wait_for(lambda: state.drc_current)
    assert state.issues == run_drc(state.board).issues and state.issues


def test_waiting_for_a_check_replaces_the_one_in_the_background(ui, slow):
    state = ui.state
    state.open_project(zone_project(), None, "Large")
    job = state._job
    state.check_now()
    assert state.drc_current and not state.analysing
    job.thread.join(10)
    assert not job.thread.is_alive() and job.error is None


def test_a_copy_of_the_board_stays_as_it_was(ui):
    copy, comp = ui.board.snapshot(), ui.part("R1")
    ui.state.run("Delete", ops.delete(ui.board, [comp.id]))
    assert isinstance(copy.objects[comp.id], Component) and comp.id not in ui.board.objects


def test_a_late_cancel_does_not_stop_a_later_calculation():
    """The system may give the number of a thread that ended to a new one."""
    end, reached = threading.Event(), threading.Event()

    def first():
        pacing.finished()
        reached.set()
        end.wait(10)

    old = threading.Thread(target=first)
    old.start()
    assert reached.wait(10)
    pacing.cancel(old)  # its work is done, but the thread is still there
    end.set()
    old.join(10)

    done = []

    def later():
        pacing.breathe()
        done.append(threading.get_ident())

    for count in range(1, 201):  # until the number is in use again, mostly at once
        new = threading.Thread(target=later)
        new.start()
        new.join(10)
        assert len(done) == count
        if new.ident == old.ident:
            break


def test_calculations_step_aside():
    steps, stop = [], threading.Event()

    def work():
        try:
            while not stop.is_set():
                pacing.breathe()
                steps.append(1)
                time.sleep(0.001)
        except pacing.Cancelled:
            steps.append("cancelled")
        finally:
            pacing.finished()

    thread = threading.Thread(target=work, daemon=True)
    thread.start()
    try:
        wait_for(lambda: len(steps) > 3)
        pacing.hold()
        pacing.breathe()  # never stops the thread that holds
        count = len(steps)
        wait_for(lambda: len(steps) > count + 2)  # but nobody waits for ever
        pacing.release()
        pacing.cancel(thread)
        thread.join(5)
        assert not thread.is_alive() and steps[-1] == "cancelled"
    finally:
        stop.set()
        pacing.release()
