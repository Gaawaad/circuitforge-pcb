"""Manufacturing files, checked against the board by two independent programs: gerbonara and gerbv."""

from __future__ import annotations

import csv
import io
import random
import re
import shutil
import subprocess
from dataclasses import replace
from datetime import UTC, datetime

import pytest
from PySide6.QtGui import QImage
from test_drc import BOTTOM, IN1, IN2, TOP
from test_zones import Pour

from circuitforge.core import ops
from circuitforge.core.example import build_example
from circuitforge.core.fabrication import Fab, board_layers, holes, layer_art, origin
from circuitforge.core.geometry import Shape, bbox_of
from circuitforge.core.gerber import FileInfo, excellon, field_text, gerber
from circuitforge.core.model import STACK_ID, Board, LayerStack, PadKind
from circuitforge.core.output_settings import OUTPUT_ID, ExportSettings
from circuitforge.core.parts import bom_csv, parts_list, placement_csv
from circuitforge.core.units import mm

WHEN = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
DPI = 1000
NAMES = ("GND", "")  # of the inner layers
LAYERS = [f for f in board_layers(Board({STACK_ID: LayerStack(NAMES)})) if f is not Fab.PROFILE]


def settings(board: Board, **values) -> None:
    board.apply({OUTPUT_ID: replace(board.output, export=replace(board.output.export, **values))})


def info(board: Board) -> FileInfo:
    return FileInfo("Test", "A", WHEN, board.output.export.units, origin(board))


@pytest.fixture(scope="module")
def busy() -> Board:
    """Four layers with parts at odd angles on both sides, zones inside zones, vias and traces."""
    b = Pour()
    b.board.apply({STACK_ID: LayerStack(NAMES)})
    rng = random.Random(11)
    gnd, vcc, sig = b.net("GND"), b.net("VCC"), b.net("SIG%*,1")
    names = ["R_0805", "SOIC-8", "PinHeader_1x04_P2.54", "MountingHole_M3", "SOT-23", "DIP-8_W7.62", "D_SMA"]
    spots = [(8, 8), (20, 8), (32, 8), (8, 22), (20, 22), (32, 22), (8, 34), (20, 34), (32, 34)]
    for i, (x, y) in enumerate(spots):
        key = b.part(
            names[i % len(names)], x, y, rotation=rng.choice((0, 30, 90, 137.5)), side=rng.choice((TOP, BOTTOM))
        )
        for number in b.board.objects[key].footprint.pad_numbers:
            b.connect(key, number, rng.choice((gnd, vcc, sig)))
    b.trace(3, 15, 37, 15, sig, layer=BOTTOM)
    b.trace(3, 15, 10, 17, sig, layer=TOP)
    b.trace(3, 15, 21, 24, sig, layer=IN2)
    b.via(3, 15, sig)
    b.via(37, 28, gnd)
    for layer in (TOP, IN1, BOTTOM):
        b.zone(1, 1, 39, 39, net=gnd, layer=layer)
        b.zone(14, 14, 28, 30, net=vcc, layer=layer, priority=1)
        b.zone(17, 26, 26, 29, net=gnd, layer=layer, priority=2)
    return b.board


def sides(points):
    return zip(points, points[1:] + points[:1], strict=True)


def inside(art, p) -> tuple[bool, float]:
    """Whether a point is drawn, and how far it is from the nearest edge (1 mm when far away)."""
    dot, reach = Shape((p,), 0), mm(0.2)
    drawn, near = False, float(mm(1))
    for piece, _ in art.areas:
        drawn |= piece.contains(p)
        for ring in piece.rings():
            for a, c in sides(ring):
                if min(a[0], c[0]) - reach < p[0] < max(a[0], c[0]) + reach:
                    near = min(near, Shape((a, c), 0).distance(dot))
    shapes = [(i.shape, True) for i in art.items] + [(s, False) for s in art.cleared]
    for shape, value in shapes:
        x0, y0, x1, y1 = shape.bbox
        if x0 - reach < p[0] < x1 + reach and y0 - reach < p[1] < y1 + reach:
            if shape.contains(p):
                drawn = value
            near = min(near, _edge_distance(shape, dot))
    return drawn, near


def _edge_distance(shape: Shape, dot: Shape) -> float:
    core = Shape(shape.points, 0)
    if shape.contains(dot.points[0]) and len(shape.points) > 2 and core.contains(dot.points[0]):
        return min(Shape((a, b), 0).distance(dot) for a, b in sides(shape.points)) + shape.radius
    return abs(core.distance(dot) - shape.radius)


@pytest.mark.skipif(not shutil.which("gerbv"), reason="gerbv is not installed")
@pytest.mark.parametrize("units", ["mm", "in"])
@pytest.mark.parametrize("fab", LAYERS, ids=lambda f: f.name.lower())
def test_gerbv_draws_what_is_on_the_board(busy, fab, units, tmp_path):
    board = Board(dict(busy.objects))
    settings(board, units=units, tent_vias=False)
    art = layer_art(board, fab)
    file, image = tmp_path / "layer.gbr", tmp_path / "layer.png"
    file.write_text(gerber(art, info(board)), encoding="utf-8")
    size = 41 / 25.4
    subprocess.run(
        ["gerbv", "-x", "png", f"-D{DPI}", "-O0x0", f"-W{size:.4f}x{size:.4f}", "-B0", "-b#000000", "-f#ffffffff"]  # noqa: RUF005
        + ["-o", str(image), str(file)],
        check=True,
        capture_output=True,
    )
    picture = QImage(str(image))
    assert picture.width() > 1500
    rng = random.Random(5)
    pixel = 25.4e6 / DPI
    seen = [0, 0]
    points = [(rng.randint(mm(0.2), mm(40)), rng.randint(mm(0.2), mm(40))) for _ in range(1500)]
    for item in art.items:  # small things are rarely hit by chance
        x, y = item.shape.points[0]
        points.append((x, y))
        points += [(x + rng.randint(-mm(1), mm(1)), y + rng.randint(-mm(1), mm(1))) for _ in range(6)]
    for p in points:
        if not all(mm(0.1) < v < mm(40) for v in p):
            continue
        drawn, near = inside(art, p)
        if near < 2.5 * pixel:
            continue
        color = picture.pixelColor(int(p[0] / pixel), picture.height() - 1 - int(p[1] / pixel))
        assert (color.red() > 127) == drawn, (p, drawn, near)
        seen[drawn] += 1
    assert min(seen) > (20 if fab.side else 0)


@pytest.mark.parametrize("units", ["mm", "in"])
def test_gerbonara_reads_every_layer(busy, units, tmp_path):
    gerbonara = pytest.importorskip("gerbonara")
    board = Board(dict(busy.objects))
    settings(board, units=units)
    for fab in board_layers(board):
        art = layer_art(board, fab)
        path = tmp_path / f"board-{fab.file_name}.gbr"
        path.write_text(gerber(art, info(board)), encoding="utf-8")
        read = gerbonara.GerberFile.open(path)
        assert not read.import_settings or read.import_settings.unit is not None
        flashes = [o for o in read.objects if type(o).__name__ == "Flash"]
        assert len(flashes) == sum(i.flash or len(set(i.shape.points)) == 1 for i in art.items) + len(art.cleared)
    outline = gerbonara.GerberFile.open(tmp_path / "board-Edge_Cuts.gbr")
    (x0, y0), (x1, y1) = outline.bounding_box(gerbonara.utils.MM)
    assert (x0, y0, x1, y1) == pytest.approx((-0.05, -0.05, 40.05, 40.05), abs=1e-3)


@pytest.mark.parametrize("units", ["mm", "in"])
def test_drill_files_hold_every_hole(busy, units, tmp_path):
    gerbonara = pytest.importorskip("gerbonara")
    board = Board(dict(busy.objects))
    settings(board, units=units)
    every = holes(board)
    for kind, chosen in (("PTH", [h for h in every if h.plated]), ("NPTH", [h for h in every if not h.plated])):
        assert chosen
        path = tmp_path / f"board-{kind}.drl"
        path.write_text(excellon(chosen, info(board), kind), encoding="utf-8")
        read = gerbonara.ExcellonFile.open(path)
        unit = gerbonara.utils.MM
        got = sorted(
            (
                round(unit(o.x, o.unit), 2),
                round(unit(o.y, o.unit), 2),
                round(unit(o.aperture.diameter, o.aperture.unit), 3),
            )
            for o in read.objects
        )
        want = sorted((round(h.position[0] / 1e6, 2), round(h.position[1] / 1e6, 2), h.diameter / 1e6) for h in chosen)
        assert len(got) == len(want)
        for g, w in zip(got, want, strict=True):
            assert g == pytest.approx(w, abs=0.011)
        assert all(o.plated == (kind == "PTH") for o in read.objects)


def test_gerber_syntax(busy):
    text = gerber(layer_art(busy, Fab.TOP_COPPER), info(busy))
    assert text.endswith("M02*\n") and text.isascii()
    assert "%FSLAX46Y46*%" in text and "%TF.FileFunction,Copper,L1,Top*%" in text
    assert "SIG\\u0025\\u002A\\u002C1" in text
    for line in text.splitlines():
        assert line.endswith(("*", "*%")) or line.startswith(("%AM", "4,", "20,", "1,")), line
    defined = set(re.findall(r"%ADD(\d+)", text))
    assert set(re.findall(r"^D(\d+)\*$", text, re.M)) == defined and min(map(int, defined)) >= 10
    assert field_text("Ω") == "\\u03A9"


def test_the_origin_moves_every_file():
    board = build_example().board
    first = next(iter(board.traces))
    x0, y0, _, _ = bbox_of(board.outline.points)
    for kind, expected in (("absolute", (0, 0)), ("board", (x0, y0)), ("custom", (mm(3), -mm(2)))):
        settings(board, origin=kind, origin_x=mm(3), origin_y=-mm(2))
        assert origin(board) == expected
        x, y = first.start[0] - expected[0], first.start[1] - expected[1]
        assert f"X{x}Y{y}D02*" in gerber(layer_art(board, Fab.TOP_COPPER), info(board)) or first.layer is BOTTOM


def test_mask_and_paste_follow_the_settings():
    b = Pour()
    b.part("R_0805", 20, 20)
    b.via(5, 5)
    pad = next(iter(b.board.all_pads())).shape
    width = pad.bbox[2] - pad.bbox[0]
    for margin in (0, mm(0.1)):
        settings(b.board, mask_margin=margin, paste_margin=margin, tent_vias=margin == 0)
        mask = layer_art(b.board, Fab.TOP_MASK).items
        assert len(mask) == (2 if margin == 0 else 3)
        assert mask[0].shape.bbox[2] - mask[0].shape.bbox[0] == pytest.approx(width + 2 * margin, abs=2)
        paste = layer_art(b.board, Fab.TOP_PASTE).items
        assert paste[0].shape.bbox[2] - paste[0].shape.bbox[0] == pytest.approx(width - 2 * margin, abs=2)
        assert layer_art(b.board, Fab.BOTTOM_PASTE).empty
    settings(b.board, paste_margin=mm(5))
    assert layer_art(b.board, Fab.TOP_PASTE).empty


def test_an_outline_is_needed():
    with pytest.raises(ops.OperationError):
        layer_art(Board(), Fab.PROFILE)


# -- parts ----------------------------------------------------------------------


def rows(text: str) -> list[dict[str, str]]:
    assert text.startswith("\ufeff")
    return list(csv.DictReader(io.StringIO(text[1:])))


def test_the_parts_list_groups_equal_parts():
    example = build_example()
    lines = parts_list(example.board, example.schematic)
    assert not any("MountingHole" in line.footprint for line in lines)
    assert sum(len(line.refs) for line in lines) == sum(
        any(p.kind is not PadKind.HOLE for p in c.footprint.pads) for c in example.board.components
    )
    b = Pour()
    for x, value in ((5, "10k"), (10, "10k"), (15, "22k"), (20, "")):
        key = b.part("R_0805", x, 10)
        b.do({key: replace(b.board.objects[key], value=value)})
    table = rows(bom_csv(b.board))
    assert [(r["Quantity"], r["References"], r["Value"]) for r in table] == [
        ("2", "R1, R2", "10k"),
        ("1", "R3", "22k"),
        ("1", "R4", ""),
    ]
    assert [r["Still unknown"] for r in table] == ["part number", "part number", "value, part number"]


def test_schematic_properties_reach_the_parts_list():
    example = build_example()
    part = next(s for s in example.schematic.parts if s.ref == "R1")
    example.schematic.apply({part.id: replace(part, properties=(("MPN", "=RC0805"), ("Note", "1 %")))})
    row = next(r for r in rows(bom_csv(example.board, example.schematic)) if r["References"] == "R1")
    assert row["MPN"] == "'=RC0805" and row["Note"] == "1 %" and row["Still unknown"] == ""


def test_placement_file_conventions():
    b = Pour()
    top = b.part("SOIC-8", 10, 10, rotation=90)
    b.part("SOIC-8", 20, 10, rotation=30, side=BOTTOM)
    b.part("DIP-8_W7.62", 30, 30)
    settings(b.board, angle_offsets=(("SOIC-8", 270.0),))
    table = rows(placement_csv(b.board))
    assert [(r["Designator"], r["Rotation"], r["Layer"]) for r in table] == [
        ("U1", "0", "Top"),
        ("U2", "120", "Bottom"),
    ]
    assert table[0]["Mid X (mm)"] == "10.0000"
    settings(b.board, bottom_angle="from_bottom", place_through_hole=True, units="in")
    table = rows(placement_csv(b.board))
    assert table[1]["Rotation"] == "240" and len(table) == 3 and table[0]["Mid X (in)"] == "0.39370"
    assert b.board.objects[top].rotation == 90


def test_saved_settings_survive(tmp_path):
    from circuitforge.core import project

    p = build_example()
    settings(p.board, units="in", names="protel", angle_offsets=(("SOT-23", 180.0),), merge_drill=True)
    project.save(p, tmp_path / "x.cforge")
    export = project.load(tmp_path / "x.cforge").board.output.export
    assert export == p.board.output.export != ExportSettings()
