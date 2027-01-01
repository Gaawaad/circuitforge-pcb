"""Makes the example projects in circuitforge/resources/examples from the lists of parts and connections below.

    python packaging/make_examples.py            all of them
    python packaging/make_examples.py lm386      only these
    python packaging/make_examples.py --sheets ethernet-board      only its sheets; the board stays

The schematic is drawn, the board arranged and routed by the same code that the program uses. A project is only
written when both rule checks have nothing to say about it.
"""

from __future__ import annotations

import sys
from collections.abc import Callable
from concurrent.futures import ProcessPoolExecutor
from dataclasses import replace
from pathlib import Path

from advanced_examples import ADVANCED, SMALLER
from example_form import CP5, CP6, CP8, T2, T3, Example, Parts, header, round_cap, small
from example_pages import draw_again, on_pages
from example_routes import draw_pairs, draw_traces, place_names, route, widen

from circuitforge.core import ops
from circuitforge.core.arrange import arrange, difference
from circuitforge.core.collection import collection
from circuitforge.core.connectivity import analyse
from circuitforge.core.document import Document
from circuitforge.core.drafting import Circuit, DraftNet, DraftPart, _Drawing, _matches, _put, _Tip
from circuitforge.core.drc import run_drc
from circuitforge.core.erc import run_erc
from circuitforge.core.library import builtin_library
from circuitforge.core.model import BoardInfo, Component, PadConnection, new_id
from circuitforge.core.project import Project, load, save
from circuitforge.core.repairs import repair_all
from circuitforge.core.rules import RULES_ID, AcceptedIssue, DesignRules, NetClass, NetLimits
from circuitforge.core.schematic import GRID, PinType, Symbol, SymbolDef
from circuitforge.core.simulation import SIM_ID, Analysis, Probe, SimSettings
from circuitforge.core.symbols import _block, _line, _pin, _two_pin, is_ground, supply_symbol, symbol_library
from circuitforge.core.sync import plan_board_update
from circuitforge.core.units import mm

FOLDER = Path(__file__).resolve().parents[1] / "circuitforge" / "resources" / "examples"
P = PinType

# -- symbols that the library does not have. They are saved inside the projects. --


def _resistive(name: str, text: str, prefix: str, extra: list) -> SymbolDef:
    body = symbol_library()["Resistor"].shapes
    return _two_pin(name, "Passive", text, prefix, [*body, *extra], ("PinHeader_1x02_P2.54",))


PHOTORESISTOR = _resistive(
    "Photoresistor",
    "Light-dependent resistor",
    "R",
    [_line((x, 2.6), (x + 0.9, 1.3)) for x in (-1.4, -0.4)]
    + [_line((x + 0.35, 1.45), (x + 0.9, 1.3), (x + 0.9, 1.85)) for x in (-1.4, -0.4)],
)
POTENTIOMETER = SymbolDef(
    "Potentiometer",
    "Passive",
    "Potentiometer, pin 2 is the wiper",
    "RV",
    (_pin(1, "", -4, 0, 0, 2), _pin(2, "", 0, -4, 90, 2.4), _pin(3, "", 4, 0, 180, 2)),
    (
        *symbol_library()["Resistor"].shapes,
        _line((-0.5, -1.7), (0, -0.7), (0.5, -1.7), (-0.5, -1.7), filled=True),
    ),
    "",
    ("PinHeader_1x03_P2.54",),
    show_pins=False,
)
LM386 = _block(
    "LM386",
    "Integrated circuits",
    "Audio power amplifier, 8 pins",
    "U",
    [(3, "IN+", P.INPUT), (2, "IN-", P.INPUT), None, (7, "BYPASS", P.PASSIVE), None, (4, "GND", P.POWER_IN)],
    [(6, "VS", P.POWER_IN), None, (5, "OUT", P.OUTPUT), None, (1, "GAIN", P.PASSIVE), (8, "GAIN", P.PASSIVE)],
    6,
    "LM386N-1",
    ("DIP-8_W7.62",),
)
CD4017 = _block(
    "CD4017",
    "Integrated circuits",
    "Decade counter with ten outputs, 16 pins",
    "U",
    [
        (16, "VDD", P.POWER_IN),
        None,
        (14, "CLK", P.INPUT),
        None,
        (13, "INHIBIT", P.INPUT),
        None,
        (12, "CARRY", P.OUTPUT),
        None,
        (15, "RESET", P.INPUT),
        (8, "VSS", P.POWER_IN),
    ],
    [(pin, f"Q{n}", P.OUTPUT) for n, pin in enumerate((3, 2, 4, 7, 10, 1, 5, 6, 9, 11))],
    6,
    "CD4017B",
    ("DIP-16_W7.62",),
)
_BI = P.BIDIRECTIONAL
ATMEGA = _block(
    "ATmega328P",
    "Integrated circuits",
    "8-bit microcontroller, 28 pins, with the pin names of Arduino",
    "U",
    [
        (7, "VCC", P.POWER_IN),
        None,
        (20, "AVCC", P.POWER_IN),
        None,
        (21, "AREF", P.PASSIVE),
        None,
        (1, "RESET", P.INPUT),
        None,
        (9, "XTAL1", P.PASSIVE),
        None,
        (10, "XTAL2", P.PASSIVE),
        None,
        None,
        None,
        *((23 + n, f"A{n}", _BI) for n in range(6)),
        None,
        (8, "GND", P.POWER_IN),
        None,
        None,
        (22, "GND", P.POWER_IN),
    ],
    [
        (2, "D0/RXD", _BI),
        (3, "D1/TXD", _BI),
        None,
        *((4 + n, f"D{2 + n}", _BI) for n in range(3)),
        *((11 + n, f"D{5 + n}", _BI) for n in range(5)),
        None,
        None,
        None,
        *((16 + n, name, _BI) for n, name in enumerate(("D10", "D11/MOSI", "D12/MISO", "D13/SCK"))),
    ],
    8,
    "ATmega328P",
    ("DIP-28_W7.62",),
)

# -- SPICE models, written for these examples from the block diagrams in the datasheets --

POT_MODEL = """* A potentiometer at {share:.0%} of its turn
.subckt POT_{ohms} a w b
Ra a w {a}
Rb w b {b}
.ends"""
LDR_MODEL = """* A light-dependent resistor at dusk: 2 k in daylight, ten times more every 4 seconds
.subckt LDR_DUSK a b
B1 a b I = V(a,b) / min(1e6, 2000 * 10 ** (time / 4))
.ends"""
LM386_MODEL = """* The LM386 without its limits of current: gain 20, or up to 200 with a capacitor from pin 1 to pin 8
.subckt LM386_SIMPLE g1 inn inp gnd out vs byp g8
R1 inp gnd 50k
R2 inn gnd 50k
R3 vs byp 15k
R4 byp gnd 15k
B1 e 0 V = V(inp,inn)
R5 e g1 150
R6 g1 g8 1350
V1 g8 0 0
B2 x 0 V = V(byp,gnd) + 30k * I(V1)
R7 x y 1k
C1 y 0 530p
B3 o gnd V = max(0.3, min(V(vs,gnd) - 0.9, V(y)))
R8 o out 0.2
R9 vs gnd 2.2k
.ends"""


def pot(ohms: int, share: float) -> str:
    return POT_MODEL.format(share=share, ohms=ohms, a=round(ohms * share), b=round(ohms * (1 - share)))


def cd4017_model() -> str:
    outputs = "\n".join(
        f"B{n} o{n} 0 V = abs(V(s) - {n}) < 0.5 ? V(vdd,vss) : 0\nR{n} o{n} q{n} 400" for n in range(10)
    )
    return f"""* A decade counter: two stores that take the number over from each other in turn
.subckt CD4017_SIMPLE q5 q1 q0 q2 q6 q7 q3 vss q8 q4 q9 co inh clk res vdd
Bg g 0 V = V(res,vss) > V(vdd,vss) / 2 ? 0 : 1
Bc c 0 V = (V(clk,vss) > V(vdd,vss) / 2) && (V(inh,vss) < V(vdd,vss) / 2) ? 1 : 0
Bn n 0 V = V(g) * (V(s) > 8.5 ? 0 : floor(V(s) + 0.5) + 1)
S1 n m nc 0 hold
Bi nc 0 V = 1 - V(c)
C1 m 0 100n IC=1
Bm k 0 V = V(g) * floor(V(m) + 0.5)
S2 k s c 0 hold
C2 s 0 100n IC=0
{outputs}
Bo oc 0 V = V(s) < 4.5 ? V(vdd,vss) : 0
Ro oc co 400
.model hold SW(VT=0.5 VH=0.1 RON=1k ROFF=1e12)
.ends"""


# -- circuits --------------------------------------------------------------------


def power_supply() -> Example:
    return Example(
        "5 V and 3.3 V power supply",
        (62, 34),
        {
            "J1": ("Connector_02", "9V DC", T2),
            "D1": ("Diode", "1N4007", "D_DO-41_P10.16"),
            "C1": round_cap("100uF 25V", CP6),
            "C2": small("330n"),
            "U1": ("Regulator_IN_GND_OUT", "L7805", "TO-220-3_Vertical"),
            "C3": small("100n"),
            "C4": round_cap("10uF 16V", CP5),
            "U2": ("Regulator_GND_OUT_IN", "AMS1117-3.3", "SOT-223"),
            "C5": round_cap("22uF 16V", CP5),
            "C6": small("100n"),
            "R1": small("1k"),
            "D2": ("LED", "Green", "LED_0805"),
            "J2": ("Connector_03", "5V, GND, 3.3V", T3),
        },
        {
            "VIN": "J1.1 D1.2",
            "VSYS": "D1.1 C1.1 C2.1 U1.1",
            "+5V": "U1.3 C3.1 C4.1 U2.3 R1.1 J2.1",
            "+3V3": "U2.2 C5.1 C6.1 J2.3",
            "N1": "R1.2 D2.2",
            "GND": "J1.2 C1.2 C2.2 U1.2 C3.2 C4.2 U2.1 C5.2 C6.2 D2.1 J2.2",
        },
        {
            "J1": (-6, 0),
            "D1": (14, 2, 180),
            "C1": (28, -6, 270),
            "C2": (42, -6, 270),
            "U1": (58, 0),
            "C3": (74, -6, 270),
            "C4": (84, -6, 270),
            "U2": (8, -30),
            "C5": (26, -34, 270),
            "C6": (40, -34, 270),
            "R1": (56, -28, 270),
            "D2": (56, -40, 90),
            "J2": (78, -32, 0, True),
        },
        {"J1": (7.5, 17, 270), "J2": (54.5, 17, 90), "U1": (24, 29.5, 0)},
        level="J2",
        sim={"duration": 20e-3, "supplies": (("VSYS", None),)},
        probes="U1.1 U1.3 U2.2",
        wide={"VIN": 1.2, "VSYS": 1.2, "+5V": 0.8, "+3V3": 0.8, "GND": 0.8},
    )


def flasher() -> Example:
    return Example(
        "Two-LED flasher with transistors",
        (46, 34),
        {
            "J1": ("Connector_02", "5V DC", T2),
            "D1": ("LED", "Red", "LED_THT_D5.0"),
            "D2": ("LED", "Green", "LED_THT_D5.0"),
            "R1": small("220"),
            "R2": small("22k"),
            "R3": small("27k"),
            "R4": small("220"),
            "C1": round_cap("22uF 16V", CP5),
            "C2": round_cap("22uF 16V", CP5),
            "Q1": ("Transistor_NPN", "MMBT3904", "SOT-23"),
            "Q2": ("Transistor_NPN", "MMBT3904", "SOT-23"),
        },
        {
            "VCC": "J1.1 D1.2 D2.2 R2.1 R3.1",
            "LED1": "D1.1 R1.1",
            "LED2": "D2.1 R4.1",
            "LEFT": "R1.2 Q1.3 C1.1",
            "RIGHT": "R4.2 Q2.3 C2.1",
            "BASE1": "R3.2 C2.2 Q1.1",
            "BASE2": "R2.2 C1.2 Q2.1",
            "GND": "J1.2 Q1.2 Q2.2",
        },
        {
            "J1": (-14, 0),
            "Q1": (16, 0, 0, True),
            "Q2": (52, 0),
            "R1": (14, 14, 270),
            "D1": (14, 26, 90),
            "R4": (54, 14, 270),
            "D2": (54, 26, 90),
            "C1": (24, 8, 0),
            "C2": (44, 8, 180),
            "R2": (28, 18, 270),
            "R3": (40, 18, 270),
        },
        {"J1": (7.5, 17, 270), "D1": (20, 28, 0), "D2": (34, 28, 0)},
        sim={"duration": 4.0},
        probes="Q1.3 Q2.3",
        wide={"VCC": 0.5, "GND": 0.5},
    )


def night_light() -> Example:
    return Example(
        "Automatic night light",
        (52, 34),
        {
            "J1": ("Connector_02", "5V DC", T2),
            "R1": (PHOTORESISTOR, "10k", header(2)),
            "R2": small("10k"),
            "RV1": (POTENTIOMETER, "10k", header(3)),
            "R3": small("220k"),
            "U1": ("LM358", "LM358", "DIP-8_W7.62"),
            "C1": small("100n"),
            "R4": small("1k"),
            "Q1": ("Transistor_NPN", "MMBT3904", "SOT-23"),
            "D1": ("LED", "White", "LED_THT_D5.0"),
            "D2": ("LED", "White", "LED_THT_D5.0"),
            "R5": small("100"),
            "R6": small("100"),
        },
        {
            "VCC": "J1.1 R1.1 RV1.1 U1.8 C1.1 R5.1 R6.1",
            "LIGHT": "R1.2 R2.1 U1.2",
            "LEVEL": "RV1.2 R3.1 U1.3",
            "DARK": "U1.1 R3.2 R4.1",
            "BASE": "R4.2 Q1.1",
            "LED1": "R5.2 D1.2",
            "LED2": "R6.2 D2.2",
            "LAMP": "D1.1 D2.1 Q1.3",
            "N1": "U1.6 U1.7",
            "GND": "J1.2 R2.2 RV1.3 U1.4 U1.5 C1.2 Q1.2",
        },
        {
            "R1": (10, 10, 270),
            "R2": (10, -4, 270),
            "RV1": (20, 14, 90, True),
            "U1": (42, 0),
            "R3": (42, 14),
            "R4": (58, 4),
            "Q1": (68, 4),
            "D1": (70, 18, 90),
            "R5": (70, 30, 270),
            "D2": (80, 18, 90),
            "R6": (80, 30, 270),
            "J1": (10, -26),
            "C1": (28, -26, 270),
        },
        {"J1": (7.5, 17, 270), "R1": (26, 30, 90), "D1": (44, 23, 90), "D2": (44, 11, 90), "RV1": (22, 4, 90)},
        sim={"duration": 8.0},
        probes="R1.2 RV1.2 i:D1.2",
        models={"R1": ("LDR_DUSK", "1 2"), "RV1": ("POT_10000", "1 2 3")},
        model_text=LDR_MODEL + "\n" + pot(10000, 0.5),
        wide={"VCC": 0.5, "GND": 0.5},
    )


def preamp() -> Example:
    return Example(
        "Microphone preamplifier",
        (54, 36),
        {
            "J1": ("Connector_02", "9V DC", T2),
            "J2": ("Connector_02", "Microphone", header(2)),
            "V1": ("Source_Voltage", "SINE(4 10m 1k)", ""),
            "R1": small("4.7k"),
            "C1": small("1u"),
            "R2": small("10k"),
            "R3": small("10k"),
            "C2": round_cap("10uF 16V", CP5),
            "R4": small("100k"),
            "U1": ("LM358", "LM358", "SOIC-8"),
            "C3": small("100n"),
            "R5": small("47k"),
            "R6": small("1k"),
            "C4": round_cap("10uF 16V", CP5),
            "C5": round_cap("10uF 16V", CP5),
            "R7": small("100k"),
            "J3": ("Connector_02", "Audio out", header(2)),
        },
        {
            "VCC": "J1.1 R1.1 R2.1 U1.8 C3.1",
            "MIC": "J2.1 V1.1 R1.2 C1.1",
            "HALF": "R2.2 R3.1 C2.1 R4.1",
            "INPUT": "C1.2 R4.2 U1.3",
            "N2": "U1.2 R5.1 R6.1",
            "GAIN": "R6.2 C4.1",
            "AMP": "U1.1 R5.2 C5.1",
            "OUT": "C5.2 R7.1 J3.1",
            "N1": "U1.6 U1.7",
            "GND": "J1.2 J2.2 V1.2 R3.2 C2.2 U1.4 U1.5 C3.2 C4.2 R7.2 J3.2",
        },
        {
            "J2": (0, 4),
            "V1": (8, -6, 270),
            "R1": (10, 16, 270),
            "C1": (20, 6),
            "R4": (34, -2, 90),
            "R2": (24, -14, 270),
            "R3": (24, -26, 270),
            "C2": (34, -26, 270),
            "U1": (62, 0),
            "R5": (62, 12, 0),
            "R6": (46, -12, 270),
            "C4": (46, -24, 270),
            "C5": (80, 4, 0),
            "R7": (88, -4, 270),
            "J3": (98, 2, 0, True),
            "J1": (64, -24),
            "C3": (80, -24, 270),
        },
        {"J1": (27, 7.5, 0), "J2": (4, 18, 0), "J3": (50, 18, 0)},
        sim={"analysis": Analysis.AC, "ac_start": 10.0, "ac_stop": 1e5, "source": "V1"},
        probes="C5.2",
        wide={"VCC": 0.4, "GND": 0.4},
    )


def lm386() -> Example:
    return Example(
        "LM386 audio amplifier",
        (60, 40),
        {
            "J1": ("Connector_02", "9V DC", T2),
            "J2": ("Connector_02", "Audio in", header(2)),
            "V1": ("Source_Voltage", "SINE(0 0.1 1k)", ""),
            "RV1": (POTENTIOMETER, "10k", header(3)),
            "U1": (LM386, "LM386N-1", "DIP-8_W7.62"),
            "J3": ("Connector_02", "Gain 200", header(2)),
            "C1": round_cap("10uF 16V", CP5),
            "C2": round_cap("10uF 16V", CP5),
            "C3": small("100n"),
            "C4": round_cap("100uF 16V", CP6),
            "C5": small("47n"),
            "R1": small("10"),
            "C6": round_cap("220uF 16V", CP8),
            "R2": small("1k"),
            "J4": ("Connector_02", "Speaker 8 ohm", T2),
        },
        {
            "VCC": "J1.1 U1.6 C3.1 C4.1",
            "AUDIO": "J2.1 V1.1 RV1.1",
            "VOLUME": "RV1.2 U1.3",
            "GAIN1": "U1.1 C1.1",
            "N2": "C1.2 J3.2",
            "GAIN8": "U1.8 J3.1",
            "BYPASS": "U1.7 C2.1",
            "AMP": "U1.5 C6.1 C5.1",
            "N1": "C5.2 R1.1",
            "SPEAKER": "C6.2 R2.1 J4.1",
            "GND": "J1.2 J2.2 V1.2 RV1.3 U1.2 U1.4 C2.2 C3.2 C4.2 R1.2 R2.2 J4.2",
        },
        {
            "J2": (0, 8),
            "V1": (8, -10, 270),
            "RV1": (18, 6, 90, True),
            "U1": (40, 0),
            "C2": (26, -10, 270),
            "C6": (76, 2, 0),
            "C5": (66, -6, 270),
            "R1": (66, -18, 270),
            "C1": (52, -12, 270),
            "J3": (42, -20),
            "R2": (86, -6, 270),
            "J4": (96, 0, 0, True),
            "J1": (8, -40),
            "C3": (24, -40, 270),
            "C4": (34, -40, 270),
        },
        {"J1": (29, 32.5, 180), "J2": (4, 26, 0), "RV1": (4, 14, 0), "J4": (52.5, 20, 90)},
        sim={"duration": 5e-3, "power_on": False},
        probes="RV1.2 C6.2",
        models={"U1": ("LM386_SIMPLE", "1 2 3 4 5 6 7 8"), "RV1": ("POT_10000", "1 2 3")},
        model_text=LM386_MODEL + "\n" + pot(10000, 0.5),
        wide={"VCC": 0.6, "AMP": 0.8, "SPEAKER": 0.8, "GND": 0.6},
    )


def motor() -> Example:
    return Example(
        "Motor speed control with a 555",
        (60, 36),
        {
            "J1": ("Connector_02", "12V DC", T2),
            "C1": round_cap("100uF 25V", CP6),
            "C2": small("100n"),
            "U1": ("NE555", "NE555", "DIP-8_W7.62"),
            "R1": small("1k"),
            "RV1": (POTENTIOMETER, "100k", header(3)),
            "D1": ("Diode", "1N4148W", "D_SOD-123"),
            "D2": ("Diode", "1N4148W", "D_SOD-123"),
            "C3": small("10n"),
            "C4": small("10n"),
            "R2": small("100"),
            "R3": small("10k"),
            "Q1": ("MOSFET_NMOS", "IRLML0030", "SOT-23"),
            "D3": ("Diode_Schottky", "SS34", "D_SMA"),
            "J2": ("Connector_02", "Motor", T2),
        },
        {
            "+12V": "J1.1 C1.1 C2.1 U1.8 U1.4 R1.1 D3.1 J2.1",
            "DISCH": "R1.2 U1.7 D1.2 D2.1",
            "SLOWER": "D1.1 RV1.1",
            "FASTER": "D2.2 RV1.3",
            "TIMING": "RV1.2 U1.6 U1.2 C3.1",
            "CTRL": "U1.5 C4.1",
            "PWM": "U1.3 R2.1",
            "GATE": "R2.2 R3.1 Q1.1",
            "MOTOR": "Q1.3 D3.2 J2.2",
            "GND": "J1.2 C1.2 C2.2 U1.1 C3.2 C4.2 R3.2 Q1.2",
        },
        {
            "R1": (4, 16, 270),
            "D1": (4, 0, 90),
            "D2": (20, 0, 270),
            "RV1": (12, -10),
            "U1": (44, 0),
            "C3": (26, -22, 270),
            "C4": (58, -8, 270),
            "R2": (62, 4),
            "R3": (70, -6, 270),
            "Q1": (78, 4),
            "D3": (80, 20, 270),
            "J2": (100, 14, 0, True),
            "J1": (8, -48),
            "C1": (24, -48, 270),
            "C2": (40, -48, 270),
        },
        {"J1": (7.5, 18, 270), "J2": (52.5, 18, 90), "RV1": (24, 32, 90)},
        sim={"duration": 5e-3},
        probes="C3.1 Q1.1",
        models={"RV1": ("POT_100000", "1 2 3")},
        model_text=pot(100000, 0.3),
        wide={"+12V": 1.5, "MOTOR": 1.5, "GND": 1.5},
    )


def chaser() -> Example:
    leds = {f"D{n + 1}": ("LED", "Red", "LED_THT_D5.0") for n in range(10)}
    pins = (3, 2, 4, 7, 10, 1, 5, 6, 9, 11)
    return Example(
        "LED chaser with a 555 and a CD4017",
        (96, 44),
        {
            "J1": ("Connector_02", "9V DC", T2),
            "C1": round_cap("47uF 16V", CP6),
            "C2": small("100n"),
            "C3": small("100n"),
            "U1": ("NE555", "NE555", "DIP-8_W7.62"),
            "R1": small("1k"),
            "R2": small("4.7k"),
            "RV1": (POTENTIOMETER, "100k", header(3)),
            "C4": round_cap("2.2uF 50V", CP5),
            "C5": small("10n"),
            "U2": (CD4017, "CD4017B", "DIP-16_W7.62"),
            "R3": small("470"),
            **leds,
        },
        {
            "VCC": "J1.1 C1.1 C2.1 C3.1 U1.8 U1.4 R1.1 U2.16",
            "DISCH": "U1.7 R1.2 R2.1",
            "SPEED": "R2.2 RV1.1",
            "TIMING": "RV1.2 RV1.3 U1.6 U1.2 C4.1",
            "CTRL": "U1.5 C5.1",
            "CLOCK": "U1.3 U2.14",
            **{f"Q{n}": f"U2.{pin} D{n + 1}.2" for n, pin in enumerate(pins)},
            "LEDS": " ".join(f"D{n + 1}.1" for n in range(10)) + " R3.1",
            "GND": "J1.2 C1.2 C2.2 C3.2 U1.1 C4.2 C5.2 U2.8 U2.13 U2.15 R3.2",
        },
        {
            "R1": (8, 10, 270),
            "R2": (8, -4, 270),
            "RV1": (8, -18, 90, True),
            "C4": (20, -26, 270),
            "U1": (34, 0),
            "C5": (48, -8, 270),
            "U2": (72, -2),
            **{f"D{n + 1}": (8 + 10 * n, -50, 90) for n in range(10)},
            "R3": (104, -64, 270),
            "J1": (96, 4),
            "C1": (98, -12, 270),
            "C2": (112, -12, 270),
            "C3": (122, -12, 270),
        },
        {
            "J1": (7.5, 18, 270),
            "RV1": (30, 4, 90),
            "U2": (62, 18, 90),
            "U1": (26, 19, 0),
            **{f"D{n + 1}": (12 + 8 * n, 37, 0) for n in range(10)},
        },
        labels=" ".join(f"Q{n}" for n in range(10)),
        unused="U2.12",
        sim={"duration": 2.0},
        probes="U1.3 U2.3 U2.2 U2.4",
        models={
            "RV1": ("POT_100000", "1 2 3"),
            "U2": ("CD4017_SIMPLE", " ".join(str(n) for n in range(1, 17))),
        },
        model_text=pot(100000, 0.2) + "\n" + cd4017_model(),
        wide={"VCC": 0.5, "GND": 0.5},
    )


def arduino() -> Example:
    return Example(
        "Arduino-compatible board with an ATmega328P",
        (72, 51),
        {
            "U1": (ATMEGA, "ATmega328P-PU", "DIP-28_W7.62"),
            "Y1": ("Crystal", "16MHz", "Crystal_HC49_P4.88"),
            "C1": small("22p"),
            "C2": small("22p"),
            "C3": small("100n"),
            "C4": small("100n"),
            "C5": small("100n"),
            "C6": small("100n"),
            "C7": round_cap("47uF 16V", CP6),
            "R1": small("10k"),
            "SW1": ("Button", "Reset", "Button_THT_6x6"),
            "R2": small("1k"),
            "D1": ("LED", "Yellow", "LED_0805"),
            "R3": small("1k"),
            "D2": ("LED", "Green", "LED_0805"),
            "J1": ("Connector_06", "USB serial adapter", header(6)),
            "J2": ("Connector_2x03", "ICSP", "PinHeader_2x03_P2.54"),
            "J3": ("Connector_08", "D2 to D9", header(8)),
            "J4": ("Connector_06", "D10 to D13, GND, AREF", header(6)),
            "J5": ("Connector_06", "A0 to A5", header(6)),
            "J6": ("Connector_04", "5V, 5V, GND, GND", header(4)),
        },
        {
            "+5V": "U1.7 U1.20 C3.1 C4.1 C7.1 R1.1 R3.1 J1.3 J2.2 J6.1 J6.2",
            "RESET": "U1.1 R1.2 SW1.1 C6.1 J2.5",
            "DTR": "J1.6 C6.2",
            "XTAL1": "U1.9 Y1.1 C1.1",
            "XTAL2": "U1.10 Y1.2 C2.1",
            "AREF": "U1.21 C5.1 J4.6",
            "RXD": "U1.2 J1.4",
            "TXD": "U1.3 J1.5",
            **{f"D{n}": f"U1.{p} J3.{n - 1}" for n, p in zip(range(2, 10), (4, 5, 6, 11, 12, 13, 14, 15), strict=True)},
            "D10": "U1.16 J4.1",
            "MOSI": "U1.17 J4.2 J2.4",
            "MISO": "U1.18 J4.3 J2.1",
            "SCK": "U1.19 J4.4 J2.3 R2.1",
            **{f"A{n}": f"U1.{23 + n} J5.{n + 1}" for n in range(6)},
            "N2": "R2.2 D1.2",
            "N1": "R3.2 D2.2",
            "GND": "U1.8 U1.22 C1.2 C2.2 C3.2 C4.2 C5.2 C7.2 SW1.2 D1.1 D2.1 J1.1 J1.2 J2.6 J4.5 J6.3 J6.4",
        },
        {
            "U1": (0, 0),
            "J1": (36, 30, 0, True),
            "J3": (36, 10, 0, True),
            "J4": (36, -10, 0, True),
            "J5": (-24, -10),
            "Y1": (-20, 6, 270),
            "C1": (-30, 10, 180),
            "C2": (-30, 2, 180),
            "R1": (-64, 20, 270),
            "SW1": (-64, 4, 270),
            "C6": (-54, 10),
            "C5": (-46, -8, 270),
            "J2": (66, 24),
            "R2": (60, 4, 270),
            "D1": (60, -8, 90),
            "R3": (74, 4, 270),
            "D2": (74, -8, 90),
            "J6": (-56, -34),
            "C7": (-38, -36, 270),
            "C3": (-26, -36, 270),
            "C4": (-16, -36, 270),
        },
        {
            "J1": (4, 30, 0),
            "J3": (25, 4.5, 90),
            "J4": (50, 4.5, 90),
            "J5": (50, 46.5, 90),
            "J6": (24, 46.5, 90),
            "J2": (67, 26, 0),
            "SW1": (8, 14, 90),
            "U1": (38, 26, 90),
        },
        level="J1 J4 J6",
        labels="U1.1 J2.5 DTR AREF RXD TXD MOSI MISO SCK",
        wide={"+5V": 0.5, "GND": 0.5},
    )


def lowpass() -> Example:
    return Example(
        "1 kHz low-pass filter",
        (54, 36),
        {
            "J1": ("Connector_02", "9V DC", T2),
            "J2": ("Connector_02", "Audio in", header(2)),
            "V1": ("Source_Voltage", "SINE(0 1 1k)", ""),
            "C1": small("1u"),
            "R1": small("100k"),
            "R2": small("10k"),
            "R3": small("10k"),
            "C2": round_cap("10uF 16V", CP5),
            "U1": ("LM358", "LM358", "SOIC-8"),
            "C3": small("100n"),
            "R4": small("10k"),
            "R5": small("10k"),
            "C4": small("22n"),
            "C5": small("10n"),
            "C6": round_cap("10uF 16V", CP5),
            "R6": small("100k"),
            "J3": ("Connector_02", "Audio out", header(2)),
        },
        {
            "VCC": "J1.1 R2.1 U1.8 C3.1",
            "IN": "J2.1 V1.1 C1.1",
            "HALF": "R2.2 R3.1 C2.1 R1.1",
            "BUFFER_IN": "C1.2 R1.2 U1.3",
            "BUFFER": "U1.1 U1.2 R4.1",
            "N1": "R4.2 R5.1 C4.1",
            "FILTER_IN": "R5.2 C5.1 U1.5",
            "FILTER": "U1.6 U1.7 C4.2 C6.1",
            "OUT": "C6.2 R6.1 J3.1",
            "GND": "J1.2 J2.2 V1.2 R3.2 C2.2 U1.4 C3.2 C5.2 R6.2 J3.2",
        },
        {
            "J2": (0, 4),
            "V1": (8, -6, 270),
            "C1": (20, 6),
            "R1": (34, -2, 90),
            "R2": (24, -14, 270),
            "R3": (24, -26, 270),
            "C2": (34, -26, 270),
            "U1": (58, 0),
            "R4": (78, 12, 0),
            "R5": (94, 12, 0),
            "C4": (86, 2, 270),
            "C5": (104, 2, 270),
            "C6": (102, -14, 0),
            "R6": (110, -22, 270),
            "J3": (120, -16, 0, True),
            "J1": (60, -28),
            "C3": (78, -28, 270),
        },
        {"J1": (27, 7.5, 0), "J2": (4, 18, 0), "J3": (50, 18, 0)},
        labels="U1.5",
        sim={"analysis": Analysis.AC, "ac_start": 10.0, "ac_stop": 1e5, "source": "V1"},
        probes="C6.2",
        wide={"VCC": 0.4, "GND": 0.4},
    )


def level_shifter() -> Example:
    parts: Parts = {
        "J1": ("Connector_06", "3.3V side", header(6)),
        "J2": ("Connector_06", "5V side", header(6)),
        "V1": ("Source_Voltage", "PULSE(0 3.3 2u 50n 50n 5u 10u)", ""),
        "C1": small("100n"),
        "C2": small("100n"),
    }
    nets = {"+3V3": "J1.1 C1.1", "+5V": "J2.1 C2.1", "GND": "J1.6 J2.6 C1.2 C2.2 V1.2"}
    for n in range(1, 5):
        parts[f"Q{n}"] = ("MOSFET_NMOS", "BSS138", "SOT-23")
        parts[f"R{2 * n - 1}"] = small("10k")
        parts[f"R{2 * n}"] = small("10k")
        nets["+3V3"] += f" Q{n}.1 R{2 * n - 1}.1"
        nets["+5V"] += f" R{2 * n}.1"
        nets[f"LOW{n}"] = f"J1.{n + 1} Q{n}.2 R{2 * n - 1}.2" + (" V1.1" if n == 1 else "")
        nets[f"HIGH{n}"] = f"J2.{n + 1} Q{n}.3 R{2 * n}.2"
    spots = ((0, 0), (40, 0), (0, -26), (40, -26))
    return Example(
        "3.3 V to 5 V level shifter",
        (32, 24),
        parts,
        nets,
        {
            "J1": (-44, -12),
            "J2": (76, -12, 0, True),
            "V1": (-30, -52, 270),
            "C1": (4, -52, 270),
            "C2": (36, -52, 270),
            **{f"Q{n + 1}": (x, y, 270) for n, (x, y) in enumerate(spots)},
            **{f"R{2 * n + 1}": (x - 10, y + 6, 270) for n, (x, y) in enumerate(spots)},
            **{f"R{2 * n + 2}": (x + 10, y + 6, 270) for n, (x, y) in enumerate(spots)},
        },
        {"J1": (3.5, 12, 0), "J2": (28.5, 12, 180)},
        level="J1 J2",
        labels=" ".join(f"J{j}.{n}" for j in (1, 2) for n in range(2, 6)) + " V1.1",
        sim={"duration": 30e-6},
        probes="Q1.2 Q1.3",
        holes=False,
    )


EXAMPLES: dict[str, Callable[[], Example]] = {
    "power-supply": power_supply,
    "led-flasher": flasher,
    "night-light": night_light,
    "microphone-preamp": preamp,
    "lm386-amplifier": lm386,
    "motor-speed": motor,
    "led-chaser": chaser,
    "arduino-board": arduino,
    "low-pass-filter": lowpass,
    "level-shifter": level_shifter,
    **ADVANCED,
}

# -- making them -----------------------------------------------------------------


def _pins(text: str) -> tuple[tuple[str, str], ...]:
    return tuple((ref, pin) for ref, pin in (p.split(".") for p in text.split()))


class _Drawn(_Drawing):
    """A drawing where somebody has chosen the places, and the program draws the wires."""

    def __init__(self, circuit: Circuit, example: Example) -> None:
        self.example = example
        self.labels = set(example.labels.split())
        self.signed: set[tuple[int, int]] = set()
        super().__init__(circuit, wired=True)

    def _place_all(self, spread: bool) -> None:
        for part in self.circuit.parts:
            x, y, *more = self.example.drawn[part.ref]
            self._take(self._symbol(part, (x, y), *more))

    def _sign(self, net: int, tip: _Tip) -> None:
        if tip.at in self.signed:
            return None
        self.signed.add(tip.at)
        way = self._stub(net, tip, 2) if tip.out[0] and tip.ref in self.example.level.split() else None
        if way is None:
            return super()._sign(net, tip)
        name = self.circuit.nets[net].name
        turn = 90 if (tip.out[0] > 0) == is_ground(name) else 270
        at = way[-1]
        self._draw_wire(net, way)
        sign = Symbol(new_id("sym"), "", name, supply_symbol(name), (at[0] * GRID, at[1] * GRID), turn)
        self.objects[sign.id] = sign
        self.pins[at] = net
        far = at[0] + tip.out[0] * 8
        self.signs.append((min(at[0], far), at[1] - 1, max(at[0], far), at[1] + 1))

    def _wire_up(self, net: int, tips: list[_Tip]) -> list[list[_Tip]]:
        name, wired = self.circuit.nets[net].name, self.example.wired.split()
        if name in self.labels or (wired and name not in wired):
            return [[t] for t in {t.at: t for t in tips}.values()]  # some pins of a symbol lie on each other
        alone = [t for t in tips if f"{t.ref}.{t.number}" in self.labels]
        return super()._wire_up(net, [t for t in tips if t not in alone]) + [[t] for t in alone]


def make(example: Example) -> tuple[Project, list[str]]:
    """The project, and what is wrong with it."""
    symbols, footprints = symbol_library(), dict(builtin_library())
    for _, _, name in example.parts.values():
        if name and name not in footprints and (found := collection().footprint_named(name)):
            footprints[name] = SMALLER.get(name, lambda f: f)(found)
    parts = [
        DraftPart(ref, symbols[symbol] if isinstance(symbol, str) else symbol, value, footprint or None)
        for ref, (symbol, value, footprint) in example.parts.items()
    ]
    used = {pin for text in example.nets.values() for pin in _pins(text)}
    spare = [(p.ref, pin.number) for p in parts if p.ref in example.spare.split() for pin in p.symbol.pins]
    circuit = Circuit(
        parts,
        [DraftNet(name, _pins(text)) for name, text in example.nets.items()],
        [*_pins(example.unused), *(pin for pin in spare if pin not in used)],
    )
    project = Project(editor={"grid": mm(0.5), "units": "mm", "workspace": "schematic"})
    sheet = project.schematic
    drawing = _Drawn(circuit, example)
    if not _matches(circuit, drawing.objects):
        return project, ["the drawing does not have the connections of the list"]
    sheet.apply(_put(drawing.objects, sheet))
    if example.pages:
        sheet.apply(on_pages(sheet, example.pages))
    ids = {ref: part.id for ref, part in drawing.symbols.items()}
    if example.sim:
        for ref, (model, order) in example.models.items():
            part = next(s for s in sheet.symbols if s.ref == ref)
            properties = (("Simulation model", model), ("Simulation pins", order))
            sheet.apply({part.id: replace(part, properties=properties)})
        probes = tuple(
            Probe("i" if p.startswith("i:") else "v", ids[ref], pin)
            for p in example.probes.split()
            for ref, pin in _pins(p.removeprefix("i:"))
        )
        settings = dict(example.sim)
        if source := settings.get("source"):
            settings["source"] = ids[source]
        sheet.apply({SIM_ID: SimSettings(probes=probes, models=example.model_text, **settings)})

    doc = Document(project.board)
    width, height = example.size
    doc.execute("Info", {"info": BoardInfo(example.title, "A", "")})
    doc.execute("Outline", ops.set_outline(ops.rectangle((0, 0), (mm(width), mm(height)))))
    plan = plan_board_update(sheet, doc.design, library=footprints)
    if plan.problems:
        return project, plan.problems
    doc.execute("Parts", plan.changes)
    for comp in list(doc.design.components):
        if place := example.places.get(comp.ref):
            x, y, turn = place
            pads = replace(comp, position=(0, 0), rotation=turn).courtyard()
            middle = [(min(p[k] for p in pads) + max(p[k] for p in pads)) // 2 for k in (0, 1)]
            spot = (mm(x) - middle[0], mm(y) - middle[1])
            doc.execute("Place", {comp.id: replace(comp, position=spot, rotation=turn)})
    if example.holes:
        for n, (x, y) in enumerate(((4, 4), (width - 4, 4), (width - 4, height - 4), (4, height - 4)), 1):
            _, changes = ops.add_component(
                doc.design, footprints["MountingHole_M3"], (mm(x), mm(y)), 0, value="", ref=f"H{n}"
            )
            doc.execute("Hole", changes)
    nets = {n.name: n for n in doc.design.nets}
    if example.inner:
        doc.execute("Layers", ops.set_layers(doc.design, [(None, name) for name in example.inner]))
    doc.execute("Rules", {RULES_ID: DesignRules(limits=example.limits)})
    if example.wide:
        classes = tuple(
            NetClass(f"w{int(w * 100)}", f"{w:g} mm wide", NetLimits(trace_width=mm(w)))
            for w in sorted(set(example.wide.values()))
        )
        doc.execute("Classes", {RULES_ID: replace(doc.design.rules, classes=classes)})
        for name, w in example.wide.items():
            doc.execute("Class", {nets[name].id: replace(nets[name], net_class=f"w{int(w * 100)}")})
    for layer, name in example.planes.items():
        _, changes = ops.board_zone(doc.design, layer, nets[name].id)
        if area := example.plane_area:
            corners = ops.rectangle((mm(area[0]), mm(area[1])), (mm(area[2]), mm(area[3])))
            _, changes = ops.add_zone(corners, layer, nets[name].id)
        doc.execute("Plane", changes)
    for layer, name, (x0, y0, x1, y1) in example.pours:
        key, changes = ops.add_zone(ops.rectangle((mm(x0), mm(y0)), (mm(x1), mm(y1))), layer, nets[name].id)
        doc.execute("Area", {key: replace(changes[key], connection=PadConnection.SOLID, priority=1)})
    if example.traces:
        doc.execute("Traces", difference(doc.design, draw_traces(doc.design, example.traces)))
    if example.pairs:
        doc.execute("Pairs", difference(doc.design, draw_pairs(doc.design, example.pairs)))
    loose = {
        c.id for c in doc.design.components if isinstance(c, Component) and c.ref not in example.places and c.pad_nets
    }
    if loose:
        changes = arrange(doc.design, sheet, only=loose, seconds=15).changes
        doc.execute("Arrange", {i: o for i, o in changes.items() if isinstance(o, Component)})  # traces come later
    if example.inner:
        doc.execute(
            "Traces",
            difference(
                doc.design,
                route(doc.design, mm(example.signal), example.seconds, example.belly.split(), example.strong.split()),
            ),
        )
        for name, w in example.heavy.items():
            doc.execute("Widths", widen(doc.design, nets[name].id, mm(w)))
        doc.execute("Names", difference(doc.design, place_names(doc.design)))
    else:
        found = repair_all(doc.design, sheet, seconds=30, sides=("pcb",))
        doc.execute("Route", difference(doc.design, found.board))
    if example.unused or example.spare:  # the outputs that are left open are open on purpose
        rules = doc.design.rules
        known = tuple(
            AcceptedIssue(i.key, i.text, "Not needed in this circuit")
            for i in run_drc(doc.design).issues
            if i.code == "pad-open"
        )
        doc.execute("Accept", {RULES_ID: replace(rules, accepted=known)})
    project.board.revision = sheet.revision = 0
    problems = [f"schematic: {i.text}" for i in run_erc(sheet, footprints=footprints).issues]
    problems += [f"board: {i.text}" for i in run_drc(project.board).issues]
    problems += [f"{len(analyse(project.board).rats)} connections are missing"] * bool(analyse(project.board).rats)
    return project, problems


def write(name: str) -> tuple[str, list[str]]:
    file = FOLDER / f"{name}.cforge"
    if "--sheets" in sys.argv:
        project, problems = load(file), []
        draw_again(project.schematic, EXAMPLES[name]().pages)
    else:
        project, problems = make(EXAMPLES[name]())
    if not problems or "--force" in sys.argv:
        FOLDER.mkdir(parents=True, exist_ok=True)
        file.unlink(missing_ok=True)  # else it stays as a backup beside the new one
        save(project, file)
    return name, problems


def main() -> int:
    wanted = [a for a in sys.argv[1:] if not a.startswith("-")] or list(EXAMPLES)
    bad = 0
    with ProcessPoolExecutor() as pool:
        for name, problems in pool.map(write, wanted):
            print(name, "made" if not problems else "\n   ".join(["has problems:", *problems]), flush=True)
            bad += bool(problems)
    return bad


if __name__ == "__main__":
    raise SystemExit(main())
