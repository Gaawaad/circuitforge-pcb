"""What every import of another program's project hands over: the project and a report."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from .project import Project

#: Key of the report in ``Project.editor``.
REPORT = "import"


@dataclass(slots=True)
class Note:
    """One line of the report."""

    text: str
    places: list[str] = field(default_factory=list)
    check: bool = True  # worth a look, not only for information


def listed(notes: Iterable[Note]) -> list[dict[str, Any]]:
    """The notes as they are kept in a file and shown."""
    return [{"text": n.text, "places": n.places, "check": n.check} for n in notes]


@dataclass(slots=True)
class Imported:
    project: Project
    program: str  # that made the file, with its version if known
    notes: list[Note] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)

    def note(self, text: str, places: Iterable[str] = (), check: bool = True) -> None:
        self.notes.append(Note(text, list(places), check))

    def report(self, source: str) -> dict[str, Any]:
        """The report as it is kept in the project file."""
        return {
            "source": source,
            "program": self.program,
            "counts": self.counts,
            "notes": listed(self.notes),
        }
