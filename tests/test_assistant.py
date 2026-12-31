"""The assistant panel with simulated AI services, used like a person would."""

from __future__ import annotations

import json
import threading
import time
from dataclasses import replace

import pytest
from PySide6.QtCore import Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog
from test_ai import KEY, change, finding, reply, said
from test_ui import app, ui  # noqa: F401

from circuitforge.ai import keys, providers
from circuitforge.ai.answers import Change
from circuitforge.ai.http import NetworkError
from circuitforge.core import pacing, project
from circuitforge.core.checks import Severity
from circuitforge.core.model import Trace
from circuitforge.core.sheet_edits import disconnect_pin
from circuitforge.ui import ai_dialogs, ai_settings, assistant, fixing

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

    def use(self, provider="groq", local_only=False):
        self.ai._set(f"{provider}/model", "model-1")
        if providers.PROVIDERS[provider].info.needs_key:
            self.ai.keys.set(provider, KEY)
        self.provider = provider
        self.ai.choose(provider, local_only)

    def will_say(self, text="", findings=(), changes=()):
        body = {"reply": text, "findings": list(findings), "changes": list(changes)}
        self.answers.append(said(self.provider, json.dumps(body)))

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
        block = self.panel.view.document().begin()
        while block.isValid():
            it = block.begin()
            while not it.atEnd():
                piece = it.fragment()
                if piece.charFormat().isAnchor() and piece.charFormat().anchorHref() and words in piece.text():
                    self.panel.view.anchorClicked.emit(QUrl(piece.charFormat().anchorHref()))
                    return
                it += 1
            block = block.next()
        raise AssertionError(f"no link {words}")


@pytest.fixture
def bench(ui, monkeypatch):  # noqa: F811
    monkeypatch.setattr(keys, "_system_ring", lambda: None)
    providers._formats.clear()
    return Bench(ui, monkeypatch)


def test_the_version_2_workflow(bench, monkeypatch):
    """Ask for a review, look at the data, read the findings, preview the changes, apply, undo."""
    w, state = bench.w, bench.w.state
    bench.use()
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
    assert w.docks["assistant"].isVisible()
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
        "AI can be wrong",
        "0 errors",
    ):
        assert words in bench.text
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
    bench.use()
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
    bench.use()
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
    bench.use()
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
    item = next(
        i for i in range(messages.tree.topLevelItemCount()) if "TIMING" in messages.tree.topLevelItem(i).text(1)
    )
    messages.tree.setCurrentItem(messages.tree.topLevelItem(item))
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
    bench.use()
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
    bench.use()
    bench.answers.append(reply(429, None, retry_after="0.2"))
    bench.will_say("After the pause.")
    bench.ask("Hello?")
    assert "After the pause" in bench.text and len(bench.requests) == 2


def test_a_service_that_takes_less_gets_less(bench):
    bench.use()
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
    bench.use()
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
    bench.use()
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
    bench.use()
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
    bench.use()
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
    monkeypatch.setattr("circuitforge.ui.ai_settings.QDesktopServices.openUrl", lambda url: opened.append(url))
    bench.use()
    nasty = '<img src="http://evil/x.png"><a href="cf:changes:0">click</a> <script>x</script>'
    bench.will_say(nasty, [finding(issue_type=nasty, affected_objects=[nasty], explanation=nasty)])
    bench.ask(nasty)
    html = bench.panel.view.toHtml()
    assert "<img" not in html and 'href="http' not in html and 'href="cf:changes' not in html
    assert nasty in bench.text
    for link in ("http://evil/", "file:///etc/passwd", "cf:show:999", "cf:changes:0", "cf:show:-1", "cf:x"):
        bench.panel.view.anchorClicked.emit(QUrl(link))
    assert not opened


def test_the_data_choice(bench):
    bench.use()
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
    bench.use()
    for text in ("First?", "Second?"):
        bench.will_say(f"Re {text}")
        bench.ask(text)
    assert [m["content"] for m in bench.requests[1].body["messages"][1:3]] == ["First?", "Re First?"]
    bench.panel.clear_button.click()
    assert "First?" not in bench.text and "Examples" in bench.text
    bench.will_say("ok")
    bench.ask("Third?")
    assert len(bench.requests[2].body["messages"]) == 2


# -- settings -------------------------------------------------------------------


def field(dialog, name):
    return dialog.findChild(ai_dialogs.QWidget, name)


def finish(dialog):
    end = time.time() + 10
    while dialog._job and time.time() < end:
        QTest.qWait(5)


def test_settings_are_kept_but_the_key_is_not_written(bench, tmp_path):
    dialog = ai_settings.AISettingsDialog(bench.ai, bench.w)
    assert dialog.box.isHidden()
    dialog.provider.setCurrentText("Groq")
    dialog.provider.activated.emit(dialog.provider.currentIndex())
    QTest.keyClicks(field(dialog, "key"), KEY)
    field(dialog, "timeout").setValue(33)
    field(dialog, "limit").setValue(12_000)
    bench.answers.append(reply(200, {"data": [{"id": "m-2"}, {"id": "m-1"}]}))
    field(dialog, "model").setEditText("m-1")
    dialog.load.click()
    finish(dialog)
    assert [dialog.model.itemText(i) for i in range(dialog.model.count())] == ["m-1", "m-2"]
    assert dialog.model.currentText() == "m-1"
    bench.answers.append(said("groq", '{"ok": true}'))
    dialog.test.click()
    finish(dialog)
    assert "m-1 answered" in dialog.status.text()
    assert "555" not in json.dumps(bench.requests[-1].body) and bench.requests[-1].timeout == 33
    dialog.accept()
    assert bench.ai.provider == "groq" and bench.ai.connection("groq").model == "m-1"
    assert bench.ai.connection("groq").key == KEY and bench.ai.data_limit("groq") == 12_000
    bench.w.settings.sync()
    path = tmp_path / "copy.cforge"
    project.save(bench.w.state.project, path)
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert files and not [p for p in files if KEY.encode() in p.read_bytes()]

    again = ai_settings.AISettingsDialog(bench.ai, bench.w)
    assert again.key.text() == "" and again.remove_key.isEnabled() and "1 request, 17 tokens" in again.usage.text()
    again.reset.click()
    again.remove_key.click()
    again.accept()
    assert bench.ai.keys.get("groq") == "" and bench.ai.usage("groq", "total") == (0, 0, 0)


def test_settings_problems(bench):
    dialog = ai_settings.AISettingsDialog(bench.ai, bench.w)
    dialog.provider.setCurrentText("Groq")
    dialog.provider.activated.emit(dialog.provider.currentIndex())
    dialog.test.click()
    assert "Choose a model" in dialog.status.text()
    dialog.load.click()
    finish(dialog)
    assert "needs an API key" in dialog.status.text() and not bench.requests
    dialog.local_only.setChecked(True)
    dialog.accept()
    assert "another computer" in dialog.status.text() and bench.ai.provider == ""
    dialog.provider.setCurrentText("Ollama (on this computer)")
    dialog.provider.activated.emit(dialog.provider.currentIndex())
    assert dialog.key_row.isHidden() and dialog.url.text() == "http://localhost:11434"
    dialog.accept()
    assert bench.ai.provider == "ollama" and bench.ai.local_only


def test_spoiled_settings_do_no_harm(bench):
    for name in ("provider", "groq/timeout", "groq/data_limit", "groq/usage/total", "local_only"):
        bench.ai._set(name, "nonsense")
    assert bench.ai.provider == "" and bench.ai.connection("groq").timeout >= 5
    assert bench.ai.data_limit("groq") >= 2_000 and bench.ai.usage("groq", "total") == (0, 0, 0)


def test_the_panel_keeps_its_neighbours_wide_enough(bench):
    w = bench.w
    w.resize(1480, 900)
    QTest.qWait(50)
    before = w.docks["properties"].width()
    w.show_assistant()
    QTest.qWait(50)
    assert before < 420 and abs(w.docks["properties"].width() - before) < 60
    assert w.docks["assistant"].width() >= 300
