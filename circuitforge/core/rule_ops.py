"""Edits to a board's design rules, returning changes for ``Document.execute``."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace

from .checks import Issue
from .model import Board, Changes
from .ops import OperationError
from .rules import RULES_ID, AcceptedIssue, DesignRules, NetLimits


def change_rules(
    board: Board, rules: DesignRules, nets: Mapping[str, tuple[str | None, NetLimits]] | None = None
) -> Changes:
    """Replace the rules and, for the nets given, their class and own limits."""
    names = [c.name.strip().casefold() for c in rules.classes]
    if "" in names:
        raise OperationError("A net class needs a name")
    if len(set(names)) != len(names):
        raise OperationError("Two net classes have the same name")
    known = {c.id for c in rules.classes}
    changes: Changes = {}
    for net in board.nets:
        chosen, limits = (nets or {}).get(net.id, (net.net_class, net.limits))
        # Deleting a class sends its nets back to the board's limits.
        new = replace(net, net_class=chosen if chosen in known else None, limits=limits)
        if new != net:
            changes[net.id] = new
    if rules != board.rules:
        changes[RULES_ID] = rules
    return changes


def accept(board: Board, issue: Issue, reason: str) -> Changes:
    if not reason.strip():
        raise OperationError("Give a reason, so that others can follow the decision")
    kept = tuple(a for a in board.rules.accepted if a.key != issue.key)
    entry = AcceptedIssue(issue.key, issue.text, reason.strip(), issue.measured)
    return {RULES_ID: replace(board.rules, accepted=(*kept, entry))}


def stop_accepting(board: Board, key: str) -> Changes:
    return {RULES_ID: replace(board.rules, accepted=tuple(a for a in board.rules.accepted if a.key != key))}
