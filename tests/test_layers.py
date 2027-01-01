"""Boards with inner copper layers: the model, files, checks, routing, production files and imports."""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import UTC, datetime

import altium_file as af
import kicad_file as kf
import proteus_file as pf
import pytest
from test_drc import BOTTOM, IN1, IN2, TOP
from test_zones import HOLE, Pour, covers

from circuitforge.ai.edits import layer_in
from circuitforge.core import altium_import, kicad_import, ops, package, project, proteus_import
from circuitforge.core.autoroute import route_missing
from circuitforge.core.connectivity import analyse
from circuitforge.core.drc import run_drc
from circuitforge.core.fabrication import Fab
from circuitforge.core.geometry import bbox_of
from circuitforge.core.gerber_set import compare, read_set
from circuitforge.core.lengths import depth
from circuitforge.core.model import (
    INNER_LAYERS,
    SIDES,
    STACK_ID,
    IntegrityError,
    Layer,
    LayerStack,
    PadConnection,
    Trace,
)
from circuitforge.core.project import Project
from circuitforge.core.units import mm

WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
MIL = 25_400


@pytest.fixture
def b() -> Pour:
    """Four layers, with the names GND and nothing inside."""
    found = Pour()
    found.do({STACK_ID: LayerStack(("GND", ""))})
    return found


def codes(b) -> set[str]:
    return {i.code for i in run_drc(b.board).issues}


# -- the model ---------------------------------------------------------------------------------


def test_the_layers_of_a_board():
    assert Pour().board.layers == SIDES
    stack = LayerStack(("GND", "", "3V3", ""))
    assert stack.layers == (TOP, IN1, IN2, Layer.IN3, Layer.IN4, BOTTOM)
    assert [x.number for x in stack.layers] == [0, 1, 2, 3, 4, 0]
    assert len(Layer) == 32 and list(Layer) == [TOP, *INNER_LAYERS, BOTTOM]


def test_names_and_what_the_board_does_not_have(b):
    assert b.board.layer_name(IN1) == "Inner copper 1 (GND)" and b.board.layer_name(IN2) == "Inner copper 2"
    with pytest.raises(IntegrityError, match="inner copper 3"):
        b.trace(1, 1, 5, 1, layer=Layer.IN3)
    b.trace(1, 1, 5, 1, layer=IN2)
    with pytest.raises(IntegrityError, match="inner copper 2"):
        b.do({STACK_ID: LayerStack()})
    part = b.part("R_0805", 20, 20)
    with pytest.raises(IntegrityError, match="inside the board"):
        b.do({part: replace(b.board.objects[part], side=IN1)})


def test_layers_change_with_their_copper_and_come_back(b):
    one, two, top = (b.trace(1, y, 5, y, layer=layer) for y, layer in ((1, IN1), (2, IN2), (3, TOP)))
    zone = b.zone(layer=IN1)
    before = dict(b.board.objects)
    b.do(ops.set_layers(b.board, [(IN2, "A"), (None, " new  one "), (IN1, ""), (None, "")]))
    assert b.board.stack.inner == ("A", "new one", "", "")
    where = {k: b.board.objects[k].layer for k in (one, two, top, zone)}
    assert where == {one: Layer.IN3, two: IN1, top: TOP, zone: Layer.IN3}
    b.do(ops.set_layers(b.board, [(IN1, "A")]))
    assert one not in b.board.objects and zone not in b.board.objects and b.board.objects[two].layer is IN1
    b.doc.undo()
    b.doc.undo()
    assert b.board.objects == before
    for wrong in ([(IN1, ""), (IN1, "")], [(Layer.IN9, "")], [(None, "")] * 31):
        with pytest.raises(ops.OperationError):
            ops.set_layers(b.board, wrong)
    assert ops.set_layers(b.board, [(IN1, "GND"), (IN2, "")]) == {}


def test_holes_have_copper_on_every_layer(b):
    part, small = b.part(HOLE, 10, 10), b.part("R_0805", 20, 20)
    assert b.board.pads(b.board.objects[part])[0].layers == set(b.board.layers)
    assert b.board.pads(b.board.objects[small])[0].layers == {TOP}
    b.do({STACK_ID: LayerStack()})  # also after the pads were asked for once
    assert b.board.pads(b.board.objects[part])[0].layers == set(SIDES)


def test_turning_copper_over_mirrors_the_layers(b):
    keys = [b.trace(1, y, 5, y, layer=layer) for y, layer in enumerate(b.board.layers, 1)]
    b.do(ops.flip(b.board, keys))
    assert [b.board.objects[k].layer for k in keys] == [BOTTOM, IN2, IN1, TOP]


# -- files -------------------------------------------------------------------------------------


def test_a_project_keeps_its_layers(b):
    b.trace(1, 1, 5, 1, layer=IN2)
    b.zone(layer=IN1, net=b.net("GND"))
    text = json.dumps(project.to_dict(Project(board=b.board)))
    again = project.loads(text).board
    assert again.objects == b.board.objects and again.layers == (TOP, IN1, IN2, BOTTOM)


def test_older_files_have_two_layers_and_odd_ones_are_refused(b):
    for number in ("1.0", "1.2"):
        assert project.load(kf.Path(__file__).parent / f"data/version-{number}.cforge").board.layers == SIDES
    b.trace(1, 1, 5, 1, layer=IN2)
    raw = json.loads(json.dumps(project.to_dict(Project(board=b.board))))
    for wrong in ([""], ["", 3], "GND", [""] * 31, None):
        raw["board"]["inner_layers"] = wrong
        with pytest.raises(project.ProjectError):
            project.loads(json.dumps(raw))


# -- connections, zones and rules --------------------------------------------------------------


def test_a_via_joins_every_layer(b):
    net = b.net("A")
    parts = [b.part("R_0805", x, 10) for x in (5, 30)]
    for part in parts:
        b.connect(part, "1", net)
    a, c = (b.board.pads(b.board.objects[p])[0].center for p in parts)
    x0, x1, y = a[0] / 1e6, c[0] / 1e6, a[1] / 1e6
    assert len(analyse(b.board).rats) == 1
    b.trace(x0, y, x0, 15, net), b.trace(x1, y, x1, 15, net)
    inner = b.trace(x0, 15, x1, 15, net, layer=IN2)
    assert analyse(b.board).rats  # copper above other copper is not joined
    b.via(x0, 15, net), b.via(x1, 15, net)
    assert not analyse(b.board).rats
    b.do({inner: None})
    assert len(analyse(b.board).rats) == 1


def test_copper_is_checked_on_its_own_layer(b):
    one, two = b.net("A"), b.net("B")
    b.trace(5, 10, 20, 10, one, layer=IN1)
    crossing = b.trace(10, 5, 10, 15, two, layer=IN2)
    assert "short" not in codes(b)
    b.do({crossing: replace(b.board.objects[crossing], layer=IN1)})
    assert "short" in codes(b)
    b.do({crossing: None})
    b.via(12, 10, two)  # passes through the trace on the inner layer
    assert "short" in codes(b)


def test_a_plane_leaves_room_for_other_vias_and_joins_its_own(b):
    gnd, sig = b.net("GND"), b.net("SIG")
    b.via(10, 10, sig)
    b.via(20, 20, gnd)
    b.trace(25, 25, 32, 25, sig, layer=IN1)
    b.trace(8, 30, 30, 30, sig, layer=IN2)
    fill = b.fill(b.zone(net=gnd, layer=IN1))
    assert not covers(fill, 10, 10) and covers(fill, 20, 20) and not covers(fill, 28, 25) and covers(fill, 15, 30)
    assert "clearance" not in codes(b) and "short" not in codes(b)


def test_a_via_counts_its_way_to_an_inner_layer(b):
    thick = b.board.output.thickness
    assert [depth(b.board, layer) for layer in b.board.layers] == [0, mm(0.21), thick - mm(0.21), thick]


# -- routing -----------------------------------------------------------------------------------


def wired(b, name, *places) -> list[str]:
    """Surface-mount parts whose first pads belong together."""
    net = b.net(name)
    parts = [b.part("R_0805", x, y) for x, y in places]
    for part in parts:
        b.connect(part, "1", net)
    return parts


def routed(b) -> list[Trace]:
    before = {t.id for t in b.board.traces}
    b.do(route_missing(b.board, seconds=20).changes)
    assert not analyse(b.board).rats and not codes(b) & {"short", "clearance"}
    return [t for t in b.board.traces if t.id not in before]


def test_pads_reach_a_plane_through_vias(b):
    wired(b, "GND", (10, 10), (30, 30))
    b.zone(1, 1, 39, 39, net=b.board.net_by_name("GND").id, layer=IN1)
    new = routed(b)
    assert len(b.board.vias) == 2 and {t.layer for t in new} == {TOP}
    assert sum(abs(t.start[0] - t.end[0]) + abs(t.start[1] - t.end[1]) for t in new) < mm(8)


def test_the_router_uses_free_inner_layers_and_spares_foreign_planes(b):
    gnd, wall = b.net("GND"), b.net("WALL")
    b.via(35, 35, gnd)
    b.zone(1, 1, 39, 39, net=gnd, layer=IN1)
    for layer in SIDES:  # only the inside is open
        b.trace(20, 0.5, 20, 39.5, wall, width=1, layer=layer)
    wired(b, "SIG", (8, 20), (32, 20))
    layers = {t.layer for t in routed(b)}
    assert IN2 in layers and IN1 not in layers


# -- production files --------------------------------------------------------------------------


def test_the_package_has_every_layer_and_reads_back(b, tmp_path):
    gnd, sig = b.net("GND"), b.net("SIG")
    b.via(10, 10, sig)
    b.trace(10, 10, 30, 10, sig, layer=IN2)
    b.via(30, 30, gnd)
    b.zone(2, 2, 38, 38, net=gnd, layer=IN1)
    found = Project(board=b.board)
    files = package.board_files(found, "demo", WHEN)
    inner = {name: text for name, text in files.items() if "In1_Cu" in name or "In2_Cu" in name}
    assert len(inner) == 2 and not any("In3" in name for name in files)
    texts = "\n".join(files.values())
    for function in ("Copper,L1,Top", "Copper,L2,Inr", "Copper,L3,Inr", "Copper,L4,Bot", "Plated,1,4,PTH"):
        assert function in texts, function
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    result = compare(read_set([tmp_path]), b.board)
    assert result.layers and all(one.same for one in result.layers)
    assert {one.layer.role.fab for one in result.layers} >= {Fab.INNER_1, Fab.INNER_2}
    b.trace(10, 15, 30, 15, layer=IN2)
    changed = [one.layer.role.title for one in compare(read_set([tmp_path]), b.board).layers if not one.same]
    assert changed == ["Inner copper 2"]
    b.do(ops.set_layers(b.board, []))
    assert "inner" in " ".join(compare(read_set([tmp_path]), b.board).notes).lower()


# -- imports -----------------------------------------------------------------------------------


def test_altium_layers_come_in_the_order_of_the_board(tmp_path):
    """Two signal layers and two planes, one of them divided."""
    square = ((1000, 1000), (2000, 1000), (2000, 2000), (1000, 2000))
    data = {
        "Nets6": b"".join(af.record(NAME=n) for n in ("GND", "VCC", "SIG")),
        "Vias6": af.via(1500, 1500, 40, 20, 2) + af.via(1200, 1200, 40, 20, 0),
        "Tracks6": af.track(2, 1500, 1500, 1800, 1500, 10, net=2)
        + af.track(39, 1000, 1000, 2000, 1000, 20)  # the edge of the plane
        + af.track(39, 1300, 1700, 1400, 1700, 20),  # a cut in it
        "Polygons6": af.record(
            LAYER="PLANE2", NET=1, POLYGONTYPE="Split Plane",
            **af.corners((1000, 1000), (1500, 1000), (1500, 2000), (1000, 2000)),
        ),
        "Rules6": af.rule("PlaneConnect", "P", PLANECONNECTSTYLE="Direct") + af.rule("Clearance", "C", GAP="8mil"),
    }  # fmt: skip
    path = tmp_path / "four.PcbDoc"
    names = {"LAYER39NAME": "Ground", "LAYER2NAME": "MidLayer1", "LAYER40NAME": "Supply", "LAYER3NAME": "Signal B"}
    path.write_bytes(af.board(data, af.corners(*square), layers=(1, 39, 2, 3, 40, 32), PLANE1NETNAME="GND", **names))
    found = altium_import.load(path)
    board = found.project.board
    assert board.stack.inner == ("Ground", "", "Signal B", "Supply")
    assert [t.layer for t in board.traces] == [IN2]
    zones = {z.layer: z for z in board.zones}
    assert set(zones) == {IN1, Layer.IN4}
    assert board.net_name(zones[IN1].net) == "GND" and board.net_name(zones[Layer.IN4].net) == "VCC"
    assert zones[IN1].connection is PadConnection.SOLID and zones[IN1].clearance == 8 * MIL
    assert bbox_of(zones[IN1].points) == (1000 * MIL, 1000 * MIL, 2000 * MIL, 2000 * MIL)
    told = " ".join(n.text for n in found.notes)
    assert "1 lines and areas that cut copper out of internal planes" in told
    assert not {i.code for i in run_drc(board).issues} & {"short", "clearance"}


def test_kicad_layers_keep_their_names(tmp_path):
    pcb = kf.board().replace('(31 "B.Cu" signal)', '(1 "In1.Cu" power "GND") (2 "In2.Cu" signal) (31 "B.Cu" signal)')
    pcb = pcb.replace("(general", '(segment (start 1 1) (end 2 2) (width 0.2) (layer "In2.Cu") (net 0)) (general')
    board = kicad_import.load(kf.project(tmp_path / "demo", pcb=pcb)).project.board
    assert board.stack.inner == ("GND", "") and [t.layer for t in board.traces].count(IN2) == 1


def test_proteus_layers_that_are_used_are_kept(tmp_path):
    copper = [pf.track(3, 0, [(1, 1), (2, 2)], "A"), pf.track(5, 0, [(1, 3), (2, 4)], "B")]
    pcb = pf.board({}, [], [*copper, pf.track(0, 0, [(1, 1), (5, 1)], "A")])
    board = proteus_import.load(pf.write(tmp_path / "a.pdsprj", None, b"", pcb)).project.board
    assert board.layers == (TOP, IN1, IN2, BOTTOM)
    assert {t.layer for t in board.traces} >= {IN1, IN2}


# -- the assistant -----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "layer"),
    [
        ("top", TOP), ("Bottom copper", BOTTOM), ("in1", IN1), ("in1 (GND)", IN1), ("inner layer 2", IN2),
        ("Inner copper 1 (GND)", IN1), ("In2.Cu", IN2), ("gnd", IN1), ("L3", IN2), ("layer 4", BOTTOM),
        ("L1", TOP), (None, None), ("", None), ("both", None), ("top and bottom", None),
    ],
)  # fmt: skip
def test_the_assistant_names_layers(b, text, layer):
    assert layer_in(text, b.board) is layer


@pytest.mark.parametrize("text", ["in3", "inner layer 7", "inner", "L5", "in0"])
def test_a_layer_that_is_not_there_is_never_taken_for_all(b, text):
    with pytest.raises(ops.OperationError, match="top, in1, in2 and bottom"):
        layer_in(text, b.board)
