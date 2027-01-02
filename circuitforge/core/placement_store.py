"""Keeps recommended placements on disk, so that they are there again after a restart.

There is one file for each project, beside the other data of the program and
not in the project itself. It only saves time: a file that cannot be read, or
comes from another version, is ignored.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from collections.abc import Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

from .forms import Shape
from .layering import Group, LayerAdvice, LayerPlan, Row
from .model import Board, Layer
from .noise import Noise
from .placements import Comparison, Kind, Measures, Placement, difference
from .ports import Port, Role, Side
from .project import Project, ProjectError, from_dict, to_dict, write_atomic
from .schematic import Schematic
from .wishes import Goal, Heat, Wishes

FORMAT = 1
MOST = 30  # files that are kept, the latest ones


def _file(folder: Path, project: Path) -> Path:
    return folder / f"{hashlib.sha256(str(project.resolve()).encode()).hexdigest()[:24]}.placements"


def save_results(folder: Path, project: Path, result: Comparison, ports: Sequence[Port], choices: Any) -> None:
    """Raises OSError when the file cannot be written."""
    content = gzip.compress(json.dumps(_out(result, ports, choices)).encode(), 5)
    folder.mkdir(parents=True, exist_ok=True)
    write_atomic(_file(folder, project), content)
    files = sorted(folder.glob("*.placements"), key=lambda f: f.stat().st_mtime, reverse=True)
    for old in files[MOST:]:
        old.unlink(missing_ok=True)


def load_results(folder: Path, project: Path) -> tuple[Comparison, list[Port], Any] | None:
    file = _file(folder, project)
    try:
        raw = json.loads(gzip.decompress(file.read_bytes()))
        return _in(raw) if raw["format"] == FORMAT else None
    except (OSError, EOFError, ValueError, KeyError, TypeError, AttributeError, ProjectError):
        return None


def _out(result: Comparison, ports: Sequence[Port], choices: Any) -> dict[str, Any]:
    wishes = asdict(result.wishes)
    wishes["locked"] = sorted(result.wishes.locked)
    wishes["fast"] = None if result.wishes.fast is None else sorted(result.wishes.fast)
    return {
        "format": FORMAT,
        "choices": choices,
        "wishes": wishes,
        "ports": [asdict(p) for p in ports],
        "routed": result.routed,
        "fits_now": result.fits_now,
        "sized": result.sized,
        "dense": result.dense,
        "left_out": {str(k): v for k, v in result.left_out.items()},
        "now": _placement_out(result.now),
        "found": [_placement_out(p) for p in result.found],
    }


def _board_out(board: Board) -> dict[str, Any]:
    return to_dict(Project(board, Schematic()))


def _placement_out(one: Placement) -> dict[str, Any]:
    plans = one.layers.plans if one.layers else []
    return {
        "kind": one.kind,
        "shape": one.shape,
        "board": _board_out(one.board),
        "measures": asdict(one.measures),
        "sides": one.sides,
        "lists": [one.moved, one.spilled, one.good, one.weak],
        "score": one.score,
        "layers": [
            {
                **{k: getattr(p, k) for k in ("count", "missing", "errors", "vias", "traces", "own", "best")},
                "board": _board_out(p.board),
                "rows": [(r.layer, r.name, r.groups) for r in p.rows],
                "lists": [p.good, p.weak],
            }
            for p in plans
        ]
        if one.layers
        else None,
        "notes": one.layers.notes if one.layers else [],
    }


def _in(raw: dict[str, Any]) -> tuple[Comparison, list[Port], Any]:
    wishes = raw["wishes"]
    largest = wishes["largest"]
    found = [_placement_in(p) for p in raw["found"]]
    now = _placement_in(raw["now"])
    for one in found:
        one.changes = difference(now.board, one.board)
    result = Comparison(
        now,
        found,
        {(Kind(k) if k in {*Kind} else Shape(k)): str(v) for k, v in raw["left_out"].items()},
        bool(raw["routed"]),
        bool(raw["fits_now"]),
        bool(raw["sized"]),
        replace(
            Wishes(**wishes),
            goal=Goal(wishes["goal"]),
            shapes=tuple(map(Shape, wishes["shapes"])),
            largest=(largest[0], largest[1]) if largest else None,
            locked=frozenset(wishes["locked"]),
            heat={k: Heat(v) for k, v in wishes["heat"].items()},
            noise={k: Noise(v) for k, v in wishes.get("noise", {}).items()},
            fast=None if wishes.get("fast") is None else frozenset(wishes["fast"]),
        ),
        bool(raw["dense"]),
    )
    ports = [
        Port(tuple(p["ids"]), p["ref"], p["text"], Role(p["role"]), p["why"], Side(p["side"])) for p in raw["ports"]
    ]
    return result, ports, raw["choices"]


def _placement_in(raw: dict[str, Any]) -> Placement:
    measures = Measures(**raw["measures"])
    measures.at_edge = (measures.at_edge[0], measures.at_edge[1])
    measures.size = (measures.size[0], measures.size[1])
    measures.open = [((a[0], a[1]), (b[0], b[1])) for a, b in measures.open]
    measures.closest = tuple(measures.closest) if measures.closest else None  # type: ignore[assignment]
    measures.noisiest = tuple(measures.noisiest) if measures.noisiest else None  # type: ignore[assignment]
    measures.longest = tuple(measures.longest) if measures.longest else None  # type: ignore[assignment]
    measures.thin = {k: (v[0], v[1]) for k, v in measures.thin.items()}
    moved, spilled, good, weak = raw["lists"]
    layers = None
    board = from_dict(raw["board"]).board
    if raw["layers"] is not None:
        layers = LayerAdvice([_plan_in(p, board) for p in raw["layers"]], raw["notes"])
    return Placement(
        Kind(raw["kind"]),
        board,
        measures,
        {},
        {k: Side(v) if v else None for k, v in raw["sides"].items()},
        moved,
        spilled,
        raw["score"],
        good,
        weak,
        Shape(raw["shape"]) if raw["shape"] else None,
        layers,
    )


def _plan_in(raw: dict[str, Any], board: Board) -> LayerPlan:
    return LayerPlan(
        raw["count"],
        board if raw["own"] else from_dict(raw["board"]).board,
        [Row(Layer(layer), name, [(Group(g), nets) for g, nets in groups]) for layer, name, groups in raw["rows"]],
        raw["missing"],
        raw["errors"],
        raw["vias"],
        raw["traces"],
        raw["own"],
        raw["best"],
        *raw["lists"],
    )
