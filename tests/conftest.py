import os

# Tests drive real widgets. Use the off-screen platform unless a display was asked for.
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
