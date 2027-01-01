"""Several sheets in the schematic workspace: tabs, menus, moves, and what follows the selection."""

from __future__ import annotations

from PySide6.QtCore import QPoint, Qt
from PySide6.QtTest import QTest
from test_sheet_ui import LEFT, NONE, sh  # noqa: F401
from test_ui import app, ui  # noqa: F401

from circuitforge.core.example import build_example
from circuitforge.core.netlist import build_netlist
from circuitforge.core.schematic import FIRST
from circuitforge.ui.ai_dialogs import SheetPicture
from circuitforge.ui.documents import schematic_pdf
from circuitforge.ui.sheet_render import sheet_links

CTRL = Qt.KeyboardModifier.ControlModifier


def texts(menu):
    return {a.text().replace("&", ""): a for a in menu.actions() if a.text()}


def names(sh):  # noqa: F811
    bar = sh.ws.sheets_bar.tabs
    return [bar.tabText(i) for i in range(bar.count())]


def add(sh, name):  # noqa: F811
    sh.canvas.ask_text = lambda *_a: name
    sh.w.actions_["sheet_add"].trigger()
    sh.settle()
    return sh.sheet.page


def test_draw_on_two_sheets_and_join_them_by_name(sh):  # noqa: F811
    sh.place("Resistor", 70, 80)
    sh.label("LINK", *sh.pin("R1", "1"))
    second = add(sh, "Power")
    assert names(sh) == ["Sheet 1", "Power"] and sh.sheet.page == second != FIRST
    assert sh.sheet.shown.parts == []
    sh.canvas.view.fit((0, 0, 160 * 1270000, 120 * 1270000), sh.canvas.width(), sh.canvas.height())
    sh.place("Resistor", 70, 80)  # the same place as on the other sheet
    assert [s.ref for s in sh.sheet.shown.parts] == ["R2"] and sh.part("R2").sheet == second
    sh.label("LINK", *sh.pin("R2", "1"))
    assert sh.nets()["LINK"] == ["R1.1", "R2.1"]
    assert [text for _, text in sheet_links(sh.design, sh.sheet.netlist, second)] == ["→ 1"]
    sh.canvas.grab()
    # A click finds only what is on the sheet that is shown.
    sh.key(Qt.Key.Key_Escape)
    sh.click(73, 80)
    assert sh.sheet.selection and all(sh.design.objects[k].sheet == second for k in sh.sheet.selection)
    label = next(x for x in sh.design.labels if x.sheet == second)
    sh.sheet.select({label.id})
    assert [s.name for s in sh.ws._reached()] == ["Sheet 1"]
    sh.ws.follow_net(FIRST)
    assert sh.sheet.page == FIRST and sh.sheet.highlight == "LINK"


def test_tabs_keys_and_menus(sh):  # noqa: F811
    bar = sh.ws.sheets_bar
    second, third = add(sh, "B"), add(sh, "C & D")
    assert names(sh) == ["Sheet 1", "B", "C && D"]
    QTest.mouseClick(bar.tabs, LEFT, NONE, bar.tabs.tabRect(0).center())
    assert sh.sheet.page == FIRST
    sh.w.actions_["sheet_next"].trigger()
    assert sh.sheet.page == second
    sh.w.actions_["sheet_previous"].trigger()
    sh.w.actions_["sheet_previous"].trigger()
    assert sh.sheet.page == third
    sh.canvas.ask_text = lambda *_a: "Main"
    QTest.mouseDClick(bar.tabs, LEFT, NONE, bar.tabs.tabRect(0).center())
    assert names(sh)[0] == "Main"
    sh.canvas.ask_text = lambda *_a: "b"  # taken already
    texts(bar.menu_for(FIRST))["Rename…"].trigger()
    assert names(sh)[0] == "Main"
    texts(bar.menu_for(FIRST))["Move right"].trigger()
    assert names(sh) == ["B", "Main", "C && D"]
    assert not texts(bar.menu_for(second))["Move left"].isEnabled()
    texts(bar.menu_for(third))["Delete"].trigger()
    sh.settle()
    assert names(sh) == ["B", "Main"] and sh.sheet.page in (FIRST, second)
    sh.w.actions_["undo"].trigger()
    assert names(sh) == ["B", "Main", "C && D"]


def test_a_tab_is_dragged_to_another_place(sh):  # noqa: F811
    add(sh, "B")
    bar = sh.ws.sheets_bar.tabs
    start, end = bar.tabRect(0).center(), QPoint(bar.tabRect(1).right() - 2, bar.tabRect(1).center().y())
    QTest.mousePress(bar, LEFT, NONE, start)
    for i in range(1, 9):
        QTest.mouseMove(bar, start + (end - start) * i / 8)
    QTest.mouseRelease(bar, LEFT, NONE, end)
    sh.settle()
    assert [s.name for s in sh.design.sheets] == ["B", "Sheet 1"] == names(sh)
    sh.w.actions_["undo"].trigger()
    assert names(sh) == ["Sheet 1", "B"]


def test_parts_move_to_another_sheet_and_back_with_one_undo(sh):  # noqa: F811
    sh.w.open_example()
    sh.w.show_workspace("schematic")
    sh.settle()
    before = {frozenset(p.key for p in n.pins) for n in build_netlist(sh.design).nets}
    moved = [sh.part("R1").id, sh.part("C1").id]
    sh.sheet.select(moved)
    sh.canvas.ask_text = lambda *_a: "Timing"
    sh.ws.move_to_new_sheet()
    sh.settle()
    assert [s.name for s in sh.design.sheets][-1] == "Timing" and sh.sheet.page == sh.part("R1").sheet != FIRST
    assert set(moved) <= sh.sheet.selection
    assert {frozenset(p.key for p in n.pins) for n in build_netlist(sh.design).nets} == before
    assert sh.codes() == []
    # Choosing a part anywhere else shows its sheet.
    sh.sheet.select([sh.part("U1").id])
    assert sh.sheet.page == FIRST
    assert not sh.w.link.open_points()  # the board has nothing to update
    sh.w.actions_["undo"].trigger()
    assert len(sh.design.sheets) == 1 and sh.sheet.page == FIRST
    sh.w.actions_["redo"].trigger()
    assert sh.part("R1").sheet != FIRST


def test_a_sheet_with_parts_asks_before_it_goes(sh):  # noqa: F811
    second = add(sh, "B")
    sh.place("Resistor", 70, 80)
    asked = []
    sh.canvas.ask = lambda _title, text: bool(asked.append(text))
    sh.w.actions_["sheet_delete"].trigger()
    assert "1 part" in asked[0] and second in {s.id for s in sh.design.sheets}
    sh.canvas.ask = lambda *_a: True
    sh.w.actions_["sheet_delete"].trigger()
    assert len(sh.design.sheets) == 1 and not sh.design.parts


def test_the_pdf_has_a_page_for_each_sheet(sh, tmp_path, monkeypatch):  # noqa: F811
    from pypdfium2 import PdfDocument

    from circuitforge.core.examples import open_example

    assert len(PdfDocument(schematic_pdf(build_example(), "Blinker"))) == 1
    found = PdfDocument(schematic_pdf(open_example("ethernet-board"), "Ethernet"))
    assert len(found) == 4
    sh.w.open_example()
    target = tmp_path / "out"
    monkeypatch.setattr("circuitforge.ui.main_window.QFileDialog.getSaveFileName", lambda *_a: (str(target), ""))
    sh.w.save_schematic_pdf()
    assert (tmp_path / "out.pdf").read_bytes().startswith(b"%PDF")


def test_a_preview_shows_the_sheet_where_things_change(sh):  # noqa: F811
    from circuitforge.core.examples import open_example

    design = open_example("ethernet-board").schematic
    picture = SheetPicture(sh.w.colors, "Now")
    picture.set_sheet(design, [next(s.id for s in design.parts if s.ref == "J2")])
    assert picture.page == "Ethernet" and not picture.grab().isNull()
    picture.set_sheet(build_example().schematic, [])
    assert picture.page == ""
