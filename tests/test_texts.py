"""Free text on the silkscreen: drawing, editing, saving, checking and making it."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog, QMenu
from test_ui import app, ui  # noqa: F401

from circuitforge.core import ops
from circuitforge.core.drc import run_drc
from circuitforge.core.fabrication import Fab, layer_art
from circuitforge.core.geometry import bbox_of
from circuitforge.core.lettering import FONTS, known, paragraph
from circuitforge.core.library import builtin_library
from circuitforge.core.model import Board, IntegrityError, Layer, SilkText
from circuitforge.core.package import review
from circuitforge.core.project import Project, ProjectError, from_dict, loads, to_dict
from circuitforge.core.repairs import repair
from circuitforge.core.schematic import Schematic
from circuitforge.core.units import mm
from circuitforge.ui import board_workspace
from circuitforge.ui.board_image import board_image
from circuitforge.ui.selection_filter import PRESETS
from circuitforge.ui.text_tool import TextDialog


def board_with(*texts: SilkText) -> Board:
    board = Board()
    board.apply(ops.set_outline(ops.rectangle((0, 0), (mm(60), mm(40)))))
    for text in texts:
        board.apply({text.id: text})
    return board


HELLO = SilkText("t1", "Hello", (mm(30), mm(20)))


@pytest.mark.parametrize("font", FONTS)
def test_every_font_draws_capitals_as_high_as_asked(font):
    points = [p for line in paragraph("H", mm(2), font) for p in line]
    x0, y0, x1, y1 = bbox_of(points)
    assert (y0, y1) == (-mm(1), mm(1)) and x1 > x0
    assert all(known(chr(c), font) for c in range(33, 127) if font != "plain")
    assert known("Ω", font) and not known("ع", font)
    assert paragraph("Ω", mm(2), font) and paragraph("ع", mm(2), font)  # a box


def test_lines_are_centred_below_each_other():
    wide, both = paragraph("MMMM", mm(2), "sans"), paragraph("MMMM\nM", mm(2), "sans")
    x0, y0, x1, y1 = bbox_of([p for s in both for p in s])
    assert abs(x0 + x1) < mm(0.3) and abs(y0 + y1) < 10
    assert x1 - x0 == max(p[0] for s in wide for p in s) - min(p[0] for s in wide for p in s)


def test_text_on_the_bottom_is_mirrored_and_flipping_keeps_its_place():
    board = board_with(replace(HELLO, text="L", rotation=90.0))
    top = board.texts[0].strokes()
    board.apply(ops.change_texts(board, ["t1"], side=Layer.BOTTOM))
    flipped = board.texts[0]
    assert flipped.side is Layer.BOTTOM and flipped.position == HELLO.position and flipped.rotation == 270
    x = HELLO.position[0]
    mirrored = {tuple((2 * x - px, py) for px, py in s.points) for s in top}
    assert all(
        min(max(abs(a[i][k] - b[i][k]) for i in (0, 1) for k in (0, 1)) for b in mirrored) <= 2
        for a in (s.points for s in flipped.strokes())
    )
    board.apply(ops.flip(board, ["t1"]))
    assert board.texts[0] == replace(HELLO, text="L", rotation=90.0)


def test_moving_turning_copying_and_deleting():
    board = board_with(HELLO)
    board.apply(ops.move(board, ["t1"], mm(5), 0))
    board.apply(ops.rotate(board, ["t1"], 90))
    assert (board.texts[0].position, board.texts[0].rotation) == ((mm(35), mm(20)), 90)
    x0, y0, x1, y1 = board.bbox(["t1"])
    assert y1 - y0 > x1 - x0
    board.apply(ops.duplicate(board, ["t1"], 0, mm(-5)))
    assert len(board.texts) == 2 and len({t.id for t in board.texts}) == 2
    board.apply(ops.delete(board, [t.id for t in board.texts]))
    assert not board.texts


@pytest.mark.parametrize(
    "change",
    [
        {"text": " \n "},
        {"text": "x" * 501},
        {"font": "comic"},
        {"height": 0},
        {"thickness": mm(1)},
        {"side": Layer.IN1},
    ],
)
def test_unusable_texts_are_refused(change):
    board = board_with(HELLO)
    with pytest.raises(ops.OperationError):
        ops.change_texts(board, ["t1"], **change)
    with pytest.raises(IntegrityError):
        board.apply({"t1": replace(HELLO, **change)})


def test_texts_are_saved_and_older_files_open():
    text = replace(HELLO, text="Größe\nRev 2", side=Layer.BOTTOM, font="script", rotation=45.0)
    raw = json.loads(json.dumps(to_dict(Project(board_with(text)))))
    assert loads(json.dumps(raw)).board.texts == [text]
    damaged = json.loads(json.dumps(raw))
    damaged["board"]["texts"][0]["font"] = "comic"
    with pytest.raises(ProjectError):
        from_dict(damaged)
    del raw["board"]["texts"]
    raw["format_version"] = 10
    assert from_dict(raw).board.texts == []


def test_texts_reach_the_production_files_and_pictures():
    board = board_with(HELLO, replace(HELLO, id="t2", side=Layer.BOTTOM, text="Back"))
    top, bottom = (layer_art(board, f) for f in (Fab.TOP_SILK, Fab.BOTTOM_SILK))
    assert [i.shape for i in top.items] == list(board.objects["t1"].strokes())
    assert [i.shape for i in bottom.items] == list(board.objects["t2"].strokes())
    box = (0, 0, mm(60), mm(40))
    assert board_image(board, Layer.TOP, box, 10) != board_image(board_with(), Layer.TOP, box, 10)
    board.apply(ops.change_texts(board, ["t1"], text="مرحبا"))
    assert any("lacks characters" in f.text and "مرحبا" in f.text for f in review(board, Project(board)))


def test_the_rules_see_texts_and_a_repair_moves_them():
    board = board_with(HELLO)
    assert not {i.code for i in run_drc(board).issues} & {"silk-over-pad", "silk-overlap", "silk-edge"}
    r = builtin_library()["R_0805"]
    board.apply(ops.add_component(board, r, (mm(30), mm(20)))[1])
    found = {i.code: i for i in run_drc(board).issues}
    assert "The text “Hello” is too close to R1." in found["silk-over-pad"].text
    for code in ("silk-over-pad", "silk-overlap"):
        made = repair(found[code], board, Schematic(), 10)
        assert made and "Move the text “Hello”" in made.text and set(made.board) == {"t1"}
    board.apply(made.board)
    assert not {i.code for i in run_drc(board).issues} & {"silk-over-pad", "silk-overlap"}
    other = board_with(replace(HELLO, position=(0, mm(20))))
    assert "silk-edge" in {i.code for i in run_drc(other).issues}


# -- with the mouse and the keyboard -------------------------------------------


@pytest.fixture
def pcb(ui):  # noqa: F811
    ui.state.run("board", ops.set_outline(ops.rectangle((0, 0), (mm(60), mm(40)))))
    ui.w.actions_["fit"].trigger()
    ui.settle()
    return ui


def answer(monkeypatch, work, result=QDialog.DialogCode.Accepted):
    """Operate the dialog instead of a user, and press Enter in it."""

    def run(dialog):
        work(dialog)
        if result == QDialog.DialogCode.Accepted:
            QTest.keyClick(dialog.words, Qt.Key.Key_Return)
            return dialog.result()
        dialog.reject()
        return dialog.result()

    monkeypatch.setattr(TextDialog, "exec", run)


def pick(combo, name):
    combo.setCurrentIndex(combo.findText(name))
    combo.activated.emit(combo.currentIndex())


def test_writing_a_text_and_changing_it(pcb, monkeypatch):
    def write(dialog):
        QTest.keyClicks(dialog.words, "Top side")
        assert pcb.canvas.tool.preview["ghost"].text == "Top side"  # the board shows it already
        pick(dialog.font_, "Serif")
        dialog.size_.setText("3 mm")  # still being typed when Enter is pressed

    answer(monkeypatch, write)
    pcb.key(Qt.Key.Key_T)
    pcb.click(30, 20)
    (text,) = pcb.board.texts
    assert (text.text, text.font, text.height, text.side) == ("Top side", "serif", mm(3), Layer.TOP)
    assert text.position == (mm(30), mm(20)) and pcb.state.selection == {text.id} and not pcb.canvas.tool.preview

    def second(dialog):
        assert dialog.silk.font == "serif" and dialog.silk.height == mm(3)  # as the last one
        QTest.keyClicks(dialog.words, "B")
        pick(dialog.side, "Bottom silkscreen")

    pcb.state.set_visible("silk_bottom", False)
    answer(monkeypatch, second)
    pcb.click(30, 10)
    assert [t.side for t in pcb.board.texts if t.text == "B"] == [Layer.BOTTOM] and pcb.state.visible["silk_bottom"]
    pcb.key(Qt.Key.Key_Escape)
    pcb.w.pcb.use_tool("select")

    answer(monkeypatch, lambda d: QTest.keyClicks(d.words, "New"))
    QTest.mouseDClick(pcb.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pcb.at(30, 20))
    pcb.settle()
    assert pcb.board.objects[text.id].text == "New"
    answer(monkeypatch, lambda d: QTest.keyClicks(d.words, "Never"), QDialog.DialogCode.Rejected)
    QTest.mouseDClick(pcb.canvas, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, pcb.at(30, 20))
    pcb.settle()
    assert pcb.board.objects[text.id].text == "New" and not pcb.canvas.tool.preview


def test_dragging_turning_over_and_the_panel(pcb):
    pcb.state.run("text", {"t1": HELLO, "t2": replace(HELLO, id="t2", position=(mm(30), mm(10)))})
    pcb.settle()
    pcb.drag((30, 20), (40, 25))
    assert pcb.board.objects["t1"].position == (mm(40), mm(25)) and pcb.state.selection == {"t1"}
    pcb.key(Qt.Key.Key_F)
    assert pcb.board.objects["t1"].side is Layer.BOTTOM
    pcb.field("Text", "Panel")
    pcb.field("Height", "2")
    pcb.field("Rotation", "90")
    new = pcb.board.objects["t1"]
    assert (new.text, new.height, new.rotation) == ("Panel", mm(2), 90)
    panel = pcb.w.pcb.properties
    pick(panel.findChild(object, "Layer"), "Top silkscreen")
    pcb.settle()
    assert pcb.board.objects["t1"].side is Layer.TOP
    pcb.state.select({"t1", "t2"})  # both at once
    pcb.settle()
    pick(panel.findChild(object, "Font"), "Script")
    pcb.settle()
    pick(panel.findChild(object, "Layer"), "Bottom silkscreen")
    pcb.settle()
    assert {(t.font, t.side) for t in pcb.board.texts} == {("script", Layer.BOTTOM)}
    assert {t.height for t in pcb.board.texts} == {mm(2), mm(1.5)}


def test_the_menu_the_filter_and_hidden_layers(pcb, monkeypatch):
    pcb.state.run("text", {"t1": HELLO})
    pcb.settle()
    pcb.click(30, 20)
    found = {}

    class Menu(QMenu):
        def exec(self, _at):
            found.update({a.text(): a.isEnabled() for a in self.actions()})
            next(a for a in self.actions() if a.text() == "Move to bottom silkscreen").trigger()

    monkeypatch.setattr(board_workspace, "QMenu", Menu)
    QTest.mouseClick(pcb.canvas, Qt.MouseButton.RightButton, Qt.KeyboardModifier.NoModifier, pcb.at(30, 20))
    pcb.settle()
    assert "Edit text…" in found and "Font" in found and pcb.board.texts[0].side is Layer.BOTTOM
    pcb.state.set_filter(PRESETS["Traces only"])
    pcb.state.select(())
    pcb.click(30, 20)
    assert not pcb.state.selection
    pcb.state.set_filter(PRESETS["Texts only"])
    pcb.w.pcb.select_all()
    assert pcb.state.selection == {"t1"}
    pcb.state.select(())
    pcb.state.set_visible("silk_bottom", False)
    pcb.click(30, 20)
    assert not pcb.state.selection
