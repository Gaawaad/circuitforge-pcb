"""Bodies of parts, 3D model files and the checks for collisions."""

from __future__ import annotations

import struct
from dataclasses import replace
from pathlib import Path

import pytest
from test_drc import BOTTOM, LIB, Bench, footprint, pad

from circuitforge.core import mechanics, ops, project
from circuitforge.core.geometry import bbox_of
from circuitforge.core.meshes import MeshError, placed, read_model, solid_mesh
from circuitforge.core.model import Layer, PadKind
from circuitforge.core.output_settings import OUTPUT_ID, ModelRef
from circuitforge.core.solids import extent_of, solids_for
from circuitforge.core.units import mm

BOX = (Path(__file__).parent / "data" / "box-2x3x5.step").read_bytes()


@pytest.fixture
def b() -> Bench:
    return Bench()


def output(b: Bench, **values) -> None:
    b.do({OUTPUT_ID: replace(b.board.output, **values)})


@pytest.mark.parametrize("name", sorted(LIB))
def test_every_package_has_a_body_that_fits_its_footprint(name):
    fp = LIB[name]
    solids = solids_for(fp)
    assert solids is not None
    if all(p.kind is PadKind.HOLE for p in fp.pads):
        assert solids == ()
        return
    x0, y0, z0, x1, y1, z1 = extent_of(solids)
    yard = [v / 1e6 for v in fp.courtyard]
    slack = 0.05
    assert yard[0] - slack <= x0 < x1 <= yard[2] + slack and yard[1] - slack <= y0 < y1 <= yard[3] + slack
    assert 0 <= z0 < 0.5 and 0.3 < z1 < 25
    mesh = solid_mesh(solids)
    assert len(mesh) > 10 and mesh.extent()[5] == pytest.approx(z1, abs=0.01)


def test_step_files_are_read(tmp_path):
    path = tmp_path / "part.STEP"
    path.write_bytes(BOX)
    mesh = read_model(path)
    assert mesh.extent() == pytest.approx((0, 0, 0, 2, 3, 5), abs=1e-4)
    moved = placed(mesh, ModelRef("x", offset=(1, 0, 0.5), rotation=(0, 0, 90), scale=2))
    assert moved.extent() == pytest.approx((-5, 0, 0.5, 1, 4, 10.5), abs=1e-3)
    tipped = placed(mesh, ModelRef("x", rotation=(90, 0, 0)))
    assert tipped.extent() == pytest.approx((0, -5, 0, 2, 0, 3), abs=1e-3)
    assert mesh.extent() == pytest.approx((0, 0, 0, 2, 3, 5), abs=1e-4)


def test_stl_files_are_read(tmp_path):
    corners = ((0, 0, 0), (1, 0, 0), (0, 2, 3))
    binary = b"\0" * 80 + struct.pack("<I", 1) + struct.pack("<12fH", 0, 0, 1, *sum(corners, ()), 0)
    text = "solid x\nfacet normal 0 0 1\nouter loop\n" + "".join(f"vertex {x} {y} {z}\n" for x, y, z in corners)
    for name, data in (("a.stl", binary), ("b.stl", (text + "endloop\nendfacet\nendsolid\n").encode())):
        (tmp_path / name).write_bytes(data)
        assert read_model(tmp_path / name).extent() == (0, 0, 0, 1, 2, 3)


@pytest.mark.parametrize(
    ("name", "content", "message"),
    [
        ("a.step", b"garbage", "not a STEP file"),
        ("a.step", BOX[:2500], "damaged"),
        ("a.stl", b"solid\nvertex 1 x 2\n", "damaged"),
        ("a.stl", b"", "no surfaces"),
        ("a.obj", b"v 0 0 0", "not a STEP or STL"),
    ],
)
def test_bad_model_files_are_explained(tmp_path, name, content, message):
    path = tmp_path / name
    path.write_bytes(content)
    with pytest.raises(MeshError, match=message):
        read_model(path)
    with pytest.raises(MeshError, match="Cannot read"):
        read_model(tmp_path / "missing.step")


def test_colliding_parts(b):
    first = b.part("CP_Radial_D8.0_P3.50", 10, 10)
    second = b.part("CP_Radial_D8.0_P3.50", 17, 10)
    issue = b.one("body-overlap")
    assert set(issue.objects) == {first, second} and issue.measured == pytest.approx(-mm(1), abs=2000)
    b.do(ops.move(b.board, [second], mm(2), 0))
    assert not b.found("body-overlap")


def test_a_low_part_fits_under_a_raised_one(b):
    b.part("TO-92_Wide", 10, 10)
    low = b.part("R_0402", 10, 11.5)
    assert not [i for i in b.found("body-overlap") if low in i.objects] or b.found("courtyard-overlap")


def test_leads_under_a_part_on_the_other_side(b):
    b.part("PinHeader_1x02_P2.54", 10, 10)
    chip = b.part("SOIC-14", 10, 10, side=BOTTOM)
    assert chip in b.one("body-pins").objects
    b.do(ops.move(b.board, [chip], mm(10), 0))
    assert not b.found("body-pins")


def test_parts_past_the_edge_and_too_tall(b):
    block = b.part("TerminalBlock_2P_P5.08", 20, 3)
    assert b.one("body-edge").objects == (block,)
    output(b, max_height_top=mm(8))
    issue = b.one("body-height")
    assert issue.measured == mm(10.05) and issue.required == mm(8)
    b.do(ops.flip(b.board, [block]))
    assert not b.found("body-height")


def test_model_files_replace_the_simple_body(b, tmp_path):
    key = b.part("R_0805", 20, 20, rotation=90)
    model = ModelRef("big.step", extent=(-3.0, -1.0, 0.0, 5.0, 1.0, 4.0))
    output(b, models=(("R_0805", model),))
    (body,) = mechanics.bodies(b.board)
    assert bbox_of(body.corners) == (mm(19), mm(17), mm(21), mm(25)) and body.top == 4
    b.do(ops.flip(b.board, [key]))
    assert mechanics.bodies(b.board)[0].comp.side is Layer.BOTTOM
    path = tmp_path / "m.cforge"
    project.save(project.Project(b.board), path)
    assert project.load(path).board.output.model("R_0805") == model
    output(b, models=(("R_0805", replace(model, extent=None)),))
    assert [c.id for c in mechanics.without_shape(b.board)] == [key]


def test_unknown_packages_are_listed(b):
    key = b.part(footprint(pad()), 10, 10)
    b.part("MountingHole_M3", 30, 30)
    assert [c.id for c in mechanics.without_shape(b.board)] == [key]
