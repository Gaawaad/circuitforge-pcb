"""Opening KiCad projects, checked with files that the tests make themselves."""

import json
import random

import kicad_file as kf
import pytest

from circuitforge.core import importers, kicad_import, project
from circuitforge.core.connectivity import analyse
from circuitforge.core.drc import run_drc
from circuitforge.core.geometry import bbox_of
from circuitforge.core.model import Layer, PadKind
from circuitforge.core.netlist import build_netlist
from circuitforge.core.project import ProjectError
from circuitforge.core.sync import plan_board_update
from circuitforge.core.units import mm


@pytest.fixture
def opened(tmp_path):
    return kicad_import.load(kf.project(tmp_path / "demo"))


def nets(found):
    return {n.name: {p.label for p in n.pins} for n in build_netlist(found.project.schematic).nets}


def notes(found):
    return " ".join(n.text + " " + ", ".join(n.places) for n in found.notes)


def part(found, ref):
    return next(c for c in found.project.board.components if c.ref == ref)


def round_trip(found):
    raw = project.to_dict(found.project)
    again = project.to_dict(project.loads(json.dumps(raw)))
    raw["project"] = again["project"] = None
    assert raw == again


def test_all_sheets_and_units_of_the_schematic_are_joined(opened):
    found = nets(opened)
    assert found["VCC"] == {"R1.1", "U1.5"}
    assert found["GND"] == {"U1.6", "R2.2", "R3.2"}
    assert found["MID"] == {"R1.2", "U1.1", "R2.1", "R3.1"}
    values = {s.ref: s.value for s in opened.project.schematic.symbols}
    assert values["R1"] == "1k" and values["R2"] == values["R3"] == "10k"
    round_trip(opened)


def test_cutouts_come_along(tmp_path):
    drawn = '(gr_circle (center 130 122) (end 133 122) (stroke (width 0.1)) (layer "Edge.Cuts"))'
    drawn += ' (gr_rect (start 104 120) (end 112 124) (stroke (width 0.1)) (layer "Edge.Cuts"))'
    board = kicad_import.load(kf.project(tmp_path / "demo", pcb=kf.board(drawn))).project.board
    assert sorted(c.is_circle for c in board.cutouts) == [False, True]
    assert sorted(r for r in board.outline.radius_list if r) == pytest.approx([mm(2)] * 2, abs=2_000)


def test_the_board_keeps_its_places_sides_and_copper(opened):
    board = opened.project.board
    x0, y0, x1, y1 = bbox_of(board.outline.points)
    assert x1 - x0 == pytest.approx(mm(40), abs=2_000) and y1 - y0 == pytest.approx(mm(30), abs=2_000)
    r1, r2, r3 = (part(opened, r) for r in ("R1", "R2", "R3"))
    assert (r1.position, r1.side) == ((mm(110), mm(-105)), Layer.TOP)
    assert r3.side is Layer.BOTTOM
    places = {(p.label, p.center) for c in (r1, r2, r3) for p in board.pads(c)}
    # Y points up here and down in KiCad. A part on the bottom is stored there as seen through the board.
    assert ("R1.1", (mm(109), mm(-105))) in places
    assert ("R2.1", (mm(125), mm(-106))) in places
    assert ("R3.1", (mm(124), mm(-120))) in places
    assert {p.drill for p in board.pads(part(opened, "U1"))} == {mm(0.8)}
    kinds = {p.kind for p in r1.footprint.pads}
    assert kinds == {PadKind.SMD}
    arcs = [t for t in board.traces if t.layer is Layer.TOP]
    assert len(arcs) > 5 and all(t.width == mm(0.3) for t in arcs)
    (via,) = board.vias
    assert (via.diameter, via.drill) == (mm(0.8), mm(0.4))
    (zone,) = board.zones
    assert zone.layer is Layer.BOTTOM and board.net_name(zone.net) == "GND"


def test_rules_and_production_settings_come_along(opened):
    board = opened.project.board
    assert board.rules.limits.clearance == mm(0.2) and board.rules.limits.trace_width == mm(0.2)
    names = {n.name: n.id for n in board.nets}
    assert board.net_limits(names["VCC"]).clearance == mm(0.35)
    assert board.output.thickness == mm(1.2)
    assert (board.output.export.mask_margin, board.output.export.paste_margin) == (mm(0.07), mm(0.02))
    assert board.info.title == "Two filters" and board.info.revision == "B"


def test_board_and_schematic_belong_together(opened):
    plan = plan_board_update(opened.project.schematic, opened.project.board)
    assert not plan.differences
    codes = {i.code for i in run_drc(opened.project.board).issues}
    assert not codes & {"short", "pad-without-net", "outline-invalid", "clearance"}
    assert analyse(opened.project.board).near is not None


@pytest.mark.parametrize("name", ["demo.kicad_pro", "demo.kicad_sch", "demo.kicad_pcb", "filter.kicad_sch"])
def test_any_file_opens_the_whole_project_and_stays_as_it_is(tmp_path, name):
    folder = kf.project(tmp_path / "demo").parent
    before = {p.name: p.read_bytes() for p in folder.iterdir()}
    assert importers.find_importer(folder / name).program == "KiCad"
    found = kicad_import.load(folder / name)
    assert {c.ref for c in found.project.board.components} == {"R1", "R2", "R3", "U1"}
    assert len(found.project.schematic.symbols) >= 4
    assert before == {p.name: p.read_bytes() for p in folder.iterdir()}


def test_a_schematic_or_a_board_alone(tmp_path):
    folder = kf.project(tmp_path / "demo", pcb=None).parent
    found = kicad_import.load(folder / "demo.kicad_sch")
    assert not found.project.board.components and found.project.schematic.symbols
    lonely = tmp_path / "alone" / "board.kicad_pcb"
    lonely.parent.mkdir()
    lonely.write_text(kf.board(), encoding="utf-8")
    found = kicad_import.load(lonely)
    assert found.project.schematic.empty and len(found.project.board.components) == 4


def test_a_missing_sheet_is_reported(tmp_path):
    folder = kf.project(tmp_path / "demo").parent
    (folder / "filter.kicad_sch").unlink()
    found = kicad_import.load(folder / "demo.kicad_pro")
    assert "filter.kicad_sch" in notes(found)


def test_sheets_of_kicad_6_in_another_language(tmp_path):
    folder = kf.project(tmp_path / "demo").parent
    root = folder / "demo.kicad_sch"
    text = root.read_text(encoding="utf-8")
    root.write_text(
        text.replace('"Sheetname"', '"Nom feuille"').replace('"Sheetfile"', '"Fichier de feuille"'), encoding="utf-8"
    )
    for name in ("demo.kicad_pro", "filter.kicad_sch"):
        found = kicad_import.load(folder / name)
        assert "were not found" not in notes(found)
        assert {"R1", "R2", "R3", "U1"} <= {s.ref for s in found.project.schematic.symbols}


def test_what_cannot_be_kept_is_reported(tmp_path):
    slot = kf.footprint(
        "JACK", "J1", 130, 125, 0,
        '(pad "1" thru_hole oval (at 0 0) (size 2 3) (drill oval 1 2) (layers "*.Cu" "*.Mask"))'
        '(pad "2" smd custom (at 4 0) (size 1 1) (layers "F.Cu" "F.Mask") (options (clearance outline) (anchor rect))'
        ' (primitives (gr_poly (pts (xy 0 0) (xy 2 0) (xy 0 2)) (width 0) (fill yes))))',
        "/none",
    )  # fmt: skip
    pcb = kf.board(slot).replace(
        '(31 "B.Cu" signal)', '(1 "In1.Cu" signal) (31 "B.Cu" signal)'
    ).replace("(general", '(segment (start 1 1) (end 2 2) (width 0.2) (layer "In1.Cu") (net 0)) (general')  # fmt: skip
    found = kicad_import.load(kf.project(tmp_path / "demo", pcb=pcb))
    text = notes(found)
    for word in ("long hole", "J1", "shape"):
        assert word in text
    board = found.project.board
    assert board.stack.inner == ("",) and "copper layers" not in text
    assert [t.layer for t in board.traces if t.layer is Layer.IN1] == [Layer.IN1]


def test_files_that_are_something_else_are_refused(tmp_path):
    for name, text in (
        ("a.kicad_pcb", "hello"),
        ("b.kicad_sch", "(kicad_sch (version 20231120)"),
        ("c.kicad_pro", "{}"),
        ("d.kicad_pcb", "(kicad_pcb " + "(" * 5000),
        ("e.kicad_pcb", ""),
    ):
        path = tmp_path / name[0] / name
        path.parent.mkdir()
        path.write_text(text, encoding="utf-8")
        with pytest.raises(ProjectError):
            kicad_import.load(path)
    with pytest.raises(ProjectError):
        kicad_import.load(tmp_path / "missing.kicad_pcb")


def test_a_sheet_that_contains_itself_does_not_run_forever(tmp_path):
    folder = kf.project(tmp_path / "demo").parent
    (folder / "filter.kicad_sch").write_text(kf.root_sheet(), encoding="utf-8")
    try:
        kicad_import.load(folder / "demo.kicad_pro")
    except ProjectError:
        pass


def test_damaged_files_never_do_more_than_fail_politely(tmp_path):
    path = kf.project(tmp_path / "demo")
    files = [path.with_suffix(".kicad_sch"), path.with_suffix(".kicad_pcb"), path.parent / "filter.kicad_sch", path]
    sources = {f: f.read_text(encoding="utf-8") for f in files}
    chance = random.Random(4)
    opened = 0
    for _ in range(200):
        hurt = chance.sample(files, chance.randint(1, 2))
        for file, text in sources.items():
            words = text.split(" ")
            for _ in range(chance.randint(1, 2) if file in hurt else 0):
                at = chance.randrange(len(words))
                words[at] = chance.choice(
                    ("", "0", "-1", "1e9", "nan", "(at", ")", '"', "x", words[chance.randrange(len(words))])
                )
            if file in hurt and chance.random() < 0.05:
                del words[chance.randrange(len(words)) :]
            file.write_text(" ".join(words), encoding="utf-8")
        try:
            round_trip(kicad_import.load(path))
            opened += 1
        except ProjectError:
            pass
    assert opened > 50


def test_every_sheet_becomes_a_sheet(opened):
    design = opened.project.schematic
    names = [s.name for s in design.sheets]
    assert names[1:] == ["filter1", "filter2"]
    where = {s.ref: design.sheet_name(s.sheet) for s in design.parts}
    assert where["R1"] == where["U1"] == names[0] and {where["R2"], where["R3"]} == {"filter1", "filter2"}
    for page in design.sheets:
        box = design.on(page.id).bbox()
        assert box and box[0] >= 0 and box[1] >= 0


def test_a_part_with_units_on_two_sheets_is_drawn_once(tmp_path):
    """The second gate of U1 is on the inner sheet. There a name leads to the part, and no connection is lost."""
    inner = kf.sheet(
        kf.symbol("GATES", "U1", "GATES", 70, 50, 40, 2, copies={f"/{kf.ROOT}/{kf._id(101)}": "U1"})
        + kf.symbol("R", "R2", "10k", 50, 53.81, 41, copies={f"/{kf.ROOT}/{kf._id(101)}": "R2"})
        + kf.wire((50, 50), (64.92, 50)),
        kf.CHILD,
    )
    box = f"""(sheet (at 60 80) (size 20 10) (uuid "{kf._id(101)}") (property "Sheetname" "Gate" (at 60 79 0))
      (property "Sheetfile" "filter.kicad_sch" (at 60 91 0)))"""
    root = kf.sheet(
        kf.symbol("R", "R1", "1k", 50, 50, 10)
        + kf.symbol("GATES", "U1", "GATES", 70, 53.81, 11, 1)
        + kf.wire((50, 53.81), (64.92, 53.81))
        + box
    )
    folder = tmp_path / "demo"
    kf.project(folder, root=root)
    (folder / "filter.kicad_sch").write_text(inner, encoding="utf-8")
    found = kicad_import.load(folder / "demo.kicad_sch")
    design = found.project.schematic
    assert [s.name for s in design.sheets][1:] == ["Gate"]
    assert sum(s.ref == "U1" for s in design.symbols) == 1
    joined = [sorted(p.label for p in n.pins) for n in build_netlist(design).nets if len(n.pins) > 1]
    assert sorted(joined) == [["R1.2", "U1.1"], ["R2.1", "U1.3"]]
    round_trip(found)
