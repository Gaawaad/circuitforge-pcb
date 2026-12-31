"""The user's own symbols and footprints, without the interface."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest

from circuitforge.core import part_model as pm
from circuitforge.core import part_updates, project, sheet_ops
from circuitforge.core.checks import Severity
from circuitforge.core.document import Document
from circuitforge.core.drafting import footprint_for
from circuitforge.core.erc import run_erc
from circuitforge.core.example import build_example
from circuitforge.core.geometry import dist
from circuitforge.core.library import builtin_library, footprint_library, search, set_project_footprints
from circuitforge.core.model import FootprintDef, PadDef, PadKind, PadShape
from circuitforge.core.ops import OperationError
from circuitforge.core.part_model import DrawItem, FootprintModel, PadItem, PinItem, SymbolModel
from circuitforge.core.part_templates import TEMPLATES, read_pins, row_name, symbol_for, symbol_from_pins
from circuitforge.core.project import Project
from circuitforge.core.schematic import GRID, PinType, SymbolDef
from circuitforge.core.symbols import builtin_symbols, search_symbols, set_own_symbols, symbol_library
from circuitforge.core.sync import plan_board_update
from circuitforge.core.units import mm
from circuitforge.core.user_library import LibraryError, Parts, UserLibrary, read_file, write_file


@pytest.fixture
def own(tmp_path):
    library = UserLibrary(tmp_path / "library")
    library.load()
    yield library
    empty = UserLibrary(tmp_path / "nothing")
    empty.load()
    set_project_footprints({})


def template(key, name="Mine", **values) -> FootprintDef:
    t = TEMPLATES[key]
    return replace(t.build({d.key: d.default for d in t.dimensions} | values), name=name, category="My parts")


def chip(name="CHIP", footprint="") -> SymbolDef:
    drawn = symbol_from_pins(read_pins("1 VCC\n2 IN\n3 GND\n4 OUT output"))
    return replace(drawn, name=name, footprints=(footprint,) if footprint else ())


def errors(model):
    return [p.text for p in model.problems() if p.severity is Severity.ERROR]


# -- library -------------------------------------------------------------------


def test_own_parts_are_kept_and_found(own, tmp_path):
    footprint, symbol = template("two_rows", "MY-8"), chip("MY-IC", "MY-8")
    own.save(footprint, symbol)
    again = UserLibrary(own.path.parent)
    again.load()
    assert again.parts.footprints == {"MY-8": footprint} and again.parts.symbols == {"MY-IC": symbol}
    assert footprint_library()["MY-8"] == footprint and symbol_library()["MY-IC"] == symbol
    assert [f.name for f in search("my-8")] == ["MY-8"] and search_symbols("my-ic") == [symbol]
    assert "MY-8" not in builtin_library() and "MY-IC" not in builtin_symbols()
    again.delete(FootprintDef, "MY-8")
    assert "MY-8" not in footprint_library() and "MY-IC" in symbol_library()


def test_names_of_builtin_parts_are_refused(own):
    with pytest.raises(LibraryError, match="built-in"):
        own.save(template("two_rows", "soic-8"))
    with pytest.raises(LibraryError, match="needs a name"):
        own.save(chip("  "))
    assert not own.path.exists()
    own.save(template("two_rows", "Mine"))
    own.save(template("two_pads", "MINE"))  # the same name in other letters
    assert list(own.parts.footprints) == ["MINE"]


def test_a_damaged_library_is_reported_and_kept(own):
    own.save(template("two_rows", "A"))
    own.save(template("two_rows", "B"))
    own.path.write_text("{ damaged", encoding="utf-8")
    again = UserLibrary(own.path.parent)
    again.load()
    assert "could not be read" in again.problem and list(again.parts.footprints) == ["A"]
    again.save(template("two_rows", "C"))
    assert set(read_file(again.path).footprints) == {"A", "C"}
    assert (own.path.parent / "my-parts-damaged-1.cflib").read_text(encoding="utf-8") == "{ damaged"


def test_a_library_of_a_newer_version_is_left_alone(own):
    own.save(chip())
    raw = json.loads(own.path.read_text(encoding="utf-8"))
    text = json.dumps({**raw, "format_version": 99})
    own.path.write_text(text, encoding="utf-8")
    with pytest.raises(LibraryError, match="newer version"):
        own.save(chip("OTHER"))
    assert own.path.read_text(encoding="utf-8") == text


@pytest.mark.parametrize("text", ["", "[]", "{}", '{"format": "circuitforge-library", "format_version": 1}'])
def test_files_that_are_no_library(tmp_path, text):
    path = tmp_path / "x.cflib"
    path.write_text(text, encoding="utf-8")
    with pytest.raises(LibraryError):
        read_file(path)


def test_two_windows_do_not_overwrite_each_other(own):
    other = UserLibrary(own.path.parent)
    other.load()
    own.save(chip("A"))
    other.save(chip("B"))
    assert set(read_file(own.path).symbols) == {"A", "B"}


def test_importing_never_replaces_anything(own, tmp_path):
    mine, theirs = template("two_rows", "PKG"), template("two_pads", "PKG")
    own.save(mine, chip("SAME", "R_0805"))
    path = tmp_path / "theirs.cflib"
    write_file(path, Parts({s.name: s for s in (chip("NEW", "PKG"), chip("SAME", "R_0805"))}, {"PKG": theirs}))
    assert own.take_in(read_file(path)) == {"PKG": "PKG_2"}
    assert own.parts.footprints["PKG"] == mine
    assert own.parts.footprints["PKG_2"] == replace(theirs, name="PKG_2")
    assert own.parts.symbols["NEW"].footprints == ("PKG_2",) and set(own.parts.symbols) == {"NEW", "SAME"}


# -- in a design ---------------------------------------------------------------


def test_an_own_part_goes_from_the_schematic_to_the_board(own):
    own.save(template("two_rows", "MY-4", pins=4), chip("MY-IC", "MY-4"))
    p = Project()
    _, changes = sheet_ops.add_symbol(p.schematic, symbol_library()["MY-IC"], (0, 0))
    p.schematic.apply(changes)
    assert not [i for i in run_erc(p.schematic).issues if "ootprint" in i.text]
    plan = plan_board_update(p.schematic, p.board)
    assert not plan.problems
    p.board.apply(plan.changes)
    assert [c.footprint.name for c in p.board.components] == ["MY-4"]
    assert footprint_for(chip(), "MY-4") == "MY-4"
    # A suggestion that is not in the library any more must not break the search.
    assert footprint_for(chip(footprint="GONE"), "SOIC-4") is None


def test_a_project_brings_its_own_footprints_along(own):
    own.save(template("two_rows", "MY-4", pins=4), chip("MY-IC", "MY-4"))
    p = Project()
    p.schematic.apply(sheet_ops.add_symbol(p.schematic, symbol_library()["MY-IC"], (0, 0))[1])
    raw = json.loads(json.dumps(project.to_dict(p)))
    own.delete(FootprintDef, "MY-4")
    opened = project.from_dict(raw)
    assert set(opened.footprints) == {"MY-4"}
    assert opened.schematic.symbols[0].symbol.names_shown
    set_project_footprints(opened.footprints)
    assert not plan_board_update(opened.schematic, opened.board).problems
    assert project.to_dict(opened)["schematic"]["footprints"] == raw["schematic"]["footprints"]
    set_project_footprints({})
    assert plan_board_update(opened.schematic, opened.board).problems


def test_projects_without_own_parts_are_saved_as_before():
    raw = project.to_dict(build_example())
    assert "footprints" not in raw["schematic"]
    assert not any("show_names" in s for s in raw["schematic"]["symbols"].values())


def test_changed_parts_are_brought_to_a_design():
    p = build_example()
    comp = next(c for c in p.board.components if len(c.pad_nets) > 4)
    fewer = replace(comp.footprint, pads=comp.footprint.pads[1:])
    gone = comp.footprint.pads[0].number
    assert part_updates.outdated_parts(p.board, fewer) == [comp]
    assert part_updates.lost_pads(p.board, [comp.id], fewer) == [f"{comp.ref}.{gone}"]
    p.board.apply(part_updates.replace_footprint(p.board, [comp.id], fewer))
    changed = p.board.objects[comp.id]
    assert dict(changed.pad_nets) == {n: net for n, net in comp.pad_nets if n != gone}

    part = next(s for s in p.schematic.parts if s.ref == comp.ref)
    same = replace(part.symbol, description="Other words")
    changes = part_updates.replace_symbol(p.schematic, [part.id], same)
    assert part_updates.rewired_pins(p.schematic, changes) == []
    pin = part.symbol.pins[0]
    moved = replace(part.symbol, pins=(replace(pin, y=pin.y + 40 * GRID), *part.symbol.pins[1:]))
    changes = part_updates.replace_symbol(p.schematic, [part.id], moved)
    assert f"{part.ref}.{pin.number}" in part_updates.rewired_pins(p.schematic, changes)


# -- drawing -------------------------------------------------------------------


@pytest.mark.parametrize("fp", builtin_library().values(), ids=lambda f: f.name)
def test_every_footprint_survives_the_editor(fp):
    model = FootprintModel.of(fp)
    assert model.build() == fp
    assert errors(model) == [f"{fp.name} is the name of a built-in part. Choose another name"]


@pytest.mark.parametrize("symbol", builtin_symbols().values(), ids=lambda s: s.name)
def test_every_symbol_survives_the_editor(symbol):
    model = SymbolModel.of(symbol)
    assert model.build() == symbol
    assert errors(model) == [f"{symbol.name} is the name of a built-in part. Choose another name"]


def test_random_edits_undo_to_the_start():
    model = FootprintModel.of(template("four_sides"))
    doc, before = Document(model), dict(model.objects)
    ids = [i.id for i in model.pads[:5]]
    for changes in (
        lambda: pm.rotate(model, ids, 90, mm(0.1)),
        lambda: pm.mirror(model, ids, mm(0.1)),
        lambda: pm.repeat(model, ids, 2, mm(9), 0)[1],
        lambda: pm.delete(model, ids),
        lambda: pm.edit_info(model, name="x"),
    ):
        assert doc.execute("Edit", changes())
    while doc.undo():
        pass
    assert model.objects == before and model.build() == template("four_sides")


def test_turning_a_pad_four_times_changes_nothing():
    pads = (
        PadDef("1", mm(1), mm(2), mm(2), mm(1), PadShape.OVAL),
        PadDef("2", 0, 0, mm(2), mm(1), PadShape.RECT, rotation=30),
    )
    model = FootprintModel.of(replace(template("two_pads"), pads=pads))
    ids, start = [i.id for i in model.pads], [i.pad.local_shape() for i in model.pads]
    for _ in range(4):
        model.apply(pm.rotate(model, ids, 90, mm(0.5)))
    for a, b in zip(start, (i.pad.local_shape() for i in model.pads), strict=True):
        assert all(min(dist(p, q) for q in b.points) < 10 for p in a.points)


def test_pads_stay_possible():
    model = FootprintModel()
    ids, changes = pm.add(model, PadItem("", PadDef("1", 0, 0, mm(2), mm(1), PadShape.RECT)))
    model.apply(changes)

    def edit(**values):
        model.apply(pm.edit_pads(model, ids, **values))
        return model.pads[0].pad

    assert 0 < edit(kind=PadKind.THROUGH).drill < mm(1)
    assert edit(kind=PadKind.SMD).drill == 0
    assert (edit(shape=PadShape.CIRCLE).width, model.pads[0].pad.height) == (mm(1), mm(1))
    assert edit(height=mm(3)).width == mm(3)
    hole = edit(kind=PadKind.HOLE)
    assert hole.number == "" and hole.drill == hole.width == mm(3)
    assert edit(drill=mm(4)).width == mm(4)
    with pytest.raises(OperationError):
        edit(width=0)


def test_problems_of_footprints():
    model = FootprintModel()
    assert {"The part needs a name", "There are no pads yet"} <= set(errors(model))
    pad = PadDef("1", 0, 0, mm(1), mm(1))
    model = FootprintModel.of(replace(template("two_pads"), pads=(pad, replace(pad, number="2", x=mm(0.5))), silk=()))
    assert [p.text for p in model.problems()] == ["Pads 1 and 2 touch each other"]
    model = FootprintModel.of(replace(template("two_pads"), pads=(replace(pad, number=""),), silk=()))
    assert errors(model) == ["A pad has no number"]
    ring = replace(pad, kind=PadKind.THROUGH, drill=mm(0.9))
    model = FootprintModel.of(replace(template("two_pads"), pads=(ring,), silk=()))
    assert [p.text for p in model.problems()] == ["Pad 1 has only 0.05 mm of copper around its hole"]
    model.apply(pm.add(model, DrawItem("", ((-mm(2), 0), (mm(2), 0))))[1])
    assert any("runs over pads" in p.text for p in model.problems())


def test_problems_of_symbols():
    model = SymbolModel.of(chip())
    assert model.problems() == []
    first, second = model.pins[:2]
    model.apply(pm.edit_pins(model, [first.id], number=second.pin.number, x=first.pin.x + 1))
    text = " ".join(errors(model))
    assert "2 pins have the number" in text and "not on the grid" in text
    model = SymbolModel.of(chip(footprint="SOT-23"))
    assert [p.text for p in model.problems()] == ["Footprint SOT-23 has no pad for pin 4"]
    model.apply(pm.edit_info(model, power=True, value=""))
    assert len(errors(model)) == 2  # more than one pin, and no name for the net


def test_repeating_counts_on():
    model = SymbolModel.of(chip())
    ids, changes = pm.repeat(model, [model.pins[0].id], 3, 0, -2 * GRID)
    model.apply(changes)
    assert [model.objects[k].pin.number for k in ids] == ["5", "6", "7"]
    assert pm.next_number(["A1", "A2"], "A1") == "A3" and pm.next_number([]) == "1"
    with pytest.raises(OperationError):
        pm.repeat(model, ids, 3, 0, 0)


def test_arcs_go_through_their_points():
    a, b, c = (mm(1), 0), (0, mm(1)), (round(mm(1) * 0.5**0.5), round(mm(1) * 0.5**0.5))
    arc = pm.arc_through(a, b, c)
    assert arc[0] == a and arc[-1] == b and len(arc) > 5
    assert all(abs(dist(p, (0, 0)) - mm(1)) < 10 for p in arc) and min(dist(p, c) for p in arc) < mm(0.05)
    long = pm.arc_through(a, b, (-mm(1), 0))
    assert min(p[0] for p in long) < -mm(0.99)
    assert pm.arc_through(a, b, (mm(0.5), mm(0.5))) == (a, b)


# -- starting points -----------------------------------------------------------


@pytest.mark.parametrize("key", TEMPLATES)
def test_starting_points_are_sound(key):
    model = FootprintModel.of(template(key))
    assert model.problems() == [] and model.info.courtyard is None


def test_common_packages():
    soic = template("two_rows")
    assert {(p.number, p.x, p.y, p.width, p.height) for p in soic.pads} == {
        (p.number, p.x, p.y, p.width, p.height) for p in builtin_library()["SOIC-8"].pads
    }
    qfn = template("four_sides", ep_w=3.3, ep_h=3.3)
    assert len(qfn.pads) == 33 and qfn.pads[-1].number == "33" and not FootprintModel.of(qfn).problems()
    assert all(p.kind is PadKind.THROUGH for p in template("two_rows", drill=0.8, pad_w=1.6, pad_h=1.6, row=7.62).pads)
    bga = template("grid", columns=3, rows=9)
    assert [p.number for p in bga.pads[:4]] == ["A1", "A2", "A3", "B1"] and bga.pads[-1].number == "J3"
    assert row_name(20) == "AA"


@pytest.mark.parametrize(
    ("key", "values"),
    [
        ("two_rows", {"pins": 7}),
        ("four_sides", {"pins": 30}),
        ("two_rows", {"pitch": 0}),
        ("one_row", {"drill": 2}),
        ("two_rows", {"row": 1}),
        ("grid", {"ball": 1}),
        ("grid", {"rows": 100}),
    ],
)
def test_impossible_dimensions_are_explained(key, values):
    with pytest.raises(OperationError):
        template(key, **values)


def test_symbols_from_a_list_of_pins():
    symbol = symbol_from_pins(read_pins("1 VCC\n2\tEN\tinput\n\n3; GND ;power\n4,OUT,output"))
    kinds = {p.number: (p.name, p.type) for p in symbol.pins}
    assert kinds == {
        "1": ("VCC", PinType.POWER_IN),
        "2": ("EN", PinType.INPUT),
        "3": ("GND", PinType.POWER_IN),
        "4": ("OUT", PinType.OUTPUT),
    }
    assert all(p.x % (2 * GRID) == 0 and p.y % (2 * GRID) == 0 for p in symbol.pins)
    for wrong in ("1 A\n1 B", "1 A nonsense"):
        with pytest.raises(OperationError):
            read_pins(wrong)
    made = symbol_for(builtin_library()["SOIC-8"])
    assert {p.number for p in made.pins} == {str(n) for n in range(1, 9)} and made.footprints == ("SOIC-8",)
    assert isinstance(SymbolModel.of(made).pins[0], PinItem)


def test_the_assistant_knows_own_symbols(own):
    from circuitforge.ai.context import _symbols

    assert "MY-CHIP" not in _symbols()
    set_own_symbols({"MY-CHIP": replace(builtin_symbols()["NE555"], name="MY-CHIP")})
    assert "MY-CHIP" in _symbols()


def test_names_of_own_parts_are_not_learned(own):
    from circuitforge.ai.experience import _sentence

    set_own_symbols({"SECRET": replace(builtin_symbols()["NE555"], name="SECRET")})
    assert "SECRET" in symbol_library() and _sentence("footprint", "NE555", "SOIC-8")
    with pytest.raises(ValueError):
        _sentence("footprint", "SECRET", "SOIC-8")
