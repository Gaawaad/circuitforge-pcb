"""Shows what an import changed, simplified or left out."""

from __future__ import annotations

from html import escape
from typing import Any

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QDialogButtonBox, QTextBrowser, QVBoxLayout, QWidget

from .. import APP_NAME
from ..core.imported import REPORT
from .widgets import plural

#: Names listed under one point before the rest is only counted.
SHOWN = 40


def has_report(editor: dict[str, Any]) -> bool:
    return isinstance(editor.get(REPORT), dict)


def report_html(editor: dict[str, Any]) -> str:
    """The report as HTML. It comes from a project file, so nothing in it is taken for granted."""
    raw = editor.get(REPORT)
    report: dict[str, Any] = raw if isinstance(raw, dict) else {}
    source, program = str(report.get("source", "")), str(report.get("program", ""))
    lines = [f"<h3>{escape(source)}</h3>"]
    lines.append(
        f"<p>This is a new {APP_NAME} project{f', made from a file of {escape(program)}' if program else ''}."
        " The original file was not changed. Save the project to keep it.</p>"
    )
    return "".join(lines) + contents_html(report, "nothing in the file")


def contents_html(report: dict[str, Any], nothing: str) -> str:
    """What a project consists of, and the notes about it."""
    counts = report.get("counts")
    counts = counts if isinstance(counts, dict) else {}

    def count(key: str, word: str) -> str:
        n = counts.get(key)
        return plural(n, word) if isinstance(n, int) and n else ""

    found = [
        ("Schematic", [count("parts", "part"), count("wires", "wire")]),
        (
            "PCB",
            [count("placed", "part"), count("tracks", "trace"), count("vias", "via"), count("zones", "copper zone")],
        ),
    ]
    lines = ["<ul>"]
    for name, parts in found:
        text = ", ".join(p for p in parts if p)
        lines.append(f"<li><b>{name}:</b> {text or nothing}</li>")
    lines.append("</ul>")
    notes = (
        [n for n in report.get("notes") or [] if isinstance(n, dict)] if isinstance(report.get("notes"), list) else []
    )
    for title, wanted in (("Please check", True), ("Good to know", False)):
        chosen = [n for n in notes if bool(n.get("check")) is wanted]
        if not chosen:
            continue
        lines.append(f"<h4>{title}</h4><ul>")
        for note in chosen:
            places = note.get("places")
            names = [str(p) for p in places] if isinstance(places, list) else []
            more = f" and {len(names) - SHOWN} more" if len(names) > SHOWN else ""
            tail = f"<br><i>{escape(', '.join(names[:SHOWN]))}{more}</i>" if names else ""
            lines.append(f"<li>{escape(str(note.get('text', '')))}{tail}</li>")
        lines.append("</ul>")
    if not any(n.get("check") for n in notes):
        lines.append("<p>Nothing was left out that needs your attention.</p>")
    return "".join(lines)


class ImportReportDialog(QDialog):
    def __init__(self, editor: dict[str, Any], parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Import report")
        self.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        self.text = QTextBrowser()
        self.text.setOpenLinks(False)
        self.text.setHtml(report_html(editor))
        self.text.document().setDocumentMargin(12)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(self.reject)
        #: Leads to recommendations for the parts that still look as in the other program.
        self.library = buttons.addButton("Recommend library parts…", QDialogButtonBox.ButtonRole.ActionRole)
        self.library.setVisible(False)
        layout = QVBoxLayout(self)
        layout.addWidget(self.text)
        layout.addWidget(buttons)
        self.resize(620, 560)
