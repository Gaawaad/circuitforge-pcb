"""Shapes of packages under other names, the search for them, and the memory of what was chosen."""

from __future__ import annotations

from dataclasses import replace

import pytest

from circuitforge.core import examples, kicad_export, kicad_import
from circuitforge.core.library import builtin_library
from circuitforge.core.mechanics import without_shape
from circuitforge.core.meshes import Mesh, placed
from circuitforge.core.model import FootprintDef
from circuitforge.core.output_settings import ModelRef
from circuitforge.core.shape_memory import FILE_NAME, ShapeMemory
from circuitforge.core.shape_search import find_shapes, first_search, fit, moved, pads_of
from circuitforge.core.shapes import ShapeStore
from circuitforge.core.solids import extent_of, plain_name, solids_for

LIB = builtin_library()


def turned(fp: FootprintDef, name: str, dx: int = 0, dy: int = 0) -> FootprintDef:
    """The footprint a quarter turn to the left and moved, as another program may draw it."""
    pads = tuple(replace(p, x=dx - p.y, y=dy + p.x, rotation=(p.rotation + 90) % 360) for p in fp.pads)
    x0, y0, x1, y1 = fp.courtyard
    return replace(fp, name=name, pads=pads, courtyard=(dx - y1, dy + x0, dx - y0, dy + x1))


@pytest.mark.parametrize("name", sorted(LIB))
def test_a_package_keeps_its_body_under_the_name_of_an_import(name):
    for more in (" (KiCad)", " (KiCad) (2)", " (KiCad 2)", " (Altium)", " (Proteus) (3)", " (2)"):
        assert plain_name(name + more) == name
        assert solids_for(replace(LIB[name], name=name + more)) == solids_for(LIB[name])


def test_names_that_only_look_like_it_stay():
    assert plain_name("Relay (5V)") == "Relay (5V)" and plain_name("(KiCad)") == "(KiCad)"


@pytest.mark.parametrize("name", ["C_0402", "LED_0603", "D_SOD-123", "D_SMA"])
def test_a_body_lies_on_its_pads_when_they_are_turned(name):
    flat = solids_for(LIB[name])
    x0, y0, z0, x1, y1, z1 = extent_of(flat)
    up = solids_for(turned(LIB[name], f"{name} (Altium)", 2_000_000, 1_000_000))
    assert extent_of(up) == pytest.approx((2 - y1, 1 + x0, z0, 2 - y0, 1 + x1, z1))
    assert len(up) == len(flat)
    if name == "D_SMA":  # the line that marks the cathode is beside pad 1
        mark = up[-1]
        assert mark.y0 < 1 and abs(mark.y0 - (1 + flat[-1].x0)) < 1e-6


def test_a_board_that_comes_back_from_kicad_has_all_its_shapes(tmp_path):
    made = kicad_export.export(examples.open_example("rp2040-board"), "board")
    folder = kicad_export.write_new(tmp_path, "board", made.files)
    board = kicad_import.load(folder / made.project_file).project.board
    shapes = ShapeStore().shapes(board)
    assert shapes["C_0402 (KiCad)"].source == "Typical body"
    assert not [n for n, s in shapes.items() if s.source == "No shape"] and not without_shape(board)


def test_models_are_found_by_name_and_by_pads():
    fp = replace(LIB["C_0402"], name="C_0402 (KiCad)")
    assert first_search(fp) == "C_0402"
    best = find_shapes("C_0402", fp)[0]
    assert best.entry.name == "C_0402_1005Metric" and best.fit.exact
    # Names that KiCad does not have: as much of them as helps, and what has the right size first.
    assert first_search(LIB["CP_Radial_D5.0_P2.00"]) == "CP_Radial_D5.0"
    light = LIB["LED_THT_D5.0"]
    assert find_shapes(first_search(light), light)[0].entry.name.startswith("LED_D5.0mm")
    assert find_shapes("SOT-23-5", LIB["SOT-23-5"])[0].entry.name == "SOT-23-5"  # and not the flat TSOT-23-5
    unknown = replace(LIB["SOIC-8"], name="XY_8")
    found = find_shapes(first_search(unknown), unknown)
    assert found[0].fit.exact and all(not m.fit.unmatched for m in found)
    assert len({m.ref.path for m in found}) == len(found)
    assert find_shapes("no such thing", fp) == []


def test_a_model_is_turned_and_moved_to_the_pads():
    fp = LIB["DIP-8_W7.62"]  # counts from its middle, KiCad's from pin 1
    best = find_shapes("DIP-8_W7.62", fp)[0]
    x0, y0, _, x1, y1, _ = best.ref.extent
    assert (x0 + x1, y0 + y1) == pytest.approx((0, 0), abs=0.1) and best.ref.offset[:2] != (0, 0)
    up = turned(fp, "DIP-8 upright", 3_000_000)
    other = next(m for m in find_shapes("DIP-8_W7.62", up) if m.ref.path == best.ref.path)
    assert other.fit.turn == 90 and other.fit.exact
    # The box that is kept agrees with what is drawn.
    ref = ModelRef("x", offset=(1, 2, 0), rotation=(90, 0, 30))
    mesh = Mesh()
    mesh.add((0, 0, 0), (4, 1, 2), (1, 3, 5), (1, 1, 1))
    ref = replace(ref, extent=placed(mesh, ref).extent())
    after = moved(ref, fit(pads_of(up), pads_of(fp)))
    assert after.extent == pytest.approx(placed(mesh, after).extent(), abs=2e-3)


def test_choices_are_remembered_for_the_same_package(tmp_path):
    memory = ShapeMemory(tmp_path / "models")
    fp = LIB["SOIC-8"]
    ref = ModelRef("kicad:A.3dshapes/B.step", offset=(0, 0, 1), extent=(-2, -3, 0, 2, 3, 2))
    assert memory.find(fp) is None
    memory.forget(fp)
    assert not memory.path.exists()
    memory.remember(fp, ref)
    again = ShapeMemory(tmp_path / "models")
    assert again.find(replace(fp, name="SOIC-8 (KiCad)")) == ref
    lying = again.find(turned(fp, "SOIC-8 (Altium)", 1_000_000))
    assert lying.rotation == (0, 0, 90) and lying.extent == (-2, -2, 0, 4, 2, 2)
    # The same name with other pads is another package.
    wide = replace(fp, pads=tuple(replace(p, x=p.x * 2) for p in fp.pads))
    assert again.find(wide) is None and again.find(LIB["SOIC-14"]) is None
    again.remember(wide, replace(ref, scale=2.0))
    again.remember(fp, replace(ref, scale=3.0))
    assert (again.find(fp).scale, again.find(wide).scale) == (3.0, 2.0)
    again.forget(fp)
    assert again.find(fp) is None and again.find(wide)


def test_a_damaged_memory_is_put_aside(tmp_path):
    (tmp_path / FILE_NAME).write_text("{")
    memory, fp = ShapeMemory(tmp_path), LIB["SOIC-8"]
    assert memory.find(fp) is None
    memory.remember(fp, ModelRef("own:x.step"))
    assert memory.find(fp) and (tmp_path / "chosen-shapes.unreadable.json").read_text() == "{"
