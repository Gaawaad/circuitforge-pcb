"""Says what was written for KiCad, and what is different there."""

from __future__ import annotations

from html import escape
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QTextBrowser, QVBoxLayout, QWidget

from ..core.imported import listed
from ..core.kicad_export import Exported
from .import_report import contents_html


class KicadReportDialog(QDialog):
    def __init__(self, made: Exported, folder: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Exported to KiCad")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.text = QTextBrowser()
        self.text.setOpenLinks(False)
        self.text.setHtml(
            f"<h3>{escape(folder.name)}</h3><p>Open <b>{escape(made.project_file)}</b> in this folder with KiCad 7 or"
            f" later:<br>{escape(str(folder))}</p><p>It is a copy. Your own project stays as it is, and changes in"
            " KiCad do not come back by themselves. <b>File &gt; Import a project</b> opens it here again.</p>"
            + contents_html({"counts": made.counts, "notes": listed(made.notes)}, "empty")
        )
        self.text.document().setDocumentMargin(12)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.open_folder = buttons.addButton("Open folder", QDialogButtonBox.ButtonRole.ActionRole)
        self.open_folder.clicked.connect(lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(folder))))
        buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        layout.addWidget(self.text)
        layout.addWidget(buttons)
        self.resize(620, 520)
