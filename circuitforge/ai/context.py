"""Turns the relevant part of a design into plain data for the assistant.

Only what is needed is included, always in the same readable form, so that the
user can look at exactly what would be sent. File names, the title and the
author never are.
"""

from __future__ import annotations

import json
import re
from collections import Counter, defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any

from ..core.checks import CheckResult, Issue, Rule
from ..core.connectivity import Connectivity, analyse
from ..core.drc import reach_for, run_drc
from ..core.drc_rules import RULES as BOARD_RULES
from ..core.erc import RULES as SHEET_RULES
from ..core.erc import run_erc
from ..core.geometry import Point, bbox_of, dist
from ..core.library import footprint_library
from ..core.model import Board, Component, Net, Trace, Via, Zone, natural_key, short_text
from ..core.netlist import Netlist, build_netlist
from ..core.part_search import mentioned, wishes
from ..core.rules import LIMIT_LABELS, NET_LIMITS
from ..core.schematic import Schematic, Symbol, SymbolDef
from ..core.symbols import symbol_library
from ..core.widths import best_width, is_supply
from ..core.zones import zone_names

#: Words for kinds of things, which are not names of anything in a design.
_GENERAL = re.compile(
    r"(?:the |all |some |copper |ground |power |supply |board |unconnected |floating )*"
    r"(?:zones?|planes?|pours?|copper|traces?|tracks?|vias?|pads?|pins?|nets?|parts?|components?|board|pcb|outline|corners?|cut-?outs?|slots?|"
    r"schematic|circuit|layout|silkscreen|(?:top|bottom|inner)(?: copper)?(?: layer)?)"
)


class Scope(StrEnum):
    AUTO = "auto"
    SELECTION = "selection"
    SCHEMATIC = "schematic"
    BOARD = "board"
    ALL = "all"


@dataclass(slots=True)
class Design:
    """The open project as the assistant may see it."""

    board: Board
    schematic: Schematic
    selected_parts: set[str] = field(default_factory=set)  # references
    selected_nets: set[str] = field(default_factory=set)  # names
    selected_objects: set[str] = field(default_factory=set)  # ids of everything selected, on the active side
    conn: Connectivity | None = None
    drc: CheckResult | None = None
    erc: CheckResult | None = None
    netlist: Netlist | None = None

    def complete(self) -> Design:
        """Work out whatever was not handed over."""
        if self.conn is None:
            self.conn = analyse(self.board, reach_for(self.board))
        if self.drc is None:
            self.drc = run_drc(self.board, self.conn)
        if self.netlist is None:
            self.netlist = build_netlist(self.schematic)
        if self.erc is None:
            self.erc = run_erc(self.schematic, self.netlist, self.board.footprints | footprint_library())
        return self


@dataclass(frozen=True, slots=True)
class Target:
    """Something in the design that an answer can point at."""

    kind: str  # "part", "net", "zone" or "problem"
    name: str
    issue: Issue | None = None
    on_board: bool = True
    object: str = ""  # the id of a zone


@dataclass(slots=True)
class Context:
    data: dict[str, Any]
    targets: dict[str, Target]
    left_out: list[str]
    selected_parts: list[str] = field(default_factory=list)
    selected: frozenset[str] = frozenset()  # object ids

    @property
    def text(self) -> str:
        return _dump(self.data)

    @property
    def summary(self) -> str:
        """What is in it, for people."""
        counts = [
            (len(self.data.get("parts", ())), "part"),
            (len(self.data.get("nets", ())), "net"),
            (len(self.data.get("traces", ())), "trace"),
            (len(self.data.get("problems", ())), "reported problem"),
        ]
        said = [f"{n} {noun}{'' if n == 1 else 's'}" for n, noun in counts if n]
        return ", ".join(said) or "no design data"

    def shorter(self, limit: int) -> Context:
        """The same with fewer details, for a service that takes less."""
        data = json.loads(self.text)
        left_out = [*self.left_out, *(w for w in _shorten(data, limit) if w not in self.left_out)]
        data["left_out"] = left_out
        return Context(data, self.targets, left_out, self.selected_parts, self.selected)

    def find(self, name: str) -> Target | None:
        folded = name.strip().strip("“”\"'`").casefold()
        if zone := re.fullmatch(r"(?:copper )?zone[ _#]*(\d+)", folded):
            return self.targets.get(f"zone{zone[1]}")
        for prefix in ("", "net ", "part ", "problem ", "pin ", "pad "):
            if folded.startswith(prefix) and (found := self.targets.get(folded.removeprefix(prefix))):
                return found
        # "U1.4" and "U1 pin 4" belong to U1.
        head = folded.replace(".", " ").split(" ")[0]
        found = self.targets.get(head)
        return found if found and found.kind == "part" and head != folded else None

    def is_general(self, name: str) -> bool:
        """Whether a name only says what kind of thing is meant, such as "zones"."""
        return bool(_GENERAL.fullmatch(name.strip().casefold()))

    def objects(self, name: str) -> frozenset[str]:
        """Ids of the zones that a text lists, of the objects a problem is about, or of what is selected."""
        if name.strip().casefold() in ("selected", "selection", "the selection", "selected objects"):
            return self.selected
        found: set[str] = set()
        for part in re.split(r"\s*[,;]\s*|\s+and\s+", name.strip()):
            target = self.find(part)
            if target is None or not (target.object or target.issue):
                return frozenset()
            found |= {target.object} if target.object else set(target.issue.objects if target.issue else ())
        return frozenset(found)


def issue_ids(design: Design) -> dict[str, tuple[Issue, Rule, bool]]:
    """Short names for the problems both checks report: ERC1 for the schematic, DRC1 for the board."""
    assert design.erc and design.drc
    found = {f"ERC{n}": (i, SHEET_RULES[i.code], False) for n, i in enumerate(design.erc.issues, 1)}
    found |= {f"DRC{n}": (i, BOARD_RULES[i.code], True) for n, i in enumerate(design.drc.issues, 1)}
    return found


def build_context(
    design: Design,
    scope: Scope,
    limit: int,
    focus: Issue | Sequence[Issue] | None = None,
    adding: bool = True,
    asked: str = "",
) -> Context:
    """Collect the data for ``scope``, or for what surrounds some problems, in at most about ``limit`` characters.

    ``adding`` includes what new parts can be made of, also real parts whose numbers are in the question ``asked``."""
    problems = [focus] if isinstance(focus, Issue) else list(focus or ())
    design.complete()
    view = _View(design)
    if problems:
        around = [view.around(p) for p in problems]
        refs, nets = set().union(*(r for r, _ in around)), set().union(*(n for _, n in around))
        geometry, sheet = any(p.code in BOARD_RULES for p in problems), any(p.code in SHEET_RULES for p in problems)
    elif scope is Scope.SELECTION or (scope is Scope.AUTO and (design.selected_parts or design.selected_nets)):
        refs, nets = view.with_neighbours(design.selected_parts, design.selected_nets)
        geometry = sheet = True
    else:
        refs, nets = set(view.refs), set(view.nets)
        geometry = scope in (Scope.BOARD, Scope.ALL)
        sheet = scope is not Scope.BOARD
    whole = refs >= set(view.refs)
    data: dict[str, Any] = {"units": "mm, degrees; x grows right, y grows up"}
    if design.selected_parts or design.selected_nets:
        data["selected"] = sorted(design.selected_parts | design.selected_nets, key=natural_key)
    if copper := view.selected_copper():
        data["selected_copper"] = copper
    if not whole:
        data["note"] = f"This is a part of the design, which has {len(view.refs)} parts and {len(view.nets)} nets."
    if scope is not Scope.SCHEMATIC or problems:
        data["board"] = view.board_facts()
        data["rules"] = view.rules(nets)
    data["parts"] = [view.part(r, place=scope is not Scope.SCHEMATIC, sheet=sheet) for r in view.refs if r in refs]
    data["nets"] = {n: view.net(n, geometry or scope is Scope.AUTO, refs) for n in view.nets if n in nets}
    if geometry:
        data["traces"] = view.traces(nets)
    data["problems"] = view.problems(refs, nets, whole, scope, {p.key for p in problems})
    if adding and scope is not Scope.BOARD:
        data["symbols_to_add"] = _symbols(_wanted(asked))
        data["footprints"] = _together(footprint_library())
    left_out = _shorten(data, limit)
    if left_out:
        data["left_out"] = left_out
    parts = sorted(design.selected_parts, key=natural_key)
    return Context(data, view.targets(), left_out, parts, frozenset(design.selected_objects))


def _together(names: Iterable[str]) -> str:
    """Names with the same beginning are written together, such as "R_{0603,0805}", because space is scarce."""
    groups: dict[str, list[str]] = {}
    for name in names:
        match = re.match(r"[A-Za-z]+[-_]", name)
        groups.setdefault(match[0] if match else "", []).append(name[match.end() if match else 0 :])
    rows = []
    for front, ends in groups.items():
        tails = {e.rpartition("_")[2] for e in ends}
        tail = f"_{tails.pop()}" if len(tails) == 1 and all("_" in e for e in ends) else ""
        some = [e.removesuffix(tail) for e in ends]
        rows.append(
            f"{front}{{{','.join(some)}}}{tail}" if len(ends) > 1 and front else ", ".join(front + e for e in ends)
        )
    return ", ".join(rows)


def _wanted(asked: str) -> list[SymbolDef]:
    """Parts that a question names, by their number or by what they do."""
    return [*mentioned(asked), *(r.symbol() for _, near in wishes(asked) for r in near[:2])][:8]


def _symbols(more: Sequence[SymbolDef] = ()) -> str:
    """What add_part can use, for example "Diode, LED(1 K, 2 A)". Parts with the same pins stand together."""
    wanted = {s.name: s for s in more}
    groups: dict[str, list[str]] = {}
    for name, symbol in (wanted | symbol_library()).items():
        if not symbol.power and not symbol.virtual and not name.startswith("IC_"):
            ordered = sorted(symbol.pins, key=lambda p: natural_key(p.number))
            pins = [p.number if p.name in ("", p.number) else f"{p.number} {p.name}" for p in ordered]
            if pins == [str(n) for n in range(1, len(pins) + 1)]:
                text = f"1-{len(pins)}"
            else:
                text = ", ".join(pins) if len(pins) <= 8 or name in wanted else f"{len(pins)} pins"
            groups.setdefault(text, []).append(name)
    return "; ".join(f"{', '.join(names)}({pins})" for pins, names in groups.items())


def _dump(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"))


def _mm(nm: float) -> float:
    return round(nm / 1e6, 3)


def _at(p: Point) -> list[float]:
    return [_mm(p[0]), _mm(p[1])]


def _shorten(data: dict[str, Any], limit: int) -> list[str]:
    """Leave out details, the least important first, until the rest fits. Says what is missing."""
    left_out: list[str] = []

    def fits() -> bool:
        return len(_dump(data)) <= limit

    def drop_keys(items: Iterable[dict[str, Any]], *keys: str) -> None:
        for item in items:
            for key in keys:
                item.pop(key, None)

    def cut(key: str, noun: str, least: int) -> None:
        values = data.get(key)
        if not values:
            return
        keep, total = len(values), len(values)
        rows = list(values.items()) if isinstance(values, dict) else list(values)
        while keep > least and not fits():
            keep = max(least, keep * 3 // 4)
            data[key] = dict(rows[:keep]) if isinstance(values, dict) else rows[:keep]
        if keep < total:
            left_out.append(f"{total - keep} of {total} {noun}")

    steps: list[tuple[Callable[[], None], str]] = [
        (lambda: data.pop("footprints", None), "the names of footprints"),
        (lambda: drop_keys(data["parts"], "on_sheet"), "where symbols are on the sheet"),
        (lambda: data.pop("symbols_to_add", None), "the names of parts that can be added"),
        (lambda: data.pop("traces", None), "the path of each trace"),
        (lambda: drop_keys(data["parts"], "properties", "size"), "sizes and extra properties of parts"),
        (lambda: drop_keys(data["nets"].values(), "limits", "length", "vias"), "lengths and limits of nets"),
    ]
    for action, what in steps:
        if fits():
            return left_out
        before = len(_dump(data))
        action()
        if len(_dump(data)) < before:
            left_out.append(what)
    cut("problems", "reported problems", 10)
    cut("nets", "nets", 10)
    cut("parts", "parts", 5)
    cut("problems", "further reported problems", 1)
    return left_out


class _View:
    def __init__(self, design: Design) -> None:
        self.design, self.board = design, design.board
        self.symbols: dict[str, Symbol] = {s.ref: s for s in design.schematic.parts}
        self.parts: dict[str, Component] = {c.ref: c for c in self.board.components}
        self.refs = sorted({*self.symbols, *self.parts}, key=natural_key)
        assert design.netlist
        self.sheet_nets = {n.name: n for n in design.netlist.nets if n.name and (len(n.pins) > 1 or n.named)}
        self.board_nets: dict[str, Net] = {n.name: n for n in self.board.nets}
        self.nets = sorted({*self.sheet_nets, *self.board_nets}, key=natural_key)
        self.ids = issue_ids(design)
        self.pads: dict[str, list[str]] = defaultdict(list)  # net name -> "U1.4"
        for pad in self.board.all_pads():
            if pad.net:
                self.pads[self.board.net_name(pad.net)].append(pad.label)
        for name, net in self.sheet_nets.items():
            self.pads[name] += [p.label for p in net.pins]
        for name, labels in self.pads.items():
            self.pads[name] = sorted(set(labels), key=natural_key)
        self.copper: dict[str, list[Trace | Via | Zone]] = defaultdict(list)
        copper: list[Trace | Via | Zone] = [*self.board.traces, *self.board.vias, *self.board.zones]
        for obj in copper:
            self.copper[self.board.net_name(obj.net)].append(obj)

    # -- choosing ---------------------------------------------------------

    def nets_of(self, ref: str) -> set[str]:
        return {n for n, pads in self.pads.items() if any(p.rpartition(".")[0] == ref for p in pads)}

    def parts_on(self, net: str) -> set[str]:
        return {p.rpartition(".")[0] for p in self.pads.get(net, ())}

    def with_neighbours(self, refs: set[str], nets: set[str]) -> tuple[set[str], set[str]]:
        """The chosen things, their nets, and the parts those lead to. Large nets such as ground lead nowhere."""
        nets = set(nets)
        for ref in refs:
            nets |= self.nets_of(ref)
        found = set(refs)
        for net in nets:
            on = self.parts_on(net)
            if len(on) <= 8:
                found |= on
        return found, nets

    def around(self, issue: Issue) -> tuple[set[str], set[str]]:
        refs, nets = set(), set()
        for key in issue.objects:
            obj = self.board.objects.get(key) or self.design.schematic.objects.get(key)
            if isinstance(obj, (Component, Symbol)) and obj.ref:
                refs.add(obj.ref)
            elif isinstance(obj, Net):
                nets.add(obj.name)
            elif isinstance(obj, (Trace, Via, Zone)) and obj.net:
                nets.add(self.board.net_name(obj.net))
            elif obj and self.design.netlist and (net := self.design.netlist.by_object.get(key)) and net.name:
                nets.add(net.name)
        return self.with_neighbours(refs, nets)

    # -- describing -------------------------------------------------------

    def board_facts(self) -> dict[str, Any]:
        board = self.board
        # For example "in1 (GND)": what an answer calls the layer, and its name.
        named = dict(zip(board.layers[1:-1], board.stack.inner, strict=True))
        layers = [f"{x.value} ({named[x]})" if named.get(x) else x.value for x in board.layers]
        facts: dict[str, Any] = {"copper_layers": layers, "thickness": _mm(self.board.output.thickness)}
        if board.outline:
            x0, y0, x1, y1 = bbox_of(board.outline.points)
            facts["from"], facts["to"] = _at((x0, y0)), _at((x1, y1))
            if not board.outline.is_rectangle and len(board.outline.corners) <= 60:
                facts["corners"] = [_at(p) for p in board.outline.corners]
            if board.outline.radii:
                facts["corner_radius"] = _mm(max(board.outline.radii))
            if board.cutouts:
                boxes = [bbox_of(c.points) for c in board.cutouts[:40]]
                facts["cutouts"] = [{"from": _at(b[:2]), "to": _at(b[2:])} for b in boxes]
        else:
            facts["outline"] = "not drawn yet"
        if texts := board.texts:
            facts["texts"] = [
                {"text": short_text(t.text, 60), "layer": t.side.value, "at": _at(t.position), "height": _mm(t.height)}
                for t in texts[:40]
            ]
        if zones := board.zones:
            facts["zones"] = [self._zone(name, z) for name, z in zip(zone_names(board), zones, strict=True)]
        return facts

    def _zone(self, name: str, zone: Zone) -> dict[str, Any]:
        x0, y0, x1, y1 = bbox_of(zone.points)
        net = self.board.net_name(zone.net) if zone.net else "no net"
        found: dict[str, Any] = {
            "id": name,
            "net": net,
            "layer": zone.layer.value,
            "from": _at((x0, y0)),
            "to": _at((x1, y1)),
        }
        if zone.priority:
            found["priority"] = zone.priority
        return found

    def selected_copper(self) -> list[str]:
        """For example "zone2" or "3 traces of GND"."""
        names = {key: name for name, key in zone_names(self.board).items()}
        found: list[str] = []
        counts: Counter[tuple[str, str]] = Counter()
        for key in sorted(self.design.selected_objects):
            obj = self.board.objects.get(key)
            if isinstance(obj, Zone):
                found.append(names[key])
            elif isinstance(obj, (Trace, Via)):
                kind = "trace" if isinstance(obj, Trace) else "via"
                counts[kind, self.board.net_name(obj.net) if obj.net else "no net"] += 1
        found += [f"{n} {kind}{'' if n == 1 else 's'} of {net}" for (kind, net), n in sorted(counts.items())]
        return sorted(found, key=natural_key)

    def rules(self, nets: set[str]) -> dict[str, Any]:
        rules = self.board.rules
        found: dict[str, Any] = {LIMIT_LABELS[k]: _mm(getattr(rules.limits, k)) for k in LIMIT_LABELS}
        used = {n.net_class for name, n in self.board_nets.items() if name in nets}
        if classes := [c for c in rules.classes if c.id in used]:
            found["net_classes"] = {c.name: self._limits(c.limits) for c in classes}
        groups = {g.name: [n.name for n in self.board.nets if n.length_group == g.id] for g in rules.length_groups}
        if groups := {name: members for name, members in groups.items() if nets.intersection(members)}:
            found["length_groups"] = groups
        names = {p.name: [self.board.net_name(n) for n in p.nets] for p in rules.pairs}
        pairs = [p for p in rules.pairs if nets.intersection(names[p.name])]
        if pairs:
            found["differential_pairs"] = [
                {
                    "name": p.name,
                    "positive": names[p.name][0],
                    "negative": names[p.name][1],
                    "width": _mm(p.width),
                    "gap": _mm(p.gap),
                    **({"impedance": p.impedance} if p.impedance else {}),
                }
                for p in pairs
            ]
        return found

    @staticmethod
    def _limits(limits: Any) -> dict[str, float]:
        return {LIMIT_LABELS[k]: _mm(v) for k in NET_LIMITS if (v := getattr(limits, k)) is not None}

    def part(self, ref: str, place: bool, sheet: bool) -> dict[str, Any]:
        symbol, comp = self.symbols.get(ref), self.parts.get(ref)
        found: dict[str, Any] = {"ref": ref, "value": (symbol or comp).value or "not given"}  # type: ignore[union-attr]
        if symbol:
            found["kind"] = symbol.symbol.description or symbol.symbol.name
            if symbol.properties and sheet:
                found["properties"] = dict(symbol.properties)
        elif comp:
            found["kind"] = comp.footprint.description
        found["footprint"] = comp.footprint.name if comp else (symbol.footprint if symbol else None) or "not chosen"
        if comp and place:
            x0, y0, x1, y1 = bbox_of(comp.courtyard())
            found |= {"at": _at(comp.position), "rotation": comp.rotation, "side": comp.side.value}
            found["size"] = [_mm(x1 - x0), _mm(y1 - y0)]
        elif not comp and place:
            found["at"] = "not on the board yet"
        if symbol and sheet:
            found["on_sheet"] = _at(symbol.position)
            if len(self.design.schematic.sheets) > 1:
                found["sheet"] = self.design.schematic.sheet_name(symbol.sheet)
        found["pins"] = self._pins(symbol, comp)
        return found

    def _pins(self, symbol: Symbol | None, comp: Component | None) -> list[str]:
        """For example "4 RESET (input): VCC"."""
        rows = []
        if symbol:
            assert self.design.netlist
            for pin in symbol.symbol.pins:
                net = self.design.netlist.by_pin.get((symbol.id, pin.number))
                joined = net is not None and (net.named or len(net.pins) > 1)
                name = f" {pin.name}" if pin.name and pin.name != pin.number else ""
                where = net.name if net and joined else "marked as unused" if net and net.marks else "open"
                rows.append((pin.number, f"{pin.number}{name} ({pin.type.value}): {where}"))
        elif comp:
            names = {p.number: p.name for p in comp.footprint.pads}
            for number in comp.footprint.pad_numbers:
                name = f" {names[number]}" if names.get(number) else ""
                net_id = comp.net_of(number)
                rows.append((number, f"{number}{name}: {self.board.net_name(net_id) if net_id else 'open'}"))
        return [text for _, text in sorted(rows, key=lambda r: natural_key(r[0]))]

    def net(self, name: str, geometry: bool, refs: set[str]) -> dict[str, Any]:
        found: dict[str, Any] = {}
        # The connections of the parts in the list are given there.
        if others := [p for p in self.pads.get(name, ()) if p.rpartition(".")[0] not in refs]:
            found["also_on"] = others if len(others) <= 20 else [*others[:20], f"and {len(others) - 20} more"]
        net = self.board_nets.get(name)
        if net is None or not geometry:
            return found
        copper = self.copper.get(name, [])
        traces = [o for o in copper if isinstance(o, Trace)]
        if traces:
            widths = sorted({_mm(t.width) for t in traces})
            found["trace_widths"] = widths
            if (best := best_width(self.board, net.id)) > max(t.width for t in traces) and is_supply(name):
                found["suggested_trace_width"] = _mm(best)
            found["length"] = _mm(sum(dist(t.start, t.end) for t in traces))
            found["layers"] = sorted({t.layer.value for t in traces})
        if vias := sum(isinstance(o, Via) for o in copper):
            found["vias"] = vias
        if any(isinstance(o, Zone) for o in copper):
            found["zone"] = True
        assert self.design.conn
        status = self.design.conn.nets.get(net.id)
        if status and status.missing:
            found["missing_connections"] = status.missing
        if limits := self._limits(net.limits):
            found["limits"] = limits
        if klass := next((c.name for c in self.board.rules.classes if c.id == net.net_class), None):
            found["net_class"] = klass
        return found

    def traces(self, nets: set[str]) -> list[str]:
        """For example "GND bottom 0.6: 1.2,3 to 5,3"."""
        rows = []
        for name in self.nets:
            if name in nets:
                for t in self.copper.get(name, ()):
                    if isinstance(t, Trace):
                        (ax, ay), (bx, by) = _at(t.start), _at(t.end)
                        rows.append(f"{name} {t.layer.value} {_mm(t.width):g}: {ax:g},{ay:g} to {bx:g},{by:g}")
                    elif isinstance(t, Via):
                        x, y = _at(t.position)
                        rows.append(f"{name} via {_mm(t.diameter):g}/{_mm(t.drill):g}: {x:g},{y:g}")
        return rows

    def problems(
        self, refs: set[str], nets: set[str], whole: bool, scope: Scope, focus: set[str]
    ) -> list[dict[str, Any]]:
        rows = []
        for key, (issue, rule, on_board) in self.ids.items():
            if focus and issue.key not in focus:
                continue
            if not focus:
                if (scope is Scope.SCHEMATIC and on_board) or (scope is Scope.BOARD and not on_board):
                    continue
                if not whole:
                    near_refs, near_nets = self.around(issue) if not issue.objects else self._named(issue)
                    if not (near_refs & refs or near_nets & nets):
                        continue
            rows.append(self.problem(key, issue, rule, on_board, explain=len(focus) == 1))
        return rows

    def _named(self, issue: Issue) -> tuple[set[str], set[str]]:
        found = [self.board.objects.get(k) or self.design.schematic.objects.get(k) for k in issue.objects]
        refs = {o.ref for o in found if isinstance(o, (Component, Symbol))}
        nets = {o.name for o in found if isinstance(o, Net)}
        nets |= {self.board.net_name(o.net) for o in found if isinstance(o, (Trace, Via, Zone)) and o.net}
        return refs, nets

    def problem(self, key: str, issue: Issue, rule: Rule, on_board: bool, explain: bool) -> dict[str, Any]:
        found: dict[str, Any] = {
            "id": key,
            "check": "design rules" if on_board else "electrical rules",
            "rule": rule.title,
            "severity": issue.severity.value,
            "text": issue.text,
        }
        refs, nets = self._named(issue)
        if refs or nets:
            found["objects"] = [*sorted(refs, key=natural_key), *sorted(nets, key=natural_key)]
        if issue.location and on_board:
            found["at"] = _at(issue.location)
        for name, length, words in (
            ("measured", issue.measured, issue.found),
            ("required", issue.required, issue.needed),
        ):
            if length is not None:
                found[name] = _mm(length)
            elif words:
                found[name] = words
        if explain and rule.explanation:
            found["about_the_rule"] = rule.explanation
        return found

    def targets(self) -> dict[str, Target]:
        found = {n.casefold(): Target("net", n, on_board=n in self.board_nets) for n in self.nets}
        found |= {r.casefold(): Target("part", r, on_board=r in self.parts) for r in self.refs}
        for key, (issue, _, on_board) in self.ids.items():
            found.setdefault(key.casefold(), Target("problem", key, issue, on_board))
        for name, key in zone_names(self.board).items():
            found.setdefault(name, Target("zone", name, object=key))
        return found
