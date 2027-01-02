"""Exchanging parts of other programs for library parts in the window, and the recommendations."""

import bcd_file
import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog
from test_ui import app, ui  # noqa: F401  (fixtures)

from circuitforge.core import proteus_import
from circuitforge.core.conversion import foreign
from circuitforge.core.netlist import build_netlist
from circuitforge.ui import library_parts
from circuitforge.ui.library_parts import LibraryPartsDialog, PartChooser, use_library_parts


@pytest.fixture
def old(ui, tmp_path, monkeypatch):  # noqa: F811
    """The BCD circuit as an earlier version opened it: every part only drawn."""
    with monkeypatch.context() as patch:
        patch.setattr(proteus_import._Converter, "_to_library", lambda _s: None)
        assert ui.w.import_path(bcd_file.write(tmp_path / "BCD.pdsprj"))
    ui.settle()
    assert len(foreign(ui.state.sheet.design)) == 15
    return ui


def test_an_open_project_gets_library_parts(old, monkeypatch):
    sheet = old.state.sheet
    nets = len([n for n in build_netlist(sheet.design).nets if len(n.pins) > 1])
    monkeypatch.setattr(LibraryPartsDialog, "exec", lambda _s: QDialog.DialogCode.Accepted)
    old.w.actions_["sheet_library_parts"].trigger()
    assert not foreign(sheet.design)
    assert len([n for n in build_netlist(sheet.design).nets if len(n.pins) > 1]) == nets
    sheet.undo()
    assert len(foreign(sheet.design)) == 15
    sheet.redo()
    assert not use_library_parts(old.w)


def test_a_part_that_is_not_certain_can_be_chosen(old, monkeypatch):
    sheet = old.state.sheet
    chip = next(p for p in sheet.design.parts if p.ref == "U1")
    monkeypatch.setattr(
        library_parts, "counterpart", lambda *_a: (_ for _ in ()).throw(library_parts.NoCounterpart("no"))
    )
    dialog = LibraryPartsDialog(old.w, [chip])
    assert not dialog.go.isEnabled() and "74LS47" in dialog.table.item(0, 2).text()

    def pick(chooser) -> QDialog.DialogCode:
        chooser.search.setText("7447")
        chooser.find()
        assert chooser.use.isEnabled() and "snapeda.com" in chooser.web.text()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PartChooser, "exec", pick)
    dialog.choose(0)
    assert dialog.go.isEnabled() and dialog.table.item(0, 0).checkState() == Qt.CheckState.Checked
    assert library_parts.exchange_parts(old.w, dialog.wanted)
    assert next(p for p in sheet.design.parts if p.ref == "U1").symbol.name.startswith("74LS47")


def test_any_part_can_be_chosen_by_matching_pins(old, monkeypatch):
    sheet = old.state.sheet
    chip = next(p for p in sheet.design.parts if p.ref == "DSW1")
    chooser = PartChooser(old.w, chip, None, old.w, library_parts.links_of(old.w, chip))
    chooser.search.setText("Connector 2x05")
    chooser.find()
    assert chooser._symbol.name == "Connector_2x05" and chooser.use.isEnabled()
    first, second = chooser._choices["1"], chooser._choices["2"]
    first.setCurrentIndex(first.findData("2"))
    chooser._matched_by_hand("1")
    assert second.currentData() is None and "Not matched yet: 2" in chooser.fit.text()
    assert chooser.match.dropped == ("2",) and chooser.use.isEnabled()
    for box in chooser._choices.values():
        box.setCurrentIndex(0)
    chooser._check()
    assert not chooser.use.isEnabled() and "Choose in the list" in chooser.fit.text()
    chooser.search.setText("qqqqzzzz")
    chooser.find()
    assert "Nothing found" in chooser.fit.text() and not chooser.use.isEnabled()
    chooser._find()
    assert chooser.more == "qqqqzzzz"


def test_a_part_of_the_schematic_is_exchanged_for_any_other(old, monkeypatch):
    sheet = old.state.sheet
    chip = next(p for p in sheet.design.parts if p.ref == "DSW1")
    before = {r.label for r in sheet.netlist.by_pin[chip.id, "8"].pins}

    def pick(chooser):
        chooser.search.setText("Connector 2x05")
        chooser.find()
        box = chooser._choices["3"]
        box.setCurrentIndex(0)
        chooser._matched_by_hand("3")
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(PartChooser, "exec", pick)
    assert library_parts.exchange_one(old.w, chip)
    new = sheet.design.objects[chip.id]
    assert new.symbol.name == "Connector_2x05"
    assert {r.label for r in sheet.netlist.by_pin[chip.id, "8"].pins} == before
    assert len(sheet.netlist.by_pin[chip.id, "1"].pins) > 1
    alone = sheet.netlist.by_pin.get((chip.id, "3"))
    assert alone is None or len(alone.pins) == 1


def test_the_library_panel_can_be_divided(old):
    for key in ("schematic", "pcb"):
        space = old.w.workspaces.get(key) or next(iter(old.w.workspaces.values()))
        old.w.show_workspace(space.key)
        old.settle()
        panel = space.library
        high = sum(panel.split.sizes())
        panel.split.setSizes([high - 80, 80])
        less = panel.tree.height()
        panel.split.setSizes([60, high - 60])
        assert panel.tree.height() < less, "the list gets smaller and the picture larger"
        panel.split.setSizes([high, 0])
        assert panel.split.sizes()[1] == 0 and panel.tree.height() >= less, "all the room is for the list"
        for button in (panel.own.new, panel.own.edit, panel.own.delete):
            assert button.minimumWidth() > button.fontMetrics().horizontalAdvance(button.text())
