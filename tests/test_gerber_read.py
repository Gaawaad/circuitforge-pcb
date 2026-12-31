"""Reading Gerber and drill files, and comparing them with a board."""

import io
import json
import random
import tarfile
import zipfile
from datetime import UTC, datetime
from math import pi

import pytest

from circuitforge.core import package
from circuitforge.core.drill_read import is_drill, read_drill
from circuitforge.core.example import build_example
from circuitforge.core.gerber_read import FileProblem, is_gerber, read_gerber
from circuitforge.core.gerber_set import OUTLINE, Role, compare, looks_like_fabrication, read_set, role_of
from circuitforge.core.model import Trace
from circuitforge.core.units import mm

HEAD = "%FSLAX46Y46*%%MOMM*%"


def area(text: str) -> float:
    """Dark area in square millimetres."""
    return sum(p.area for p in read_gerber(HEAD + text + "M02*").pieces()) / 1e12


def gerber(function: str = "", body: str = "D10*X0Y0D03*", head: str = HEAD) -> str:
    return (f"%TF.FileFunction,{function}*%" if function else "") + head + "%ADD10C,1*%" + body + "M02*"


# -- Gerber


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("%ADD10C,2*%D10*X0Y0D03*", pi),
        ("%ADD10C,2X1*%D10*X0Y0D03*", pi - pi / 4),
        ("%ADD10R,2X3*%D10*X0Y0D03*", 6),
        ("%ADD10O,3X1*%D10*X0Y0D03*", 2 + pi / 4),
        ("%ADD10P,2X4*%D10*X0Y0D03*", 2),
        # A line of a round pen, and one of a square pen that goes diagonally.
        ("%ADD10C,1*%D10*X0Y0D02*X10000000D01*", 10 + pi / 4),
        ("%ADD10R,1X1*%D10*X0Y0D02*X3000000Y3000000D01*", 1 + 2 * 3),
        # A square, a round hole in it that is taken away, and a dot in the hole.
        (
            "G36*X0Y0D02*G01*X4000000D01*Y4000000D01*X0D01*Y0D01*G37*%ADD10C,2*%%ADD11C,1*%"
            "%LPC*%D10*X2000000Y2000000D03*%LPD*%D11*X2000000Y2000000D03*",
            16 - pi + pi / 4,
        ),
        # Full circle and quarter circles as areas.
        ("G75*G36*X1000000Y0D02*G03*X1000000Y0I-1000000J0D01*G37*", pi),
        ("G74*G36*X0Y0D02*G01*X1000000D01*G03*X0Y1000000I1000000J0D01*G01*X0Y0D01*G37*", pi / 4),
        # Two contours that run in opposite directions both count.
        (
            "G36*X0Y0D02*G01*X1000000D01*Y1000000D01*X0D01*Y0D01*"
            "X2000000Y0D02*Y1000000D01*X3000000D01*Y0D01*X2000000D01*G37*",
            2,
        ),
        # Repeated 2 x 3 times.
        ("%ADD10C,2*%%SRX2Y3I5J5*%D10*X0Y0D03*%SR*%", 6 * pi),
        # Mirrored, turned and scaled.
        ("%ADD10R,2X1*%%LS2*%%LR45*%%LMX*%D10*X0Y0D03*", 8),
        # A block as an aperture, drawn twice.
        ("%ADD10C,2*%%ABD11*%D10*X0Y0D03*X5000000D03*%AB*%D11*X0Y0D03*Y9000000D03*", 4 * pi),
        # Numbers that leave out the last zeros, in inches; and steps instead of places.
        ("%FSTAX23Y23*%%MOIN*%%ADD10R,1X1*%D10*X01Y0D03*", 25.4**2),
        ("%FSLIX33Y33*%%ADD10R,1X1*%D10*X2000Y0D03*X2000D03*X2000D03*", 3),
        # D01 stays in force, and an arc without a centre is a straight line.
        ("%ADD10R,1X1*%D10*X0Y0D02*X2000000D01*X4000000*", 5),
        ("G75*%ADD10R,1X1*%D10*X0Y0D02*G03*X4000000Y0D01*", 5),
    ],
)
def test_shapes_have_the_right_area(text, expected):
    assert area(text) == pytest.approx(expected, rel=0.002)


@pytest.mark.parametrize(
    ("macro", "use", "expected"),
    [
        ("1,1,$1,0,0*1,0,$1/2,0,0*", "2", pi - pi / 4),
        ("20,1,1,0,0,4,0,30*", "", 4),
        ("21,1,$1,$1x$2,0,0,45*", "2X3", 12),
        ("22,1,2,3,0,0,0*", "", 6),
        ("$3=$1+$2*21,1,$3,1,0,0,0*", "2X3", 5),
        ("4,1,3,0,0,2,0,0,2,0,0,0*", "", 2),
        ("5,1,4,0,0,2,0*", "", 2),
        ("0 a thermal pad*7,0,0,4,2,0.5,0*", "", 4 * pi - pi - 4 * 0.5 * 1),
    ],
)
def test_macros(macro, use, expected):
    text = f"%AMX*{macro}%%ADD10X{',' + use if use else ''}*%D10*X0Y0D03*"
    # "X" also separates numbers, so the name has to be read with care.
    text = text.replace("%AMX*", "%AMPAD*").replace("10X", "10PAD")
    assert area(text) == pytest.approx(expected, rel=0.01)


def test_names_of_nets_and_pins_are_kept():
    text = (
        HEAD + "%TF.FileFunction,Copper,L1,Top*%%ADD10C,1*%D10*%TO.P,R1,2,A*%%TO.N,GND*%X0Y0D03*%TD*%"
        "G04 #@! TO.N,VCC*X5000000Y0D02*X9000000D01*M02*"
    )
    drawing = read_gerber(text)
    pad, line = drawing.marks
    assert (pad.ref, pad.pin, pad.net) == ("R1", "2", "GND")
    assert (line.net, line.ref) == ("VCC", "")
    assert drawing.attributes["FileFunction"] == ("Copper", "L1", "Top")


def test_what_is_strange_is_said():
    assert "ends too early" in read_gerber(HEAD + "%ADD10C,1*%D10*X0Y0D03*").notes[0]
    assert "D99" in read_gerber(HEAD + "D99*X0Y0D03*M02*").notes[0]
    assert "unit" in read_gerber("%FSLAX24Y24*%%ADD10C,1*%D10*X0Y0D03*M02*").notes[0]


# -- drill files


def test_drill_files_in_different_forms():
    metric = (
        "M48\n;TYPE=PLATED\nMETRIC,LZ,000.000\nT1C0.8\n;TYPE=NON_PLATED\nT2C3\n%\nT1\nX01Y02\nX015\nT2\nX1Y1\nM30\n"
    )
    found = read_drill(metric)
    assert [(h.path[0], h.diameter, h.plated) for h in found.hits] == [
        ((mm(10), mm(20)), mm(0.8), True),
        ((mm(15), mm(20)), mm(0.8), True),
        ((mm(100), mm(100)), mm(3), False),
    ]
    inch = "M48\nINCH,TZ\nT01C0.0400F200S65\n%\nT01\nX10000Y5000\nR2X1000\nM30\n"
    assert [h.path[0] for h in read_drill(inch).hits] == [(mm(25.4) + k * mm(2.54), mm(12.7)) for k in range(3)]
    altium = "M48\n;FILE_FORMAT=4:3\nMETRIC,LZ\nT1C1.0\n%\nT1\nX0010000Y0020000\nM30\n"
    assert read_drill(altium).hits[0].path == ((mm(10), mm(20)),)


def test_long_holes():
    text = "M48\nMETRIC\nT1C1.0\n%\nG90\nG05\nT1\nX1.0Y1.0G85X4.0Y1.0\nG00X10.0Y0.0\nM15\nG01X14.0Y0.0\nM16\nG05\nX20.0Y0.0\nM30"
    slot, routed, hole = read_drill(text).hits
    assert slot.path == ((mm(1), mm(1)), (mm(4), mm(1))) and slot.slot
    assert routed.path == ((mm(10), 0), (mm(14), 0))
    assert not hole.slot


def test_gerber_and_drill_files_are_told_apart():
    assert is_gerber(gerber()) and not is_drill(gerber())
    drill = "%\nT1C0.8\nT1\nX1Y1\nM30"
    assert is_drill(drill) and not is_gerber(drill)
    for other in ("", "hello * world", "#!/usr/bin/python\nx = 5", "T1\nT2", "a,b\n1,2"):
        assert not is_gerber(other) and not is_drill(other)


# -- which layer a file is


@pytest.mark.parametrize(
    ("names", "role"),
    [
        ("x.GTL board-F_Cu.gbr board-F.Cu.gbr copper_top.gbr Gerber_TopLayer.GTL x.cmp Top.pho top.art tl", ("copper", "top")),
        ("x.GBL x-B_Cu.gbr copper_bottom.gbr x.sol L4_Bottom.gdo bottom.gbr", ("copper", "bottom")),
        ("x.GTS x-F_Mask.gbr soldermask_top.gbr My - CADCAM Top Solder Resist.GBR x.stc TopMask.gbr smt.pho", ("mask", "top")),
        ("x.GBS x-B_Mask.gbr soldermask_bottom.gbr mask_sec.art x.sts", ("mask", "bottom")),
        ("x.GTO x-F_Silkscreen.gbr x-F.SilkS.gbr My - CADCAM Top Silk Screen.GBR x.plc x_tslk.art", ("silk", "top")),
        ("x.GBP x-B_Paste.gbr solderpaste_bottom.gbr My - CADCAM Bottom SMT Paste Mask.GBR", ("paste", "bottom")),
        ("x.GKO x-Edge_Cuts.gbr profile.gbr BoardOutline.gbr x.gm1 My - CADCAM Mechanical 1.GBR", ("outline", "")),
        ("x.drl x-PTH.drl drill.gbr My - CADCAM Drill TOP-BOT Plated.GBR drills.xln", ("drill", "")),
        ("x.gm2 fab1.art My - CADCAM Top Assembly.GBR x-User_Comments.gbr", ("drawing", "")),
        ("something.gbr", ("unknown", "")),
    ],
)  # fmt: skip
def test_layers_are_known_by_their_names(names, role):
    # Names with spaces are written with them.
    words = names.replace("My - CADCAM ", "My~").split(" ")
    joined, wanted = [], []
    for word in words:
        joined.append(word)
        if "." in word or len(word) == 2:
            wanted.append(" ".join(joined).replace("My~", "My - CADCAM "))
            joined = []
    for name in wanted:
        found = role_of(name)
        assert (found.kind, found.side) == role, name


def test_inner_layers_and_what_the_file_says_itself():
    assert role_of("x-In1_Cu.gbr") == Role("copper", "inner", 2)
    assert role_of("x.G2L") == role_of("copper_inner_l2.gbr") == Role("copper", "inner", 2)
    assert role_of("top.gbr", ("Copper", "L4", "Bot")) == Role("copper", "bottom")
    assert role_of("a.gbr", ("NonPlated", "1", "2", "NPTH")) == Role("drill", plated=False)
    assert role_of("a Mechanical 1.GBR", ("NonPlated", "1", "2", "NPTH")) == OUTLINE


# -- sets


@pytest.fixture
def exported(tmp_path):
    project = build_example()
    folder = tmp_path / "files"
    folder.mkdir()
    for name, text in package.board_files(project, "lamp", datetime(2026, 1, 2, tzinfo=UTC)).items():
        (folder / name).write_text(text, encoding="utf-8")
    return project, folder


def test_our_own_files_are_the_same_as_the_board(exported):
    project, folder = exported
    files = read_set([folder])
    assert not files.notes and not files.skipped
    assert {x.role.kind for x in files.layers} >= {"copper", "mask", "silk", "outline", "drill"}
    result = compare(files, project.board)
    assert len(result.layers) >= 7 and not result.notes
    assert all(d.same for d in result.layers), [d.layer.name for d in result.layers if not d.same]


def test_a_moved_trace_is_found(exported):
    project, folder = exported
    trace = max(project.board.traces, key=lambda t: abs(t.end[0] - t.start[0]) + abs(t.end[1] - t.start[1]))
    project.board.apply({trace.id: Trace(trace.id, trace.layer, trace.start, trace.start, trace.width, trace.net)})
    different = [d for d in compare(read_set([folder]), project.board).layers if not d.same]
    assert [d.layer.role.side for d in different] == [trace.layer.value]
    assert different[0].extra


def test_files_of_another_board_are_named(exported, tmp_path):
    project, _ = exported
    other = tmp_path / "other"
    other.mkdir()
    box = "D10*X0Y0D02*X90000000D01*Y70000000D01*X0D01*Y0D01*"
    (other / "x.gko").write_text(gerber(body=box))
    result = compare(read_set([other]), project.board)
    assert "another board" in result.notes[0]
    (other / "x.gko").write_text(gerber(body=""))
    with pytest.raises(FileProblem):
        compare(read_set([other]), project.board)


def test_archives_are_read_without_unpacking(exported, tmp_path):
    _, folder = exported
    expected = [(x.name, x.role) for x in read_set([folder]).layers]
    archive = tmp_path / "all.zip"
    with zipfile.ZipFile(archive, "w") as z:
        for p in folder.iterdir():
            z.write(p, f"gerbers/{p.name}")
        z.writestr("../../evil.txt", "not a layer")
        z.writestr("__MACOSX/._x.gtl", gerber())
    before = sorted(p.name for p in tmp_path.iterdir())
    assert looks_like_fabrication(archive)
    assert [(x.name, x.role) for x in read_set([archive]).layers] == expected
    tgz = tmp_path / "all.tgz"
    with tarfile.open(tgz, "w:gz") as t:
        for p in folder.iterdir():
            t.add(p, p.name)
    assert [(x.name, x.role) for x in read_set([tgz]).layers] == expected
    assert sorted(p.name for p in tmp_path.iterdir()) == sorted([*before, "all.tgz"])
    assert not (tmp_path.parent / "evil.txt").exists()


def test_drill_files_without_explanation_are_read_to_fit_the_board(tmp_path):
    box = "D10*X0Y0D02*X50000000D01*Y40000000D01*X0D01*Y0D01*"
    (tmp_path / "x.gko").write_text(gerber(body=box))
    # 5 to 45 mm in thousandths of a millimetre, but nothing says so.
    (tmp_path / "x.drl").write_text("%\nT1C0.8\nT1\nX5000Y5000\nX45000Y35000\nM30\n")
    files = read_set([tmp_path])
    drill = files.layer("drill")
    assert [h.path[0] for h in drill.holes] == [(mm(5), mm(5)), (mm(45), mm(35))]
    assert "fit the board" in drill.notes[0]


def test_the_job_file_and_drill_files_in_gerber_form(tmp_path):
    entries = [{"Path": "a.gbr", "FileFunction": "Copper,L1,Top"}, {"Path": "b.gbr", "FileFunction": "Profile"}]
    (tmp_path / "x.gbrjob").write_text(json.dumps({"FilesAttributes": entries}))
    (tmp_path / "a.gbr").write_text(gerber())
    (tmp_path / "b.gbr").write_text(gerber(body="D10*X0Y0D02*X9000000D01*"))
    # One hole, and a long hole drawn as a rectangle, as Proteus does.
    slot = "D10*X0Y0D03*X3000000Y3000000D02*X7000000D01*Y4000000D01*X3000000D01*Y3000000D01*"
    (tmp_path / "c.gbr").write_text(gerber("Plated,1,2,PTH", slot))
    files = read_set([tmp_path])
    assert files.layer("copper", "top").name == "a.gbr" and files.layer("outline").name == "b.gbr"
    hole, long = files.layer("drill").holes
    assert hole.diameter == mm(1) and not hole.slot
    assert long.diameter == mm(2) and long.bbox == (mm(2.5), mm(2.5), mm(7.5), mm(4.5))


def test_other_files_are_refused(tmp_path):
    for name, content in (
        ("a.gbr", b"\0\1\2"),
        ("b.txt", b"hello"),
        ("c.zip", b"PK\3\4broken"),
        ("d.gz", b"\x1f\x8bx"),
    ):
        path = tmp_path / name
        path.write_bytes(content)
        assert not looks_like_fabrication(path)
        with pytest.raises(FileProblem):
            read_set([path])


def test_damaged_files_never_do_more_than_fail_politely(exported, tmp_path):
    _, folder = exported
    sources = [p.read_text(encoding="utf-8") for p in folder.iterdir()]
    sources.append(HEAD + "%AMA*1,1,$1,0,0*20,1,1,0,0,4,0,$2x3*%%ADD10A,1X2*%%SRX2Y2I3J3*%D10*X0Y0D03*%SR*%M02*")
    chance = random.Random(3)
    opened = 0
    for _ in range(150):
        text = list(chance.choice(sources))
        for _ in range(chance.randint(1, 8)):
            text[chance.randrange(len(text))] = chance.choice("0123456789XYIJDGM%*,.-+$CROP\n")
        path = tmp_path / "damaged.gbr"
        path.write_text("".join(text), encoding="utf-8")
        try:
            for layer in read_set([path]).layers:
                layer.pieces()
                layer.summary()
            opened += 1
        except FileProblem:
            pass
    assert opened > 75


def test_a_small_file_cannot_fill_the_memory(tmp_path):
    bomb = HEAD + "%ADD10C,1*%%SRX5000Y5000I1J1*%D10*X0Y0D03*%SR*%M02*"
    with pytest.raises(FileProblem, match="million"):
        read_gerber(bomb)
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("x.gtl", b"0" * 150_000_000)
    path = tmp_path / "bomb.zip"
    path.write_bytes(data.getvalue())
    with pytest.raises(FileProblem):
        read_set([path])
