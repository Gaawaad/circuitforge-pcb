"""Works through a task in several steps, with the tools of the program.

The model says which tool to use next, the program uses it and tells what came
out, and so on until the task is done. Everything happens on a copy of the
design. What the changes amount to is shown to the user at the end, like any
other proposal, and nothing is applied before the user agrees.
"""

from __future__ import annotations

import re
import threading
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum
from pathlib import Path
from typing import Any

from ..core.calculators import CALCULATORS, InputError
from ..core.checks import Severity
from ..core.effects import Checked, check_board, compare_boards, compare_sheets
from ..core.model import Board
from ..core.netlist import build_netlist
from ..core.part_search import recommend
from ..core.quantity import parse_quantity
from ..core.schematic import Schematic
from ..core.simulation import Analysis, Probe, SimSettings
from ..sim.engine import MISSING, SimulationError
from ..sim.report import report
from ..sim.simulate import simulate
from .answers import (
    SCHEMA,
    BadAnswer,
    Change,
    _complete,
    _json,
    _object,
    problems,
    read_changes,
    short_rules,
    tidy_changes,
)
from .context import Context, Design, Scope, build_context
from .edits import Edit
from .prompts import ACTION_LIST, REMEMBER, RULES, Exchange, preferences
from .proposals import Cache, Plan, Step, plan
from .providers import AIError, Message, Provider, Trouble, Usage
from .router import Candidate, Router

MOST_STEPS = 15
LONGEST_LOOK = 5000  # characters of a result
LONGEST_OLD = 400  # and of an older one
RECENT = 3  # results that are repeated in full
REMEMBERED = 3  # earlier questions that are sent along
SIMULATION_LIMIT = 60.0  # seconds


class Tool(StrEnum):
    CHANGE = "change"
    UNDO = "undo"
    CALCULATE = "calculate"
    SIMULATE = "simulate"
    LOOK = "look"
    ASK = "ask"
    FINISH = "finish"


TURN = _object(
    {
        "say": {"type": "string"},
        "plan": {"type": "array", "items": {"type": "string"}},
        "done": {"type": ["number", "null"]},
        "tool": {"type": "string", "enum": [str(t) for t in Tool]},
        "target": {"type": ["string", "null"]},
        "settings": {"type": ["array", "null"], "items": {"type": "string"}},
        "changes": SCHEMA["properties"]["changes"],
        "remember": {"type": "array", "items": {"type": "string"}},
    }
)


def _calculators() -> str:
    """For example "trace-width(current [A] = 1, layer = Outer or Inner)"."""
    rows = []
    for c in CALCULATORS:
        fields = []
        for f in c.fields:
            if f.choices:
                fields.append(f"{f.key} = {' or '.join(name for name, _ in f.choices)}")
            else:
                fields.append(f"{f.key}{f' [{f.unit}]' if f.unit else ''} = {f.default}")
        rows.append(f"    {c.key}: {c.about} {', '.join(fields)}")
    return "\n".join(rows)


_SYSTEM = f"""You carry out a task for an engineer in a design program for circuits and printed circuit boards. You \
work in steps: in each step you use one tool of the program, then you get its result and the design as it is after it.

You work on a copy. At the end the user sees all changes with their effect and decides about them, so never say that \
the design of the user was changed.

{RULES}
- Numbers about the behaviour of the circuit must come from a tool or from the design data. Calculate or simulate \
instead of estimating, and check the result of a change the same way when the task is about behaviour.
- After each change, look at its result. When it caused a new problem, solve it or undo it before you go on.
- Do what the task asks and nothing else. Use few steps, and put changes that belong together into one step.
- When a decision or a value is missing that only the user knows, and it matters, ask. Otherwise make the usual \
choice and say so at the end.

Answer with one JSON object of this form and nothing else:
{{"say":"","plan":[],"done":0,"tool":"","target":null,"settings":null,"changes":[],"remember":[]}}
- say: one short sentence about what you do in this step and why. With ask it is the question, with finish the result \
for the user in a few sentences: what you did, the numbers that show it, and what is left to decide.
- plan: the whole task as two to six short steps, the same in every answer unless the plan has to change. done: how \
many of them are finished.
- tool: one of these:
  - change: makes the edits in changes on the copy.
  - undo: takes back your latest change.
  - calculate: target is a calculator, settings its values, such as ["current=2","rise=10"]. Values that you leave out \
have the value given here:
{_calculators()}
  - simulate: calculates the circuit with ngspice. target is op (steady state), tran (over time), dc (sweep) or ac \
(frequency response). settings: show=OUT,I(R1) for the nets and part currents to report; tran: duration=10m; \
dc and ac: source=V1 or a supply net, start, stop, dc also step; "supply VCC=5" for a supply whose voltage the design \
does not say. An oscillator needs tran with a duration of several periods.
  - look: shows details of a part of the design that is missing in the data. target lists parts or nets. \
With the name or purpose of a part that is not in the design it searches all parts for add_part and shows their pins.
  - ask: ends the work until the user has answered.
  - finish: ends the task. It may bring last changes.
- changes: only for change and finish, each {{"action":"","target":"","reason":""}} with the fields that it needs. The \
names of zones and problems are those in the latest data. Actions:
{ACTION_LIST}{REMEMBER}"""


@dataclass(frozen=True, slots=True)
class Turn:
    """What the model wants to do next."""

    tool: Tool
    say: str = ""
    plan: tuple[str, ...] = ()
    done: int = 0
    target: str = ""
    settings: tuple[str, ...] = ()
    changes: tuple[Change, ...] = ()
    remember: tuple[str, ...] = ()

    @property
    def work(self) -> tuple:
        """The same for two turns that do the same."""
        return self.tool, self.target.casefold(), self.settings, self.changes


def parse_turn(text: str, context: Context) -> Turn:
    """Read an answer and check it. Raises :class:`BadAnswer` when it does not have the agreed form."""
    raw = _json(text)
    if raw is None:
        raise BadAnswer("it is not a JSON object")
    _forgive(raw)
    _complete(raw, TURN)
    tidy_changes(raw)
    if found := problems(raw, TURN):
        raise BadAnswer("; ".join(found[:5]))
    tool, say = Tool(raw["tool"]), " ".join(raw["say"].split())
    if tool in (Tool.ASK, Tool.FINISH) and not say:
        raise BadAnswer("answer.say is empty")
    steps = tuple(" ".join(p.split())[:120] for p in raw["plan"] if p.strip())[:8]
    return Turn(
        tool,
        raw["say"].strip() if tool in (Tool.ASK, Tool.FINISH) else say[:300],
        steps,
        min(len(steps), max(0, int(raw["done"] or 0))),
        (raw["target"] or "").strip(),
        tuple(s.strip() for s in raw["settings"] or () if s.strip()),
        tuple(read_changes(raw["changes"], context)) if tool in (Tool.CHANGE, Tool.FINISH) else (),
        short_rules(raw["remember"]),
    )


def _forgive(raw: dict[str, Any]) -> None:
    """Put right what is plainly meant, which mostly helps small models."""
    if isinstance(tool := raw.get("tool"), str):
        raw["tool"] = tool.strip().casefold()
    if raw.get("say") is None:
        raw["say"] = ""
    for key in ("plan", "changes", "remember"):
        if raw.get(key) is None:
            raw[key] = []
        elif isinstance(raw[key], (str, dict)):
            raw[key] = [raw[key]] if raw[key] else []
    if isinstance(raw.get("target"), list) and all(isinstance(t, str) for t in raw["target"]):
        raw["target"] = ", ".join(raw["target"])
    settings = raw.get("settings")
    if isinstance(settings, dict):
        raw["settings"] = [f"{k}={v}" for k, v in settings.items()]
    elif isinstance(settings, str):
        raw["settings"] = [settings]


@dataclass(frozen=True, slots=True)
class Kept:
    """A change that was made on the copy."""

    change: Change
    step: Step
    board: dict[str, Any]
    sheet: dict[str, Any]
    before: dict[str, object]  # the objects that it changes, as they were


@dataclass(frozen=True, slots=True)
class Entry:
    """One step for the user to read."""

    tool: Tool | None  # None for remarks of the program and answers of the user
    say: str
    result: str = ""  # what the tool said, one fact on a line
    good: bool = True


@dataclass(frozen=True, slots=True)
class Progress:
    """How far the work is. It never changes, so another thread may read it."""

    plan: tuple[str, ...] = ()
    done: int = 0
    entries: tuple[Entry, ...] = ()
    kept: tuple[Kept, ...] = ()
    #: Who answered last, and what it used.
    candidate: Candidate | None = None
    usage: Usage = field(default_factory=Usage)


class End(StrEnum):
    DONE = "done"
    QUESTION = "question"  # the user has to answer
    LIMIT = "limit"  # too many steps
    TROUBLE = "trouble"  # no service could go on


@dataclass(frozen=True, slots=True)
class Ended:
    how: End
    progress: Progress
    say: str = ""
    remember: tuple[str, ...] = ()
    error: AIError | None = None
    left_out: tuple[str, ...] = ()  # what the model did not see


@dataclass(slots=True)
class Agent:
    """One task. It can go on after it has ended, for example with an answer of the user."""

    goal: str
    design: Design
    scope: Scope = Scope.ALL
    follow: bool = True
    linked: bool = False
    engine: Path | None = None  # ngspice
    history: Sequence[Exchange] = ()
    notes: Sequence[str] = ()
    stop: threading.Event = field(default_factory=threading.Event)
    tell: Callable[[Progress], None] = lambda _progress: None
    progress: Progress = field(default_factory=Progress)
    failed: list[Step] = field(default_factory=list)  # changes that were not possible, to learn from them
    _start: tuple[Board, Schematic] = field(init=False)
    _undo: list[tuple[Board, Schematic, int]] = field(default_factory=list)
    _log: list[str] = field(default_factory=list)  # what happened, for the model
    _seen: dict[tuple, int] = field(default_factory=dict)  # what was done since the last change
    _first: Checked | None = None
    _context: Context | None = None
    _warned: bool = False

    def __post_init__(self) -> None:
        self._start = self.design.board, self.design.schematic

    # -- what is sent -----------------------------------------------------

    def context(self, limit: int) -> Context:
        if self._context is None:
            self._context = build_context(self.design, self.scope, limit, asked=self.goal)
        return self._context

    def messages(self, context: Context, number: int = 1) -> list[Message]:
        """Everything that is sent for a step. Each one stands for itself, so another service can go on with it."""
        rows = [f"The task:\n{self.goal.strip()}"]
        if self.history:
            said = "\n".join(f"- {e.question}\n  {e.answer}" for e in self.history[-REMEMBERED:])
            rows.insert(0, f"Said before:\n{said[-3000:]}")
        if kept := preferences(self.notes):
            rows.append(kept)
        if self.progress.plan:
            plan = "\n".join(f"{n}. {p}" for n, p in enumerate(self.progress.plan, 1))
            rows.append(f"Your plan, with {self.progress.done} finished:\n{plan}")
        if self._log:
            rows.append(f"What happened so far:\n{self._said()}")
        rows.append(f"Design data as it is now:\n{context.text}")
        last = " It is the last one, so finish now and say what is left." if number >= MOST_STEPS else ""
        rows.append(f"This is step {number} of at most {MOST_STEPS}.{last} What do you do next?")
        return [Message("system", _SYSTEM), Message("user", "\n\n".join(rows))]

    def _said(self) -> str:
        old = len(self._log) - RECENT
        rows = [t if n >= old or len(t) <= LONGEST_OLD else f"{t[:LONGEST_OLD]}…" for n, t in enumerate(self._log)]
        return "\n".join(rows)

    # -- working ----------------------------------------------------------

    def run(self, router: Router, limit: int) -> Ended:
        """Go on until the task ends. ``limit`` is how much design data the largest service takes."""
        for number in range(1, MOST_STEPS + 1):
            whole = self.context(limit)
            try:
                routed = router.run(lambda p, c, shrink, n=number, w=whole: self._ask(p, c, shrink, n, w))  # type: ignore[misc]
            except AIError as exc:
                if exc.trouble is Trouble.STOPPED:
                    raise
                return Ended(End.TROUBLE, self.progress, error=exc)
            answer: _Answer = routed.result
            turn, left_out = answer.turn, tuple(answer.context.left_out)
            self.progress = replace(
                self.progress,
                plan=turn.plan or self.progress.plan,
                done=turn.done if turn.plan else self.progress.done,
                candidate=routed.candidate,
                usage=answer.usage,
            )
            over = self._do(turn)
            self.tell(self.progress)
            if over:
                return Ended(over, self.progress, turn.say, turn.remember, left_out=left_out)
        return Ended(End.LIMIT, self.progress, left_out=left_out)

    def answer(self, text: str) -> None:
        """What the user says to a question."""
        self._note(None, text, for_model=f"- The user answered: {text}")

    def _ask(self, provider: Provider, c: Candidate, shrink: bool, number: int, whole: Context) -> _Answer:
        context = whole
        room = max(2000, c.data_limit - min(len(self._said()), c.data_limit // 3))
        if len(context.text) > room:
            context = context.shorter(room)
        while True:
            try:
                return _converse(provider, self.messages(context, number), context)
            except AIError as exc:
                if exc.trouble is not Trouble.TOO_LARGE or not shrink or len(context.text) <= 3000:
                    raise
                shorter = context.shorter(len(context.text) // 2)
                if len(shorter.text) >= len(context.text):
                    raise
                context = shorter

    def _do(self, turn: Turn) -> End | None:
        """Use a tool. Returns how the task ends, if it does."""
        if turn.tool is Tool.ASK:
            self._log.append(f"- You asked the user: {turn.say}")
            return End.QUESTION
        if turn.tool is Tool.FINISH:
            return self._finish(turn)
        if times := self._seen.get(turn.work, 0):
            self._seen[turn.work] = times + 1
            if times >= 2:
                return End.LIMIT
            self._note(None, "", for_model="- You did exactly this before, with the same result. Do something else.")
            return None
        self._seen[turn.work] = 1
        match turn.tool:
            case Tool.CHANGE:
                text, good = self._change(turn)
            case Tool.UNDO:
                text, good = self._take_back()
            case Tool.CALCULATE:
                text, good = calculate(turn.target, turn.settings)
            case Tool.SIMULATE:
                text, good = self._simulate(turn)
            case _:
                text, good = self._look(turn.target)
        self._note(turn.tool, turn.say, text, good, _command(turn))
        return None

    def _note(self, tool: Tool | None, say: str, result: str = "", good: bool = True, for_model: str = "") -> None:
        self._log.append(f"{for_model}\n{result[:LONGEST_LOOK]}".rstrip())
        if say or result:
            shown = "" if tool is Tool.LOOK and good else result
            entry = Entry(tool, say, shown, good)
            self.progress = replace(self.progress, entries=(*self.progress.entries, entry))

    # -- the tools --------------------------------------------------------

    def _change(self, turn: Turn) -> tuple[str, bool]:
        if not turn.changes:
            return "There were no changes in it.", False
        board, sheet, cache = self.design.board, self.design.schematic, Cache()
        result = plan(
            turn.changes,
            board,
            sheet,
            self.follow,
            linked=self.linked,
            cache=cache,
            wanted=lambda: not self.stop.is_set(),
        )
        self.failed += [s for s in result.steps if s.problem]
        kept = _kept(turn.changes, result, cache, board, sheet)
        rows = [f"Not possible: {s.text}. {s.problem}" if s.problem else f"Done: {s.text}" for s in result.steps]
        if kept:
            self._undo.append((board, sheet, len(self.progress.kept)))
            self._use(result.after, result.sheet_after, (*self.progress.kept, *kept))
        if result.routed:
            rows.append(f"New connections routed on the board: {result.routed}")
        if result.new:
            rows += [f"New {i.severity.value}: {i.text}" for i in result.new[:6]]
            if len(result.new) > 6:
                rows.append(f"and {len(result.new) - 6} more new problems")
        elif kept:
            rows.append("The rule checks find no new problems.")
        if result.solved:
            rows.append(f"Reported problems solved: {len(result.solved)}")
        if result.missing[0] != result.missing[1]:
            rows.append(f"Connections still to route: {result.missing[1]} instead of {result.missing[0]}")
        fine = not any(s.problem for s in result.steps) and not any(i.severity is Severity.ERROR for i in result.new)
        return "\n".join(rows), fine

    def _take_back(self) -> tuple[str, bool]:
        if not self._undo:
            return "There is no change to take back.", False
        board, sheet, count = self._undo.pop()
        gone = self.progress.kept[count:]
        self._use(board, sheet, self.progress.kept[:count])
        return "Taken back: " + "; ".join(k.step.text for k in gone), True

    def _use(self, board: Board, sheet: Schematic, kept: tuple[Kept, ...]) -> None:
        d = self.design
        self.design = Design(board, sheet, d.selected_parts, d.selected_nets, d.selected_objects)
        self.progress = replace(self.progress, kept=kept)
        self._context = None
        self._seen.clear()

    def _simulate(self, turn: Turn) -> tuple[str, bool]:
        if self.engine is None:
            return MISSING, False
        if self.scope is Scope.BOARD:
            return "The user shares only the board, so the circuit cannot be simulated.", False
        sheet = self.design.schematic
        try:
            settings, shown = sim_settings(turn.target, turn.settings, sheet)
            results = simulate(self.engine, sheet, settings, stop=self.stop, limit=SIMULATION_LIMIT)
        except (SimulationError, InputError, ValueError) as exc:
            return str(exc), False
        only = None
        if self.scope is Scope.SELECTION:  # the user did not share the rest
            data = self.context(0).data
            only = {*data["nets"], *(p["ref"] for p in data["parts"])}
        shown = [p for p in shown if results.has(p)]
        curves = [results.curve(p) for p in shown]
        if only is not None:
            curves = [c for c in curves if c.label.removeprefix("I(").rstrip(")").split(".")[0] in only]
        return report(results, curves, only), True

    def _look(self, target: str) -> tuple[str, bool]:
        if self.scope not in (Scope.ALL, Scope.AUTO):
            return "The user shares only what is in the data.", False
        names = [t for t in re.split(r"\s*[,;]\s*|\s+and\s+", target) if t]
        found = [f for n in names if (f := self.context(0).find(n))]
        refs, nets = ({f.name for f in found if f.kind == kind} for kind in ("part", "net"))
        if not refs and not nets:
            if target and (near := recommend(target, most=5)):
                rows = [f"{r.name} ({', '.join(f'{p.number}={p.name}' for p in r.symbol().pins[:48])})" for r in near]
                return "Not in the design. Parts for add_part: " + "; ".join(rows)[: LONGEST_LOOK - 100], True
            return f"There is no part or net {target or '(missing)'}", False
        d = self.design
        part = Design(d.board, d.schematic, refs, nets, set(), d.conn, d.drc, d.erc, d.netlist)
        data = build_context(part, Scope.SELECTION, LONGEST_LOOK - 200, adding=False)
        return data.text, True

    def _finish(self, turn: Turn) -> End | None:
        good = True
        if turn.changes:
            text, good = self._change(turn)
            self._note(Tool.CHANGE, "", text, good, _command(turn))
            if not good and not self._warned:
                self._warned = True
                return None
        if self.progress.kept and not self._warned and (errors := self._new_errors()):
            self._warned = True
            rows = "\n".join(f"New error: {e}" for e in errors)
            asked = "- You wanted to finish, but your changes cause these errors. Solve them, take the change back, or finish and say why they stay:"
            self._note(None, "Not finished yet, because the changes cause new errors", rows, False, asked)
            return None
        return End.DONE

    def _new_errors(self) -> list[str]:
        """Errors that the user did not have before."""
        board, sheet = self._start
        found = []
        if self.design.board is not board:
            self._first = self._first or check_board(board)
            found += compare_boards(self._first, check_board(self.design.board)).new
        if self.design.schematic is not sheet:
            found += compare_sheets(sheet, self.design.schematic, self.design.board).new
        return [i.text for i in found if i.severity is Severity.ERROR][:8]


# -- one answer ----------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Answer:
    turn: Turn
    usage: Usage
    context: Context


def _converse(provider: Provider, wanted: list[Message], context: Context) -> _Answer:
    """Ask for the next step. An answer in the wrong form is sent back once."""
    reply = provider.complete(wanted, TURN)
    try:
        return _Answer(parse_turn(reply.text, context), reply.usage, context)
    except BadAnswer as exc:
        complaint = (
            f"Your answer does not have the agreed form: {exc}. Send the corrected JSON object and nothing else."
        )
    again = provider.complete([*wanted, Message("assistant", reply.text), Message("user", complaint)], TURN)
    try:
        return _Answer(parse_turn(again.text, context), reply.usage.plus(again.usage), context)
    except BadAnswer as exc:
        text = f"The model did not answer in the form that the application can check ({exc}). Try again, or choose a more capable model."
        raise AIError(Trouble.ANSWER, text) from exc


def _command(turn: Turn) -> str:
    """What the model is reminded of."""
    said = " ".join(t for t in (turn.target, *turn.settings) if t)
    if turn.changes:
        said = "; ".join(f"{c.action} {c.target}".strip() for c in turn.changes)
    return f"- You used {turn.tool}{f': {said}' if said else ''}. Result:"


# -- keeping changes for the preview -------------------------------------------


def _kept(changes: Sequence[Change], result: Plan, cache: Cache, board: Board, sheet: Schematic) -> list[Kept]:
    """The changes of a plan that could be made, each with the objects as they were before it."""
    found: list[Kept] = []
    made: set[int] = set()
    on_board: dict[str, Any] = dict(board.objects)
    on_sheet: dict[str, Any] = dict(sheet.objects)

    def keep(change: Change, step: Step, new: dict[str, Any], drawn: dict[str, Any]) -> None:
        before = {k: on_board.get(k) for k in new} | {k: on_sheet.get(k) for k in drawn}
        found.append(Kept(change, step, dict(new), dict(drawn), before))
        for objects, values in ((on_board, new), (on_sheet, drawn)):
            objects.update({k: v for k, v in values.items() if v is not None})
            for key in [k for k, v in values.items() if v is None]:
                objects.pop(key, None)

    for number, step in enumerate(result.steps):
        edit = cache[number, frozenset(made)][0]
        if step.problem or edit is None:
            continue
        made.add(number)
        keep(changes[number], step, edit.board, edit.sheet)
    after = result.after.objects
    routed: dict[str, Any] = {k: v for k, v in after.items() if on_board.get(k) != v}
    routed |= {k: None for k in on_board if k not in after}
    if routed:  # what the program routed by itself after the changes
        change = Change("route_net", "all", "Joins what the changes above connect")
        text = f"Route {result.routed} new connection{'' if result.routed == 1 else 's'}"
        keep(change, Step(change, text), routed, {})
    return found


def for_preview(kept: Sequence[Kept]) -> tuple[list[Change], Cache]:
    """The kept changes in the form that the preview takes, with what was worked out already."""
    # A key that no plan asks for: so each edit is only used where the design still is as it was.
    never = frozenset((-1,))
    cache: Cache = {(n, never): (Edit(k.board, k.sheet, before=k.before), k.step) for n, k in enumerate(kept)}
    return [k.change for k in kept], cache


# -- calculators ---------------------------------------------------------------


def _pairs(settings: Sequence[str]) -> dict[str, str]:
    found = {}
    for text in settings:
        name, sep, value = text.partition("=" if "=" in text else ":")
        if not sep or not name.strip() or not value.strip():
            raise InputError(f"“{text}” does not have the form name=value")
        found[" ".join(name.split())] = value.strip()
    return found


def calculate(name: str, settings: Sequence[str]) -> tuple[str, bool]:
    """Use one of the calculators. Says which values it took, because they decide the result."""
    folded = re.sub(r"[\s_]+", "-", name.strip().casefold())
    found = next((c for c in CALCULATORS if folded in (c.key, re.sub(r"\s+", "-", c.title.casefold()))), None)
    if found is None:
        return (
            f"There is no calculator {name or '(missing)'}. Possible are {', '.join(c.key for c in CALCULATORS)}",
            False,
        )
    try:
        given = {k.casefold().replace(" ", "_"): v for k, v in _pairs(settings).items()}
        values: dict[str, float] = {}
        said: list[str] = []
        assumed: list[str] = []
        for f in found.fields:
            text = given.pop(f.key, None)
            if f.choices:
                label, values[f.key] = _choice(f.label, f.choices, text, int(f.default))
            else:
                label = text or f.default
                plain = re.sub(rf"\s*(?:{re.escape(f.unit)}|µm)$", "", label) if f.unit in _BARE else label
                values[f.key] = f.read(plain)
                if not label.endswith(f.unit):
                    label = f"{label} {f.unit}"
            (said if text else assumed).append(f"{f.label.lower()} {label.strip()}")
        if given:
            raise InputError(
                f"{found.key} has no value {next(iter(given))}. It has {', '.join(f.key for f in found.fields)}"
            )
        rows = found.run(values)
    except InputError as exc:
        return str(exc), False
    lines = [f"{found.title} for {', '.join(said) or 'the usual values'}:"]
    lines += [f"{r.label}: {r.text}".replace("\n", "; ") for r in rows]
    if assumed:
        lines.append(f"Assumed: {', '.join(assumed)}")
    return "\n".join(lines), True


_BARE = ("mm", "um", "K", "K/W")  # units that are not read as part of a number


def _choice(label: str, choices: Sequence[tuple[str, float]], text: str | None, usual: int) -> tuple[str, float]:
    if text is None:
        return choices[usual]
    folded = text.casefold().strip()
    for match in (str.__eq__, str.startswith, str.__contains__):
        if found := [c for c in choices if match(c[0].casefold(), folded)]:
            return found[0]
    raise InputError(f"{label} can be {', '.join(name for name, _ in choices)}")


# -- simulation ----------------------------------------------------------------

_ANALYSES = {"transient": Analysis.TRAN, "time": Analysis.TRAN, "over time": Analysis.TRAN, "": Analysis.OP}
_ANALYSES |= {
    "operating point": Analysis.OP,
    "steady state": Analysis.OP,
    "sweep": Analysis.DC,
    "frequency": Analysis.AC,
}
_ANALYSES |= {a.value: a for a in Analysis} | {a.label.casefold(): a for a in Analysis}
_NAMES = {
    (Analysis.TRAN, "duration"): ("duration", "s"),
    (Analysis.TRAN, "stop"): ("duration", "s"),
    (Analysis.TRAN, "step"): ("step", "s"),
    (Analysis.DC, "start"): ("dc_start", ""),
    (Analysis.DC, "stop"): ("dc_stop", ""),
    (Analysis.DC, "step"): ("dc_step", ""),
    (Analysis.AC, "start"): ("ac_start", "Hz"),
    (Analysis.AC, "stop"): ("ac_stop", "Hz"),
}
MOST_SHOWN = 8


def sim_settings(target: str, settings: Sequence[str], sheet: Schematic) -> tuple[SimSettings, list[Probe]]:
    """The settings of the project with those that the model wants, and what to report."""
    analysis = _ANALYSES.get(target.strip().casefold())
    if analysis is None:
        raise InputError(f"There is no simulation {target}. Possible are {', '.join(Analysis)}")
    netlist = build_netlist(sheet)
    nets = {name.casefold(): n for n in netlist.nets for name in (n.name, *n.names) if name and n.pins}
    parts = {p.ref.casefold(): p for p in sheet.parts if p.symbol.pins}
    new: dict[str, Any] = {"analysis": analysis}
    supplies = dict(sheet.sim.supplies)
    probes = list(sheet.sim.probes)
    for name, value in _pairs(settings).items():
        folded = name.casefold()
        if folded.startswith("supply "):
            net = nets.get(folded.removeprefix("supply ").strip())
            if net is None:
                raise InputError(f"There is no net {name[7:]} in the schematic")
            supplies = {k: v for k, v in supplies.items() if k.casefold() != net.name.casefold()}
            supplies[net.name] = parse_quantity(value, "V")
        elif folded == "source":
            if part := parts.get(value.casefold()):
                new["source"] = part.id
            elif net := nets.get(value.casefold()):
                new["source"] = f"net:{net.name}"
            else:
                raise InputError(f"There is no source {value} in the schematic")
        elif folded == "show":
            probes = [_probe(v, nets, parts) for v in re.split(r"\s*[,;]\s*(?![^(]*\))", value) if v][:MOST_SHOWN]
        elif folded == "temperature":
            new["temperature"] = parse_quantity(value, "°C")
        elif found := _NAMES.get((analysis, folded)):
            new[found[0]] = parse_quantity(value, found[1])
        else:
            raise InputError(f"{analysis.label} has no setting {name}")
    if analysis is Analysis.TRAN and "duration" in new and "step" not in new:
        new["step"] = 0.0  # the one of the project belongs to another duration
    if not probes:
        named = [n for n in netlist.nets if n.named and len(n.pins) > 1 and n.name.upper() != "GND"]
        probes = [Probe("v", *n.pins[0].key) for n in named[:MOST_SHOWN]]
    return replace(sheet.sim, supplies=tuple(supplies.items()), **new), probes


def _probe(text: str, nets: dict[str, Any], parts: dict[str, Any]) -> Probe:
    match = re.fullmatch(r"\s*(?:([VI])\s*\(\s*)?([^()]+?)\s*\)?\s*", text, re.IGNORECASE)
    kind, name = ((match[1] or "").casefold(), match[2]) if match else ("", text)
    ref, _, pin = name.casefold().rpartition(".")
    part = parts.get(ref) or parts.get(name.casefold())
    if kind != "i" and (net := nets.get(name.casefold())):
        return Probe("v", *net.pins[0].key)
    if part is None:
        raise InputError(f"There is no net or part {name} in the schematic")
    numbers = [p.number for p in part.symbol.pins]
    if not ref:
        if kind == "v":
            raise InputError(f"{name} is a part. Name a net or a pin for a voltage")
        return Probe("i", part.id, numbers[0])
    chosen = next((n for n in numbers if n.casefold() == pin), None)
    if chosen is None:
        raise InputError(f"{part.ref} has no pin {pin}")
    return Probe(kind or "v", part.id, chosen)


def as_text(progress: Progress) -> str:
    """What was found and done, for later questions."""
    rows = [f"{e.say}: {e.result}".strip(": ") for e in progress.entries if e.say or e.result]
    return "\n".join(rows)[:1200]
