"""Pictures of a finished board, seen from the top or through to the bottom."""

from __future__ import annotations

from PySide6.QtCore import QPointF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPainterPath, QTransform

from ..core.fabrication import Fab, LayerArt, holes, layer_art
from ..core.geometry import BBox
from ..core.model import Board, Layer
from .render import NM, edge_path, piece_path, shape_path

#: mask, copper under the mask, silkscreen
FINISHES = {
    "green": ("#0f6b3a", "#17894c", "#f2f4ee"),
    "red": ("#8f1d1d", "#b02b2b", "#f6f1ee"),
    "blue": ("#143f8a", "#1f55ad", "#f1f4f8"),
    "black": ("#17191c", "#2a2d31", "#eceeee"),
    "white": ("#e8eae6", "#d2d5cf", "#1b1d1f"),
    "yellow": ("#c79a13", "#dcb23a", "#1b1d1f"),
    "purple": ("#47206f", "#5f3390", "#f3eff8"),
}
SUBSTRATE = "#b9a468"
METAL = {"gold": "#d9b45b", "tin": "#c9cdd0"}
PIXELS = 4096


def _path(art: LayerArt) -> QPainterPath:
    """Everything a layer draws, as one filled path."""
    path = QPainterPath()
    path.setFillRule(Qt.FillRule.WindingFill)
    for item in art.items:
        path.addPath(shape_path(item.shape))
    return path


def board_image(board: Board, side: Layer, box: BBox, finest: float = 40.0, metal_only: bool = False) -> QImage:
    """One side in the directions of the editor: the bottom is seen through the board.

    Transparent wherever there is no board. ``finest`` is the resolution in pixels per millimetre.
    With ``metal_only`` bare metal is white and everything else black.
    """
    width, height = (box[2] - box[0]) * NM, (box[3] - box[1]) * NM
    scale = min(finest, PIXELS / max(width, height, 0.1))
    image = QImage(
        max(1, round(width * scale)), max(1, round(height * scale)), QImage.Format.Format_ARGB32_Premultiplied
    )
    image.fill(Qt.GlobalColor.transparent)
    if board.outline is None:
        return image
    top = side is Layer.TOP
    copper = layer_art(board, Fab.TOP_COPPER if top else Fab.BOTTOM_COPPER)
    mask = layer_art(board, Fab.TOP_MASK if top else Fab.BOTTOM_MASK)
    silk = layer_art(board, Fab.TOP_SILK if top else Fab.BOTTOM_SILK)
    colors = [QColor(c) for c in FINISHES.get(board.output.mask_color, FINISHES["green"])]
    outline = edge_path(board.outline)
    for cutout in board.cutouts:
        outline = outline.subtracted(edge_path(cutout))

    p = QPainter(image)
    p.setRenderHint(QPainter.RenderHint.Antialiasing)
    p.setTransform(QTransform(scale, 0, 0, -scale, -box[0] * NM * scale, box[3] * NM * scale))
    p.setClipPath(outline)
    if metal_only:
        image.fill(Qt.GlobalColor.black)

    def draw(art: LayerArt, color: QColor) -> None:
        for piece, _ in art.areas:
            p.fillPath(piece_path(piece), color)
        for item in art.items:
            p.fillPath(shape_path(item.shape), color)

    openings = _path(mask)
    if metal_only:
        p.setClipPath(openings.intersected(outline))
        draw(copper, QColor("white"))
        p.end()
        return image
    p.fillPath(outline, colors[0])
    draw(copper, colors[1])
    p.setClipPath(openings.intersected(outline))
    p.fillPath(outline, QColor(SUBSTRATE))
    draw(copper, QColor(METAL[board.output.pad_finish]))
    p.setClipPath(outline.subtracted(openings) if silk.cleared else outline)
    draw(silk, colors[2])
    p.setClipping(False)
    p.setCompositionMode(QPainter.CompositionMode.CompositionMode_Clear)
    p.setPen(Qt.PenStyle.NoPen)
    p.setBrush(Qt.GlobalColor.black)
    for hole in holes(board):
        r = hole.diameter / 2 * NM
        p.drawEllipse(QPointF(hole.position[0] * NM, hole.position[1] * NM), r, r)
    p.end()
    return image
