"""The 3D window. What needs a graphics driver is skipped where there is none."""

from __future__ import annotations

import shutil
from dataclasses import replace
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from test_ui import Driver, app, ui  # noqa: F401

from circuitforge.core import ops
from circuitforge.core.example import build_example
from circuitforge.core.meshes import Mesh
from circuitforge.core.model import Layer
from circuitforge.core.output_settings import ModelRef
from circuitforge.core.project import Project
from circuitforge.core.shapes import ShapeStore, set_model
from circuitforge.ui.board_image import METAL, board_image
from circuitforge.ui.view3d import board_scene, with_normals
from circuitforge.ui.view3d_window import SOFTWARE_SETTING, View3DWindow

STEP = Path(__file__).parent / "data" / "box-2x3x5.step"


def open_window(ui: Driver) -> View3DWindow:  # noqa: F811
    ui.w.open_example()
    ui.settle()
    ui.w.actions_["view3d"].trigger()
    ui.settle()
    window = ui.w._view3d
    assert window is not None
    # without the movements, and in plain colours; test_realistic.py is about those
    window.switches["motion"].setChecked(False)
    window._set_look(realistic=False)
    return window


def pick(window: View3DWindow, footprint: str) -> None:
    names = [window.table.item(r, 0).text() for r in range(window.table.rowCount())]
    window.table.selectRow(names.index(footprint))
    assert window.current() == footprint


def footprint_of(ui: Driver, ref: str) -> str:  # noqa: F811
    return ui.part(ref).footprint.name


def at(image, box, x, y):
    """The colour at a place given in millimetres."""
    u = (x * 1e6 - box[0]) / (box[2] - box[0]) * image.width()
    v = (box[3] - y * 1e6) / (box[3] - box[1]) * image.height()
    return image.pixelColor(int(u), int(v))


def test_board_pictures(app):  # noqa: F811
    board = build_example().board
    scene = board_scene(board)
    top, bottom = scene.faces
    pads = list(board.all_pads())
    smd = next(p for p in pads if not p.drill)
    x, y = smd.center[0] / 1e6, smd.center[1] / 1e6
    assert at(top, scene.box, x, y).name() == METAL["gold"]
    assert at(bottom, scene.box, x, y).name() != METAL
    drilled = next(p for p in pads if p.drill)
    x, y = drilled.center[0] / 1e6, drilled.center[1] / 1e6
    assert at(top, scene.box, x, y).alpha() == 0 == at(bottom, scene.box, x, y).alpha()
    red = board_image(replace_output(board, mask_color="red"), Layer.TOP, scene.box, 10)
    assert at(red, scene.box, scene.box[0] / 1e6 + 1, scene.box[1] / 1e6 + 1).red() > 100


def replace_output(board, **values):
    board.apply({"output": replace(board.output, **values)})
    return board


def test_an_empty_project_has_a_scene(app):  # noqa: F811
    scene = board_scene(Project().board)
    assert scene.faces is None and len(scene.board) == 0


def test_normals_point_away_from_the_triangle():
    mesh = Mesh()
    mesh.quad((0, 0, 0), (1, 0, 0), (1, 1, 0), (0, 1, 0), (1, 1, 1))
    data = with_normals(mesh)
    assert len(data) == 6 * 10 and list(data[6:9]) == [0, 0, 1]


def test_shape_store(tmp_path):
    board = build_example().board
    store = ShapeStore(tmp_path)
    assert all(not s.problem for s in store.shapes(board).values())
    name = board.components[0].footprint.name
    (tmp_path / "models").mkdir()
    file = Path(shutil.copy(STEP, tmp_path / "models"))
    assert store.stored_path(file) == "models/box-2x3x5.step"
    ref = store.measured(ModelRef(store.stored_path(file)))
    x0, y0, z0, x1, y1, z1 = ref.extent
    assert (x1 - x0, y1 - y0, z1 - z0) == pytest.approx((2, 3, 5), abs=1e-4)
    board.apply(set_model(board, name, ref))
    assert store.shapes(board)[name].source == file.name
    file.unlink()
    lost = store.shapes(board)[name]
    assert "Missing" in lost.source and "not found" in lost.problem and len(lost.mesh)
    board.apply(set_model(board, name, None))
    assert store.shapes(board)[name].source == "Typical body"


def test_choosing_moving_and_removing_a_model(ui):  # noqa: F811
    window = open_window(ui)
    assert window.summary.text() == "Every part has a shape"
    name = footprint_of(ui, "U1")
    pick(window, name)
    assert not window.typical.isEnabled() and not window.form_box.isEnabled()
    window.use_file(STEP)
    ref = ui.board.output.model(name)
    assert ref and ref.extent and window.current() == name and window.typical.isEnabled()
    edit = window.fields["offset2"]
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, "2.5")
    QTest.keyClick(edit, Qt.Key.Key_Return)
    moved = ui.board.output.model(name)
    assert moved.offset == (0, 0, 2.5) and moved.extent[2] == pytest.approx(ref.extent[2] + 2.5)
    window._edit("scale", "0")
    window._edit("scale", "nan")
    assert ui.board.output.model(name) == moved
    window.typical.click()
    assert ui.board.output.model(name) is None
    ui.state.undo()
    assert ui.board.output.model(name) == moved


def test_unusable_and_missing_models(ui, tmp_path):  # noqa: F811
    window = open_window(ui)
    name = footprint_of(ui, "U1")
    pick(window, name)
    bad = tmp_path / "bad.step"
    bad.write_text("nothing")
    window.use_file(bad)
    assert ui.board.output.model(name) is None and window.note.text()
    lost = ModelRef(str(tmp_path / "lost.step"), extent=(-1, -1, 0, 1, 1, 4))
    ui.state.run("x", lambda: set_model(ui.board, name, lost))
    window.refresh()
    assert window.summary.text() == "1 part without a shape"
    assert "not found" in window.note.text()
    assert any(unknown for *_, unknown in window.view.scene.parts)


def test_height_limits_reach_the_design_rules(ui):  # noqa: F811
    window = open_window(ui)
    edit = window.limits["max_height_top"]
    edit.setFocus()
    edit.selectAll()
    QTest.keyClicks(edit, "3 mm")
    QTest.keyClick(edit, Qt.Key.Key_Return)
    QTest.qWait(600)
    assert ui.board.output.max_height_top == 3_000_000
    assert any(i.key.startswith("body-height") for i in ui.state.issues)


def test_the_window_follows_the_board(ui):  # noqa: F811
    window = open_window(ui)
    before = len(window.view.scene.parts)
    part = ui.part("U1")
    ui.state.run("Delete", lambda: ops.delete(ui.board, [part.id]))
    QTest.qWait(400)
    assert len(window.view.scene.parts) == before - 1
    window.parts.click()
    assert not window.view.show_parts


def test_camera(ui):  # noqa: F811
    view = open_window(ui).view
    for key, height in (("top", 1), ("bottom", -1)):
        ui.w._view3d.buttons[key].click()
        inverse, _ = view.view_matrix().inverted()
        eye = inverse.map(type(view.target)(0, 0, 0))
        assert eye.z() * height == pytest.approx(view.distance, rel=1e-3)
        assert (eye.x(), eye.y()) == pytest.approx((view.target.x(), view.target.y()), abs=1e-2)
    # Seen from below, the right-hand side of the board is on the left.
    m = view.view_matrix()
    point = type(view.target)
    assert m.map(point(100, 0, 0)).x() < m.map(point(-100, 0, 0)).x()
    assert m.map(point(0, 100, 0)).y() > m.map(point(0, -100, 0)).y()
    distance = view.distance
    QTest.keyClick(view, Qt.Key.Key_Plus)
    assert view.distance < distance
    yaw = view.yaw
    QTest.keyClick(view, Qt.Key.Key_Left)
    assert view.yaw == yaw - 10
    target = point(view.target.x(), view.target.y(), view.target.z())
    view.pan(40, 0)
    assert view.target != target
    QTest.keyClick(view, Qt.Key.Key_Home)
    assert (view.target.x(), view.target.y()) == pytest.approx((target.x(), target.y()), abs=1e-3)


def test_without_a_graphics_driver(ui):  # noqa: F811
    window = open_window(ui)
    window.view.problem = ""
    window.view.fail("test")
    QTest.qWait(20)
    assert window.software.isVisible() and "graphics driver" in window.trouble.text()
    window.software.click()
    assert window.settings.value(SOFTWARE_SETTING, type=bool)


def test_the_picture_shows_the_board_and_parts(ui):  # noqa: F811
    window = open_window(ui)
    for _ in range(40):
        if window.view._ready or window.view.problem:
            break
        QTest.qWait(50)
    if not window.view._ready:
        pytest.skip(f"OpenGL is not available: {window.view.problem}")
    window.view.look("top")
    QApplication.processEvents()
    image = window.view.grabFramebuffer()
    middle = image.pixelColor(image.width() // 2, image.height() // 2)
    corner = image.pixelColor(3, 3)
    assert corner == window.view.background and middle != corner
    # The bare board: the solder mask, away from parts and traces, is green.
    window.view.show_parts = False
    bare = window.view.grabFramebuffer()
    greens = sum((c := bare.pixelColor(x, bare.height() // 2)).green() > c.red() * 2 for x in range(0, bare.width(), 4))
    assert greens > bare.width() / 4 * 0.4
    window.view.show_parts = True
    window.view.show_parts = False
    assert window.view.grabFramebuffer() != image
