"""The tabs for production files and the 3D view."""

import time
from datetime import UTC, datetime

import kicad_file as kf
import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication
from test_ui import app, ui  # noqa: F401  (fixtures)

from circuitforge.core import package
from circuitforge.core.geometry import bbox_of
from circuitforge.core.model import Trace
from circuitforge.core.units import mm
from circuitforge.ui.import_report import ImportReportDialog


def tabs(ui):  # noqa: F811
    return [ui.w.tabs.tabText(i) for i in range(ui.w.tabs.count())]


def wait(page):
    limit = time.monotonic() + 30
    while page._job and time.monotonic() < limit:
        QApplication.processEvents()
        time.sleep(0.005)
    assert page._job is None
    QApplication.processEvents()


@pytest.fixture
def folder(ui, tmp_path):  # noqa: F811
    ui.w.open_example()
    ui.settle()
    ui.state.mark_saved()
    path = tmp_path / "files"
    path.mkdir()
    for name, text in package.board_files(ui.state.project, "lamp", datetime(2026, 1, 2, tzinfo=UTC)).items():
        (path / name).write_text(text, encoding="utf-8")
    return path


def test_production_files_open_in_a_tab(ui, folder):  # noqa: F811
    project = ui.state.project
    one = next(p for p in folder.iterdir() if "F_Cu" in p.name)
    assert ui.w.open_path(one)  # with File, Open; the project stays open
    page = ui.w._fab
    wait(page)
    assert ui.state.project is project and tabs(ui) == ["Schematic", "PCB", "3D view", "Production files"]
    assert [x.layer.role.title for x in page.canvas.layers] == ["Top copper"]
    page.open([folder])
    wait(page)
    assert "50.8" in page.heading.text() or "2000" in page.heading.text()
    names = [page.list.topLevelItem(i).text(0) for i in range(page.list.topLevelItemCount())]
    assert {"Top copper", "Bottom copper", "Board outline", "Plated holes"} <= set(names)
    assert not page.canvas.grab().isNull()

    page.buttons["bottom"].click()
    shown = {x.layer.role.title for x in page.canvas.layers if x.on}
    assert "Bottom copper" in shown and "Top copper" not in shown
    item = page.list.topLevelItem(names.index("Bottom copper"))
    item.setCheckState(0, Qt.CheckState.Unchecked)
    assert not next(x for x in page.canvas.layers if x.layer.role.title == "Bottom copper").on


def test_a_click_says_what_is_there(ui, folder):  # noqa: F811
    page = ui.w.show_fab()
    page.open([folder])
    wait(page)
    page.show_side("top")
    pad = next(m for x in page.files.layers if x.role.title == "Top copper" for m in x.drawing.marks if m.ref == "R1")
    x0, y0, x1, y1 = bbox_of(pad.rings[0])
    QTest.mouseClick(
        page.canvas,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
        page.canvas.view.to_screen(((x0 + x1) / 2, (y0 + y1) / 2)).toPoint(),
    )
    assert "Top copper: pad" in page.found.text() and "R1 pin" in page.found.text() and "net" in page.found.text()
    QTest.mouseClick(
        page.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, page.canvas.rect().topLeft()
    )
    assert "Nothing" in page.found.text()


def test_comparing_with_the_board(ui, folder):  # noqa: F811
    page = ui.w.show_fab()
    page.open([folder])
    wait(page)
    page.buttons["compare"].click()
    wait(page)
    assert "All layers are the same" in page.legend.text()
    trace = ui.board.traces[0]
    x, y = trace.start
    ui.board.apply({"t_new": Trace("t_new", trace.layer, (x, y), (x + mm(1), y + mm(9)), mm(0.5), trace.net)})
    page.compare()
    wait(page)
    rows = [page.results.topLevelItem(i) for i in range(page.results.topLevelItemCount())]
    differ = [r for r in rows if "differ" in r.text(1)]
    assert [r.text(0) for r in differ] == [f"{trace.layer.value.capitalize()} copper"]
    page.results.itemClicked.emit(differ[0], 0)
    assert page.canvas.differences and "Place 1 of" in page.found.text()
    assert not page.canvas.grab().isNull()


def test_the_kind_of_a_file_can_be_corrected(ui, tmp_path):  # noqa: F811
    path = tmp_path / "something.gbr"
    path.write_text("%FSLAX46Y46*%%MOMM*%%ADD10C,1*%D10*X0Y0D03*M02*", encoding="utf-8")
    page = ui.w.show_fab()
    page.open([path])
    wait(page)
    assert page.list.topLevelItem(0).text(0) == "Unknown layer"
    page.role.setCurrentIndex(page.role.findText("Bottom copper"))
    page.role.activated.emit(page.role.currentIndex())
    assert page.list.topLevelItem(0).text(0) == "Bottom copper"


def test_files_that_cannot_be_read_change_nothing(ui, folder, tmp_path):  # noqa: F811
    page = ui.w.show_fab()
    page.open([folder])
    wait(page)
    files = page.files
    bad = tmp_path / "bad.gbr"
    bad.write_text("nothing here", encoding="utf-8")
    page.open([bad])
    wait(page)
    assert page.files is files and "no Gerber" in ui.w.hint.text()


def test_design_commands_rest_while_another_tab_is_shown(ui, folder):  # noqa: F811
    ui.w.show_workspace("pcb")
    ui.state.select([ui.board.components[0].id])
    before = dict(ui.board.objects)
    docks = {k for k, d in ui.w.docks.items() if not d.isHidden()}
    ui.w.show_fab()
    ui.settle()
    assert ui.w.docks["library"].isHidden() and ui.w.docks["layers"].isHidden()
    for key in ("delete", "rotate", "flip", "duplicate", "nudge_Left", "select_all", "undo"):
        assert not ui.w.actions_[key].isEnabled(), key
        ui.w.actions_[key].trigger()
    for key in ("fit", "zoom_in", "zoom_out", "cancel"):
        ui.w.actions_[key].trigger()
    assert ui.board.objects == before
    ui.w.tabs.setCurrentIndex(1)  # a click on the tab
    ui.settle()
    assert ui.w.page is None and ui.w.active is ui.w.pcb
    assert {k for k, d in ui.w.docks.items() if not d.isHidden()} == docks
    assert ui.w.actions_["delete"].isEnabled()
    ui.w.actions_["delete"].trigger()
    assert ui.board.objects != before


def test_the_3d_view_is_a_tab_that_can_be_closed(ui, folder):  # noqa: F811
    ui.w.show_workspace("schematic")
    ui.w.show_fab()
    ui.w.actions_["view3d"].trigger()
    ui.settle()
    assert tabs(ui) == ["Schematic", "PCB", "3D view", "Production files"]
    assert ui.w.tabs.currentWidget() is ui.w._view3d and ui.w._view3d.isVisible()
    ui.w._close_tab(2)
    ui.settle()
    assert tabs(ui) == ["Schematic", "PCB", "Production files"]
    assert ui.w.page is None and ui.w.active is ui.w.sheet
    ui.w.actions_["view3d"].trigger()  # comes back
    ui.settle()
    assert ui.w._view3d.isVisible() and len(tabs(ui)) == 4
    ui.w.actions_["show_pcb"].trigger()
    ui.settle()
    assert ui.w.tabs.currentIndex() == 1 and not ui.w._view3d.isVisible()


def test_the_layout_is_kept_when_the_window_closes_on_another_tab(ui, folder):  # noqa: F811
    ui.w.show_workspace("pcb")
    ui.w.docks["nets"].hide()
    shown = {k for k, d in ui.w.docks.items() if not d.isHidden()}
    ui.w.show_fab()
    layout = ui.w._layout()
    ui.w.show_fab()
    ui.w._restore_layout(layout)
    ui.settle()
    assert {k for k, d in ui.w.docks.items() if not d.isHidden()} == shown


def test_a_kicad_project_opens_with_both_sides(ui, tmp_path, monkeypatch):  # noqa: F811
    path = kf.project(tmp_path / "demo")
    ui.w.show_fab()
    assert ui.w.open_path(path)
    ui.settle()
    assert ui.w.page is None and ui.state.path is None and ui.state.dirty
    assert {"R1", "R2", "R3", "U1"} <= {c.ref for c in ui.board.components}
    assert not [i for i in ui.state.sheet.erc.issues if "library" in i.text]
    (report,) = ui.w.findChildren(ImportReportDialog)
    assert "KiCad 8.0" in report.text.toPlainText()
    report.close()
    revision = ui.board.revision
    ui.w.show_workspace("pcb")
    assert ui.board.revision == revision  # the PCB already follows the schematic
