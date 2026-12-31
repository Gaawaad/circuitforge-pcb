"""What the program learns from the user's decisions about changes that the assistant proposed.

Every proposal ends in some way: the user applies it, leaves it out, undoes it, or changes later what it did. This
module finds out which, and draws short rules from it that go along with later questions, such as "For a Resistor, use
the footprint R_0805". The rules are made here from fixed sentences. No AI model writes them, and they hold nothing
that names a part, a net or a project, so they can be used for every project. The user can read them, switch each one
off, and delete them.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from collections.abc import Collection, Iterable, Sequence
from dataclasses import dataclass, field, fields
from enum import StrEnum
from math import dist
from typing import Any

from ..core.document import Document, Edit
from ..core.library import builtin_library
from ..core.model import SIDES, Board, Component, LabelPlace, Trace, Via, Zone
from ..core.schematic import Schematic, Symbol
from ..core.symbols import builtin_symbols, is_ground, is_supply
from .proposals import BUILDS_ON, Step

MOST_RECORDS = 80  # older ones are forgotten, so that it follows a user who changes habits
MOST_FAILURES = 5  # told to the model
LONGEST_FAILURE = 160
LATEST = 4  # decisions of the same kind that count
ENOUGH = 4  # proposals before the program says that a kind of change is seldom wanted
SELDOM = 0.34
#: The program finds these by itself, so what becomes of them says little about the model.
OWN_WORK = ("fix_problem", "route_net")


class Fate(StrEnum):
    KEPT = "kept"
    CHANGED = "changed"  # applied, and later corrected by hand
    UNDONE = "undone"
    LEFT = "left out"


WORTH = {Fate.KEPT: 1.0, Fate.CHANGED: 0.5, Fate.UNDONE: 0.0, Fate.LEFT: 0.0}


@dataclass(frozen=True, slots=True)
class Choice:
    """How something was in the end that the assistant had set."""

    kind: str  # a key of _SENTENCES
    subject: str
    value: str
    was: str  # what the assistant had chosen

    @property
    def corrected(self) -> bool:
        return self.value != self.was

    @property
    def key(self) -> str:
        return f"{self.kind}:{self.subject}"


@dataclass(slots=True)
class Record:
    """How one proposal ended."""

    id: str
    fates: list[tuple[str, Fate]] = field(default_factory=list)  # an action, and what became of it
    choices: list[Choice] = field(default_factory=list)
    failures: list[tuple[str, str]] = field(default_factory=list)  # an action, and why it was not possible


@dataclass(frozen=True, slots=True)
class Lesson:
    key: str
    text: str  # exactly as it is sent
    why: str
    on: bool = True


@dataclass(slots=True)
class Trial:
    """A preview that the user has seen, with what is needed to find out later what became of it."""

    steps: list[tuple[str, frozenset[str], bool]]  # action, the objects it touches, whether it was applied
    made: list[tuple[Document, Edit]] = field(default_factory=list)


# -- what became of a proposal -------------------------------------------------


#: What counts in objects that the assistant added. Where they are does not: things get moved for many reasons.
_ADDED: dict[type, tuple[str, ...]] = {
    Symbol: ("footprint", "value"),
    Trace: ("width", "layer"),
    Via: ("diameter", "drill"),
    Zone: ("net", "layer", "clearance"),
}


def _corrected(before: Any, after: Any, now: Any) -> bool:
    if after is None:
        return False
    if now is None:
        return before is None
    if type(now) is not type(after):
        return True
    if before is None:
        names: Iterable[str] = _ADDED.get(type(after), ())
    else:
        names = [f.name for f in fields(after) if getattr(before, f.name) != getattr(after, f.name)]
    return any(getattr(now, name) != getattr(after, name) for name in names)


def judge(name: str, trial: Trial, own: Collection[str]) -> Record:
    """Look at the design as it is now. ``own`` holds the labels of edits that the program worked out itself."""
    record = Record(name)
    undone = any(doc.undid(edit) for doc, edit in trial.made)
    corrected: set[str] = set()
    if not undone:
        for doc, edit in trial.made:
            by_hand = [e for e in doc.since(edit) if e.label not in own]
            touched = {k for e in by_hand for k in e.after}
            now = doc.design.objects
            corrected |= {
                k for k, v in edit.after.items() if k in touched and _corrected(edit.before.get(k), v, now.get(k))
            }
            if isinstance(doc.design, Schematic):
                record.choices += _footprints(edit, now, touched)
            elif isinstance(doc.design, Board):
                record.choices += _on_board(edit, doc.design, touched, by_hand)
    for action, objects, applied in trial.steps:
        fate = Fate.KEPT
        if not applied or not trial.made:
            fate = Fate.LEFT
        elif undone:
            fate = Fate.UNDONE
        elif objects & corrected:
            fate = Fate.CHANGED
        record.fates.append((action, fate))
    record.choices = _one_each(record.choices)
    return record


def _one_each(found: Iterable[Choice]) -> list[Choice]:
    """One choice of each kind: many resistors that were changed at once are one decision."""
    groups: dict[str, list[Choice]] = {}
    for choice in found:
        groups.setdefault(choice.key, []).append(choice)
    result = []
    for group in groups.values():
        corrected = [c for c in group if c.corrected]
        result.append(Counter(corrected or group).most_common(1)[0][0])
    return result


def _footprints(edit: Edit, now: dict[str, Any], touched: Collection[str]) -> Iterable[Choice]:
    symbols, footprints = builtin_symbols(), builtin_library()
    for key, after in edit.after.items():
        before, last = edit.before.get(key), now.get(key)
        if not isinstance(after, Symbol) or not isinstance(last, Symbol) or not after.footprint:
            continue
        if isinstance(before, Symbol) and before.footprint == after.footprint:
            continue
        # Names from files of the user stay out, because they may tell something about a project.
        if after.symbol.name not in symbols or last.footprint not in footprints or after.footprint not in footprints:
            continue
        if last.footprint == after.footprint or key in touched:
            yield Choice("footprint", after.symbol.name, last.footprint, after.footprint)


def _on_board(edit: Edit, board: Board, touched: Collection[str], by_hand: Sequence[Edit]) -> Iterable[Choice]:
    now = board.objects
    nets: set[str] = set()
    for key, after in edit.after.items():
        before, last = edit.before.get(key), now.get(key)
        if isinstance(after, Trace) and after.net:
            if not isinstance(before, Trace) or before.width != after.width:
                nets.add(after.net)
            continue
        if after is None or type(last) is not type(after):
            continue
        for kind, subject, said, value in _facts(before, after, last, board):
            if said == value or key in touched:
                yield Choice(kind, subject, value, said)
    # A net that is routed again gets new traces, so its width counts and not that of single traces.
    drawn = [o for e in by_hand for o in e.after.values() if isinstance(o, Trace)]
    redrawn = {t.net for t in drawn}
    for net in nets & now.keys():
        drawn_at = _main_width(o for o in edit.after.values() if isinstance(o, Trace) and o.net == net)
        is_now = _main_width(t for t in board.traces if t.net == net)
        if is_now and (is_now == drawn_at or net in redrawn):
            yield Choice("width", _net_kind(board.net_name(net)), str(is_now), str(drawn_at))


def _facts(before: Any, after: Any, last: Any, board: Board) -> Iterable[tuple[str, str, str, str]]:
    match after:
        case Via():
            if before is None or (before.diameter, before.drill) != (after.diameter, after.drill):
                yield "via", "", f"{after.diameter}/{after.drill}", f"{last.diameter}/{last.drill}"
        case Zone():
            if before is None or before.clearance != after.clearance:
                yield "zone_clearance", "", str(after.clearance), str(last.clearance)
            # An inner layer belongs to one board, so choosing it says nothing about others.
            ground = last.layer in SIDES and after.net and is_ground(board.net_name(after.net))
            if ground and (before is None or before.layer != after.layer):
                yield "ground_layer", "", after.layer.value, last.layer.value
        case Component():
            if before is not None and before.label != after.label:
                yield "label", "", after.label.value, last.label.value


def _main_width(traces: Iterable[Trace]) -> int:
    lengths: Counter[int] = Counter()
    for t in traces:
        lengths[t.width] += round(dist(t.start, t.end))
    return lengths.most_common(1)[0][0] if lengths else 0


def _net_kind(name: str) -> str:
    return "ground" if is_ground(name) else "supply" if is_supply(name) else "signal"


# -- mistakes ------------------------------------------------------------------


def failures(steps: Iterable[Step], names: Iterable[str]) -> list[tuple[str, str]]:
    """Why changes were not possible, without anything that names a part of the design."""
    words = {n.casefold() for n in names if n}
    found = []
    for step in steps:
        if not step.problem or step.problem == BUILDS_ON:
            continue
        c = step.change
        given = (c.target, c.value, c.net, c.symbol, *re.split(r"[\s,;]+", c.target))
        text = _nameless(step.problem, words | {g.casefold() for g in given if g})
        found.append((c.action, text[:LONGEST_FAILURE]))
    return list(dict.fromkeys(found))


def _nameless(text: str, words: Collection[str]) -> str:
    text = re.sub(r"“[^”]*”", "…", text)
    if words:
        some = "|".join(re.escape(w) for w in sorted(words, key=len, reverse=True))
        text = re.sub(rf"(?<!\w)(?:{some})(?!\w)", "…", text, flags=re.I)
    text = re.sub(r"[^\s,;:()]*\d[^\s,;:()]*", "…", text)
    return re.sub(r"…(?:[\s.,]*…)+", "…", text).strip()


# -- what follows from it ------------------------------------------------------


def _mm(text: str) -> str:
    return f"{int(text) / 1e6:.3g} mm"


def _sentence(kind: str, subject: str, value: str) -> str:
    """Raises ValueError for anything that this version does not know."""
    match kind:
        case "footprint" if subject in builtin_symbols() and value in builtin_library():
            return f"For the symbol {subject}, use the footprint {value}"
        case "width" if subject in ("ground", "supply", "signal"):
            return f"Draw traces of {subject} nets {_mm(value)} wide, unless the current needs more"
        case "via":
            diameter, _, drill = value.partition("/")
            return f"Use vias of {_mm(diameter)} with a hole of {_mm(drill)}"
        case "zone_clearance":
            return f"Give copper zones a clearance of {_mm(value)}"
        case "ground_layer" if value in ("top", "bottom"):
            return f"Put ground zones on the {value} layer"
        case "label":
            place = LabelPlace(value)
            if place is LabelPlace.HIDDEN:
                return "Hide the printed names of parts"
            return f"Print the names of parts in the place “{place.value}”"
    raise ValueError(kind)


@dataclass(slots=True)
class Experience:
    """Everything that was learned, and what the user said about it."""

    records: list[Record] = field(default_factory=list)
    off: set[str] = field(default_factory=set)  # lessons that the user switched off

    def add(self, record: Record) -> None:
        """A proposal can be judged again later, which replaces what was known about it."""
        if not (record.fates or record.choices or record.failures):
            return
        for number, old in enumerate(self.records):
            if old.id == record.id:
                self.records[number] = record
                return
        self.records = [*self.records, record][-MOST_RECORDS:]

    def forget(self, keys: Collection[str]) -> None:
        """What a lesson was drawn from is deleted as well, so it only comes back when it is learned anew."""
        for record in self.records:
            record.choices = [c for c in record.choices if c.key not in keys]
            record.fates = [f for f in record.fates if f"action:{f[0]}" not in keys]
            record.failures = [f for f in record.failures if _failure_key(f) not in keys]
        self.records = [r for r in self.records if r.fates or r.choices or r.failures]
        self.off -= set(keys)

    # -- lessons ----------------------------------------------------------

    def lessons(self) -> list[Lesson]:
        return [*self._habits(), *self._seldom(), *self._mistakes()]

    def told(self, drafting: bool = False) -> list[str]:
        """What goes along with a question. A draft from a document only needs to know about footprints."""
        found = [s for s in self.lessons() if s.on]
        return [s.text for s in found if not drafting or s.key.startswith("footprint:")]

    def _choices(self) -> dict[str, list[Choice]]:
        found: dict[str, list[Choice]] = {}
        for record in self.records:
            for choice in record.choices:
                found.setdefault(choice.key, []).append(choice)
        return found

    def _habits(self) -> list[Lesson]:
        """Something that the user corrected, and that ended the same way at least twice."""
        result = []
        for key, every in self._choices().items():
            latest = every[-LATEST:]
            value, times = Counter(c.value for c in latest).most_common(1)[0]
            same = [c for c in every if c.value == value]
            corrected = sum(c.corrected for c in same)
            if times < 2 or 2 * times <= len(latest) or not corrected:
                continue
            why = f"You changed it to this {_times(corrected)}"
            if kept := len(same) - corrected:
                why += f", and kept it {_times(kept)}"
            text = _sentence(every[-1].kind, every[-1].subject, value)
            result.append(Lesson(key, text, why, key not in self.off))
        return result

    def first_corrections(self) -> list[Lesson]:
        """Corrections made only once, which are not a habit yet. The user can make them a rule at once."""
        found = []
        for key, every in self._choices().items():
            if len(every) == 1 and every[0].corrected and key not in self.off:
                c = every[0]
                found.append(Lesson(key, _sentence(c.kind, c.subject, c.value), "You changed it to this once"))
        return found

    def _seldom(self) -> list[Lesson]:
        scores: dict[str, list[float]] = {}
        for record in self.records:
            for action in dict.fromkeys(a for a, _ in record.fates if a not in OWN_WORK):
                worth = [WORTH[f] for a, f in record.fates if a == action]
                scores.setdefault(action, []).append(sum(worth) / len(worth))
        result = []
        for action, every in scores.items():
            latest = every[-2 * ENOUGH :]
            if len(latest) < ENOUGH or sum(latest) / len(latest) > SELDOM:
                continue
            key = f"action:{action}"
            text = f"The user seldom keeps {action}. Propose it only when asked for it, or when nothing else helps"
            kept = sum(s > 0.5 for s in latest)
            why = f"You kept it in {kept} of the last {len(latest)} proposals that had it"
            result.append(Lesson(key, text, why, key not in self.off))
        return result

    def _mistakes(self) -> list[Lesson]:
        counted = Counter(f for r in self.records for f in dict.fromkeys(r.failures))
        result: list[Lesson] = []
        for failure, times in counted.most_common():
            if times < 2 or len(result) == MOST_FAILURES:
                break
            action, text = failure
            key = _failure_key(failure)
            said = f"{action} was not possible several times: {text.rstrip('.')}. Avoid that"
            result.append(Lesson(key, said, f"It happened in {times} proposals", key not in self.off))
        return result

    def summary(self) -> str:
        """How well the proposals fit, for the user."""
        counted = Counter(f for r in self.records for _, f in r.fates)
        total = sum(counted.values())
        if not total:
            return "Nothing was learned yet. It starts when you look at changes that the assistant proposes."
        parts = [f"{counted[Fate.KEPT]} kept"]
        for fate, words in ((Fate.CHANGED, "changed later"), (Fate.UNDONE, "undone"), (Fate.LEFT, "left out")):
            if counted[fate]:
                parts.append(f"{counted[fate]} {words}")
        return f"Of the last {total} proposed changes: {', '.join(parts)}."

    # -- storage ----------------------------------------------------------

    def dump(self) -> str:
        rows = [
            [
                r.id,
                [[a, f.value] for a, f in r.fates],
                [[c.kind, c.subject, c.value, c.was] for c in r.choices],
                [list(f) for f in r.failures],
            ]
            for r in self.records
        ]
        return json.dumps({"records": rows, "off": sorted(self.off)}, ensure_ascii=False, separators=(",", ":"))


def load(text: str) -> Experience:
    """Anything odd is left out, because the settings can be edited and come from other versions."""
    found = Experience()
    try:
        data = json.loads(text) if text else {}
    except ValueError:
        return found
    if not isinstance(data, dict):
        return found
    off = data.get("off")
    found.off = {k for k in off if isinstance(k, str)} if isinstance(off, list) else set()
    rows = data.get("records")
    for row in rows if isinstance(rows, list) else []:
        try:
            name, fates, choices, failed = row
            record = Record(str(name), [(str(a), Fate(f)) for a, f in fates])
            for kind, subject, value, was in choices:
                _sentence(kind, subject, value)  # so that every choice can be told
                record.choices.append(Choice(kind, subject, value, was))
            record.failures = [(str(a), str(t)[:LONGEST_FAILURE]) for a, t in failed]
        except (TypeError, ValueError):
            continue
        found.add(record)
    return found


def _failure_key(failure: tuple[str, str]) -> str:
    return f"failed:{failure[0]}:{failure[1]}"


def _times(number: int) -> str:
    return {1: "once", 2: "twice"}.get(number, f"{number} times")
