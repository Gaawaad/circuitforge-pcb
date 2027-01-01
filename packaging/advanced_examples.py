"""The example projects whose boards have more than two copper layers, for ``make_examples.py``.

Values and connections follow the typical applications in the datasheets of the chips. Their symbols and
footprints come from the parts collection.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import replace

from example_form import CP8, T2, Example, Pair, Parts, header

from circuitforge.core.collection import collection
from circuitforge.core.model import FootprintDef, Layer
from circuitforge.core.rules import Limits
from circuitforge.core.schematic import PinType, SymbolDef
from circuitforge.core.units import mm

#: What most makers of boards with 4 and more layers offer without extra cost.
FINE = Limits(
    clearance=mm(0.15),
    trace_width=mm(0.15),
    via_diameter=mm(0.55),
    via_drill=mm(0.3),
    via_ring=mm(0.125),
    pad_drill=mm(0.2),
    pad_ring=mm(0.1),
    hole_clearance=mm(0.15),
)
FINER = replace(FINE, via_diameter=mm(0.5), via_drill=mm(0.25))
FOUR = {Layer.IN1: "GND", Layer.IN2: "+3V3", Layer.BOTTOM: "GND"}
R6, C6 = "R_0603", "C_0603"
USB_C = "USB_C_Receptacle_GCT_USB4105-xx-A_16P_TopMnt_Horizontal"
MODULE = "ESP32-WROOM-32E"


def real(name: str, **types: PinType) -> SymbolDef:
    """The symbol of a part of the collection. ``types`` holds what pins are used as, such as ``p4=PinType.INPUT``."""
    found = collection().symbol(next(p for p in collection().search(name) if p.name == name))
    return replace(found, pins=tuple(replace(p, type=types.get(f"p{p.number}", p.type)) for p in found.pins))


def chip(value: str, footprint: str = "") -> tuple[str, str, str]:
    """A chip resistor or a ceramic capacitor in a small package."""
    kind = value.split()[0]
    return ("Capacitor", value, footprint or C6) if kind[-1] in "pnu" else ("Resistor", value, footprint or R6)


def chips(text: str) -> Parts:
    """Several of them, such as "C1:100n R1:10k"."""
    return {ref: chip(value) for ref, value in (p.split(":") for p in text.split())}


def rows(text: str, x: int, y: int, step: int = 14, down: int = 26, turn: int = 270) -> dict[str, tuple]:
    """Places in rows; the rows are separated by "/"."""
    return {
        ref: (x + step * n, y - down * line, turn)
        for line, row in enumerate(text.split("/"))
        for n, ref in enumerate(row.split())
    }


def pins(ref: str, numbers: Iterable[object]) -> str:
    return " ".join(f"{ref}.{n}" for n in numbers)


def _without_antenna_room(footprint: FootprintDef) -> FootprintDef:
    """The module alone. Its antenna stands over the edge, so that the room around it is free of copper anyway."""
    pads = tuple(p for p in footprint.pads if not p.drill)  # the board has real vias there
    return replace(footprint, pads=pads, courtyard=(mm(-9.75), mm(-13.5), mm(9.75), mm(13)))


SMALLER: dict[str, Callable[[FootprintDef], FootprintDef]] = {MODULE: _without_antenna_room}

TPS5430_MODEL = """* The TPS5430 in short: 500 kHz, slow start and control of the duty cycle. Starts 8 times faster than the real one
.subckt TPS5430_SIMPLE boot nc1 nc2 fb en gnd vin ph pad
Bref r 0 V = 1.221 * min(1, time / 1m) - 0.1 * max(0, 1 - time / 20u)
Gerr 0 c r fb 10u
Cint c 0 380p IC=0
Rint c 0 1g
Ex xb 0 fb 0 1
Rx xb x 1k
Cx x 0 2n
D1 c top DLIM
D2 0 c DLIM
Vtop top 0 0.87
Vsaw saw 0 PULSE(0 1 0 1.98u 10n 10n 2u)
Bon on 0 V = min(0.87, V(c) + 3*(V(r)-V(fb)) - 43*(V(fb)-V(x))) > V(saw) ? 1 : 0
S1 vin ph on 0 power
Rb boot ph 1meg
Rn1 nc1 0 1meg
Rn2 nc2 0 1meg
Re en 0 1meg
Rp pad gnd 1m
Rf fb gnd 10meg
.model DLIM D(N=0.01)
.model power SW(VT=0.5 VH=0.1 RON=0.11 ROFF=1e6)
.ends"""


def buck() -> Example:
    return Example(
        "12 V to 5 V step-down converter, 3 A",
        (64, 40),
        {
            "J1": ("Connector_02", "12V DC", T2),
            "C1": ("Capacitor_Polarised", "100uF 35V", CP8),
            "C2": chip("10u 25V", "C_1206"),
            "U1": (real("TPS5430DDA"), "TPS5430DDA", "TI_SO-PowerPAD-8"),
            "C3": chip("10n"),
            "D1": ("Diode_Schottky", "B340A", "D_SMA"),
            "L1": ("Inductor", "15uH 4A", "L_12x12mm_H6mm"),
            "C4": ("Capacitor_Polarised", "220uF 10V", "CP_EIA-7343-31_Kemet-D"),
            "C5": chip("100n"),
            "R1": chip("10k"),
            "R2": chip("3.24k"),
            "R3": chip("1k"),
            "D2": ("LED", "Green", "LED_0805"),
            "I1": ("Source_Current", "PULSE(0.5 2 2.5m 10u 10u 5m 10m)", ""),
            "J2": ("Connector_02", "5V 3A", T2),
        },
        {
            "+12V": "J1.1 C1.1 C2.1 U1.7",
            "BOOT": "U1.1 C3.1",
            "PH": "U1.8 C3.2 D1.1 L1.1",
            "+5V": "L1.2 C4.1 C5.1 R1.1 R3.1 I1.2 J2.1",
            "FB": "U1.4 R1.2 R2.1",
            "N1": "R3.2 D2.2",
            "GND": "J1.2 C1.2 C2.2 U1.6 U1.9 D1.2 C4.2 C5.2 R2.2 D2.1 I1.1 J2.2",
        },
        {
            "J1": (-62, 2),
            "C1": (-44, -4, 270),
            "C2": (-28, -4, 270),
            "U1": (0, 0),
            "C3": (20, 6),
            "D1": (30, -8, 270),
            "L1": (42, 0),
            "C4": (56, -8, 270),
            "C5": (70, -8, 270),
            "R1": (84, -8, 270),
            "R2": (84, -22, 270),
            "R3": (98, -8, 270),
            "D2": (98, -22, 90),
            "I1": (110, -8, 90),
            "J2": (126, 0, 0, True),
        },
        {
            "J1": (7.5, 20, 270),
            "J2": (56.5, 20, 90),
            "C1": (18, 13.5, 270),
            "U1": (27, 22, 0),
            "C2": (34, 22.5, 90),
        },
        labels="FB",
        unused="U1.2 U1.3 U1.5",
        sim={"duration": 4e-3, "supplies": (("+5V", None),)},
        probes="U1.8 L1.2 i:L1.1",
        models={"U1": ("TPS5430_SIMPLE", "1 2 3 4 5 6 7 8 9")},
        model_text=TPS5430_MODEL,
        wide={"+12V": 1.0, "PH": 1.0, "+5V": 1.0, "GND": 0.6},
        inner=("GND", "5V"),
        planes={Layer.IN1: "GND", Layer.IN2: "+5V", Layer.BOTTOM: "GND"},
        belly="U1.9",
        strong="L1.2 C4.1 C4.2 D1.2 C2.2",
    )


def stepper() -> Example:
    return Example(
        "Quiet stepper motor driver with a TMC2209",
        (50, 42),
        {
            "U1": (real("TMC2209-LA"), "TMC2209-LA", "VQFN-28-1EP_5x5mm_P0.5mm_EP3.7x3.7mm"),
            "J1": ("Connector_02", "12 to 24V DC", T2),
            "J2": ("Connector_04", "Motor", "TerminalBlock_4P_P5.08"),
            "J3": ("Connector_08", "Control", header(8)),
            "J4": ("Connector_2x03", "MS2, MS1, SPREAD", "PinHeader_2x03_P2.54"),
            "C1": ("Capacitor_Polarised", "100uF 35V", CP8),
            **chips("C2:100n C3:100n C4:100n C5:22n C7:100n R3:10k R4:10k R5:10k R6:1k"),
            "C6": chip("4.7u", "C_0805"),
            "R1": chip("0.11", "R_1206"),
            "R2": chip("0.11", "R_1206"),
            "RV1": (real("R_Potentiometer"), "10k", "Potentiometer_Bourns_3296W_Vertical"),
            "D1": ("LED", "Green", "LED_0603"),
        },
        {
            "VM": "J1.1 C1.1 C2.1 C3.1 C4.2 U1.22 U1.28",
            "VCP": "U1.6 C4.1",
            "CPO": "U1.4 C5.1",
            "CPI": "U1.5 C5.2",
            "+5V": "U1.8 C6.1 R3.1",
            "N2": "R3.2 RV1.1",
            "VREF": "U1.17 RV1.2",
            "BRA": "U1.23 R1.1",
            "BRB": "U1.27 R2.1",
            "OA2": "U1.21 J2.1",
            "OA1": "U1.24 J2.2",
            "OB1": "U1.26 J2.3",
            "OB2": "U1.1 J2.4",
            "+3V3": "J3.1 U1.15 C7.1 R4.1 R6.1 J4.2 J4.4 J4.6",
            "EN": "J3.3 U1.2 R4.2",
            "DIAG": "J3.4 U1.11",
            "INDEX": "J3.5 U1.12",
            "UART": "J3.6 U1.14 R5.1",
            "STEP": "J3.7 U1.16",
            "DIR": "J3.8 U1.19",
            "MS1": "J4.3 U1.9",
            "MS2": "J4.1 U1.10",
            "SPREAD": "J4.5 U1.7",
            "N1": "R6.2 D1.2",
            "GND": "J1.2 J3.2 C1.2 C2.2 C3.2 C6.2 C7.2 R1.2 R2.2 R5.2 RV1.3 D1.1 U1.3 U1.13 U1.20 U1.18 U1.29",
        },
        {
            "U1": (0, 0),
            "J2": (66, -4, 0, True),
            "R1": (24, -22, 270),
            "R2": (36, -22, 270),
            "C4": (22, 30, 270),
            "C5": (28, 10, 270),
            "C6": (44, 16, 270),
            "R3": (62, 36, 270),
            "RV1": (62, 22, 90, True),
            "J3": (-62, 12),
            "J4": (-56, -18),
            "R4": (-38, 24, 270),
            "R5": (-26, 24, 270),
            "J1": (-60, -46),
            "C1": (-42, -50, 270),
            "C2": (-28, -50, 270),
            "C3": (-14, -50, 270),
            "C7": (0, -50, 270),
            "R6": (14, -46, 270),
            "D1": (14, -58, 90),
        },
        {
            "J1": (14, 35, 180),
            "J2": (43.5, 21, 90),
            "J3": (4, 20, 0),
            "J4": (11.5, 26.5, 90),
            "U1": (24, 21, 270),
            "RV1": (29, 5, 0),
            "R1": (30.5, 18.4, 0),
            "R2": (30.5, 23.6, 0),
            "C4": (22, 26.8, 90),
            "C5": (25, 26.4, 0),
            "C6": (17.8, 24, 180),
            "R3": (22, 9, 0),
        },
        level="J3 U1",
        wired="N1 N2 CPO CPI VCP BRA BRB OA1 OA2 OB1 OB2",
        unused="U1.25",
        limits=FINE,
        inner=("GND", "VM"),
        planes={Layer.IN1: "GND", Layer.IN2: "VM", Layer.BOTTOM: "GND"},
        belly="U1.29",
        strong="R1.2 R2.2",
        traces=(
            ("OA1", 0.25, ("U1.24", (27.9, 20.5), (28, 20.4), (28.4, 20.4))),
            ("OA1", 1.0, ((28.4, 20.4), (41.2, 20.4), "J2.2")),
            ("OB1", 0.25, ("U1.26", (27.9, 21.5), (28, 21.6), (28.4, 21.6))),
            ("OB1", 1.0, ((28.4, 21.6), (41.2, 21.6), "J2.3")),
            ("OA2", 0.25, ("U1.21", (25.5, 18.35), (26.1, 17.75))),
            ("OA2", 1.0, ((26.1, 17.75), (30.47, 13.38), "J2.1")),
            ("OB2", 0.25, ("U1.1", (25.5, 23.65), (26.1, 24.25))),
            ("OB2", 1.0, ((26.1, 24.25), (30.47, 28.62), "J2.4")),
            ("BRA", 0.25, ("U1.23", (26.9, 20), (28.2, 18.7))),
            ("BRA", 0.8, ((28.2, 18.7), "R1.1")),
            ("BRB", 0.25, ("U1.27", (26.9, 22), (28.2, 23.3))),
            ("BRB", 0.8, ((28.2, 23.3), "R2.1")),
        ),
        seconds=700,
    )


def usb(ref: str) -> dict[str, str]:
    """The pins of a USB-C socket by net."""
    return {
        "VBUS": pins(ref, ("A4", "A9", "B4", "B9")),
        "GND": pins(ref, ("A1", "A12", "B1", "B12", "SH")),
        "USB_D+": pins(ref, ("A6", "B6")),
        "USB_D-": pins(ref, ("A7", "B7")),
        "CC1": f"{ref}.A5",
        "CC2": f"{ref}.B5",
    }


def joined(*groups: dict[str, str]) -> dict[str, str]:
    """Nets from several lists of pins."""
    nets: dict[str, str] = {}
    for group in groups:
        for name, text in group.items():
            nets[name] = f"{nets[name]} {text}" if name in nets else text
    return nets


SOCKET = (real("USB_C_Receptacle_USB2.0_16P"), "USB-C", USB_C)
GUARD = (real("USBLC6-2SC6"), "USBLC6-2SC6", "SOT-23-6")
BUTTON = "SW_SPST_B3U-1000P"


def crystal(value: str) -> tuple[SymbolDef, str, str]:
    return real("Crystal_GND24"), value, "Crystal_SMD_3225-4Pin_3.2x2.5mm"


def rp2040() -> Example:
    left = [
        "GP0",
        "GP1",
        "GND",
        "GP2",
        "GP3",
        "GP4",
        "GP5",
        "GND",
        "GP6",
        "GP7",
        "GP8",
        "GP9",
        "GND",
        "GP10",
        "GP11",
        "GP12",
        "GP13",
        "GND",
        "GP14",
        "GP15",
    ]
    right = [
        "GP16",
        "GP17",
        "GND",
        "GP18",
        "GP19",
        "GP20",
        "GP21",
        "GND",
        "GP22",
        "RUN",
        "GP26",
        "GP27",
        "GND",
        "GP28",
        "GP29",
        "+3V3",
        "GP24",
        "GND",
        "VSYS",
        "VBUS",
    ]
    gpio = dict(zip(range(16), (*range(2, 10), *range(11, 19)), strict=True))
    gpio |= dict(zip(range(16, 30), (*range(27, 33), *range(34, 42)), strict=True))
    wires = {f"GP{n}": f"U1.{gpio[n]}" for n in range(30) if n not in (23, 25)}
    heads = joined(
        *({name: f"J2.{n}"} for n, name in enumerate(left, 1)), *({name: f"J3.{n}"} for n, name in enumerate(right, 1))
    )
    return Example(
        "RP2040 microcontroller board with USB-C",
        (58, 32),
        {
            "U1": (real("RP2040"), "RP2040", "QFN-56-1EP_7x7mm_P0.4mm_EP3.2x3.2mm"),
            "U2": (real("W25Q128JVS"), "W25Q128JVS", "SOIC-8_5.3x5.3mm_P1.27mm"),
            "U3": (real("AP2112K-3.3"), "AP2112K-3.3", "SOT-23-5"),
            "U4": GUARD,
            "J1": SOCKET,
            "J2": (real("Conn_01x20"), "GP0 to GP15", "PinHeader_1x20_P2.54mm_Vertical"),
            "J3": (real("Conn_01x20"), "GP16 to GP29, power", "PinHeader_1x20_P2.54mm_Vertical"),
            "Y1": crystal("12MHz"),
            "SW1": ("Button", "BOOTSEL", BUTTON),
            "SW2": ("Button", "Reset", BUTTON),
            "D1": ("Diode_Schottky", "MBR120", "D_SOD-123"),
            "D2": ("LED", "Green", "LED_0603"),
            **chips("R1:5.1k R2:5.1k R6:1k R7:10k R8:1k C1:10u C2:10u C3:15p C4:15p"),
            **{f"C{n}": chip("100n", "C_0402") for n in range(7, 18)},
            **{ref: chip(value, "C_0402") for ref, value in (("C5", "1u"), ("C6", "1u"))},
            **{ref: chip(value, "R_0402") for ref, value in (("R3", "27"), ("R4", "27"), ("R5", "1k"))},
        },
        joined(
            usb("J1"),
            heads,
            wires,
            {
                "VBUS": "U4.5 D1.2",
                "VSYS": "D1.1 U3.1 U3.3 C1.1",
                "USB_D+": "U4.1 U4.6 R3.1",
                "USB_D-": "U4.3 U4.4 R4.1",
                "MCU_D+": "R3.2 U1.47",
                "MCU_D-": "R4.2 U1.46",
                "CC1": "R1.1",
                "CC2": "R2.1",
                "+3V3": "U3.5 C2.1 C6.1 R7.1 U2.8 "
                + pins("U1", (1, 10, 22, 33, 42, 49, 43, 44, 48))
                + "".join(f" C{n}.1" for n in range(7, 16)),
                "+1V1": "U1.45 U1.23 U1.50 C5.1 C16.1 C17.1",
                "XIN": "U1.20 Y1.1 C3.1",
                "XOUT": "U1.21 R5.1",
                "N1": "R5.2 Y1.3 C4.1",
                "RUN": "U1.26 R7.2 SW2.1",
                "QSPI_SS": "U1.56 U2.1 R6.1",
                "N2": "R6.2 SW1.1",
                "QSPI_CLK": "U1.52 U2.6",
                "QSPI_D0": "U1.53 U2.5",
                "QSPI_D1": "U1.55 U2.2",
                "QSPI_D2": "U1.54 U2.3",
                "QSPI_D3": "U1.51 U2.7",
                "LED": "U1.37 R8.1",
                "N3": "R8.2 D2.2",
                "GND": "U1.57 U1.19 U2.4 U3.2 U4.2 R1.2 R2.2 Y1.2 Y1.4 SW1.2 SW2.2 D2.1 "
                + " ".join(f"C{n}.2" for n in range(1, 18)),
            },
        ),
        {
            "U1": (0, 0),
            "J2": (50, 10),
            "J3": (74, 10),
            "U2": (-62, 10),
            "J1": (-130, 20),
            "U4": (-94, 24),
            "R3": (-76, 32),
            "R4": (-76, 22),
            "R1": (-98, 2, 270),
            "R2": (-86, 2, 270),
            "D1": (-120, 44, 180),
            "U3": (-92, 46),
            "C1": (-108, 38, 270),
            "C2": (-76, 48, 270),
            "Y1": (-46, -20),
            "R5": (-34, -20),
            "C3": (-58, -32, 270),
            "C4": (-42, -32, 270),
            "R6": (-80, -18, 270),
            "SW1": (-80, -32, 270),
            "R7": (-100, -18, 270),
            "SW2": (-100, -32, 270),
            "R8": (-116, -18, 270),
            "D2": (-116, -32, 90),
            **rows("C5 C6 C7 C8 C9 C10 C11 C12 C13 C14 C15 C16 C17", -96, -54),
        },
        {
            "J1": (4, 16, 270),
            "J2": (29, 2, 90),
            "J3": (29, 30, 270),
            "U1": (32, 16, 90),
            "U2": (20, 10.6, 0),
            "Y1": (41.5, 13.6, 0),
            "U4": (12.5, 17.175, 180),
            "U3": (12, 8.5, 0),
            "SW1": (50, 22, 0),
            "SW2": (50, 10, 0),
            "D1": (13, 24, 0),
            # Every capacitor stands at its pin.
            "C7": (28.4, 10.1, 270),
            "C8": (33, 10.1, 270),
            "C9": (38, 16.9, 0),
            "C16": (38, 18.5, 0),
            "R5": (38, 15.3, 0),
            "C10": (33, 21.9, 90),
            "C11": (29.4, 21.9, 90),
            "C6": (23.9, 21.1, 180),
            "C12": (26.1, 21.1, 180),
            "C5": (26.1, 19.5, 180),
            "R4": (26.1, 17.95, 0),
            "R3": (26.1, 16.4, 0),
            "C13": (26.1, 14.85, 180),
            "C17": (23.9, 14.85, 180),
            "C14": (20, 14.85, 180),
        },
        level="J2 J3 U1 U2",
        wired="N1 N2 N3 XIN XOUT RUN LED CC1 CC2",
        unused="J1.A8 J1.B8 U1.24 U1.25 U1.35 U3.4",
        limits=FINER,
        inner=("GND", "3V3"),
        planes=FOUR,
        belly="U1.57",
        seconds=900,
        heavy={"VBUS": 0.6, "VSYS": 0.6},
        holes=False,
    )


def esp32() -> Example:
    left = [
        "EN",
        "IO36",
        "IO39",
        "IO34",
        "IO35",
        "IO32",
        "IO33",
        "IO25",
        "IO26",
        "IO27",
        "IO14",
        "IO12",
        "IO13",
        "GND",
        "+5V",
    ]
    right = [
        "IO23",
        "IO22",
        "TXD0",
        "RXD0",
        "IO21",
        "IO19",
        "IO18",
        "IO5",
        "IO17",
        "IO16",
        "IO4",
        "IO2",
        "IO15",
        "GND",
        "+3V3",
    ]
    gpio = {36: 4, 39: 5, 34: 6, 35: 7, 32: 8, 33: 9, 25: 10, 26: 11, 27: 12, 14: 13, 12: 14, 13: 16, 15: 23, 2: 24}
    gpio |= {0: 25, 4: 26, 16: 27, 17: 28, 5: 29, 18: 30, 19: 31, 21: 33, 22: 36, 23: 37}
    return Example(
        "ESP32 board with USB-C and automatic reset",
        (34, 60),
        {
            "U1": (real("ESP32-WROOM-32E", p34=PinType.INPUT), "ESP32-WROOM-32E", MODULE),
            "U2": (real("CH340C", p4=PinType.POWER_IN), "CH340C", "SOIC-16"),
            "U3": ("Regulator_GND_OUT_IN", "AMS1117-3.3", "SOT-223"),
            "J1": SOCKET,
            "J2": (real("Conn_01x15"), "EN, inputs, 5V", "PinHeader_1x15_P2.54mm_Vertical"),
            "J3": (real("Conn_01x15"), "IO, 3.3V", "PinHeader_1x15_P2.54mm_Vertical"),
            "D1": ("Diode_Schottky", "SS14", "D_SMA"),
            "Q1": ("Transistor_NPN", "MMBT3904", "SOT-23"),
            "Q2": ("Transistor_NPN", "MMBT3904", "SOT-23"),
            "SW1": ("Button", "Reset", BUTTON),
            "SW2": ("Button", "Boot", BUTTON),
            "D2": ("LED", "Red", "LED_0603"),
            "D3": ("LED", "Blue", "LED_0603"),
            **chips("R1:5.1k R2:5.1k R3:10k R4:10k R5:10k R6:10k R7:1k R8:1k C4:10u C5:100n C6:100n C7:1u"),
            **{ref: chip(value, "C_0805") for ref, value in (("C1", "10u"), ("C2", "22u"))},
            "C3": chip("100n"),
        },
        joined(
            usb("J1"),
            *({name: f"J2.{n}"} for n, name in enumerate(left, 1)),
            *({name: f"J3.{n}"} for n, name in enumerate(right, 1)),
            {f"IO{n}": f"U1.{pin}" for n, pin in gpio.items()},
            {
                "VBUS": "D1.2",
                "+5V": "D1.1 U3.3 C1.1",
                "+3V3": "U3.2 C2.1 C3.1 C4.1 C5.1 C6.1 U1.2 U2.16 U2.4 R3.1 R4.1 R7.1",
                "USB_D+": "U2.5",
                "USB_D-": "U2.6",
                "CC1": "R1.1",
                "CC2": "R2.1",
                "TXD0": "U1.35 U2.3",
                "RXD0": "U1.34 U2.2",
                "EN": "U1.3 R3.2 C7.1 SW1.1 Q1.3",
                "IO0": "R4.2 SW2.1 Q2.3",
                "DTR": "U2.13 R5.1 Q2.2",
                "RTS": "U2.14 R6.1 Q1.2",
                "N1": "R5.2 Q1.1",
                "N2": "R6.2 Q2.1",
                "N3": "R7.2 D2.2",
                "IO2": "R8.1",
                "N4": "R8.2 D3.2",
                "GND": "U1.1 U1.15 U1.38 U1.39 U2.1 U3.1 R1.2 R2.2 SW1.2 SW2.2 D2.1 D3.1 "
                + " ".join(f"C{n}.2" for n in range(1, 8)),
            },
        ),
        {
            "U1": (0, 0),
            "J2": (-46, 10, 0, True),
            "J3": (44, 10),
            "R3": (-28, 40, 270),
            "C7": (-28, 12, 270),
            "J1": (-76, -58),
            "R1": (-54, -72, 270),
            "R2": (-44, -72, 270),
            "U2": (-16, -63),
            "D1": (-48, -38, 180),
            "U3": (-20, -36),
            "C1": (-34, -40, 270),
            "C2": (-4, -40, 270),
            "C3": (8, -40, 270),
            "R5": (24, -54),
            "R6": (24, -70),
            "Q1": (38, -54),
            "Q2": (38, -70),
            "SW1": (58, -50, 270),
            "SW2": (58, -70, 270),
            "R4": (70, -60, 270),
            **rows("C4 C5 C6 R7 R8", 22, -38, 12),
            "D2": (84, -54, 90),
            "D3": (84, -70, 90),
        },
        {
            "U1": (17, 46.8, 0),
            "J1": (17, 4, 0),
            "J2": (2.3, 32, 0),
            "J3": (31.7, 32, 0),
            "U2": (15.73, 15, 90),
            "U3": (9, 24, 0),
            "SW1": (4.5, 6, 90),
            "SW2": (29.5, 6, 90),
            "C4": (5.7, 50.4, 270),
            "C5": (5.7, 47.2, 270),
            "C7": (5.7, 44, 270),
            "C3": (16, 24, 90),
        },
        level="J2 J3 U2",
        wired="N1 N2 N3 N4 CC1 CC2",
        spare="U2",
        unused="J1.A8 J1.B8 U1.17 U1.18 U1.19 U1.20 U1.21 U1.22 U1.32",
        limits=FINE,
        inner=("GND", "3V3"),
        planes=FOUR,
        plane_area=(0, 0, 34, 52.5),  # the antenna needs room without copper
        belly="U1.39",
        heavy={"VBUS": 0.8, "+5V": 0.8},
        holes=False,
        seconds=700,
    )


def ethernet() -> Example:
    """RMII on the pins that most STM32F407 boards use."""
    top = [
        "PE3",
        "PE2",
        "PE1",
        "PE0",
        "PB9",
        "PB8",
        "PB7",
        "PB6",
        "PB5",
        "PB4",
        "PB3",
        "PD7",
        "PD6",
        "PD5",
        "PD4",
        "PD3",
    ]
    bottom = [
        "PA3",
        "PA4",
        "PA5",
        "PA6",
        "PB0",
        "PB1",
        "PE7",
        "PE8",
        "PE9",
        "PE10",
        "PE11",
        "PE12",
        "PE13",
        "PE14",
        "PE15",
        "PB10",
    ]
    numbers = dict(zip(top, (2, 1, 98, 97, 96, 95, 93, 92, 91, 90, 89, 88, 87, 86, 85, 84), strict=True))
    numbers |= dict(zip(bottom, (26, 29, 30, 31, 35, 36, *range(38, 48)), strict=True))
    named = {p.number: p.name for p in real("STM32F407VETx").pins}
    assert all(named[str(pin)] == name for name, pin in numbers.items())
    return Example(
        "STM32 board with Ethernet, USB-C and microSD, 6 layers",
        (92, 70),
        {
            "U1": (real("STM32F407VETx"), "STM32F407VET6", "LQFP-100_14x14mm_P0.5mm"),
            "U2": (real("LAN8720A"), "LAN8720A", "VQFN-24-1EP_4x4mm_P0.5mm_EP2.5x2.5mm"),
            "U3": ("Regulator_GND_OUT_IN", "AMS1117-3.3", "SOT-223"),
            "U4": GUARD,
            "J1": SOCKET,
            "J2": (real("RJ45_Hanrun_HR911105A_Horizontal"), "HR911105A", "RJ45_Hanrun_HR911105A_Horizontal"),
            "J3": (real("Micro_SD_Card"), "microSD", "microSD_HC_Molex_47219-2001"),
            "J4": ("Connector_05", "SWD", header(5)),
            "J5": ("Connector_2x10", "PB, PD, PE", "PinHeader_2x10_P2.54"),
            "J6": ("Connector_2x10", "PA, PB, PE", "PinHeader_2x10_P2.54"),
            "Y1": crystal("8MHz"),
            "Y2": crystal("25MHz"),
            "D1": ("Diode_Schottky", "SS14", "D_SMA"),
            "D2": ("LED", "Green", "LED_0603"),
            "D3": ("LED", "Blue", "LED_0603"),
            "SW1": ("Button", "Reset", BUTTON),
            "FB1": ("Inductor", "600R", "L_0805"),
            **{f"C{n}": chip("100n", "C_0402") for n in range(1, 10)},
            **{f"C{n}": chip("2.2u") for n in (10, 11)},
            **chips("C12:20p C13:20p C14:22p C15:22p C16:100n C17:100n C18:100n C19:100n C20:100n C21:1u C22:470p"),
            **{ref: chip(value, "C_0805") for ref, value in (("C23", "10u"), ("C24", "22u"), ("C25", "10u"))},
            "C26": chip("100n"),
            **chips("R1:5.1k R2:5.1k R5:10k R6:10k R7:1k R8:1k R9:1.5k R10:10k R11:33 R12:12.1k"),
            **chips("R13:49.9 R14:49.9 R15:49.9 R16:49.9 R17:270 R18:270 R19:10k"),
            **chips("R20:47k R21:47k R22:47k R23:47k R24:47k"),
        },
        joined(
            usb("J1"),
            {name: f"U1.{pin}" for name, pin in numbers.items()},
            {name: f"J5.{n}" for n, name in enumerate(top, 3)},
            {name: f"J6.{n}" for n, name in enumerate(bottom, 3)},
            {
                "VBUS": "U4.5 D1.2",
                "+5V": "D1.1 U3.3 C23.1 J5.2 J6.2",
                "+3V3": "U3.2 C24.1 C25.1 C26.1 J4.1 J5.1 J6.1 J3.4 R5.1 R9.1 R10.1 U2.9 C18.1 FB1.1 "
                + pins("U1", (6, 11, 19, 21, 22, 28, 50, 75, 100))
                + "".join(f" C{n}.1" for n in range(1, 10))
                + "".join(f" R{n}.1" for n in range(20, 25)),
                "USB_D+": "U4.1 U4.6 U1.71",
                "USB_D-": "U4.3 U4.4 U1.70",
                "CC1": "R1.1",
                "CC2": "R2.1",
                "VCAP1": "U1.49 C10.1",
                "VCAP2": "U1.73 C11.1",
                "HSE_IN": "U1.12 Y1.1 C12.1",
                "HSE_OUT": "U1.13 Y1.3 C13.1",
                "NRST": "U1.14 R5.2 SW1.1 J4.4 C20.1",
                "BOOT0": "U1.94 R6.1",
                "SWDIO": "U1.72 J4.2",
                "SWCLK": "U1.76 J4.3",
                "LED1": "U1.59 R7.1",
                "LED2": "U1.60 R8.1",
                "N1": "R7.2 D2.2",
                "N2": "R8.2 D3.2",
                "SD_D0": "U1.65 J3.7 R20.2",
                "SD_D1": "U1.66 J3.8 R21.2",
                "SD_D2": "U1.78 J3.1 R22.2",
                "SD_D3": "U1.79 J3.2 R23.2",
                "SD_CMD": "U1.83 J3.3 R24.2",
                "SD_CLK": "U1.80 J3.5",
                "RMII_CLK": "U1.24 R11.2",
                "CLK_OUT": "U2.14 R11.1",
                "MDIO": "U1.25 U2.12 R9.2",
                "MDC": "U1.16 U2.13",
                "CRS_DV": "U1.32 U2.11",
                "RXD0": "U1.33 U2.8",
                "RXD1": "U1.34 U2.7",
                "TX_EN": "U1.48 U2.16",
                "TXD0": "U1.51 U2.17",
                "TXD1": "U1.52 U2.18",
                "PHY_RST": "U1.53 U2.15 R10.2",
                "PHY_XO": "U2.4 Y2.3 C15.1",
                "PHY_XI": "U2.5 Y2.1 C14.1",
                "VDDA": "FB1.2 U2.1 U2.19 C16.1 C17.1 C19.1 R13.1 R14.1 R15.1 R16.1 J2.4 J2.5",
                "VDDCR": "U2.6 C21.1 C22.1",
                "RBIAS": "U2.24 R12.1",
                "TX+": "U2.21 J2.1 R13.2",
                "TX-": "U2.20 J2.2 R14.2",
                "RX+": "U2.23 J2.3 R15.2",
                "RX-": "U2.22 J2.6 R16.2",
                "LINK": "U2.3 R17.1",
                "SPEED": "U2.2 R18.1 R19.1",
                "N3": "R17.2 J2.9",
                "N4": "R18.2 J2.12",
                "GND": "U1.10 U1.20 U1.27 U1.74 U1.99 U2.25 U3.1 U4.2 J2.8 J2.SH J2.10 J2.11 J3.6 J3.SH J4.5 "
                "J5.19 J5.20 J6.19 J6.20 R1.2 R2.2 R6.2 R12.2 R19.2 D2.1 D3.1 SW1.2 Y1.2 Y1.4 Y2.2 Y2.4 "
                + " ".join(f"C{n}.2" for n in range(1, 27)),
            },
        ),
        {
            "U1": (0, 0),
            "U2": (92, 36),
            "J2": (160, 36),
            **rows("R13 R14 R15 R16", 128, 72, 10),
            "R17": (126, 20),
            "R18": (126, 10),
            "R19": (116, 0, 270),
            "R12": (126, 32, 270),
            "Y2": (60, 14),
            "C14": (50, 4, 270),
            "C15": (70, 4, 270),
            "R11": (60, -12),
            "Y1": (-60, 40),
            "C12": (-72, 28, 270),
            "C13": (-48, 28, 270),
            "J3": (88, -56),
            **rows("R20 R21 R22 R23 R24", 120, -44, 12),
            "J1": (-104, -56),
            "U4": (-74, -50),
            "R1": (-84, -80, 270),
            "R2": (-74, -80, 270),
            "J4": (-104, 40),
            "J5": (-64, 4),
            "J6": (-104, 4),
            "D1": (-104, -96, 180),
            "C23": (-88, -102, 270),
            "U3": (-72, -94),
            "C24": (-56, -102, 270),
            "FB1": (-38, -94),
            **rows("R5 SW1 C20 R6 R7 R8 R9 R10", -20, -84, 14),
            "D2": (36, -98, 90),
            "D3": (50, -98, 90),
            **rows(" ".join(f"C{n}" for n in (1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11)), -104, -130, 14),
            **rows("C18 C25 C26 C16 C17 C19 C21 C22", 64, -130, 14),
        },
        {
            "J2": (11.8, 25, 270),
            "U2": (32, 26, 90),
            "U1": (49, 37, 0),
            "J3": (84, 52, 90),
            "J1": (88, 31, 90),
            "U4": (79.5, 31, 0),
            "J5": (38, 65, 90),
            "J6": (49, 5, 90),
            "J4": (63, 66.5, 90),
            "SW1": (76, 66, 0),
            "U3": (74, 13, 0),
            "D1": (84, 18, 90),
            "Y1": (35, 38.6, 90),
            "Y2": (33.3, 18.6, 0),
            # The network lines go to the jack side by side, with a resistor at each of them.
            "R13": (23.88, 27.05, 90),
            "R14": (25.74, 29.75, 270),
            "R15": (25.74, 21.15, 90),
            "R16": (23.88, 23.95, 270),
            "R12": (28.4, 22.4, 270),
            "C16": (30.27, 21, 270),
            "C17": (28.38, 29.6, 90),
            "C1": (38.6, 40.6, 180),
            "C2": (38.6, 34, 180),
            "C3": (38.6, 42.2, 180),
            "C4": (38.6, 32.4, 180),
            "C5": (44, 26.6, 270),
            "C6": (56, 26.6, 270),
            "C10": (54, 26, 270),
            "C7": (59.6, 43.8, 0),
            "C11": (60, 42, 0),
            "C8": (43, 47.4, 90),
        },
        pages={
            "Power and USB": ("J1 U4 R1 R2 D1", "C23 U3 C24 C25 C26 FB1"),
            "Processor": ("U1 Y1 J4 SW1 R5 C20 R6 R7 R8", "C1 C2 C3 C4 C5 C6 C7 C8 C9 C10 C11"),
            "Ethernet": ("R13 R14 R15 R16 R9 R10 R11 R19", "Y2 U2 R12 R17 R18 J2", "C18 C16 C17 C19 C21 C22"),
            "Card and connectors": ("J3 R20 R21 R22 R23 R24", "J5 J6"),
        },
        level="J2 J3 J4 J5 J6 U2",
        wired="N1 N2 N3 N4 HSE_IN HSE_OUT PHY_XI PHY_XO CC1 CC2 RBIAS",
        spare="U1",
        unused="J1.A8 J1.B8 U2.10 J2.7",
        limits=FINE,
        inner=("GND", "Signals", "3V3", "GND"),
        planes={Layer.IN1: "GND", Layer.IN3: "+3V3", Layer.IN4: "GND", Layer.BOTTOM: "GND"},
        pairs=(
            Pair("USB", ("USB_D+", "USB_D-"), 90, "U4.1 U4.3", ((70, 31), (60.25, 40.75)), "U1.71 U1.70", 4),
            Pair("TX", ("TX+", "TX-"), 100, "U2.21 U2.20", ((28.6, 26.5), (26.7, 28.4), (22.6, 28.4)), tolerance=6),
            Pair("RX", ("RX+", "RX-"), 100, "U2.23 U2.22", ((28.6, 25.5), (25.7, 22.6), (22.6, 22.6)), tolerance=7),
        ),
        # The jack has them in the opposite order, so one line of each pair goes around the pin of the other one.
        traces=(
            ("TX-", 0.22, ((22.6, 28.585), (21.335, 28.585), "J2.2")),
            (
                "TX+",
                0.22,
                ((22.6, 28.215), (21.435, 27.05), (20.2, 27.05), (19.7, 27.55), (19.7, 28.16), "J2.1"),
            ),
            ("RX-", 0.22, ((22.6, 22.785), (21.265, 22.785), "J2.6")),
            (
                "RX+",
                0.22,
                ((22.6, 22.415), (22.4, 22.415), (21.985, 22), (20.2, 22), (19.67, 22.53), (19.67, 25.63), "J2.3"),
            ),
            ("TX+", 0.22, ("R13.2", (23.88, 28.215))),
            ("TX-", 0.22, ("R14.2", (25.74, 28.585))),
            ("RX+", 0.22, ("R15.2", (25.74, 22.415))),
            ("RX-", 0.22, ("R16.2", (23.88, 22.785))),
        ),
        belly="U2.25",
        heavy={"VBUS": 0.8, "+5V": 0.8},
        seconds=900,
    )


ADVANCED: dict[str, Callable[[], Example]] = {
    "step-down-converter": buck,
    "stepper-driver": stepper,
    "rp2040-board": rp2040,
    "esp32-board": esp32,
    "ethernet-board": ethernet,
}
