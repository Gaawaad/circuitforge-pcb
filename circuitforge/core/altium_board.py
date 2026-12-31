"""Turns an Altium board into CircuitForge's own objects.

Everything on the board is stored at its place on the board, also the pads of
a part. So a footprint is found by taking the part's position back out, and
parts with the same footprint then share one definition.
"""

from __future__ import annotations

import math
import re
import struct
from collections import defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import Any

from .altium import Record, board_length, bow, outline, parse_record, readable, records
from .converting import Converter, Shelf, Simplified, board_drawing, board_edges, corners, sorted_names, without_repeats
from .geometry import (
    Point,
    bbox_of,
    edges,
    normalize_angle,
    point_segment_distance,
    polygon_problem,
    rotate,
)
from .lettering import text_strokes
from .model import (
    INNER_LAYERS,
    SIDES,
    BoardInfo,
    Component,
    FootprintDef,
    Islands,
    LabelPlace,
    Layer,
    LayerStack,
    Net,
    PadConnection,
    PadDef,
    PadKind,
    PadShape,
    SilkShape,
    Trace,
    Via,
    Zone,
    natural_key,
    new_id,
)
from .ole import CompoundFile
from .project import ProjectError
from .rules import DesignRules, Limits, NetClass, NetLimits
from .strokes import swept
from .units import mm

CATEGORY = "Altium"
_NOTHING = 0xFFFF
_COPPER = {1: Layer.TOP, 32: Layer.BOTTOM}
_SILK = {33: Layer.TOP, 34: Layer.BOTTOM}
_EVERY = 74
#: Internal planes are copper everywhere, and what is drawn on them takes copper away.
_PLANES = range(39, 55)
_INNER = frozenset((*range(2, 32), *_PLANES))
_NAMED = {"TOP": 1, "BOTTOM": 32} | {f"MID{n - 1}": n for n in range(2, 32)} | {f"PLANE{n - 38}": n for n in _PLANES}
_ARC, _PAD, _VIA, _TRACK, _TEXT, _FILL, _REGION = 1, 2, 3, 4, 5, 6, 11
#: The capitals of a TrueType font are lower than the height that Altium gives for it.
_TRUETYPE = 0.63
_KEEPOUT = 2
_MOST_CORNERS = 200_000


@dataclass(slots=True)
class _Item:
    """What all things on the board start with, and the rest as it is in the file."""

    layer: int
    keepout: bool
    teardrop: bool
    net: int
    polygon: int
    part: int
    data: bytes

    def numbers(self, form: str, at: int) -> tuple[Any, ...]:
        return struct.unpack_from("<" + form, self.data, at)


@dataclass(slots=True)
class _Text:
    item: _Item
    at: Point
    height: int
    turn: float
    mirrored: bool
    comment: bool
    designator: bool
    text: str


@dataclass(slots=True)
class _Own:
    """What belongs to one part, still at its place on the board."""

    pads: list[tuple[_Item, bytes, str]] = field(default_factory=list)
    silk: dict[Layer, list[SilkShape]] = field(default_factory=lambda: {Layer.TOP: [], Layer.BOTTOM: []})
    texts: list[_Text] = field(default_factory=list)


class BoardReader:
    """Fills the board of a :class:`Converter` from a ``.PcbDoc`` file."""

    def __init__(self, target: Converter, file: CompoundFile) -> None:
        self.target, self.file = target, file
        self.shelf = Shelf(target.library, CATEGORY)
        self.simplified = Simplified()
        #: names of pads that had to be changed in ways that only Altium's have
        self.octagons: set[str] = set()
        self.uneven: set[str] = set()
        self.square: set[str] = set()
        #: board part -> path of its symbol in the schematic, without the name of the sheet
        self.paths: dict[str, str] = {}
        #: board part -> its name in the schematic, where a sheet that is used twice gives two parts one name
        self.sources: dict[str, str] = {}
        info = records(file.read("BOARD6/DATA"))
        if not info:
            raise ProjectError("The file is not a board of Altium Designer, or it is damaged")
        self.info = Record()
        for record in info:
            self.info.update(record)
        self.origin = (self.info.length("ORIGINX"), self.info.length("ORIGINY"))
        inner = self._inner_layers()[: len(INNER_LAYERS)]
        #: Altium's numbers of the copper layers that the board has
        self.copper = {1: Layer.TOP, **dict(zip(inner, INNER_LAYERS, strict=False)), 32: Layer.BOTTOM}
        names = (re.sub(r"(?i)^(mid-?layer|internal plane) ?\d+$", "", self.info.text(f"LAYER{n}NAME")) for n in inner)
        self.stack = LayerStack(tuple(readable(name) for name in names))
        self.edge = without_repeats(tuple(self._moved(outline(self.info))))
        #: what is drawn on the planes: the layer, a line and its width
        self.cuts: list[tuple[int, list[Point], int]] = []
        self.nets: list[Net] = []
        self.used: set[str] = set()
        self.left: dict[str, int] = defaultdict(int)
        #: cut-outs in the board
        self.holes: list[tuple[Point, ...]] = []

    # -- reading ------------------------------------------------------------------------------

    def _point(self, x: float, y: float) -> Point:
        return (board_length(x) - self.origin[0], board_length(y) - self.origin[1])

    def _moved(self, points: list[Point]) -> list[Point]:
        return [(x - self.origin[0], y - self.origin[1]) for x, y in points]

    def _net(self, index: int) -> str | None:
        if index >= len(self.nets):
            return None
        self.used.add(self.nets[index].id)
        return self.nets[index].id

    def _items(self, stream: str, kind: int, parts: int = 1) -> Iterator[tuple[_Item, list[bytes]]]:
        """The things in a stream. Each has a number for its kind and one or more pieces of data."""
        data, at = self.file.read(f"{stream}/DATA"), 0
        while at < len(data):
            if data[at] != kind:
                raise ProjectError("The file is damaged, or from a version of Altium that is not known yet")
            at += 1
            pieces: list[bytes] = []
            for _ in range(parts):
                size = int.from_bytes(data[at : at + 4], "little")
                pieces.append(data[at + 4 : at + 4 + size])
                at += 4 + size
                if at > len(data):
                    raise ProjectError("The file is damaged or incomplete")
            own = pieces[4] if kind == _PAD else pieces[0]
            layer, first, second, net, polygon, part = struct.unpack_from("<BBBHHH", own)
            yield _Item(layer, second == _KEEPOUT, bool(first & 0x10), net, polygon, part, own), pieces

    def run(self) -> None:
        try:
            self._run()
        except (struct.error, IndexError, OverflowError) as error:
            raise ProjectError("The file is damaged, or from a version of Altium that is not known yet") from error

    def _run(self) -> None:
        note = self.target.note
        seen: set[str] = set()
        for record in records(self.file.read("NETS6/DATA")):
            name = base = readable(record.text("NAME")) or "NET"
            n = 2
            while name.casefold() in seen:
                name, n = f"{base}_{n}", n + 1
            seen.add(name.casefold())
            self.nets.append(Net(new_id("net"), name))
        self.rules = records(self.file.read("RULES6/DATA"), extra=2)
        listed = records(self.file.read("COMPONENTS6/DATA"))
        self.own: dict[int, _Own] = defaultdict(_Own)
        objects: list[Any] = self._tracks()
        self._texts()
        objects += self._areas()
        for item, pieces in self._items("PADS6", _PAD, 6):
            name = pieces[0][1 : 1 + pieces[0][0]].decode("cp1252", "replace").strip() if pieces[0] else ""
            self.own[item.part].pads.append((item, pieces[5], name))
        for index, record in enumerate(listed):
            objects += self._part(record, self.own.pop(index, _Own()))
        loose = self.own.pop(_NOTHING, _Own())
        for owner in self.own.values():  # parts that the file does not list
            loose.pads += owner.pads
        for pad in loose.pads:
            objects += self._free_pad(*pad)
        for side in SIDES:
            shapes = loose.silk[side] + self._lettering([t for t in loose.texts if _SILK[t.item.layer] is side])
            if shapes:
                objects.append(board_drawing(shapes, side, CATEGORY))
        if self._closed():
            objects += board_edges([self.edge, *self.holes], note)
        elif objects:
            note("The PCB has no closed board edge. Draw one before you make production files.")
        self.simplified.report(note, "Altium")
        for text, places in (
            (
                "The holes of these pads are square in Altium. They became round, so a square pin may not fit.",
                self.square,
            ),
            (
                "These pads have another size or shape on the bottom. CircuitForge has one for both sides, and the one on"
                " the top was taken. Check them before you order the board.",
                self.uneven,
            ),
            ("These pads are octagons in Altium. They became rectangles with round corners.", self.octagons),
        ):
            if places:
                note(text, sorted_names(places), check=places is not self.octagons)
        self._left_out()
        changes: dict[str, Any] = {n.id: n for n in self.nets if n.id in self.used}
        changes |= {o.id: o for o in objects}
        changes[self.target.board.info.id] = BoardInfo(self.target.title)
        changes[self.stack.id] = self.stack
        self.target.board.apply(changes)
        self._limits()

    def _closed(self) -> bool:
        return len(self.edge) > 2 and not polygon_problem(self.edge)

    def _inner_layers(self) -> list[int]:
        """The copper layers between top and bottom in their order, by the chain that the board keeps."""
        at, seen = self.info.whole("LAYER1NEXT"), list[int]()
        while at not in (0, 32) and at not in seen and at < 64:
            seen.append(at)
            at = self.info.whole(f"LAYER{at}NEXT")
        return [n for n in seen if n in _INNER]

    def _left_out(self) -> None:
        note, left = self.target.note, self.left
        if n := left["inner"]:
            note(
                f"{n} traces, pads and areas on inner copper layers were left out, because CircuitForge has no place for them."
            )
        if n := left["planes"]:
            note(
                f"{n} lines and areas that cut copper out of internal planes were left out, so CircuitForge fills copper"
                " there. Check these places."
            )
        if n := left["vias"]:
            note(
                f"{n} vias do not go through the whole board in Altium. CircuitForge has only vias that do, so"
                " these became normal vias. They can touch copper on layers that they did not reach before, so check the"
                " design rules."
            )
        if n := left["keepout"]:
            note(f"{n} keep-out lines and areas were left out. CircuitForge does not have them, so mind them yourself.")
        if n := left["cutouts"]:
            note(f"{n} cut-outs in copper areas were left out, so CircuitForge fills copper there. Check these places.")
        if n := left["holes"]:
            note(
                f"{n} cut-outs in the board were left out because of their shape. Draw them again with the cut-out"
                " tools."
            )
        if n := left["odd"]:
            note(f"{n} copper areas were left out because of their shape.")
        if n := left["texts"]:
            note(f"{n} texts in copper were left out.")
        if n := left["teardrops"]:
            note(f"{n} teardrops where traces meet pads were left out.", check=False)
        if n := left["areas"]:
            note(
                "Copper areas are filled by CircuitForge from their outlines. The fill can differ a little from the"
                " one in Altium.",
                check=False,
            )
        if n := left["values"]:
            note(f"The values that Altium prints on the board beside {n} parts were left out.", check=False)
        if self.file.read("MODELS/DATA"):
            note(
                "Altium keeps 3D models inside the board file. They were left out, so the 3D view shows its own shapes.",
                check=False,
            )

    # -- copper and drawings ----------------------------------------------------------------

    def _line(self, item: _Item, points: list[Point], width: int) -> list[Trace]:
        """A line on copper as traces. One on the silkscreen is kept for the part it belongs to."""
        if item.polygon != _NOTHING:
            return []  # part of the filling of a copper area
        if item.keepout:
            self.left["keepout"] += 1
        elif item.teardrop:
            self.left["teardrops"] += 1
        elif item.layer in _PLANES and item.layer in self.copper:
            self.cuts.append((item.layer, points, width))
        elif item.layer in self.copper:
            net = self._net(item.net)
            ends = zip(points, points[1:], strict=False)
            return [
                Trace(new_id("trc"), self.copper[item.layer], a, b, max(width, 1_000), net) for a, b in ends if a != b
            ]
        elif item.layer in _SILK:
            self.own[item.part].silk[_SILK[item.layer]].append(SilkShape(tuple(points)))
        elif item.layer in _INNER:
            self.left["inner"] += 1
        return []

    def _tracks(self) -> list[Any]:
        made: list[Any] = []
        for item, _ in self._items("TRACKS6", _TRACK):
            x0, y0, x1, y1, width = item.numbers("5i", 13)
            made += self._line(item, [self._point(x0, y0), self._point(x1, y1)], board_length(width))
        for item, _ in self._items("ARCS6", _ARC):
            x, y, size, first, last, width = item.numbers("3i2di", 13)
            center, radius = self._point(x, y), board_length(size)
            if radius <= 0 or not math.isfinite(first + last):
                continue
            sweep = (last - first) % 360
            if sweep < 1e-6:
                sweep = 360.0
            a, b = (self._around(x, y, size, turn) for turn in (first, first + sweep))
            if sweep == 360.0:
                b = a
                if item.layer in _SILK and item.polygon == _NOTHING and not item.keepout:
                    self.own[item.part].silk[_SILK[item.layer]].append(SilkShape((center,), radius))
                    continue
            line = swept(center, radius, math.radians(first), math.radians(sweep), a, b)
            made += self._line(item, line, board_length(width))
        for item, _ in self._items("VIAS6", _VIA):
            x, y, size, hole, start, end = item.numbers("4i2B", 13)
            if {start, end} != {1, 32}:
                self.left["vias"] += 1
            diameter, drill = board_length(size), board_length(hole)
            if 0 < drill < diameter:
                made.append(Via(new_id("via"), self._point(x, y), diameter, drill, self._net(item.net)))
        return made

    def _around(self, x: int, y: int, radius: int, degrees: float) -> Point:
        turn = math.radians(degrees)
        return self._point(x + radius * math.cos(turn), y + radius * math.sin(turn))

    def _texts(self) -> None:
        wide: dict[int, str] = {}
        data, at = self.file.read("WIDESTRINGS6/DATA"), 0
        while at + 8 <= len(data):
            key, size = struct.unpack_from("<2I", data, at)
            wide[key] = data[at + 8 : at + 8 + size].decode("utf-16-le", "replace").rstrip("\0")
            at += 8 + size
        for item, pieces in self._items("TEXTS6", _TEXT, 2):
            if item.layer in self.copper:
                self.left["texts"] += 1
            if item.layer not in _SILK:
                continue
            x, y, height, _, turn, mirrored = item.numbers("iiiHdB", 13)
            text = pieces[1][1 : 1 + pieces[1][0]].decode("cp1252", "replace") if pieces[1] else ""
            size = board_length(height)
            comment = designator = False
            if len(item.data) >= 119:
                comment, designator, _, font = item.numbers("4B", 40)
                text = wide.get(item.numbers("I", 115)[0], text)
                if font == 1:
                    size = round(size * _TRUETYPE)
                elif font == 2:
                    continue  # a barcode
            self.own[item.part].texts.append(
                _Text(
                    item,
                    self._point(x, y),
                    min(size, mm(50)),
                    turn if math.isfinite(turn) else 0.0,
                    bool(mirrored),
                    bool(comment),
                    bool(designator),
                    text,
                )
            )

    @staticmethod
    def _lettering(texts: list[_Text]) -> list[SilkShape]:
        found: list[SilkShape] = []
        for text in texts:
            # Words such as ".Layer_Name" stand for something that Altium fills in.
            if text.height <= 0 or re.match(r"\.[A-Za-z_]+$", text.text):
                continue
            lines = [line for line in re.split(r"\r\n?|\n", text.text)][:50]
            for row, line in enumerate(reversed(lines)):
                strokes = text_strokes(line, text.height, (0, 0), text.mirrored)
                if not line.strip() or not strokes:
                    continue
                x0, _, x1, _ = bbox_of(p for stroke in strokes for p in stroke)
                dx = -x1 if text.mirrored else -x0
                dy = text.height // 2 + round(row * text.height * 1.5)
                for stroke in strokes:
                    turned = (rotate((x + dx, y + dy), text.turn) for x, y in stroke)
                    found.append(SilkShape(tuple((x + text.at[0], y + text.at[1]) for x, y in turned)))
        return found

    def _areas(self) -> list[Any]:
        made: list[Any] = []
        for item, _ in self._items("FILLS6", _FILL):
            x0, y0, x1, y1, turn = item.numbers("4id", 13)
            a, b = self._point(x0, y0), self._point(x1, y1)
            mx, my = (a[0] + b[0]) // 2, (a[1] + b[1]) // 2
            box = [rotate((x - mx, y - my), turn) for x, y in ((a[0], a[1]), (b[0], a[1]), (b[0], b[1]), (a[0], b[1]))]
            made += self._solid(item, [(x + mx, y + my) for x, y in box])
        # Newer files hold every region twice, the second time with real arcs.
        shaped = self.file.read("SHAPEBASEDREGIONS6/DATA")
        for item, _ in self._items("SHAPEBASEDREGIONS6" if shaped else "REGIONS6", _REGION):
            (holes,) = item.numbers("H", 14)
            (size,) = item.numbers("I", 18)
            about = parse_record(item.data[22 : 22 + size])
            kind = about.whole("KIND")
            if about.flag("ISBOARDCUTOUT"):
                ring = without_repeats(tuple(self._region(item, 22 + size, bool(shaped))))
                if polygon_problem(ring):
                    self.left["holes"] += 1
                else:
                    self.holes.append(ring)
                continue
            if kind == 1:
                self.left["cutouts"] += item.layer in (*self.copper, _EVERY)
                continue
            if kind != 0:
                continue
            if holes and item.polygon == _NOTHING and item.layer in self.copper:
                self.left["cutouts"] += holes
            made += self._solid(item, self._region(item, 22 + size, bool(shaped)))
        clearance, joins = self._area_clearance(), self._joins("PolygonConnect", "CONNECTSTYLE", "AIRGAPWIDTH")
        around, plane_joins = self._plane_rules()
        polygons = records(self.file.read("POLYGONS6/DATA"))
        empty: list[str] = []
        most = max((p.whole("POURINDEX") for p in polygons), default=0)
        for record in polygons:
            number = _NAMED.get(record.text("LAYER").upper(), 0)
            if number not in self.copper:
                self.left["inner"] += 1
                continue
            plane = number in _PLANES
            points = without_repeats(tuple(self._moved(outline(record))))
            if polygon_problem(points):
                self.left["odd"] += 1
                continue
            net = self._net(record.whole("NET", _NOTHING))
            solid = record.text("HATCHSTYLE").casefold() in ("solid", "horizontal", "")
            if record.flag("SHELVED") or record.text("HATCHSTYLE").casefold() == "none":
                name = self._net_name(net)
                empty.append(name)
            neck = record.length("NECKWIDTHTHRESHOLD") if record.flag("REMOVENECKS") else 0
            width = record.length("TRACKWIDTH") if not solid else neck
            made.append(
                Zone(
                    new_id("zon"),
                    self.copper[number],
                    points,
                    net,
                    clearance=around if plane else clearance,
                    min_width=min(mm(2), max(width, mm(0.1))),
                    **(plane_joins if plane else joins),
                    islands=Islands.REMOVE if record.flag("REMOVEDEAD") or net else Islands.KEEP,
                    # Altium fills the lowest number first. In a plane the smaller parts are cut out of the larger
                    # ones, which is also what equal numbers mean here.
                    priority=0 if plane else min(1000, max(0, most - record.whole("POURINDEX"))),
                )
            )
            self.left["areas"] += 1
        made += self._whole_planes({z.layer for z in made}, around, plane_joins)
        self._count_cuts(made)
        if empty:
            self.target.note(
                "These copper areas are not filled in Altium, but CircuitForge fills every area.", sorted_names(empty)
            )
        return made

    def _joins(self, kind: str, style: str, gap: str) -> dict[str, Any]:
        """How a rule wants pads to be joined to copper areas."""
        rule = self._rule(kind) or Record()
        return {
            "connection": PadConnection.SOLID if rule.text(style).casefold() == "direct" else PadConnection.THERMAL,
            "thermal_gap": rule.length(gap, mm(0.25)),
            "spoke_width": max(1_000, rule.length("RELIEFCONDUCTORWIDTH", mm(0.25))),
        }

    def _plane_rules(self) -> tuple[int, dict[str, Any]]:
        """The clearance and the pad connections in internal planes."""
        rule = self._rule("PlaneClearance") or Record()
        joins = self._joins("PlaneConnect", "PLANECONNECTSTYLE", "RELIEFAIRGAP")
        # Altium measures it from the hole, because pins that pass through have no copper in a plane. Here they keep
        # their rings, so the usual distance between copper is enough around them.
        return min(self._area_clearance(), rule.length("CLEARANCE", mm(0.25))), joins

    def _whole_planes(self, divided: set[Layer], clearance: int, joins: dict[str, Any]) -> list[Zone]:
        """Planes that the file does not draw are copper over the whole board, on the net that the board names."""
        made: list[Zone] = []
        unknown: list[str] = []
        for number, layer in self.copper.items():
            if number not in _PLANES or layer in divided:
                continue
            name = readable(self.info.text(f"PLANE{number - 38}NETNAME")).casefold()
            index = next((i for i, n in enumerate(self.nets) if n.name.casefold() == name), None)
            if index is None or not self._closed():
                unknown.append(self.stack.inner[layer.number - 1] or layer.label)
                continue
            self.left["areas"] += 1
            made.append(Zone(new_id("zon"), layer, self.edge, self._net(index), clearance, **joins))
        if unknown:
            self.target.note(
                "These internal planes have no net, so they are empty in CircuitForge.", sorted_names(unknown)
            )
        return made

    def _count_cuts(self, zones: list[Zone]) -> None:
        """Lines on a plane take copper away. Those along the edge of a part of it only divide it, which the zones do."""
        borders: dict[Layer, list[tuple[Point, Point]]] = defaultdict(list)
        for layer in {self.copper[number] for number, _, _ in self.cuts}:
            borders[layer] = list(edges(self.edge)) if self._closed() else []
            borders[layer] += [side for z in zones if z.layer is layer for side in edges(z.points)]
        for number, points, width in self.cuts:
            near = width + mm(0.6)
            for a, b in zip(points, points[1:], strict=False):
                middle = ((a[0] + b[0]) // 2, (a[1] + b[1]) // 2)
                sides = borders[self.copper[number]]
                self.left["planes"] += all(point_segment_distance(middle, *side) > near for side in sides)

    def _net_name(self, key: str | None) -> str:
        return next((n.name for n in self.nets if n.id == key), "(no net)")

    def _region(self, item: _Item, at: int, shaped: bool) -> list[Point]:
        (count,) = item.numbers("I", at)
        at += 4
        if count > _MOST_CORNERS:
            raise ProjectError("The file is damaged")
        if not shaped:
            found = [item.numbers("2d", at + 16 * i) for i in range(count)]
            return [self._point(x, y) for x, y in found]
        # The first corner comes again at the end.
        rows = [item.numbers("B5i2d", at + 37 * i) for i in range(count + 1)]
        points: list[Point] = []
        for (bent, x, y, cx, cy, radius, first, last), after in zip(rows, rows[1:], strict=False):
            a, b = self._point(x, y), self._point(after[1], after[2])
            size = board_length(radius)
            if bent and size > 0 and math.isfinite(first + last):
                points += bow(a, b, self._point(cx, cy), size, first, last)[:-1]
            else:
                points.append(a)
        return points

    def _solid(self, item: _Item, points: list[Point]) -> list[Zone]:
        """A shape that is copper as it is, or a drawing on the silkscreen."""
        if item.polygon != _NOTHING:
            return []  # part of the filling of a copper area
        if item.teardrop:
            self.left["teardrops"] += 1
        elif item.keepout:
            self.left["keepout"] += 1
        elif item.layer in _PLANES and item.layer in self.copper:
            self.left["planes"] += 1
        elif item.layer in _INNER and item.layer not in self.copper:
            self.left["inner"] += 1
        elif item.layer in _SILK and points:
            self.own[item.part].silk[_SILK[item.layer]].append(SilkShape((*points, points[0])))
        elif item.layer in self.copper:
            corner = without_repeats(tuple(points))
            if polygon_problem(corner):
                self.left["odd"] += 1
                return []
            clearance = min(self._area_clearance(), mm(0.2))
            return [
                Zone(
                    new_id("zon"),
                    self.copper[item.layer],
                    corner,
                    self._net(item.net),
                    clearance,
                    min_width=mm(0.05),
                    connection=PadConnection.SOLID,
                    islands=Islands.KEEP,
                    priority=1001,
                )
            ]
        return []

    # -- parts ------------------------------------------------------------------------------

    def _part(self, record: Record, own: _Own) -> list[Any]:
        name = record.text("PATTERN").strip() or "Footprint"
        side = Layer.BOTTOM if record.text("LAYER").upper() == "BOTTOM" else Layer.TOP
        bottom = side is Layer.BOTTOM
        origin = self._moved([(record.length("X"), record.length("Y"))])[0]
        # Turned about the other axis when it was flipped to the bottom, compared with CircuitForge.
        turn = normalize_angle(record.number("ROTATION") + (180 if bottom else 0))

        def local(p: Point) -> Point:
            x, y = rotate((p[0] - origin[0], p[1] - origin[1]), -turn)
            return (-x, y) if bottom else (x, y)

        designator = next((t for t in own.texts if t.designator), None)
        value = next((t.text for t in own.texts if t.comment), "")
        ref = readable(designator.text if designator else record.text("SOURCEDESIGNATOR"))
        pads: list[PadDef] = []
        nets: dict[str, str] = {}
        for item, stack, number in own.pads:
            made = self._pad(item, stack, number, side, name)
            if made is None:
                continue
            angle = normalize_angle((turn - made.rotation) if bottom else (made.rotation - turn))
            made = _straight(made, local((made.x, made.y)), angle)
            net = self._net(item.net) if made.kind is not PadKind.HOLE else None
            while net and nets.get(made.number, net) != net:  # one number on two nets
                made = replace(made, number=made.number + "'")
            if net:
                nets[made.number] = net
            pads.append(made)
        visible = [t for t in own.texts if _SILK[t.item.layer] is side and not t.designator]
        texts = [t for t in visible if not t.comment]
        self.left["values"] += len(texts) < len(visible) and record.flag("COMMENTON")
        shapes = own.silk[side] + self._lettering(texts)
        silk = [SilkShape(tuple(local(p) for p in s.points), s.radius) for s in shapes]
        # In the same order for every copy of the part, which the file does not promise.
        pads.sort(key=lambda p: (natural_key(p.number), _near((p.x, p.y))))
        silk = [SilkShape(s.points[::-1], s.radius) if _near(s.points[-1]) < _near(s.points[0]) else s for s in silk]
        silk.sort(key=lambda s: (_near(s.points[0]), _near(s.points[-1]), len(s.points)))
        if not pads and not silk:
            return []
        extent = [q for pad in pads for q in corners(pad.local_shape().points, pad.local_shape().radius)]
        if not extent or len(silk) < 200:
            extent += [q for s in silk for q in corners(s.points, s.radius)]
        holes_only = all(p.kind is PadKind.HOLE for p in pads)
        prefix = re.sub(r"[\d_?]+$", "", ref) or ("H" if holes_only else "X")
        footprint = self.shelf.named(
            FootprintDef(
                name,
                CATEGORY,
                record.text("FOOTPRINTDESCRIPTION") or record.text("SOURCEDESCRIPTION") or "Imported from Altium",
                prefix,
                tuple(pads),
                tuple(silk),
                bbox_of(extent),  # Altium keeps no margin with a part
            )
        )
        shown = designator is not None and record.flag("NAMEON", True) and _SILK[designator.item.layer] is side
        part = Component(
            new_id("cmp"),
            ref,
            readable(value),
            footprint,
            origin,
            turn,
            side,
            tuple(sorted(nets.items(), key=lambda kv: natural_key(kv[0]))),
            label=self._place(designator, own, shown),
        )
        self.paths[part.id] = record.text("SOURCEUNIQUEID").strip("\\")
        self.sources[part.id] = readable(record.text("SOURCEDESIGNATOR"))
        return [part]

    def _place(self, name: _Text | None, own: _Own, shown: bool) -> LabelPlace:
        """The place that is nearest to where Altium prints the name of the part."""
        if name is None or not shown or not name.text:
            return LabelPlace.HIDDEN
        points = [self._point(*item.numbers("2i", 13)) for item, _, _ in own.pads] or [name.at]
        lettering = [p for s in self._lettering([name]) for p in s.points] or [name.at]
        x0, y0, x1, y1 = bbox_of(lettering)
        x, y = (x0 + x1) // 2, (y0 + y1) // 2
        x0, y0, x1, y1 = bbox_of(points)
        if x0 <= x <= x1 and y0 <= y <= y1:
            return LabelPlace.CENTER
        away = {
            LabelPlace.ABOVE: y - y1,
            LabelPlace.BELOW: y0 - y,
            LabelPlace.LEFT: x0 - x,
            LabelPlace.RIGHT: x - x1,
        }
        return max(away, key=lambda k: away[k])

    def _pad(self, item: _Item, stack: bytes, number: str, side: Layer, footprint: str) -> PadDef | None:
        """A pad at its place and angle on the board."""
        px, py, *sizes, hole = item.numbers("9i", 13)
        shapes = item.numbers("3B", 49)
        turn, plated, _, mode = item.numbers("d3B", 52)
        x, y = self._point(px, py)
        turn = normalize_angle(turn) if math.isfinite(turn) else 0.0
        drill = board_length(hole)
        where = f"{footprint} pad {number}" if number else footprint
        through = item.layer == _EVERY and drill > 0
        if item.layer in _INNER:
            self.left["inner"] += 1
            return None
        if item.layer not in _COPPER and item.layer != _EVERY:
            return None  # an opening in a mask, or a drawing
        ends = [0, 2] if item.layer == _EVERY else [2 if item.layer == 32 and mode else 0]
        looks = [self._look(sizes, shapes, stack, end) for end in ends]
        width, height, shape, corner, move, exact = looks[0]
        if not exact:
            self.octagons.add(where)
        if len(looks) > 1 and mode and looks[0] != looks[1]:
            self.uneven.add(where)
        if through:
            if len(stack) >= 275 and stack[262] == 2:
                slot = board_length(struct.unpack_from("<i", stack, 263)[0])
                if slot != drill:
                    self.simplified.slots.add(where)
            elif len(stack) >= 275 and stack[262] == 1:
                self.square.add(where)
            if move != (0, 0):
                # The hole stays where it is and the copper gives way, so nothing comes closer.
                smaller = (width - 2 * abs(move[0]), height - 2 * abs(move[1]))
                width, height = smaller if min(smaller) > drill else (drill + 10,) * 2
                corner = None if corner is None else min(corner, min(width, height) // 2)
                self.simplified.offsets.add(where)
            if drill >= min(width, height) or (not plated and item.net == _NOTHING and drill * 1.02 >= width):
                return PadDef("", x, y, drill, drill, PadShape.CIRCLE, PadKind.HOLE, drill)
            return PadDef(number, x, y, width, height, shape, PadKind.THROUGH, drill, "", turn, corner)
        if min(width, height) <= 0:
            return None
        dx, dy = rotate(move, turn)
        kind = PadKind.SMD if item.layer == _EVERY or _COPPER[item.layer] is side else PadKind.BACK
        return PadDef(number, x + dx, y + dy, width, height, shape, kind, 0, "", turn, corner)

    @staticmethod
    def _look(
        sizes: list[int], shapes: tuple[int, ...], stack: bytes, end: int
    ) -> tuple[int, int, PadShape, int | None, Point, bool]:
        """Size, shape, corner and offset on the top (0) or the bottom (2), and whether nothing was changed."""
        width, height = board_length(sizes[2 * end]), board_length(sizes[2 * end + 1])
        form, layer = shapes[end], 0 if end == 0 else 31
        move, percent = (0, 0), None
        if len(stack) >= 596:
            ox, oy = (struct.unpack_from("<i", stack, at + 4 * layer)[0] for at in (275, 403))
            move = (board_length(ox), board_length(oy))
            if stack[532 + layer] == 9:
                percent = min(100, stack[564 + layer])
        short = min(width, height)
        if percent is not None:
            return width, height, PadShape.ROUNDRECT, short * percent // 200, move, True
        if form == 1:
            return width, height, PadShape.CIRCLE if width == height else PadShape.OVAL, None, move, True
        if form == 3:  # an octagon, whose corners are cut by a quarter
            return width, height, PadShape.ROUNDRECT, short // 4, move, False
        return width, height, PadShape.RECT, None, move, True

    def _free_pad(self, item: _Item, stack: bytes, number: str) -> list[Component]:
        side = _COPPER.get(item.layer, Layer.TOP)
        made = self._pad(item, stack, number or "1", side, "Free pad")
        if made is None:
            return []
        at = (made.x, made.y)
        turn = -made.rotation if side is Layer.BOTTOM else made.rotation
        pad = _straight(made, (0, 0), normalize_angle(turn))
        half = max(pad.width, pad.height) // 2 + mm(0.25)
        shape = f"{pad.width / 1e6:g} x {pad.height / 1e6:g}" if pad.width != pad.height else f"{pad.width / 1e6:g}"
        name = f"Hole {pad.drill / 1e6:g} mm" if pad.kind is PadKind.HOLE else f"Pad {shape} mm"
        box = (-half, -half, half, half)
        text = "A pad that belongs to no part"
        footprint = self.shelf.named(FootprintDef(name, CATEGORY, text, "H", (pad,), (), box))
        net = self._net(item.net) if pad.kind is not PadKind.HOLE else None
        nets = ((pad.number, net),) if net else ()
        return [Component(new_id("cmp"), "", "", footprint, at, 0.0, side, nets, label=LabelPlace.HIDDEN)]

    # -- rules ------------------------------------------------------------------------------

    def _ranked(self, kind: str) -> list[Record]:
        found = [r for r in self.rules if r.text("RULEKIND") == kind and r.flag("ENABLED", True)]
        return sorted(found, key=lambda r: r.whole("PRIORITY"))

    @staticmethod
    def _scopes(rule: Record) -> tuple[str, str]:
        first, second = (" ".join(rule.text(f"SCOPE{n}EXPRESSION", "All").split()) for n in (1, 2))
        return first.strip("()") if first.count("(") == 1 and first.startswith("(") else first, second

    def _rule(self, kind: str) -> Record | None:
        """The rule for everything on the board."""
        return next((r for r in self._ranked(kind) if {s.casefold() for s in self._scopes(r)} == {"all"}), None)

    def _area_clearance(self) -> int:
        for rule in self._ranked("Clearance"):
            first, second = self._scopes(rule)
            if re.fullmatch(r"(?i)\(?(In|Is)(Any)?Poly(gon)?\)?", first) and second.casefold() == "all":
                return min(mm(10), rule.length("GAP"))
        rule_for_all = self._rule("Clearance")
        return min(mm(10), rule_for_all.length("GAP")) if rule_for_all else mm(0.25)

    def _limits(self) -> None:
        board = self.target.board
        chosen = dict.fromkeys((f for f in Limits.__slots__), 0)
        for name, kind, key in (
            ("clearance", "Clearance", "GAP"),
            ("trace_width", "Width", "MINLIMIT"),
            ("via_diameter", "RoutingVias", "MINWIDTH"),
            ("via_drill", "HoleSize", "MINLIMIT"),
            ("pad_drill", "HoleSize", "MINLIMIT"),
            ("via_ring", "MinimumAnnularRing", "MINIMUMRING"),
            ("pad_ring", "MinimumAnnularRing", "MINIMUMRING"),
            ("hole_spacing", "HoleToHoleClearance", "GAP"),
            ("edge_clearance", "BoardOutlineClearance", "GAP"),
        ):
            rule = self._rule(kind)
            chosen[name] = min(mm(20), max(0, rule.length(key))) if rule else 0
        classes: dict[str, NetClass] = {}
        members: dict[str, str] = {}
        for record in records(self.file.read("CLASSES6/DATA")):
            title = record.text("NAME").strip()
            if record.whole("KIND") != 0 or not title or title.casefold() in ("all nets", *classes):
                continue
            made = NetClass(new_id("cls"), title)
            i = 0
            while f"M{i}" in record:
                members.setdefault(readable(record[f"M{i}"]).casefold(), made.id)
                i += 1
            if i:
                classes[title.casefold()] = made
        single: dict[str, NetLimits] = {}
        skipped: list[str] = []
        for kind, key, name in (
            ("Clearance", "GAP", "clearance"),
            ("Width", "MINLIMIT", "trace_width"),
            ("RoutingVias", "MINWIDTH", "via_diameter"),
        ):
            for rule in self._ranked(kind):
                first, second = self._scopes(rule)
                if first.casefold() == "all" and second.casefold() == "all":
                    continue
                match = re.fullmatch(r"(?i)(InNetClass|InNet)\s*\(\s*'([^']*)'\s*\)", first)
                scope = readable(match[2]).casefold() if match else ""
                value = min(mm(20), rule.length(key))
                if not match or second.casefold() != "all" or value <= 0:
                    if not re.search(r"(?i)poly", first):
                        skipped.append(rule.text("NAME") or kind)
                elif match[1].casefold() == "innet":
                    known = single.get(scope, NetLimits())
                    if getattr(known, name) is None:
                        single[scope] = replace(known, **{name: value})
                elif scope in classes and getattr(classes[scope].limits, name) is None:
                    entry = classes[scope]
                    classes[scope] = replace(entry, limits=replace(entry.limits, **{name: value}))
        rules = replace(DesignRules(), limits=Limits(**chosen), classes=tuple(classes.values()))
        changes: dict[str, Any] = {board.rules.id: rules}
        for net in board.nets:
            text = net.name.casefold()
            if text in members or text in single:
                changes[net.id] = replace(net, net_class=members.get(text), limits=single.get(text, net.limits))
        output = board.output
        mask, paste = self._rule("SolderMaskExpansion"), self._rule("PasteMaskExpansion")
        if mask:
            output = replace(
                output, export=replace(output.export, mask_margin=min(mm(1), max(0, mask.length("EXPANSION"))))
            )
        if paste:
            output = replace(
                output, export=replace(output.export, paste_margin=min(mm(1), max(0, -paste.length("EXPANSION"))))
            )
        changes[output.id] = output
        board.apply(changes)
        self.target.note("Clearances and other limits were taken from the Altium board.", check=False)
        if skipped:
            self.target.note(
                "These rules of Altium apply in special cases that CircuitForge does not have, so they were left out.",
                sorted_names(skipped),
            )


def _near(p: Point) -> Point:
    """The point without what rounding does to it."""
    return (round(p[0] / 10_000), round(p[1] / 10_000))


def _straight(pad: PadDef, at: Point, angle: float) -> PadDef:
    """The pad at another place and angle, without an angle where width and height can say the same."""
    width, height = pad.width, pad.height
    angle = round(angle, 6) % 360
    if angle % 180 == 90:
        width, height, angle = height, width, 0.0
    elif angle % 180 == 0 or pad.shape is PadShape.CIRCLE:
        angle = 0.0
    return replace(pad, x=at[0], y=at[1], width=width, height=height, rotation=angle)


__all__ = ["CATEGORY", "BoardReader"]
