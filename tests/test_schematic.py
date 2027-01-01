"""Schematic model, netlist, rules check, synchronisation and file format."""

from __future__ import annotations

import json
import random
from dataclasses import replace
from pathlib import Path

import pytest

from circuitforge.core import ops, project, sheet_ops
from circuitforge.core.connectivity import analyse
from circuitforge.core.document import Document
from circuitforge.core.erc import RULES, pin_map_problems, run_erc
from circuitforge.core.example import build_example
from circuitforge.core.library import builtin_library
from circuitforge.core.model import Board, IntegrityError, Layer, Net, Trace
from circuitforge.core.netlist import build_netlist
from circuitforge.core.ops import OperationError
from circuitforge.core.project import Project, ProjectError
from circuitforge.core.rules import OFF
from circuitforge.core.schematic import (
    FIRST,
    GRID,
    SETTINGS,
    Junction,
    PinDef,
    PinType,
    Schematic,
    Symbol,
    SymbolDef,
    SymbolShape,
    Wire,
)
from circuitforge.core.symbols import search_symbols, symbol_library
from circuitforge.core.sync import Kind, plan_board_update, plan_schematic_update
from circuitforge.core.units import mm

LIB = symbol_library()


class Sheet:
    """Builds small circuits. Coordinates are 50 mil steps."""

    def __init__(self):
        self.doc = Document(Schematic())

    sch = property(lambda self: self.doc.design)

    def add(self, name, x, y, rotation=0, symbol=None, **fields) -> str:
        key, changes = sheet_ops.add_symbol(self.sch, symbol or LIB[name], (x * GRID, y * GRID), rotation)
        self.doc.execute("Add", {key: replace(changes[key], **fields)})
        return key

    def wire(self, *points):
        self.doc.execute("Wire", sheet_ops.add_wires((x * GRID, y * GRID) for x, y in points))

    def label(self, text, x, y):
        self.doc.execute("Label", sheet_ops.add_label((x * GRID, y * GRID), text))

    def mark(self, x, y):
        self.doc.execute("Mark", sheet_ops.toggle_no_connect(self.sch, (x * GRID, y * GRID)))

    def nets(self) -> dict[str, list[str]]:
        return {n.name: [p.label for p in n.pins] for n in build_netlist(self.sch).nets if n.pins}

    def codes(self) -> list[str]:
        return sorted(i.code for i in run_erc(self.sch).issues)


def device(*types: PinType, name="Device") -> SymbolDef:
    """A part whose pins stick out to the left, two steps apart."""
    pins = tuple(PinDef(str(i + 1), f"P{i + 1}", 0, -2 * i * GRID, 0, GRID, t) for i, t in enumerate(types))
    box = SymbolShape(((GRID, GRID), (3 * GRID, GRID), (3 * GRID, -20 * GRID), (GRID, -20 * GRID), (GRID, GRID)))
    return SymbolDef(name, "Test", "", "U", pins, (box,))


# -- library -------------------------------------------------------------------


def test_symbol_library():
    assert {"Power", "Passive", "Diodes", "Transistors", "Connectors", "Integrated circuits"} <= {
        s.category for s in LIB.values()
    }
    assert [s.name for s in search_symbols("led emitting")] == ["LED"]


@pytest.mark.parametrize("symbol", LIB.values(), ids=lambda s: s.name)
def test_symbol_is_sound(symbol):
    numbers = [p.number for p in symbol.pins]
    assert len(set(numbers)) == len(numbers)
    positions = [(p.x, p.y) for p in symbol.pins]
    assert len(set(positions)) == len(positions)
    assert all(x % GRID == 0 and y % GRID == 0 for x, y in positions), "pins must be on the grid"
    if symbol.power or symbol.virtual:
        return
    assert symbol.footprints, "every part needs a footprint to choose"
    part = Symbol("s", "X1", "", symbol, (0, 0))
    for name in symbol.footprints:
        footprint = builtin_library()[name]
        assert not pin_map_problems(part, footprint)
        assert set(footprint.pad_numbers) == set(numbers)


# -- netlist -------------------------------------------------------------------


def test_wires_join_at_ends_and_tees_but_not_at_crossings():
    s = Sheet()
    s.add("Resistor", 0, 0)  # pins at x = -4 and 4
    s.add("Resistor", 20, 0)
    s.add("Resistor", 12, 10, 90)  # pins at y = 6 and 14
    s.add("Resistor", 12, -10, 90)
    s.wire((4, 0), (16, 0))
    s.wire((12, 6), (12, -6))
    nets = s.nets()
    assert nets["N_R1_2"] == ["R1.2", "R2.1"] and nets["N_R3_1"] == ["R3.1", "R4.2"]
    assert not build_netlist(s.sch).dots
    s.doc.execute("Junction", sheet_ops.toggle_junction(s.sch, (12 * GRID, 0)))
    assert s.nets()["N_R1_2"] == ["R1.2", "R2.1", "R3.1", "R4.2"]
    assert build_netlist(s.sch).dots == {(FIRST, (12 * GRID, 0))}
    s.doc.execute("Junction", sheet_ops.toggle_junction(s.sch, (12 * GRID, 0)))
    assert len(s.nets()["N_R1_2"]) == 2
    with pytest.raises(OperationError):
        sheet_ops.toggle_junction(s.sch, (5 * GRID, 0))


def test_tee_needs_no_junction():
    s = Sheet()
    s.add("Resistor", 0, 0)
    s.add("Resistor", 20, 0)
    s.add("Resistor", 12, 10, 90)
    s.wire((4, 0), (16, 0))
    s.wire((12, 6), (12, 0))
    netlist = build_netlist(s.sch)
    assert len(netlist.by_pin[s.sch.parts[0].id, "2"].pins) == 3
    assert netlist.dots == {(FIRST, (12 * GRID, 0))}


def test_pins_that_touch_are_joined():
    s = Sheet()
    s.add("Resistor", 0, 0)
    s.add("Resistor", 8, 0)
    assert s.nets()["N_R1_2"] == ["R1.2", "R2.1"]


def test_labels_and_power_symbols_join_by_name():
    s = Sheet()
    s.add("Resistor", 0, 0)
    s.add("Resistor", 0, 20)
    s.label("SIG", 4, 0)
    s.label("sig", 4, 20)
    s.add("GND", -4, 0)
    s.add("GND", -4, 20)
    nets = s.nets()
    assert nets == {"GND": ["R1.1", "R2.1"], "SIG": ["R1.2", "R2.2"]}
    s.label("RETURN", -4, 0)
    assert "GND" in s.nets(), "a supply names its net before a label does"


def test_made_up_names_do_not_collide_with_drawn_names():
    s = Sheet()
    s.add("Resistor", 0, 0)
    s.add("Resistor", 0, 20)
    s.label("N_R1_1", 4, 20)
    names = [n.name for n in build_netlist(s.sch).nets]
    assert len({n.casefold() for n in names}) == len(names)


def test_slanted_wires_connect():
    s = Sheet()
    s.add("Resistor", 0, 0)
    s.add("Resistor", 20, 10)
    s.wire((4, 0), (16, 10))
    s.wire((10, 5), (10, 20))
    assert s.nets()["N_R1_2"] == ["R1.2", "R2.1"]
    assert build_netlist(s.sch).dots == {(FIRST, (10 * GRID, 5 * GRID))}


# -- operations ----------------------------------------------------------------


def lands_on_another_net(sch, changes, key, before) -> bool:
    """Whether the edited object alone, before anything follows it, already joins nets."""
    alone = Schematic({**sch.objects, key: changes[key]})
    group = {pin: i for i, pins in enumerate(before) for pin in pins}
    return any(len({group[p] for p in pins}) > 1 for pins in build_netlist(alone).partition())


def check_follow(sch, edit, key, before) -> None:
    changes = edit(sch)
    trial = Schematic(dict(sch.objects))
    trial.apply(changes)
    after = build_netlist(trial).partition()
    assert all(any(pins <= new for new in after) for pins in before), "a connection was lost"
    if not lands_on_another_net(sch, changes, key, before):
        assert after == before


def test_example_survives_moves_of_every_part():
    """Moving, turning and mirroring keeps wires attached and never joins other nets."""
    sch = build_example().schematic
    before = build_netlist(sch).partition()
    for part in sch.parts:
        for dx, dy in ((2, 0), (0, 3), (-2, -1), (4, 4)):
            check_follow(
                sch, lambda t, k=part.id, d=(dx, dy): sheet_ops.move(t, [k], *(v * GRID for v in d)), part.id, before
            )
    # Moving everything at once only shifts the drawing.
    everything = [k for k in sch.objects if k not in SETTINGS]
    moved = Schematic(dict(sch.objects))
    changes = sheet_ops.move(moved, everything, 10 * GRID, 0)
    assert set(changes) == set(everything)
    moved.apply(changes)
    assert build_netlist(moved).partition() == before


def test_wires_bend_when_a_part_moves():
    s = Sheet()
    a = s.add("Resistor", 0, 0)
    s.add("Resistor", 20, 0)
    s.wire((4, 0), (16, 0))
    s.doc.execute("Move", sheet_ops.move(s.sch, [a], 0, 5 * GRID))
    assert len(s.sch.wires) == 2
    assert all(w.start[0] == w.end[0] or w.start[1] == w.end[1] for w in s.sch.wires)
    assert s.nets()["N_R1_2"] == ["R1.2", "R2.1"]
    s.doc.undo()
    assert len(s.sch.wires) == 1


def test_moving_a_wire_leaves_pins_in_place():
    s = Sheet()
    s.add("Resistor", 0, 0)
    s.wire((4, 0), (10, 0))
    wire = s.sch.wires[0].id
    s.doc.execute("Move", sheet_ops.move(s.sch, [wire], 0, 2 * GRID))
    assert s.sch.symbols[0].position == (0, 0)


def test_turning_parts_keeps_nets():
    sch = build_example().schematic
    before = build_netlist(sch).partition()
    for part in sch.parts:
        for degrees in (90, 180, 270):
            check_follow(sch, lambda t, k=part.id, d=degrees: sheet_ops.rotate(t, [k], d), part.id, before)
        check_follow(sch, lambda t, k=part.id: sheet_ops.mirror(t, [k]), part.id, before)


def test_dragging_a_wire_keeps_it_connected():
    s = Sheet()
    s.add("Resistor", 0, 0)
    s.add("Resistor", 20, 0)
    s.add("Resistor", 10, 12, 90)
    s.wire((4, 0), (16, 0))
    s.wire((10, 8), (10, 0))
    before = build_netlist(s.sch).partition()
    wire = s.sch.wires[0].id
    s.doc.execute("Move", sheet_ops.move(s.sch, [wire], 0, -3 * GRID))
    assert build_netlist(s.sch).partition() == before


def test_random_sheet_edits_undo_and_save():
    rng = random.Random(3)
    doc = Document(build_example().schematic)
    states = [dict(doc.design.objects)]
    for _ in range(120):
        sch = doc.design
        ids = rng.sample([k for k in sch.objects if k not in SETTINGS], rng.randint(1, 4))
        action = rng.randrange(6)
        if action == 0:
            changes = sheet_ops.move(sch, ids, rng.randrange(-4, 5) * GRID, rng.randrange(-4, 5) * GRID)
        elif action == 1:
            changes = sheet_ops.rotate(sch, ids, 90)
        elif action == 2:
            changes = sheet_ops.mirror(sch, ids)
        elif action == 3:
            changes = sheet_ops.duplicate(sch, ids, 5 * GRID, 5 * GRID)
        elif action == 4:
            changes = sheet_ops.delete(sch, ids[:1])
        else:
            changes = sheet_ops.annotate(sch, everything=True)
        if doc.execute("edit", changes):
            states.append(dict(sch.objects))
        run_erc(sch)
    raw = json.loads(json.dumps(project.to_dict(Project(schematic=doc.design))))
    assert project.from_dict(raw).schematic.objects == doc.design.objects
    for expected in reversed(states):
        assert doc.design.objects == expected
        doc.undo()


def test_mirror_twice_and_four_turns_are_identity():
    s = Sheet()
    key = s.add("Transistor_NPN", 10, 10, 90)
    before = s.sch.objects[key]
    for _ in range(2):
        s.doc.execute("Mirror", sheet_ops.mirror(s.sch, [key]))
    assert s.sch.objects[key] == before
    for _ in range(4):
        s.doc.execute("Turn", sheet_ops.rotate(s.sch, [key], 90))
    assert s.sch.objects[key] == before


def test_references_and_annotation():
    s = Sheet()
    a = s.add("Resistor", 40, 0, ref="R?")
    b = s.add("Resistor", 0, 0, ref="R?")
    c = s.add("Resistor", 0, 60, ref="R7")
    s.doc.execute("Number", sheet_ops.annotate(s.sch))
    refs = {k: s.sch.objects[k].ref for k in (a, b, c)}
    assert refs == {b: "R1", a: "R2", c: "R7"}
    s.doc.execute("Renumber", sheet_ops.annotate(s.sch, everything=True))
    assert [s.sch.objects[k].ref for k in (c, b, a)] == ["R1", "R2", "R3"]
    with pytest.raises(OperationError):
        sheet_ops.set_reference(s.sch, a, "r1")
    for bad in ("", "R", "R 1", "?"):
        with pytest.raises(OperationError):
            sheet_ops.set_reference(s.sch, a, bad)
    assert sheet_ops.set_reference(s.sch, a, "R?")


def test_sheet_integrity():
    s = Sheet()
    with pytest.raises(IntegrityError):
        s.doc.execute("Bad", {"erc": None})
    with pytest.raises(IntegrityError):
        s.doc.execute("Bad", {"w": Wire("w", (0, 0), (0, 0))})
    with pytest.raises(OperationError):
        sheet_ops.add_label((0, 0), "two words")


# -- rules check ---------------------------------------------------------------


def test_example_passes_the_rules_check():
    assert run_erc(build_example().schematic).issues == []


def test_unconnected_pins():
    s = Sheet()
    s.add("", 0, 0, symbol=device(PinType.INPUT, PinType.PASSIVE, PinType.NOT_CONNECTED), footprint="SOT-23")
    assert s.codes() == ["input-unconnected", "pin-unconnected"]
    s.mark(0, 0)
    s.mark(0, -2)
    assert s.codes() == []
    s.wire((0, 0), (-5, 0))
    s.add("Resistor", -9, 0)
    assert "no-connect-used" in s.codes()


@pytest.mark.parametrize(
    ("a", "b", "expected"),
    [
        (PinType.OUTPUT, PinType.OUTPUT, "output-conflict"),
        (PinType.POWER_OUT, PinType.POWER_OUT, "output-conflict"),
        (PinType.OUTPUT, PinType.POWER_OUT, "output-conflict"),
        (PinType.OUTPUT, PinType.TRI_STATE, "pin-conflict"),
        (PinType.OUTPUT, PinType.OPEN_COLLECTOR, "pin-conflict"),
        (PinType.OPEN_COLLECTOR, PinType.OPEN_COLLECTOR, None),
        (PinType.TRI_STATE, PinType.TRI_STATE, None),
        (PinType.OUTPUT, PinType.INPUT, None),
        (PinType.PASSIVE, PinType.OUTPUT, None),
        (PinType.INPUT, PinType.INPUT, "input-undriven"),
        (PinType.POWER_IN, PinType.PASSIVE, "power-missing"),
        (PinType.POWER_IN, PinType.POWER_OUT, None),
        (PinType.NOT_CONNECTED, PinType.PASSIVE, "no-connect-used"),
    ],
)
def test_pin_types(a, b, expected):
    s = Sheet()
    s.add("", 0, 0, symbol=device(a), footprint="x")
    s.add("", 0, 10, symbol=device(b), footprint="x")
    s.wire((0, 0), (0, 10))
    assert [c for c in s.codes() if c != "footprint-unknown"] == ([expected] if expected else [])


def test_supply_rules():
    s = Sheet()
    s.add("", 0, 0, symbol=device(PinType.POWER_IN), footprint="x")
    s.add("VCC", 0, 0)
    assert s.codes() == ["footprint-unknown"]
    s.add("+5V", 0, 0)
    assert "power-short" in s.codes()


def test_names():
    s = Sheet()
    s.add("Resistor", 0, 0)
    s.add("Resistor", 20, 0)
    s.wire((4, 0), (16, 0))
    s.label("A", 6, 0)
    s.label("a", 8, 0)
    assert "name-case" in s.codes() and "name-conflict" not in s.codes()
    s.label("B", 10, 0)
    assert "name-conflict" in s.codes()
    s.label("ALONE", -4, 0)
    assert "label-single" in s.codes()


def test_drawing_mistakes():
    s = Sheet()
    s.add("Resistor", 0, 0)
    s.wire((4, 0), (10, 0))
    s.label("X", 30, 30)
    codes = s.codes()
    assert "wire-loose" in codes and "mark-floating" in codes


def test_part_rules():
    s = Sheet()
    s.add("Resistor", 0, 0, ref="R1", footprint=None)
    s.add("Resistor", 20, 0, ref="r1", footprint="Nonsense")
    s.add("Resistor", 40, 0, ref="R?", footprint="DIP-8_W7.62")
    three = s.add("Connector_03", 60, 0, footprint="R_0805")
    codes = s.codes()
    for expected in ("duplicate-reference", "footprint-missing", "footprint-unknown", "not-annotated", "pad-unused",
                     "pin-map-invalid"):  # fmt: skip
        assert expected in codes
    s.doc.execute("Map", sheet_ops.set_footprint(s.sch, [three], "SOT-23"))
    s.doc.execute("Map", sheet_ops.set_pin_pad(s.sch, three, "1", "2"))
    assert any("both use pad 2" in i.text for i in run_erc(s.sch).issues)
    s.doc.execute("Map", sheet_ops.set_pin_pad(s.sch, three, "2", "1"))
    assert "pin-map-invalid" not in s.codes()


def test_rules_can_be_changed_and_exceptions_are_documented():
    s = Sheet()
    s.add("Resistor", 0, 0)
    assert s.codes() == ["pin-unconnected"] * 2
    s.doc.execute("Rule", sheet_ops.set_rule(s.sch, "pin-unconnected", "Error"))
    assert {i.severity for i in run_erc(s.sch).issues} == {"Error"}
    s.doc.execute("Rule", sheet_ops.set_rule(s.sch, "pin-unconnected", OFF))
    assert s.codes() == []
    s.doc.execute("Rule", sheet_ops.set_rule(s.sch, "pin-unconnected", None))
    issue = run_erc(s.sch).issues[0]
    with pytest.raises(OperationError):
        sheet_ops.add_exception(s.sch, issue.key, issue.text, " ")
    s.doc.execute("Accept", sheet_ops.add_exception(s.sch, issue.key, issue.text, "Test point"))
    result = run_erc(s.sch)
    assert len(result.issues) == 1 and result.excluded[0][1].reason == "Test point"
    # The exception stays with the pin when the part is moved or renamed, and is reported once it is obsolete.
    part = s.sch.parts[0].id
    s.doc.execute("Move", sheet_ops.move(s.sch, [part], GRID, 0))
    s.doc.execute("Name", sheet_ops.set_reference(s.sch, part, "R9"))
    assert len(run_erc(s.sch).excluded) == 1
    s.doc.execute("Delete", sheet_ops.delete(s.sch, [part]))
    assert len(run_erc(s.sch).unused) == 1
    s.doc.execute("Tidy", sheet_ops.remove_exception(s.sch, issue.key))
    assert not run_erc(s.sch).unused


def test_every_rule_has_an_explanation():
    assert all(r.title and r.id == key for key, r in RULES.items())


# -- synchronisation -----------------------------------------------------------


def apply_plan(project_: Project, **options):
    plan = plan_board_update(project_.schematic, project_.board, **options)
    assert not plan.problems, plan.problems
    project_.board.apply(plan.changes)
    again = plan_board_update(project_.schematic, project_.board, **options)
    assert not again.differences and not again.changes, "an update must leave nothing to do"
    return plan


def pads_by_net(board: Board) -> dict[str, set[str]]:
    return {n.name: set(board.pad_labels_on(n.id)) for n in board.nets}


def test_example_schematic_and_board_agree():
    p = build_example()
    plan = plan_board_update(p.schematic, p.board)
    assert not plan.differences and not plan.changes and len(plan.board_only) == 4
    assert plan_schematic_update(p.schematic, p.board) == ([], {})


def test_new_board_from_schematic():
    p = build_example()
    expected = pads_by_net(p.board)
    p.board = Board()
    p.board.apply(ops.set_outline(ops.rectangle((0, 0), (mm(50), mm(40)))))
    plan = apply_plan(p)
    assert [d.subject for d in plan.differences if d.kind is Kind.ADD] == [s.ref for s in p.schematic.parts]
    assert pads_by_net(p.board) == expected
    # New parts wait beside the board without touching it or each other.
    boxes = [p.board.object_bbox(c) for c in p.board.components]
    assert all(b[0] > mm(50) for b in boxes)
    for i, a in enumerate(boxes):
        assert not any(a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3] for b in boxes[:i])


def test_board_made_before_the_schematic_is_adopted():
    p = build_example()
    for comp in p.board.components:
        p.board.apply({comp.id: replace(comp, symbol=None)})
    before = p.board.traces
    plan = apply_plan(p)
    assert {d.text for d in plan.differences} == {"Link the board part to its symbol"}
    assert p.board.traces == before


def test_renamed_net_keeps_its_copper():
    p = build_example()
    label = next(x for x in p.schematic.labels if x.text == "OUT")
    p.schematic.apply({label.id: replace(label, text="BLINK")})
    old = p.board.net_by_name("OUT")
    plan = apply_plan(p)
    assert [(d.subject, d.text) for d in plan.differences] == [("OUT", "Rename to BLINK")]
    assert p.board.objects[old.id].name == "BLINK"
    assert not analyse(p.board).rats


def test_merged_nets_take_their_copper_along():
    p = build_example()
    for x in p.schematic.labels:
        if x.text == "DISCH":
            p.schematic.apply({x.id: replace(x, text="TIMING")})
    apply_plan(p)
    assert p.board.net_by_name("DISCH") is None
    result = analyse(p.board)
    assert not result.shorts and len(result.rats) == 1


def test_value_reference_footprint_and_removal():
    p = build_example()
    sch = p.schematic
    r1, r2, c2 = (next(s for s in sch.parts if s.ref == r) for r in ("R1", "R2", "C2"))
    place = next(c for c in p.board.components if c.ref == "R1").position
    sch.apply({r1.id: replace(r1, ref="R9", value="2k2", footprint="R_1206")})
    sch.apply(sheet_ops.delete(sch, [c2.id]))
    plan = plan_board_update(sch, p.board, remove_missing=False)
    assert not any(d.kind is Kind.REMOVE for d in plan.differences)
    apply_plan(p)
    refs = {c.ref: c for c in p.board.components}
    assert "C2" not in refs and "R1" not in refs and "H1" in refs
    assert (refs["R9"].value, refs["R9"].footprint.name, refs["R9"].position) == ("2k2", "R_1206", place)
    assert refs["R2"].symbol == r2.id


def test_pin_mapping_reaches_the_board():
    p = Project()
    s = Sheet()
    p.schematic = s.sch
    part = s.add("Transistor_NPN", 0, 0, footprint="TO-92_Wide")
    s.label("BASE", -4, 0)
    s.doc.execute("Map", sheet_ops.set_pin_pad(s.sch, part, "1", "2"))
    s.doc.execute("Map", sheet_ops.set_pin_pad(s.sch, part, "2", "1"))
    apply_plan(p)
    assert pads_by_net(p.board) == {"BASE": {"Q1.2"}}


def test_update_is_refused_with_reasons():
    s = Sheet()
    s.add("Resistor", 0, 0, ref="R?")
    s.add("Resistor", 0, 20, ref="R1", footprint=None)
    s.add("Resistor", 0, 40, ref="R2", footprint="SOT-23-5")
    s.add("Transistor_NPN", 0, 60, ref="Q1", footprint="R_0805")
    plan = plan_board_update(s.sch, Board())
    text = " ".join(plan.problems)
    assert not plan.changes and "R? has no number" in text and "R1 has no footprint" in text and "needs pad 3" in text


def test_two_board_parts_claiming_one_symbol():
    p = build_example()
    s = Sheet()
    s.add("Resistor", 0, 0, ref="H1")
    p.schematic = s.sch
    hole = next(c for c in p.board.components if c.ref == "H1")
    assert plan_board_update(s.sch, p.board).problems == [], "an unlinked part is adopted by its reference"
    others = len(plan_board_update(s.sch, p.board).board_only)
    p.board.apply({hole.id: replace(hole, symbol=s.sch.parts[0].id)})
    copy = replace(hole, id="cmp_copy", symbol=s.sch.parts[0].id)
    p.board.apply({copy.id: copy})
    assert len(plan_board_update(s.sch, p.board).board_only) == others + 1


def test_copies_of_board_parts_are_not_linked():
    p = build_example()
    r1 = next(c for c in p.board.components if c.ref == "R1")
    copy = next(iter(ops.duplicate(p.board, [r1.id], 0, mm(50)).values()))
    assert copy.symbol is None


def test_changes_on_the_board_return_to_the_schematic():
    p = build_example()
    r1 = next(c for c in p.board.components if c.ref == "R1")
    p.board.apply({r1.id: replace(r1, ref="R5", value="1k5")})
    differences, changes = plan_schematic_update(p.schematic, p.board)
    assert len(differences) == 2
    p.schematic.apply(changes)
    assert not plan_board_update(p.schematic, p.board).differences


def test_nets_of_board_only_parts_survive():
    p = build_example()
    extra = Net("net_x", "EXTRA")
    key, changes = ops.add_component(p.board, builtin_library()["R_0805"], (0, mm(60)), ref="R77")
    p.board.apply({extra.id: extra, **changes})
    p.board.apply(ops.assign_pads(p.board, [(key, "1")], extra.id))
    p.board.apply({"t": Trace("t", Layer.TOP, (0, mm(60)), (mm(5), mm(60)), mm(0.3), extra.id)})
    assert not plan_board_update(p.schematic, p.board).differences


# -- project files -------------------------------------------------------------


def test_version_1_projects_open():
    path = Path(__file__).parent / "data" / "version-1.0.cforge"
    assert json.loads(path.read_text(encoding="utf-8"))["format_version"] == 1
    old = project.load(path)
    assert old.schematic.empty and len(old.board.components) == 13 and len(old.board.traces) == 49
    assert not analyse(old.board).rats
    again = project.from_dict(project.to_dict(old))
    assert again.board.objects == old.board.objects


def test_schematic_is_saved_without_loss(tmp_path):
    p = build_example()
    part = p.schematic.parts[0]
    p.schematic.apply(sheet_ops.set_properties(p.schematic, part.id, [("MPN", "unknown"), (" ", "dropped")]))
    p.schematic.apply(sheet_ops.set_pin_pad(p.schematic, part.id, "1", "2"))
    p.schematic.apply(sheet_ops.set_rule(p.schematic, "wire-loose", OFF))
    p.schematic.apply(sheet_ops.add_exception(p.schematic, "k", "text", "because"))
    p.schematic.apply({"jun_1": Junction("jun_1", (0, 0))})
    path = tmp_path / "x.cforge"
    project.save(p, path)
    loaded = project.load(path)
    assert loaded.schematic.objects == p.schematic.objects and loaded.board.objects == p.board.objects


@pytest.mark.parametrize(
    "edit",
    [
        lambda s: s.pop("wires"),
        lambda s: s["wires"][0].update(end=s["wires"][0]["start"]),
        lambda s: s["parts"][0].update(rotation=45),
        lambda s: s["parts"][0].update(symbol="nope"),
        lambda s: s["parts"][0].update(mirrored="yes"),
        lambda s: s["parts"][0].update(id=s["parts"][1]["id"]),
        lambda s: s["labels"][0].update(text=5),
        lambda s: s["erc"]["severities"].update({"wire-loose": "Fatal"}),
        lambda s: s["symbols"]["LED"]["pins"][0].update(type="magic"),
    ],
)
def test_damaged_schematics_are_refused(edit):
    raw = json.loads(json.dumps(project.to_dict(build_example())))
    edit(raw["schematic"])
    with pytest.raises(ProjectError):
        project.from_dict(raw)
