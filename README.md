# CircuitForge

A schematic and PCB editor that runs on your own computer and stores its projects as plain files. It works without an account or an internet connection.

Version 1.2 covers the path from a circuit to a checked board: draw the schematic, check it against electrical rules, send it to the PCB, place, route, and check the result against design rules. The PCB editor also works on its own, without a schematic.

> **You cannot order boards from version 1.2 yet.** It does not export manufacturing files. Those arrive in version 1.3 of the [roadmap](ROADMAP.md).

![The example schematic](docs/screenshot-schematic.png)

![The example board](docs/screenshot.png)

![Design rule violations after a careless change](docs/screenshot-checks.png)

## Run it

**Windows, without installing anything:** start `CircuitForge-1.2.1.exe`. The same program is also available as `CircuitForge-1.2.1-windows-x64.zip`, a folder that opens faster. The program is not code-signed, so Windows may show a SmartScreen warning the first time.

**From source (Windows, Linux, macOS), with Python 3.11 or newer:**

```
python -m venv .venv
.venv\Scripts\activate          (Linux and macOS: source .venv/bin/activate)
pip install -e .
python -m circuitforge
```

On first start, choose **Open the example board**, or press **F1** for the [getting-started guide](circuitforge/resources/getting-started.md).

## What works in 1.2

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
| Routing | 45°, 90° and free corners, two copper layers, vias while routing, width selection, prevention of short circuits, a warning where a trace comes too close |
| Design rules | 22 rules, checked while you edit or on request (F7): clearances, short circuits, open connections, trace widths, vias, drills, annular rings, hole spacing, board edge, overlapping parts, silkscreen. Markers on the board, measured and required values, an explanation for each |
| Rule settings | Board limits, net classes, limits for single nets, severity per rule, presets for JLCPCB, OSH Park and AISLER with their sources, accepted violations with a reason |
| Reports | The check results as a web page or a CSV table |
| Editing | Undo and redo, multi-selection, move, rotate, flip, duplicate, delete, nudge; attached traces follow parts |
| View | Zoom, pan, fit, grid and snapping, mm and mil, measuring, layer visibility and colours, dark and light themes |

Press **F2** in the application for all shortcuts.

## Known limitations

- The design rules check covers geometry only. It does not know how much current a trace carries, how hot it gets, or whether a signal arrives cleanly.
- Reference and value texts are not part of the silkscreen checks. Neither are slots, solder mask openings or castellated edges.
- Presets repeat figures that were read from the manufacturers' pages on 2026-12-29. They are the least a process accepts and can change, so check the page before ordering.
- Routing refuses traces and vias that would touch another net. It only warns about ones that come too close.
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
