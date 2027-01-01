"""Engineering calculators.

Every calculator is a plain function from named numbers in SI units to rows of
results, with its formula, its assumptions and its limits as text beside it, so
that the window, the documentation and the tests all describe the same thing.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from itertools import pairwise

from .impedance import Surroundings, differential, single, width_for
from .quantity import format_quantity as fmt
from .quantity import parse_quantity

#: Resistivity of copper at 20 °C, and its change per kelvin.
COPPER = 1.724e-8
COPPER_CHANGE = 0.00393
MM = 1e-3
UM = 1e-6
MIL = 25.4e-6
_SCALE = {"mm": MM, "um": UM}
OUNCE = 34.8e-6  # thickness of 1 oz/ft² of copper

E12 = (1.0, 1.2, 1.5, 1.8, 2.2, 2.7, 3.3, 3.9, 4.7, 5.6, 6.8, 8.2)
E24: tuple[float, ...] = (1.0, 1.1, 1.2, 1.3, 1.5, 1.6, 1.8, 2.0, 2.2, 2.4, 2.7, 3.0)
E24 += (3.3, 3.6, 3.9, 4.3, 4.7, 5.1, 5.6, 6.2, 6.8, 7.5, 8.2, 9.1)
E96 = tuple(round(10 ** (k / 96), 2) for k in range(96))
SERIES: dict[str, tuple[float, ...]] = {"E12 (10 %)": E12, "E24 (5 %)": E24, "E96 (1 %)": E96}
POWER_RATINGS = (0.063, 0.1, 0.125, 0.25, 0.5, 1.0, 2.0, 3.0, 5.0)


class InputError(ValueError):
    """A value makes no sense; the message is meant for the user."""


Values = Mapping[str, float]


@dataclass(frozen=True, slots=True)
class Field:
    key: str
    label: str
    unit: str
    default: str  # as the user would type it
    tip: str = ""
    choices: tuple[tuple[str, float], ...] = ()  # then it is a list
    zero: bool = False  # whether 0 is allowed

    def read(self, text: str) -> float:
        """What was typed, in SI units. Raises :class:`InputError`."""
        try:
            if self.unit in _SCALE:
                return float(text.replace(",", ".")) * _SCALE[self.unit]
            if self.unit in ("K", "K/W"):  # not a prefix
                return float(text.replace(",", "."))
            return parse_quantity(text, self.unit)
        except ValueError as exc:
            raise InputError(f"{self.label}: type a number such as {self.default}") from exc


@dataclass(frozen=True, slots=True)
class Row:
    label: str
    text: str
    value: float = 0.0  # in SI units
    main: bool = False
    warning: bool = False


@dataclass(frozen=True, slots=True)
class Calculator:
    key: str
    title: str
    about: str
    fields: tuple[Field, ...]
    work: Callable[[Values], list[Row]]
    formula: str
    assumptions: tuple[str, ...]

    def run(self, values: Values) -> list[Row]:
        for field in self.fields:
            value = values[field.key]
            if not field.choices and not field.unit == "°C" and (value < 0 or (value == 0 and not field.zero)):
                raise InputError(f"{field.label} must be {'zero or more' if field.zero else 'more than zero'}")
        try:
            return self.work(values)
        except (ZeroDivisionError, OverflowError) as exc:
            raise InputError("These values are too extreme to calculate with") from exc


# -- traces --------------------------------------------------------------------


def trace_area(current: float, rise: float, inner: bool = False) -> float:
    """Copper cross-section in m² that a current needs for a temperature rise, after IPC-2221."""
    k = 0.024 if inner else 0.048
    return (current / (k * rise**0.44)) ** (1 / 0.725) * MIL * MIL


def trace_current(area: float, rise: float, inner: bool = False) -> float:
    """The current in A that warms copper of a cross-section in m² by ``rise`` kelvin, after IPC-2221."""
    k = 0.024 if inner else 0.048
    return k * rise**0.44 * (area / (MIL * MIL)) ** 0.725


def copper_resistance(length: float, area: float, temperature: float = 20.0) -> float:
    return COPPER * (1 + COPPER_CHANGE * (temperature - 20.0)) * length / area


def via_area(drill: float, plating: float) -> float:
    """Cross-section of the copper in a hole. ``drill`` is the finished diameter."""
    return math.pi * (drill + plating) * plating


def _in_ipc_range(current: float, rise: float, width: float) -> list[Row]:
    if current > 35 or not 10 <= rise <= 100 or width > 0.4 * 25.4 * MM:
        text = "Outside the range of the IPC-2221 charts (up to 35 A, 10 to 100 K, 10 mm), so this is extrapolated"
        return [Row("Caution", text, warning=True)]
    return []


def _trace_width(v: Values) -> list[Row]:
    inner = v["layer"] > 0
    area = trace_area(v["current"], v["rise"], inner)
    width = area / v["thickness"]
    hot = v["ambient"] + v["rise"]
    resistance = copper_resistance(v["length"], area, hot)
    return [
        Row("Least width", f"{width / MM:.3g} mm ({width / MIL:.3g} mil)", width, True),
        Row("Cross-section", f"{area / MM**2:.3g} mm²", area),
        Row("Copper temperature", f"{hot:.0f} °C", hot, warning=hot > 105),
        Row("Resistance", fmt(resistance, "Ω"), resistance),
        Row("Voltage drop", fmt(resistance * v["current"], "V"), resistance * v["current"]),
        Row("Power lost", fmt(resistance * v["current"] ** 2, "W"), resistance * v["current"] ** 2),
        *_in_ipc_range(v["current"], v["rise"], width),
    ]


def _voltage_drop(v: Values) -> list[Row]:
    area = v["width"] * v["thickness"]
    resistance = copper_resistance(v["length"], area, v["temperature"])
    there = resistance * v["current"]
    ways = 2 if v["back"] else 1
    drop = there * ways
    rows = [
        Row("Voltage drop", fmt(drop, "V"), drop, True),
        Row("Resistance", fmt(resistance * ways, "Ω"), resistance * ways),
        Row("Power lost", fmt(drop * v["current"], "W"), drop * v["current"]),
        Row("Current density", f"{v['current'] / area * MM**2:.3g} A/mm²", v["current"] / area),
        Row(
            "Current for 10 K rise",
            f"{fmt(trace_current(area, 10), 'A')} on an outer layer",
            trace_current(area, 10),
            warning=trace_current(area, 10) < v["current"],
        ),
    ]
    if v["supply"]:
        rows.insert(1, Row("Share of the supply", f"{100 * drop / v['supply']:.3g} %", drop / v["supply"]))
    return rows


def _via(v: Values) -> list[Row]:
    area = via_area(v["drill"], v["plating"])
    each = trace_current(area, v["rise"], v["layer"] > 0)
    count = max(1, math.ceil(v["current"] / each - 1e-9))
    resistance = copper_resistance(v["height"], area, v["ambient"] + v["rise"])
    width = trace_area(v["current"], v["rise"]) / v["thickness"]
    drop = v["current"] * resistance / count
    return [
        Row("Vias needed", str(count), count, True),
        Row("Current per via", fmt(each, "A"), each),
        Row("Copper in one via", f"{area / MM**2:.3g} mm²", area),
        Row("Resistance of one via", fmt(resistance, "Ω"), resistance),
        Row("Voltage drop", fmt(drop, "V"), drop),
        Row("Trace width to go with it", f"{width / MM:.3g} mm on an outer layer", width),
        *_in_ipc_range(v["current"], v["rise"], width),
    ]


# -- power ---------------------------------------------------------------------


def _impedance(v: Values) -> list[Row]:
    pair, inside = v["kind"] > 0, v["place"] > 0
    gap = v["gap"] if pair else None
    where = Surroundings(v["height"], v["er"], v["thickness"], second=v["height"] if inside else None)
    if v["er"] < 1:
        raise InputError("The dielectric constant is 1 for air and more for everything else")

    def ohms(width: float) -> float:
        return differential(width, gap, where) if gap else single(width, where)

    now = ohms(v["width"])
    rows = [Row("Impedance", f"{now:.1f} Ω", now, True)]
    if gap:
        half, alone = now / 2, single(v["width"], where)
        rows += [
            Row("Each trace to ground", f"{half:.1f} Ω, with the opposite signal on the other", half),
            Row("One trace alone", f"{alone:.1f} Ω", alone),
        ]
    wanted = width_for(v["wanted"], gap, where, 0.02 * MM, 20 * MM)
    if wanted is None:
        rows.append(Row(f"Width for {v['wanted']:g} Ω", "none between 0.02 and 20 mm", warning=True))
    else:
        rows.append(Row(f"Width for {v['wanted']:g} Ω", f"{wanted / MM:.3g} mm ({wanted / MIL:.3g} mil)", wanted))
    return rows


def _power(v: Values) -> list[Row]:
    power = v["voltage"] * v["current"]
    junction = v["ambient"] + power * v["resistance"]
    most = (v["limit"] - v["ambient"]) / v["resistance"]
    if v["limit"] <= v["ambient"]:
        raise InputError("The highest junction temperature must be above the ambient temperature")
    return [
        Row("Power turned into heat", fmt(power, "W"), power, True),
        Row("Junction temperature", f"{junction:.0f} °C", junction, True, junction > v["limit"]),
        Row(
            "Margin to the limit",
            f"{v['limit'] - junction:.0f} K",
            v["limit"] - junction,
            warning=junction > v["limit"],
        ),
        Row("Most power without more cooling", fmt(most, "W"), most),
        Row(
            "Thermal resistance needed",
            f"{(v['limit'] - v['ambient']) / power:.3g} K/W or less",
            (v["limit"] - v["ambient"]) / power,
        ),
    ]


# -- resistors and filters -----------------------------------------------------


def series_values(series: tuple[float, ...], low: float, high: float) -> list[float]:
    """Every value of a series from ``low`` to ``high``."""
    first, last = math.floor(math.log10(low)), math.floor(math.log10(high))
    found = [float(f"{m * 10.0**d:.6g}") for d in range(first, last + 1) for m in series]
    return [x for x in found if low * 0.999 <= x <= high * 1.001]


def nearest(series: tuple[float, ...], value: float) -> float:
    options = series_values(series, value / 11, value * 11)
    return min(options, key=lambda x: abs(math.log(x / value)))


def at_least(series: tuple[float, ...], value: float) -> float:
    """The smallest value of the series that is not below ``value``."""
    return next(x for x in series_values(series, value / 11, value * 11) if x >= value * (1 - 1e-9))


def _series(v: Values) -> tuple[float, ...]:
    return list(SERIES.values())[int(v["series"])]


def divider_pairs(
    supply: float, output: float, total: float, load: float, series: tuple[float, ...]
) -> list[tuple[float, float, float]]:
    """Resistor pairs (upper, lower, output), the closest to the wanted output first."""
    found = []
    for upper in series_values(series, total / 1000, total * 2):
        # The best lower resistor stands beside the exact one.
        wanted = upper * output / (supply - output)
        exact = wanted if not load else (load * wanted / (load - wanted) if load > wanted else 0)
        if exact <= 0:
            continue
        around = series_values(series, exact / 11, exact * 11)
        for lower in (next(p for p in pairwise(around) if p[0] <= exact <= p[1])) if len(around) > 1 else around:
            if not total / 2 <= upper + lower <= total * 2:
                continue
            both = lower * load / (lower + load) if load else lower
            found.append((upper, lower, supply * both / (upper + both)))
    return sorted(
        set(found), key=lambda p: (round(abs(p[2] - output) / output, 5), abs(math.log((p[0] + p[1]) / total)))
    )


def _divider(v: Values) -> list[Row]:
    if v["output"] >= v["supply"]:
        raise InputError("The output of a divider is always lower than its input")
    pairs = divider_pairs(v["supply"], v["output"], v["total"], v["load"], _series(v))
    if not pairs:
        raise InputError("No pair of this series fits. Choose a smaller total resistance")
    upper, lower, output = pairs[0]
    both = lower * v["load"] / (lower + v["load"]) if v["load"] else lower
    current = v["supply"] / (upper + both)
    error = 100 * (output / v["output"] - 1)
    rows = [
        Row("Upper resistor", fmt(upper, "Ω"), upper, True),
        Row("Lower resistor", fmt(lower, "Ω"), lower, True),
        Row("Output", f"{fmt(output, 'V', 4)} ({error:+.2f} %)", output),
        Row("Current from the input", fmt(current, "A"), current),
        Row(
            "Power in the upper one", fmt((v["supply"] - output) ** 2 / upper, "W"), (v["supply"] - output) ** 2 / upper
        ),
        Row("Power in the lower one", fmt(output**2 / lower, "W"), output**2 / lower),
        Row("Source resistance", fmt(upper * lower / (upper + lower), "Ω"), upper * lower / (upper + lower)),
    ]
    others = [f"{fmt(a, 'Ω')} and {fmt(b, 'Ω')}: {fmt(o, 'V', 4)}" for a, b, o in pairs[1:4]]
    return rows + ([Row("Other pairs", "\n".join(others))] if others else [])


def _led(v: Values) -> list[Row]:
    forward = v["forward"] * v["count"]
    if forward >= v["supply"]:
        raise InputError(f"The LEDs need {fmt(forward, 'V')}, which is more than the supply")
    exact = (v["supply"] - forward) / v["current"]
    chosen = at_least(_series(v), exact)
    current = (v["supply"] - forward) / chosen
    power = current * current * chosen
    rating = next((r for r in POWER_RATINGS if r >= 2 * power), None)
    rows = [
        Row("Resistor", fmt(chosen, "Ω"), chosen, True),
        Row("Calculated", fmt(exact, "Ω", 4), exact),
        Row("LED current", fmt(current, "A"), current),
        Row("Power in the resistor", fmt(power, "W"), power),
        Row(
            "Rating to choose",
            f"{fmt(rating, 'W')} or more" if rating else "more than 5 W",
            rating or 0.0,
            warning=not rating,
        ),
        Row("Power in each LED", fmt(current * v["forward"], "W"), current * v["forward"]),
    ]
    if v["supply"] - forward < 0.15 * v["supply"]:
        text = "Little voltage is left for the resistor, so the current changes a lot with the supply and the LED"
        rows.append(Row("Caution", text, warning=True))
    return rows


def _filter(v: Values) -> list[Row]:
    exact = 1 / (2 * math.pi * v["frequency"] * v["capacitor"])
    resistor = nearest(_series(v), exact)
    real = 1 / (2 * math.pi * resistor * v["capacitor"])
    tau = resistor * v["capacitor"]
    high = v["kind"] > 0

    def gain(f: float) -> float:
        ratio = f / real
        return 20 * math.log10((ratio if high else 1) / math.sqrt(1 + ratio * ratio))

    rows = [
        Row("Resistor", fmt(resistor, "Ω"), resistor, True),
        Row("Calculated", fmt(exact, "Ω", 4), exact),
        Row("Cut-off frequency (−3 dB)", fmt(real, "Hz"), real),
        Row("Time constant", fmt(tau, "s"), tau),
        Row("Settles to 1 % in", fmt(tau * math.log(100), "s"), tau * math.log(100)),
        Row("At a tenth of the cut-off", f"{gain(real / 10):.1f} dB", gain(real / 10)),
        Row("At ten times the cut-off", f"{gain(real * 10):.1f} dB", gain(real * 10)),
    ]
    if not 100 <= resistor <= 1e6:
        rows.append(Row("Caution", "Choose another capacitor for a resistor between 100 Ω and 1 MΩ", warning=True))
    return rows


def _decoupling(v: Values) -> list[Row]:
    need = v["step"] * v["time"] / v["dip"]
    resonance = 1 / (2 * math.pi * math.sqrt(v["inductance"] * v["capacitor"]))
    count = math.ceil(need / v["capacitor"] - 1e-9)
    kick = v["inductance"] * v["step"] / v["edge"]
    rows = [
        Row("Capacitance needed nearby", fmt(need, "F"), need, True),
        Row("Capacitors of the chosen size", str(max(1, count)), max(1, count), True),
        Row("Works well up to about", fmt(resonance, "Hz"), resonance),
        Row(
            "Dip from the inductance",
            f"{fmt(kick, 'V')} with one capacitor",
            kick,
            warning=kick > v["dip"],
        ),
        Row("Target impedance", fmt(v["dip"] / v["step"], "Ω"), v["dip"] / v["step"]),
    ]
    if kick > v["dip"]:
        rows.append(Row("Caution", "Shorter connections or several capacitors side by side are needed", warning=True))
    return rows


# -- the list ------------------------------------------------------------------

_LAYER = Field("layer", "Layer", "", "0", choices=(("Outer", 0.0), ("Inner", 1.0)))
_CURRENT = Field("current", "Current", "A", "1", "Continuous current, or the effective value")
_THICKNESS = Field(
    "thickness",
    "Copper thickness",
    "",
    "1",
    choices=(
        ("18 µm (½ oz)", OUNCE / 2),
        ("35 µm (1 oz)", OUNCE),
        ("70 µm (2 oz)", 2 * OUNCE),
        ("105 µm (3 oz)", 3 * OUNCE),
    ),
)
_RISE = Field("rise", "Temperature rise", "K", "10", "How much warmer than its surroundings the copper may get")
_AMBIENT = Field("ambient", "Ambient temperature", "°C", "25", "Around the board, inside its case")
_SERIES = Field("series", "Resistor series", "", "1", choices=tuple((n, float(i)) for i, n in enumerate(SERIES)))

_IPC = (
    "I = k · ΔT^0.44 · A^0.725, with I in A, ΔT in K, A in square mils, "
    "and k = 0.048 on outer or 0.024 on inner layers (IPC-2221)."
)
_IPC_NOTES = (
    "IPC-2221 is a curve through old measurements. It is on the safe side for most boards with planes. The newer "
    "IPC-2152 is more exact, but needs its charts.",
    "One trace on its own is assumed. Traces side by side warm each other.",
    "Finished copper is often thinner than its nominal value. Ask your board maker for the least thickness.",
)

CALCULATORS: tuple[Calculator, ...] = (
    Calculator(
        "trace-width",
        "Trace width",
        "How wide a trace must be for a current.",
        (_CURRENT, _RISE, _THICKNESS, _LAYER, Field("length", "Length", "mm", "50"), _AMBIENT),
        _trace_width,
        _IPC + " Width = A / thickness. Resistance as under Voltage drop.",
        _IPC_NOTES,
    ),
    Calculator(
        "voltage-drop",
        "Voltage drop",
        "What a trace loses between its ends.",
        (
            _CURRENT,
            Field("width", "Trace width", "mm", "0.5"),
            Field("length", "Length", "mm", "100"),
            _THICKNESS,
            Field("temperature", "Copper temperature", "°C", "40"),
            Field("back", "Way back", "", "0", choices=(("Not counted", 0.0), ("Same width and length", 1.0))),
            Field("supply", "Supply voltage", "V", "5", "0 when it does not matter", zero=True),
        ),
        _voltage_drop,
        "R = ρ · (1 + α · (T − 20 °C)) · length / (width · thickness), with ρ = 1.724·10⁻⁸ Ωm and α = 0.00393 / K. "
        "Drop = R · I.",
        (
            "Direct current. At high frequencies the current keeps to the surface and the drop is larger.",
            "Joints, connectors and vias add to it. The Vias calculator gives their share.",
        ),
    ),
    Calculator(
        "impedance",
        "Impedance",
        "The impedance of a trace, or of a differential pair, over a copper plane.",
        (
            Field("kind", "Traces", "", "1", choices=(("One trace", 0.0), ("Differential pair", 1.0))),
            Field("place", "Place", "", "0", choices=(("On the surface", 0.0), ("Between two planes", 1.0))),
            Field("wanted", "Wanted impedance", "Ω", "90", "USB 90, Ethernet, HDMI and LVDS 100, one trace usually 50"),
            Field("width", "Trace width", "mm", "0.28"),
            Field("gap", "Gap between the traces", "mm", "0.15", "Not used for one trace"),
            Field("height", "Distance to the plane", "mm", "0.21", "The thickness of the material between them"),
            Field("er", "Dielectric constant", "", "4.4", "About 4 to 4.6 for FR-4"),
            Field("thickness", "Copper thickness", "um", "35"),
        ),
        _impedance,
        "Impedance = √(L / C), from the electric field around the traces, which is worked out numerically (method of "
        "moments with mirror images).",
        (
            "Within about 1 % of the exact result for the shape that is given. The real board differs more: the "
            "thickness and the material vary, so manufacturers promise 10 % at best.",
            "Solder mask is left out. It lowers the impedance of traces on the surface by a few per cent.",
            "The plane reaches far to both sides without gaps. Other copper beside the traces is left out, and lowers "
            "the impedance when it is closer than about the distance to the plane.",
        ),
    ),
    Calculator(
        "vias",
        "Vias for a current",
        "How many vias a current needs, and the trace that goes with them.",
        (
            _CURRENT,
            _RISE,
            Field("drill", "Finished hole", "mm", "0.3"),
            Field("plating", "Copper in the hole", "um", "20", "Board makers promise 18 to 25 µm"),
            Field("height", "Board thickness", "mm", "1.6"),
            _THICKNESS,
            Field("layer", "Constant", "", "1", choices=(("Outer layer", 0.0), ("Inner layer (safer)", 1.0))),
            _AMBIENT,
        ),
        _via,
        "Cross-section = π · (hole + plating) · plating. "
        + _IPC
        + " Several vias are assumed to share the current equally.",
        (
            "IPC-2221 was not measured on vias. Using it with the constant for inner layers is a common and careful estimate.",
            "The first vias on the way take more than their share. Leave some margin.",
        ),
    ),
    Calculator(
        "power",
        "Heat and temperature",
        "Whether a part gets too hot.",
        (
            Field("voltage", "Voltage across the part", "V", "7", "For a linear regulator: input minus output"),
            Field("current", "Current through it", "A", "0.2"),
            Field("resistance", "Thermal resistance to air", "K/W", "60", "RθJA in the datasheet"),
            _AMBIENT,
            Field("limit", "Highest junction temperature", "°C", "125", "From the datasheet"),
        ),
        _power,
        "P = U · I. Junction temperature = ambient + P · RθJA.",
        (
            "RθJA in a datasheet belongs to a test board. On your board it can be twice as high with little copper around the part.",
            "Steady operation is assumed, not short pulses.",
        ),
    ),
    Calculator(
        "divider",
        "Voltage divider",
        "Two standard resistors for a wanted voltage.",
        (
            Field("supply", "Input voltage", "V", "12"),
            Field("output", "Wanted output", "V", "3.3"),
            Field(
                "total", "Total resistance, about", "Ω", "20k", "Both together. More saves current, less is steadier"
            ),
            Field("load", "Load resistance", "Ω", "0", "0 when nothing draws current from the output", zero=True),
            _SERIES,
        ),
        _divider,
        "Output = input · R2 / (R1 + R2), with the load in parallel to R2.",
        (
            "Resistors are taken as exact. With 1 % parts the output can be off by up to about 2 %.",
            "A divider is a reference, not a supply. Its output sinks when a load draws current.",
        ),
    ),
    Calculator(
        "led",
        "LED resistor",
        "The resistor in series with one or more LEDs.",
        (
            Field("supply", "Supply voltage", "V", "5"),
            Field(
                "forward",
                "Forward voltage of one LED",
                "V",
                "2",
                "From the datasheet. Red is about 2 V, blue and white 3 V",
            ),
            Field("current", "Wanted current", "A", "10m"),
            Field("count", "LEDs in series", "", "1"),
            _SERIES,
        ),
        _led,
        "R = (supply − number · forward voltage) / current, rounded up to the next standard value.",
        (
            "The forward voltage changes with current, temperature and from one LED to the next.",
            "The rating to choose is at least twice the power, which keeps the resistor cool.",
        ),
    ),
    Calculator(
        "rc-filter",
        "RC filter",
        "A resistor for a wanted cut-off frequency.",
        (
            Field("kind", "Type", "", "0", choices=(("Low-pass", 0.0), ("High-pass", 1.0))),
            Field("frequency", "Cut-off frequency", "Hz", "1k"),
            Field("capacitor", "Capacitor", "F", "100n"),
            _SERIES,
        ),
        _filter,
        "f = 1 / (2 · π · R · C). Beyond it the signal falls by 20 dB per decade.",
        (
            "The source has no resistance and nothing loads the output. Keep the source below and the load above ten times R.",
            "Capacitors are often 10 to 20 % off, and ceramic ones lose capacitance with voltage.",
        ),
    ),
    Calculator(
        "decoupling",
        "Decoupling",
        "Capacitors that keep a supply steady when a circuit suddenly draws current.",
        (
            Field("step", "Sudden extra current", "A", "100m"),
            Field("time", "Until the supply follows", "s", "100n"),
            Field("dip", "Allowed dip", "V", "50m"),
            Field("edge", "Rise time of the current", "s", "5n"),
            Field("capacitor", "Capacitor size", "F", "100n"),
            Field(
                "inductance",
                "Inductance of its connection",
                "H",
                "1.5n",
                "About 1 nH for the part and 1 nH for each millimetre of loop",
            ),
        ),
        _decoupling,
        "C = I · t / dip. Dip from the inductance = L · I / rise time. Resonance = 1 / (2 · π · √(L · C)).",
        (
            "A first estimate. The datasheet of the circuit has the last word.",
            "Usual practice: 100 nF at every supply pin, as close as possible, and one larger capacitor of 1 to 10 µF for each circuit.",
            "Ceramic capacitors lose much of their capacitance near their rated voltage.",
        ),
    ),
)


def calculator(key: str) -> Calculator:
    return next(c for c in CALCULATORS if c.key == key)
