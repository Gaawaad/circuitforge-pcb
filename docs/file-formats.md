# Files of other programs

**CircuitForge opens Proteus 8, KiCad and Altium projects, and shows Gerber and drill files of any program.** It recognises the files of about 40 others by their content and says which way there is to open them. It also writes KiCad projects, Gerber, Excellon, CSV and PDF files, and reads STEP and STL models.

The tables under "The full list" were supplied by the user on 2026-12-30. They are kept as given. An extension must be checked against real files before the program relies on it.

## What can be expected

"Full" means everything that CircuitForge itself supports. It never means everything that the other program can store.

| Format | Goal | Why | Version |
| --- | --- | --- | --- |
| KiCad (`.kicad_pro`, `.kicad_pcb`, `.kicad_sch`, `.kicad_sym`, `.kicad_mod`) | Import of projects, schematics and boards | **Done** for KiCad 6 to 10. Text in a [published format](https://dev-docs.kicad.org/en/file-formats/). Inner copper layers are kept since 3.1. Not taken over: keep-out areas, texts and pictures on the board. Long holes become round, and unusual pads become rectangles. Symbol and footprint libraries alone (`.kicad_sym`, `.kicad_mod`) wait for the library editors | 2.4 |
| KiCad (`.kicad_pro`, `.kicad_sch`, `.kicad_pcb`, `.kicad_sym`, `.kicad_mod`) | Export of projects | **Done.** Written in the form of KiCad 7, which 7 and newer open; checked with 7, 9 and 10. Left out: groups of equal length, accepted violations and settings of the simulation. Silkscreen texts use the lettering of KiCad | 3.11 |
| Gerber, Excellon | Full reading of layers as shapes | **Done**, with comparison against the open board. Published format. Drill files whose sizes are in a separate file show holes without their size | 2.4 |
| Altium (`.PrjPcb`, `.PcbDoc`, `.SchDoc`, libraries), also CircuitMaker, CircuitStudio and SOLIDWORKS PCB where the files are the same | Import of projects, schematics and boards | **Done** for Altium Designer. Binary and not published by the maker ([notes](altium-format.md)). Inner copper layers and planes are kept since 3.1. Not taken over: keep-out areas, cut-outs in copper areas, 3D models. Long and square holes become round. Schematics of the related programs are the same; their boards are untested. Libraries alone wait for the library editors | 2.5 |
| Proteus 8 (`.pdsprj`) | Partial import | **Done.** Closed format, worked out from files of versions 8.6 and 8.13 ([notes](proteus-format.md)). Not taken over: simulation models, pictures, dimension lines, and pads that are neither rectangles, circles nor ovals, which become rectangles. Other versions are untested | 2.1 |
| EAGLE and Fusion Electronics (`.brd`, `.sch`, `.lbr`) | Partial import | XML | 3.x |
| EasyEDA, gEDA and Lepton EDA, CADSTAR, P-CAD (text form), PADS (`.asc` export) | Partial import | Text or JSON; KiCad reads them | 3.x |
| Cadence Allegro (`.brd`) | Partial import, board only | Binary; KiCad 10 [reads versions 16 to 23](https://www.kicad.org/blog/2026/02/Three-New-Importers-in-KiCad-10-Allegro-PADS-and-gEDA/) | 3.x |
| LTspice (`.asc`) | Partial import, schematic only | Text; KiCad reads it | 3.x |
| KiCad Legacy, LibrePCB, Horizon EDA, Fritzing, pcb-rnd, Qucs, Xschem, TinyCAD, FreePCB | Not examined yet; from open projects, so import is likely to be possible | | Later |
| DipTrace, OrCAD, PADS Professional, Xpedition, CR-8000, Sprint Layout, Target 3001!, DesignSpark, Multisim, Ultiboard, Pulsonix, Autotrax DEX, ExpressPCB, ExpressSCH, PCB Artist | Recognise only, until someone finds a documented format or export | Not examined yet | Later |
| Arduino, Keil, Quartus, Vivado, MATLAB and the other tools in the second table | Recognise as related files; they hold no circuit board | **Done** | 2.4 |

The importers are written from format descriptions and test files. KiCad's own source code is under the GPL and is not copied.

## Order of detection

| Priority | Extensions | Detection confidence |
|---|---|---|
| 1 | `.kicad_pro`, `.kicad_pcb`, `.kicad_sch` | High |
| 1 | `.PrjPcb`, `.PcbDoc`, `.SchDoc` | High |
| 1 | `.pdsprj` | High |
| 1 | `.dip`, `.dch` | High with format verification |
| 1 | `.epro`, `.epro2`, `.eprj2`, `.eprj3`, `.epcb`, `.esch` | High with format verification |
| 1 | `.fzz`, `.lay6`, `.t3001`, `.hprj` | High with format verification |
| 2 | `.opj`, `.uvprojx`, `.ewp`, `.qpf`, `.xpr`, `.lvproj` | High for related engineering projects |
| 3 | `.pcb`, `.sch`, `.brd`, `.dsn`, `.pro`, `.prj`, `.lib` | Requires content verification |
| 3 | `.json`, `.xml`, `.asc`, `.db`, `.lp` | Requires project context |
| 4 | `.zip`, `.pdf`, `.csv`, `.step`, `.stp` | Supporting files only |

## The full list

### Schematic and PCB programs

| Application | Project extensions | PCB extensions | Schematic extensions | Library / other extensions |
|---|---|---|---|---|
| KiCad | `.kicad_pro` | `.kicad_pcb` | `.kicad_sch` | `.kicad_sym`, `.kicad_mod`, `.pretty` |
| KiCad Legacy | `.pro` | `.brd` | `.sch` | `.lib`, `.dcm`, `.mod` |
| Altium Designer | `.PrjPcb` | `.PcbDoc` | `.SchDoc` | `.PcbLib`, `.SchLib`, `.IntLib` |
| Proteus | `.pdsprj` | `.lyt` | `.dsn` | `.lib`, `.idx` |
| Autodesk EAGLE | — | `.brd` | `.sch` | `.lbr` |
| Fusion Electronics | Cloud / version-dependent | `.brd` | `.sch` | `.lbr` |
| EasyEDA Standard | `.json` | `.json` | `.json` | `.json` |
| EasyEDA Pro | `.epro`, `.epro2`, `.eprj2`, `.eprj3` | `.epcb` | `.esch` | `.esym`, `.efoo` |
| DipTrace | `.dch`, `.dip` | `.dip` | `.dch` | `.eli`, `.lib` |
| OrCAD Capture | `.opj` | — | `.dsn` | `.olb` |
| Cadence Allegro | Version-dependent | `.brd` | — | `.dra`, `.psm` |
| PADS | Version-dependent | `.pcb` | `.sch` | `.asc` |
| PADS Professional | Version-dependent | `.pcb` | Version-dependent | — |
| Siemens Xpedition | `.prj` | `.pcb` | Version-dependent | — |
| P-CAD | Version-dependent | `.pcb` | `.sch` | `.lib` |
| Zuken CADSTAR | `.cpa` | `.cpa` | `.csa` | Version-dependent |
| Zuken CR-8000 | Version-dependent | `.pcb` | `.cir` | Version-dependent |
| SOLIDWORKS PCB | `.PrjPcb` | `.PcbDoc` | `.SchDoc` | `.PcbLib`, `.SchLib` |
| Fritzing | `.fzz` | `.fz` | `.fz` | `.fzp`, `.fzb` |
| Sprint Layout | `.lay`, `.lay6` | `.lay`, `.lay6` | — | — |
| Target 3001! | `.t3001` | `.t3001` | `.t3001` | Version-dependent |
| DesignSpark PCB | `.prj` | `.pcb` | `.sch` | `.psl`, `.cml` |
| LibrePCB | `.lpp`, `.lpz` | `.lp` | `.lp` | `.lp`, `.lpz` |
| gEDA PCB | `.prj` | `.pcb` | `.sch` | `.sym` |
| Lepton EDA | `.prj` | `.pcb` | `.sch` | `.sym` |
| pcb-rnd | Version-dependent | `.lht`, `.pcb` | — | Version-dependent |
| Horizon EDA | `.hprj` | `.json` | `.json` | `.json` |
| FreePCB | `.fpc` | `.fpc` | — | `.fpl` |
| LTspice | — | — | `.asc` | `.asy`, `.cir`, `.lib` |
| NI Multisim | `.ms14`, `.ms13`, `.ms11` | — | `.ms14`, `.ms13`, `.ms11` | `.msm` |
| NI Ultiboard | `.ewprj`, `.ewprjz` | `.ewb`* | — | Version-dependent |
| CircuitMaker | `.PrjPcb` | `.PcbDoc` | `.SchDoc` | `.PcbLib`, `.SchLib` |
| CircuitStudio | `.PrjPcb` | `.PcbDoc` | `.SchDoc` | `.PcbLib`, `.SchLib` |
| TinyCAD | Version-dependent | — | `.dsn` | `.db` |
| Qucs / Qucs-S | `.prj` / project directories | — | `.sch` | Version-dependent |
| Xschem | — | — | `.sch` | `.sym` |
| Pulsonix | `.ppr` | `.pcb` | `.sch` | Version-dependent |
| Autotrax DEX | `.pcb` | `.pcb` | Version-dependent | — |
| ExpressPCB | `.pcb` | `.pcb` | — | — |
| ExpressSCH | `.sch` | — | `.sch` | — |
| PCB Artist | Version-dependent | `.pcb` | Version-dependent | Version-dependent |

### Firmware, FPGA and calculation programs

| Application | Main extensions / filenames | Purpose |
|---|---|---|
| Arduino IDE | `.ino`, `.pde` | Microcontroller programming |
| PlatformIO | `platformio.ini`, `.cpp`, `.h` | Embedded development |
| STM32CubeIDE | `.ioc`, `.project`, `.cproject` | STM32 development |
| Keil µVision | `.uvproj`, `.uvprojx`, `.uvoptx` | Embedded development |
| IAR Embedded Workbench | `.ewp`, `.eww` | Embedded development |
| MPLAB X | `.X` directory, `.mc3` | Microchip development |
| ESP-IDF | `CMakeLists.txt`, `sdkconfig` | ESP32 development |
| Quartus Prime | `.qpf`, `.qsf`, `.v`, `.vhd` | FPGA development |
| AMD Xilinx Vivado | `.xpr`, `.v`, `.sv`, `.vhd` | FPGA development |
| Lattice Diamond | `.ldf`, `.lpf` | FPGA development |
| ModelSim | `.mpf`, `.mti` | HDL simulation |
| MATLAB | `.m`, `.mlx`, `.prj` | Engineering calculations |
| Simulink | `.slx`, `.mdl` | System simulation |
| LabVIEW | `.lvproj`, `.vi` | Instrumentation |
| Tinkercad Circuits | Cloud-based | Electronics simulation |

### Manufacturing and exchange files

| Extension | File type | Purpose |
|---|---|---|
| `.gbr` | Gerber | Manufacturing layers |
| `.ger` | Gerber | Manufacturing layers |
| `.gerber` | Gerber | Manufacturing layers |
| `.gbrjob` | Gerber Job | Manufacturing metadata |
| `.gtl` | Top copper | Copper layer |
| `.gbl` | Bottom copper | Copper layer |
| `.gts` | Top solder mask | Solder mask |
| `.gbs` | Bottom solder mask | Solder mask |
| `.gto` | Top silkscreen | Component markings |
| `.gbo` | Bottom silkscreen | Component markings |
| `.gtp` | Top paste | Solder paste stencil |
| `.gbp` | Bottom paste | Solder paste stencil |
| `.gko` | Board outline | Board cutting boundary |
| `.gml` | Mechanical layer | Mechanical drawing |
| `.g1`, `.g2`, `.g3` | Inner copper | Multilayer PCB |
| `.drl` | Drill file | Drilling information |
| `.xln` | Drill file | Drilling information |
| `.exc` | Excellon | Drilling information |
| `.d356` | IPC-D-356 | Electrical testing |
| `.xml` | IPC-2581 when identified | Manufacturing exchange |
| `.pos` | Placement file | Component positions |
| `.pnp` | Pick-and-place | Assembly |
| `.csv` | BOM / placement | Component data |
| `.xlsx` | BOM | Component spreadsheet |
| `.bom` | Bill of materials | Component list |
| `.step` | STEP | 3D mechanical model |
| `.stp` | STEP | 3D mechanical model |
| `.wrl` | VRML | 3D model |
| `.iges` | IGES | Mechanical model |
| `.igs` | IGES | Mechanical model |
| `.dxf` | DXF | Mechanical drawing |
| `.svg` | SVG | Vector drawing |
| `.pdf` | PDF | Documentation |
| `.zip` | Archive | Manufacturing package |
| `.tgz` | Archive | Compressed package |
| `.tar.gz` | Archive | Compressed package |
