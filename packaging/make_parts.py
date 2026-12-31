"""Makes the parts collection of CircuitForge from the libraries of KiCad.

    python packaging/make_parts.py FOLDER [--measure]

FOLDER holds checkouts of three repositories, all at the tag VERSION:
kicad-symbols, kicad-footprints and kicad-packages3D of https://gitlab.com/kicad/libraries.
``--measure`` reads every 3D model again, which takes about ten minutes. Without it, the sizes in the
present collection are used, and kicad-packages3D is not needed.

The result is part of the repository, so this is only needed for a newer version of the libraries.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import re
import struct
import sys
import zipfile
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from itertools import product
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from circuitforge.core import kicad, kicad_library, part_models
from circuitforge.core.collection import CHUNK, FILE, squeeze
from circuitforge.core.meshes import _UNIT, MeshError, _multiply, _node_matrix, _step_reader, placed_extent
from circuitforge.core.model import natural_key
from circuitforge.core.project import _footprint_out, _symbol_out

VERSION = part_models.KICAD_VERSION
#: Drawings in the style of another standard for parts that are there already, and symbols for KiCad's simulator.
LEFT_OUT = {"4xxx_IEEE", "74xx_IEEE", "power", "Simulation_SPICE", "Graphic"}
#: Most footprints that are suggested for one part.
MOST = 60
#: What people use most comes first where dozens fit.
COMMON = re.compile(
    r"^(?:[RCL]|LED|D|Fuse)_0805_|^R_Axial_DIN0207_L6\.3mm_D2\.5mm_P10\.16mm|^C_Disc_D5\.0mm_W2\.5mm_P5\.00mm"
    r"|^CP_Radial_D5\.0mm_P2\.00mm|^PinHeader_1x\d+_P2\.54mm_Vertical$|^SOT-23$|^D_SOD-123$|^LED_D5\.0mm$|^SW_PUSH_6mm$"
    r"|^DIP-\d+_W7\.62mm$|^SOIC-\d+_3\.9x[\d.]+mm_P1\.27mm$|^Crystal_HC49-4H_Vertical$"
    r"|^Potentiometer_Bourns_3386P_Vertical$|^BatteryHolder_Keystone_3034_1x20mm$"
)
SECOND = re.compile(r"^(?:[RCL]|LED|D|Fuse)_(?:0603|1206|0402)_")
RARE = re.compile(
    r"HandSolder|ThermalVias|Mask|_Pad1|Clearance|Socket|LongPads|SMDSocket|NextTo|Horizontal|^DIP-\d+-\d+_"
)

#: Generic symbols that name no footprint in KiCad, with patterns of those that suit them.
EXTRA = {
    "SW_Push": ["SW_PUSH_6mm*", "SW_PUSH-12mm*", "SW_SPST_*", "SW_Push_1P1T*"],
    "SW_SPST": ["SW_SPST_*", "SW_Slide_*SPST*", "SW_DIP_SPSTx01*"],
    "SW_SPDT": ["SW_*SPDT*"],
    "Battery": ["BatteryHolder_*"],
    "Battery_Cell": ["BatteryHolder_*"],
    "Polyfuse": ["Fuse_*"],
    "Polyfuse_Small": ["Fuse_*"],
}


def patterns_for(name: str) -> list[str]:
    if match := re.fullmatch(r"SW_DIP_x(\d+)", name):
        return [f"SW_DIP_SPSTx{match[1]}_*"]
    return EXTRA.get(name, [])


def more_words(name: str) -> str:
    """Words that people search a generic connector by."""
    if match := re.match(r"Conn_(\d+)x(\d+)", name):
        count = int(match[1]) * int(match[2])
        return f"{count} pin {count}-pin {count} way pin header"
    return ""


# -- sizes of the 3D models -----------------------------------------------------------------


def measure(path: Path) -> list[Any] | None:
    """Length of the file, its checksum, and the box around the model in millimetres."""
    data = path.read_bytes()
    try:
        reader = _step_reader()
        glb = reader.to_glb_bytes(data, reader.FileType.STEP, tol_linear=0.1, tol_angular=0.8)
        if not glb:
            return None
        size = struct.unpack_from("<I", glb, 12)[0]
        tree = json.loads(glb[20 : 20 + size])
        stack = [(n, _UNIT) for n in tree["scenes"][tree.get("scene", 0)]["nodes"]]
        points = []
        while stack:
            index, outer = stack.pop()
            node = tree["nodes"][index]
            m = _multiply(outer, _node_matrix(node))
            stack += [(child, m) for child in node.get("children", ())]
            for part in tree["meshes"][node["mesh"]]["primitives"] if "mesh" in node else ():
                box = tree["accessors"][part["attributes"]["POSITION"]]
                for x, y, z in product(*zip(box["min"], box["max"], strict=True)):
                    points.append([1000 * (m[i] * x + m[4 + i] * y + m[8 + i] * z + m[12 + i]) for i in range(3)])
    except (MeshError, KeyError, IndexError, ValueError, struct.error) as exc:
        print("cannot read", path.name, exc)
        return None
    if not points or not all(math.isfinite(v) for p in points for v in p):
        return None
    box = [round(f(p[i] for p in points), 3) for f in (min, max) for i in range(3)]
    return [len(data), hashlib.sha256(data).hexdigest(), box]


def measure_all(folder: Path) -> dict[str, list[Any]]:
    files = sorted(folder.glob("*.3dshapes/*.step"))
    with ProcessPoolExecutor() as pool:
        found = dict(zip(files, pool.map(measure, files, chunksize=8), strict=True))
    return {f"{p.parent.name}/{p.name}": size for p, size in found.items() if size}


# -- footprints -----------------------------------------------------------------------------


def footprints_of(job: tuple[Path, dict[str, list[Any]]]) -> list[tuple[str, dict[str, Any], set[str]]]:
    folder, models = job
    found = []
    for path in sorted(folder.glob("*.kicad_mod"), key=lambda p: natural_key(p.stem)):
        root = kicad.parse(path.read_text(encoding="utf-8"))
        footprint, reader = kicad_library.read_footprint(root, readable_library(folder.stem))
        if not footprint.pads:
            continue
        footprint = replace(footprint, name=path.stem)
        if model := kicad_library.model_of(root):
            key = re.sub(r"^\$\{\w+\}/", "", model[0])
            if key in models:
                extent = placed_extent(models[key][2], model[1])
                ref = replace(model[1], path=part_models.KICAD + key, extent=extent)
                footprint = replace(footprint, model=ref)
        notes = {
            name for name, those in (("slot", reader.simplified.slots), ("shape", reader.simplified.shapes)) if those
        }
        found.append((folder.stem, _footprint_out(footprint), notes))
    return found


def readable_library(name: str) -> str:
    return name.replace("_", " ")


# -- symbols --------------------------------------------------------------------------------


def symbols_of(folder: Path) -> list[tuple[str, dict[str, Any], kicad_library.LibrarySymbol]]:
    known = {
        s.text(): s
        for path in folder.glob("*.kicad_sym")
        for s in kicad.parse(path.read_text(encoding="utf-8")).all("symbol")
    }
    found = []
    for name in sorted(known, key=natural_key):
        if kicad_library.is_power(name, known):
            continue
        made = kicad_library.read_symbol(name, known, readable_library(folder.name.partition(".")[0]))
        if made:
            if folder.stem in ("Device", "Connector_Generic", "Connector", "Switch", "Jumper"):
                made = replace(made, symbol=replace(made.symbol, value=""))  # not the name of a product
            found.append((folder.name.partition(".")[0], _symbol_out(made.symbol), made))
    return found


class Fitting:
    """Finds the footprints for a symbol."""

    def __init__(self, shelf: list[tuple[str, dict[str, Any], set[str]]]) -> None:
        self.shelf = shelf
        self.place = {(library, raw["name"]): i for i, (library, raw, _) in enumerate(shelf)}
        self.pads = [frozenset(p["number"] for p in raw["pads"] if p["kind"] != "hole") for _, raw, _ in shelf]
        self._matches: dict[str, list[int]] = {}

    def covered(self, pattern: str) -> list[int]:
        if pattern not in self._matches:
            self._matches[pattern] = [
                i for i, (lib, raw, _) in enumerate(self.shelf) if kicad_library.suits(pattern, lib, raw["name"])
            ]
        return self._matches[pattern]

    def belongs(self, pins: set[str], index: int) -> bool:
        """A pad for every pin, and none too many except for cooling or holding the part."""
        pads = self.pads[index]
        spare = {p for p in pads - pins if p.isdigit()}
        cooling = "EP" in self.shelf[index][1]["name"] and len(spare) == 1
        return pins <= pads and (not spare or cooling)

    def suggest(self, made: kicad_library.LibrarySymbol) -> list[int]:
        pins = {p.number for p in made.symbol.pins}
        library, _, name = made.footprint.rpartition(":")
        first = self.place.get((library, name))
        found = {i for p in (*made.filters, *patterns_for(made.symbol.name)) for i in self.covered(p)}

        def rank(i: int) -> tuple[Any, ...]:
            _, raw, notes = self.shelf[i]
            called = raw["name"]
            level = 0 if COMMON.search(called) else 1 if SECOND.search(called) else 2
            rare = bool(RARE.search(called))
            return (
                rare,
                "slot" in notes,  # its long holes would be round here
                level,
                len(self.pads[i] - pins),
                "model" not in raw,
                len(called) > 40,
                natural_key(called),
            )

        order = sorted((i for i in found if i != first and self.belongs(pins, i)), key=rank)
        if first is not None and pins <= self.pads[first]:
            order.insert(0, first)
        return order[:MOST]


# -- the file -------------------------------------------------------------------------------


def main() -> None:
    options = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument("folder", type=Path)
    options.add_argument("--measure", action="store_true")
    chosen = options.parse_args()
    if chosen.measure:
        models = measure_all(chosen.folder / "kicad-packages3D")
    else:
        with zipfile.ZipFile(FILE) as archive:
            models = json.loads(archive.read("index.json"))["models"]
    build(chosen.folder, models)


def build(folder: Path, models: dict[str, list[Any]]) -> None:
    places = sorted((folder / "kicad-footprints").glob("*.pretty"))
    drawings = [
        p for p in sorted((folder / "kicad-symbols").glob("*.kicad_symdir")) if p.name.partition(".")[0] not in LEFT_OUT
    ]
    with ProcessPoolExecutor() as pool:
        shelf = [f for part in pool.map(footprints_of, ((p, models) for p in places)) for f in part]
        symbols = [s for part in pool.map(symbols_of, drawings, chunksize=1) for s in part]
    twice = [n for n, c in Counter(raw["name"].casefold() for _, raw, _ in shelf).items() if c > 1]
    if twice:
        print("footprint names that are used twice:", twice[:20])
    fitting = Fitting(shelf)
    pads: dict[tuple[str, ...], int] = {}
    footprints, parts = [], []
    texts: dict[str, bytes] = {}

    def store(kind: str, rows: list[dict[str, Any]]) -> None:
        for n in range(0, len(rows), CHUNK):
            texts[f"{kind}/{n // CHUNK}.json"] = squeeze(rows[n : n + CHUNK])

    for index, (library, raw, notes) in enumerate(shelf):
        key = tuple(sorted(fitting.pads[index], key=natural_key))
        mark = pads.setdefault(key, len(pads))
        footprints.append([raw["name"], library, raw["description"], mark, "".join(sorted(n[0] for n in notes))])
    count: dict[str, int] = defaultdict(int)
    for library, raw, made in symbols:
        chosen = fitting.suggest(made)
        count["with a footprint" if chosen else "without one"] += 1
        count["with a 3D model"] += any("model" in shelf[i][1] for i in chosen)
        parts.append(
            [
                raw["name"],
                library,
                raw["description"],
                f"{made.keywords} {more_words(raw['name'])}".strip(),
                made.datasheet,
                len(raw["pins"]),
                chosen,
            ]
        )
    store("symbols", [raw for _, raw, _ in symbols])
    store("footprints", [raw for _, raw, _ in shelf])
    used = {raw["model"]["path"].removeprefix(part_models.KICAD) for _, raw, _ in shelf if "model" in raw}
    texts["index.json"] = squeeze(
        {
            "version": VERSION,
            "parts": parts,
            "footprints": footprints,
            "pads": [list(k) for k in pads],
            "models": {k: v for k, v in models.items() if k in used},
        }
    )
    FILE.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(FILE, "w", zipfile.ZIP_LZMA) as archive:
        for name, data in texts.items():
            # A fixed date, so that the same libraries give the same file.
            archive.writestr(zipfile.ZipInfo(name, (2026, 1, 1, 0, 0, 0)), data, zipfile.ZIP_LZMA)
    print(len(parts), "parts,", len(footprints), "footprints,", len(used), "models;", dict(count))
    print(FILE, round(FILE.stat().st_size / 1e6, 1), "MB")


if __name__ == "__main__":
    main()
