"""What each manufacturing layer contains, without saying how it is written to a file."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from enum import Enum

from .geometry import Point, Shape, bbox_of
from .model import Board, Component, Layer, PadDef, PadKind
from .ops import OperationError
from .zones import Piece, fill_board

PROFILE_WIDTH = 100_000


class Fab(Enum):
    """A manufacturing layer: file name, Protel extension, Gerber file function, polarity and side."""

    TOP_COPPER = ("F_Cu", "GTL", "Copper,L1,Top", "Positive", Layer.TOP)
    BOTTOM_COPPER = ("B_Cu", "GBL", "Copper,L2,Bot", "Positive", Layer.BOTTOM)
    TOP_MASK = ("F_Mask", "GTS", "Soldermask,Top", "Negative", Layer.TOP)
    BOTTOM_MASK = ("B_Mask", "GBS", "Soldermask,Bot", "Negative", Layer.BOTTOM)
    TOP_PASTE = ("F_Paste", "GTP", "Paste,Top", "Positive", Layer.TOP)
    BOTTOM_PASTE = ("B_Paste", "GBP", "Paste,Bot", "Positive", Layer.BOTTOM)
    TOP_SILK = ("F_Silkscreen", "GTO", "Legend,Top", "Positive", Layer.TOP)
    BOTTOM_SILK = ("B_Silkscreen", "GBO", "Legend,Bot", "Positive", Layer.BOTTOM)
    PROFILE = ("Edge_Cuts", "GKO", "Profile,NP", "Positive", None)

    def __init__(self, file_name: str, protel: str, function: str, polarity: str, side: Layer | None) -> None:
        self.file_name, self.protel, self.function = file_name, protel, function
        self.polarity, self.side = polarity, side

    @property
    def label(self) -> str:
        if self.side is None:
            return "Board outline"
        kind = {"Cu": "copper", "Mask": "solder mask", "Paste": "solder paste", "Silkscreen": "silkscreen"}
        return f"{self.side.value.capitalize()} {kind[self.file_name.split('_')[1]]}"


@dataclass(frozen=True, slots=True)
class Item:
    """Something to draw. ``flash`` items are pads and vias, which machines treat as one stamp."""

    shape: Shape
    use: str = ""  # Gerber aperture function
    flash: bool = False
    net: str | None = None
    #: (reference, pad number, pin name)
    pin: tuple[str, str, str] | None = None
    ref: str | None = None


@dataclass(slots=True)
class LayerArt:
    fab: Fab
    #: (piece, net name), largest first, so that pieces inside holes are drawn after the hole
    areas: list[tuple[Piece, str | None]] = field(default_factory=list)
    items: list[Item] = field(default_factory=list)
    #: shapes to take away again at the end
    cleared: list[Shape] = field(default_factory=list)

    @property
    def empty(self) -> bool:
        return not self.areas and not self.items


@dataclass(frozen=True, slots=True)
class Hole:
    position: Point
    diameter: int
    plated: bool
    use: str


def pad_shape(comp: Component, pad: PadDef, margin: int = 0) -> Shape | None:
    """A pad on the board, made larger by ``margin`` on every side. None when nothing is left."""
    if min(pad.width, pad.height) + 2 * margin <= 0:
        return None
    shape = pad.local_shape()
    if shape.radius == 0 or shape.radius + margin < 0:
        shape = replace(pad, width=pad.width + 2 * margin, height=pad.height + 2 * margin).local_shape()
        margin = 0
    points = tuple(comp.to_board(p) for p in shape.points)
    return Shape(points, shape.radius + margin)


def _pads(board: Board, side: Layer) -> Iterator[tuple[Component, PadDef, str | None]]:
    for comp in board.components:
        for placed, pad in zip(board.pads(comp), comp.footprint.pads, strict=True):
            if side in placed.layers or pad.kind is PadKind.HOLE:
                yield comp, pad, placed.net


def layer_art(board: Board, fab: Fab) -> LayerArt:
    art = LayerArt(fab)
    if fab is Fab.PROFILE:
        if board.outline is None:
            raise OperationError("Draw the board outline first")
        points = board.outline.points
        for a, b in zip(points, points[1:] + points[:1], strict=True):
            art.items.append(Item(Shape((a, b), PROFILE_WIDTH // 2), "Profile"))
        return art
    assert fab.side
    kind = fab.file_name.split("_")[1]
    {"Cu": _copper, "Mask": _mask, "Paste": _paste, "Silkscreen": _silk}[kind](board, fab.side, art)
    return art


def _copper(board: Board, side: Layer, art: LayerArt) -> None:
    names = {n.id: n.name for n in board.nets}
    for fill in fill_board(board).values():
        if fill.zone.layer is side:
            art.areas += [(piece, names.get(fill.zone.net or "")) for piece in fill.pieces]
    art.areas.sort(key=lambda a: -_size(a[0]))
    for trace in board.traces:
        if trace.layer is side:
            art.items.append(Item(trace.shape(), "Conductor", net=names.get(trace.net or "")))
    for comp, pad, net in _pads(board, side):
        if pad.kind is PadKind.HOLE:
            continue
        shape = pad_shape(comp, pad)
        assert shape
        use = "ComponentPad" if pad.kind is PadKind.THROUGH else "SMDPad,CuDef"
        art.items.append(Item(shape, use, True, names.get(net or ""), (comp.ref, pad.number, pad.name)))
    for via in board.vias:
        art.items.append(Item(via.shape(), "ViaPad", True, names.get(via.net or "")))


def _size(piece: Piece) -> int:
    x0, y0, x1, y1 = piece.bbox
    return (x1 - x0) * (y1 - y0)


def _mask(board: Board, side: Layer, art: LayerArt) -> None:
    export = board.output.export
    for comp, pad, _ in _pads(board, side):
        if pad.kind is PadKind.HOLE:
            shape: Shape | None = Shape((comp.to_board((pad.x, pad.y)),), pad.drill // 2 + export.mask_margin)
        else:
            shape = pad_shape(comp, pad, export.mask_margin)
        if shape:
            art.items.append(Item(shape, flash=True, ref=comp.ref))
    if not export.tent_vias:
        for via in board.vias:
            art.items.append(Item(Shape((via.position,), via.diameter // 2 + export.mask_margin), flash=True))


def _paste(board: Board, side: Layer, art: LayerArt) -> None:
    for comp, pad, _ in _pads(board, side):
        if pad.kind in (PadKind.SMD, PadKind.BACK) and (
            shape := pad_shape(comp, pad, -board.output.export.paste_margin)
        ):
            art.items.append(Item(shape, flash=True, ref=comp.ref))


def _silk(board: Board, side: Layer, art: LayerArt) -> None:
    for comp in board.components:
        if comp.side is side:
            art.items += [Item(s, ref=comp.ref) for s in (*board.silk(comp), *board.label(comp))]
    if board.output.export.clip_silk and art.items:
        mask = LayerArt(art.fab)
        _mask(board, side, mask)
        art.cleared = [i.shape for i in mask.items]


def holes(board: Board) -> list[Hole]:
    found = [
        Hole(
            comp.to_board((p.x, p.y)),
            p.drill,
            p.kind is not PadKind.HOLE,
            "MechanicalDrill" if p.kind is PadKind.HOLE else "ComponentDrill",
        )
        for comp in board.components
        for p in comp.footprint.pads
        if p.drill
    ]
    found += [Hole(v.position, v.drill, True, "ViaDrill") for v in board.vias]
    return sorted(found, key=lambda h: (h.diameter, h.use, h.position))


def origin(board: Board) -> Point:
    """The point of the editor that becomes 0, 0 in the files."""
    export = board.output.export
    if export.origin == "custom":
        return (export.origin_x, export.origin_y)
    if export.origin == "board" and board.outline:
        x0, y0, _, _ = bbox_of(board.outline.points)
        return (x0, y0)
    return (0, 0)
