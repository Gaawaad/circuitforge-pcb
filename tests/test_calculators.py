"""Calculators against values worked out by hand or known from the standards."""

from __future__ import annotations

import math

import pytest

from circuitforge.core.calculators import (
    CALCULATORS,
    OUNCE,
    InputError,
    calculator,
    divider_pairs,
    trace_area,
    trace_current,
)
from circuitforge.core.decoupling import advice, supply_pins
from circuitforge.core.example import build_example
from circuitforge.core.quantity import format_quantity, parse_quantity

SCALE = {"mm": 1e-3, "um": 1e-6}


def values(key, **changes):
    found = {}
    for f in calculator(key).fields:
        if f.choices:
            found[f.key] = f.choices[int(f.default)][1]
        elif f.unit in ("K", "K/W"):
            found[f.key] = float(f.default)
        else:
            found[f.key] = float(f.default) * SCALE[f.unit] if f.unit in SCALE else parse_quantity(f.default, f.unit)
    return found | changes


def result(key, label, **changes):
    return next(r.value for r in calculator(key).run(values(key, **changes)) if r.label == label)


@pytest.mark.parametrize("key", [c.key for c in CALCULATORS])
def test_defaults_give_a_result_and_everything_is_documented(key):
    c = calculator(key)
    rows = c.run(values(key))
    assert any(r.main for r in rows) and all(math.isfinite(r.value) for r in rows)
    assert c.formula and c.assumptions and c.about
    for f in c.fields:
        if not f.choices and f.unit != "°C" and not f.zero:
            with pytest.raises(InputError):
                c.run(values(key, **{f.key: 0.0}))


def test_trace_width_after_ipc_2221():
    # (1 / (0.048 * 10^0.44))^(1/0.725) = 16.3 square mils, over 1.37 mil of copper
    assert result("trace-width", "Least width", current=1.0, rise=10.0, thickness=OUNCE) == pytest.approx(
        0.302e-3, rel=0.01
    )
    assert trace_current(trace_area(3.0, 20), 20) == pytest.approx(3)
    assert trace_area(1, 10, inner=True) / trace_area(1, 10) == pytest.approx(2 ** (1 / 0.725))


def test_voltage_drop_of_a_known_trace():
    # 100 mm of 0.5 mm wide 35 µm copper at 20 °C: 1.724e-8 * 0.1 / (0.5e-3 * 34.8e-6)
    drop = result(
        "voltage-drop",
        "Voltage drop",
        current=1.0,
        length=0.1,
        width=0.5e-3,
        thickness=OUNCE,
        temperature=20.0,
        back=0.0,
    )
    assert drop == pytest.approx(0.09908, rel=1e-3)


def test_heat():
    assert result(
        "power", "Junction temperature", voltage=7.0, current=0.1, resistance=65.0, ambient=25.0
    ) == pytest.approx(70.5)


def test_divider_finds_the_best_pair():
    e24 = calculator("divider").fields
    assert e24
    from circuitforge.core.calculators import E24

    upper, lower, output = divider_pairs(10, 5, 20e3, 0, E24)[0]
    assert upper == lower and output == 5
    upper, lower, output = divider_pairs(12, 3.3, 10e3, 0, E24)[0]
    assert output == pytest.approx(12 * lower / (upper + lower)) and abs(output / 3.3 - 1) < 0.02
    loaded = divider_pairs(12, 3.3, 10e3, 10e3, E24)[0]
    both = loaded[1] * 10e3 / (loaded[1] + 10e3)
    assert loaded[2] == pytest.approx(12 * both / (loaded[0] + both))
    with pytest.raises(InputError):
        calculator("divider").run(values("divider", output=20.0))


def test_led_resistor():
    # (9 V - 2 V) / 15 mA = 467 ohm, so 470 ohm in E24
    assert result("led", "Resistor", supply=9.0, forward=2.0, current=15e-3, count=1.0) == 470
    with pytest.raises(InputError):
        calculator("led").run(values("led", supply=3.0, forward=2.0, count=2.0))


def test_filter():
    assert result("rc-filter", "Calculated", frequency=1000.0, capacitor=100e-9) == pytest.approx(1591.5, rel=1e-3)


@pytest.mark.parametrize(
    ("text", "unit", "value"),
    [
        ("4k7", "Ω", 4700), ("4R7", "Ω", 4.7), ("100n", "F", 1e-7), ("10uF 25V", "F", 1e-5), ("2.2 MΩ", "Ω", 2.2e6),
        ("1meg", "Ω", 1e6), ("5m", "Ω", 5e-3), ("1,5", "V", 1.5), ("-12V", "V", -12), ("1e-3", "A", 1e-3),
    ],
)  # fmt: skip
def test_quantities(text, unit, value):
    assert parse_quantity(text, unit) == pytest.approx(value)


@pytest.mark.parametrize(
    ("text", "unit"), [("", ""), ("abc", ""), ("10V", "A"), ("1x", ""), ("1e999", ""), ("ten", "V")]
)
def test_quantities_that_are_refused(text, unit):
    with pytest.raises(ValueError):
        parse_quantity(text, unit)


def test_quantities_survive_a_round_trip():
    for value in (1e-12, 4.7e-9, 0.0123, 1.0, 999.6, 47e3, 3.3e9, -5.0):
        text = format_quantity(value, "V", 4)
        assert parse_quantity(text.replace("−", "-"), "V") == pytest.approx(value, rel=1e-3)


def test_supply_pins_of_the_example():
    project = build_example()
    pin = supply_pins(project.schematic, project.board)[0]
    assert (pin.circuit, pin.pin, pin.net) == ("U1", "8", "VCC") and pin.capacitors[0][0] == "C3"
    said, wrong = advice(pin)
    assert wrong and "7.5 mm" in said
