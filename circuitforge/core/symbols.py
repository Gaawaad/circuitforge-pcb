"""Built-in schematic symbols.

Generic parts carry no ratings and no manufacturer data. The few symbols
named after a real device (NE555, LM358) use its published pinout.
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import replace
from functools import cache

from .library import builtin_library, footprint_library, matches
from .schematic import SIMULATION, PinDef, PinType, SymbolDef, SymbolShape
from .units import mm

P = PinType
_U = 1.27  # drawing unit in mm (50 mil); pins sit on multiples of 2 units


def _pin(number: object, name: str, x: float, y: float, angle: int, length: float = 2, kind: P = P.PASSIVE) -> PinDef:
    return PinDef(str(number), name, mm(x * _U), mm(y * _U), angle, mm(length * _U), kind)


def _line(*points: tuple[float, float], filled: bool = False) -> SymbolShape:
    return SymbolShape(tuple((mm(x * _U), mm(y * _U)) for x, y in points), 0, filled)


def _circle(x: float, y: float, r: float, filled: bool = False) -> SymbolShape:
    return SymbolShape(((mm(x * _U), mm(y * _U)),), mm(r * _U), filled)


def _box(x0: float, y0: float, x1: float, y1: float) -> SymbolShape:
    return _line((x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0))


def _footprints(*prefixes: str) -> tuple[str, ...]:
    """Library footprints whose names start with one of the prefixes, in that order."""
    names = list(builtin_library())
    return tuple(dict.fromkeys(n for p in prefixes for n in names if n.startswith(p)))


def _two_pin(
    name: str,
    category: str,
    description: str,
    prefix: str,
    shapes: Sequence[SymbolShape],
    footprints: tuple[str, ...],
    names: tuple[str, str] = ("", ""),
    inner: float = 2,
) -> SymbolDef:
    """Horizontal two-pin part, pin 1 on the left, 3 units from the centre."""
    pins = (_pin(1, names[0], -4, 0, 0, 4 - inner), _pin(2, names[1], 4, 0, 180, 4 - inner))
    return SymbolDef(name, category, description, prefix, pins, tuple(shapes), "", footprints, show_pins=False)


def _block(
    name: str,
    category: str,
    description: str,
    prefix: str,
    left: Sequence[tuple[object, str, P] | None],
    right: Sequence[tuple[object, str, P] | None],
    width: int,
    value: str = "",
    footprints: tuple[str, ...] = (),
) -> SymbolDef:
    """Rectangle with pins listed from the top down on both sides; None leaves a gap."""
    rows = max(len(left), len(right))
    top = rows - 1 if rows % 2 else rows  # keeps every pin on the 100 mil grid
    pins = []
    for x, angle, side in ((-width - 2, 0, left), (width + 2, 180, right)):
        for i, entry in enumerate(side):
            if entry:
                pins.append(_pin(entry[0], entry[1], x, top - 2 * i, angle, 2, entry[2]))
    box = _box(-width, top - 2 * (rows - 1) - 2, width, top + 2)
    return SymbolDef(name, category, description, prefix, tuple(pins), (box,), value, footprints)


def _dip_order(pins: int, names: Sequence[tuple[str, P]]) -> tuple[list, list]:
    """Left and right columns of a dual in-line package."""
    entries = [(i + 1, n, t) for i, (n, t) in enumerate(names)]
    return entries[: pins // 2], entries[pins // 2 :][::-1]


def _power(name: str, ground: bool = False) -> SymbolDef:
    shapes: tuple[SymbolShape, ...]
    if ground:
        shapes = (
            _line((-1.5, -1.5), (1.5, -1.5)),
            _line((-0.9, -2.1), (0.9, -2.1)),
            _line((-0.3, -2.7), (0.3, -2.7)),
            _line((0, 0), (0, -1.5)),
        )
        text = "Ground"
        angle = 270
    else:
        shapes = (_line((0, 0), (0, 1.5)), _line((-1.1, 1.5), (1.1, 1.5)))
        text = f"Supply {name}"
        angle = 90
    pin = _pin(1, "", 0, 0, angle, 0, P.PASSIVE)
    return SymbolDef(
        name, "Power", f"{text}: joins every net with this name", "", (pin,), shapes, name, (), True, False
    )


def _everyday() -> list[SymbolDef]:
    """Switches, displays and other parts that many circuits have."""
    zigzag = _line((-2, 0), (-1.67, 0.8), (-1, -0.8), (-0.33, 0.8), (0.33, -0.8), (1, 0.8), (1.67, -0.8), (2, 0))
    lead = _footprints("R_Axial")
    wired = _footprints("WireToBoard_2P", "TerminalBlock_2P", "PinHeader_1x02")
    sun = [_line((x, 2.6), (x + 0.8, 1.5)) for x in (-1.6, -0.5)]
    sun += [_line((x + 0.25, 1.65), (x + 0.8, 1.5), (x + 0.75, 2.05)) for x in (-1.6, -0.5)]
    blade = [_circle(-1.6, 0, 0.4), _circle(1.6, 0, 0.4), _line((-1.25, 0.2), (1.5, 1.5))]
    cells = [_line((x, -h), (x, h)) for x, h in ((-1, 1.5), (-0.4, 0.8), (0.4, 1.5), (1, 0.8))]
    plus = [_line((-2.2, 1.2), (-1.4, 1.2)), _line((-1.8, 0.8), (-1.8, 1.6))]
    poles = ("+", "-")
    found = [
        _two_pin("Photoresistor", "Passive", "Photoresistor, LDR", "R", [zigzag, *sun], lead),
        _two_pin(
            "Thermistor",
            "Passive",
            "Thermistor, NTC or PTC",
            "TH",
            [zigzag, _line((-2, -1.4), (-1.3, -1.4), (1.5, 1.6))],
            lead,
        ),
        _two_pin("Fuse", "Passive", "Fuse", "F", [_box(-2, -0.7, 2, 0.7), _line((-2, 0), (2, 0))], _footprints("Fuse")),
        _two_pin("Switch_SPST", "Switches", "Switch, on and off", "SW", blade, wired),
        _two_pin("Battery", "Electromechanical", "Battery, pin 1 positive", "BT", [*cells, *plus], wired, poles, 1),
        _two_pin(
            "Buzzer",
            "Electromechanical",
            "Buzzer, pin 1 positive",
            "BZ",
            [_circle(0, 0, 2), _circle(0, 0, 0.5), *plus],
            wired,
            poles,
        ),
        _two_pin("Speaker", "Electromechanical", "Speaker", "LS", [_circle(0, 0, 2), _circle(0, 0, 1)], wired),
        _two_pin(
            "Motor",
            "Electromechanical",
            "DC motor, pin 1 positive",
            "M",
            [_circle(0, 0, 2), _line((-0.8, -0.8), (-0.8, 0.8), (0, -0.2), (0.8, 0.8), (0.8, -0.8))],
            wired,
            poles,
        ),
        _two_pin(
            "Lamp",
            "Electromechanical",
            "Lamp",
            "LA",
            [_circle(0, 0, 2), _line((-1.4, -1.4), (1.4, 1.4)), _line((-1.4, 1.4), (1.4, -1.4))],
            wired,
        ),
        SymbolDef(
            "Potentiometer",
            "Passive",
            "Potentiometer or trimmer, pin 2 is the wiper",
            "RV",
            (_pin(1, "", -4, 0, 0), _pin(2, "W", 0, 4, 270), _pin(3, "", 4, 0, 180)),
            (zigzag, _line((0, 2), (0, 0.9)), _line((-0.4, 1.4), (0, 0.7), (0.4, 1.4))),
            "",
            _footprints("PinHeader_1x03"),
            show_pins=False,
        ),
        SymbolDef(
            "Switch_SPDT",
            "Switches",
            "Changeover switch, pin 2 is the common contact",
            "SW",
            (_pin(1, "A", 4, 2, 180), _pin(2, "COM", -4, 0, 0), _pin(3, "B", 4, -2, 180)),
            (_circle(-1.6, 0, 0.4), _circle(1.6, 2, 0.4), _circle(1.6, -2, 0.4), _line((-1.25, 0.2), (1.3, 1.7))),
            "",
            _footprints("PinHeader_1x03"),
            show_pins=False,
        ),
        SymbolDef(
            "Relay_SPDT",
            "Electromechanical",
            "Relay with one changeover contact",
            "K",
            (
                _pin(2, "COIL1", -4, 6, 270),
                _pin(5, "COIL2", -4, -6, 90),
                _pin(1, "COM", 3, -6, 90),
                _pin(4, "NC", 2, 6, 270),
                _pin(3, "NO", 4, 6, 270),
            ),
            (
                _box(-6, -4, 6, 4),
                _box(-5.5, -1, -2.5, 1),
                _line((-4, 4), (-4, 1)),
                _line((-4, -1), (-4, -4)),
                _line((3, -4), (3, -1), (2.1, 2)),
                _line((2, 4), (2, 2)),
                _line((4, 4), (4, 2)),
                _line((-2.5, 0), (2.5, 0)),
            ),
            "",
            _footprints("Relay_SPDT"),
        ),
        SymbolDef(
            "Bridge_Rectifier",
            "Diodes",
            "Bridge rectifier: 1 positive, 2 negative, 3 and 4 alternating",
            "D",
            (_pin(1, "+", 6, 0, 180), _pin(2, "-", -6, 0, 0), _pin(3, "AC1", 0, 6, 270), _pin(4, "AC2", 0, -6, 90)),
            (
                _line((4, 0), (0, 4), (-4, 0), (0, -4), (4, 0)),
                _line((0.8, 0), (-0.8, 0.9), (-0.8, -0.9), (0.8, 0), filled=True),
                _line((0.8, 0.9), (0.8, -0.9)),
            ),
            "",
            _footprints("Bridge_DIP"),
        ),
        SymbolDef(
            "Optocoupler",
            "Integrated circuits",
            "Optocoupler with transistor: 1 anode, 2 cathode, 3 emitter, 4 collector",
            "U",
            (_pin(1, "A", -6, 2, 0), _pin(2, "K", -6, -2, 0), _pin(3, "E", 6, -2, 180), _pin(4, "C", 6, 2, 180)),
            (
                _box(-4, -4, 4, 4),
                _line((-4, 2), (-2.5, 2), (-2.5, 0.7)),
                _line((-4, -2), (-2.5, -2), (-2.5, -0.7)),
                _line((-3.2, 0.7), (-1.8, 0.7), (-2.5, -0.7), (-3.2, 0.7), filled=True),
                _line((-3.2, -0.7), (-1.8, -0.7)),
                _line((-1.2, 0.3), (0.6, 0.3)),
                _line((0.1, 0.6), (0.6, 0.3), (0.1, 0)),
                _line((1.5, -1.2), (1.5, 1.2)),
                _line((1.5, 0.5), (2.8, 2), (4, 2)),
                _line((1.5, -0.5), (2.8, -2), (4, -2)),
            ),
            "",
            _footprints("DIP-4_"),
            show_names=False,
        ),
    ]
    found += [_segments(True), _segments(False)]
    found += [_dip_switch(n) for n in (2, 4, 8)]
    return found


def _segments(anode: bool) -> SymbolDef:
    """One digit with the pins of the usual 0.56 inch displays."""
    common, name = ("CA", "Anode") if anode else ("CC", "Cathode")
    order = ((7, "A"), (6, "B"), (4, "C"), (2, "D"), (1, "E"), (9, "F"), (10, "G"), (5, "DP"))
    pins = [_pin(n, called, -8, 8 - 2 * i, 0, 2) for i, (n, called) in enumerate(order)]
    pins += [_pin(3, common, -2, 12, 270, 2), _pin(8, common, 2, 12, 270, 2)]
    shapes = [_box(-6, -8, 6, 10)]

    def bar(x0: float, y0: float, x1: float, y1: float) -> SymbolShape:
        if y0 == y1:
            edge = (
                (x0, y0),
                (x0 + 0.4, y0 + 0.4),
                (x1 - 0.4, y0 + 0.4),
                (x1, y0),
                (x1 - 0.4, y0 - 0.4),
                (x0 + 0.4, y0 - 0.4),
            )
        else:
            edge = (
                (x0, y0),
                (x0 + 0.4, y0 + 0.4),
                (x0 + 0.4, y1 - 0.4),
                (x0, y1),
                (x0 - 0.4, y1 - 0.4),
                (x0 - 0.4, y0 + 0.4),
            )
        return _line(*edge, edge[0], filled=True)

    left, right, low, mid, high = -1.5, 3, -5, 0, 5
    shapes += [bar(left + 0.15, y, right - 0.15, y) for y in (high, mid, low)]
    shapes += [bar(x, y + 0.15, x, y + 4.85) for x in (left, right) for y in (low, mid)]
    shapes.append(_circle(4.4, low, 0.35, filled=True))
    return SymbolDef(
        f"Display_7Segment_{name}",
        "Displays",
        f"7-segment display with one digit, common {name.casefold()}",
        "DS",
        tuple(pins),
        tuple(shapes),
        "",
        _footprints("Display_7Segment"),
        show_names=True,
    )


def _dip_switch(count: int) -> SymbolDef:
    """Switches in one package. The pins of each face each other."""
    top = count - 1 if count % 2 else count
    pins = [_pin(i + 1, "", -5, top - 2 * i, 0, 2) for i in range(count)]
    pins += [_pin(2 * count - i, "", 5, top - 2 * i, 180, 2) for i in range(count)]
    shapes = [_box(-3, top - 2 * count, 3, top + 2)]
    for i in range(count):
        y = top - 2 * i
        shapes += [_line((-3, y), (-1.6, y)), _line((1.6, y), (3, y)), _box(-1.6, y - 0.55, 1.6, y + 0.55)]
        shapes.append(
            _line((-1.6, y - 0.55), (-0.2, y - 0.55), (-0.2, y + 0.55), (-1.6, y + 0.55), (-1.6, y - 0.55), filled=True)
        )
    return SymbolDef(
        f"Switch_DIP_{count:02d}",
        "Switches",
        f"DIP switch with {count} switches: pin 1 faces pin {2 * count}",
        "SW",
        tuple(pins),
        tuple(shapes),
        "",
        _footprints(f"DIP-{2 * count}_"),
    )


def _build() -> list[SymbolDef]:
    lib = [_power("GND", ground=True)]
    lib += [_power(n) for n in ("VCC", "VDD", "+3V3", "+5V", "+9V", "+12V")]
    lib.append(_power("AGND", ground=True))

    zigzag = [(-2, 0), (-1.67, 0.8), (-1, -0.8), (-0.33, 0.8), (0.33, -0.8), (1, 0.8), (1.67, -0.8), (2, 0)]
    lib.append(_two_pin("Resistor", "Passive", "Resistor", "R", [_line(*zigzag)], _footprints("R_0805", "R_")))
    plates = [_line((-0.4, -1.5), (-0.4, 1.5)), _line((0.4, -1.5), (0.4, 1.5))]
    lib.append(
        _two_pin(
            "Capacitor", "Passive", "Capacitor, not polarised", "C", plates, _footprints("C_0805", "C_"), inner=0.4
        )
    )
    plus = [_line((-1.8, 1.2), (-1.0, 1.2)), _line((-1.4, 0.8), (-1.4, 1.6))]
    lib.append(
        _two_pin(
            "Capacitor_Polarised",
            "Passive",
            "Electrolytic capacitor, pin 1 positive",
            "C",
            [*plates, _line((0.4, 1.5), (0.7, 1.5)), _line((0.4, -1.5), (0.7, -1.5)), *plus],
            _footprints("CP_Radial_D6.3", "CP_"),
            ("+", "-"),
            0.4,
        )
    )
    # Half circles as polylines, so that every shape turns and mirrors the same way.
    bumps = [(-2.0, 0.0)]
    for c in (-1.5, -0.5, 0.5, 1.5):
        bumps += [(c - 0.35, 0.35), (c, 0.5), (c + 0.35, 0.35), (c + 0.5, 0)]
    lib.append(_two_pin("Inductor", "Passive", "Inductor", "L", [_line(*bumps)], _footprints("L_")))
    lib.append(
        _two_pin(
            "Crystal",
            "Passive",
            "Crystal, two pins",
            "Y",
            [_box(-0.5, -1.4, 0.5, 1.4), _line((-1, -1.2), (-1, 1.2)), _line((1, -1.2), (1, 1.2))],
            _footprints("Crystal_"),
            inner=1,
        )
    )

    # Diodes: pin 1 is the cathode, on the left.
    diode = [_line((1, 1), (1, -1), (-1, 0), (1, 1), filled=True), _line((-1, -1), (-1, 1))]
    ka = ("K", "A")
    lib.append(_two_pin("Diode", "Diodes", "Diode, pin 1 cathode", "D", diode, _footprints("D_"), ka, 1))
    lib.append(
        _two_pin(
            "Diode_Schottky",
            "Diodes",
            "Schottky diode, pin 1 cathode",
            "D",
            [diode[0], _line((-0.5, 0.7), (-0.5, 1), (-1, 1), (-1, -1), (-1.5, -1), (-1.5, -0.7))],
            _footprints("D_"),
            ka,
            1,
        )
    )
    lib.append(
        _two_pin(
            "Diode_Zener",
            "Diodes",
            "Zener diode, pin 1 cathode",
            "D",
            [diode[0], _line((-0.6, 1.3), (-1, 1), (-1, -1), (-1.4, -1.3))],
            _footprints("D_"),
            ka,
            1,
        )
    )
    arrows = [_line((x, 1.3), (x - 1, 2.3)) for x in (0.2, 1.0)]
    heads = [_line((x - 0.5, 2.3), (x - 1, 2.3), (x - 1, 1.8)) for x in (0.2, 1.0)]
    lib.append(
        _two_pin(
            "LED",
            "Diodes",
            "Light-emitting diode, pin 1 cathode",
            "D",
            [*diode, *arrows, *heads],
            _footprints("LED_0805", "LED_"),
            ka,
            1,
        )
    )

    # Transistors use the usual SOT-23 pinouts. Other packages differ, so only SOT-23 is suggested.
    small = _footprints("SOT-23")[:1]
    for kind, tip in (("NPN", True), ("PNP", False)):
        head = (
            _line((1.05, -1.65), (1.6, -1.6), (1.25, -1.15), (1.05, -1.65), filled=True)
            if tip
            else _line((0.6, 0.75), (1.1, 0.75), (0.8, 1.2), (0.6, 0.75), filled=True)
        )
        emitter = (2, -4, 90) if tip else (2, 4, 270)
        collector = (2, 4, 270) if tip else (2, -4, 90)
        lib.append(
            SymbolDef(
                f"Transistor_{kind}",
                "Transistors",
                f"{kind} transistor with SOT-23 pins: 1 base, 2 emitter, 3 collector",
                "Q",
                (_pin(1, "B", -4, 0, 0, 4, P.INPUT), _pin(2, "E", *emitter, 2), _pin(3, "C", *collector, 2)),
                (
                    _line((0, -1.4), (0, 1.4)),
                    _line((0, 0.6), (2, 2)),
                    _line((0, -0.6), (2, -2)),
                    _circle(0.8, 0, 2.4),
                    head,
                ),
                "",
                small,
            )
        )
    for kind, tip in (("NMOS", True), ("PMOS", False)):
        head = (
            _line((0.4, 0), (1.1, 0.4), (1.1, -0.4), (0.4, 0), filled=True)
            if tip
            else _line((1.4, 0), (0.7, 0.4), (0.7, -0.4), (1.4, 0), filled=True)
        )
        source = (2, -4, 90) if tip else (2, 4, 270)
        drain = (2, 4, 270) if tip else (2, -4, 90)
        body = (2, -1.2) if tip else (2, 1.2)
        lib.append(
            SymbolDef(
                f"MOSFET_{kind}",
                "Transistors",
                f"{kind} transistor with SOT-23 pins: 1 gate, 2 source, 3 drain",
                "Q",
                (_pin(1, "G", -4, 0, 0, 3.5, P.INPUT), _pin(2, "S", *source, 2), _pin(3, "D", *drain, 2)),
                (
                    _line((-0.5, -1.4), (-0.5, 1.4)),
                    _line((0.2, 0.8), (0.2, 1.6)),
                    _line((0.2, -0.4), (0.2, 0.4)),
                    _line((0.2, -1.6), (0.2, -0.8)),
                    _line((0.2, 1.2), (2, 1.2), (2, 2)),
                    _line((0.2, -1.2), (2, -1.2), (2, -2)),
                    _line((0.2, 0), (2, 0), body),
                    _circle(0.8, 0, 2.5),
                    head,
                ),
                "",
                small,
            )
        )

    lib.append(
        _two_pin(
            "Button",
            "Switches",
            "Push button, normally open",
            "SW",
            [_circle(-1.6, 0, 0.4), _circle(1.6, 0, 0.4), _line((-2, 1), (2, 1)), _line((0, 1), (0, 1.9))],
            _footprints("Button_"),
            inner=2,
        )
    )

    lib += _everyday()

    for n in (2, 3, 4, 5, 6, 8, 10):
        left = [(i + 1, "", P.PASSIVE) for i in range(n)]
        lib.append(
            _block(
                f"Connector_{n:02d}",
                "Connectors",
                f"Connector, {n} pins in one row",
                "J",
                [],
                left,
                1,
                "",
                _footprints(f"PinHeader_1x{n:02d}_", f"TerminalBlock_{n}P", f"WireToBoard_{n}P"),
            )
        )
    for rows in (2, 3, 5, 8, 10):
        odd = [(2 * i + 1, "", P.PASSIVE) for i in range(rows)]
        even = [(2 * i + 2, "", P.PASSIVE) for i in range(rows)]
        lib.append(
            _block(
                f"Connector_2x{rows:02d}",
                "Connectors",
                f"Connector, two rows of {rows}, odd pins on the left",
                "J",
                odd,
                even,
                2,
                "",
                _footprints(f"PinHeader_2x{rows:02d}_"),
            )
        )

    lib.append(
        _block(
            "NE555",
            "Integrated circuits",
            "Timer, 8 pins",
            "U",
            [
                (8, "VCC", P.POWER_IN),
                (4, "RESET", P.INPUT),
                (7, "DISCH", P.OPEN_COLLECTOR),
                (6, "THRES", P.INPUT),
                (2, "TRIG", P.INPUT),
            ],
            [(3, "OUT", P.OUTPUT), None, (5, "CTRL", P.PASSIVE), None, (1, "GND", P.POWER_IN)],
            6,
            "NE555",
            _footprints("DIP-8", "SOIC-8"),
        )
    )
    lib.append(
        _block(
            "LM358",
            "Integrated circuits",
            "Dual operational amplifier, 8 pins",
            "U",
            [(3, "IN1+", P.INPUT), (2, "IN1-", P.INPUT), (5, "IN2+", P.INPUT), (6, "IN2-", P.INPUT)],
            [(1, "OUT1", P.OUTPUT), (8, "V+", P.POWER_IN), (4, "V-", P.POWER_IN), (7, "OUT2", P.OUTPUT)],
            6,
            "LM358",
            _footprints("DIP-8", "SOIC-8"),
        )
    )
    lib.append(
        _block(
            "Regulator_IN_GND_OUT",
            "Integrated circuits",
            "Voltage regulator: 1 input, 2 ground, 3 output (78xx style)",
            "U",
            [(1, "IN", P.POWER_IN), (2, "GND", P.POWER_IN)],
            [(3, "OUT", P.POWER_OUT)],
            4,
            "",
            _footprints("TO-220-3"),
        )
    )
    lib.append(
        _block(
            "Regulator_GND_OUT_IN",
            "Integrated circuits",
            "Voltage regulator: 1 ground, 2 output, 3 input (1117 style)",
            "U",
            [(3, "IN", P.POWER_IN), (1, "GND", P.POWER_IN)],
            [(2, "OUT", P.POWER_OUT)],
            4,
            "",
            _footprints("SOT-223"),
        )
    )
    packages = {
        8: ("DIP-8", "SOIC-8"),
        14: ("DIP-14", "SOIC-14", "TSSOP-14"),
        16: ("DIP-16", "SOIC-16", "TSSOP-16"),
        20: ("TSSOP-20",),
        28: ("DIP-28",),
    }
    for n, names in packages.items():
        left, right = _dip_order(n, [("", P.UNSPECIFIED)] * n)
        lib.append(
            _block(
                f"IC_{n}",
                "Integrated circuits",
                f"Generic {n}-pin circuit, pins in package order",
                "U",
                left,
                right,
                4,
                "",
                _footprints(*names),
            )
        )
    # Sources exist only for the simulation. They have no footprint and never reach the board.
    for name, text, value, inside in (
        ("Source_Voltage", "Voltage source for the simulation, pin 1 positive", "5V", _circle(0, 0, 2)),
        (
            "Source_Current",
            "Current source for the simulation, drives its current out of pin 1",
            "1mA",
            _circle(0, 0, 2),
        ),
    ):
        marks = [_line((-1.4, 0), (-0.6, 0)), _line((-1, -0.4), (-1, 0.4)), _line((0.6, 0), (1.4, 0))]
        if name == "Source_Current":
            marks = [_line((1.2, 0), (-1.2, 0)), _line((-0.5, 0.6), (-1.2, 0), (-0.5, -0.6))]
        prefix = "V" if name == "Source_Voltage" else "I"
        drawn = _two_pin(name, SIMULATION, text, prefix, [inside, *marks], (), ("+", "-"))
        lib.append(replace(drawn, value=value))
    return lib


@cache
def builtin_symbols() -> dict[str, SymbolDef]:
    return {s.name: s for s in _build()}


#: Symbols that the user drew.
_own: dict[str, SymbolDef] = {}
_all: dict[str, SymbolDef] | None = None


def set_own_symbols(parts: Mapping[str, SymbolDef]) -> None:
    """Take over the user's own symbols. Their names never clash with built-in ones."""
    global _own, _all
    _own, _all = dict(parts), None


def own_symbols() -> dict[str, SymbolDef]:
    return _own


def symbol_library() -> dict[str, SymbolDef]:
    """Every symbol that can be placed. The result must not be changed."""
    global _all
    found = _all
    if found is None:
        found = _all = {**builtin_symbols(), **_own}
    return found


def search_symbols(text: str) -> list[SymbolDef]:
    """The user's own and the built-in symbols that contain every word."""
    known = (*_own.values(), *builtin_symbols().values())
    return [s for s in known if matches(text, s.name, s.category, s.description)]


_IN = re.compile(
    r"^(?:[A-Z]*IN\d*|I\d+|EN\w*|N?RST\w*|N?RESET\w*|SHDN|SDA\d*|SCL\d*|SCK|CLK\w*|MOSI|N?CS\d*|RXD?\d*|FB|ADJ|XTAL\d|OSC\w*|IN[+-].*)$"
)
_OUT = re.compile(r"^(?:[A-Z]*OUT\w*|O\d+|SW\d*|LX|PH|TXD?\d*|MISO|Q\d*|BST|BOOT|PG|DO)$")
_SUPPLY_PIN = re.compile(
    r"^(?:[ADPV]?V(?:CC|DD|EE|SS|IN|S|M|BAT|BUS|REF|IO)\w*|V[+-]|[ADPS]?GND\d*|VSS\w*|\+?\d+V\d*)$"
)
_GROUND_PIN = re.compile(r"^(?:[ADPS]?GND\d*|[ADP]?VSS\w*|V-|VEE)$")


#: The category of rectangles that stand for parts that the library does not have.
BLOCKS = "Integrated circuits"


def block_symbol(name: str, pins: Sequence[tuple[str, str]], prefix: str = "U", text: str = "") -> SymbolDef:
    """A rectangle for a part that the library does not have, with its ``pins`` as (number, name).

    Supplies go to the top left and grounds to the bottom left, inputs to the left and outputs to the right.
    """
    left: list[tuple[str, str, P] | None] = []
    right: list[tuple[str, str, P] | None] = []
    top, bottom, free = [], [], []
    for number, called in pins:
        plain = called.strip().upper().lstrip("/~!")
        entry = (number, called, P.POWER_IN if _SUPPLY_PIN.match(plain) else P.UNSPECIFIED)
        if _GROUND_PIN.match(plain):
            bottom.append(entry)
        elif entry[2] is P.POWER_IN:
            top.append(entry)
        elif _OUT.match(plain):
            right.append(entry)
        elif _IN.match(plain):
            left.append(entry)
        else:
            free.append(entry)
    fixed = len(top) + len(bottom)
    for entry in free:
        (left if len(left) + fixed <= len(right) else right).append(entry)
    left = [*top, *([None] if top and left else []), *left, *([None] if bottom and (left or top) else []), *bottom]

    def longest(side: Sequence[tuple[str, str, P] | None]) -> int:
        return max((len(e[1]) for e in side if e), default=0)

    width = max(4, math.ceil((0.75 * (longest(left) + longest(right)) + 3) / 2))
    footprints = tuple(n for n, f in footprint_library().items() if set(f.pad_numbers) == {p for p, _ in pins})
    drawn = _block(name, BLOCKS, text or f"{name}, {len(pins)} pins", prefix, left, right, width)
    return replace(drawn, footprints=footprints)


def supply_symbol(name: str) -> SymbolDef:
    """The symbol of a supply or ground, also for names that the library does not have."""
    known = next((s for s in symbol_library().values() if s.power and s.value.casefold() == name.casefold()), None)
    return known or _power(name, ground=is_ground(name))


def is_ground(name: str) -> bool:
    return bool(re.fullmatch(r"[ADPS]?GND\w*|[ADP]?VSS\w*|0V|EARTH|CHASSIS", name.strip().upper()))


def is_supply(name: str) -> bool:
    """Whether a net name is one that people draw with a supply or ground symbol."""
    text = name.strip().upper()
    supply = r"[+-]?\d+(?:[.V]\d*)?V?\w{0,4}|[ADPV]?V(?:CC|DD|EE|IN|BAT|BUS|SYS|PP|M|S|MOT|SUPPLY)[\w+-]*|\+?BATT?\+?|V[+-]|\+V\w*"
    return is_ground(name) or bool(re.fullmatch(supply, text) and re.search(r"[VB]", text))


def pin_way(name: str) -> str:
    """Whether a pin with this name usually takes a signal ("in") or gives one ("out"). Nothing when it does not say."""
    plain = name.strip().upper().lstrip("/~!")
    return "out" if _OUT.match(plain) else "in" if _IN.match(plain) else ""
