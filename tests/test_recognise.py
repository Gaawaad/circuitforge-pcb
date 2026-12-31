"""Naming files of other programs."""

import zipfile

import pytest

from circuitforge.core.recognise import explain, recognise


@pytest.mark.parametrize(
    ("name", "start", "program"),
    [
        ("a.sch", b"EESchema Schematic File Version 4", "KiCad 5 or older"),
        ("a.sch", b'<?xml version="1.0"?>\n<eagle version="9.6">', "EAGLE or Fusion"),
        ("a.sch", b"\x10\x80\x20\x00", "EAGLE 5 or older"),
        ("a.sch", b"v 20130925 2\nC 40000", "gEDA or Lepton EDA"),
        ("a.sch", b"v {xschem version=3.0.0", "Xschem"),
        ("a.sch", b"<Qucs Schematic 0.0.19>", "Qucs"),
        ("a.asc", b"Version 4\nSHEET 1 880 680", "LTspice"),
        ("a.asc", "Version 4\nSHEET 1 880 680".encode("utf-16"), "LTspice"),
        ("a.asc", "Version 4\nSHEET 1 880 680".encode("utf-16-le"), "LTspice"),
        ("a.asc", b"!PADS-POWERPCB-V9.5-MILS!", "PADS"),
        ("a.pcb", b'ACCEL_ASCII "x.PCB"', "P-CAD"),
        ("a.pcb", b'# release: pcb\n\nPCB["" 600000 500000]', "gEDA PCB"),
        ("a.PcbDoc", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "Altium Designer"),
        ("a.PrjPcb", b"[Design]\r\nVersion=1.0", "Altium Designer"),
        ("a.dsn", b"\0\0ISIS SCHEMATIC FILE", "Proteus 7 or older"),
        ("a.dsn", b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "OrCAD Capture"),
        ("a.json", b'{"head":{"docType":"3","editorVersion":"6.5"}}', "EasyEDA"),
        ("a.lay6", b"\x06\x33\xaa\xff", "Sprint Layout"),
        ("a.dip", b"\x07DTBOARD", "DipTrace"),
        ("a.ms14", b"MSMCompressed", "NI Multisim"),
        ("a.uvprojx", b"<?xml", "Keil µVision"),
        ("a.ino", b"void setup() {}", "Arduino"),
    ],
)
def test_programs_are_told_apart_by_content(tmp_path, name, start, program):
    path = tmp_path / name
    path.write_bytes(start + b"\n" + b" " * 50)
    assert recognise(path).program == program
    assert program in explain(path)


@pytest.mark.parametrize(
    ("name", "start", "words"),
    [
        ("a.step", b"ISO-10303-21;", "3D model"),
        ("a.pdf", b"%PDF-1.7", "PDF"),
        ("a.dsn", b'(pcb "x.dsn"', "Specctra"),
        ("a.xml", b'<?xml version="1.0"?><IPC-2581 revision="B">', "IPC-2581"),
        ("a.csv", b"Ref,Value", "list"),
    ],
)
def test_files_that_many_programs_write(tmp_path, name, start, words):
    path = tmp_path / name
    path.write_bytes(start)
    assert words in explain(path)


def test_archives_and_unknown_files(tmp_path):
    for member, program in (("x.fz", "Fritzing"), ("project.json", "EasyEDA Pro"), ("a/b.kicad_pro", "KiCad")):
        path = tmp_path / "a.zip"
        with zipfile.ZipFile(path, "w") as z:
            z.writestr(member, "x")
        assert recognise(path).program == program
    path = tmp_path / "a.sch"
    path.write_bytes(b"something else")
    assert explain(path) is None
    assert explain(tmp_path / "missing.brd") is None
