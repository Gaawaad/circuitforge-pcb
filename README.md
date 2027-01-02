# CircuitForge

A schematic and PCB editor that runs on your own computer and stores its projects as plain files. It works without an account or an internet connection; only 3D models of library parts are fetched when you want them. An optional AI assistant can use a service of your choice.

Version 3.20 covers the path from a circuit to manufacturing files: find the parts, draw the schematic, check it, simulate it with ngspice, place and route the board, differential pairs included, fill ground zones, write on the silkscreen, check it against design rules, look at it in 3D, and export what a board maker needs. The PCB editor also works on its own, without a schematic. Proteus 8, KiCad and Altium projects can be opened, projects can be exported to KiCad, and Gerber and drill files of any program can be viewed.

> **No board has been made from these files yet.** Two independent programs read the exported files and agree with the design, but look at your board maker's preview before you order.

## What it looks like

The pictures show the example that comes with the program, sample files made for this page, and one large board from KiCad's demo projects.

![The PCB editor with the example board](docs/screenshot.png)

*The PCB editor. The bar below the board sets what can be selected.*

![A recommended long board for a microcontroller, compared with the present one](docs/screenshot-placements.png)

*Recommended placement, size, shape and layers. The program works them out in the background and keeps the results.*

![Small parts on the bottom of a level shifter make its board smaller](docs/screenshot-sides.png)

*Parts on both sides, tried by the program and compared with the best board that has them on one.*

![Two differential pairs on a 4-layer board](docs/screenshot-pairs.png)

*Differential pairs over a ground plane. The panel shows their lengths and the impedance that they reach.*

![A board with rounded corners, a slot, a round and a rectangular cut-out](docs/screenshot-edge.png)

*Rounded corners and cut-outs. The handles change size and radius.*

![The board before and after empty areas were cut away](docs/screenshot-fit.png)

*The board edge fitted to the parts, before anything changes.*

![The schematic of the example](docs/screenshot-schematic.png)

*The schematic, with the pins of the selected part and the nets they belong to.*

![The Ethernet part of a schematic with four sheets](docs/screenshot-sheets.png)

*A schematic with four sheets. The arrows beside the labels show on which sheets a net goes on.*

![The bottom layer of a 4-layer board, with the other layers faint behind it](docs/screenshot-dimmed.png)

*One layer in focus. The others are faint behind it.*

![Finding a part](docs/screenshot-parts.png)

*Find parts: the symbol, the footprint and the 3D model of a part before you place it. The parts and the model in this picture are from the [KiCad libraries](https://www.kicad.org/libraries/license/), [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/).*

![The footprint editor](docs/screenshot-footprint.png)

*The footprint editor, with a package made from its dimensions.*

![The symbol editor](docs/screenshot-symbol.png)

*The symbol editor. This symbol was drawn from a list of pins.*

![The example board in 3D](docs/screenshot-3d.png)

*The finished board in 3D.*

![The window with the examples](docs/screenshot-examples.png)

*Sixteen example circuits, each with schematic and board, to open and change.*

![A board with an STM32 and Ethernet on 6 layers](docs/screenshot-ethernet.png)

*The largest example: an STM32 with Ethernet, microSD and USB-C on 6 copper layers.*

![The six copper layers of this board side by side](docs/screenshot-layers.png)

*Its copper layers one by one. Most signals run on the top and on one inner layer. The others are planes for ground and 3.3 V.*

![Three boards with 4 layers](docs/screenshot-multilayer.png)

*Three of the examples with 4 layers: a stepper motor driver, an RP2040 board and an ESP32 board.*

![A draft from a PDF beside the page that it came from](docs/screenshot-draft.png)

*A circuit from a document, checked beside its source before it is added. This draft is a made-up sample, not the output of a real model.*

![Choosing the page of a PDF and the part of it to send](docs/screenshot-pick.png)

*Only the ticked pages are read, or the part of a page that you mark.*

![Problems being repaired while the window stays usable](docs/screenshot-checks.png)

*Fix all shows for every problem whether it is waiting, being worked on or solved.*

![Fix all at work on a large board, with a progress bar above the list of problems](docs/screenshot-fixing.png)

*Fix all on a large board, one of KiCad's demo projects. The bar shows what is being worked on, and how many repairs are found and still to go.*

*The board in this picture is the "video" demo by the [KiCad project](https://gitlab.com/kicad/code/kicad/-/tree/master/demos), licensed under [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) and shown here after its import into CircuitForge. This picture is under the same licence.*

![The simulation of the example](docs/screenshot-simulation.png)

*The simulation with ngspice.*

![A data bus whose shorter traces have waves](docs/screenshot-lengths.png)

*Traces of a data bus, made equally long with waves.*

![Text on the silkscreen in several fonts](docs/screenshot-text.png)

*Text on the silkscreen, on the top and mirrored on the bottom.*

![Gerber and drill files in their own tab](docs/screenshot-gerber.png)

*Gerber and drill files of any program, layer by layer.*

![The calculators](docs/screenshot-calculators.png)

*The calculators, with their formulas and limits.*

![The assistant works on a task in steps](docs/screenshot-task.png)

*A task in steps: a plan, a simulation, a change on a copy, and the same simulation again. The numbers come from ngspice. The words are a made-up sample, not the output of a real model.*

<img src="docs/screenshot-learned.png" alt="What the assistant remembers and learned" width="480">

*What the assistant learned from corrections, beside the user's own rules. Every entry can be switched off or deleted.*

![The assistant beside the board](docs/screenshot-assistant.png)

*The assistant in its window above the design. The words are a made-up sample, not the output of a real model.*

## Run it

**Windows, without installing anything:** start `CircuitForge-3.8.0.exe`. The same program is also available as `CircuitForge-3.8.0-windows-x64.zip`, a folder that opens faster. The program is not code-signed, so Windows may show a SmartScreen warning the first time.

**From source (Windows, Linux, macOS), with Python 3.11 or newer:**

```
python -m venv .venv
.venv\Scripts\activate          (Linux and macOS: source .venv/bin/activate)
pip install -e .
python -m circuitforge
```

The Windows program brings ngspice along. From source, install it for the simulation: `apt install ngspice`, `brew install ngspice`, or on Windows `python packaging\get_ngspice.py`. Everything else works without it.

![Messages divided by priority, with Force repair for what is left](docs/screenshot-priorities.png)

*Problems are sorted by priority. Force repair moves other parts and traces to solve what Fix all leaves.*

On first start, choose **Open an example**, or press **F1** for the [getting-started guide](circuitforge/resources/getting-started.md).

## What works in 3.20

| Area | Features |
| --- | --- |
| Projects | New, open, save, Save As, recent files, autosave, crash recovery, a backup of the previous save |
| Examples | Sixteen circuits with schematic and routed board, eleven of them with a simulation: 555 blinker, two-LED flasher, power supply, night light, motor speed control, LED chaser, microphone preamplifier, LM386 amplifier, low-pass filter, level shifter, Arduino-compatible board. Five have inner copper layers: step-down converter, stepper motor driver, RP2040 board and ESP32 board with 4 layers, and an STM32 board with Ethernet with 6 |
| Proteus projects | Import of Proteus 8 files (`.pdsprj`, tested with 8.6 and 8.13) as a new project whose schematic is made of library parts, with a report of what was changed or left out; the original is never written to |
| KiCad projects | Import of KiCad 6 to 10 projects (`.kicad_pro`, `.kicad_sch`, `.kicad_pcb`) with all their sheets, inner copper layers, net classes and limits, and a report of what was changed or left out; the originals are never written to |
| Export to KiCad | Schematic and PCB as a project for KiCad 7 and newer, in a new folder, with its own libraries and a report of what differs |
| Altium projects | Import of Altium Designer projects (`.PrjPcb`, `.SchDoc`, `.PcbDoc`) with all their sheets, inner copper layers and planes, copper areas, net classes and limits, and a report of what was changed or left out; the originals are never written to |
| Gerber and drill files | Files of any program, also in ZIP and TAR archives: each layer recognised, shown and explained by a click, and compared with the open board ([more](docs/file-formats.md)) |
| Other files | About 40 programs are recognised by the content of a file, with a hint how to get its design into CircuitForge |
| Library parts for circuits that were read | Parts of Proteus files, pictures, documents and descriptions become parts of the library with the same connections; similar parts are recommended for missing ones, with links to websites that have them; also for an open circuit, with a list of all exchanges before they are made |
| Schematic | 62 symbols with search and preview, several sheets that names join, a PDF of all sheets, wires, junctions, net labels, ground and power symbols, references, values, free properties, automatic numbering; wires follow moved parts |
| Parts collection | 22,445 parts and 15,234 footprints of the KiCad libraries, searched by name or purpose without an internet connection; symbol, footprint and 3D model in one window; footprints with a pad for every pin; 3D models fetched when they are needed; import of parts for KiCad from websites ([more](docs/parts.md)) |
| Own parts | Editors for symbols and footprints, common packages from their dimensions, symbols from a list of pins, a list of problems while you draw, a library for all projects, import and export |
| Electrical rules | 19 rules, checked while you draw. Each can be an error, a warning, information or off. Single violations can be accepted with a written reason |
| Schematic to PCB | Parts and connections appear on the PCB when its tab opens. Footprint and pin-to-pad assignment per part, a list of every difference before anything changes, renamed nets keep their traces, one undo step |
| PCB to schematic | References and values changed on the board can be taken back |
| Finding parts | **Show in schematic** and **Show in PCB** go from the selected parts to the same parts on the other side and highlight them |
| Board | 2 to 32 copper layers with names, distances and dielectric constants of your own; rectangular, round and free outlines with rounded corners; cut-outs as rectangles, circles, slots or any shape; sides, corners and radii that can be dragged or typed; an edge that follows the parts and leaves out empty areas |
| Parts | 71 footprints, search and preview, rotation, both board sides, references and values |
| Nets | Connect pad to pad, assign by pad, rename, delete, merge, highlight |
| Routing | Traces drawn by hand go around pads, traces, vias, holes and cut-outs at the distance of the rules; 45°, 90° and free corners, on every copper layer, vias while routing, width selection, prevention of short circuits, automatic routes with 45° corners and a width that suits the net, a warning where a trace comes too close |
| Equal lengths | Groups of nets, such as a data bus, whose traces get the same length: the length of every net in view, waves with 45° corners for the shorter ones, a tolerance or a fixed length for each group |
| Differential pairs | Pairs found by the names of their nets, a trace width worked out for an impedance from the layers of the board, both traces routed together around corners and through vias, equal lengths, and rules for length, distance and impedance |
| Silkscreen text | Free text on the top and the bottom in six fonts, with any height, line width and rotation, one or more lines; edited on the board, in the panel or several at once; included in production files, 3D view and rule checks |
| Copper zones | Zones of any shape or over the whole board, own clearance, thermal spokes or solid joints, priorities, islands removed or kept; filled again after every edit |
| Design rules | 35 rules, checked while you edit or on request (F7): clearances, short circuits, open connections, trace widths, vias, drills, annular rings, hole spacing, board edge, cut-outs, overlapping parts, silkscreen, zones, colliding bodies, parts past the edge or too tall. Markers on the board, measured and required values, an explanation for each, sorted by priority from critical to low |
| Repairs | **Fix** and **Fix all** for reported problems: routing of missing connections on all layers, with vias to inner planes, moving parts that overlap, sizes of traces and vias, short circuits, silkscreen, open supply pins, numbering, footprints and more. Every repair is tried on a copy and checked first, and shown before it is made. **Force fix** may also move other parts, draw their traces again and make the board larger. The search runs beside your work, with live progress for every problem |
| Simulation | Operating point, DC sweep, AC response and behaviour over time with ngspice; probes in the schematic, plots with markers, tables of voltages, currents and power; generic models for common parts or SPICE models of your own; explanations when a circuit cannot be calculated ([more](docs/simulation.md)) |
| Calculators | Trace width, voltage drop, vias, heat, voltage divider, LED resistor, RC filter, decoupling and impedance, each with its formula, assumptions and limits; a look at the capacitors of every supply pin ([more](docs/calculators.md)) |
| Placement and tidying | Placements, board sizes and shapes side by side, with a recommendation and its reasons: connectors go to the edges where inputs, outputs and the supply belong; the number of copper layers and the nets for each; your goal, heat, strong currents, noise, fast signals and locked parts count; whether parts on both sides are worth it; worked out in the background and kept; suggested places for selected parts; and shorter ways with clean 45° corners for existing traces; shown with their effect on the rule checks before anything changes |
| Rule settings | Board limits, net classes, limits for single nets, severity per rule, presets for JLCPCB, OSH Park and AISLER with their sources, accepted violations with a reason |
| Manufacturing | Gerber X2 and Excellon files, parts list, placement file, fabrication and assembly drawings as PDF, as one package; choice of units, origin, file names and angle conventions; a review of what is unfinished |
| 3D view | In its own tab: mask, copper, silkscreen, holes and board thickness; typical bodies for every package, or STEP and STL models; search and comparison of shapes for a package, which are remembered for other projects; a shape of its own for a single part; a realistic look with materials, soft shadows, reflections and detailed models, each with a switch, or a fast one; smooth turning and axes; buttons that align a model with its pads; a selection that is shared with the PCB and the schematic; a warning when parts touch or are too tall; parts with a missing model are marked; pictures can be saved |
| Circuits from documents (optional, with an AI service) | A draft of the schematic from a PDF, a picture, a Word file or notes, checked by you beside its source before it is added |
| AI assistant (optional) | Questions, explanations and reviews with one or several of Groq, Google Gemini, Z.ai, Cloudflare Workers AI, Mistral, NVIDIA, OpenRouter and a local Ollama model; automatic change to the next service when one is at its limit, with the limits in view; a view of exactly what is sent; a local-only setting; proposals for nearly every edit, such as routing, wiring, parts, copper zones, traces, outline and rules, with a before and after picture and their effect on the rule checks, made only when you approve; work in several steps with the calculators, the simulation and the rule checks; a list of your preferences and corrections that it keeps to; rules that it learns from the proposals you keep, change, undo or leave out; a chat window above the design or at the side, with voice input and answers read aloud |
| Reports | The check results as a web page or a CSV table |
| Editing | Undo and redo, multi-selection, a selection filter by kind of object and board side, move, rotate, flip, duplicate, delete, nudge; attached traces follow parts |
| View | Zoom, pan, fit, grid and snapping, mm and mil, measuring, layer visibility and colours, dark and light themes |

Press **F2** in the application for all shortcuts.

## The AI assistant and your data

<img src="docs/screenshot-ai-limits.png" alt="The limits of three services while the assistant works, with made-up numbers" width="380">

- Nothing is sent until you switch on a service in **Assistant > AI settings** and ask something. Before design data goes to another computer, a window shows all of it.
- With several services, that window lists all that may get the data, and you tick the ones you allow. A service that you do not tick gets nothing, also when the others cannot answer. If several of them fail in turn, each one that was asked has received the data.
- Documents and pictures are asked about separately. The window shows the pages, or the parts of them that you marked, as they are sent, with the names of the files. Nothing of your design goes along.
- The data holds parts, connections, positions, rules and reported problems. It never holds file names, the title or the author. Values, net names and properties that you wrote are part of it.
- When a proposed change does not work, the result of trying it is sent back once so that the model can correct itself. A request that is too large is sent again with less data.
- When the assistant works in steps, every step sends the design with the changes tried so far, and the results of checks, calculations and simulations. The window at the start says so, and the same services get it.
- Voice input sends your recording, and nothing of your design, to Groq, Mistral or Google Gemini, whichever you have switched on. You are asked before the first one. The recording is deleted from your computer right after it was read. Reading aloud uses a voice of your computer and sends nothing.
- Your chats are stored on your computer, apart from the project, until you delete them under **Assistant > Earlier chats** or switch that off there. The last 100 are kept. Going on with one sends its last questions and answers along with the next question, and you see that first.
- What the assistant remembers is stored in the settings of the program, not in the project, and goes along with every question.
- What it learns from your decisions is kept in the same place, on your computer. It consists of fixed sentences of the program, such as "For the symbol Resistor, use the footprint R_0805". They name no part, net or project. You can read, switch off and delete each one, or switch learning off.
- With Ollama on your own computer, nothing leaves it. **Never send design data to other computers** makes sure of that.
- Services have their own terms, limits and prices. On Google Gemini's unpaid tier, Google may use what you send to improve its products and people may read it (terms read on 2026-12-30). The settings say for each service whether its terms allow training with your data, as read on 2026-12-31. Check them yourself before you send something confidential.
- Limits come from the services where they report them (Groq, Mistral, OpenRouter, and Google once a limit is reached). For Cloudflare and for limits you enter yourself, the program counts, so use elsewhere is not included. Z.ai and NVIDIA do not publish theirs.
- Keys are stored in the Windows Credential Manager, the macOS Keychain or the Linux Secret Service. Without one of these, a key is forgotten when you close the application.

## Known limitations

- **The assistant can be wrong**, also when it sounds certain. It sees an extract of the design as text. Treat its answers as hints for an engineer.
- **A draft from a document needs checking.** Models misread small print and crossing lines, and small models on your own computer do so more often. The checks find open pins and names that do not fit, but not a wrong value or a wrong connection that looks right. This was tested with simulated answers, not with real models.
- **Work in steps** was tested with simulated answers and the real simulator, not with real models. Small models may plan badly or give up early. A task ends after 15 steps and can then be continued.
- **Voice input and reading aloud** were tested with simulated services and a simulated microphone. They use the recorder and the voices of Windows. On Linux they need `arecord` and `espeak-ng`, and on macOS there is no voice input.
- A draft holds 150 parts at most, and takes one circuit at a time. Old Word files (`.doc`) have to be saved as `.docx` or PDF first.
- The connections to the AI services were tested with simulated servers built from their documentation, not with real accounts. If a service answers differently, the error message says so.
- Repairs handle what has a clear answer. Whether an open input belongs to one net or another, or how two outputs that work against each other should be separated, stays your decision.
- Automatic routing connects what is missing within the design rules. Unlike **Tidy traces**, it does not move existing traces or parts to make room, and it does not know about current, noise or fast signals: it makes supplies and ground 0.5 mm wide, going by their names, unless the design rules say otherwise. One run stops after 45 seconds; run it again for the rest.
- **Match lengths** makes traces equally long, which is not always equally fast: signals travel at a slightly different speed on outer and inner layers. It adds waves but does not move other copper to make room for them.
- **Differential pairs** are routed by hand, both traces together; automatic routing draws them as two separate traces. Pairs and layer distances of KiCad and Altium projects are not taken over when they are imported.
- **Impedance** is worked out for even traces over a plane without gaps. Solder mask, which lowers it by a few per cent, and other copper beside the traces are left out. The distances between layers start at usual values, so enter those of your board maker, and have the maker confirm the width when it matters.
- The assistant can only add parts from the library, your own parts included. It cannot change how serious a rule is, which pad a pin belongs to, or the simulation settings of the project; in a task it simulates with settings of its own.
- Large designs are shortened to fit the service's limits. The assistant panel says what was left out.

- **Vias go through the whole board.** Blind and buried vias, which end inside it, become normal vias when a board is imported, and the report counts them. Check such a board with the design rules.
- The 3D view shows only the outside of a board with inner layers.
- KiCad export: KiCad has its own lettering, so silkscreen texts look a little different. It fills copper areas anew when you press B, with small differences. Groups of equal length, accepted violations and settings of the simulation are left out. It was tested with the command line of KiCad 7, 9 and 10, not by hand in its windows.
- KiCad import: long holes become round, and unusual pad shapes become rectangles. Keep-out areas, texts and pictures on the board are left out. The report names every part concerned. It was tested with sample projects that come with KiCad 6 to 10, compared with KiCad's own netlists and Gerber files.
- Altium import: the same limits as for KiCad apply to long holes and keep-out areas. Lines that cut copper out of an internal plane are left out, so CircuitForge fills copper there; the report counts them. Cut-outs in copper areas, 3D models and rules for special cases are left out too. Square holes become round. The report names what is concerned. It was tested with 14 boards and 7 schematics ([more](docs/altium-format.md)). Boards saved by CircuitMaker or CircuitStudio are untested.
- Gerber and drill files are shown and compared, not turned into a board that can be edited. They hold shapes, not parts. Drill files that do not state their number format are read in the way that fits the board.
- The simulation uses generic, simplified models unless you add a manufacturer's model. Results show how a circuit works in principle, not its exact limits. Traces, tolerances and noise are not part of it.
- The calculators are first estimates with simple formulas. The trace width formula is IPC-2221, not the newer IPC-2152.
- **Recommend placements** and **Arrange parts** make connections short and keep the rules. Heat is an estimate from simple rules, not a simulation, and only **Recommend placements** looks at it. The same is true for noise and fast signals, where distances and lengths are rules of thumb. Neither knows the housing. What a connector is for, and which parts get hot, make noise or are sensitive, are guesses, so check the lists on the left of the window. Finished boards that are too dense for the router get placements without traces. Connectors turn in steps of 90°, also on round boards, and parts stay on their side of the board, except in the suggestion **Parts on both sides**.
- The design rules check covers geometry only. Apart from the impedance of differential pairs, it knows nothing about signals: not how much current a trace carries, how hot it gets, or whether a signal arrives cleanly.
- The checks do not cover the width of slots, solder mask openings or castellated edges.
- Presets repeat figures that were read from the manufacturers' pages on 2026-12-29. They are the least a process accepts and can change, so check the page before ordering.
- Traces that you draw go around other copper but do not push it aside. Where a full board has no short way, the search can take up to two seconds, and a very winding way may not be found; click a corner on the way then. With **Traces go around obstacles** turned off, routing refuses traces and vias that would touch another net and only warns about ones that come too close.
- The sheets of a schematic lie side by side. There are no sheets inside other sheets, no sheets that are used several times, no buses, and no parts split into several symbols (an LM358 is one symbol with both amplifiers).
- The electrical rules look at pin types and drawing mistakes. They cannot tell whether a circuit works or whether ratings are sufficient.
- The names of your own parts go to the assistant along with those of the built-in ones, so that it can use them.
- The parts collection is a conversion of KiCad's libraries, which volunteers make. The program checks that every pin has a pad, not that the maker of the part numbers its pins that way, so compare a part with its datasheet. 1,759 parts have no footprint that is suggested, and some footprints have no 3D model. Long holes, as many USB sockets have, became round; the window warns about them.
- Prices, stock and order numbers of parts are not shown.
- The import of downloaded parts was tested with made-up files, not with real downloads of every website. Altium, EAGLE and OrCAD libraries cannot be imported; choose the format of KiCad there. A symbol has one drawing; parts split into several symbols are not possible. Generic symbols carry no ratings.
- Connections are only changed in the schematic. Nets edited on the board for parts that have a symbol are replaced at the next update.
- The schematic cannot be printed or exported as PDF yet.
- Text on the silkscreen has letters of the Latin alphabet without accents, digits and common signs. Other scripts, such as Arabic, and letters such as é are printed as boxes; the program says so before you order. Texts of imported boards stay drawings, which cannot be edited as text.
- Holes of pads are round. Slots are cut-outs without copper on their wall; there are no plated slots, and no blind or buried vias.
- Sharp inner corners of a cut-out come out a little round, because they are milled. Ask your board maker for the smallest slot.
- Zones are filled whole; there are no hatched fills and no areas that keep copper out.
- Assembly services count part angles in different ways. The placement file offers two conventions and corrections per footprint, but compare it with the service's preview.
- Built-in 3D bodies are typical sizes for a package. Collision checks are only as good as those sizes, and treat a model file as the box around it.
- Paths of model files are relative to the project folder when the file lies inside it. After saving the project to another folder, move those files along.
- Pads of your own footprints are round, oval, rectangular or rounded; there are no free shapes, long holes or separate settings for solder paste and mask. An own footprint is shown in 3D with a simple body until you choose a model for it. The built-in footprints are generic land patterns, so compare them with your part's datasheet.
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

It installs pinned versions in a private environment, downloads ngspice and checks it against a known checksum, runs the tests, builds the program, starts it once as a check, and writes the `.exe` and a ZIP to `dist`.

See [ARCHITECTURE.md](ARCHITECTURE.md) for how the code is organised, [ROADMAP.md](ROADMAP.md) for what comes next and the acceptance checklist, and [CHANGELOG.md](CHANGELOG.md) for the history.
