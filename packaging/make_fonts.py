"""Makes circuitforge/resources/fonts/hershey.json, the typefaces for text on the silkscreen.

    pip install Hershey-Fonts
    python packaging/make_fonts.py

Each character becomes its advance width and its strokes, as a list of x and y in turn. The baseline is at y = 0
and capitals are 21 high.
"""

from __future__ import annotations

import json
from pathlib import Path

from HersheyFonts import HersheyFonts

FONTS = {"sans": "futural", "sans-bold": "futuram", "serif": "timesr", "serif-italic": "timesi", "script": "scripts"}
TARGET = Path(__file__).resolve().parents[1] / "circuitforge" / "resources" / "fonts" / "hershey.json"
BASELINE = 9


def glyphs(name: str) -> dict[str, list[object]]:
    font = HersheyFonts()
    font.load_default_font(name)
    found: dict[str, list[object]] = {}
    for char, glyph in font.all_glyphs.items():
        if not 32 <= ord(char) < 127:
            continue
        strokes = [list(stroke) for stroke in glyph.strokes]
        found[char] = [
            glyph.char_width,
            [[v for x, y in s for v in (round(x - glyph.left_offset), BASELINE - round(y))] for s in strokes if s],
        ]
    return found


if __name__ == "__main__":
    TARGET.parent.mkdir(parents=True, exist_ok=True)
    made = {key: glyphs(name) for key, name in FONTS.items()}
    TARGET.write_text(json.dumps(made, separators=(",", ":")) + "\n", encoding="utf-8")
    print(f"{TARGET}: {TARGET.stat().st_size} bytes")
