"""Colours, application style and toolbar icons."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass

from PySide6.QtCore import QPointF, QRectF, QSettings, Qt
from PySide6.QtGui import QColor, QIcon, QPainter, QPainterPath, QPalette, QPen, QPixmap, QPolygonF
from PySide6.QtWidgets import QApplication

from ..core.model import Layer


@dataclass(frozen=True)
class Theme:
    name: str
    window: str
    panel: str
    field: str
    text: str
    muted: str
    border: str
    accent: str
    accent_text: str
    error: str
    warning: str
    success: str
    canvas: str
    board: str
    grid: str
    selection: str
    layers: dict[str, str]
    inner: tuple[str, ...]  # inner copper layers, used in turn
    sheet: dict[str, str]  # schematic colours


DARK = Theme(
    name="dark",
    window="#1b1f27",
    panel="#222732",
    field="#161a21",
    text="#dfe4ec",
    muted="#8e98a8",
    border="#343b48",
    accent="#e08a3c",
    accent_text="#14171c",
    error="#ff6b6b",
    warning="#f0b429",
    success="#5fc98b",
    canvas="#0f1217",
    board="#171d25",
    grid="#2b3340",
    selection="#ffffff",
    layers={
        "top": "#d9474b",
        "bottom": "#3f7fe0",
        "through": "#cfa24a",
        "zones": "#5fae78",
        "silk_top": "#e9e6d8",
        "silk_bottom": "#7fb5aa",
        "text": "#c9d1dc",
        "courtyard": "#8a6fd1",
        "outline": "#f0cf5b",
        "rats": "#7fd6e8",
        "markers": "#ff6b6b",
        "grid": "#2b3340",
    },
    inner=("#c46fd6", "#8fc04f", "#e2823c", "#2fb3a6", "#e678a0", "#a9a23c", "#8c94f2", "#b98a68"),
    sheet={
        "paper": "#141920",
        "frame": "#3d4757",
        "body": "#e0a35c",
        "fill": "#1d242e",
        "pin": "#c9d1dc",
        "text": "#dfe4ec",
        "name": "#8fc7d8",
        "wire": "#58c98b",
        "label": "#e9e08a",
        "power": "#e87f7f",
        "mark": "#8fa3ff",
    },
)
LIGHT = Theme(
    name="light",
    window="#eef0f3",
    panel="#f9fafb",
    field="#ffffff",
    text="#1d232c",
    muted="#667080",
    border="#cfd5dd",
    accent="#b85f14",
    accent_text="#ffffff",
    error="#c62828",
    warning="#a86400",
    success="#1f7a43",
    canvas="#dfe3e8",
    board="#fbfcfd",
    grid="#d3d9e0",
    selection="#111111",
    layers={
        "top": "#c8323a",
        "bottom": "#2563c4",
        "through": "#a87a1c",
        "zones": "#2f7d4a",
        "silk_top": "#4b5563",
        "silk_bottom": "#3d8479",
        "text": "#2f3947",
        "courtyard": "#7453c4",
        "outline": "#8a6d00",
        "rats": "#0a7f96",
        "markers": "#c62828",
        "grid": "#d3d9e0",
    },
    inner=("#9b3bb0", "#5a8a1e", "#b8540f", "#0f7f74", "#b83a69", "#77700f", "#4f57c9", "#855735"),
    sheet={
        "paper": "#fdfdfb",
        "frame": "#a9b2be",
        "body": "#9a4b12",
        "fill": "#fff8e6",
        "pin": "#39424f",
        "text": "#1d232c",
        "name": "#1b6f86",
        "wire": "#157a45",
        "label": "#7a6400",
        "power": "#b32626",
        "mark": "#3b4fc4",
    },
)
THEMES = {"dark": DARK, "light": LIGHT}


class Palette:
    """The active theme plus the user's own layer colours."""

    def __init__(self, settings: QSettings) -> None:
        self.settings = settings
        self.theme = THEMES.get(str(settings.value("theme", "dark")), DARK)

    def set_theme(self, name: str) -> None:
        self.theme = THEMES[name]
        self.settings.setValue("theme", name)

    def _key(self, layer: str) -> str:
        return f"colors/{self.theme.name}/{layer}"

    def layer(self, layer: str) -> QColor:
        custom = QColor(str(self.settings.value(self._key(layer), "")))
        if custom.isValid():
            return custom
        if layer in self.theme.layers:
            return QColor(self.theme.layers[layer])
        return QColor(self.theme.inner[(Layer(layer).number - 1) % len(self.theme.inner)])

    def set_layer(self, layer: str, color: QColor | None) -> None:
        if color is None:
            self.settings.remove(self._key(layer))
        else:
            self.settings.setValue(self._key(layer), color.name())


def apply_style(app: QApplication, theme: Theme) -> None:
    from .chat import style as chat_style

    if not app.property("fusion"):  # once, because every widget is made ready again for a new style
        app.setStyle("Fusion")
        app.setProperty("fusion", True)
    # Windows gives panel titles a larger font than the space Qt reserves for them.
    app.setFont(app.font(), "QDockWidgetTitle")
    pal = QPalette()
    roles = {
        QPalette.ColorRole.Window: theme.window,
        QPalette.ColorRole.WindowText: theme.text,
        QPalette.ColorRole.Base: theme.field,
        QPalette.ColorRole.AlternateBase: theme.panel,
        QPalette.ColorRole.Text: theme.text,
        QPalette.ColorRole.Button: theme.panel,
        QPalette.ColorRole.ButtonText: theme.text,
        QPalette.ColorRole.ToolTipBase: theme.panel,
        QPalette.ColorRole.ToolTipText: theme.text,
        QPalette.ColorRole.Highlight: theme.accent,
        QPalette.ColorRole.HighlightedText: theme.accent_text,
        QPalette.ColorRole.PlaceholderText: theme.muted,
        QPalette.ColorRole.Link: theme.accent,
        QPalette.ColorRole.Mid: theme.border,
    }
    for role, color in roles.items():
        pal.setColor(role, QColor(color))
    for role in (QPalette.ColorRole.Text, QPalette.ColorRole.ButtonText, QPalette.ColorRole.WindowText):
        pal.setColor(QPalette.ColorGroup.Disabled, role, QColor(theme.muted))
    app.setPalette(pal)
    app.setStyleSheet(
        f"""
        QToolBar {{ background: {theme.panel}; border: none; border-bottom: 1px solid {theme.border}; spacing: 3px; padding: 3px; }}
        QToolButton {{ border: 1px solid transparent; border-radius: 4px; padding: 3px; }}
        QToolButton:hover {{ background: {theme.border}; }}
        QToolButton:checked {{ background: {theme.border}; border-color: {theme.accent}; }}
        QToolBar::separator {{ background: {theme.border}; width: 1px; margin: 4px 5px; }}
        QMenuBar {{ background: {theme.panel}; }}
        QStatusBar {{ background: {theme.panel}; border-top: 1px solid {theme.border}; }}
        QStatusBar::item {{ border: none; }}
        QHeaderView::section {{ background: {theme.panel}; color: {theme.muted}; border: none; padding: 4px 6px;
                                border-bottom: 1px solid {theme.border}; }}
        QTreeView, QTableView {{ border: none; }}
        QTreeView::indicator, QListView::indicator, QTableView::indicator {{ width: 12px; height: 12px; border: 1px solid {theme.muted}; border-radius: 3px; }}
        QTreeView::indicator:checked {{ background: {theme.muted}; }}
        QListView::indicator:checked, QTableView::indicator:checked {{ background: {theme.text}; }}
        QListView::indicator:selected, QTableView::indicator:selected {{ border-color: {theme.window}; }}
        QListView::indicator:checked:selected, QTableView::indicator:checked:selected {{ background: {theme.window}; }}
        QLineEdit[invalid="true"] {{ border: 1px solid {theme.error}; }}
        QMainWindow::separator {{ background: {theme.border}; width: 6px; height: 6px; }}
        QMainWindow::separator:hover {{ background: {theme.accent}; }}
        QSplitter::handle {{ background: {theme.border}; border-radius: 2px; }}
        QSplitter::handle:vertical {{ margin: 2px 0; }}
        QSplitter::handle:horizontal {{ margin: 0 2px; }}
        QSplitter::handle:hover {{ background: {theme.accent}; }}
        QLabel[role="muted"] {{ color: {theme.muted}; }}
        QLabel[role="error"] {{ color: {theme.error}; }}
        QLabel[role="heading"] {{ font-weight: 600; }}
    """
        + chat_style(theme)
    )


# -- icons ---------------------------------------------------------------------


def _lines(*points: tuple[float, float]) -> Callable[[QPainter], None]:
    return lambda p: p.drawPolyline(QPolygonF([QPointF(*q) for q in points]))


def _all(*parts: Callable[[QPainter], None]) -> Callable[[QPainter], None]:
    def draw(p: QPainter) -> None:
        for part in parts:
            part(p)

    return draw


def _circle(x: float, y: float, r: float, filled: bool = False) -> Callable[[QPainter], None]:
    def draw(p: QPainter) -> None:
        p.save()
        if filled:
            p.setBrush(p.pen().color())
        p.drawEllipse(QPointF(x, y), r, r)
        p.restore()

    return draw


def _rect(x: float, y: float, w: float, h: float) -> Callable[[QPainter], None]:
    return lambda p: p.drawRoundedRect(QRectF(x, y, w, h), 1.5, 1.5)


def _arc(x: float, y: float, r: float, start: float, span: float) -> Callable[[QPainter], None]:
    return lambda p: p.drawArc(QRectF(x - r, y - r, 2 * r, 2 * r), int(start * 16), int(span * 16))


def _arrow(tip: tuple[float, float], angle: float, size: float = 4) -> Callable[[QPainter], None]:
    a, b = math.radians(angle + 145), math.radians(angle - 145)
    return _lines(
        (tip[0] + size * math.cos(a), tip[1] - size * math.sin(a)),
        tip,
        (tip[0] + size * math.cos(b), tip[1] - size * math.sin(b)),
    )


# Drawn on a 24 x 24 grid with Y pointing down.
ICONS: dict[str, Callable[[QPainter], None]] = {
    "new": _all(_lines((6, 3), (14, 3), (18, 7), (18, 21), (6, 21), (6, 3)), _lines((14, 3), (14, 7), (18, 7))),
    "open": _lines((3, 19), (3, 5), (9, 5), (11, 8), (19, 8), (19, 11), (6, 11), (3, 19), (18, 19), (21, 11), (19, 11)),
    "save": _all(_rect(4, 4, 16, 16), _rect(8, 13, 8, 7), _lines((8, 4), (8, 9), (15, 9), (15, 4))),
    "export": _all(
        _lines((9, 4), (4, 4), (4, 20), (20, 20), (20, 15)), _lines((10, 14), (20, 4)), _arrow((20.5, 3.5), 45)
    ),
    "assistant": _all(
        _lines((4, 4), (20, 4), (20, 16), (12, 16), (7, 20.5), (7, 16), (4, 16), (4, 4)),
        _lines((8, 8.5), (16, 8.5)),
        _lines((8, 12), (13, 12)),
    ),
    "view3d": _all(
        _lines((12, 3), (20, 7), (20, 16), (12, 21), (4, 16), (4, 7), (12, 3)),
        _lines((4, 7), (12, 11.5), (20, 7)),
        _lines((12, 11.5), (12, 21)),
    ),
    "layers": _all(
        _lines((12, 3), (21, 8), (12, 13), (3, 8), (12, 3)),
        _lines((3, 12), (12, 17), (21, 12)),
        _lines((3, 16), (12, 21), (21, 16)),
    ),
    "focus": _all(
        _lines((12, 3), (21, 8), (12, 13), (3, 8), (12, 3)),
        _lines((4, 13.5), (6, 14.6)),
        _lines((18, 14.6), (20, 13.5)),
        _lines((9, 16.3), (12, 18), (15, 16.3)),
    ),
    "calculator": _all(
        _rect(5, 3, 14, 18),
        _rect(8, 6, 8, 3.5),
        *(_circle(x, y, 0.9, True) for x in (8.8, 12, 15.2) for y in (13, 16.8)),
    ),
    "simulation": _all(
        _lines((3, 4), (3, 20), (21, 20)),
        _arc(8.5, 12, 3.5, 0, 180),
        _arc(15.5, 12, 3.5, 180, 180),
        _lines((5, 12), (5, 14)),
        _lines((19, 12), (19, 10)),
    ),
    "probe": _all(
        _lines((3, 21), (9, 15)), _lines((8, 12), (12, 16), (20, 8), (16, 4), (8, 12)), _lines((14, 6), (18, 10))
    ),
    "run": _lines((7, 4), (19, 12), (7, 20), (7, 4)),
    "arrange": _all(_rect(3, 3, 8, 8), _rect(14, 3, 7, 5), _rect(14, 11, 7, 10), _rect(3, 14, 8, 7)),
    "autoroute": _all(
        _circle(4.5, 19.5, 1.8),
        _lines((6, 18), (10, 14), (10, 8), (14, 4), (20, 4)),
        _lines((18, 13), (18, 21)),
        _lines((14, 17), (22, 17)),
    ),
    "pair": _all(
        _lines((2, 14), (8, 14), (15, 7), (22, 7)),
        _lines((2, 19), (10, 19), (17, 12), (22, 12)),
        _lines((3, 8), (7, 8)),
        _lines((5, 6), (5, 10)),
        _lines((18, 18), (22, 18)),
    ),
    "lengths": _all(
        _lines((2, 5), (22, 5)),
        _lines((2, 19), (5, 19), (5, 11), (9, 11), (9, 19), (14, 19), (14, 11), (18, 11), (18, 19), (22, 19)),
    ),
    "undo": _all(_arc(13, 13, 6, -90, 220), _arrow((6.5, 10.5), 245)),
    "redo": _all(_arc(11, 13, 6, 50, 220), _arrow((17.5, 10.5), 295)),
    "select": _lines((6, 3), (6, 18), (10, 14.5), (12.5, 20.5), (15, 19.5), (12.5, 13.5), (17.5, 13.5), (6, 3)),
    "route": _all(_circle(5, 18, 2.2), _lines((7, 16.5), (12, 11.5), (12, 8), (16.5, 5.5)), _circle(18.5, 5, 2.2)),
    "go_around": _all(
        _rect(9, 11, 6, 6), _lines((2, 14), (5, 14), (5, 10), (8, 6.5), (16, 6.5), (19, 10), (19, 14), (22, 14))
    ),
    "via": _all(_circle(12, 12, 8), _circle(12, 12, 3.4)),
    "connect": _all(
        _circle(5, 6, 2.2, True),
        _circle(19, 18, 2.2, True),
        _lines((8, 8.5), (10, 10.2)),
        _lines((11.2, 11.2), (13.2, 12.9)),
        _lines((14.4, 13.9), (16.4, 15.6)),
    ),
    "text": _all(_lines((5, 8), (5, 5), (19, 5), (19, 8)), _lines((12, 5), (12, 19)), _lines((9, 19), (15, 19))),
    "zone": _all(
        _lines((3, 5), (21, 5), (21, 19), (3, 19), (3, 5)),
        _lines((3, 12), (10, 5)),
        _lines((3, 19), (17, 5)),
        _lines((10, 19), (21, 8)),
        _lines((17, 19), (21, 15)),
    ),
    "outline_rect": _all(
        _lines((4, 6), (20, 6), (20, 18), (4, 18), (4, 6)), _circle(4, 6, 1.6, True), _circle(20, 18, 1.6, True)
    ),
    "outline_polygon": _all(
        _lines((4, 9), (12, 3), (20, 8), (17, 20), (6, 19), (4, 9)),
        _circle(12, 3, 1.6, True),
        _circle(17, 20, 1.6, True),
        _circle(4, 9, 1.6, True),
    ),
    "outline_circle": _all(_circle(12, 12, 8.5), _circle(20.5, 12, 1.6, True)),
    "cutout_rect": _all(_rect(2.5, 4, 19, 16), _lines((7, 9), (17, 9), (17, 15), (7, 15), (7, 9))),
    "cutout_circle": _all(_rect(2.5, 4, 19, 16), _circle(12, 12, 4)),
    "cutout_slot": _all(
        _rect(2.5, 4, 19, 16),
        _arc(8.5, 12, 2.2, 90, 180),
        _arc(15.5, 12, 2.2, 270, 180),
        _lines((8.5, 9.8), (15.5, 9.8)),
        _lines((8.5, 14.2), (15.5, 14.2)),
    ),
    "cutout_polygon": _all(_rect(2.5, 4, 19, 16), _lines((7, 15), (9, 8.5), (16, 9.5), (17, 15.5), (12, 13), (7, 15))),
    "pad": _all(_rect(3, 8, 18, 8), _circle(12, 12, 2.2)),
    "rect": _rect(4, 6, 16, 12),
    "pin": _all(_circle(4, 12, 2), _lines((6, 12), (14, 12)), _lines((21, 5), (14, 5), (14, 19), (21, 19))),
    "line": _all(_lines((4, 19), (10, 8), (20, 5)), _circle(4, 19, 1.6, True), _circle(20, 5, 1.6, True)),
    "circle": _circle(12, 12, 8),
    "arc": _all(_arc(12, 17, 9, 0, 180), _circle(3, 17, 1.6, True), _circle(21, 17, 1.6, True)),
    "repeat": _all(_rect(2, 9, 4.5, 6), _rect(9.75, 9, 4.5, 6), _rect(17.5, 9, 4.5, 6)),
    "wire": _all(_circle(4, 18, 2, True), _lines((4, 18), (12, 18), (12, 6), (20, 6)), _circle(20, 6, 2, True)),
    "label": _all(_lines((3, 12), (8, 7), (21, 7), (21, 17), (8, 17), (3, 12)), _circle(8.5, 12, 1.2, True)),
    "junction": _all(_lines((3, 12), (21, 12)), _lines((12, 3), (12, 21)), _circle(12, 12, 3.2, True)),
    "no_connect": _all(_lines((6, 6), (18, 18)), _lines((18, 6), (6, 18))),
    "power": _all(
        _lines((12, 3), (12, 11)), _lines((4, 11), (20, 11)), _lines((7, 15), (17, 15)), _lines((10, 19), (14, 19))
    ),
    "symbol": _all(_lines((3, 12), (7, 12)), _rect(7, 8, 10, 8), _lines((17, 12), (21, 12))),
    "annotate": _all(_rect(4, 13, 16, 7), _lines((9, 4), (11, 3), (11, 10)), _lines((9, 10), (13, 10))),
    "update_pcb": _all(
        _rect(3, 4, 9, 7), _rect(12, 14, 9, 6), _lines((16.5, 4.5), (16.5, 11)), _arrow((16.5, 12), 270)
    ),
    "drc": _all(
        _rect(3, 4, 13, 13), _lines((6, 10), (9, 13), (13, 7)), _lines((17, 17), (21, 21)), _lines((19, 14), (19, 19))
    ),
    "rules": _all(
        _lines((4, 7), (6, 9), (9, 4)),
        _lines((12, 7), (20, 7)),
        _lines((4, 17), (6, 19), (9, 14)),
        _lines((12, 17), (20, 17)),
    ),
    "measure": _all(
        _lines((3, 16), (16, 3), (21, 8), (8, 21), (3, 16)),
        _lines((7, 12), (9.5, 14.5)),
        _lines((10, 9), (12.5, 11.5)),
        _lines((13, 6), (15.5, 8.5)),
    ),
    "rotate": _all(_arc(12, 13, 7, 60, 290), _arrow((8.7, 6.7), 25, 4.5)),
    "flip": _all(
        _lines((12, 3), (12, 21)),
        _lines((9, 7), (3, 17), (9, 17), (9, 7)),
        _lines((15, 7), (21, 17), (15, 17), (15, 7)),
    ),
    "delete": _all(
        _lines((4, 7), (20, 7)), _lines((9, 7), (9, 4), (15, 4), (15, 7)), _lines((6, 7), (7, 20), (17, 20), (18, 7))
    ),
    "fit": _all(
        _lines((4, 9), (4, 4), (9, 4)),
        _lines((15, 4), (20, 4), (20, 9)),
        _lines((20, 15), (20, 20), (15, 20)),
        _lines((9, 20), (4, 20), (4, 15)),
        _rect(9, 9, 6, 6),
    ),
    "zoom_in": _all(
        _circle(10, 10, 6), _lines((14.5, 14.5), (20, 20)), _lines((7, 10), (13, 10)), _lines((10, 7), (10, 13))
    ),
    "zoom_out": _all(_circle(10, 10, 6), _lines((14.5, 14.5), (20, 20)), _lines((7, 10), (13, 10))),
    "snap": _all(
        _lines((4, 4), (4, 20)),
        _lines((12, 4), (12, 20)),
        _lines((20, 4), (20, 20)),
        _lines((4, 4), (20, 4)),
        _lines((4, 12), (20, 12)),
        _lines((4, 20), (20, 20)),
        _circle(12, 12, 2.4, True),
    ),
}


def icon(name: str, theme: Theme, color: str = "") -> QIcon:
    """``color`` replaces the colour of the theme's text."""
    from .chat_icons import CHAT_ICONS

    draw = ICONS.get(name) or CHAT_ICONS[name]
    result = QIcon()
    for mode, tone in ((QIcon.Mode.Normal, color or theme.text), (QIcon.Mode.Disabled, theme.muted)):
        for ratio in (1, 2):
            pixmap = QPixmap(24 * ratio, 24 * ratio)
            pixmap.setDevicePixelRatio(ratio)
            pixmap.fill(Qt.GlobalColor.transparent)
            p = QPainter(pixmap)
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            if mode is QIcon.Mode.Disabled:
                p.setOpacity(0.5)
            p.setPen(QPen(QColor(tone), 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
            draw(p)
            p.end()
            result.addPixmap(pixmap, mode)
    return result


def app_icon() -> QIcon:
    result = QIcon()
    for size in (16, 24, 32, 48, 64, 128, 256):
        pixmap = QPixmap(size, size)
        pixmap.fill(Qt.GlobalColor.transparent)
        p = QPainter(pixmap)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.scale(size / 64, size / 64)
        path = QPainterPath()
        path.addRoundedRect(QRectF(2, 2, 60, 60), 12, 12)
        p.fillPath(path, QColor("#1f4d3f"))
        pen = QPen(QColor("#e0a050"), 6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        p.setPen(pen)
        p.drawPolyline(QPolygonF([QPointF(17, 47), QPointF(17, 33), QPointF(33, 17), QPointF(47, 17)]))
        p.setBrush(QColor("#1f4d3f"))
        p.drawEllipse(QPointF(17, 47), 6, 6)
        p.drawEllipse(QPointF(47, 17), 6, 6)
        p.end()
        result.addPixmap(pixmap)
    return result
