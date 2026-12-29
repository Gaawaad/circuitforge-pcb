"""Electrical rules check for the schematic.

The check is deterministic and looks only at the drawing, the pin types of
the symbols and the footprint library. It cannot know whether a circuit
works, only whether it breaks one of the rules below.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from itertools import combinations

from .checks import Issue, Severity
from .geometry import Point
from .library import builtin_library
from .model import FootprintDef
from .netlist import Netlist, PinRef, SheetNet, build_netlist
from .schematic import ErcException, ErcSettings, NoConnect, PinType, Schematic, Symbol

OFF = "Off"
E, W = Severity.ERROR, Severity.WARNING


@dataclass(frozen=True, slots=True)
class Rule:
    id: str
    title: str
    severity: Severity


RULES = {
    r.id: r
    for r in (
        Rule("input-unconnected", "Input or supply pin is not connected", E),
        Rule("pin-unconnected", "Other pin is not connected", W),
        Rule("output-conflict", "Outputs are connected together", E),
        Rule("pin-conflict", "Pin types do not suit each other", W),
        Rule("power-short", "Different supplies are connected together", E),
        Rule("power-missing", "Supply pins without a supply", E),
        Rule("input-undriven", "Inputs that nothing drives", W),
        Rule("duplicate-reference", "Two parts have the same reference", E),
        Rule("not-annotated", "Part has no reference number", E),
        Rule("footprint-missing", "Part has no footprint", W),
        Rule("footprint-unknown", "Footprint is not in the library", E),
        Rule("pin-map-invalid", "Pins do not match the footprint's pads", E),
        Rule("pad-unused", "Footprint has pads without a pin", W),
        Rule("name-conflict", "One net has several names", W),
        Rule("name-case", "Names differ only in upper and lower case", W),
        Rule("label-single", "Label is used only once and joins nothing", W),
        Rule("wire-loose", "Wire end touches nothing", W),
        Rule("mark-floating", "Label, junction or no-connect mark touches nothing", W),
        Rule("no-connect-used", "Pin marked as not connected is connected", W),
    )
}

T = PinType
_DRIVERS = {T.OUTPUT, T.POWER_OUT}
_CONFLICTS: dict[frozenset[PinType], str] = {
    frozenset((T.OUTPUT,)): "output-conflict",
    frozenset((T.POWER_OUT,)): "output-conflict",
    frozenset((T.OUTPUT, T.POWER_OUT)): "output-conflict",
    frozenset((T.OUTPUT, T.TRI_STATE)): "pin-conflict",
    frozenset((T.OUTPUT, T.OPEN_COLLECTOR)): "pin-conflict",
    frozenset((T.OUTPUT, T.BIDIRECTIONAL)): "pin-conflict",
    frozenset((T.POWER_OUT, T.TRI_STATE)): "pin-conflict",
    frozenset((T.POWER_OUT, T.OPEN_COLLECTOR)): "pin-conflict",
    frozenset((T.POWER_OUT, T.BIDIRECTIONAL)): "pin-conflict",
}


def severity_of(settings: ErcSettings, rule: str) -> Severity | None:
    """Severity in force for a rule, or None when it is switched off."""
    chosen = dict(settings.severities).get(rule)
    if chosen == OFF:
        return None
    return Severity(chosen) if chosen else RULES[rule].severity


@dataclass(slots=True)
class ErcResult:
    issues: list[Issue]
    excluded: list[tuple[Issue, ErcException]]
    #: exceptions whose violation no longer exists
    unused: list[ErcException]


def run_erc(
    sch: Schematic, netlist: Netlist | None = None, footprints: dict[str, FootprintDef] | None = None
) -> ErcResult:
    net = netlist or build_netlist(sch)
    settings = sch.erc
    exceptions = {e.key: e for e in settings.exceptions}
    result = ErcResult([], [], [])
    seen: set[str] = set()
    for issue in _violations(sch, net, builtin_library() if footprints is None else footprints):
        if issue.key in seen:
            continue
        seen.add(issue.key)
        severity = severity_of(settings, issue.code)
        if severity is None:
            continue
        issue = replace(issue, severity=severity)
        if issue.key in exceptions:
            result.excluded.append((issue, exceptions[issue.key]))
        else:
            result.issues.append(issue)
    result.unused = [e for e in settings.exceptions if e.key not in seen]
    order = list(Severity)
    result.issues.sort(key=lambda i: order.index(i.severity))
    return result


def _issue(rule: str, text: str, objects: Iterable[str], at: Point | None, *key: str) -> Issue:
    """``key`` must identify the violation for as long as its cause exists."""
    ids = tuple(dict.fromkeys(objects))
    return Issue(RULES[rule].severity, rule, text, ids, at, "|".join((rule, *(key or sorted(ids)))))


def _violations(sch: Schematic, netlist: Netlist, library: dict[str, FootprintDef]) -> Iterable[Issue]:
    checks: tuple[Callable[[], Iterable[Issue]], ...] = (
        lambda: _pins(netlist),
        lambda: _names(netlist),
        lambda: _drawing(sch, netlist),
        lambda: _parts(sch, library),
    )
    for check in checks:
        yield from check()


def _name(ref: PinRef) -> str:
    return f"{ref.label} ({ref.pin.name})" if ref.pin.name else ref.label


def _key(ref: PinRef) -> str:
    return f"{ref.symbol.id}.{ref.pin.number}"


def _pins(netlist: Netlist) -> Iterable[Issue]:
    for net in netlist.nets:
        alone = len(net.pins) == 1 and not net.power
        for ref in net.pins:
            kind = ref.pin.type
            if net.marks:
                if len(net.pins) > 1 or net.power:
                    yield _issue(
                        "no-connect-used",
                        f"{_name(ref)} has a no-connect mark but is connected",
                        [ref.symbol.id, *net.marks],
                        ref.position,
                        _key(ref),
                    )
            elif kind is T.NOT_CONNECTED:
                if not alone:
                    yield _issue(
                        "no-connect-used",
                        f"{_name(ref)} must stay unconnected",
                        [ref.symbol.id],
                        ref.position,
                        _key(ref),
                    )
            elif alone and not net.labels:
                rule = "input-unconnected" if kind in (T.INPUT, T.POWER_IN) else "pin-unconnected"
                yield _issue(rule, f"{_name(ref)} is not connected", [ref.symbol.id], ref.position, _key(ref))
        yield from _conflicts(net)
        if alone or net.marks:
            continue
        types = {r.pin.type for r in net.pins}
        supplied = net.power or T.POWER_OUT in types
        needy = [r for r in net.pins if r.pin.type is T.POWER_IN]
        if needy and not supplied:
            names = ", ".join(_name(r) for r in needy[:4])
            yield _issue(
                "power-missing",
                f"{names} on net {net.name}: no power symbol or supply output",
                [r.symbol.id for r in needy],
                needy[0].position,
                *(_key(r) for r in needy),
            )
        if types == {T.INPUT} and not net.power:
            yield _issue(
                "input-undriven",
                f"Net {net.name} has only inputs: {', '.join(_name(r) for r in net.pins[:4])}",
                [r.symbol.id for r in net.pins],
                net.pins[0].position,
                *(_key(r) for r in net.pins),
            )


def _conflicts(net: SheetNet) -> Iterable[Issue]:
    for a, b in combinations(net.pins, 2):
        rule = _CONFLICTS.get(frozenset((a.pin.type, b.pin.type)))
        if rule is None or a.key == b.key:
            continue
        # Outputs of one device in parallel are common practice for its own supply pins.
        if a.symbol.id == b.symbol.id and a.pin.name == b.pin.name and a.pin.name:
            continue
        yield _issue(
            rule,
            f"{_name(a)}, {a.pin.type.value}, is connected to {_name(b)}, {b.pin.type.value}",
            [a.symbol.id, b.symbol.id],
            a.position,
            *sorted((_key(a), _key(b))),
        )


def _names(netlist: Netlist) -> Iterable[Issue]:
    for net in netlist.nets:
        supplies = sorted({s.value.casefold(): s.value for s in net.power}.values())
        if len(supplies) > 1:
            yield _issue(
                "power-short",
                f"Supplies {' and '.join(supplies)} are connected together",
                [s.id for s in net.power],
                net.power[0].position,
                *supplies,
            )
        spellings: dict[str, set[str]] = defaultdict(set)
        for name in net.names:
            spellings[name.casefold()].add(name)
        objects = [x.id for x in net.labels] + [s.id for s in net.power]
        at = net.labels[0].position if net.labels else None
        for same in spellings.values():
            if len(same) > 1:
                yield _issue(
                    "name-case", f"{' and '.join(sorted(same))} are treated as one name", objects, at, *sorted(same)
                )
        if len(spellings) > max(1, len(supplies)):
            yield _issue(
                "name-conflict",
                f"One net is called {', '.join(net.names)}; {net.name} is used",
                objects,
                at,
                *sorted(net.names),
            )
        if len(net.labels) == 1 and not net.power and len(net.pins) < 2:
            label = net.labels[0]
            yield _issue(
                "label-single", f"Label {label.text} is used only once and joins nothing", [label.id], label.position
            )


def _drawing(sch: Schematic, netlist: Netlist) -> Iterable[Issue]:
    for wire, end in netlist.loose_ends:
        yield _issue("wire-loose", "This wire end touches nothing", [wire], end, wire, f"{end[0]},{end[1]}")
    for key in netlist.floating:
        obj = sch.objects[key]
        name = {"Label": "label", "Junction": "junction", "NoConnect": "no-connect mark"}[type(obj).__name__]
        yield _issue("mark-floating", f"This {name} touches nothing", [key], obj.position)  # type: ignore[union-attr]
    # A mark on a bare wire says nothing about a pin.
    for net in netlist.nets:
        if net.marks and not net.pins:
            mark = sch.objects[net.marks[0]]
            assert isinstance(mark, NoConnect)
            if mark.id not in netlist.floating:
                yield _issue("mark-floating", "This no-connect mark is not on a pin", [mark.id], mark.position)


def _parts(sch: Schematic, library: dict[str, FootprintDef]) -> Iterable[Issue]:
    by_ref: dict[str, list[Symbol]] = defaultdict(list)
    for part in sch.parts:
        if not part.ref or not part.ref[-1].isdigit():
            yield _issue("not-annotated", f"{part.ref or part.symbol.name} has no number yet", [part.id], part.position)
        else:
            by_ref[part.ref.casefold()].append(part)
        yield from _footprint(part, library)
    for same in by_ref.values():
        if len(same) > 1:
            yield _issue(
                "duplicate-reference",
                f"{len(same)} parts are called {same[0].ref}",
                [s.id for s in same],
                same[1].position,
            )


def pin_map_problems(part: Symbol, footprint: FootprintDef) -> list[str]:
    """Why the part's pins do not fit the pads of the footprint."""
    pads = set(footprint.pad_numbers)
    problems = []
    used: dict[str, str] = {}
    for pin in dict.fromkeys(p.number for p in part.symbol.pins):
        pad = part.pad_for(pin)
        if pad not in pads:
            problems.append(f"pin {pin} needs pad {pad}, which {footprint.name} does not have")
        elif pad in used:
            problems.append(f"pins {used[pad]} and {pin} both use pad {pad}")
        else:
            used[pad] = pin
    return problems


def _footprint(part: Symbol, library: dict[str, FootprintDef]) -> Iterable[Issue]:
    if not part.footprint:
        yield _issue("footprint-missing", f"{part.ref} has no footprint", [part.id], part.position)
        return
    footprint = library.get(part.footprint)
    if footprint is None:
        yield _issue(
            "footprint-unknown",
            f"{part.ref}: footprint {part.footprint} is not in the library",
            [part.id],
            part.position,
            part.id,
            part.footprint,
        )
        return
    for problem in pin_map_problems(part, footprint):
        yield _issue(
            "pin-map-invalid", f"{part.ref}: {problem}", [part.id], part.position, part.id, footprint.name, problem
        )
    mapped = {part.pad_for(p.number) for p in part.symbol.pins}
    if spare := [n for n in footprint.pad_numbers if n not in mapped]:
        shown = ", ".join(spare[:6]) + (" …" if len(spare) > 6 else "")
        yield _issue(
            "pad-unused",
            f"{part.ref}: no pin uses pad {shown} of {footprint.name}",
            [part.id],
            part.position,
            part.id,
            footprint.name,
        )


__all__ = ["OFF", "RULES", "ErcResult", "Rule", "pin_map_problems", "run_erc", "severity_of"]
