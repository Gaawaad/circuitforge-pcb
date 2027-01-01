"""The example projects that come with the program.

The first one is built by :mod:`example`. The others are files in ``resources/examples``, which
``packaging/make_examples.py`` makes.
"""

from __future__ import annotations

from dataclasses import dataclass
from importlib import resources

from .example import build_example
from .project import Project, loads

BLINKER = "555-led-blinker"


@dataclass(frozen=True, slots=True)
class Example:
    key: str
    title: str
    about: str  # what it does
    tryout: str  # what to look at or to change first
    simulated: bool = True


EXAMPLES: tuple[Example, ...] = (
    Example(
        BLINKER,
        "555 LED blinker",
        "The classic first circuit: a 555 timer switches an LED on and off about once a second.",
        "Press F9 to see the output and the timing capacitor. A smaller C1 makes it blink faster.",
    ),
    Example(
        "led-flasher",
        "Two-LED flasher with transistors",
        "Two transistors switch each other off in turn, so a red and a green LED flash alternately. "
        "This circuit is called an astable multivibrator. It runs from 5 V.",
        "Press F9 to see both sides change about 1.7 times a second. C1, C2, R2 and R3 set the speed.",
    ),
    Example(
        "power-supply",
        "5 V and 3.3 V power supply",
        "Makes 5 V and 3.3 V from a 9 V adapter, for a breadboard or a small project. A diode protects it against "
        "a reversed plug. Without a heat sink, take no more than about 200 mA from both outputs together.",
        "Press F9 to see the voltages after the diode and at both outputs. The connections use wider traces.",
    ),
    Example(
        "night-light",
        "Automatic night light",
        "Switches two white LEDs on when it gets dark. An LM358 compares a light-dependent resistor with the level "
        "that you set with a potentiometer.",
        "Press F9: in the simulation it gets dark within 8 seconds, and the LEDs switch on at the set level. "
        "R3 keeps them from flickering at dusk.",
    ),
    Example(
        "motor-speed",
        "Motor speed control with a 555",
        "Sets the speed of a 12 V DC motor, or the brightness of an LED strip, with a potentiometer. A 555 switches a "
        "MOSFET on and off about 1300 times a second. Made for up to about 2 A.",
        "Press F9 to see the pulses at the gate. The motor current runs through the widest traces of the board.",
    ),
    Example(
        "led-chaser",
        "LED chaser with a 555 and a CD4017",
        "A light runs along ten LEDs. The 555 gives the beat, the counter CD4017 switches from one LED to the next, "
        "and a potentiometer sets the speed.",
        "Press F9 to see the clock and the first three outputs, one after the other.",
    ),
    Example(
        "microphone-preamp",
        "Microphone preamplifier",
        "Makes the weak signal of an electret microphone about 48 times larger, enough for the input of an amplifier "
        "or a microcontroller.",
        "Press F9 to see the gain at each frequency. R5 and R6 set it.",
    ),
    Example(
        "lm386-amplifier",
        "LM386 audio amplifier",
        "A small amplifier for an 8 ohm speaker, with a volume control. It makes the signal 20 times larger, "
        "or 200 times with a jumper on J3.",
        "Press F9 to compare the signal after the volume control with the one at the speaker.",
    ),
    Example(
        "low-pass-filter",
        "1 kHz low-pass filter",
        "Lets low tones pass and holds back everything above about 1 kHz. This arrangement around an amplifier "
        "is called a Sallen-Key filter.",
        "Press F9 to see how the output falls above 1 kHz. R4, R5, C4 and C5 set the frequency.",
    ),
    Example(
        "level-shifter",
        "3.3 V to 5 V level shifter",
        "Connects four signals between 3.3 V parts and 5 V parts, in both directions. It suits slower connections "
        "such as I2C.",
        "Press F9 to see a 3.3 V signal come out as a 5 V signal.",
    ),
    Example(
        "arduino-board",
        "Arduino-compatible board",
        "An ATmega328P with a 16 MHz crystal, reset button, two LEDs, all pins on headers, and connectors for a USB "
        "serial adapter and a programmer. The chip needs the Arduino bootloader. It takes 5 V from the adapter or J6.",
        "Look at how the crystal and the 100 nF capacitors sit close to the chip. A microcontroller runs a program, "
        "so this one has no simulation.",
        simulated=False,
    ),
    Example(
        "step-down-converter",
        "12 V to 5 V converter for 3 A, 4 layers",
        "A TPS5430 switches the input on and off 500,000 times a second, and a coil and capacitors make a steady 5 V "
        "from it. Little power is lost, so it needs no heat sink. Two inner planes carry the ground and the heat.",
        "Press F9 to see the output start, and how little it moves when the load jumps to 2 A. On the PCB, see how short the loop between "
        "C1, U1 and D1 is.",
    ),
    Example(
        "stepper-driver",
        "Quiet stepper motor driver, 4 layers",
        "A TMC2209 moves the motor of a 3D printer or a small machine in fine steps. It takes signals for step and "
        "direction from a microcontroller. A potentiometer sets the current.",
        "Look at the 9 vias below U1, which lead its heat into the planes, and at the wide traces to the motor.",
        simulated=False,
    ),
    Example(
        "rp2040-board",
        "RP2040 board with USB-C, 4 layers",
        "A small board with the chip of the Raspberry Pi Pico, 16 MB of memory, buttons for BOOTSEL and reset, and "
        "headers for a breadboard.",
        "Switch the inner layers on and off: one is a ground plane, the other one brings 3.3 V to every pin through "
        "a short via.",
        simulated=False,
    ),
    Example(
        "esp32-board",
        "ESP32 Wi-Fi board with USB-C, 4 layers",
        "An ESP32 module for Wi-Fi and Bluetooth with a USB serial chip. Two transistors start the download of a "
        "program without pressing a button.",
        "Look at the end of the board with the antenna: no layer has copper there, so that the radio works well.",
        simulated=False,
    ),
    Example(
        "ethernet-board",
        "STM32 board with Ethernet, 6 layers",
        "An STM32F407 with a LAN8720A for a 100 Mbit network, a microSD card, USB-C and a debug connector. "
        "This is the largest example, and its schematic has four sheets.",
        "Open the Pairs panel: USB and the network lines run as differential pairs with 90 and 100 ohms over a "
        "ground plane.",
        simulated=False,
    ),
)


def find(key: str) -> Example:
    return next(e for e in EXAMPLES if e.key == key)


def open_example(key: str) -> Project:
    """A fresh copy of an example, which has no file until the user saves it."""
    if key == BLINKER:
        return build_example()
    file = resources.files("circuitforge").joinpath("resources", "examples", f"{key}.cforge")
    return loads(file.read_text(encoding="utf-8"))
