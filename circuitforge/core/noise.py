"""Parts that disturb others, parts that are easily disturbed, and nets with fast signals.

A switching supply or a motor driver sends short pulses of current through a few
parts, and a microphone amplifier or a crystal nearby picks them up. Which parts
these are is guessed from their type and from what they are connected to, and the
user can correct it. Distances and lengths are rules of thumb, not a simulation.
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping, Sequence
from enum import StrEnum

from .layering import _SENSITIVE as QUIET_NETS
from .layering import Group, net_groups
from .model import Board, Component
from .ports import Port
from .symbols import is_ground
from .units import mm
from .widths import is_supply

ROOM = mm(10)  # wanted between a part that switches and one that is easily disturbed
PULL = 3.0  # how much more the length of a fast net counts when parts are placed
SWITCHED = 3.0  # the same for the net between a switching supply and its coil
SMALL = 4  # pads, up to which a part on a sensitive net belongs to that net alone


class Noise(StrEnum):
    NONE = "Neither"
    NOISY = "Makes noise"
    QUIET = "Sensitive"


_SWITCHER = re.compile(
    r"TPS(?:5|6[0-3])\d|LM25\d\d|LM26\d\d|XL\d{4}|(?:^|\W)MP\d{4}|MT3608|MC34063|AP\d{4}S?W|BUCK|BOOST|STEP-?(?:DOWN|UP)|SWITCHING"
)
_DRIVER = re.compile(r"TMC\d|DRV8|A49\d\d|L29[38]|ULN2\d|RELAY|MOTOR|SOLENOID|STEPPER")
_CRYSTAL = re.compile(r"CRYSTAL|OSCILLATOR|RESONATOR")
_ANALOG = re.compile(
    r"(?:^|\W)(?:LM(?:358|324|386|741|833)|TL0[678]\d|NE553\d|OPA\d|INA\d|MCP60\d|AD8\d|ADS1\d|HX711|TDA\d|MIC\d|ICS43|INMP)|"
    r"MICROPHONE|THERMOCOUPLE|ELECTRET"
)


def _words(comp: Component) -> str:
    return f"{comp.value} {comp.footprint.name} {comp.footprint.category}".upper()


def _is_plain(name: str) -> bool:
    """Whether a net is a signal, neither ground nor a supply."""
    return not is_ground(name.rpartition("/")[2].upper()) and not is_supply(name)


def switched_nets(board: Board) -> set[str]:
    """The nets between a switching supply and its coil, which jump between two voltages all the time."""
    on_net: dict[str, list[Component]] = defaultdict(list)
    for comp in board.components:
        for net in {n for _, n in comp.pad_nets}:
            on_net[net].append(comp)
    return {
        net
        for net, parts in on_net.items()
        if _is_plain(board.net_name(net))
        and any(_is_coil(c) for c in parts)
        and any(_SWITCHER.search(_words(c)) for c in parts if not _is_coil(c))
    }


def _is_coil(comp: Component) -> bool:
    return bool(re.match(r"L\d", comp.ref)) and not re.search(r"FERRITE|BEAD|OHM|Ω", _words(comp))


def guess_noise(board: Board) -> dict[str, Noise]:
    """The parts that make noise, and those that noise disturbs. All others are missing."""
    found: dict[str, Noise] = {}
    switched = switched_nets(board)
    crystals = {
        n for c in board.components if _CRYSTAL.search(_words(c)) for _, n in c.pad_nets if _is_plain(board.net_name(n))
    }
    quiet = crystals | {
        n.id for n in board.nets if _is_plain(n.name) and QUIET_NETS.search(n.name.rpartition("/")[2].upper())
    }
    for comp in board.components:
        if not comp.pad_nets:
            continue
        words, nets = _words(comp), {n for _, n in comp.pad_nets}
        if nets & switched or _DRIVER.search(words) or (_SWITCHER.search(words) and comp.ref[:1] == "U"):
            found[comp.id] = Noise.NOISY
        elif (
            _CRYSTAL.search(words)
            or _ANALOG.search(words)
            or (nets & quiet and len(comp.footprint.pads) <= SMALL and comp.ref[:1] in "RCLDQ")
        ):
            found[comp.id] = Noise.QUIET
    return found


def quiet_pairs(board: Board, noise: Mapping[str, Noise]) -> list[tuple[str, str, int]]:
    """Pairs of a noisy and a sensitive part that should keep a distance, and how much.

    Two that share a signal belong together, so they do not count."""
    parts = [c for c in board.components if c.id in noise]
    signals = {c.id: {n for _, n in c.pad_nets if _is_plain(board.net_name(n))} for c in parts}
    return [
        (a.id, b.id, ROOM)
        for a in parts
        if noise[a.id] is Noise.NOISY
        for b in parts
        if noise[b.id] is Noise.QUIET and not signals[a.id] & signals[b.id]
    ]


def guess_fast(board: Board, ports: Sequence[Port] = ()) -> set[str]:
    """Nets with fast signals, such as USB, Ethernet and clocks."""
    return {net for net, group in net_groups(board, ports).items() if group is Group.FAST}


def pulls(board: Board, fast: Collection[str], noise: Mapping[str, Noise]) -> dict[str, float]:
    """How much more some nets count than others while parts are placed."""
    found = dict.fromkeys(switched_nets(board), SWITCHED) if noise else {}
    return found | dict.fromkeys(fast, PULL)


def nets_named(board: Board, nets: Iterable[str]) -> str:
    """A few of their names."""
    names = sorted(board.net_name(n) for n in nets)
    return ", ".join(names[:3]) + (f" and {len(names) - 3} more" if len(names) > 3 else "")
