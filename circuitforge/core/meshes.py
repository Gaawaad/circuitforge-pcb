"""Triangle meshes: made from simple bodies, or read from STEP and STL files."""

from __future__ import annotations

import importlib.util
import json
import math
import os
import struct
import sys
from array import array
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

from .output_settings import ModelRef
from .solids import Block, Color, Extent, Round, Solid, Vec

PLAIN: Color = (0.62, 0.64, 0.67)
MODEL_FILES = {".step": "STEP", ".stp": "STEP", ".stl": "STL"}
MAX_BYTES = 200_000_000
_SIDES = 20


class MeshError(ValueError):
    """A model file that cannot be used; the message is meant for the user."""


class Mesh:
    """Triangles as a flat list of numbers: x, y, z, red, green, blue for each corner, in millimetres."""

    __slots__ = ("data",)

    def __init__(self, data: Iterable[float] = ()) -> None:
        self.data = array("f", data)

    def __len__(self) -> int:
        return len(self.data) // 18

    def add(self, a: Vec, b: Vec, c: Vec, color: Color) -> None:
        self.data.extend((*a, *color, *b, *color, *c, *color))

    def quad(self, a: Vec, b: Vec, c: Vec, d: Vec, color: Color) -> None:
        self.add(a, b, c, color)
        self.add(a, c, d, color)

    def corners(self) -> Iterator[Vec]:
        d = self.data
        for i in range(0, len(d), 6):
            yield (d[i], d[i + 1], d[i + 2])

    def extent(self) -> Extent | None:
        if not self.data:
            return None
        axes = [self.data[i::6] for i in range(3)]
        return (*(min(a) for a in axes), *(max(a) for a in axes))  # type: ignore[return-value]


# -- simple bodies --------------------------------------------------------------


def box_mesh(mesh: Mesh, b: Block | Extent, color: Color) -> None:
    x0, y0, z0, x1, y1, z1 = (b.x0, b.y0, b.z0, b.x1, b.y1, b.z1) if isinstance(b, Block) else b
    p = [(x, y, z) for z in (z0, z1) for x, y in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
    for a, b_, c, d in ((3, 2, 1, 0), (4, 5, 6, 7), (0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7)):
        mesh.quad(p[a], p[b_], p[c], p[d], color)


def _round_mesh(mesh: Mesh, s: Round) -> None:
    turns = [(math.cos(2 * math.pi * k / _SIDES), math.sin(2 * math.pi * k / _SIDES)) for k in range(_SIDES)]
    rings = [(0.0, s.radius), (s.length, s.radius)]
    if s.dome:
        steps = 5
        rings += [
            (s.length + s.radius * math.sin(math.pi / 2 * k / steps), s.radius * math.cos(math.pi / 2 * k / steps))
            for k in range(1, steps + 1)
        ]

    def at(along: float, r: float, turn: tuple[float, float]) -> Vec:
        if s.lying:
            return (s.x + along, s.y + r * turn[0], s.z + r * turn[1])
        return (s.x + r * turn[0], s.y + r * turn[1], s.z + along)

    for i, turn in enumerate(turns):
        after = turns[(i + 1) % _SIDES]
        for (h0, r0), (h1, r1) in zip(rings, rings[1:], strict=False):
            mesh.quad(at(h0, r0, turn), at(h0, r0, after), at(h1, r1, after), at(h1, r1, turn), s.color)
        mesh.add(at(0, 0, turn), at(0, s.radius, after), at(0, s.radius, turn), s.color)
        if not s.dome:
            mesh.add(at(s.length, 0, turn), at(s.length, s.radius, turn), at(s.length, s.radius, after), s.color)


def solid_mesh(solids: Iterable[Solid]) -> Mesh:
    mesh = Mesh()
    for s in solids:
        if isinstance(s, Block):
            box_mesh(mesh, s, s.color)
        else:
            _round_mesh(mesh, s)
    return mesh


# -- files ----------------------------------------------------------------------


def can_read_step() -> bool:
    try:
        return _step_reader() is not None
    except MeshError:
        return False


def _step_reader() -> Any:
    """The compiled part of cascadio. Its Python part would need numpy, which nothing here uses."""
    global _reader
    if _reader is None:
        bundle = getattr(sys, "_MEIPASS", None)  # the folder of a packaged copy
        spec = None if bundle else importlib.util.find_spec("cascadio")
        places = (
            [Path(bundle, "cascadio")]
            if bundle
            else [Path(p) for p in getattr(spec, "submodule_search_locations", None) or ()]
        )
        if not places:
            raise MeshError("This installation cannot read STEP files: the cascadio package is missing")
        folder = places[0]
        found = [p for p in folder.glob("_core.*") if p.suffix in (".so", ".pyd")]
        if not found:
            raise MeshError("This installation cannot read STEP files: the cascadio package is damaged")
        libraries = folder.parent / "cascadio.libs"
        if hasattr(os, "add_dll_directory") and libraries.is_dir():
            os.add_dll_directory(str(libraries))
        core = importlib.util.spec_from_file_location("_core", found[0])
        assert core and core.loader
        module = importlib.util.module_from_spec(core)
        try:
            core.loader.exec_module(module)
        except ImportError as exc:
            raise MeshError(f"This installation cannot read STEP files: {exc}") from exc
        _reader = module
    return _reader


_reader: Any = None


def read_model(path: Path) -> Mesh:
    """A model file as it is, in millimetres."""
    kind = MODEL_FILES.get(path.suffix.lower())
    if kind is None:
        raise MeshError(f"{path.name} is not a STEP or STL file")
    try:
        if path.stat().st_size > MAX_BYTES:
            raise MeshError(f"{path.name} is larger than {MAX_BYTES // 1_000_000} MB")
        data = path.read_bytes()
    except OSError as exc:
        raise MeshError(f"Cannot read {path}: {exc.strerror or exc}") from exc
    if kind == "STL":
        mesh = _read_stl(data, path.name)
    else:
        if not data.lstrip()[:12].upper().startswith(b"ISO-10303-21"):
            raise MeshError(f"{path.name} is not a STEP file")
        reader = _step_reader()
        glb = reader.to_glb_bytes(data, reader.FileType.STEP, tol_linear=0.03, tol_angular=0.5)
        if not glb:
            raise MeshError(f"{path.name} is damaged or uses parts of STEP that are not supported")
        mesh = _read_glb(glb, path.name)
    if not len(mesh):
        raise MeshError(f"{path.name} contains no surfaces")
    return mesh


def _read_stl(data: bytes, name: str) -> Mesh:
    mesh = Mesh()
    if len(data) >= 84 and len(data) == 84 + 50 * struct.unpack_from("<I", data, 80)[0]:
        for values in struct.iter_unpack("<12fH", data[84:]):
            mesh.add(values[3:6], values[6:9], values[9:12], PLAIN)
    else:
        corners: list[Vec] = []
        try:
            for line in data.decode("ascii", "replace").splitlines():
                words = line.split()
                if words and words[0].lower() == "vertex":
                    corners.append((float(words[1]), float(words[2]), float(words[3])))
        except (ValueError, IndexError) as exc:
            raise MeshError(f"{name} is damaged") from exc
        for a, b, c in zip(corners[::3], corners[1::3], corners[2::3], strict=False):
            mesh.add(a, b, c, PLAIN)
    if any(not math.isfinite(v) for v in mesh.data):
        raise MeshError(f"{name} is damaged")
    return mesh


Matrix = tuple[float, ...]  # 16 numbers, column by column
_UNIT: Matrix = (1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1)


def _multiply(a: Matrix, b: Matrix) -> Matrix:
    return tuple(sum(a[k * 4 + r] * b[c * 4 + k] for k in range(4)) for c in range(4) for r in range(4))


def _node_matrix(node: dict[str, Any]) -> Matrix:
    if "matrix" in node:
        return tuple(node["matrix"])
    x, y, z, w = node.get("rotation", (0, 0, 0, 1))
    sx, sy, sz = node.get("scale", (1, 1, 1))
    tx, ty, tz = node.get("translation", (0, 0, 0))
    return (
        (1 - 2 * (y * y + z * z)) * sx, 2 * (x * y + z * w) * sx, 2 * (x * z - y * w) * sx, 0,
        2 * (x * y - z * w) * sy, (1 - 2 * (x * x + z * z)) * sy, 2 * (y * z + x * w) * sy, 0,
        2 * (x * z + y * w) * sz, 2 * (y * z - x * w) * sz, (1 - 2 * (x * x + y * y)) * sz, 0,
        tx, ty, tz, 1,
    )  # fmt: skip


def _read_glb(data: bytes, name: str) -> Mesh:
    """The meshes of a binary glTF file whose lengths are metres and whose Z points up, as cascadio writes it."""
    try:
        size = struct.unpack_from("<I", data, 12)[0]
        tree = json.loads(data[20 : 20 + size])
        binary = memoryview(data)[20 + size + 8 :]
        mesh = Mesh()
        stack = [(n, _UNIT) for n in tree["scenes"][tree.get("scene", 0)]["nodes"]]
        while stack:
            index, outer = stack.pop()
            node = tree["nodes"][index]
            matrix = _multiply(outer, _node_matrix(node))
            stack += [(child, matrix) for child in node.get("children", ())]
            if "mesh" in node:
                for part in tree["meshes"][node["mesh"]]["primitives"]:
                    _add_primitive(mesh, tree, binary, part, matrix)
        return mesh
    except (KeyError, IndexError, struct.error, ValueError) as exc:
        raise MeshError(f"{name} could not be converted") from exc


def _accessor(tree: dict[str, Any], binary: memoryview, index: int) -> array:
    a = tree["accessors"][index]
    view = tree["bufferViews"][a["bufferView"]]
    start = view.get("byteOffset", 0) + a.get("byteOffset", 0)
    code, size = {5126: ("f", 4), 5123: ("H", 2), 5125: ("I", 4), 5121: ("B", 1)}[a["componentType"]]
    width = {"SCALAR": 1, "VEC3": 3}[a["type"]]
    stride = view.get("byteStride", size * width)
    if stride != size * width:
        raise ValueError("interleaved data")
    return array(code, bytes(binary[start : start + a["count"] * size * width]))


def _add_primitive(mesh: Mesh, tree: dict[str, Any], binary: memoryview, part: dict[str, Any], m: Matrix) -> None:
    if part.get("mode", 4) != 4:
        return
    raw = _accessor(tree, binary, part["attributes"]["POSITION"])
    points = [
        (
            1000 * (m[0] * x + m[4] * y + m[8] * z + m[12]),
            1000 * (m[1] * x + m[5] * y + m[9] * z + m[13]),
            1000 * (m[2] * x + m[6] * y + m[10] * z + m[14]),
        )
        for x, y, z in zip(raw[::3], raw[1::3], raw[2::3], strict=True)
    ]
    order = _accessor(tree, binary, part["indices"]) if "indices" in part else range(len(points))
    color = PLAIN
    if "material" in part:
        base = tree["materials"][part["material"]].get("pbrMetallicRoughness", {}).get("baseColorFactor")
        if base:
            # glTF colours are linear; the screen is not.
            r, g, b = (max(0.0, min(1.0, float(v))) ** (1 / 2.2) for v in base[:3])
            color = (r, g, b)
    for i in range(0, len(order) - 2, 3):
        mesh.add(points[order[i]], points[order[i + 1]], points[order[i + 2]], color)


def placed_extent(box: Extent, ref: ModelRef) -> Extent:
    """The box around a model after it was brought into place, from the box around its file."""
    x0, y0, z0, x1, y1, z1 = box
    corners = [(x, y, z) for x in (x0, x1) for y in (y0, y1) for z in (z0, z1)]
    mesh = Mesh()
    for n in range(0, 8, 2):
        mesh.add(corners[n], corners[n + 1], corners[n], PLAIN)
    found = placed(mesh, ref).extent()
    assert found
    a, b, c, d, e, f = (round(v, 3) for v in found)
    return (a, b, c, d, e, f)


def placed(mesh: Mesh, ref: ModelRef) -> Mesh:
    """A model brought into the footprint's directions: scaled, turned about X, Y and Z, then moved."""
    (rx, ry, rz), (ox, oy, oz), k = ref.rotation, ref.offset, ref.scale
    if ref.rotation == (0, 0, 0) and ref.offset == (0, 0, 0) and k == 1:
        return mesh
    cx, sx, cy, sy, cz, sz = (f(math.radians(v)) for v in (rx, ry, rz) for f in (math.cos, math.sin))
    result = Mesh(mesh.data)
    d = result.data
    for i in range(0, len(d), 6):
        x, y, z = d[i] * k, d[i + 1] * k, d[i + 2] * k
        y, z = y * cx - z * sx, y * sx + z * cx
        x, z = x * cy + z * sy, z * cy - x * sy
        x, y = x * cz - y * sz, x * sz + y * cz
        d[i], d[i + 1], d[i + 2] = x + ox, y + oy, z + oz
    return result
