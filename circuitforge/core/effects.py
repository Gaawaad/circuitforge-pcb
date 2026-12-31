"""What a change does to the results of the rule checks."""

from __future__ import annotations

from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from dataclasses import dataclass, field

from .checks import CheckResult, Issue, Severity
from .connectivity import Connectivity, analyse
from .drc import reach_for, run_drc
from .erc import run_erc
from .library import footprint_library
from .model import Board
from .schematic import Schematic


@dataclass(slots=True)
class Effect:
    solved: list[Issue] = field(default_factory=list)
    new: list[Issue] = field(default_factory=list)  # also those that became worse
    missing: tuple[int, int] = (0, 0)  # connections still to route, before and after

    def count(self, severity: Severity) -> int:
        return sum(i.severity is severity for i in self.new)

    def plus(self, other: Effect) -> Effect:
        missing = (self.missing[0] + other.missing[0], self.missing[1] + other.missing[1])
        return Effect(self.solved + other.solved, self.new + other.new, missing)


@dataclass(slots=True)
class Checked:
    """A board with its results, so that comparing it with several others checks it only once."""

    board: Board
    conn: Connectivity
    result: CheckResult


def check_board(board: Board) -> Checked:
    conn = analyse(board, reach_for(board))
    return Checked(board, conn, run_drc(board, conn))


def compare_boards(before: Checked, after: Checked) -> Effect:
    effect = _compare(before.result.issues, after.result.issues, ("unrouted",))
    # A new trace changes which ends the remaining lines run between, so these are counted per net.
    old, new = _by_net(before.result.issues), _by_net(after.result.issues)
    for net in {**old, **new}:
        a, b = old.get(net, []), new.get(net, [])
        effect.solved += a[: max(0, len(a) - len(b))]
        effect.new += b[: max(0, len(b) - len(a))]
    effect.missing = len(before.conn.rats), len(after.conn.rats)
    return effect


def check_sheet(sheet: Schematic, board: Board | None = None) -> CheckResult:
    """The electrical rules check. Footprints on the board count as known ones."""
    return run_erc(sheet, footprints=footprint_library() | (board.footprints if board else {}))


def compare_sheets(before: Schematic, after: Schematic, board: Board | None = None) -> Effect:
    return _compare(check_sheet(before, board).issues, check_sheet(after, board).issues, ())


def _by_net(issues: Iterable[Issue]) -> dict[str, list[Issue]]:
    found: dict[str, list[Issue]] = defaultdict(list)
    for issue in issues:
        if issue.code == "unrouted":
            found[issue.key.split("|")[1]].append(issue)
    return found


def _compare(old: list[Issue], new: list[Issue], skip: Collection[str]) -> Effect:
    was, now = ({i.key: i for i in issues if i.code not in skip} for issues in (old, new))
    solved = [i for k, i in was.items() if k not in now]
    fresh = [i for k, i in now.items() if k not in was or _worse(i, was[k])]
    # Islands of a zone are only numbered, and get other numbers when the filling changes.
    counts = Counter(i.objects for i in solved if i.code == "zone-island")
    for issue in [i for i in fresh if i.code == "zone-island"]:
        if counts[issue.objects] > 0:
            counts[issue.objects] -= 1
            fresh.remove(issue)
            solved.remove(next(i for i in solved if i.code == "zone-island" and i.objects == issue.objects))
    return Effect(solved, fresh)


def _worse(now: Issue, then: Issue) -> bool:
    return now.measured is not None and then.measured is not None and now.measured < then.measured
