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


def test_a_part_with_other_pins_cannot_be_chosen(old):
    chip = next(p for p in old.state.sheet.design.parts if p.ref == "U1")
    chooser = PartChooser(old.w, chip, None, old.w)
    chooser.search.setText("resistor")
    chooser.find()
    assert chooser.list.count() and not chooser.use.isEnabled()
    chooser.search.setText("qqqqzzzz")
    chooser.find()
    assert "Nothing found" in chooser.fit.text()
    chooser._find()
    assert chooser.more == "qqqqzzzz"
