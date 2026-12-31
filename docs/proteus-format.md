# The Proteus 8 project format

What `circuitforge/core/proteus.py` relies on. Labcenter does not publish the format. This was worked out by comparing files with what Proteus shows and with Gerber files it exported. No code or documents of other programs were used.

Checked with 79 projects saved by Proteus **8.6** and **8.13**, which hold 78 schematics and 64 boards. Other versions are untested. Fields without an explanation here are not understood and are skipped.

All numbers are little-endian. Coordinates are signed 32-bit integers in steps of 10 nm, X to the right and Y up. Angles are signed 16-bit integers in tenths of a degree, counter-clockwise.

| Short name | Meaning |
| --- | --- |
| `u8`, `u16`, `u32`, `i16`, `i32` | integers |
| `pstr` | length as `u8`, then the text in Latin-1 |
| `cstr` | text that ends with a zero byte |
| `place` | x `i32`, y `i32`, angle `i16`, mirror `i16` |

**Mirror**: bit 0 swaps left and right, bit 1 swaps up and down. A thing is mirrored first, then turned, then moved.

## The file

A `.pdsprj` file is a ZIP archive.

| Member | Content |
| --- | --- |
| `PROJECT.XML` | `RELEASE="813"` is version 8.13 |
| `ROOT.DSN` | Schematic |
| `ROOT.CDB` | Parts list; links the schematic and the PCB |
| `ROOT.LYT` | PCB, absent if there is none |

## Drawings

Both editors store drawings as the same records: size `u32` (includes itself), `u32`, kind `u8`, `u8`, then a style, then the geometry. The style starts with its own size `u32` (includes itself), line style `u8`, width `u32`, colour (4 bytes), a byte that is 0 for filled, and the fill colour (4 bytes).

| Kind | Geometry |
| --- | --- |
| 0 | Line: two points |
| 1 | Box: `place`, width, height |
| 2 | Circle: centre, radius |
| 3 | Curve: four Bézier points |
| 4 | Text: `place`, alignment `u16`, `u16`, width, height, font; the text is a `cstr` 60 bytes after the start |
| 6, 8 | Marker: a point at byte 16 of the record, its name at byte 28. `$MKRNODE` is where a pin or terminal connects |
| 7 | Path: number of points `u32`, 18 bytes, the points, then two bytes for each point: 0 move, 1 line, 2 one of three Bézier points |

A *group* is a size `u32` (includes itself), the number of records `u32`, `u32` 1, and the records. A size of 4 means an empty group.

## Libraries

A library is a list of sections. Each starts with `FE FF`, holds entries, and ends with a zero byte. An entry is: name `pstr`, time `u32`, size `u32` (includes itself), body.

## ROOT.DSN

The library follows the text `ACTIVE REGION`. Its first section holds symbols (record count `u32`, `u32` 1, records), including those of pins and terminals. The second holds devices: `u32`, number of pins `u16`, number of extra drawings `u16`, `u16`, `u16`, a group with the drawing, the pins, the extra drawings (`cstr` and group), and a text with lines such as `{PREFIX=R}`.

A pin is: type `u8` (1 input, 2 output, 3 both, 7 supply, others passive), flags `u8` (2 visible, 4 shows its name, 8 shows its number), `u16`, `place`, pin symbol `cstr`, name `cstr`, number `cstr`. The place is where the pin meets the body. It connects at the `$MKRNODE` of its pin symbol.

Each sheet starts with `ISIS CIRCUIT FILE`, `1A`, 17 bytes, `OBJECT DATA`, `00`. Objects follow until a byte `FF`.

| First byte | Object |
| --- | --- |
| `00`, `08` and then `FF` | Part: four labels (reference, value, two more), text with its length `u32`, number of pins `u16`, device `pstr`, `place`, element id `u32`, 9 bytes, and for each pin the file position of its wire `u32` (0: open) |
| `00` | Wire: style, `u16`, number of points `u16`, points |
| `01` | Dot where wires meet, 25 bytes |
| `1x` | Terminal: `place`, symbol `pstr`, `u16`, text with its length, label, position of its wire |
| `2x` | Drawing: `place`, record |
| `3x` | Signal generator or probe |

A *label* is `FF`, text `pstr`, point, three `u16`, and a style whose size `u32` includes itself.

**Connections.** Wires join where their ends meet, never where an end only touches the middle of another wire. Terminals with the same label join, whatever its case. A ground terminal without a label is `GND`, a power terminal without one is `VCC`. Hidden supply pins belong to the net of their name; `VDD` counts as `VCC` and `VSS` as `GND`. Pins called `NAME{00}`, `NAME{01}` are several pins with one name.

## ROOT.CDB

After a table of sheets comes the number of elements `u32`, then each element: id `u32`, sheet `u32`, `u32` 0, id again, reference `pstr`, number of pins `u32`, for each pin its name and pad as `pstr`, a block with its length `u32`, part id `u32`, `u32`. An empty pad means the pad with the name of the pin. `4,5` or `11/31` means several pads.

12 bytes (8.6) or 14 bytes (8.13) later comes the number of parts `u32`, then each part: id `u32`, four `u32`, then reference, value, device and package as `pstr`, and a text whose size `u32` includes itself. Units of one part (`U1:A`, `U1:B`) are elements with the same part id.

## ROOT.LYT

Byte `11` (hexadecimal) is `26` for 8.6 and `2D` for 8.13.

Pad styles are lines of text, `name,kind,width,height,drill,…`, until a line with `*`. Track styles follow in the same way. Records refer to both by their position in the list. Kinds: `CPAD` round, `SPAD` square, `DPAD` with round corners, `RSMPAD`, `CSMPAD`, `ECPAD` surface mount, `CVIA` via, `PSMPAD` a polygon and `STACK` a hole or slot with a style for each layer; both continue on lines with `+`. Sizes have the units `th`, `in`, `mm`, `um` or `nm`.

A library with packages and one with markers follow. A package is: `u32`, 4 bytes, number of pads `u16`, 14 bytes, 12 groups (the first is the top silkscreen), and the pads: layers `u32`, point, angle, 14 bytes, number (8 bytes), style `cstr`.

8 bytes later the objects start. They end with `FF`.

| First byte | Object |
| --- | --- |
| `00` | Part: `place`, part id `u32`, package `pstr`, label with the reference, label with the value, number of pads `u32`, pads, `cstr` |
| `01` | Copper area: layer `u8`, size `u32`, a path without its style, then net, style and relief as `pstr`, clearance `u32`. After `43 00 01 00` or `43 00 00 00 01 00` comes the copper that Proteus worked out: areas, each with its holes; one `u32` for each area; the reliefs; and a list of 16-byte entries |
| `02` | Pad that belongs to no part, then 3 bytes |
| `03` | Drawing: layer `u32`, `place`, record, `cstr` |
| `05` | Picture |
| `06` | Dimension line |

A pad is: layers `u32`, style `u16`, `u8`, point, angle, mirror `u16`, 5 bytes, `u32`, number of nets `u32`, net `pstr`. Positions are those on the board.

Tracks follow without a table of contents, so they are found by the form of their header. Vias are written like pads.

Layers: 0 top copper, 15 bottom copper, 1 to 14 inner copper (only those that are used can be told, so CircuitForge adds an empty one where the number would be odd), 16 top silkscreen, 28 board edge.

Nets: `=POWER` after a name is not part of it. `#00011` is a net without a name. `{NC}` and `{VOID}` mean no net.
