"""Fits the board edge to the parts, with a picture of the result before anything changes."""

from __future__ import annotations

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QVBoxLayout,
    QWidget,
)

from ..core.fitting import Fit, fit_board, fit_changes
from ..core.geometry import bbox_of
from ..core.model import Changes
from ..core.units import mm
from .ai_dialogs import BoardPicture
from .state import AppState
from .theme import Palette


class FitBoardDialog(QDialog):
    """Asks how closely the board edge follows the parts."""

    def __init__(self, state: AppState, colors: Palette, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Fit board to the parts")
        self.state = state
        self.fit: Fit | None = None
        outline = state.board.outline
        radius = max(outline.radius_list) if outline and not outline.is_circle else mm(2)
        self.kind = QComboBox()
        self.kind.addItems(["Follow the parts and cut away empty areas", "Rectangle around everything"])
        self.margin = QLineEdit(state.fmt(mm(2)))
        self.margin.setToolTip("The distance from parts, traces and cut-outs to the new board edge")
        self.radius = QLineEdit(state.fmt(radius))
        self.smallest = QLineEdit(state.fmt(mm(5)))
        self.smallest.setToolTip("Smaller empty areas stay, and no part of the board gets narrower than this")
        self.before = BoardPicture(colors, state.board, (), "Now")
        self.after = BoardPicture(colors, state.board, (), "Fitted")
        self.note = QLabel(wordWrap=True)
        hint = QLabel(
            "Parts and traces stay where they are. Traces and mounting holes far out keep board around them, so move"
            " or delete them first to save more.",
            wordWrap=True,
        )
        hint.setProperty("role", "muted")
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        self.form = QFormLayout()
        self.form.addRow("Shape", self.kind)
        self.form.addRow("Distance to the parts", self.margin)
        self.form.addRow("Corner radius", self.radius)
        self.form.addRow("Smallest cut", self.smallest)
        pictures = QHBoxLayout()
        pictures.addWidget(self.before, 1)
        pictures.addWidget(self.after, 1)
        layout = QVBoxLayout(self)
        layout.addLayout(self.form)
        layout.addLayout(pictures, 1)
        layout.addWidget(self.note)
        layout.addWidget(hint)
        layout.addWidget(self.buttons)
        self.resize(820, 560)
        # The picture fills the copper zones again, so it waits until the typing stops.
        self.timer = QTimer(self, singleShot=True, interval=300)
        self.timer.timeout.connect(self.refresh)
        self.kind.currentIndexChanged.connect(self.refresh)
        for edit in (self.margin, self.radius, self.smallest):
            edit.textChanged.connect(self._typed)
        self.refresh()

    def _typed(self) -> None:
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(False)
        self.timer.start()

    def changes(self) -> Changes:
        follow = self.kind.currentIndex() == 0
        margin, radius, smallest = (
            self.state.parse(edit.text() or "0") for edit in (self.margin, self.radius, self.smallest)
        )
        self.fit = fit_board(self.state.board, margin, radius, smallest if follow else mm(5), follow=follow)
        return fit_changes(self.state.board, self.fit)

    def refresh(self) -> None:
        self.timer.stop()
        self.form.setRowVisible(self.smallest, self.kind.currentIndex() == 0)
        try:
            changes = self.changes()
        except ValueError as exc:
            self.fit = None
            self.note.setText(str(exc))
        else:
            assert self.fit
            after = self.state.board.snapshot()
            after.apply(changes)
            self.after.set_board(after, ())
            self.note.setText(self._told(self.fit))
        self.buttons.button(QDialogButtonBox.StandardButton.Ok).setEnabled(self.fit is not None)

    def _told(self, fit: Fit) -> str:
        x0, y0, x1, y1 = bbox_of(fit.corners)
        text = f"New size: {self.state.fmt(x1 - x0)} × {self.state.fmt(y1 - y0)}."
        if fit.before:
            share = round(100 * (fit.after / fit.before - 1))
            areas = f"{fit.before / 1e14:.1f} cm² now, {fit.after / 1e14:.1f} cm² after"
            text += (
                f" Board area: {areas} ({abs(share)}% {'less' if share < 0 else 'more'})." if share else f" {areas}."
            )
        if self.kind.currentIndex() == 0 and not fit.cuts:
            text += " There is no empty area along the sides that is large enough to cut away."
        if fit.radii and max(fit.radii) and min(fit.radii) < self.state.parse(self.radius.text() or "0"):
            text += " Some corners get a smaller radius, so that the curve does not come too close to the parts."
        return text
