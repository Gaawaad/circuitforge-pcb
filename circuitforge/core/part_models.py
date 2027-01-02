"""3D models that belong to library footprints, and where their files are on this computer.

A footprint names its model without a folder, so that a project works on every computer:

* ``kicad:Package_SO.3dshapes/SOIC-8_3.9x4.9mm_P1.27mm.step`` is a file of KiCad's library. All of them
  take several gigabytes, so each one is fetched when it is wanted.
* ``own:TPS54331.step`` came with a part that the user imported.
"""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from pathlib import Path

KICAD, OWN = "kicad:", "own:"
KICAD_VERSION = "10.0.9"
#: The host that is asked for models, as the window names it.
HOST = "gitlab.com"
ADDRESS = f"https://{HOST}/kicad/libraries/kicad-packages3D/-/raw/{KICAD_VERSION}/"
TIMEOUT = 30.0

_folder: Path | None = None


class ModelError(Exception):
    """A model cannot be had; the message is meant for the user."""


def set_model_folder(folder: Path) -> None:
    global _folder
    _folder = folder


def model_folder() -> Path | None:
    return _folder


def is_library_path(path: str) -> bool:
    return path.startswith((KICAD, OWN))


def _safe(name: str) -> bool:
    parts = name.split("/")
    return all(re.fullmatch(r"[^\\:*?\"<>|\x00-\x1f]+", p) and p.strip(". ") for p in parts)


def locate(path: str) -> Path | None:
    """The file of a library model, whether it is there yet or not. None when there is no such place."""
    if _folder is None:
        return None
    for kind, place in ((KICAD, f"kicad-{KICAD_VERSION}"), (OWN, "own")):
        if path.startswith(kind) and _safe(name := path[len(kind) :]):
            return _folder / place / name
    return None


def is_inside(file: Path) -> bool:
    """Whether a file belongs to the folder of the library models."""
    return _folder is not None and file.is_relative_to(_folder)


def missing(path: str) -> bool:
    """Whether a model of KiCad's library could be fetched, but is not here yet."""
    found = locate(path) if path.startswith(KICAD) else None
    return found is not None and not found.is_file()


def _write(path: Path, data: bytes) -> None:
    """All or nothing, because another window may look for the file meanwhile."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, name = tempfile.mkstemp(dir=path.parent, suffix=".part")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        os.replace(name, path)
    except OSError:
        Path(name).unlink(missing_ok=True)
        raise


Fetch = Callable[[str, int], bytes]


def fetch_url(url: str, limit: int) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "CircuitForge"})
    with urllib.request.urlopen(request, timeout=TIMEOUT) as answer:
        return answer.read(limit + 1)


#: Tests replace it with a function that answers by itself.
fetch: Fetch = fetch_url


def download(path: str, size: int, checksum: str) -> Path:
    """Fetch a model of KiCad's library, unless it is here. Only the file that the collection knows is accepted."""
    target = locate(path) if path.startswith(KICAD) else None
    if target is None:
        raise ModelError("There is no place for 3D models")
    if target.is_file():
        return target
    name = path.removeprefix(KICAD)
    try:
        data = fetch(ADDRESS + urllib.parse.quote(name), size)
    except urllib.error.HTTPError as exc:
        raise ModelError(f"{HOST} did not send the 3D model {target.name} (error {exc.code})") from exc
    except OSError as exc:
        raise ModelError(f"{HOST} was not reached, so the 3D model is not there yet") from exc
    if hashlib.sha256(data).hexdigest() != checksum:
        raise ModelError(f"The 3D model {target.name} from {HOST} is not the expected file, so it was not used")
    try:
        _write(target, data)
    except OSError as exc:
        raise ModelError(f"Could not save {target}: {exc.strerror or exc}") from exc
    return target


def keep(name: str, data: bytes) -> str:
    """Store the model of an imported part. Returns what its footprint calls it."""
    if _folder is None:
        raise ModelError("There is no place for 3D models")
    stem, suffix = Path(name).stem, Path(name).suffix.lower()
    stem = re.sub(r"[^\w.+-]+", "_", stem).strip("._")[:80] or "model"
    n = 1
    while True:
        called = f"{stem}{'' if n == 1 else f'_{n}'}{suffix}"
        target = _folder / "own" / called
        try:
            if not target.exists():
                _write(target, data)
                return OWN + called
            if target.read_bytes() == data:
                return OWN + called
        except OSError as exc:
            raise ModelError(f"Could not save {target}: {exc.strerror or exc}") from exc
        n += 1
