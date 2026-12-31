"""Which simulation model stands for which part.

A symbol is a drawing with pins. A model is a set of equations. Generic parts
get a generic model, and that is always reported. A part without a model that
fits is never left out silently.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from ..core.quantity import format_quantity, has_prefix_or_unit, parse_quantity
from ..core.schematic import Symbol, SymbolDef
from .library import Library, UserModel
from .sources import SourceError, parse_source

#: Properties of a symbol that choose its model.
MODEL = "Simulation model"
PINS = "Simulation pins"
LEFT_OUT = "Left out"

THERMAL = 0.02585  # volts at 27 °C


class NoModel(ValueError):
    """There is no usable model; the message is meant for the user."""


@dataclass(slots=True)
class Use:
    """A part as it goes into the simulation."""

    title: str  # which model it is
    lines: Callable[[str, dict[str, str]], list[str]]  # (unique name, pin number -> node) -> SPICE lines
    note: str = ""  # what was assumed
    models: dict[str, str] = field(default_factory=dict)  # name -> text, written once
    generic: bool = False


def kind_of(symbol: SymbolDef) -> str:
    """What a symbol stands for, from its name, its prefix and its pins. Empty when that is not clear."""
    name = symbol.name.casefold()
    known = {
        "resistor": "r",
        "capacitor": "c",
        "capacitor_polarised": "c",
        "inductor": "l",
        "diode": "diode",
        "diode_schottky": "schottky",
        "diode_zener": "zener",
        "led": "led",
        "transistor_npn": "npn",
        "transistor_pnp": "pnp",
        "mosfet_nmos": "nmos",
        "mosfet_pmos": "pmos",
        "button": "switch",
        "crystal": "crystal",
        "source_voltage": "vsource",
        "source_current": "isource",
        "regulator_in_gnd_out": "regulator",
        "regulator_gnd_out_in": "regulator",
    }
    if name in known:
        return known[name]
    numbers = {p.number for p in symbol.pins}
    if numbers == set("12345678"):
        if re.search(r"555(?!\d)", name):
            return "timer"
        if re.search(r"(lm|ne|tl|mc|sa)?\d*(358|2904|4558|072|082|5532)(?!\d)", name):
            return "opamp"
    prefix = symbol.prefix.upper()
    if name.startswith("connector_") or prefix in ("J", "P", "CN", "CON", "TP", "H", "MH"):
        return "connector"
    if len(symbol.pins) == 2:
        if prefix in ("R", "C", "L"):
            return prefix.lower()
        if prefix == "D" and _roles(symbol, "diode"):
            return "led" if "led" in name else "diode"
        if prefix in ("SW", "S", "BTN", "K"):
            return "switch"
    if len(symbol.pins) == 3 and prefix in ("Q", "T", "TR"):
        return "transistor" if _roles(symbol, "npn") else "mosfet" if _roles(symbol, "nmos") else ""
    return ""


_ROLES: dict[str, tuple[tuple[str, ...], ...]] = {
    "diode": (("A", "ANODE", "+"), ("K", "C", "CATHODE", "-")),
    "npn": (("C",), ("B",), ("E",)),
    "nmos": (("D",), ("G",), ("S",)),
}
_SAME = {
    "pnp": "npn",
    "pmos": "nmos",
    "njf": "nmos",
    "pjf": "nmos",
    "led": "diode",
    "zener": "diode",
    "schottky": "diode",
}


def _roles(symbol: SymbolDef, kind: str) -> tuple[str, ...]:
    """Pin numbers in the order that SPICE wants: anode, cathode; collector, base, emitter; drain, gate, source."""
    found = []
    for names in _ROLES[_SAME.get(kind, kind)]:
        pins = [p.number for p in symbol.pins if p.name.strip().upper() in names]
        if len(pins) != 1:
            return ()
        found.append(pins[0])
    return tuple(found) if len(set(found)) == len(found) else ()


# -- models that come with the program -----------------------------------------


def _d(text: str) -> str:
    return f"D({text})"


GENERIC = {
    "cf_diode": _d("IS=2.5n N=1.75 RS=0.6 CJO=4p TT=5n BV=100 IBV=5u"),
    "cf_rectifier": _d("IS=10n N=1.8 RS=0.04 CJO=25p TT=3u BV=600 IBV=5u"),
    "cf_schottky": _d("IS=1u N=1.05 RS=0.08 CJO=100p TT=1n BV=40 IBV=100u"),
    "cf_npn": "NPN(IS=1e-14 BF=200 VAF=100 IKF=0.2 RB=10 RC=0.5 CJE=10p CJC=5p TF=0.5n TR=100n)",
    "cf_pnp": "PNP(IS=1e-14 BF=200 VAF=100 IKF=0.2 RB=10 RC=0.5 CJE=10p CJC=5p TF=0.5n TR=100n)",
    "cf_nmos": "NMOS(LEVEL=1 VTO=2 KP=0.2 RD=0.5 RS=0.5 LAMBDA=0.01 CBD=20p IS=1e-14 CGSO=3e-7 CGDO=1e-7)",
    "cf_pmos": "PMOS(LEVEL=1 VTO=-2 KP=0.2 RD=0.5 RS=0.5 LAMBDA=0.01 CBD=20p IS=1e-14 CGSO=3e-7 CGDO=1e-7)",
}
#: Forward voltage of LEDs at 10 mA.
COLORS = {
    "infrared": 1.2,
    "ir": 1.2,
    "red": 1.9,
    "orange": 2.0,
    "amber": 2.0,
    "yellow": 2.0,
    "green": 2.1,
    "blue": 3.0,
    "white": 3.0,
    "uv": 3.3,
}
#: Written for this program from the block diagram in the datasheets, not a maker's model.
TIMER = """.subckt cf_timer gnd trig out reset ctrl thres disch vcc
R1 vcc ctrl 5k
R2 ctrl low 5k
R3 low gnd 5k
Rs vcc gnd 1.6k
Bs want 0 V = V(reset,gnd) < 0.7 ? 0 : (V(trig) < V(low) ? 1 : (V(thres) > V(ctrl) ? 0 : (V(q) > 0.5 ? 1 : 0)))
Rq want q 1k
Cq q 0 100p
Bn nq 0 V = 1 - V(q)
S1 vcc a q 0 cf_sw
D1 a out cf_drop
S2 out gnd nq 0 cf_sw
S3 disch gnd nq 0 cf_sw
.model cf_sw SW(VT=0.5 VH=0.2 RON=10 ROFF=100MEG)
.model cf_drop D(IS=1e-14 N=2 CJO=5p)
.ends"""
OPAMP = """.subckt cf_opamp p n out vp vn
Ri p n 2MEG
B1 0 x I = 30u*tanh(V(p,n)*14.67)
Rx x mid 220MEG
Cx x 0 100p
Bm mid 0 V = (V(vp)+V(vn))/2
D1 x hi cf_clamp
D2 lo x cf_clamp
Bh hi 0 V = V(vp) - 1.5
Bl lo 0 V = V(vn) - 0.5
B2 o vn V = max(0.01, min(V(vp,vn) - 1.5, V(x) - V(vn)))
Vs o oo 0
Ro oo out 50
B3 vp vn I = max(I(Vs), 0)
Rq vp vn 20k
.model cf_clamp D(IS=1e-12 N=0.1)
.ends"""


def _two(symbol: Symbol) -> tuple[str, str]:
    a, b = symbol.symbol.pins
    return a.number, b.number


def _value(part: Symbol, unit: str, what: str) -> float:
    if not part.value.strip():
        raise NoModel(f"{part.ref} has no value")
    try:
        value = parse_quantity(part.value, unit)
    except ValueError as exc:
        raise NoModel(f"The value of {part.ref} is not {what}: {exc}") from exc
    if unit != "Ω" and not has_prefix_or_unit(part.value):
        raise NoModel(f"The value {part.value} of {part.ref} has no unit. Write for example 100n")
    if value < 0 or (value == 0 and unit != "Ω"):
        raise NoModel(f"The value of {part.ref} must be more than zero")
    return value


def _passive(part: Symbol, kind: str) -> Use:
    unit, what = {"r": ("Ω", "a resistance"), "c": ("F", "a capacitance"), "l": ("H", "an inductance")}[kind]
    value = _value(part, unit, what)
    a, b = _two(part)
    note = ""
    if value == 0:
        value, note = 1e-3, f"{part.ref} is calculated with 1 mΩ instead of zero"
    return Use(
        f"{ {'r': 'Resistor', 'c': 'Capacitor', 'l': 'Inductor'}[kind] } {format_quantity(value, unit)}",
        lambda name, node: [f"{kind.upper()}{name} {node[a]} {node[b]} {value!r}"],
        note,
    )


def _ordered(part: Symbol, kind: str) -> tuple[str, ...]:
    if roles := _roles(part.symbol, kind):
        return roles
    raise NoModel(f"It is not clear which pin of {part.ref} is which. Give the pin order in the simulation settings")


def _letter(kind: str) -> str:
    return {"npn": "Q", "pnp": "Q", "nmos": "M", "pmos": "M", "njf": "J", "pjf": "J"}.get(kind, "D")


def _device(part: Symbol, kind: str, model: str, text: str, title: str, note: str) -> Use:
    pins = _ordered(part, kind)
    letter = _letter(kind)

    def lines(name: str, node: dict[str, str]) -> list[str]:
        nodes = [node[p] for p in pins]
        if letter == "M":  # the substrate is joined to the source, as in every single transistor
            nodes.append(nodes[2])
        found = [f"{letter}{name} {' '.join(nodes)} {model}"]
        return found

    return Use(title, lines, note, {model: f".model {model} {text}"} if text else {}, generic=True)


def _named(part: Symbol, what: str) -> str:
    """How to say that a generic model takes the place of a certain part."""
    value = part.value.strip()
    called = f"{part.ref} ({value})" if value else part.ref
    return f"{called} is calculated as {what}"


def _diode(part: Symbol, kind: str) -> Use:
    value = part.value.upper()
    if kind == "schottky":
        model, what = "cf_schottky", "a generic Schottky diode, 40 V"
    elif re.search(r"1N400\d|1N54\d\d|\bS1[A-M]\b|M7\b", value):
        model, what = "cf_rectifier", "a generic rectifier diode, 600 V"
    else:
        model, what = "cf_diode", "a generic small silicon diode"
    return _device(part, "diode", model, GENERIC[model], what.removeprefix("a "), _named(part, what))


def _zener(part: Symbol, _kind: str) -> Use:
    match = re.search(r"(\d+)V(\d*)|(\d+(?:\.\d+)?)\s*V", part.value, re.IGNORECASE)
    if not match:
        raise NoModel(f"The value of {part.ref} does not give its Zener voltage. Write for example 5V1")
    volts = float(f"{match[1]}.{match[2] or 0}") if match[1] else float(match[3])
    if part.value[: match.start()].rstrip().endswith("."):
        volts = parse_quantity(re.findall(r"\d+\.\d+", part.value)[0])
    if not 1 <= volts <= 400:
        raise NoModel(f"{volts:g} V is not a usable Zener voltage for {part.ref}")
    name = f"cf_zener_{volts:g}".replace(".", "v")
    text = _d(f"IS=1e-14 N=1 RS=2 CJO=50p BV={volts!r} IBV=5m")
    what = f"a generic Zener diode with {volts:g} V at 5 mA"
    return _device(part, "diode", name, text, what.removeprefix("a "), _named(part, what))


def led_model(volts: float) -> tuple[str, str]:
    """A diode with this forward voltage at 10 mA."""
    emission = volts / (THERMAL * 36.84)  # keeps the saturation current at a harmless 1e-18 A
    return f"cf_led_{volts:g}".replace(".", "v"), _d(f"IS=1e-18 N={emission:.4f} RS=1 CJO=20p BV=5 IBV=10u")


def _led(part: Symbol, _kind: str, color: str = "") -> Use:
    words = re.findall(r"[a-z]+", part.value.casefold())
    found = color or next((w for w in words if w in COLORS), "")
    volts = COLORS[found or "red"]
    guess = "" if found else ". Its colour is not known, so red is assumed"
    name, text = led_model(volts)
    what = f"a generic {found or 'red'} LED with {volts:g} V at 10 mA"
    return _device(part, "diode", name, text, what.removeprefix("a "), _named(part, what) + guess)


_WORDS = {
    "npn": "a generic NPN transistor with a gain of 200",
    "pnp": "a generic PNP transistor with a gain of 200",
    "nmos": "a generic N-channel MOSFET that opens at 2 V",
    "pmos": "a generic P-channel MOSFET that opens at −2 V",
}


def _transistor(part: Symbol, kind: str) -> Use:
    model = f"cf_{kind}"
    what = _WORDS[kind]
    return _device(part, kind, model, GENERIC[model], what.removeprefix("a "), _named(part, what))


def _switch(part: Symbol, closed: bool) -> Use:
    a, b = _two(part)
    state = "closed" if closed else "open"
    return Use(
        f"switch, {state}",
        lambda name, node: [f"R{name} {node[a]} {node[b]} {'0.01' if closed else '1e9'}"],
        f"{part.ref} stays {state}",
    )


def _timer(part: Symbol, _kind: str) -> Use:
    return Use(
        "simplified 555 timer",
        lambda name, node: [f"X{name} {' '.join(node[str(n)] for n in range(1, 9))} cf_timer"],
        f"{part.ref} is a simplified bipolar 555: comparators, flip-flop, output and discharge transistor",
        {"cf_timer": TIMER},
        True,
    )


def _opamp(part: Symbol, _kind: str) -> Use:
    def lines(name: str, node: dict[str, str]) -> list[str]:
        return [
            f"X{name}a {node['3']} {node['2']} {node['1']} {node['8']} {node['4']} cf_opamp",
            f"X{name}b {node['5']} {node['6']} {node['7']} {node['8']} {node['4']} cf_opamp",
        ]

    note = f"{part.ref} is calculated as two simplified amplifiers like the LM358: 0.7 MHz, 0.3 V/µs, output up to 1.5 V below the supply"
    return Use("simplified dual amplifier", lines, note, {"cf_opamp": OPAMP}, True)


def regulator_voltage(value: str) -> float | None:
    """The output voltage that a name such as 7805, L78L33 or AMS1117-3.3 gives."""
    text = value.upper().replace(",", ".")
    if match := re.search(r"78[LMST]?(\d\d)", text):
        number = int(match[1])
        return 3.3 if number == 33 else float(number)
    if match := re.search(r"1117\w*?[-_ ](\d+(?:\.\d+)?)", text):
        number_ = float(match[1])
        return number_ / 10 if number_ >= 12 and "." not in match[1] and number_ != 12 else number_
    if match := re.search(r"(?<!\d)(\d+)V(\d+)|(?<!\d)(\d+(?:\.\d+)?)\s*V\b", text):
        return float(f"{match[1]}.{match[2]}") if match[1] else float(match[3])
    return None


def _regulator(part: Symbol, _kind: str) -> Use:
    volts = regulator_voltage(part.value)
    if not volts:
        raise NoModel(f"The value of {part.ref} does not give its output voltage. Write for example 7805 or 3.3V")
    drop = 1.1 if "1117" in part.value or part.symbol.name.endswith("GND_OUT_IN") else 2.0
    pin = {p.name.upper(): p.number for p in part.symbol.pins}

    def lines(name: str, node: dict[str, str]) -> list[str]:
        i, g, o = node[pin["IN"]], node[pin["GND"]], node[pin["OUT"]]
        return [
            f"B{name} a{name} {g} V = max(0, min({volts!r}, V({i},{g}) - {drop!r}))",
            f"V{name}s a{name} b{name} 0",
            f"R{name} b{name} {o} 0.05",
            f"F{name} {i} {g} V{name}s 1",
        ]

    note = (
        f"{part.ref} ({part.value}) is an ideal regulator for {volts:g} V that needs {drop:g} V more at its input. "
        "Its own consumption and its limits are not included"
    )
    return Use(f"ideal regulator, {volts:g} V", lines, note, {}, True)


def _source(part: Symbol, kind: str) -> Use:
    unit = "V" if kind == "vsource" else "A"
    try:
        source = parse_source(part.value, unit)
    except SourceError as exc:
        raise NoModel(f"{part.ref}: {exc}") from exc
    a, b = _two(part)
    letter = "V" if kind == "vsource" else "I"
    # A current source drives its current out of the + pin, while SPICE counts it through the source.
    first, second = (a, b) if letter == "V" else (b, a)
    return Use("source", lambda name, node: [f"{letter}{name} {node[first]} {node[second]} {source.spice()}"])


def _nothing(part: Symbol, text: str) -> Use:
    return Use("left out", lambda _name, _node: [], text)


_MAKERS: dict[str, Callable[[Symbol, str], Use]] = {
    "r": _passive,
    "c": _passive,
    "l": _passive,
    "diode": _diode,
    "schottky": _diode,
    "zener": _zener,
    "led": _led,
    "npn": _transistor,
    "pnp": _transistor,
    "nmos": _transistor,
    "pmos": _transistor,
    "timer": _timer,
    "opamp": _opamp,
    "regulator": _regulator,
    "vsource": _source,
    "isource": _source,
}
#: Models that the user can pick for a kind of part: label -> maker
_PICK: dict[str, Callable[[Symbol], Use]] = {
    "Switch open": lambda p: _switch(p, False),
    "Switch closed": lambda p: _switch(p, True),
    "Generic NPN": lambda p: _transistor(p, "npn"),
    "Generic PNP": lambda p: _transistor(p, "pnp"),
    "Generic NMOS": lambda p: _transistor(p, "nmos"),
    "Generic PMOS": lambda p: _transistor(p, "pmos"),
    "Generic diode": lambda p: _diode(p, "diode"),
    "Generic Schottky diode": lambda p: _diode(p, "schottky"),
    **{f"Generic {c} LED": lambda p, c=c: _led(p, "led", c) for c in COLORS if c != "ir"},
}
_PICKS_OF = {
    "switch": ("Switch open", "Switch closed"),
    "transistor": ("Generic NPN", "Generic PNP"),
    "mosfet": ("Generic NMOS", "Generic PMOS"),
    "diode": ("Generic diode", "Generic Schottky diode"),
    "led": tuple(k for k in _PICK if k.endswith("LED")),
}


def property_of(part: Symbol, name: str) -> str:
    folded = name.casefold()
    return next((v for k, v in part.properties if k.casefold() == folded), "")


def choices(part: Symbol, library: Library) -> list[str]:
    """Names of the models that the user can pick for a part, besides the automatic choice."""
    kind = kind_of(part.symbol)
    fits = {_SAME.get(kind, kind), kind} | ({"npn", "pnp"} if kind == "transistor" else set())
    fits |= {"nmos", "pmos", "njf", "pjf"} if kind == "mosfet" else set()
    count = len(part.symbol.pins)
    own = [m.name for m in library.models if m.kind in fits or (m.kind == "subckt" and len(m.nodes) <= count)]
    return [*_PICKS_OF.get(kind, ()), *own, LEFT_OUT]


def _own(part: Symbol, model: UserModel, library: Library) -> Use:
    order = property_of(part, PINS).replace(",", " ").split()
    numbers = [p.number for p in part.symbol.pins]
    text = {"": library.text}
    if order and (len(set(order)) != len(order) or not set(order) <= set(numbers)):
        raise NoModel(f"The simulation pins of {part.ref} must be pin numbers of the symbol, each once")
    if model.kind == "subckt":
        count = len(model.nodes)
        if not order:
            if len(numbers) != count:
                raise NoModel(
                    f"{part.ref} has {len(numbers)} pins and the model {model.name} has {count} "
                    f"({' '.join(model.nodes)}). Give the pin order in the simulation settings"
                )
            order = sorted(numbers, key=lambda n: (len(n), n))
            note = (
                f"The pins of {part.ref} were given to {model.name} in the order of their numbers. Check that it fits"
            )
        elif len(order) != count:
            raise NoModel(
                f"{model.name} needs {count} pins ({' '.join(model.nodes)}), but {part.ref} lists {len(order)}"
            )
        else:
            note = ""
        return Use(
            f"model {model.name}",
            lambda name, node: [f"X{name} {' '.join(node[p] for p in order)} {model.name}"],
            note,
            text,
        )
    if order:
        need = 2 if model.kind == "diode" else 3
        if len(order) != need:
            raise NoModel(f"{model.name} needs {need} pins, but {part.ref} lists {len(order)}")
        pins: Sequence[str] = order
    else:
        pins = _ordered(part, model.kind)
    letter = _letter(model.kind)

    def lines(name: str, node: dict[str, str]) -> list[str]:
        nodes = [node[p] for p in pins]
        if letter == "M" and not re.search(rf"\.model\s+{re.escape(model.name)}\s+VDMOS", library.text, re.IGNORECASE):
            nodes.append(nodes[2])
        return [f"{letter}{name} {' '.join(nodes)} {model.name}"]

    return Use(f"model {model.name}", lines, "", text)


def model_for(part: Symbol, library: Library) -> Use:
    """The model of a part: the user's choice, a model with the name of its value, or a generic one."""
    chosen = property_of(part, MODEL)
    kind = kind_of(part.symbol)
    if chosen:
        if chosen.casefold() == LEFT_OUT.casefold():
            return _nothing(part, f"{part.ref} is left out, as you chose. Its pins are open")
        if pick := next((v for k, v in _PICK.items() if k.casefold() == chosen.casefold()), None):
            return pick(part)
        if model := library.find(chosen):
            return _own(part, model, library)
        raise NoModel(f"{part.ref} should use the model {chosen}, which this project does not have")
    if kind not in ("r", "c", "l", "vsource", "isource") and (model := library.find(part.value)):
        return _own(part, model, library)
    if kind == "connector":
        return _nothing(part, f"{part.ref} is a connector. Nothing is connected to it from outside")
    if kind == "switch":
        return _switch(part, False)
    if kind in ("transistor", "mosfet"):
        raise NoModel(f"It is not clear which type {part.ref} is. Choose N or P in the simulation settings")
    if maker := _MAKERS.get(kind):
        return maker(part, kind)
    what = part.symbol.name.replace("_", " ")
    value = f" {part.value}" if part.value and part.value != part.symbol.name else ""
    raise NoModel(f"There is no simulation model for {part.ref} ({what}{value}). Add one, or leave the part out")
