"""The board model.

Every design object is an immutable dataclass with a stable ``id``. A
:class:`Board` is a dictionary of them, and an edit replaces whole objects.
Undo, autosave and "did anything change" therefore never depend on how an
individual edit was written.
"""

from __future__ import annotations

import math
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from functools import lru_cache
from typing import Any

from .edge import Radii, Rim, rim_of, rounded
from .geometry import BBox, Point, Shape, bbox_of, bbox_union, local_to_board, rect_points, rotate_about
from .lettering import FONTS, paragraph, text_strokes, text_width
from .output_settings import OUTPUT_ID, ModelRef, OutputSettings
from .pacing import breathe
from .rules import INHERIT, RULES_ID, DesignRules, NetLimits

INFO_ID = "info"
STACK_ID = "layers"
OUTLINE_ID = "outline"
#: Dielectric constant of usual board material (FR-4).
FR4 = 4.4
#: Usual distance from an outer layer to the next one on boards with inner layers.
OUTER_GAP = 210_000
#: Line width of footprint silkscreen.
SILK_WIDTH = 150_000
#: Height of the reference on the silkscreen, and its distance from the part.
LABEL_HEIGHT = 1_000_000
LABEL_GAP = 200_000


class Layer(StrEnum):
    """A copper layer, in the order from top to bottom. A board has the outer two and the first few inner ones."""

    TOP = "top"
    IN1 = "in1"
    IN2 = "in2"
    IN3 = "in3"
    IN4 = "in4"
    IN5 = "in5"
    IN6 = "in6"
    IN7 = "in7"
    IN8 = "in8"
    IN9 = "in9"
    IN10 = "in10"
    IN11 = "in11"
    IN12 = "in12"
    IN13 = "in13"
    IN14 = "in14"
    IN15 = "in15"
    IN16 = "in16"
    IN17 = "in17"
    IN18 = "in18"
    IN19 = "in19"
    IN20 = "in20"
    IN21 = "in21"
    IN22 = "in22"
    IN23 = "in23"
    IN24 = "in24"
    IN25 = "in25"
    IN26 = "in26"
    IN27 = "in27"
    IN28 = "in28"
    IN29 = "in29"
    IN30 = "in30"
    BOTTOM = "bottom"

    @property
    def other(self) -> Layer:
        """The other side of the board. Only for the two outer layers."""
        assert self in SIDES
        return Layer.BOTTOM if self is Layer.TOP else Layer.TOP

    @property
    def number(self) -> int:
        """Which inner layer this is, counted from the top beginning with 1, or 0 for an outer one."""
        return 0 if self in SIDES else int(self.value[2:])

    @property
    def label(self) -> str:
        return f"Inner copper {self.number}" if self.number else f"{self.value.capitalize()} copper"


#: The outer layers, which are also the two sides that a part can be on.
SIDES = (Layer.TOP, Layer.BOTTOM)
INNER_LAYERS = tuple(layer for layer in Layer if layer not in SIDES)


class PadShape(StrEnum):
    CIRCLE = "circle"
    OVAL = "oval"
    RECT = "rect"
    ROUNDRECT = "roundrect"


class PadKind(StrEnum):
    THROUGH = "through"  # plated hole, copper on every layer
    SMD = "smd"  # copper on the component's side only
    BACK = "back"  # copper on the other side only, as on an edge connector
    HOLE = "hole"  # unplated mounting hole, no copper


class LabelPlace(StrEnum):
    """Where a part's reference is printed."""

    ABOVE = "above"
    BELOW = "below"
    LEFT = "left"
    RIGHT = "right"
    CENTER = "center"
    HIDDEN = "hidden"


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:16]}"


@dataclass(frozen=True, slots=True)
class PadDef:
    """A pad in footprint-local coordinates."""

    number: str
    x: int
    y: int
    width: int
    height: int
    shape: PadShape = PadShape.RECT
    kind: PadKind = PadKind.SMD
    drill: int = 0
    name: str = ""
    #: Turned about its own middle, for pads that are not in line with the footprint.
    rotation: float = 0.0
    #: Corner radius of a rounded rectangle; None is a quarter of the shorter side.
    corner: int | None = None

    def local_shape(self) -> Shape:
        shape = self._upright()
        if not self.rotation:
            return shape
        return Shape(tuple(rotate_about(p, (self.x, self.y), self.rotation) for p in shape.points), shape.radius)

    def _upright(self) -> Shape:
        w, h = self.width, self.height
        if self.shape in (PadShape.CIRCLE, PadShape.OVAL):
            r = min(w, h) // 2
            dx, dy = w // 2 - r, h // 2 - r
            if dx == 0 and dy == 0:
                return Shape(((self.x, self.y),), r)
            return Shape(((self.x - dx, self.y - dy), (self.x + dx, self.y + dy)), r)
        r = 0
        if self.shape is PadShape.ROUNDRECT:
            r = min(w, h) // 4 if self.corner is None else min(self.corner, (min(w, h) - 1) // 2)
        corners = rect_points(w - 2 * r, h - 2 * r)
        return Shape(tuple((self.x + cx, self.y + cy) for cx, cy in corners), r)


@dataclass(frozen=True, slots=True)
class SilkShape:
    """Silkscreen drawing: a polyline, or a circle (one point and a radius)."""

    points: tuple[Point, ...]
    radius: int = 0


@dataclass(frozen=True, slots=True)
class FootprintDef:
    name: str
    category: str
    description: str
    prefix: str  # reference designator prefix, e.g. "R"
    pads: tuple[PadDef, ...]
    silk: tuple[SilkShape, ...]
    courtyard: BBox
    #: The 3D model that its library gives it. A model chosen for the board comes first.
    model: ModelRef | None = None

    @property
    def pad_numbers(self) -> list[str]:
        """Distinct electrical pad numbers, in footprint order."""
        return list(dict.fromkeys(p.number for p in self.pads if p.kind is not PadKind.HOLE))


@dataclass(frozen=True, slots=True)
class BoardInfo:
    title: str = ""
    revision: str = ""
    author: str = ""
    id: str = INFO_ID


@dataclass(frozen=True, slots=True)
class Gap:
    """The material between two neighbouring copper layers."""

    height: int
    er: float = FR4


@dataclass(frozen=True, slots=True)
class LayerStack:
    """The copper layers of a board."""

    #: Names of the inner layers from top to bottom, such as "GND". A name may be empty.
    inner: tuple[str, ...] = ()
    id: str = STACK_ID
    #: What is between the layers from top to bottom, or nothing when it is not known: see :attr:`Board.gaps`.
    gaps: tuple[Gap, ...] = ()

    @property
    def layers(self) -> tuple[Layer, ...]:
        """All copper layers from top to bottom."""
        return (Layer.TOP, *INNER_LAYERS[: len(self.inner)], Layer.BOTTOM)


@dataclass(frozen=True, slots=True)
class Net:
    id: str
    name: str
    net_class: str | None = None
    #: Limits set for this net alone; they win over its class and the board.
    limits: NetLimits = INHERIT
    #: The group of nets that are to be equally long, if it is in one.
    length_group: str | None = None


class _Edge:
    """A closed line of corners that can be round."""

    __slots__ = ()
    corners: tuple[Point, ...]
    radii: Radii

    @property
    def points(self) -> tuple[Point, ...]:
        """The edge as it is made, with its curves as short lines."""
        return rounded(self.corners, self.radii)

    @property
    def is_rectangle(self) -> bool:
        """Whether it has the corners of a rectangle, round or not."""
        x0, y0, x1, y1 = bbox_of(self.corners)
        return len(self.corners) == 4 and set(self.corners) == {(x0, y0), (x1, y0), (x1, y1), (x0, y1)}

    @property
    def is_circle(self) -> bool:
        x0, y0, x1, y1 = bbox_of(self.corners)
        return self.is_rectangle and x1 - x0 == y1 - y0 and len(self.radii) == 4 and 2 * min(self.radii) >= x1 - x0 - 1

    @property
    def radius_list(self) -> Radii:
        """One radius for every corner."""
        return self.radii or (0,) * len(self.corners)


@dataclass(frozen=True, slots=True)
class Outline(_Edge):
    corners: tuple[Point, ...]
    #: One for every corner, or nothing when all of them are sharp.
    radii: Radii = ()
    id: str = OUTLINE_ID


@dataclass(frozen=True, slots=True)
class Cutout(_Edge):
    """A hole or slot of any shape through the board, without copper on its wall."""

    id: str
    corners: tuple[Point, ...]
    radii: Radii = ()


@dataclass(frozen=True, slots=True)
class Component:
    id: str
    ref: str
    value: str
    footprint: FootprintDef
    position: Point
    rotation: float = 0.0
    side: Layer = Layer.TOP
    #: (pad number, net id) pairs, sorted by pad number; unassigned pads are absent.
    pad_nets: tuple[tuple[str, str], ...] = ()
    #: Id of the schematic symbol this part belongs to; None for parts that only exist on the board.
    symbol: str | None = None
    label: LabelPlace = LabelPlace.ABOVE
    #: A 3D model of its own, for a part that should differ from the others with its footprint.
    model: ModelRef | None = None

    def shape_ref(self, output: OutputSettings) -> ModelRef | None:
        """The 3D model that counts: its own, the one chosen for the footprint, or that of the library."""
        if self.model is not None:
            return self.model if self.model.path else None
        return output.model(self.footprint.name) or self.footprint.model

    def net_of(self, number: str) -> str | None:
        return dict(self.pad_nets).get(number)

    def to_board(self, p: Point) -> Point:
        return local_to_board(p, self.position, self.rotation, self.side is Layer.BOTTOM)

    def courtyard(self) -> tuple[Point, ...]:
        x0, y0, x1, y1 = self.footprint.courtyard
        return tuple(self.to_board(p) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)))


@dataclass(frozen=True, slots=True)
class Trace:
    id: str
    layer: Layer
    start: Point
    end: Point
    width: int
    net: str | None = None

    def shape(self) -> Shape:
        return Shape((self.start, self.end), self.width // 2)


@dataclass(frozen=True, slots=True)
class Via:
    id: str
    position: Point
    diameter: int
    drill: int
    net: str | None = None

    def shape(self) -> Shape:
        return Shape((self.position,), self.diameter // 2)


class PadConnection(StrEnum):
    """How a zone joins the pads of its own net."""

    THERMAL = "thermal"  # by thin spokes, which makes soldering easier
    THERMAL_HOLES = "holes"  # spokes for through-hole pads only
    SOLID = "solid"


class Islands(StrEnum):
    """What happens to parts of a zone that reach no pad, via or trace of its net."""

    REMOVE = "remove"
    KEEP = "keep"


@dataclass(frozen=True, slots=True)
class Zone:
    """An area to be filled with copper. The filling itself is always worked out anew."""

    id: str
    layer: Layer
    points: tuple[Point, ...]
    net: str | None = None
    clearance: int = 250_000
    min_width: int = 200_000
    connection: PadConnection = PadConnection.THERMAL
    thermal_gap: int = 300_000
    spoke_width: int = 400_000
    islands: Islands = Islands.REMOVE
    #: Zones with a higher number are filled first; others keep away from them.
    priority: int = 0


#: Most characters of a text on the silkscreen.
LONGEST_TEXT = 500


@dataclass(frozen=True, slots=True)
class SilkText:
    """Free text on the silkscreen. On the bottom it is mirrored, so that it reads well on the turned board."""

    id: str
    text: str
    position: Point  # its middle
    side: Layer = Layer.TOP
    #: One of :data:`lettering.FONTS`.
    font: str = "sans"
    #: Height of capitals, and width of the lines.
    height: int = 1_500_000
    thickness: int = 200_000
    rotation: float = 0.0

    def to_board(self, p: Point) -> Point:
        return local_to_board(p, self.position, self.rotation, self.side is Layer.BOTTOM)

    def strokes(self) -> tuple[Shape, ...]:
        return _place_text(self)

    def frame(self) -> tuple[Point, ...]:
        """The corners of the rectangle around the ink, turned with the text."""
        return _text_frame(self)


@lru_cache(maxsize=4096)
def _place_text(text: SilkText) -> tuple[Shape, ...]:
    return tuple(
        Shape((text.to_board(a), text.to_board(b)), text.thickness // 2)
        for line in paragraph(text.text, text.height, text.font)
        for a, b in zip(line, line[1:], strict=False)
    )


@lru_cache(maxsize=4096)
def _text_frame(text: SilkText) -> tuple[Point, ...]:
    ink = [p for line in paragraph(text.text, text.height, text.font) for p in line] or [(0, 0)]
    x0, y0, x1, y1 = bbox_of(ink, text.thickness // 2)
    return tuple(text.to_board(p) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1)))


BoardObject = (
    BoardInfo
    | LayerStack
    | DesignRules
    | OutputSettings
    | Net
    | Outline
    | Cutout
    | Component
    | Trace
    | Via
    | Zone
    | SilkText
)
#: Objects that describe the project rather than something on the board.
SETTINGS = (BoardInfo, LayerStack, DesignRules, OutputSettings)
#: Object id -> new value, or None to delete it.
Changes = dict[str, "BoardObject | None"]


@dataclass(frozen=True, slots=True)
class Pad:
    """A pad placed on the board, in board coordinates."""

    component_id: str
    index: int
    number: str
    label: str  # e.g. "U1.3"
    name: str
    center: Point
    shape: Shape
    layers: frozenset[Layer]
    kind: PadKind
    drill: int
    net: str | None


def place_pads(comp: Component, copper: Iterable[Layer] = SIDES) -> tuple[Pad, ...]:
    """The pads on a board with the given copper layers."""
    every = frozenset(copper)
    nets = dict(comp.pad_nets)
    result = []
    for index, pad in enumerate(comp.footprint.pads):
        local = pad.local_shape()
        if pad.kind is PadKind.THROUGH:
            layers = every
        elif pad.kind is PadKind.SMD:
            layers = frozenset((comp.side,))
        elif pad.kind is PadKind.BACK:
            layers = frozenset((comp.side.other,))
        else:
            layers = frozenset()
        result.append(
            Pad(
                component_id=comp.id,
                index=index,
                number=pad.number,
                label=f"{comp.ref}.{pad.number}" if pad.number else comp.ref,
                name=pad.name,
                center=comp.to_board((pad.x, pad.y)),
                shape=Shape(tuple(comp.to_board(p) for p in local.points), local.radius),
                layers=layers,
                kind=pad.kind,
                drill=pad.drill,
                net=nets.get(pad.number) if pad.kind is not PadKind.HOLE else None,
            )
        )
    return tuple(result)


def place_silk(comp: Component) -> tuple[Shape, ...]:
    breathe()
    radius = SILK_WIDTH // 2
    strokes = []
    for shape in comp.footprint.silk:
        points = shape.points
        if len(points) == 1:  # a circle, as a polygon that is off by less than 1 %
            (x, y), r = points[0], shape.radius
            turns = [2 * math.pi * k / 24 for k in range(25)]
            points = tuple((x + round(r * math.cos(t)), y + round(r * math.sin(t))) for t in turns)
        placed = [comp.to_board(p) for p in points]
        strokes += [Shape((a, b), radius) for a, b in zip(placed, placed[1:], strict=False)]
    return tuple(strokes)


def label_spot(comp: Component, box: BBox) -> Point:
    """The middle of the reference beside a part with this extent."""
    x, y = (box[0] + box[2]) // 2, (box[1] + box[3]) // 2
    up = LABEL_HEIGHT // 2 + LABEL_GAP
    aside = text_width(comp.ref, LABEL_HEIGHT) // 2 + LABEL_GAP
    return {
        LabelPlace.ABOVE: (x, box[3] + up),
        LabelPlace.BELOW: (x, box[1] - up),
        LabelPlace.LEFT: (box[0] - aside, y),
        LabelPlace.RIGHT: (box[2] + aside, y),
    }.get(comp.label, (x, y))


def place_label(comp: Component, box: BBox) -> tuple[Shape, ...]:
    """The reference as silkscreen strokes. It always reads upright, whatever the part's rotation."""
    breathe()
    if comp.label is LabelPlace.HIDDEN or not comp.ref:
        return ()
    return tuple(
        Shape((a, b), SILK_WIDTH // 2)
        for line in text_strokes(comp.ref, LABEL_HEIGHT, label_spot(comp, box), comp.side is Layer.BOTTOM)
        for a, b in zip(line, line[1:], strict=False)
    )


class IntegrityError(ValueError):
    """An edit would leave the board inconsistent."""


class ObjectStore(ABC):
    """A dictionary of immutable objects that is only changed through :meth:`apply`."""

    objects: dict[str, Any]
    revision: int

    def apply(self, changes: Mapping[str, Any]) -> dict[str, Any]:
        """Apply changes and return the changes that would reverse them.

        The store is left untouched if the result would be inconsistent.
        """
        before = {key: self.objects.get(key) for key in changes}
        self._write(changes)
        try:
            self._check(changes)
        except IntegrityError:
            self._write(before)
            raise
        self.revision += 1
        return before

    def _write(self, changes: Mapping[str, Any]) -> None:
        for key, obj in changes.items():
            if obj is None:
                self.objects.pop(key, None)
            else:
                self.objects[key] = obj

    @abstractmethod
    def _check(self, changes: Mapping[str, Any]) -> None:
        """Raise IntegrityError if the store is not consistent after ``changes``."""


@dataclass(slots=True)
class Joints:
    """What meets at each point of a layer."""

    revision: int
    #: parts and vias with the middle of their copper there
    holders: dict[tuple[Point, Layer], list[str]] = field(default_factory=dict)
    #: traces that start or end there
    ends: dict[tuple[Point, Layer], list[str]] = field(default_factory=dict)


@dataclass
class Board(ObjectStore):
    objects: dict[str, BoardObject] = field(default_factory=dict)
    revision: int = 0
    _pads: dict[str, tuple[Component, tuple[Pad, ...]]] = field(default_factory=dict, repr=False, compare=False)
    _silk: dict[str, tuple[Component, tuple[Shape, ...]]] = field(default_factory=dict, repr=False, compare=False)
    _labels: dict[str, tuple[Component, tuple[Shape, ...]]] = field(default_factory=dict, repr=False, compare=False)

    #: (revision, fillings by zone id), kept by :func:`zones.fill_board`
    fills: Any = field(default=None, repr=False, compare=False)
    _joints: Joints | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        self.objects.setdefault(INFO_ID, BoardInfo())
        self.objects.setdefault(STACK_ID, LayerStack())
        self.objects.setdefault(RULES_ID, DesignRules())
        self.objects.setdefault(OUTPUT_ID, OutputSettings())

    def snapshot(self) -> Board:
        """A copy that stays as it is when this board is edited. Safe to read on another thread."""
        copy = Board(dict(self.objects), self.revision, dict(self._pads), dict(self._silk), dict(self._labels))
        copy.fills = self.fills
        return copy

    def _write(self, changes: Mapping[str, BoardObject | None]) -> None:
        super()._write(changes)
        if STACK_ID in changes:  # plated holes reach other layers now
            self._pads.clear()

    # -- typed access -----------------------------------------------------

    @property
    def info(self) -> BoardInfo:
        info = self.objects[INFO_ID]
        assert isinstance(info, BoardInfo)
        return info

    @property
    def stack(self) -> LayerStack:
        stack = self.objects[STACK_ID]
        assert isinstance(stack, LayerStack)
        return stack

    @property
    def layers(self) -> tuple[Layer, ...]:
        """The copper layers of this board from top to bottom."""
        return self.stack.layers

    @property
    def copper(self) -> frozenset[Layer]:
        """The same as a set: where vias and plated holes have copper."""
        return frozenset(self.stack.layers)

    @property
    def gaps(self) -> tuple[Gap, ...]:
        """What is between the copper layers. Without own values, what is usual for this thickness."""
        return self.stack.gaps or usual_gaps(self.output.thickness, len(self.layers))

    def clearance_between(self, a: str | None, b: str | None) -> int:
        """Smallest distance between the copper of two nets. The larger of their limits counts, except between
        the nets of a differential pair, which are close on purpose: there, only the limit of the board does."""
        if a and b and (pair := self.rules.pair_of(a)) and pair.other(a) == b:
            return self.rules.limits.clearance
        return max(self.net_limits(a).clearance or 0, self.net_limits(b).clearance or 0)

    def layer_name(self, layer: Layer) -> str:
        """For example "Inner copper 1 (GND)"."""
        inner = self.stack.inner
        name = inner[layer.number - 1] if 0 < layer.number <= len(inner) else ""
        return f"{layer.label} ({name})" if name else layer.label

    @property
    def rules(self) -> DesignRules:
        rules = self.objects[RULES_ID]
        assert isinstance(rules, DesignRules)
        return rules

    @property
    def output(self) -> OutputSettings:
        output = self.objects[OUTPUT_ID]
        assert isinstance(output, OutputSettings)
        return output

    def net_limits(self, net_id: str | None) -> NetLimits:
        """Limits in force for a net: its own, else its class's, else the board's."""
        net = self.objects.get(net_id) if net_id else None
        if isinstance(net, Net):
            return net.limits.over(self.rules.inherited(net.net_class))
        return self.rules.board_limits()

    @property
    def outline(self) -> Outline | None:
        outline = self.objects.get(OUTLINE_ID)
        return outline if isinstance(outline, Outline) else None

    @property
    def cutouts(self) -> list[Cutout]:
        return [o for o in self.objects.values() if isinstance(o, Cutout)]

    @property
    def rim(self) -> Rim | None:
        """The edges of the board and its cut-outs. None without a usable outline."""
        outline = self.outline
        return rim_of(outline.points, tuple(c.points for c in self.cutouts)) if outline else None

    @property
    def components(self) -> list[Component]:
        return [o for o in self.objects.values() if isinstance(o, Component)]

    @property
    def footprints(self) -> dict[str, FootprintDef]:
        """Footprints of the parts on the board, by name."""
        return {c.footprint.name: c.footprint for c in self.components}

    @property
    def traces(self) -> list[Trace]:
        return [o for o in self.objects.values() if isinstance(o, Trace)]

    @property
    def vias(self) -> list[Via]:
        return [o for o in self.objects.values() if isinstance(o, Via)]

    @property
    def zones(self) -> list[Zone]:
        return [o for o in self.objects.values() if isinstance(o, Zone)]

    @property
    def texts(self) -> list[SilkText]:
        return [o for o in self.objects.values() if isinstance(o, SilkText)]

    @property
    def nets(self) -> list[Net]:
        return sorted((o for o in self.objects.values() if isinstance(o, Net)), key=lambda n: natural_key(n.name))

    def net_name(self, net_id: str | None) -> str:
        net = self.objects.get(net_id) if net_id else None
        return net.name if isinstance(net, Net) else "(no net)"

    def net_by_name(self, name: str) -> Net | None:
        folded = name.casefold()
        return next((n for n in self.nets if n.name.casefold() == folded), None)

    def pads(self, comp: Component) -> tuple[Pad, ...]:
        cached = self._pads.get(comp.id)
        if cached and cached[0] is comp:
            return cached[1]
        pads = place_pads(comp, self.layers)
        self._pads[comp.id] = (comp, pads)
        return pads

    def silk(self, comp: Component) -> tuple[Shape, ...]:
        """The part's silkscreen strokes on the board."""
        cached = self._silk.get(comp.id)
        if cached and cached[0] is comp:
            return cached[1]
        strokes = place_silk(comp)
        self._silk[comp.id] = (comp, strokes)
        return strokes

    def label(self, comp: Component) -> tuple[Shape, ...]:
        """The part's reference as printed on the board."""
        cached = self._labels.get(comp.id)
        if cached and cached[0] is comp:
            return cached[1]
        box = self.object_bbox(comp)
        assert box
        strokes = place_label(comp, box)
        self._labels[comp.id] = (comp, strokes)
        return strokes

    def all_pads(self) -> Iterable[Pad]:
        for comp in self.components:
            breathe()
            yield from self.pads(comp)

    def joints(self) -> Joints:
        """Where traces are attached. Remembered until the board changes."""
        if self._joints is None or self._joints.revision != self.revision:
            found, every = Joints(self.revision), self.layers
            for obj in self.objects.values():
                if isinstance(obj, Trace):
                    for at in {obj.start, obj.end}:
                        found.ends.setdefault((at, obj.layer), []).append(obj.id)
                elif isinstance(obj, Component):
                    for pad in self.pads(obj):
                        for layer in pad.layers:
                            found.holders.setdefault((pad.center, layer), []).append(obj.id)
                elif isinstance(obj, Via):
                    for layer in every:
                        found.holders.setdefault((obj.position, layer), []).append(obj.id)
            self._joints = found
        return self._joints

    def pad_labels_on(self, net_id: str) -> list[str]:
        labels = {p.label for p in self.all_pads() if p.net == net_id}
        return sorted(labels, key=natural_key)

    # -- extents ----------------------------------------------------------

    def object_bbox(self, obj: BoardObject) -> BBox | None:
        if isinstance(obj, Component):
            boxes = [p.shape.bbox for p in self.pads(obj)]
            boxes.append(bbox_of(obj.courtyard()))
            return bbox_union(boxes)
        if isinstance(obj, (Trace, Via)):
            return obj.shape().bbox
        if isinstance(obj, SilkText):
            return bbox_of(obj.frame())
        if isinstance(obj, (Outline, Cutout, Zone)):
            return bbox_of(obj.points)
        return None

    def bbox(self, ids: Iterable[str] | None = None) -> BBox | None:
        objs = self.objects.values() if ids is None else [self.objects[i] for i in ids if i in self.objects]
        return bbox_union(b for o in objs if (b := self.object_bbox(o)))

    # -- editing ----------------------------------------------------------

    def _check(self, changes: Mapping[str, BoardObject | None]) -> None:
        if INFO_ID not in self.objects:
            raise IntegrityError("The board information cannot be deleted")
        if any(key not in self.objects for key in (RULES_ID, OUTPUT_ID, STACK_ID)):
            raise IntegrityError("The settings of the board cannot be deleted")
        for key, obj in changes.items():
            if obj is not None and obj.id != key:
                raise IntegrityError(f"Object {obj.id} was stored under {key}")
        copper = self.copper
        if len(copper) != len(self.stack.inner) + len(SIDES):
            raise IntegrityError(f"A board can have up to {len(Layer)} copper layers")
        for obj in self.objects.values() if STACK_ID in changes else changes.values():
            if isinstance(obj, (Trace, Zone)) and obj.layer not in copper:
                raise IntegrityError(f"The board does not have the layer {obj.layer.label.lower()}")
            if isinstance(obj, LayerStack) and obj.gaps and len(obj.gaps) != len(copper) - 1:
                raise IntegrityError("There has to be one distance between every two copper layers")
            if isinstance(obj, Component) and obj.side not in SIDES:
                raise IntegrityError(f"{obj.ref} is inside the board")
            if isinstance(obj, SilkText) and (problem := text_problem(obj)):
                raise IntegrityError(problem)
        removed = {key for key in changes if key not in self.objects}
        # Removing something can orphan references anywhere, so look at everything then.
        suspects = self.objects.values() if removed else [o for o in changes.values() if o is not None]
        for obj in suspects:
            for net_id in net_refs(obj):
                if not isinstance(self.objects.get(net_id), Net):
                    raise IntegrityError(f"{obj.id} refers to a net that does not exist")
        if any(isinstance(o, Net) for o in changes.values()):
            names = [n.name.casefold() for n in self.nets]
            if len(set(names)) != len(names):
                raise IntegrityError("Two nets cannot have the same name")
            if "" in names:
                raise IntegrityError("A net needs a name")
        if RULES_ID in changes or any(isinstance(o, Net) for o in changes.values()):
            classes = {c.id for c in self.rules.classes}
            if any(n.net_class is not None and n.net_class not in classes for n in self.nets):
                raise IntegrityError("A net belongs to a net class that does not exist")
            groups = {g.id for g in self.rules.length_groups}
            if any(n.length_group is not None and n.length_group not in groups for n in self.nets):
                raise IntegrityError("A net belongs to a length group that does not exist")


def short_text(text: str, most: int = 24) -> str:
    """A text in one line, for lists and messages."""
    line = " ".join(text.split())
    return line if len(line) <= most else line[: most - 1].rstrip() + "…"


def text_problem(text: SilkText) -> str:
    """Why a text cannot be printed, or nothing."""
    if text.side not in SIDES:
        return "Text is printed on the top or the bottom of the board"
    if not text.text.strip():
        return "The text is empty"
    if len(text.text) > LONGEST_TEXT:
        return f"A text can have up to {LONGEST_TEXT} characters"
    if text.font not in FONTS:
        return f"There is no font {text.font}"
    if text.height < 100_000 or text.thickness < 10_000:
        return "Text has to be at least 0.1 mm high, with lines of at least 0.01 mm"
    if text.height > 200_000_000:
        return "Text can be up to 200 mm high"
    if text.thickness > text.height // 2:
        return "The lines of a text can be half as wide as it is high at most"
    return ""


def usual_gaps(thickness: int, layers: int) -> tuple[Gap, ...]:
    """Outer layers are close to their neighbours, and the rest of the thickness is shared out inside."""
    count = layers - 1
    if count < 3:
        return (Gap(thickness // count),) * count
    outer = min(OUTER_GAP, thickness // count)
    inside = Gap((thickness - 2 * outer) // (count - 2))
    return (Gap(outer), *(inside,) * (count - 2), Gap(outer))


def net_refs(obj: BoardObject) -> list[str]:
    if isinstance(obj, (Trace, Via, Zone)):
        return [obj.net] if obj.net else []
    if isinstance(obj, Component):
        return [net for _, net in obj.pad_nets]
    return []


@lru_cache(maxsize=50_000)
def natural_key(text: str) -> tuple[tuple[int, int, str], ...]:
    """Sort key that puts R2 before R10."""
    parts: list[tuple[int, int, str]] = []
    digits = ""
    letters = ""
    for ch in text.casefold() + "\0":
        if ch.isdecimal() and ch.isascii():
            if letters:
                parts.append((1, 0, letters))
                letters = ""
            digits += ch
        else:
            if digits:
                parts.append((0, int(digits), ""))
                digits = ""
            letters += ch
    return tuple(parts)
