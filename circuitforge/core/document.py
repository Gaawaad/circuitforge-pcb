"""Undoable editing history on top of a board or a schematic."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Generic, TypeVar

from .model import ObjectStore

HISTORY_LIMIT = 500

Changes = dict[str, Any]
Store = TypeVar("Store", bound=ObjectStore)


@dataclass(slots=True)
class Edit:
    label: str
    before: Changes
    after: Changes
    merge_key: str | None = None


class Document(Generic[Store]):
    """The only route by which the application modifies a design."""

    def __init__(self, design: Store) -> None:
        self.design = design
        self.on_change: Callable[[], None] = lambda: None
        self._done: list[Edit] = []
        self._undone: list[Edit] = []
        self._saved: Edit | None = None
        self._saved_reachable = True

    def execute(self, label: str, changes: Changes, merge_key: str | None = None) -> bool:
        """Apply an edit. Returns False when it would change nothing.

        Consecutive edits with the same ``merge_key`` become one undo step.
        """
        objects = self.design.objects
        changes = {k: v for k, v in changes.items() if objects.get(k) != v}
        if not changes:
            return False
        before = self.design.apply(changes)
        if self._undone:
            if any(edit is self._saved for edit in self._undone):
                self._saved_reachable = False
            self._undone.clear()
        last = self._done[-1] if self._done else None
        if merge_key and last and last.merge_key == merge_key and last is not self._saved:
            last.before = {**before, **last.before}
            last.after = {**last.after, **changes}
        else:
            self._done.append(Edit(label, before, changes, merge_key))
            if len(self._done) > HISTORY_LIMIT:
                dropped = self._done.pop(0)
                # The saved state was "before `dropped`" or "at `dropped`".
                if self._saved is None:
                    self._saved_reachable = False
                elif self._saved is dropped:
                    self._saved = None
        self.on_change()
        return True

    def undo(self) -> str | None:
        if not self._done:
            return None
        edit = self._done.pop()
        self.design.apply(edit.before)
        edit.merge_key = None
        self._undone.append(edit)
        self.on_change()
        return edit.label

    def redo(self) -> str | None:
        if not self._undone:
            return None
        edit = self._undone.pop()
        self.design.apply(edit.after)
        self._done.append(edit)
        self.on_change()
        return edit.label

    # -- what became of an edit --------------------------------------------

    @property
    def last(self) -> Edit | None:
        return self._done[-1] if self._done else None

    def undid(self, edit: Edit) -> bool:
        """Whether an edit made here is not in force any more. Very old ones count as in force."""
        if any(e is edit for e in self._done):
            return False
        return any(e is edit for e in self._undone) or len(self._done) < HISTORY_LIMIT

    def since(self, edit: Edit) -> list[Edit]:
        """The edits after this one."""
        at = next((n for n, e in enumerate(self._done) if e is edit), -1)
        return self._done[at + 1 :]

    @property
    def undo_label(self) -> str | None:
        return self._done[-1].label if self._done else None

    @property
    def redo_label(self) -> str | None:
        return self._undone[-1].label if self._undone else None

    @property
    def dirty(self) -> bool:
        current = self._done[-1] if self._done else None
        return not self._saved_reachable or current is not self._saved

    def mark_saved(self) -> None:
        self._saved = self._done[-1] if self._done else None
        self._saved_reachable = True

    def mark_unsaved(self) -> None:
        """Treat the present state as never saved (used after crash recovery)."""
        self._saved_reachable = False
