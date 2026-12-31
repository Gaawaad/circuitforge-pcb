"""Writes the circuit for ngspice, and remembers what each name in it stands for.

Every net and part gets a plain name of its own (n1, p1). So no text of the
design can be mistaken for a command, and messages can be translated back.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass, field

from ..core.model import natural_key
from ..core.netlist import Netlist, SheetNet, build_netlist
from ..core.quantity import format_quantity, parse_quantity
from ..core.schematic import PinType, Schematic, Symbol
from ..core.sheet_edits import GROUNDS
from ..core.simulation import Analysis, SimSettings
from .library import Library, ModelError, read_library
from .models import NoModel, Use, kind_of, model_for

MOST_POINTS = 200_000
LEAK = 1e12  # ohms from every net to ground, so that no net floats

PinKey = tuple[str, str]


@dataclass(frozen=True, slots=True)
class Problem:
    """Why the circuit cannot be calculated."""

    text: str
    symbol: str = ""  # id, when it is about one part
    net: str = ""


@dataclass(frozen=True, slots=True)
class Supply:
    net: str
    volts: float | None  # None when it is not known
    why: str  # where the voltage comes from
    set: bool = False  # by the user


@dataclass(slots=True)
class Deck:
    text: str = ""
    problems: list[Problem] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # what was assumed
    node_of: dict[PinKey, str] = field(default_factory=dict)  # pin -> SPICE node
    net_of: dict[str, str] = field(default_factory=dict)  # SPICE node -> name of the net
    meter_of: dict[PinKey, tuple[str, float]] = field(default_factory=dict)  # pin -> source that measures, and sign
    part_of: dict[str, str] = field(default_factory=dict)  # p1 -> R1
    used: dict[str, str] = field(default_factory=dict)  # part -> model
    supplies: list[Supply] = field(default_factory=list)
    analysis: Analysis = Analysis.OP


_VOLTS = re.compile(r"^([+-]?)(\d+)V(\d*)$|^([+-]?\d+(?:\.\d+)?)V?$", re.IGNORECASE)


def voltage_in(name: str) -> float | None:
    """The voltage that a supply name such as +3V3 or 12V states."""
    match = _VOLTS.match(name.strip())
    if not match:
        return None
    if match[2]:
        return float(f"{match[1]}{match[2]}.{match[3] or 0}")
    return float(match[4]) if re.search(r"[vV+-]", name) else None


def is_ground(net: SheetNet) -> bool:
    return any(n.upper() in GROUNDS for n in net.names)


def find_supplies(netlist: Netlist, settings: SimSettings) -> list[Supply]:
    """The nets that need a voltage from outside, with what is known about it."""
    given = {name.casefold(): (name, volts) for name, volts in settings.supplies}
    found: list[Supply] = []
    for net in netlist.nets:
        if is_ground(net) or not net.pins:
            continue
        own = next((given.pop(n.casefold()) for n in (net.names or [net.name]) if n.casefold() in given), None)
        if own:
            if own[1] is not None:
                found.append(Supply(net.name, own[1], "you set it", True))
            continue
        if not net.power:
            continue
        kinds = {kind_of(p.symbol.symbol) for p in net.pins}
        if kinds & {"vsource"} or any(p.pin.type is PinType.POWER_OUT for p in net.pins):
            continue  # it is driven inside the circuit
        volts = next((v for n in net.names if (v := voltage_in(n)) is not None), None)
        if volts is not None:
            found.append(Supply(net.name, volts, "from its name"))
            continue
        volts, why = None, "not known"
        for ref in net.pins:
            if kind_of(ref.symbol.symbol) != "connector" or not ref.symbol.value:
                continue
            others = (netlist.by_pin.get((ref.symbol.id, p.number)) for p in ref.symbol.symbol.pins)
            if any(n is not None and is_ground(n) for n in others):
                try:
                    volts, why = parse_quantity(ref.symbol.value, "V"), f"from {ref.symbol.ref}"
                except ValueError:
                    continue
                if not re.search(r"\d\s*V", ref.symbol.value, re.IGNORECASE):
                    volts, why = None, "not known"
        found.append(Supply(net.name, volts, why))
    return sorted(found, key=lambda s: natural_key(s.net))


def build_deck(
    sheet: Schematic, settings: SimSettings, netlist: Netlist | None = None, library: Library | None = None
) -> Deck:
    """The circuit as text for ngspice. Only usable when there are no problems."""
    netlist = netlist or build_netlist(sheet)
    deck = Deck(analysis=settings.analysis)
    if library is None:
        try:
            library = read_library(settings.models)
        except ModelError as exc:
            deck.problems.append(Problem(f"The added models cannot be used. {exc}"))
            return deck
    parts = [p for p in sheet.parts if p.symbol.pins]
    if not parts:
        deck.problems.append(Problem("The schematic has no parts yet"))
        return deck

    grounds = [n for n in netlist.nets if is_ground(n) and n.pins]
    if not grounds:
        deck.problems.append(Problem("The circuit has no ground. Place a GND symbol, which is where 0 V is"))
    elif len(grounds) > 1:
        deck.notes.append(f"{' and '.join(n.name for n in grounds)} are joined, because both count as 0 V")
    names: dict[int, str] = {id(n): "0" for n in grounds}
    deck.net_of["0"] = grounds[0].name if grounds else "GND"
    for net in netlist.nets:
        if net.pins and id(net) not in names:
            names[id(net)] = f"n{len(deck.net_of)}"
            deck.net_of[names[id(net)]] = net.name
    for part in parts:
        for pin in part.symbol.pins:
            if found := netlist.by_pin.get((part.id, pin.number)):
                deck.node_of[part.id, pin.number] = names[id(found)]

    lines = _parts(deck, parts, library)
    lines += _supplies(deck, netlist, settings, names)
    driven = deck.supplies or any(kind_of(p.symbol) in ("vsource", "isource") for p in parts)
    if grounds and not driven and not library.models:
        said = "Nothing supplies this circuit. Place a power symbol such as +5V on its supply, or a voltage source"
        deck.problems.append(Problem(said))
    analysis, source = _analysis(deck, parts, settings)
    if source and settings.analysis is Analysis.AC:
        lines = [f"{line} AC 1" if line.split(" ")[0] == source else line for line in lines]
    _floating(deck, netlist, parts)
    saved = [f"v({n})" for n in deck.net_of if n != "0"] + [f"i({m})" for m, _ in deck.meter_of.values()]
    text = ["* CircuitForge", *lines]
    text += [f".options rshunt={LEAK:g} temp={settings.temperature!r}"]
    text += [f".save {' '.join(saved[k : k + 20])}" for k in range(0, len(saved), 20)]
    deck.text = "\n".join([*text, analysis, ".end", ""])
    return deck


def _parts(deck: Deck, parts: Iterable[Symbol], library: Library) -> list[str]:
    lines: list[str] = []
    models: dict[str, str] = {}
    for number, part in enumerate(parts, 1):
        name = f"p{number}"
        deck.part_of[name] = part.ref
        if part.value.strip().upper() in ("DNP", "DNF", "NC", "NM"):
            deck.notes.append(f"{part.ref} is left out, because its value says that it is not fitted")
            continue
        try:
            use: Use = model_for(part, library)
        except NoModel as exc:
            deck.problems.append(Problem(str(exc), part.id))
            continue
        deck.used[part.ref] = use.title
        if use.note:
            deck.notes.append(use.note)
        models |= use.models
        pins = [p.number for p in part.symbol.pins]
        inner = {p: f"{name}x{k}" for k, p in enumerate(pins)}
        made = use.lines(name, inner)
        if not made:
            continue
        # Voltage sources of 0 V measure the current into each pin. Two pins need one.
        metered = pins[:1] if len(pins) == 2 else pins
        for k, pin in enumerate(pins):
            node = deck.node_of[part.id, pin]
            if pin in metered:
                meter = f"vm{name}x{k}"
                lines.append(f"{meter} {node} {inner[pin]} 0")
                deck.meter_of[part.id, pin] = (meter, 1.0)
            else:
                made = [re.sub(rf"\b{inner[pin]}\b", node, line) for line in made]
                deck.meter_of[part.id, pin] = (f"vm{name}x0", -1.0)
        lines += made
    return lines + list(models.values())


def _supplies(deck: Deck, netlist: Netlist, settings: SimSettings, names: dict[int, str]) -> list[str]:
    deck.supplies = find_supplies(netlist, settings)
    lines = []
    rise = min(1e-6, settings.duration / 1000)
    for number, supply in enumerate(deck.supplies, 1):
        net = next(n for n in netlist.nets if n.name == supply.net)
        if supply.volts is None:
            deck.problems.append(
                Problem(f"How many volts does {supply.net} have? Enter it under Supplies", net=supply.net)
            )
            continue
        volts = float(supply.volts)
        ramp = settings.power_on and settings.analysis is Analysis.TRAN
        shape = f"DC 0 PWL(0 0 {rise!r} {volts!r})" if ramp else f"DC {volts!r}"
        lines.append(f"vs{number} {names[id(net)]} 0 {shape}")
        if not supply.set:
            deck.notes.append(f"{supply.net} is supplied with {format_quantity(volts, 'V')} ({supply.why})")
    return lines


def sweepable(deck: Deck, parts: Iterable[Symbol]) -> dict[str, tuple[str, str]]:
    """What a sweep can vary: key for the settings -> (name of the source in the deck, label)."""
    numbers = {ref: name for name, ref in deck.part_of.items()}
    found = {}
    for part in parts:
        kind = kind_of(part.symbol)
        if kind in ("vsource", "isource") and part.ref in numbers:
            letter = "V" if kind == "vsource" else "I"
            found[part.id] = (f"{letter}{numbers[part.ref]}", part.ref)
    for number, supply in enumerate(deck.supplies, 1):
        found[f"net:{supply.net}"] = (f"vs{number}", f"Supply {supply.net}")
    return found


def _analysis(deck: Deck, parts: list[Symbol], settings: SimSettings) -> tuple[str, str]:
    """The line that starts the calculation, and the source that it varies."""

    def refuse(text: str) -> tuple[str, str]:
        deck.problems.append(Problem(text))
        return "", ""

    if settings.analysis is Analysis.OP:
        return ".op", ""
    if settings.analysis is Analysis.TRAN:
        if not 1e-12 <= settings.duration <= 1e6:
            return refuse("The duration must be between 1 ps and 1,000,000 s")
        step = settings.step or settings.duration / 4000
        if settings.duration / step > MOST_POINTS:
            return refuse(
                f"The time step is too short for this duration. Use {format_quantity(settings.duration / MOST_POINTS, 's')} or more"
            )
        return f".tran {step!r} {settings.duration!r} 0 {step!r}", ""
    options = sweepable(deck, parts)
    chosen = settings.source if settings.source in options else next(iter(options), "")
    if not chosen:
        return refuse("This needs a source to vary. Place a voltage source from the Simulation symbols")
    if settings.source and chosen != settings.source:
        return refuse("The source that was chosen for this is no longer in the schematic. Choose another one")
    source, label = options[chosen]
    if settings.analysis is Analysis.DC:
        if settings.dc_start == settings.dc_stop or settings.dc_step == 0:
            return refuse("The sweep needs different start and end values, and a step")
        step = abs(settings.dc_step) * (1 if settings.dc_stop > settings.dc_start else -1)
        if (settings.dc_stop - settings.dc_start) / step > MOST_POINTS:
            return refuse("The sweep has too many steps. Use a larger step")
        deck.notes.append(f"{label} is varied")
        return f".dc {source} {settings.dc_start!r} {settings.dc_stop!r} {step!r}", source
    if not 0 < settings.ac_start < settings.ac_stop <= 1e12:
        return refuse("The end frequency must be above the start frequency, and both above zero")
    if not 1 <= settings.ac_points <= 1000:
        return refuse("Between 1 and 1000 points for each decade are possible")
    deck.notes.append(f"{label} is the input with an amplitude of 1, so every result is relative to it")
    return f".ac dec {int(settings.ac_points)} {settings.ac_start!r} {settings.ac_stop!r}", source


def _floating(deck: Deck, netlist: Netlist, parts: list[Symbol]) -> None:
    """Nets that direct current cannot reach have no voltage that follows from the circuit."""
    joined: dict[str, set[str]] = {}
    for part in parts:
        kind = kind_of(part.symbol)
        if kind in ("c", "connector", "isource") or part.ref not in deck.used or deck.used[part.ref] == "left out":
            continue
        nodes = [deck.node_of[part.id, p.number] for p in part.symbol.pins]
        for a in nodes:
            joined.setdefault(a, set()).update(nodes)
    seen, todo = {"0"}, ["0"]
    supplied = {s.net for s in deck.supplies}
    for node, name in deck.net_of.items():
        if name in supplied:
            seen.add(node)
            todo.append(node)
    while todo:
        for other in joined.get(todo.pop(), ()):
            if other not in seen:
                seen.add(other)
                todo.append(other)
    used = {n.name for n in netlist.nets if len(n.pins) > 1}
    lost = [name for node, name in deck.net_of.items() if node not in seen and name in used]
    if lost:
        names = ", ".join(lost[:5]) + (f" and {len(lost) - 5} more" if len(lost) > 5 else "")
        verb = "has" if len(lost) == 1 else "have"
        deck.notes.append(f"{names} {verb} no path for direct current to ground, so the voltage there means little")
