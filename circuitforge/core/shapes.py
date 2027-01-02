"""Finds the 3D shape of every part: its model file, a typical body, or a stand-in."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path

from . import part_models
from .meshes import Mesh, MeshError, box_mesh, placed, read_model, solid_mesh
from .model import Board, Changes, Component, FootprintDef
from .output_settings import OUTPUT_ID, TYPICAL, ModelRef
from .prepared import convert, is_prepared, read_prepared
from .shape_search import SURE_SIZE, unlike
from .solids import Extent, extent_of, solids_for

STAND_IN_HEIGHT = 3.0
BOX = "Box of its size"


@dataclass(slots=True)
class Shape3D:
    mesh: Mesh
    source: str  # for people: a file name, or what is shown instead
    problem: str = ""  # why the real shape is not shown
    wanted: str = ""  # a library model that can be fetched; until then a box of its size is shown


@dataclass(slots=True)
class ShapeStore:
    """Loads shapes once and remembers them."""

    folder: Path | None = None  # of the project; relative model paths start here
    #: Leave library models that are not converted yet to somebody else, and say that they are wanted.
    patient: bool = False
    _unusable: set[Path] = field(default_factory=set)
    _files: dict[tuple[Path, float], Mesh] = field(default_factory=dict)
    _made: dict[tuple[str, ModelRef | None, float], Shape3D] = field(default_factory=dict)

    def locate(self, path: str) -> Path:
        if (known := part_models.locate(path)) is not None:
            return known
        found = Path(path)
        return found if found.is_absolute() or self.folder is None else self.folder / found

    def stored_path(self, path: Path) -> str:
        """Relative to the project when the file lies beside it, so that the folder can be moved."""
        if self.folder:
            try:
                return path.resolve().relative_to(self.folder.resolve()).as_posix()
            except ValueError:
                pass
        return str(path)

    def _load(self, path: Path) -> Mesh:
        try:
            key = (path, path.stat().st_mtime)
        except OSError:
            raise MeshError(f"{path.name} was not found in {path.parent}") from None
        if key not in self._files:
            if part_models.is_inside(path):
                self._files[key] = read_prepared(path) or convert(path)
            else:
                self._files[key] = read_model(path)
        return self._files[key]

    def give_up(self, path: str) -> None:
        """A model could not be converted elsewhere. Its next use says why."""
        self._unusable.add(self.locate(path))

    def _waits(self, path: str) -> bool:
        """Whether the shape of a library model has to come from elsewhere first."""
        if part_models.missing(path):
            return True
        file = self.locate(path)
        if not self.patient or not part_models.is_library_path(path) or file in self._unusable or not file.is_file():
            return False
        return (file, file.stat().st_mtime) not in self._files and not is_prepared(file)

    def remember(self, path: str, mesh: Mesh) -> None:
        """Take over a model that was read elsewhere."""
        found = self.locate(path)
        try:
            self._files[found, found.stat().st_mtime] = mesh
        except OSError:
            pass

    def measured(self, ref: ModelRef) -> ModelRef:
        """The reference with the size of the placed model. Raises MeshError when it cannot be read."""
        return replace(ref, extent=placed(self._load(self.locate(ref.path)), ref).extent())

    def shape(self, footprint: FootprintDef, ref: ModelRef | None) -> Shape3D:
        path = self.locate(ref.path) if ref else None
        time = path.stat().st_mtime if path and path.is_file() else 0.0
        key = (footprint.name, ref, time)
        made = self._made.get(key)
        if made is None or (made.wanted and not self._waits(made.wanted)):
            self._made[key] = self._make(footprint, ref, path)
        return self._made[key]

    def _make(self, footprint: FootprintDef, ref: ModelRef | None, path: Path | None) -> Shape3D:
        if ref and path:
            if self._waits(ref.path):
                solids = solids_for(footprint)
                if (
                    ref.extent
                    and solids
                    and (size := extent_of(solids))
                    and unlike((*size[:5], 0.0), ref.extent) <= SURE_SIZE
                ):
                    return Shape3D(solid_mesh(solids), "Typical body", wanted=ref.path)
                if ref.extent:
                    mesh = Mesh()
                    x0, y0, z0, x1, y1, z1 = ref.extent
                    box_mesh(mesh, (x0, y0, max(z0, 0.0), x1, y1, max(z1, 0.1)), (0.32, 0.33, 0.36))
                    return Shape3D(mesh, BOX, wanted=ref.path)
                text = "The 3D model is not on this computer yet"
                return Shape3D(_stand_in(footprint, None), "No shape", text, ref.path)
            try:
                name = "Library model" if part_models.is_library_path(ref.path) else path.name
                return Shape3D(placed(self._load(path), ref), name)
            except MeshError as exc:
                return Shape3D(_stand_in(footprint, ref.extent), f"Missing: {path.name}", str(exc))
        solids = solids_for(footprint)
        if solids is None:
            return Shape3D(_stand_in(footprint, None), "No shape", "The library has no shape for this footprint")
        return Shape3D(solid_mesh(solids), "Typical body")

    def shapes(self, board: Board) -> dict[str, Shape3D]:
        """footprint name -> the shape its parts share, for everything on the board except plain holes."""
        found: dict[str, Shape3D] = {}
        for comp in board.components:
            name = comp.footprint.name
            ref = board.output.model(name) or comp.footprint.model
            if name not in found and (solids_for(comp.footprint) != () or ref or comp.model):
                found[name] = self.shape(comp.footprint, ref)
        return found


def _stand_in(footprint: FootprintDef, extent: Extent | None) -> Mesh:
    mesh = Mesh()
    x0, y0, x1, y1 = (v / 1e6 for v in footprint.courtyard)
    box_mesh(mesh, extent or (x0, y0, 0.0, x1, y1, STAND_IN_HEIGHT), (0.9, 0.4, 0.3))
    return mesh


def set_model(board: Board, footprint: str, ref: ModelRef | None) -> Changes:
    models = {name: m for name, m in board.output.models if name != footprint}
    if ref:
        models[footprint] = ref
    return {OUTPUT_ID: replace(board.output, models=tuple(sorted(models.items())))}


def own_shapes(store: ShapeStore, board: Board) -> dict[str, Shape3D]:
    """part id -> shape, for the parts that differ from the others with their footprint."""
    return {c.id: store.shape(c.footprint, c.shape_ref(board.output)) for c in board.components if c.model is not None}


def change_models(
    board: Board,
    parts: Sequence[Component],
    change: Callable[[ModelRef | None, Component], ModelRef | None],
    say_typical: bool = False,
) -> Changes:
    """Change the 3D models of parts with the same footprint. None stands for the typical body.

    What all parts with the footprint have is kept with the footprint, and what only some have with these parts.
    With ``say_typical`` the board keeps that the typical body was chosen, so that no model takes its place by itself.
    """
    if not parts:
        return {}
    output, name = board.output, parts[0].footprint.name
    everyone = [c for c in board.components if c.footprint.name == name]
    ids = {c.id for c in parts}
    new = {c.id: change(c.shape_ref(output), c) for c in parts}
    sharing = [c for c in everyone if c.model is None]
    shared, given = sharing[0].shape_ref(output) if sharing else None, False
    if len(ids) == len(everyone) and len(set(new.values())) == 1:
        shared, given, sharing = next(iter(new.values())), True, everyone
    elif sharing and all(c.id in ids for c in sharing):
        # The first one speaks for all that share the model.
        shared, given = new[sharing[0].id], True
    changes: Changes = {}
    if given:
        library = parts[0].footprint.model
        if (output.model(name) or library) != shared:
            changes = set_model(board, name, shared)
        if shared is None and library is None and say_typical and output.model(name):
            changes = set_model(board, name, TYPICAL)
        shared = shared or library
        follow = {c.id for c in sharing}
    else:
        follow = set()
    for comp in parts:
        ref = new[comp.id]
        own = None if comp.id in follow or ref == shared else ref or TYPICAL
        if own != comp.model:
            changes[comp.id] = replace(comp, model=own)
    return changes


def follow_others(board: Board, ids: set[str]) -> Changes:
    """Take away the models that parts have for themselves."""
    return {c.id: replace(c, model=None) for c in board.components if c.id in ids and c.model is not None}


def users(board: Board, footprint: str, key: Callable[[Component], str] = lambda c: c.ref) -> list[str]:
    return [key(c) for c in board.components if c.footprint.name == footprint]
