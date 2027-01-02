"""The small picture in the corner of the 3D view that shows only the selected part."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtWidgets import QFrame, QLabel, QVBoxLayout

from ..core.meshes import Mesh
from ..core.model import Component
from ..core.output_settings import OutputSettings
from .view3d import Scene, View3D, part_scene

MARGIN = 10


class PartPreview(QFrame):
    """Lies over the lower right corner of a 3D view and turns together with it."""

    def __init__(self, over: View3D) -> None:
        super().__init__(over)
        self.over = over
        self.setFrameShape(QFrame.Shape.StyledPanel)
        self.setAutoFillBackground(True)
        self.setCursor(Qt.CursorShape.ArrowCursor)
        self.title = QLabel()
        self.title.setMinimumWidth(1)
        self.view = View3D()
        self.view.setMinimumSize(60, 60)
        self.view.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.view.setToolTip("Only the selected part. Drag to turn, wheel to zoom, double-click to fit")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(4, 4, 4, 4)
        layout.setSpacing(2)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.title)
        self._shown: tuple[str, str] | None = None
        self._text = ""
        self._made_for: tuple | None = None
        self._mesh: Mesh | None = None
        self._scene = Scene()
        self.view.turned.connect(lambda: over.turn_like(self.view))
        over.turned.connect(lambda: self.view.turn_like(over))
        over.installEventFilter(self)
        self.hide()

    def show_part(
        self, part: Component, text: str, mesh: Mesh, unknown: bool, like: View3D, output: OutputSettings
    ) -> None:
        metal = like.appearance.shows_metal
        # Drawing the piece of board takes a moment, so it is done only for something new.
        look = (part.footprint, part.rotation, part.side, unknown, output.mask_color, output.pad_finish, metal)
        if look != self._made_for or mesh is not self._mesh:
            self._made_for, self._mesh = look, mesh
            self._scene = part_scene(part.footprint, mesh, part.rotation, part.side, unknown, output, metal)
        self.view.set_look(like.appearance)
        self.view.background = like.background
        new = (part.id, part.footprint.name) != self._shown or self.isHidden()
        self._shown = (part.id, part.footprint.name)
        self._text = text
        if self.view.scene is not self._scene:
            self.view.set_scene(self._scene)
        self._arrange()
        self.show()
        self.raise_()
        if new:
            self.view.turn_like(like)
            self.view.fit()

    def _arrange(self) -> None:
        side = max(130, min(240, round(0.36 * min(self.over.width(), self.over.height()))))
        self.setGeometry(self.over.width() - side - MARGIN, self.over.height() - side - MARGIN, side, side)
        metrics = self.title.fontMetrics()
        self.title.setText(metrics.elidedText(self._text, Qt.TextElideMode.ElideRight, side - 12))
        self.title.setToolTip(self._text)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.Resize and not self.isHidden():
            self._arrange()
        return super().eventFilter(watched, event)

    def mousePressEvent(self, event) -> None:
        event.accept()  # not a click on the board behind it
