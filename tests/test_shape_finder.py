"""The search for 3D shapes in the 3D view, driven like a user would."""

from __future__ import annotations

import hashlib
import shutil
from pathlib import Path

from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtTest import QTest
from test_part_finder import app, wait_for, window  # noqa: F401

from circuitforge.core import examples, part_models
from circuitforge.core.collection import collection
from circuitforge.core.project import Project
from circuitforge.ui import part_finder

STEP = Path(__file__).parent / "data" / "box-2x3x5.step"


def open_view(window, project=None):  # noqa: F811
    window.state.open_project(project or examples.open_example("555-led-blinker"), None, "board")
    window.show_3d()
    view = window._view3d
    view.refresh()
    return view


def pick(view, name):
    names = [view.table.item(r, 0).text() for r in range(view.table.rowCount())]
    view._select(names.index(name))


def name_of(window, ref):  # noqa: F811
    return next(c.footprint.name for c in window.state.board.components if c.ref == ref)


def answer(monkeypatch):
    """A website that has one small model for everything."""
    data = b"solid s\nvertex 0 0 0\nvertex 1 0 0\nvertex 0 1 2\nendsolid\n"
    asked = []
    known = (len(data), hashlib.sha256(data).hexdigest())
    monkeypatch.setattr(part_models, "fetch", lambda url, limit: asked.append(url) or data)
    monkeypatch.setattr(type(collection()), "model_file", lambda _s, path: known)
    monkeypatch.setattr(part_finder, "read_model", lambda path: part_finder.Mesh([0.0] * 18))
    return asked


def test_a_shape_is_found_compared_and_placed(window, monkeypatch):  # noqa: F811
    asked = answer(monkeypatch)
    view = open_view(window)
    name = name_of(window, "U1")
    pick(view, name)
    view.find.click()
    finder = window._shape_finder
    assert finder.isVisible() and name in finder.context.text() and "typical body" in finder.context.text()
    shown = [c for c in finder.cards if not c.isHidden()]
    assert len(shown) > 1 and "Best match" in shown[0].facts.text() and "Best match" not in shown[1].facts.text()
    assert "All pads match" in shown[0].facts.text() and "mm high" in shown[0].facts.text()
    QTest.qWait(450)
    assert not asked  # nothing is fetched without being asked
    finder.get.click()
    wait_for(lambda: len(asked) == len({m.ref.path for m in finder.shown()}) and not finder._wanted())
    wait_for(lambda: not finder.fetcher._busy)
    QTest.qWait(50)  # the last one is announced
    assert shown[1].use.text() == "Use this shape"
    chosen = shown[1].match
    shown[1].use.click()
    assert not finder.isVisible() and window.state.board.output.model(name) == chosen.ref
    assert view.current() == name and view.shapes[name].source == "Library model"
    window.state.undo()
    assert window.state.board.output.model(name) is None


def test_the_selection_says_what_is_compared(window):  # noqa: F811
    view = open_view(window)
    pick(view, name_of(window, "U1"))
    view.search()
    finder = window._shape_finder
    finder.search.setText("")
    finder.find()
    assert len(finder.found) > 10 and len(finder.shown()) == 4
    rows = finder.list.selectionModel()
    rows.select(finder.model.index(6), QItemSelectionModel.SelectionFlag.ClearAndSelect)
    assert finder.shown() == [finder.found[6]] and sum(not c.isHidden() for c in finder.cards) == 1
    finder.list.selectAll()
    assert len(finder.shown()) == 4 and "first 4 of" in finder.count.text()
    finder.search.setText("no such thing")
    finder.find()
    assert "Nothing found" in finder.count.text() and all(c.isHidden() for c in finder.cards)
    window.state.open_project(Project(), None, "empty")
    assert not finder.isVisible()


def test_the_number_of_compared_shapes_is_chosen(window):  # noqa: F811
    view = open_view(window)
    pick(view, name_of(window, "U1"))
    view.search()
    finder = window._shape_finder
    finder.search.setText("")
    finder.find()
    finder.resize(1180, 780)
    wait_for(lambda: finder.grid.width() > 700)
    visible = lambda: [c.match for c in finder.cards if not c.isHidden()]  # noqa: E731
    assert finder.most.value() == 4 and len(visible()) == 4 and finder.grid.columns == 2
    finder.grid.setFixedWidth(1000)  # room for three cards in any font
    wait_for(lambda: finder.grid.width() == 1000)
    finder.most.setValue(9)
    assert visible() == finder.found[:9] and finder.grid.columns == 3
    assert "up to 9" in finder.count.text()
    finder.grid.setFixedWidth(460)  # the smallest window depends on the font, and so does its room for cards
    wait_for(lambda: finder.grid.columns < 3)  # they stay readable in a small window
    for most in (16, 9):
        finder.most.setValue(most)
        QTest.qWait(50)
        assert finder.grid.widget().width() <= finder.grid.viewport().width()
    finder.most.setValue(2)
    assert visible() == finder.found[:2]
    # What the user has selected is not changed by the number.
    rows = finder.list.selectionModel()
    rows.select(finder.model.index(6), QItemSelectionModel.SelectionFlag.ClearAndSelect)
    finder.most.setValue(6)
    assert visible() == [finder.found[6]]
    finder.list.selectAll()
    assert len(visible()) == 6 and "first 6 of" in finder.count.text()
    assert type(finder)(window).most.value() == 6  # remembered for the next time


def test_using_a_shape_fetches_it_and_other_projects_get_it(window, monkeypatch):  # noqa: F811
    asked = answer(monkeypatch)
    view = open_view(window)
    name = name_of(window, "U1")
    pick(view, name)
    view.search()
    window._shape_finder.cards[0].use.click()
    ref = window.state.board.output.model(name)
    wait_for(lambda: not part_models.missing(ref.path) and not view._fetching)
    assert len(asked) == 1
    window.state.mark_saved()
    # Another project with the same package.
    view = open_view(window)
    assert window.state.board.output.model(name) == ref and window.state.dirty
    window.state.undo()
    view.refresh()
    assert window.state.board.output.model(name) is None  # taking it back is not overruled
    pick(view, name)
    assert view.typical.isEnabled()
    view.typical.click()
    window.state.mark_saved()
    open_view(window)
    assert window.state.board.output.model(name) is None and not window.state.dirty
    # A project that has a choice of its own keeps it, and nothing is remembered when that is off.
    view.remember.setChecked(False)
    pick(view, name)
    view.use_library_shape(name, ref)
    open_view(window)
    assert window.state.board.output.model(name) is None


def test_the_package_stays_selected_while_ctrl_is_held(window):  # noqa: F811
    view = open_view(window)
    name = name_of(window, "U1")
    pick(view, name)
    QTest.keyPress(view, Qt.Key.Key_Control, Qt.KeyboardModifier.ControlModifier)
    try:
        for _ in range(2):
            view.refresh()
            assert view.current() == name
    finally:
        QTest.keyRelease(view, Qt.Key.Key_Control)


def test_an_own_model_file_is_copied_for_other_projects(window, tmp_path):  # noqa: F811
    file = Path(shutil.copy(STEP, tmp_path / "mine.step"))
    view = open_view(window)
    name = name_of(window, "U1")
    pick(view, name)
    view.use_file(file)
    view._edit("offset2", "1.5")
    file.unlink()
    view = open_view(window)
    ref = window.state.board.output.model(name)
    assert ref.path == "own:mine.step" and ref.offset == (0, 0, 1.5) and not view.shapes[name].problem
    part_models.locate(ref.path).unlink()
    open_view(window)
    assert window.state.board.output.model(name) is None


def test_new_cards_fit_with_a_wide_font(window):  # noqa: F811
    view = open_view(window)
    pick(view, name_of(window, "U1"))
    view.search()
    finder = window._shape_finder
    finder.setStyleSheet("* { font-size: 26px; }")
    finder.grid.setFixedWidth(460)
    finder.most.setValue(1)
    QTest.qWait(50)
    finder.most.setValue(9)  # these cards have no texts yet when they are made
    QTest.qWait(50)
    # One card alone may still need more than there is.
    assert finder.grid.columns == 1 or finder.grid.widget().width() <= finder.grid.viewport().width()
