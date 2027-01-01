"""What the main window expects from the PCB and schematic workspaces."""

from __future__ import annotations

from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from PySide6.QtCore import QObject
from PySide6.QtGui import QAction
from PySide6.QtWidgets import QDockWidget, QMenu, QToolBar, QWidget

from ..core.document import Document
from .base_canvas import BaseCanvas

if TYPE_CHECKING:
    from .main_window import MainWindow


class Workspace(QObject):
    """One way of editing the project: a canvas with its panels, actions and toolbars.

    The window sends shared commands such as rotate or delete to the active
    workspace. Actions that belong to one workspace are disabled while the
    other is active, so both may use the same keys.
    """

    key = ""
    title = ""
    rotate_label = "Rotate"
    flip_label = "Flip"

    canvas: BaseCanvas
    area: QWidget  # what the tab of the workspace shows: the canvas, and what belongs right beside it
    explorer: QWidget
    library: Any
    properties: QWidget
    messages: Any

    def __init__(self, window: MainWindow) -> None:
        super().__init__(window)
        self.window = window
        self.state = window.state
        self.actions: list[QAction] = []
        self.menus: list[QMenu] = []
        self.bars: list[QToolBar | QDockWidget] = []
        self._shown: dict[int, bool] = {}

    # -- set-up -----------------------------------------------------------

    def action(self, key: str, text: str, slot: Callable[[], object], *args, **kwargs) -> QAction:
        action = self.window.add_action(key, text, slot, *args, **kwargs)
        self.actions.append(action)
        return action

    def remember_bars(self) -> None:
        """Take the present visibility of the toolbars and panels as the user's choice."""
        self._shown = {id(bar): not bar.isHidden() for bar in self.bars}

    def show_bars(self) -> None:
        for bar in self.bars:
            bar.setVisible(self._shown.get(id(bar), True))

    def set_active(self, on: bool) -> None:
        for action in self.actions:
            action.setEnabled(on)
        for menu in self.menus:
            menu.menuAction().setVisible(on)
        if on:
            self.show_bars()
        else:
            self.canvas.tool.cancel()
            for bar in self.bars:
                bar.hide()

    # -- shared commands --------------------------------------------------

    @property
    def doc(self) -> Document:
        raise NotImplementedError

    @property
    def model(self) -> Any:
        """Holds the selection and carries out edits."""
        return self.canvas.model

    def tool_takes(self, name: str) -> bool:
        taken = self.canvas.tool.command(name)
        if taken:
            self.canvas.update()
        return taken

    def undo(self) -> None:
        if not self.tool_takes("undo"):
            self.model.undo()

    def redo(self) -> None:
        if not self.tool_takes("redo"):
            self.model.redo()

    def focus_library(self) -> None:
        dock = self.window.docks["library"]
        dock.show()
        dock.raise_()
        self.library.search.setFocus()
        self.library.search.selectAll()

    def refresh(self) -> None: ...
    def rotate(self, degrees: int) -> None: ...
    def flip(self) -> None: ...
    def delete(self) -> None: ...
    def duplicate(self) -> None: ...
    def nudge(self, x: int, y: int) -> None: ...
    def select_all(self) -> None: ...
    def invert_selection(self) -> None: ...
    def select_net(self) -> None: ...
    def toggle_highlight(self) -> None: ...
    def zoom_selection(self) -> None: ...

    def counts(self) -> str:
        """Short summary of open problems for the status bar."""
        return ""


__all__ = ["Workspace"]
