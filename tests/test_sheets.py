"""Schematics with several sheets: names join them, moves keep the connections, and files keep them."""

from __future__ import annotations

import json

import pytest

from circuitforge.ai.answers import Change
from circuitforge.ai.context import Design, Scope, build_context
from circuitforge.ai.proposals import plan
from circuitforge.core import sheet_ops
from circuitforge.core.document import Document
from circuitforge.core.erc import run_erc
from circuitforge.core.example import build_example
from circuitforge.core.examples import EXAMPLES, open_example
from circuitforge.core.model import IntegrityError
from circuitforge.core.netlist import build_netlist
from circuitforge.core.ops import OperationError
from circuitforge.core.project import FORMAT_VERSION, ProjectError, loads, to_dict
from circuitforge.core.schematic import (
    FIRST,
    GRID,
    PAGES_ID,
    SETTINGS,
    Label,
    Schematic,
    Sheet,
    SheetList,
    Wire,
    sheet_of,
)
from circuitforge.core.sheet_edits import add_part, connect_pin
from circuitforge.core.symbols import symbol_library
from circuitforge.core.sync import plan_board_update

LIB = symbol_library()


def dumps(project):
    return json.dumps(to_dict(project))


def nets(sch):
    """What is connected, whatever the names of the objects are."""
    refs = {s.id: s.ref for s in sch.parts}
    return {
        (n.name if n.named else "", frozenset((refs[p.symbol.id], p.pin.number) for p in n.pins))
        for n in build_netlist(sch).nets
        if len(n.pins) > 1 or n.named
    }


def two_sheets():
    """R1 on the first sheet and R2 on the second one, at the same place."""
    doc = Document(Schematic())
    second, changes = sheet_ops.add_sheet(doc.design, "Power")
    doc.execute("Sheet", changes)
    ids = []
    for page in (FIRST, second):
        key, changes = sheet_ops.add_symbol(doc.design, LIB["Resistor"], (40 * GRID, 40 * GRID), sheet=page)
        doc.execute("Part", changes)
        ids.append(key)
    return doc, second, ids


def test_places_join_on_one_sheet_only_and_names_on_all():
    doc, second, (r1, r2) = two_sheets()
    sch = doc.design
    assert [s.name for s in sch.sheets] == ["Sheet 1", "Power"] and {s.ref for s in sch.parts} == {"R1", "R2"}
    pin = next(p for p in sch.objects[r1].symbol.pins if p.number == "1")
    at = sch.objects[r1].pin_position(pin)
    net = build_netlist(sch)
    assert net.by_pin[r1, "1"] is not net.by_pin[r2, "1"]  # although they lie at the same place
    for page in (FIRST, second):
        doc.execute("Label", sheet_ops.add_label(at, "SIGNAL", 0, page))
    found = build_netlist(sch).by_pin[r1, "1"]
    assert {p.symbol.ref for p in found.pins} == {"R1", "R2"} and found.sheets() == {FIRST, second}
    assert sch.on(second).parts == [sch.objects[r2]]
    # Power symbols do the same, and a wire has no effect on another sheet.
    other = next(p for p in sch.objects[r1].symbol.pins if p.number == "2")
    low = sch.objects[r1].pin_position(other)
    doc.execute("Wire", sheet_ops.add_wires([at, (at[0], at[1] + GRID), (low[0] + 9 * GRID, at[1] + GRID)], second))
    for page in (FIRST, second):
        doc.execute("Ground", sheet_ops.add_symbol(sch, LIB["GND"], low, sheet=page)[1])
    assert {p.symbol.ref for p in build_netlist(sch).by_pin[r2, "2"].pins} == {"R1", "R2"}


def test_sheets_are_added_named_ordered_and_deleted():
    doc, second, (_, r2) = two_sheets()
    sch = doc.design
    with pytest.raises(OperationError):
        sheet_ops.rename_sheet(sch, second, "sheet 1")
    with pytest.raises(OperationError):
        sheet_ops.rename_sheet(sch, second, "  ")
    doc.execute("Name", sheet_ops.rename_sheet(sch, second, " Supply "))
    doc.execute("Order", sheet_ops.order_sheets(sch, [second, FIRST]))
    assert [s.name for s in sch.sheets] == ["Supply", "Sheet 1"]
    with pytest.raises(OperationError):
        sheet_ops.order_sheets(sch, [second])
    with pytest.raises(IntegrityError):  # its part would be nowhere
        sch.apply({PAGES_ID: SheetList((Sheet(FIRST, "Sheet 1"),))})
    doc.execute("Delete", sheet_ops.remove_sheet(sch, second))
    assert r2 not in sch.objects and [s.id for s in sch.sheets] == [FIRST]
    with pytest.raises(OperationError):
        sheet_ops.remove_sheet(sch, FIRST)
    doc.undo()
    assert r2 in sch.objects and sch.sheet_name(second) == "Supply"


@pytest.mark.parametrize("key", [e.key for e in EXAMPLES])
def test_any_half_of_a_circuit_can_move_to_another_sheet(key):
    sch = open_example(key).schematic
    before, problems = nets(sch), len(run_erc(sch).issues)
    parts = sorted(sch.parts, key=lambda s: s.position)
    for chosen in (parts[: len(parts) // 2], parts[::2], parts[-1:]):
        copy = Schematic(dict(sch.objects))
        second, changes = sheet_ops.add_sheet(copy, "Second")
        copy.apply(changes)
        copy.apply(sheet_ops.move_to_sheet(copy, [s.id for s in chosen], second))
        assert {s.id for s in copy.parts if s.sheet == second} == {s.id for s in chosen}
        # Nets without a name may get one from the label that joins them now.
        assert {pins for _, pins in nets(copy)} == {pins for _, pins in before}
        assert {n for n, _ in before} - {""} <= {n for n, _ in nets(copy)}
        assert len(run_erc(copy).issues) <= problems
        assert not build_netlist(copy).loose_ends
        # And back again.
        copy.apply(sheet_ops.move_to_sheet(copy, [s.id for s in chosen], FIRST))
        assert {pins for _, pins in nets(copy)} == {pins for _, pins in before}


def test_everything_can_move_and_nothing_cannot():
    sch = build_example().schematic
    second, changes = sheet_ops.add_sheet(sch)
    sch.apply(changes)
    moved = sheet_ops.move_to_sheet(sch, list(sch.objects), second)
    assert set(moved) == set(sch.objects) - set(SETTINGS)  # without a cut there are no new labels
    for wrong in ([], ["nothing"]):
        with pytest.raises(OperationError):
            sheet_ops.move_to_sheet(sch, wrong, second)
    with pytest.raises(OperationError):
        sheet_ops.move_to_sheet(sch, list(sch.objects), "nowhere")


def test_the_board_does_not_care_about_sheets():
    project = build_example()
    sch = project.schematic
    second, changes = sheet_ops.add_sheet(sch)
    sch.apply(changes)
    u1 = next(s for s in sch.parts if s.ref == "U1")
    sch.apply(sheet_ops.move_to_sheet(sch, [u1.id], second))
    assert not plan_board_update(sch, project.board).differences


def test_new_parts_and_joins_work_over_sheets():
    doc, second, (_, r2) = two_sheets()
    sch = doc.design
    doc.execute("Join", connect_pin(sch, "R1.1", "R2.1"))
    assert {p.symbol.ref for p in build_netlist(sch).by_pin[r2, "1"].pins} == {"R1", "R2"}
    part, changes = add_part(sch, "Capacitor", "100n", [("1", "GND")], near="R2")
    doc.execute("Add", changes)
    assert sch.objects[part.id].sheet == second


def test_references_follow_the_order_of_the_sheets():
    doc, second, (r1, r2) = two_sheets()
    doc.execute("Order", sheet_ops.order_sheets(doc.design, [second, FIRST]))
    doc.execute("Number", sheet_ops.annotate(doc.design, everything=True))
    assert doc.design.objects[r2].ref == "R1" and doc.design.objects[r1].ref == "R2"


def test_files_keep_the_sheets_and_older_ones_get_one():
    project = open_example("ethernet-board")
    text = dumps(project)
    again = loads(text)
    assert again.schematic.objects == project.schematic.objects
    assert [s.name for s in again.schematic.sheets] == ["Power and USB", "Processor", "Ethernet", "Card and connectors"]
    raw = json.loads(dumps(build_example()))
    assert raw["format_version"] == FORMAT_VERSION == 12
    old = json.loads(json.dumps(raw))
    old["format_version"] = 11
    del old["schematic"]["sheets"]
    for kind in ("parts", "wires", "junctions", "labels", "no_connects"):
        for obj in old["schematic"][kind]:
            del obj["sheet"]
    opened = loads(json.dumps(old)).schematic
    assert [s.name for s in opened.sheets] == ["Sheet 1"] and len(opened.symbols) == len(raw["schematic"]["parts"])
    for break_it in (
        lambda s: s["parts"][0].update(sheet="elsewhere"),
        lambda s: s.update(sheets=[]),
        lambda s: s.update(sheets=[{"id": "sheet1", "name": "A"}, {"id": "sheet1", "name": "B"}]),
        lambda s: s.update(sheets="all"),
    ):
        bad = json.loads(json.dumps(raw))
        break_it(bad["schematic"])
        with pytest.raises(ProjectError):
            loads(json.dumps(bad))


def test_the_assistant_sees_and_changes_sheets():
    project = build_example()
    board, sch = project.board, project.schematic
    result = plan(
        [
            Change("move_to_sheet", "R1, C1", value="Timing"),
            Change("move_to_sheet", "C2", value="timing"),
            Change("rename_sheet", "Sheet 1", value="Main"),
            Change("move_to_sheet", "R99", value="Timing"),
            Change("move_to_sheet", "R1"),
            Change("rename_sheet", "Nothing", value="X"),
        ],
        board,
        sch,
    )
    assert [bool(s.problem) for s in result.steps] == [False, False, False, True, True, True]
    assert "new sheet Timing" in result.steps[0].text and "C2 to the sheet Timing" in result.steps[1].text
    after = result.sheet_after
    assert [s.name for s in after.sheets] == ["Main", "Timing"]
    assert {s.ref for s in after.on(after.sheets[1].id).parts} == {"R1", "C1", "C2"}
    assert {pins for _, pins in nets(after)} == {pins for _, pins in nets(sch)}
    rows = {p["ref"]: p for p in build_context(Design(board, after), Scope.SCHEMATIC, 40_000).data["parts"]}
    assert rows["R1"]["sheet"] == "Timing" and rows["U1"]["sheet"] == "Main"
    assert all("sheet" not in p for p in build_context(Design(board, sch), Scope.ALL, 40_000).data["parts"])


def test_the_large_example_reads_like_a_plan():
    sch = open_example("ethernet-board").schematic
    where = {s.ref: sch.sheet_name(s.sheet) for s in sch.parts}
    assert where["U1"] == "Processor" and where["J1"] == "Power and USB" and where["U2"] == "Ethernet"
    for page in sch.sheets:
        assert sch.on(page.id).parts
    assert all(sheet_of(o) for o in sch.objects.values() if isinstance(o, (Wire, Label)))
