# Finding and importing parts

## The parts collection

**Library > Find parts** (**Ctrl+L**) searches the parts that come with the program.

| | |
| --- | --- |
| Parts | 22,445, each with a symbol. 20,686 of them have at least one footprint that fits |
| Footprints | 15,234 |
| 3D models | 7,129, used by most of the footprints |
| Source | [KiCad libraries](https://gitlab.com/kicad/libraries) 10.0.9 |
| Licence | [CC BY-SA 4.0 with an exception for designs](../circuitforge/resources/parts/LICENSE.md). You may use the parts in any design, also a commercial one, without naming anyone |

**Searching.** Type a name, a part of it, or what the part does. Spaces and hyphens do not matter, so `lm 358` finds the LM358. When there is no such name, parts with the same number are shown: `2n2222` leads to the PN2222A. Some things are only footprints, such as battery holders; the numbers on the two tabs tell where something was found.

**Pins and pads.** A footprint is only offered when it has a pad for every pin of the symbol. The program cannot know whether the maker of a part numbers its pins as KiCad does, so compare them with the datasheet. This matters most for transistors, which come with every order of pins.

**What was changed.** Symbols with several units, such as the two amplifiers of an LM358, are one drawing here. Pads of a special shape became rectangles, and long holes became round. The window says so where it applies.

## Parts for circuits that were read

Circuits from Proteus files, pictures, documents and descriptions are made of library parts. The program takes a part only when every used pin has its place there. Otherwise the drawing stays, and **Schematic > Use library parts** recommends similar ones.

- **Choose** shows the recommendations for one part. Type another name to search the library and the collection. Below the picture, choose which pin of the new part each old pin becomes. What can be told from names and connections is filled in. Pins that you leave open lose their connections.
- **Use another library part** in the menu of a part (right-click) does this for any part of the schematic, and **Change part** in a draft.
- When nothing fits, the links below the list search websites for the part. They open your browser. Only the name of the part is in the address. Download the part for KiCad and add it with **Library > Import parts**.
- Footprints that are on the PCB stay as they are.

## 3D models

All models together take 3.4 GB, so they do not come with the program. Each one is fetched from KiCad's library on gitlab.com when you want it, and then stays on your computer.

- The program asks before the first one. Only the name of the model file is sent. As with every website, gitlab.com sees your network address.
- The file must have the checksum that the program knows, else it is not used.
- Without the model, the 3D view shows a box of the right size. The checks for height and collisions work with it too.
- **Get 3D models** in the 3D view fetches what the open board lacks, for example on another computer.

### Another shape for a package

Select a footprint in the list of the 3D view and press **Search 3D shapes**. The window starts with the name of the package. Shorten the name to find more, or empty the line to see all shapes for the same pads.

- Up to four shapes are shown beside each other on the pads of your footprint. Set another number, up to 16, below the list. Hold **Ctrl** and click in the list to choose which ones.
- Each one says how far its pads are from yours, and how large it is. The best match comes first. Pad sizes are not compared, and the program cannot know which product you will solder on, so compare the height with the datasheet where it matters.
- **Use this shape** puts it on the part that you clicked, or on all parts with this footprint when you selected the row, turned and moved to fit the pads. Correct it with the fields for moving and turning.
- With **Remember my choice for all projects**, the same package gets this shape in other projects too, when you open the 3D view there. The name and the places of the pads must be the same. A project that has a choice of its own keeps it. **Typical body** forgets the choice.
- **Change** above the buttons says which parts a change is for. **Use for all** gives the shape of one part to the others with its footprint, and **Same as the others** takes it away again. A shape that only some parts have is not remembered for other projects.
- When the shape is not in its place, **Align to pads** in the 3D view puts it there. The buttons beside it move, turn and lift it in small steps. They work for your own model files too.

The choices are in the file `chosen-shapes.json` beside the fetched models. Your own model files are copied there, up to 50 MB each. If you send a project to somebody, send such a file along.

## Parts from websites

Makers and distributors offer parts on websites such as SnapMagic Search (SnapEDA), Ultra Librarian and Component Search Engine. Most need a free account.

1. Look for the part there and choose the format **KiCad**, version 6 or later. Take the 3D model (STEP) along if it is offered.
2. Choose **Library > Import parts** and pick the ZIP file. It need not be unpacked.
3. The symbol and the footprint are under **My parts** in the Library panel, in every project.

Single files work too: `.kicad_sym`, `.kicad_mod`, and `.cflib` from another CircuitForge. Libraries of Altium, EAGLE and OrCAD cannot be read.

The program does not fetch parts from these websites by itself. The terms of SnapMagic forbid automated access, and those of EasyEDA (LCSC) forbid copying and passing on its material (both read on 2026-12-31). Parts you download there have licences of their own.

## For developers

`packaging/make_parts.py` makes `circuitforge/resources/parts/kicad.zip` from checkouts of the KiCad libraries. For a newer version of them, change `KICAD_VERSION` in `core/part_models.py`, run it with `--measure`, and change the version in the licence file and the notices.
