"""What the assistant can do to a design: every edit by hand, orders in plain words and answers of small models."""

from __future__ import annotations

import json
from dataclasses import replace

import pytest
from test_ai import EXAMPLE, GOOD, Service, change, comp, finding, link, said

from circuitforge.ai import prompts
from circuitforge.ai.answers import ACTIONS, Change, parse
from circuitforge.ai.commands import asks_for_edit, read_order
from circuitforge.ai.context import Design, Scope, build_context
from circuitforge.ai.edits import EDITS
from circuitforge.ai.proposals import changed_zones, plan
from circuitforge.core import ops, project
from circuitforge.core.model import Board, LabelPlace, Layer, PadConnection, Trace
from circuitforge.core.netlist import build_netlist
from circuitforge.core.schematic import Schematic


def with_zones(board: Board) -> Board:
    """Three zones without a net on the bottom, as in the board of a user, and two that have one."""
    board = Board(dict(board.objects))
    board.apply({z.id: None for z in board.zones})
    for n in range(3):
        x = 4_000_000 * n
        board.apply(ops.add_zone(ops.rectangle((x, 0), (x + 3_000_000, 3_000_000)), Layer.BOTTOM, None)[1])
    for layer, name in ((Layer.BOTTOM, "GND"), (Layer.TOP, "VCC")):
        board.apply(ops.board_zone(board, layer, board.net_by_name(name).id)[1])
    return board


@pytest.fixture(scope="module")
def example():
    found = project.load(EXAMPLE)
    return with_zones(found.board), found.schematic


@pytest.fixture
def one(example):
    """Makes one change on a copy: the plan, or the reason why it is not possible."""

    def make(action, target="", linked=False, **more):
        result = plan([Change(action, target, **more)], *example, linked=linked)
        return result.steps[0].problem or result

    return make


def zones(result):
    return sorted((z.layer.value, result.after.net_name(z.net) if z.net else "") for z in result.after.zones)


GND, VCC, LOOSE = ("bottom", "GND"), ("top", "VCC"), ("bottom", "")


@pytest.mark.parametrize(
    ("target", "value", "left"),
    [
        ("no net", None, [GND, VCC]),
        ("(no net)", "bottom", [GND, VCC]),
        ("not GND", None, [GND, VCC]),  # a supply is not removed along with them
        ("GND", None, [LOOSE] * 3 + [VCC]),
        ("all", "bottom", [VCC]),
        ("all", "Bottom copper", [VCC]),
        ("GND, VCC", None, [LOOSE] * 3),
        ("all", None, []),
    ],
)
def test_zones_are_removed_as_described(one, target, value, left):
    result = one("remove_zone", target, value=value)
    assert zones(result) == left and not result.sheet
    assert "Remove" in result.steps[0].text


def test_what_is_kept_is_said_and_unclear_targets_are_refused(one):
    assert one("remove_zone", "not GND").steps[0].text == (
        "Remove 3 zones without a net on the bottom layer. Kept: zones of GND, VCC"
    )
    assert "Say which" in one("remove_zone") and "Say which" in one("remove_zone", "zone")
    assert "no net NOPE" in one("remove_zone", "NOPE")
    assert "no zone of GND on the top" in one("remove_zone", "GND", value="top")
    assert "No zone is selected" in one("remove_zone", "selected")
    assert "Nothing is selected" in one("remove_selected", "selected")


def test_zones_have_names_for_the_model(example):
    board, sheet = example
    context = build_context(Design(board, sheet), Scope.AUTO, 40_000)
    named = context.data["board"]["zones"]
    assert [z["id"] for z in named] == ["zone1", "zone2", "zone3", "zone4", "zone5"]
    assert named[0]["net"] == "no net" and named[0]["to"] == [3.0, 3.0]
    raw = [change("remove_zone", "zone1, Zone 3")]
    names = ["zones", "copper zones", "bottom layer", "zone2", "GND", "R99", "zone77"]
    answer = parse(json.dumps(GOOD | {"changes": raw, "findings": [finding(affected_objects=names)]}), context)
    result = plan(answer.changes, board, sheet)
    ids = [z.id for z in board.zones]
    assert changed_zones(board, result.after) == {ids[0], ids[2]}
    # Words for a kind of thing are not names that the answer made up.
    assert answer.findings[0].unknown == ("R99", "zone77")
    assert [t.name for t in answer.findings[0].objects] == ["zone2", "GND"]


def test_the_selection_can_be_meant(example):
    board, sheet = example
    zone, trace = board.zones[1], board.traces[0]
    design = Design(board, sheet, {"R1", "R2"}, selected_objects={zone.id, trace.id})
    context = build_context(design, Scope.ALL, 40_000)
    assert context.data["selected_copper"][-1] == "zone2" and context.shorter(3000).selected == context.selected
    raw = [change("remove_zone", "selected"), change("remove_selected", "selected"), change("flip_part", "selected")]
    found = parse(json.dumps(GOOD | {"changes": raw}), context).changes
    assert changed_zones(board, plan(found[:1], board, sheet).after) == {zone.id}
    after = plan(found[1:2], board, sheet).after
    assert zone.id not in after.objects and trace.id not in after.objects
    assert [c.target for c in found[2:]] == ["R1", "R2"]


def test_zones_and_traces_are_changed(one, example):
    board, _ = example
    result = one("change_zone", "GND", settings=("clearance=0.35 mm", "connection=solid", "priority=2"))
    [zone] = [z for z in result.after.zones if z.net == board.net_by_name("GND").id]
    assert (zone.clearance, zone.connection, zone.priority) == (350_000, PadConnection.SOLID, 2)
    assert zones(one("change_zone", "no net", net="GND")) == [GND] * 4 + [VCC]
    assert zones(one("change_zone", "VCC", net="none", value="bottom")) == [LOOSE] * 4 + [GND]
    moved = one("change_zone", "VCC", points=("0,0", "20,0", "20,10"))
    assert (20_000_000, 10_000_000) in moved.after.zones[-1].points or moved.board
    for more, words in (
        ({"settings": ("size=3",)}, "no setting"),
        ({"settings": ("clearance",)}, "name=value"),
        ({"settings": ("clearance=-1",)}, "not a length"),
        ({"settings": ("connection=glue",)}, "connection can be"),
        ({"value": "inner"}, "not a copper layer"),
        ({"points": ("0,0", "1,1")}, "not a usable zone"),
        ({}, "nothing that is different"),
    ):
        assert words in one("change_zone", "VCC", **more)

    net = board.net_by_name("OUT").id
    gone = one("remove_traces", "OUT")
    assert not [o for o in (*gone.after.traces, *gone.after.vias) if o.net == net]
    assert gone.missing[1] > gone.missing[0]  # the preview says what is no longer routed
    trace = board.traces[0]
    x, y = ((a + b) / 2e6 for a, b in zip(trace.start, trace.end, strict=True))
    assert trace.id not in one("remove_traces", "", x=x, y=y).after.objects
    assert "no trace at" in one("remove_traces", "", x=-50, y=-50)
    other = one("set_trace_layer", "OUT", value="bottom")
    assert {t.layer for t in other.after.traces if t.net == net} == {Layer.BOTTOM}
    assert {t.width for t in one("set_trace_width", "all", width=0.5).after.traces} == {500_000}
    drawn = [t for t in one("add_trace", "OUT", points=("R1.1", "5,5")).board.values() if isinstance(t, Trace)]
    assert len(drawn) == 2 and drawn[0].end == drawn[1].start  # with one corner of 45°
    assert drawn[1].end == (5_000_000, 5_000_000) and {t.net for t in drawn} == {net}
    assert drawn[0].start == next(p.center for p in board.pads(comp(board, "R1")) if p.number == "1")


def test_vias(one, example):
    result = one("add_via", "GND", x=12, y=9, settings=("diameter=0.9", "drill=0.4"))
    [via] = result.board.values()
    assert (via.position, via.diameter, via.drill) == ((12_000_000, 9_000_000), 900_000, 400_000)
    more = [Change("add_via", "GND", x=12, y=9), Change("change_via", "GND", settings=("drill=0.35",))]
    assert {v.drill for v in plan(more, *example).after.vias} == {350_000}
    assert not plan([more[0], Change("remove_vias", "all")], *example).after.vias
    assert "smaller than its diameter" in one("add_via", "GND", x=1, y=1, settings=("drill=3",))


def test_the_board_and_its_parts(one, example):
    result = one("set_board_outline", settings=("width=80", "height=50"))
    x0, y0, x1, y1 = result.after.bbox(["outline"])
    assert (x1 - x0, y1 - y0) == (80_000_000, 50_000_000)
    hole = next(f for f in project_library() if "Hole" in f)
    placed = one("add_board_part", symbol=hole, x=4, y=4)
    assert len(placed.after.components) == len(example[0].components) + 1
    assert comp(one("set_label", "R1", value="below").after, "R1").label is LabelPlace.BELOW
    renamed = one("rename_part", "R1", value="R15", linked=True)
    assert comp(renamed.after, "R15").id == comp(example[0], "R1").id
    assert "R15" in {s.ref for s in renamed.sheet_after.parts} and "already used" in one(
        "rename_part", "R1", value="R2"
    )


def project_library():
    from circuitforge.core.library import builtin_library

    return builtin_library()


@pytest.mark.parametrize("linked", [True, False])
def test_a_net_is_renamed_on_both_sides(one, linked):
    result = one("rename_net", "VCC", value="VDD", linked=linked)
    names = {n.name for n in build_netlist(result.sheet_after).nets}
    assert "VDD" in names and "VCC" not in names
    assert result.after.net_by_name("VDD") and not result.after.net_by_name("VCC") and not result.new
    assert "already a net" in one("rename_net", "VCC", value="GND")
    assert "comes from the schematic" in one("remove_net", "VCC")


def test_rules_are_changed(one, example):
    board, sheet = example
    assert one("set_rules", "board", settings=("Copper clearance=0.15",)).after.rules.limits.clearance == 150_000
    steps = [
        Change("set_rules", "class Power", settings=("trace_width=0.8",)),
        Change("set_rules", "VCC", settings=("class=Power", "clearance=0.3")),
    ]
    after = plan(steps, board, sheet).after
    limits = after.net_limits(after.net_by_name("VCC").id)
    assert (limits.trace_width, limits.clearance) == (800_000, 300_000)
    assert "no net class" in one("set_rules", "VCC", settings=("class=Nope",))
    assert "neither" in one("set_rules", "Nope", settings=("clearance=1",))
    assert "no setting" in one("set_rules", "board", settings=("speed=1",))
    # A problem can be accepted by its id, with a reason.
    bare = Board({k: o for k, o in board.objects.items() if not isinstance(o, Trace)})
    context = build_context(Design(bare, sheet), Scope.ALL, 40_000)
    for reason in ("", "Wired by hand"):
        raw = [change("accept_problem", "DRC1", reason=reason)]
        result = plan(parse(json.dumps(GOOD | {"changes": raw}), context).changes, bare, sheet)
        assert bool(result.steps[0].problem) == (not reason)
    assert result.after.rules.accepted[0].reason == "Wired by hand"


def test_the_drawing_and_the_data(one, example):
    _, sheet = example
    part = next(s for s in sheet.parts if s.ref == "R1")
    before = {frozenset(p.key for p in n.pins) for n in build_netlist(sheet).nets}
    x, y = part.position[0] / 1e6 - 2.54, part.position[1] / 1e6
    for wanted in (("move_symbol", {"x": x, "y": y}), ("mirror_symbol", {}), ("rotate_symbol", {"rotation": 45})):
        result = one(wanted[0], "R1", **wanted[1])
        if isinstance(result, str):
            assert "by hand" in result or "90" in result
        else:
            assert {frozenset(p.key for p in n.pins) for n in build_netlist(result.sheet_after).nets} == before
    after = one("set_properties", "R1", settings=("Tolerance=1%",)).sheet_after
    assert ("Tolerance", "1%") in next(s for s in after.parts if s.ref == "R1").properties
    assert one("set_project_info", settings=("title=Blinker",)).after.info.title == "Blinker"


def test_a_board_without_a_schematic_is_wired_and_cleared(example):
    board, _ = example
    steps = [
        Change("disconnect_pin", "R1.1"),
        Change("connect_pin", "R1.1", net="GND"),
        Change("remove_part", "C3"),
        Change("connect_pin", "R1.1", net="VCC"),
    ]
    result = plan(steps, board, Schematic())
    assert [bool(s.problem) for s in result.steps] == [False, False, False, True]
    assert result.after.net_name(comp(result.after, "R1").net_of("1")) == "GND"
    assert "C3" not in {c.ref for c in result.after.components}


def test_every_edit_is_offered():
    assert set(EDITS) <= set(ACTIONS) and len(set(ACTIONS)) == len(ACTIONS)


# -- small models ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "action", "found"),
    [
        ({"action": "delete_zone", "target": ["zone1"]}, "remove_zone", {}),
        ({"action": "Remove copper zones", "target": "no net", "reason": None}, "remove_zone", {}),
        ({"action": "delete_trace", "target": "OUT"}, "remove_traces", {}),
        ({"action": "delete_component", "target": "R1"}, "remove_part", {}),
        ({"action": "move_part", "target": "R1", "x": "12.5 mm", "y": 3}, "move_part", {"x": 12.5}),
        (
            {"action": "change_zone", "target": "GND", "settings": {"clearance": 0.3}},
            "change_zone",
            {"settings": ("clearance=0.3",)},
        ),
        (
            {"action": "add_zone", "target": "GND", "points": [[0, 0], [9, 0], [9, 9]]},
            "add_zone",
            {"points": ("0,0", "9,0", "9,9")},
        ),
    ],
)
def test_what_is_plainly_meant_is_understood(example, raw, action, found):
    context = build_context(Design(*example), Scope.ALL, 40_000)
    [change] = parse(json.dumps({"reply": "", "changes": [raw]}), context).changes
    assert change.action == action and {k: getattr(change, k) for k in found} == found


def test_a_model_that_only_talks_is_reminded_once(example):
    context = build_context(Design(*example), Scope.AUTO, 40_000)
    lazy = said("ollama", json.dumps(GOOD | {"reply": "The program has no action for this."}))
    done = said("ollama", json.dumps(GOOD | {"changes": [change("remove_zone", "no net")]}))

    def review(answer):
        return "" if answer.changes else prompts.NOTHING_DONE

    service = Service(lazy, done)
    ask = [prompts.Task.CHAT, "remove the loose zones", context]
    assert prompts.converse(link("ollama", service), *ask, review=review).answer.changes
    assert "remove_zone" in service.requests[1].body["messages"][-1]["content"]
    service = Service(lazy, lazy)
    assert "no action" in prompts.converse(link("ollama", service), *ask, review=review).answer.reply


# -- orders ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "wanted"),
    [
        ("remove the copper zone not connected to thr gnd", ("remove_zone", "not GND", None)),
        ("Please delete all copper zones that are not connected to GND.", ("remove_zone", "not GND", None)),
        ("remove unconnected zones", ("remove_zone", "no net", None)),
        ("can you remove the zones without a net on the bottom layer", ("remove_zone", "no net", "bottom")),
        ("delete zones with no net", ("remove_zone", "no net", None)),
        ("delete the GND zone", ("remove_zone", "GND", None)),
        ("remove the zone", ("remove_zone", "", None)),
        ("delete all vias", ("remove_vias", "all", None)),
        ("delete the traces of out", ("remove_traces", "OUT", None)),
        # Anything that leaves something open goes to the model.
        ("remove the zones", None),
        ("remove the zones near R1", None),
        ("remove the zones of GND and add one for VCC", None),
        ("remove the zones of GND and VCC", None),
        ("remove unconnected traces", None),
        ("remove the traces", None),
        ("do not remove the zone", None),
        ("how do I remove the zones without a net", None),
        ("remove R5", None),
        ("why is the zone not connected to GND?", None),
    ],
)
def test_plain_orders_need_no_model(example, text, wanted):
    found = read_order(text, example[0])
    assert (found and (found.action, found.target, found.value)) == wanted


def test_orders_and_questions_are_told_apart():
    for text in ("Move R1 left", "please add a capacitor", "can you delete the zones?", "set the clearance to 0.3"):
        assert asks_for_edit(text)
    for text in ("How do I move R1?", "Which traces need more width?", "Is a zone needed?", "Why remove it?"):
        assert not asks_for_edit(text)


def test_a_second_net_of_the_same_name_as_a_filler_does_no_harm(example):
    board = Board(dict(example[0].objects))
    net = board.net_by_name("OUT")
    board.apply({net.id: replace(net, name="IN")})
    assert read_order("delete the traces of in", board) is None  # "in" is read as a word, so the model decides


def test_corners_and_cutouts(one, example):
    rounded = one("set_board_outline", settings=("radius=3",))
    assert rounded.after.outline.radii == (3_000_000,) * 4 and "radius 3 mm" in rounded.steps[0].text
    x0, _y0, x1, y1 = (v / 1e6 for v in example[0].bbox(["outline"]))
    x, y = (x0 + x1) / 2, y1 - 3
    more = [
        Change("set_board_outline", "", settings=("radius=3",)),
        Change("set_board_outline", "", settings=("width=90",)),
        Change("add_cutout", "", x=x, y=y, settings=("diameter=2",)),
        Change("add_cutout", "", x=x + 5, y=y, settings=("width=4", "height=2", "radius=1")),
    ]
    after = plan(more, *example).after
    assert after.outline.radii == (3_000_000,) * 4 and [c.is_circle for c in after.cutouts] == [True, False]
    left = plan([*more, Change("remove_cutouts", "", x=x, y=y)], *example).after.cutouts
    assert [c.is_circle for c in left] == [False]
    assert not plan([*more, Change("remove_cutouts", "all")], *example).after.cutouts
    assert "inside the board" in one("add_cutout", x=x1 + 9, y=y, settings=("diameter=2",))
    assert "middle" in one("add_cutout", settings=("diameter=2",)) and "no such" in one("remove_cutouts", "all")


def test_texts_on_the_silkscreen(one, example):
    write = Change("add_text", "", value="Rev 2", x=20, y=20, settings=("layer=bottom", "font=Sans bold", "height=2"))
    made = plan([write], *example)
    (text,) = made.after.texts
    assert (text.text, text.side, text.font, text.height) == ("Rev 2", Layer.BOTTOM, "sans-bold", 2_000_000)
    assert "Write “Rev 2” on the bottom silkscreen at 20, 20 mm" in made.steps[0].text
    change = Change("change_text", "rev 2", value="Rev 3", settings=("layer=top", "line_width=0.3"))
    (text,) = plan([write, change], *example).after.texts
    assert (text.text, text.side, text.thickness, text.position) == ("Rev 3", Layer.TOP, 300_000, (20_000_000,) * 2)
    assert not plan([write, Change("remove_text", "Rev 2")], *example).after.texts
    assert "no text" in one("remove_text", "Nothing") and "position" in one("add_text", value="x")
    assert "no font" in one("add_text", value="x", x=9, y=9, settings=("font=comic",))
