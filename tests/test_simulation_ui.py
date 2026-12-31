"""The simulation panel, the plot, the calculators window and the board suggestions, used like a person would."""

from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog
from test_ui import app, ui  # noqa: F401

from circuitforge.core import sheet_ops
from circuitforge.core.arrange import connection_length
from circuitforge.core.simulation import Analysis
from circuitforge.core.units import mm
from circuitforge.sim.engine import find_engine
from circuitforge.ui import fixing
from circuitforge.ui.sim_panel import ENGINE_SETTING, ModelsDialog

needs_engine = pytest.mark.skipif(find_engine() is None, reason="ngspice is not installed")


def wait(done, seconds=30.0):
    end = time.monotonic() + seconds
    while not done():
        assert time.monotonic() < end, "took too long"
        QApplication.processEvents()
        time.sleep(0.005)
    QApplication.processEvents()


@pytest.fixture
def window(ui):  # noqa: F811
    return ui.w


@pytest.fixture
def panel(window):
    window.resize(1400, 900)
    window.open_example()
    window.show_simulation()
    wait(lambda: window.simulation._deck is not None)
    return window.simulation


def run(panel):
    panel.run_button.click()
    assert panel._job is not None, panel.status.text()
    wait(lambda: panel._job is None)


def names(panel):
    return [panel.legend.item(r, 0).text() for r in range(panel.legend.rowCount())]


def part(window, ref):
    return next(s for s in window.state.sheet.design.parts if s.ref == ref)


def click(canvas, at):
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=canvas.view.to_screen(at).toPoint())


@needs_engine
def test_the_example_blinks_about_once_a_second(panel):
    run(panel)
    assert names(panel) == ["OUT", "TIMING"]
    assert panel.legend.item(0, 4).text().startswith("1.0") and panel.legend.item(0, 4).text().endswith(" Hz")
    assert "assumption" in panel.status.text()
    plot = panel.plot
    assert [p.title for p in plot.panes] == ["Voltage"] and plot.whole == pytest.approx((0, 5), abs=1e-6)
    picture = plot.grab().toImage()
    blue = plot.color(0)
    assert any(picture.pixelColor(x, y) == blue for x in range(80, 200, 3) for y in range(picture.height()))


@needs_engine
def test_probes_are_picked_on_the_schematic(panel, window):
    run(panel)
    window.actions_["sheet_probe"].trigger()
    canvas = window.sheet.canvas
    canvas.zoom_fit()
    assert canvas.tool.name == "probe"
    r3 = part(window, "R3")
    click(canvas, r3.position)  # its body: a current, shown without calculating again
    wait(lambda: names(panel) == ["OUT", "TIMING", "I(R3)"])
    assert [p.unit for p in panel.plot.panes] == ["V", "A"]
    high = panel.results.curve(panel.sim.probes[-1])
    assert max(abs(v) for v in high.y) == pytest.approx(11.8e-3, rel=0.05)
    assert panel._current() and len(canvas.probe_marks) == 3
    color = panel._slot(panel.sim.probes[1])
    out = part(window, "U1")
    pin = next(p for p in out.symbol.pins if p.number == "3")
    click(canvas, out.pin_position(pin))  # the net of a probe that is there already: it goes
    wait(lambda: names(panel) == ["TIMING", "I(R3)"])
    assert panel._slot(panel.sim.probes[0]) == color, "a curve keeps its colour"
    window.active.undo()
    assert len(panel.sim.probes) == 3
    before = panel.sim.probes
    click(canvas, (mm(500), mm(500)))
    assert panel.sim.probes == before
    window.show_workspace("pcb")
    assert window.docks["simulation"].isHidden() and not canvas.probe_marks


@needs_engine
def test_settings_are_edited_and_undone(panel, window):
    edit = panel.edits["duration"]
    edit.setText("2s")
    edit.editingFinished.emit()
    assert panel.sim.duration == 2
    edit.setText("soon")
    edit.editingFinished.emit()
    assert panel.sim.duration == 2 and "not a value" in window.hint.text()
    wait(lambda: edit.text() == "2 s")
    window.active.undo()
    assert panel.sim.duration == 5
    panel.power_on.click()
    assert not panel.sim.power_on


@needs_engine
def test_supplies_can_be_set(panel):
    wait(lambda: panel.supplies.rowCount() == 1)
    assert [panel.supplies.item(0, c).text() for c in range(3)] == ["VCC", "9 V", "from J1"]
    panel.supplies.item(0, 1).setText("5V")
    assert panel.sim.supplies == (("VCC", 5.0),)
    wait(lambda: panel.supplies.item(0, 2).text() == "you set it")
    run(panel)
    assert 3 < max(panel.results.curve(panel.sim.probes[0]).y) < 4  # about 1.5 V below the supply
    panel.supplies.item(0, 1).setText("lots")
    assert panel.sim.supplies == (("VCC", 5.0),)
    wait(lambda: panel.supplies.item(0, 1).text() == "5 V")
    panel.supplies.item(0, 1).setText("")
    assert panel.sim.supplies == ()


@needs_engine
def test_other_analyses(panel, window):
    panel.analysis.picked.emit(Analysis.AC)
    run(panel)
    assert panel.results is None and "steady state" in panel.status.text()  # an oscillator has none to start from
    # Without the timer, the rest is a circuit that has one.
    panel._set_property(part(window, "U1").id, "Simulation model", "Left out")
    panel.analysis.picked.emit(Analysis.DC)
    wait(lambda: panel.sources[Analysis.DC].count() == 1)
    run(panel)
    assert panel.status.property("role") == "muted", panel.status.text()
    assert panel.plot.x_unit == "V"
    panel.analysis.picked.emit(Analysis.AC)
    run(panel)
    assert [p.unit for p in panel.plot.panes] == ["dB", "°"], panel.status.text()


@needs_engine
def test_operating_point_fills_the_tables(panel, window):
    timer = part(window, "U1")
    panel._set_property(timer.id, "Simulation model", "Left out")
    panel._change(analysis=Analysis.OP)
    run(panel)
    assert panel.tabs.currentIndex() == 1
    volts = {panel.nets.item(r, 0).text(): panel.nets.item(r, 1).text() for r in range(panel.nets.rowCount())}
    assert volts["VCC"] == "9 V" and volts["GND"] == "0 V"
    text = panel.values_csv()
    assert text.startswith("Net,Voltage (V)\n") and "VCC,9.0" in text


@needs_engine
def test_a_missing_model_is_said_and_can_be_added(panel, window, monkeypatch):
    diode = part(window, "D1")
    panel._set_property(diode.id, "Simulation model", "SUPERLED")
    panel.refresh()
    assert "SUPERLED" in panel.status.text() and panel.status.property("role") == "error"
    panel.run_button.click()
    assert panel._job is None, "nothing is calculated, and nothing is made up"

    def fill(dialog):
        dialog.edit.setPlainText(".model SUPERLED D(Is=1e-20 N=2 Rs=3)")
        assert "1 model: SUPERLED" in dialog.found.text()
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(ModelsDialog, "exec", fill)
    panel.edit_models()
    run(panel)
    assert panel.results, panel.status.text()
    assert panel.results.deck.used["D1"] == "model SUPERLED"


def test_models_dialog_refuses_commands(window, tmp_path):
    dialog = ModelsDialog("", window)
    file = tmp_path / "part.lib"
    file.write_text(".model X D(Is=1n)\n.control\nshell calc\n.endc\n")
    dialog.add_file(file)
    ok = dialog.buttons.button(dialog.buttons.StandardButton.Ok)
    assert not ok.isEnabled() and dialog.found.property("role") == "error"
    file.write_bytes(b"\xff\xfe" + ".model Y D(Is=1n)".encode("utf-16-le"))
    dialog.edit.clear()
    dialog.add_file(file)
    assert ok.isEnabled() and "Y" in dialog.found.text()


def test_without_an_engine_it_says_what_to_do(panel, monkeypatch):
    monkeypatch.setattr("circuitforge.ui.sim_panel.find_engine", lambda _chosen="": None)
    panel.refresh()
    panel.run_button.click()
    assert panel._job is None and "ngspice was not found" in panel.status.text()


def test_a_wrong_engine_choice_falls_back(panel, tmp_path):
    panel.settings.setValue(ENGINE_SETTING, str(tmp_path / "gone"))
    assert panel.engine_path() == find_engine()


@needs_engine
def test_stop_and_a_new_project_leave_nothing_running(panel, window):
    panel._change(duration=5000.0, step=0.03)
    panel.run_button.click()
    assert panel.run_button.text() == "Stop"
    panel.run_button.click()
    assert panel._job is None and panel.status.text() == "Stopped" and panel.run_button.text() == "Run"
    window.state.mark_saved()
    window.open_example()
    QApplication.processEvents()
    assert panel.results is None and not panel.plot.panes


@needs_engine
def test_results_tell_when_they_are_old(panel, window):
    run(panel)
    panel._set_property(part(window, "R3").id, "Maker", "Someone")
    panel.refresh()
    assert "changed since" not in panel.status.text()
    sheet = window.state.sheet
    sheet.run("Value", lambda: sheet_ops.set_value(sheet.design, part(window, "R3").id, "1k"))
    panel.refresh()
    assert "changed since" in panel.status.text()


@needs_engine
def test_values_picture_and_report(panel, window, tmp_path, monkeypatch):
    run(panel)
    rows = panel.values_csv().splitlines()
    assert rows[0] == "Time (s),OUT (V),TIMING (V)" and len(rows) == len(panel.results.x) + 1
    target = tmp_path / "a.png"
    monkeypatch.setattr(QFileDialog, "getSaveFileName", lambda *_a: (str(target), ""))
    panel.save_picture()
    assert not QImage(str(target)).isNull()
    target = tmp_path / "a.csv"
    panel.save_values()
    assert target.read_text(encoding="utf-8-sig").startswith("Time (s)")
    text = panel.report()
    assert "OUT: low" in text and "frequency 1.0" in text and "Assumptions" in text
    asked = []
    monkeypatch.setattr(window.assistant, "_ask", lambda _task, question, _scope: asked.append(question))
    panel.explain_button.click()
    assert text in asked[0]


@needs_engine
def test_the_plot_zooms_and_measures(panel):
    run(panel)
    plot = panel.plot
    y = plot.height() // 2

    def at(value):
        return QPoint(round(plot._to_x(value)), y)

    QTest.mouseClick(plot, Qt.MouseButton.LeftButton, pos=at(1))
    assert plot.marker == pytest.approx(1, abs=0.02)
    QTest.mouseMove(plot, at(3))
    plot.at = 3.0
    rows = plot._readings()
    assert rows[1][1] == "From the marker" and rows[1][2].startswith(("2 s", "2.00", "1.99"))
    assert not plot.grab().isNull()
    QTest.mousePress(plot, Qt.MouseButton.LeftButton, pos=at(1))
    QTest.mouseMove(plot, at(2))
    QTest.mouseRelease(plot, Qt.MouseButton.LeftButton, pos=at(2))
    assert plot.view == pytest.approx((1, 2), abs=0.03)
    QTest.mouseDClick(plot, Qt.MouseButton.LeftButton, pos=QPoint(200, y))
    assert plot.view == plot.whole


# -- calculators ---------------------------------------------------------------


def test_calculators_answer_while_typing(window):
    window.show_calculators()
    calc = window._calculators
    page = calc.pages["led"]
    calc.open("led")
    page.set_value("supply", "12")
    good = page.main()
    assert good and "Resistor" in page.text()
    page.set_value("supply", "nonsense")
    assert page.main() is None and "Supply" in page.problem.text() and page.problem.isVisibleTo(page)
    page.set_value("supply", "12V")
    assert page.main() == good and not page.problem.isVisibleTo(page)


def test_calculators_work_with_the_board(window):
    window.open_example()
    window.show_calculators()
    calc = window._calculators
    calc.pages["trace-width"].set_value("current", "3")
    calc._use_width()
    assert window.state.trace_width == 1_380_000
    trace = next(t for t in window.state.board.traces if window.state.board.net_name(t.net) == "OUT")
    window.show_workspace("pcb")
    window.state.select({trace.id})
    calc._take_net()
    assert float(calc.pages["voltage-drop"].inputs["width"].text()) == 0.4
    calc.open("supplies")
    QApplication.processEvents()
    table = calc.supplies.table
    assert table.item(0, 0).text() == "U1.8" and "C3 100n" in table.item(0, 2).text()
    calc.supplies._show(0, 0)
    assert window.active is window.sheet and window.state.sheet.selection


# -- suggestions for the board -------------------------------------------------


def accept(monkeypatch, answer=QDialog.DialogCode.Accepted):
    seen = []

    def look(dialog):
        seen.append([s.text for s in dialog.plan.steps])
        return answer

    monkeypatch.setattr(fixing.ProposalDialog, "exec", look)
    return seen


def test_arrange_parts_from_the_menu(window, monkeypatch):
    window.open_example()
    seen = accept(monkeypatch)
    board = window.state.board
    before = connection_length(board)
    places = {c.id: c.position for c in board.components}
    window.actions_["arrange"].trigger()
    wait(lambda: not window.fixer.busy, 60)
    assert seen and seen[0][0].startswith("Move 8 parts")
    assert connection_length(board) < before and window.state.doc.undo_label == "Arrange parts"
    assert not window.state.conn.rats and not window.state.issues
    for ref in ("J1", "H1"):
        comp = next(c for c in board.components if c.ref == ref)
        assert comp.position == places[comp.id]
    window.active.undo()
    assert {c.id: c.position for c in board.components} == places


def test_tidy_traces_and_nothing_to_do(window, monkeypatch):
    window.open_example()
    seen = accept(monkeypatch)
    window.actions_["tidy"].trigger()
    wait(lambda: not window.fixer.busy, 60)
    assert "instead of" in seen[0][0] and not window.state.issues
    window.actions_["route_missing"].trigger()
    wait(lambda: not window.fixer.busy, 60)
    assert len(seen) == 1 and window.hint.text(), "nothing is missing, so it only says so"


def test_refused_suggestions_change_nothing(window, monkeypatch):
    window.open_example()
    accept(monkeypatch, QDialog.DialogCode.Rejected)
    revision = window.state.board.revision
    window.actions_["tidy"].trigger()
    wait(lambda: not window.fixer.busy, 60)
    assert window.state.board.revision == revision
