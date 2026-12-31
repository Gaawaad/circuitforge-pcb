"""Tasks in several steps, with simulated answers of a model and the real tools of the program."""

from __future__ import annotations

import json
import re

import pytest
from test_ai import KEY, Service, change, design, example, reply, said  # noqa: F401

from circuitforge.ai import agent as agents
from circuitforge.ai import providers
from circuitforge.ai.agent import MOST_STEPS, Agent, End, Tool, calculate, for_preview, parse_turn, sim_settings
from circuitforge.ai.answers import BadAnswer
from circuitforge.ai.commands import read_note, wants_steps
from circuitforge.ai.context import Scope
from circuitforge.ai.limits import Records
from circuitforge.ai.prompts import Exchange, Task, messages
from circuitforge.ai.proposals import plan
from circuitforge.ai.providers import Connection, Trouble
from circuitforge.ai.router import Candidate, Router
from circuitforge.core.calculators import CALCULATORS, InputError
from circuitforge.core.simulation import Analysis
from circuitforge.sim.engine import find_engine

needs_engine = pytest.mark.skipif(find_engine() is None, reason="ngspice is not installed")


@pytest.fixture(autouse=True)
def _forget_formats():
    providers._formats.clear()


def turn(tool, say="Next.", **more):
    return {"say": say, "tool": str(tool), "plan": ["Try", "Check"], "done": 1, **more}


def work(design, *answers, goal="Do it", limit=40_000, **more):  # noqa: F811
    """Runs a task with these answers. Returns the agent, how it ended, and the service."""
    texts = [a if not isinstance(a, dict) else said("groq", json.dumps(a)) for a in answers]
    service = Service(*texts)
    agent = Agent(goal, design, engine=find_engine(), **more)
    ended = go_on(agent, service, limit)
    return agent, ended, service


def go_on(agent, service, limit=40_000):
    candidate = Candidate(Connection("groq", "m", key=KEY), data_limit=limit)
    return agent.run(Router([candidate], Records(), service), limit)


def told(service, number=-1):
    return service.requests[number].body["messages"][-1]["content"]


def value(sheet, ref):
    return next(p.value for p in sheet.parts if p.ref == ref)


@needs_engine
def test_a_task_with_simulation_change_and_check(design):  # noqa: F811
    before = dict(design.board.objects), dict(design.schematic.objects)
    _, ended, service = work(
        design,
        turn("simulate", target="tran", settings=["duration=10", "show=OUT"]),
        turn("change", changes=[change("set_value", "C1", value="4.7u")]),
        turn("simulate", target="tran", settings=["duration=10", "show=OUT"]),
        turn("finish", "It blinks faster now.", done=2),
    )
    assert ended.how is End.DONE and ended.say == "It blinks faster now."
    slow, changed, fast = (e.result for e in ended.progress.entries)
    rates = [float(re.search(r"OUT: .*frequency ([\d.]+) Hz", text)[1]) for text in (slow, fast)]
    assert rates[1] == pytest.approx(rates[0] * 10 / 4.7, rel=0.05)  # the real ngspice, not the model
    assert "Done: Change the value of C1 from 10uF 25V to 4.7u" in changed and "no new problems" in changed
    # Each step carries the results before it, and the design as it then is.
    assert slow in told(service, 1) and '"value":"4.7u"' in told(service, 2).replace('": "', '":"')
    assert (design.board.objects, design.schematic.objects) == before
    changes, cache = for_preview(ended.progress.kept)
    result = plan(changes, design.board, design.schematic, cache=cache)
    assert value(result.sheet_after, "C1") == "4.7u" and not any(s.problem for s in result.steps)


def test_the_preview_gets_the_changes_as_they_were_tried(design):  # noqa: F811
    """New parts and traces have random ids, so the changes after them only fit when nothing is made anew."""
    added = change("add_part", "U1", symbol="Capacitor", value="100n", connections=["1=VCC", "2=GND"])
    agent, ended, service = work(
        design,
        turn("change", changes=[added, change("set_value", "R99", value="1k")]),
        turn("change", changes=[change("set_value", "C4", value="220n")]),
        turn("change", changes=[change("set_trace_width", "VCC", width=0.9)]),
        turn("finish", "Done."),
        linked=True,
    )
    first = ended.progress.entries[0]
    assert not first.good and "There is no part R99" in first.result and "There is no part R99" in told(service, 1)
    kept = ended.progress.kept
    changes, cache = for_preview(kept)
    result = plan(changes, design.board, design.schematic, linked=True, cache=cache)
    assert not any(s.problem for s in result.steps)
    assert result.after.objects == agent.design.board.objects
    assert result.sheet_after.objects == agent.design.schematic.objects
    # Without the new capacitor, its value cannot be changed, but the traces can.
    left = plan(changes, design.board, design.schematic, linked=True, cache=cache, chosen=set(range(1, len(changes))))
    by_action = {s.change.action: s.problem for s in left.steps}
    assert by_action["set_value"] and "C4" not in {c.ref for c in left.after.components}


def test_changes_are_taken_back(design):  # noqa: F811
    agent, ended, service = work(
        design,
        turn("undo"),
        turn("change", changes=[change("set_value", "R3", value="1k")]),
        turn("undo"),
        turn("finish", "Nothing is better."),
    )
    assert "no change to take back" in told(service, 1) and "Taken back: Change the value of R3" in told(service, 3)
    assert not ended.progress.kept and agent.design.schematic is design.schematic


def test_new_errors_are_named_before_the_task_ends(design):  # noqa: F811
    r1 = next(c for c in design.board.components if c.ref == "R1").position
    onto = change("move_part", "C1", x=r1[0] / 1e6, y=r1[1] / 1e6)
    _, ended, service = work(
        design, turn("change", changes=[onto]), turn("finish", "Done."), turn("undo"), turn("finish", "Not possible.")
    )
    assert "your changes cause these errors" in told(service, 2) and "New error" in told(service, 2)
    assert ended.how is End.DONE and not ended.progress.kept
    # When the model insists, the user sees the errors in the preview.
    _, ended, _ = work(design, turn("finish", "Done.", changes=[onto]), turn("finish", "I leave it."))
    assert ended.say == "I leave it." and len(ended.progress.kept) == 1


def test_a_question_is_answered_and_the_task_goes_on(design):  # noqa: F811
    agent, ended, _ = work(design, turn("ask", "How much current?"))
    assert ended.how is End.QUESTION and ended.say == "How much current?"
    agent.answer("2 A")
    service = Service(said("groq", json.dumps(turn("finish", "Fine."))))
    assert go_on(agent, service).how is End.DONE
    assert "You asked the user: How much current?" in told(service) and "The user answered: 2 A" in told(service)


def test_a_task_always_ends(design):  # noqa: F811
    same = turn("calculate", target="led")
    _, ended, service = work(design, same, same, same)
    assert ended.how is End.LIMIT and "exactly this before" in told(service)
    steps = [turn("calculate", target="led", settings=[f"supply={n + 5}"]) for n in range(MOST_STEPS)]
    _, ended, service = work(design, *steps)
    assert ended.how is End.LIMIT and len(service.requests) == MOST_STEPS
    assert "finish now" in told(service) and "finish now" not in told(service, -2)


def test_trouble_keeps_what_was_done(design):  # noqa: F811
    changed = turn("change", changes=[change("set_value", "R3", value="1k")])
    agent, ended, _ = work(design, changed, reply(429, None, retry_after="600"))
    assert ended.how is End.TROUBLE and ended.error.trouble is Trouble.RATE and len(ended.progress.kept) == 1
    assert go_on(agent, Service(said("groq", json.dumps(turn("finish", "Done."))))).progress.kept
    bad = said("groq", "I would change R3.")
    _, ended, service = work(design, bad, bad)
    assert ended.error.trouble is Trouble.ANSWER and "agreed form" in told(service)


def test_only_what_the_user_shares_is_told(design):  # noqa: F811
    design.selected_parts = {"D1"}
    try:
        _, _, service = work(
            design,
            turn("look", target="U1"),
            turn("simulate", target="tran", settings=["duration=1", "show=OUT,TIMING"]),
            turn("finish", "Done."),
            scope=Scope.SELECTION,
        )
        assert "shares only what is in the data" in told(service, 1)
        if find_engine():
            assert "TIMING" not in told(service, 2).split("Design data")[0].split("Voltages at the end")[1]
        _, _, service = work(design, turn("simulate", target="op"), turn("finish", "x"), scope=Scope.BOARD)
        assert "shares only the board" in told(service) or not find_engine()
    finally:
        design.selected_parts = set()
    _, _, service = work(design, turn("look", target="U1, NOPE"), turn("look", target="NOPE"), turn("finish", "x"))
    assert "a part of the design" in told(service, 1) and "no part or net NOPE" in told(service, 2)


def test_long_tasks_fit_small_services(design):  # noqa: F811
    steps = [turn("calculate", target="trace-width", settings=[f"current={n + 1}"]) for n in range(12)]
    _, _, service = work(design, *steps, turn("finish", "Done."), limit=6_000)
    sizes = [len(told(service, n)) for n in range(13)]
    assert max(sizes) < 12_000 and max(sizes[6:]) - min(sizes[6:]) < 3_000
    _, ended, service = work(design, reply(413, None), turn("finish", "Done."))
    assert ended.how is End.DONE and len(told(service)) < len(told(service, 0))


def test_answers_are_read_and_checked(design):  # noqa: F811
    context = Agent("x", design).context(40_000)
    loose = {"tool": " Calculate ", "say": None, "target": ["led"], "settings": {"supply": 5}}
    found = parse_turn(f"```json\n{json.dumps(loose)}\n```", context)
    assert (found.tool, found.target, found.settings) == (Tool.CALCULATE, "led", ("supply=5",))
    for text, words in (
        ("no JSON", "not a JSON"),
        (json.dumps(turn("run_program")), "one of change"),
        (json.dumps(turn("finish", "")), "say is empty"),
        (json.dumps(turn("change", changes=[change("run_program")])), "one of fix_problem"),
    ):
        with pytest.raises(BadAnswer, match=words):
            parse_turn(text, context)


def test_every_tool_and_calculator_is_described():
    system = agents._SYSTEM
    assert all(f"- {tool}: " in system for tool in Tool)
    for c in CALCULATORS:
        assert f"{c.key}: " in system and all(f.key in system for f in c.fields)
        text, good = calculate(c.key, [])
        assert good and "Assumed: " in text


@pytest.mark.parametrize(
    ("name", "settings", "words"),
    [
        (
            "trace-width",
            ["current=2", "rise = 10 K", "layer=inner"],
            "Trace width for current 2 A, temperature rise 10 K",
        ),
        ("Trace width", ["thickness=70", "length=20 mm"], "copper thickness 70 µm (2 oz), length 20 mm"),
        ("vias", ["plating=25 um", "current=500mA"], "Vias needed"),
        ("led", ["volts=5"], "led has no value volts"),
        ("led", ["supply=lots"], "type a number"),
        ("led", ["supply=1"], "more than the supply"),
        ("led", ["5"], "form name=value"),
        ("rc-filter", ["kind=band"], "Low-pass, High-pass"),
        ("magic", [], "Possible are trace-width"),
    ],
)
def test_calculators(name, settings, words):
    assert words in calculate(name, settings)[0]


def test_settings_of_a_simulation(design):  # noqa: F811
    sheet = design.schematic
    found, probes = sim_settings("ac", ["source=VCC", "start=10", "stop=100k", "show=V(OUT), I(R1), U1.3"], sheet)
    assert found.analysis is Analysis.AC and (found.ac_start, found.ac_stop) == (10, 100_000)
    assert found.source == "net:VCC" and [p.kind for p in probes] == ["v", "i", "v"]
    found, _ = sim_settings("Over time", ["duration=20m", "supply vcc=9V"], sheet)
    assert found.duration == 0.02 and ("VCC", 9.0) in found.supplies
    for target, settings, words in (
        ("magic", [], "no simulation magic"),
        ("op", ["duration=1"], "has no setting duration"),
        ("op", ["show=NOPE"], "no net or part NOPE"),
        ("dc", ["source=NOPE"], "no source NOPE"),
        ("op", ["supply NOPE=5"], "no net NOPE"),
        ("op", ["show=R1.7"], "R1 has no pin 7"),
    ):
        with pytest.raises(InputError, match=words):
            sim_settings(target, settings, sheet)


def test_preferences_go_along(design):  # noqa: F811
    _, _, service = work(
        design, turn("finish", "x"), notes=["Use 0805 resistors"], history=[Exchange("Before?", "Yes.")]
    )
    assert "- Use 0805 resistors" in told(service) and "Before?" in told(service)
    context = Agent("x", design).context(40_000)
    assert "- Use 0805 resistors" in messages(Task.CHAT, "Hi", context, (), ["Use 0805 resistors"])[-1].text


@pytest.mark.parametrize(
    ("text", "note"),
    [
        ("Remember: use 0805 resistors", "Use 0805 resistors"),
        ("please remember that I solder by hand", "I solder by hand"),
        ("Remember to keep C1 near U1", "Keep C1 near U1"),
        ("from now on use 0.3 mm traces", "From now on use 0.3 mm traces"),
        ("Always use 1% resistors", "Always use 1% resistors"),
        ("Never mind", ""),
        ("Never mind the zones", ""),
        ("Remember the last board?", ""),
        ("remember when we made this", ""),
        ("Why is it always hot", ""),
    ],
)
def test_rules_in_plain_words(text, note):
    assert read_note(text) == note


@pytest.mark.parametrize(
    ("text", "steps"),
    [
        ("Make the LED blink at 2 Hz and check it with a simulation", True),
        ("please size the resistor so that the LED gets 10 mA", True),
        ("Design a low-pass filter for 1 kHz and simulate it", True),
        ("Remove the zones of VCC", False),
        ("Set R1 to 10k", False),
        ("Why does the simulation fail?", False),
        ("Check the board", False),
    ],
)
def test_tasks_are_told_from_orders(text, steps):
    assert wants_steps(text) is steps
