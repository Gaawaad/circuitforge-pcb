"""Watches what becomes of the changes that the assistant proposed, and keeps what follows from it."""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING
from uuid import uuid4

from ..ai.answers import Change
from ..ai.experience import Choice, Fate, Record, Trial, failures, judge
from ..ai.prompts import Exchange
from ..ai.proposals import Step
from .fixing import AI_LABEL, LABELS

if TYPE_CHECKING:
    from .assistant import AssistantPanel

#: Edits that the program worked out. Whatever else changes the design was the user.
OWN = frozenset((AI_LABEL, *LABELS.values()))


@dataclass(slots=True)
class _Watched:
    """A proposal in the open project."""

    changes: Sequence[Change]
    record: Record
    trial: Trial | None = None
    failed: list[tuple[str, str]] = field(default_factory=list)


class Learner:
    def __init__(self, panel: AssistantPanel) -> None:
        self.panel = panel
        self._watched: dict[int, _Watched] = {}  # by the list of changes, which stays the same for a proposal
        self._offered: set[tuple[str, str]] = set()  # first corrections that were shown already

    def _entry(self, changes: Sequence[Change]) -> _Watched:
        return self._watched.setdefault(id(changes), _Watched(changes, Record(uuid4().hex[:12])))

    def failed(self, changes: Sequence[Change], steps: Iterable[Step]) -> None:
        """Changes that the model proposed, and that the program could not make."""
        if not self.panel.ai.learning:
            return
        state = self.panel.state
        names = {n.name for n in state.board.nets} | {c.ref for c in state.board.components}
        names |= {n.name for n in state.sheet.netlist.nets} | {s.ref for s in state.sheet.design.parts}
        if found := failures(steps, names):
            entry = self._entry(changes)
            entry.failed = list(dict.fromkeys([*entry.failed, *found]))
            self._store(entry)

    def seen(self, changes: Sequence[Change], trial: Trial | None) -> None:
        """The user has decided about a preview."""
        if trial and self.panel.ai.learning:
            entry = self._entry(changes)
            entry.trial = trial
            self._store(entry)

    def _store(self, entry: _Watched) -> None:
        if entry.trial:
            entry.record = judge(entry.record.id, entry.trial, OWN)
        entry.record.failures = list(entry.failed)
        self.panel.ai.experience.add(entry.record)
        self.panel.ai.save_experience()

    def look_back(self, tell: bool = True) -> None:
        """See what the user did with earlier changes since. ``tell`` also says what was learned from it."""
        panel, ai = self.panel, self.panel.ai
        if not ai.learning or not self._watched:
            return
        known = {s.text for s in ai.experience.lessons()}
        said: list[str] = []
        for entry in self._watched.values():
            if entry.trial and entry.trial.made:
                old = entry.record
                self._store(entry)
                said += _news(old, entry.record)
        if not tell:
            return
        if said and panel.history:
            last = panel.history[-1]
            panel.history[-1] = Exchange(last.question, f"{last.answer}\n(Later {'; '.join(said)[:500]}.)")
        own = {n.casefold() for n in ai.notes}
        for lesson in ai.experience.lessons():
            if lesson.on and lesson.text not in known and lesson.text.casefold() not in own:
                panel.tell_lesson(lesson)
        for lesson in ai.experience.first_corrections():
            if (lesson.key, lesson.text) not in self._offered:
                self._offered.add((lesson.key, lesson.text))
                panel.offer_to_remember([lesson.text])

    def end_project(self) -> None:
        """Another project is opened, or the window closes."""
        self.look_back(tell=False)
        self._watched.clear()

    def forget(self, keys: set[str]) -> None:
        """Deleted lessons are not to come back from what is still being watched."""
        if keys:
            self.panel.ai.experience.forget(keys)
            self._watched.clear()

    def forget_all(self) -> None:
        self.panel.ai.forget_experience()
        self._watched.clear()


def _news(old: Record, new: Record) -> list[str]:
    """What the model should know about its last proposals, in words."""
    said = []
    undone = [a for a, f in new.fates if f is Fate.UNDONE]
    if undone and not any(f is Fate.UNDONE for _, f in old.fates):
        said.append(f"the user undid the changes ({', '.join(dict.fromkeys(undone))})")
    before: set[Choice] = set(old.choices)
    for c in new.choices:
        if c.corrected and c not in before:
            what = " ".join(t for t in (c.kind.replace("_", " "), c.subject) if t)
            said.append(f"the user changed this by hand: {what} from {_plain(c.was)} to {_plain(c.value)}")
    return said


def _plain(value: str) -> str:
    """Sizes are kept in nanometres."""
    parts = value.split("/")
    return "/".join(f"{int(p) / 1e6:g}" for p in parts) + " mm" if all(p.isdecimal() for p in parts) else value
