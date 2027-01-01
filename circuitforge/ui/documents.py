"""PDF documents for making and assembling a board."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMarginsF, QPointF, QRectF, QSizeF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPageLayout, QPageSize, QPainter, QPdfWriter, QPen, QTransform

from .. import APP_NAME, __version__
from ..core.fabrication import Fab, LayerArt, board_layers, holes, layer_art
from ..core.geometry import BBox, bbox_of
from ..core.model import SIDES, Board, Component, Layer, PadKind, natural_key
from ..core.netlist import build_netlist
from ..core.package import drill_table, facts
from ..core.parts import is_part, parts_list
from ..core.project import Project
from ..core.schematic import SHEETS, sheet_for
from .render import NM, View, piece_path, polygon, shape_path, strokes_path
from .sheet_render import SheetRenderer, sheet_links
from .theme import LIGHT, Palette

PAGE = (297.0, 210.0)
MARGIN = 12.0
INK, GREY, PALE = QColor("#101418"), QColor("#5c6670"), QColor("#c9ced4")
COLORS = {
    "Cu": QColor("#b0341f"),
    "Mask": QColor("#1f7a45"),
    "Paste": QColor("#5c6670"),
    "Silkscreen": QColor("#1c3f94"),
    "Cuts": INK,
}


class _Paper:
    """A PDF being written, measured in millimetres from the top left corner."""

    def __init__(self, project: Project, name: str, title: str, now: datetime) -> None:
        self.project, self.name, self.title, self.now = project, name, title, now
        self.data = QByteArray()
        self.buffer = QBuffer(self.data)
        self.buffer.open(QIODevice.OpenModeFlag.WriteOnly)
        self.writer = QPdfWriter(self.buffer)
        self.writer.setResolution(1200)
        self.writer.setPageLayout(
            QPageLayout(QPageSize(QPageSize.PageSizeId.A4), QPageLayout.Orientation.Landscape, QMarginsF(0, 0, 0, 0))
        )
        self.writer.setTitle(f"{name}: {title}")
        self.writer.setCreator(f"{APP_NAME} {__version__}")
        self.p = QPainter(self.writer)
        self.unit = self.writer.resolution() / 25.4
        self.pages = 0

    def page(self, heading: str) -> None:
        if self.pages:
            self.writer.newPage()
        self.pages += 1
        self.p.resetTransform()
        self.p.scale(self.unit, self.unit)
        self.p.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.text(MARGIN, MARGIN, heading, 5.2, bold=True)
        info = self.project.board.info
        parts = [info.title or self.name, f"Revision {info.revision}" if info.revision else "", info.author]
        self.text(MARGIN, MARGIN + 7, "   ".join(p for p in parts if p), 3.2, GREY)
        foot = f"{self.now:%Y-%m-%d %H:%M}   {APP_NAME} {__version__}"
        self.text(MARGIN, PAGE[1] - MARGIN, foot, 2.8, GREY)
        self.text(PAGE[0] - MARGIN, PAGE[1] - MARGIN, f"Page {self.pages}", 2.8, GREY, Qt.AlignmentFlag.AlignRight)

    def font(self, size: float, bold: bool = False) -> QFont:
        font = QFont(self.p.font())
        font.setPixelSize(100)
        font.setBold(bold)
        return font

    def width(self, text: str, size: float, bold: bool = False) -> float:
        return QFontMetricsF(self.font(size, bold)).horizontalAdvance(text) * size / 100

    def text(
        self,
        x: float,
        y: float,
        text: str,
        size: float,
        color: QColor = INK,
        align: Qt.AlignmentFlag = Qt.AlignmentFlag.AlignLeft,
        bold: bool = False,
    ) -> None:
        """Text with its middle at ``y``. Drawn large and scaled down, so that small sizes stay exact."""
        p = self.p
        p.save()
        p.setPen(color)
        p.setFont(self.font(size, bold))
        p.translate(x, y)
        p.scale(size / 100, size / 100)
        across = {Qt.AlignmentFlag.AlignLeft: 0.0, Qt.AlignmentFlag.AlignRight: -20000.0}.get(align, -10000.0)
        p.drawText(QRectF(across, -100, 20000, 200), align | Qt.AlignmentFlag.AlignVCenter, text)
        p.restore()

    def table(self, x: float, y: float, columns: list[float], rows: list[tuple[str, ...]], size: float = 3.0) -> float:
        """Draw rows below each other, the first one as a heading. Returns where the next thing can go."""
        step = size * 1.75
        for number, row in enumerate(rows):
            left = x
            for width, cell in zip(columns, row, strict=True):
                text, small = self.fitted(cell, width - 1.5, size)
                self.text(left, y, text, small, INK if number else GREY)
                left += width
            y += step
            self.p.setPen(QPen(PALE, 0.12))
            self.p.drawLine(QPointF(x, y - step / 2), QPointF(x + sum(columns), y - step / 2))
        return y

    def fitted(self, text: str, width: float, size: float) -> tuple[str, float]:
        """Fonts differ between computers: text that is too wide gets smaller, and is only cut when that is not enough."""
        size *= min(1.0, max(0.7, width / max(self.width(text, size), 0.1)))
        if self.width(text, size) <= width * 1.001:
            return text, size
        while text and self.width(text + "…", size) > width:
            text = text[:-1]
        return text + "…", size

    def wrapped(self, words: list[str], width: float, size: float) -> list[str]:
        """Words separated by commas, on as many lines as they need."""
        lines = [""]
        for word in words:
            longer = f"{lines[-1]}, {word}" if lines[-1] else word
            if lines[-1] and self.width(longer, size) > width:
                lines[-1] += ","
                lines.append(word)
            else:
                lines[-1] = longer
        return lines

    def finish(self) -> bytes:
        self.p.end()
        self.buffer.close()
        return bytes(self.data.data())

    def board_view(self, box: BBox, area: QRectF, mirrored: bool = False) -> tuple[QTransform, float]:
        """Transform from board millimetres into ``area``, and the scale that was chosen."""
        w, h = max((box[2] - box[0]) * NM, 1), max((box[3] - box[1]) * NM, 1)
        fit = min(area.width() / w, area.height() / h)
        nice = [s for s in (10, 5, 4, 3, 2, 1.5, 1, 0.5, 0.25, 0.1) if s <= fit]
        scale = nice[0] if nice else fit
        cx, cy = (box[0] + box[2]) / 2 * NM, (box[1] + box[3]) / 2 * NM
        side = -1 if mirrored else 1
        middle = area.center()
        return QTransform(scale * side, 0, 0, -scale, middle.x() - side * cx * scale, middle.y() + cy * scale), scale


def _area(board: Board) -> BBox:
    if board.outline:
        return bbox_of(board.outline.points)
    return board.bbox() or (0, 0, 10_000_000, 10_000_000)


def _outline(p: QPainter, board: Board, scale: float, width: float = 0.25) -> None:
    if board.outline:
        p.setPen(QPen(INK, width / scale))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for edge in (board.outline, *board.cutouts):
            p.drawPolygon(polygon(edge.points))


def draw_art(p: QPainter, art: LayerArt, color: QColor, background: QColor) -> None:
    """Paint a manufacturing layer in board millimetres."""
    p.setPen(Qt.PenStyle.NoPen)
    for piece, _ in art.areas:
        p.fillPath(piece_path(piece), color)
    for item in art.items:
        p.fillPath(shape_path(item.shape), color)
    for shape in art.cleared:
        p.fillPath(shape_path(shape), background)


def fabrication_pdf(project: Project, name: str, now: datetime) -> bytes:
    """Dimensions, drill table and a page for every layer."""
    board = project.board
    paper = _Paper(project, name, "Fabrication", now)
    paper.page("Fabrication drawing")
    p, area = paper.p, QRectF(MARGIN + 12, MARGIN + 24, 158, 140)
    box = _area(board)
    view, scale = paper.board_view(box, area)
    marks = {(d, plated): mark for mark, d, plated, _ in drill_table(board)}
    p.save()
    p.setTransform(view, True)
    _outline(p, board, scale)
    p.setPen(QPen(INK, 0.12 / scale))
    for hole in holes(board):
        p.drawEllipse(QPointF(hole.position[0] * NM, hole.position[1] * NM), *[hole.diameter / 2 * NM] * 2)
    p.restore()
    for hole in holes(board):
        at = view.map(QPointF(hole.position[0] * NM, hole.position[1] * NM))
        paper.text(at.x() + hole.diameter / 2 * NM * scale + 0.4, at.y(), marks[hole.diameter, hole.plated], 1.9, GREY)
    if board.outline:
        _dimensions(paper, view, box)
    paper.text(area.left(), area.bottom() + 14, f"Seen from the top, scale {scale:g}:1", 3, GREY)
    x, y = 190.0, MARGIN + 18
    y = paper.table(x, y, [38, 56], [("Board", ""), *facts(board)])
    rows = [("Mark", "Drill", "Plated", "Count")]
    rows += [(m, f"{d * NM:.3f} mm", "Yes" if plated else "No", str(n)) for m, d, plated, n in drill_table(board)]
    limit = int((PAGE[1] - MARGIN - y - 16) / 5.25)
    if len(rows) > limit:
        rows = [*rows[: limit - 1], ("…", f"{len(rows) - limit + 1} more", "", "")]
    paper.table(x, y + 6, [16, 30, 24, 24], rows)
    white = QColor("white")
    for fab in board_layers(board):
        if fab is Fab.PROFILE and not board.outline:
            continue
        art = layer_art(board, fab)
        if art.empty:
            continue
        paper.page(fab.label)
        room = QRectF(MARGIN, MARGIN + 14, PAGE[0] - 2 * MARGIN, PAGE[1] - 2 * MARGIN - 28)
        view, scale = paper.board_view(box, room)
        p.save()
        p.setTransform(view, True)
        draw_art(p, art, COLORS[fab.file_name.split("_")[1]], white)
        _outline(p, board, scale, 0.15)
        p.restore()
        kind = ", openings are shown filled" if fab.polarity == "Negative" else ""
        paper.text(MARGIN, PAGE[1] - MARGIN - 7, f"Seen from the top, scale {scale:g}:1{kind}", 3, GREY)
    return paper.finish()


def _dimensions(paper: _Paper, view: QTransform, box: BBox) -> None:
    p = paper.p
    a = view.map(QPointF(box[0] * NM, box[1] * NM))
    b = view.map(QPointF(box[2] * NM, box[3] * NM))
    p.setPen(QPen(GREY, 0.15))
    y, x = max(a.y(), b.y()) + 6, min(a.x(), b.x()) - 6
    p.drawLine(QPointF(a.x(), y), QPointF(b.x(), y))
    p.drawLine(QPointF(x, a.y()), QPointF(x, b.y()))
    for corner_x in (a.x(), b.x()):
        p.drawLine(QPointF(corner_x, y - 4.5), QPointF(corner_x, y + 1.5))
    for corner_y in (a.y(), b.y()):
        p.drawLine(QPointF(x - 1.5, corner_y), QPointF(x + 4.5, corner_y))
    middle = Qt.AlignmentFlag.AlignHCenter
    paper.text((a.x() + b.x()) / 2, y + 3, f"{(box[2] - box[0]) * NM:g} mm", 3.2, INK, middle)
    p.save()
    p.translate(x - 3, (a.y() + b.y()) / 2)
    p.rotate(-90)
    paper.text(0, 0, f"{(box[3] - box[1]) * NM:g} mm", 3.2, INK, middle)
    p.restore()


def assembly_pdf(project: Project, name: str, now: datetime) -> bytes:
    """Where every part goes, for each side, and the parts list."""
    board = project.board
    paper = _Paper(project, name, "Assembly", now)
    for side in SIDES:
        parts = [c for c in board.components if c.side is side]
        if parts or side is Layer.TOP:
            _assembly_side(paper, board, side, parts)
    lines = parts_list(board, project.schematic)
    columns = [14.0, 60, 40, 62, 97]
    head = ("Count", "References", "Value", "Footprint", "Details")
    rows: list[tuple[str, ...]] = []
    for line in lines:
        first, *more = paper.wrapped(list(line.refs), columns[1] - 3, 3.0)
        details = ", ".join(f"{k}: {v}" for k, v in line.properties.items())
        rows.append((str(len(line.refs)), first, line.value or "Not given", line.footprint, details))
        rows += [("", refs, "", "", "") for refs in more]
    per_page = 29
    for start in range(0, len(rows), per_page):
        paper.page("Parts list")
        paper.table(MARGIN, MARGIN + 18, columns, [head, *rows[start : start + per_page]])
    return paper.finish()


def _assembly_side(paper: _Paper, board: Board, side: Layer, parts: list[Component]) -> None:
    paper.page(f"Assembly, {side.value} side")
    p = paper.p
    room = QRectF(MARGIN, MARGIN + 14, PAGE[0] - 2 * MARGIN, PAGE[1] - 2 * MARGIN - 28)
    view, scale = paper.board_view(_area(board), room, mirrored=side is Layer.BOTTOM)
    p.save()
    p.setTransform(view, True)
    _outline(p, board, scale)
    for comp in parts:
        for pad in board.pads(comp):
            if pad.kind is PadKind.HOLE:
                p.setPen(QPen(GREY, 0.12 / scale))
                p.drawEllipse(QPointF(pad.center[0] * NM, pad.center[1] * NM), *[pad.drill / 2 * NM] * 2)
            else:
                p.fillPath(shape_path(pad.shape), PALE)
    p.setBrush(Qt.BrushStyle.NoBrush)
    for comp in parts:
        pen = QPen(INK, 0.15)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        p.setPen(pen)
        for stroke in board.silk(comp):
            a, b = stroke.points[0], stroke.points[-1]
            p.drawLine(QPointF(a[0] * NM, a[1] * NM), QPointF(b[0] * NM, b[1] * NM))
        if not comp.footprint.silk:
            p.drawPolygon(polygon(comp.courtyard()))
    for text in board.texts:
        if text.side is side:
            pen = QPen(GREY, text.thickness * NM)
            pen.setCapStyle(Qt.PenCapStyle.RoundCap)
            p.setPen(pen)
            p.drawPath(strokes_path(text.strokes()))
    p.restore()
    for comp in sorted(parts, key=lambda c: natural_key(c.ref)):
        if not is_part(comp):
            continue
        x0, y0, x1, y1 = bbox_of(comp.courtyard())
        at = view.map(QPointF((x0 + x1) / 2 * NM, (y0 + y1) / 2 * NM))
        width, height = (x1 - x0) * NM * scale, (y1 - y0) * NM * scale
        size = max(1.6, min(4.0, 0.8 * width / max(paper.width(comp.ref, 1), 0.1), height * 0.5))
        _label(paper, at, comp.ref, size)
    seen = "Seen from the bottom, as you look at the turned board" if side is Layer.BOTTOM else "Seen from the top"
    paper.text(MARGIN, PAGE[1] - MARGIN - 7, f"{seen}, scale {scale:g}:1", 3, GREY)


def _label(paper: _Paper, at: QPointF, text: str, size: float) -> None:
    w = paper.width(text, size, True)
    paper.p.fillRect(
        QRectF(at.x() - w / 2 - 0.3, at.y() - size * 0.55, w + 0.6, size * 1.1), QColor(255, 255, 255, 215)
    )
    paper.text(at.x(), at.y(), text, size, INK, Qt.AlignmentFlag.AlignHCenter, bold=True)


class _OnPaper(Palette):
    """Dark lines on white, whatever theme the window has."""

    def __init__(self) -> None:
        self.theme = replace(LIGHT, sheet={**LIGHT.sheet, "paper": "#ffffff"})


def schematic_pdf(project: Project, name: str) -> bytes:
    """Every sheet of the schematic on a page of its own, which is as large as the sheet."""
    design = project.schematic
    netlist = build_netlist(design)
    renderer = SheetRenderer(_OnPaper())
    data = QByteArray()
    buffer = QBuffer(data)
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QPdfWriter(buffer)
    writer.setResolution(600)
    writer.setTitle(f"{name}: Schematic")
    writer.setCreator(f"{APP_NAME} {__version__}")
    p: QPainter | None = None
    for number, page in enumerate(design.sheets, 1):
        here = design.on(page.id)
        box = here.bbox()
        width, height = sheet_for(box[2], box[3]) if box else SHEETS[0]
        writer.setPageSize(QPageSize(QSizeF(height * NM, width * NM), QPageSize.Unit.Millimeter))
        writer.setPageOrientation(QPageLayout.Orientation.Landscape)
        writer.setPageMargins(QMarginsF(0, 0, 0, 0))
        if p is None:
            p = QPainter(writer)
        else:
            writer.newPage()
        view = View()
        view.scale = writer.resolution() / 25.4
        view.x, view.y = 0, height * NM * view.scale
        several = f"{page.name}   Sheet {number} of {len(design.sheets)}" if len(design.sheets) > 1 else ""
        size = round(width * NM * view.scale), round(height * NM * view.scale)
        renderer.draw_sheet(p, view, project.board.info, name, *size, box, several, grid=False)
        renderer.draw_objects(p, view, here.objects.values())
        for where, dot in netlist.dots:
            if where == page.id:
                renderer.dot(p, view, dot, renderer.color("wire"))
        for label, text in sheet_links(design, netlist, page.id):
            renderer.link(p, view, label, text)
    assert p
    p.end()
    buffer.close()
    return bytes(data.data())


DOCUMENTS: dict[str, Callable[[Project, str, datetime], bytes]] = {
    "fabrication": fabrication_pdf,
    "assembly": assembly_pdf,
}
