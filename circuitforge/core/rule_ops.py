"""Edits to a board's design rules, returning changes for ``Document.execute``."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import replace

from .checks import Issue
from .model import Board, Changes, Net, new_id
from .ops import OperationError
from .rules import RULES_ID, AcceptedIssue, DesignRules, LengthGroup, NetLimits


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


# -- groups of nets that are to be equally long ----------------------------------


def add_length_group(board: Board, nets: Collection[str], name: str = "") -> tuple[str, Changes]:
    """A new group of these nets. They leave the groups that they were in."""
    if not name.strip():
        taken = {g.name.casefold() for g in board.rules.length_groups}
        name = next(f"Group {k}" for k in range(1, len(taken) + 2) if f"group {k}" not in taken)
    group = LengthGroup(new_id("len"), name.strip())
    changes = change_length_group(board, group)
    return group.id, changes | set_length_group(board, nets, group.id)


def change_length_group(board: Board, group: LengthGroup) -> Changes:
    """Put a group in the place of the one with the same id, or add it."""
    groups = board.rules.length_groups
    if not group.name.strip():
        raise OperationError("A length group needs a name")
    if any(g.name.casefold() == group.name.casefold() and g.id != group.id for g in groups):
        raise OperationError(f"There is already a length group called {group.name}")
    known = any(g.id == group.id for g in groups)
    new = tuple(group if g.id == group.id else g for g in groups) if known else (*groups, group)
    return {RULES_ID: replace(board.rules, length_groups=new)}


def set_length_group(board: Board, nets: Collection[str], group: str | None) -> Changes:
    """Put nets in a group, or take them out of theirs with None."""
    found = [n for k in nets if isinstance(n := board.objects.get(k), Net)]
    return {n.id: replace(n, length_group=group) for n in found if n.length_group != group}


def set_group_nets(board: Board, nets: Collection[str], group: str) -> Changes:
    """Exactly these nets are in the group."""
    gone = [n.id for n in board.nets if n.length_group == group and n.id not in nets]
    return set_length_group(board, gone, None) | set_length_group(board, nets, group)


def delete_length_group(board: Board, group: str) -> Changes:
    rules = replace(board.rules, length_groups=tuple(g for g in board.rules.length_groups if g.id != group))
    return {RULES_ID: rules} | set_group_nets(board, (), group)
