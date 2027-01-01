# Calculators

Open them with **Ctrl+6** or **View > Calculators**. They work without a connection and change nothing in the design. Every window shows the formula, the assumptions and the limits beside the result. This page repeats them; it is made from the same texts, so both agree.

Values accept prefixes and units: `4k7`, `100n`, `0.5 mm`, `20 mA`.

## Trace width

How wide a trace must be for a current.

| Input | Unit | Start value | Note |
| --- | --- | --- | --- |
| Current | A | 1 | Continuous current, or the effective value |
| Temperature rise | K | 10 | How much warmer than its surroundings the copper may get |
| Copper thickness |  | 18 µm (½ oz) / 35 µm (1 oz) / 70 µm (2 oz) / 105 µm (3 oz) |  |
| Layer |  | Outer / Inner |  |
| Length | mm | 50 |  |
| Ambient temperature | °C | 25 | Around the board, inside its case |

**Formula.** I = k · ΔT^0.44 · A^0.725, with I in A, ΔT in K, A in square mils, and k = 0.048 on outer or 0.024 on inner layers (IPC-2221). Width = A / thickness. Resistance as under Voltage drop.

**Assumptions and limits.**

- IPC-2221 is a curve through old measurements. It is on the safe side for most boards with planes. The newer IPC-2152 is more exact, but needs its charts.
- One trace on its own is assumed. Traces side by side warm each other.
- Finished copper is often thinner than its nominal value. Ask your board maker for the least thickness.

## Voltage drop

What a trace loses between its ends.

| Input | Unit | Start value | Note |
| --- | --- | --- | --- |
| Current | A | 1 | Continuous current, or the effective value |
| Trace width | mm | 0.5 |  |
| Length | mm | 100 |  |
| Copper thickness |  | 18 µm (½ oz) / 35 µm (1 oz) / 70 µm (2 oz) / 105 µm (3 oz) |  |
| Copper temperature | °C | 40 |  |
| Way back |  | Not counted / Same width and length |  |
| Supply voltage | V | 5 | 0 when it does not matter |

**Formula.** R = ρ · (1 + α · (T − 20 °C)) · length / (width · thickness), with ρ = 1.724·10⁻⁸ Ωm and α = 0.00393 / K. Drop = R · I.

**Assumptions and limits.**

- Direct current. At high frequencies the current keeps to the surface and the drop is larger.
- Joints, connectors and vias add to it. The Vias calculator gives their share.

## Vias for a current

How many vias a current needs, and the trace that goes with them.

| Input | Unit | Start value | Note |
| --- | --- | --- | --- |
| Current | A | 1 | Continuous current, or the effective value |
| Temperature rise | K | 10 | How much warmer than its surroundings the copper may get |
| Finished hole | mm | 0.3 |  |
| Copper in the hole | µm | 20 | Board makers promise 18 to 25 µm |
| Board thickness | mm | 1.6 |  |
| Copper thickness |  | 18 µm (½ oz) / 35 µm (1 oz) / 70 µm (2 oz) / 105 µm (3 oz) |  |
| Constant |  | Outer layer / Inner layer (safer) |  |
| Ambient temperature | °C | 25 | Around the board, inside its case |

**Formula.** Cross-section = π · (hole + plating) · plating. I = k · ΔT^0.44 · A^0.725, with I in A, ΔT in K, A in square mils, and k = 0.048 on outer or 0.024 on inner layers (IPC-2221). Several vias are assumed to share the current equally.

**Assumptions and limits.**

- IPC-2221 was not measured on vias. Using it with the constant for inner layers is a common and careful estimate.
- The first vias on the way take more than their share. Leave some margin.

## Heat and temperature

Whether a part gets too hot.

| Input | Unit | Start value | Note |
| --- | --- | --- | --- |
| Voltage across the part | V | 7 | For a linear regulator: input minus output |
| Current through it | A | 0.2 |  |
| Thermal resistance to air | K/W | 60 | RθJA in the datasheet |
| Ambient temperature | °C | 25 | Around the board, inside its case |
| Highest junction temperature | °C | 125 | From the datasheet |

**Formula.** P = U · I. Junction temperature = ambient + P · RθJA.

**Assumptions and limits.**

- RθJA in a datasheet belongs to a test board. On your board it can be twice as high with little copper around the part.
- Steady operation is assumed, not short pulses.

## Voltage divider

Two standard resistors for a wanted voltage.

| Input | Unit | Start value | Note |
| --- | --- | --- | --- |
| Input voltage | V | 12 |  |
| Wanted output | V | 3.3 |  |
| Total resistance, about | Ω | 20k | Both together. More saves current, less is steadier |
| Load resistance | Ω | 0 | 0 when nothing draws current from the output |
| Resistor series |  | E12 (10 %) / E24 (5 %) / E96 (1 %) |  |

**Formula.** Output = input · R2 / (R1 + R2), with the load in parallel to R2.

**Assumptions and limits.**

- Resistors are taken as exact. With 1 % parts the output can be off by up to about 2 %.
- A divider is a reference, not a supply. Its output sinks when a load draws current.

## LED resistor

The resistor in series with one or more LEDs.

| Input | Unit | Start value | Note |
| --- | --- | --- | --- |
| Supply voltage | V | 5 |  |
| Forward voltage of one LED | V | 2 | From the datasheet. Red is about 2 V, blue and white 3 V |
| Wanted current | A | 10m |  |
| LEDs in series |  | 1 |  |
| Resistor series |  | E12 (10 %) / E24 (5 %) / E96 (1 %) |  |

**Formula.** R = (supply − number · forward voltage) / current, rounded up to the next standard value.

**Assumptions and limits.**

- The forward voltage changes with current, temperature and from one LED to the next.
- The rating to choose is at least twice the power, which keeps the resistor cool.

## RC filter

A resistor for a wanted cut-off frequency.

| Input | Unit | Start value | Note |
| --- | --- | --- | --- |
| Type |  | Low-pass / High-pass |  |
| Cut-off frequency | Hz | 1k |  |
| Capacitor | F | 100n |  |
| Resistor series |  | E12 (10 %) / E24 (5 %) / E96 (1 %) |  |

**Formula.** f = 1 / (2 · π · R · C). Beyond it the signal falls by 20 dB per decade.

**Assumptions and limits.**

- The source has no resistance and nothing loads the output. Keep the source below and the load above ten times R.
- Capacitors are often 10 to 20 % off, and ceramic ones lose capacitance with voltage.

## Decoupling

Capacitors that keep a supply steady when a circuit suddenly draws current.

| Input | Unit | Start value | Note |
| --- | --- | --- | --- |
| Sudden extra current | A | 100m |  |
| Until the supply follows | s | 100n |  |
| Allowed dip | V | 50m |  |
| Rise time of the current | s | 5n |  |
| Capacitor size | F | 100n |  |
| Inductance of its connection | H | 1.5n | About 1 nH for the part and 1 nH for each millimetre of loop |

**Formula.** C = I · t / dip. Dip from the inductance = L · I / rise time. Resonance = 1 / (2 · π · √(L · C)).

**Assumptions and limits.**

- A first estimate. The datasheet of the circuit has the last word.
- Usual practice: 100 nF at every supply pin, as close as possible, and one larger capacitor of 1 to 10 µF for each circuit.
- Ceramic capacitors lose much of their capacitance near their rated voltage.

## Impedance

The impedance of a trace, or of a differential pair, over a copper plane.

| Input | Unit | Start value | Note |
| --- | --- | --- | --- |
| Traces |  | One trace / Differential pair |  |
| Place |  | On the surface / Between two planes |  |
| Wanted impedance | Ω | 90 | USB 90, Ethernet, HDMI and LVDS 100, one trace usually 50 |
| Trace width | mm | 0.28 |  |
| Gap between the traces | mm | 0.15 | Not used for one trace |
| Distance to the plane | mm | 0.21 | The thickness of the material between them |
| Dielectric constant |  | 4.4 | About 4 to 4.6 for FR-4 |
| Copper thickness | µm | 35 |  |

**Formula.** Impedance = √(L / C), from the electric field around the traces, which is worked out numerically (method of moments with mirror images).

**Assumptions and limits.**

- Within about 1 % of the exact result for the shape that is given. The real board differs more: the thickness and the material vary, so manufacturers promise 10 % at best.
- Solder mask is left out. It lowers the impedance of traces on the surface by a few per cent.
- The plane reaches far to both sides without gaps. Other copper beside the traces is left out, and lowers the impedance when it is closer than about the distance to the plane.

## Supply pins of your design

The Decoupling page also lists the supply pins of every circuit with the capacitors to ground on the same net and, when the board is placed, the distance between the pads. It points out a pin without a capacitor, one without a capacitor of 1 µF or less, and one whose closest small capacitor is more than 5 mm away. It looks at the connections, not at the path the current takes. What a circuit really needs is in its datasheet.
