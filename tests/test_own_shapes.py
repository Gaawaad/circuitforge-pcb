"""Parts that have a 3D model of their own, apart from the others with the same footprint."""

from __future__ import annotations

import json
from dataclasses import replace

from test_ui import app, ui  # noqa: F401
from test_view3d import STEP, open_window
from test_view3d_select import click, spot, twins

from circuitforge.core import kicad_export, kicad_import, ops
from circuitforge.core.mechanics import extent
from circuitforge.core.model import Board, Component
from circuitforge.core.output_settings import TYPICAL, ModelRef
from circuitforge.core.project import loads, to_dict
from circuitforge.core.shape_search import find_shapes
from circuitforge.core.shapes import change_models, follow_others
from circuitforge.core.sync import plan_board_update

A, B = ModelRef("a.step", extent=(0, 0, 0, 1, 1, 1)), ModelRef("b.step", extent=(0, 0, 0, 1, 1, 9))


def three(ui) -> tuple[Board, list[Component]]:  # noqa: F811
    """A board with three parts that have the same footprint."""
    ui.w.open_example()
    board = Board(dict(ui.board.objects))
    one = ui.part("R1")
    for c in board.components:
        if c.footprint.name == one.footprint.name and c.id != one.id:
            board.apply({c.id: None})
    for key in "xy":
        board.apply({key: replace(one, id=key, ref=key.upper(), symbol=None)})
    return board, [c for c in board.components if c.footprint.name == one.footprint.name]


def refs(board):
    return {c.ref: c.shape_ref(board.output) for c in board.components if c.ref in ("R1", "X", "Y")}


def test_changes_go_to_the_footprint_or_to_the_part(ui):  # noqa: F811
    board, parts = three(ui)
    name = parts[0].footprint.name
    by = {c.ref: c for c in parts}

    def give(refs_, ref):
        now = [c for c in board.components if c.ref in refs_]
        board.apply(change_models(board, now, lambda _r, _c: ref))

    give(["R1", "X", "Y"], A)
    assert board.output.model(name) == A and not any(c.model for c in board.components)
    give(["X"], B)
    assert refs(board) == {"R1": A, "X": B, "Y": A} and board.output.model(name) == A
    assert extent(board.output, board.objects[by["X"].id])[5] == 9  # the checks use it too
    give(["X"], A)
    assert board.objects[by["X"].id].model is None  # the same again is nothing of its own
    give(["X"], None)
    assert refs(board) == {"R1": A, "X": None, "Y": A} and board.objects[by["X"].id].model == TYPICAL
    give(["R1", "Y"], B)  # all that share the model
    assert refs(board) == {"R1": B, "X": None, "Y": B} and board.output.model(name) == B
    # A change of each keeps what is different.
    give(["X"], A)
    now = [c for c in board.components if c.footprint.name == name]
    board.apply(change_models(board, now, lambda r, _c: replace(r, scale=2.0)))
    assert refs(board) == {"R1": replace(B, scale=2.0), "X": replace(A, scale=2.0), "Y": replace(B, scale=2.0)}
    board.apply(follow_others(board, {"x"}))
    assert set(refs(board).values()) == {replace(B, scale=2.0)}
    for ref in ("R1", "X", "Y"):
        give([ref], replace(A, scale=3.0 + len(ref)))
    give(["R1", "X", "Y"], None)
    assert set(refs(board).values()) == {None} and not any(c.model for c in board.components)


def test_own_models_are_saved_and_leave_with_the_footprint(ui):  # noqa: F811
    _board, _parts = three(ui)
    project = ui.state.project
    plain = json.dumps(to_dict(project))
    part = ui.part("R1")
    ui.board.apply({part.id: replace(part, model=B)})
    again = loads(json.dumps(to_dict(project)))
    assert again.board.objects[part.id].model == B
    ui.board.apply({part.id: part})
    assert json.dumps(to_dict(project)).count("model") == plain.count("model")
    # Another footprint does not get the model of the old one.
    ui.board.apply({part.id: replace(part, model=B)})
    symbol = next(s for s in project.schematic.symbols if s.id == part.symbol)
    other = next(c.footprint.name for c in project.board.components if c.footprint.name != part.footprint.name)
    project.schematic.apply({symbol.id: replace(symbol, footprint=other)})
    plan = plan_board_update(project.schematic, project.board, {**project.footprints, **project.board.footprints})
    assert plan.changes[part.id].footprint.name == other and plan.changes[part.id].model is None


def test_kicad_keeps_them(ui, tmp_path):  # noqa: F811
    ui.w.open_example()
    part, other = twins(ui)[:2]
    shape = find_shapes("R_1206", part.footprint)[0].ref
    ui.board.apply({part.id: replace(part, model=shape)})
    result = kicad_export.export(ui.state.project, "board")
    for name, data in result.files.items():
        (tmp_path / name).parent.mkdir(exist_ok=True, parents=True)
        (tmp_path / name).write_bytes(data)
    back = kicad_import.load(tmp_path / result.project_file).project.board
    found = {c.ref: c.shape_ref(back.output) for c in back.components}
    assert found[part.ref].path == shape.path and (found[other.ref] is None or found[other.ref].path != shape.path)


def test_one_of_several_is_edited_in_the_view(ui):  # noqa: F811
    window = open_window(ui)
    window.view.look("top")
    one, other = twins(ui)[:2]
    name = one.footprint.name
    count = len([c for c in ui.board.components if c.footprint.name == name])
    now = lambda c: ui.board.objects[c.id].shape_ref(ui.board.output)  # noqa: E731
    click(window, spot(window, one))
    assert window.scope.currentText() == one.ref and window.same.isHidden() and window.scope.isEnabled()
    window.use_file(STEP)
    assert now(one) and now(other) is None and window.memory.find(one.footprint) is None
    assert window.scope.currentText() == f"{one.ref}, own shape" and not window.same.isHidden()
    assert window.view.scene.shapes[one.id] is window.own[one.id].mesh
    row = window.table.currentRow()
    assert window.table.item(row, 1).text() == "Typical body +1"
    window.nudge("higher")
    assert now(one).offset[2] == window.step.value and now(other) is None
    window.back.click()
    assert now(one).offset[2] == 0
    # All at once keeps the difference, until all get the same.
    window.scope.setCurrentIndex(0)
    window.scope.activated.emit(0)
    assert len(ui.state.selection) == count and window.scope.currentText().startswith(f"All {count} parts")
    window._select_parts({one.id})
    window._edit("offset2", "4")
    window.spread.click()
    assert now(one) == now(other) and now(other).offset[2] == 4 and not ui.board.objects[one.id].model
    assert window.memory.find(one.footprint).offset[2] == 4  # what all have is remembered
    window._select_parts({other.id})
    window.typical.click()
    assert now(other) is None and now(one).offset[2] == 4
    window.same.click()
    assert now(other) == now(one)
    while window.back.isEnabled():
        window.back.click()
    assert now(one) is None and now(other) is None
    # A copy takes the shape along.
    window._select_parts({one.id})
    window.use_file(STEP)
    changes = ops.duplicate(ui.board, [one.id], 1_000_000, 0)
    assert changes and all(c.model == now(one) for c in changes.values() if isinstance(c, Component))


def test_the_search_is_for_the_part_it_was_opened_for(ui):  # noqa: F811
    window = open_window(ui)
    one, other = twins(ui)[:2]
    ref = find_shapes("", one.footprint)[0].ref
    window._select_parts({one.id})
    window.search()
    assert one.ref in ui.w._shape_finder.context.text()
    window._select_parts({other.id})
    ui.w._shape_finder.chosen.emit(one.footprint.name, ref)
    assert ui.board.objects[one.id].model == ref and ui.board.objects[other.id].model is None
    assert window.shown_part().id == one.id
    window._row_chosen()  # all of them
    window.search()
    ui.w._shape_finder.chosen.emit(one.footprint.name, ref)
    assert ui.board.output.model(one.footprint.name) == ref and ui.board.objects[one.id].model is None


def test_the_3d_tab_is_there_from_the_start(ui, tmp_path):  # noqa: F811
    from circuitforge.ui.main_window import MainWindow

    titles = lambda w: [w.tabs.tabText(i) for i in range(w.tabs.count())]  # noqa: E731
    assert titles(ui.w) == ["Schematic", "PCB", "3D view"] and ui.w._view3d is None
    ui.w.open_example()
    ui.w.tabs.setCurrentIndex(2)  # a click on the tab
    ui.settle()
    assert ui.w._view3d.isVisible() and titles(ui.w) == ["Schematic", "PCB", "3D view"]
    assert ui.w.tabs.currentWidget() is ui.w._view3d
    ui.w._close_tab(2)
    again = MainWindow(ui.w.settings, tmp_path)
    assert titles(again) == ["Schematic", "PCB"]  # who closes it does not get it back
    again.show_3d()
    assert titles(MainWindow(ui.w.settings, tmp_path)) == ["Schematic", "PCB", "3D view"]
