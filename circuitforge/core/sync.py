"""Keeps the board in step with the schematic.

``plan_board_update`` compares the two and returns every difference in plain
words together with the changes that remove them. Nothing is applied here,
so the user can read the differences first.

Parts are matched by the symbol id stored on the board part, then by
reference for parts placed before there was a schematic. Nets are matched by
name, then by the pads they share, so that a renamed net keeps its traces.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field, replace
from enum import StrEnum

from .erc import pin_map_problems
from .geometry import Point, bbox_of
from .library import builtin_library
from .model import Board, Changes, Component, FootprintDef, Net, Trace, Via, natural_key, new_id
from .netlist import Netlist, build_netlist
from .schematic import Schematic, Symbol
from .units import mm

_GRID = mm(0.5)


class Kind(StrEnum):
    ADD = "Add"
    REMOVE = "Remove"
    CHANGE = "Change"
    NET = "Net"


@dataclass(frozen=True, slots=True)
class Difference:
    kind: Kind
    subject: str
    text: str


@dataclass(slots=True)
class SyncPlan:
    differences: list[Difference] = field(default_factory=list)
    changes: Changes = field(default_factory=dict)
    #: reasons why the update cannot be made yet, or why parts were left out
    problems: list[str] = field(default_factory=list)
    #: ids of parts that will be new on the board
    added: list[str] = field(default_factory=list)
    #: board parts without a symbol, which are left alone
    board_only: list[str] = field(default_factory=list)


def plan_board_update(
    sch: Schematic,
    board: Board,
    remove_missing: bool = True,
    library: dict[str, FootprintDef] | None = None,
    netlist: Netlist | None = None,
    skip_problems: bool = False,
) -> SyncPlan:
    """Compare the two. With ``skip_problems``, parts that are not ready are left as they are on the board."""
    plan = SyncPlan()
    not_ready: set[str] = set()

    def problem(part: Symbol, text: str) -> None:
        plan.problems.append(text)
        not_ready.add(part.id)

    library = builtin_library() if library is None else library
    netlist = netlist or build_netlist(sch)
    known = {c.footprint.name: c.footprint for c in board.components}
    parts = sch.parts
    footprints: dict[str, FootprintDef] = {}
    seen: dict[str, Symbol] = {}
    for part in parts:
        if not part.ref[-1:].isdigit():
            problem(part, f"{part.ref} has no number. Use Number parts first")
        elif part.ref.casefold() in seen:
            problem(part, f"Two parts are called {part.ref}")
        seen[part.ref.casefold()] = part
        if not part.footprint:
            problem(part, f"{part.ref} has no footprint")
            continue
        footprint = library.get(part.footprint) or known.get(part.footprint)
        if footprint is None:
            problem(part, f"{part.ref}: footprint {part.footprint} is not in the library")
            continue
        footprints[part.id] = footprint
        for text in pin_map_problems(part, footprint):
            problem(part, f"{part.ref}: {text}")

    matches, orphans, plan.board_only = _match(parts, board)
    board_refs = {c.ref.casefold(): c for c in board.components if c.id in plan.board_only}
    for part in parts:
        clash = board_refs.get(part.ref.casefold())
        if clash and part.id not in matches:
            problem(part, f"{part.ref} is also a board part without a symbol. Rename one of them")
    plan.problems = list(dict.fromkeys(plan.problems))
    if plan.problems and not skip_problems:
        return plan
    parts = [p for p in parts if p.id not in not_ready]
    # What is already on the board of a part that is not ready stays untouched.
    waiting = [matches.pop(key) for key in not_ready if key in matches]

    # Parts, without their nets.
    target: dict[str, Component] = {}
    newcomers: list[Component] = []
    comp: Component
    for part in parts:
        footprint = footprints[part.id]
        old = matches.get(part.id)
        if old is None:
            comp = Component(new_id("cmp"), part.ref, part.value, footprint, (0, 0), symbol=part.id)
            newcomers.append(comp)
            plan.added.append(comp.id)
            plan.differences.append(
                Difference(Kind.ADD, part.ref, f"Add {footprint.name}" + (f", {part.value}" if part.value else ""))
            )
        else:
            comp = replace(old, ref=part.ref, value=part.value, symbol=part.id)
            if old.symbol != part.id:
                plan.differences.append(Difference(Kind.CHANGE, part.ref, "Link the board part to its symbol"))
            if old.ref != part.ref:
                plan.differences.append(Difference(Kind.CHANGE, old.ref, f"Rename to {part.ref}"))
            if old.value != part.value:
                plan.differences.append(
                    Difference(
                        Kind.CHANGE, part.ref, f"Value {old.value or '(empty)'} becomes {part.value or '(empty)'}"
                    )
                )
            if old.footprint.name != footprint.name:
                comp = replace(comp, footprint=footprint)
                plan.differences.append(
                    Difference(Kind.CHANGE, part.ref, f"Footprint {old.footprint.name} becomes {footprint.name}")
                )
        target[part.id] = comp
    for new, spot in zip(newcomers, _parking(board, newcomers), strict=True):
        assert new.symbol
        target[new.symbol] = replace(new, position=spot)
    if remove_missing:
        for comp in orphans:
            plan.changes[comp.id] = None
            plan.differences.append(Difference(Kind.REMOVE, comp.ref, "Its symbol is no longer in the schematic"))

    _plan_nets(plan, netlist, board, target, waiting if remove_missing else [*orphans, *waiting])
    order = list(Kind)
    plan.differences.sort(key=lambda d: (order.index(d.kind), natural_key(d.subject)))
    plan.changes = {k: v for k, v in plan.changes.items() if board.objects.get(k) != v}
    return plan


def _match(parts: list[Symbol], board: Board) -> tuple[dict[str, Component], list[Component], list[str]]:
    """symbol id -> board part, board parts whose symbol is gone, ids of board-only parts."""
    ids = {p.id for p in parts}
    matches: dict[str, Component] = {}
    orphans: list[Component] = []
    unlinked: dict[str, Component] = {}
    for comp in board.components:
        if comp.symbol in ids and comp.symbol not in matches:
            matches[comp.symbol] = comp  # type: ignore[index]
        elif comp.symbol is None or comp.symbol in ids:  # a copy of a linked part counts as board-only
            unlinked[comp.id] = comp
        else:
            orphans.append(comp)
    by_ref = {c.ref.casefold(): c for c in unlinked.values() if c.symbol is None}
    for part in parts:
        if part.id not in matches and (same := by_ref.get(part.ref.casefold())):
            matches[part.id] = same
            del unlinked[same.id]
            del by_ref[part.ref.casefold()]
    return matches, orphans, list(unlinked)


def _parking(board: Board, comps: list[Component]) -> list[Point]:
    """Places for new parts: rows to the right of everything on the board."""
    if not comps:
        return []
    box = board.bbox() or (0, 0, 0, 0)
    left, top = box[2] + mm(5), box[3]
    height = max(box[3] - box[1], mm(50))
    spots = []
    x, y, column = left, top, 0
    for comp in comps:
        x0, y0, x1, y1 = bbox_of(comp.courtyard())
        w, h = x1 - x0, y1 - y0 + mm(3)  # room for the reference text
        if y - h < top - height and y != top:
            x, y, column = x + column + mm(2), top, 0
        spots.append((-(-(x - x0) // _GRID) * _GRID, (y - y1) // _GRID * _GRID))
        y -= h
        column = max(column, w)
    return spots


def _plan_nets(
    plan: SyncPlan, netlist: Netlist, board: Board, target: dict[str, Component], extra: list[Component]
) -> None:
    # Pads wanted on each net. A net with one pin and no drawn name needs no copper.
    wanted: dict[str, list[tuple[str, str]]] = {}
    for net in netlist.nets:
        if net.pins and (net.named or len({p.key for p in net.pins}) > 1):
            wanted[net.name] = [(p.symbol.id, p.symbol.pad_for(p.pin.number)) for p in net.pins]
    pad_net = {pad: name for name, pads in wanted.items() for pad in pads}

    # Where the pads of each present board net are going.
    linked = {comp.id: key for key, comp in target.items()}
    votes: dict[str, Counter[str]] = defaultdict(Counter)
    for comp in board.components:
        key = linked.get(comp.id)
        if key is not None:
            for pad, net_id in comp.pad_nets:
                if (key, pad) in pad_net:
                    votes[net_id][pad_net[key, pad]] += 1
    kept_nets = {n for c in (*(board.objects[k] for k in plan.board_only), *extra) for _, n in c.pad_nets}  # type: ignore[union-attr]

    present = {net.id: net for net in board.nets}
    ids: dict[str, str] = {}
    for name in wanted:
        if existing := board.net_by_name(name):
            ids[name] = existing.id
            if existing.name != name:
                plan.changes[existing.id] = replace(existing, name=name)
                plan.differences.append(Difference(Kind.NET, existing.name, f"Rename to {name}"))
    for net_id, count in sorted(votes.items(), key=lambda kv: -kv[1].total()):
        name = max(count, key=lambda n: (count[n], n))
        if name not in ids and net_id not in ids.values() and net_id not in kept_nets:
            ids[name] = net_id
            plan.changes[net_id] = replace(present[net_id], name=name)
            plan.differences.append(Difference(Kind.NET, board.net_name(net_id), f"Rename to {name}"))
    for name in wanted:
        if name not in ids:
            ids[name] = new_id("net")
            plan.changes[ids[name]] = Net(ids[name], name)
            plan.differences.append(Difference(Kind.NET, name, "New net"))

    # Pads.
    moved: dict[str, list[str]] = defaultdict(list)
    for key, comp in target.items():
        old = board.objects.get(comp.id)
        before = dict(old.pad_nets) if isinstance(old, Component) else {}
        after = {n: ids[pad_net[key, n]] for n in comp.footprint.pad_numbers if (key, n) in pad_net}
        for number in comp.footprint.pad_numbers:
            a, b = before.get(number), after.get(number)
            if a != b and isinstance(old, Component):
                moved[f"{board.net_name(a)} to {pad_net.get((key, number), '(no net)')}"].append(f"{comp.ref}.{number}")
        nets = tuple(sorted(after.items(), key=lambda kv: natural_key(kv[0])))
        plan.changes[comp.id] = replace(comp, pad_nets=nets)
    for text, pads in moved.items():
        for pad in pads:
            plan.differences.append(Difference(Kind.NET, pad, f"Move from {text}"))

    # Nets that are gone, and the copper on every net whose pads went elsewhere.
    in_use = set(ids.values()) | kept_nets
    follows: dict[str, str | None] = {}
    for old_net in board.nets:
        counts = votes.get(old_net.id)
        winner = ids[max(counts, key=lambda n: (counts[n], n))] if counts else None
        if old_net.id not in in_use:
            plan.changes[old_net.id] = None
            follows[old_net.id] = winner
            into = plan.changes.get(winner or "") or board.objects.get(winner or "")
            text = f"Merge into {into.name}" if isinstance(into, Net) else "No longer in the schematic"
            plan.differences.append(Difference(Kind.NET, old_net.name, text))
    for obj in board.objects.values():
        if isinstance(obj, (Trace, Via)) and obj.net in follows:
            plan.changes[obj.id] = replace(obj, net=follows[obj.net])


# -- the other direction -------------------------------------------------------


def plan_schematic_update(sch: Schematic, board: Board) -> tuple[list[Difference], dict[str, Symbol]]:
    """Take over references and values that were changed on the board.

    Connections are only ever changed in the schematic.
    """
    differences: list[Difference] = []
    changes: dict[str, Symbol] = {}
    for comp in board.components:
        part = sch.objects.get(comp.symbol or "")
        if not isinstance(part, Symbol) or part.id in changes:
            continue
        if comp.ref != part.ref:
            differences.append(Difference(Kind.CHANGE, part.ref, f"Rename to {comp.ref}"))
        if comp.value != part.value:
            differences.append(
                Difference(Kind.CHANGE, part.ref, f"Value {part.value or '(empty)'} becomes {comp.value or '(empty)'}")
            )
        new = replace(part, ref=comp.ref, value=comp.value)
        if new != part:
            changes[part.id] = new
    return differences, changes
