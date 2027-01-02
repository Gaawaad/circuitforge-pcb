# Architecture

## Technology choice

CircuitForge uses **Python with Qt (PySide6)**. The alternative considered was Tauri with React, TypeScript and Rust.

| | Python and Qt | Tauri, React and Rust |
| --- | --- | --- |
| Building the editor | Docking panels, menus, shortcuts and precise 2D drawing are part of Qt | Docking, canvas interaction and a bridge between two languages must be built or assembled |
| Speed | Slower language, but drawing is native code | Fast geometry in Rust |
| Later versions | Good access to ngspice, STEP and numeric libraries | Possible, with more integration work |
| Platforms | One rendering engine on Windows, Linux and macOS | Depends on each system's web view |
| Program size | About 65 MB as one file | Much smaller |

The deciding factor is that most of the work in this product is a dense desktop interface plus geometry, and Qt supplies the first part. The risk is speed on large boards. It is contained by keeping geometry and connectivity in a core package with no Qt dependency, so that slow parts can move to NumPy or a compiled module without touching the interface.

Measured on the development machine with 325 components, 700 pads and 1,225 traces: redrawing after a zoom takes about 17 ms, an edit about 30 ms, and connectivity with a full design rules check about 220 ms (run after the edit, not during a drag).

The canvas is a custom widget rather than `QGraphicsScene`. The board model stays the only copy of the design, and picking uses the same exact geometry as connectivity.

## Layout

```
circuitforge/
  core/               no Qt imports allowed (enforced by a test)
    units.py          nanometre integers, parsing and formatting of mm and mil
    geometry.py       points, polygons, shapes, distances
    edge.py           rounded corners, circles and slots, and where there is board
    fitting.py        a board edge that follows the parts
    model.py          immutable design objects and the Board
    document.py       undo and redo history
    ops.py            every design operation, as a function from board to changes
    connectivity.py   joined copper, missing connections, short circuits
    routing.py        corner geometry, obstacle lookup
    avoiding.py       ways around obstacles for a trace drawn by hand
    rules.py          limits, net classes, accepted violations
    presets.py        limits published by manufacturers, with sources
    checks.py         issues, severities and exceptions, shared by both checks
    drc_rules.py      what each design rule means
    drc.py            the design rules check
    rule_ops.py       edits to the rules
    zones.py          copper zone filling
    lettering.py      stroke fonts for printed names and free text
    output_settings.py  export options, board finish, 3D models, height limits
    fabrication.py    what each manufacturing layer contains
    gerber.py         Gerber X2 and Excellon
    parts.py          parts list and placement file
    package.py        review before export, the complete package
    solids.py         typical bodies of the packages
    meshes.py         triangles, STEP and STL reading
    shapes.py         which shape each part has, and what is missing
    mechanics.py      collisions, board edge, heights
    report.py         check results as HTML and CSV
    schematic.py      symbols, wires, labels and the Schematic
    symbols.py        built-in symbols, and the own ones that were handed to it
    netlist.py        nets worked out from the drawing
    sheet_ops.py      every schematic operation
    erc.py            electrical rules, severities and accepted exceptions
    sync.py           differences between schematic and board
    autoroute.py      finds traces for missing connections
    widths.py         how wide new traces should be
    corners.py        angles of traces, and cutting of sharp corners
    placing.py        finds free room for a part
    sheet_edits.py    schematic edits by name, such as "connect U1.4 to VCC"
    repairs.py        repairs for reported problems, each tried and checked on a copy
    forcing.py        repairs that may move other parts, redraw traces and make the board larger
    arrange.py        places for all parts, found by simulated annealing
    ports.py          what connectors are for, and the places at the edges of a board
    placements.py     several placements of a board, measured, compared and explained
    forms.py          other sizes and shapes for a board
    layering.py       how many copper layers a board needs, and which nets belong on each
    wishes.py         the user's goal, locked parts, heat and strong currents
    noise.py          parts that make noise or are disturbed by it, and nets with fast signals
    sides.py          which parts can move to the bottom side
    placement_store.py
                      keeps the results of a comparison on disk
    tidy.py           shorter ways and better angles for existing traces
    lengths.py        how long the traces of a net are, and whether a group is equal
    matching.py       waves that make the traces of a group equally long
    impedance.py      impedance of a trace or a pair between the planes around it
    pairs.py          differential pairs: finding, measuring and drawing them
    calculators.py    engineering formulas with their assumptions
    quantity.py       values such as 4k7 or 100n
    decoupling.py     which capacitors serve which supply pin
    simulation.py     simulation settings that are saved in the project
    pacing.py         lets the check in the background step aside for the window
    effects.py        what a change does to the results of the rule checks
    library.py        built-in footprints, and the own ones that were handed to it
    user_library.py   the file with the user's own parts
    collection.py     the parts that come with the program: search and drawings
    shape_search.py   3D models of the collection that fit a footprint, and how they come to its pads
    aligning.py       moving and turning a 3D model, and putting it back on its pads
    prepared.py       library models converted once, large ones by a second copy of the program
    finishes.py       which colours of 3D models are metal
    shape_memory.py   the 3D models that the user chose, for all projects
    part_models.py    3D models of library parts: where they are, and fetching them
    part_files.py     parts from files that a user downloaded
    kicad_library.py  reads symbols and footprints from KiCad's library files
    part_model.py     a symbol or footprint as objects that can be edited, and its problems
    part_templates.py packages from dimensions, symbols from a list of pins
    part_updates.py   brings a changed part to the designs that use it
    project.py        file format, validation, migration, atomic saving
    example.py        the first example project, the 555 blinker
    examples.py       the list of all examples; packaging/make_examples.py makes their files. The boards with inner
                      layers are in advanced_examples.py beside it, and example_routes.py routes their fine pins
    importers.py      the list of programs whose projects can be opened
    imported.py       result and report of an import
    kicad.py          reads KiCad's text files
    kicad_sheet.py, kicad_board.py, kicad_import.py
                      turn schematic, board and project settings into a project
    kicad_write.py    the notation of KiCad's files
    kicad_sheet_out.py, kicad_board_out.py, kicad_export.py
                      write a project for KiCad
    ole.py            reads compound files, the containers that Altium uses
    altium.py         finds the files of an Altium project and reads their records
    altium_sheet.py, altium_board.py, altium_import.py
                      turn schematic, board and project settings into a project
    strokes.py        arcs and curves as short lines
    converting.py     what the importers share
    recognise.py      tells the files of about 40 programs apart by their content
    areas.py          joining, cutting and growing of areas
    gerber_read.py, drill_read.py
                      read Gerber and drill files of any program
    gerber_set.py     which layer each file is, and the comparison with a board
    proteus.py        reads Proteus 8 files (docs/proteus-format.md)
    proteus_import.py turns them into a project
    papers.py         pages, text and pictures of PDF files, Word files and pictures
    counterparts.py   which library part stands for a part of another program, and which pin for which
    conversion.py     exchanges parts of a schematic for these, and keeps every connection
    pin_matching.py   which pin is likely which when the user picks another part, and what each is joined to
    part_search.py    recommends parts for something that the library lacks
    drafting.py       draws a schematic from a list of parts and connections
  ai/                 no Qt imports, and core does not import it (enforced by a test)
    http.py           a small HTTP client that tests can replace
    providers.py      eight services behind one interface
    limits.py         what each service still allows, and how it has been doing
    router.py         which service is asked, and which one is next
    keys.py           credential storage of the operating system
    context.py        the part of a design that is sent, as plain data
    prompts.py        what is asked
    answers.py        the form of an answer, and its check
    proposals.py      tries proposed changes on a copy
    edits.py          the edits by hand that can be proposed: copper, board, rules, names, drawing
    hearing.py        turns a recording into text
    drafts.py         asks for the circuit in documents, and checks the list that comes back
    agent.py          tasks in several steps, with the tools of the program
    experience.py     what the user's decisions about proposals teach
    commands.py       plain orders that need no model, and telling orders from questions
  sim/                no Qt imports (enforced by a test)
    models.py         which model each part gets, and the generic models
    library.py        reads and checks SPICE models of the user
    sources.py        signals written as text, such as SINE(0 1 1k)
    deck.py           turns a schematic into a circuit for ngspice
    engine.py         finds and runs ngspice
    raw.py            reads its result file
    simulate.py       results by net and part name, measurements, explained failures
    report.py         results in words, for the assistant
  ui/
    state.py          the open project, selection and options, with change signals
    base_canvas.py    view control, events and tool dispatch for both canvases
    canvas.py         board: picking, snapping, painting
    scene.py          finds the objects near a place without looking at all of them
    selection_filter.py
                      which kinds and sides the mouse and Select all can pick
    render.py         board drawing
    tools.py          select, place, route, via, connect, outline, cut-outs, measure
    panels.py         explorer, library, nets, properties, layers, messages
    lengths_panel.py  groups of nets that are to be equally long
    text_tool.py      text on the silkscreen: the tool and its dialog
    pairs_panel.py    differential pairs, and the dialog for one
    pair_tool.py      draws both traces of a pair together
    sheet_*.py        the same parts for the schematic
    sheets_bar.py     the tabs below the schematic, one for each sheet
    own_parts.py      the Library menu: new, edit, save, delete, import and export
    look3d.py         options and shaders of the realistic 3D view
    shadows.py        soft shadows on the board, painted once into a texture
    axes3d.py         the X, Y and Z cross of the 3D view
    part_preview.py   the small picture of the selected part in the 3D view
    shape_finder.py   the window that searches and compares 3D shapes for a package
    part_finder.py    the window that searches the parts collection, and the fetching of 3D models
    part_editor.py, part_canvas.py, part_tools.py, part_dialogs.py
                      the editors for symbols and footprints
    workspace.py      what the window expects from a workspace
    fit_dialog.py     fits the board edge to the parts
    placements_dialog.py
                      compares placements of the whole board
    placement_search.py
                      runs the comparison in the background and keeps its results
    layers_dialog.py  number, order and names of the copper layers
    board_workspace.py, sheet_workspace.py
                      actions, toolbars and commands of each side
    main_window.py    shared menus, docks, project handling
    board_link.py     keeps schematic and board in step
    documents.py      PDF drawings
    export_dialog.py  the export dialog
    board_image.py    pictures of the finished board
    view3d.py, view3d_window.py
                      the OpenGL view and its tab
    fab_view.py       the tab for Gerber and drill files
    assistant.py      what the chat does
    chat.py           how a conversation looks: bubbles, step cards, the line below an answer
    chat_window.py    the window above the design, and pinning to the side
    chat_character.py, chat_icons.py
                      the small chip, and the icons of the chat
    earlier_chats.py  conversations kept as files, and their list
    voice.py          the microphone, and reading aloud
    task.py           tasks in several steps, as the conversation shows them
    notes_dialog.py   what the assistant remembers and learned
    learning.py       watches what becomes of proposals
    drafter.py        picking pages, and checking a draft before it is added
    ai_settings.py    settings and background requests
    ai_settings_dialog.py  services and routing
    ai_meter.py       limits in the assistant panel and the status bar
    ai_dialogs.py     data view and preview of changes
    sim_panel.py      simulation settings, results and models
    plot.py           curves
    calculators_window.py
                      the calculators
    fixing.py         repairs and proposals: work beside the window, preview, applying
    fix_bar.py        the bar above the list of problems that shows how far that work is
    library_parts.py  the window that exchanges parts for library parts, and the choice of one
    import_report.py  what an import changed or left out
    kicad_report.py   what was written for KiCad, and what differs there
    recovery.py       autosave and crash recovery
  app.py              start-up, logging, unexpected-error handling
```

`sim` stands beside `core`, reads the same schematic and changes nothing.

## Large boards

The window has to answer within a few milliseconds, however large the board is.

- The canvas keeps a picture of everything that does not follow the mouse. Moving the view shifts that picture and paints only the strips that come into sight. While the wheel turns, the picture is stretched when painting a new one would take too long, and an exact one follows. What the stretched picture does not reach comes from an overview of the whole board, which is painted while nothing else happens.
- `BoxIndex` and `Scene` find what is near a place. Code that runs for every movement of the mouse must not loop over all objects.
- An analysis that takes longer than `SLOW_MS` moves to a thread, which works on a copy of the board. Python runs one thread at a time, so loops in `core` that can take long call `pacing.breathe()`, where they wait while the window is busy.
- `analyse_now()` and `check_now()` still wait for the result, for exports and everything else that needs it.

## Adding a file format

An import is a function from a path to an `Imported`: a new project, the name of the program, and notes about everything that was changed or left out. Add it to `IMPORTERS` in `core/importers.py` with a function that recognises the content of the file. The menu, the file dialogs, the command line and the report need no change. An import only reads the original file, and a damaged file raises `ProjectError`. Tests make their own files; projects of real people do not belong in this repository.

## Rules the code relies on

**Units.** Every length is an integer number of nanometres. 1 mm and 1 mil are both whole numbers of nanometres, so nothing is lost by converting. Text is converted only at the edge of the interface.

**Coordinates.** X grows right, Y grows up, and angles turn counter-clockwise, as in Gerber. A part on the bottom is mirrored in its own X direction, then rotated, then moved.

**Shapes.** Pads, traces and vias are all a point, segment or convex polygon swept by a disc. One distance function covers all of them. The clearance check uses the same function, so it measures the real outlines and not boxes around them.

**The board edge.** The outline and each cut-out are stored as corners with a radius each. A circle is a square with full radii, and a slot is a rectangle. `points` is the same edge with its curves as short lines, at most 2 µm off, and everything measures and makes that. `Board.rim` answers whether a place has board and how far the next edge is, with cut-outs. The importers turn the short lines and arcs of other programs back into corners and radii, and keep the points where the result would differ.

**Edits.** Design objects are immutable and have permanent ids. An operation returns `{id: new object or None}`. `Document.execute` applies it and remembers the reverse, so every operation can be undone without code of its own. `apply` rejects changes that would leave references to missing nets or duplicate net names, and restores the previous state.

**Tools never change the board while the user is deciding.** They show a preview and submit one edit at the end.

**A trace drawn by hand bends at hulls, not on a grid.** `avoiding.py` gives every obstacle an eight-sided hull at the distance of the rules and searches over the corners of hulls. It learns of an obstacle only when a line runs into it, so an open board costs nothing. The search is a generator: `RouteTool` gives it 30 ms per movement of the mouse, and lets it go on in short parts while the mouse rests. The result is measured again by `ObstacleMap`, which shares no code with the search.

**Connectivity follows copper.** Items are joined when they share a layer and their outlines touch. Drawing a line near a pad connects nothing.

**A schematic is connected by position.** A wire end, pin or label joins whatever it lies on. Wires that only cross are joined by a junction. Equal names on labels and power symbols join their nets. Pins and wires sit on a 50 mil grid, so this needs no tolerance.

**Sheets are a property of what is drawn.** Every symbol, wire, label and mark has the id of its sheet, and a `SheetList` holds their names and their order. A position joins only on its own sheet, while labels and power symbols join on all of them, so everything after `build_netlist` sees one circuit. `move_to_sheet` adds names where it cuts a net, and refuses a move after which the netlist would differ.

**Moving never breaks a connection.** Wires bend, split at joints or are added so that the nets stay as they were. When an object is dropped onto another net, the application says so.

**The board is updated from a plan.** `plan_board_update` returns the differences in words and the matching changes, and the dialog shows them before anything happens. Parts are matched by the symbol id stored on the board part, then by reference. Nets are matched by name, then by the pads they share, so traces survive a renamed net.

**The design rules check is deterministic and never edits.** `run_drc` takes a board and returns issues. The limits are an object on the board like any other, so changing a rule can be undone and is saved with the project. The most specific limit wins: the net's own, then its class, then the board. Between two nets the larger clearance counts. Distances may be 500 nm short, because curves and coordinates of turned parts are rounded.

**Accepted violations have stable keys.** A key is built from the objects involved, so an exception stays valid when a part is moved or renamed. A design rule violation also keeps the value that was accepted, and is reported again when it gets worse. Exceptions whose violation is gone are listed.

**The copper layers are an object of the board.** `Layer` names all 32 that are possible, and `board.layers` those that the board has, from top to bottom. Code that means the two outsides uses `SIDES`. Inner layers are numbered from the top, so when one is added or removed, `ops.set_layers` moves the copper along with its layer. Holes with copper and vias reach every layer. To the router, an inner layer with the zone of another net is a plane that has to stay whole.

**Zone fills are derived.** The project stores the outline and settings of a zone. The filling is computed by `fill_board` with the Clipper library at every analysis, so it can never be out of date. Curves are approximated from outside and 10 nm are added, so a rounded coordinate cannot break a clearance.

**One description per manufacturing layer.** `layer_art` says what a layer contains. The Gerber writer, the PDF drawings, the 3D view and the silkscreen checks all read it, so they cannot disagree.

**Production files are read, not trusted.** A layer is recognised by what the file says about itself, then by its name. Archives are read in memory with limits on size and count. What a file leaves open, such as the number format of an old drill file, is chosen to fit the board and said in the notes. The comparison cuts the areas of file and board out of each other and ignores slivers thinner than 0.03 mm.

**Nets of KiCad.** The connections of a KiCad schematic are worked out from positions and names, over all its sheets. They are first laid out beside each other in one plane, and labels keep the nets that crossed between them. `converting.py` then makes a sheet of each, and keeps them in one piece if that would change a connection. Altium and Proteus projects take the same way.

**Writing for KiCad.** The files have the form of KiCad 7, which later versions read and convert. KiCad names a net by its own rules, and compares the names on the board with those of the schematic, so `kicad_sheet_out.py` works out the names that KiCad will find and the board uses them. Wires are split at dots, because KiCad joins wires only at their ends. Filled areas with holes become one line around each, joined by slits, as KiCad stores them. Identifiers are made from those of the project, so the same project gives the same files.

**Nets of Altium.** How far a name reaches depends on a setting of the project, and buses, harnesses and repeated sheets carry nets between sheets. The importer first joins everything into groups, and then gives the labels names that differ wherever the nets do. When a board comes along, its nets are the check: the report lists every pad where board and schematic disagree. [docs/altium-format.md](docs/altium-format.md) describes the files.

**The parts collection is data, not code.** `resources/parts/kicad.zip` is made by `packaging/make_parts.py` from KiCad's libraries and has their licence. Its index is read at the first search. The drawings are in chunks of 64, so a part costs one small read. A design never depends on it: what is placed is a copy, and a footprint that only the schematic names is saved with the project. A footprint names its 3D model as `kicad:folder/name.step`, which is a place in the user's data folder. The index knows size, checksum and dimensions of each model, so a file from the internet is only accepted when it is the expected one, and the size of a part is known before.

**3D models are optional.** Every built-in package has a typical body made of blocks and cylinders. A STEP file is converted by cascadio (Open CASCADE); only its compiled part is loaded, which keeps numpy out of the program. The size of a model is stored in the project, so the collision check gives the same result when the file is missing.

**Pads tell where a model goes.** Footprints for the same package count from different points and lie in different directions. `shape_search.fit` finds the quarter turn and the shift that bring pads with the same number closest together, and the distance that is left says how well they fit. The memory of chosen shapes uses the same comparison to know a package again. What is remembered becomes an ordinary change of the project, so a project never depends on the memory.

**The 3D view uses OpenGL 2.1 or ES 2.** The realistic look has shaders of its own; when a driver refuses them, the fast ones stay. Shadows are pressed onto a picture of the board and blurred, which every driver can do and which costs nothing while the board turns. On Windows, Qt's software renderer is part of the program for computers whose driver cannot draw it.

**The assistant only talks.** An answer is text that must match a fixed schema. Names in it are looked up in the data that was sent; unknown ones are shown as such. Text is escaped before it is shown, and links are only made by the application, so an answer cannot open anything. An answer in the wrong form is sent back once and then refused.

**Proposals are judged by the rule checks.** `plan` accepts a fixed list of edits, checks what it is given, and applies them to a copy with the same operations the tools use. The preview compares both rule checks before and after. A plan with errors is described to the model once, which may answer with a better one. Approval submits ordinary changes, which can be undone.

**A model lists, the program draws.** For a circuit from a document, the model only names parts, pins and nets, and where it saw them. `drafts.py` checks the list against the symbols, forgives slips in its form, and sends mistakes back once. `drafting.py` places the parts, finds ways for the wires, and then compares the connections of its drawing with the list; where they differ, it uses labels instead of wires. Text in a document is data, so orders in it are not followed, and the worst that they can do is a wrong draft, which the user checks. PDFium is not safe to use from two threads at once, so all calls share a lock.

**The agent is a loop in the program, not in the model.** `agent.py` asks the model for one tool at a time, uses it, and asks again. Every request stands for itself: it carries the goal, the plan, a log of the results and the design as it now is. So a task fits services that take little, and another service can go on with it. The number of steps is limited, and doing the same again ends the task. The tools are the ones a user has: `plan` for changes, the calculators and ngspice. They work on a copy. Each change is kept with the objects as they were before it, so the preview shows what was tried, and nothing is worked out a second time.

**Remembered rules belong to the user.** They are plain text in the settings, shown in a list, and part of the message that the user sees before it is sent. A model can only suggest one. Text in a design could have led to it, so the user has to agree.

**Learning is counting, not training.** `experience.py` compares the design with what a proposal had set. It uses the undo history to tell edits by hand from edits that the program worked out. From the results it makes rules with fixed sentences, whose values must be known to the program. So no text of a model or of a design can become a rule, and nothing that names a project is carried to another one. A habit needs a correction and a second decision with the same result, and only the latest decisions count, so it fades when the user changes. The model itself stays as it is; the rules are part of the message.

**Orders are carried out.** A message that tells the program to do something opens the preview by itself. An answer to it that proposes nothing is sent back once with the list of actions, because small models tend to describe an edit instead of proposing it. Orders to remove copper that leave nothing to guess are read by `commands.py` without a model; a single word that it does not know leaves the order to the model. Zones have no names, so the data calls them "zone1" and so on, and an answer is tied to their ids when it is read.

**Repairs never guess.** For each rule, `repairs.py` lists ways to solve a problem. Each way is tried on a copy and both checks run again. It counts only if the problem is gone and no error is new; the way with the fewest new warnings wins. Rules without an entry need a decision by the user. Many problems of one kind are first repaired together, with one check for all of them; what does not fit is left to the single repairs.

**Forced repairs go further, in steps.** `forcing.py` runs only when the user asks. It tries gentle ways first: a part moves to one of the nearest places that are free of other parts, and the copper there is routed again. Then the parts around the problem are arranged anew, and last the board grows on one side. The same check decides. If nothing else helps, a result that leaves a connection to route is offered for parts that overlap, and the preview says so.

**Repairs outlive edits.** The search works on a snapshot while the user goes on. Each repair, or each piece of a large one, knows the objects that it changes as they were. `refit` makes them again on the design as it is now and drops those whose objects were edited, whose problem is gone, or that would cause a new problem.

**The simulator is a separate program.** ngspice runs as its own process in a temporary folder, with a time limit, and can be stopped. A crash or an endless calculation cannot harm the window. Nets and parts get neutral names in its input, so no name in a design can be read as a command. Its start file is replaced, so results do not depend on the user's own settings.

**No result without a calculation.** The panel shows only what was read from ngspice's result file. A part without a model, a supply without a voltage and a circuit without ground stop the calculation with an explanation. Every simplification is listed. Results of an older state of the schematic are marked.

**Model texts are not trusted.** Only `.model`, `.subckt` and the elements in them are accepted. Lines that include files or run commands are refused before ngspice sees them.

**Symbols and models are different things.** `model_for` chooses the user's model, then one with the name of the part's value, then a generic one. The choice is stored as a property of the part.

**Placement has a measurable goal.** `arrange` minimises the length of the connections with penalties for overlaps and the board edge. It uses a fixed seed, so the same board gives the same suggestion. Both `arrange` and `tidy` return ordinary changes that go through the same preview as repairs.

**A placement is a plan for the edges, then a search.** `ports.py` guesses what each connector is for, and the user can correct it. Each plan in `placements.py` says at which sides the inputs, outputs and supplies may stand. `edge_places` lists the places there by pushing the part outwards until it would leave the board, so it needs no cases for shapes. The search of `arrange` then slides the connectors along these places while it moves the other parts. All results and the present board are measured by the same function. The points only put them in order; what the user reads are the measured values.

**Results outlive their window.** `PlacementSearch` belongs to the PCB workspace, not to the window, so closing the window does not stop it. Results are stored in the program's own data folder, one file per project, and never in the project. A result holds whole boards. `changes_for` compares its board with the present one and refuses when parts or nets have changed, so an old result cannot undo later work.

**Distances between parts are one list.** Heat and noise both become pairs of parts with a wanted distance, which the search of `arrange` treats like an overlap. Fast nets only count more in the length it minimises. So a new reason to keep parts apart needs a new list, not a new search.

**Layers are tried, not computed.** `advise_layers` builds the same board with other stacks, routes it and counts what is missing. Nets are grouped by what they do, and every layer with signals lies beside a whole area of copper.

**Waves have a fixed form.** `matching.py` draws every wave with the same proportions and works out its height from the missing length. The project stores only ordinary traces. A wave is recognised by its proportions, so matching again can take it out first, and a way around an obstacle is not mistaken for one. The result is measured and checked by the design rules on a copy like any other proposal.

**A pair is two ordinary traces.** `pairs.py` draws one centre line with the traces at a fixed distance to both sides, and fans out to the pads. The project stores the traces and, in the design rules, which nets belong together. Everything about a pair is measured from the copper, so traces drawn one by one or imported count as well.

**Impedance is calculated from the field.** `impedance.py` solves the charge on the traces with mirror images in the planes, so the same code covers outer and inner layers, one trace and a pair. Tests compare it with published formulas.

**The router proposes, the rules decide.** `autoroute.py` searches on a grid, but every piece of trace is measured with the exact shapes before it is used, with the same distances the design rules check asks for.

**Data leaves only on purpose.** `Connection.local` is true for loopback addresses alone. Everything else needs permission for each project, given in a window that shows the messages as they will be sent. Keys travel only in headers, are not sent over unencrypted connections or after a redirect, and are removed from error texts. The project file has no field for AI settings.

**One router, after the permissions.** `router.py` gets a list of candidates and asks them in turn. Switches, the local-only setting and the permissions for the open project are applied before that list is made, so the router cannot reach a service that the user did not allow. The user is shown the largest version of the data; services that take less get a part of it. After Stop, nothing more is sent.

**Limits are facts or marked as counted.** `limits.py` keeps what the services report and what this program counts, with times, and nothing about questions or designs. A service rests for the time it asks for. If all have to rest, they are asked all the same, because the record can be out of date.

**Adding a service** means one class in `providers.py` with its request and answer format, and a place in `DEFAULT_ROUTES`.

## Project files

A project is a UTF-8 JSON file ending in `.cforge`:

- `format_version` is 11. Version 2 added the schematic, version 3 the design rules, version 4 zones, output settings and printed names, version 5 the simulation settings, version 6 turned pads and their corner radius, version 7 the groups of equal length, version 8 the inner copper layers, version 9 round corners and cut-outs, version 10 differential pairs and the distances between layers, and version 11 texts on the silkscreen. Older files are upgraded by functions registered in `MIGRATIONS`. Files from newer versions are refused with an explanation.
- Objects are sorted by id, so saving an unchanged project changes only the modification date.
- Each footprint and symbol in use is stored in the file. A later change to the library cannot alter an existing board.
- `editor` holds grid, units and default sizes. It is separate from the design and is not part of undo.

Every value is checked on loading. Saving writes a temporary file and swaps it in, and the previous version is kept as `.cforge.bak`.

Autosave writes to the application data folder every 20 seconds while there are unsaved changes, never over the project file. Each running window holds a lock on its copy; a copy without a live lock is offered for recovery at the next start.
