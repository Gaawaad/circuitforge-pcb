"""The window and its panels keep their sizes when the user goes from the schematic to the PCB and back."""

from __future__ import annotations

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget
from test_ui import Driver, app, ui  # noqa: F401

#: What is left of a screen of 1920 x 1080 at 150 %, without the taskbar and the title of the window.
SMALL = (1280, 640)


def settle(w: QWidget) -> None:
    QTest.qWait(60)


def sizes(w) -> dict[str, tuple[int, int]]:
    shown = {k: d for k, d in w.docks.items() if not d.isHidden() and d.geometry().right() > 0}
    return {k: (d.width(), d.height()) for k, d in shown.items()}


def close_to(a: dict, b: dict) -> bool:
    return a.keys() == b.keys() and all(abs(x - y) <= 2 for k in a for x, y in zip(a[k], b[k], strict=True))


@pytest.fixture
def w(ui):  # noqa: F811
    ui.w.resize(1900, 980)
    ui.w.show_workspace("pcb")
    settle(ui.w)
    return ui.w


def test_the_window_never_outgrows_a_small_screen(w):
    w.resize(*SMALL)
    w.show_assistant()
    w.fixer.bar.say("20 problems corrected.", ("Close", w.fixer.bar.clear))
    for key in ("schematic", "pcb", "schematic", "pcb"):
        w.show_workspace(key)
        settle(w)
        assert (w.width(), w.height()) == SMALL, key
    w.show_simulation()
    settle(w)
    w.show_workspace("pcb")
    settle(w)
    assert (w.width(), w.height()) == SMALL


def test_low_panels_scroll_instead_of_hiding_buttons(w):
    w.resize(SMALL[0], 100)  # as low as it can be
    settle(w)
    button = w.pcb.messages.rules_button  # the lowest one
    area = button.parentWidget().parentWidget().parentWidget()
    # How much of it shows at first depends on the font.
    assert button.visibleRegion().boundingRect() != button.rect() and area.verticalScrollBar().maximum() > 0
    area.ensureWidgetVisible(button)
    settle(w)
    assert button.visibleRegion().boundingRect() == button.rect()


@pytest.mark.parametrize("assistant", (False, True))
def test_panels_have_their_sizes_again_after_a_visit_to_the_other_view(w, assistant):
    if assistant:
        w.show_assistant()
        settle(w)
    pcb = sizes(w)
    w.show_workspace("schematic")
    settle(w)
    schematic = sizes(w)
    assert {k: v[0] for k, v in schematic.items() if k in pcb} == {k: pcb[k][0] for k in schematic if k in pcb}
    for _ in range(3):
        w.show_workspace("pcb")
        settle(w)
        assert close_to(sizes(w), pcb)
        w.show_workspace("schematic")
        settle(w)
        assert close_to(sizes(w), schematic)


def test_sizes_the_user_chose_stay(w):
    w.resizeDocks([w.docks["properties"], w.docks["layers"]], [250, 600], Qt.Orientation.Vertical)
    w.resizeDocks([w.docks["library"]], [340], Qt.Orientation.Horizontal)
    settle(w)
    chosen = sizes(w)
    w.show_workspace("schematic")
    settle(w)
    assert abs(w.docks["library"].width() - 340) <= 2
    w.show_fab()
    settle(w)
    w.show_workspace("pcb")
    settle(w)
    assert close_to(sizes(w), chosen)


def test_sizes_survive_a_restart_in_the_other_view(w, tmp_path):
    w.resizeDocks([w.docks["properties"], w.docks["layers"]], [250, 600], Qt.Orientation.Vertical)
    settle(w)
    chosen = sizes(w)["layers"][1]
    for _ in range(2):
        w.show_workspace("schematic")
        settle(w)
        w.close()
        w = Driver(tmp_path).w
        w.show_workspace("schematic")
        settle(w)
        w.show_workspace("pcb")
        w.resize(1900, 980)
        settle(w)
        assert abs(sizes(w)["layers"][1] - chosen) <= 4
    w.close()
