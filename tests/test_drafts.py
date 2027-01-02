"""Circuits from documents: reading files, reading answers, drawing the draft, and services that see pictures."""

from __future__ import annotations

import base64
import json
import zipfile

import pytest
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage, QPainter
from test_ai import Service, link, reply, said
from test_ui import app  # noqa: F401

from circuitforge.ai import drafts, providers
from circuitforge.ai.answers import BadAnswer
from circuitforge.ai.drafts import Material, Sheet
from circuitforge.ai.providers import AIError, Message, Picture, Trouble
from circuitforge.core import papers
from circuitforge.core.drafting import Circuit, DraftNet, DraftPart, draw
from circuitforge.core.erc import run_erc
from circuitforge.core.netlist import build_netlist
from circuitforge.core.ops import OperationError
from circuitforge.core.papers import Page, PaperError
from circuitforge.core.schematic import Schematic, Symbol
from circuitforge.core.symbols import symbol_library

TIMER = {
    "title": "LED blinker",
    "summary": "A 555 timer blinks an LED.",
    "parts": [
        {
            "ref": "U1",
            "kind": "Other",
            "value": "NE555",
            "package": "SOIC-8",
            "pins": ["1=GND", "2=TRIG", "3=OUT", "4=RESET", "5=CTRL", "6=THRES", "7=DISCH", "8=VCC"],
            "source": "page 1",
            "confidence": "high",
        },
        *(
            {"ref": r, "kind": k, "value": v, "package": "", "pins": [], "source": "page 1", "confidence": c}
            for r, k, v, c in (
                ("R1", "Resistor", "10k", "high"),
                ("R2", "Resistor", "47k", "low"),
                ("R3", "Resistor", "330", "high"),
                ("C1", "Capacitor", "10u", "high"),
                ("D1", "LED", "red", "high"),
                ("J1", "Connector_02", "9 V", "high"),
            )
        ),
    ],
    "nets": [
        {"name": n, "pins": p, "source": "page 1", "confidence": "high"}
        for n, p in (
            ("VCC", ["U1.8", "U1.4", "R1.1", "J1.1"]),
            ("GND", ["U1.1", "C1.2", "D1.K", "J1.2"]),
            ("DISCH", ["U1.7", "R1.2", "R2.1"]),
            ("TIMING", ["U1.2", "U1.6", "R2.2", "C1.1"]),
            ("OUT", ["U1.3", "R3.1"]),
            ("LED", ["R3.2", "D1.A"]),
        )
    ],
    "unused_pins": ["U1.5"],
    "unclear": [],
    "assumptions": ["The LED is red"],
}


def answer(**changes) -> dict:
    return json.loads(json.dumps(TIMER | changes))


def picture(width=400, height=200, kind="PNG") -> bytes:
    image = QImage(width, height, QImage.Format.Format_RGB32)
    image.fill(QColor("white"))
    painter = QPainter(image)
    painter.fillRect(0, 0, width // 2, height, QColor("red"))
    painter.end()
    buffer = QBuffer()
    buffer.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(buffer, kind)
    return bytes(buffer.data().data())


def make_pdf(path, pages):
    """Written by hand, because what Qt writes depends on the fonts of the computer: it can turn text into shapes."""
    objects = ["<< /Type /Catalog /Pages 2 0 R >>", "", "<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    kids = []
    for lines in pages:
        rows = "".join(f"BT /F1 12 Tf 20 {800 - n * 200} Td ({text}) Tj ET\n" for n, text in enumerate(lines))
        objects.append(f"<< /Length {len(rows)} >>\nstream\n{rows}endstream")
        look = f"/MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> /Contents {len(objects)} 0 R"
        objects.append(f"<< /Type /Page /Parent 2 0 R {look} >>")
        kids.append(f"{len(objects)} 0 R")
    objects[1] = f"<< /Type /Pages /Kids [{' '.join(kids)}] /Count {len(kids)} >>"
    text, places = "%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        places.append(len(text))
        text += f"{number} 0 obj\n{body}\nendobj\n"
    table = "".join(f"{at:010} 00000 n \n" for at in places)
    end = f"trailer << /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{len(text)}\n%%EOF\n"
    path.write_bytes(f"{text}xref\n0 {len(objects) + 1}\n0000000000 65535 f \n{table}{end}".encode("ascii"))
    return path


# -- files -------------------------------------------------------------------------


def test_pdf_pages_have_text_and_can_be_drawn(app, tmp_path):  # noqa: F811
    path = make_pdf(tmp_path / "sheet.pdf", [["General description", "Bottom words"], ["Typical application R1 C1"]])
    pages = papers.read(path)
    assert [p.name for p in pages] == ["sheet.pdf, page 1", "sheet.pdf, page 2"]
    assert "General description" in pages[0].text and "Typical application" in pages[1].text
    drawings = papers.Drawings()
    width, height, line, pixels = drawings.draw(pages[0], 800)
    assert max(width, height) in (800, 801) and len(pixels) == line * height
    wide, high, _, _ = drawings.draw(pages[0], 800, (0.0, 0.0, 1.0, 0.25))
    assert wide > width and wide > high
    drawings.close()
    top = papers.text_in(pages[0], (0.0, 0.0, 1.0, 0.25))
    assert "General description" in top and "Bottom" not in top
    path.unlink()  # not kept open


def test_files_that_cannot_be_read_say_why(app, tmp_path):  # noqa: F811
    for name, data, why in (
        ("a.pdf", b"nonsense", "damaged"),
        ("a.docx", b"nonsense", "not a Word file"),
        ("a.doc", b"x", "old Word file"),
        ("a.txt", b"  ", "empty"),
        ("a.exe", b"x", "not a PDF"),
    ):
        (tmp_path / name).write_bytes(data)
        with pytest.raises(PaperError, match=why):
            papers.read(tmp_path / name)
    with pytest.raises(PaperError, match="could not be opened"):
        papers.read(tmp_path / "missing.pdf")


def test_word_files_give_text_tables_and_pictures(app, tmp_path):  # noqa: F811
    w = 'xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"'
    cells = "".join(f"<w:tc><w:p><w:r><w:t>{t}</w:t></w:r></w:p></w:tc>" for t in ("R1", "10k"))
    body = f"<w:p><w:r><w:t>Use a timer</w:t></w:r></w:p><w:tbl><w:tr>{cells}</w:tr></w:tbl>"
    with zipfile.ZipFile(tmp_path / "notes.docx", "w") as z:
        z.writestr("word/document.xml", f"<w:document {w}><w:body>{body}</w:body></w:document>")
        z.writestr("word/media/image1.png", picture())
    text, image = papers.read(tmp_path / "notes.docx")
    assert text.text == "Use a timer\nR1 | 10k" and not text.visible
    assert image.visible and image.name == "notes.docx, picture 1"
    with zipfile.ZipFile(tmp_path / "bomb.docx", "w") as z:
        z.writestr("word/document.xml", '<!DOCTYPE x [<!ENTITY a "b">]><x/>')
    with pytest.raises(PaperError):
        papers.read(tmp_path / "bomb.docx")


def test_the_pages_with_the_circuit_are_suggested():
    pages = [Page(f"p{n}", "Electrical characteristics") for n in range(12)]
    pages[1] = Page("contents", "Typical application ........ 7\n" + "Pinout ........ 3\n" * 8)
    pages[6] = Page("app", "Typical application circuit. R1 R2 C1 C2 U1")
    assert papers.suggested(pages) == {6}
    assert papers.suggested(pages[:3]) == {0, 1, 2}


# -- answers -----------------------------------------------------------------------


def test_an_answer_becomes_a_circuit():
    reading = drafts.parse(json.dumps(TIMER))
    circuit = reading.circuit
    assert not reading.doubts and reading.assumptions == ["The LED is red"]
    assert [p.ref for p in circuit.parts] == ["U1", "R1", "R2", "R3", "C1", "D1", "J1"]
    assert not circuit.part("R2").sure and circuit.part("R1").sure
    assert circuit.part("U1").footprint
    ground = next(n for n in circuit.nets if n.name == "GND")
    cathode = next(p.number for p in circuit.part("D1").symbol.pins if p.name.upper().startswith("K"))
    assert ("D1", cathode) in ground.pins
    assert circuit.unused == [("U1", "5")]


def test_small_models_are_forgiven():
    raw = {
        "parts": [
            {"ref": "R1", "kind": "resistor", "value": 330},
            {"ref": "D1", "kind": "schottky diode", "value": None},
            {"ref": "Q1", "kind": "npn"},
        ],
        "nets": {"A": ["R1.1", "Q1.collector"], "B": ["R1 pin 2", "D1-anode"], "GND": "Q1.E, D1.cathode, Q1.B"},
    }
    reading = drafts.parse("```json\n" + json.dumps(raw) + "\n```")
    assert [p.symbol.name for p in reading.circuit.parts] == ["Resistor", "Diode_Schottky", "Transistor_NPN"]
    assert reading.circuit.part("R1").value == "330"
    assert not reading.doubts, reading.doubts
    assert not any(p.sure for p in reading.circuit.parts)  # nothing was said about it


def test_mistakes_become_doubts():
    raw = answer()
    raw["nets"][4]["pins"] = ["U1.3", "R3.1", "R9.1", "U1.99", "U1.8"]
    doubts = " ".join(drafts.parse(json.dumps(raw)).doubts)
    assert "no part R9" in doubts and "no pin 99" in doubts and "U1.8 is in the nets VCC and OUT" in doubts
    with pytest.raises(BadAnswer, match="no parts"):
        drafts.parse(json.dumps(answer(parts=[])))
    with pytest.raises(BadAnswer):
        drafts.parse("I cannot see a circuit.")


def test_mistakes_are_sent_back_once_and_the_better_list_wins():
    wrong = answer()
    wrong["nets"][5]["pins"] = ["R3.2", "D1.7"]
    service = Service(said("groq", json.dumps(wrong)), said("groq", json.dumps(TIMER)))
    reading = drafts.ask(link("groq", service), Material("Draw it", [Sheet("page 1", "NE555 blinker")]))
    assert not reading.doubts and len(service.requests) == 2
    assert "D1 has no pin 7" in json.dumps(service.requests[1].body)
    assert reading.usage.sent == 20
    service = Service(said("groq", json.dumps(wrong)), said("groq", "sorry"))
    assert drafts.ask(link("groq", service), Material("Draw it")).doubts


def test_only_what_fits_is_sent_and_the_rest_is_named():
    shot = Picture("x", b"1")
    material = Material("n" * 10, [Sheet("p1", "a" * 50, shot), Sheet("p2", "b" * 50, shot)])
    less = material.fitted(80, 1)
    assert len(less.pictures) == 1 and [len(s.text) for s in less.sheets] == [50, 20]
    assert less.left_out == ["the picture of p2", "text of p2"]
    assert "Not included because of the size" in less.messages()[1].text


# -- drawing -----------------------------------------------------------------------


def joined(sheet: Schematic) -> set[frozenset[tuple[str, str]]]:
    refs = {o.id: o.ref for o in sheet.objects.values() if isinstance(o, Symbol)}
    groups = ({(refs[p.key[0]], p.key[1]) for p in n.pins if p.key[0] in refs} for n in build_netlist(sheet).nets)
    library = {o.ref for o in sheet.objects.values() if isinstance(o, Symbol) and not o.ref.startswith("#")}
    return {frozenset(p for p in g if p[0] in library) for g in groups}


def test_the_drawing_has_exactly_the_listed_connections():
    circuit = drafts.parse(json.dumps(TIMER)).circuit
    draft = draw(circuit)
    sheet = Schematic(dict(draft.changes))
    groups = joined(sheet)
    for net in circuit.nets:
        assert frozenset(net.pins) in groups, net.name
    assert not [i for i in run_erc(sheet, None, symbol_library()).issues if i.severity.value == "error"]


def test_a_draft_goes_beside_what_is_there():
    circuit = drafts.parse(json.dumps(TIMER)).circuit
    first = draw(circuit)
    sheet = Schematic(dict(first.changes))
    second = draw(circuit, sheet)
    assert not set(first.changes) & set(second.changes)
    assert second.renamed and set(second.joined) == {"GND", "VCC"}
    both = Schematic(sheet.objects | second.changes)
    refs = [o.ref for o in both.objects.values() if isinstance(o, Symbol) and o.ref[:1] in tuple("RCDUJ")]
    assert len(refs) == len(set(refs)) == 14
    before = joined(sheet)
    for group in before:  # nothing but the supplies was changed by the new part
        assert any(group <= g for g in joined(both))


def test_an_empty_draft_is_refused():
    with pytest.raises(OperationError):
        draw(Circuit([], []))


def test_unticked_parts_leave_the_nets():
    circuit = drafts.parse(json.dumps(TIMER)).circuit.without({"D1", "R3"})
    assert not {"D1", "R3"} & {p.ref for p in circuit.parts}
    assert not {"D1", "R3"} & {r for n in circuit.nets for r, _ in n.pins}
    draw(circuit)


def test_a_large_draft_is_drawn_correctly_and_soon():
    library = symbol_library()
    parts = [DraftPart(f"R{n}", library["Resistor"], "1k", "", "", True) for n in range(1, 121)]
    nets = [DraftNet(f"N{n}", ((f"R{n}", "2"), (f"R{n + 1}", "1")), "", True) for n in range(1, 120)]
    sheet = Schematic(dict(draw(Circuit(parts, nets)).changes))
    assert {frozenset(n.pins) for n in nets} <= joined(sheet)


# -- services that see ---------------------------------------------------------------

LOOK = [Message("system", "s"), Message("user", "look", (Picture("a", b"abc"), Picture("b", b"def", "image/jpeg")))]
CODE = base64.b64encode(b"abc").decode()


@pytest.mark.parametrize("name", list(providers.PROVIDERS))
def test_pictures_go_out_in_the_form_of_each_service(name):
    answers = [said(name, "{}")]
    if name == "ollama":
        answers.insert(0, reply(200, {"capabilities": ["completion", "vision"]}))
    service = Service(*answers)
    link(name, service).complete(LOOK, drafts.schema())
    body = service.requests[-1].body
    if name == "gemini":
        parts = body["contents"][0]["parts"]
        assert {"mimeType": "image/png", "data": CODE} in [p.get("inlineData") for p in parts]
    elif name == "ollama":
        assert body["messages"][1]["images"][0] == CODE
    else:
        urls = [p["image_url"]["url"] for p in body["messages"][1]["content"] if p["type"] == "image_url"]
        assert urls[0] == f"data:image/png;base64,{CODE}" and urls[1].startswith("data:image/jpeg;")
    assert body  # the words are there too
    assert "look" in json.dumps(body)


def test_models_that_cannot_see_are_told_apart():
    service = Service(reply(200, {"capabilities": ["completion"]}))
    with pytest.raises(AIError) as caught:
        link("ollama", service).complete(LOOK, drafts.schema())
    assert caught.value.trouble is Trouble.BLIND and len(service.requests) == 1  # no picture was sent
    service = Service(reply(400, {"error": {"message": "This model does not support image input"}}))
    with pytest.raises(AIError) as caught:
        link("groq", service).complete(LOOK, drafts.schema())
    assert caught.value.trouble is Trouble.BLIND


# -- parts of the library in place of blocks ------------------------------------------------------------


def bcd(chip: dict, **more) -> dict:
    """A 7447 that drives a display, as a model lists it from a picture."""
    parts = [
        {"ref": "U1", "kind": "Other", "value": "7447", "package": "", "source": "picture 1", "confidence": "high"}
        | chip
    ]
    parts.append({"ref": "DS1", "kind": "Display_7Segment_Anode", "value": "", "package": "", "pins": [], "source": "", "confidence": "high"})  # fmt: skip
    nets = [("A", ["U1.A", "SW1.8"]), ("SEG_A", ["U1.a", "R1.1"]), ("DA", ["R1.2", "DS1.A"]), ("VCC", ["SW1.1", "DS1.3"]), ("GND", ["R2.2"]), ("LT", ["U1.3", "R2.1"])]  # fmt: skip
    parts += [{"ref": r, "kind": "Resistor", "value": "220", "package": "", "pins": [], "source": "", "confidence": "high"} for r in ("R1", "R2")]  # fmt: skip
    parts.append({"ref": "SW1", "kind": "Other", "value": "DIP switch", "package": "", "pins": [f"{n}=" for n in range(1, 9)], "source": "", "confidence": "high"})  # fmt: skip
    return answer(
        parts=parts, nets=[{"name": n, "pins": p, "source": "", "confidence": "high"} for n, p in nets], **more
    )


@pytest.mark.parametrize(
    "chip",
    (
        {"pins": []},
        {"pins": ["7=A", "1=B", "2=C", "6=D", "13=a", "12=b", "11=c", "10=d", "9=e", "15=f", "14=g", "3=LT"]},
    ),
)
def test_a_part_number_in_a_picture_becomes_the_real_part(chip):
    reading = drafts.parse(json.dumps(bcd(chip)))
    u1 = reading.circuit.part("U1")
    assert u1 and u1.symbol.name == "74LS47" and len(u1.symbol.pins) == 16
    nets = {n.name: set(n.pins) for n in reading.circuit.nets}
    assert ("U1", "7") in nets["A"] and ("U1", "13") in nets["SEG_A"] and ("U1", "3") in nets["LT"]
    assert ("U1", "16") in nets["VCC"] and ("U1", "8") in nets["GND"], "supplies that a drawing leaves out"
    assert reading.circuit.part("SW1").symbol.name == "Switch_DIP_04" and not reading.blocks
    assert any("U1.16" in t for t in reading.exchanged)
    assert draw(reading.circuit).changes
    again = drafts.parse(drafts.as_text(reading))
    assert {n.name: set(n.pins) for n in again.circuit.nets} == nets
    assert again.circuit.part("U1").symbol == u1.symbol


def test_a_part_that_nobody_knows_stays_a_block():
    reading = drafts.parse(json.dumps(bcd({"value": "QX12345", "pins": ["3=LT", "7=A", "13=a"]})))
    assert reading.blocks == ["U1"] and drafts.is_block(reading.circuit.part("U1").symbol)


def test_the_request_names_the_pins_of_parts_it_mentions():
    text = drafts.Material("a bcd circuit with a 7447").messages()[1].text
    assert "74LS47: 1=B, 2=C" in text


def test_resistors_between_two_chips_stand_in_a_column():
    library = symbol_library()
    parts = [DraftPart("J1", library["Connector_08"]), DraftPart("DS1", library["Display_7Segment_Anode"])]
    pins = {p.name: p.number for p in library["Display_7Segment_Anode"].pins}
    nets = []
    for n, letter in enumerate("ABCDEFG", 1):
        parts.append(DraftPart(f"R{n}", library["Resistor"], "330"))
        nets += [
            DraftNet(f"N{n}", (("J1", str(n)), (f"R{n}", "1"))),
            DraftNet(f"S{n}", ((f"R{n}", "2"), ("DS1", pins[letter]))),
        ]
    made = [o for o in draw(Circuit(parts, nets)).changes.values() if isinstance(o, Symbol)]
    places = [o.position for o in made if o.ref.startswith("R")]
    assert len({x for x, _ in places}) == 1 and len({y for _, y in places}) == 7


def test_an_open_pin_is_not_joined_by_accident():
    library = symbol_library()
    parts = [DraftPart("U1", library["Connector_08"]), *(DraftPart(f"R{n}", library["Resistor"]) for n in range(1, 4))]
    nets = [DraftNet(f"N{n}", (("U1", str(2 * n)), (f"R{n}", "1"))) for n in range(1, 4)]
    assert draw(Circuit(parts, nets)).changes  # raises when the drawing says something else
