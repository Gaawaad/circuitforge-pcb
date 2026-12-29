# Changelog

## 1.1.1

- Fixed the error "'str' object has no attribute 'value'". It appeared after choosing an entry from the Layer, Corners or Units list in the PCB toolbar, or changing the side of a part or the layer of a trace in the Properties panel. Versions 1.0.0 and 1.1.0 are affected.
- Added tests that operate every list, button and tree in both workspaces

## 1.1.0

Adds the schematic editor.

- Schematic workspace beside the PCB: 43 symbols, wires, junctions, net labels, power symbols, no-connect marks, properties and automatic numbering
- Electrical rules check with 19 configurable rules and documented exceptions
- Update PCB from schematic, with every difference shown first; names and values can also be taken back from the PCB
- The selection carries over between schematic and PCB
- Four more footprints: two inductors, a crystal and a push button
- The example project now has a schematic
- A fitted view stays fitted when the window is resized
- Project files use format version 2. Projects from 1.0 open and are upgraded when saved; version 1.0 cannot open projects saved by 1.1

## 1.0.0

First version: a basic PCB editor.

- Projects in a versioned, readable file format, with autosave, crash recovery and backups
- Board outlines, footprint placement, nets, two-layer routing with vias
- Undo and redo for every design change
- 62 generic footprints and a routed example board
- Dark and light themes, millimetres and mils
- Reproducible Windows build
