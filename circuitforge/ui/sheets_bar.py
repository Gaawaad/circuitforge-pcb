"""The tabs below the schematic, one for each sheet."""

from __future__ import annotations

from typing import TYPE_CHECKING

from PySide6.QtCore import QPoint, QSignalBlocker, Qt
from PySide6.QtWidgets import QHBoxLayout, QMenu, QTabBar, QToolButton, QWidget

from .widgets import plural

if TYPE_CHECKING:
    from .sheet_workspace import SheetWorkspace


class SheetsBar(QWidget):
    """Shows a sheet with a click, renames it with a double-click and puts it elsewhere by dragging."""

    def __init__(self, workspace: SheetWorkspace) -> None:
        super().__init__()
        self.workspace, self.sheet = workspace, workspace.sheet
        self.tabs = QTabBar(movable=True, expanding=False, documentMode=True, usesScrollButtons=True)
        self.tabs.setShape(QTabBar.Shape.RoundedSouth)
        self.tabs.setDrawBase(False)
        self.tabs.setElideMode(Qt.TextElideMode.ElideRight)
        self.tabs.setAccessibleName("Sheets of the schematic")
        self.tabs.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.add = QToolButton(text="+", autoRaise=True, toolTip="Add a sheet")
        self.add.setAccessibleName("Add a sheet")
        self.add.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        row = QHBoxLayout(self)
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(4)
        row.addWidget(self.tabs)
        row.addWidget(self.add)
        row.addStretch(1)
        self.add.clicked.connect(lambda: workspace.add_sheet())
        self.tabs.currentChanged.connect(self._chosen)
        self.tabs.tabMoved.connect(lambda _a, _b: self.tabs.setProperty("moved", True))
        self.tabs.tabBarDoubleClicked.connect(self._rename)
        self.tabs.customContextMenuRequested.connect(self._menu)
        self.tabs.installEventFilter(self)
        self.sheet.sheetsChanged.connect(self.rebuild)
        self.sheet.pageChanged.connect(self._show_current)
        self.sheet.changed.connect(self._count)
        self.rebuild()

    def rebuild(self) -> None:
        with QSignalBlocker(self.tabs):
            while self.tabs.count():
                self.tabs.removeTab(0)
            for page in self.sheet.design.sheets:
                self.tabs.setTabData(self.tabs.addTab(page.name.replace("&", "&&")), page.id)
        self._show_current()
        self._count()

    def _count(self) -> None:
        for index in range(self.tabs.count()):
            key = self.tabs.tabData(index)
            count = sum(s.sheet == key for s in self.sheet.design.parts)
            name = self.sheet.design.sheet_name(key)
            self.tabs.setTabToolTip(index, f"{name}: {plural(count, 'part')}. Double-click to rename, drag to move")

    def _show_current(self) -> None:
        with QSignalBlocker(self.tabs):
            keys = [self.tabs.tabData(i) for i in range(self.tabs.count())]
            if self.sheet.page in keys:
                self.tabs.setCurrentIndex(keys.index(self.sheet.page))

    def _chosen(self, index: int) -> None:
        if index >= 0:
            self.sheet.show_page(self.tabs.tabData(index))

    def eventFilter(self, watched, event) -> bool:
        # The new order counts once the mouse lets go, so that one drag is one step to undo.
        if event.type() == event.Type.MouseButtonRelease and self.tabs.property("moved"):
            self.tabs.setProperty("moved", False)
            keys = [self.tabs.tabData(i) for i in range(self.tabs.count())]
            # The tabs finish their own work first, because this builds them anew.
            self.workspace.run_later(lambda: self.workspace.order_sheets(keys))
        return super().eventFilter(watched, event)

    def _rename(self, index: int) -> None:
        if index >= 0:
            self.workspace.rename_sheet(self.tabs.tabData(index))

    def _menu(self, at: QPoint) -> None:
        index = self.tabs.tabAt(at)
        menu = self.menu_for(self.tabs.tabData(index) if index >= 0 else None)
        menu.exec(self.tabs.mapToGlobal(at))
        menu.deleteLater()

    def menu_for(self, key: str | None) -> QMenu:
        menu, workspace = QMenu(self), self.workspace
        menu.addAction("Add a sheet…", lambda: workspace.add_sheet(key))
        if key:
            keys = [s.id for s in self.sheet.design.sheets]
            place = keys.index(key)

            def moved(by: int) -> None:
                order = [k for k in keys if k != key]
                order.insert(place + by, key)
                workspace.order_sheets(order)

            menu.addAction("Rename…", lambda: workspace.rename_sheet(key))
            menu.addAction("Move left", lambda: moved(-1)).setEnabled(place > 0)
            menu.addAction("Move right", lambda: moved(1)).setEnabled(place < len(keys) - 1)
            menu.addSeparator()
            menu.addAction("Delete", lambda: workspace.delete_sheet(key)).setEnabled(len(keys) > 1)
        return menu
