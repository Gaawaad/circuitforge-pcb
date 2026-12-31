"""Built-in schematic symbols.

Generic parts carry no ratings and no manufacturer data. The few symbols
named after a real device (NE555, LM358) use its published pinout.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import replace
from functools import cache

from .library import builtin_library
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
def symbol_library() -> dict[str, SymbolDef]:
    return {s.name: s for s in _build()}


def search_symbols(text: str) -> list[SymbolDef]:
    """Symbols whose name, category or description contain every word."""
    words = text.casefold().split()
    return [
        s
        for s in symbol_library().values()
        if all(w in f"{s.name} {s.category} {s.description}".casefold() for w in words)
    ]
