"""Tasks in several steps and what the assistant remembers, used in the window like a person would."""

from __future__ import annotations

import json
import threading

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QDialog
from test_agent import needs_engine, turn, value
from test_ai import change, reply, said
from test_assistant import CTRL, NO, YES, K, bench  # noqa: F401
from test_ui import app, ui  # noqa: F401

from circuitforge.ui import assistant, fixing


def say(bench, *turns):  # noqa: F811
    for t in turns:
        bench.answers.append(said(bench.provider, json.dumps(t)) if isinstance(t, dict) else t)


def sent(bench, number=-1):  # noqa: F811
    return bench.requests[number].body["messages"][-1]["content"]


@needs_engine
def test_the_version_2_7_workflow(bench, monkeypatch):  # noqa: F811
    """Give a goal, watch the steps, see the changes before they are made, apply, undo, and keep a rule."""
    state = bench.w.state
    bench.use("groq")
    say(
        bench,
        turn("simulate", "See how fast it blinks.", target="tran", settings=["duration=10", "show=OUT"], done=0),
        turn("calculate", "Check the resistor.", target="led", settings=["supply=9"]),
        turn(
            "change",
            "Smaller capacitor.",
            changes=[change("set_value", "C1", value="4.7u"), change("set_value", "R3", value="1k")],
        ),
        turn("finish", "It blinks **twice** as fast.", done=2, remember=["Prefer capacitors below 5 µF"]),
    )
    before = dict(state.sheet.design.objects)

    def approve(dialog):
        assert state.sheet.design.objects == before
        assert "Change the value of C1" in dialog.list.item(0).text()
        dialog.list.item(1).setCheckState(Qt.CheckState.Unchecked)
        return YES

    monkeypatch.setattr(fixing.ProposalDialog, "exec", approve)
    bench.ask("Make the LED blink faster and check it with a simulation")

    [dialog] = bench.consents
    assert all(m["content"] in bench._consent_text(dialog) for m in bench.requests[0].body["messages"])
    assert "up to 15 steps" in " ".join(label.text() for label in dialog.findChildren(assistant.QLabel))
    for words in ("✓ Try", "✓ Check", "Simulated", "See how fast", "frequency", "Calculated", "Tried on a copy",
                  "It blinks twice as fast.", "come from the program", "1 change applied"):  # fmt: skip
        assert words in bench.text, words
    assert value(state.sheet.design, "C1") == "4.7u" and value(state.sheet.design, "R3") != "1k"
    assert bench.ai.usage("groq", "total")[0] == 4
    assert not bench.ai.notes  # only when the user agrees
    bench.follow("Remember this")
    assert bench.ai.notes == ["Prefer capacitors below 5 µF"]
    state.sheet.undo()
    assert value(state.sheet.design, "C1") != "4.7u"

    # The next question carries the rule, and what became of the proposal.
    bench.will_say(
        "Yes.",
    )
    bench.ask("Is it fine now?")
    texts = [m["content"] for m in bench.requests[-1].body["messages"]]
    assert "- Prefer capacitors below 5 µF" in texts[-1]
    assert any("The user did not want: Change the value of R3" in t for t in texts)


def test_a_question_waits_for_the_answer(bench, monkeypatch):  # noqa: F811
    bench.use("groq")
    bench.panel.input.setPlainText("Size the supply traces")
    say(bench, turn("ask", "How many amperes?"))
    QTest.keyClick(bench.panel.input, K.Key_Return, CTRL)
    bench.wait()
    assert "How many amperes?" in bench.text and bench.panel.worker.waiting
    say(bench, turn("calculate", target="trace-width", settings=["current=2"]), turn("finish", "0.78 mm."))
    bench.ask("2 A")
    assert "The user answered: 2 A" in sent(bench, 1) and "Least width" in bench.text and "0.78 mm." in bench.text
    assert not bench.panel.worker.waiting and "Preview" not in bench.text

    # An edit in between makes what was found out of date.
    say(bench, turn("change", changes=[change("set_value", "R3", value="1k")]), turn("ask", "Really?"))
    bench.panel.input.setPlainText("Change R3")
    bench.panel.work_typed()
    bench.wait()
    bench.w.state.sheet.run("Edit", {s.id: None for s in bench.w.state.sheet.design.parts if s.ref == "C1"})
    say(bench, turn("finish", "Then not."))
    bench.ask("yes")
    assert "starts again" in bench.text and "You asked: Really?" in sent(bench)
    assert "You used change" not in sent(bench)


def test_stop_offers_what_was_tried(bench, monkeypatch):  # noqa: F811
    bench.use("groq")
    waiting, go = threading.Event(), threading.Event()

    def slow():
        waiting.set()
        go.wait(20)
        return said("groq", json.dumps(turn("finish", "Too late.")))

    say(bench, turn("change", changes=[change("set_value", "R3", value="1k")]), slow)
    bench.panel.input.setPlainText("Try things until it works")
    bench.panel.work_typed()
    while not waiting.is_set() or "Tried on a copy" not in bench.text:
        QTest.qWait(5)
    QTest.mouseClick(bench.panel.send_button, Qt.MouseButton.LeftButton)
    go.set()
    QTest.qWait(50)
    assert "Stopped" in bench.text and "Too late" not in bench.text and not bench.panel.busy
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: YES)
    bench.follow("Preview 1 proposed change")
    bench.wait()
    assert value(bench.w.state.sheet.design, "R3") == "1k"


def test_trouble_can_be_continued_or_ended(bench):  # noqa: F811
    bench.use("groq")
    limit = reply(429, None, retry_after="600")
    say(bench, turn("calculate", target="led"), limit)
    bench.panel.input.setPlainText("Find a resistor")
    bench.panel.work_typed()
    bench.wait()
    assert "reached the limit" in bench.text
    say(bench, turn("finish", "470 Ω."))
    bench.follow("Go on")
    bench.wait()
    assert "470 Ω." in bench.text and "You used calculate: led" in sent(bench)
    say(bench, turn("ask", "Why?"))
    bench.panel.input.setPlainText("Find another")
    bench.panel.work_typed()
    bench.wait()
    bench.follow("End the task")
    assert "The task was ended." in bench.text and not bench.panel.worker.waiting


def test_nothing_starts_without_text_service_or_consent(bench):  # noqa: F811
    QTest.mouseClick(bench.panel.quick["task"], Qt.MouseButton.LeftButton)
    assert "Type a task first" in bench.text
    bench.panel.input.setPlainText("Find a resistor")
    bench.panel.work_typed()
    assert "No AI service is connected" in bench.text
    bench.use("groq")
    bench.consent = NO
    bench.panel.work_typed()
    assert "Nothing was sent" in bench.text and not bench.requests
    assert bench.panel.input.toPlainText() == "Find a resistor"


def test_a_new_project_ends_the_task(bench):  # noqa: F811
    bench.use("groq")
    say(bench, turn("ask", "Why?"))
    bench.panel.input.setPlainText("Find a resistor")
    bench.panel.work_typed()
    bench.wait()
    bench.w.open_example()
    assert not bench.panel.worker.waiting


def test_rules_are_kept_changed_and_deleted(bench, monkeypatch):  # noqa: F811
    bench.ask("Remember: use 0805 resistors")  # needs no service
    bench.ask("remember that use 0805 resistors")
    assert bench.ai.notes == ["Use 0805 resistors"] and "remembered already" in bench.text and not bench.requests

    def edit(dialog):
        assert dialog.notes == ["Use 0805 resistors"]
        dialog.text.setPlainText("x" * 201)
        assert not dialog.save.isEnabled()
        dialog.text.setPlainText("\n".join(map(str, range(41))))
        assert not dialog.save.isEnabled()
        dialog.text.setPlainText("Use 0603 resistors\n\nNo vias under parts")
        assert dialog.save.isEnabled()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(assistant.NotesDialog, "exec", edit)
    bench.follow("What the assistant remembers")
    assert bench.ai.notes == ["Use 0603 resistors", "No vias under parts"]
    monkeypatch.setattr(assistant.NotesDialog, "exec", lambda d: d.text.clear() or QDialog.DialogCode.Accepted)
    bench.w.actions_["ai_notes"].trigger()
    assert bench.ai.notes == []
    bench.ai._set("notes", "{broken")
    assert bench.ai.notes == []


@pytest.mark.parametrize("answer", [YES, NO])
def test_a_preview_that_was_refused_is_known(bench, monkeypatch, answer):  # noqa: F811
    bench.use("groq")
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: answer)
    bench.will_say("Here.", changes=[change("set_value", "R3", value="1k")])
    bench.ask("Set R3 to 1k")
    said_ = bench.panel.history[-1].answer
    assert ("The user applied: Change the value of R3" if answer is YES else "did not apply") in said_
