"""Detailed models are converted beside the window, and a model that arrives does not hold it up."""

from __future__ import annotations

import shutil
import subprocess
import sys

import pytest
from test_ui import Driver, app, ui  # noqa: F401
from test_view3d import STEP, footprint_of, open_window

from circuitforge.core import part_models, prepared
from circuitforge.core.example import build_example
from circuitforge.core.meshes import MeshError
from circuitforge.core.output_settings import ModelRef
from circuitforge.core.shapes import ShapeStore, set_model
from circuitforge.ui import view3d_window
from circuitforge.ui.chat_character import BLINK, BLINK_EVERY, MOVING, Mood

PATH = "kicad:Box.3dshapes/Box.step"


@pytest.fixture
def file(tmp_path):
    before = part_models.model_folder()
    part_models.set_model_folder(tmp_path / "models")
    target = part_models.locate(PATH)
    target.parent.mkdir(parents=True)
    shutil.copy(STEP, target)
    yield target
    part_models._folder = before


def test_triangles_are_kept_until_the_file_changes(file):
    assert not prepared.is_prepared(file) and prepared.read_prepared(file) is None
    mesh = prepared.prepare(file)
    assert prepared.is_prepared(file) and prepared.read_prepared(file).data == mesh.data and len(mesh) == 12
    kept = file.with_name("Box.step.mesh")
    kept.write_bytes(kept.read_bytes()[:-5])
    assert prepared.read_prepared(file) is None  # cut off
    prepared.prepare(file)
    file.write_bytes(file.read_bytes() + b"\n")
    assert not prepared.is_prepared(file) and prepared.read_prepared(file) is None


def test_large_files_are_converted_by_a_second_program(file, monkeypatch):
    monkeypatch.setattr(prepared, "APART", 0)
    monkeypatch.setattr(prepared, "convert", lambda _path: pytest.fail("converted here"))
    assert len(prepared.prepare(file)) == 12


def test_without_a_second_program_it_is_converted_here(file, monkeypatch):
    monkeypatch.setattr(prepared, "APART", 0)
    monkeypatch.setattr(prepared, "_command", lambda _path: ["/no/such/program"])
    assert len(prepared.prepare(file)) == 12


def test_damaged_models_say_so(file, monkeypatch):
    monkeypatch.setattr(prepared, "APART", 0)
    file.write_bytes(b"nothing")
    with pytest.raises(MeshError):
        prepared.prepare(file)


def test_the_second_program_opens_no_window(file):
    assert prepared.run(["circuitforge"]) is None and prepared.run(["circuitforge", "board.cforge"]) is None
    code = (
        f"import sys; from circuitforge.core import prepared; r = prepared.run(['x', '{prepared.OPTION}', sys.argv[1]])"
    )
    code += "; raise SystemExit(r or any(m.startswith('PySide6') for m in sys.modules))"
    assert subprocess.run([sys.executable, "-c", code, str(file)], timeout=60).returncode == 0


def test_a_patient_store_waits_for_the_triangles(file):
    board = build_example().board
    name = next(c.footprint.name for c in board.components if c.ref == "U1")
    board.apply(set_model(board, name, ModelRef(PATH, extent=(-4.0, -5.0, 0.0, 4.0, 5.0, 4.0))))
    store = ShapeStore(patient=True)
    assert store.shapes(board)[name].wanted == PATH
    mesh = prepared.prepare(file)
    store.remember(PATH, mesh)
    shape = store.shapes(board)[name]
    assert not shape.wanted and shape.source == "Library model"
    assert not ShapeStore(patient=True).shapes(board)[name].wanted  # the next time it is there at once


def test_an_arriving_model_does_not_paint_the_board_again(ui, file, monkeypatch):  # noqa: F811
    window = open_window(ui)
    painted = []
    real = view3d_window.board_scene
    monkeypatch.setattr(view3d_window, "board_scene", lambda *a: painted.append(1) or real(*a))
    window.refresh()
    assert not painted
    name = footprint_of(ui, "U1")
    wanted = []
    window.modelsWanted.disconnect()
    window.modelsWanted.connect(wanted.extend)
    ref = ModelRef(PATH, extent=(-4.0, -5.0, 0.0, 4.0, 5.0, 4.0))
    assert ui.state.run("Change 3D model", set_model(ui.board, name, ref))
    window.refresh()
    assert wanted == [PATH] and window.get.isHidden()  # it is on this computer, so nothing is fetched
    window.model_arrived(PATH, prepared.prepare(file), "")
    window.refresh()
    assert window.shapes[name].source == "Library model" and not painted
    window._set_output("Change board colour", mask_color="red")
    window.refresh()
    assert painted == [1]


def test_the_face_rests_between_blinks(ui, monkeypatch):  # noqa: F811
    face = ui.w.chat.opener
    now = [10 * BLINK_EVERY + 1]
    monkeypatch.setattr("circuitforge.ui.chat_character.time.monotonic", lambda: now[0])
    assert face._pause() == pytest.approx((BLINK_EVERY - 1) * 1000, abs=10)
    now[0] = 10 * BLINK_EVERY + 0.01
    assert face._pause() == pytest.approx((BLINK - 0.01) * 1000, abs=10)
    monkeypatch.setattr(face, "mood", Mood.WORKING)
    assert face._pause() == MOVING
