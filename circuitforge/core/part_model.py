"""A symbol or footprint while it is being drawn.

A definition is one immutable object. For editing it is taken apart into
objects with ids in an :class:`ObjectStore`, so that undo works as it does
for boards and schematics. ``build`` puts the definition together again.
"""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from .checks import Severity
from .geometry import BBox, Point, Shape, bbox_of, bbox_union, dist, normalize_angle, rotate_about
from .library import footprint_library
from .model import (
    SILK_WIDTH,
    FootprintDef,
    IntegrityError,
    ObjectStore,
    PadDef,
    PadKind,
    PadShape,
    SilkShape,
    natural_key,
)
from .ops import OperationError
from .output_settings import ModelRef
from .schematic import GRID, PinDef, SymbolDef, SymbolShape
from .strokes import swept
from .units import mm
from .user_library import CATEGORY, LibraryError, clean_name, is_builtin

INFO = "info"
#: Room around pads and drawing when the courtyard is worked out.
MARGIN = mm(0.25)
#: Copper that should be left around a hole.
RING = mm(0.15)
VECTORS = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}


@dataclass(frozen=True, slots=True)
class FootprintInfo:
    name: str = ""
    category: str = CATEGORY
    description: str = ""
    prefix: str = "U"
    courtyard: BBox | None = None  # None: worked out from what is drawn
    model: ModelRef | None = None  # goes along unchanged
    id: str = INFO


@dataclass(frozen=True, slots=True)
class SymbolInfo:
    name: str = ""
    category: str = CATEGORY
    description: str = ""
    prefix: str = "U"
    value: str = ""
    footprints: tuple[str, ...] = ()
    power: bool = False
    show_pins: bool = True
    show_names: bool | None = True
    id: str = INFO


@dataclass(frozen=True, slots=True)
class PadItem:
    id: str
    pad: PadDef


@dataclass(frozen=True, slots=True)
class PinItem:
    id: str
    pin: PinDef


@dataclass(frozen=True, slots=True)
class DrawItem:
    """A polyline, or a circle when there is one point and a radius."""

    id: str
    points: tuple[Point, ...]
    radius: int = 0
    filled: bool = False


Item = PadItem | PinItem | DrawItem
ItemChanges = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Problem:
    severity: Severity  # errors keep the part from being saved
    text: str
    objects: tuple[str, ...] = ()


@dataclass
class PartModel(ObjectStore):
    """What footprints and symbols have in common."""

    objects: dict[str, Any] = field(default_factory=dict)
    revision: int = 0
    _last: int = 0

    def _check(self, changes: Mapping[str, Any]) -> None:
        if INFO not in self.objects:
            raise IntegrityError("The description of the part cannot be deleted")

    def new_ids(self, count: int) -> list[str]:
        """Ids that sort in the order in which objects were made."""
        self._last += count
        return [f"item{n:06d}" for n in range(self._last - count + 1, self._last + 1)]

    def _fill(self, info: object, items: Iterable[Item]) -> None:
        items = list(items)
        ids = self.new_ids(len(items))
        self.objects = {INFO: info, **{key: replace(item, id=key) for key, item in zip(ids, items, strict=True)}}

    @property
    def items(self) -> list[Item]:
        return [self.objects[k] for k in sorted(self.objects) if k != INFO]

    @property
    def drawings(self) -> list[DrawItem]:
        return [i for i in self.items if isinstance(i, DrawItem)]

    def item_box(self, item: Item) -> BBox:
        return item_box(item)

    def bbox(self, ids: Collection[str] | None = None) -> BBox | None:
        return bbox_union(item_box(i) for i in self.items if ids is None or i.id in ids)

    def build(self) -> Any:
        raise NotImplementedError

    def problems(self) -> list[Problem]:
        raise NotImplementedError

    def _name_problems(self, kind: type, name: str) -> Iterable[Problem]:
        try:
            if is_builtin(kind, clean_name(name)):
                yield Problem(Severity.ERROR, f"{name} is the name of a built-in part. Choose another name")
        except LibraryError as exc:
            yield Problem(Severity.ERROR, str(exc))


def item_box(item: Item) -> BBox:
    if isinstance(item, PadItem):
        return item.pad.local_shape().bbox
    if isinstance(item, PinItem):
        return bbox_of(((item.pin.x, item.pin.y), pin_end(item.pin)))
    return bbox_of(item.points, item.radius)


def pin_end(pin: PinDef) -> Point:
    """Where a pin meets the body."""
    dx, dy = VECTORS[pin.angle]
    return (pin.x + dx * pin.length, pin.y + dy * pin.length)


# -- footprints ----------------------------------------------------------------


@dataclass
class FootprintModel(PartModel):
    def __post_init__(self) -> None:
        self.objects.setdefault(INFO, FootprintInfo())

    @classmethod
    def of(cls, fp: FootprintDef) -> FootprintModel:
        model = cls()
        items: list[Item] = [PadItem("", p) for p in fp.pads]
        items += [DrawItem("", s.points, s.radius) for s in fp.silk]
        model._fill(FootprintInfo(fp.name, fp.category, fp.description, fp.prefix, model=fp.model), items)
        if model.courtyard() != fp.courtyard:
            model.objects[INFO] = replace(model.info, courtyard=fp.courtyard)
        return model

    @property
    def info(self) -> FootprintInfo:
        return self.objects[INFO]

    @property
    def pads(self) -> list[PadItem]:
        return [i for i in self.items if isinstance(i, PadItem)]

    def courtyard(self) -> BBox:
        """The room the part needs: what the user set, else everything drawn and a margin."""
        if self.info.courtyard:
            return self.info.courtyard
        box = self.bbox()
        if box is None:
            return (0, 0, 0, 0)
        return (box[0] - MARGIN, box[1] - MARGIN, box[2] + MARGIN, box[3] + MARGIN)

    def build(self) -> FootprintDef:
        info = self.info
        return FootprintDef(
            " ".join(info.name.split()),
            info.category.strip() or CATEGORY,
            info.description.strip(),
            info.prefix.strip(),
            tuple(i.pad for i in self.pads),
            tuple(SilkShape(d.points, d.radius) for d in self.drawings),
            self.courtyard(),
            info.model,
        )

    def problems(self) -> list[Problem]:
        pads = self.pads
        found = list(self._name_problems(FootprintDef, self.info.name))
        if not pads:
            found.append(Problem(Severity.ERROR, "There are no pads yet"))
        if not self.info.prefix.strip():
            found.append(Problem(Severity.ERROR, "The reference letter is missing, such as R, U or J"))
        for item in pads:
            pad, called = item.pad, f"Pad {item.pad.number}" if item.pad.number else "A pad"
            if pad.kind is PadKind.HOLE:
                continue
            if not pad.number:
                found.append(Problem(Severity.ERROR, "A pad has no number", (item.id,)))
            if pad.kind is not PadKind.THROUGH:
                continue
            ring = (min(pad.width, pad.height) - pad.drill) / 2
            if pad.drill <= 0:
                found.append(Problem(Severity.ERROR, f"{called} goes through the board but has no hole", (item.id,)))
            elif ring <= 0:
                found.append(
                    Problem(Severity.ERROR, f"The hole of {called.lower()} is as large as its copper", (item.id,))
                )
            elif ring < RING:
                text = f"{called} has only {ring / 1e6:.2f} mm of copper around its hole"
                found.append(Problem(Severity.WARNING, text, (item.id,)))
        shapes = [(i, i.pad.local_shape()) for i in pads]
        order = sorted(shapes, key=lambda s: s[1].bbox[0])
        for n, (a, first) in enumerate(order):
            for b, second in order[n + 1 :]:
                if second.bbox[0] > first.bbox[2]:
                    break
                if a.pad.number == b.pad.number and PadKind.HOLE not in (a.pad.kind, b.pad.kind):
                    continue
                if {a.pad.kind, b.pad.kind} == {PadKind.SMD, PadKind.BACK}:
                    continue  # on different sides
                if first.touches(second):
                    names = " and ".join(sorted((a.pad.number or "a hole", b.pad.number or "a hole"), key=natural_key))
                    found.append(Problem(Severity.WARNING, f"Pads {names} touch each other", (a.id, b.id)))
        covered = [
            d.id
            for d in self.drawings
            if any(i.pad.kind is not PadKind.BACK and _inks(d, shape) for i, shape in shapes)
        ]
        if covered:
            text = "The drawing runs over pads. It is not printed there"
            found.append(Problem(Severity.WARNING, text, tuple(covered)))
        if self.info.courtyard and (box := self.bbox({i.id for i in pads})):
            x0, y0, x1, y1 = self.info.courtyard
            if box[0] < x0 or box[1] < y0 or box[2] > x1 or box[3] > y1:
                found.append(Problem(Severity.WARNING, "Pads lie outside of the courtyard"))
        return sorted(found, key=lambda p: p.severity is not Severity.ERROR)


def _inks(item: DrawItem, pad: Shape) -> bool:
    ink = SILK_WIDTH // 2
    points = item.points
    if len(points) == 1:
        points = tuple(circle_points(points[0], item.radius))
    return any(Shape((a, b), ink).touches(pad) for a, b in zip(points, points[1:], strict=False))


def circle_points(center: Point, radius: int, count: int = 48) -> list[Point]:
    turns = (2 * math.pi * k / count for k in range(count + 1))
    return [(center[0] + round(radius * math.cos(t)), center[1] + round(radius * math.sin(t))) for t in turns]


# -- symbols -------------------------------------------------------------------


@dataclass
class SymbolModel(PartModel):
    def __post_init__(self) -> None:
        self.objects.setdefault(INFO, SymbolInfo())

    @classmethod
    def of(cls, symbol: SymbolDef) -> SymbolModel:
        model = cls()
        items: list[Item] = [PinItem("", p) for p in symbol.pins]
        items += [DrawItem("", s.points, s.radius, s.filled) for s in symbol.shapes]
        info = SymbolInfo(
            symbol.name,
            symbol.category,
            symbol.description,
            symbol.prefix,
            symbol.value,
            symbol.footprints,
            symbol.power,
            symbol.show_pins,
            symbol.show_names,
        )
        model._fill(info, items)
        return model

    @property
    def info(self) -> SymbolInfo:
        return self.objects[INFO]

    @property
    def pins(self) -> list[PinItem]:
        return [i for i in self.items if isinstance(i, PinItem)]

    def build(self) -> SymbolDef:
        info = self.info
        return SymbolDef(
            " ".join(info.name.split()),
            info.category.strip() or CATEGORY,
            info.description.strip(),
            "" if info.power else info.prefix.strip(),
            tuple(i.pin for i in self.pins),
            tuple(SymbolShape(d.points, d.radius, d.filled) for d in self.drawings),
            info.value.strip(),
            () if info.power else info.footprints,
            info.power,
            info.show_pins and not info.power,
            info.show_names,
        )

    def problems(self) -> list[Problem]:
        info, pins = self.info, self.pins
        found = list(self._name_problems(SymbolDef, info.name))
        if not pins:
            found.append(Problem(Severity.ERROR, "There are no pins yet"))
        if info.power:
            if len(pins) > 1:
                found.append(Problem(Severity.ERROR, "A power symbol has one pin", tuple(p.id for p in pins[1:])))
            if not info.value.strip():
                found.append(Problem(Severity.ERROR, "A power symbol needs a value, which names its net"))
        elif not info.prefix.strip():
            found.append(Problem(Severity.ERROR, "The reference letter is missing, such as R, U or J"))
        by_number: dict[str, list[str]] = defaultdict(list)
        by_place: dict[Point, list[PinItem]] = defaultdict(list)
        for item in pins:
            pin = item.pin
            by_number[pin.number].append(item.id)
            by_place[pin.x, pin.y].append(item)
            if not pin.number:
                found.append(Problem(Severity.ERROR, "A pin has no number", (item.id,)))
            if pin.x % GRID or pin.y % GRID:
                text = f"Pin {pin.number} is not on the grid of the schematic, so wires cannot reach it"
                found.append(Problem(Severity.ERROR, text, (item.id,)))
        for number, ids in by_number.items():
            if number and len(ids) > 1:
                found.append(Problem(Severity.ERROR, f"{len(ids)} pins have the number {number}", tuple(ids)))
        for items in by_place.values():
            # Libraries draw the supply pins of large parts on top of each other. That joins them, which is meant.
            if len({i.pin.name for i in items}) > 1 or (len(items) > 1 and not items[0].pin.name):
                called = " and ".join(i.pin.number for i in items)
                found.append(
                    Problem(Severity.ERROR, f"Pins {called} are at the same place", tuple(i.id for i in items))
                )
        if pins and not self.drawings:
            found.append(Problem(Severity.WARNING, "There is no body yet"))
        numbers = {i.pin.number for i in pins}
        library = footprint_library()
        for name in () if info.power else info.footprints:
            if name not in library:
                found.append(Problem(Severity.WARNING, f"Footprint {name} is not in the library"))
            elif missing := numbers - set(library[name].pad_numbers):
                first = min(missing, key=natural_key)
                found.append(Problem(Severity.WARNING, f"Footprint {name} has no pad for pin {first}"))
        return sorted(found, key=lambda p: p.severity is not Severity.ERROR)


# -- editing -------------------------------------------------------------------


def _mapped(item: Item, f: Any, turn: int = 0) -> Item:
    if isinstance(item, PadItem):
        x, y = f((item.pad.x, item.pad.y))
        return replace(item, pad=replace(item.pad, x=x, y=y))
    if isinstance(item, PinItem):
        x, y = f((item.pin.x, item.pin.y))
        return replace(item, pin=replace(item.pin, x=x, y=y, angle=(item.pin.angle + turn) % 360))
    return replace(item, points=tuple(f(p) for p in item.points))


def _chosen(model: PartModel, ids: Iterable[str]) -> list[Item]:
    return [model.objects[k] for k in sorted(set(ids)) if k in model.objects and k != INFO]


def move(model: PartModel, ids: Iterable[str], dx: int, dy: int) -> ItemChanges:
    if not dx and not dy:
        return {}
    return {i.id: _mapped(i, lambda p: (p[0] + dx, p[1] + dy)) for i in _chosen(model, ids)}


def pivot(model: PartModel, ids: Collection[str], grid: int) -> Point:
    """The point that a group turns about: its middle, on the grid."""
    chosen = _chosen(model, ids)
    if len(chosen) == 1 and not isinstance(chosen[0], DrawItem):
        item = chosen[0]
        return (item.pad.x, item.pad.y) if isinstance(item, PadItem) else (item.pin.x, item.pin.y)
    x0, y0, x1, y1 = model.bbox(ids) or (0, 0, 0, 0)
    return (round((x0 + x1) / 2 / grid) * grid, round((y0 + y1) / 2 / grid) * grid)


def rotate(model: PartModel, ids: Collection[str], degrees: int, grid: int) -> ItemChanges:
    center = pivot(model, ids, grid)
    changes: ItemChanges = {}
    for item in _chosen(model, ids):
        new = _mapped(item, lambda p: rotate_about(p, center, degrees), degrees)
        if isinstance(new, PadItem):
            pad = new.pad
            if degrees % 180 == 90 and pad.rotation in (0, 180):
                pad = replace(pad, width=pad.height, height=pad.width)
            else:
                pad = replace(pad, rotation=normalize_angle(pad.rotation + degrees))
            new = replace(new, pad=pad)
        changes[item.id] = new
    return changes


def mirror(model: PartModel, ids: Collection[str], grid: int) -> ItemChanges:
    """Left becomes right. The numbers of pads and pins go along."""
    x = pivot(model, ids, grid)[0]
    changes: ItemChanges = {}
    for item in _chosen(model, ids):
        new = _mapped(item, lambda p: (2 * x - p[0], p[1]))
        if isinstance(new, PadItem):
            new = replace(new, pad=replace(new.pad, rotation=normalize_angle(-new.pad.rotation)))
        elif isinstance(new, PinItem) and new.pin.angle in (0, 180):
            new = replace(new, pin=replace(new.pin, angle=180 - new.pin.angle))
        changes[item.id] = new
    return changes


def delete(model: PartModel, ids: Iterable[str]) -> ItemChanges:
    return {i.id: None for i in _chosen(model, ids)}


def next_number(numbers: Iterable[str], after: str = "") -> str:
    """The number that follows, such as 8 after 7 or B3 after B2, skipping those that are taken."""
    taken = set(numbers)
    if not after:
        after = max((n for n in taken if n.isdecimal()), key=int, default="0")
    head = after.rstrip("0123456789")
    count = int(after[len(head) :] or 0)
    while True:
        count += 1
        if f"{head}{count}" not in taken:
            return f"{head}{count}"


def _numbers(model: PartModel) -> list[str]:
    return [
        i.pad.number if isinstance(i, PadItem) else i.pin.number for i in model.items if not isinstance(i, DrawItem)
    ]


def add(model: PartModel, *items: Item) -> tuple[list[str], ItemChanges]:
    ids = model.new_ids(len(items))
    return ids, {key: replace(item, id=key) for key, item in zip(ids, items, strict=True)}


def repeat(model: PartModel, ids: Collection[str], times: int, dx: int, dy: int) -> tuple[list[str], ItemChanges]:
    """Copies at equal distances. Pads and pins count on from the highest number."""
    if not 1 <= times <= 500:
        raise OperationError("Choose between 1 and 500 copies")
    if not dx and not dy:
        raise OperationError("The copies need a distance")
    taken = _numbers(model)
    copies: list[Item] = []
    for n in range(1, times + 1):
        renamed: dict[str, str] = {}
        for item in _chosen(model, ids):
            new = _mapped(item, lambda p, n=n: (p[0] + n * dx, p[1] + n * dy))
            if isinstance(new, (PadItem, PinItem)):
                old = new.pad.number if isinstance(new, PadItem) else new.pin.number
                if old and old not in renamed:  # pads that share a number still do
                    renamed[old] = next_number(taken, "" if old.isdecimal() else old)
                    taken.append(renamed[old])
                number = renamed.get(old, old)
                if isinstance(new, PadItem):
                    new = replace(new, pad=replace(new.pad, number=number))
                else:
                    new = replace(new, pin=replace(new.pin, number=number))
            copies.append(new)
    return add(model, *copies)


def arc_through(a: Point, b: Point, c: Point) -> tuple[Point, ...]:
    """An arc from ``a`` to ``b`` that passes ``c``, as a line."""
    (ax, ay), (bx, by), (cx, cy) = a, b, c
    d = 2 * (ax * (by - cy) + bx * (cy - ay) + cx * (ay - by))
    size = max(dist(a, b), dist(b, c), dist(a, c))
    if a == b or abs(d) < size * size * 1e-3:  # nearly straight
        return (a, b)
    aa, bb, cc = ax * ax + ay * ay, bx * bx + by * by, cx * cx + cy * cy
    ux = (aa * (by - cy) + bb * (cy - ay) + cc * (ay - by)) / d
    uy = (aa * (cx - bx) + bb * (ax - cx) + cc * (bx - ax)) / d
    first, last, middle = (math.atan2(y - uy, x - ux) for x, y in (a, b, c))
    sweep = (last - first) % (2 * math.pi)
    if (middle - first) % (2 * math.pi) > sweep:
        sweep -= 2 * math.pi
    return tuple(swept((ux, uy), math.hypot(ax - ux, ay - uy), first, sweep, a, b))


def edit_pads(model: FootprintModel, ids: Iterable[str], **values: Any) -> ItemChanges:
    """Change something about pads, and keep each of them possible."""
    changes: ItemChanges = {}
    for item in _chosen(model, ids):
        if isinstance(item, PadItem):
            changes[item.id] = replace(item, pad=sound_pad(replace(item.pad, **values), values))
    return changes


def sound_pad(pad: PadDef, changed: Collection[str] = ()) -> PadDef:
    """Settings that follow from others."""
    if pad.width <= 0 or pad.height <= 0:
        raise OperationError("A pad needs a size")
    if pad.kind is PadKind.HOLE:
        size = pad.drill if "drill" in changed or ("kind" in changed and pad.drill) else pad.width
        return replace(pad, number="", name="", shape=PadShape.CIRCLE, width=size, height=size, drill=size)
    if pad.kind is PadKind.THROUGH:
        if not pad.drill:
            pad = replace(pad, drill=max(mm(0.1), round(min(pad.width, pad.height) * 0.55 / 50_000) * 50_000))
    elif pad.drill:
        pad = replace(pad, drill=0)
    if pad.shape is PadShape.CIRCLE and pad.width != pad.height:
        if "shape" in changed:
            side = min(pad.width, pad.height)
        else:
            side = pad.height if "height" in changed else pad.width
        pad = replace(pad, width=side, height=side)
    return pad


def edit_pins(model: SymbolModel, ids: Iterable[str], **values: Any) -> ItemChanges:
    return {i.id: replace(i, pin=replace(i.pin, **values)) for i in _chosen(model, ids) if isinstance(i, PinItem)}


def edit_drawings(model: PartModel, ids: Iterable[str], **values: Any) -> ItemChanges:
    return {i.id: replace(i, **values) for i in _chosen(model, ids) if isinstance(i, DrawItem)}


def edit_info(model: PartModel, **values: Any) -> ItemChanges:
    return {INFO: replace(model.objects[INFO], **values)}
