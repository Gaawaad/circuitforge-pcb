"""The parts collection, the 3D models that belong to it, and the import of downloaded parts."""

from __future__ import annotations

import hashlib
import urllib.error
import zipfile
from dataclasses import replace

import pytest

from circuitforge.core import kicad, kicad_library, part_files, part_models, project, sheet_ops
from circuitforge.core.collection import Collection, CollectionError, collection
from circuitforge.core.erc import pin_map_problems
from circuitforge.core.library import set_project_footprints
from circuitforge.core.mechanics import extent
from circuitforge.core.model import Board, Component, PadKind
from circuitforge.core.part_model import FootprintModel, SymbolModel
from circuitforge.core.project import Project
from circuitforge.core.schematic import GRID, PinType, Schematic
from circuitforge.core.shapes import BOX, ShapeStore
from circuitforge.core.user_library import LibraryError, UserLibrary


def pin(number, name, x, y, turn, kind="passive", more=""):
    return f'(pin {kind} line (at {x} {y} {turn}) (length 2.54) {more} (name "{name}") (number "{number}"))'


#: A made-up chip with two units, supply pins on top of each other, and a second drawing of the first unit.
CHIP = f"""(symbol "XY-100" (pin_names (offset 1)) (property "Reference" "U") (property "Value" "XY-100")
  (property "Footprint" "Maker:XY_SO4") (property "Datasheet" "https://example.com/xy.pdf")
  (property "Description" "Made-up chip") (property "ki_keywords" "sample part")
  (symbol "XY-100_1_1" (rectangle (start -2.54 2.54) (end 2.54 -2.54) (fill (type background)))
    {pin("1", "IN", -5.08, 0, 0, "input")} {pin("2", "OUT", 5.08, 0, 180, "output")})
  (symbol "XY-100_1_2" {pin("1", "IN", -7.62, 0, 0, "input")})
  (symbol "XY-100_2_1" (rectangle (start -1.27 2.54) (end 1.27 -2.54))
    {pin("4", "GND", 0, -5.08, 90, "power_in", "(hide yes)")} {pin("3", "GND", 0, -5.08, 90, "power_in")}))"""
TWIN = '(symbol "XY-200" (extends "XY-100") (property "Value" "XY-200") (property "Description" "Its twin"))'
SYMBOLS = f"(kicad_symbol_lib (version 20231120) {CHIP} {TWIN})"


def footprint(name="XY_SO4", model="XY.step", pads=4):
    drawn = "".join(
        f'(pad "{n}" smd roundrect (at {2.7 if n > 2 else -2.7} {1.27 * (n % 2) - 0.6}) (size 1.5 0.6)'
        ' (layers "F.Cu" "F.Paste" "F.Mask") (roundrect_rratio 0.25))'
        for n in range(1, pads + 1)
    )
    shape = f'(model "${{KIPRJMOD}}/{model}" (offset (xyz 0 0 0.5)) (rotate (xyz 0 0 90)))' if model else ""
    return f"""(footprint "{name}" (layer "F.Cu") (descr "Made-up package") (attr smd)
      (fp_line (start -2 -2) (end 2 -2) (stroke (width 0.12)) (layer "F.SilkS")) {drawn} {shape})"""


def stl(x=4.0, y=2.0, z=1.0) -> bytes:
    """A flat model with a known size."""
    corners = ((0, 0, 0), (x, 0, 0), (x, y, z))
    lines = "".join(f"vertex {a} {b} {c}\n" for a, b, c in corners)
    return f"solid s\nfacet normal 0 0 1\nouter loop\n{lines}endloop\nendfacet\nendsolid\n".encode()


@pytest.fixture
def models(tmp_path, monkeypatch):
    monkeypatch.setattr(part_models, "_folder", tmp_path / "models")

    def nothing(url, limit):
        raise AssertionError(f"the test asked for {url}")

    monkeypatch.setattr(part_models, "fetch", nothing)
    return tmp_path / "models"


def pack(path, files):
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in files.items():
            archive.writestr(name, data)
    return path


def part_named(name):
    return next(e for e in collection().search(name) if e.name == name)


# -- the collection ------------------------------------------------------------


def test_the_collection_is_large_and_names_its_licence():
    parts = collection()
    parts.load()
    assert len(parts.parts) > 20_000 and len(parts.footprints) > 15_000
    text = (parts.path.parent / "LICENSE.md").read_text(encoding="utf-8")
    assert "CC BY-SA 4.0" in text and parts.version == part_models.KICAD_VERSION and parts.version in text


@pytest.mark.parametrize(
    ("text", "first"),
    [
        ("lm358", "LM358"),
        ("LM 358", "LM358"),
        ("ne555p", "NE555P"),
        ("resistor", "R"),
        ("esp32 wroom 32e", "ESP32-WROOM-32E"),
        ("connector 2 pin", "Conn_01x02"),
        ("led", "LED"),
    ],
)
def test_the_part_that_is_meant_comes_first(text, first):
    assert collection().search(text)[0].name == first


def test_searching_by_purpose_group_and_pins():
    parts = collection()
    assert len(parts.search("buck converter")) > 50
    assert parts.search("no such thing at all") == []
    assert any("2222" in e.name for e in parts.similar("2n2222"))
    regulators = parts.search("3.3", group="Regulator Linear")
    assert regulators and {e.group for e in regulators} == {"Regulator Linear"}
    fitting = parts.search("soic", footprints=True, pins=[str(n) for n in range(1, 9)])
    assert fitting[0].name.startswith("SOIC-8") and all(len(e.pads) >= 8 for e in fitting)


def test_every_suggested_footprint_has_a_pad_for_every_pin():
    """Read every part whose number can be divided by a hundred, and all of its footprints."""
    parts = collection()
    parts.load()
    sample = parts.parts[::100]
    assert len(sample) > 200
    for part in sample:
        symbol = parts.symbol(part)
        numbers = [p.number for p in symbol.pins]
        assert len(set(numbers)) == len(numbers) == part.pins, part.name
        assert all(not p.x % GRID and not p.y % GRID for p in symbol.pins), part.name
        for index in part.footprints:
            assert set(numbers) <= parts.footprints[index].pads, (part.name, parts.footprints[index].name)


def test_a_part_can_be_drawn_connected_and_placed(models):
    parts = collection()
    part = part_named("STM32F103C8Tx")
    symbol, fp = parts.symbol(part), parts.footprint(parts.footprints[part.footprints[0]])
    sheet = Schematic()
    key, changes = sheet_ops.add_symbol(sheet, symbol, (0, 0), properties=(("Datasheet", part.datasheet),))
    sheet.apply(changes)
    placed = sheet.objects[key]
    assert placed.footprint == fp.name and not pin_map_problems(placed, fp)
    assert placed.properties[0][1].startswith("https://")
    pins = {p.name: p.number for p in symbol.pins}
    assert pins["PA0"] == "10" and pins["NRST"] == "7"  # as in the datasheet of the LQFP-48


def test_pin_one_of_a_known_package_is_where_it_belongs():
    fp = collection().footprint_named("SOIC-8_3.9x4.9mm_P1.27mm")
    at = {p.number: (p.x / 1e6, p.y / 1e6) for p in fp.pads}
    assert at["1"] == pytest.approx((-2.475, 1.905)) and at["8"] == pytest.approx((2.475, 1.905))
    assert at["4"][1] < 0 and all(p.kind is PadKind.SMD for p in fp.pads)


def test_a_damaged_collection_is_reported(tmp_path):
    path = tmp_path / "kicad.zip"
    path.write_bytes(b"nothing")
    with pytest.raises(CollectionError, match="cannot be read"):
        Collection(path).load()


# -- 3D models -----------------------------------------------------------------


def test_a_model_has_its_size_before_it_is_fetched(models):
    fp = collection().footprint_named("SOIC-8_3.9x4.9mm_P1.27mm")
    x0, y0, _, x1, y1, z1 = fp.model.extent
    assert x1 - x0 == pytest.approx(6.0, abs=0.3) and y1 - y0 == pytest.approx(4.9, abs=0.2) and 1.3 < z1 < 1.9
    board = Board()
    comp = Component("c", "U1", "", fp, (0, 0))
    board.apply({"c": comp})
    assert extent(board.output, comp) == fp.model.extent
    shape = ShapeStore().shapes(board)[fp.name]
    assert shape.wanted == fp.model.path and not shape.problem and shape.source == "Typical body"
    # A model that is quite unlike the typical body is a box of its size until it is here.
    large = replace(fp.model, extent=(-20.0, -20.0, 0.0, 20.0, 20.0, 9.0))
    shape = ShapeStore().shape(fp, large)
    assert shape.wanted == fp.model.path and shape.source == BOX and len(shape.mesh) == 12


def test_models_are_fetched_once_and_checked(models, monkeypatch):
    data = stl()
    asked = []

    def answer(url, limit):
        asked.append((url, limit))
        return data

    monkeypatch.setattr(part_models, "fetch", answer)
    path, right = "kicad:A b.3dshapes/X.step", hashlib.sha256(data).hexdigest()
    assert part_models.missing(path)
    file = part_models.download(path, len(data), right)
    assert file.read_bytes() == data and not part_models.missing(path)
    assert part_models.download(path, len(data), right) == file and len(asked) == 1
    assert asked[0][0].startswith("https://gitlab.com/kicad/libraries/kicad-packages3D/-/raw/10.")
    assert asked[0][0].endswith("/A%20b.3dshapes/X.step")
    with pytest.raises(part_models.ModelError, match="not the expected file"):
        part_models.download("kicad:A.3dshapes/Y.step", len(data), "0" * 64)
    assert part_models.missing("kicad:A.3dshapes/Y.step")


def test_no_connection_is_said_in_words(models, monkeypatch):
    def offline(url, limit):
        raise urllib.error.URLError("no route")

    monkeypatch.setattr(part_models, "fetch", offline)
    with pytest.raises(part_models.ModelError, match=r"gitlab\.com was not reached"):
        part_models.download("kicad:A.3dshapes/X.step", 10, "0" * 64)


@pytest.mark.parametrize("name", ["../secret.step", "/etc/x.step", "a/../../x.step", "C:\\x.step", "a//b.step", ""])
def test_a_model_path_cannot_leave_its_folder(models, name):
    assert part_models.locate(f"kicad:{name}") is None and part_models.locate(f"own:{name}") is None


def test_a_project_keeps_the_model_of_a_footprint(models):
    fp = collection().footprint_named("SOIC-8_3.9x4.9mm_P1.27mm")
    design = Project()
    design.board.apply({"c": Component("c", "U1", "", fp, (0, 0))})
    loaded = project.from_dict(project.to_dict(design))
    assert loaded.board.components[0].footprint == fp
    assert FootprintModel.of(fp).build().model == fp.model  # also after the editor had it


# -- library files of KiCad ----------------------------------------------------


def known_symbols():
    return {s.text(): s for s in kicad.parse(SYMBOLS).all("symbol")}


def test_units_become_one_drawing_with_every_pin_once():
    made = kicad_library.read_symbol("XY-100", known_symbols(), "Test")
    symbol = made.symbol
    assert [p.number for p in symbol.pins] == ["1", "2", "3", "4"]  # the visible one of two at a place comes first
    assert symbol.pins[2].type is PinType.POWER_IN and (symbol.pins[2].x, symbol.pins[2].y) == (
        symbol.pins[3].x,
        symbol.pins[3].y,
    )
    assert symbol.pins[0].x < symbol.pins[1].x < symbol.pins[2].x or symbol.pins[2].y < symbol.pins[0].y
    assert len(symbol.shapes) == 2 and symbol.show_names
    assert made.datasheet == "https://example.com/xy.pdf" and made.keywords == "sample part"
    assert not [p for p in SymbolModel.of(symbol).problems() if "same place" in p.text]


def test_a_symbol_takes_over_what_it_does_not_say_itself():
    made = kicad_library.read_symbol("XY-200", known_symbols(), "Test")
    assert (made.symbol.name, made.symbol.value, made.symbol.description) == ("XY-200", "XY-200", "Its twin")
    assert len(made.symbol.pins) == 4 and made.footprint == "Maker:XY_SO4"


def test_pins_beside_the_grid_are_moved_onto_it():
    text = f'(kicad_symbol_lib (symbol "A" (symbol "A_1_1" {pin("1", "X", -5, 0.4, 0)} {pin("2", "Y", -5, 0, 0)})))'
    known = {s.text(): s for s in kicad.parse(text).all("symbol")}
    pins = kicad_library.read_symbol("A", known, "Test").symbol.pins
    assert all(not p.x % GRID and not p.y % GRID for p in pins)
    assert (pins[0].x, pins[0].y) != (pins[1].x, pins[1].y)


# -- downloaded parts ----------------------------------------------------------


def test_a_download_brings_symbol_footprint_and_model(models, tmp_path):
    files = {
        "XY/how-to-import.htm": "text",
        "XY/KiCad/XY.kicad_sym": SYMBOLS,
        "XY/KiCad/XY_SO4.kicad_mod": footprint(model="XY.stl"),
        "XY/3D/XY.stl": stl(),
    }
    found = part_files.read(pack(tmp_path / "XY.zip", files))
    assert set(found.parts.symbols) == {"XY-100", "XY-200"} and found.models == 1 and not found.notes
    assert found.parts.symbols["XY-100"].footprints == ("XY_SO4",)
    fp = found.parts.footprints["XY_SO4"]
    assert fp.model.path == "own:XY.stl" and (models / "own" / "XY.stl").is_file()
    # Turned by 90 degrees clockwise and lifted, as the file says.
    assert fp.model.extent == pytest.approx((0, -4, 0.5, 2, 0, 1.5), abs=1e-3)
    library = UserLibrary(tmp_path / "library")
    try:
        library.load()
        assert library.take_in(found.parts) == {}
        again = UserLibrary(tmp_path / "library")
        again.load()
        assert again.parts == found.parts
    finally:
        UserLibrary(tmp_path / "nothing").load()


def test_a_model_without_a_place_is_used_and_mentioned(models, tmp_path):
    files = {"XY_SO4.kicad_mod": footprint(model=""), "model.stl": stl()}
    found = part_files.read(pack(tmp_path / "XY.zip", files))
    assert found.models == 1 and "Compare them in the 3D view: XY_SO4" in found.notes[0]


def test_a_library_of_kicad_leads_to_models_of_the_collection(models, tmp_path):
    text = footprint().replace(
        "${KIPRJMOD}/XY.step", "${KICAD8_3DMODEL_DIR}/Package_SO.3dshapes/SOIC-8_3.9x4.9mm_P1.27mm.wrl"
    )
    path = tmp_path / "XY_SO4.kicad_mod"
    path.write_text(text)
    model = part_files.read(path).parts.footprints["XY_SO4"].model
    assert model.path == "kicad:Package_SO.3dshapes/SOIC-8_3.9x4.9mm_P1.27mm.step" and model.extent


def test_a_footprint_that_does_not_fit_is_not_suggested(models, tmp_path):
    files = {"XY.kicad_sym": SYMBOLS, "XY_SO4.kicad_mod": footprint(model="", pads=3)}
    found = part_files.read(pack(tmp_path / "XY.zip", files))
    assert found.parts.symbols["XY-100"].footprints == ()


def test_files_that_cannot_be_imported_are_explained(tmp_path):
    for name, data, reason in (
        ("a.zip", None, "holds an Altium library"),
        ("b.zip", b"nothing", "cannot be unpacked"),
        ("c.kicad_sym", b"(kicad_symbol_lib (symbol", "damaged"),
        ("d.kicad_mod", b"(kicad_pcb)", "not a file of the kind"),
        ("e.lib", b"EESchema-LIBRARY", "KiCad 6 or later"),
    ):
        path = tmp_path / name
        if data is None:
            pack(path, {"X.PcbLib": b"x", "readme.txt": b"x"})
        else:
            path.write_bytes(data)
        with pytest.raises(LibraryError, match=reason):
            part_files.read(path)


def test_an_archive_that_grows_too_much_is_refused(tmp_path, monkeypatch):
    monkeypatch.setattr(part_files, "_LARGEST", 1000)
    with pytest.raises(LibraryError, match="too large"):
        part_files.read(pack(tmp_path / "x.zip", {"a.kicad_sym": "(" * 2000}))


def test_imported_parts_with_known_names_get_another_one(models, tmp_path):
    library = UserLibrary(tmp_path / "library")
    try:
        library.load()
        library.save(kicad_library.read_symbol("XY-100", known_symbols(), "Mine").symbol)
        files = {"XY.kicad_sym": SYMBOLS, "XY_SO4.kicad_mod": footprint(model="")}
        renamed = library.take_in(part_files.read(pack(tmp_path / "XY.zip", files)).parts)
        assert renamed == {"XY-100": "XY-100_2"} and len(library.parts) == 4
    finally:
        UserLibrary(tmp_path / "nothing").load()
        set_project_footprints({})
