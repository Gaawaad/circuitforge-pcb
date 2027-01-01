"""What each manufacturing layer contains, without saying how it is written to a file."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from enum import Enum

from .geometry import Point, Shape, bbox_of, edges
from .model import Board, Component, Layer, PadDef, PadKind
from .ops import OperationError
from .zones import Piece, fill_board

PROFILE_WIDTH = 100_000


class Fab(Enum):
    """A manufacturing layer: file name, Protel extension, Gerber file function, polarity and side."""

    TOP_COPPER = ("F_Cu", "GTL", "Copper,L1,Top", "Positive", Layer.TOP)
    INNER_1 = ("In1_Cu", "G1", "Copper,L2,Inr", "Positive", Layer.IN1)
    INNER_2 = ("In2_Cu", "G2", "Copper,L3,Inr", "Positive", Layer.IN2)
    INNER_3 = ("In3_Cu", "G3", "Copper,L4,Inr", "Positive", Layer.IN3)
    INNER_4 = ("In4_Cu", "G4", "Copper,L5,Inr", "Positive", Layer.IN4)
    INNER_5 = ("In5_Cu", "G5", "Copper,L6,Inr", "Positive", Layer.IN5)
    INNER_6 = ("In6_Cu", "G6", "Copper,L7,Inr", "Positive", Layer.IN6)
    INNER_7 = ("In7_Cu", "G7", "Copper,L8,Inr", "Positive", Layer.IN7)
    INNER_8 = ("In8_Cu", "G8", "Copper,L9,Inr", "Positive", Layer.IN8)
    INNER_9 = ("In9_Cu", "G9", "Copper,L10,Inr", "Positive", Layer.IN9)
    INNER_10 = ("In10_Cu", "G10", "Copper,L11,Inr", "Positive", Layer.IN10)
    INNER_11 = ("In11_Cu", "G11", "Copper,L12,Inr", "Positive", Layer.IN11)
    INNER_12 = ("In12_Cu", "G12", "Copper,L13,Inr", "Positive", Layer.IN12)
    INNER_13 = ("In13_Cu", "G13", "Copper,L14,Inr", "Positive", Layer.IN13)
    INNER_14 = ("In14_Cu", "G14", "Copper,L15,Inr", "Positive", Layer.IN14)
    INNER_15 = ("In15_Cu", "G15", "Copper,L16,Inr", "Positive", Layer.IN15)
    INNER_16 = ("In16_Cu", "G16", "Copper,L17,Inr", "Positive", Layer.IN16)
    INNER_17 = ("In17_Cu", "G17", "Copper,L18,Inr", "Positive", Layer.IN17)
    INNER_18 = ("In18_Cu", "G18", "Copper,L19,Inr", "Positive", Layer.IN18)
    INNER_19 = ("In19_Cu", "G19", "Copper,L20,Inr", "Positive", Layer.IN19)
    INNER_20 = ("In20_Cu", "G20", "Copper,L21,Inr", "Positive", Layer.IN20)
    INNER_21 = ("In21_Cu", "G21", "Copper,L22,Inr", "Positive", Layer.IN21)
    INNER_22 = ("In22_Cu", "G22", "Copper,L23,Inr", "Positive", Layer.IN22)
    INNER_23 = ("In23_Cu", "G23", "Copper,L24,Inr", "Positive", Layer.IN23)
    INNER_24 = ("In24_Cu", "G24", "Copper,L25,Inr", "Positive", Layer.IN24)
    INNER_25 = ("In25_Cu", "G25", "Copper,L26,Inr", "Positive", Layer.IN25)
    INNER_26 = ("In26_Cu", "G26", "Copper,L27,Inr", "Positive", Layer.IN26)
    INNER_27 = ("In27_Cu", "G27", "Copper,L28,Inr", "Positive", Layer.IN27)
    INNER_28 = ("In28_Cu", "G28", "Copper,L29,Inr", "Positive", Layer.IN28)
    INNER_29 = ("In29_Cu", "G29", "Copper,L30,Inr", "Positive", Layer.IN29)
    INNER_30 = ("In30_Cu", "G30", "Copper,L31,Inr", "Positive", Layer.IN30)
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
        if self.side.number:
            return self.side.label
        kind = {"Cu": "copper", "Mask": "solder mask", "Paste": "solder paste", "Silkscreen": "silkscreen"}
        return f"{self.side.value.capitalize()} {kind[self.file_name.split('_')[1]]}"


#: Copper layer -> its manufacturing layer.
COPPER = {fab.side: fab for fab in Fab if fab.side and fab.file_name.endswith("_Cu")}


def board_layers(board: Board) -> list[Fab]:
    """The manufacturing layers of a board. Those of inner copper depend on how many it has."""
    unused = {fab for layer, fab in COPPER.items() if layer not in board.layers}
    return [fab for fab in Fab if fab not in unused]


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
    #: copper layers of the whole board
    copper: int = 2

    @property
    def empty(self) -> bool:
        return not self.areas and not self.items

    @property
    def function(self) -> str:
        """The Gerber file function, which counts the copper layers from the top."""
        return f"Copper,L{self.copper},Bot" if self.fab is Fab.BOTTOM_COPPER else self.fab.function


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
    art = LayerArt(fab, copper=len(board.layers))
    if fab is Fab.PROFILE:
        if board.outline is None:
            raise OperationError("Draw the board outline first")
        for shape in (board.outline, *board.cutouts):
            for side in edges(shape.points):
                art.items.append(Item(Shape(side, PROFILE_WIDTH // 2), "Profile"))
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
    for text in board.texts:
        if text.side is side:
            art.items += [Item(s) for s in text.strokes()]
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
