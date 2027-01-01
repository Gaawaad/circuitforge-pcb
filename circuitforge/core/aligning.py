"""Small corrections of how a 3D model lies on its footprint."""

from __future__ import annotations

import math
from dataclasses import replace

from .collection import CollectionError, collection
from .model import FootprintDef, PadKind
from .output_settings import ModelRef
from .part_models import KICAD
from .shape_search import Fit, fit, moved, pads_of
from .solids import Vec

#: A model that reaches deeper than this below the board has pins for the holes.
_PINS = 0.5
#: How much longer than wide something must be for its direction to count.
_LONG = 1.2


def pushed(ref: ModelRef, by: Vec) -> ModelRef:
    """The model moved by millimetres, in the directions of the footprint."""
    dx, dy, dz = by
    x, y, z = ref.offset
    offset = (_plain(x + dx), _plain(y + dy), _plain(z + dz))
    extent = ref.extent
    if extent:
        a, b, c, d, e, f = extent
        extent = (_plain(a + dx), _plain(b + dy), _plain(c + dz), _plain(d + dx), _plain(e + dy), _plain(f + dz))
    return replace(ref, offset=offset, extent=extent)


def _plain(value: float) -> float:
    return round(value, 4) + 0.0  # and no -0


def turned(rotation: Vec, axis: int, degrees: float) -> Vec:
    """The angles of a model after a turn about an axis of the footprint, whatever turns it had before."""
    if axis == 2:  # the last of the three turns, so this one just adds
        return (rotation[0], rotation[1], round((rotation[2] + degrees) % 360, 4))
    turn = [0.0, 0.0, 0.0]
    turn[axis] = degrees
    a, b = _matrix((turn[0], turn[1], turn[2])), _matrix(rotation)
    m = [[sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3)] for r in range(3)]
    y = math.asin(max(-1.0, min(1.0, -m[2][0])))
    if abs(m[2][0]) < 1 - 1e-9:
        x, z = math.atan2(m[2][1], m[2][2]), math.atan2(m[1][0], m[0][0])
    else:  # X and Z turn about the same line now, so one of them is enough
        x, z = 0.0, math.atan2(-m[0][1], m[1][1])
    x, y, z = (round(math.degrees(v) % 360, 4) % 360 for v in (x, y, z))
    return (x, y, z)


def _matrix(rotation: Vec) -> list[list[float]]:
    """About X, then Y, then Z, as ``meshes.placed`` does it."""
    (cx, sx), (cy, sy), (cz, sz) = ((math.cos(math.radians(v)), math.sin(math.radians(v))) for v in rotation)
    return [
        [cz * cy, cz * sy * sx - sz * cx, cz * sy * cx + sz * sx],
        [sz * cy, sz * sy * sx + cz * cx, sz * sy * cx - cz * sx],
        [-sy, cy * sx, cy * cx],
    ]


def kept_in_place(ref: ModelRef, before: ModelRef) -> ModelRef:
    """A model that was turned, with its middle and its lowest point where they were. Both need their extent."""
    a, b = before.extent, ref.extent
    if a is None or b is None:
        return ref
    return pushed(ref, ((a[0] + a[3] - b[0] - b[3]) / 2, (a[1] + a[4] - b[1] - b[4]) / 2, a[2] - b[2]))


def on_the_board(ref: ModelRef) -> ModelRef:
    return pushed(ref, (0.0, 0.0, -ref.extent[2])) if ref.extent else ref


def aligned(footprint: FootprintDef, ref: ModelRef) -> ModelRef:
    """The model where it most likely belongs.

    For a model of the collection, the pads of its own footprint tell. Any other one is put in the middle of the
    footprint, with its long side along that of the footprint. It stands on the board unless it has pins.
    """
    return _by_pads(footprint, ref) or _by_size(footprint, ref)


def _by_pads(footprint: FootprintDef, ref: ModelRef) -> ModelRef | None:
    if not ref.path.startswith(KICAD):
        return None
    try:
        known = [v for v in collection().shaped().values() if v[0].path == ref.path]
    except CollectionError:
        return None
    target = pads_of(footprint)
    found = [(fit(target, pads), model) for model, pads in known]
    usable = [f for f in found if f[0].error < math.inf]
    if not usable:
        return None
    how, model = min(usable, key=lambda f: (f[0].unmatched, f[0].error))
    return moved(model, how)


def _by_size(footprint: FootprintDef, ref: ModelRef) -> ModelRef:
    if ref.extent is None:
        return ref
    x0, y0, x1, y1 = (v / 1e6 for v in footprint.courtyard)
    wide, high = ref.extent[3] - ref.extent[0], ref.extent[4] - ref.extent[1]
    lies, should = _direction(wide, high), _direction(x1 - x0, y1 - y0)
    if lies and should and lies != should:
        ref = moved(ref, Fit(90, 0.0, 0.0, 0.0, 0))
    assert ref.extent
    a, b, bottom, c, d, _ = ref.extent
    pins = bottom < -_PINS and any(p.kind is not PadKind.SMD for p in footprint.pads)
    return pushed(ref, ((x0 + x1 - a - c) / 2, (y0 + y1 - b - d) / 2, 0.0 if pins else -bottom))


def _direction(wide: float, high: float) -> int:
    return 1 if wide > high * _LONG else -1 if high > wide * _LONG else 0
