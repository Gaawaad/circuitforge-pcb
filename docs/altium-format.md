# The file formats of Altium Designer

What `circuitforge/core/altium.py`, `altium_board.py` and `altium_sheet.py` rely on. Altium does not publish these formats. The facts here come from public descriptions, from open programs that read the files, and from comparing files with each other. No code of other programs was copied.

Checked with 14 boards and the schematics of 7 projects, from hobby projects to an example with 21 sheets. The boards were compared with what KiCad 7 reads from the same files: positions, nets, layers and drills of the pads, vias and ends of traces agree. In the schematics, every pad that has a net on the board got the same net from the sheets. Fields without an explanation here are not understood and are skipped.

CircuitMaker and CircuitStudio use the same formats for schematics. Their boards (`.CMPcbDoc`, `.CSPcbDoc`) are recognised, and refused when they keep their data in another way. This is untested for lack of files.

## Compound files

`.PcbDoc` and `.SchDoc` are Microsoft compound files, a small file system in one file ([published by Microsoft](https://learn.microsoft.com/en-us/openspecs/windows_protocols/ms-cfb/)). `ole.py` reads them.

Both can also be saved as text. Text sheets are read. For a text board, the message says how to save it as a binary file.

## Records

Most data are records of named values: size `u32`, then `|RECORD=1|LOCATION.X=100|…` with a zero byte at the end. The top byte of the size is 0 for such a record, and something else for packed data. In `Rules6` two bytes come before each size.

- Names are compared without regard to capitals.
- Text is in Windows-1252. `%UTF8%NAME` holds the same value in UTF-8 and wins. With `UNICODE=EXISTS`, `UNICODE__NAME` lists UTF-16 numbers.
- True and false are `T` and `F`, or `TRUE` and `FALSE`.
- `R\S\T\` has a bar over it. CircuitForge writes `/RST`.

## Inner layers

`Board6` chains the layers from top to bottom: `LAYER1NEXT` holds the number of the layer below the top, and so on until 32, the bottom. The numbers alone do not tell the order. `LAYERnNAME` is the name of a layer.

Numbers 2 to 31 are drawn like the outer layers. Numbers 39 to 54 are internal planes, where it is the other way round: copper is everywhere, and what is drawn takes it away.

- `PLANEnNETNAME`, with n from 1, is the net of a plane.
- A divided plane has records in `Polygons6` with `LAYER=PLANEn` and a net for each part. The smaller part is cut out of the larger one.
- Lines along the edge of the board or of a part only separate them. CircuitForge leaves out other lines and areas on planes, and counts them in the report.
- The rules `PlaneClearance` and `PlaneConnect` say how far foreign holes stay away and how pins join the plane. Altium measures the distance from the hole. CircuitForge keeps the ring of a pad on every layer and measures from the ring.

## The project

`.PrjPcb` is a text file with sections. `[Design]` has the settings, and each `[DocumentN]` or `[DeviceSheetN]` has a `DocumentPath`. Paths on other drives or computers are never followed; the file is looked for beside the project instead.

`HierarchyMode` says how far names reach:

| Value | Meaning |
| --- | --- |
| 0 | Automatic: 2 if there are sheet entries, otherwise 1 if there are ports, otherwise 3 |
| 1 | Flat: ports with the same name are joined on all sheets |
| 2 | Hierarchical: a port is joined with the entry of its sheet symbol, supplies count everywhere |
| 3 | Net labels and ports count everywhere |
| 4 | Strict: like 2, and supplies count only on their own sheet |

A `.Annotation` file gives the names of parts on the board, where one sheet is used several times.

## Boards

Each kind of thing has a storage such as `Pads6` with a stream `Data`. Positions are `i32` in steps of 1/10000 mil, X to the right and Y up. Angles are `f64` in degrees, counter-clockwise. The origin is in `Board6` (`ORIGINX`, `ORIGINY`).

`Board6`, `Nets6`, `Classes6`, `Components6`, `Polygons6` and `Rules6` hold records. The others hold packed things: kind `u8`, then one or more pieces, each with its size `u32`.

| Stream | Kind | Pieces |
| --- | --- | --- |
| `Arcs6` | 1 | 1 |
| `Pads6` | 2 | 6: name, three that are skipped, the pad, the shapes on inner layers and the form of the hole |
| `Vias6` | 3 | 1 |
| `Tracks6` | 4 | 1 |
| `Texts6` | 5 | 2: place and font, and the text |
| `Fills6` | 6 | 1 |
| `Regions6`, `ShapeBasedRegions6` | 11 | 1; the second holds the same regions with real arcs, and is used when it is there |

They start alike (13 bytes):

| Byte | Type | Meaning |
| --- | --- | --- |
| 0 | `u8` | Layer: 1 top, 2 to 31 inner, 32 bottom, 33 and 34 silkscreen, 39 to 54 inner planes, 74 all |
| 1 | `u8` | Bit 4: belongs to a teardrop |
| 2 | `u8` | 2: keep-out |
| 3, 5, 7 | `u16` | Number of the net, the copper area and the part; 65535 is none |

After that:

| Thing | Content from byte 13 |
| --- | --- |
| Track | two points, width |
| Arc | centre, radius, first angle, last angle, width |
| Via | centre, diameter, hole, first layer `u8`, last layer `u8` |
| Pad | centre, three sizes (top, middle, bottom), hole, three shapes `u8` from byte 49, angle at 52, plated `u8` at 60, mode at 62 (0 when all layers are alike) |
| Fill | two corners, angle |
| Text | place, height, font `u16`, angle, mirrored `u8`; byte 40 marks a value, 41 a designator, 43 the kind of font, and 115 the number in `WideStrings6` |

Shapes of pads: 1 round (oval if the sides differ), 2 rectangle, 3 octagon. Rounded rectangles are in the last piece, with the share of the rounding in percent.

A part on the bottom has its angle counted after it was turned over about the other axis, so CircuitForge adds 180 degrees. Pads and drawings of a part are stored at their place on the board, not in relation to the part.

Outlines (`VX0`, `VY0`, `KIND0`, …) list corners. `KIND` 1 is an arc to the next corner with `CX`, `CY`, `R` and the angles `SA` and `EA`, which always run counter-clockwise.

## Sheets

`FileHeader` holds all records of a sheet, and `Additional` those of signal harnesses. `OWNERINDEX` is the number of the record that something belongs to, counted from the first after the header. The unit is 10 mil. `NAME_FRAC` adds 1/100000 of it.

| `RECORD` | Thing |
| --- | --- |
| 1, 2 | Part and pin |
| 5 to 14 | Curves, lines, areas, circles, arcs and boxes |
| 15, 16 | Sheet symbol and its entries |
| 17, 18 | Supply symbol and port |
| 22 | Mark for an open pin |
| 25, 26, 27, 29 | Net label, bus, wire, junction |
| 32, 33 | Name and file of a sheet symbol; `REPEAT(CH,1,8)` as a name uses the sheet eight times |
| 34, 41 | Designator and other properties |
| 45, 47 | Footprint, and how its pads belong to the pins |
| 215, 216, 218 | Harness connector, its entries, harness |

A supply symbol counts on all sheets, unless it is wired to a port. Then the port brings the net.
