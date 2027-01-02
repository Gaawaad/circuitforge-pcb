"""The assistant panel with simulated AI services, used like a person would."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace

import bcd_file
import pytest
from PySide6.QtCore import Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog
from test_ai import KEY, change, finding, reply, said
from test_ui import app, ui  # noqa: F401

from circuitforge.ai import commands, keys, providers
from circuitforge.ai.answers import Change
from circuitforge.ai.http import NetworkError
from circuitforge.ai.proposals import plan
from circuitforge.ai.router import Kind
from circuitforge.core import pacing, project, proteus_import
from circuitforge.core.checks import Severity
from circuitforge.core.conversion import foreign
from circuitforge.core.model import Board, Trace
from circuitforge.core.netlist import build_netlist
from circuitforge.core.schematic import Schematic
from circuitforge.core.sheet_edits import disconnect_pin
from circuitforge.ui import ai_dialogs, ai_settings, assistant, chat, fixing, library_parts
from circuitforge.ui import ai_settings_dialog as dialogs

K = Qt.Key
CTRL = Qt.KeyboardModifier.ControlModifier
YES, NO = QDialog.DialogCode.Accepted, QDialog.DialogCode.Rejected


class Bench:
    """The window with the example open, a scripted service and scripted dialogs."""

    def __init__(self, ui, monkeypatch):  # noqa: F811
        self.ui, self.w = ui, ui.w
        self.panel, self.ai = ui.w.assistant, ui.w.ai
        self.ai._keys = keys.KeyStore()
        self.answers, self.requests, self.consents = [], [], []
        self.consent, self.remember = YES, False
        self.ai.transport = self._answer
        monkeypatch.setattr(assistant.DataDialog, "exec", lambda dialog: self._consent(dialog))
        self.w.open_example()
        self.w.show_workspace("pcb")

    def _answer(self, request):
        self.requests.append(request)
        answer = self.answers.pop(0)
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def _consent_text(self, dialog):
        return dialog.everything.toPlainText()

    def _consent(self, dialog):
        self.consents.append(dialog)
        dialog.remember.setChecked(self.remember)
        return self.consent

    def use(self, *names, local_only=False):
        for name in providers.PROVIDERS:
            self.ai.switch(name, name in names)
        for name in names:
            self.ai._set(f"{name}/model", "model-1")
            self.ai._set(f"{name}/model_quick", "model-1")
            self.ai._set(f"{name}/account", "acc")
            if providers.PROVIDERS[name].info.needs_key:
                self.ai.keys.set(name, KEY)
        self.provider = names[0]
        self.ai.set_local_only(local_only)
        self.ai.changed.emit()

    def will_say(self, text="", findings=(), changes=(), by=None):
        body = {"reply": text, "findings": list(findings), "changes": list(changes)}
        self.answers.append(said(by or self.provider, json.dumps(body)))

    def wait(self):
        end = time.time() + 30
        while (self.panel._job or self.w.fixer.busy) and time.time() < end:
            QTest.qWait(5)
        assert not self.panel._job and not self.w.fixer.busy

    def ask(self, text):
        self.panel.input.setPlainText(text)
        QTest.keyClick(self.panel.input, K.Key_Return)
        self.wait()

    @property
    def text(self):
        return self.panel.view.toPlainText()

    def follow(self, words):
        """Click the link with these words."""
        for text, address in self.panel.view.links():
            if words in text:
                self.panel.view.anchorClicked.emit(QUrl(address))
                return
        raise AssertionError(f"no link {words}")


@pytest.fixture
def bench(ui, monkeypatch):  # noqa: F811
    monkeypatch.setattr(keys, "_system_ring", lambda: None)
    providers._formats.clear()
    return Bench(ui, monkeypatch)


def test_the_version_2_workflow(bench, monkeypatch):
    """Ask for a review, look at the data, read the findings, preview the changes, apply, undo."""
    w, state = bench.w, bench.w.state
    bench.use("groq")
    old = {c.ref: c for c in state.board.components}
    bench.will_say(
        "One **point**.",
        [
            finding(
                issue_type="Long loop",
                affected_objects=["C3", "R99"],
                confidence="medium",
                required_information=["Ripple"],
            )
        ],
        [
            change(x=24.13, y=27.0, reason="Shorter"),
            change("move_part", "R99", x=1, y=1),
            change("set_value", "R3", value="1k"),
        ],
    )
    bench.answers.append(bench.answers[0])  # told that there is no R99, the model insists
    QTest.keyClick(w, K.Key_4, CTRL)
    assert w.chat.open and w.chat.card.isVisible()
    QTest.mouseClick(bench.panel.quick["layout"], Qt.MouseButton.LeftButton)
    bench.wait()

    [dialog] = bench.consents
    sent = bench.requests[0].body["messages"]
    assert "There is no part R99" in bench.requests[1].body["messages"][-1]["content"]
    assert all(m["content"] in bench._consent_text(dialog) for m in sent)  # shown exactly as sent
    assert "Groq" in dialog.findChild(ai_dialogs.QLabel).text()
    for words in (
        "One point.",
        "Long loop",
        "Confidence: medium",
        "Ripple",
        "engineer should verify",
        "not in this design: R99",
        "0 errors",
    ):
        assert words in bench.text
    assert any(label.text() == "AI can be wrong" for label in bench.panel.findChildren(assistant.QLabel))
    bench.follow("C3")
    assert state.selection == {old["C3"].id}
    assert state.board.components and not state.doc.undo_label  # nothing changed so far

    def approve(dialog):
        rows = [dialog.list.item(i) for i in range(3)]
        assert "no part R99" in rows[1].text() and not rows[1].flags() & Qt.ItemFlag.ItemIsEnabled
        assert dialog.apply.text() == "Apply 2 changes"
        dialog.grab()  # paints both pictures
        rows[2].setCheckState(Qt.CheckState.Unchecked)
        assert dialog.apply.text() == "Apply 1 change" and not dialog.plan.sheet
        rows[2].setCheckState(Qt.CheckState.Checked)
        return YES

    monkeypatch.setattr(fixing.ProposalDialog, "exec", approve)
    checks = state.drc
    bench.follow("Preview 3 proposed changes")
    bench.wait()
    now = {c.ref: c for c in state.board.components}
    assert now["C3"].position == (24_130_000, 27_000_000) and now["R3"].value == "1k"
    assert next(s for s in state.sheet.design.parts if s.ref == "R3").value == "1k"
    assert state.drc is not checks and state.drc_current
    state.undo()
    state.sheet.undo()
    assert {c.ref: c for c in state.board.components} == old


def test_a_rejected_preview_changes_nothing(bench, monkeypatch):
    before = dict(bench.w.state.board.objects)
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: NO)
    bench.panel.preview([Change("move_part", "C3", x=10, y=10)])
    bench.wait()
    assert bench.w.state.board.objects == before and not bench.w.state.doc.undo_label


def test_a_preview_shows_new_problems(bench):
    r1 = next(c for c in bench.w.state.board.components if c.ref == "R1").position
    wanted = [Change("move_part", "C1", x=r1[0] / 1e6, y=r1[1] / 1e6)]
    dialog = ai_dialogs.ProposalDialog(bench.w.state, bench.w.colors, wanted, bench.w)
    assert "new problem" in dialog.effect.text() and "Short circuit" in dialog.effect.text()
    dialog.list.item(0).setCheckState(Qt.CheckState.Unchecked)
    assert dialog.effect.text() == "Nothing would change." and not dialog.apply.isEnabled()
    dialog.deleteLater()


def unroute(bench, name="TIMING"):
    board = bench.w.state.board
    net = board.net_by_name(name)
    bench.w.state.run("Delete", {t.id: None for t in board.traces if t.net == net.id})
    bench.w.state.check_now()
    assert bench.w.state.conn.rats


def errors(bench):
    return [i for i in bench.w.state.issues if i.severity is Severity.ERROR]


@pytest.mark.parametrize(
    "words", ["solve my issues in the pcb", "Can you fix all problems?", "route the missing traces"]
)
def test_solving_problems_needs_no_service(bench, monkeypatch, words):
    """The case that a user reported: the assistant explained how to route by hand instead of doing it."""
    unroute(bench)
    state, before = bench.w.state, dict(bench.w.state.board.objects)
    seen = []

    def approve(dialog):
        assert state.board.objects == before  # nothing happens before the user agrees
        seen.append((dialog.list.item(0).text(), dialog.effect.text()))
        dialog.grab()
        return YES

    monkeypatch.setattr(fixing.ProposalDialog, "exec", approve)
    bench.ask(words)
    [(step, effect)] = seen
    assert "TIMING" in step and "no new problems" in effect and "0 instead of" in effect
    assert not errors(bench) and not state.conn.rats
    assert not bench.requests and "applied and checked" in bench.text
    state.undo()
    assert state.board.objects == before


def test_repairs_can_be_turned_down(bench, monkeypatch):
    unroute(bench)
    before = dict(bench.w.state.board.objects)
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: NO)
    bench.use("groq")
    QTest.mouseClick(bench.panel.quick["fix"], Qt.MouseButton.LeftButton)
    bench.wait()
    assert "Nothing was changed" in bench.text and bench.w.state.board.objects == before
    assert not bench.requests


def test_the_service_gets_only_what_is_left(bench, monkeypatch):
    """An open trigger input has no safe repair, so the service proposes one, and its preview opens by itself."""
    sheet = bench.w.state.sheet
    bench.w.show_workspace("schematic")
    sheet.run("Disconnect", disconnect_pin(sheet.design, "U1.2"))
    sheet.check_now()
    bench.use("groq")
    bench.will_say("Done.", changes=[change("connect_pin", "U1.2", net="TIMING", reason="Astable circuit")])
    shown = []
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda d: shown.append(d.list.item(0).text()) or YES)
    bench.ask("Please solve the issues in the schematic.")
    question = bench.requests[0].body["messages"][-1]["content"]
    assert "do not use fix_problem" in question and "U1.2" in question
    assert "J1" not in json.loads(question.split("Design data:\n")[1])["nets"]
    assert shown == ["Connect U1.2 to TIMING\nAstable circuit"]
    assert "U1.2" in [p.label for p in next(n for n in sheet.netlist.nets if n.name == "TIMING").pins]
    assert not [i for i in sheet.erc.issues if i.severity is Severity.ERROR]
    assert not bench.w.state.conn.rats  # and the PCB has followed


def test_nothing_to_repair(bench, monkeypatch):
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: pytest.fail("nothing to show"))
    bench.ask("fix everything")
    assert "nothing to repair" in bench.text
    bench.use("groq")
    bench.will_say("The rule checks are content.")
    bench.ask("fix everything")
    assert "are content" in bench.text and len(bench.requests) == 1


@pytest.mark.parametrize(
    ("text", "sides"),
    [
        ("solve my issues in the pcb", ("pcb",)),
        ("Please fix the schematic errors", ("schematic",)),
        ("fix it", ("schematic", "pcb")),
        ("Route everything", ("pcb",)),
        ("How do I fix this error?", ()),
        ("Why is this net still unrouted?", ()),
        ("Do not fix the errors", ()),
        ("Review the selected circuit.", ()),
    ],
)
def test_which_messages_ask_for_repairs(text, sides):
    assert assistant.wants_repairs(text) == sides


def test_the_messages_panel_repairs_one_or_all(bench, monkeypatch):
    unroute(bench)
    unroute(bench, "OUT")
    messages, state = bench.w.pcb.messages, bench.w.state
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: YES)
    messages.tree.setCurrentItem(next(i for i in messages.items() if "TIMING" in i.text(1)))
    QTest.mouseClick(messages.fix_button, Qt.MouseButton.LeftButton)
    bench.wait()
    left = {state.board.net_name(r.net) for r in state.conn.rats}
    assert left == {"OUT"}
    QTest.mouseClick(messages.fix_all_button, Qt.MouseButton.LeftButton)
    bench.wait()
    assert not errors(bench) and not messages.fix_all_button.isEnabled()


def test_a_repair_can_be_stopped(bench, monkeypatch):
    unroute(bench)
    before = dict(bench.w.state.board.objects)

    def endless(*_a, **_k):
        while True:
            pacing.breathe()

    monkeypatch.setattr(fixing, "repair_all", endless)
    bench.panel.fix_problems()
    bar = bench.w.fixer.bar
    assert bench.w.fixer.busy and bar.isVisible() and bar.buttons[0].text() == "Stop"
    QTest.mouseClick(bar.buttons[0], Qt.MouseButton.LeftButton)
    bench.wait()
    assert "Stopped" in bench.text and bench.w.state.board.objects == before and not bar.isVisible()


def test_what_was_not_tried_is_said(bench, monkeypatch):
    unroute(bench)
    unroute(bench, "OUT")
    real = fixing.repair_all

    def stopped(*args, **more):
        result = real(*args, **more)
        result.left = list(bench.w.state.issues)
        bench.w.fixer._task.stopped = True
        return result

    monkeypatch.setattr(fixing, "repair_all", stopped)
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: YES)
    bench.use("groq")
    bench.ask("fix all problems")
    assert "Not everything was tried" in bench.text and not bench.requests


def test_a_change_meanwhile_is_kept(bench, monkeypatch):
    """The user moves a part while a route for something else is looked for. Both are there in the end."""
    unroute(bench)
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: YES)
    bench.panel.fix_problems()
    hole = next(c for c in bench.w.state.board.components if c.ref == "H1")
    assert bench.w.state.run("Name", {hole.id: replace(hole, value="M3 screw")})
    bench.wait()
    assert bench.w.state.board.objects[hole.id].value == "M3 screw"
    assert not bench.w.state.conn.rats and not errors(bench)


def test_a_suggestion_for_an_older_design_is_not_used(bench, monkeypatch):
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: pytest.fail("out of date"))
    bench.panel.preview([Change("move_part", "C3", x=10, y=10)])
    trace = bench.w.state.board.traces[0]
    bench.w.state.run("Delete", {trace.id: None})
    bench.wait()
    assert "changed meanwhile" in bench.text


def test_a_short_pause_of_the_service_is_waited_for(bench):
    bench.use("groq")
    bench.answers.append(reply(429, None, retry_after="0.2"))
    bench.will_say("After the pause.")
    bench.ask("Hello?")
    assert "After the pause" in bench.text and len(bench.requests) == 2


def test_a_service_that_takes_less_gets_less(bench):
    bench.use("groq")
    bench.answers.append(reply(413, {"error": {"message": "too large"}}))
    bench.will_say("Short.")
    bench.ask("What does this do?")
    first, second = (len(r.body["messages"][-1]["content"]) for r in bench.requests)
    assert second < first and "It did not see" in bench.text


def test_everything_works_without_a_service(bench):
    bench.ask("Hello?")
    assert "No AI service is connected" in bench.text and bench.panel.input.toPlainText() == "Hello?"
    state = bench.w.state
    gone = next(t for t in state.board.objects.values() if isinstance(t, Trace))
    state.run("Delete", {gone.id: None})
    state.check_now()
    panel = bench.w.pcb.messages
    issue = state.issues[0]
    panel.explainRequested.emit(issue)
    from circuitforge.core.drc_rules import RULES

    assert RULES[issue.code].explanation in bench.text and issue.severity.value in bench.text
    assert not bench.requests and not bench.consents
    bench.follow("Show it")
    assert bench.w.active is bench.w.pcb and state.selection


def test_explaining_a_problem_sends_only_what_surrounds_it(bench):
    bench.use("groq")
    state = bench.w.state
    gone = next(t for t in state.board.objects.values() if isinstance(t, Trace))
    state.run("Delete", {gone.id: None})
    state.check_now()
    bench.will_say("Because.")
    bench.w.pcb.messages.explainRequested.emit(state.issues[0])
    bench.wait()
    text = bench.requests[0].body["messages"][-1]["content"]
    assert state.issues[0].text in text and "This is a part of the design" in text
    assert "Because." in bench.text and "1 error" in bench.text


def test_permission_is_asked_for_and_kept_per_project(bench):
    bench.use("groq")
    bench.consent = NO
    bench.ask("One?")
    assert not bench.requests and "Nothing was sent" in bench.text
    assert bench.panel.input.toPlainText() == "One?"
    bench.consent = YES
    for _ in range(2):  # asked every time until told otherwise
        bench.will_say("ok")
        bench.remember = len(bench.consents) == 2
        bench.ask("Two?")
    assert len(bench.consents) == 3
    bench.will_say("ok")
    bench.ask("Three?")
    assert len(bench.consents) == 3
    bench.w.open_example()  # another project
    assert "Three?" not in bench.text and not bench.panel.history
    bench.will_say("ok")
    bench.ask("Four?")
    assert len(bench.consents) == 4


def test_local_only(bench):
    bench.use("groq", local_only=True)
    bench.ask("Hello?")
    assert "do not allow" in bench.text and not bench.requests
    bench.use("ollama", local_only=True)
    bench.will_say("Local answer")
    bench.ask("Hello?")
    assert "Local answer" in bench.text and not bench.consents  # nothing leaves the computer
    bench.ai._set("ollama/url", "http://192.168.1.9:11434")
    bench.ask("Again?")
    assert len(bench.requests) == 1


def test_failures_are_shown_and_nothing_is_lost(bench):
    bench.use("groq")
    for answer, words in (
        (reply(429, None, retry_after="90"), "2 minutes"),
        (reply(401, {"error": {"message": f"bad {KEY}"}}), "did not accept the API key"),
        (NetworkError("offline"), "internet connection"),
        (RuntimeError(f"bug {KEY}"), "RuntimeError"),
    ):
        bench.answers.append(answer)
        bench.ask("Hello?")
        assert words in bench.text and KEY not in bench.text
        assert bench.panel.send_button.text() == "Send" and bench.panel.quick["layout"].isEnabled()
    assert not bench.panel.history


def test_stopping_and_late_answers(bench):
    bench.use("groq")
    go = threading.Event()

    def late():
        go.wait(5)
        return said("groq", json.dumps({"reply": "LATE", "findings": [], "changes": []}))

    bench.answers.append(late)
    bench.panel.input.setPlainText("Slow?")
    bench.panel.send_typed()
    assert bench.panel.send_button.text() == "Stop" and "Waiting" in bench.text
    QTest.mouseClick(bench.panel.send_button, Qt.MouseButton.LeftButton)
    go.set()
    QTest.qWait(100)
    assert "LATE" not in bench.text and "Stopped waiting" in bench.text


def test_text_from_a_model_stays_text(bench, monkeypatch):
    opened = []
    monkeypatch.setattr("circuitforge.ui.ai_settings_dialog.QDesktopServices.openUrl", lambda url: opened.append(url))
    bench.use("groq")
    nasty = '<img src="http://evil/x.png"><a href="cf:changes:0">click</a> <script>x</script>'
    bench.will_say(nasty, [finding(issue_type=nasty, affected_objects=[nasty], explanation=nasty)])
    bench.ask(nasty)
    html = "".join(w.toHtml() for w in bench.panel.view.findChildren(chat.Words))
    assert "<img" not in html and 'href="http' not in html and 'href="cf:changes' not in html
    assert nasty in bench.text
    for link in ("http://evil/", "file:///etc/passwd", "cf:show:999", "cf:changes:0", "cf:show:-1", "cf:x"):
        bench.panel.view.anchorClicked.emit(QUrl(link))
    assert not opened


def test_the_data_choice(bench):
    bench.use("groq")
    bench.panel.scope.setCurrentText("Selected parts")
    bench.ask("This?")
    assert "Select parts" in bench.text and not bench.requests
    d1 = next(c for c in bench.w.state.board.components if c.ref == "D1")
    bench.w.state.select([d1.id])
    bench.will_say("ok")
    bench.ask("This?")
    assert '"selected":["D1"]' in bench.requests[0].body["messages"][-1]["content"].replace(" ", "")
    bench.w.show_workspace("schematic")
    r1 = next(s for s in bench.w.state.sheet.design.parts if s.ref == "R1")
    bench.w.state.sheet.select({r1.id})
    assert bench.panel.design().selected_parts == {"R1"}
    bench.panel.view_data()
    assert bench.consents[-1].remember.isHidden()


def test_earlier_questions_are_remembered_until_cleared(bench):
    bench.use("groq")
    for text in ("First?", "Second?"):
        bench.will_say(f"Re {text}")
        bench.ask(text)
    assert [m["content"] for m in bench.requests[1].body["messages"][1:3]] == ["First?", "Re First?"]
    bench.panel.clear_button.click()
    assert "First?" not in bench.text and "Examples" in bench.text
    bench.will_say("ok")
    bench.ask("Third?")
    assert len(bench.requests[2].body["messages"]) == 2


# -- several services -----------------------------------------------------------


def test_the_next_service_answers_when_one_is_at_its_limit(bench):
    bench.use("groq", "zai", "mistral")
    bench.remember = True
    bench.answers.append(reply(429, None, retry_after="600"))
    bench.will_say("From the second.", by="zai")
    bench.ask("Hello?")
    [dialog] = bench.consents
    # Those whose terms allow training have to be ticked by the user.
    assert [(b.text().split(":")[0], b.isChecked()) for b in dialog.choices.values()] == [
        ("Groq", True),
        ("Z.ai (GLM)", True),
        ("Mistral", False),
    ]
    assert "From the second." in bench.text and "Groq, because it is at its limit" in bench.text
    assert "Z.ai (GLM) · model-1" in bench.text
    # Next time the resting service is passed over, and Mistral never gets anything.
    bench.answers.append(NetworkError("offline"))
    bench.ask("Again?")
    hosts = [r.url.split("/")[2] for r in bench.requests]
    assert hosts == ["api.groq.com", "api.z.ai", "api.z.ai"]
    assert len(bench.consents) == 1 and "Not asked: Groq (it is at its limit)" in bench.text


def test_all_that_is_sent_can_be_seen_first(bench):
    """A backup service may take more data than the first one, and the window shows the most."""
    bench.use("groq", "gemini")
    for name, limit in (("groq", 3_000), ("gemini", 40_000)):
        bench.ai._set(f"{name}/data_limit", limit)
    monkey = bench._consent

    def allow_all(dialog):
        for box in dialog.choices.values():
            box.setChecked(True)
        return monkey(dialog)

    bench._consent = allow_all
    bench.answers.append(reply(503, None))
    bench.will_say("ok", by="gemini")
    bench.ask("Hello?")
    [dialog] = bench.consents
    first = bench.requests[0].body["messages"][-1]["content"]
    second = bench.requests[1].body["contents"][-1]["parts"][0]["text"]
    assert second in bench._consent_text(dialog) and len(first) < len(second)
    kept, shown = (json.loads(t.split("Design data:\n")[1]) for t in (first, second))
    assert set(kept["nets"]) <= set(shown["nets"])


def test_refused_services_are_offered_again_after_the_settings(bench):
    def refuse(dialog):
        bench.consents.append(dialog)
        dialog.remember.setChecked(True)
        for box in dialog.choices.values():
            box.setChecked(False)
        assert not dialog.send.isEnabled()  # there is nobody to send it to
        return NO

    bench.use("groq", "zai")
    bench._consent = refuse
    bench.ask("Hello?")
    assert "Nothing was sent" in bench.text and not bench.panel._decided
    bench.panel._decided = {k: False for k in bench.consents[0].choices}
    bench.ask("Hello?")
    assert "allowed none" in bench.text and not bench.requests
    bench.ai.changed.emit()
    assert not bench.panel._decided


def test_stop_also_stops_the_next_service(bench):
    bench.use("groq", "zai")
    go = threading.Event()

    def late():
        go.wait(5)
        return reply(503, None)

    bench.answers.append(late)
    bench.panel.input.setPlainText("Slow?")
    bench.panel.send_typed()
    while not bench.requests:
        QTest.qWait(5)
    bench.panel._send_or_stop()
    go.set()
    QTest.qWait(150)
    assert len(bench.requests) == 1


def test_limits_are_shown_while_working(bench):
    bench.use("groq", "zai")
    meter, go = bench.panel.meter, threading.Event()
    assert len(meter.rows) == 1 and meter.chip.isHidden()
    from circuitforge.ai.http import HttpResponse

    def late():
        go.wait(5)
        done = said("groq", json.dumps({"reply": "ok", "findings": [], "changes": []}))
        left = {"limit-requests": "100", "remaining-requests": "12", "reset-requests": "2h"}
        return HttpResponse(200, done.body, {f"x-ratelimit-{k}": v for k, v in left.items()})

    bench.answers.append(late)
    bench.panel.input.setPlainText("Slow?")
    bench.panel.send_typed()
    while not bench.requests:
        QTest.qWait(5)
    meter.renew()
    assert [r.candidate.provider for r in meter.rows] == ["groq", "zai"]
    assert meter.rows[0].active and "answering" in meter.rows[0].state
    assert not meter.chip.isHidden() and "Groq" in meter.chip.text()
    go.set()
    bench.wait()
    assert meter.chip.isHidden() and "12 of 100 requests today" in meter.rows[0].limits
    meter.rows[0].grab()
    again = ai_settings.AISettings(bench.w.settings, bench.ai.keys)
    assert again.candidates(Kind.CHAT)[0].gauges(again.records)[0].left == 12  # kept for the next start


# -- settings -------------------------------------------------------------------


def finish(card):
    end = time.time() + 10
    while card._job and time.time() < end:
        QTest.qWait(5)


def open_settings(bench):
    return dialogs.AISettingsDialog(bench.ai, bench.w)


def test_settings_are_kept_but_the_key_is_not_written(bench, tmp_path):
    dialog = open_settings(bench)
    card = dialog.cards["groq"]
    assert not card.switch.isChecked() and "0 of 8" in dialog.status.text()
    QTest.keyClicks(card.key, KEY)
    assert card.switch.isChecked() and "1 of 8" in dialog.status.text()  # entering a key switches it on
    card.timeout.setValue(33)
    card.limit.setValue(12_000)
    card.own.setValue(50)
    bench.answers += [
        reply(200, {"data": [{"id": "openai/gpt-oss-120b"}, {"id": "m-1"}]}),
        said("groq", '{"ok": true}'),
    ]
    card.test.click()
    finish(card)
    assert "openai/gpt-oss-120b answered" in card.status.text()
    assert "555" not in json.dumps(bench.requests[-1].body) and bench.requests[-1].timeout == 33
    assert [card.models["quick"].itemText(i) for i in range(1, 3)] == ["m-1", "openai/gpt-oss-120b"]
    card.models["quick"].setEditText("m-1")
    dialog.accept()
    ai = bench.ai
    assert ai.enabled("groq") and ai.chosen_model("groq", "strong") == "" and ai.own_limit("groq") == 50
    assert ai.connection("groq").model == "openai/gpt-oss-120b" and ai.connection("groq", "quick").model == "m-1"
    assert ai.connection("groq").key == KEY and ai.data_limit("groq") == 12_000
    assert [c.model for c in ai.candidates(Kind.CHAT)] == ["openai/gpt-oss-120b", "m-1"]
    bench.w.settings.sync()
    path = tmp_path / "copy.cforge"
    project.save(bench.w.state.project, path)
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files and not [p for p in files if KEY.encode() in p.read_bytes()]

    again = open_settings(bench).cards["groq"]
    assert again.key.text() == "" and again.remove_key.isEnabled() and "1 answer, 17 tokens" in again.usage.text()
    again.reset.click()
    again.remove_key.click()
    again.window().accept()
    assert ai.keys.get("groq") == "" and ai.usage("groq", "total") == (0, 0, 0)


def test_settings_problems(bench):
    dialog = open_settings(bench)
    ollama, groq, cloudflare = (dialog.cards[n] for n in ("ollama", "groq", "cloudflare"))
    assert not groq.test.isEnabled() and "No key" in groq.state.text()
    QTest.keyClicks(cloudflare.key, KEY)
    assert "account ID" in cloudflare.state.text() and not cloudflare.test.isEnabled()
    QTest.keyClicks(cloudflare.account, "abc")
    assert cloudflare.state.text() == "Ready"
    cloudflare.switch.setChecked(False)
    ollama.switch.setChecked(True)
    assert not ollama.key.isVisibleTo(ollama) and ollama.url.text() == "http://localhost:11434"
    bench.answers.append(NetworkError("refused"))
    ollama.test.click()
    finish(ollama)
    assert "installed and running" in ollama.status.text()
    dialog.local_only.setChecked(True)
    dialog.accept()
    assert bench.ai.enabled("ollama") and bench.ai.local_only


def test_the_provider_of_earlier_versions_stays_the_only_one(bench):
    bench.ai._set("provider", "nvidia")
    bench.ai._set("nvidia/model", "old/model")
    bench.ai.keys.set("groq", KEY)
    bench.ai.keys.set("nvidia", KEY)
    assert {c.provider for c in bench.ai.candidates(Kind.CHAT)} == {"nvidia"}
    assert bench.ai.candidates(Kind.CHAT)[0].model == "old/model"


def test_the_order_can_be_changed(bench):
    bench.use("groq", "zai")
    dialog = open_settings(bench)
    page = dialog.routing
    page._move(Kind.CHAT, 1, 0)
    page._remove(Kind.REVIEW, 0)
    dialog.accept()
    assert [c.provider for c in bench.ai.candidates(Kind.CHAT)] == ["zai", "groq"]
    assert [c.provider for c in bench.ai.candidates(Kind.REVIEW)] == ["groq"]
    dialog = open_settings(bench)
    dialog.routing._reset(Kind.CHAT)
    dialog.accept()
    assert [c.provider for c in bench.ai.candidates(Kind.CHAT)] == ["groq", "zai"]
    assert not bench.w.settings.contains("ai/route/chat")
    bench.ai.set_route(Kind.CHAT, [])
    bench.ask("Hello?")
    assert "is in the list “Questions”" in bench.text


def test_spoiled_settings_do_no_harm(bench):
    for name in ("provider", "groq/timeout", "groq/data_limit", "groq/usage/total", "local_only"):
        bench.ai._set(name, "nonsense")
    bench.ai._set("records", "nonsense")
    ai_settings.AISettings(bench.w.settings)
    assert not bench.ai.connected and bench.ai.connection("groq").timeout >= 5
    assert bench.ai.data_limit("groq") >= 2_000 and bench.ai.usage("groq", "total") == (0, 0, 0)


def test_the_panel_keeps_its_neighbours_wide_enough(bench):
    w = bench.w
    w.resize(1480, 900)
    QTest.qWait(50)
    before = w.docks["properties"].width()
    w.chat.pin(True)
    QTest.qWait(50)
    assert before < 420 and abs(w.docks["properties"].width() - before) < 60
    assert w.docks["assistant"].width() >= 300


# -- carrying out what the chat asks for ----------------------------------------


def add_zones(bench):
    from test_ai_edits import with_zones

    board = with_zones(bench.w.state.board)
    old = bench.w.state.board.objects
    bench.w.state.run("Zones", {k: board.objects.get(k) for k in [*old, *board.objects]})
    bench.w.state.check_now()


def loose(bench):
    return [z for z in bench.w.state.board.zones if z.net is None]


def test_an_order_is_carried_out_without_a_service(bench, monkeypatch):
    """The words of the user who asked for this."""
    add_zones(bench)
    shown = []
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda d: shown.append(d.chosen_steps) or bench.consent)
    bench.consent = NO
    bench.ask("remove the copper zone not connected to thr gnd")
    assert len(loose(bench)) == 3 and "Nothing was changed" in bench.text
    bench.consent = YES
    bench.ask("remove the copper zone not connected to thr gnd")
    assert not loose(bench) and len(bench.w.state.board.zones) == 2 and not bench.requests
    assert shown[1] == ["Remove 3 zones without a net on the bottom layer. Kept: zones of GND, VCC"]
    bench.ask("remove the zones without a net")
    assert "Every zone has a net" in bench.text and len(shown) == 2
    bench.w.state.undo()
    assert len(loose(bench)) == 3


def test_an_order_to_the_model_opens_the_preview(bench, monkeypatch):
    add_zones(bench)
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: YES)
    bench.use("ollama")
    bench.will_say("There is no action for that.")
    bench.will_say("I propose this.", changes=[change("remove_zone", "zone1"), change("remove_zone", "zone2")])
    bench.ask("remove the two loose copper areas on the left")
    assert len(loose(bench)) == 1 and len(bench.requests) == 2
    # A question does not open a window, but the proposal is there.
    bench.will_say("Yes.", [finding(affected_objects=["zones"])], [change("remove_zone", "no net")])
    bench.ask("Is there a zone that does nothing?")
    assert len(loose(bench)) == 1 and "not in this design" not in bench.text
    bench.follow("Preview 1 proposed change")
    bench.wait()
    assert not loose(bench)


def test_the_selection_goes_to_the_model(bench, monkeypatch):
    add_zones(bench)
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: YES)
    bench.use("ollama")
    zone = loose(bench)[1]
    bench.w.state.select([zone.id])
    bench.will_say("Gone.", changes=[change("remove_selected", "selected")])
    bench.ask("delete this")
    assert zone.id not in bench.w.state.board.objects and len(loose(bench)) == 2


# -- library parts ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "parts", "circuit"),
    (
        ("rebuild this circuit with our library components", True, False),
        ("please convert the parts to our libiraiy componetes", True, False),
        ("i want you to replace all symbols with the library ones", True, False),
        ("what is in the library?", False, False),
        ("add a 7447 from the library", False, False),
        (
            "create a schematic for bcd circuit using 7447 ic and 7 segnment and dip switch 4 bit binary input",
            False,
            True,
        ),
        ("Draw a 555 blinker circuit", False, True),
        ("create a schematic", False, False),
        ("make this circuit smaller", False, False),
        ("draw the schematic again", False, False),
        ("make the traces of the circuit wider", False, False),
        ("create the pcb layout for my circuit", False, False),
    ),
)
def test_which_messages_ask_for_library_parts_or_a_circuit(text, parts, circuit):
    assert (commands.wants_library_parts(text), commands.wants_circuit(text)) == (parts, circuit)


def test_rebuilding_with_the_library_needs_no_service(bench, monkeypatch, tmp_path):
    with monkeypatch.context() as patch:
        patch.setattr(proteus_import._Converter, "_to_library", lambda _s: None)
        bench.w.state.mark_saved()
        bench.w.state.sheet.doc.mark_saved()
        assert bench.w.import_path(bcd_file.write(tmp_path / "BCD.pdsprj"))
    monkeypatch.setattr(library_parts.LibraryPartsDialog, "exec", lambda _d: QDialog.DialogCode.Accepted)
    bench.ask("rebuild it with our library components")
    assert not foreign(bench.w.state.sheet.design) and not bench.requests
    assert "15 parts of the library took the place" in bench.text


def test_a_missing_part_is_searched_and_recommended(bench, monkeypatch):
    bench.use("groq")
    wrong = [change("add_part", "", symbol="Seven segment display", connections=["1=VCC"])]
    bench.will_say("", [], wrong)
    bench.will_say("", [], wrong)
    monkeypatch.setattr(fixing.Fixer, "preview", lambda *_a, **_k: None)
    bench.ask("add a seven segment display")
    bench.wait()
    assert "Similar parts: Display_7Segment_Anode" in bench.requests[1].body["messages"][-1]["content"]
    assert "Display 7Segment Anode" in bench.text and "SnapMagic" in bench.text
    looked = []
    monkeypatch.setattr(bench.w, "find_parts", looked.append)
    bench.panel._link(QUrl("cf:find:0"))
    assert looked == ["Seven segment display"]
    opened = []
    monkeypatch.setattr(assistant.QDesktopServices, "openUrl", lambda url: opened.append(url.toString()))
    bench.panel._link(QUrl("cf:web:0:0"))
    bench.panel._link(QUrl("cf:web:0:9"))
    assert len(opened) == 1 and opened[0].startswith("https://www.snapeda.com/")


def test_a_refusal_still_ends_with_recommendations(bench):
    bench.use("groq")
    for _ in range(2):
        bench.will_say("The library has no symbol for a DIP switch.", [], [])
    bench.ask("add a dip switch for the input")
    bench.wait()
    assert "Switch DIP 04" in bench.text


def test_a_real_part_is_added_from_the_collection():
    sheet = Schematic()
    found = plan([Change("add_part", "", symbol="7447", connections=("A=IN_A", "a=SEG_A", "16=VCC"))], Board(), sheet)
    (part,) = Schematic(found.sheet).parts
    nets = {n.name: {r.label for r in n.pins} for n in build_netlist(Schematic(found.sheet)).nets}
    assert part.symbol.name == "74LS47" and not found.steps[0].problem
    assert nets["IN_A"] == {"U1.7"} and nets["SEG_A"] == {"U1.13"} and nets["VCC"] == {"U1.16"}


def test_the_assistant_can_exchange_parts(tmp_path, monkeypatch):
    monkeypatch.setattr(proteus_import._Converter, "_to_library", lambda _s: None)
    sheet = proteus_import.load(bcd_file.write(tmp_path / "BCD.pdsprj")).project.schematic
    every = plan([Change("use_library_parts", "all")], Board(), sheet)
    assert not every.steps[0].problem and "74LS47 for U1" in every.steps[0].text and not every.new
    assert not foreign(every.sheet_after)
    one = plan([Change("use_library_parts", "U1", value="LM358")], Board(), sheet)
    assert "cannot take the place" in one.steps[0].problem
    unknown = plan([Change("use_library_parts", "U1", value="seven segment display")], Board(), sheet)
    assert "Similar parts" in unknown.steps[0].problem
