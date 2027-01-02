"""The realistic 3D view: materials, shadows, colours, movement, and detailed models without asking."""

from __future__ import annotations

from dataclasses import replace

import pytest
from PySide6.QtCore import QSettings
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from test_large_board import wait_for
from test_ui import Driver, app, ui  # noqa: F401
from test_view3d import open_window as showing

from circuitforge.core import examples, part_models, project, solids
from circuitforge.core.finishes import is_metal
from circuitforge.core.meshes import PLAIN, Mesh, solid_mesh
from circuitforge.core.model import Layer
from circuitforge.core.output_settings import OUTPUT_ID, TYPICAL, ModelRef
from circuitforge.core.shape_search import sure_shape
from circuitforge.core.shapes import change_models
from circuitforge.core.solids import Round
from circuitforge.ui.board_image import board_image
from circuitforge.ui.look3d import LAMP, Look, save_look, saved_look
from circuitforge.ui.shadows import flattened
from circuitforge.ui.view3d import NUMBERS, View3D, board_scene, with_normals


@pytest.fixture
def blinker():
    return examples.open_example("555-led-blinker").board


def part(board, ref):
    return next(c for c in board.components if c.ref == ref)


def test_metal_is_known_by_its_colour():
    for color in (solids.METAL, solids.GOLD, (0.82, 0.82, 0.78), (0.86, 0.73, 0.49)):  # pins of KiCad's models
        assert is_metal(color)
    for color in (solids.BLACK, solids.WHITE, solids.TAN, solids.BLUE, solids.RED, PLAIN, (0.89, 0.89, 0.81)):
        assert not is_metal(color)


def test_round_surfaces_become_smooth_and_edges_stay():
    mesh = solid_mesh([Round(0, 0, 0, 1, 2, solids.METAL)])
    sharp, smooth = with_normals(mesh), with_normals(mesh, smooth=True)
    assert len(sharp) == len(smooth) == len(mesh) * 3 * NUMBERS
    for i in range(0, len(smooth), NUMBERS):
        x, y, _, *_color, nx, ny, nz, metal = smooth[i : i + NUMBERS]
        assert metal == 1
        if abs(nz) < 0.5 and abs(x) + abs(y) > 0.1:  # on the side the direction is that of the radius
            assert (nx * x + ny * y) ** 2 == pytest.approx(1, abs=0.01)
        else:
            assert abs(nz) == pytest.approx(1)  # the lid stays flat
    assert sharp != smooth


def test_shadows_fall_away_from_the_lamp():
    box = (0, 0, 20_000_000, 10_000_000)
    from PySide6.QtGui import QVector3D

    def at(side, x, y, height, leaning=True):
        p = flattened(box, 1.6, side, 200, leaning).map(QVector3D(x, y, side * (0.8 + height)))
        return (p.x() + 1) * 10, (p.y() + 1) * 5, p.z()

    for side in (1, -1):
        x, y, z = at(side, 5, 5, 0)
        assert (x, y, z) == pytest.approx((5, 5, -1), abs=1e-4)
        x, y, _ = at(side, 5, 5, 2)
        assert (x, y) == pytest.approx((5 - 2 * LAMP[0], 5 - 2 * LAMP[1]), abs=1e-4)
        assert at(side, 5, 5, 2, leaning=False)[:2] == pytest.approx((5, 5), abs=1e-4)
        assert at(side, 5, 5, -1)[2] < -1  # what is below the board casts nothing here


def test_bare_metal_and_the_finish_of_the_pads(blinker):
    box = board_scene(blinker).box
    pad = blinker.pads(part(blinker, "U1"))[0]
    metal = board_image(blinker, Layer.TOP, box, 20, metal_only=True)
    assert metal.pixelColor(2, metal.height() // 2) == QColor("black")
    gold = board_image(blinker, Layer.TOP, box, 20)
    blinker.apply({OUTPUT_ID: replace(blinker.output, pad_finish="tin")})
    tin = board_image(blinker, Layer.TOP, box, 20)
    x = round((pad.center[0] - box[0]) / 1e6 * 20) + 12
    y = round((box[3] - pad.center[1]) / 1e6 * 20)
    assert metal.pixelColor(x, y) == QColor("white")
    assert gold.pixelColor(x, y).saturation() > 80 > 20 > tin.pixelColor(x, y).saturation()


def test_finish_is_saved_and_old_files_have_gold(tmp_path):
    p = examples.open_example("555-led-blinker")
    path = tmp_path / "a.cforge"
    project.save(p, path)
    assert "pad_finish" not in path.read_text("utf-8")
    p.board.apply({OUTPUT_ID: replace(p.board.output, pad_finish="tin")})
    project.save(p, path)
    assert project.load(path).board.output.pad_finish == "tin"


def test_look_is_remembered(tmp_path):
    settings = QSettings(str(tmp_path / "s.ini"), QSettings.Format.IniFormat)
    assert saved_look(settings, True) == Look(True) and saved_look(settings, False) == Look(False)
    look = Look(True, materials=False, smooth=False, background="sky")
    save_look(settings, look)
    settings.sync()
    assert saved_look(QSettings(settings.fileName(), QSettings.Format.IniFormat), False) == look
    settings.setValue("view3d/look/background", "gone")
    assert saved_look(settings, False).background == "theme"


def test_sure_shapes_are_of_the_same_kind(blinker):
    boards = [blinker, examples.open_example("arduino-board").board]
    found = {c.footprint.name: sure_shape(c.footprint) for b in boards for c in b.components}
    assert "DIP-8_W7.62mm" in found["DIP-8_W7.62"].path and "C_0805" in found["C_0805"].path
    assert found["MountingHole_M3"] is None


def test_a_chosen_typical_body_is_kept(blinker):
    parts = [part(blinker, "U1")]
    name, ref = parts[0].footprint.name, ModelRef("a.step")
    blinker.apply(change_models(blinker, parts, lambda *_: ref))
    assert blinker.output.decided(name)
    blinker.apply(change_models(blinker, parts, lambda *_: None, say_typical=True))
    assert dict(blinker.output.models)[name] == TYPICAL and blinker.output.decided(name)
    assert blinker.output.model(name) is None and part(blinker, "U1").shape_ref(blinker.output) is None


def test_turning_takes_the_short_way(app):  # noqa: F811
    view = View3D()
    view.look("bottom")
    assert (view.yaw, view.pitch) == (180, -90)  # at once, when nothing is to be seen
    view.animated = view._ready = True
    view.show()
    turns = []
    view.turned.connect(lambda: turns.append(view.pitch))
    view.look("top")
    assert view.pitch == -90
    view._motion.setCurrentTime(190)
    assert -90 < view.pitch < 90
    view.halt()  # a hand takes over
    stopped = view.pitch
    QTest.qWait(30)
    assert view.pitch == stopped
    view.look("front")
    view.look("top")
    view.arrive()
    assert (view.yaw % 360, view.pitch) == (0, 90) and turns
    view._ready = False
    view.close()


def test_appearance_is_changed_in_the_panel(ui):  # noqa: F811
    window = showing(ui)
    assert window.look_box.isHidden()
    window.more.click()
    assert window.look_box.isVisible() and not window.axes.isHidden()
    window.switches["axes"].click()
    assert window.axes.isHidden()
    window.switches["motion"].click()
    assert window.view.animated
    window._set_look(realistic=True, background="white")
    window.switches["shadows"].click()
    look = window.view.appearance
    assert look.realistic and not look.casts and look.background == "white"
    assert saved_look(window.settings, False) == look and window.view.scene.metal
    window.finish.picked.emit("tin")
    window.mask.picked.emit("blue")
    assert (ui.board.output.pad_finish, ui.board.output.mask_color) == ("tin", "blue")
    window._show_model()
    window.back.click()
    assert ui.board.output.mask_color == "green" and ui.board.output.pad_finish == "tin"
    window._set_look(realistic=False)
    assert not window.switches["shadows"].isEnabled()


def test_detailed_models_need_consent_and_come_once(ui, tmp_path, monkeypatch):  # noqa: F811
    part_models.set_model_folder(tmp_path / "models")
    asked = []
    monkeypatch.setattr(part_models, "fetch", lambda url, _size: asked.append(url) or b"")
    window = showing(ui)
    assert not ui.board.output.models and not asked
    wanted = []
    window.modelsWanted.disconnect()
    window.modelsWanted.connect(wanted.extend)
    window.switches["detail"].click()  # says where the models come from
    wait_for(lambda: ui.board.output.models)
    window.refresh()
    models = dict(ui.board.output.models)
    assert models and set(wanted) == {m.path for m in models.values()}
    assert all(s.source == "Typical body" for n, s in window.shapes.items() if n in models and s.wanted)
    window.refresh()
    assert len(wanted) == len(set(wanted))
    window.back.click()
    window.refresh()
    assert not ui.board.output.models  # taken back is taken back


def test_shadow_and_look_are_painted(ui):  # noqa: F811
    window = showing(ui)
    if not window.view.works():
        pytest.skip("no OpenGL here")
    view = window.view
    window._set_look(realistic=False, background="white")
    fast = view.picture()
    window._set_look(realistic=True, shadows=False)
    bright = view.picture()
    assert view._rich and fast != bright
    window._set_look(shadows=True)
    assert view.picture() != bright and view._shadows[0].texture
    key = view._shadows[0].key
    view.look("top")
    view.arrive()
    view.picture()
    assert view._shadows[0].key is not None and view._shadows[0].key == key  # painted once
    view.show_parts = False
    view.picture()
    assert view._shadows[0].key != key
    assert view.picture().pixelColor(3, 3) == QColor("white")


def test_empty_mesh_has_no_corners():
    assert len(with_normals(Mesh(), smooth=True)) == 0
