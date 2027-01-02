"""How a board is turned into files and shown in 3D. Saved with the project."""

from __future__ import annotations

from dataclasses import dataclass

from .units import mm

OUTPUT_ID = "output"

#: allowed values of the choices below -> label for people
UNITS = {"mm": "Millimetres", "in": "Inches"}
ORIGINS = {"board": "Lower left corner of the board", "absolute": "Origin of the editor", "custom": "A point I choose"}
FILE_NAMES = {
    "descriptive": "Descriptive (board-F_Cu.gbr)",
    "protel": "Protel style (board.GTL)",
}
BOTTOM_ANGLES = {
    "through": "Seen from the top, as in the editor",
    "from_bottom": "Seen from the bottom",
}


@dataclass(frozen=True, slots=True)
class ExportSettings:
    units: str = "mm"
    origin: str = "board"
    origin_x: int = 0
    origin_y: int = 0
    names: str = "descriptive"
    #: Solder mask opening beyond the pad, on every side.
    mask_margin: int = mm(0.05)
    #: Solder paste opening smaller than the pad, on every side.
    paste_margin: int = 0
    #: Cover vias with solder mask.
    tent_vias: bool = True
    #: Leave out silkscreen that would land on pads.
    clip_silk: bool = True
    #: One drill file for plated and unplated holes instead of two.
    merge_drill: bool = False
    #: List through-hole parts in the placement file too.
    place_through_hole: bool = False
    bottom_angle: str = "through"
    #: (footprint name, degrees) added to the angle in the placement file.
    angle_offsets: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True, slots=True)
class ModelRef:
    """A 3D model file for a footprint, and how to bring it into place."""

    path: str
    #: millimetres, in the footprint's own directions
    offset: tuple[float, float, float] = (0.0, 0.0, 0.0)
    #: degrees about X, then Y, then Z
    rotation: tuple[float, float, float] = (0.0, 0.0, 0.0)
    scale: float = 1.0
    #: The box around the placed model in millimetres (x0, y0, z0, x1, y1, z1), measured when it
    #: was chosen, so that the mechanical checks do not need the file. None when it was unreadable.
    extent: tuple[float, float, float, float, float, float] | None = None


#: Given to a part that shows the typical body although its footprint has a model, and to a footprint whose typical
#: body was chosen although there is a model for it.
TYPICAL = ModelRef("")


@dataclass(frozen=True, slots=True)
class OutputSettings:
    export: ExportSettings = ExportSettings()
    thickness: int = mm(1.6)
    mask_color: str = "green"
    #: Tallest part allowed on each side; 0 means no limit.
    max_height_top: int = 0
    max_height_bottom: int = 0
    #: footprint name -> model
    models: tuple[tuple[str, ModelRef], ...] = ()
    #: How bare pads look in 3D.
    pad_finish: str = "gold"
    id: str = OUTPUT_ID

    def model(self, footprint: str) -> ModelRef | None:
        found = dict(self.models).get(footprint)
        return found if found and found.path else None

    def decided(self, footprint: str) -> bool:
        """Whether somebody or something chose a shape for the footprint, the typical body included."""
        return footprint in dict(self.models)


PAD_FINISHES = {"gold": "Gold", "tin": "Tin"}

MASK_COLORS = {
    "green": "Green",
    "red": "Red",
    "blue": "Blue",
    "black": "Black",
    "white": "White",
    "yellow": "Yellow",
    "purple": "Purple",
}
