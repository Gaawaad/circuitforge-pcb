"""Several different ways to place the parts of a board, measured and compared.

Each plan first decides at which edges the inputs, outputs and supplies belong.
Then connectors slide along these edges while the other parts are arranged
around them (see ``arrange.py``), so the result fits boards of any shape. On
request, boards of other sizes and shapes are tried too (see ``forms.py``): for
each shape the smallest size on which all parts and traces find room. All
results, and the board as it is, are measured alike, and the best is recommended
with its reasons.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from enum import StrEnum

from .arrange import (
    GAP,
    _anneal,
    _box_area,
    _is_legal,
    _legalise,
    _settle_names,
    connection_length,
    difference,
    is_fixed,
    net_lengths,
    traces_length,
)
from .autoroute import route_again, without_copper
from .checks import Severity
from .decoupling import supply_pins
from .effects import check_board
from .forms import WHOLE, Edge, Shape, carried, cut_to_fit, edge_of, sizes_for, usual_area
from .geometry import BBox, Point, bbox_of, dist, polygon_area, segments_intersect
from .layering import MOST, LayerAdvice, advise_layers, homes_of, with_layers
from .model import SIDES, Board, BoardObject, Changes, Component, LabelPlace, SilkText, Trace, Via, natural_key
from .noise import pulls, quiet_pairs
from .ops import OperationError
from .pacing import breathe
from .placing import find_spot
from .ports import EDGES, OUTWARD, Place, Port, Role, Side, edge_places, find_ports, side_of, upright
from .schematic import Schematic
from .sides import spread, two_sided
from .units import mm
from .wishes import Goal, Heat, Wishes, cooling_areas, far_apart, too_thin, widths_for, zones_along

#: Longer than this by so much, and a board has two ends that inputs and outputs belong at.
LONG = 1.15
END = 0.25  # the share of the board that counts as its end
FULL = 1.2  # times the length of an end: what the connectors there may need, as a few can go elsewhere
SEEDS = 2
MANY = 60  # parts, from which on each plan is tried only once
MOST_LINES = 1500  # connections, above which their crossings are not counted
ROUTING = 25.0  # seconds for the traces of one placement
CLOSE = mm(5)  # a supply capacitor this close does its work
ENOUGH = mm(3)  # of free room around a part, for a soldering iron
GOOD_LEAD = 3.0  # points that a suggestion has to be ahead of the board as it is
QUICKLY = 0.4  # the share of the usual effort with which it is found out whether parts fit at all
LARGER = 4  # how many larger sizes are tried when traces find no way
LONGEST = 60.0  # seconds after which no larger size of a shape is tried any more
DENSE = 0.08  # the share of missing connections from which on drawing the traces makes no sense
SAVES = 0.2  # the least share of its area that a board must save to be worth parts on both sides
CHEAP = mm(100)  # up to this size in both directions, many makers have their lowest price


#: The plan, or the new shape of the board
Name = StrEnum


class Kind(StrEnum):
    NOW = "now"
    FLOW = "flow"
    POWER = "power"
    ONE_SIDE = "one-side"
    SHORT = "short"
    KEEP = "keep"


NAMES: dict[Name, str] = {
    Kind.NOW: "As it is now",
    Kind.FLOW: "From input to output",
    Kind.POWER: "Supply on its own side",
    Kind.ONE_SIDE: "All connectors on one side",
    Kind.SHORT: "Any edge, short connections",
    Kind.KEEP: "Connectors stay",
    Shape.SAME: "Same shape, other size",
    Shape.WIDE: "Rectangle 3:2",
    Shape.SQUARE: "Square board",
    Shape.LONG: "Long board",
    Shape.ROUND: "Round board",
    Shape.CUT: "Empty corners cut away",
    Shape.BOTH: "Parts on both sides",
}
SUITS: dict[Name, str] = {
    Kind.NOW: "",
    Kind.FLOW: "Signals run from one end of the board to the other. Good when cables come and go at opposite ends, "
    "and for circuits whose output must not reach back to the input.",
    Kind.POWER: "Inputs and outputs are at opposite ends, and the supply comes in between them. Good for audio, "
    "sensors and everything else that noise on the supply can disturb.",
    Kind.ONE_SIDE: "All cables leave at the same side. Good for a box with one open side, or a board that stands "
    "on its edge.",
    Kind.SHORT: "Every connector may be at any edge, wherever its connections get short. Good when the housing "
    "does not decide where the connectors are.",
    Kind.KEEP: "Only the other parts move. Good when the housing is made already.",
    Shape.SAME: "The board keeps its proportions, in the smallest size found for all parts and traces.",
    Shape.WIDE: "A rectangle that most housings and makers suit. Good when nothing else decides the shape.",
    Shape.SQUARE: "All ways on the board are short, and the edge is too. Good for small boxes and for modules.",
    Shape.LONG: "Much longer than wide. Good for handles, rails and strips, and it keeps both ends far apart.",
    Shape.ROUND: "For lamps, knobs, sensors and round housings.",
    Shape.CUT: "The edge follows the parts. Good when something else in the housing needs the room.",
    Shape.BOTH: "Small surface-mount parts are on the bottom. Good when the board must be as small as possible and "
    "both sides can be assembled.",
}


@dataclass(slots=True)
class Measures:
    """What a placement is judged by. None where the board has nothing to measure."""

    length: float  # straight connections in nm
    crossings: int | None  # of these straight lines
    missing: int  # connections without a trace
    errors: int  # of the design rules check, without missing connections
    traces: float  # length in nm
    vias: int
    signal_vias: int  # without those to a whole area of copper
    at_edge: tuple[int, int]  # connectors and controls that stand at an edge, and how many there are
    apart: float | None  # the smallest distance between an input and an output
    capacitors: float | None  # the largest distance of a supply pin to its closest capacitor
    open: list[tuple[Point, Point]] = field(default_factory=list)  # the lines of the missing connections
    space: float = 0.0  # what is free around a part on average, up to ENOUGH, as a share of that
    heat: float | None = None  # how well hot parts keep their distance, from 0 to 1
    closest: tuple[str, str, float] | None = None  # the worst case of that: both parts, and the distance
    thin: dict[str, tuple[int, int]] = field(default_factory=dict)  # by net: a width, and the one its current needs
    wide: int = 0  # nets with a strong current
    size: tuple[int, int] = (0, 0)  # of the rectangle around the board
    noise: float | None = None  # how well sensitive parts keep their distance from noisy ones, from 0 to 1
    noisiest: tuple[str, str, float] | None = None  # the worst case of that, as in ``closest``
    fast: float | None = None  # length of the nets with fast signals in nm, in straight lines
    longest: tuple[str, float] | None = None  # the one that is the longest

    @property
    def area(self) -> float:
        return float(self.size[0]) * self.size[1]


@dataclass(slots=True)
class Placement:
    kind: Kind
    board: Board
    measures: Measures
    changes: Changes = field(default_factory=dict)
    sides: dict[str, Side | None] = field(default_factory=dict)  # by the key of the port
    moved: list[str] = field(default_factory=list)  # references
    spilled: list[str] = field(default_factory=list)  # connectors that found no room at the edge they belong at
    score: float = 0.0
    good: list[str] = field(default_factory=list)
    weak: list[str] = field(default_factory=list)
    shape: Shape | None = None  # for a board with a new edge
    layers: LayerAdvice | None = None  # once somebody asked for it

    @property
    def key(self) -> Name:
        """What tells it apart from all other suggestions."""
        return self.shape or self.kind

    @property
    def name(self) -> str:
        return NAMES[self.key]

    @property
    def suits(self) -> str:
        layout = f" Connectors: {NAMES[self.kind].lower()}." if self.shape and self.sides else ""
        return SUITS[self.key] + layout

    @property
    def text(self) -> str:
        count = f"{len(self.moved)} parts" if len(self.moved) != 1 else "1 part"
        return f"{self.name}: move {count}, with connections of {self.measures.length / 1e6:.0f} mm"


@dataclass(slots=True)
class Comparison:
    now: Placement
    found: list[Placement] = field(default_factory=list)  # the best first
    left_out: dict[Name, str] = field(default_factory=dict)  # plans and shapes without a result, and why
    routed: bool = False
    fits_now: bool = True  # False while parts lie beside the board or on each other

    sized: bool = False  # whether other sizes and shapes of the board count too
    wishes: Wishes = field(default_factory=Wishes)
    dense: bool = False  # the traces should be drawn, but that is too hard on this board
    step: tuple[int, int] = (0, 0)  # how many steps are done, and how many there are

    @property
    def best(self) -> Placement | None:
        """The recommended placement, or None when none is clearly better than the board as it is."""
        return self._better([p for p in self.found if self.worth_it(p)])

    @property
    def best_here(self) -> Placement | None:
        """The same for the board in its present size and shape."""
        return self._better([p for p in self.found if p.shape is None])

    def saving(self, one: Placement) -> float | None:
        """How much smaller a board with parts on both sides is than the smallest good one without, as a share."""
        plain = [p for p in [self.now, *self.found] if p.shape is not Shape.BOTH and not _faults(p, self.routed)]
        if not self.fits_now:
            plain = [p for p in plain if p is not self.now]
        if not plain:
            return None  # without them, there is no good board at all
        return 1 - usual_area(one.board) / min(usual_area(p.board) for p in plain)

    def worth_it(self, one: Placement) -> bool:
        if one.shape is not Shape.BOTH:
            return True
        saving = self.saving(one)
        return saving is None or saving >= (0.03 if self.wishes.goal is Goal.SMALL else SAVES)

    @property
    def both(self) -> Placement | None:
        return next((p for p in self.found if p.shape is Shape.BOTH), None)

    def _about_sides(self, best: Placement | None) -> str:
        """Whether parts on both sides are worth it, when that is not the recommendation itself."""
        both = self.both
        if both is None or both is best or _faults(both, self.routed) or (saving := self.saving(both)) is None:
            return ""
        w, h = both.measures.size
        size = f"{w / 1e6:.0f} × {h / 1e6:.0f} mm"
        if not self.worth_it(both):
            less = f"only {saving:.0%} smaller" if saving >= 0.01 else "no smaller"
            return f" Parts on both sides are not worth it: the board gets {less}."
        return f" With parts on both sides, {size} are possible ({saving:.0%} smaller), but it costs more to assemble."

    def _better(self, found: list[Placement]) -> Placement | None:
        if not found:
            return None
        first = found[0]
        if self.dense and not self.now.measures.missing:
            return None  # a finished board is worth more than a good start
        if not self.fits_now:
            return first
        a, b = first.measures, self.now.measures
        bad = (a.errors + a.missing, b.errors + b.missing) if self.routed else (a.errors, b.errors)
        if bad[0] != bad[1]:
            return first if bad[0] < bad[1] else None
        return first if first.score >= self.now.score + GOOD_LEAD else None

    @property
    def advice(self) -> str:
        best, here = self.best, self.best_here
        if best:
            goal = self.wishes.goal
            what = "Recommended" if goal is Goal.BALANCED else f"Recommended for the goal “{goal.value}”"
            text = f"{what}: {_named(best)}. {'. '.join(best.good[:2]) or SUITS[best.key].rstrip('.')}."
            if best.shape and here:
                text += f" If the board has to stay as it is: {here.name}."
            elif best.shape and any(p.shape is None for p in self.found):
                text += " In its present size, no placement is clearly better than now."
            if best.shape is Shape.BOTH:
                text += " It costs more to assemble."
                one_sided = [p for p in self.found if p.shape is not Shape.BOTH and not _faults(p, self.routed)]
                if other := self._better(one_sided):
                    text += f" With all parts on one side: {_named(other)}."
            return text + self._about_sides(best) + self._about_layers(best)
        if self.dense and self.found and not self.now.measures.missing:
            return (
                "Your board is finished, and too dense for the program to draw all its traces again. Keep it, or use one "
                "of these as a start for new traces of your own." + self._about_layers(self.now)
            )
        if self.found:
            return (
                "None of these is clearly better than the board as it is now. Choose one if its layout suits you more."
                + self._about_sides(None)
                + self._about_layers(self.now)
            )
        return "No other placement was found for this board."

    def _about_layers(self, one: Placement) -> str:
        best = one.layers.best if one.layers else None
        if best is None:
            return ""
        return f" With {best.count} layers, as you chose." if self.wishes.layers else f" Copper layers: {best.count}."

    @property
    def details(self) -> list[str]:
        """What to know about the plans that gave nothing."""
        dense = ["Not all traces can be drawn on a board this dense, so straight connections are compared"]
        return dense * self.dense + [f"{NAMES[kind]}: {why}" for kind, why in self.left_out.items()]


#: At which sides each port may stand, by its key. Ports that are missing stay where they are.
Sides = dict[str, tuple[Side, ...]]
Tell = Callable[[Comparison, str], None]


def _named(one: Placement) -> str:
    if one.shape is None:
        return one.name
    w, h = one.measures.size
    return f"{one.name}, {w / 1e6:.0f} × {h / 1e6:.0f} mm"


def compare_placements(
    board: Board,
    sheet: Schematic | None = None,
    ports: Sequence[Port] | None = None,
    route: bool | None = None,
    kinds: Iterable[Kind] | None = None,
    wanted: Callable[[], bool] = lambda: True,
    tell: Tell = lambda _so_far, _next: None,
    routing: float = ROUTING,
    wishes: Wishes | None = None,
    dense: bool = False,
) -> Comparison:
    """Work out one placement for every plan that suits the board. ``board`` is left alone.

    ``wishes`` can ask for other shapes of the board, each tried in the smallest size that works, for a number of
    copper layers, and for a look at which number suits the best suggestion. They also say what has to stay, what
    gets hot, which nets carry strong currents, and what matters most when the best one is chosen.
    ``dense`` says that drawing all traces was tried and is too hard here.

    ``ports`` can hold the corrections of the user. With ``route``, traces are drawn for every
    placement, so that they are compared by what really finds a way; the default is to do so when the board has
    traces. ``tell`` hears after each one what there is so far, and what comes next."""
    if board.outline is None or board.rim is None:
        raise OperationError("Draw the board outline first. The parts are placed inside it")
    ports = find_ports(board, sheet) if ports is None else list(ports)
    wired = [c for c in board.components if c.pad_nets]
    if not wired:
        raise OperationError("There are no parts with connections to place")
    route = any(True for _ in board.traces) if route is None else route
    wishes = wishes or Wishes()
    locked, layers, shapes = wishes.locked, wishes.layers, wishes.shapes
    ports = [replace(p, side=Side.STAY) if locked.intersection(p.ids) else p for p in ports]
    now = Placement(Kind.NOW, board, _measure(board, sheet, ports, wishes), sides=_sides(board, ports))
    # A finished board is as its user wants it, also where parts are closer than usual.
    finished = not now.measures.errors + now.measures.missing and any(True for _ in board.traces)
    fits = finished or _is_legal(board, wired)
    result = Comparison(now, routed=route, fits_now=fits, sized=bool(shapes), wishes=wishes, dense=dense)
    plans = [(k, s) for k, s in _plans(board, ports, result.left_out) if kinds is None or k in kinds]
    # Without the traces when it gets other layers, and the board itself otherwise
    start = with_layers(board, layers, ports) if layers else board
    search = _Search(result, start, sheet, ports, route, routing, wanted)
    steps: list[tuple[str, Name, Callable[[], Placement | None]]] = [
        (
            NAMES[kind],
            kind,
            lambda k=kind, s=sides: _Work(start, sheet, ports, s, wanted, wishes, board).run(k, route, routing),  # type: ignore[misc]
        )
        for kind, sides in plans
    ]
    steps += [(NAMES[shape], shape, lambda s=shape: search.shaped(s)) for shape in shapes]  # type: ignore[misc]
    made: list[Placement] = []
    total = len(steps) + bool(shapes) + wishes.advise
    for number, (name, key, work) in enumerate(steps):
        if not wanted():
            break
        result.step = number, total
        tell(result, name)
        try:
            one = work()
        except OperationError as exc:
            result.left_out[key] = str(exc)
            continue
        if one is None:
            continue
        if any(_same(one.board, other.board) for other in made):
            result.left_out[key] = "It gives the same places as another suggestion"
            continue
        if not made and route and one.measures.missing > DENSE * _connections(board):
            return compare_placements(board, sheet, ports, False, kinds, wanted, tell, routing, wishes, dense=True)
        made.append(one)
        _judge(result, made)
        result.step = number + 1, total
        tell(result, steps[number + 1][0] if number + 1 < len(steps) else "")
    if shapes and made and wanted():
        result.step = len(steps), total
        tell(result, "a still better version of the best ones")
        first = [result.found[0], *[p for p in result.found if not p.shape][:1]]
        for old in first[:1] if first[0] is first[-1] else first:
            if (better := search.improved(old)) and wanted():
                trial = [better if p is old else p for p in made]
                _judge(result, [*made, better])
                if _rank(better, route) < _rank(old, route):
                    made = trial
                _judge(result, made)
    if wishes.advise and wanted() and made:
        result.step = total - 1, total
        one = result.best or now
        tell(result, "the copper layers")
        layers_of(one, board, ports, wishes, wanted)
    if made:
        result.step = total, total
    if not made:
        if not wanted():
            raise OperationError("Stopped before a suggestion was ready")
        why = next(iter(result.left_out.values()), "This way to place the connectors does not suit the board")
        raise OperationError(why)
    return result


def _connections(board: Board) -> int:
    """How many connections the nets need."""
    pins: dict[str, int] = defaultdict(int)
    for pad in board.all_pads():
        if pad.net:
            pins[pad.net] += 1
    return sum(n - 1 for n in pins.values())


def layers_of(
    one: Placement, origin: Board, ports: Sequence[Port], wishes: Wishes, wanted: Callable[[], bool] = lambda: True
) -> LayerAdvice:
    """What suits one placement, kept with it."""
    one.layers = advise_layers(
        one.board,
        origin,
        ports,
        wanted,
        only=wishes.layers,
        least=widths_for(wishes.currents),
        quiet=wishes.goal is Goal.SIGNALS,
        fast=wishes.fast,
    )
    return one.layers


class _Search:
    """Looks for the smallest board of each shape."""

    def __init__(
        self,
        result: Comparison,
        start: Board,
        sheet: Schematic | None,
        ports: Sequence[Port],
        route: bool,
        routing: float,
        wanted: Callable[[], bool],
    ) -> None:
        self.result, self.board, self.sheet, self.ports = result, result.now.board, sheet, ports
        self.start = start
        self.route, self.routing, self.wanted = route, routing, wanted
        self.wishes = result.wishes

    def shaped(self, shape: Shape) -> Placement | None:
        if shape is Shape.CUT:
            return self._cut()
        if shape is Shape.BOTH:
            return self._both()
        return self._smallest(shape, self._edges(shape, self.start))

    def _edges(self, shape: Shape, board: Board) -> list[Edge]:
        now = self.result.now.measures
        fine = self.result.fits_now and not now.errors and not (self.route and now.missing)
        return sizes_for(shape, board, fine, self.route, self.wishes.largest, self.wishes.grid, self.wishes.gap or GAP)

    def _both(self) -> Placement | None:
        """The best shape so far once more, smaller, with the small parts on the bottom."""
        made = spread(self.start, self.ports, self.wishes)
        good = [p for p in self.result.found if not _faults(p, self.route)]
        shape = next((p.shape for p in good if p.shape not in (None, Shape.CUT)), None) or Shape.SAME
        most = min((usual_area(p.board) for p in good), default=math.inf)
        edges = [e for e in self._edges(shape, made) if abs(polygon_area(e[0])) < most]
        if not edges:
            raise OperationError("The board would not get smaller")
        before, self.start = self.start, made
        try:
            one = self._smallest(shape, edges)
        finally:
            self.start = before
        if one:
            one.shape = Shape.BOTH
        return one

    def _smallest(self, shape: Shape, edges: list[Edge]) -> Placement | None:
        """The smallest of these boards on which everything finds room."""
        now = self.result.now.measures
        fine = self.result.fits_now and not now.errors and not (self.route and now.missing)
        quick: dict[int, bool] = {}

        def fits(k: int) -> bool:
            if k not in quick:
                found = self._work(edges[k])
                quick[k] = bool(found and found[0].fits(found[1]))
            return quick[k]

        low, high = 0, len(edges) - 1
        if not fits(high):
            raise OperationError("The parts do not fit on a board of this shape that is small enough")
        while low < high and self.wanted():
            middle = (low + high) // 2
            if fits(middle):
                high = middle
            else:
                low = middle + 1
        best: Placement | None = None
        # Where not even the present size has room for all traces, a smaller one has not either.
        here = [p.measures.missing for p in self.result.found if p.shape is None]
        if self.route and min(here, default=0):
            high = next((k for k, e in enumerate(edges) if _box_area(bbox_of(e[0])) >= now.area), len(edges) - 1)
        stop = time.monotonic() + LONGEST
        for edge in edges[high : high + LARGER]:
            if not self.wanted() or (best and time.monotonic() > stop):
                break
            one = self._placed(shape, edge)
            if one is None:
                continue
            if best is None or _faults(one, self.route) < _faults(best, self.route):
                best = one
            if not _faults(one, self.route) and not one.spilled:
                return one
        if best is None and self.wanted():
            raise OperationError("The parts do not fit on a board of this shape that is small enough")
        if best and fine and _faults(best, self.route):
            raise OperationError("No size was found on which all traces find a way")
        return best

    def _work(self, edge: Edge) -> tuple[_Work, Kind] | None:
        """The best layout so far, on a board with this edge."""
        start = carried(self.start, self.ports, edge, self.wishes.locked)
        if start is None:
            return None
        plans = dict(_plans(start, self.ports, {}))
        known = [p.kind for p in self.result.found if p.shape is None]
        kind = next((k for k in (*known, Kind.SHORT) if k in plans and k is not Kind.KEEP), Kind.KEEP)
        if kind not in plans:
            return None
        return _Work(start, self.sheet, self.ports, plans[kind], self.wanted, self.wishes, self.board), kind

    def _placed(self, shape: Shape, edge: Edge, seeds: Sequence[int] | None = None) -> Placement | None:
        found = self._work(edge)
        if found is None:
            return None
        try:
            one = found[0].run(found[1], self.route, self.routing, seeds)
        except OperationError:
            return None
        if one:
            one.shape = shape
        return one

    def _cut(self) -> Placement | None:
        """The best board so far, without the areas at its sides that nothing uses."""
        found = [p for p in self.result.found if p.shape is not Shape.ROUND]
        if not found:
            raise OperationError("There is no suggestion yet to cut something away from")
        base = found[0]
        board = cut_to_fit(base.board)
        if board is None:
            raise OperationError("There is no empty area at the sides that is large enough")
        one = Placement(
            base.kind,
            board,
            _measure(board, self.sheet, self.ports, self.wishes),
            difference(self.board, board),
            _sides(board, self.ports),
            base.moved,
            base.spilled,
            shape=Shape.CUT,
        )
        if _faults(one, self.route) > _faults(base, self.route):
            raise OperationError("Cutting away the empty areas would separate connections")
        return one

    def improved(self, old: Placement) -> Placement | None:
        """The same plan on the same board with other random numbers."""
        seeds = range(SEEDS, SEEDS + 2)
        if old.shape is Shape.CUT:
            return None  # its room is taken to the last bit
        if old.shape is Shape.BOTH:
            before, self.start = self.start, spread(self.start, self.ports, self.wishes)
            try:
                return self._placed(old.shape, edge_of(old.board), seeds)
            finally:
                self.start = before
        if old.shape:
            return self._placed(old.shape, edge_of(old.board), seeds)
        plans = dict(_plans(self.board, self.ports, {}))
        try:
            return _Work(self.start, self.sheet, self.ports, plans[old.kind], self.wanted, self.wishes, self.board).run(
                old.kind, self.route, self.routing, seeds
            )
        except OperationError:
            return None


def _faults(one: Placement, routed: bool) -> int:
    return one.measures.errors + (one.measures.missing if routed else 0)


def _rank(one: Placement, routed: bool) -> tuple[int, int, float]:
    return one.measures.errors, one.measures.missing if routed else 0, -one.score


# -- plans ---------------------------------------------------------------------


def _plans(board: Board, ports: Sequence[Port], left_out: dict[Name, str]) -> list[tuple[Kind, Sides]]:
    """The plans that differ from each other on this board. ``left_out`` gets the reasons against the others."""
    assert board.outline
    x0, y0, x1, y1 = bbox_of(board.outline.points)
    tall = y1 - y0 > LONG * (x1 - x0)
    start, end = (Side.TOP, Side.BOTTOM) if tall else (Side.LEFT, Side.RIGHT)
    long_sides = (Side.LEFT, Side.RIGHT) if tall else (Side.BOTTOM, Side.TOP)
    loose = [p for p in ports if p.side is not Side.STAY and p.role is not Role.LIGHTS]
    edgy = [p for p in loose if p.side is not Side.ANYWHERE and (p.role is not Role.JUMPER or p.side is not Side.AUTO)]
    role = {p.key: p.role for p in edgy}
    plugs = [p for p in edgy if p.role is not Role.CONTROL]

    def made(wish: Mapping[str, tuple[Side, ...]]) -> Sides:
        """What the user chose comes before the plan."""
        return {p.key: wish.get(p.key, EDGES) if p.side is Side.AUTO else (p.side,) for p in edgy}

    flow = {p.key: (start,) if role[p.key] in (Role.POWER, Role.INPUT) else (end,) for p in plugs}
    # Connectors that work both ways are shared out, so that both ends get about the same.
    both = [p for p in plugs if p.role is Role.BOTH]
    size = {p.key: _size(board, p) for p in plugs}
    load = {s: sum(size[k] for k, v in flow.items() if v == (s,) and role[k] is not Role.BOTH) for s in (start, end)}
    for port in sorted(both, key=lambda p: (-size[p.key], natural_key(p.ref))):
        less = min((start, end), key=lambda s: load[s])
        flow[port.key] = (less,)
        load[less] += size[port.key]
    result: list[tuple[Kind, Sides]] = []
    if max(load.values()) > FULL * ((x1 - x0) if tall else (y1 - y0)):
        left_out[Kind.FLOW] = "The connectors need more room than the ends of the board have"
    elif plugs:
        result.append((Kind.FLOW, made(flow)))
        power = {k: long_sides if role[k] is Role.POWER else v for k, v in flow.items()}
        if power != flow:
            # Without the supply, the ends can have become uneven.
            result.append((Kind.POWER, made(power)))
    if len(edgy) > 1:
        need = sum(_size(board, p) + mm(1.5) for p in edgy)
        if board.outline.is_circle:
            need *= 2  # only the flat middle part of each side counts
        for side in sorted(EDGES, key=lambda s: (s not in long_sides, EDGES.index(s) * -1)):
            room = (x1 - x0) if side in (Side.TOP, Side.BOTTOM) else (y1 - y0)
            if need < 0.9 * room:
                result.append((Kind.ONE_SIDE, made({p.key: (side,) for p in edgy})))
                break
    if edgy:
        result.append((Kind.SHORT, made({})))
    if all(_is_legal(board, [c]) for p in edgy if isinstance(c := board.objects.get(p.key), Component)):
        result.append((Kind.KEEP, {}))
    return result


def _size(board: Board, port: Port) -> int:
    comp = board.objects[port.key]
    assert isinstance(comp, Component)
    x0, y0, x1, y1 = comp.footprint.courtyard
    return max(x1 - x0, y1 - y0)


class _Work:
    """One plan on one board."""

    def __init__(
        self,
        board: Board,
        sheet: Schematic | None,
        ports: Sequence[Port],
        sides: Sides,
        wanted: Callable[[], bool],
        wishes: Wishes | None = None,
        origin: Board | None = None,
    ) -> None:
        self.wishes = wishes or Wishes()
        #: The board as the user has it. ``board`` can be another one, with a new edge and without traces.
        self.origin = origin or board
        self.old, self.sheet, self.ports, self.sides, self.wanted = board, sheet, ports, sides, wanted
        self.nowhere: list[str] = []  # connectors for whose edge the plan has no place at all
        self.spilled: list[str] = []

    def run(self, kind: Kind, route: bool, routing: float, seeds: Sequence[int] | None = None) -> Placement | None:
        origin = self.origin
        found = self._place(kind, seeds)
        if found is None:
            return None
        placed, parts, spilled = found
        moved = [c.ref for c in placed.components if origin.objects[c.id] != c]
        if not moved and origin.stack == placed.stack:
            return None
        ids = {c.id for c in parts}
        nets = {n for c in parts for _, n in c.pad_nets}
        if origin is not self.old:  # all traces are gone, and texts are somewhere else
            nets = {n for c in placed.components for _, n in c.pad_nets}
            ids |= {o.id for o in placed.objects.values() if isinstance(o, SilkText)}
        placed.apply(zones_along(self.old, placed, MOST * usual_area(self.old)))
        if route:
            homes = homes_of(placed, self.ports, self.wishes.fast) if origin.stack != placed.stack else None
            placed.apply(
                route_again(
                    placed,
                    origin,
                    nets,
                    routing,
                    homes=homes,
                    least=widths_for(self.wishes.currents),
                    first=self.wishes.fast or (),
                ).changes
            )
        _names_on_board(placed, [c.id for c in parts])
        _settle_names(placed, self.sheet, ids)
        ports = self.ports
        measures = _measure(placed, self.sheet, ports, self.wishes)
        if areas := cooling_areas(placed, self.wishes.heat):
            cooled = Board(dict(placed.objects))
            cooled.apply(areas)
            again = _measure(cooled, self.sheet, ports, self.wishes)
            if (again.errors, again.missing) <= (measures.errors, measures.missing):
                placed, measures = cooled, again
        return Placement(
            kind,
            placed,
            measures,
            difference(origin, placed),
            _sides(placed, ports),
            sorted(moved, key=natural_key),
            spilled=sorted(spilled, key=natural_key),
        )

    def fits(self, kind: Kind) -> bool:
        """Whether there seems to be room for everything. A quick look only."""
        try:
            found = self._place(kind, (0,), QUICKLY)
        except OperationError:
            return False
        return found is not None and not found[2]

    def _place(
        self, kind: Kind, seeds: Sequence[int] | None = None, share: float = 1.0
    ) -> tuple[Board, list[Component], list[str]] | None:
        """The board with all parts at their new places, the parts, and the connectors that had to go elsewhere."""
        old = self.old
        stay = self._staying(kind)
        parts = [c for c in old.components if c.pad_nets and c.id not in stay]
        parts = [upright(c) if c.id in self.sides else c for c in parts]
        parts.sort(key=lambda c: (natural_key(c.ref), c.id))
        if not parts:
            raise OperationError("There are no parts besides the connectors that could move")
        nets = {n for c in parts for _, n in c.pad_nets}
        bare = without_copper(old, nets)
        bare.apply({c.id: c for c in parts})
        rails = self._rails(bare, parts, kind)
        effort = min(1.0, 2 * MANY / len(parts)) * share
        if seeds is None:
            seeds = range(SEEDS if len(parts) < MANY else 1)
        apart = far_apart(bare.components, self.wishes.heat) + quiet_pairs(bare, self.wishes.noise)
        pull = pulls(bare, self.wishes.fast or (), self.wishes.noise)
        best: tuple[float, Board, list[str]] | None = None
        for seed in seeds:
            if best and not self.wanted():
                break
            places = _anneal(
                bare, self.sheet, parts, seed, self.wanted, rails, effort, self.wishes.gap or GAP, apart, pull
            )
            self.spilled = list(self.nowhere)
            placed = _legalise(bare, parts, places, rails, lambda b, c, at: self._spare(kind, b, c, at))
            if placed is None:
                continue
            spilled = self.spilled
            rank = connection_length(placed) + mm(10) * (_crossings(placed) or 0)
            rank += sum((pull[n] - 1) * d for n, d in net_lengths(placed, pull).items()) + 3 * _too_close(placed, apart)
            if best is None or rank < best[0]:
                best = rank, placed, spilled
        if best is None:
            if not self.wanted():
                return None
            raise OperationError("The parts do not fit on the board like this")
        return best[1], parts, best[2]

    def _spare(self, kind: Kind, board: Board, comp: Component, near: Point) -> Component | None:
        """Another place for a connector whose edge is full, unless the user or the plan insists on that edge."""
        chosen = {p.key for p in self.ports if p.side is not Side.AUTO}
        if comp.id in chosen or kind is Kind.ONE_SIDE:
            where = " or ".join(s.value.lower() for s in self.sides[comp.id])
            raise OperationError(f"{comp.ref} finds no room at the {where} edge")
        self.spilled.append(comp.ref)
        if places := edge_places(board, comp, EDGES):
            x, y, turn = min(places, key=lambda p: (dist(p[:2], near), p))
            return replace(comp, position=(x, y), rotation=(comp.rotation + 90 * turn) % 360)
        spot = find_spot(board, comp, near)
        return replace(comp, position=spot) if spot else None

    def _staying(self, kind: Kind) -> set[str]:
        """Everything that keeps its place: what the user wants to keep, and holes without a connection."""
        old, stay = self.old, set(self.wishes.locked)
        for port in self.ports:
            if port.side is Side.STAY or (kind is Kind.KEEP and port.role is not Role.JUMPER):
                # What lies beside the board or on another part cannot stay there.
                parts = [c for k in port.ids if isinstance(c := old.objects.get(k), Component)]
                if port.side is Side.STAY or _is_legal(old, parts):
                    stay |= set(port.ids)
        known = {k for p in self.ports for k in p.ids}
        # Connectors that are no port, such as a shield of its own, are not understood well enough to move them.
        others = [c for c in old.components if c.id not in known and c.pad_nets and is_fixed(c)]
        return stay | {c.id for c in others if _is_legal(old, [c])}

    def _rails(self, bare: Board, parts: list[Component], kind: Kind) -> dict[int, list[Place]]:
        """The places at the edges that the plan allows."""
        ends = kind in (Kind.FLOW, Kind.POWER)  # a step in the edge is no end of the board
        ids = {c.id for c in parts}
        chosen = {p.key for p in self.ports if p.side is not Side.AUTO}
        empty = Board({k: o for k, o in bare.objects.items() if k not in ids})
        rails = {}
        for i, comp in enumerate(parts):
            if comp.id not in self.sides:
                continue
            places = edge_places(empty, comp, self.sides[comp.id])
            if not places and comp.id not in chosen and kind is not Kind.ONE_SIDE:
                places = edge_places(empty, comp, EDGES)
                if not places:
                    continue  # too large for any edge, so it goes wherever there is room
                self.nowhere.append(comp.ref)
                rails[i] = places
                continue
            if not places:
                where = " or ".join(s.value.lower() for s in self.sides[comp.id])
                raise OperationError(f"{comp.ref} finds no room at the {where} edge")
            if ends and len(self.sides[comp.id]) == 1 and comp.id not in chosen:
                places = _outermost(bare, self.sides[comp.id][0], places)
            rails[i] = places
        return rails


def _names_on_board(board: Board, ids: Iterable[str]) -> None:
    """Names beyond the edge go to another side of their parts."""
    rim = board.rim
    assert rim

    def inside(comp: Component) -> bool:
        return all(rim.contains(p) for stroke in board.label(comp) for p in stroke.points)

    for key in ids:
        comp = board.objects[key]
        assert isinstance(comp, Component)
        if comp.label is LabelPlace.HIDDEN or inside(comp):
            continue
        others = (replace(comp, label=place) for place in LabelPlace if place not in (LabelPlace.HIDDEN, comp.label))
        if found := next((c for c in others if inside(c)), None):
            board.apply({key: found})


def _outermost(board: Board, side: Side, places: list[Place]) -> list[Place]:
    """Those close to the end of the board, for shapes whose edge has steps."""
    assert board.outline
    x0, y0, x1, y1 = bbox_of(board.outline.points)
    dx, dy = OUTWARD[side]
    reach = [p[0] * dx + p[1] * dy for p in places]
    least = max(reach) - END * ((x1 - x0) if dx else (y1 - y0))
    return [p for p, r in zip(places, reach, strict=True) if r >= least]


def _same(a: Board, b: Board) -> bool:
    """Whether all parts are at nearly the same places."""
    if a.outline != b.outline:
        return False
    others = {c.id: c for c in b.components}
    return all(
        dist(c.position, others[c.id].position) < mm(1) and c.rotation == others[c.id].rotation for c in a.components
    )


# -- measuring -----------------------------------------------------------------


def _sides(board: Board, ports: Sequence[Port]) -> dict[str, Side | None]:
    return {
        p.key: side_of(board, c)
        for p in ports
        if p.role is not Role.LIGHTS and isinstance(c := board.objects.get(p.key), Component)
    }


def _measure(board: Board, sheet: Schematic | None, ports: Sequence[Port], wishes: Wishes) -> Measures:
    checked = check_board(board)
    issues = [i for i in checked.result.issues if i.severity is Severity.ERROR and i.code != "unrouted"]
    sides = _sides(board, ports)
    edgy = [p for p in ports if p.role not in (Role.LIGHTS, Role.JUMPER) and p.side is not Side.ANYWHERE]
    pins = [p.closest for p in supply_pins(sheet, board)] if sheet else []
    gaps = [g for g in pins if g is not None]
    assert board.outline
    x0, y0, x1, y1 = bbox_of(board.outline.points)
    hot = _distances(board, wishes.heat)
    needs = widths_for(wishes.currents)
    full = usual_area(board)
    planes = [z.net for z in board.zones if z.net and abs(polygon_area(z.points)) >= MOST * full]
    loud = _closest(board, quiet_pairs(board, wishes.noise))
    fast = net_lengths(board, wishes.fast or ())
    far = max(fast, key=lambda n: (fast[n], n), default=None)
    return Measures(
        length=connection_length(board),
        crossings=_crossings(board),
        missing=len(checked.conn.rats),
        errors=len(issues),
        traces=traces_length(board),
        vias=len(board.vias),
        signal_vias=sum(v.net not in planes for v in board.vias),
        at_edge=(sum(sides.get(p.key) is not None for p in edgy), len(edgy)),
        apart=_apart(board, ports),
        capacitors=max(gaps, default=None),
        open=[(r.a, r.b) for r in checked.conn.rats],
        size=(x1 - x0, y1 - y0),
        space=_space(board),
        heat=sum(keep for *_, keep in hot) / len(hot) if hot else None,
        closest=min(hot, key=lambda h: h[3])[:3] if hot else None,
        thin={board.net_name(n): (w, needs[n]) for n, w in too_thin(board, wishes.currents, planes).items()},
        wide=len(needs),
        noise=sum(keep for *_, keep in loud) / len(loud) if loud else None,
        noisiest=min(loud, key=lambda h: h[3])[:3] if loud else None,
        fast=sum(fast.values()) if fast else None,
        longest=(board.net_name(far), fast[far]) if far else None,
    )


def _space(board: Board) -> float:
    """How much room there is around the parts. Neighbours count on the same side only."""
    boxes = [(c.side, bbox_of(c.courtyard())) for c in board.components if c.pad_nets]
    total = 0.0
    for i, (side, a) in enumerate(boxes):
        near = (_between(a, b) for k, (other, b) in enumerate(boxes) if k != i and other is side)
        total += min(ENOUGH, max(0.0, min(near, default=ENOUGH))) / ENOUGH
    return total / len(boxes) if boxes else 1.0


def _between(a: BBox, b: BBox) -> float:
    """The free distance between two boxes."""
    dx, dy = max(a[0], b[0]) - min(a[2], b[2]), max(a[1], b[1]) - min(a[3], b[3])
    return math.hypot(max(0, dx), max(0, dy))


def _distances(board: Board, heat: Mapping[str, Heat]) -> list[tuple[str, str, float, float]]:
    """Every hot part with the closest one that it should be far from, the distance, and how good that is."""
    return _closest(board, far_apart(board.components, heat))


def _closest(board: Board, pairs: Iterable[tuple[str, str, int]]) -> list[tuple[str, str, float, float]]:
    """The worst pair of each part that should keep a distance."""
    worst: dict[str, tuple[str, str, float, float]] = {}
    for a, b, room in pairs:
        one, other = board.objects[a], board.objects[b]
        assert isinstance(one, Component) and isinstance(other, Component)
        gap = _between(bbox_of(one.courtyard()), bbox_of(other.courtyard()))
        found = one.ref, other.ref, gap, min(1.0, gap / room)
        if a not in worst or found[3] < worst[a][3]:
            worst[a] = found
    return list(worst.values())


def _too_close(board: Board, pairs: Iterable[tuple[str, str, int]]) -> float:
    """How much distance is missing between all pairs."""
    total = 0.0
    for a, b, room in pairs:
        one, other = board.objects[a], board.objects[b]
        assert isinstance(one, Component) and isinstance(other, Component)
        total += max(0.0, room - _between(bbox_of(one.courtyard()), bbox_of(other.courtyard())))
    return total


def _apart(board: Board, ports: Sequence[Port]) -> float | None:
    centers: dict[Role, list[Point]] = defaultdict(list)
    for port in ports:
        comp = board.objects.get(port.key)
        if isinstance(comp, Component):
            centers[port.role].append(comp.position)
    return min((dist(a, b) for a in centers[Role.INPUT] for b in centers[Role.OUTPUT]), default=None)


def _crossings(board: Board) -> int | None:
    """How often the straight connections of different nets cross. Each crossing needs a via or a detour."""
    planes = {z.net for z in board.zones}
    nets: dict[str, list[Point]] = defaultdict(list)
    for pad in board.all_pads():
        if pad.net and pad.net not in planes:
            nets[pad.net].append(pad.center)
    lines: list[tuple[BBox, Point, Point, str]] = []
    for net, points in nets.items():
        lines += [(bbox_of((a, b)), a, b, net) for a, b in _tree_lines(points)]
    if len(lines) > MOST_LINES:
        return None
    lines.sort(key=lambda line: line[0])
    count = 0
    for i, (box, a, b, net) in enumerate(lines):
        breathe()
        for other, c, d, name in lines[i + 1 :]:
            if other[0] > box[2]:
                break
            if name != net and other[1] <= box[3] and other[3] >= box[1] and segments_intersect(a, b, c, d):
                count += 1
    return count


def _tree_lines(points: list[Point]) -> list[tuple[Point, Point]]:
    waiting = {k: (dist(points[0], points[k]), 0) for k in range(1, len(points))}
    lines = []
    while waiting:
        k = min(waiting, key=lambda i: waiting[i])
        lines.append((points[waiting.pop(k)[1]], points[k]))
        for i, (gap, _) in waiting.items():
            if (d := dist(points[k], points[i])) < gap:
                waiting[i] = (d, k)
    return lines


# -- judging -------------------------------------------------------------------


def _judge(result: Comparison, made: list[Placement]) -> None:
    """Give points, put the best first, and say what speaks for and against each one."""
    every = [result.now, *made]
    shortest = min(p.measures.length for p in every) or 1.0
    # A board on which nothing finds room is no measure for how small it can be.
    sound = [p for p in every if (p is not result.now or result.fits_now) and not _faults(p, result.routed)] or every
    smallest = min(p.measures.area for p in sound) if result.sized else None
    quickest = min((p.measures.fast for p in every if p.measures.fast), default=None)
    for one in every:
        sides = None
        if any(p.shape is Shape.BOTH for p in every) and not two_sided(result.now.board):
            sides = 0.0 if one.shape is Shape.BOTH else 1.0
        one.score = _points(one.measures, shortest, result.routed, smallest, result.wishes.goal, quickest, sides)
    result.found = sorted(made, key=lambda p: _rank(p, result.routed))
    # What costs more than it brings comes after everything that works as well.
    poor = [p for p in result.found if not result.worth_it(p)]
    result.found = [p for p in result.found if p not in poor]
    for one in poor:
        faults = _faults(one, result.routed)
        at = next((k for k, p in enumerate(result.found) if _faults(p, result.routed) > faults), len(result.found))
        result.found.insert(at, one)
    for one in result.found:
        _explain(one, result, made)


#: How much each measure counts: for a balance of all, and where the user has another goal.
WEIGHTS = {
    "length": 25,
    "routing": 25,
    "edge": 20,
    "apart": 20,
    "capacitors": 10,
    "area": 30,
    "heat": 15,
    "noise": 15,
    "fast": 15,
    "sides": 10,
    "current": 15,
}
GOALS: dict[Goal, dict[str, int]] = {
    Goal.BALANCED: {},
    Goal.SMALL: {"area": 120, "sides": 3, "length": 15, "routing": 15, "apart": 5},
    Goal.CHEAP: {"area": 70, "sides": 50, "routing": 35, "length": 10, "apart": 5},
    Goal.SOLDER: {"space": 80, "sides": 40, "area": 10, "length": 15, "apart": 10},
    Goal.SIGNALS: {"length": 35, "routing": 40, "apart": 35, "capacitors": 30, "area": 5, "noise": 40, "fast": 40},
}


def _points(
    m: Measures,
    shortest: float,
    routed: bool,
    smallest: float | None = None,
    goal: Goal = Goal.BALANCED,
    quickest: float | None = None,
    sides: float | None = None,
) -> float:
    """From 0 to 100. What this board has nothing of does not count."""
    parts = {"length": shortest / m.length if m.length else 1.0, "space": m.space}
    if routed:
        # Every via and every detour costs a little, a missing connection a lot.
        detour = m.traces / m.length if m.length and m.traces else 1.0
        parts["routing"] = 1 / (1 + m.missing) / (1 + 0.02 * m.signal_vias + 0.2 * max(0.0, detour - 1))
        if m.wide:
            parts["current"] = 1 - len(m.thin) / m.wide
    elif m.crossings is not None:
        parts["routing"] = 1 / (1 + m.crossings / 10)
    if m.at_edge[1]:
        parts["edge"] = m.at_edge[0] / m.at_edge[1]
    if m.apart is not None:
        parts["apart"] = min(1.0, m.apart / (0.8 * max(m.size)))
    if smallest and m.area:
        parts["area"] = min(1.0, smallest / m.area)
    if m.capacitors is not None:
        parts["capacitors"] = min(1.0, CLOSE / max(1.0, m.capacitors))
    if m.heat is not None:
        parts["heat"] = m.heat
    if m.noise is not None:
        parts["noise"] = m.noise
    if quickest and m.fast:
        parts["fast"] = quickest / m.fast
    if sides is not None:
        parts["sides"] = sides
    weights = WEIGHTS | GOALS[goal]
    return 100 * sum(weights.get(k, 0) * v for k, v in parts.items()) / sum(weights.get(k, 0) for k in parts)


def _explain(one: Placement, result: Comparison, made: list[Placement]) -> None:
    """The reasons, those that set it apart from the others first."""
    m, now = one.measures, result.now.measures
    span = max(m.size)
    good: list[str] = []
    weak: list[str] = []
    usual: list[str] = []  # good as well, but mostly true for all suggestions
    if m.errors:
        weak.append(f"The design rules check reports {m.errors} {'error' if m.errors == 1 else 'errors'}")
    if result.routed and m.missing:
        weak.append(f"{m.missing} {'connection finds' if m.missing == 1 else 'connections find'} no way")
    if one.spilled:
        names = ", ".join(one.spilled[:5]) + (f" and {len(one.spilled) - 5} more" if len(one.spilled) > 5 else "")
        weak.append(f"No room for {names} at the edge meant for {'it' if len(one.spilled) == 1 else 'them'}")
    if one.shape:
        _explain_edge(one, result, good, weak)
    if m.apart is not None:
        text = f"{m.apart / 1e6:.0f} mm between input and output"
        if m.apart >= 0.6 * span:
            good.append(text)
        elif m.apart < 0.4 * span:
            weak.append(f"Only {text}")
    if len(made) > 1 and m.length == min(p.measures.length for p in made):
        good.append("It has the shortest connections of all suggestions")
    if result.fits_now and now.length:
        share = m.length / now.length - 1
        if abs(share) >= 0.03:
            text = f"Connections are {abs(share):.0%} {'shorter' if share < 0 else 'longer'} than now"
            (good if share < 0 else weak).append(text)
    counts = (
        (m.signal_vias, now.signal_vias, "Signal vias")
        if result.routed
        else (m.crossings, now.crossings, "Crossing connections")
    )
    if result.fits_now and counts[0] is not None and counts[1] is not None and counts[0] != counts[1]:
        compared = now.missing == 0 or not result.routed
        if compared:
            (good if counts[0] < counts[1] else weak).append(f"{counts[2]}: {counts[1]} now, {counts[0]} here")
    stitches = now.vias - now.signal_vias - m.vias + m.signal_vias
    if result.routed and stitches > 5:
        weak.append(
            f"{stitches} vias to ground or supply areas are gone. Add them again where heat or current needs them"
        )
    if result.routed and not m.missing:
        usual.append("All connections are routed")
    if m.at_edge[1]:
        there, count = m.at_edge
        if there == count:
            usual.append("All connectors and controls are at an edge" if count > 1 else "The connector is at an edge")
        elif result.fits_now and there > now.at_edge[0]:
            good.append(f"{there} of {count} connectors and controls are at an edge, instead of {now.at_edge[0]}")
        else:
            weak.append(f"{count - there} of {count} connectors and controls are not at an edge")
    if m.capacitors is not None:
        text = f"{m.capacitors / 1e6:.1f} mm from a supply pin to its capacitor"
        if m.capacitors <= CLOSE:
            usual.append(f"At most {text}")
        elif m.capacitors > CLOSE + mm(1):
            weak.append(f"Up to {text}")
    whole = usual_area(one.board)
    if any(MOST * whole <= abs(polygon_area(z.points)) < WHOLE * whole for z in one.board.zones):
        weak.append("A copper zone leaves a part of the board free. Check that this still suits the new places")
    if result.wishes.goal is Goal.SOLDER and abs(m.space - now.space) >= 0.05:
        text = f"{'More' if m.space > now.space else 'Less'} room around the parts for soldering than now"
        (good if m.space > now.space else weak).insert(0, text)
    if m.closest and m.heat is not None:
        hot, other, gap = m.closest
        if m.heat >= 0.95:
            usual.append("Hot parts keep their distance from what heat can harm")
        else:
            weak.append(f"{hot} gets warm, and {other} is only {gap / 1e6:.1f} mm away")
    if m.noisiest and m.noise is not None:
        loud, other, gap = m.noisiest
        if m.noise >= 0.95:
            usual.append("Parts that make noise are far from sensitive ones")
        elif now.noise is not None and result.fits_now and m.noise >= now.noise + 0.1:
            good.append(f"Sensitive parts are farther from noise than now, {other} the least: {gap / 1e6:.1f} mm")
        else:
            weak.append(f"{loud} makes noise, and {other} is only {gap / 1e6:.1f} mm away")
    if m.fast and now.fast and m.longest and result.fits_now:
        share = m.fast / now.fast - 1
        text = f"{m.longest[0]} is the longest with {m.longest[1] / 1e6:.0f} mm in a straight line"
        if abs(share) >= 0.05:
            line = f"Fast signals are {abs(share):.0%} {'shorter' if share < 0 else 'longer'} than now, {text}"
            (good if share < 0 else weak).append(line)
        else:
            usual.append(f"Fast signals are as long as now, {text}")
    for net, (width, needed) in list(m.thin.items())[:3]:
        weak.append(f"{net} is {width / 1e6:.2f} mm wide somewhere, but its current needs {needed / 1e6:.2f} mm")
    if result.routed and m.wide and not m.thin:
        usual.append("Traces for strong currents are wide enough")
    good += usual
    one.good, one.weak = good, weak


def _explain_edge(one: Placement, result: Comparison, good: list[str], weak: list[str]) -> None:
    """What the new edge of the board brings, and what it costs."""
    m, now, old = one.measures, result.now.measures, result.now.board
    a, b = usual_area(one.board), usual_area(result.now.board)
    share = a / b - 1
    if abs(share) >= 0.03:
        text = f"The board is {abs(share):.0%} {'smaller' if share < 0 else 'larger'}: {a / 1e14:.1f} cm² instead of "
        (good if share < 0 else weak).append(text + f"{b / 1e14:.1f} cm²")
    if max(now.size) > CHEAP >= max(m.size):
        good.append("It fits into 100 × 100 mm, up to which many makers have their lowest price")
    if one.shape is Shape.BOTH:
        count = sum(c.side is SIDES[1] for c in one.board.components) - sum(c.side is SIDES[1] for c in old.components)
        saving = result.saving(one)
        if saving is not None and saving >= 0.01:
            good.append(f"It is {saving:.0%} smaller than the best board with its parts as they are")
        if not result.worth_it(one):
            weak.append("That is hardly worth parts on both sides")
        weak.append(f"{count} parts are on the bottom, so the board is assembled twice, which costs more")
    if one.shape in (Shape.ROUND, Shape.CUT):
        weak.append("Makers usually charge for the whole rectangle around it")
    if not result.routed:
        how = "" if result.dense else ". Turn on Draw the traces too for that"
        weak.append(f"Whether the traces fit is not checked{how}")
    holes = [c for c in one.board.components if not c.pad_nets and old.objects.get(c.id) != c]
    if holes:
        weak.append(f"{len(holes)} mounting {'hole is' if len(holes) == 1 else 'holes are'} at other places")


def placement_of(board: Board, sheet: Schematic | None, kind: Kind, wanted: Callable[[], bool]) -> Placement:
    """The placement of one plan, for orders in the chat."""
    plans = compare_placements(board, sheet, kinds=(kind,), wanted=wanted)
    return plans.found[0]


def moved_ports(ports: Sequence[Port], key: str, **what: object) -> list[Port]:
    """The list with one port corrected."""
    return [replace(p, **what) if p.key == key else p for p in ports]  # type: ignore[arg-type]


def changes_for(target: Board, bases: Iterable[Board], current: Board) -> Changes | None:
    """What makes the board that the user has now into a suggested one.

    The suggestion was worked out for another state of the board, one of ``bases``. Parts, traces and texts may be
    somewhere else by now. None when something changed that the suggestion did not know about."""
    for base in bases:
        keys = base.objects.keys() | current.objects.keys()
        if not any(_matters(base.objects.get(k), current.objects.get(k), target.objects.get(k)) for k in keys):
            own = {
                k
                for k, o in current.objects.items()
                if isinstance(o, SilkText) and o != base.objects.get(k)  # written or changed since
            }
            gone = {k for k, o in base.objects.items() if isinstance(o, SilkText) and k not in current.objects}
            return {k: v for k, v in difference(current, target).items() if k not in own | gone}
    return None


def _matters(old: BoardObject | None, new: BoardObject | None, target: BoardObject | None) -> bool:
    if old == new or isinstance(old or new, (Trace, Via, SilkText)):
        return False
    if isinstance(old, Component) and isinstance(new, Component) and isinstance(target, Component):
        # Its place does not matter when the suggestion gives it another one anyway.
        placed = replace(new, position=old.position, rotation=old.rotation, side=old.side, label=old.label)
        moves = (target.position, target.rotation, target.side) != (old.position, old.rotation, old.side)
        return placed != old or not moves
    return True
