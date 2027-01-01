"""Opening Altium projects, checked with files that the tests make themselves."""

import json
import math
import random

import altium_file as af
import pytest

from circuitforge.core import altium, altium_import, importers, project
from circuitforge.core.geometry import bbox_of
from circuitforge.core.model import Layer, PadConnection, PadKind, PadShape, place_pads
from circuitforge.core.netlist import build_netlist
from circuitforge.core.ole import CompoundFile
from circuitforge.core.project import ProjectError
from circuitforge.core.sync import plan_board_update
from circuitforge.core.units import mm

MIL = 25_400


@pytest.fixture
def demo(tmp_path):
    return af.project(tmp_path / "demo", {"Main.SchDoc": af.demo_sheet(), "Main.PcbDoc": af.demo_board()})


@pytest.fixture
def opened(demo):
    return altium_import.load(demo)


def nets(found):
    return {n.name: {p.label for p in n.pins} for n in build_netlist(found.project.schematic).nets if n.pins}


def joined(found):
    return sorted(sorted(pins) for pins in nets(found).values() if len(pins) > 1)


def notes(found):
    return " ".join(n.text + " " + ", ".join(n.places) for n in found.notes)


def part(found, ref):
    return next(c for c in found.project.board.components if c.ref == ref)


def sheets(tmp_path, mode=0, **files):
    return altium_import.load(
        af.project(tmp_path / "sheets", {f"{name}.SchDoc": sheet for name, sheet in files.items()}, mode)
    )


# -- the container and the records ---------------------------------------------------------------


def test_the_container_gives_back_short_and_long_streams():
    streams = {"A": b"x" * 10, "B/Data": bytes(range(256)) * 40, "B/Header": b"", "C": b"y" * 4095}
    file = CompoundFile(af.ole(streams))
    assert {name: file.read(name) for name in streams} == streams
    assert "b/data" in file and "D" not in file and file.read("D") == b""


def test_records_prefer_the_modern_character_set():
    found = altium.parse_record("|Text=?|%UTF8%Text=10 kΩ|Width=5.5mil|On=T\0".encode())
    assert found.text("TEXT") == "10 kΩ" and found.length("WIDTH") == 139_700 and found.flag("ON")
    old = altium.parse_record(b"|UNICODE=EXISTS|NAME=?|UNICODE__NAME=937,49")
    assert old.text("NAME") == "Ω1"


@pytest.mark.parametrize(
    ("name", "shown"), [("R\\S\\T\\", "/RST"), ("R\\/W", "/R/W"), ("DATA", "DATA"), ("A B ", "A B"), ("\\RST", "RST")]
)
def test_names_with_a_bar(name, shown):
    assert altium.readable(name) == shown


# -- board and schematic -------------------------------------------------------------------------


def test_board_and_schematic_belong_together(opened):
    found = nets(opened)
    assert found["VCC"] == {"R1.1"} and found["MID"] == {"R1.2", "U1.A"}
    assert found["GND"] == {"U1.G"} and found["/OUT"] == {"U1.K", "U1.K'"}
    symbols = {s.ref: s for s in opened.project.schematic.parts}
    assert symbols["R1"].value == "10k" and dict(symbols["R1"].properties)["Value"] == "10k"
    assert symbols["U1"].pad_for("K") == "2" and symbols["U1"].pad_for("K'") == "4"
    assert {p.number: p.name for p in symbols["U1"].symbol.pins}["A"] == "/RST"
    for ref in ("R1", "U1"):
        assert part(opened, ref).symbol == symbols[ref].id
    board = opened.project.board
    plan = plan_board_update(opened.project.schematic, board, False, None, build_netlist(opened.project.schematic))
    assert not [d for d in plan.differences if d.kind.name == "NET"]
    assert "disagree" not in notes(opened) and "may differ" not in notes(opened)
    raw = project.to_dict(opened.project)
    again = project.to_dict(project.loads(json.dumps(raw)))
    raw["project"] = again["project"] = None
    assert raw == again


def test_the_board_keeps_its_places_sides_and_copper(opened):
    board = opened.project.board
    names = {n.id: n.name for n in board.nets}
    where = {p.label: (p.center, p.layers, names.get(p.net)) for c in board.components for p in place_pads(c)}
    assert where["R1.2"] == ((1300 * MIL, 1530 * MIL), {Layer.TOP}, "MID")
    assert where["U1.1"] == ((1740 * MIL, 1450 * MIL), {Layer.BOTTOM}, "MID")
    assert where["U1.3"] == ((1740 * MIL, 1550 * MIL), {Layer.BOTTOM}, "GND")
    r1, u1 = part(opened, "R1"), part(opened, "U1")
    assert r1.rotation == 90 and {(p.x, p.y) for p in r1.footprint.pads} == {(30 * MIL, 0), (-30 * MIL, 0)}
    assert u1.side is Layer.BOTTOM and u1.rotation == 180 and len(u1.footprint.silk) == 1
    assert {(p.shape, p.corner) for p in u1.footprint.pads} == {(PadShape.ROUNDRECT, 5 * MIL)}
    (hole,) = [c for c in board.components if c.ref.startswith("H")]
    assert hole.position == (1100 * MIL, 1100 * MIL) and hole.footprint.pads[0].kind is PadKind.HOLE

    assert len(board.vias) == 1 and board.vias[0].diameter == 40 * MIL and names[board.vias[0].net] == "MID"
    ends = {p for t in board.traces for p in (t.start, t.end)}
    assert {(1300 * MIL, 1600 * MIL), (1400 * MIL, 1700 * MIL)} <= ends and len(board.traces) > 5
    assert all(names[t.net] == "MID" for t in board.traces)  # nothing of the filling or the keep-out
    area, solid = sorted(board.zones, key=lambda z: z.priority)
    assert area.layer is Layer.BOTTOM and names[area.net] == "GND" and area.connection is PadConnection.SOLID
    assert solid.layer is Layer.TOP and len(solid.points) == 3
    assert bbox_of(board.outline.points) == (1000 * MIL, 1000 * MIL, 2000 * MIL, 2000 * MIL)
    assert len(board.outline.points) > 8  # one corner is an arc


def test_rules_and_classes_come_along(opened):
    board = opened.project.board
    limits = board.rules.limits
    assert limits.clearance == 8 * MIL and limits.trace_width == 6 * MIL
    (power,) = board.rules.classes
    assert power.name == "Power" and power.limits.clearance == 20 * MIL
    assert {n.name for n in board.nets if n.net_class == power.id} == {"VCC", "GND"}
    assert board.output.export.mask_margin == 4 * MIL
    assert "Odd" in notes(opened) and "Wide" not in notes(opened)


def test_texts_use_the_modern_character_set(tmp_path):
    alone = tmp_path / "x.PcbDoc"
    alone.write_bytes(af.demo_board())
    found = altium_import.load(alone)
    (drawing,) = [c for c in found.project.board.components if c.footprint.name.startswith("Board drawing")]
    x0, y0, _, y1 = bbox_of(p for s in drawing.footprint.silk for p in s.points)
    assert (x0, y0) == (1500 * MIL, 1200 * MIL) and y1 - y0 == 60 * MIL


@pytest.mark.parametrize("name", ["Demo.PrjPcb", "Main.PcbDoc", "Main.SchDoc"])
def test_any_file_opens_the_whole_project_and_stays_as_it_is(demo, name):
    path = demo.parent / name
    before = {p.name: p.read_bytes() for p in demo.parent.iterdir()}
    importer = importers.find_importer(path)
    assert importer.program == "Altium Designer"
    found = importer.load(path)
    assert found.counts["parts"] == 2 and found.counts["placed"] == 3
    assert {p.name: p.read_bytes() for p in demo.parent.iterdir()} == before


def test_a_schematic_without_a_board_or_a_project(tmp_path):
    for name, data in (("a.SchDoc", af.demo_sheet().data()), ("b.SchDoc", af.demo_sheet().text())):
        path = tmp_path / name
        path.write_bytes(data)
        assert importers.find_importer(path).program == "Altium Designer"
        found = altium_import.load(path)
        assert nets(found)["MID"] == {"R1.2", "U1.A"} and not found.project.board.components
        assert "R1 (R0603)" in notes(found)


def test_a_project_finds_files_in_folders_but_never_on_other_computers(tmp_path):
    path = af.project(tmp_path / "a", {"Sheets/One.SchDoc": af.demo_sheet()}, listed=("\\\\server\\x\\Two.SchDoc",))
    found = altium_import.load(path)
    assert found.counts["parts"] == 2 and "Two.SchDoc" in notes(found)
    near = path.parent / "Two.SchDoc"
    near.write_bytes(af.demo_sheet().data())
    assert altium.find_files(path).sheets == [path.parent / "Sheets" / "One.SchDoc", near]


# -- several sheets --------------------------------------------------------------------------------


def child(*ports, supply=""):
    """A sheet with a resistor between two ports."""
    sheet = af.Sheet()
    sheet.two("R1", "1k", 200, 200, "CCCC")
    for name, x, turned in zip(ports, (100, 260), (180, 220), strict=False):
        sheet.port(name, x, 200)
        sheet.wire((x + 40, 200), (180, 200)) if x < turned else sheet.wire((220, 200), (x, 200))
    if supply:
        sheet.power(supply, 160, 200)
    return sheet


def test_ports_join_only_the_sheet_that_uses_them(tmp_path):
    top = af.Sheet()
    top.sheet("Left", "Child.SchDoc", 300, 400, [("IN", 0, 5), ("OUT", 1, 5)], "S1")
    top.sheet("Right", "Child.SchDoc", 500, 400, [("IN", 0, 5), ("OUT", 1, 5)], "S2")
    top.wire((400, 350), (500, 350))
    top.two("R9", "1k", 200, 350)
    top.wire((220, 350), (300, 350))
    found = sheets(tmp_path, Top=top, Child=child("IN", "OUT"))
    assert found.counts["sheets"] == 3
    assert len(found.project.schematic.sheets) == 3
    assert joined(found) == [["R1_Left1.1", "R9.2"], ["R1_Left1.2", "R1_Right1.1"]]
    assert "may differ" not in notes(found)


def test_a_supply_counts_everywhere_unless_a_port_brings_it(tmp_path):
    top = af.Sheet()
    top.two("R9", "1k", 200, 350)
    top.power("VDD", 220, 350)
    top.sheet("A", "Child.SchDoc", 300, 400, [("VIN", 1, 5)], "S1")
    # The wire from the port to the resistor runs through the supply symbol.
    assert joined(sheets(tmp_path, Top=top, Child=child("VIN", "OUT", supply="VDD"))) == []

    alone = af.Sheet()
    alone.two("R1", "1k", 200, 200)
    alone.power("VDD", 180, 200)
    assert joined(sheets(tmp_path, Top=top, Child=alone)) == [["R1.1", "R9.2"]]


def test_repeated_sheets_take_their_nets_from_a_bus(tmp_path):
    top = af.Sheet()
    top.sheet("Repeat(CH,1,2)", "Child.SchDoc", 300, 400, [("Repeat(IN)", 0, 5), ("OUT", 1, 5)], "S1")
    top.wire((250, 350), (300, 350), kind=26)
    top.label("D[1..2]", 260, 350)
    for n, y in ((1, 500), (2, 550)):
        top.two(f"R{n + 7}", "1k", 200, y)
        top.wire((220, y), (240, y))
        top.label(f"D{n}", 230, y)
    top.two("R3", "1k", 500, 350)
    top.wire((400, 350), (480, 350))
    found = sheets(tmp_path, Top=top, Child=child("IN", "OUT"))
    assert joined(found) == [["R1_CH1.1", "R8.2"], ["R1_CH1.2", "R1_CH2.2", "R3.1"], ["R1_CH2.1", "R9.2"]]


def test_harnesses_and_buses_reach_other_sheets(tmp_path):
    def side(name, bus):
        sheet = af.Sheet()
        sheet.connector(300, 400, ["CLK", "DATA"])
        sheet.wire((300, 350), (250, 350), kind=218)
        sheet.port("LINK", 210, 350, HARNESSTYPE="LINK")
        for i, y in enumerate((390, 380), 1):
            sheet.wire((340, y), (380, y))
            sheet.two(f"R{name}{i}", "1k", 400, y)
        sheet.wire((250, 200), (400, 200), kind=26)
        sheet.port("B[0..1]", 210, 200)
        sheet.label(f"{bus}[0..1]", 300, 200)
        for i in (0, 1):
            sheet.two(f"R{name}{i + 3}", "1k", 500, 200 + 50 * i)
            sheet.wire((480, 200 + 50 * i), (450, 200 + 50 * i))
            sheet.label(f"{bus}{i}", 460, 200 + 50 * i)
        return sheet

    top = af.Sheet()
    top.sheet("A", "A.SchDoc", 300, 400, [("LINK", 1, 5), ("B[0..1]", 1, 6)], "S1")
    top.sheet("B", "B.SchDoc", 500, 400, [("LINK", 0, 5), ("B[0..1]", 0, 6)], "S2")
    top.wire((400, 350), (500, 350), kind=218)
    top.wire((400, 340), (500, 340), kind=26)
    found = sheets(tmp_path, Top=top, A=side(1, "X"), B=side(2, "Y"))
    assert joined(found) == [[f"R1{i}.1", f"R2{i}.1"] for i in (1, 2, 3, 4)]
    assert "may differ" not in notes(found)


def test_flat_projects_join_their_ports_by_name(tmp_path):
    one, two = child("BUS", "X1"), child("BUS", "X2")
    two.records[0]["UNIQUEID"] = "DDDD"
    next(r for r in two.records if r["RECORD"] == 34)["TEXT"] = "R2"
    assert joined(sheets(tmp_path, One=one, Two=two)) == [["R1.1", "R2.1"]]


def test_a_sheet_that_contains_itself_does_not_run_forever(tmp_path):
    loop = child("IN")
    loop.sheet("Again", "Loop.SchDoc", 300, 400, [("IN", 0, 5)], "S1")
    assert sheets(tmp_path, Loop=loop).counts["parts"] == 1


def test_parts_with_several_drawings_are_one_part(tmp_path):
    sheet = af.Sheet()
    for unit, y in ((1, 200), (2, 300)):
        pins = [(str(unit), "IN", -10, 0, 2, 10, 0, ""), ("8", "V", 0, 10, 1, 10, 7, "VCC")]
        sheet.part("U1", "Dual", 200, y, pins, f"K{unit}", unit=unit, units=2, library="DUAL")
    found = sheets(tmp_path, One=sheet)
    (symbol,) = found.project.schematic.parts
    assert symbol.ref == "U1" and {p.number.rstrip("'") for p in symbol.symbol.pins} == {"1", "2", "8"}
    assert "VCC" in notes(found)


# -- what cannot be kept -----------------------------------------------------------------------------


def test_what_cannot_be_kept_is_reported(tmp_path):
    pads = af.pad("1", 1100, 1500, 60, 60, 1, af.EVERY, 30, stack=af.stack(2, slot=50), part=0)
    pads += af.pad("2", 1200, 1500, 60, 60, 3, af.EVERY, 30, part=0)
    pads += af.pad("3", 1300, 1500, 60, 60, 1, af.EVERY, 30, stack=af.stack(1), part=0)
    pads += af.pad("4", 1400, 1500, 80, 60, 1, af.EVERY, 30, stack=af.stack(offset=(10, 0)), part=0)
    pads += af.pad("5", 1500, 1500, 60, 60, layer=3, part=0)
    data = {
        "Components6": af.component(1100, 1500, "ODD"),
        "Pads6": pads,
        "Vias6": af.via(1600, 1600, 40, 20, ends=(1, 2)) + af.via(1700, 1600, 40, 20, ends=(2, 3)),
        "Texts6": af.text("COPPER", af.TOP, 1500, 1500, 40),
        "Regions6": af.region(af.EVERY, [(1, 1), (2, 1), (2, 2)], "KIND=0|ISBOARDCUTOUT=TRUE")
        + af.region(af.TOP, [(1, 1), (2, 1), (2, 2)], "KIND=1"),
    }
    path = tmp_path / "odd.PcbDoc"
    edge = af.corners((1000, 1000), (2000, 1000), (2000, 2000), (1000, 2000))
    path.write_bytes(af.board(data, edge, layers=(1, 2, 3, 32)))
    found = altium_import.load(path)
    told = notes(found)
    for words in (
        "ODD pad 1", "octagons", "square in Altium", "not in the middle", "2 vias", "1 closed shapes",
        "1 texts in copper", "1 cut-outs in copper",
    ):  # fmt: skip
        assert words in told, words
    assert "1 traces, pads and areas on inner copper layers" in told  # a pad of a part inside the board
    assert len(found.project.board.layers) == 4 and len(found.project.board.vias) == 2
    (odd,) = [c for c in found.project.board.components if c.footprint.name == "ODD"]
    assert [p.width for p in odd.footprint.pads if p.number == "4"] == [60 * MIL]


def test_cutouts_come_along(tmp_path):
    turns = [math.radians(5 * k) for k in range(72)]
    ring = [(1700 + 80 * math.cos(t), 1500 + 80 * math.sin(t)) for t in turns]
    square = [(1200, 1200), (1400, 1200), (1400, 1300), (1200, 1300)]
    shapes = b"".join(af.region(af.EVERY, s, "KIND=0|ISBOARDCUTOUT=TRUE") for s in (square, ring))
    path = tmp_path / "holes.PcbDoc"
    edge = af.corners((1000, 1000), (2000, 1000), (2000, 2000), (1000, 2000))
    path.write_bytes(af.board({"Regions6": shapes}, edge))
    found = altium_import.load(path)
    window, hole = found.project.board.cutouts
    assert window.is_rectangle and not window.radii and hole.is_circle
    x0, y0, x1, y1 = bbox_of(window.points)
    assert (x1 - x0, y1 - y0) == (200 * MIL, 100 * MIL)
    assert "cut-outs" not in notes(found)


def test_a_newer_region_with_arcs_and_a_moved_origin(tmp_path):
    corner = [(0, 0, 0), (100, 0, 0), (100, 100, 1), (0, 100, 0), (0, 0, 0)]
    rows = b"".join(
        bytes([bent]) + af.points(1000 + x, 1000 + y, 1050, 1100, 50) + af.struct.pack("<dd", 0, 180)
        for x, y, bent in corner
    )
    words = b"|KIND=0\0"
    own = af.start(af.TOP) + bytes(5) + af.piece(words) + af.struct.pack("<I", 4) + rows
    edge = af.corners((900, 900), (1300, 900), (1300, 1300), (900, 1300))
    path = tmp_path / "new.PcbDoc"
    streams = {"ShapeBasedRegions6": b"\x0b" + af.piece(own)}
    path.write_bytes(af.board(streams, edge, ORIGINX="1000mil", ORIGINY="1000mil"))
    (zone,) = altium_import.load(path).project.board.zones
    x0, y0, x1, y1 = bbox_of(zone.points)
    assert (x0, y0, x1) == (0, 0, 100 * MIL) and abs(y1 - 150 * MIL) < mm(0.01)


def test_files_that_are_something_else_are_refused(tmp_path):
    def told(name, data):
        path = tmp_path / name
        path.write_bytes(data)
        with pytest.raises(ProjectError) as error:
            altium_import.load(path)
        return str(error.value)

    assert "PCB Binary Files" in told("a.PcbDoc", b"|RECORD=Board|VERSION=3.0\r\n" * 40)
    assert "another way" in told("b.CSPcbDoc", af.ole({"FileHeader": b"x", "ABC/Data": b"y"}))
    assert "b.SchDoc" in told("b.SchDoc", af.ole({"FileHeader": af.record(HEADER="Something")}))
    assert "only lists" in told("c.PrjPcb", b"[Design]\r\n[Document1]\r\nDocumentPath=Gone.SchDoc\r\n")
    path = tmp_path / "d.PcbLib"
    path.write_bytes(af.ole({"FileHeader": b"x"}))
    assert importers.find_importer(path) is None


def test_damaged_files_never_do_more_than_fail_politely(tmp_path):
    chance = random.Random(4)
    for name, data in (("a.PcbDoc", af.demo_board()), ("a.SchDoc", af.demo_sheet().data())):
        for turn in range(150):
            bad = bytearray(data)
            if turn % 5 == 0:
                del bad[chance.randrange(len(bad)) :]
            for _ in range(chance.choice((1, 10, 80))):
                if bad:
                    bad[chance.randrange(len(bad))] = chance.choice((0, 1, 124, 255, chance.randrange(256)))
            path = tmp_path / f"{turn}{name}"
            path.write_bytes(bad)
            try:
                altium_import.load(path)
            except ProjectError as error:
                assert str(error)
