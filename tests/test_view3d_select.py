"""Selecting parts in the 3D view and aligning their models, with mouse and buttons."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QVector3D
from PySide6.QtTest import QTest
from test_ui import Driver, app, ui  # noqa: F401
from test_view3d import STEP, footprint_of, open_window, pick

from circuitforge.core import ops
from circuitforge.core.model import Layer
from circuitforge.core.shape_search import find_shapes
from circuitforge.ui.view3d import along, first_triangle

LEFT = Qt.MouseButton.LeftButton


def spot(window, comp, z=None) -> QPointF:
    """Where the top of a part is in the picture."""
    view = window.view
    box = view.scene.shapes[comp.footprint.name].extent()
    middle = QVector3D((box[0] + box[3]) / 2, (box[1] + box[4]) / 2, box[5] if z is None else z)
    at = (view.projection() * view.view_matrix()).map(view.part_matrix(comp).map(middle))
    return QPointF((at.x() + 1) / 2 * view.width(), (1 - at.y()) / 2 * view.height())


def click(window, at: QPointF) -> None:
    QTest.mouseClick(window.view, LEFT, Qt.KeyboardModifier.NoModifier, at.toPoint())


def twins(ui: Driver):  # noqa: F811
    """Parts that share a footprint."""
    parts = ui.board.components
    return next(found for c in parts if len(found := [o for o in parts if o.footprint.name == c.footprint.name]) > 1)


def test_rays():
    box = (0, 0, 0, 1, 1, 1)
    assert along((0.5, 0.5, 5), (0, 0, -1), box) == 4 and along((2, 0.5, 5), (0, 0, -1), box) == float("inf")
    assert along((0.5, 0.5, 0.5), (0, 0, 1), box) == 0
    from circuitforge.core.meshes import Mesh

    mesh = Mesh()
    mesh.add((0, 0, 1), (1, 0, 1), (0, 1, 1), (1, 1, 1))
    assert first_triangle((0.2, 0.2, 5), (0, 0, -1), mesh) == 4
    assert first_triangle((0.8, 0.8, 5), (0, 0, -1), mesh) == first_triangle((0.2, 0.2, 0), (0, 0, -1), mesh)


@pytest.mark.parametrize("side", ["angle", "top", "front"])
def test_every_part_is_found_where_it_is_drawn(ui, side):  # noqa: F811
    window = open_window(ui)
    window.view.look(side)
    found = [window.view.part_at(spot(window, c)) for c in ui.board.components if c.footprint.name in window.shapes]
    parts = [c for c in ui.board.components if c.footprint.name in window.shapes]
    right = sum(a is not None and a.id == b.id for a, b in zip(found, parts, strict=True))
    assert right == len(parts) if side == "top" else right > len(parts) / 2  # a tall part can hide another
    if side == "top":
        window.view.look("bottom")
        assert all(
            window.view.part_at(spot(window, c)) is None for c in parts if all(not p.drill for p in c.footprint.pads)
        )


def test_a_click_selects_the_row_and_the_row_selects_the_parts(ui):  # noqa: F811
    window = open_window(ui)
    window.view.look("top")
    assert window.current() is None and not window.view.marked and window.preview.isHidden()
    one, other = twins(ui)[:2]
    click(window, spot(window, one))
    assert window.current() == one.footprint.name and window.shown_part() is not None
    assert window.shown_part().id == one.id and window.view.marked[one.id] > window.view.marked[other.id] > 0
    assert not window.preview.isHidden() and window.preview.view.scene.parts[0][0].footprint == one.footprint
    assert one.ref in window.preview.title.toolTip()
    window.refresh()
    assert window.shown_part().id == one.id  # the board can change meanwhile
    item = window.table.item(window.table.currentRow(), 0)
    QTest.mouseClick(
        window.table.viewport(), LEFT, Qt.KeyboardModifier.NoModifier, window.table.visualItemRect(item).center()
    )
    assert window.view.marked[one.id] == window.view.marked[other.id]
    big = ui.part("U1")
    pick(window, big.footprint.name)
    assert big.id in window.view.marked and one.id not in window.view.marked


def test_the_selection_is_cleared(ui):  # noqa: F811
    window = open_window(ui)
    window.view.look("top")
    name = footprint_of(ui, "U1")
    ui.w.activateWindow()  # the Esc key only reaches the active window
    assert QTest.qWaitForWindowActive(ui.w)

    def empty() -> bool:
        return window.current() is None and not window.view.marked and window.preview.isHidden()

    assert not window.clear.isEnabled()
    for way in (
        window.clear.click,
        ui.w.actions_["cancel"].trigger,
        lambda: QTest.keyClick(window.table, Qt.Key.Key_Escape),
        lambda: click(window, QPointF(3, 3)),
    ):
        pick(window, name)
        assert not empty()
        way()
        assert empty()
    window.refresh()
    assert empty() and not window.form_box.isEnabled()
    pick(window, name)
    parts = [c.id for c in ui.board.components if c.footprint.name == name]
    ui.state.run("Delete", lambda: ops.delete(ui.board, parts))
    window.refresh()
    assert empty()


def test_turning_the_view_selects_nothing(ui):  # noqa: F811
    window = open_window(ui)
    view = window.view
    pick(window, footprint_of(ui, "U1"))
    yaw = view.yaw
    start = QPoint(5, 5)
    QTest.mousePress(view, LEFT, Qt.KeyboardModifier.NoModifier, start)
    QTest.mouseMove(view, start + QPoint(40, 0))
    view.mouseMoveEvent(_move(start + QPoint(80, 0)))
    QTest.mouseRelease(view, LEFT, Qt.KeyboardModifier.NoModifier, start + QPoint(80, 0))
    assert view.yaw != yaw and window.current() and window.preview.view.yaw == view.yaw
    window.preview.view.look("top")
    assert view.pitch == 90


def _move(at: QPoint):
    from PySide6.QtCore import QEvent
    from PySide6.QtGui import QMouseEvent

    return QMouseEvent(QEvent.Type.MouseMove, QPointF(at), QPointF(at), LEFT, LEFT, Qt.KeyboardModifier.NoModifier)


def test_arrows_move_the_model_as_it_is_seen(ui):  # noqa: F811
    window = open_window(ui)
    view = window.view
    part = ui.part("U1")
    name = part.footprint.name
    pick(window, name)
    assert not window.form_box.isEnabled()
    window.use_file(STEP)
    assert window.form_box.isEnabled()
    window.step.show_value(1.0)
    for rotation in (0, 90, 180):
        ui.state.run("x", lambda r=rotation: {part.id: replace(ui.board.objects[part.id], rotation=r)})
        window.refresh()
        for yaw in (-25.0, 155.0):
            view.yaw, view.pitch = yaw, 50.0
            for key, sign, axis in (("right", 1, "x"), ("left", -1, "x"), ("away", -1, "y"), ("near", 1, "y")):
                comp = window.shown_part()
                before = spot(window, comp)
                window.nudges[key].click()
                after = spot(window, comp)
                assert (getattr(after, axis)() - getattr(before, axis)()) * sign > 0, (rotation, yaw, key)
    height = ui.board.output.model(name).offset[2]
    window.nudges["higher"].click()
    assert ui.board.output.model(name).offset[2] == height + 1


def test_turning_tipping_and_resting(ui):  # noqa: F811
    window = open_window(ui)
    name = footprint_of(ui, "U1")
    pick(window, name)
    window.use_file(STEP)  # 2 x 3 x 5
    window.nudges["turn_left"].click()
    x0, y0, z0, x1, y1, z1 = ui.board.output.model(name).extent
    assert (x1 - x0, y1 - y0) == pytest.approx((3, 2), abs=0.01)
    window.nudges["tip"].click()
    x0, y0, z0, x1, y1, z1 = ui.board.output.model(name).extent
    assert (y1 - y0, z1 - z0) == pytest.approx((5, 2), abs=0.01) and z0 == pytest.approx(0, abs=0.01)
    window._edit("offset2", "4")
    window.rest.click()
    assert ui.board.output.model(name).extent[2] == pytest.approx(0, abs=0.01)


def test_align_and_undo(ui):  # noqa: F811
    window = open_window(ui)
    part = ui.part("U1")
    name = part.footprint.name
    pick(window, name)
    assert not window.back.isEnabled()
    right = find_shapes("DIP-8_W7.62", part.footprint)[0].ref
    window.use_library_shape(name, right)
    for _ in range(5):
        window.nudge("right")
    assert ui.board.output.model(name) != right
    window.back.click()  # quick steps are one
    assert ui.board.output.model(name) == right and window.memory.find(part.footprint) == right
    window.nudge("higher")
    window.auto.click()
    assert ui.board.output.model(name) == right
    while window.back.isEnabled():
        window.back.click()
    assert ui.board.output.model(name) is None and window.memory.find(part.footprint) is None


def test_the_same_parts_are_selected_everywhere(ui):  # noqa: F811
    window = open_window(ui)
    window.view.look("top")
    part = ui.part("U1")
    click(window, spot(window, part))
    assert ui.state.selection == {part.id} and ui.state.sheet.selection == {part.symbol}
    window.clear.click()
    assert not ui.state.selection and not ui.state.sheet.selection
    # From the PCB, one of several parts, and then parts with different footprints.
    one, other = twins(ui)[:2]
    ui.state.select([one.id])
    assert window.current() == one.footprint.name and window.shown_part().id == one.id
    ui.state.select([one.id, part.id])
    assert window.current() is None and window.view.marked.keys() == {one.id, part.id}
    assert window.clear.isEnabled() and window.preview.isHidden()
    # From the schematic.
    ui.w.show_workspace("schematic")
    ui.state.sheet.select([other.symbol])
    ui.w.show_3d()
    assert window.shown_part().id == other.id


def test_zoom_to_the_selected_part(ui):  # noqa: F811
    window = open_window(ui)
    view = window.view
    part = ui.part("R1")
    far, target = view.distance, QVector3D(view.target)
    ui.state.select([part.id])
    assert view.distance == far and not view.focused
    window.focus.click()
    assert view.distance < far / 2 and view.focused == {part.id}
    assert (view.target.x(), view.target.y()) == pytest.approx((part.position[0] / 1e6, part.position[1] / 1e6), abs=1)
    window.buttons["top"].click()
    assert view.distance < far / 2  # still close
    window.clear.click()
    assert view.distance == far and view.target == target and not view.focused
    pick(window, footprint_of(ui, "U1"))
    window.focus.click()
    assert view.distance == far
    low = replace(part, side=Layer.BOTTOM)
    ui.state.run("Flip", {part.id: low})
    window.refresh()
    view.look("angle")
    ui.state.select([part.id])
    window.focus.click()
    assert view.pitch < 0  # seen from below


def test_parts_that_touch_or_are_too_tall_are_shown(ui):  # noqa: F811
    window = open_window(ui)
    assert window.room.isHidden() and "No parts touch" in window.room_text.text() and not window.view.warned
    one, chip = ui.part("R1"), ui.part("U1")
    ui.state.run("Move", {one.id: replace(one, position=chip.position)})
    window.refresh()
    assert not window.room.isHidden() and {one.id, chip.id} <= window.view.warned
    row = next(i for i, s in enumerate(window.trouble_spots) if set(s.objects) == {one.id, chip.id})
    assert "R1" in window.room.item(row).text() and "U1" in window.room.item(row).text()
    window.room.itemClicked.emit(window.room.item(row))
    assert ui.state.selection == {one.id, chip.id} and window.clear.isEnabled()
    ui.state.run("Move", {one.id: one})
    window._set_limit("max_height_top", 2_000_000)
    window.refresh()
    assert any("too tall" in s.text and chip.id in s.objects for s in window.trouble_spots)
