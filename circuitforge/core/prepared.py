"""Models of the parts library, converted once.

Reading a large STEP file takes seconds, and nothing else in the program runs meanwhile. So large files are converted
by a second copy of the program, and the triangles are kept beside each file.
"""

from __future__ import annotations

import logging
import os
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

from .meshes import Mesh, MeshError, read_model

log = logging.getLogger("circuitforge")

#: What the second copy of the program is started with, followed by the file.
OPTION = "--prepare-model"
#: Smaller files are converted at once, because starting the program again would take longer.
APART = 150_000
TIMEOUT = 180
_HEAD = struct.Struct("<4sQ")  # which version this is, and how large the model file was
_MARK = b"CFM1"
_CORNER = 24  # bytes


def _kept(path: Path) -> Path:
    return path.with_name(path.name + ".mesh")


def read_prepared(path: Path) -> Mesh | None:
    """The triangles that were kept for a model file. None when there are none, or not for this file."""
    try:
        raw, size = _kept(path).read_bytes(), path.stat().st_size
    except OSError:
        return None
    body = raw[_HEAD.size :]
    if len(raw) <= _HEAD.size or _HEAD.unpack_from(raw) != (_MARK, size) or len(body) % (3 * _CORNER):
        return None
    mesh = Mesh()
    mesh.data.frombytes(body)
    return mesh


def is_prepared(path: Path) -> bool:
    try:
        with _kept(path).open("rb") as stream:
            return stream.read(_HEAD.size) == _HEAD.pack(_MARK, path.stat().st_size)
    except OSError:
        return False


def convert(path: Path) -> Mesh:
    """Read a model file here, and keep its triangles when its folder allows that."""
    mesh = read_model(path)
    name = ""
    try:
        handle, name = tempfile.mkstemp(dir=path.parent, suffix=".part")
        with os.fdopen(handle, "wb") as stream:
            stream.write(_HEAD.pack(_MARK, path.stat().st_size) + mesh.data.tobytes())
        os.replace(name, _kept(path))
    except OSError as exc:
        log.warning("Could not keep the triangles of %s: %s", path.name, exc)
        if name:
            Path(name).unlink(missing_ok=True)
    return mesh


def _command(path: Path) -> list[str]:
    start = [sys.executable] if getattr(sys, "frozen", False) else [sys.executable, "-m", "circuitforge"]
    return [*start, OPTION, str(path)]


def _convert_apart(path: Path) -> None:
    root = Path(__file__).resolve().parents[2]
    try:
        subprocess.run(
            _command(path),
            cwd=None if getattr(sys, "frozen", False) else root,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        log.warning("Could not convert %s in a second program: %s", path.name, exc)


def prepare(path: Path) -> Mesh:
    """The triangles of a library model. For a thread beside the window: this can take long, but holds up nothing."""
    if (mesh := read_prepared(path)) is not None:
        return mesh
    try:
        large = path.stat().st_size > APART
    except OSError as exc:
        raise MeshError(f"Cannot read {path}: {exc.strerror or exc}") from exc
    if large:
        _convert_apart(path)
        if (mesh := read_prepared(path)) is not None:
            return mesh
    return convert(path)


def run(argv: list[str]) -> int | None:
    """What the second copy of the program does. None when this is an ordinary start."""
    if len(argv) != 3 or argv[1] != OPTION:
        return None
    try:
        convert(Path(argv[2]))
    except MeshError:
        return 1
    return 0
