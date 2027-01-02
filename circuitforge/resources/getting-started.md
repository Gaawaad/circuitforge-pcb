# Getting started

This guide makes a tiny board with an LED, a resistor and a connector. It takes about fifteen minutes. To look around first, choose **File > Open an example** and switch between the **Schematic** and **PCB** tabs.

## 1. Create a project

Choose **File > New project**. Give it a name, a folder and a board size, for example 40 x 30 mm. The empty schematic opens.

## 2. Move around

- Turn the mouse wheel to zoom.
- Drag with the right or middle button to pan.
- Press **Home** to fit everything in the window.

## 3. Draw the schematic

Press **A** and type part of a symbol name in the Library panel. Place these three:

1. `Connector 02`
2. `Resistor`
3. `LED`

Choose **Place on schematic**, then click on the sheet. **R** rotates and **F** mirrors. **Esc** stops placing.

Press **W** to draw wires. Click a pin, click to add corners, and click another pin to finish:

1. Connector pin 1 to resistor pin 1
2. Resistor pin 2 to LED pin 2 (the anode)
3. LED pin 1 (the cathode) to connector pin 2

While drawing, **/** swaps the corner, **Backspace** goes back one step, **Enter** ends the wire where it is, and **Esc** cancels it. A yellow circle means that the wire would touch another pin on its way.

Other useful tools:

- **P** places a ground or power symbol. Pick another one from the small arrow beside its button.
- **L** names a net. Places with the same name are connected, without a wire between them.
- **J** joins two wires that cross. Without a junction, crossing wires are separate.
- **Q** marks a pin that stays open on purpose.

Select a part to set its value and footprint in the Properties panel.

### Use several sheets (optional)

A large circuit is easier to read on several sheets, such as power, processor and connectors. The tabs below the schematic show them.

- **+** adds a sheet. Double-click a tab to rename it, and drag it to change the order.
- Places with the same label are connected on all sheets, and so are power symbols. An arrow beside a label shows the numbers of the sheets where the net goes on. Right-click the label to go there.
- To move parts, select them, right-click and choose **Move to sheet**. Labels keep the connections to the parts that stay.
- **File > Save schematic as PDF** writes one page for each sheet.

## 4. Check the schematic

The Messages panel lists what the electrical rules check found. Click a line to see the place. If a violation is intended, choose **Accept** and write down why. **Rules** sets how serious each kind is.

### Simulate it (optional)

A simulation needs to know the supply and where 0 V is:

1. Press **P** and place a `GND` symbol on connector pin 2.
2. Place a `+5V` symbol on connector pin 1. Pick it from the small arrow beside the button.
3. Give the resistor the value `330` and the LED the value `red`.
4. Press **F9**.

The program calculates the circuit with ngspice and shows the result in the Simulation panel (**Ctrl+5**).

- **Calculate** picks the kind of calculation. **Operating point** shows the current through the LED and the power in the resistor.
- Press **V** and click a wire or part to see its curve.
- The **Models** tab shows how each part is calculated. Generic parts are simplified; you can add SPICE models of the manufacturer.

Eleven of the sixteen examples come with a simulation: choose **File > Open an example**, open one and press **F9**. **555 LED blinker** is a good start.

For a quick question, such as which resistor an LED needs or how wide a trace must be, press **Ctrl+6** for the calculators.

## 5. Go to the PCB

Click the **PCB** tab above the drawing area. The parts from your schematic are there, beside the board, and thin lines show what must be connected.

Drag the parts onto the board. **R** rotates and **F** moves a part to the other side.

**Board > Recommend placements** does it for you. It suggests places for all parts, and also other sizes and shapes for the board and the number of copper layers. The best one has a star, with the reasons below it. This takes a minute or more, so you can close the window and go on. The bar at the bottom tells you when it is ready, and the results stay.

On the left you say what you want:

- **Goal**: what matters most, how many copper layers, how large the board may be, and whether small parts may go to the bottom
- **Connectors**: what each connector is for. Choose a side when your housing decides it
- **Heat, current**: which parts get hot, and how much current flows where it is strong
- **Signals**: which parts make noise, which are sensitive to it, and which nets are fast
- **Keep**: parts, holes or a board size that must stay

Press **Suggest again** after a change. **Use this placement** takes the one that is selected, and **Ctrl+Z** takes it back.

To improve only a few parts, select them and choose **Board > Arrange parts**.

You can return to the schematic at any time and change it. The PCB follows when you open its tab again: parts keep their place, and nets keep their traces. Names and values that you change on the PCB go back to the schematic. **Ctrl+Z** takes an update back.

A part without a number or a footprint stays off the PCB, and the status bar says which one.

To see every change before it is made, turn off **Schematic > Keep the PCB and schematic in step** and press **F8** when you want to update.

## 6. Route the traces

Pick a trace width in the toolbar and press **X**.

1. Click a pad to start. Pads on the same net are circled.
2. Move to the destination pad. The trace finds its way around pads, traces, vias and holes, as close as the design rules allow.
3. Click that pad to finish. To lead the trace another way, click corners in between.

While routing:

- **/** swaps the corner to the other side.
- **V** drops a via, at the closest place where it fits, and continues on the layer you worked on before. Choosing another layer in the toolbar does the same with that layer.
- **W** changes the trace width.
- **Backspace** goes back one step.
- **Enter** ends the trace where it is, and **Esc** cancels it.

A trace turns red when there is no way around on its layer, and it cannot be placed there. Go on with another layer then. **Shift+X** turns going around off, for a trace that should run exactly where you point. It then shows a warning where it comes closer than the rules allow.

**Board > Route missing connections** finds traces for what is left, and **Board > Tidy traces** looks for shorter ways and replaces odd angles and sharp corners.

New traces turn in 45° corners. They are as wide as the other traces of their net. For a net without traces, supplies and ground get 0.5 mm and signals 0.25 mm, unless you set a width for the net or its class in the design rules. A trace is narrower next to a pad that is smaller than itself. For a high current, find the width with **Trace width** in the calculators and set it for the net.

Some signals have to arrive at the same time, such as the lines of a fast data bus. Select their traces, right-click and choose **Equal length > New group**. The **Lengths** panel shows how long each one is. **Match lengths** suggests waves for the shorter traces until all are equally long, and **Edit** sets a tolerance or a fixed length.

## 7. Fill the ground

A copper zone fills the free space of a layer and joins every pad of its net, which saves most ground traces.

1. Pick the bottom layer in the toolbar.
2. Choose **Board > Cover the board with a copper zone**. If your board has a net called GND, the zone takes it.

For a zone of any other shape, press **N**, click the corners and press **Enter**. The Properties panel sets its net, the gap to other copper, and how pads are joined: thin spokes make soldering easier, a solid joint carries more current. Zones fill themselves again after every change.

### Write on the board

Press **T**, click where the text should be and type it, such as a name, a version or + and - beside a connector. Choose the layer (top or bottom silkscreen), the font and the size in the same window; the board shows every change at once. **Enter** finishes.

Double-click a text to edit it, drag it to move it, press **R** to turn it and **F** to put it on the other side. The Properties panel and the right-click menu change the font and the layer too, also of several texts at once. Text on the bottom looks mirrored in the editor, because you see it through the board.

## 8. Check and save

The Messages panel lists what is left to do and what breaks a design rule. Circles mark the places on the board. Click a line to go there and to read why it matters. **Fix** looks for a repair of the chosen line and **Fix all** for repairs of everything, such as routes for missing connections. A bar above the list shows the progress, and the list shows which problems are waiting, being worked on, repaired or not repairable. You can go on working meanwhile, and **Stop** keeps what was found. You see the result before anything changes. The problems are divided by priority, from **Critical** to **Low**. When **Fix** finds nothing, **Force fix** may also move other parts, draw their traces again or make the board larger.

- **Rules** sets the limits. Start from your manufacturer's preset, and give supplies wider traces with a net class.
- **Accept** keeps a violation and notes your reason.
- **Report** saves the results as a web page or a table.
- **F7** checks the board again. On very large boards you can turn off **Board > Check while editing** and use F7 instead.

When no errors are left, press **Ctrl+S**.

The previous save is kept next to the project as a `.bak` file. If the application or computer stops unexpectedly, you are offered your unsaved work the next time you start.

## 9. Look at it in 3D

Open the **3D view** tab, or press **Ctrl+3**. Drag to turn the board, drag with the right button to move it, and use the wheel to zoom. The view has its own tab beside the schematic and the PCB, and follows your changes. Close the tab with its cross.

**Realistic** shows real materials, shadows and reflections; choose **Fast** when the board turns slowly. **Appearance** has a switch for each of them, the background, the colours of the board and its pads, the axes, and **Detailed models**, which gives parts the matching models of KiCad's library.

Other parts are drawn as typical bodies of their package. To show the real part, select its footprint in the list and press **Search 3D shapes**, which compares what KiCad's library has for it. Or choose a STEP or STL file, for example from the manufacturer's website. The program remembers your choice for other projects. A part whose model file is missing appears as a clear red box.

Click a part to select it. It is highlighted in the list, in the PCB and in the schematic too, and a small picture at the bottom right shows it alone. **Zoom to selected** brings it close and makes the other parts see-through. **Clear selection** or **Esc** ends the selection.

A click on one part changes only that one, and a click on a row of the list changes all parts with that footprint. **Change** in the panel shows which it is.

When a model does not sit on its pads, press **Align to pads**, or move and turn it with the buttons below the list. Parts that touch, or that are taller than the height you allow, turn red and are named below the buttons.

## 10. Make the manufacturing files

Press **Ctrl+Shift+E**. The dialog lists what is unfinished and writes:

- a ZIP with the Gerber and drill files, which is what a board maker asks for
- a parts list and a placement file for assembly
- fabrication and assembly drawings as PDF

To check the files yourself, press **Ctrl+7**, open the ZIP and choose **Compare with my board**. It says for every layer whether the files are the same as your design.

Before you order, open the ZIP in the board maker's online preview and compare it with the 3D view. Assembly services count part angles in different ways, so check the rotation of every part in their preview too. The **Placement** tab corrects them.

## 11. Ask the assistant (optional)

Press **Ctrl+4**, or click the small chip in the corner of the design. The chat opens in a window that you can move by its head and size at its edges. A button in its head pins it to the side. The assistant uses an AI service with your own account, or a model on your own computer.

1. Choose **AI settings** and paste a key for one or more services. **Get a key** opens the page where you make one. For Ollama, install it, get a model and switch it on; it needs no key.
2. Try **Test**. The models are chosen for you; **Load list** shows what else you can use.
3. Ask a question or for a change ("add a 100n capacitor at U1", "delete the zones without a net", "make the board 80 by 50 mm"), or choose **Review schematic** or **Review PCB**. To ask about a few parts, select them first.

With several services, the assistant goes on with the next one when one reaches its limit. The **Routing** tab sets the order. Above the message, **Limits** shows what each service still allows.

Before design data goes to a service on the internet, a window shows exactly what will be sent and to whom. Untick the services that must not get it. When you ask for a change, a preview opens. Changes that come with other answers have a link to it. It shows the board before and after, and what the rules check says. Nothing changes until you choose **Apply**, and **Ctrl+Z** takes it back.

To solve reported problems, choose **Fix problems**, or type something like "solve my issues in the PCB". The program first tries its own repairs, which need no AI service, and shows them. Only what is left goes to the service.

For a task that takes more than one answer, type the goal and choose **Work in steps** or press **Ctrl+Enter**: "make the LED blink at 2 Hz and check it with a simulation", or "size the supply traces for 2 A". The assistant makes a plan, calculates, simulates, tries changes on a copy and checks them. When it asks something, type the answer. The preview at the end shows all changes; nothing is changed before you choose **Apply**. Each step is one request to the AI service, so on a free plan it may have to pause.

Write "Remember: use 0805 resistors" to have a rule followed from then on. When you correct the assistant, it may suggest such a rule itself. **Assistant > What the assistant remembers** shows all of them, to change or delete.

The assistant also learns from what you do with its proposals. When you correct the same thing twice after applying a proposal, for example the footprint of resistors, it keeps to your choice from then on, in all projects. It also learns which kinds of changes you seldom keep. The same window shows what it learned and why. Remove a tick to stop using an entry, or choose **Forget selected** to delete it.

**Explain** in the Messages panel tells you what a problem means, also without a service.

The clock in the head of the chat lists earlier chats, to go on with one or to delete it. Click the microphone to speak instead of typing, and again when you are done. Below an answer you can copy it, have it read aloud, ask again, or say with a thumb whether it helped.

The assistant can be wrong. The rule checks are exact; its opinions are not.

## 12. Draft a circuit from a document (optional)

1. Choose **Assistant > Circuit from a document or picture**, or drop a PDF or a picture on the chat. Without a document, describe the circuit in your own words.
2. Tick the pages to send. Drag over the circuit to send only that part.
3. Look at what is sent, then choose **Send**. Pictures need a model that can see; AI settings has a choice for it under **Pictures**. For Ollama, gemma4:e4b is one.
4. Compare the draft with its source. **To check** lists what was hard to read. Change values and connections in the lists, untick parts, or write what is wrong and choose **Correct with AI**.
5. When the library lacks a part, the draft recommends similar ones. Choose one, or search for another.
6. Choose **Add to the schematic**. **Ctrl+Z** takes it back.

## Working without a schematic

You can also build a board directly. On the **PCB** tab, place footprints from the Library panel, press **C** and click two pads that belong together. The Nets panel renames nets.

## Change the shape of the board

**Board > Board edge and cut-outs** holds everything for this. Two buttons in the toolbar do the same.

- **Board size and corners** takes the width, the height and the corner radius as numbers. **Fit around the parts** finds a size that leaves 5 mm around everything.
- To draw the edge, press **B** for a rectangle or **P** for any shape. There is a round board too.
- To change it, click the edge. Drag a square handle to move a corner or a side. Drag a round handle to round all corners, or hold **Shift** for one corner. The Properties panel shows the same as numbers.
- Right-click a side to add a corner, or a corner to round or remove it.
- **Fit board to the parts** makes the board as small as possible when the layout is done. It cuts away empty areas along the sides and shows the result first. Traces and mounting holes far out keep board around them, so move them closer to save more.

A cut-out is a place without board, such as a window for a display or a slot. Press **Shift+B** for a rectangle, or choose a round cut-out, a slot or any shape from the menu. Copper zones and automatic traces keep away from it. Drag a cut-out by its inside to move it, and press **Delete** to remove it.

## Draw your own parts

The Library panel shows the basic parts. For everything else choose **Library > Find parts** (**Ctrl+L**) and type a name or a purpose, such as `lm358` or `buck converter`. Pick the footprint you want, look at the part, and choose **Place in schematic**.

When a part is not there, look for it on the website of its maker or distributor and download it for KiCad. **Library > Import parts** adds the ZIP file to your library.

When nobody has it, draw it yourself. Have its datasheet at hand.

1. Choose **Library > New footprint**. Pick the kind of package, type its dimensions and compare the preview with the datasheet. To draw every pad yourself, start from an empty sheet.
2. In the editor, click a pad to change it, or press **P** to place more. **Ctrl+D** repeats what is selected at equal distances. The list at the lower right names problems.
3. Press **Ctrl+S** to save it to your library.
4. Choose **Library > New symbol** and type the pins, one in each line, such as `1 VCC power`. Drag the pins where you want them.
5. Click an empty place in the drawing and add your footprint under **Footprints for this symbol**. Press **Ctrl+S**.

Your parts are under **My parts** in the Library panel, in every project. To change one, pick it and choose **Edit**. Built-in parts open as a copy. **Library > Export my parts** saves them in a file for others.

Compare your footprint with the datasheet once more before you order a board.

## Open a Proteus project

1. Choose **File > Import a project** and pick the `.pdsprj` file. The first window has a button for it too.
2. Read the report. **Please check** lists what may need your attention. You can open it again with **File > Import report**.
3. If the report names parts that kept their Proteus drawing, choose **Recommend library parts** and pick a similar one for each. **Schematic > Use library parts** opens the same window later, also for projects from older versions.
4. Compare the schematic and the PCB with Proteus.
5. Press **Ctrl+S** to save it as a CircuitForge project. The Proteus file stays as it is.

Projects of Proteus 8.6 and 8.13 were tested. Simulation models are not taken over.

## Route a differential pair

USB, Ethernet, HDMI and other fast signals use two nets that run side by side. Their impedance depends on the width of the traces, the gap between them and the distance to the copper plane below, so a board with 4 layers suits them best.

1. Open the **Pairs** panel and press **Find**. It makes pairs of nets with names such as USB_D+ and USB_D-. **New** makes a pair of any two nets.
2. Press **Edit**, choose the impedance, such as 90 Ω for USB, and press **Work out width**. The distances between the layers are under **Board > Copper layers**. Enter those of your board maker there.
3. Press **D** and click a pad of the pair. Click to add corners, **V** changes the layer with two vias, and a click on a pad at the other end finishes both traces.
4. The panel shows both lengths and the impedance. **Match** adds waves to the shorter trace.

The plane needs to be a copper zone that covers the whole way. When the two nets arrive the wrong way round, turn a part, or swap the pins if the circuit allows it.

## Make a board with 4 layers

1. Choose **Board > Copper layers**, pick **4 layers**, and give the inner ones names such as GND and 3V3.
2. Choose the first inner layer in the toolbar and its net beside it, then **Board > Cover the board with a copper zone**. Do the same for the second one.
3. Route as usual. **Board > Route missing connections** joins small parts to the planes with vias.
4. To look at one layer alone, right-click it in the Layers panel and choose **Show no other copper**. **Ctrl+H**, or the button beside the layer in the toolbar, keeps the others in sight but faint.

**Shift+PgDown** and **Shift+PgUp** go one layer down or up. Vias go through all layers.

## Open a KiCad project

1. Choose **File > Import a project** and pick the `.kicad_pro` file. Keep the schematic and board files beside it.
2. Read the report. **Please check** lists what may need your attention, for example long holes, or vias that end inside the board.
3. Compare the schematic and the PCB with KiCad, then press **Ctrl+S** to save a CircuitForge project. The KiCad files stay as they are.

KiCad 6 and newer can be opened. Open an older project in a new KiCad and save it there first.

## Go on in KiCad

1. Choose **File > Export to KiCad** and pick where the new folder goes.
2. Read the report. It says what is different in KiCad. **Open folder** shows the files.
3. Open the `.kicad_pro` file with KiCad 7 or newer.

The KiCad project is a copy. Changes you make there do not come back by themselves; open them with **File > Import a project**.

## Open an Altium project

1. Choose **File > Import a project** and pick the `.PrjPcb` file. Keep the schematic (`.SchDoc`) and board (`.PcbDoc`) files where they are. If you have only one of them, pick that file.
2. Read the report. **Please check** lists what may need your attention, for example vias that end inside the board.
3. Compare the schematic and the PCB with Altium, then press **Ctrl+S** to save a CircuitForge project. The Altium files stay as they are.

A project with several sheets keeps them, with their names. Labels join the connections that go from one to another. A sheet inside another one comes as a sheet beside it.

## Look at Gerber and drill files

1. Press **Ctrl+7** and open the files, a folder or a ZIP. Files of any program work.
2. **Top**, **Bottom** and **All** choose the side. The list turns single layers on and off. If a layer was not recognised, choose what it is under **This file is**.
3. Click a place to see what is there.
4. **Compare with my board** marks where the files differ from the open project.

The files are only shown. They hold shapes, not parts, so they cannot be edited as a board.

## Good to know

- Wires and traces attached to a part follow it when it moves. Turn this off under **Edit > Traces and wires follow moved parts**.
- **Ctrl+1** shows the schematic and **Ctrl+2** the PCB, **Ctrl+3** the 3D view, **Ctrl+4** the assistant, **Ctrl+5** the simulation, **Ctrl+6** the calculators and **Ctrl+7** the production files. The same parts stay selected.
- To find a part on the other side, right-click it and choose **Show in schematic** or **Show in PCB**, or press **Ctrl+Shift+P**. The view goes to the part and dims everything else until you click or press **Esc**. This works for several selected parts, too.
- Drag a selection box to the right to select what is fully inside it, or to the left to select everything it touches.
- **Filter** below the board sets what can be selected on the PCB: everything, only components, traces, vias or zones, or only the copper of one side. The buttons beside it switch each kind and side by itself. It works on what is selected already, too: press **Ctrl+A**, then choose **Traces only**. **All off** and a click on the kinds that you want is the quickest way to a mixture, and **Ctrl+click** chooses one kind or side alone. Vias belong to both sides, so they are left out when only one side is on. On boards with inner copper, the list beside the sides chooses a single layer.
- **Select all**, **Unselect all** (**Ctrl+Shift+A**), **Invert**, **Similar** and **Whole net** stand beside the filter and follow it. **Similar** adds everything like the selected objects, such as all parts of the same value and footprint. **Board edges** selects the edge of the board and its cut-outs, which **Select all** leaves out.
- Click the same spot again to reach an object underneath.
- **H** highlights a net, **G** and **U** change the PCB grid and units, **M** measures on the PCB, and **F2** lists all shortcuts.
- The built-in footprints are generic. Compare them with the datasheet of the part you will buy.
