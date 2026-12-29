"""Project files.

A project is one UTF-8 JSON file (``.cforge``) that a text diff can follow:
objects are sorted by id, lengths are integer nanometres, and each footprint
used is embedded once, so a project never depends on the installed library.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import __version__
from .model import (
    INFO_ID,
    Board,
    BoardInfo,
    BoardObject,
    Component,
    FootprintDef,
    IntegrityError,
    Layer,
    Net,
    Outline,
    PadDef,
    PadKind,
    PadShape,
    SilkShape,
    Trace,
    Via,
    new_id,
)
from .units import MAX_COORD

FORMAT = "circuitforge-project"
FORMAT_VERSION = 1
SUFFIX = ".cforge"

#: version -> function upgrading a raw file of that version to the next one.
MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {}


class ProjectError(Exception):
    """A project cannot be read or written; the message is meant for the user."""


@dataclass
class Project:
    board: Board = field(default_factory=Board)
    id: str = field(default_factory=lambda: new_id("prj"))
    created: str = field(default_factory=lambda: _now())
    #: Editor preferences that travel with the project (grid, units, widths). Not undoable.
    editor: dict[str, Any] = field(default_factory=dict)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# -- writing -------------------------------------------------------------------


def _footprint_out(fp: FootprintDef) -> dict[str, Any]:
    return {
        "name": fp.name,
        "category": fp.category,
        "description": fp.description,
        "prefix": fp.prefix,
        "courtyard": list(fp.courtyard),
        "pads": [
            {
                "number": p.number,
                "name": p.name,
                "x": p.x,
                "y": p.y,
                "width": p.width,
                "height": p.height,
                "shape": p.shape.value,
                "kind": p.kind.value,
                "drill": p.drill,
            }
            for p in fp.pads
        ],
        "silk": [{"points": [list(q) for q in s.points], "radius": s.radius} for s in fp.silk],
    }


def to_dict(project: Project) -> dict[str, Any]:
    board = project.board
    footprints: dict[str, FootprintDef] = {}
    components, traces, vias, nets = [], [], [], []
    for _, obj in sorted(board.objects.items()):
        if isinstance(obj, Component):
            key, n = obj.footprint.name, 2
            while key in footprints and footprints[key] != obj.footprint:
                key, n = f"{obj.footprint.name}#{n}", n + 1
            footprints[key] = obj.footprint
            components.append(
                {
                    "id": obj.id,
                    "ref": obj.ref,
                    "value": obj.value,
                    "footprint": key,
                    "position": list(obj.position),
                    "rotation": obj.rotation,
                    "side": obj.side.value,
                    "pad_nets": dict(obj.pad_nets),
                }
            )
        elif isinstance(obj, Trace):
            traces.append(
                {
                    "id": obj.id,
                    "layer": obj.layer.value,
                    "start": list(obj.start),
                    "end": list(obj.end),
                    "width": obj.width,
                    "net": obj.net,
                }
            )
        elif isinstance(obj, Via):
            vias.append(
                {
                    "id": obj.id,
                    "position": list(obj.position),
                    "diameter": obj.diameter,
                    "drill": obj.drill,
                    "net": obj.net,
                }
            )
        elif isinstance(obj, Net):
            nets.append({"id": obj.id, "name": obj.name})
    info, outline = board.info, board.outline
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "app_version": __version__,
        "units": "nm",
        "project": {"id": project.id, "created": project.created, "modified": _now()},
        "board": {
            "info": {"title": info.title, "revision": info.revision, "author": info.author},
            "outline": [list(p) for p in outline.points] if outline else None,
            "nets": nets,
            "footprints": {k: _footprint_out(fp) for k, fp in sorted(footprints.items())},
            "components": components,
            "traces": traces,
            "vias": vias,
        },
        "editor": project.editor,
    }


def write_atomic(path: Path, text: str) -> None:
    """Replace a file completely or not at all."""
    handle, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        # mkstemp makes private files; keep the permissions a normal save would have.
        os.chmod(temp, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def save(project: Project, path: Path) -> None:
    """Save, keeping the previous version of the file as ``<name>.cforge.bak``."""
    text = json.dumps(to_dict(project), indent=1, ensure_ascii=False) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            write_atomic(path.with_name(path.name + ".bak"), path.read_text(encoding="utf-8", errors="replace"))
        write_atomic(path, text)
    except OSError as exc:
        raise ProjectError(f"Could not save {path}: {exc.strerror or exc}") from exc


# -- reading -------------------------------------------------------------------


def _int(value: Any, what: str, low: int = -MAX_COORD) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= MAX_COORD:
        raise ProjectError(f"The file is damaged: {what} is {value!r}")
    return value


def _point(value: Any, what: str) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != 2:
        raise ProjectError(f"The file is damaged: {what} is not a coordinate pair")
    return (_int(value[0], what), _int(value[1], what))


def _str(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise ProjectError(f"The file is damaged: {what} is not text")
    return value


def _rotation(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 360:
        raise ProjectError(f"The file is damaged: {what} is {value!r}")
    return float(value)


def _footprint_in(key: str, raw: dict[str, Any]) -> FootprintDef:
    what = f"footprint {key}"
    pads = tuple(
        PadDef(
            _str(p["number"], what),
            _int(p["x"], what),
            _int(p["y"], what),
            _int(p["width"], what, 1),
            _int(p["height"], what, 1),
            PadShape(p["shape"]),
            PadKind(p["kind"]),
            _int(p["drill"], what, 0),
            _str(p["name"], what),
        )
        for p in raw["pads"]
    )
    silk = tuple(
        SilkShape(tuple(_point(q, what) for q in s["points"]), _int(s["radius"], what, 0)) for s in raw["silk"]
    )
    if any(not s.points for s in silk) or len(raw["courtyard"]) != 4:
        raise ProjectError(f"The file is damaged: {what} is incomplete")
    x0, y0, x1, y1 = (_int(v, what) for v in raw["courtyard"])
    return FootprintDef(
        _str(raw["name"], what),
        _str(raw["category"], what),
        _str(raw["description"], what),
        _str(raw["prefix"], what),
        pads,
        silk,
        (x0, y0, x1, y1),
    )


def from_dict(raw: Any) -> Project:
    """Build a project from parsed JSON, upgrading older formats."""
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise ProjectError("This is not a CircuitForge project file")
    version = raw.get("format_version")
    if not isinstance(version, int) or version < 1:
        raise ProjectError("The project file has no valid format version")
    if version > FORMAT_VERSION:
        raise ProjectError(
            f"This project was saved by a newer version of CircuitForge (file format {version}; "
            f"this version reads up to {FORMAT_VERSION}). Update the application to open it."
        )
    while version < FORMAT_VERSION:
        raw = MIGRATIONS[version](raw)
        version += 1
    try:
        return _read(raw)
    except ProjectError:
        raise
    except IntegrityError as exc:
        raise ProjectError(f"The file is damaged: {exc}") from exc
    except KeyError as exc:
        raise ProjectError(f"The file is damaged: {exc} is missing") from exc
    except (TypeError, ValueError, AttributeError) as exc:
        raise ProjectError(f"The file is damaged: {exc}") from exc


def _read(raw: dict[str, Any]) -> Project:
    data = raw["board"]
    footprints = {key: _footprint_in(key, fp) for key, fp in data["footprints"].items()}
    objects: list[BoardObject] = []
    info = data["info"]
    objects.append(BoardInfo(*(_str(info[k], k) for k in ("title", "revision", "author"))))
    if data["outline"] is not None:
        outline = Outline(tuple(_point(p, "the board outline") for p in data["outline"]))
        if len(outline.points) < 3:
            raise ProjectError("The file is damaged: the board outline has fewer than three corners")
        objects.append(outline)
    for n in data["nets"]:
        objects.append(Net(_str(n["id"], "a net id"), _str(n["name"], "a net name")))
    for c in data["components"]:
        what = f"component {c['ref']}"
        fp = footprints[c["footprint"]]
        nets = {str(k): _str(v, what) for k, v in c["pad_nets"].items()}
        if unknown := set(nets) - set(fp.pad_numbers):
            raise ProjectError(f"The file is damaged: {what} has no pad {sorted(unknown)[0]}")
        objects.append(
            Component(
                _str(c["id"], what),
                _str(c["ref"], what),
                _str(c["value"], what),
                fp,
                _point(c["position"], what),
                _rotation(c["rotation"], what),
                Layer(c["side"]),
                tuple(nets.items()),
            )
        )
    for t in data["traces"]:
        objects.append(
            Trace(
                _str(t["id"], "a trace id"),
                Layer(t["layer"]),
                _point(t["start"], "a trace"),
                _point(t["end"], "a trace"),
                _int(t["width"], "a trace width", 1),
                t["net"],
            )
        )
    for v in data["vias"]:
        via = Via(
            _str(v["id"], "a via id"),
            _point(v["position"], "a via"),
            _int(v["diameter"], "a via diameter", 1),
            _int(v["drill"], "a via drill", 1),
            v["net"],
        )
        if via.drill >= via.diameter:
            raise ProjectError("The file is damaged: a via drill is not smaller than the via")
        objects.append(via)
    ids = [o.id for o in objects]
    if len(set(ids)) != len(ids):
        raise ProjectError("The file is damaged: two objects have the same id")
    board = Board()
    board.apply({o.id: o for o in objects})
    assert INFO_ID in board.objects
    board.revision = 0
    meta = raw["project"]
    editor = raw.get("editor")
    return Project(
        board,
        _str(meta["id"], "the project id"),
        _str(meta["created"], "the creation date"),
        editor if isinstance(editor, dict) else {},
    )


def loads(text: str) -> Project:
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ProjectError(f"The file is not valid JSON ({exc})") from exc
    return from_dict(raw)


def load(path: Path) -> Project:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ProjectError(f"{path.name} is not a text file") from exc
    except OSError as exc:
        raise ProjectError(f"Could not open {path}: {exc.strerror or exc}") from exc
    try:
        return loads(text)
    except ProjectError as exc:
        backup = path.with_name(path.name + ".bak")
        hint = f"\n\nThe previous save is still available as {backup.name}." if backup.exists() else ""
        raise ProjectError(f"{path.name}: {exc}{hint}") from exc
