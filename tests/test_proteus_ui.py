"""Opening a Proteus project in the window."""

import proteus_file as pf
import pytest
from test_proteus import divider, make_board
from test_ui import app, ui  # noqa: F401  (fixtures)

from circuitforge.core import project
from circuitforge.ui.import_report import ImportReportDialog, report_html


@pytest.fixture
def source(tmp_path):
    parts = pf.parts_list([divider()], {"R1": "RES40", "R2": "RES40"})
    return pf.write(
        tmp_path / "Lamp &amp; 1.pdsprj", pf.schematic({"RES": pf.TWO_PINS}, [divider()]), parts, make_board()
    )


def test_a_proteus_file_opens_as_a_new_unsaved_project(ui, source, tmp_path, monkeypatch):  # noqa: F811
    before = source.read_bytes()
    monkeypatch.setattr("circuitforge.ui.main_window.QFileDialog.getOpenFileName", lambda *_a: (str(source), ""))
    ui.w.actions_["import"].trigger()
    ui.settle()
    assert ui.state.path is None and ui.state.dirty and ui.state.display_name == "Lamp &amp; 1"
    assert {"R1", "R2"} <= {c.ref for c in ui.board.components}
    assert not [i for i in ui.state.sheet.erc.issues if "library" in i.text]
    (report,) = ui.w.findChildren(ImportReportDialog)
    assert "Lamp &amp; 1.pdsprj" in report.text.toPlainText() and "8.13" in report.text.toPlainText()
    report.close()

    revision = ui.board.revision
    ui.w.show_workspace("pcb")
    assert ui.board.revision == revision  # the PCB already follows the schematic

    target = tmp_path / "lamp.cforge"
    assert ui.w._save_to(target)
    assert source.read_bytes() == before
    assert project.load(target).editor["import"]["source"] == source.name
    assert ui.w.open_path(target)
    ui.w.show_import_report()
    ui.settle()
    assert any(d.isVisible() for d in ui.w.findChildren(ImportReportDialog))


def test_open_accepts_a_proteus_file_and_a_bad_one_changes_nothing(ui, source, tmp_path, monkeypatch):  # noqa: F811
    assert ui.w.open_path(source)
    opened = ui.state.project
    ui.state.mark_saved()
    told = []
    monkeypatch.setattr(ui.w, "_error", lambda *text: told.append(text))
    bad = tmp_path / "bad.pdsprj"
    bad.write_bytes(source.read_bytes()[:200])
    assert not ui.w.import_path(bad) and told
    assert ui.state.project is opened


def test_files_of_programs_that_are_not_supported_yet_are_named(ui, tmp_path, monkeypatch):  # noqa: F811
    told = []
    monkeypatch.setattr(ui.w, "_error", lambda *text: told.append(text[1]))
    for name, start, program in (
        ("a.sch", b"EESchema Schematic File Version 4", "KiCad 5"),
        ("b.PcbDoc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "Altium Designer"),
        ("c.brd", b'<?xml version="1.0"?><!DOCTYPE eagle SYSTEM "eagle.dtd"><eagle version="9">', "EAGLE"),
    ):
        path = tmp_path / name
        path.write_bytes(start)
        assert not ui.w.open_path(path)
        assert program in told[-1] and "KiCad" in told[-1]  # with a way that works


def test_the_report_survives_a_strange_project_file():
    for odd in (None, 3, [], {"notes": 5, "counts": []}, {"notes": [3, {"places": "x", "text": None}]}):
        assert report_html({"import": odd})
    assert "<b>x" not in report_html({"import": {"source": "<b>x", "notes": [{"text": "<b>x", "places": ["<b>x"]}]}})
