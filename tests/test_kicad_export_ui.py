"""Exporting to KiCad from the menu."""

from PySide6.QtWidgets import QApplication
from test_ui import app, ui  # noqa: F401

from circuitforge.core import kicad_import
from circuitforge.ui.kicad_report import KicadReportDialog


def report(window):
    return next((w for w in QApplication.topLevelWidgets() if isinstance(w, KicadReportDialog) and w.isVisible()), None)


def test_a_project_is_exported_from_the_menu(ui, tmp_path, monkeypatch):  # noqa: F811
    target = tmp_path / "out"
    target.mkdir()
    chosen = [""]
    monkeypatch.setattr("circuitforge.ui.main_window.QFileDialog.getExistingDirectory", lambda *_a: chosen[0])
    action = ui.w.actions_["export_kicad"]
    action.trigger()
    assert not list(target.iterdir())  # there is nothing yet, and nothing was chosen
    ui.w.open_example()
    ui.settle()
    before = ui.state.board.revision, ui.state.sheet.design.revision
    action.trigger()
    assert not list(target.iterdir())
    chosen[0] = str(target)
    action.trigger()
    (folder,) = target.iterdir()
    dialog = report(ui.w)
    text = dialog.text.toPlainText()
    assert str(folder) in text and ".kicad_pro" in text and "9 parts" in text
    dialog.close()
    assert (ui.state.board.revision, ui.state.sheet.design.revision) == before
    found = kicad_import.load(next(folder.glob("*.kicad_pro"))).project
    assert {c.ref for c in found.board.components} == {c.ref for c in ui.state.board.components}


def test_a_folder_that_cannot_be_written_is_explained(ui, tmp_path, monkeypatch):  # noqa: F811
    blocked = tmp_path / "file"
    blocked.write_text("")
    monkeypatch.setattr("circuitforge.ui.main_window.QFileDialog.getExistingDirectory", lambda *_a: str(blocked))
    said = []
    ui.w.open_example()
    monkeypatch.setattr(ui.w, "show_message", lambda text, bad: said.append((text, bad)))
    ui.w.actions_["export_kicad"].trigger()
    assert said[-1][1] and "Could not write" in said[-1][0] and report(ui.w) is None
