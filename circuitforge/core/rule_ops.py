"""Edits to a board's design rules, returning changes for ``Document.execute``."""

from __future__ import annotations

from collections.abc import Collection, Mapping
from dataclasses import replace

from .checks import Issue
from .model import Board, Changes, Net, new_id
from .ops import OperationError
from .rules import RULES_ID, AcceptedIssue, DesignRules, DiffPair, LengthGroup, NetLimits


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


# -- differential pairs ----------------------------------------------------------


def add_pair(board: Board, positive: str, negative: str, name: str = "") -> tuple[str, Changes]:
    taken = {p.name.casefold() for p in board.rules.pairs}
    name = name.strip() or "Pair"
    if name.casefold() in taken:
        name = next(f"{name} {k}" for k in range(2, len(taken) + 3) if f"{name} {k}".casefold() not in taken)
    limits = board.rules.limits
    pair = DiffPair(new_id("pair"), name, positive, negative)
    pair = replace(pair, width=max(pair.width, limits.trace_width), gap=max(pair.gap, limits.clearance))
    return pair.id, change_pair(board, pair)


def change_pair(board: Board, pair: DiffPair) -> Changes:
    """Put a pair in the place of the one with the same id, or add it."""
    pairs = board.rules.pairs
    if not pair.name.strip():
        raise OperationError("A differential pair needs a name")
    if any(p.name.casefold() == pair.name.casefold() and p.id != pair.id for p in pairs):
        raise OperationError(f"There is already a differential pair called {pair.name}")
    if pair.positive == pair.negative or not all(isinstance(board.objects.get(n), Net) for n in pair.nets):
        raise OperationError("A differential pair needs two different nets")
    for net in pair.nets:
        if (other := next((p for p in pairs if p.id != pair.id and net in p.nets), None)) is not None:
            raise OperationError(f"{board.net_name(net)} is in the pair {other.name} already")
    limits = board.rules.limits
    if pair.gap < limits.clearance:
        raise OperationError(
            f"The gap is smaller than the copper clearance of the board, {limits.clearance / 1e6:g} mm"
        )
    least = max(limits.trace_width, *(board.net_limits(n).trace_width or 0 for n in pair.nets))
    if pair.width < least:
        raise OperationError(f"The traces are narrower than the design rules allow, {least / 1e6:g} mm")
    if pair.impedance is not None and not 20 <= pair.impedance <= 300:
        raise OperationError("The impedance of a pair is between 20 and 300 Ω")
    known = any(p.id == pair.id for p in pairs)
    new = tuple(pair if p.id == pair.id else p for p in pairs) if known else (*pairs, pair)
    return {RULES_ID: replace(board.rules, pairs=new)}


def delete_pair(board: Board, key: str) -> Changes:
    return {RULES_ID: replace(board.rules, pairs=tuple(p for p in board.rules.pairs if p.id != key))}
