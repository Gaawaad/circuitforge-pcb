"""Looks up which capacitors serve the supply pins of each circuit, and how far away they are.

It reports facts about the design. Whether a circuit needs more is in its datasheet.
"""

from __future__ import annotations

from dataclasses import dataclass

from .geometry import dist
from .model import Board, Component, natural_key
from .netlist import SheetNet, build_netlist
from .quantity import has_prefix_or_unit, parse_quantity
from .schematic import PinType, Schematic, Symbol
from .sheet_edits import GROUNDS

SUPPLY_NAMES = ("VCC", "VDD", "V+", "AVCC", "AVDD", "DVDD", "VIN", "IN", "VDDA", "VDDIO", "VBAT")
NEAR = 5_000_000  # farther away than this, a small capacitor does little


@dataclass(frozen=True, slots=True)
class SupplyPin:
    circuit: str  # reference
    pin: str
    net: str
    capacitors: tuple[tuple[str, str, float | None], ...]  # reference, value, distance in nm on the PCB
    symbol: str  # id

    @property
    def closest(self) -> float | None:
        return min((d for _, _, d in self.capacitors if d is not None), default=None)


def is_capacitor(part: Symbol) -> bool:
    return len(part.symbol.pins) == 2 and part.symbol.prefix.upper() in ("C", "CP")


def is_ground(net: SheetNet) -> bool:
    return any(n.upper() in GROUNDS for n in net.names)


def supply_pins(sheet: Schematic, board: Board | None = None) -> list[SupplyPin]:
    netlist = build_netlist(sheet)
    placed = {c.symbol: c for c in board.components if c.symbol} if board else {}
    found = []
    for part in sheet.parts:
        if len(part.symbol.pins) < 3:
            continue
        for pin in part.symbol.pins:
            net = netlist.by_pin.get((part.id, pin.number))
            supply = pin.type is PinType.POWER_IN or pin.name.upper() in SUPPLY_NAMES
            if not supply or net is None or is_ground(net) or len(net.pins) + len(net.power) + len(net.labels) < 2:
                continue
            caps = []
            for ref in net.pins:
                cap = ref.symbol
                if not is_capacitor(cap):
                    continue
                other = next(p for p in cap.symbol.pins if p.number != ref.pin.number)
                far = netlist.by_pin.get((cap.id, other.number))
                if far is not None and is_ground(far):
                    gap = _gap(
                        board,
                        placed.get(part.id),
                        part.pad_for(pin.number),
                        placed.get(cap.id),
                        cap.pad_for(ref.pin.number),
                    )
                    caps.append((cap.ref, cap.value, gap))
            caps.sort(key=lambda c: (c[2] is None, c[2] or 0, natural_key(c[0])))
            found.append(SupplyPin(part.ref, pin.number, net.name, tuple(caps), part.id))
    return found


def _gap(board: Board | None, a: Component | None, pad_a: str, b: Component | None, pad_b: str) -> float | None:
    if board is None or a is None or b is None:
        return None
    ends = [p.center for p in board.pads(a) if p.number == pad_a]
    others = [p.center for p in board.pads(b) if p.number == pad_b]
    return min((dist(p, q) for p in ends for q in others), default=None)


def advice(pin: SupplyPin) -> tuple[str, bool]:
    """What stands out at a supply pin, and whether it deserves attention."""
    if not pin.capacitors:
        return "No capacitor to ground on this supply", True
    small = []
    for ref, value, gap in pin.capacitors:
        try:
            size = parse_quantity(value, "F") if has_prefix_or_unit(value) else None
        except ValueError:
            size = None
        if size is not None and size <= 1.01e-6:
            small.append((ref, gap))
    if not small:
        return "No small capacitor of 1 µF or less, which is what works at high frequencies", True
    gaps = [g for _, g in small if g is not None]
    if gaps and min(gaps) > NEAR:
        return f"The closest small capacitor is {min(gaps) / 1e6:.1f} mm away. Closer than 5 mm is better", True
    return "Good", False
