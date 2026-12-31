import os

import pytest

# Tests drive real widgets. Use the off-screen platform unless a display was asked for.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


@pytest.fixture(autouse=True)
def previews_open_at_once(monkeypatch):
    """However slow the machine is, the preview of repairs opens by itself. Tests of the bar change this."""
    from circuitforge.ui import fixing

    monkeypatch.setattr(fixing, "QUICK", float("inf"))
