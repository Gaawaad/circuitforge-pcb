"""Makes the manufacturing files of the open project."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (
    QCheckBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from ..core.checks import Severity
from ..core.model import natural_key
from ..core.ops import OperationError
from ..core.output_settings import (
    BOTTOM_ANGLES,
    FILE_NAMES,
    MASK_COLORS,
    ORIGINS,
    UNITS,
    OutputSettings,
)
from ..core.package import Choice, Finding, make_files, review, write_files
from ..core.parts import is_part
from .documents import DOCUMENTS
from .sheet_dialogs import make_table
from .state import AppState
from .theme import Palette
from .widgets import ChoiceCombo, LengthEdit, plural


def _choices(labels: dict[str, str]) -> dict[str, object]:
    return {label: key for key, label in labels.items()}


class ExportDialog(QDialog):
    """Collects the settings, shows what is wrong with the board, and writes the files."""

    def __init__(
        self,
        state: AppState,
        colors: Palette,
        stem: str,
        folder: Path,
        extra: Sequence[Finding] = (),
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Export manufacturing files")
        self.state, self.colors, self.stem = state, colors, stem
        self.output: OutputSettings = state.board.output
        self.written: list[Path] = []
        if not state.drc_current:
            state.check_now()
        self.findings = [*extra, *review(state.board, state.project, state.drc)]

        self.heading = QLabel(wordWrap=True)
        self.heading.setProperty("role", "heading")
        self.notes = QLabel(wordWrap=True, textFormat=Qt.TextFormat.RichText)
        self.folder = QLineEdit(str(folder))
        browse = QPushButton("Browse…")
        browse.clicked.connect(self._browse)
        row = QHBoxLayout()
        row.addWidget(QLabel("Folder"))
        row.addWidget(self.folder, 1)
        row.addWidget(browse)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._files_tab(), "Files")
        self.tabs.addTab(self._board_tab(), "Board files")
        self.tabs.addTab(self._placement_tab(), "Placement")
        self.status = QLabel(wordWrap=True)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        self.export = self.buttons.addButton("Export", QDialogButtonBox.ButtonRole.ActionRole)
        self.open_folder = self.buttons.addButton("Open folder", QDialogButtonBox.ButtonRole.ActionRole)
        self.open_folder.setEnabled(False)
        self.export.setDefault(True)
        self.export.clicked.connect(self.make)
        self.open_folder.clicked.connect(
            lambda: QDesktopServices.openUrl(QUrl.fromLocalFile(str(self.written[0].parent)))
        )
        self.buttons.rejected.connect(self.reject)
        layout = QVBoxLayout(self)
        for widget in (self.heading, self.notes, self.tabs):
            layout.addWidget(widget, 1 if widget is self.tabs else 0)
        layout.addLayout(row)
        layout.addWidget(self.status)
        layout.addWidget(self.buttons)
        self.resize(640, 600)
        self._show_findings()
        self._refresh()

    # -- pages ------------------------------------------------------------

    def _files_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        self.boxes: dict[str, QCheckBox] = {}
        for key, text, tip, on in (
            ("boards", "Gerber and drill files (ZIP)", "This is the file a board maker asks for", True),
            ("separate", "The same files separately", "In a subfolder named gerbers", False),
            ("parts", "Parts list (CSV)", "Equal parts are counted together. Opens in Excel", True),
            ("placement", "Placement file (CSV)", "Position and angle of each part, for machine assembly", True),
            ("fabrication", "Fabrication drawing (PDF)", "Dimensions, drill table and every layer", True),
            ("assembly", "Assembly drawing (PDF)", "Where each part goes, and the parts list", True),
        ):
            box = QCheckBox(text)
            box.setObjectName(key)
            box.setChecked(on)
            box.toggled.connect(self._refresh)
            note = QLabel(tip, wordWrap=True)
            note.setProperty("role", "muted")
            note.setIndent(26)
            layout.addWidget(box)
            layout.addWidget(note)
            self.boxes[key] = box
        layout.addStretch(1)
        return page

    def _set(self, **values: object) -> None:
        self.output = replace(self.output, export=replace(self.output.export, **values))  # type: ignore[arg-type]
        self._refresh()

    def _combo(self, form: QFormLayout, label: str, field: str, options: dict[str, str]) -> ChoiceCombo:
        combo = ChoiceCombo(_choices(options), getattr(self.output.export, field))
        combo.setObjectName(field)
        combo.picked.connect(lambda value: self._set(**{field: value}))
        form.addRow(label, combo)
        return combo

    def _length(self, form: QFormLayout, label: str, field: str, minimum: int | None, tip: str = "") -> LengthEdit:
        edit = LengthEdit(self.state, getattr(self.output.export, field), minimum)
        edit.setObjectName(field)
        edit.setToolTip(tip)
        edit.changed.connect(lambda value: self._set(**{field: value}))
        form.addRow(label, edit)
        return edit

    def _check(self, form: QFormLayout, text: str, field: str, tip: str = "") -> None:
        box = QCheckBox(text)
        box.setObjectName(field)
        box.setToolTip(tip)
        box.setChecked(getattr(self.output.export, field))
        box.toggled.connect(lambda on: self._set(**{field: on}))
        form.addRow("", box)

    def _board_tab(self) -> QWidget:
        page = QWidget()
        form = QFormLayout(page)
        self._combo(form, "Units", "units", UNITS)
        self._combo(form, "Position 0, 0", "origin", ORIGINS)
        self.origin = [
            self._length(form, "X of that point", "origin_x", None),
            self._length(form, "Y of that point", "origin_y", None),
        ]
        self._combo(form, "File names", "names", FILE_NAMES)
        color = ChoiceCombo(_choices(MASK_COLORS), self.output.mask_color)
        color.setObjectName("mask_color")
        color.picked.connect(lambda value: setattr(self, "output", replace(self.output, mask_color=str(value))))
        form.addRow("Solder mask colour", color)
        thickness = LengthEdit(self.state, self.output.thickness, 100_000)
        thickness.setObjectName("thickness")
        thickness.changed.connect(lambda value: setattr(self, "output", replace(self.output, thickness=value)))
        form.addRow("Board thickness", thickness)
        self._length(form, "Mask opening around pads", "mask_margin", 0, "How far the opening reaches beyond the pad")
        self._length(form, "Paste smaller than pads by", "paste_margin", 0, "On every side of the pad")
        self._check(form, "Cover vias with solder mask", "tent_vias")
        self._check(form, "Leave out silkscreen on pads", "clip_silk")
        self._check(form, "One drill file for all holes", "merge_drill", "Otherwise plated and unplated are separate")
        return page

    def _placement_tab(self) -> QWidget:
        page = QWidget()
        layout = QVBoxLayout(page)
        form = QFormLayout()
        self._combo(form, "Angles on the bottom side", "bottom_angle", BOTTOM_ANGLES)
        self._check(form, "Include through-hole parts", "place_through_hole")
        layout.addLayout(form)
        note = QLabel(
            "Assembly services may count angles from another starting position. "
            "Compare the preview of your service with the board, and enter a correction in degrees where a part is turned.",
            wordWrap=True,
        )
        note.setProperty("role", "muted")
        layout.addWidget(note)
        names = sorted({c.footprint.name for c in self.state.board.components if is_part(c)}, key=natural_key)
        self.angles = make_table(["Footprint", "Correction (degrees)"], 0)
        self.angles.setEditTriggers(self.angles.EditTrigger.AllEditTriggers)
        self.angles.setRowCount(len(names))
        known = dict(self.output.export.angle_offsets)
        for row, name in enumerate(names):
            item = QTableWidgetItem(name)
            item.setFlags(Qt.ItemFlag.ItemIsEnabled)
            self.angles.setItem(row, 0, item)
            self.angles.setItem(row, 1, QTableWidgetItem(f"{known.get(name, 0.0):g}"))
        self.angles.itemChanged.connect(self._angle_changed)
        layout.addWidget(self.angles, 1)
        return page

    def _angle_changed(self, item: QTableWidgetItem) -> None:
        name_item = self.angles.item(item.row(), 0)
        if item.column() != 1 or name_item is None:
            return
        offsets = dict(self.output.export.angle_offsets)
        name = name_item.text()
        try:
            angle = float(item.text().replace(",", ".").replace("°", "").strip() or 0)
            if not abs(angle) <= 360:
                raise ValueError
        except ValueError:
            self._say(f"“{item.text()}” is not an angle between -360 and 360", True)
            item.setText(f"{offsets.get(name, 0.0):g}")
            return
        offsets.pop(name, None)
        if angle:
            offsets[name] = angle
        self._set(angle_offsets=tuple(sorted(offsets.items())))

    # -- state ------------------------------------------------------------

    def _show_findings(self) -> None:
        theme = self.colors.theme
        colors = {Severity.ERROR: theme.error, Severity.WARNING: theme.warning, Severity.INFO: theme.muted}
        serious = [f for f in self.findings if f.severity is Severity.ERROR]
        self.heading.setText(
            "Solve these before you order boards" if serious else "No errors found" if self.findings else "Ready"
        )
        lines = [f'<span style="color:{colors[f.severity]}">●</span> {f.text}' for f in self.findings]
        self.notes.setText("<br>".join(lines))
        self.notes.setVisible(bool(lines))
        self.blocked = any(f.blocks for f in self.findings)
        self.export.setText("Export anyway" if serious and not self.blocked else "Export")

    def _refresh(self) -> None:
        if not hasattr(self, "export"):
            return  # still being built
        for edit in self.origin:
            edit.setEnabled(self.output.export.origin == "custom")
        self.export.setEnabled(not self.blocked and any(b.isChecked() for b in self.boxes.values()))

    def _say(self, text: str, error: bool = False) -> None:
        self.status.setStyleSheet(f"color: {self.colors.theme.error if error else self.colors.theme.muted};")
        self.status.setText(text)

    def _browse(self) -> None:
        chosen = QFileDialog.getExistingDirectory(self, "Folder for the files", self.folder.text())
        if chosen:
            self.folder.setText(chosen)

    def apply(self) -> None:
        """Keep the settings in the project."""
        if self.output != self.state.board.output:
            self.state.run("Change export settings", {self.output.id: self.output})

    def make(self) -> None:
        folder = Path(self.folder.text().strip() or ".").expanduser()
        if not folder.is_absolute():
            self._say("Choose a complete folder path, such as C:\\Boards\\Blinker", True)
            return
        self.apply()
        now = datetime.now().astimezone()
        on = {key: box.isChecked() for key, box in self.boxes.items()}
        project = self.state.project
        try:
            choice = Choice(on["boards"], on["separate"], on["parts"], on["placement"])
            choice.documents = {k: make(project, self.stem, now) for k, make in DOCUMENTS.items() if on[k]}
            folder.mkdir(parents=True, exist_ok=True)
            self.written = write_files(folder, make_files(project, self.stem, now, choice))
        except OperationError as exc:
            self._say(str(exc), True)
        except OSError as exc:
            self._say(f"Could not write to {folder}: {exc.strerror or exc}. Is one of the files open?", True)
        else:
            self.open_folder.setEnabled(True)
            self._say(f"Wrote {plural(len(self.written), 'file')} to {folder}")
