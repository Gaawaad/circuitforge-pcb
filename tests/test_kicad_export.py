"""Writing KiCad projects. They are read back with the program's own import, and with KiCad where it is installed."""

import json
import math
import random
import shutil
import subprocess
from dataclasses import replace

import pytest

from circuitforge.core import examples, kicad, kicad_export, kicad_import, zones
from circuitforge.core.edge import circle, rounded, slot, stretches
from circuitforge.core.geometry import polygon_area
from circuitforge.core.gerber_set import compare, read_set
from circuitforge.core.kicad_board_out import without_holes
from circuitforge.core.library import builtin_library
from circuitforge.core.model import (
    Board,
    Component,
    Cutout,
    FootprintDef,
    LabelPlace,
    Layer,
    LayerStack,
    Net,
    Outline,
    PadDef,
    PadKind,
    PadShape,
    SilkShape,
    SilkText,
    Trace,
    Via,
    Zone,
)
from circuitforge.core.netlist import build_netlist
from circuitforge.core.output_settings import ModelRef
from circuitforge.core.project import Project
from circuitforge.core.rules import DesignRules, DiffPair, LengthGroup, NetClass, NetLimits
from circuitforge.core.schematic import Junction, Label, Schematic, Sheet, SheetList, Symbol, Wire
from circuitforge.core.symbols import symbol_library
from circuitforge.core.units import mm

KICAD = shutil.which("kicad-cli")
U = mm(2.54)

ODD = FootprintDef(
    "Odd/part: 1",
    "Test",
    'Every kind of pad, "quoted"',
    "U",
    (
        PadDef("1", mm(-3), mm(1), mm(1), mm(2), PadShape.ROUNDRECT, PadKind.SMD, corner=mm(0.1)),
        PadDef("2", mm(-1), mm(1), mm(1), mm(2), PadShape.ROUNDRECT, PadKind.SMD, rotation=30.0),
        PadDef("3", mm(2), mm(1), mm(2), mm(1), PadShape.OVAL, PadKind.BACK),
        PadDef("4", mm(3), mm(-2), mm(2), mm(1.6), PadShape.RECT, PadKind.THROUGH, mm(0.8), rotation=15.0),
        PadDef("", mm(0), mm(-2), mm(1.2), mm(1.2), PadShape.CIRCLE, PadKind.HOLE, mm(1.2)),
    ),
    (SilkShape(((mm(-4), mm(3)), (mm(4), mm(3)), (mm(4), mm(2)))), SilkShape(((mm(-4), mm(-3)),), mm(0.3))),
    (mm(-5), mm(-4), mm(5), mm(4)),
)


def part(key, x, y, turn, side, nets, **more):
    return Component(key, key.upper(), "a \\ b", ODD, (mm(x), mm(y)), turn, side, tuple(sorted(nets.items())), **more)


def odd_board() -> Board:
    """Parts on both sides at any angle, curves, cut-outs, inner layers and names that mean something in KiCad."""
    board = Board()
    nets = [
        Net("n1", "A/B"),
        Net("n2", "+5V", "fast"),
        Net("n3", "D[0..3]"),
        Net("n4", "{x}", limits=NetLimits(mm(0.3))),
    ]
    corners = ((0, 0), (mm(80), 0), (mm(80), mm(60)), (mm(30), mm(60)), (mm(30), mm(40)), (0, mm(40)))
    hole, round_ = circle((mm(70), mm(50)), mm(3))
    long, ends = slot((mm(40), mm(5)), (mm(50), mm(8)), mm(2))
    things = [
        LayerStack(("GND plane", "")),
        *nets,
        Outline(corners, (mm(5), 0, mm(3), mm(2), mm(4), 0)),
        Cutout("cut1", hole, round_),
        Cutout("cut2", long, ends),
        part("u1", 12, 12, 0, Layer.TOP, {"1": "n1", "2": "n2", "3": "n3", "4": "n4"}),
        part("u2", 30, 20, 37.5, Layer.TOP, {"1": "n1", "4": "n4"}, label=LabelPlace.LEFT),
        part("u3", 50, 20, 90, Layer.BOTTOM, {"1": "n1", "2": "n3"}, label=LabelPlace.RIGHT),
        part("u4", 60, 35, 200, Layer.BOTTOM, {"2": "n2", "3": "n4"}, label=LabelPlace.HIDDEN),
        Trace("t1", Layer.TOP, (mm(20), mm(30)), (mm(25), mm(33)), mm(0.25), "n1"),
        Trace("t2", Layer.IN2, (mm(20), mm(30)), (mm(60), mm(30)), mm(0.3), "n1"),
        Via("v1", (mm(20), mm(30)), mm(0.8), mm(0.4), "n1"),
        Via("v2", (mm(35), mm(50)), mm(0.8), mm(0.4)),
        Zone("z1", Layer.IN1, corners, "n4"),
        Zone("z2", Layer.BOTTOM, corners, "n1"),
        Zone("z3", Layer.BOTTOM, ((mm(40), mm(15)), (mm(70), mm(15)), (mm(70), mm(45)), (mm(40), mm(45))), "n2"),
    ]
    for n, font in enumerate(("plain", "sans", "sans-bold", "serif", "script")):
        for side in (Layer.TOP, Layer.BOTTOM):
            at = (mm(55), mm(40 + 3 * n))
            things.append(SilkText(f"s{n}{side}", "Two\nlines", at, side, font, rotation=30.0))
    board.objects["rules"] = DesignRules(
        classes=(NetClass("fast", "Fast", NetLimits(mm(0.25), mm(0.5))),),
        pairs=(DiffPair("p", "Pair", "n1", "n3", mm(0.21), mm(0.13)),),
        length_groups=(LengthGroup("g", "Bus"),),
    )
    board.apply({o.id: o for o in things})
    return board


def symbol(key, kind, ref, x, y, turn=0, mirrored=False, sheet="sheet1", **more):
    made = symbol_library()[kind]
    return Symbol(key, ref, more.pop("value", made.value), made, (x * U, y * U), turn, mirrored, sheet=sheet, **more)


def odd_schematic() -> Schematic:
    """Two sheets with wires that end on others, cross with and without a dot, and names in several spellings."""
    sheets = SheetList((Sheet("sheet1", "Power/in"), Sheet("two", "Power in")))
    found = [
        sheets,
        symbol("r1", "Resistor", "R1", 20, 20, footprint="R_0805", properties=(("DNP", "x"), ("Maker", 'A"b'))),
        symbol("r2", "Resistor", "R2", 20, 30, 90, True, footprint="R_0805", pin_map=(("1", "2"), ("2", "1"))),
        symbol("q1", "Transistor_NPN", "Q?", 40, 30, 270, True),
        symbol("g1", "GND", "", 24, 15),
        symbol("v1", "Source_Voltage", "V1", 50, 20),
        symbol("r3", "Resistor", "R3", 20, 20, 180, sheet="two", footprint="R_0805"),
        symbol("g2", "GND", "", 30, 12, sheet="two"),
        Wire("w1", (22 * U, 20 * U), (30 * U, 20 * U)),
        Wire("w2", (24 * U, 15 * U), (24 * U, 25 * U)),  # crosses w1 with a dot
        Junction("j1", (24 * U, 20 * U)),
        Wire("w3", (27 * U, 10 * U), (27 * U, 20 * U)),  # ends on w1
        Wire("w4", (23 * U, 12 * U), (29 * U, 12 * U)),  # crosses w3 without one
        Label("l1", (29 * U, 12 * U), "gnd"),
        Label("l2", (18 * U, 20 * U), "A/B", 180),
        Label("l3", (18 * U, 20 * U), "a/b", 180, "two"),
        Label("l4", (20 * U, 32 * U), "only here", 90),
        Wire("w5", (22 * U, 20 * U), (22 * U, 15 * U), "two"),
        Label("l5", (22 * U, 17 * U), "D[0..3]", 0, "two"),
    ]
    return Schematic({o.id: o for o in found})


def written(project, tmp_path, name="My board!"):
    made = kicad_export.export(project, name)
    return made, kicad_export.write_new(tmp_path, made.stem, made.files)


def connections(design, unread=()):
    """The pins that are joined, by the names that they have on the board."""
    found = {
        frozenset((p.symbol.ref, p.symbol.pad_for(p.pin.number)) for p in net.pins if p.symbol.ref not in unread)
        for net in build_netlist(design).nets
    }
    return {pins for pins in found if len(pins) > 1}


def shifted(board):
    """Everything on the copper layers, counted from the corner of the board."""
    x0, y0, _, _ = board.bbox(["outline"])

    def at(p):
        return (p[0] - x0, p[1] - y0)

    def near(p):
        return tuple(round(v / 20) for v in at(p))

    name = {n.id: n.name.casefold() for n in board.nets}.get
    traces = {(t.layer, frozenset((at(t.start), at(t.end))), t.width, bool(t.net)) for t in board.traces}
    vias = {(at(v.position), v.diameter, v.drill) for v in board.vias}
    pads = {
        (p.label, p.kind, p.drill, near(p.center), p.layers, name(p.net or ""))
        for p in board.all_pads()
        if p.kind is not PadKind.HOLE
    }
    return traces, vias, pads


@pytest.mark.parametrize("key", ["555-led-blinker", "step-down-converter", "ethernet-board"])
def test_an_example_comes_back_the_same(key, tmp_path):
    project = examples.open_example(key)
    made, folder = written(project, tmp_path, key)
    back = kicad_import.load(folder / made.project_file).project
    assert connections(back.schematic) == connections(project.schematic)
    assert len(back.schematic.parts) == len(project.schematic.parts)
    ours, theirs = shifted(project.board), shifted(back.board)
    assert theirs[:2] == ours[:2]
    assert {p[:-1] for p in theirs[2]} == {p[:-1] for p in ours[2]}
    assert back.board.rules.limits.clearance == project.board.rules.limits.clearance
    assert len(back.board.zones) == len(project.board.zones)
    linked = {c.ref for c in project.board.components if c.symbol}
    assert {c.ref for c in back.board.components if c.symbol} == linked


def test_a_difficult_schematic_keeps_its_connections(tmp_path):
    design = odd_schematic()
    made, folder = written(Project(Board(), design), tmp_path)
    assert {"My-board.kicad_sch", "My-board-Power_in.kicad_sch", "My-board-Power_in_2.kicad_sch"} <= set(made.files)
    back = kicad_import.load(folder / made.project_file).project.schematic
    names = {s.ref: s for s in back.parts}
    assert set(names) == {"R1", "R2", "R3", "Q1", "V1"}
    assert connections(back, ["Q1"]) == connections(design, ["Q?"])
    assert ("Maker", 'A"b') in names["R1"].properties
    text = b"".join(v for k, v in made.files.items() if k.endswith(".kicad_sch")).decode()
    assert "#FLG01" in text and "#FLG02" not in text  # the flag that KiCad wants is there once for each supply
    assert '"gnd"' not in text and "D(0-3)" in text and "A{slash}B" in text
    assert any("spellings" in n.text for n in made.notes)


def test_a_difficult_board_keeps_everything(tmp_path):
    board = odd_board()
    made, folder = written(Project(board), tmp_path)
    back = kicad_import.load(folder / made.project_file).project.board
    ours, theirs = shifted(board), shifted(back)
    assert theirs[:2] == ours[:2]
    renamed = {"d[0..3]": "d(0-3)"}
    assert theirs[2] == {(*p[:-1], renamed.get(p[-1], p[-1])) for p in ours[2]}
    assert back.stack.inner == ("GND_plane", "") and len(back.cutouts) == 2
    assert abs(abs(polygon_area(back.outline.points)) / abs(polygon_area(board.outline.points)) - 1) < 1e-4
    ranks = {z.net and back.net_name(z.net): z.priority for z in back.zones if z.layer is Layer.BOTTOM}
    assert ranks["+5V"] > ranks["A/B"]  # the smaller area wins, as it does here
    settings = json.loads(made.files[made.project_file])["net_settings"]
    classes = {c["name"]: c for c in settings["classes"]}
    assert classes["Fast"]["clearance"] == 0.25 and classes["{x}"]["clearance"] == 0.3
    assert classes["Pair"]["diff_pair_gap"] == 0.13
    assert {p["pattern"]: p["netclass"] for p in settings["netclass_patterns"]}["+5V"] == "Fast"
    texts = " ".join(n.text for n in made.notes)
    assert "equal lengths" in texts and "differential pair" in texts


def test_holes_are_joined_to_the_edge_without_changing_the_area():
    rng = random.Random(4)
    for _ in range(60):
        boxes = {(rng.randrange(1, 9), rng.randrange(1, 9)) for _ in range(rng.randrange(1, 40))}
        holes = [[(x * 100 + a, y * 100 + b) for a, b in ((0, 0), (0, 60), (70, 50), (50, 0))] for x, y in boxes]
        piece = zones.Piece([(0, 0), (1000, 0), (1100, 1000), (30, 1000)], holes)
        path = without_holes(piece)
        assert abs(abs(polygon_area(path)) - piece.area) < 1100 * (len(holes) + 1)
        assert {p for ring in piece.rings() for p in ring} <= set(path)


def test_curves_of_the_edge_are_closed():
    shapes = [circle((0, 0), mm(5)), slot((0, 0), (mm(7), mm(3)), mm(1.7)), odd_board().outline]
    for shape in shapes:
        corners, radii = (shape.corners, shape.radii) if isinstance(shape, Outline) else shape
        ways = stretches(corners, radii)
        assert all(a[-1] == b[0] for a, b in zip(ways, ways[1:] + ways[:1], strict=True))
        line = rounded(corners, radii)
        for way in ways:
            assert min(math.dist(way[len(way) // 2], p) for p in line) < mm(1) or len(way) == 2


def test_models_and_footprints_come_along(tmp_path):
    model = tmp_path / "Häuschen 1.step"
    model.write_bytes(b"solid")
    board = odd_board()
    there = (ODD.name, ModelRef(str(model), (1.0, 0.0, 2.0), (0.0, 0.0, 90.0)))
    board.apply({board.output.id: replace(board.output, models=(there,))})
    _made, folder = written(Project(board), tmp_path)
    (kept,) = (folder / "My-board.3dshapes").iterdir()
    assert kept.read_bytes() == b"solid"
    footprint = kicad.parse((folder / "My-board.pretty" / "Odd_part_1.kicad_mod").read_text("utf-8"))
    assert len(list(footprint.all("pad"))) == len(ODD.pads)
    found = footprint.get("model")
    assert found.text() == f"${{KIPRJMOD}}/My-board.3dshapes/{kept.name}"
    assert found.get("rotate").get("xyz").values == ["0", "0", "-90"]
    model.unlink()
    assert any("3D models" in n.text and n.places for n in kicad_export.export(Project(board), "x").notes)


def test_nothing_is_written_over(tmp_path):
    made, first = written(Project(odd_board()), tmp_path)
    (first / made.project_file).write_text("edited in KiCad")
    _, second = written(Project(odd_board()), tmp_path)
    assert first != second and (first / made.project_file).read_text() == "edited in KiCad"
    assert sorted(p.name for p in tmp_path.iterdir()) == ["My-board-kicad", "My-board-kicad-2"]


def test_every_footprint_can_be_written():
    library = builtin_library()
    board = Board()
    parts = {f"c{n}": Component(f"c{n}", f"X{n}", "", fp, (0, 0)) for n, fp in enumerate(library.values())}
    board.apply(parts)
    made = kicad_export.export(Project(board), "all")
    assert sum(name.endswith(".kicad_mod") for name in made.files) == len(library)
    for name, data in made.files.items():
        if name.endswith((".kicad_mod", ".kicad_pcb")):
            kicad.parse(data.decode())


@pytest.mark.skipif(not KICAD, reason="KiCad is not installed")
def test_kicad_draws_the_same_copper_and_finds_the_same_nets(tmp_path):
    def run(*words):
        done = subprocess.run([KICAD, *map(str, words)], capture_output=True, text=True, check=False)
        assert done.returncode == 0, done.stdout + done.stderr

    board = odd_board()
    made, folder = written(Project(board), tmp_path)
    out = tmp_path / "gerbers"
    out.mkdir()
    source = folder / f"{made.stem}.kicad_pcb"
    run("pcb", "export", "gerbers", "-o", f"{out}/", source)
    run("pcb", "export", "drill", "-o", f"{out}/", source)
    result = compare(read_set([out]), board)
    assert not result.notes
    different = [d.layer.name for d in result.layers if not d.same and d.layer.role.kind != "silk"]
    assert not different and len(result.layers) >= 9

    design = odd_schematic()
    made, folder = written(Project(Board(), design), tmp_path, "nets")
    run("sch", "export", "netlist", "-o", tmp_path / "nets.net", folder / f"{made.stem}.kicad_sch")
    listed = kicad.parse((tmp_path / "nets.net").read_text("utf-8")).get("nets")
    found = {frozenset((n.value("ref"), n.value("pin")) for n in net.all("node")) for net in listed.all("net")}
    wanted = connections(design, ["V1"])
    assert {pins for pins in found if len(pins) > 1} == wanted
