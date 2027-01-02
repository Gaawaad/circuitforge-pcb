"""Circuits from documents in the window: pick, send, check, correct, add. The service is simulated."""

from __future__ import annotations

import json

import pytest
from PySide6.QtCore import QMimeData, QPointF, Qt, QUrl
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from test_ai import reply, said
from test_assistant import NO, YES, bench  # noqa: F401
from test_drafts import TIMER, answer, bcd, make_pdf, picture
from test_ui import app, ui  # noqa: F401

from circuitforge.core.schematic import Symbol
from circuitforge.ui import drafter


class Desk:
    """The windows of the drafter, answered by functions in turn."""

    def __init__(self, bench, monkeypatch):  # noqa: F811
        self.bench, self.w, self.d = bench, bench.w, bench.panel.drafter
        self.source, self.checks, self.seen = None, [], []
        monkeypatch.setattr(drafter.SourceDialog, "exec", lambda dialog: self._source(dialog))
        monkeypatch.setattr(drafter.DraftDialog, "exec", lambda dialog: self._check(dialog))

    def _source(self, dialog):
        result = self.source(dialog)
        dialog.done(result)
        return result

    def _check(self, dialog):
        self.seen.append(dialog)
        result = self.checks.pop(0)(dialog) if self.checks else NO
        dialog.done(result)
        return result

    def refs(self):
        return {o.ref for o in self.w.state.sheet.design.objects.values() if isinstance(o, Symbol)}


@pytest.fixture
def desk(bench, monkeypatch):  # noqa: F811
    return Desk(bench, monkeypatch)


def test_from_a_pdf_to_the_schematic_and_back(desk, tmp_path):
    bench, w = desk.bench, desk.w  # noqa: F811
    bench.use("groq")
    path = make_pdf(tmp_path / "timer.pdf", [["Typical application with NE555"], ["Package drawing"]])
    before = dict(w.state.sheet.design.objects)

    def choose(dialog):
        assert not dialog.go.isEnabled()
        dialog.add_files([path])
        assert [c.chosen for c in dialog.choices] == [True, True]
        dialog.list.item(1).setCheckState(Qt.CheckState.Unchecked)
        dialog.notes.setPlainText("Draw the typical application")
        assert dialog.go.isEnabled() and "Groq" in dialog.status.text()
        return YES

    def check(dialog):
        assert w.state.sheet.design.objects == before  # nothing is added yet
        assert dialog.parts.rowCount() == 7 and dialog.nets.rowCount() == 6
        dialog.parts.item(1, 2).setText("22k")
        dialog.parts.item(3, 0).setCheckState(Qt.CheckState.Unchecked)
        assert "6 parts" in dialog.add.text()
        dialog.parts.item(3, 0).setCheckState(Qt.CheckState.Checked)
        return YES

    desk.source, desk.checks = choose, [check]
    bench.answers.append(said("groq", json.dumps(TIMER)))
    desk.d.open()
    bench.wait()
    shown = bench.consents[0]
    assert "Draw the typical application" in shown.everything.toPlainText()
    body = json.dumps(bench.requests[0].body)
    assert "Typical application with NE555" in body and "Package drawing" not in body
    assert "image_url" in body and str(tmp_path) not in body
    new = set(w.state.sheet.design.objects) - set(before)
    values = [w.state.sheet.design.objects[k].value for k in new if isinstance(w.state.sheet.design.objects[k], Symbol)]
    assert "22k" in values and "NE555" in values
    assert "Added 7 parts" in bench.text
    w.state.sheet.undo()
    assert w.state.sheet.design.objects == before
    bench.follow("Check the draft")  # the draft can be opened again
    assert len(desk.seen) == 2


def test_nothing_goes_out_without_consent(desk):
    bench = desk.bench  # noqa: F811
    bench.use("groq")
    bench.consent = NO

    def choose(dialog):
        dialog.notes.setPlainText("An LED with a resistor")
        return YES

    desk.source = choose
    desk.d.open()
    bench.wait()
    assert not bench.requests and "Nothing was sent" in bench.text
    # What is remembered for documents does not count for the design, nor the other way round.
    bench.consent, bench.remember = YES, True
    bench.answers.append(said("groq", json.dumps(TIMER)))
    desk.d.open()
    bench.wait()
    assert desk.d.decided and not bench.panel._decided
    bench.answers.append(said("groq", json.dumps(TIMER)))
    desk.d.open()
    bench.wait()
    assert len(bench.consents) == 2


def test_only_the_marked_part_is_sent(desk, app):  # noqa: F811
    desk.bench.use("groq")
    dialog = drafter.SourceDialog(desk.d)
    image = QImage.fromData(picture(400, 200))
    dialog.add_image(image)
    view = dialog.view
    view.resize(412, 212)
    frame = view._frame()
    QTest.mousePress(view, Qt.MouseButton.LeftButton, pos=frame.topLeft().toPoint())
    view.part = view._area(frame.topLeft(), QPointF(frame.center().x(), frame.bottom()))
    view._start = None
    view.picked.emit()
    sent = QImage.fromData(dialog.material().pictures[0].data)
    assert abs(sent.width() - 200) <= 1 and sent.height() == 200
    assert sent.pixelColor(100, 100).red() > 240 and sent.pixelColor(100, 100).green() < 20
    dialog.done(0)


def test_without_a_service_that_sees_the_text_is_still_read(desk, tmp_path):
    bench = desk.bench  # noqa: F811
    bench.use("ollama", local_only=True)
    bench.ai._set("ollama/model_seeing", "model-1")  # the user thinks that it can
    path = make_pdf(tmp_path / "timer.pdf", [["Typical application with NE555"]])

    def choose(dialog):
        dialog.add_files([path])
        return YES

    desk.source = choose
    blind = reply(200, {"capabilities": ["completion"]})
    bench.answers += [blind, said("ollama", json.dumps(TIMER))]
    desk.d.open()
    bench.wait()
    sent = [r for r in bench.requests if r.body and "messages" in r.body]
    assert sent and not any(m.get("images") for m in sent[-1].body["messages"]), bench.text
    assert desk.seen and "It did not see: the picture of timer.pdf, page 1" in bench.text
    assert all("localhost" in r.url or "127.0.0.1" in r.url for r in bench.requests)


def test_a_correction_goes_back_with_the_users_changes(desk):
    bench = desk.bench  # noqa: F811
    bench.use("groq")
    desk.source = lambda d: d.notes.setPlainText("A blinker") or YES

    def wish(dialog):
        dialog.parts.item(1, 2).setText("22k")
        dialog.correction.setText("R3 must be 470 ohms")
        dialog._ask_again()
        return NO

    second = answer()
    second["parts"][3]["value"] = "470"
    desk.checks = [wish, lambda d: YES]
    bench.answers += [said("groq", json.dumps(TIMER)), said("groq", json.dumps(second))]
    desk.d.open()
    bench.wait()
    body = json.dumps(bench.requests[1].body)
    assert "R3 must be 470 ohms" in body and "22k" in body
    assert "Added 7 parts" in bench.text


def test_wrong_entries_are_put_back(desk):
    bench = desk.bench  # noqa: F811
    bench.use("groq")
    desk.source = lambda d: d.notes.setPlainText("A blinker") or YES

    def check(dialog):
        old = dialog.nets.item(4, 1).text()
        dialog.nets.item(4, 1).setText("U1.3, R77.1")
        assert "no part R77" in dialog.state.text() and dialog.nets.item(4, 1).text() == old
        dialog.nets.item(4, 0).setText("gnd")
        assert "name of its own" in dialog.state.text()
        dialog.nets.item(4, 1).setText("U1.3, R3.1, U1.5")
        assert "U1.5" in dialog.nets.item(4, 1).text() and ("U1", "5") not in dialog.circuit.unused
        for row in range(dialog.parts.rowCount()):
            dialog.parts.item(row, 0).setCheckState(Qt.CheckState.Unchecked)
        assert not dialog.add.isEnabled()
        return NO

    desk.checks = [check]
    bench.answers.append(said("groq", json.dumps(TIMER)))
    desk.d.open()
    bench.wait()
    assert desk.seen


def test_files_dropped_on_the_chat_open_the_window(desk, tmp_path):
    desk.bench.use("groq")
    (tmp_path / "circuit.png").write_bytes(picture())
    data = QMimeData()
    data.setUrls([QUrl.fromLocalFile(str(tmp_path / "circuit.png"))])
    names = []
    desk.source = lambda d: names.extend(c.page.name for c in d.choices) or NO
    desk.bench.panel.input.setPlainText("Use this")
    desk.bench.panel.input.insertFromMimeData(data)
    QTest.qWait(20)
    assert names == ["circuit.png"] and desk.bench.panel.input.toPlainText() == "Use this"
    plain = QMimeData()
    plain.setText("hello")
    assert not desk.d.takes(plain)


def test_the_chat_understands_a_request_about_a_document(desk):
    desk.bench.use("groq")
    asked = []
    desk.source = lambda d: asked.append(d.notes.toPlainText()) or NO
    desk.bench.ask("Implement the circuit from this datasheet")
    assert asked == ["Implement the circuit from this datasheet"]
    assert not drafter.about_papers("Why does the schematic have an error?")


def test_a_circuit_described_in_the_chat_is_drafted_with_library_parts(desk):
    bench, w = desk.bench, desk.w  # noqa: F811
    bench.use("groq")
    bench.answers.append(said("groq", json.dumps(bcd({"pins": []}))))

    def check(dialog):
        kinds = {p.ref: p.symbol.name for p in dialog.circuit.parts}
        assert kinds["U1"] == "74LS47" and kinds["SW1"] == "Switch_DIP_04"
        assert dialog.unknown.isHidden() and dialog.add.isEnabled()
        return YES

    desk.checks.append(check)
    bench.ask("create a schematic for bcd circuit using 7447 ic and 7 segnment and dip switch 4 bit binary input")
    bench.wait()
    assert "74LS47: 1=B" in bench.requests[0].body["messages"][-1]["content"]
    assert {"U1", "DS1", "SW1"} <= desk.refs()
    assert not [i for i in w.state.sheet.erc.issues if "library" in i.text]


def test_a_recommended_part_takes_the_place_of_a_block(desk, monkeypatch):
    bench = desk.bench  # noqa: F811
    bench.use("groq")
    pins = ["1=BQ", "2=C", "3=LT", "6=D", "7=A", "13=a", "16=VCC", "8=GND"]
    draft = said("groq", json.dumps(bcd({"value": "driver chip", "pins": pins})))
    bench.answers += [draft, draft, draft, draft]

    def pick(chooser):
        chooser.search.setText("74LS47")
        chooser.find()
        assert chooser.use.isEnabled(), chooser.fit.text()
        return YES

    monkeypatch.setattr(drafter.PartChooser, "exec", pick)

    def check(dialog):
        assert not dialog.unknown.isHidden() and "U1 (driver chip)" in dialog.unknown.text()
        dialog.pick.click()
        assert dialog.circuit.part("U1").symbol.name == "74LS47" and dialog.unknown.isHidden()
        dialog.correction.setText("R1 is 330")
        dialog._ask_again()
        return NO

    def again(dialog):
        assert dialog.circuit.part("U1").symbol.name == "74LS47", "the choice holds for the corrected draft"
        return YES

    desk.checks += [check, again]
    bench.ask("draw a circuit with a display driver")
    bench.wait()
    bench.wait()
    assert "U1" in desk.refs() and not desk.checks
