"""How many copper layers a board should have, and which groups of traces belong on each.

A plan gives the ground and the main supply whole layers of their own as soon
as there are inner ones, and keeps fast and sensitive signals on the layer
next to the ground. Each plan is tried by drawing all traces. The fewest
layers on which every connection finds a way are recommended, unless signals
need a whole layer of ground beside them.
"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from .autoroute import Homes, route_again, without_copper
from .checks import Severity
from .effects import check_board
from .forms import usual_area
from .geometry import dist, polygon_area
from .model import SIDES, Board, Component, Layer, Zone, natural_key
from .ops import OperationError, board_zone, set_layers
from .ports import Port, Role
from .symbols import is_ground
from .symbols import is_supply as is_rail
from .widths import is_supply

COUNTS = (2, 4, 6)  # that are tried when the program decides
#: What the inner layers hold, from top to bottom: ground, supply or signals. Every signal layer is next to a
#: whole area of copper.
INNER = {2: "", 4: "GP", 6: "GSPG", 8: "GSGPSG", 10: "GSSGPSSG"}
MOST = 0.5  # a zone that covers this share of the board is a plane, even when something is left out of it
FEW = 3  # signals of a connector, up to which it is an input of its own and no bus or row of pins
ROUTING = 40.0  # seconds for the traces of one plan
HERE = 0.15  # the share of its traces that a group needs on a layer to be named there


class Group(StrEnum):
    GROUND = "Ground"
    SUPPLY = "Main supply"
    SUPPLIES = "Other supplies"
    FAST = "Fast signals"
    SENSITIVE = "Sensitive inputs"
    SIGNALS = "Other signals"


WHY = {
    Group.GROUND: "A whole area, so that every signal finds its way back right below it",
    Group.SUPPLY: "A whole area, so that every part gets its supply without long traces",
    Group.SUPPLIES: "Wide traces",
    Group.FAST: "Pairs and nets of equal length, on one layer beside the ground",
    Group.SENSITIVE: "Short and beside the ground, away from everything that switches",
    Group.SIGNALS: "Wherever there is room",
}

_FAST = re.compile(
    r"(?:^|[_\W\d])(?:HDMI|TMDS|LVDS|PCIE|SATA|MIPI|DDR\d?|MDI\w*|ETH|RMII|RGMII|SDIO|ULPI|RF|ANT\w*)(?:$|[_\W\d])"
)
#: Fast as well, but short ways do without a layer of ground.
_QUICK = re.compile(r"(?:^|[_\W])(?:USB_?D\w*|D[+-]|D[PM]|Q?SPI_\w+|\w*CLK\w*)(?:$|[_\W])")
_SENSITIVE = re.compile(
    r"(?:^|[_\W])(?:AREF|VREF|A?IN[+-]?|AIN\d*|ADC\d*|MIC\w*|SENSE\w*|AUDIO\w*|XIN|XOUT|XTAL\w*|OSC\w*)(?:$|[_\W])"
)


@dataclass(slots=True)
class Row:
    """One copper layer and what it is for."""

    layer: Layer
    name: str
    groups: list[tuple[Group, list[str]]] = field(default_factory=list)  # with the names of their nets

    @property
    def text(self) -> str:
        return ", ".join(g.value for g, _ in self.groups) or "Nothing yet"


@dataclass(slots=True)
class LayerPlan:
    count: int
    board: Board
    rows: list[Row]
    missing: int
    errors: int
    vias: int
    traces: float  # length in nm
    own: bool = False  # the layers and traces that the board had before
    best: bool = False
    good: list[str] = field(default_factory=list)
    weak: list[str] = field(default_factory=list)

    @property
    def faults(self) -> int:
        return self.missing + self.errors

    @property
    def name(self) -> str:
        return f"{self.count} layers" + (", as they are" if self.own else "")


@dataclass(slots=True)
class LayerAdvice:
    plans: list[LayerPlan] = field(default_factory=list)  # with few layers first
    notes: list[str] = field(default_factory=list)  # why others were not tried

    @property
    def best(self) -> LayerPlan | None:
        return next((p for p in self.plans if p.best), None)

    @property
    def text(self) -> str:
        best = self.best
        return f"Recommended: {best.name}. {'. '.join(best.good[:2] or best.weak[:1])}." if best else ""


def net_groups(board: Board, ports: Sequence[Port] = (), fast: Collection[str] | None = None) -> dict[str, Group]:
    """What each net with a connection is, going by the rules, the names, and the connectors it reaches.

    ``fast`` holds the nets with fast signals when the user has decided that."""
    pins: Counter[str] = Counter(p.net for p in board.all_pads() if p.net)
    areas = {z.net for z in _whole_zones(board) if z.layer not in SIDES}
    inputs: set[str] = set()
    for port in ports:
        comp = board.objects.get(port.key)
        if port.role is Role.INPUT and isinstance(comp, Component):
            signals = {n for _, n in comp.pad_nets if not is_supply(board.net_name(n))}
            if len(signals) <= FEW:
                inputs |= signals
    groups: dict[str, Group] = {}
    for net in board.nets:
        if pins[net.id] < 2:
            continue
        name = net.name.rpartition("/")[2].upper()
        if is_ground(name):
            groups[net.id] = Group.GROUND
        elif is_supply(net.name) or is_rail(name) or net.id in areas:
            groups[net.id] = Group.SUPPLIES
        elif (
            net.id in fast
            if fast is not None
            else board.rules.pair_of(net.id) or net.length_group or _FAST.search(name) or _QUICK.search(name)
        ):
            groups[net.id] = Group.FAST
        elif net.id in inputs or _SENSITIVE.search(name):
            groups[net.id] = Group.SENSITIVE
        else:
            groups[net.id] = Group.SIGNALS
    supplies = [n for n, g in groups.items() if g is Group.SUPPLIES]
    if supplies:
        groups[max(supplies, key=lambda n: (pins[n], board.net_name(n)))] = Group.SUPPLY
    return groups


def _main(board: Board, groups: Mapping[str, Group], which: Group) -> str | None:
    """The net of a group with the most pads."""
    pins: Counter[str] = Counter(p.net for p in board.all_pads() if p.net)
    return max((n for n, g in groups.items() if g is which), key=lambda n: (pins[n], n), default=None)


def _planes(board: Board, groups: Mapping[str, Group], count: int) -> dict[Layer, str]:
    """Which layers are whole areas of copper for one net."""
    ground, supply = _main(board, groups, Group.GROUND), _main(board, groups, Group.SUPPLY)
    planes: dict[Layer, str | None] = {Layer.BOTTOM: ground}
    for k, what in enumerate(INNER.get(count, "")):
        if what != "S":
            planes[Layer(f"in{k + 1}")] = (ground or supply) if what == "G" else (supply or ground)
    return {layer: net for layer, net in planes.items() if net}


def _homes(groups: Mapping[str, Group], count: int) -> dict[str, tuple[Layer, ...]]:
    """Signals that need the ground beside them stay on top. With two layers, everything does, as far as it can."""
    quiet: tuple[Layer, ...] = (Layer.TOP,)
    homes = {n: quiet for n, g in groups.items() if g in (Group.FAST, Group.SENSITIVE)}
    if count == 2:
        homes |= {n: quiet for n, g in groups.items() if g is not Group.GROUND}
    return homes


def _whole_zones(board: Board) -> list[Zone]:
    full = usual_area(board)
    return [z for z in board.zones if abs(polygon_area(z.points)) >= MOST * full]


def _planned(board: Board, planes: Mapping[Layer, str]) -> bool:
    """Whether the board has these areas already, at least on its inner layers."""
    there = {(z.layer, z.net) for z in _whole_zones(board)}
    return all((layer, net) in there for layer, net in planes.items())


def layer_rows(board: Board, groups: Mapping[str, Group]) -> list[Row]:
    """What really is on each layer of a board."""
    length: dict[Group, Counter[Layer]] = defaultdict(Counter)
    nets: dict[tuple[Group, Layer], set[str]] = defaultdict(set)
    for trace in board.traces:
        if group := groups.get(trace.net or ""):
            length[group][trace.layer] += round(dist(trace.start, trace.end))
            nets[group, trace.layer].add(trace.net or "")
    zones = {(z.layer, z.net) for z in _whole_zones(board)}
    rows = []
    for layer in board.layers:
        row = Row(layer, board.layer_name(layer))
        for group in Group:
            areas = {n for n, g in groups.items() if g is group and (layer, n) in zones}
            share = length[group][layer] / (sum(length[group].values()) or 1)
            has_area = any(groups.get(n or "") is group for _, n in zones)
            # Short pieces from a pad to the area of its net are not what a layer is for.
            named = set(areas)
            if share >= HERE and not (has_area and group in (Group.GROUND, Group.SUPPLY)):
                named |= nets[group, layer]
            if named:
                row.groups.append((group, sorted((board.net_name(n) for n in named), key=natural_key)))
        rows.append(row)
    return rows


def _prepared(board: Board, count: int, planes: Mapping[Layer, str]) -> Board:
    """The same places without traces, with other layers and the areas of a plan."""
    made = without_copper(board, {n.id for n in board.nets})
    made.apply({t.id: None for t in made.traces} | {v.id: None for v in made.vias})
    whole = _whole_zones(board)
    # What the user left free of copper, for example below an antenna, stays free on new layers.
    example = next((z for z in whole if is_ground(board.net_name(z.net)) and z.net), None) if whole else None
    gone = {z.id for z in whole} | {z.id for z in board.zones if z.layer not in SIDES}
    kept = {(z.layer, z.net): z for z in whole}
    made.apply(dict.fromkeys(gone))
    inner = made.layers[1:-1]
    names = [board.net_name(net) if (net := planes.get(Layer(f"in{k + 1}"))) else "Signals" for k in range(count - 2)]
    if len(inner) != count - 2:
        made.apply(set_layers(made, [(inner[k] if k < len(inner) else None, name) for k, name in enumerate(names)]))
    for layer, net in planes.items():
        if old := kept.get((layer, net)):
            made.apply({old.id: old})
        else:
            key, changes = board_zone(made, layer, net)
            zone = changes[key]
            assert isinstance(zone, Zone)
            made.apply({key: replace(zone, points=example.points) if example else zone})
    return made


def with_layers(board: Board, count: int, ports: Sequence[Port] = ()) -> Board:
    """The board itself when it has this many layers with their areas, or else one without traces that does."""
    groups = net_groups(board, ports)
    planes = _planes(board, groups, count)
    if len(board.layers) == count and (count not in INNER or _planned(board, planes)):
        return board
    if count not in INNER:
        raise OperationError(f"There is no plan for {count} copper layers")
    return _prepared(board, count, planes)


def homes_of(board: Board, ports: Sequence[Port] = (), fast: Collection[str] | None = None) -> Homes:
    return _homes(net_groups(board, ports, fast), len(board.layers))


def _plan(board: Board, count: int, groups: Mapping[str, Group], own: bool = False) -> LayerPlan:
    checked = check_board(board)
    errors = sum(i.severity is Severity.ERROR and i.code != "unrouted" for i in checked.result.issues)
    length = sum(dist(t.start, t.end) for t in board.traces)
    return LayerPlan(
        count, board, layer_rows(board, groups), len(checked.conn.rats), errors, len(board.vias), length, own
    )


def advise_layers(
    board: Board,
    origin: Board | None = None,
    ports: Sequence[Port] = (),
    wanted: Callable[[], bool] = lambda: True,
    tell: Callable[[LayerAdvice, str], None] = lambda _so_far, _next: None,
    routing: float = ROUTING,
    only: int | None = None,
    least: Mapping[str, int] | None = None,
    quiet: bool = False,
    fast: Collection[str] | None = None,
) -> LayerAdvice:
    """Try the layers that suit a board whose parts are placed. ``origin`` tells how wide the traces should be.

    ``least`` holds the widths that strong currents need. With ``quiet``, good signals count more than the price.
    With ``only``, the user has chosen the number, and it is just shown what belongs where."""
    if board.outline is None:
        raise OperationError("Draw the board outline first")
    groups = net_groups(board, ports, fast)
    if not groups:
        raise OperationError("There are no connections to draw yet")
    advice = LayerAdvice()
    now = len(board.layers)
    if any(True for _ in board.traces):
        advice.plans.append(_plan(board, now, groups, own=True))
    need = _need_ground(board, groups) or ("The best signals have whole ground right beside them" if quiet else "")
    for count in COUNTS if only is None else (only,):
        own = advice.plans[0] if advice.plans and advice.plans[0].own else None
        planes = _planes(board, groups, count)
        if count > 2 and not planes:
            advice.notes.append("Without a ground or supply net, more layers have nothing to hold")
            break
        if own and count == now and not own.faults and (only is None or _planned(board, planes)):
            continue
        if only and count not in INNER:
            break
        done = [p for p in advice.plans if not p.faults and p.count < count and (p.count >= 4 or not need)]
        if done and count > max(now, 4) and only is None:
            advice.notes.append(f"{count} layers were not tried, because {done[0].count} are enough")
            break
        if not wanted():
            break
        tell(advice, f"{count} copper layers")
        made = _prepared(board, count, planes)
        routed = route_again(
            made, origin or board, set(groups), routing, homes=_homes(groups, count), least=least, first=fast or ()
        )
        made.apply(routed.changes)
        advice.plans.append(_plan(made, count, groups))
        _judge(advice, need, only)
    _judge(advice, need, only)
    return advice


def _need_ground(board: Board, groups: Mapping[str, Group]) -> str:
    """Why a board needs a whole layer of ground, if it does."""
    if pairs := [p for p in board.rules.pairs if p.impedance]:
        return f"The impedance of {pairs[0].name} needs ground close below its traces"
    fast = sorted((board.net_name(n) for n, g in groups.items() if g is Group.FAST), key=natural_key)
    return f"Fast signals such as {fast[0]} need whole ground beside them" if fast else ""


def _judge(advice: LayerAdvice, need: str, only: int | None = None) -> None:
    """The fewest layers that hold everything, and the reasons."""
    plans = advice.plans
    plans.sort(key=lambda p: (p.count, not p.own))

    def rank(p: LayerPlan) -> tuple:
        # What the user has drawn stays, when it is as good.
        return bool(only) and p.count != only, p.faults, bool(need) and p.count < 4, p.count, not p.own

    best = min(plans, key=rank, default=None)
    if best and best.missing and not only:
        # None holds everything, so how much was drawn says little. More layers give the most room.
        best = min((p for p in plans if p.count >= 4), key=lambda p: (p.errors, p.missing, p.count), default=best)
    for p in plans:
        p.best = p is best
        p.good, p.weak = [], []
        if p.missing:
            p.weak.append(f"{p.missing} {'connection finds' if p.missing == 1 else 'connections find'} no way")
        else:
            p.good.append("All connections are routed")
        if p.missing and p is best:
            p.weak.append(
                "Draw the rest by hand, or give them more room" if p.count > 4 else "More layers give them room"
            )
        if (own := next((q for q in plans if q.own), None)) and p.count < own.count and not p.faults:
            p.weak.append(f"If the board has {own.count} layers because of heat or current, keep them")
        if p.errors:
            p.weak.append(f"The design rules check reports {p.errors} {'error' if p.errors == 1 else 'errors'}")
        if need:
            (p.good if p.count >= 4 else p.weak).append(need)
        fewer = [q for q in plans if q.count < p.count]
        if fewer and p is best and all(q.faults for q in fewer):
            p.good.append(f"With {fewer[-1].count} layers, not everything finds a way")
        if p.count > 2:
            if not p.faults and any(not q.faults for q in fewer) and p is not best:
                p.weak.append("It costs more, and fewer layers hold everything too")
            p.good.append("Ground and supply have whole layers of their own, which keeps noise low")
        elif p is best and not only:
            p.good.append("It is the cheapest board to make")
