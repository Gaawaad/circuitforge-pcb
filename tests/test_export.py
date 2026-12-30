"""The export dialog and the documents, from the menu to the files."""

from __future__ import annotations

import io
import shutil
import subprocess
import unicodedata
import zipfile
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase
from PySide6.QtWidgets import QCheckBox, QComboBox, QDialogButtonBox
from test_ui import Driver, app, ui  # noqa: F401

from circuitforge.core import ops, package
from circuitforge.core.checks import Severity
from circuitforge.core.example import build_example
from circuitforge.core.model import Board, Layer, Via
from circuitforge.core.output_settings import OUTPUT_ID
from circuitforge.core.project import Project
from circuitforge.core.units import mm
from circuitforge.ui.documents import DOCUMENTS
from circuitforge.ui.export_dialog import ExportDialog

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


def open_dialog(ui: Driver, monkeypatch) -> ExportDialog:  # noqa: F811
    seen = []
    monkeypatch.setattr(ExportDialog, "exec", lambda self: seen.append(self) or 0)
    ui.w.actions_["export"].trigger()
    seen[0].show()
    return seen[0]


def test_exporting_the_example(ui, monkeypatch, tmp_path):  # noqa: F811
    ui.w.open_example()
    ui.settle()
    dialog = open_dialog(ui, monkeypatch)
    assert dialog.export.isEnabled() and dialog.export.text() == "Export"
    assert not any(f.severity is Severity.ERROR for f in dialog.findings)
    assert not dialog.open_folder.isEnabled()
    out = tmp_path / "new folder" / "files"
    dialog.folder.setText(str(out))
    dialog.findChild(QCheckBox, "separate").click()
    combo = dialog.findChild(QComboBox, "names")
    combo.setCurrentIndex(1)
    combo.activated.emit(1)
    dialog.export.click()
    assert "Wrote" in dialog.status.text() and dialog.open_folder.isEnabled()
    names = {p.name for p in out.iterdir()}
    stem = next(n for n in names if n.endswith("-gerbers.zip")).removesuffix("-gerbers.zip")
    assert names == {
        f"{stem}-{x}" for x in ("gerbers.zip", "parts.csv", "placement.csv", "fabrication.pdf", "assembly.pdf")
    } | {"gerbers"}
    with zipfile.ZipFile(out / f"{stem}-gerbers.zip") as archive:
        inside = set(archive.namelist())
        assert archive.testzip() is None
    assert {f"{stem}.GTL", f"{stem}.GBL", f"{stem}.GKO", f"{stem}-PTH.drl"} <= inside
    assert {p.name for p in (out / "gerbers").iterdir()} == inside
    # The settings are kept with the project and can be undone.
    assert ui.board.output.export.names == "protel" and ui.state.dirty
    dialog.close()
    ui.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
    assert ui.board.output.export.names == "descriptive"


def test_the_version_1_3_workflow(ui, monkeypatch, tmp_path):  # noqa: F811
    """Fill the board with ground, check it, look at it, make the files, and find it all again after reopening."""
    ui.w.open_example()
    ui.settle()
    gnd = ui.board.net_by_name("GND").id
    ui.state.select([o.id for o in (*ui.board.traces, *ui.board.vias, *ui.board.zones) if o.net == gnd])
    ui.key(Qt.Key.Key_Delete)
    assert ui.state.conn.rats
    for layer in (Layer.BOTTOM, Layer.TOP):
        ui.w.pcb.set_layer(layer)
        ui.w.actions_["board_zone"].trigger()
        ui.settle()
    ui.w.actions_["drc"].trigger()
    ui.settle()
    assert not ui.state.conn.rats
    assert not [i for i in ui.state.issues if i.severity is Severity.ERROR]
    ui.w.actions_["view3d"].trigger()
    ui.settle()
    assert {c.ref for c, *_ in ui.w._view3d.view.scene.parts} >= {"U1", "J1", "D1"}

    dialog = open_dialog(ui, monkeypatch)
    assert dialog.export.text() == "Export"
    dialog.folder.setText(str(tmp_path / "out"))
    dialog.export.click()
    (archive,) = (tmp_path / "out").glob("*-gerbers.zip")
    with zipfile.ZipFile(archive) as files:
        filled = [n for n in files.namelist() if b"G36*" in files.read(n)]
    assert len([n for n in filled if n.endswith(("-F_Cu.gbr", "-B_Cu.gbr"))]) == 2
    dialog.close()

    path = tmp_path / "board.cforge"
    assert ui.w._save_to(path)
    zones, fills = ui.board.zones, {k: [p.rings() for p in f.pieces] for k, f in ui.state.fills.items()}
    ui.w.open_path(path)
    ui.settle()
    assert sorted(ui.board.zones, key=lambda z: z.id) == sorted(zones, key=lambda z: z.id)
    assert {k: [p.rings() for p in f.pieces] for k, f in ui.state.fills.items()} == fills
    assert not ui.state.conn.rats


def test_the_dialog_warns_about_an_unfinished_board(ui, monkeypatch):  # noqa: F811
    ui.w.open_example()
    ui.state.select([t.id for t in ui.board.traces])
    ui.key(Qt.Key.Key_Delete)
    dialog = open_dialog(ui, monkeypatch)
    assert dialog.export.text() == "Export anyway" and "not routed" in dialog.notes.text()
    dialog.close()
    ui.state.select(["outline"])
    ui.key(Qt.Key.Key_Delete)
    dialog = open_dialog(ui, monkeypatch)
    assert not dialog.export.isEnabled() and "no outline" in dialog.notes.text()


def test_the_dialog_mentions_parts_missing_from_the_board(ui, monkeypatch):  # noqa: F811
    ui.w.open_example()
    part = next(s for s in ui.state.sheet.design.parts if s.ref == "R1")
    ui.w.link.automatic = False
    ui.state.sheet.run("x", {part.id: replace(part, value="9k9")})
    dialog = open_dialog(ui, monkeypatch)
    assert "differs from the schematic" in dialog.notes.text() and dialog.export.text() == "Export anyway"


def test_problems_while_writing_are_explained(ui, monkeypatch, tmp_path):  # noqa: F811
    ui.w.open_example()
    ui.settle()
    dialog = open_dialog(ui, monkeypatch)
    dialog.folder.setText("somewhere")
    dialog.export.click()
    assert "complete folder path" in dialog.status.text()
    blocked = tmp_path / "file"
    blocked.write_text("x")
    dialog.folder.setText(str(blocked / "sub"))
    dialog.export.click()
    assert "Could not write" in dialog.status.text()


def test_angle_corrections(ui, monkeypatch):  # noqa: F811
    ui.w.open_example()
    ui.settle()
    dialog = open_dialog(ui, monkeypatch)
    row = next(r for r in range(dialog.angles.rowCount()) if dialog.angles.item(r, 0).text() == "R_0805")
    dialog.angles.item(row, 1).setText("-90")
    assert dialog.output.export.angle_offsets == (("R_0805", -90.0),)
    dialog.angles.item(row, 1).setText("left")
    assert dialog.angles.item(row, 1).text() == "-90" and "not an angle" in dialog.status.text()
    dialog.angles.item(row, 1).setText("")
    assert dialog.output.export.angle_offsets == ()
    assert dialog.buttons.button(QDialogButtonBox.StandardButton.Close)


@pytest.mark.parametrize("name", list(DOCUMENTS))
def test_documents(app, tmp_path, name):  # noqa: F811
    project = build_example()
    board = project.board
    board.apply(ops.board_zone(board, Layer.BOTTOM, board.net_by_name("GND").id)[1])
    board.apply(ops.flip(board, [next(c.id for c in board.components if c.ref == "R3")]))
    data = DOCUMENTS[name](project, "Blinker", NOW)
    assert data.startswith(b"%PDF") and len(data) > 5000
    if not shutil.which("pdftotext") or not QFontDatabase.families():
        return  # Qt's offscreen mode has no fonts on Windows; build_windows.ps1 repeats this test with the real ones
    path = tmp_path / "x.pdf"
    path.write_bytes(data)
    text = subprocess.run(["pdftotext", "-layout", str(path), "-"], check=True, capture_output=True, text=True).stdout
    text = unicodedata.normalize("NFKC", text)  # some fonts join "fi" into one sign
    expected = {
        "fabrication": (
            "Fabrication drawing",
            "Bottom copper",
            "50.8 mm",
            "3.200 mm",
            "Top solder mask",
            "Not specified",
        ),
        "assembly": ("top side", "bottom side", "Parts list", "NE555", "TerminalBlock"),
    }[name]
    for word in expected:
        assert word in text, word


@pytest.mark.skipif(not shutil.which("pdftotext"), reason="pdftotext is not installed")
def test_long_reference_lists_are_complete(app, tmp_path):  # noqa: F811
    project = build_example()
    part = next(c for c in project.board.components if c.ref == "R1")
    copies = [replace(part, id=f"cmp_copy{i}", ref=f"R{i}", symbol=None) for i in range(100, 160)]
    project.board.apply({c.id: c for c in copies})
    if not QFontDatabase.families():
        return
    path = tmp_path / "x.pdf"
    path.write_bytes(DOCUMENTS["assembly"](project, "x", NOW))
    text = subprocess.run(["pdftotext", "-layout", str(path), "-"], check=True, capture_output=True, text=True).stdout
    table = text[text.index("Parts list") :]
    assert all(c.ref in table for c in copies)


def test_an_empty_board_still_makes_documents(app):  # noqa: F811
    for make in DOCUMENTS.values():
        assert make(Project(Board()), "x", NOW).startswith(b"%PDF")


def test_equal_input_gives_equal_files():
    project = build_example()
    a, b = (package.make_files(project, "x", NOW, package.Choice(separate=True)) for _ in range(2))
    assert a == b
    with zipfile.ZipFile(io.BytesIO(a["x-gerbers.zip"])) as archive:
        assert archive.infolist()[0].date_time == (2026, 1, 2, 3, 4, 4)


def test_drill_files_together_or_apart():
    project = build_example()
    board = project.board
    names = package.board_files(project, "x", NOW)
    assert "x-PTH.drl" in names and "x-NPTH.drl" in names
    board.apply({OUTPUT_ID: replace(board.output, export=replace(board.output.export, merge_drill=True))})
    names = package.board_files(project, "x", NOW)
    assert "x.drl" in names and "x-PTH.drl" not in names and "MixedPlating" in names["x.drl"]
    board.apply({k.id: None for k in board.components if not k.footprint.pad_numbers})
    assert "Plated,1,2,PTH" in package.board_files(project, "x", NOW)["x.drl"]


def test_review_and_facts():
    board = Board()
    project = Project(board)
    (first, *_) = package.review(board, project)
    assert first.blocks
    board.apply(ops.set_outline(ops.rectangle((0, 0), (mm(20), mm(10)))))
    board.apply({"v": Via("v", (mm(5), mm(5)), mm(0.8), mm(0.4))})
    facts = dict(package.facts(board))
    assert facts["Board size"] == "20 mm x 10 mm" and facts["Smallest drill"] == "0.4 mm"
    assert facts["Surface finish"].startswith("Not specified")
    assert [m for m, *_ in package.drill_table(board)] == ["A"] and package._mark(27) == "AB"
