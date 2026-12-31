"""Opening Proteus projects, checked with files that the tests make themselves."""

import json
import random
import zipfile

import proteus_file as pf
import pytest
from proteus_file import Part, Pin, Placed, Sheet, Terminal

from circuitforge.core import project, proteus, proteus_import
from circuitforge.core.drc import run_drc
from circuitforge.core.model import Layer, PadKind
from circuitforge.core.netlist import build_netlist
from circuitforge.core.project import ProjectError
from circuitforge.core.sync import plan_board_update
from circuitforge.core.units import mm

TWO = [("1", "1"), ("2", "2")]
RES = pf.package([("1", -5, 0, "C-70-30"), ("2", 5, 0, "S-70-30")], pf.box(-3, -1, 6, 2), pf.circle(0, 0, 0.5))
FRAME = pf.graphic(28, pf.box(0, 0, 40, 30))


def two(ref, x, y, wires, **more):
    return Part(ref, "1k", "RES", TWO, x, y, wires=wires, **more)


def divider() -> Sheet:
    """VCC - R1 - OUT - R2 - GND, with R2 upright and R1 mirrored."""
    return Sheet(
        parts=[two("R1", 0, 0, [2, 1], mirror=1), two("R2", 20.32, -10.16, [3, 2], rotation=90)],
        wires=[
            [(-10.16, 0), (-5.08, 0)],  # supply to the left end, which is pin 2 of the mirrored part
            [(5.08, 0), (20.32, 0), (20.32, -5.08)],
            [(20.32, -15.24), (20.32, -20.32)],
        ],
        terminals=[
            Terminal("$TERPOWER", "", -10.16, 2.54, wire=1),
            Terminal("$TERGROUND", "", 20.32, -22.86, wire=3),
            Terminal("$TERDEFAULT", "OUT", 2.54, 0, wire=2),
        ],
    )


def import_(tmp_path, sheets=None, devices=None, packages=None, pcb=None, name="made up.pdsprj"):
    sheets = sheets or []
    sch = pf.schematic({"RES": pf.TWO_PINS} | (devices or {}), sheets) if sheets else None
    parts = pf.parts_list(sheets, packages or {}) if sheets else b""
    return proteus_import.load(pf.write(tmp_path / name, sch, parts, pcb))


def nets(found):
    return {n.name: {p.label for p in n.pins} for n in build_netlist(found.project.schematic).nets}


def notes(found):
    return " ".join(n.text + " " + ", ".join(n.places) for n in found.notes)


def round_trip(found):
    found.project.editor["import"] = found.report("made up.pdsprj")
    raw = project.to_dict(found.project)
    again = project.to_dict(project.loads(json.dumps(raw)))
    raw["project"] = again["project"] = None
    assert raw == again


def make_board(**more) -> bytes:
    """The divider as a board of 40 x 30 mm. R2 is turned by 90 degrees."""
    parts = [
        Placed("R1", "RES40", 10, 20, [(pf.CPAD, 5, 20, "OUT"), (pf.SPAD, 15, 20, "VCC/VDD")], entry=101),
        Placed("R2", "RES40", 30, 15, [(pf.CPAD, 30, 10, "GND=POWER"), (pf.SPAD, 30, 20, "OUT")], 90, entry=102),
        *more.get("parts", []),
    ]
    items = [FRAME, pf.graphic(16, pf.text(20, 26, "TEST")), *map(pf.placed, parts), *more.get("items", [])]
    copper = [
        pf.track(0, 0, [(5, 20), (5, 25), (20, 25)], "OUT"),
        pf.track(15, 1, [(20, 25), (30, 25), (30, 20)], "OUT"),
        pf.via(20, 25, "OUT"),
        *more.get("copper", []),
    ]
    return pf.board({"RES40": RES, **more.get("packages", {})}, items, copper)


def test_schematic_keeps_connections_names_and_values(tmp_path):
    found = import_(tmp_path, [divider()])
    assert nets(found) == {"VCC": {"R1.2"}, "OUT": {"R1.1", "R2.2"}, "GND": {"R2.1"}}
    parts = {p.ref: p for p in found.project.schematic.parts}
    assert parts["R1"].value == "1k" and parts["R1"].mirrored and parts["R2"].rotation == 90
    assert parts["R1"].symbol.description == "Test resistor" and parts["R1"].symbol.prefix == "R"
    assert found.project.board.info.title == "made up"
    assert found.program == "Proteus 8.13" and found.counts["parts"] == 2
    round_trip(found)


def test_every_turn_and_mirror_puts_the_pins_on_the_wires(tmp_path):
    ends = {0: (5.08, 0), 90: (0, 5.08), 180: (-5.08, 0), 270: (0, -5.08)}
    for rotation, (x, y) in ends.items():
        for mirror in range(4):
            across = mirror == 1 or mirror == 3 if rotation in (0, 90, 180, 270) else False
            first, second = ((x, y), (-x, -y)) if not across else ((-x, -y), (x, y))
            sheet = Sheet(
                [two("R1", 0, 0, [1, 2], rotation=rotation, mirror=mirror)],
                [[second, (second[0] * 2, second[1] * 2)], [first, (first[0] * 2, first[1] * 2)]],
                [Terminal("$TERDEFAULT", "A", second[0] * 2 - 2.54, second[1] * 2, wire=1)],
            )
            found = import_(tmp_path, [sheet])
            assert nets(found)["A"] == {"R1.1"}, (rotation, mirror)
            assert not build_netlist(found.project.schematic).by_pin[found.project.schematic.parts[0].id, "2"].named


def test_the_original_file_is_not_changed(tmp_path):
    source = pf.write(
        tmp_path / "a.pdsprj", pf.schematic({"RES": pf.TWO_PINS}, [divider()]), pf.parts_list([divider()], {})
    )
    before = source.read_bytes(), source.stat().st_mtime_ns
    proteus_import.load(source)
    assert (source.read_bytes(), source.stat().st_mtime_ns) == before
    assert [p.name for p in tmp_path.iterdir()] == ["a.pdsprj"]


def test_wires_that_only_touch_stay_apart(tmp_path):
    # The end of R2's wire lies on the middle of R1's wire. Proteus does not connect that.
    sheet = Sheet(
        [
            two("R1", 0, 0, [0, 1]),
            two("R2", 20.32, 0, [1, 0]),
            two("R3", 10.16, -10.16, [0, 2], rotation=90),
            two("R4", 30.48, -10.16, [2, 0]),
        ],
        [[(5.08, 0), (15.24, 0)], [(10.16, 0), (10.16, -5.08), (25.4, -5.08), (25.4, -10.16)]],
    )
    found = import_(tmp_path, [sheet])
    groups = {frozenset(v) for v in nets(found).values() if len(v) > 1}
    assert groups == {frozenset({"R1.2", "R2.1"}), frozenset({"R3.2", "R4.1"})}
    assert "touch in Proteus without being connected" in notes(found)
    assert "may differ" not in notes(found)


def test_units_of_one_part_become_one_symbol(tmp_path):
    amp = pf.device(
        [
            Pin("IN", -2.54, 0, kind=1),
            Pin("OUT", 2.54, 0, 180, kind=2),
            Pin("VCC", 0, 0, kind=7, visible=False),
            Pin("GND", 0, 0, kind=7, visible=False),
        ],
        pf.path((-2.54, -2), (2.54, 0), (-2.54, 2), (-2.54, -2)),
    )
    sheet = Sheet(
        [
            Part("U1:A", "AMP", "AMP", [("IN", "2"), ("OUT", "1"), ("VCC", "8"), ("GND", "4")], 0, 0, wires=[0, 1, 0, 0], entry=7),
            Part("U1:B", "AMP", "AMP", [("IN", "6"), ("OUT", "7"), ("VCC", "8"), ("GND", "4")], 20.32, 0, wires=[1, 0, 0, 0], entry=7),
        ],
        [[(5.08, 0), (15.24, 0)]],
    )  # fmt: skip
    found = import_(tmp_path, [sheet], {"AMP": amp})
    (part,) = found.project.schematic.parts
    assert part.ref == "U1" and sorted(p.number for p in part.symbol.pins) == ["1", "2", "4", "6", "7", "8"]
    result = nets(found)
    assert {"U1.1", "U1.6"} in result.values()
    assert result["VCC"] == {"U1.8"} and result["GND"] == {"U1.4"}


def test_sheets_are_put_next_to_each_other_and_share_names(tmp_path):
    found = import_(tmp_path, [divider(), Sheet([two("R3", 0, 0, [1, 0])], [[(-5.08, 0), (-10.16, 0)]], [Terminal("$TERDEFAULT", "out", -12.7, 0, wire=1)])])  # fmt: skip
    assert next(v for k, v in nets(found).items() if k.casefold() == "out") == {"R1.1", "R2.2", "R3.1"}
    assert "2 sheets" in notes(found)


def test_parts_get_usable_names(tmp_path):
    sheet = Sheet(
        [two("RESET", 0, 0, [0, 0]), two("", 0, 20, [0, 0]), two("R1", 0, 40, [0, 0]), two("R1", 0, 60, [0, 0])]
    )
    found = import_(tmp_path, [sheet])
    refs = [p.ref for p in found.project.schematic.parts]
    assert len(set(refs)) == 4 and all(r[-1].isdigit() for r in refs) and "RESET1" in refs
    assert "RESET is now RESET1" in notes(found)


def test_board_and_schematic_belong_together(tmp_path):
    fill = pf.zone(15, [(1, 1), (39, 1), (39, 29), (1, 29), (1, 1)], "GND=POWER")
    found = import_(tmp_path, [divider()], packages={"R1": "RES40", "R2": "RES40"}, pcb=make_board(items=[fill]))
    board = found.project.board
    parts = {c.ref: c for c in board.components}
    assert {"R1", "R2"} <= set(parts) and parts["R2"].rotation == 90
    pads = {p.label: p for c in board.components for p in board.pads(c)}
    assert pads["R2.1"].center == (mm(30), mm(10)) and pads["R1.2"].center == (mm(15), mm(20))
    assert {k: board.net_name(p.net) for k, p in pads.items()} == {
        "R1.1": "OUT", "R1.2": "VCC", "R2.1": "GND", "R2.2": "OUT",
    }  # fmt: skip
    assert pads["R1.1"].drill == (30 * 25_400) and pads["R1.1"].kind is PadKind.THROUGH
    assert {(t.layer, t.width) for t in board.traces} == {(Layer.TOP, mm(0.5)), (Layer.BOTTOM, mm(1))}
    assert len(board.traces) == 4 and len(board.vias) == 1
    (zone,) = board.zones
    assert zone.layer is Layer.BOTTOM and zone.clearance == mm(0.3) and board.net_name(zone.net) == "GND"
    assert board.outline and board.outline.points == ((0, 0), (mm(40), 0), (mm(40), mm(30)), (0, mm(30)))
    assert all(p.symbol for p in (parts["R1"], parts["R2"]))
    # Nothing is left for the update that runs when the PCB is shown.
    assert plan_board_update(found.project.schematic, board).changes == {}
    assert not [i for i in run_drc(board).issues if i.severity == "Error"]
    assert not any(n.check for n in found.notes), notes(found)
    round_trip(found)


def test_board_alone(tmp_path):
    found = import_(tmp_path, pcb=make_board())
    assert found.project.schematic.empty and found.counts["placed"] == 2
    round_trip(found)


def test_what_cannot_be_kept_is_reported(tmp_path):
    more = make_board(
        parts=[Placed("X1", "ODD PART", 20, 10, [(pf.ODD, 20, 10, "")])],
        packages={"ODD PART": pf.package([("1", 0, 0, "ODD")])},
        items=[pf.graphic(15, pf.text(5, 5, "COPPER")), pf.graphic(28, pf.circle(20, 5, 2))],
        copper=[pf.track(3, 0, [(1, 1), (2, 2)], "OUT")],
    )
    found = import_(tmp_path, [divider()], packages={"R1": "RES40", "R2": "RES40"}, pcb=more)
    text = notes(found)
    for expected in ("ODD PART (ODD)", "text in copper", "not in the schematic. X1"):
        assert expected in text
    (hole,) = found.project.board.cutouts
    assert hole.is_circle and not found.project.board.outline.radii
    pad = next(p for c in found.project.board.components if c.ref == "X1" for p in found.project.board.pads(c))
    assert pad.center == (mm(21), mm(11))


def test_a_panel_keeps_all_copies(tmp_path):
    copy = Placed("R1", "RES40", 10, 5, [(pf.CPAD, 5, 5, "OUT"), (pf.SPAD, 15, 5, "VCC/VDD")])
    found = import_(tmp_path, [divider()], packages={"R1": "RES40", "R2": "RES40"}, pcb=make_board(parts=[copy]))
    refs = {c.ref: c for c in found.project.board.components}
    assert refs["R1"].symbol and refs["R1_2"].symbol is None
    assert "more than once" in notes(found)


def test_of_a_panel_the_board_of_the_schematic_is_used(tmp_path):
    parts = [
        Placed("R1", "RES40", 60, 20, [(pf.CPAD, 55, 20, "OUT"), (pf.SPAD, 65, 20, "VCC/VDD")]),
        Placed("R2", "RES40", 80, 15, [(pf.CPAD, 80, 10, "GND=POWER"), (pf.SPAD, 80, 20, "OUT")], 90),
    ]
    panel = make_board(
        parts=parts,
        items=[pf.graphic(28, pf.box(50, 0, 40, 30)), pf.graphic(16, pf.text(70, 26, "TEST"))],
        copper=[pf.track(0, 0, [(55, 20), (55, 25), (80, 25), (80, 20)], "OUT")],
    )
    found = import_(tmp_path, [divider()], packages={"R1": "RES40", "R2": "RES40"}, pcb=panel)
    board = found.project.board
    assert {c.ref for c in board.components if c.footprint.pads} == {"R1", "R2"}
    assert max(p[0] for t in board.traces for p in (t.start, t.end)) == mm(30)
    assert board.outline and board.outline.points[1] == (mm(40), 0)
    assert "panel" in notes(found)
    assert not [i for i in run_drc(board).issues if i.severity == "Error"]


def test_an_outline_can_be_made_of_loose_lines_and_curves(tmp_path):
    pieces = [pf.line(0, 0, 40, 0), pf.line(0, 30, 0, 0), pf.line(40, 30, 0, 30)]
    pieces.append(pf.path((40, 0), (45, 10), (45, 20), (40, 30), kinds=[0, 2, 2, 2]))
    found = import_(tmp_path, pcb=pf.board({}, [pf.graphic(28, p) for p in pieces], []))
    outline = found.project.board.outline
    assert outline and len(outline.points) > 8
    assert max(x for x, _ in outline.points) == pytest.approx(mm(43.75), abs=2)


def test_files_that_are_something_else_are_refused(tmp_path):
    other = tmp_path / "other.pdsprj"
    other.write_bytes(b"not a zip")
    with pytest.raises(ProjectError):
        proteus_import.load(other)
    with zipfile.ZipFile(other, "w") as archive:
        archive.writestr("readme.txt", "hello")
    assert not proteus.is_proteus(other)
    with pytest.raises(ProjectError):
        proteus_import.load(other)
    with pytest.raises(ProjectError):
        proteus_import.load(tmp_path / "missing.pdsprj")


def test_damaged_files_never_do_more_than_fail_politely(tmp_path):
    sch = pf.schematic({"RES": pf.TWO_PINS}, [divider()])
    parts, pcb = pf.parts_list([divider()], {"R1": "RES40"}), make_board()
    chance = random.Random(1)
    opened = 0
    for _ in range(300):
        files = [bytearray(sch), bytearray(parts), bytearray(pcb)]
        for _ in range(chance.randint(1, 6)):
            raw = chance.choice(files)
            if chance.random() < 0.15:
                del raw[chance.randrange(len(raw)) :]
                raw += b"\0"
            else:
                raw[chance.randrange(len(raw))] = chance.choice((0, 1, 0x7F, 0xFF, chance.randrange(256)))
        target = pf.write(tmp_path / "damaged.pdsprj", *map(bytes, files))
        try:
            round_trip(proteus_import.load(target))
            opened += 1
        except ProjectError:
            pass
    assert opened > 100
