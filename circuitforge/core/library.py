"""Built-in example footprints, generated from nominal dimensions.

These are generic land patterns for common packages. They carry no
manufacturer data and no electrical ratings. Check a footprint against the
datasheet of the exact part before ordering boards.

Pin 1 is at the top left for ICs. For polarised two-pin parts pin 1 is the
cathode (diodes, LEDs) or the positive terminal (electrolytic capacitors).
"""

from __future__ import annotations

import math
from collections.abc import Iterable, Mapping, Sequence
from functools import cache

from .geometry import BBox, bbox_of, bbox_union
from .model import FootprintDef, PadDef, PadKind, PadShape, SilkShape
from .units import mm

_CLEAR = 0.25  # courtyard margin
_SILK_GAP = 0.2  # silkscreen to pad copper


def _pad(
    number: object,
    x: float,
    y: float,
    w: float,
    h: float,
    shape: PadShape,
    kind: PadKind = PadKind.SMD,
    drill: float = 0,
    name: str = "",
) -> PadDef:
    return PadDef(str(number), mm(x), mm(y), mm(w), mm(h), shape, kind, mm(drill), name)


def _tht(
    number: object,
    x: float,
    y: float,
    size: float,
    drill: float,
    name: str = "",
    square: bool = False,
    height: float | None = None,
) -> PadDef:
    shape = PadShape.RECT if square else (PadShape.CIRCLE if height is None else PadShape.OVAL)
    return _pad(number, x, y, size, height or size, shape, PadKind.THROUGH, drill, name)


def _line(*points: tuple[float, float]) -> SilkShape:
    return SilkShape(tuple((mm(x), mm(y)) for x, y in points))


def _box(x0: float, y0: float, x1: float, y1: float) -> SilkShape:
    return _line((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


def _circle(x: float, y: float, r: float) -> SilkShape:
    return SilkShape(((mm(x), mm(y)),), mm(r))


def _ring(r: float, pad_x: float, pad_r: float) -> list[SilkShape]:
    """A circle, left open where it would run over pads at (±pad_x, 0)."""
    if abs(r - pad_x) >= pad_r + _SILK_GAP:
        return [_circle(0, 0, r)]
    start = math.asin(min(1.0, (pad_r + _SILK_GAP) / r))
    angles = [start + (math.pi - 2 * start) * k / 12 for k in range(13)]
    return [_line(*((r * math.cos(a), side * r * math.sin(a)) for a in angles)) for side in (1, -1)]


def _make(
    name: str,
    category: str,
    description: str,
    prefix: str,
    pads: Iterable[PadDef],
    silk: Sequence[SilkShape],
    body: tuple[float, float, float, float],
) -> FootprintDef:
    pads = tuple(pads)
    boxes: list[BBox] = [p.local_shape().bbox for p in pads]
    boxes.append((mm(body[0]), mm(body[1]), mm(body[2]), mm(body[3])))
    boxes += [bbox_of(s.points, s.radius) for s in silk]
    extent = bbox_union(boxes)
    assert extent is not None
    margin = mm(_CLEAR)
    courtyard = (extent[0] - margin, extent[1] - margin, extent[2] + margin, extent[3] + margin)
    return FootprintDef(name, category, description, prefix, pads, tuple(silk), courtyard)


def _chip(
    name: str,
    category: str,
    description: str,
    prefix: str,
    pitch: float,
    pad: tuple[float, float],
    body: tuple[float, float],
    polar: tuple[str, str] | None = None,
) -> FootprintDef:
    """Two-terminal surface-mount part; ``pitch`` is pad centre to pad centre."""
    w, h = pad
    names = polar or ("", "")
    pads = [
        _pad(1, -pitch / 2, 0, w, h, PadShape.ROUNDRECT, name=names[0]),
        _pad(2, pitch / 2, 0, w, h, PadShape.ROUNDRECT, name=names[1]),
    ]
    y = max(body[1] / 2, h / 2) + _SILK_GAP
    if polar:
        # Bracket around pin 1 (the cathode).
        left = -pitch / 2 - w / 2 - _SILK_GAP
        silk = [_line((pitch / 2, y), (left, y), (left, -y), (pitch / 2, -y))]
    else:
        inner = max(pitch / 2 - w / 2, 0.1)
        silk = [_line((-inner, y), (inner, y)), _line((-inner, -y), (inner, -y))]
    return _make(
        name, category, description, prefix, pads, silk, (-body[0] / 2, -body[1] / 2, body[0] / 2, body[1] / 2)
    )


def _axial(
    name: str,
    category: str,
    description: str,
    prefix: str,
    pitch: float,
    pad: float,
    drill: float,
    body: tuple[float, float],
    polar: tuple[str, str] | None = None,
) -> FootprintDef:
    half = pitch / 2
    bx, by = body[0] / 2, body[1] / 2
    names = polar or ("", "")
    pads = [_tht(1, -half, 0, pad, drill, names[0], square=polar is not None), _tht(2, half, 0, pad, drill, names[1])]
    lead = half - pad / 2 - _SILK_GAP
    silk = [_box(-bx, -by, bx, by)]
    if lead > bx:
        silk += [_line((-lead, 0), (-bx, 0)), _line((bx, 0), (lead, 0))]
    if polar:
        silk.append(_line((-bx + 0.6, -by), (-bx + 0.6, by)))
    return _make(name, category, description, prefix, pads, silk, (-bx, -by, bx, by))


def _radial(
    name: str,
    category: str,
    description: str,
    prefix: str,
    pitch: float,
    pad: float,
    drill: float,
    diameter: float,
    names: tuple[str, str],
    mark: str,
) -> FootprintDef:
    r = diameter / 2
    pads = [_tht(1, -pitch / 2, 0, pad, drill, names[0], square=True), _tht(2, pitch / 2, 0, pad, drill, names[1])]
    silk = _ring(r, pitch / 2, pad / 2)
    if mark == "+":
        x = -r - 0.8
        silk += [_line((x - 0.5, 0), (x + 0.5, 0)), _line((x, -0.5), (x, 0.5))]
    else:  # flat side marks the cathode
        x = min(-r - 0.3, -(pitch + pad) / 2 - _SILK_GAP)
        silk.append(_line((x, -r * 0.6), (x, r * 0.6)))
    return _make(name, category, description, prefix, pads, silk, (-r, -r, r, r))


def _dual_row(
    name: str,
    description: str,
    pins: int,
    pitch: float,
    row: float,
    pad: tuple[float, float],
    body_width: float,
    drill: float = 0,
    category: str = "IC packages",
) -> FootprintDef:
    """Two rows of pins, numbered counter-clockwise from the top left."""
    side = pins // 2
    top = (side - 1) * pitch / 2
    pads = []
    for i in range(pins):
        left = i < side
        x = -row / 2 if left else row / 2
        y = top - i * pitch if left else -top + (i - side) * pitch
        if drill:
            pads.append(_tht(i + 1, x, y, pad[0], drill, square=i == 0, height=pad[1] if i else None))
        else:
            pads.append(_pad(i + 1, x, y, *pad, PadShape.ROUNDRECT))
    # Keep the silkscreen body between the pad rows.
    bx = min(body_width / 2, row / 2 - pad[0] / 2 - _SILK_GAP)
    by = top + pitch / 2 + (0.4 if drill else 0.3)
    notch = min(0.9, bx * 0.4)
    silk = [
        _line(
            (-notch, by),
            (-bx, by),
            (-bx, -by),
            (bx, -by),
            (bx, by),
            (notch, by),
            (notch, by - 0.4),
            (-notch, by - 0.4),
            (-notch, by),
        ),
    ]
    if not drill:
        silk.append(_circle(-row / 2, top + pad[1] / 2 + 0.45, 0.15))
    half = max(body_width / 2, bx)
    return _make(name, category, description, "U", pads, silk, (-half, -by, half, by))


def _quad(
    name: str, description: str, pins: int, pitch: float, row: float, pad: tuple[float, float], body: float
) -> FootprintDef:
    side = pins // 4
    edge = (side - 1) * pitch / 2
    long, short = pad
    pads = []
    for i in range(pins):
        s, k = divmod(i, side)
        t = edge - k * pitch
        x, y = [(-row / 2, t), (-t, -row / 2), (row / 2, -t), (t, row / 2)][s]
        w, h = (long, short) if s % 2 == 0 else (short, long)
        pads.append(_pad(i + 1, x, y, w, h, PadShape.ROUNDRECT))
    b = body / 2
    c = edge + short / 2 + _SILK_GAP
    silk = [
        _line((-b, c), (-b, b), (-c, b)),
        _line((c, b), (b, b), (b, c)),
        _line((b, -c), (b, -b), (c, -b)),
        _line((-c, -b), (-b, -b), (-b, -c)),
        _circle(-row / 2, edge + short / 2 + 0.45, 0.15),
    ]
    return _make(name, "IC packages", description, "U", pads, silk, (-b, -b, b, b))


def _header(cols: int, rows: int) -> FootprintDef:
    """2.54 mm pin header; pins count across each row, then down."""
    p = 2.54
    x0, y0 = -(cols - 1) * p / 2, (rows - 1) * p / 2
    pads = [
        _tht(r * cols + c + 1, x0 + c * p, y0 - r * p, 1.7, 1.0, square=r == c == 0)
        for r in range(rows)
        for c in range(cols)
    ]
    x, y = cols * p / 2 + 0.06, rows * p / 2 + 0.06
    silk = [_box(-x, -y, x, y), _line((-x - 0.3, y - 1.2), (-x - 0.3, y + 0.3), (-x + 1.2, y + 0.3))]
    return _make(
        f"PinHeader_{cols}x{rows:02d}_P2.54",
        "Pin headers",
        f"Vertical pin header, {cols * rows} pins, 2.54 mm pitch",
        "J",
        pads,
        silk,
        (-x, -y, x, y),
    )


def _row_connector(
    name: str,
    description: str,
    pins: int,
    pitch: float,
    pad: tuple[float, float],
    drill: float,
    body: tuple[float, float, float],
) -> FootprintDef:
    """In-line connector. ``body`` is (end margin, depth towards -Y, depth towards +Y)."""
    x0 = -(pins - 1) * pitch / 2
    pads = [
        _tht(i + 1, x0 + i * pitch, 0, pad[0], drill, square=i == 0, height=pad[1] if i else None) for i in range(pins)
    ]
    end, down, up = body
    x = -x0 + end
    silk = [_box(-x, -down, x, up), _line((-x - 0.3, up - 1.5), (-x - 0.3, up + 0.3), (-x + 1.2, up + 0.3))]
    if down > 3:
        silk.append(_line((-x, -down + 1), (x, -down + 1)))  # wire entry side
    return _make(name, "Connectors", description, "J", pads, silk, (-x, -down, x, up))


def _build() -> list[FootprintDef]:
    ka = ("K", "A")
    lib: list[FootprintDef] = []

    # Chip parts: name, metric code, pad pitch, pad size, body size.
    chips = [
        ("0402", "1005", 1.00, (0.56, 0.62), (1.0, 0.5)),
        ("0603", "1608", 1.60, (0.85, 0.95), (1.6, 0.8)),
        ("0805", "2012", 1.90, (1.00, 1.40), (2.0, 1.25)),
        ("1206", "3216", 2.90, (1.15, 1.80), (3.2, 1.6)),
    ]
    for code, metric, pitch, pad, body in chips:
        lib.append(_chip(f"R_{code}", "Resistors", f"Chip resistor {code} ({metric} metric)", "R", pitch, pad, body))
    lib.append(
        _axial(
            "R_Axial_P10.16",
            "Resistors",
            "Axial resistor, 1/4 W size body, 10.16 mm lead pitch",
            "R",
            10.16,
            1.6,
            0.8,
            (6.3, 2.5),
        )
    )
    for code, metric, pitch, pad, body in chips:
        lib.append(
            _chip(f"C_{code}", "Capacitors", f"Ceramic chip capacitor {code} ({metric} metric)", "C", pitch, pad, body)
        )
    for pitch, width in ((2.5, 5.0), (5.0, 7.0)):
        lib.append(
            _make(
                f"C_Disc_P{pitch:.2f}",
                "Capacitors",
                f"Ceramic disc capacitor, {pitch:g} mm lead pitch",
                "C",
                [_tht(1, -pitch / 2, 0, 1.6, 0.8), _tht(2, pitch / 2, 0, 1.6, 0.8)],
                [_box(-width / 2, -1.25, width / 2, 1.25)],
                (-width / 2, -1.25, width / 2, 1.25),
            )
        )
    for code, metric, pitch, pad, body in chips[2:]:
        lib.append(_chip(f"L_{code}", "Inductors", f"Chip inductor {code} ({metric} metric)", "L", pitch, pad, body))
    lib.append(
        _make(
            "Crystal_HC49_P4.88",
            "Crystals",
            "HC-49 crystal, standing, 4.88 mm lead pitch",
            "Y",
            [_tht(1, -2.44, 0, 1.5, 0.8), _tht(2, 2.44, 0, 1.5, 0.8)],
            [_box(-5.6, -2.4, 5.6, 2.4)],
            (-5.6, -2.4, 5.6, 2.4),
        )
    )
    # Pads with the same number are joined inside the switch.
    lib.append(
        _make(
            "Button_THT_6x6",
            "Switches",
            "Push button, 6 x 6 mm body, 6.5 x 4.5 mm pin grid, equal pad numbers are joined inside",
            "SW",
            [_tht(n, x, y, 1.9, 1.1) for n, y in ((1, 2.25), (2, -2.25)) for x in (-3.25, 3.25)],
            [_box(-2.1, -3.3, 2.1, 3.3), _circle(0, 0, 1.6)],
            (-3.1, -3.3, 3.1, 3.3),
        )
    )
    for dia, pitch in ((5.0, 2.0), (6.3, 2.5), (8.0, 3.5)):
        size = 1.4 if pitch == 2.0 else 1.6
        lib.append(
            _radial(
                f"CP_Radial_D{dia:.1f}_P{pitch:.2f}",
                "Capacitors",
                f"Electrolytic capacitor, {dia:g} mm diameter, {pitch:g} mm pitch, pin 1 positive",
                "C",
                pitch,
                size,
                0.8,
                dia,
                ("+", "-"),
                "+",
            )
        )

    for code, metric, pitch, pad, body in chips[1:3]:
        lib.append(
            _chip(f"LED_{code}", "LEDs", f"Chip LED {code} ({metric} metric), pin 1 cathode", "D", pitch, pad, body, ka)
        )
    for dia in (3.0, 5.0):
        lib.append(
            _radial(
                f"LED_THT_D{dia:.1f}",
                "LEDs",
                f"Through-hole LED, {dia:g} mm, pin 1 cathode",
                "D",
                2.54,
                1.8,
                0.9,
                dia + 0.8,
                ka,
                "flat",
            )
        )

    lib.append(_chip("D_SOD-123", "Diodes", "SOD-123 diode, pin 1 cathode", "D", 3.3, (0.9, 1.2), (2.7, 1.6), ka))
    lib.append(_chip("D_SMA", "Diodes", "SMA (DO-214AC) diode, pin 1 cathode", "D", 4.0, (2.5, 1.8), (4.3, 2.6), ka))
    lib.append(
        _axial(
            "D_DO-35_P7.62", "Diodes", "DO-35 axial signal diode, pin 1 cathode", "D", 7.62, 1.6, 0.8, (4.0, 2.0), ka
        )
    )
    lib.append(
        _axial(
            "D_DO-41_P10.16",
            "Diodes",
            "DO-41 axial rectifier diode, pin 1 cathode",
            "D",
            10.16,
            2.2,
            1.1,
            (5.2, 2.7),
            ka,
        )
    )

    for pins in (2, 3, 4):
        lib.append(
            _row_connector(
                f"TerminalBlock_{pins}P_P5.08",
                f"Screw terminal block, {pins} way, 5.08 mm pitch, wires enter from below",
                pins,
                5.08,
                (2.6, 2.6),
                1.3,
                (2.54, 5.5, 4.5),
            )
        )
    for pins in (2, 3, 4):
        lib.append(
            _row_connector(
                f"WireToBoard_{pins}P_P2.50",
                f"Wire-to-board connector, vertical, {pins} way, 2.5 mm pitch",
                pins,
                2.5,
                (1.7, 2.0),
                0.95,
                (2.45, 2.35, 3.4),
            )
        )

    lib += [_header(1, n) for n in (2, 3, 4, 5, 6, 8, 10)]
    lib += [_header(2, n) for n in (2, 3, 5, 8, 10)]

    for pins, row in ((4, 7.62), (8, 7.62), (14, 7.62), (16, 7.62), (28, 7.62), (28, 15.24), (40, 15.24)):
        lib.append(
            _dual_row(
                f"DIP-{pins}_W{row}",
                f"Dual in-line, {pins} pins, {row} mm row spacing",
                pins,
                2.54,
                row,
                (1.6, 1.6),
                row - 1.3,
                drill=0.8,
            )
        )
    lib.append(
        _dual_row(
            "Display_7Segment_0.56in",
            "7-segment display, one digit of 0.56 inch, 10 pins",
            10,
            2.54,
            15.24,
            (1.6, 1.6),
            19.0,
            drill=0.8,
            category="Displays",
        )
    )
    lib.append(_chip("Fuse_1206", "Fuses", "Chip fuse 1206 (3216 metric)", "F", 2.925, (1.125, 1.75), (3.2, 1.6)))
    corners = [(1, -3.81, 2.54), (2, -3.81, -2.54), (3, 3.81, -2.54), (4, 3.81, 2.54)]
    lib.append(
        _make(
            "Bridge_DIP-4_W7.62_P5.08",
            "Diodes",
            "Bridge rectifier in a DIP-4 case, 5.08 mm between the pins",
            "D",
            [_tht(n, x, y, 1.6, 0.8, square=n == 1) for n, x, y in corners],
            [_box(-2.7, -4.2, 2.7, 4.2)],
            (-3.2, -4.2, 3.2, 4.2),
        )
    )
    # Seen from above: the common contact is alone on one side, with the coil beside it.
    places = [(1, -8.5, 0, 3.0, 1.3), (2, -6.55, -6.05, 2.5, 1.0), (3, 5.65, -6.05, 3.0, 1.3)]
    places += [(4, 5.7, 6.0, 3.0, 1.3), (5, -6.55, 5.95, 2.5, 1.0)]
    lib.append(
        _make(
            "Relay_SPDT_SRD",
            "Relays",
            "Relay of the SRD series with one changeover contact: 2 and 5 coil, 1 common, 3 closes, 4 opens",
            "K",
            [_tht(n, x, y, size, drill, square=n == 1) for n, x, y, size, drill in places],
            [_line((-9.9, 2), (-9.9, 7.9), (9.9, 7.9), (9.9, -7.9), (-9.9, -7.9), (-9.9, -2))],
            (-9.8, -7.6, 9.8, 7.6),
        )
    )
    for pins in (8, 14, 16):
        lib.append(
            _dual_row(
                f"SOIC-{pins}", f"SOIC, {pins} pins, 3.9 mm body, 1.27 mm pitch", pins, 1.27, 4.95, (1.95, 0.6), 3.9
            )
        )
    for pins in (14, 16, 20):
        lib.append(
            _dual_row(
                f"TSSOP-{pins}", f"TSSOP, {pins} pins, 4.4 mm body, 0.65 mm pitch", pins, 0.65, 5.7, (1.5, 0.4), 4.4
            )
        )

    def sot(name: str, desc: str, left: int, right: Sequence[float]) -> FootprintDef:
        pads = [_pad(i + 1, -1.1, y, 1.2, 0.6, PadShape.ROUNDRECT) for i, y in enumerate((0.95, 0.0, -0.95)[:left])]
        if left == 2:
            pads = [
                _pad(1, -1.1, 0.95, 1.2, 0.6, PadShape.ROUNDRECT),
                _pad(2, -1.1, -0.95, 1.2, 0.6, PadShape.ROUNDRECT),
            ]
        pads += [_pad(left + 1 + i, 1.1, y, 1.2, 0.6, PadShape.ROUNDRECT) for i, y in enumerate(right)]
        silk = [_line((-0.8, 1.65), (0.8, 1.65)), _line((-0.8, -1.65), (0.8, -1.65)), _circle(-1.1, 1.6, 0.12)]
        return _make(name, "IC packages", desc, "Q" if left == 2 else "U", pads, silk, (-0.8, -1.45, 0.8, 1.45))

    lib.append(sot("SOT-23", "SOT-23, 3 pins", 2, (0.0,)))
    lib.append(sot("SOT-23-5", "SOT-23, 5 pins", 3, (-0.95, 0.95)))
    lib.append(sot("SOT-23-6", "SOT-23, 6 pins", 3, (-0.95, 0.0, 0.95)))
    lib.append(
        _make(
            "SOT-223",
            "IC packages",
            "SOT-223, 3 pins; the tab is pin 2",
            "U",
            [_pad(i + 1, -3.15, 2.3 - 2.3 * i, 2.0, 1.5, PadShape.ROUNDRECT) for i in range(3)]
            + [_pad(2, 3.15, 0, 2.0, 3.8, PadShape.ROUNDRECT)],
            [
                _line((-1.85, 3.45), (1.85, 3.45), (1.85, 2.3)),
                _line((-1.85, -3.45), (1.85, -3.45), (1.85, -2.3)),
                _circle(-3.15, 3.5, 0.15),
            ],
            (-1.75, -3.25, 1.75, 3.25),
        )
    )
    lib.append(
        _make(
            "TO-92_Wide",
            "IC packages",
            "TO-92, 3 pins in line, leads spread to 2.54 mm",
            "Q",
            [_tht(i + 1, -2.54 + 2.54 * i, 0, 1.6, 0.8, square=i == 0) for i in range(3)],
            [
                _line((-2.4, -1.6), (2.4, -1.6)),
                _line((-2.4, -1.6), (-2.6, -1.1)),
                _line((2.4, -1.6), (2.6, -1.1)),
                _line((-2.2, 1.2), (-1.3, 2.1), (0, 2.5), (1.3, 2.1), (2.2, 1.2)),
            ],
            (-2.6, -1.6, 2.6, 2.6),
        )
    )
    lib.append(
        _make(
            "TO-220-3_Vertical",
            "IC packages",
            "TO-220, 3 pins, standing",
            "U",
            [
                _tht(i + 1, -2.54 + 2.54 * i, 0, 1.9, 1.1, square=i == 0, height=None if i == 0 else 2.2)
                for i in range(3)
            ],
            [_box(-5.1, -1.6, 5.1, 3.2), _line((-5.1, 1.9), (5.1, 1.9))],
            (-5.1, -1.6, 5.1, 3.2),
        )
    )
    lib.append(_quad("LQFP-32_7x7_P0.8", "LQFP, 32 pins, 7 x 7 mm body, 0.8 mm pitch", 32, 0.8, 8.35, (1.5, 0.5), 7.0))
    lib.append(_quad("LQFP-48_7x7_P0.5", "LQFP, 48 pins, 7 x 7 mm body, 0.5 mm pitch", 48, 0.5, 8.35, (1.5, 0.3), 7.0))

    for label, hole, ring in (("M2.5", 2.7, 4.9), ("M3", 3.2, 6.0)):
        lib.append(
            _make(
                f"MountingHole_{label}",
                "Mechanical",
                f"{label} mounting hole, {hole} mm, not plated",
                "H",
                [_pad("", 0, 0, hole, hole, PadShape.CIRCLE, PadKind.HOLE, hole)],
                [_circle(0, 0, ring / 2)],
                (-ring / 2, -ring / 2, ring / 2, ring / 2),
            )
        )
    return lib


@cache
def builtin_library() -> dict[str, FootprintDef]:
    return {fp.name: fp for fp in _build()}


#: Footprints that the user drew, and those that only the open project brings along.
_own: dict[str, FootprintDef] = {}
_brought: dict[str, FootprintDef] = {}
_all: dict[str, FootprintDef] | None = None


def set_own_footprints(parts: Mapping[str, FootprintDef]) -> None:
    """Take over the user's own footprints. Their names never clash with built-in ones."""
    global _own, _all
    _own, _all = dict(parts), None


def set_project_footprints(parts: Mapping[str, FootprintDef]) -> None:
    """Footprints that the schematic names and that came with the project file."""
    global _brought, _all
    _brought, _all = dict(parts), None


def own_footprints() -> dict[str, FootprintDef]:
    return _own


def footprint_library() -> dict[str, FootprintDef]:
    """Every footprint a part can have. The result must not be changed."""
    global _all
    found = _all
    if found is None:
        found = _all = {**_brought, **_own, **builtin_library()}
    return found


def matches(text: str, name: str, category: str, description: str) -> bool:
    """Whether a part contains every word of a search."""
    haystack = f"{name} {category} {description}".casefold()
    return all(word in haystack for word in text.casefold().split())


def search(text: str) -> list[FootprintDef]:
    """The user's own and the built-in footprints that contain every word."""
    known = (*_own.values(), *builtin_library().values())
    return [fp for fp in known if matches(text, fp.name, fp.category, fp.description)]
