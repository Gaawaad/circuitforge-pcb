"""Keeps the PCB and the schematic in step when the user moves between them.

The side the user has just been working on is the one that counts: parts and
connections go to the PCB when it is shown, and names and values changed on
the PCB come back when the schematic is shown. Each update is one step that
can be undone, and is not repeated until something changes again.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..core.checks import Severity
from ..core.model import Component
from ..core.package import Finding
from ..core.sync import Kind, SyncPlan, plan_board_update, plan_schematic_update
from .widgets import plural

if TYPE_CHECKING:
    from .main_window import MainWindow

SETTING = "link/automatic"


class BoardLink:
    def __init__(self, window: MainWindow) -> None:
        self.window = window
        self.state = window.state
        self.automatic = bool(window.settings.value(SETTING, True, type=bool))
        #: revisions of (schematic, board) that were last brought in step
        self._seen: tuple[int, int] | None = None
        self.state.projectChanged.connect(self._forget)
        self._design: object = self.state.sheet.design

    def _forget(self) -> None:
        # Also sent when the open project is saved under another name.
        if self._design is not self.state.sheet.design:
            self._design, self._seen = self.state.sheet.design, None

    def set_automatic(self, on: bool) -> None:
        self.automatic = on
        self.window.settings.setValue(SETTING, on)

    def _revisions(self) -> tuple[int, int]:
        return self.state.sheet.design.revision, self.state.board.revision

    def mark(self) -> None:
        self._seen = self._revisions()

    def plan(self) -> SyncPlan:
        return plan_board_update(self.state.sheet.design, self.state.board, skip_problems=True)

    def open_points(self) -> list[Finding]:
        """Where the PCB does not follow the schematic, for someone about to order it."""
        sheet = self.state.sheet.design
        if sheet.empty:
            return []
        plan = self.plan()
        found = [Finding(Severity.ERROR, f"Not on the PCB: {text}.") for text in plan.problems[:3]]
        if plan.changes and plan.differences:
            text = (
                f"The PCB differs from the schematic in {plural(len(plan.differences), 'place')}. Press F8 to compare."
            )
            found.append(Finding(Severity.ERROR, text))
        return found

    def show_board(self) -> tuple[str, bool] | None:
        """Bring schematic changes to the PCB. Returns a message to show, and whether it is a warning."""
        sheet = self.state.sheet.design
        if not self.automatic or (self._seen and self._seen[0] == sheet.revision):
            return None
        if sheet.empty and not any(c.symbol for c in self.state.board.components):
            return None
        plan = self.plan()
        if plan.changes and not self.state.run("Update from schematic", plan.changes):
            return None
        self.mark()
        if plan.added:
            self.state.select(plan.added)
            self.window.pcb.canvas.zoom_fit()
        parts = []
        if plan.changes:
            new, gone = len(plan.added), sum(d.kind is Kind.REMOVE for d in plan.differences)
            what = [plural(new, "new part")] if new else []
            what += [f"{plural(gone, 'part')} removed"] if gone else []
            parts.append(f"Updated from the schematic: {', '.join(what) or plural(len(plan.differences), 'change')}.")
            if new:
                parts.append("Drag the new parts into place.")
        if plan.problems:
            more = f" (and {len(plan.problems) - 1} more)" if len(plan.problems) > 1 else ""
            parts.append(f"Not on the PCB yet: {plan.problems[0]}{more}.")
        return (" ".join(parts), bool(plan.problems)) if parts else None

    def show_parts(self, key: str) -> None:
        """Go to the selected parts in the other workspace, and let them stand out there."""
        window, state = self.window, self.state
        news = None
        if key == "pcb":
            chosen = {s.id: s.ref for s in state.sheet.design.real_parts if s.id in state.sheet.selection}
            news = self.show_board()
            pairs = {c.symbol: c.id for c in state.board.components if c.symbol}
            place, advice = "on the PCB", "Press F8 to compare the PCB with the schematic."
        else:
            parts = state.selected(Component)
            chosen = {c.id: c.ref for c in parts}
            news = self.show_schematic()
            symbols = {s.id for s in state.sheet.design.symbols}
            pairs = {c.id: c.symbol for c in parts if c.symbol in symbols}
            place, advice = "in the schematic", "It was added on the PCB only."
        if not chosen:
            return
        found = [pairs[k] for k in chosen if k in pairs]
        missing = sorted(ref for k, ref in chosen.items() if k not in pairs)
        names = ", ".join(missing[:3]) + (f" and {len(missing) - 3} more" if len(missing) > 3 else "")
        verb = "is" if len(missing) == 1 else "are"
        if not found:
            text = f"{names} {verb} not {place}."
            window.show_message(f"{text} {advice}" if len(missing) == 1 else text, True)
            return
        window.show_workspace(key, carry_selection=False)
        window.workspaces[key].canvas.spotlight(found)
        if missing:
            window.show_message(f"{names} {verb} not {place}.", True)
        elif news:
            window.show_message(*news)
        elif key == "schematic" and (away := len(found) - len(state.sheet.selection)) > 0:
            window.show_message(
                f"{plural(away, 'more part')} of the selection {'is' if away == 1 else 'are'} on other sheets.", False
            )
        else:
            window.show_message("Click anywhere or press Esc to end the highlighting.", False)

    def show_schematic(self) -> tuple[str, bool] | None:
        """Take over names and values that were changed on the PCB since the two were in step."""
        if not self.automatic or self._seen is None or self._seen[1] == self.state.board.revision:
            return None
        differences, changes = plan_schematic_update(self.state.sheet.design, self.state.board)
        if changes and not self.state.sheet.run("Update from PCB", dict(changes)):
            return None
        self.mark()
        return (f"Updated from the PCB: {plural(len(differences), 'change')}.", False) if changes else None
