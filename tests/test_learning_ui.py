"""The assistant learns from what the user does with its proposals, used in the window like a person would."""

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog
from test_agent import turn
from test_ai import change
from test_assistant import NO, YES, bench  # noqa: F401
from test_task_ui import say, sent
from test_ui import app, ui  # noqa: F401

from circuitforge.core import sheet_ops
from circuitforge.ui import assistant, fixing

RULE = "For the symbol Resistor, use the footprint R_1206"


@pytest.fixture
def yes(monkeypatch):
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: YES)


def set_footprint(bench, ref, name):  # noqa: F811
    sheet = bench.w.state.sheet
    ids = [s.id for s in sheet.design.parts if s.ref == ref]
    assert sheet.run("Change footprint", sheet_ops.set_footprint(sheet.design, ids, name))


def propose(bench, *changes, text="Change it"):  # noqa: F811
    bench.will_say("Here.", changes=list(changes))
    bench.ask(text)


def correct_twice(bench):  # noqa: F811
    bench.use("groq")
    for ref in ("R1", "R2"):
        propose(bench, change("set_footprint", ref, value="R_0603"), text=f"Change the footprint of {ref}")
        set_footprint(bench, ref, "R_1206")


def test_it_learns_a_habit_and_uses_it(bench, yes, monkeypatch):  # noqa: F811
    correct_twice(bench)
    # After the first correction it offers the rule, and tells the model what happened.
    assert f"For later tasks: “{RULE}”" in bench.text and RULE not in sent(bench)
    assert "changed this by hand: footprint Resistor from R_0603 to R_1206" in str(bench.requests[-1].body["messages"])
    bench.will_say("Yes.")
    bench.ask("Is it fine now?")
    assert f"Learned from what you did: “{RULE}.”" in bench.text
    assert f"- Learned: {RULE}" in sent(bench) and "The other lines" in sent(bench)
    # A task in steps gets it as well.
    say(bench, turn("finish", "Done."))
    bench.panel.input.setPlainText("Add a resistor")
    bench.panel.work_typed()
    bench.wait()
    assert f"- Learned: {RULE}" in sent(bench)

    # It is kept for other projects and after a restart, and can be switched off and deleted.
    bench.w.state.mark_saved()
    bench.w.open_example()
    bench.ai._experience = None
    assert bench.ai.guidance() == [f"Learned: {RULE}"]

    def untick(dialog):
        item = dialog.list.item(0)
        assert item.text() == f"{RULE}\nYou changed it to this twice" and "2 changed later" in dialog.summary.text()
        item.setCheckState(Qt.CheckState.Unchecked)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(assistant.NotesDialog, "exec", untick)
    bench.panel.edit_notes()
    assert bench.ai.guidance() == [] and bench.ai.experience.lessons()

    def forget(dialog):
        assert dialog.list.item(0).checkState() == Qt.CheckState.Unchecked and not dialog.forget.isEnabled()
        dialog.list.item(0).setSelected(True)
        dialog.forget.click()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(assistant.NotesDialog, "exec", forget)
    bench.panel.edit_notes()
    bench.ai._experience = None
    assert not bench.ai.experience.lessons()


def test_nothing_is_forgotten_by_cancel(bench, yes, monkeypatch):  # noqa: F811
    correct_twice(bench)
    monkeypatch.setattr(assistant.NotesDialog, "exec", lambda d: d.clear.click() or QDialog.DialogCode.Rejected)
    bench.panel.edit_notes()
    assert bench.ai.experience.lessons()
    monkeypatch.setattr(assistant.NotesDialog, "exec", lambda d: d.clear.click() or QDialog.DialogCode.Accepted)
    bench.panel.edit_notes()
    assert not bench.ai.experience.records and bench.ai.guidance() == []
    # What was watched before does not come back.
    bench.panel.learner.look_back()
    assert not bench.ai.experience.records


def test_the_rule_of_the_user_comes_first(bench, yes):  # noqa: F811
    correct_twice(bench)
    bench.follow("Remember this")
    assert bench.ai.guidance() == [RULE]  # not twice


def test_without_learning(bench, yes, monkeypatch):  # noqa: F811
    def switch(on):
        def exec_(dialog):
            dialog.learning.setChecked(on)
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(assistant.NotesDialog, "exec", exec_)
        bench.panel.edit_notes()

    switch(False)
    correct_twice(bench)
    bench.panel.learner.look_back()
    assert not bench.ai.experience.records and "Learned" not in bench.text
    switch(True)
    assert bench.ai.learning


def test_undone_and_refused_proposals_count(bench, yes, monkeypatch):  # noqa: F811
    bench.use("groq")
    propose(bench, change("set_value", "R3", value="1k"), text="Change the value of R3")
    bench.w.state.sheet.undo()
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: NO)
    propose(bench, change("set_value", "R1", value="1k"), text="Change the value of R1")
    assert "the user undid the changes (set_value)" in str(bench.requests[-1].body["messages"])
    assert "1 undone, 1 left out" in bench.ai.experience.summary()
    # Looking at the same proposal again and applying it replaces what was known.
    monkeypatch.setattr(fixing.ProposalDialog, "exec", lambda _d: YES)
    bench.follow("Preview 1 proposed change")
    bench.wait()
    assert sum(len(r.fates) for r in bench.ai.experience.records) == 2


def test_an_order_of_the_user_teaches_nothing(bench, yes):  # noqa: F811
    bench.ask("Delete the GND zone")
    assert not bench.requests and not bench.w.state.board.zones and not bench.ai.experience.records


def test_mistakes_of_the_model_are_told(bench, yes):  # noqa: F811
    bench.use("groq")
    for _ in range(2):
        for _ in range(2):  # it is asked once more, with what went wrong
            bench.will_say("Here.", changes=[change("set_footprint", "R1", value="Nonsense")])
        bench.ask("Change the footprint of R1")
    bench.will_say("Yes.")
    bench.ask("Is it fine now?")
    assert "- Learned: set_footprint was not possible several times: Footprint … is not in the library" in sent(bench)
