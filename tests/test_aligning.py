"""Bringing a 3D model into place."""

from __future__ import annotations

from dataclasses import replace

import pytest

from circuitforge.core.aligning import aligned, kept_in_place, on_the_board, pushed, turned
from circuitforge.core.library import builtin_library
from circuitforge.core.meshes import Mesh, placed
from circuitforge.core.output_settings import ModelRef
from circuitforge.core.shape_search import find_shapes

LIB = builtin_library()


def body() -> Mesh:
    mesh = Mesh()
    mesh.add((0, 0, 0), (4, 1, 2), (1, 3, 5), (1, 1, 1))
    return mesh


def measured(ref: ModelRef) -> ModelRef:
    return replace(ref, extent=placed(body(), ref).extent())


def test_a_push_keeps_the_size_in_step():
    ref = measured(ModelRef("x", offset=(1, 2, 3), rotation=(10, 20, 30)))
    by = pushed(ref, (0.1, -0.2, 0.3))
    assert by.offset == (1.1, 1.8, 3.3)
    assert by.extent == pytest.approx(measured(by).extent, abs=1e-3)


@pytest.mark.parametrize("before", [(0, 0, 0), (30, 40, 50), (0, 90, 0), (10, 270, 20)])
@pytest.mark.parametrize("axis", [0, 1, 2])
def test_a_turn_is_about_the_axis_of_the_footprint(before, axis):
    once = placed(body(), ModelRef("x", rotation=before))
    want = placed(once, ModelRef("x", rotation=tuple(90 if i == axis else 0 for i in range(3))))
    got = placed(body(), ModelRef("x", rotation=turned(before, axis, 90)))
    assert list(got.data) == pytest.approx(list(want.data), abs=1e-4)


def test_a_turn_leaves_the_model_where_it_is():
    ref = measured(ModelRef("x", offset=(5, 6, 1)))
    after = kept_in_place(measured(replace(ref, rotation=turned(ref.rotation, 0, 90))), ref)
    a, b = ref.extent, after.extent
    assert (b[0] + b[3], b[1] + b[4], b[2]) == pytest.approx((a[0] + a[3], a[1] + a[4], a[2]), abs=1e-3)
    assert b == pytest.approx(measured(after).extent, abs=1e-3)


def test_a_model_of_the_collection_goes_back_to_its_pads():
    fp = LIB["Crystal_HC49_P4.88"]
    right = find_shapes("Crystal_HC49-4H_Vertical", fp)[0].ref
    assert right.offset == (-2.44, 0, 0)
    wrong = replace(pushed(right, (3, 4, 5)), rotation=(90, 0, 45))
    assert aligned(fp, wrong) == right


def test_another_model_goes_to_the_middle_of_the_footprint():
    fp = LIB["R_1206"]
    ref = ModelRef("mine.step", offset=(7, 7, 7), extent=(6, 5, 7, 7.6, 8.2, 7.6))  # upright, the footprint is not
    made = aligned(fp, ref)
    assert made.extent == pytest.approx((-1.6, -0.8, 0, 1.6, 0.8, 0.6), abs=0.01) and made.rotation == (0, 0, 90)
    # Pins stay in their holes, but nothing that is for the surface sinks into the board.
    pins = replace(ref, extent=(6, 5, -3, 7, 6, 4))
    assert aligned(LIB["DIP-8_W7.62"], pins).extent[2] == -3 and aligned(fp, pins).extent[2] == 0
    assert on_the_board(pins).extent[2] == 0
