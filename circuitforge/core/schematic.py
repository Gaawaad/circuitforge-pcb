"""The schematic model.

It follows the same rules as the board: immutable objects with stable ids in
an :class:`ObjectStore`, integer nanometres, X to the right and Y up.

What is connected (see ``netlist.py``) follows only from positions:

* a wire end, pin, label or no-connect mark joins anything it lies on;
* wires that merely cross are joined only by a :class:`Junction`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum

from .geometry import BBox, Point, bbox_of, bbox_union, local_to_board
from .model import IntegrityError, ObjectStore, natural_key
from .rules import AcceptedIssue
from .simulation import SIM_ID, SimSettings
from .units import mm

#: Pins, wires and labels sit on this grid (50 mil).
GRID = mm(1.27)
ERC_ID = "erc"
#: Objects that every schematic has and that cannot be deleted.
SETTINGS = (ERC_ID, SIM_ID)
#: Category of symbols that exist only for the simulation.
SIMULATION = "Simulation"


class PinType(StrEnum):
    INPUT = "input"
    OUTPUT = "output"
    BIDIRECTIONAL = "bidirectional"
    TRI_STATE = "tri-state"
    PASSIVE = "passive"
    POWER_IN = "power input"
    POWER_OUT = "power output"
    OPEN_COLLECTOR = "open collector"
    UNSPECIFIED = "unspecified"
    NOT_CONNECTED = "not connected"


#: Sheet sizes from A4 to A0, all wider than high.
SHEETS = tuple((mm(w), mm(h)) for w, h in ((297, 210), (420, 297), (594, 420), (841, 594), (1189, 841)))


def sheet_for(width: int, height: int) -> tuple[int, int]:
    """The smallest sheet with room for a drawing of this size, or the largest one."""
    return next((s for s in SHEETS if width <= s[0] and height <= s[1]), SHEETS[-1])


@dataclass(frozen=True, slots=True)
class PinDef:
    number: str
    name: str
    x: int  # the end that connects
    y: int
    angle: int  # direction from that end towards the body: 0, 90, 180 or 270
    length: int
    type: PinType = PinType.PASSIVE


@dataclass(frozen=True, slots=True)
class SymbolShape:
    """A polyline, or a circle when there is one point and a radius."""

    points: tuple[Point, ...]
    radius: int = 0
    filled: bool = False


@dataclass(frozen=True, slots=True)
class SymbolDef:
    name: str
    category: str
    description: str
    prefix: str
    pins: tuple[PinDef, ...]
    shapes: tuple[SymbolShape, ...]
    value: str = ""
    footprints: tuple[str, ...] = ()  # suggested library footprints, best first
    power: bool = False  # names its net after its value and is not a part
    show_pins: bool = True  # draw pin numbers and names
    show_names: bool | None = None  # draw pin names; None leaves it to the category

    @property
    def names_shown(self) -> bool:
        return self.category == "Integrated circuits" if self.show_names is None else self.show_names

    @property
    def virtual(self) -> bool:
        """Whether it stands for nothing that is bought or soldered, such as a source for the simulation."""
        return self.category == SIMULATION

    @property
    def body(self) -> BBox:
        """Extent of the drawing without the pins."""
        return bbox_union(bbox_of(s.points, s.radius) for s in self.shapes) or (0, 0, 0, 0)


@dataclass(frozen=True, slots=True)
class Symbol:
    """A symbol placed on the sheet."""

    id: str
    ref: str  # "R1", or "R?" while it has no number; "" for power symbols
    value: str
    symbol: SymbolDef
    position: Point
    rotation: int = 0
    mirrored: bool = False
    footprint: str | None = None
    #: (pin number, pad number) where they differ from each other, sorted by pin.
    pin_map: tuple[tuple[str, str], ...] = ()
    #: Free (name, value) properties such as a manufacturer part number.
    properties: tuple[tuple[str, str], ...] = ()

    def to_sheet(self, p: Point) -> Point:
        return local_to_board(p, self.position, self.rotation, self.mirrored)

    def pin_position(self, pin: PinDef) -> Point:
        return self.to_sheet((pin.x, pin.y))

    def pad_for(self, pin_number: str) -> str:
        return dict(self.pin_map).get(pin_number, pin_number)

    def body(self) -> BBox:
        x0, y0, x1, y1 = self.symbol.body
        return bbox_of(self.to_sheet(p) for p in ((x0, y0), (x1, y1)))


@dataclass(frozen=True, slots=True)
class Wire:
    id: str
    start: Point
    end: Point


@dataclass(frozen=True, slots=True)
class Junction:
    id: str
    position: Point


@dataclass(frozen=True, slots=True)
class Label:
    """Names the net at its position. Equal labels join their nets."""

    id: str
    position: Point
    text: str
    rotation: int = 0  # 0: reads away to the right, 180: away to the left, 90 and 270 likewise


@dataclass(frozen=True, slots=True)
class NoConnect:
    """States that a pin is left open on purpose."""

    id: str
    position: Point


@dataclass(frozen=True, slots=True)
class ErcSettings:
    #: (rule, "Error" | "Warning" | "Info" | "Off") where changed from the default.
    severities: tuple[tuple[str, str], ...] = ()
    exceptions: tuple[AcceptedIssue, ...] = ()
    id: str = ERC_ID


SheetObject = Symbol | Wire | Junction | Label | NoConnect | ErcSettings | SimSettings


@dataclass
class Schematic(ObjectStore):
    objects: dict[str, SheetObject] = field(default_factory=dict)
    revision: int = 0

    def __post_init__(self) -> None:
        self.objects.setdefault(ERC_ID, ErcSettings())
        self.objects.setdefault(SIM_ID, SimSettings())

    @property
    def erc(self) -> ErcSettings:
        settings = self.objects[ERC_ID]
        assert isinstance(settings, ErcSettings)
        return settings

    @property
    def sim(self) -> SimSettings:
        settings = self.objects[SIM_ID]
        assert isinstance(settings, SimSettings)
        return settings

    @property
    def symbols(self) -> list[Symbol]:
        return [o for o in self.objects.values() if isinstance(o, Symbol)]

    @property
    def parts(self) -> list[Symbol]:
        """Symbols that stand for real components, ordered by reference."""
        found = [s for s in self.symbols if not s.symbol.power]
        return sorted(found, key=lambda s: (natural_key(s.ref), s.id))

    @property
    def real_parts(self) -> list[Symbol]:
        """The parts that belong on a board, so without the sources of the simulation."""
        return [s for s in self.parts if not s.symbol.virtual]

    @property
    def wires(self) -> list[Wire]:
        return [o for o in self.objects.values() if isinstance(o, Wire)]

    @property
    def junctions(self) -> list[Junction]:
        return [o for o in self.objects.values() if isinstance(o, Junction)]

    @property
    def labels(self) -> list[Label]:
        return [o for o in self.objects.values() if isinstance(o, Label)]

    @property
    def no_connects(self) -> list[NoConnect]:
        return [o for o in self.objects.values() if isinstance(o, NoConnect)]

    @property
    def empty(self) -> bool:
        return len(self.objects) <= len(SETTINGS)

    def _check(self, changes: Mapping[str, SheetObject | None]) -> None:
        if any(key not in self.objects for key in SETTINGS):
            raise IntegrityError("The settings of the schematic cannot be deleted")
        for key, obj in changes.items():
            if obj is None:
                continue
            if obj.id != key:
                raise IntegrityError(f"Object {obj.id} was stored under {key}")
            if isinstance(obj, Wire) and obj.start == obj.end:
                raise IntegrityError("A wire needs a length")
            if isinstance(obj, Symbol) and obj.rotation not in (0, 90, 180, 270):
                raise IntegrityError("Symbols can only be turned in steps of 90°")

    def object_bbox(self, obj: SheetObject) -> BBox | None:
        if isinstance(obj, Symbol):
            pins = [obj.pin_position(p) for p in obj.symbol.pins]
            return bbox_union([obj.body(), *([bbox_of(pins)] if pins else [])])
        if isinstance(obj, Wire):
            return bbox_of((obj.start, obj.end))
        if isinstance(obj, Label):
            return bbox_of((obj.position, label_end(obj)))
        if isinstance(obj, (Junction, NoConnect)):
            return bbox_of((obj.position,), GRID // 2)
        return None

    def bbox(self, ids=None) -> BBox | None:
        objs = self.objects.values() if ids is None else [self.objects[i] for i in ids if i in self.objects]
        return bbox_union(b for o in objs if (b := self.object_bbox(o)))


def label_end(label: Label) -> Point:
    """Far end of the label text, estimated from its length."""
    length = max(1, len(label.text)) * mm(1.1) + mm(0.8)
    dx, dy = {0: (1, 0), 90: (0, 1), 180: (-1, 0), 270: (0, -1)}[label.rotation]
    return (label.position[0] + dx * length, label.position[1] + dy * length)
