# Architecture

## Technology choice

CircuitForge uses **Python with Qt (PySide6)**. The alternative considered was Tauri with React, TypeScript and Rust.

| | Python and Qt | Tauri, React and Rust |
| --- | --- | --- |
| Building the editor | Docking panels, menus, shortcuts and precise 2D drawing are part of Qt | Docking, canvas interaction and a bridge between two languages must be built or assembled |
| Speed | Slower language, but drawing is native code | Fast geometry in Rust |
| Later versions | Good access to ngspice, STEP and numeric libraries | Possible, with more integration work |
| Platforms | One rendering engine on Windows, Linux and macOS | Depends on each system's web view |
| Program size | About 65 MB unpacked | Much smaller |

The deciding factor is that most of the work in this product is a dense desktop interface plus geometry, and Qt supplies the first part. The risk is speed on large boards. It is contained by keeping geometry and connectivity in a core package with no Qt dependency, so that slow parts can move to NumPy or a compiled module without touching the interface.

Measured on the development machine with 325 components, 700 pads and 1,225 traces: redrawing after a zoom takes about 17 ms, an edit about 30 ms, and a full connectivity analysis about 170 ms (run after the edit, not during a drag).

The canvas is a custom widget rather than `QGraphicsScene`. The board model stays the only copy of the design, and picking uses the same exact geometry as connectivity.

## Layout

```
circuitforge/
  core/               no Qt imports allowed (enforced by a test)
    units.py          nanometre integers, parsing and formatting of mm and mil
    geometry.py       points, polygons, shapes, distances
    model.py          immutable design objects and the Board
    document.py       undo and redo history
    ops.py            every design operation, as a function from board to changes
    connectivity.py   joined copper, missing connections, short circuits
    routing.py        corner geometry, obstacle lookup
    checks.py         messages about the board
    schematic.py      symbols, wires, labels and the Schematic
    symbols.py        built-in symbols
    netlist.py        nets worked out from the drawing
    sheet_ops.py      every schematic operation
    erc.py            electrical rules, severities and accepted exceptions
    sync.py           differences between schematic and board
    library.py        built-in footprints
    project.py        file format, validation, migration, atomic saving
    example.py        the example project
  ui/
    state.py          the open project, selection and options, with change signals
    base_canvas.py    view control, events and tool dispatch for both canvases
    canvas.py         board: picking, snapping, painting
    render.py         board drawing
    tools.py          select, place, route, via, connect, outline, measure
    panels.py         explorer, library, nets, properties, layers, messages
    sheet_*.py        the same parts for the schematic
    workspace.py      what the window expects from a workspace
    board_workspace.py, sheet_workspace.py
                      actions, toolbars and commands of each side
    main_window.py    shared menus, docks, project handling
    recovery.py       autosave and crash recovery
  app.py              start-up, logging, unexpected-error handling
```

Modules for later versions (DRC, export, simulation, AI) do not exist yet. They will be packages beside or inside `core` that read the same model.

## Rules the code relies on

**Units.** Every length is an integer number of nanometres. 1 mm and 1 mil are both whole numbers of nanometres, so nothing is lost by converting. Text is converted only at the edge of the interface.

**Coordinates.** X grows right, Y grows up, and angles turn counter-clockwise, as in Gerber. A part on the bottom is mirrored in its own X direction, then rotated, then moved.

**Shapes.** Pads, traces and vias are all a point, segment or convex polygon swept by a disc. One distance function covers all of them. The version 1.2 clearance check will use the same function.

**Edits.** Design objects are immutable and have permanent ids. An operation returns `{id: new object or None}`. `Document.execute` applies it and remembers the reverse, so every operation can be undone without code of its own. `apply` rejects changes that would leave references to missing nets or duplicate net names, and restores the previous state.

**Tools never change the board while the user is deciding.** They show a preview and submit one edit at the end.

**Connectivity follows copper.** Items are joined when they share a layer and their outlines touch. Drawing a line near a pad connects nothing.

**A schematic is connected by position.** A wire end, pin or label joins whatever it lies on. Wires that only cross are joined by a junction. Equal names on labels and power symbols join their nets. Pins and wires sit on a 50 mil grid, so this needs no tolerance.

**Moving never breaks a connection.** Wires bend, split at joints or are added so that the nets stay as they were. When an object is dropped onto another net, the application says so.

**The board is updated from a plan.** `plan_board_update` returns the differences in words and the matching changes, and the dialog shows them before anything happens. Parts are matched by the symbol id stored on the board part, then by reference. Nets are matched by name, then by the pads they share, so traces survive a renamed net.

**Accepted violations have stable keys.** A key is built from the objects involved, so an exception stays valid when a part is moved or renamed. Exceptions whose violation is gone are listed.

## Project files

A project is a UTF-8 JSON file ending in `.cforge`:

- `format_version` is 2, which added the schematic. Older files are upgraded by functions registered in `MIGRATIONS`. Files from newer versions are refused with an explanation.
- Objects are sorted by id, so saving an unchanged project changes only the modification date.
- Each footprint and symbol in use is stored in the file. A later change to the library cannot alter an existing board.
- `editor` holds grid, units and default sizes. It is separate from the design and is not part of undo.

Every value is checked on loading. Saving writes a temporary file and swaps it in, and the previous version is kept as `.cforge.bak`.

Autosave writes to the application data folder every 20 seconds while there are unsaved changes, never over the project file. Each running window holds a lock on its copy; a copy without a live lock is offered for recovery at the next start.
