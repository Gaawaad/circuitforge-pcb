"""Turns a KiCad board into CircuitForge's own objects."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass, field, replace
from typing import Any

from .converting import Converter, corners, outlines, sorted_names, without_repeats
from .geometry import Point, bbox_of, normalize_angle, polygon_problem, rotate
from .kicad import Node, Stroke, point_list, readable, setting, stroke_of
from .lettering import text_strokes
from .model import (
    BoardInfo,
    Component,
    FootprintDef,
    Islands,
    LabelPlace,
    Layer,
    Net,
    Outline,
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
from .rules import DesignRules, Limits, NetClass, NetLimits
from .units import mm

CATEGORY = "KiCad"
_COPPER = {"F.Cu": Layer.TOP, "B.Cu": Layer.BOTTOM}
_SILK = {"F.SilkS": Layer.TOP, "F.Silkscreen": Layer.TOP, "B.SilkS": Layer.BOTTOM, "B.Silkscreen": Layer.BOTTOM}
_EDGE = "Edge.Cuts"
_DRAWN = ("line", "arc", "circle", "rect", "poly", "curve")
_BOARD_DRAWN = tuple(f"gr_{kind}" for kind in _DRAWN)
_PART_DRAWN = tuple(f"fp_{kind}" for kind in _DRAWN)


def layers_of(node: Node) -> list[str]:
    child = node.get("layers") or node.get("layer")
    return child.values if child else []


def copper_sides(names: Iterable[str]) -> set[Layer]:
    sides: set[Layer] = set()
    for name in names:
        if name in ("*.Cu", "F&B.Cu"):
            sides |= {Layer.TOP, Layer.BOTTOM}
        elif name in _COPPER:
            sides.add(_COPPER[name])
    return sides


def part_property(node: Node, name: str) -> Node | None:
    """``(property "Reference" …)``, or ``(fp_text reference …)`` before KiCad 8."""
    for child in node.children:
        if child.name == "property" and child.text() == name:
            return child
        if child.name == "fp_text" and child.text() == name.lower():
            return child
    return None


@dataclass(slots=True)
class Simplified:
    """Names of what had to be changed, for the report."""

    shapes: set[str] = field(default_factory=set)
    slots: set[str] = field(default_factory=set)
    offsets: set[str] = field(default_factory=set)
    copper: set[str] = field(default_factory=set)
    paste: set[str] = field(default_factory=set)


def _text(node: Node, turn: float, text: str) -> list[tuple[Point, ...]]:
    """Lettering, with the middle of the text about where KiCad has it."""
    font = (effects := node.get("effects")) and effects.get("font")
    size = font.get("size") if font else None
    height = min(size.length(0, mm(1)) if size else mm(1), mm(20))
    lines = [line for line in text.split("\n") if line.strip()][:20]
    justify = (effects.get("justify") if effects else None) or Node()
    mirrored = "mirror" in justify.values
    found: list[tuple[Point, ...]] = []
    for row, line in enumerate(lines):
        strokes = text_strokes(line, height, (0, 0), mirrored)
        if not strokes:
            continue
        x0, _, x1, _ = bbox_of(q for stroke in strokes for q in stroke)
        half = (x1 - x0) // 2 * (-1 if mirrored else 1)
        dx = half if "left" in justify.values else -half if "right" in justify.values else 0
        dy = round(((len(lines) - 1) / 2 - row) * height * 1.6)
        found += [tuple(rotate((x + dx, y + dy), turn) for x, y in stroke) for stroke in strokes]
    return found


class FootprintReader:
    """Reads footprints, from a board or from a library file."""

    def __init__(self, taken: Iterable[str]) -> None:
        self.taken = set(taken)
        self.used: dict[str, list[FootprintDef]] = defaultdict(list)
        self.simplified = Simplified()

    def read(self, node: Node, prefix: str, turn: float = 0.0, bottom: bool = False) -> tuple[FootprintDef, list[Node]]:
        """The footprint seen from its own side, and the pad each of its pads was made from."""

        def own(p: Point) -> Point:
            # KiCad keeps parts on the bottom flipped top to bottom.
            return (p[0], -p[1]) if bottom else p

        def own_turn(angle: float) -> float:
            return normalize_angle(-(angle - turn) if bottom else angle - turn)

        name = node.text().rpartition(":")[2].strip() or "Footprint"
        side = Layer.BOTTOM if bottom else Layer.TOP
        pads: list[PadDef] = []
        sources: list[Node] = []
        for child in node.all("pad"):
            pad = self._pad(child, own, own_turn, side, name)
            if pad:
                pads.append(pad)
                sources.append(child)
        silk: list[SilkShape] = []
        yard: list[Point] = []
        for child in node.all(*_PART_DRAWN):
            layer = (layers_of(child) or [""])[0]
            stroke = stroke_of(child)
            if stroke is None:
                continue
            points = tuple(own(p) for p in stroke.points)
            if _SILK.get(layer) is side:
                silk.append(SilkShape(points, stroke.radius))
            elif layer.endswith((".CrtYd", ".Courtyard")) and layer[0] == ("B" if bottom else "F"):
                yard += corners(points, stroke.radius)
            elif layer in _COPPER:
                self.simplified.copper.add(name)
        for child in node.all("fp_text"):
            layer, text = (layers_of(child) or [""])[0], readable(child.text(1))
            if child.text() != "user" or _SILK.get(layer) is not side or child.flag("hide") or not text or "${" in text:
                continue
            at = child.get("at") or Node()
            x, y = own(at.point())
            # Letters of a part on the bottom are mirrored already, which "own" takes back.
            placed = _text(child, at.number(2) - turn, text)
            silk += [SilkShape(tuple((x + own(p)[0], y + own(p)[1]) for p in line)) for line in placed]
        extent = [q for pad in pads for q in corners(pad.local_shape().points, pad.local_shape().radius)]
        if yard:
            box = bbox_of(yard + extent)
        else:
            extent += [q for s in silk for q in corners(s.points, s.radius)]
            box = bbox_of(extent or [(0, 0)], mm(0.25))
        description = node.value("descr") or "Imported from KiCad"
        made = FootprintDef(name, CATEGORY, description, prefix, tuple(pads), tuple(silk), box)
        return self._named(made), sources

    def _named(self, made: FootprintDef) -> FootprintDef:
        """Equal footprints share one definition; changed copies get a name of their own."""
        base = made.name if made.name not in self.taken else f"{made.name} (KiCad)"
        for known in self.used[base]:
            if _same(known, made):
                return known
        count = len(self.used[base]) + 1
        made = replace(made, name=base if count == 1 else f"{base} ({count})")
        self.used[base].append(made)
        return made

    def _pad(self, node: Node, own: Any, own_turn: Any, side: Layer, footprint: str) -> PadDef | None:
        number, kind, form = node.text(0), node.text(1), node.text(2)
        at, size = node.get("at") or Node(), node.get("size") or Node()
        x, y = own(at.point())
        turn = own_turn(at.number(2))
        width, height = size.length(0), size.length(1, size.length(0))
        where = f"{footprint} pad {number}" if number else footprint
        drill = node.get("drill")
        hole = 0
        if drill:
            slot = "oval" in drill.values
            sizes = [drill.length(i) for i, v in enumerate(drill.values) if v != "oval"]
            hole = min((s for s in sizes if s > 0), default=0)
            if slot and len(sizes) > 1 and sizes[0] != sizes[1]:
                self.simplified.slots.add(where)
        if kind == "np_thru_hole":
            return PadDef("", x, y, hole, hole, PadShape.CIRCLE, PadKind.HOLE, hole) if hole > 0 else None
        sides = copper_sides(layers_of(node))
        if not sides or min(width, height) <= 0:
            if number or any(name.endswith(".Paste") for name in layers_of(node)):
                self.simplified.paste.add(footprint)
            return None

        corner: int | None = None
        if form == "circle":
            shape, height = PadShape.CIRCLE, width
        elif form == "oval":
            shape = PadShape.OVAL
        elif form == "roundrect":
            shape = PadShape.ROUNDRECT
            ratio = node.get("roundrect_rratio")
            corner = round(min(width, height) * min(0.5, max(0.0, ratio.number() if ratio else 0.25)))
            if (chamfer := node.get("chamfer_ratio")) and chamfer.number() > 0 and node.get("chamfer"):
                self.simplified.shapes.add(where)
        else:
            shape = PadShape.RECT
            if form == "custom":
                box = _custom(node, width, height)
                dx, dy = own(((box[0] + box[2]) // 2, (box[1] + box[3]) // 2))
                move = rotate((dx, dy), turn)
                x, y, width, height = x + move[0], y + move[1], box[2] - box[0], box[3] - box[1]
            if form != "rect":
                self.simplified.shapes.add(where)
        if drill and (offset := drill.get("offset")) and offset.point() != (0, 0):
            # The hole stays where it is and the copper gives way, so nothing comes closer.
            ox, oy = offset.point()
            smaller = (width - 2 * abs(ox), height - 2 * abs(oy))
            if min(smaller) > hole:
                width, height = smaller
            else:
                width = height = max(min(width, height), hole + 1)
            corner = None if corner is None else min(corner, min(width, height) // 2)
            self.simplified.offsets.add(where)
        if turn % 180 == 90:
            width, height, turn = height, width, turn - 90
        if turn % 180 == 0 or shape is PadShape.CIRCLE:
            turn = 0.0
        if kind == "thru_hole" and hole > 0:
            if hole >= min(width, height):
                return PadDef("", x, y, hole, hole, PadShape.CIRCLE, PadKind.HOLE, hole)
            return PadDef(number, x, y, width, height, shape, PadKind.THROUGH, hole, "", turn, corner)
        made = PadKind.SMD if side in sides else PadKind.BACK
        return PadDef(number, x, y, width, height, shape, made, 0, "", turn, corner)


def _same(a: FootprintDef, b: FootprintDef) -> bool:
    """Whether two footprints differ by no more than rounding."""

    def flat(fp: FootprintDef) -> tuple[list[Any], list[int]]:
        names: list[Any] = [(p.number, p.shape, p.kind, p.drill, p.corner, round(p.rotation, 1)) for p in fp.pads]
        names += [len(s.points) for s in fp.silk]
        sizes = [v for p in fp.pads for v in (p.x, p.y, p.width, p.height)]
        sizes += [v for s in fp.silk for q in s.points for v in q] + [s.radius for s in fp.silk]
        return names, sizes

    (names, sizes), (others, numbers) = flat(a), flat(b)
    return names == others and all(abs(m - n) <= 100 for m, n in zip(sizes, numbers, strict=True))


def _custom(node: Node, width: int, height: int) -> tuple[int, int, int, int]:
    """The box around a pad that is drawn by hand."""
    box = [(-width // 2, -height // 2), (width // 2, height // 2)]
    for child in (node.get("primitives") or Node()).children:
        if stroke := stroke_of(child):
            half = child.child_length("width") // 2
            box += corners(stroke.points, stroke.radius + half)
    return bbox_of(box)


class BoardReader:
    """Fills the board of a :class:`Converter` from a ``.kicad_pcb`` file."""

    def __init__(self, target: Converter, root: Node, settings: dict[str, Any]) -> None:
        self.target, self.root, self.settings = target, root, settings
        self.footprints = FootprintReader(target.library)
        #: board part -> path of its symbol in the schematic
        self.paths: dict[str, str] = {}
        #: board part -> what its footprint says about 3D models
        self.models: dict[str, list[Node]] = {}
        self.nets: dict[str, Net] = {}
        self.numbered = {n.text(0): n.text(1) for n in root.all("net") if len(n.values) > 1}
        names = root.get("layers") or Node()
        self.layers = [c.text() for c in names.children if c.text().endswith(".Cu")]

    def net(self, node: Node | None) -> str | None:
        """The id of the net named by ``(net 3)``, ``(net 3 "GND")`` or, since KiCad 10, ``(net "GND")``."""
        if node is None or not node.values:
            return None
        name = node.text(1) if len(node.values) > 1 else node.text()
        if len(node.values) == 1 and self.numbered:
            name = self.numbered.get(name, "")
        if not name or name.startswith("unconnected-("):
            return None
        name = readable(name)
        if name.startswith("/") and name.count("/") == 1 and name[1:].casefold() not in self.plain:
            name = name[1:]
        return self.nets.setdefault(name.casefold(), Net(new_id("net"), name)).id

    def run(self) -> None:
        note = self.target.note
        every = [n.text(1) for n in self.root.all("net")]
        for node in self.root.all("footprint", "module", "segment", "via", "zone"):
            every += [n.text(len(n.values) - 1) for c in (node, *node.all("pad")) for n in c.all("net")]
        self.plain = {readable(n).casefold() for n in every if not n.startswith("/")}

        objects: list[Any] = []
        edges: list[Stroke] = []
        parts = list(self.root.all("footprint", "module"))
        for part in parts:
            objects += self._part(part, edges)
        objects += self._tracks()
        objects += self._zones()
        objects += self._drawings(edges)
        shapes = outlines(edges)
        if shapes:
            objects.append(Outline(shapes[0]))
            if len(shapes) > 1:
                note(
                    f"The board edge has {len(shapes) - 1} more closed shapes, such as cut-outs. CircuitForge uses only"
                    " the outer edge, so they were left out."
                )
        elif parts or objects:
            note("The PCB has no closed board edge. Draw one before you make production files.")
        if len(self.layers) > 2:
            note(
                f"This board has {len(self.layers)} copper layers, but CircuitForge has only two. What is on the inner"
                " layers was left out, so connections are missing. Use the board to look at it, not to have it made."
            )
        self._report()
        changes: dict[str, Any] = {n.id: n for n in self.nets.values()}
        changes |= {o.id: o for o in objects}
        changes[self.target.board.info.id] = self._info()
        self.target.board.apply(changes)
        self._rules()

    def _info(self) -> BoardInfo:
        block = self.root.get("title_block") or Node()
        return BoardInfo(
            readable(block.value("title")) or self.target.title, block.value("rev"), block.value("company")
        )

    # -- parts ------------------------------------------------------------------------------

    def _part(self, node: Node, edges: list[Stroke]) -> list[Any]:
        at = node.get("at") or Node()
        origin, turn = at.point(), at.number(2)
        bottom = node.value("layer").startswith("B.")
        for child in node.all(*_PART_DRAWN):
            if _EDGE in layers_of(child) and (stroke := stroke_of(child)):
                placed = []
                for p in stroke.points:
                    x, y = rotate(p, turn)
                    placed.append((x + origin[0], y + origin[1]))
                edges.append(replace(stroke, points=tuple(placed)))
        name = part_property(node, "Reference")
        value = part_property(node, "Value")
        # "REF**" and "G***" stand for parts without a name.
        ref = re.sub(r"\*+$", "", name.text(1) if name else "").strip()
        if ref in ("REF", "G"):
            ref = ""
        holes_only = all(p.text(1) == "np_thru_hole" for p in node.all("pad"))
        prefix = re.sub(r"[\d_?]+$", "", ref) or ("H" if holes_only else "X")
        footprint, sources = self.footprints.read(node, prefix, turn, bottom)
        if not footprint.pads and not footprint.silk:
            return []
        nets: dict[str, str] = {}
        for pad, source in zip(footprint.pads, sources, strict=True):
            if pad.kind is not PadKind.HOLE and (key := self.net(source.get("net"))):
                nets.setdefault(pad.number, key)
        part = Component(
            new_id("cmp"),
            ref,
            readable(value.text(1)) if value else "",
            footprint,
            origin,
            normalize_angle(turn + 180 if bottom else turn),
            Layer.BOTTOM if bottom else Layer.TOP,
            tuple(sorted(nets.items(), key=lambda kv: natural_key(kv[0]))),
            label=self._label_place(name, footprint, turn, bottom),
        )
        if path := node.value("path"):
            self.paths[part.id] = path
        self.models.setdefault(footprint.name, list(node.all("model")))
        return [part]

    @staticmethod
    def _label_place(name: Node | None, footprint: FootprintDef, turn: float, bottom: bool) -> LabelPlace:
        """The place that is nearest to where KiCad prints the reference."""
        layer = (layers_of(name) if name else None) or [""]
        side = Layer.BOTTOM if bottom else Layer.TOP
        if name is None or name.flag("hide") or _SILK.get(layer[0]) is not side:
            return LabelPlace.HIDDEN
        if (effects := name.get("effects")) and effects.flag("hide"):
            return LabelPlace.HIDDEN
        points = [q for pad in footprint.pads for q in corners(pad.local_shape().points, pad.local_shape().radius)]
        if bottom:
            points = [(x, -y) for x, y in points]
        x0, y0, x1, y1 = bbox_of([rotate(p, turn) for p in points] or [(0, 0)])
        x, y = rotate((name.get("at") or Node()).point(), turn)
        if x0 <= x <= x1 and y0 <= y <= y1:
            return LabelPlace.CENTER
        away = {
            LabelPlace.ABOVE: y - y1,
            LabelPlace.BELOW: y0 - y,
            LabelPlace.LEFT: x0 - x,
            LabelPlace.RIGHT: x - x1,
        }
        return max(away, key=lambda k: away[k])

    # -- copper -----------------------------------------------------------------------------

    def _tracks(self) -> list[Any]:
        made: list[Any] = []
        inner = 0
        for node in self.root.all("segment", "arc", "gr_line", "gr_arc"):
            layer = node.value("layer")
            if node.name.startswith("gr_") and not layer.endswith(".Cu"):
                continue
            if layer not in _COPPER:
                inner += 1
                continue
            stroke = stroke_of(node) if node.name != "segment" else None
            ends = (node.child_point("start") or (0, 0), node.child_point("end") or (0, 0))
            points = stroke.points if stroke else ends
            width = node.child_length("width") or (node.get("stroke") or Node()).child_length("width")
            net = self.net(node.get("net"))
            for a, b in zip(points, points[1:], strict=False):
                if a != b:
                    made.append(Trace(new_id("trc"), _COPPER[layer], a, b, max(width, 1_000), net))
        special = 0
        for node in self.root.all("via"):
            size, drill = node.child_length("size"), node.child_length("drill")
            if not drill:
                default = self._default_class().get("via_drill")
                drill = mm(default) if isinstance(default, (int, float)) and 0 < default < 100 else size // 2
            if {"blind", "micro", "buried"} & set(node.values) or copper_sides(layers_of(node)) != set(Layer):
                special += 1
                if not copper_sides(layers_of(node)):
                    continue
            if 0 < drill < size:
                at = node.child_point("at") or (0, 0)
                made.append(Via(new_id("via"), at, size, drill, self.net(node.get("net"))))
        if inner:
            self.target.note(f"{inner} traces on inner copper layers were left out.")
        if special:
            self.target.note(
                f"{special} vias do not go through the whole board in KiCad. CircuitForge has only vias that do, so those"
                " that reach the top or the bottom became normal vias, and the others were left out."
            )
        return made

    def _zones(self) -> list[Any]:
        made: list[Any] = []
        keepouts = inner = odd = teardrops = 0
        empty: list[str] = []
        nodes = [*self.root.all("zone"), *(z for f in self.root.all("footprint", "module") for z in f.all("zone"))]
        for node in nodes:
            if node.get("keepout"):
                keepouts += 1
                continue
            if (kind := node.get("attr")) and kind.get("teardrop"):
                teardrops += 1
                continue
            names = layers_of(node)
            sides = copper_sides(names)
            if not sides or len(names) > len(sides & set(Layer)) + ("F&B.Cu" in names):
                inner += 1
            fill, pads = node.get("fill") or Node(), node.get("connect_pads") or Node()
            net = self.net(node.get("net"))
            if net is None and (name := node.value("net_name")):
                net = self.nets.setdefault(readable(name).casefold(), Net(new_id("net"), readable(name))).id
            if "yes" not in fill.values and "solid" not in fill.values:
                empty.append(readable(node.value("net_name") or node.value("name")) or "(no net)")
            mode = fill.get("island_removal_mode")
            for polygon in node.all("polygon"):
                points = without_repeats(tuple(point_list(polygon.get("pts"))))
                if polygon_problem(points):
                    odd += 1
                    continue
                for side in sorted(sides):
                    made.append(
                        Zone(
                            new_id("zon"),
                            side,
                            points,
                            net,
                            clearance=max(0, pads.child_length("clearance", mm(0.5))),
                            min_width=max(1_000, node.child_length("min_thickness", mm(0.25))),
                            connection={
                                "yes": PadConnection.SOLID,
                                "thru_hole_only": PadConnection.THERMAL_HOLES,
                            }.get(pads.text(), PadConnection.THERMAL),
                            thermal_gap=max(0, fill.child_length("thermal_gap", mm(0.5))),
                            spoke_width=max(1_000, fill.child_length("thermal_bridge_width", mm(0.5))),
                            islands=Islands.KEEP if mode and mode.text() == "1" else Islands.REMOVE,
                            priority=int((node.get("priority") or Node()).number()),
                        )
                    )
        note = self.target.note
        if keepouts:
            note(f"{keepouts} keep-out areas were left out. CircuitForge does not have them, so mind them yourself.")
        if inner:
            note(f"{inner} copper areas lie on inner layers and were left out there.")
        if odd:
            note(f"{odd} copper areas were left out because of their shape.")
        if empty:
            note("These copper areas are not filled in KiCad, but CircuitForge fills every area.", sorted_names(empty))
        if teardrops:
            note(f"{teardrops} teardrops where traces meet pads were left out.", check=False)
        if made:
            note(
                "Copper areas are filled by CircuitForge from their outlines. The fill can differ a little from the"
                " one in KiCad.",
                check=False,
            )
        return made

    # -- drawings ---------------------------------------------------------------------------

    def _drawings(self, edges: list[Stroke]) -> list[Any]:
        silk: dict[Layer, list[SilkShape]] = {Layer.TOP: [], Layer.BOTTOM: []}
        copper = other = 0
        for node in self.root.all(*_BOARD_DRAWN):
            layer = node.value("layer")
            stroke = stroke_of(node)
            if stroke is None:
                continue
            if layer == _EDGE:
                edges.append(stroke)
            elif layer in _SILK:
                silk[_SILK[layer]].append(SilkShape(stroke.points, stroke.radius))
            elif layer.endswith(".Cu") and node.name not in ("gr_line", "gr_arc"):
                copper += 1
        for node in self.root.all("gr_text", "gr_text_box"):
            layer = node.value("layer")
            if layer in _SILK and node.name == "gr_text" and "${" not in node.text():
                at = node.get("at") or Node()
                x, y = at.point()
                lines = _text(node, at.number(2), readable_lines(node.text()))
                silk[_SILK[layer]] += [SilkShape(tuple((px + x, py + y) for px, py in line)) for line in lines]
            elif layer in _SILK or layer.endswith(".Cu"):
                other += 1
        images = sum(1 for _ in self.root.all("image"))
        if copper or self.footprints.simplified.copper:
            self.target.note(
                "Shapes drawn directly in copper, such as antennas, were left out. Compare the board with KiCad.",
                sorted_names(self.footprints.simplified.copper),
            )
        if other or images:
            self.target.note(f"{other + images} texts, text boxes or pictures on the PCB were left out.")
        made: list[Any] = []
        for side, shapes in silk.items():
            if not shapes:
                continue
            bottom = side is Layer.BOTTOM
            if bottom:  # a part on the bottom is mirrored when it is placed
                shapes = [SilkShape(tuple((-x, y) for x, y in s.points), s.radius) for s in shapes]
            x, y = shapes[0].points[0]
            definition = FootprintDef(
                f"Board drawing ({side.value})",
                CATEGORY,
                "Lines and texts on the silkscreen of the board",
                "DRAWING",
                (),
                tuple(shapes),
                (x - 1_000, y - 1_000, x + 1_000, y + 1_000),
            )
            made.append(Component(new_id("cmp"), "", "", definition, (0, 0), side=side, label=LabelPlace.HIDDEN))
        return made

    # -- rules and report -------------------------------------------------------------------

    def _default_class(self) -> dict[str, Any]:
        classes = setting(self.settings, "net_settings", "classes")
        found = [c for c in classes if isinstance(c, dict)] if isinstance(classes, list) else []
        return next((c for c in found if c.get("name") == "Default"), {})

    def _rules(self) -> None:
        """The limits of the project file, as far as CircuitForge has them."""
        board = self.target.board
        thickness = (self.root.get("general") or Node()).child_length("thickness", mm(1.6))
        if mm(0.1) <= thickness <= mm(10):
            board.apply({board.output.id: replace(board.output, thickness=thickness)})
        setup = self.root.get("setup") or Node()
        if setup.get("pad_to_mask_clearance"):
            mask = min(mm(1), max(0, setup.child_length("pad_to_mask_clearance")))
            paste = min(mm(1), max(0, -setup.child_length("pad_to_paste_clearance")))
            export = replace(board.output.export, mask_margin=mask, paste_margin=paste)
            board.apply({board.output.id: replace(board.output, export=export)})
        limits = setting(self.settings, "board", "design_settings", "rules")
        if not isinstance(limits, dict):
            return

        def length(source: dict[str, Any], key: str) -> int | None:
            value = source.get(key)
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not 0 < value < 100:
                return None  # KiCad uses 0 for "no limit"
            return mm(value)

        chosen: dict[str, int] = {}
        for name, key in (
            ("clearance", "min_clearance"),
            ("trace_width", "min_track_width"),
            ("via_diameter", "min_via_diameter"),
            ("via_drill", "min_through_hole_diameter"),
            ("via_ring", "min_via_annular_width"),
            ("hole_spacing", "min_hole_to_hole"),
            ("hole_clearance", "min_hole_clearance"),
            ("edge_clearance", "min_copper_edge_clearance"),
            ("silk_clearance", "min_silk_clearance"),
        ):
            chosen[name] = length(limits, key) or 0
        chosen["clearance"] = max(chosen["clearance"], length(self._default_class(), "clearance") or 0)
        chosen["pad_drill"], chosen["pad_ring"] = chosen["via_drill"], chosen["via_ring"]
        classes: list[NetClass] = []
        by_name: dict[str, str] = {}
        listed = setting(self.settings, "net_settings", "classes")
        for entry in listed if isinstance(listed, list) else ():
            title = entry.get("name") if isinstance(entry, dict) else None
            if not isinstance(title, str) or title == "Default" or title.casefold() in by_name:
                continue
            made = NetClass(new_id("cls"), title, NetLimits(clearance=length(entry, "clearance")))
            by_name[title.casefold()] = made.id
            classes.append(made)
        rules = replace(DesignRules(), limits=Limits(**chosen), classes=tuple(classes))
        changes: dict[str, Any] = {board.rules.id: rules}
        for net in board.nets:
            if chosen_class := by_name.get(self._class_of(net.name).casefold()):
                changes[net.id] = replace(net, net_class=chosen_class)
        board.apply(changes)
        self.target.note("Clearances and other limits were taken from the KiCad project.", check=False)

    def _class_of(self, net: str) -> str:
        fixed = setting(self.settings, "net_settings", "netclass_assignments")
        if isinstance(fixed, dict):
            for name, found in fixed.items():
                if readable(name).lstrip("/").casefold() == net.lstrip("/").casefold():
                    first = found[0] if isinstance(found, list) and found else found
                    return first if isinstance(first, str) else ""
        patterns = setting(self.settings, "net_settings", "netclass_patterns")
        for entry in patterns if isinstance(patterns, list) else ():
            if isinstance(entry, dict) and isinstance(pattern := entry.get("pattern"), str):
                wild = "".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in readable(pattern))
                if re.fullmatch(wild, net, re.IGNORECASE) or re.fullmatch(wild, "/" + net, re.IGNORECASE):
                    return str(entry.get("netclass", ""))
        return ""

    def _report(self) -> None:
        found, note = self.footprints.simplified, self.target.note
        if found.shapes:
            note(
                "These pads have a shape that CircuitForge does not have. They became rectangles of the same size, so"
                " check them before you order the board.",
                sorted_names(found.shapes),
            )
        if found.slots:
            note(
                "These pads have a long hole. CircuitForge has only round holes, so they became as wide as the short side"
                " of the long hole. The part will not fit, so do not have the board made without changing them.",
                sorted_names(found.slots),
            )
        if found.offsets:
            note(
                "The hole of these pads is not in the middle in KiCad. The hole stayed in its place and the copper"
                " became smaller.",
                sorted_names(found.offsets),
            )
        if found.paste:
            note(
                "These footprints have openings for solder paste of their own. They were left out, and CircuitForge"
                " puts paste on the whole pad.",
                sorted_names(found.paste),
            )


def readable_lines(text: str) -> str:
    return "\n".join(readable(line) for line in text.split("\n"))


__all__ = ["CATEGORY", "BoardReader", "FootprintReader", "part_property"]
