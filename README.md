# CircuitForge

A schematic and PCB editor that runs on your own computer and stores its projects as plain files. It works without an account or an internet connection.

Version 1.1 covers the path from a circuit to a routed board: draw the schematic, check it against electrical rules, send it to the PCB, place and route. The PCB editor also works on its own, without a schematic.

> **Do not order boards from version 1.1.** It does not check clearances and does not export manufacturing files. Those arrive in versions 1.2 and 1.3 of the [roadmap](ROADMAP.md).

![The example schematic](docs/screenshot-schematic.png)

![The example board](docs/screenshot.png)

## Run it

**Windows, without installing anything:** start `CircuitForge-1.1.0.exe`. The same program is also available as `CircuitForge-1.1.0-windows-x64.zip`, a folder that opens faster. The program is not code-signed, so Windows may show a SmartScreen warning the first time.

**From source (Windows, Linux, macOS), with Python 3.11 or newer:**

```
python -m venv .venv
.venv\Scripts\activate          (Linux and macOS: source .venv/bin/activate)
pip install -e .
python -m circuitforge
```

On first start, choose **Open the example board**, or press **F1** for the [getting-started guide](circuitforge/resources/getting-started.md).

## What works in 1.1

| Area | Features |
| --- | --- |
| Projects | New, open, save, Save As, recent files, autosave, crash recovery, a backup of the previous save |
| Schematic | 43 symbols with search and preview, wires, junctions, net labels, ground and power symbols, references, values, free properties, automatic numbering; wires follow moved parts |
| Electrical rules | 19 rules, checked while you draw. Each can be an error, a warning, information or off. Single violations can be accepted with a written reason |
| Schematic to PCB | Footprint and pin-to-pad assignment per part, a list of every difference before anything changes, renamed nets keep their traces, one undo step |
| PCB to schematic | References and values changed on the board can be taken back |
| Board | Rectangular and polygon outlines, with corners that can be dragged, typed, added and removed |
| Parts | 66 footprints, search and preview, rotation, both board sides, references and values |
| Nets | Connect pad to pad, assign by pad, rename, delete, merge, highlight |
| Routing | 45°, 90° and free corners, two copper layers, vias while routing, width selection, prevention of short circuits |
| Editing | Undo and redo, multi-selection, move, rotate, flip, duplicate, delete, nudge; attached traces follow parts |
| View | Zoom, pan, fit, grid and snapping, mm and mil, measuring, layer visibility and colours, dark and light themes |
| Messages | Unrouted connections, short circuits, pads without a net, duplicate references, objects outside the board |

Press **F2** in the application for all shortcuts.

## Known limitations

- Clearance, annular ring and spacing rules are not checked. Routing only refuses traces and vias that would *touch* another net.
- A schematic is one A4 sheet. There are no hierarchical sheets, buses, or parts split into several symbols (an LM358 is one symbol with both amplifiers).
- The electrical rules look at pin types and drawing mistakes. They cannot tell whether a circuit works or whether ratings are sufficient.
- Symbols cannot be edited or imported. Generic symbols carry no ratings.
- Connections are only changed in the schematic. Nets edited on the board for parts that have a symbol are replaced at the next update.
- There is no printing or PDF export yet.
- There are no copper zones, free text, or manufacturing export.
- Footprints cannot be edited or imported. The built-in ones are generic land patterns, so compare them with your part's datasheet.
- Traces that follow a moved part stretch; they are not rerouted and may end up at odd angles.
- Flipping a part does not move its traces to the other layer.
- On Windows, the automated tests and a start-up check run on Windows Server in GitHub Actions. Nobody has yet worked with it by hand on a Windows desktop. macOS is untested.

## Develop

```
pip install -e ".[dev]"
pytest                     # core tests and tests that drive the real window
ruff check . && ruff format --check . && mypy
```

Build the Windows program on Windows with:

```
powershell -ExecutionPolicy Bypass -File packaging\build_windows.ps1
```

It installs pinned versions in a private environment, runs the tests, builds the program, starts it once as a check, and writes the `.exe` and a ZIP to `dist`.

See [ARCHITECTURE.md](ARCHITECTURE.md) for how the code is organised, [ROADMAP.md](ROADMAP.md) for what comes next and the acceptance checklist, and [CHANGELOG.md](CHANGELOG.md) for the history.
