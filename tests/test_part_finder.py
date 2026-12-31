"""The window that finds parts, driven like a user would."""

from __future__ import annotations

import hashlib
import time
from dataclasses import replace

import pytest
from PySide6.QtCore import QPointF, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox
from test_collection import SYMBOLS, footprint, pack

from circuitforge.core import part_models
from circuitforge.core.collection import collection
from circuitforge.core.library import footprint_library
from circuitforge.core.symbols import own_symbols
from circuitforge.core.units import mm
from circuitforge.core.user_library import UserLibrary
from circuitforge.ui import part_finder
from circuitforge.ui.base_canvas import ToolEvent
from circuitforge.ui.main_window import MainWindow
from circuitforge.ui.sheet_panels import FIND
from circuitforge.ui.view3d_window import View3DWindow


@pytest.fixture(scope="module")
def app():
    return QApplication.instance() or QApplication([])


@pytest.fixture
def window(app, tmp_path, monkeypatch):
    monkeypatch.setattr(part_models, "_folder", None)  # the window sets it, and it is put back afterwards

    def offline(url, limit):
        raise AssertionError(f"nothing may be fetched here, but {url} was")

    monkeypatch.setattr(part_models, "fetch", offline)
    settings = QSettings(str(tmp_path / "settings.ini"), QSettings.Format.IniFormat)
    settings.setValue(part_finder.SETTING, False)
    win = MainWindow(settings, tmp_path / "recovery")
    win.show()
    win.show_workspace("schematic")
    yield win
    win.state.mark_saved()
    win.close()
    UserLibrary(tmp_path / "nothing").load()


def wait_for(condition, seconds=10.0):
    end = time.monotonic() + seconds
    while not condition():
        assert time.monotonic() < end, "it took too long"
        QTest.qWait(10)


def look_for(window, text, footprints=False):
    window.find_parts(text, footprints)
    window.finder.find()
    return window.finder


def click(canvas, x=0, y=0):
    tool = canvas.tool
    event = ToolEvent((x, y), (x, y), QPointF(), Qt.KeyboardModifier.NoModifier)
    tool.move(event)
    tool.press(event)


def test_a_part_goes_from_the_search_to_the_board(window):
    finder = look_for(window, "lm358")
    assert finder.isVisible() and finder.title.text() == "LM358" and finder.packages.count() > 5
    assert "Each of the 8 pins has its pad" in finder.fit.text()
    finder.packages.setCurrentText("SOIC-8_3.9x4.9mm_P1.27mm")
    finder.packages.activated.emit(finder.packages.currentIndex())
    finder.go.click()
    assert not finder.isVisible() and window.active is window.sheet
    click(window.sheet.canvas)
    window.sheet.canvas.escape()
    part = window.state.sheet.design.parts[0]
    assert (part.ref, part.value, part.footprint) == ("U1", "LM358", "SOIC-8_3.9x4.9mm_P1.27mm")
    assert dict(part.properties)["Datasheet"].startswith("http")
    assert not [i for i in window.state.sheet.erc.issues if "footprint" in i.text]
    window.show_workspace("pcb")
    placed = window.state.board.components[0]
    assert placed.footprint.name == part.footprint and placed.footprint.model


def test_typing_finds_parts_and_the_kinds_narrow_them(window):
    finder = look_for(window, "")
    finder.search.setFocus()
    QTest.keyClicks(finder.search, "7805")
    wait_for(lambda: finder.model.rowCount() and "7805" in finder.title.text())
    everything = finder.model.rowCount()
    finder.search.setText("sensor")
    finder.find()
    finder.groups.setCurrentRow(1)
    assert 0 < finder.model.rowCount() < finder.groups.count() * everything * 100
    kind = finder.groups.currentItem().data(part_finder.ENTRY_ROLE)
    assert {e.group for e in finder.model.entries} == {kind}


def test_nothing_found_leads_on(window):
    finder = look_for(window, "2n2222")
    assert "same number" in finder.count.text() and "2222" in finder.title.text()
    finder = look_for(window, "battery holder")
    assert finder.model.rowCount() == 0 and not finder.go.isEnabled()
    assert finder.kinds.tabText(1) != "Footprints (0)"
    finder.kinds.setCurrentIndex(1)
    assert finder.go.text() == "Place on board" and finder.go.isEnabled()


def test_a_footprint_is_placed_without_a_schematic(window):
    finder = look_for(window, "BatteryHolder_Keystone_3034_1x20mm", footprints=True)
    finder.go.click()
    assert window.active is window.pcb
    click(window.pcb.canvas)
    assert window.state.board.components[0].footprint.name == "BatteryHolder_Keystone_3034_1x20mm"


def test_another_footprint_for_a_part_that_is_looked_at(window):
    finder = look_for(window, "Q_NPN_BCE")
    assert finder.packages.count() == 0 and "no footprint" in finder.fit.text()
    finder.others.click()
    assert finder.go.text() == "Use this footprint" and all({"1", "2", "3"} <= e.pads for e in finder.model.entries)
    finder.search.setText("SOT-23")
    finder.find()
    assert finder.title.text() == "SOT-23"
    finder.go.click()
    assert finder.title.text() == "Q_NPN_BCE" and finder.packages.currentText() == "SOT-23"
    finder.go.click()
    click(window.sheet.canvas)
    # The program has a simple footprint with this name already.
    assert window.state.sheet.design.parts[0].footprint == "SOT-23 (KiCad)"


def test_another_footprint_for_a_part_of_the_design(window):
    look_for(window, "ne555p").go.click()
    click(window.sheet.canvas)
    sheet = window.state.sheet
    part = sheet.design.parts[0]
    sheet.select({part.id})
    panel = window.sheet.properties
    # One that the symbol suggests is fetched from the collection when it is chosen.
    other = next(n for n in part.symbol.footprints[1:] if n not in footprint_library())
    panel._change_footprint([part], other)
    assert sheet.design.objects[part.id].footprint == other and other in footprint_library()
    panel._change_footprint([sheet.design.objects[part.id]], FIND)
    finder = window.finder
    assert finder.isVisible() and finder.go.text() == "Use for U1"
    finder.search.setText("SOIC-8_3.9x4.9mm_P1.27mm")
    finder.find()
    finder.go.click()
    assert sheet.design.objects[part.id].footprint == "SOIC-8_3.9x4.9mm_P1.27mm"
    sheet.undo()
    assert sheet.design.objects[part.id].footprint == other


def test_a_part_is_kept_for_all_projects(window):
    finder = look_for(window, "AMS1117-3.3")
    finder.keep.click()
    assert "in your library now" in finder.count.text()
    assert own_symbols()["AMS1117-3.3"].footprints[0] in footprint_library()
    finder.keep.click()  # twice is the same as once
    assert len(window.own_parts.library.parts) == 2


def test_the_library_panel_leads_to_the_collection(window):
    panel = window.sheet.library
    panel.search.setText("esp32")
    panel.findRequested.emit(panel.search.text())
    assert window.finder.search.text() == "esp32" and "ESP32" in window.finder.title.text()


def test_models_are_only_fetched_after_consent(window, monkeypatch):
    fp = collection().footprint_named("DIP-8_W7.62mm")
    data = b"solid s\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 2\nendsolid\n"
    asked = []

    def answer(url, limit):
        asked.append(url)
        return data

    window.settings.remove(part_finder.SETTING)
    monkeypatch.setattr(part_models, "fetch", answer)
    size = {"DIP-8_W7.62mm": (len(data), hashlib.sha256(data).hexdigest())}
    monkeypatch.setattr(type(collection()), "model_file", lambda _s, path: size.get(path.split("/")[-1][:-5]))
    monkeypatch.setattr(part_finder, "read_model", lambda path: part_finder.Mesh([0.0] * 18))
    questions = []

    def no(box):
        questions.append(box.text())
        box.buttons()[-1].click()

    monkeypatch.setattr(QMessageBox, "exec", no)
    finder = look_for(window, "ne555p")
    finder.go.click()
    assert len(questions) == 1 and "gitlab.com" in questions[0] and not asked
    finder = look_for(window, "ne555p")
    assert not finder.always.isChecked()
    finder.go.click()
    assert len(questions) == 1 and not asked  # asked once, and the answer counts
    finder = look_for(window, "ne555p")
    finder.fetch.click()
    wait_for(lambda: not part_models.missing(fp.model.path))
    wait_for(lambda: "from KiCad's library" in finder.solid_note.text())
    assert len(asked) == 1


def test_the_3d_tab_offers_missing_models(window):
    look_for(window, "ne555p").go.click()
    click(window.sheet.canvas)
    window.show_workspace("pcb")
    view = View3DWindow(window.state, window.colors, window.settings)
    wanted = []
    view.modelsWanted.connect(wanted.append)
    view.refresh()
    path = window.state.board.components[0].footprint.model.path
    assert view.get.text() == "Get 1 3D model from gitlab.com" and not view.get.isHidden()
    view.get.click()
    assert wanted == [[path]] and not view.get.isEnabled()
    view.model_arrived(path, None, "gitlab.com was not reached")
    view.refresh()
    assert view.get.isEnabled()
    view.view.closing()


def test_a_downloaded_part_is_imported_and_picked(window, tmp_path, monkeypatch):
    said = []
    monkeypatch.setattr(QMessageBox, "information", lambda *a: said.append(a[-1]))
    files = {"XY.kicad_sym": SYMBOLS, "XY_SO4.kicad_mod": footprint(model="")}
    window.own_parts.import_file(pack(tmp_path / "XY.zip", files))
    assert window.sheet.library.current().name == "XY-100" and window.pcb.library.current().name == "XY_SO4"
    assert not said
    window.sheet.library.button.click()
    click(window.sheet.canvas, mm(12.7))
    assert window.state.sheet.design.parts[0].footprint == "XY_SO4"


def test_names_of_two_different_footprints_do_not_mix(window):
    first = collection().footprint_named("DIP-8_W7.62mm")
    changed = replace(first, pads=first.pads[:2])
    assert window.state.bring_footprint(changed) == "DIP-8_W7.62mm"
    assert window.state.bring_footprint(first) == "DIP-8_W7.62mm (KiCad)"
    assert window.state.bring_footprint(first) == "DIP-8_W7.62mm (KiCad)"


def test_its_shortcut_is_not_taken(window):
    keys = window.actions_["find_parts"].shortcuts()
    others = [k for name, a in window.actions_.items() if name != "find_parts" for k in a.shortcuts()]
    assert keys and not set(k.toString() for k in keys) & set(k.toString() for k in others)


def test_it_closes_with_the_program(window):
    finder = look_for(window, "lm358")
    window.state.mark_saved()
    window.close()
    assert not finder.isVisible()
