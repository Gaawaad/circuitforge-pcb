"""Writes the board as a ``.kicad_pcb`` file, its footprints as a library, and its limits for the project file."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from .edge import stretches
from .fabrication import origin
from .geometry import Point, bbox_of, bbox_overlap, edges, normalize_angle, polygon_area, rotate
from .kicad_write import BOARD_FORM, GENERATOR, Expr, Text, font, key_for, length, net_text, number, spot
from .lettering import FONTS
from .model import (
    INNER_LAYERS,
    LABEL_HEIGHT,
    SIDES,
    SILK_WIDTH,
    Board,
    Component,
    Cutout,
    FootprintDef,
    Islands,
    LabelPlace,
    Layer,
    Outline,
    PadConnection,
    PadDef,
    PadKind,
    PadShape,
    SilkText,
    Zone,
    label_spot,
)
from .output_settings import ModelRef
from .project import Project
from .schematic import SHEETS
from .units import mm
from .zones import Piece, fill_board

COPPER = {
    Layer.TOP: "F.Cu",
    **{layer: f"In{layer.number}.Cu" for layer in INNER_LAYERS},
    Layer.BOTTOM: "B.Cu",
}
_SIDE = {Layer.TOP: "F", Layer.BOTTOM: "B"}
_OTHER_LAYERS = (
    (32, "B.Adhes", "B.Adhesive"),
    (33, "F.Adhes", "F.Adhesive"),
    (34, "B.Paste", ""),
    (35, "F.Paste", ""),
    (36, "B.SilkS", "B.Silkscreen"),
    (37, "F.SilkS", "F.Silkscreen"),
    (38, "B.Mask", ""),
    (39, "F.Mask", ""),
    (40, "Dwgs.User", "User.Drawings"),
    (41, "Cmts.User", "User.Comments"),
    (42, "Eco1.User", "User.Eco1"),
    (43, "Eco2.User", "User.Eco2"),
    (44, "Edge.Cuts", ""),
    (45, "Margin", ""),
    (46, "B.CrtYd", "B.Courtyard"),
    (47, "F.CrtYd", "F.Courtyard"),
    (48, "B.Fab", ""),
    (49, "F.Fab", ""),
)
#: Fonts whose look matters, so their letters are written as lines.
_DRAWN_FONTS = ("serif", "serif-italic", "script")
_COPPER_THICKNESS = mm(0.035)
#: How a model is found, by footprint: its path as KiCad has to read it, or nothing.
ModelPath = Callable[[ModelRef], str]


@dataclass(slots=True)
class BoardFile:
    board: Expr = field(default_factory=list)
    #: footprints for the library: name -> file
    footprints: dict[str, Expr] = field(default_factory=dict)
    #: net -> name in KiCad
    nets: dict[str, str] = field(default_factory=dict)
    #: texts that became lines
    drawn_texts: int = 0
    #: parts on the board that the schematic does not have
    board_only: list[str] = field(default_factory=list)


# -- footprints -----------------------------------------------------------------------------


def _line(a: Point, b: Point, layer: str, width: int, kind: str = "fp_line") -> Expr:
    return [kind, spot("start", a), spot("end", b), _stroke(width), ["layer", Text(layer)]]


def _stroke(width: int) -> Expr:
    return ["stroke", ["width", length(width)], ["type", "solid"]]


def _pad(pad: PadDef, flip: Callable[[Point], Point], turn: float, side: Layer) -> Expr:
    """A pad. ``turn`` is the angle of its part in the file, which KiCad adds to the angle of the pad."""
    near, far = _SIDE[side], _SIDE[side.other]
    angle = normalize_angle(turn - pad.rotation if side is Layer.BOTTOM else turn + pad.rotation)
    at = spot("at", flip((pad.x, pad.y)), angle or None)
    size = ["size", length(pad.width), length(pad.height)]
    if pad.kind is PadKind.HOLE:
        hole = length(pad.drill)
        through = ["layers", Text("*.Cu"), Text("*.Mask")]
        return ["pad", Text(""), "np_thru_hole", "circle", at, ["size", hole, hole], ["drill", hole], through]
    shape = pad.shape.value
    if pad.shape is PadShape.CIRCLE and pad.width != pad.height:
        shape = "oval"
    more: list[Expr] = []
    if pad.shape is PadShape.ROUNDRECT:
        short = min(pad.width, pad.height)
        corner = short // 4 if pad.corner is None else min(pad.corner, short // 2)
        more = [["roundrect_rratio", number(corner / short)]]
    if pad.kind is PadKind.THROUGH:
        layers = ["*.Cu", "*.Mask"]
        return [
            *("pad", Text(pad.number), "thru_hole", shape, at, size, ["drill", length(pad.drill)]),
            ["layers", *map(Text, layers)],
            *more,
        ]
    on = near if pad.kind is PadKind.SMD else far
    layers = [f"{on}.Cu", f"{on}.Paste", f"{on}.Mask"]
    return ["pad", Text(pad.number), "smd", shape, at, size, ["layers", *map(Text, layers)], *more]


def _footprint(
    fp: FootprintDef, turn: float, side: Layer, model: tuple[str, ModelRef] | None
) -> tuple[list[Expr], list[Expr], list[Expr]]:
    """Drawings, pads and 3D model of a footprint. KiCad keeps parts on the bottom flipped top to bottom."""

    def flip(p: Point) -> Point:
        return p if side is Layer.BOTTOM else (p[0], -p[1])

    print_, yard = f"{_SIDE[side]}.SilkS", f"{_SIDE[side]}.CrtYd"
    drawings: list[Expr] = []
    for shape in fp.silk:
        if len(shape.points) == 1:
            x, y = flip(shape.points[0])
            end = spot("end", (x + shape.radius, y))
            circle = ["fp_circle", spot("center", (x, y)), end, _stroke(SILK_WIDTH), ["fill", "none"]]
            drawings.append([*circle, ["layer", Text(print_)]])
            continue
        placed = [flip(p) for p in shape.points]
        drawings += [_line(a, b, print_, SILK_WIDTH) for a, b in zip(placed, placed[1:], strict=False) if a != b]
    if fp.pads:
        x0, y0, x1, y1 = fp.courtyard
        corners = [flip(p) for p in ((x0, y0), (x1, y0), (x1, y1), (x0, y1))]
        drawings += [_line(a, b, yard, mm(0.05)) for a, b in edges(corners) if a != b]
    pads = [_pad(pad, flip, turn, side) for pad in fp.pads]
    models: list[Expr] = []
    if model:
        path, ref = model
        size = number(ref.scale)
        models.append(
            [
                "model",
                Text(path),
                ["offset", ["xyz", *map(number, ref.offset)]],
                ["scale", ["xyz", size, size, size]],
                ["rotate", ["xyz", *(number(-a) for a in ref.rotation)]],
            ]
        )
    return drawings, pads, models


def _kind(fp: FootprintDef) -> str:
    kinds = {p.kind for p in fp.pads}
    return "through_hole" if PadKind.THROUGH in kinds else "smd" if kinds - {PadKind.HOLE} else ""


def _text(kind: str, text: str, at: Point, layer: str, mirrored: bool, hide: bool = False) -> Expr:
    look = font(LABEL_HEIGHT, SILK_WIDTH, justify=("mirror",) if mirrored else ())
    return ["fp_text", kind, Text(text), spot("at", at, 0), ["layer", Text(layer)], *(["hide"] if hide else []), look]


def library_footprint(fp: FootprintDef, name: str, model: tuple[str, ModelRef] | None) -> Expr:
    drawings, pads, models = _footprint(fp, 0, Layer.TOP, model)
    x0, y0, x1, y1 = fp.courtyard
    middle = (x0 + x1) // 2
    kind = _kind(fp)
    return [
        "footprint",
        Text(name),
        ["version", BOARD_FORM],
        ["generator", GENERATOR],
        ["layer", Text("F.Cu")],
        ["descr", Text(fp.description)],
        *([["attr", kind]] if kind else []),
        _text("reference", "REF**", (middle, -y1 - mm(0.7)), "F.SilkS", False),
        _text("value", name, (middle, -y0 + mm(1)), "F.Fab", False),
        *drawings,
        *pads,
        *models,
    ]


# -- copper areas ---------------------------------------------------------------------------


def without_holes(piece: Piece) -> list[Point]:
    """The same area as one line: a slit leads from every hole to what is left of it, as KiCad writes areas."""
    if not piece.holes:
        return list(piece.outer)
    holes = sorted(piece.holes, key=min)
    rings: list[tuple[Point, ...]] = [piece.outer]
    for hole in holes:
        first = hole.index(min(hole))
        rings.append((*hole[first:], *hole[:first]))  # each begins with its leftmost point
    tall = mm(0.5)
    rows: dict[int, list[tuple[int, int, Point, Point]]] = defaultdict(list)
    for n, ring in enumerate(rings):
        for i, (a, b) in enumerate(edges(ring)):
            low, high = sorted((a[1], b[1]))
            for row in range(low // tall, high // tall + 1):
                rows[row].append((n, i, a, b))
    #: (ring, side) -> where slits begin there, and the holes that they lead to
    slits: dict[tuple[int, int], list[tuple[Point, int]]] = defaultdict(list)
    for n in range(1, len(rings)):
        x, y = rings[n][0]
        best: tuple[float, int, int] | None = None
        for k, i, a, b in rows[y // tall]:
            if k >= n or not min(a[1], b[1]) <= y <= max(a[1], b[1]):
                continue  # rings farther right come later, so no slits can run in a circle
            if a[1] == b[1]:
                left = max((p[0] for p in (a, b) if p[0] <= x), default=None)
                if left is None:
                    continue
                at: float = left
            else:
                at = a[0] + (b[0] - a[0]) * (y - a[1]) / (b[1] - a[1])
            if at <= x + 1 and (best is None or at > best[0]):
                best = at, k, i
        if best is not None:
            slits[best[1], best[2]].append(((min(round(best[0]), x), y), n))
    path: list[Point] = []
    todo: list[Iterator[Point | int]] = [_around(0, rings, slits)]
    while todo:
        step = next(todo[-1], None)
        if step is None:
            todo.pop()
        elif isinstance(step, int):
            todo.append(_around(step, rings, slits))
        else:
            path.append(step)
    return [p for i, p in enumerate(path) if p != path[i - 1]]


def _around(
    n: int, rings: Sequence[tuple[Point, ...]], slits: dict[tuple[int, int], list[tuple[Point, int]]]
) -> Iterator[Point | int]:
    """The points of a ring from its first back to it, with the numbers of holes where slits lead to them."""
    ring = rings[n]
    for i, a in enumerate(ring):
        yield a
        for at, hole in sorted(slits.get((n, i), ()), key=lambda s: math.dist(a, s[0])):
            yield at
            yield hole
            yield at
    yield ring[0]


def _priorities(board: Board) -> dict[str, int]:
    """KiCad wants areas of different nets that overlap to have different numbers; here the smaller one wins."""
    zones = board.zones
    clash = any(
        a.layer is b.layer
        and a.net != b.net
        and a.priority == b.priority
        and bbox_overlap(bbox_of(a.points), bbox_of(b.points))
        for i, a in enumerate(zones)
        for b in zones[i + 1 :]
    )
    if not clash and all(z.priority >= 0 for z in zones):
        return {z.id: z.priority for z in zones}
    order = sorted(zones, key=lambda z: (-z.priority, abs(polygon_area(z.points)), z.id))
    return {z.id: len(order) - 1 - n for n, z in enumerate(order)}


# -- the board ------------------------------------------------------------------------------


class BoardWriter:
    def __init__(
        self,
        project: Project,
        stem: str,
        footprints: dict[str, str],
        paths: dict[str, str],
        pins: dict[tuple[str, str], str],
        model_path: ModelPath,
    ) -> None:
        """``footprints`` are the names in the library, ``paths`` and ``pins`` say where the schematic has the parts
        and what it calls the nets of their pins."""
        self.project, self.stem, self.names, self.paths = project, stem, footprints, paths
        self.board = project.board
        self.result = BoardFile()
        self.model_path = model_path
        self.result.nets = self._nets(pins)
        self.codes = {key: n for n, key in enumerate(self.result.nets, 1)}
        self.symbols = {s.id: s for s in project.schematic.parts}
        self.alone = self._alone(pins)
        self.move = self._placing()

    def _key(self, *parts: str) -> Expr:
        return ["tstamp", key_for(self.project.id, "board", *parts)]

    def _alone(self, pins: dict[tuple[str, str], str]) -> dict[tuple[str, str], str]:
        """Pads that are left open: (part, pad) -> name. KiCad gives a net to each of them too."""
        found: dict[tuple[str, str], str] = {}
        for comp in self.board.components:
            symbol, nets = self.symbols.get(comp.symbol or ""), dict(comp.pad_nets)
            for pin in symbol.symbol.pins if symbol else ():
                assert symbol
                name, pad = pins.get((symbol.id, pin.number), ""), symbol.pad_for(pin.number)
                if name.startswith("unconnected-(") and pad not in nets:
                    found[comp.id, pad] = name
        for name in dict.fromkeys(found.values()):
            self.codes[name] = len(self.codes) + 1
        return found

    def _nets(self, pins: dict[tuple[str, str], str]) -> dict[str, str]:
        """Nets are called as in the schematic, where the two agree on the pads."""
        symbols = {s.id: s for s in self.project.schematic.parts}
        wanted: dict[str, set[str]] = defaultdict(set)
        for comp in self.board.components:
            nets = dict(comp.pad_nets)
            if symbol := symbols.get(comp.symbol or ""):
                for pin in symbol.symbol.pins:
                    joined, name = nets.get(symbol.pad_for(pin.number)), pins.get((symbol.id, pin.number))
                    if joined and name:
                        wanted[joined].add(name)
        count: dict[str, int] = defaultdict(int)
        for found in wanted.values():
            for name in found:
                count[name] += 1
        result: dict[str, str] = {}
        taken: set[str] = set()
        for net in self.board.nets:
            found = wanted.get(net.id, set())
            only = next(iter(found)) if len(found) == 1 else ""
            if only and count[only] == 1:
                result[net.id] = only
                taken.add(only)
        for net in self.board.nets:
            if net.id not in result:
                base = name = net_text(net.name)
                n = 2
                while name in taken or count.get(name):
                    name, n = f"{base}_{n}", n + 1
                result[net.id] = name
                taken.add(name)
        return {net.id: result[net.id] for net in self.board.nets}

    def _placing(self) -> Callable[[Point], Point]:
        """In the middle of the page, moved by whole millimetres, so that the grid stays where it was."""
        box = (self.board.bbox(["outline"]) if self.board.outline else self.board.bbox()) or (0, 0, 0, 0)
        names = ("A4", "A3", "A2", "A1", "A0")
        wide, high = box[2] - box[0] + mm(40), box[3] - box[1] + mm(80)
        self.paper, size = next(
            (p for p in zip(names, SHEETS, strict=True) if wide <= p[1][0] and high <= p[1][1]), ("A0", SHEETS[-1])
        )
        one = mm(1)
        dx = round((size[0] - box[0] - box[2]) / 2 / one) * one
        dy = round((size[1] + box[1] + box[3]) / 2 / one) * one
        return lambda p: (p[0] + dx, dy - p[1])

    def _net(self, key: str | None, name: bool = False) -> list[Expr]:
        if key is None:
            return [["net", "0"], ["net_name", Text("")]] if name else [["net", "0"]]
        code = ["net", str(self.codes[key])]
        return [code, ["net_name", Text(self.result.nets[key])]] if name else [code]

    def run(self) -> BoardFile:
        board, move = self.board, self.move
        for name, fp in {c.footprint.name: c.footprint for c in board.components}.items():
            self.result.footprints[self.names[name]] = library_footprint(
                fp, self.names[name], self._model(board.output.model(name) or fp.model)
            )
        items: list[Expr] = [self._part(c) for c in board.components]
        items += self._edges()
        for text in board.texts:
            items += self._silk_text(text)
        for trace in board.traces:
            if trace.start != trace.end:
                items.append(
                    [
                        *("segment", spot("start", move(trace.start)), spot("end", move(trace.end))),
                        *(["width", length(trace.width)], ["layer", Text(COPPER[trace.layer])]),
                        *(*self._net(trace.net), self._key(trace.id)),
                    ]
                )
        for via in board.vias:
            items.append(
                [
                    *("via", spot("at", move(via.position)), ["size", length(via.diameter)]),
                    *(["drill", length(via.drill)], ["layers", Text("F.Cu"), Text("B.Cu")]),
                    *(*self._net(via.net), self._key(via.id)),
                ]
            )
        fills, ranks = fill_board(board), _priorities(board)
        items += [self._zone(z, fills[z.id].pieces if z.id in fills else [], ranks[z.id]) for z in board.zones]
        info = board.info
        title: Expr = ["title_block"]
        for key, words in (("title", info.title), ("rev", info.revision), ("company", info.author)):
            if words:
                title.append([key, Text(words)])
        self.result.board = [
            "kicad_pcb",
            ["version", BOARD_FORM],
            ["generator", GENERATOR],
            ["general", ["thickness", length(board.output.thickness)]],
            ["paper", Text(self.paper)],
            *([title] if len(title) > 1 else []),
            ["layers", *self._layers()],
            self._setup(),
            ["net", "0", Text("")],
            *(["net", str(code), Text(self.result.nets.get(key, key))] for key, code in self.codes.items()),
            *items,
        ]
        return self.result

    def _layers(self) -> list[Expr]:
        found: list[Expr] = []
        taken = {name.casefold() for name in (*COPPER.values(), *(n for row in _OTHER_LAYERS for n in row[1:] if n))}
        for n, layer in enumerate(self.board.layers):
            code = 31 if layer is Layer.BOTTOM else n
            row: Expr = [str(code), Text(COPPER[layer]), "signal"]
            name = self.board.stack.inner[layer.number - 1] if layer.number else ""
            name = re.sub(r'[\s"/\\<>:|?*%$()]+', "_", name.strip())
            if name and name.casefold() not in taken:
                taken.add(name.casefold())
                row.append(Text(name))
            found.append(row)
        return found + [[str(n), Text(key), "user", *([Text(name)] if name else [])] for n, key, name in _OTHER_LAYERS]

    def _setup(self) -> Expr:
        export = self.board.output.export
        corner = self.move(origin(self.board))
        plot = [
            "pcbplotparams",
            ["layerselection", "0x00010fc_ffffffff"],
            ["viasonmask", "false" if export.tent_vias else "true"],
            ["subtractmaskfromsilk", "true" if export.clip_silk else "false"],
        ]
        return [
            "setup",
            ["stackup", *self._stack()],
            ["pad_to_mask_clearance", length(export.mask_margin)],
            *([["pad_to_paste_clearance", length(-export.paste_margin)]] if export.paste_margin else []),
            spot("aux_axis_origin", corner),
            spot("grid_origin", corner),
            plot,
        ]

    def _stack(self) -> Iterator[Expr]:
        color = self.board.output.mask_color.capitalize()
        layers, gaps = self.board.layers, self.board.gaps
        for side in ("SilkS", "Paste"):
            kind = "Silk Screen" if side == "SilkS" else "Solder Paste"
            yield ["layer", Text(f"F.{side}"), ["type", Text(f"Top {kind}")]]
        thin = ["thickness", "0.01"]
        yield ["layer", Text("F.Mask"), ["type", Text("Top Solder Mask")], ["color", Text(color)], thin]
        for n, layer in enumerate(layers):
            yield [
                *("layer", Text(COPPER[layer]), ["type", Text("copper")]),
                ["thickness", length(_COPPER_THICKNESS)],
            ]
            if n < len(gaps):
                gap = gaps[n]
                kind = "core" if n % 2 or len(gaps) == 1 else "prepreg"
                yield [
                    *("layer", Text(f"dielectric {n + 1}"), ["type", Text(kind)], ["thickness", length(gap.height)]),
                    *(["material", Text("FR4")], ["epsilon_r", number(gap.er)], ["loss_tangent", "0.02"]),
                ]
        yield ["layer", Text("B.Mask"), ["type", Text("Bottom Solder Mask")], ["color", Text(color)], thin]
        for side in ("Paste", "SilkS"):
            kind = "Silk Screen" if side == "SilkS" else "Solder Paste"
            yield ["layer", Text(f"B.{side}"), ["type", Text(f"Bottom {kind}")]]

    # -- what is on it ------------------------------------------------------------------------

    def _model(self, ref: ModelRef | None) -> tuple[str, ModelRef] | None:
        path = self.model_path(ref) if ref else ""
        return (path, ref) if ref and path else None

    def _part(self, comp: Component) -> Expr:
        board, fp, side = self.board, comp.footprint, comp.side
        bottom = side is Layer.BOTTOM
        turn = normalize_angle(comp.rotation + 180 if bottom else comp.rotation)
        nets = dict(comp.pad_nets)
        drawings, pads, models = _footprint(fp, turn, side, self._model(comp.shape_ref(board.output)))
        for pad, made in zip(fp.pads, pads, strict=True):
            if pad.kind is not PadKind.HOLE and (key := nets.get(pad.number)):
                made.append(["net", str(self.codes[key]), Text(self.result.nets[key])])
            elif pad.kind is not PadKind.HOLE and (name := self.alone.get((comp.id, pad.number))):
                made.append(["net", str(self.codes[name]), Text(name)])
        box = board.object_bbox(comp) or (*comp.position, *comp.position)

        def own(p: Point) -> Point:
            x, y = rotate((p[0] - comp.position[0], p[1] - comp.position[1]), -turn)
            return (x, -y)

        name_at = own(label_spot(comp, box))
        value_at = own(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2))
        hide = comp.label is LabelPlace.HIDDEN or not comp.ref
        near = _SIDE[side]
        path = self.paths.get(comp.symbol or "")
        attributes = [word for word in (_kind(fp),) if word]
        if not path:
            attributes += ["board_only", "exclude_from_pos_files", "exclude_from_bom"] if self.paths else []
            if self.paths and comp.ref:
                self.result.board_only.append(comp.ref)
        items: list[Expr] = [
            _text("reference", comp.ref, name_at, f"{near}.SilkS", bottom, hide),
            _text("value", comp.value, value_at, f"{near}.Fab", bottom),
            *drawings,
            *pads,
        ]
        for n, item in enumerate(items):
            item.append(self._key(comp.id, str(n)))
        return [
            "footprint",
            Text(f"{self.stem}:{self.names[fp.name]}"),
            ["layer", Text(f"{near}.Cu")],
            self._key(comp.id),
            spot("at", self.move(comp.position), turn or None),
            ["descr", Text(fp.description)],
            *self._properties(comp),
            *([["path", Text(path)]] if path else []),
            *([["attr", *attributes]] if attributes else []),
            *items,
            *models,
        ]

    def _properties(self, comp: Component) -> list[Expr]:
        """The fields of the symbol, which KiCad compares with those of the footprint."""
        symbol = self.symbols.get(comp.symbol or "")
        reserved = {"reference", "value", "footprint", "datasheet"}
        fields = {n.casefold(): (n, v) for n, v in reversed(symbol.properties if symbol else ()) if n.strip()}
        return [["property", Text(n), Text(v)] for key, (n, v) in fields.items() if key not in reserved]

    def _edges(self) -> list[Expr]:
        shapes: list[Outline | Cutout] = [*([self.board.outline] if self.board.outline else []), *self.board.cutouts]
        found: list[Expr] = []
        for shape in shapes:
            tail = [_stroke(mm(0.1)), ["layer", Text("Edge.Cuts")]]
            if shape.is_circle:
                x0, y0, x1, y1 = bbox_of(shape.corners)
                x, y = self.move(((x0 + x1) // 2, (y0 + y1) // 2))
                end = spot("end", (x + (x1 - x0) // 2, y))
                found.append(
                    ["gr_circle", spot("center", (x, y)), end, tail[0], ["fill", "none"], tail[1], self._key(shape.id)]
                )
                continue
            for n, way in enumerate(stretches(shape.corners, shape.radii)):
                points = [self.move(p) for p in way]
                names = ("start", "end") if len(points) == 2 else ("start", "mid", "end")
                kind = "gr_line" if len(points) == 2 else "gr_arc"
                placed = [spot(name, p) for name, p in zip(names, points, strict=True)]
                found.append([kind, *placed, *tail, self._key(shape.id, str(n))])
        return found

    def _silk_text(self, text: SilkText) -> list[Expr]:
        layer = f"{_SIDE[text.side]}.SilkS"
        if text.font in _DRAWN_FONTS:
            self.result.drawn_texts += 1
            lines = []
            for n, stroke in enumerate(text.strokes()):
                a, b = self.move(stroke.points[0]), self.move(stroke.points[-1])
                lines.append([*_line(a, b, layer, text.thickness, "gr_line"), self._key(text.id, str(n))])
            members = ["members", *(line[-1][1] for line in lines)]
            name = Text(" ".join(text.text.split())[:40])
            return [*lines, ["group", name, ["id", self._key(text.id)[1]], members]]
        assert text.font in FONTS
        words = text.text.upper() if text.font == "plain" else text.text
        look = ["font", ["size", length(text.height), length(text.height)], ["thickness", length(text.thickness)]]
        mirror = [["justify", "mirror"]] if text.side is Layer.BOTTOM else []
        where = spot("at", self.move(text.position), normalize_angle(text.rotation))
        return [["gr_text", Text(words), where, ["layer", Text(layer)], self._key(text.id), ["effects", look, *mirror]]]

    def _zone(self, zone: Zone, pieces: Sequence[Piece], rank: int) -> Expr:
        layer = Text(COPPER[zone.layer])
        word = {PadConnection.SOLID: ["yes"], PadConnection.THERMAL_HOLES: ["thru_hole_only"]}.get(zone.connection, [])
        # KiCad does not accept bars that are thinner than the thinnest copper of the area.
        bar = max(zone.spoke_width, zone.min_width)

        def points(ring: Sequence[Point]) -> Expr:
            return ["pts", *(spot("xy", self.move(p)) for p in ring)]

        return [
            "zone",
            *self._net(zone.net, True),
            ["layer", layer],
            self._key(zone.id),
            ["hatch", "edge", "0.5"],
            *([["priority", str(rank)]] if rank else []),
            ["connect_pads", *word, ["clearance", length(zone.clearance)]],
            ["min_thickness", length(zone.min_width)],
            ["filled_areas_thickness", "no"],
            [
                "fill",
                "yes",
                ["thermal_gap", length(zone.thermal_gap)],
                ["thermal_bridge_width", length(bar)],
                *([["island_removal_mode", "1"], ["island_area_min", "0"]] if zone.islands is Islands.KEEP else []),
            ],
            ["polygon", points(zone.points)],
            *(["filled_polygon", ["layer", layer], points(without_holes(piece))] for piece in pieces),
        ]


# -- limits ---------------------------------------------------------------------------------


def limits_for(board: Board, names: dict[str, str]) -> dict[str, Any]:
    """The parts of the project file that hold the limits of the board."""
    limits = board.rules.limits

    def size(nm: int) -> float:
        return round(nm / 1e6, 6)

    def net_class(name: str, found: Any) -> dict[str, Any]:
        return {
            "name": name,
            "clearance": size(found.clearance),
            "track_width": size(found.trace_width),
            "via_diameter": size(found.via_diameter),
            "via_drill": size(found.via_drill),
            "microvia_diameter": 0.3,
            "microvia_drill": 0.1,
            "diff_pair_width": 0.2,
            "diff_pair_gap": 0.25,
            "diff_pair_via_gap": 0.25,
            "bus_width": 12,
            "wire_width": 6,
            "line_style": 0,
            "pcb_color": "rgba(0, 0, 0, 0.000)",
            "schematic_color": "rgba(0, 0, 0, 0.000)",
        }

    classes = [net_class("Default", board.rules.board_limits())]
    patterns = []
    taken = {"default"}
    titles: dict[str, str] = {}

    def title_for(wanted: str) -> str:
        title, n = wanted, 2
        while title.casefold() in taken:
            title, n = f"{wanted} {n}", n + 1
        taken.add(title.casefold())
        return title

    for found in board.rules.classes:
        titles[found.id] = title_for(found.name)
        classes.append(net_class(titles[found.id], board.rules.inherited(found.id)))
    pairs = {key: pair for pair in board.rules.pairs for key in pair.nets}
    paired: dict[str, str] = {}
    for net in board.nets:
        title = titles.get(net.net_class or "", "")
        if pair := pairs.get(net.id):
            if pair.id not in paired:
                paired[pair.id] = title_for(pair.name or "Pair")
                made = net_class(paired[pair.id], board.net_limits(net.id))
                classes.append(made | {"diff_pair_width": size(pair.width), "diff_pair_gap": size(pair.gap)})
            title = paired[pair.id]
        elif net.limits != replace(net.limits, clearance=None, trace_width=None, via_diameter=None, via_drill=None):
            title = title_for(net.name)  # limits of its own
            classes.append(net_class(title, board.net_limits(net.id)))
        if title:
            patterns.append({"netclass": title, "pattern": names[net.id]})
    return {
        "board": {
            "design_settings": {
                "defaults": {},
                "meta": {"version": 2},
                "rules": {
                    "min_clearance": size(limits.clearance),
                    "min_track_width": size(limits.trace_width),
                    "min_via_diameter": size(limits.via_diameter),
                    "min_through_hole_diameter": size(min(limits.via_drill, limits.pad_drill)),
                    "min_via_annular_width": size(limits.via_ring),
                    "min_hole_to_hole": size(limits.hole_spacing),
                    "min_hole_clearance": size(limits.hole_clearance),
                    "min_copper_edge_clearance": size(limits.edge_clearance),
                    "min_silk_clearance": size(limits.silk_clearance),
                    "solder_mask_to_copper_clearance": 0.0,
                    "use_height_for_length_calcs": True,
                },
                "track_widths": [],
                "via_dimensions": [],
            },
        },
        "net_settings": {
            "classes": classes,
            "meta": {"version": 3},
            "net_colors": None,
            "netclass_assignments": None,
            "netclass_patterns": patterns,
        },
    }


__all__ = ["COPPER", "SIDES", "BoardFile", "BoardWriter", "library_footprint", "limits_for", "without_holes"]
