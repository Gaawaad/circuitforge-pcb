"""Project files.

A project is one UTF-8 JSON file (``.cforge``) that a text diff can follow:
objects are sorted by id, lengths are integer nanometres, and each footprint
used is embedded once, so a project never depends on the installed library.
"""

from __future__ import annotations

import json
import math
import os
import tempfile
from collections.abc import Callable, Collection, Sequence
from dataclasses import asdict, dataclass, field, fields
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .. import __version__
from .checks import Severity
from .library import builtin_library, own_footprints
from .model import (
    INFO_ID,
    Board,
    BoardInfo,
    BoardObject,
    Component,
    Cutout,
    FootprintDef,
    Gap,
    IntegrityError,
    Islands,
    LabelPlace,
    Layer,
    LayerStack,
    Net,
    Outline,
    PadConnection,
    PadDef,
    PadKind,
    PadShape,
    SilkShape,
    SilkText,
    Trace,
    Via,
    Zone,
    new_id,
)
from .output_settings import (
    BOTTOM_ANGLES,
    FILE_NAMES,
    MASK_COLORS,
    ORIGINS,
    PAD_FINISHES,
    UNITS,
    ExportSettings,
    ModelRef,
    OutputSettings,
)
from .rules import NET_LIMITS, OFF, AcceptedIssue, DesignRules, DiffPair, LengthGroup, Limits, NetClass, NetLimits
from .schematic import (
    ErcSettings,
    Junction,
    Label,
    NoConnect,
    PinDef,
    PinType,
    Schematic,
    Sheet,
    SheetList,
    SheetObject,
    Symbol,
    SymbolDef,
    SymbolShape,
    Wire,
)
from .simulation import Analysis, Probe, SimSettings
from .units import MAX_COORD

FORMAT = "circuitforge-project"
FORMAT_VERSION = 12
SUFFIX = ".cforge"


def _add_schematic(raw: dict[str, Any]) -> dict[str, Any]:
    """1 to 2: projects gain a schematic, and board parts may belong to a symbol."""
    components = [{**c, "symbol": None} for c in raw["board"]["components"]]
    empty: dict[str, Any] = {
        "symbols": {},
        "parts": [],
        "wires": [],
        "junctions": [],
        "labels": [],
        "no_connects": [],
        "erc": {"severities": {}, "exceptions": []},
    }
    return {**raw, "board": {**raw["board"], "components": components}, "schematic": empty}


def _add_rules(raw: dict[str, Any]) -> dict[str, Any]:
    """2 to 3: boards gain design rules, and nets a class and limits of their own."""
    nets: list[dict[str, Any]] = [{**n, "class": None, "limits": {}} for n in raw["board"]["nets"]]
    limits = {
        "clearance": 200_000,
        "trace_width": 200_000,
        "via_diameter": 600_000,
        "via_drill": 300_000,
        "via_ring": 150_000,
        "pad_drill": 300_000,
        "pad_ring": 200_000,
        "hole_spacing": 300_000,
        "hole_clearance": 250_000,
        "edge_clearance": 300_000,
        "silk_clearance": 100_000,
    }
    rules = {"preset": "generic", "limits": limits, "classes": [], "severities": {}, "accepted": []}
    return {**raw, "board": {**raw["board"], "nets": nets, "rules": rules}}


def _add_zones(raw: dict[str, Any]) -> dict[str, Any]:
    """3 to 4: boards gain copper zones, output settings and a place for each reference."""
    board = raw["board"]
    bare = {k for k, f in board["footprints"].items() if all(p["kind"] == "hole" for p in f["pads"])}
    components = [{**c, "label": "hidden" if c["footprint"] in bare else "above"} for c in board["components"]]
    export = {
        "units": "mm",
        "origin": "board",
        "origin_x": 0,
        "origin_y": 0,
        "names": "descriptive",
        "mask_margin": 50_000,
        "paste_margin": 0,
        "tent_vias": True,
        "clip_silk": True,
        "merge_drill": False,
        "place_through_hole": False,
        "bottom_angle": "through",
        "angle_offsets": {},
    }
    output = {
        "export": export,
        "thickness": 1_600_000,
        "mask_color": "green",
        "max_height_top": 0,
        "max_height_bottom": 0,
        "models": {},
    }
    return {**raw, "board": {**board, "components": components, "zones": [], "output": output}}


def _add_simulation(raw: dict[str, Any]) -> dict[str, Any]:
    """4 to 5: schematics gain simulation settings."""
    simulation = {
        "analysis": "tran",
        "duration": 0.01,
        "step": 0.0,
        "power_on": True,
        "source": "",
        "dc_start": 0.0,
        "dc_stop": 5.0,
        "dc_step": 0.05,
        "ac_start": 10.0,
        "ac_stop": 1e6,
        "ac_points": 20,
        "temperature": 27.0,
        "supplies": {},
        "probes": [],
        "models": "",
    }
    return {**raw, "schematic": {**raw["schematic"], "simulation": simulation}}


def _add_pad_shapes(raw: dict[str, Any]) -> dict[str, Any]:
    """5 to 6: pads can be turned and have a corner radius of their own."""
    footprints = {
        key: {**fp, "pads": [{**p, "rotation": 0.0, "corner": None} for p in fp["pads"]]}
        for key, fp in raw["board"]["footprints"].items()
    }
    return {**raw, "board": {**raw["board"], "footprints": footprints}}


def _add_length_groups(raw: dict[str, Any]) -> dict[str, Any]:
    """6 to 7: nets can be in a group whose traces are to be equally long."""
    board = raw["board"]
    nets = [{**n, "length_group": None} for n in board["nets"]]
    return {**raw, "board": {**board, "nets": nets, "rules": {**board["rules"], "length_groups": []}}}


def _add_inner_layers(raw: dict[str, Any]) -> dict[str, Any]:
    """7 to 8: boards can have inner copper layers."""
    return {**raw, "board": {**raw["board"], "inner_layers": []}}


def _add_cutouts(raw: dict[str, Any]) -> dict[str, Any]:
    """8 to 9: corners of the board outline can be round, and boards gain cut-outs."""
    points = raw["board"]["outline"]
    outline = None if points is None else {"corners": points, "radii": []}
    return {**raw, "board": {**raw["board"], "outline": outline, "cutouts": []}}


def _add_pairs(raw: dict[str, Any]) -> dict[str, Any]:
    """9 to 10: differential pairs, and the material between copper layers."""
    board = raw["board"]
    return {**raw, "board": {**board, "layer_gaps": [], "rules": {**board["rules"], "pairs": []}}}


def _add_texts(raw: dict[str, Any]) -> dict[str, Any]:
    """10 to 11: free text on the silkscreen."""
    return {**raw, "board": {**raw["board"], "texts": []}}


def _add_sheets(raw: dict[str, Any]) -> dict[str, Any]:
    """11 to 12: schematics can have several sheets."""
    schematic = raw["schematic"]
    drawn = {
        kind: [{**o, "sheet": "sheet1"} for o in schematic[kind]]
        for kind in ("parts", "wires", "junctions", "labels", "no_connects")
    }
    return {**raw, "schematic": {**schematic, **drawn, "sheets": [{"id": "sheet1", "name": "Sheet 1"}]}}


#: version -> function upgrading a raw file of that version to the next one.
MIGRATIONS: dict[int, Callable[[dict[str, Any]], dict[str, Any]]] = {
    1: _add_schematic,
    2: _add_rules,
    3: _add_zones,
    4: _add_simulation,
    5: _add_pad_shapes,
    6: _add_length_groups,
    7: _add_inner_layers,
    8: _add_cutouts,
    9: _add_pairs,
    10: _add_texts,
    11: _add_sheets,
}


class ProjectError(Exception):
    """A project cannot be read or written; the message is meant for the user."""


@dataclass
class Project:
    board: Board = field(default_factory=Board)
    schematic: Schematic = field(default_factory=Schematic)
    id: str = field(default_factory=lambda: new_id("prj"))
    created: str = field(default_factory=lambda: _now())
    #: Editor preferences that travel with the project (grid, units, widths). Not undoable.
    editor: dict[str, Any] = field(default_factory=dict)
    #: Footprints that the schematic names, that are not on the board yet and that the user drew. They travel along.
    footprints: dict[str, FootprintDef] = field(default_factory=dict)


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


# -- writing -------------------------------------------------------------------


def _footprint_out(fp: FootprintDef) -> dict[str, Any]:
    return {
        "name": fp.name,
        "category": fp.category,
        "description": fp.description,
        "prefix": fp.prefix,
        "courtyard": list(fp.courtyard),
        "pads": [
            {
                "number": p.number,
                "name": p.name,
                "x": p.x,
                "y": p.y,
                "width": p.width,
                "height": p.height,
                "shape": p.shape.value,
                "kind": p.kind.value,
                "drill": p.drill,
                "rotation": p.rotation,
                "corner": p.corner,
            }
            for p in fp.pads
        ],
        "silk": [{"points": [list(q) for q in s.points], "radius": s.radius} for s in fp.silk],
        # Only where there is one, so that files without such footprints stay as they were.
        **({} if fp.model is None else {"model": _model_out(fp.model)}),
    }


def _symbol_out(symbol: SymbolDef) -> dict[str, Any]:
    return {
        # Only where it was chosen, so that files without own symbols stay as they were.
        **({} if symbol.show_names is None else {"show_names": symbol.show_names}),
        "name": symbol.name,
        "category": symbol.category,
        "description": symbol.description,
        "prefix": symbol.prefix,
        "value": symbol.value,
        "footprints": list(symbol.footprints),
        "power": symbol.power,
        "show_pins": symbol.show_pins,
        "pins": [
            {
                "number": p.number,
                "name": p.name,
                "x": p.x,
                "y": p.y,
                "angle": p.angle,
                "length": p.length,
                "type": p.type.value,
            }
            for p in symbol.pins
        ],
        "shapes": [
            {"points": [list(q) for q in s.points], "radius": s.radius, "filled": s.filled} for s in symbol.shapes
        ],
    }


def _net_limits_out(limits: NetLimits) -> dict[str, int]:
    return {name: value for name in NET_LIMITS if (value := getattr(limits, name)) is not None}


def _rules_out(rules: DesignRules) -> dict[str, Any]:
    return {
        "preset": rules.preset,
        "limits": asdict(rules.limits),
        "classes": [{"id": c.id, "name": c.name, "limits": _net_limits_out(c.limits)} for c in rules.classes],
        "severities": dict(rules.severities),
        "accepted": [asdict(a) for a in rules.accepted],
        "length_groups": [asdict(g) for g in rules.length_groups],
        "pairs": [asdict(p) for p in rules.pairs],
    }


def _output_out(output: OutputSettings) -> dict[str, Any]:
    raw = {f.name: getattr(output, f.name) for f in fields(OutputSettings) if f.name != "id"}
    raw["export"] = {**asdict(output.export), "angle_offsets": dict(output.export.angle_offsets)}
    raw["models"] = {name: _model_out(m) for name, m in output.models}
    if output.pad_finish == "gold":
        del raw["pad_finish"]  # as in files that were made before there was a choice
    return raw


def _model_out(m: ModelRef) -> dict[str, Any]:
    return {
        "path": m.path,
        "offset": list(m.offset),
        "rotation": list(m.rotation),
        "scale": m.scale,
        "extent": None if m.extent is None else list(m.extent),
    }


def _edge_out(shape: Outline | Cutout) -> dict[str, Any]:
    return {"corners": [list(p) for p in shape.corners], "radii": list(shape.radii)}


def _zone_out(zone: Zone) -> dict[str, Any]:
    return {**asdict(zone), "points": [list(p) for p in zone.points]}


def _text_out(text: SilkText) -> dict[str, Any]:
    return {**asdict(text), "position": list(text.position), "side": text.side.value}


def _simulation_out(sim: SimSettings) -> dict[str, Any]:
    raw = {f.name: getattr(sim, f.name) for f in fields(SimSettings) if f.name != "id"}
    return {**raw, "supplies": dict(sim.supplies), "probes": [asdict(p) for p in sim.probes]}


def _schematic_out(sch: Schematic) -> dict[str, Any]:
    symbols: dict[str, SymbolDef] = {}
    parts = []
    for part in sorted(sch.symbols, key=lambda s: s.id):
        key, n = part.symbol.name, 2
        while key in symbols and symbols[key] != part.symbol:
            key, n = f"{part.symbol.name}#{n}", n + 1
        symbols[key] = part.symbol
        parts.append(
            {
                "id": part.id,
                "ref": part.ref,
                "value": part.value,
                "symbol": key,
                "position": list(part.position),
                "rotation": part.rotation,
                "mirrored": part.mirrored,
                "footprint": part.footprint,
                "pin_map": dict(part.pin_map),
                "properties": dict(part.properties),
                "sheet": part.sheet,
            }
        )

    def by_id(items):
        return sorted(items, key=lambda o: o.id)

    def mark(o: Junction | Label | NoConnect) -> dict[str, Any]:
        return {"id": o.id, "position": list(o.position), "sheet": o.sheet}

    return {
        "sheets": [{"id": s.id, "name": s.name} for s in sch.sheets],
        "symbols": {k: _symbol_out(v) for k, v in sorted(symbols.items())},
        "parts": parts,
        "wires": [{"id": w.id, "start": list(w.start), "end": list(w.end), "sheet": w.sheet} for w in by_id(sch.wires)],
        "junctions": [mark(j) for j in by_id(sch.junctions)],
        "labels": [{**mark(x), "text": x.text, "rotation": x.rotation} for x in by_id(sch.labels)],
        "no_connects": [mark(m) for m in by_id(sch.no_connects)],
        "erc": {
            "severities": dict(sch.erc.severities),
            "exceptions": [{"key": e.key, "text": e.text, "reason": e.reason} for e in sch.erc.exceptions],
        },
        "simulation": _simulation_out(sch.sim),
    }


def _to_bring(project: Project) -> dict[str, FootprintDef]:
    """Footprints that only the schematic names, and that another computer may not have."""
    names = {s.footprint for s in project.schematic.symbols if s.footprint}
    names -= builtin_library().keys() | project.board.footprints.keys()
    known = project.footprints | own_footprints()
    return {name: known[name] for name in sorted(names) if name in known}


def to_dict(project: Project) -> dict[str, Any]:
    board = project.board
    brought = _to_bring(project)
    footprints: dict[str, FootprintDef] = {}
    components, traces, vias, nets = [], [], [], []
    for _, obj in sorted(board.objects.items()):
        if isinstance(obj, Component):
            key, n = obj.footprint.name, 2
            while key in footprints and footprints[key] != obj.footprint:
                key, n = f"{obj.footprint.name}#{n}", n + 1
            footprints[key] = obj.footprint
            components.append(
                {
                    "id": obj.id,
                    "ref": obj.ref,
                    "value": obj.value,
                    "footprint": key,
                    "position": list(obj.position),
                    "rotation": obj.rotation,
                    "side": obj.side.value,
                    "pad_nets": dict(obj.pad_nets),
                    "symbol": obj.symbol,
                    "label": obj.label.value,
                    # Only where there is one, so that other files stay as they were.
                    **({} if obj.model is None else {"model": _model_out(obj.model)}),
                }
            )
        elif isinstance(obj, Trace):
            traces.append(
                {
                    "id": obj.id,
                    "layer": obj.layer.value,
                    "start": list(obj.start),
                    "end": list(obj.end),
                    "width": obj.width,
                    "net": obj.net,
                }
            )
        elif isinstance(obj, Via):
            vias.append(
                {
                    "id": obj.id,
                    "position": list(obj.position),
                    "diameter": obj.diameter,
                    "drill": obj.drill,
                    "net": obj.net,
                }
            )
        elif isinstance(obj, Net):
            nets.append(
                {
                    "id": obj.id,
                    "name": obj.name,
                    "class": obj.net_class,
                    "limits": _net_limits_out(obj.limits),
                    "length_group": obj.length_group,
                }
            )
    info, outline = board.info, board.outline
    return {
        "format": FORMAT,
        "format_version": FORMAT_VERSION,
        "app_version": __version__,
        "units": "nm",
        "project": {"id": project.id, "created": project.created, "modified": _now()},
        "board": {
            "info": {"title": info.title, "revision": info.revision, "author": info.author},
            "inner_layers": list(board.stack.inner),
            "layer_gaps": [asdict(g) for g in board.stack.gaps],
            "outline": _edge_out(outline) if outline else None,
            "cutouts": [{"id": c.id, **_edge_out(c)} for c in sorted(board.cutouts, key=lambda c: c.id)],
            "rules": _rules_out(board.rules),
            "output": _output_out(board.output),
            "nets": nets,
            "footprints": {k: _footprint_out(fp) for k, fp in sorted(footprints.items())},
            "components": components,
            "traces": traces,
            "vias": vias,
            "zones": [_zone_out(z) for z in sorted(board.zones, key=lambda z: z.id)],
            "texts": [_text_out(t) for t in sorted(board.texts, key=lambda t: t.id)],
        },
        "schematic": {
            **_schematic_out(project.schematic),
            **({"footprints": {k: _footprint_out(fp) for k, fp in brought.items()}} if brought else {}),
        },
        "editor": project.editor,
    }


def write_atomic(path: Path, content: str | bytes) -> None:
    """Replace a file completely or not at all."""
    handle, temp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(content.encode("utf-8") if isinstance(content, str) else content)
            stream.flush()
            os.fsync(stream.fileno())
        # mkstemp makes private files; keep the permissions a normal save would have.
        os.chmod(temp, path.stat().st_mode & 0o777 if path.exists() else 0o644)
        os.replace(temp, path)
    except BaseException:
        Path(temp).unlink(missing_ok=True)
        raise


def save(project: Project, path: Path) -> None:
    """Save, keeping the previous version of the file as ``<name>.cforge.bak``."""
    text = json.dumps(to_dict(project), indent=1, ensure_ascii=False) + "\n"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            write_atomic(path.with_name(path.name + ".bak"), path.read_text(encoding="utf-8", errors="replace"))
        write_atomic(path, text)
    except OSError as exc:
        raise ProjectError(f"Could not save {path}: {exc.strerror or exc}") from exc


# -- reading -------------------------------------------------------------------


def _int(value: Any, what: str, low: int = -MAX_COORD) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= MAX_COORD:
        raise ProjectError(f"The file is damaged: {what} is {value!r}")
    return value


def _point(value: Any, what: str) -> tuple[int, int]:
    if not isinstance(value, list) or len(value) != 2:
        raise ProjectError(f"The file is damaged: {what} is not a coordinate pair")
    return (_int(value[0], what), _int(value[1], what))


def _str(value: Any, what: str) -> str:
    if not isinstance(value, str):
        raise ProjectError(f"The file is damaged: {what} is not text")
    return value


def _rotation(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value < 360:
        raise ProjectError(f"The file is damaged: {what} is {value!r}")
    return float(value)


def _model_in(m: dict[str, Any]) -> ModelRef:
    what = "a 3D model"
    return ModelRef(
        _str(m["path"], what),
        _triple(m["offset"], what),
        _triple(m["rotation"], what),
        _number(m["scale"], what),
        _extent(m["extent"]),
    )


def _footprint_in(key: str, raw: dict[str, Any]) -> FootprintDef:
    what = f"footprint {key}"
    pads = tuple(
        PadDef(
            _str(p["number"], what),
            _int(p["x"], what),
            _int(p["y"], what),
            _int(p["width"], what, 1),
            _int(p["height"], what, 1),
            PadShape(p["shape"]),
            PadKind(p["kind"]),
            _int(p["drill"], what, 0),
            _str(p["name"], what),
            _rotation(p["rotation"], what),
            None if p["corner"] is None else _int(p["corner"], what, 0),
        )
        for p in raw["pads"]
    )
    silk = tuple(
        SilkShape(tuple(_point(q, what) for q in s["points"]), _int(s["radius"], what, 0)) for s in raw["silk"]
    )
    if any(not s.points for s in silk) or len(raw["courtyard"]) != 4:
        raise ProjectError(f"The file is damaged: {what} is incomplete")
    x0, y0, x1, y1 = (_int(v, what) for v in raw["courtyard"])
    return FootprintDef(
        _str(raw["name"], what),
        _str(raw["category"], what),
        _str(raw["description"], what),
        _str(raw["prefix"], what),
        pads,
        silk,
        (x0, y0, x1, y1),
        _model_in(raw["model"]) if raw.get("model") else None,
    )


def _bool(value: Any, what: str) -> bool:
    if not isinstance(value, bool):
        raise ProjectError(f"The file is damaged: {what} is {value!r}")
    return value


def _quarter(value: Any, what: str) -> int:
    if isinstance(value, bool) or value not in (0, 90, 180, 270):
        raise ProjectError(f"The file is damaged: {what} is turned by {value!r}")
    return int(value)


def _symbol_in(key: str, raw: dict[str, Any]) -> SymbolDef:
    what = f"symbol {key}"
    pins = tuple(
        PinDef(
            _str(p["number"], what),
            _str(p["name"], what),
            _int(p["x"], what),
            _int(p["y"], what),
            _quarter(p["angle"], what),
            _int(p["length"], what, 0),
            PinType(p["type"]),
        )
        for p in raw["pins"]
    )
    shapes = tuple(
        SymbolShape(tuple(_point(q, what) for q in s["points"]), _int(s["radius"], what, 0), _bool(s["filled"], what))
        for s in raw["shapes"]
    )
    if any(not s.points for s in shapes):
        raise ProjectError(f"The file is damaged: {what} is incomplete")
    text = {k: _str(raw[k], what) for k in ("name", "category", "description", "prefix", "value")}
    return SymbolDef(
        text["name"],
        text["category"],
        text["description"],
        text["prefix"],
        pins,
        shapes,
        text["value"],
        tuple(_str(f, what) for f in raw["footprints"]),
        _bool(raw["power"], what),
        _bool(raw["show_pins"], what),
        _bool(raw["show_names"], what) if "show_names" in raw else None,
    )


def _severities_in(raw: dict[str, Any]) -> tuple[tuple[str, str], ...]:
    # Rules this version does not know are kept, so that nothing is lost on saving.
    severities = tuple(sorted((k, _str(v, "a rule setting")) for k, v in raw.items()))
    if any(v not in {*Severity, OFF} for _, v in severities):
        raise ProjectError("The file is damaged: a rule has an unknown severity")
    return severities


def _net_limits_in(raw: dict[str, Any], what: str) -> NetLimits:
    if unknown := set(raw) - set(NET_LIMITS):
        raise ProjectError(f"The file is damaged: {what} has an unknown limit {sorted(unknown)[0]}")
    return NetLimits(**{k: _int(v, what, 0) for k, v in raw.items()})


def _rules_in(raw: dict[str, Any]) -> DesignRules:
    limits = {f.name: _int(raw["limits"][f.name], f"the limit {f.name}", 0) for f in fields(Limits)}
    classes = tuple(
        NetClass(_str(c["id"], "a net class"), _str(c["name"], "a net class"), _net_limits_in(c["limits"], "a class"))
        for c in raw["classes"]
    )
    if len({c.id for c in classes}) != len(classes):
        raise ProjectError("The file is damaged: two net classes have the same id")
    accepted = tuple(
        AcceptedIssue(
            _str(a["key"], "an accepted violation"),
            _str(a["text"], "an accepted violation"),
            _str(a["reason"], "an accepted violation"),
            None if a["measured"] is None else _int(a["measured"], "an accepted violation"),
        )
        for a in raw["accepted"]
    )
    what = "a length group"
    groups = tuple(
        LengthGroup(
            _str(g["id"], what),
            _str(g["name"], what),
            None if g["target"] is None else _int(g["target"], what, 1),
            _int(g["tolerance"], what, 0),
            _int(g["height"], what, 1),
            None if g["gap"] is None else _int(g["gap"], what, 1),
        )
        for g in raw["length_groups"]
    )
    if len({g.id for g in groups}) != len(groups):
        raise ProjectError("The file is damaged: two length groups have the same id")
    return DesignRules(
        Limits(**limits),
        _str(raw["preset"], "the rule preset"),
        classes,
        _severities_in(raw["severities"]),
        accepted,
        length_groups=groups,
        pairs=_pairs_in(raw["pairs"]),
    )


def _pairs_in(raw: Any) -> tuple[DiffPair, ...]:
    what = "a differential pair"
    pairs = tuple(
        DiffPair(
            _str(p["id"], what),
            _str(p["name"], what),
            _str(p["positive"], what),
            _str(p["negative"], what),
            _int(p["width"], what, 1),
            _int(p["gap"], what, 1),
            None if p["impedance"] is None else _real(p["impedance"], what, 1),
            _int(p["tolerance"], what, 0),
            _int(p["apart"], what, 0),
        )
        for p in raw
    )
    nets = [n for p in pairs for n in p.nets]
    if len({p.id for p in pairs}) != len(pairs) or len(set(nets)) != len(nets):
        raise ProjectError("The file is damaged: two differential pairs share an id or a net")
    return pairs


def _choice(value: Any, allowed: Collection[str], what: str) -> str:
    if value not in allowed:
        raise ProjectError(f"The file is damaged: {what} is {value!r}")
    return str(value)


def _number(value: Any, what: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not abs(value) < 1e6:
        raise ProjectError(f"The file is damaged: {what} is {value!r}")
    return float(value)


def _triple(value: Any, what: str) -> tuple[float, float, float]:
    x, y, z = value
    return (_number(x, what), _number(y, what), _number(z, what))


def _extent(value: Any) -> tuple[float, float, float, float, float, float] | None:
    if value is None:
        return None
    x0, y0, z0, x1, y1, z1 = (_number(v, "a 3D model") for v in value)
    return (x0, y0, z0, x1, y1, z1)


def _output_in(raw: dict[str, Any]) -> OutputSettings:
    e, what = raw["export"], "an export setting"
    export = ExportSettings(
        units=_choice(e["units"], UNITS, what),
        origin=_choice(e["origin"], ORIGINS, what),
        origin_x=_int(e["origin_x"], what),
        origin_y=_int(e["origin_y"], what),
        names=_choice(e["names"], FILE_NAMES, what),
        mask_margin=_int(e["mask_margin"], what, 0),
        paste_margin=_int(e["paste_margin"], what, 0),
        tent_vias=_bool(e["tent_vias"], what),
        clip_silk=_bool(e["clip_silk"], what),
        merge_drill=_bool(e["merge_drill"], what),
        place_through_hole=_bool(e["place_through_hole"], what),
        bottom_angle=_choice(e["bottom_angle"], BOTTOM_ANGLES, what),
        angle_offsets=tuple((k, _number(v, what)) for k, v in e["angle_offsets"].items()),
    )
    models = tuple((name, _model_in(m)) for name, m in raw["models"].items())
    return OutputSettings(
        export,
        _int(raw["thickness"], "the board thickness", 1),
        _choice(raw["mask_color"], MASK_COLORS, "the mask colour"),
        _int(raw["max_height_top"], "a height limit", 0),
        _int(raw["max_height_bottom"], "a height limit", 0),
        models,
        _choice(raw.get("pad_finish", "gold"), PAD_FINISHES, "the finish of the pads"),
    )


def _zone_in(raw: dict[str, Any]) -> Zone:
    what = "a copper zone"
    points = tuple(_point(p, what) for p in raw["points"])
    if len(points) < 3:
        raise ProjectError("The file is damaged: a copper zone has fewer than three corners")
    return Zone(
        _str(raw["id"], what),
        Layer(raw["layer"]),
        points,
        None if raw["net"] is None else _str(raw["net"], what),
        _int(raw["clearance"], what, 0),
        _int(raw["min_width"], what, 1),
        PadConnection(raw["connection"]),
        _int(raw["thermal_gap"], what, 0),
        _int(raw["spoke_width"], what, 1),
        Islands(raw["islands"]),
        _int(raw["priority"], what),
    )


def _text_in(raw: dict[str, Any]) -> SilkText:
    what = "a text on the silkscreen"
    return SilkText(
        _str(raw["id"], what),
        _str(raw["text"], what),
        _point(raw["position"], what),
        Layer(raw["side"]),
        _str(raw["font"], what),
        _int(raw["height"], what, 1),
        _int(raw["thickness"], what, 1),
        _rotation(raw["rotation"], what),
    )


def _real(value: Any, what: str, low: float = -1e12) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ProjectError(f"The file is damaged: {what} is {value!r}")
    if not low <= value <= 1e12:
        raise ProjectError(f"The file is damaged: {what} is {value!r}")
    return float(value)


def _simulation_in(raw: dict[str, Any]) -> SimSettings:
    what = "a simulation setting"
    probes = tuple(
        Probe(_choice(p["kind"], ("v", "i"), "a probe"), _str(p["symbol"], "a probe"), _str(p["pin"], "a probe"))
        for p in raw["probes"]
    )
    return SimSettings(
        analysis=Analysis(raw["analysis"]),
        duration=_real(raw["duration"], what, 0),
        step=_real(raw["step"], what, 0),
        power_on=_bool(raw["power_on"], what),
        source=_str(raw["source"], what),
        dc_start=_real(raw["dc_start"], what),
        dc_stop=_real(raw["dc_stop"], what),
        dc_step=_real(raw["dc_step"], what),
        ac_start=_real(raw["ac_start"], what, 0),
        ac_stop=_real(raw["ac_stop"], what, 0),
        ac_points=_int(raw["ac_points"], what, 1),
        temperature=_real(raw["temperature"], what, -273.15),
        supplies=tuple((name, None if v is None else _real(v, "a supply")) for name, v in raw["supplies"].items()),
        probes=probes,
        models=_str(raw["models"], what),
    )


def _schematic_in(raw: dict[str, Any]) -> Schematic:
    symbols = {key: _symbol_in(key, s) for key, s in raw["symbols"].items()}
    page = "a sheet"
    objects: list[SheetObject] = [
        SheetList(tuple(Sheet(_str(s["id"], page), _str(s["name"], page)) for s in raw["sheets"]))
    ]
    for s in raw["parts"]:
        what = f"symbol {s['ref']}"
        footprint = s["footprint"]
        objects.append(
            Symbol(
                _str(s["id"], what),
                _str(s["ref"], what),
                _str(s["value"], what),
                symbols[s["symbol"]],
                _point(s["position"], what),
                _quarter(s["rotation"], what),
                _bool(s["mirrored"], what),
                None if footprint is None else _str(footprint, what),
                tuple((k, _str(v, what)) for k, v in s["pin_map"].items()),
                tuple((k, _str(v, what)) for k, v in s["properties"].items()),
                _str(s["sheet"], what),
            )
        )
    for w in raw["wires"]:
        ends = _point(w["start"], "a wire"), _point(w["end"], "a wire")
        objects.append(Wire(_str(w["id"], "a wire id"), *ends, _str(w["sheet"], page)))
    for j in raw["junctions"]:
        at = _point(j["position"], "a junction")
        objects.append(Junction(_str(j["id"], "a junction id"), at, _str(j["sheet"], page)))
    for x in raw["labels"]:
        objects.append(
            Label(
                _str(x["id"], "a label id"),
                _point(x["position"], "a label"),
                _str(x["text"], "a label"),
                _quarter(x["rotation"], "a label"),
                _str(x["sheet"], page),
            )
        )
    for m in raw["no_connects"]:
        at = _point(m["position"], "a no-connect mark")
        objects.append(NoConnect(_str(m["id"], "a mark id"), at, _str(m["sheet"], page)))
    erc = raw["erc"]
    severities = _severities_in(erc["severities"])
    exceptions = tuple(
        AcceptedIssue(
            _str(e["key"], "a rule exception"),
            _str(e["text"], "a rule exception"),
            _str(e["reason"], "a rule exception"),
        )
        for e in erc["exceptions"]
    )
    objects.append(ErcSettings(severities, exceptions))
    objects.append(_simulation_in(raw["simulation"]))
    _no_duplicates(objects)
    sch = Schematic()
    sch.apply({o.id: o for o in objects})
    sch.revision = 0
    return sch


def _no_duplicates(objects: Sequence[BoardObject | SheetObject]) -> None:
    ids = [o.id for o in objects]
    if len(set(ids)) != len(ids):
        raise ProjectError("The file is damaged: two objects have the same id")


def from_dict(raw: Any) -> Project:
    """Build a project from parsed JSON, upgrading older formats."""
    if not isinstance(raw, dict) or raw.get("format") != FORMAT:
        raise ProjectError("This is not a CircuitForge project file")
    version = raw.get("format_version")
    if not isinstance(version, int) or version < 1:
        raise ProjectError("The project file has no valid format version")
    if version > FORMAT_VERSION:
        raise ProjectError(
            f"This project was saved by a newer version of CircuitForge (file format {version}; "
            f"this version reads up to {FORMAT_VERSION}). Update the application to open it."
        )
    try:
        while version < FORMAT_VERSION:
            raw = MIGRATIONS[version](raw)
            version += 1
        return _read(raw)
    except ProjectError:
        raise
    except IntegrityError as exc:
        raise ProjectError(f"The file is damaged: {exc}") from exc
    except KeyError as exc:
        raise ProjectError(f"The file is damaged: {exc} is missing") from exc
    except (TypeError, ValueError, AttributeError) as exc:
        raise ProjectError(f"The file is damaged: {exc}") from exc


def _edge_in(raw: dict[str, Any], what: str) -> tuple[tuple[tuple[int, int], ...], tuple[int, ...]]:
    corners = tuple(_point(p, what) for p in raw["corners"])
    radii = tuple(_int(r, what, 0) for r in raw["radii"])
    if len(corners) < 3:
        raise ProjectError(f"The file is damaged: {what} has fewer than three corners")
    if radii and len(radii) != len(corners):
        raise ProjectError(f"The file is damaged: {what} has corners without a radius")
    return corners, radii


def _read(raw: dict[str, Any]) -> Project:
    data = raw["board"]
    footprints = {key: _footprint_in(key, fp) for key, fp in data["footprints"].items()}
    objects: list[BoardObject] = []
    info = data["info"]
    objects.append(BoardInfo(*(_str(info[k], k) for k in ("title", "revision", "author"))))
    if not isinstance(data["inner_layers"], list):
        raise ProjectError("The list of inner copper layers is damaged")
    what = "the distance between copper layers"
    gaps = tuple(Gap(_int(g["height"], what, 1), _real(g["er"], what, 1)) for g in data["layer_gaps"])
    inner = tuple(_str(name, "the name of a layer") for name in data["inner_layers"])
    objects.append(LayerStack(inner, gaps=gaps))
    objects.append(_rules_in(data["rules"]))
    objects.append(_output_in(data["output"]))
    objects += [_zone_in(z) for z in data["zones"]]
    objects += [_text_in(t) for t in data["texts"]]
    if data["outline"] is not None:
        objects.append(Outline(*_edge_in(data["outline"], "the board outline")))
    objects += [Cutout(_str(c["id"], "a cut-out"), *_edge_in(c, "a cut-out")) for c in data["cutouts"]]
    for n in data["nets"]:
        net_class = None if n["class"] is None else _str(n["class"], "a net class")
        limits = _net_limits_in(n["limits"], "a net")
        group = None if n["length_group"] is None else _str(n["length_group"], "a length group")
        objects.append(Net(_str(n["id"], "a net id"), _str(n["name"], "a net name"), net_class, limits, group))
    for c in data["components"]:
        what = f"component {c['ref']}"
        fp = footprints[c["footprint"]]
        nets = {str(k): _str(v, what) for k, v in c["pad_nets"].items()}
        if unknown := set(nets) - set(fp.pad_numbers):
            raise ProjectError(f"The file is damaged: {what} has no pad {sorted(unknown)[0]}")
        objects.append(
            Component(
                _str(c["id"], what),
                _str(c["ref"], what),
                _str(c["value"], what),
                fp,
                _point(c["position"], what),
                _rotation(c["rotation"], what),
                Layer(c["side"]),
                tuple(nets.items()),
                None if c["symbol"] is None else _str(c["symbol"], what),
                LabelPlace(c["label"]),
                _model_in(c["model"]) if c.get("model") else None,
            )
        )
    for t in data["traces"]:
        objects.append(
            Trace(
                _str(t["id"], "a trace id"),
                Layer(t["layer"]),
                _point(t["start"], "a trace"),
                _point(t["end"], "a trace"),
                _int(t["width"], "a trace width", 1),
                t["net"],
            )
        )
    for v in data["vias"]:
        via = Via(
            _str(v["id"], "a via id"),
            _point(v["position"], "a via"),
            _int(v["diameter"], "a via diameter", 1),
            _int(v["drill"], "a via drill", 1),
            v["net"],
        )
        if via.drill >= via.diameter:
            raise ProjectError("The file is damaged: a via drill is not smaller than the via")
        objects.append(via)
    _no_duplicates(objects)
    board = Board()
    board.apply({o.id: o for o in objects})
    assert INFO_ID in board.objects
    board.revision = 0
    meta = raw["project"]
    editor = raw.get("editor")
    return Project(
        board,
        _schematic_in(raw["schematic"]),
        _str(meta["id"], "the project id"),
        _str(meta["created"], "the creation date"),
        editor if isinstance(editor, dict) else {},
        {key: _footprint_in(key, fp) for key, fp in raw["schematic"].get("footprints", {}).items()},
    )


def loads(text: str) -> Project:
    try:
        raw = json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise ProjectError(f"The file is not valid JSON ({exc})") from exc
    return from_dict(raw)


def load(path: Path) -> Project:
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError as exc:
        raise ProjectError(f"{path.name} is not a text file") from exc
    except OSError as exc:
        raise ProjectError(f"Could not open {path}: {exc.strerror or exc}") from exc
    try:
        return loads(text)
    except ProjectError as exc:
        backup = path.with_name(path.name + ".bak")
        hint = f"\n\nThe previous save is still available as {backup.name}." if backup.exists() else ""
        raise ProjectError(f"{path.name}: {exc}{hint}") from exc
