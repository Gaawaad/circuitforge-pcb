# CircuitForge

A PCB editor that runs on your own computer and stores its projects as plain files. It works without an account or an internet connection.

Version 1.0 covers the path from an empty board to a routed one: draw the outline, place footprints, assign nets, route traces and vias, save, and reopen.

> **Do not order boards from version 1.0.** It does not check clearances and does not export manufacturing files. Those arrive in versions 1.2 and 1.3 of the [roadmap](ROADMAP.md).

![The example board](docs/screenshot.png)

## Run it

**Windows, without installing anything:** start `CircuitForge-1.0.0.exe`. The same program is also available as `CircuitForge-1.0.0-windows-x64.zip`, a folder that opens faster. The program is not code-signed, so Windows may show a SmartScreen warning the first time.

**From source (Windows, Linux, macOS), with Python 3.11 or newer:**

```
python -m venv .venv
.venv\Scripts\activate          (Linux and macOS: source .venv/bin/activate)
pip install -e .
python -m circuitforge
```

On first start, choose **Open the example board**, or press **F1** for the [getting-started guide](circuitforge/resources/getting-started.md).

## What works in 1.0

| Area | Features |
| --- | --- |
| Projects | New, open, save, Save As, recent files, autosave, crash recovery, a backup of the previous save |
| Board | Rectangular and polygon outlines, with corners that can be dragged, typed, added and removed |
| Parts | 62 footprints, search and preview, rotation, both board sides, references and values |
| Nets | Connect pad to pad, assign by pad, rename, delete, merge, highlight |
| Routing | 45°, 90° and free corners, two copper layers, vias while routing, width selection, prevention of short circuits |
| Editing | Undo and redo, multi-selection, move, rotate, flip, duplicate, delete, nudge; attached traces follow parts |
| View | Zoom, pan, fit, grid and snapping, mm and mil, measuring, layer visibility and colours, dark and light themes |
| Messages | Unrouted connections, short circuits, pads without a net, duplicate references, objects outside the board |

Press **F2** in the application for all shortcuts.

## Known limitations

- Clearance, annular ring and spacing rules are not checked. Routing only refuses traces and vias that would *touch* another net.
- There is no schematic. Nets are assigned on the board.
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
