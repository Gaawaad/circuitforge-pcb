"""Bringing a changed symbol or footprint to the parts of a design that use it."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import replace

from .model import Board, Changes, Component, FootprintDef
from .netlist import build_netlist
from .schematic import Schematic, Symbol, SymbolDef
from .sheet_ops import SheetChanges


def outdated_parts(board: Board, footprint: FootprintDef) -> list[Component]:
    """Parts on the board that hold another version of this footprint."""
    return [c for c in board.components if c.footprint.name == footprint.name and c.footprint != footprint]


def outdated_symbols(sch: Schematic, symbol: SymbolDef) -> list[Symbol]:
    return [s for s in sch.symbols if s.symbol.name == symbol.name and s.symbol != symbol]


def replace_footprint(board: Board, ids: Collection[str], footprint: FootprintDef) -> Changes:
    """Give parts a footprint. Pads keep their nets by number; those that are gone lose them."""
    numbers = set(footprint.pad_numbers)
    changes: Changes = {}
    for comp in board.components:
        if comp.id in ids:
            nets = tuple((n, net) for n, net in comp.pad_nets if n in numbers)
            model = comp.model if comp.footprint.name == footprint.name else None
            changes[comp.id] = replace(comp, footprint=footprint, pad_nets=nets, model=model)
    return changes


def lost_pads(board: Board, ids: Collection[str], footprint: FootprintDef) -> list[str]:
    """Connected pads that the new footprint does not have."""
    numbers = set(footprint.pad_numbers)
    return [f"{c.ref}.{n}" for c in board.components if c.id in ids for n, _ in c.pad_nets if n not in numbers]


def name_footprint(sch: Schematic, ids: Collection[str], name: str) -> SheetChanges:
    """Name the footprint in the schematic too, so that the two sides stay in step."""
    return {s.id: replace(s, footprint=name) for s in sch.symbols if s.id in ids and s.footprint != name}


def replace_symbol(sch: Schematic, ids: Collection[str], symbol: SymbolDef) -> SheetChanges:
    pins = {p.number for p in symbol.pins}
    changes: SheetChanges = {}
    for part in sch.symbols:
        if part.id in ids:
            kept = tuple((pin, pad) for pin, pad in part.pin_map if pin in pins)
            footprint = part.footprint or (symbol.footprints[0] if symbol.footprints else None)
            value = symbol.value if symbol.power and part.value == part.symbol.value else part.value
            changes[part.id] = replace(part, symbol=symbol, pin_map=kept, footprint=footprint, value=value)
    return changes


def rewired_pins(sch: Schematic, changes: SheetChanges) -> list[str]:
    """Pins that would be connected to something else than before."""

    def partners(sheet: Schematic) -> dict[tuple[str, str], tuple[str, frozenset]]:
        found = {}
        for net in build_netlist(sheet).nets:
            keys = frozenset(p.key for p in net.pins) | frozenset((s.id, "") for s in net.power)
            for pin in net.pins:
                found[pin.key] = (pin.label, keys)
        return found

    after = Schematic({**sch.objects, **{k: v for k, v in changes.items() if v is not None}})
    old, new = partners(sch), partners(after)
    changed = [
        label
        for key, (label, keys) in old.items()
        if (len(keys) > 1 or key in new) and new.get(key, ("", None))[1] != keys
    ]
    return sorted(set(changed))
