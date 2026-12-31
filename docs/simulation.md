# Simulation

CircuitForge calculates circuits with [ngspice](https://ngspice.sourceforge.io/). On Windows it comes with the program. On Linux and macOS, install it with your package manager (`apt install ngspice`, `brew install ngspice`). Everything runs on your own computer.

Open the panel with **Ctrl+5** and calculate with **F9**.

**Every curve and number comes from ngspice.** When it cannot calculate a circuit, you see an explanation and no curve. A result is only as good as the models behind it, so the **Models** tab says for every part what was used.

## Kinds of calculation

| Kind | Answers |
| --- | --- |
| Operating point | Voltages, currents and power of the parts when nothing changes |
| DC sweep | How the circuit reacts when one source or supply takes many values |
| AC response | Gain and phase over frequency, for small signals around the operating point |
| Over time | What happens after switching on, or with signals that change |

For a DC sweep choose what to vary, and for an AC response the input that carries the test signal. The settings are part of the project and can be undone.

## Supplies

A net with a power symbol needs a voltage. The program looks, in this order, at what you entered, at the name (`+3V3`, `12V`), and at the value of a connector that joins the net and ground (`5V`). If none of these gives a voltage, the panel asks for it. Nothing is guessed. A net driven by a source or a regulator in the circuit gets no supply of its own.

**Switch the supplies on at the start** begins a calculation over time with everything at zero. Oscillators need this to start.

A circuit needs a ground symbol, and a power symbol or a source that feeds it. A label such as `5V` only names a net.

## Signals

Place `Source voltage` or `Source current` from the library and write its value:

- `5V` for a steady value
- `SINE(offset amplitude frequency)`, such as `SINE(0 1 1k)`
- `PULSE(low high delay rise fall width period)`, such as `PULSE(0 5 0 1u 1u 0.5m 1m)`
- `PWL(time value time value …)` for a line through points

Sources exist only in the schematic. They need no footprint and do not appear on the PCB or in the parts list.

## Probes

Press **V** in the schematic, or choose **Add probe**. Then click a wire or a pin for its voltage, or a part for its current. Click it again to remove the probe.

Move the pointer over the plot to read the values. A click sets a marker, and the distance from it is shown while you move on. Drag to zoom, and double-click to see everything again. **Save values** writes the points as a CSV file and **Save picture** saves the plot. The **Values** tab lists the voltage of every net and the current and power of the parts.

## Symbols are not models

A symbol says how a part is connected. A model says how it behaves. The program uses, in this order:

1. the model you chose for the part,
2. a model in the project with the same name as the part's value,
3. a generic model, if the kind of part has one.

A part without a model stops the calculation until you choose one or leave the part out.

| Part | Generic model |
| --- | --- |
| Resistor, capacitor, inductor | Ideal, with the value from the schematic |
| Diodes | A small silicon diode, a 600 V rectifier (1N400x, 1N54xx) or a 40 V Schottky diode |
| Zener diode | Breaks down at the voltage in its value, at 5 mA |
| LED | Forward voltage by colour, from 1.2 V (infrared) to 3.3 V (UV), at 10 mA |
| Transistors | A gain of 200 (NPN, PNP); a threshold of 2 V (MOSFETs) |
| 555 timer | Simplified bipolar 555. Its frequency was within 3.1 % of the usual formula in 72 test circuits |
| Dual amplifier (LM358 and similar) | Simplified LM358: 0.7 MHz, 0.3 V/µs, output up to 1.5 V below the supply |
| Fixed regulators (78xx, 1117) | Ideal output voltage and a fixed voltage loss. No own consumption, no current limit |
| Buttons and switches | Open or closed, as you choose |
| Connectors, test points, holes | Nothing |

These are not models of the manufacturers. They are good for seeing whether and how a circuit works, not for limits such as losses, temperature, exact switching times or behaviour outside the ratings.

### Models of a manufacturer

Choose **SPICE models of this project** on the **Models** tab and paste the text of a SPICE model (`.model` or `.subckt`), or load it from a file. Then pick it for the part. Check the order of the pins: SPICE models have no pin names that a program could rely on. The models are saved in the project.

Commands in a model text that would run programs or read other files are refused. Encrypted models and models written for LTspice only cannot be used.

## When it fails

| Message | Usual reason |
| --- | --- |
| Something changes faster than it can calculate | Capacitors or switches without any resistance |
| No single solution | Two voltage sources side by side, or a net without a path to ground |
| No steady state | An oscillator. Calculate it over time, with the supplies switched on at the start |
| A model text uses another model that is missing | Add that model too |

The **Assumptions** tab lists what was simplified or left out, and which ngspice is in use.

## What it does not do

- Tolerances, noise and distortion are not calculated. One temperature applies to all parts, and parts do not warm themselves.
- The traces of the PCB are not part of the circuit.
- Digital circuits and microcontrollers have no models.
- One calculation stops after two minutes.

**Ask the assistant** has your AI service put a finished result into words. It gets the numbers from ngspice and cannot change them.
