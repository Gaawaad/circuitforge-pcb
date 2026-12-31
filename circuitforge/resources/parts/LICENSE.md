# The parts collection

`kicad.zip` holds symbols and footprints of the [KiCad libraries](https://www.kicad.org/libraries/license/), version 10.0.9:

- symbols: https://gitlab.com/kicad/libraries/kicad-symbols
- footprints: https://gitlab.com/kicad/libraries/kicad-footprints
- names, sizes and checksums of the 3D models: https://gitlab.com/kicad/libraries/kicad-packages3D

Copyright: the KiCad library contributors.

**Changes:** `packaging/make_parts.py` converted them to the format of CircuitForge. Several units of a symbol became one drawing. Pads with a shape that CircuitForge does not have became rectangles, and long holes became round. Supply symbols, symbols for KiCad's simulator, symbols without pins and the logic symbols in IEEE style were left out. Footprints that fit were worked out for every symbol. Search words were added to generic connectors.

**Licence:** [Creative Commons Attribution-ShareAlike 4.0 International](https://creativecommons.org/licenses/by-sa/4.0/legalcode) (CC BY-SA 4.0), with the exception of the KiCad libraries:

> To the extent that the creation of electronic designs that use 'Licensed Material' can be considered to be 'Adapted Material', then the copyright holder waives article 3 of the license with respect to these designs and any generated files which use data provided as part of the 'Licensed Material'.

So you may use the parts in your own designs, also closed and commercial ones, without naming KiCad or sharing the design. Whoever passes on the collection itself, or a changed form of it, does so under the same licence and keeps this file. The licence covers this folder, not the rest of CircuitForge.

The collection comes without any warranty. Compare every part with its datasheet before you order a board.
