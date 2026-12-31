"""Builds a small KiCad project from nothing, for the tests of the import.

Nothing here comes from a real project or from KiCad itself. Lengths are in mm,
and Y points down as in KiCad's files.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT, CHILD = "00000000-0000-0000-0000-000000000001", "00000000-0000-0000-0000-000000000002"


def _id(n: int) -> str:
    return f"00000000-0000-0000-0000-{n:012d}"


def _pin(number: str, name: str, x: float, y: float, turn: int, kind: str = "passive") -> str:
    return (
        f'(pin {kind} line (at {x} {y} {turn}) (length 2.54) (name "{name}" (effects (font (size 1.27 1.27))))'
        f' (number "{number}" (effects (font (size 1.27 1.27)))))'
    )


RESISTOR = f"""(symbol "Test:R" (pin_numbers hide) (in_bom yes) (on_board yes)
  (property "Reference" "R" (at 2 0 90)) (property "Value" "R" (at 0 0 90))
  (symbol "R_0_1" (rectangle (start -1 -2.54) (end 1 2.54) (stroke (width 0.25) (type default)) (fill (type none))))
  (symbol "R_1_1" {_pin("1", "~", 0, 3.81, 270)} {_pin("2", "~", 0, -3.81, 90)}))"""
#: Two gates and a unit with the supply pins.
GATES = f"""(symbol "Test:GATES" (in_bom yes) (on_board yes)
  (property "Reference" "U" (at 0 5 0)) (property "Value" "GATES" (at 0 -5 0))
  (symbol "GATES_1_1" (polyline (pts (xy -2.54 2.54) (xy 2.54 0) (xy -2.54 -2.54) (xy -2.54 2.54))
      (stroke (width 0.25) (type default)) (fill (type none)))
    {_pin("1", "~{A}", -5.08, 0, 0, "input")} {_pin("2", "Y", 5.08, 0, 180, "output")})
  (symbol "GATES_2_1" (arc (start -2.54 2.54) (mid 0 0) (end -2.54 -2.54) (stroke (width 0.25)) (fill (type none)))
    {_pin("3", "~{A}", -5.08, 0, 0, "input")} {_pin("4", "Y", 5.08, 0, 180, "output")})
  (symbol "GATES_3_1" (circle (center 0 0) (radius 2.54) (stroke (width 0.25)) (fill (type none)))
    {_pin("5", "VCC", 0, 5.08, 270, "power_in")} {_pin("6", "GND", 0, -5.08, 90, "power_in")}))"""


def _power(name: str) -> str:
    return f"""(symbol "Test:{name}" (power) (in_bom yes) (on_board yes)
  (property "Reference" "#PWR" (at 0 0 0)) (property "Value" "{name}" (at 0 2 0))
  (symbol "{name}_1_1" {_pin("1", name, 0, 0, 90, "power_in")}))"""


def symbol(lib: str, ref: str, value: str, x: float, y: float, n: int, unit: int = 1, turn: int = 0, **more) -> str:
    copies = more.get("copies") or {f"/{ROOT}": ref}
    paths = "".join(f'(path "{p}" (reference "{r}") (unit {unit}))' for p, r in copies.items())
    footprint = more.get("footprint", "")
    return f"""(symbol (lib_id "Test:{lib}") (at {x} {y} {turn}) (unit {unit}) (uuid "{_id(n)}")
  (property "Reference" "{ref}" (at {x} {y} 0)) (property "Value" "{value}" (at {x} {y} 0))
  (property "Footprint" "{footprint}" (at {x} {y} 0)) (instances (project "demo" {paths})))"""


def wire(*points: tuple[float, float]) -> str:
    pairs = zip(points, points[1:], strict=False)
    return "".join(f"(wire (pts (xy {a[0]} {a[1]}) (xy {b[0]} {b[1]})))" for a, b in pairs)


def label(kind: str, name: str, x: float, y: float) -> str:
    return f'({kind} "{name}" (at {x} {y} 0) (effects (font (size 1.27 1.27))))'


def sheet(items: str, uuid: str = ROOT) -> str:
    symbols = RESISTOR + GATES + _power("VCC") + _power("GND")
    return f"""(kicad_sch (version 20231120) (generator "eeschema") (generator_version "8.0") (uuid "{uuid}")
  (paper "A4") (title_block (title "Two filters") (rev "B")) (lib_symbols {symbols}) {items})"""


def root_sheet() -> str:
    """VCC - R1 - MID - U1 gate 1, and the sheet "filter" twice, with MID as its input."""
    boxes = "".join(
        f"""(sheet (at {x} 80) (size 20 10) (uuid "{_id(100 + k)}") (property "Sheetname" "filter{k}" (at {x} 79 0))
          (property "Sheetfile" "filter.kicad_sch" (at {x} 91 0)) (pin "IN" input (at {x} 85 180)))"""
        for k, x in ((1, 60), (2, 100))
    )
    return sheet(
        symbol("R", "R1", "1k", 50, 50, 10, footprint="Test:R_SMD")
        + symbol("GATES", "U1", "GATES", 70, 53.81, 11, 1, footprint="Test:SO6")
        + symbol("GATES", "U1", "GATES", 110, 50, 13, 3)
        + symbol("VCC", "#PWR01", "VCC", 50, 40, 20)
        + symbol("VCC", "#PWR02", "VCC", 110, 40, 21)
        + symbol("GND", "#PWR03", "GND", 110, 60, 22)
        + wire((50, 40), (50, 46.19))
        + wire((50, 53.81), (64.92, 53.81))
        + wire((110, 40), (110, 44.92))
        + wire((110, 55.08), (110, 60))
        + label("label", "MID", 55, 53.81)
        + wire((60, 85), (55, 85))
        + wire((100, 85), (95, 85))
        + label("label", "MID", 55, 85)
        + label("label", "MID", 95, 85)
        + boxes
    )


def filter_sheet() -> str:
    """IN - R - GND. It is used twice, so its resistor is R2 and R3."""
    copies = {f"/{ROOT}/{_id(101)}": "R2", f"/{ROOT}/{_id(102)}": "R3"}
    return sheet(
        symbol("R", "R2", "10k", 50, 50, 30, copies=copies, footprint="Test:R_SMD")
        + symbol("GND", "#PWR04", "GND", 50, 60, 31, copies={p: "#PWR04" for p in copies})
        + wire((40, 46.19), (50, 46.19))
        + wire((50, 53.81), (50, 60))
        + label("hierarchical_label", "IN", 40, 46.19),
        CHILD,
    )


NETS = {"": 0, "VCC": 1, "GND": 2, "/MID": 3, "unconnected-(U1A-Y-Pad2)": 4}


def _net(name: str) -> str:
    return f'(net {NETS[name]} "{name}")'


def footprint(name: str, ref: str, x: float, y: float, turn: float, pads: str, path: str, back: bool = False) -> str:
    side = "B" if back else "F"
    return f"""(footprint "Test:{name}" (layer "{side}.Cu") (uuid "{_id(500 + int(ref[1:]))}") (at {x} {y} {turn})
      (property "Reference" "{ref}" (at 0 -2.5 {turn}) (layer "{side}.SilkS") (effects (font (size 1 1))))
      (property "Value" "{name}" (at 0 2.5 {turn}) (layer "{side}.Fab") (effects (font (size 1 1))))
      (path "{path}")
      (fp_line (start -2 -1.2) (end 2 -1.2) (stroke (width 0.12) (type solid)) (layer "{side}.SilkS"))
      (fp_rect (start -2.4 -1.4) (end 2.4 1.4) (stroke (width 0.05)) (fill none) (layer "{side}.CrtYd")) {pads})"""


def resistor(ref: str, x: float, y: float, turn: float, a: str, b: str, path: str, back: bool = False) -> str:
    side = "B" if back else "F"
    layers = f'(layers "{side}.Cu" "{side}.Paste" "{side}.Mask")'
    pads = (
        f'(pad "1" smd roundrect (at -1 0 {turn}) (size 1 1.4) {layers} (roundrect_rratio 0.25) {_net(a)})'
        f'(pad "2" smd rect (at 1 0 {turn}) (size 1 1.4) {layers} {_net(b)})'
    )
    return footprint("R_SMD", ref, x, y, turn, pads, path, back)


def board(items: str = "") -> str:
    """40 x 30 mm with rounded corners at (100, 100). R3 is on the bottom."""
    pins = [("1", "/MID"), ("2", "unconnected-(U1A-Y-Pad2)"), ("3", ""), ("4", ""), ("5", "VCC"), ("6", "GND")]
    dip = "".join(
        f'(pad "{n}" thru_hole {"rect" if n == "1" else "circle"} (at {(int(n) - 1) % 3 * 2.54}'
        f' {0 if int(n) < 4 else 7.62}) (size 1.6 1.6) (drill 0.8) (layers "*.Cu" "*.Mask") {_net(net) if net else ""})'
        for n, net in pins
    )
    nets = "".join(f'(net {n} "{name}")' for name, n in NETS.items())
    parts = (
        resistor("R1", 110, 105, 0, "VCC", "/MID", f"/{_id(10)}")
        + resistor("R2", 125, 105, 90, "/MID", "GND", f"/{_id(101)}/{_id(30)}")
        + resistor("R3", 125, 120, 0, "/MID", "GND", f"/{_id(102)}/{_id(30)}", back=True)
        + footprint("SO6", "U1", 108, 112, 0, dip, f"/{_id(11)}")
    )
    copper = f"""
      (segment (start 111 105) (end 115 105) (width 0.3) (layer "F.Cu") (net 3))
      (arc (start 115 105) (mid 118.535534 106.464466) (end 120 110) (width 0.3) (layer "F.Cu") (net 3))
      (via (at 120 110) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 3))
      (segment (start 120 110) (end 120 115) (width 0.3) (layer "B.Cu") (net 3))
      (zone (net 2) (net_name "GND") (layer "B.Cu") (uuid "{_id(700)}") (hatch edge 0.5) (connect_pads (clearance 0.3))
        (min_thickness 0.25) (fill yes (thermal_gap 0.4) (thermal_bridge_width 0.5))
        (polygon (pts (xy 101 101) (xy 139 101) (xy 139 129) (xy 101 129))))"""
    edge = """
      (gr_line (start 102 100) (end 138 100) (stroke (width 0.1)) (layer "Edge.Cuts"))
      (gr_arc (start 138 100) (mid 139.414214 100.585786) (end 140 102) (stroke (width 0.1)) (layer "Edge.Cuts"))
      (gr_line (start 140 102) (end 140 130) (stroke (width 0.1)) (layer "Edge.Cuts"))
      (gr_line (start 140 130) (end 100 130) (stroke (width 0.1)) (layer "Edge.Cuts"))
      (gr_line (start 100 130) (end 100 102) (stroke (width 0.1)) (layer "Edge.Cuts"))
      (gr_arc (start 100 102) (mid 100.585786 100.585786) (end 102 100) (stroke (width 0.1)) (layer "Edge.Cuts"))"""
    return f"""(kicad_pcb (version 20240108) (generator "pcbnew") (generator_version "8.0") (general (thickness 1.2))
      (paper "A4") (title_block (title "Two filters") (rev "B"))
      (layers (0 "F.Cu" signal) (31 "B.Cu" signal) (37 "F.SilkS" user) (36 "B.SilkS" user) (44 "Edge.Cuts" user))
      (setup (pad_to_mask_clearance 0.07) (pad_to_paste_clearance -0.02)) {nets} {parts} {copper} {edge} {items})"""


def settings() -> dict:
    return {
        "board": {
            "design_settings": {"rules": {"min_clearance": 0.15, "min_track_width": 0.2, "min_hole_to_hole": 0.25}}
        },
        "net_settings": {
            "classes": [
                {"name": "Default", "clearance": 0.2, "track_width": 0.25},
                {"name": "Power", "clearance": 0.35, "track_width": 0.5},
            ],
            "netclass_patterns": [{"netclass": "Power", "pattern": "VCC"}],
        },
    }


def project(folder: Path, name: str = "demo", pcb: str | None = "", root: str = "") -> Path:
    """Writes the whole project and returns the path of the project file. No board when ``pcb`` is None."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{name}.kicad_sch").write_text(root or root_sheet(), encoding="utf-8")
    (folder / "filter.kicad_sch").write_text(filter_sheet(), encoding="utf-8")
    if pcb is not None:
        (folder / f"{name}.kicad_pcb").write_text(pcb or board(), encoding="utf-8")
    path = folder / f"{name}.kicad_pro"
    path.write_text(json.dumps(settings()), encoding="utf-8")
    return path
