"""Design rules check: valid boards pass, and each deliberate mistake is found."""

from __future__ import annotations

import csv
import io
import json
import random
from dataclasses import fields, replace
from pathlib import Path

import pytest

from circuitforge.core import ops, project, rule_ops
from circuitforge.core.checks import Issue, Severity
from circuitforge.core.document import Document
from circuitforge.core.drc import run_drc
from circuitforge.core.drc_rules import RULES
from circuitforge.core.example import build_example
from circuitforge.core.geometry import Shape, between, convex_overlap, near_pairs, rotate
from circuitforge.core.library import builtin_library
from circuitforge.core.model import (
    SIDES,
    Board,
    FootprintDef,
    IntegrityError,
    LabelPlace,
    Layer,
    Outline,
    PadDef,
    PadKind,
    SilkShape,
    Trace,
    Via,
)
from circuitforge.core.ops import OperationError
from circuitforge.core.presets import PRESETS
from circuitforge.core.report import HEADERS, to_csv, to_html
from circuitforge.core.routing import ObstacleMap
from circuitforge.core.rules import LIMIT_LABELS, OFF, RULES_ID, Limits, NetClass, NetLimits
from circuitforge.core.units import Unit, mm

LIB = builtin_library()
TOP, IN1, IN2, BOTTOM = Layer.TOP, Layer.IN1, Layer.IN2, Layer.BOTTOM


class Bench:
    """A 40 x 40 mm board to put mistakes on."""

    def __init__(self) -> None:
        self.doc = Document(Board())
        self.do(ops.set_outline(ops.rectangle((0, 0), (mm(40), mm(40)))))
        self.count = 0

    @property
    def board(self) -> Board:
        return self.doc.design

    def do(self, changes) -> None:
        self.doc.execute("Test", changes)

    def net(self, name: str) -> str:
        key, changes = ops.create_net(self.board, name)
        self.do(changes)
        return key

    def trace(self, x0, y0, x1, y1, net=None, width=0.25, layer=TOP) -> str:
        self.count += 1
        key = f"trc_{self.count:03}"
        self.do({key: Trace(key, layer, (mm(x0), mm(y0)), (mm(x1), mm(y1)), mm(width), net)})
        return key

    def via(self, x, y, net=None, diameter=0.8, drill=0.4) -> str:
        self.count += 1
        key = f"via_{self.count:03}"
        self.do({key: Via(key, (mm(x), mm(y)), mm(diameter), mm(drill), net)})
        return key

    def part(self, footprint: str | FootprintDef, x, y, **kwargs) -> str:
        fp = LIB[footprint] if isinstance(footprint, str) else footprint
        key, changes = ops.add_component(self.board, fp, (mm(x), mm(y)), **kwargs)
        self.do(changes)
        return key

    def limits(self, **values) -> None:
        rules = self.board.rules
        self.do({RULES_ID: replace(rules, limits=replace(rules.limits, **{k: mm(v) for k, v in values.items()}))})

    def found(self, code: str) -> list[Issue]:
        return [i for i in run_drc(self.board).issues if i.code == code]

    def one(self, code: str) -> Issue:
        found = self.found(code)
        assert len(found) == 1, found
        return found[0]


@pytest.fixture
def b() -> Bench:
    return Bench()


def pad(x=0.0, y=0.0, w=1.6, h=1.6, drill=0.0, number="1", kind=PadKind.THROUGH) -> PadDef:
    return PadDef(number, mm(x), mm(y), mm(w), mm(h), drill=mm(drill), kind=kind)


def footprint(*pads: PadDef, silk: tuple[SilkShape, ...] = (), yard: float = 1.5) -> FootprintDef:
    return FootprintDef("TEST", "Test", "", "X", pads, silk, (-mm(yard), -mm(yard), mm(yard), mm(yard)))


# -- valid boards ----------------------------------------------------------------


@pytest.mark.parametrize("preset", ["generic", "oshpark-2", "aisler-2"])
def test_the_example_is_valid(preset):
    board = build_example().board
    board.apply({RULES_ID: replace(board.rules, limits=PRESETS[preset].limits)})
    assert run_drc(board).issues == []


@pytest.mark.parametrize("name", sorted(LIB))
def test_every_footprint_is_valid_by_itself(name):
    bench = Bench()
    bench.do(ops.set_outline(ops.rectangle((-mm(100), -mm(100)), (mm(100), mm(100)))))
    for side in SIDES:
        key = bench.part(name, 0, 0, side=side, rotation=30)
        assert {i.code for i in run_drc(bench.board).issues} <= {"pad-open"}
        bench.do(ops.delete(bench.board, [key]))


def test_an_unrouted_board_lists_every_connection():
    board = build_example(routed=False).board
    result = run_drc(board)
    assert {i.code for i in result.issues} == {"unrouted"}
    pads = {}
    for p in board.all_pads():
        pads.setdefault(p.net, set()).add(p.label)
    assert len(result.issues) == sum(len(v) - 1 for k, v in pads.items() if k)


# -- deliberate mistakes -----------------------------------------------------------


def test_clearance_is_exact(b):
    one, two = b.net("A"), b.net("B")
    first = b.trace(5, 10, 20, 10, one)
    b.trace(5, 10.45, 20, 10.45, two)  # 0.45 between centres, 0.25 wide: exactly 0.2 apart
    assert not b.found("clearance")
    b.do({first: replace(b.board.objects[first], width=mm(0.26))})
    issue = b.one("clearance")
    assert (issue.measured, issue.required, issue.severity) == (mm(0.195), mm(0.2), Severity.ERROR)
    assert set(issue.objects) == {"trc_001", "trc_002"}
    assert issue.location and mm(10.1) < issue.location[1] < mm(10.35)


def test_clearance_only_counts_on_a_shared_layer_and_between_nets(b):
    one, two = b.net("A"), b.net("B")
    b.trace(5, 10, 20, 10, one)
    b.trace(5, 10.3, 20, 10.3, two, layer=BOTTOM)
    b.trace(5, 9.7, 20, 9.7, one)
    assert not b.found("clearance") and not b.found("short")
    b.via(25, 10, two)
    b.trace(25.6, 5, 25.6, 15, one, layer=BOTTOM)
    assert b.one("clearance").measured == mm(0.6 - 0.4 - 0.125)


def test_copper_without_a_net_needs_clearance_too(b):
    net = b.net("A")
    b.trace(5, 10, 20, 10, net)
    b.trace(5, 10.3, 20, 10.3)
    assert b.one("clearance").measured == mm(0.05)
    b.trace(20, 10, 20, 10.3)  # now the loose copper is joined to net A
    assert not b.found("clearance")


def test_diagonal_clearance(b):
    one, two = b.net("A"), b.net("B")
    b.trace(10, 10, 20, 20, one)
    b.via(15.5, 14.5, two, diameter=1.0)
    issue = b.one("clearance")
    assert issue.measured == pytest.approx(mm(0.5 * 2**0.5 - 0.5 - 0.125), abs=2)


def test_short(b):
    b.trace(5, 10, 20, 10, b.net("A"))
    b.trace(10, 5, 10, 20, b.net("B"))
    issue = b.one("short")
    assert "A" in issue.text and "B" in issue.text and issue.location == (mm(10), mm(10))
    assert not b.found("clearance")


def test_footprint_with_pads_that_are_too_close_is_reported_once(b):
    pads = [pad(i * 0.5, w=0.35, h=1, number=str(i), kind=PadKind.SMD) for i in range(6)]
    b.part(footprint(*pads), 10, 10)
    assert b.one("clearance").measured == mm(0.15)


def test_trace_width(b):
    b.trace(5, 10, 20, 10, b.net("A"), width=0.19)
    issue = b.one("trace-width")
    assert (issue.measured, issue.required) == (mm(0.19), mm(0.2))


def test_via_sizes(b):
    b.via(10, 10, diameter=0.5, drill=0.25)
    found = {i.code: (i.measured, i.required) for i in run_drc(b.board).issues}
    assert found["via-diameter"] == (mm(0.5), mm(0.6))
    assert found["drill"] == (mm(0.25), mm(0.3))
    assert found["annular-ring"] == (mm(0.125), mm(0.15))


def test_pad_hole_and_ring(b):
    b.part(footprint(pad(w=0.5, h=2, drill=0.25)), 10, 10)
    assert b.one("drill").measured == mm(0.25)
    assert b.one("annular-ring").measured == mm(0.125)  # on the narrow side
    b.part("MountingHole_M3", 30, 30)
    assert len(b.found("annular-ring")) == 1  # an unplated hole needs no ring


def test_edge_clearance_on_a_notched_board(b):
    b.do(ops.set_outline([(0, 0), (mm(40), 0), (mm(40), mm(40)), (mm(20), mm(15)), (0, mm(40))]))
    b.trace(10, 0.4, 20, 0.4)  # 0.275 from the bottom side
    issue = b.one("edge-clearance")
    assert (issue.measured, issue.required) == (mm(0.275), mm(0.3))
    b.via(20, 14.5, diameter=0.6, drill=0.3)  # just below the notch
    assert {i.measured for i in b.found("edge-clearance")} >= {mm(0.275)} and len(b.found("edge-clearance")) == 2
    b.trace(10, 20, 30, 20)  # passes through the notch, both ends inside
    assert "trace" in b.one("outside-board").text


def test_outside(b):
    b.part("R_0805", 39.5, 20)
    b.part("R_0805", 60, 20)
    b.via(40.2, 5, diameter=0.8)
    assert len(b.found("outside-board")) == 3 and not b.found("edge-clearance")


def test_mounting_hole_close_to_the_edge(b):
    b.part("MountingHole_M3", 1.7, 20)
    assert "ounting hole" in b.one("edge-clearance").text


def test_hole_spacing(b):
    net = b.net("A")
    b.via(10, 10, net)
    b.via(10.6, 10, net)  # same net, but the wall is only 0.2 mm
    assert b.one("hole-spacing").measured == mm(0.2)
    b.via(10, 10, net)
    assert min(i.measured or 0 for i in b.found("hole-spacing")) == 0


def test_trace_over_a_mounting_hole(b):
    b.part("MountingHole_M3", 20, 20)
    b.trace(10, 20, 30, 20, b.net("A"))
    issue = b.one("hole-clearance")
    assert issue.measured == 0 and "runs into" in issue.text
    b.trace(10, 21.9, 30, 21.9, b.net("B"))
    assert len(b.found("hole-clearance")) == 2


def test_hole_clearance_to_a_thin_ring(b):
    b.limits(hole_clearance=0.4)
    b.via(10, 10, b.net("A"), diameter=0.6, drill=0.4)
    b.trace(5, 10.65, 15, 10.65, b.net("B"))  # copper gap 0.225 is fine, 0.325 to the hole is not
    assert not b.found("clearance")
    assert b.one("hole-clearance").measured == mm(0.325)


def test_board_outline(b):
    b.do({"outline": Outline(((0, 0), (mm(10), mm(10)), (mm(10), 0), (0, mm(10))))})
    assert "cross" in b.one("outline-invalid").text
    b.do({"outline": None})
    assert b.one("outline-missing").severity is Severity.WARNING


def test_overlapping_parts(b):
    b.part("R_0805", 10, 10)
    other = b.part("C_0805", 11, 10.5, rotation=20)
    issue = b.one("courtyard-overlap")
    assert "R1" in issue.text and "C1" in issue.text and issue.measured is not None and issue.measured < 0
    b.do(ops.flip(b.board, [other]))
    assert not b.found("courtyard-overlap")


def test_parts_may_stand_side_by_side(b):
    x0, _, x1, _ = LIB["R_0805"].courtyard
    b.part("R_0805", 10, 10)
    b.do(ops.add_component(b.board, LIB["R_0805"], (mm(10) + x1 - x0, mm(10)))[1])
    assert not b.found("courtyard-overlap")


def test_silkscreen(b):
    line = SilkShape(((-mm(1), 0), (mm(1), 0)))
    marked = footprint(pad(0, 1.2, 0.5, 0.5, kind=PadKind.SMD), silk=(line,))
    b.part(marked, 10, 10)
    assert not run_drc(b.board).issues or {i.code for i in run_drc(b.board).issues} == {"pad-open"}
    b.part(marked, 10, 8.8)  # its pad and its name lie on the first part
    marking, name = sorted(b.found("silk-over-pad"), key=lambda i: "name" in i.text)
    assert marking.measured == 0 and "printed name" in name.text
    second = next(c for c in b.board.components if c.ref == "X2")
    b.do({second.id: replace(second, label=LabelPlace.HIDDEN)})
    assert b.one("silk-over-pad") == marking
    b.part(marked, 30, 10)
    b.part(marked, 30, 10, rotation=90)
    assert b.found("silk-overlap")
    b.part(marked, 39.5, 30)
    assert {i.severity for i in b.found("silk-edge")} == {Severity.INFO}


def test_open_ends(b):
    net = b.net("A")
    b.trace(5, 10, 10, 10, net)
    b.trace(10, 10, 10, 15, net)
    assert [i.location for i in b.found("trace-end")] == [(mm(5), mm(10)), (mm(10), mm(15))]
    b.via(5, 10, net)
    assert len(b.found("trace-end")) == 1


def test_unconnected_pads(b):
    r1, r2 = b.part("R_0805", 10, 10), b.part("R_0805", 20, 10)
    net = b.net("SIG")
    b.do(ops.assign_pads(b.board, [(r1, "2")], net))
    assert b.one("single-pad-net") and len(b.found("pad-open")) == 2
    b.do(ops.assign_pads(b.board, [(r2, "1")], net))
    issue = b.one("unrouted")
    assert "R1.2" in issue.text and "R2.1" in issue.text and set(issue.objects) == {r1, r2}


def test_a_cutout_that_reaches_the_edge_is_reported():
    bench = Bench()
    bench.do(ops.add_cutout(ops.rectangle((mm(35), mm(5)), (mm(45), mm(9))))[1])
    assert "cutout-invalid" in {i.code for i in run_drc(bench.board).issues}


def test_every_rule_has_a_test_and_every_issue_is_complete():
    source = Path(__file__).read_text(encoding="utf-8")
    source += Path(__file__).with_name("test_zones.py").read_text(encoding="utf-8")
    source += Path(__file__).with_name("test_mechanics.py").read_text(encoding="utf-8")
    source += Path(__file__).with_name("test_lengths.py").read_text(encoding="utf-8")
    source += Path(__file__).with_name("test_pairs.py").read_text(encoding="utf-8")
    for rule in RULES.values():
        assert f'"{rule.id}"' in source or rule.id in ("duplicate-reference", "pad-without-net"), rule.id
        assert rule.title and rule.explanation
    bench = Bench()
    rng = random.Random(4)
    names = ["R_0805", "SOIC-8", "PinHeader_1x04_P2.54mm", "MountingHole_M3", "LED_THT_D5.0", "SOT-23"]
    names = [n for n in names if n in LIB]
    nets = [bench.net(n) for n in "ABC"]
    for _ in range(25):
        key = bench.part(rng.choice(names), rng.uniform(0, 41), rng.uniform(0, 41), rotation=rng.choice((0, 45, 90)))
        numbers = bench.board.objects[key].footprint.pad_numbers
        if numbers:
            bench.do(ops.assign_pads(bench.board, [(key, rng.choice(numbers))], rng.choice(nets)))
        bench.trace(*(rng.uniform(0, 40) for _ in range(4)), rng.choice([*nets, None]), rng.choice((0.1, 0.25)))
        bench.via(rng.uniform(0, 40), rng.uniform(0, 40), rng.choice(nets), 0.5, 0.35)
    issues = run_drc(bench.board).issues
    assert len({i.code for i in issues}) >= 14
    assert len({i.key for i in issues}) == len(issues)
    for issue in issues:
        assert issue.text and issue.key and issue.objects, issue
        assert issue.location, issue
        assert issue.measured is not None or issue.found, issue
        assert issue.required is not None or issue.needed, issue
        assert all(k in bench.board.objects for k in issue.objects)
    # The same board always gives the same result, whatever order it was drawn in.
    shuffled = list(bench.board.objects.items())
    rng.shuffle(shuffled)
    again = run_drc(Board(dict(shuffled))).issues
    assert {(i.key, i.measured) for i in again if i.code != "unrouted"} == {
        (i.key, i.measured) for i in issues if i.code != "unrouted"
    }


def test_clearance_agrees_with_a_brute_force_search():
    from circuitforge.core.connectivity import copper_items

    rng = random.Random(11)
    for _ in range(6):
        bench = Bench()
        nets = [bench.net(n) for n in "ABCD"]
        for _ in range(25):
            x, y = rng.uniform(5, 25), rng.uniform(5, 25)
            bench.trace(x, y, x + rng.uniform(-4, 4), y + rng.uniform(-4, 4), rng.choice(nets), layer=rng.choice(SIDES))
            bench.via(rng.uniform(5, 25), rng.uniform(5, 25), rng.choice(nets))
        items = copper_items(bench.board)
        expected = set()
        for i, p in enumerate(items):
            for q in items[i + 1 :]:
                if p.net != q.net and p.layers & q.layers and 0 < p.shape.distance(q.shape) < mm(0.2):
                    expected.add(frozenset((p.owner, q.owner)))
        assert {frozenset(i.objects) for i in bench.found("clearance")} == expected


# -- rules ------------------------------------------------------------------------


def test_net_classes_and_overrides(b):
    power, signal = b.net("VCC"), b.net("SIG")
    b.trace(5, 10, 20, 10, power, width=0.4)
    b.trace(5, 10.75, 20, 10.75, signal, width=0.3)  # 0.4 apart
    assert not b.found("clearance") and not b.found("trace-width")
    wide = NetClass("cls_1", "Power", NetLimits(clearance=mm(0.5), trace_width=mm(0.5)))
    b.do(rule_ops.change_rules(b.board, replace(b.board.rules, classes=(wide,)), {power: ("cls_1", NetLimits())}))
    assert b.one("clearance").required == mm(0.5)  # the larger of the two nets
    assert (b.one("trace-width").measured, b.one("trace-width").required) == (mm(0.4), mm(0.5))
    b.do(rule_ops.change_rules(b.board, b.board.rules, {power: ("cls_1", NetLimits(trace_width=mm(0.35)))}))
    assert not b.found("trace-width") and b.found("clearance")
    assert b.board.net_limits(power) == NetLimits(mm(0.5), mm(0.35), mm(0.6), mm(0.3))


def test_removing_a_class_frees_its_nets_and_can_be_undone(b):
    net = b.net("VCC")
    b.do(
        rule_ops.change_rules(b.board, replace(b.board.rules, classes=(NetClass("c", "P"),)), {net: ("c", NetLimits())})
    )
    with pytest.raises(IntegrityError):
        b.board.apply({RULES_ID: replace(b.board.rules, classes=())})
    b.do(rule_ops.change_rules(b.board, replace(b.board.rules, classes=())))
    assert b.board.objects[net].net_class is None
    b.doc.undo()
    assert b.board.objects[net].net_class == "c"
    b.do(ops.rename_net(b.board, net, "VDD"))
    assert b.board.objects[net].net_class == "c"
    with pytest.raises(OperationError):
        rule_ops.change_rules(b.board, replace(b.board.rules, classes=(NetClass("c", "P"), NetClass("d", "p"))))


def test_severity(b):
    b.trace(5, 10, 20, 10, b.net("A"), width=0.1)
    b.do(rule_ops.change_rules(b.board, replace(b.board.rules, severities=(("trace-width", "Info"),))))
    assert b.one("trace-width").severity is Severity.INFO
    b.do(rule_ops.change_rules(b.board, replace(b.board.rules, severities=(("trace-width", OFF),))))
    assert not b.found("trace-width")


def test_accepted_violations(b):
    one, two = b.net("A"), b.net("B")
    b.trace(5, 10, 20, 10, one)
    other = b.trace(5, 10.4, 20, 10.4, two)
    with pytest.raises(OperationError):
        rule_ops.accept(b.board, b.one("clearance"), "  ")
    b.do(rule_ops.accept(b.board, b.one("clearance"), "Low voltage"))
    assert not b.found("clearance")
    assert run_drc(b.board).excluded[0][1].reason == "Low voltage"
    b.do(ops.move(b.board, [other], 0, mm(0.02)))
    assert not b.found("clearance")  # better than what was accepted
    b.do(ops.move(b.board, [other], 0, -mm(0.05)))
    assert "worse" in b.one("clearance").text  # but it must not get worse unnoticed
    b.do(ops.move(b.board, [other], 0, mm(5)))
    result = run_drc(b.board)
    assert len(result.unused) == 1 and not result.excluded
    b.do(rule_ops.stop_accepting(b.board, result.unused[0].key))
    assert b.board.rules.accepted == ()


def test_presets_are_complete_and_sourced():
    names = {f.name for f in fields(Limits)}
    assert set(LIMIT_LABELS) == names
    for key, preset in PRESETS.items():
        assert preset.key == key and set(preset.published) <= names
        assert bool(preset.source) == (key != "generic")
        limits = preset.limits
        assert limits.via_diameter >= limits.via_drill + 2 * limits.via_ring - 1_000
        assert set(preset.unpublished) == (names - set(preset.published) if preset.source else set())


def test_crowding_while_routing(b):
    one, two = b.net("A"), b.net("B")
    b.trace(5, 10, 20, 10, one)
    b.part("MountingHole_M3", 30, 30)
    near = Shape(((mm(5), mm(10.35)), (mm(20), mm(10.35))), mm(0.125))
    obstacles = ObstacleMap(b.board)
    found = obstacles.crowding(near, {TOP}, two)
    assert found and (round(found.gap), found.needed) == (mm(0.1), mm(0.2))
    assert obstacles.crowding(near, {TOP}, one) is None and obstacles.crowding(near, {BOTTOM}, two) is None
    x = 30 - 1.6 - 0.2  # beside the 3.2 mm hole
    assert obstacles.crowding(Shape(((mm(x), mm(30)),), mm(0.1)), {TOP}, two)


# -- files and reports ---------------------------------------------------------------


def test_rules_are_saved(b, tmp_path):
    net = b.net("VCC")
    b.trace(5, 10, 20, 10, net, width=0.1)
    rules = replace(b.board.rules, classes=(NetClass("c", "Power", NetLimits(trace_width=mm(1))),), preset="aisler-2")
    rules = replace(rules, limits=PRESETS["aisler-2"].limits, severities=(("silk-edge", OFF),))
    b.do(rule_ops.change_rules(b.board, rules, {net: ("c", NetLimits(clearance=mm(0.4)))}))
    b.do(rule_ops.accept(b.board, b.one("trace-width"), "Fuse"))
    path = tmp_path / "x.cforge"
    project.save(project.Project(b.board), path)
    again = project.load(path).board
    assert again.objects == b.board.objects
    assert run_drc(again) == run_drc(b.board)


@pytest.mark.parametrize("version", ["1.0", "1.1"])
def test_older_projects_get_the_generic_rules(version):
    file = Path(__file__).parent / "data" / f"version-{version}.cforge"
    board = project.load(file).board
    assert board.rules == Board().rules and board.traces
    assert run_drc(board).issues == []


def test_damaged_rules_are_refused():
    good = project.to_dict(build_example())

    def broken(change) -> str:
        raw = json.loads(json.dumps(good))
        change(raw["board"])
        with pytest.raises(project.ProjectError) as caught:
            project.from_dict(raw)
        return str(caught.value)

    broken(lambda x: x["rules"]["limits"].update(clearance=-1))
    broken(lambda x: x["rules"]["limits"].pop("clearance"))
    broken(lambda x: x["rules"]["severities"].update(short="Fatal"))
    broken(lambda x: x["nets"][0]["limits"].update(colour=1))
    assert "net class" in broken(lambda x: x["nets"][0].update({"class": "missing"}))


def test_reports(b):
    net = b.net("<b>&A")
    b.trace(5, 10, 20, 10, net, width=0.1)
    b.do(rule_ops.change_rules(b.board, b.board.rules, {net: (None, NetLimits(clearance=mm(0.3)))}))
    result = run_drc(b.board)
    page = to_html(b.board, result, Unit.MM, "Test & more")
    assert "<b>&A" not in page and "&lt;b&gt;&amp;A" in page and "0.1 mm" in page and "Test &amp; more" in page
    rows = list(csv.reader(io.StringIO(to_csv(b.board, result, Unit.MIL))))
    assert rows[0] == HEADERS and len(rows) == len(result.issues) + 1
    row = next(r for r in rows if r[1] == "trace-width")
    assert row[0] == "Error" and row[3] == "trc_001" and row[5].endswith("mil") and all(row[:8])
    b.do(rule_ops.accept(b.board, b.one("trace-width"), "=cmd"))
    text = to_csv(b.board, run_drc(b.board), Unit.MM)
    assert "'=cmd" in text and "Accepted" in text
    assert "No problems" in to_html(build_example().board, run_drc(build_example().board), Unit.MM, "x")


# -- geometry ----------------------------------------------------------------------


def test_convex_overlap():
    square = ((0, 0), (100, 0), (100, 100), (0, 100))
    assert convex_overlap(square, tuple((x + 100, y) for x, y in square)) == 0
    assert convex_overlap(square, tuple((x + 90, y) for x, y in square)) == pytest.approx(10)
    turned = tuple((x + 160, y + 50) for x, y in (rotate(p, 45) for p in ((-50, -50), (50, -50), (50, 50), (-50, 50))))
    assert convex_overlap(square, turned) == pytest.approx(10.7, abs=1)
    assert convex_overlap(square, tuple((x + 80, y + 40) for x, y in turned)) == 0  # boxes overlap, shapes do not


def test_between_and_near_pairs():
    a, c = Shape(((0, 0),), 100), Shape(((1000, 0),), 300)
    assert between(a, c) == (400, 0)  # halfway between the outlines at 100 and 700
    rng = random.Random(2)
    boxes = [
        (x, y, x + rng.randrange(50), y + rng.randrange(50))
        for x, y in ((rng.randrange(500), rng.randrange(500)) for _ in range(80))
    ]
    expected = {
        (i, j)
        for i in range(80)
        for j in range(i + 1, 80)
        if boxes[i][0] - 10 <= boxes[j][2]
        and boxes[j][0] - 10 <= boxes[i][2]
        and boxes[i][1] - 10 <= boxes[j][3]
        and boxes[j][1] - 10 <= boxes[i][3]
    }
    assert set(near_pairs(boxes, 10)) == expected
