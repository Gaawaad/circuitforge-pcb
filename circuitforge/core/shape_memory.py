"""The 3D models that the user chose for packages, kept for all projects.

A project holds its own copy of every choice and never depends on this file. The file lies beside the models. A
package is known again by its name and the places of its pads, also when an import gave it another name or turned it.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .geometry import Point
from .model import FootprintDef
from .output_settings import ModelRef
from .project import ProjectError, _model_in, _model_out, write_atomic
from .shape_search import fit, moved, pads_of
from .solids import plain_name

FORMAT = "circuitforge-shapes"
FORMAT_VERSION = 1
FILE_NAME = "chosen-shapes.json"


class ShapeMemoryError(Exception):
    """The choices cannot be saved; the message is meant for the user."""


@dataclass(frozen=True, slots=True)
class Choice:
    footprint: str  # without what an import adds to the name
    pads: Mapping[str, Point]
    ref: ModelRef


def _loads(text: str) -> list[Choice]:
    raw = json.loads(text)
    if raw["format"] != FORMAT or raw["format_version"] != FORMAT_VERSION:
        raise ValueError("another format")
    return [
        Choice(str(c["footprint"]), {str(n): (int(x), int(y)) for n, x, y in c["pads"]}, _model_in(c["model"]))
        for c in raw["shapes"]
    ]


class ShapeMemory:
    def __init__(self, folder: Path) -> None:
        self.path = folder / FILE_NAME

    def _read(self) -> list[Choice] | None:
        """None when there is a file that cannot be used."""
        try:
            return _loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return []
        except (OSError, ValueError, KeyError, TypeError, RecursionError, ProjectError):
            return None

    def _write(self, choices: list[Choice]) -> None:
        raw = {
            "format": FORMAT,
            "format_version": FORMAT_VERSION,
            "shapes": [
                {"footprint": c.footprint, "pads": [[n, *at] for n, at in c.pads.items()], "model": _model_out(c.ref)}
                for c in sorted(choices, key=lambda c: c.footprint)
            ],
        }
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            write_atomic(self.path, json.dumps(raw, indent=1, ensure_ascii=False) + "\n")
        except OSError as exc:
            raise ShapeMemoryError(f"Could not save your 3D shapes in {self.path}: {exc.strerror or exc}") from exc

    def find(self, footprint: FootprintDef) -> ModelRef | None:
        """The model that was chosen for this package, in place for this footprint."""
        name, pads = plain_name(footprint.name), pads_of(footprint)
        for choice in self._read() or ():
            if choice.footprint == name and (how := fit(pads, choice.pads)).exact:
                return moved(choice.ref, how)
        return None

    def _others(self, footprint: FootprintDef) -> list[Choice]:
        choices = self._read()
        if choices is None:
            # Nothing of the user's is thrown away, even if this version cannot read it.
            try:
                os.replace(self.path, self.path.with_suffix(".unreadable.json"))
            except OSError as exc:
                raise ShapeMemoryError(f"{self.path} cannot be read or moved: {exc.strerror or exc}") from exc
            choices = []
        name, pads = plain_name(footprint.name), pads_of(footprint)
        return [c for c in choices if c.footprint != name or not fit(pads, c.pads).exact]

    def remember(self, footprint: FootprintDef, ref: ModelRef) -> None:
        self._write([*self._others(footprint), Choice(plain_name(footprint.name), pads_of(footprint), ref)])

    def forget(self, footprint: FootprintDef) -> None:
        if self.find(footprint) is not None:
            self._write(self._others(footprint))
