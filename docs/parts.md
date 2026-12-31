# Finding and importing parts

## The parts collection

**Library > Find parts** (**Ctrl+Shift+P**) searches the parts that come with the program.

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

## 3D models

All models together take 3.4 GB, so they do not come with the program. Each one is fetched from KiCad's library on gitlab.com when you want it, and then stays on your computer.

- The program asks before the first one. Only the name of the model file is sent. As with every website, gitlab.com sees your network address.
- The file must have the checksum that the program knows, else it is not used.
- Without the model, the 3D view shows a box of the right size. The checks for height and collisions work with it too.
- **Get 3D models** in the 3D view fetches what the open board lacks, for example on another computer.

## Parts from websites

Makers and distributors offer parts on websites such as SnapMagic Search (SnapEDA), Ultra Librarian and Component Search Engine. Most need a free account.

1. Look for the part there and choose the format **KiCad**, version 6 or later. Take the 3D model (STEP) along if it is offered.
2. Choose **Library > Import parts** and pick the ZIP file. It need not be unpacked.
3. The symbol and the footprint are under **My parts** in the Library panel, in every project.

Single files work too: `.kicad_sym`, `.kicad_mod`, and `.cflib` from another CircuitForge. Libraries of Altium, EAGLE and OrCAD cannot be read.

The program does not fetch parts from these websites by itself. The terms of SnapMagic forbid automated access, and those of EasyEDA (LCSC) forbid copying and passing on its material (both read on 2026-12-31). Parts you download there have licences of their own.

## For developers

`packaging/make_parts.py` makes `circuitforge/resources/parts/kicad.zip` from checkouts of the KiCad libraries. For a newer version of them, change `KICAD_VERSION` in `core/part_models.py`, run it with `--measure`, and change the version in the licence file and the notices.
