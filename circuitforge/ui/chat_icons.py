"""Icons of the assistant's chat, on the same grid as those of the toolbars."""

from __future__ import annotations

import math

from .theme import _all, _arc, _arrow, _circle, _lines, _rect

_GEAR = [
    (12 + r * math.cos(math.radians(a)), 12 + r * math.sin(math.radians(a)))
    for tooth in range(8)
    for a, r in ((tooth * 45 - 15, 6.6), (tooth * 45 - 9, 9.2), (tooth * 45 + 9, 9.2), (tooth * 45 + 15, 6.6))
]
_THUMB = ((7.5, 11), (11.5, 3.5), (14, 5), (13.2, 9.5), (20, 9.5), (18.3, 19.5), (7.5, 19.5), (7.5, 11))

CHAT_ICONS = {
    "attach": _all(
        _lines((8, 7), (8, 16)),
        _arc(12, 16, 4, 180, 180),
        _lines((16, 16), (16, 6)),
        _arc(13.5, 6, 2.5, 0, 180),
        _lines((11, 6), (11, 15.5)),
        _lines((13, 9), (13, 15.5)),
        _arc(12, 15.5, 1, 180, 180),
    ),
    "mic": _all(
        _lines((9, 6), (9, 11)),
        _arc(12, 6, 3, 0, 180),
        _lines((15, 6), (15, 11)),
        _arc(12, 11, 3, 180, 180),
        _arc(12, 11, 6.5, 180, 180),
        _lines((12, 17.5), (12, 21)),
        _lines((8.5, 21), (15.5, 21)),
    ),
    "earlier": _all(
        _arc(12.5, 12, 8, -150, 300), _arrow((4.8, 14.5), 250, 4), _lines((12.5, 7.5), (12.5, 12.5), (16, 14.5))
    ),
    "send": _all(_lines((12, 20), (12, 4.5)), _lines((5.5, 11), (12, 4.5), (18.5, 11))),
    "stop": _rect(6.5, 6.5, 11, 11),
    "copy": _all(_rect(8, 8, 12, 12), _lines((5, 16), (4, 16), (4, 4), (16, 4), (16, 5))),
    "speaker": _all(
        _lines((3, 9.5), (7, 9.5), (12, 5), (12, 19), (7, 14.5), (3, 14.5), (3, 9.5)),
        _arc(12.5, 12, 4, -45, 90),
        _arc(12.5, 12, 8, -45, 90),
    ),
    "again": _all(_arc(12, 12, 7.5, 50, 290), _arrow((17, 6.2), -40, 4.5)),
    "thumb_up": _all(_lines(*_THUMB), _rect(3.5, 11, 4, 8.5)),
    "thumb_down": _all(_lines(*((x, 24 - y) for x, y in _THUMB)), _rect(3.5, 4.5, 4, 8.5)),
    "memory": _all(
        _lines((6, 3), (19, 3), (19, 21), (6, 21), (6, 3)),
        _lines((9.5, 3), (9.5, 21)),
        *(_lines((3.5, y), (7.5, y)) for y in (7.5, 12, 16.5)),
        _lines((13, 8), (16, 8)),
    ),
    "new_chat": _all(
        _lines((12, 4), (4, 4), (4, 20), (20, 20), (20, 12)),
        _lines((9, 15), (9.8, 11.5), (18.2, 3.2), (20.8, 5.8), (12.5, 14.2), (9, 15)),
    ),
    "dock": _all(_rect(3, 4, 18, 16), _lines((14, 4), (14, 20)), _lines((16.5, 8.5), (18.5, 8.5))),
    "float": _all(_lines((9, 19), (3, 19), (3, 5), (19, 5), (19, 8)), _rect(12, 11, 9, 9)),
    "settings": _all(_lines(*_GEAR, _GEAR[0]), _circle(12, 12, 2.8)),
    "close": _all(_lines((6, 6), (18, 18)), _lines((18, 6), (6, 18))),
    "cloud": _all(
        _arc(8, 14, 4, 90, 180),
        _arc(12.5, 10.5, 5, 10, 150),
        _arc(17.5, 14.5, 3.5, -90, 170),
        _lines((8, 18), (17.5, 18)),
    ),
    "computer": _all(
        _rect(6, 6, 12, 12),
        _rect(10, 10, 4, 4),
        *(_lines((x, a), (x, b)) for x in (9.5, 14.5) for a, b in ((3, 6), (18, 21))),
        *(_lines((a, y), (b, y)) for y in (9.5, 14.5) for a, b in ((3, 6), (18, 21))),
    ),
    "right": _lines((9, 6), (15, 12), (9, 18)),
    "down": _lines((6, 9), (12, 15), (18, 9)),
}
