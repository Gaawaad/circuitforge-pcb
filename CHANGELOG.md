# Changelog

## 3.20.1

The program no longer stops while detailed 3D models arrive, for example when the assistant is opened above the 3D view.

- Each model that arrived made the program paint the whole board again, and nothing else ran meanwhile. Now the board is painted only when something on it changed
- Large model files are converted by a second copy of the program in the background, once; their triangles are kept beside the file. The search for fitting models runs beside the window too
- The face of the assistant is drawn again only when it blinks, not seven times a second

## 3.20.0

A realistic 3D view. **Realistic** and **Fast** are beside **Appearance**, which opens the options.

- **Real materials:** metal pins and pads shine, plastic is matt and the solder mask is glossy. Metal is known by its colour, because that is all that model files have
- **Light:** soft shadows of the parts on the board, reflections of a bright room, smooth round surfaces, and four backgrounds besides that of the theme
- **Detailed models when they fit:** parts with a typical body get the model of KiCad's library that has the same pads and the same kind of name. This needs your consent to fetch models, once for the whole program. They are saved with the project, **Undo** in the panel takes them back, and a typical body that you choose yourself stays
- **Board colours and pads:** the colour of the solder mask can be changed here too, and bare pads are gold or tin. The finish is only for the picture; the production files do not mention it
- **Smooth turning:** the board turns, moves and zooms to the next view instead of jumping. Can be switched off
- **Axes:** X, Y and Z at the lower left. Can be switched off
- Until a model is fetched, a part shows its typical body instead of a box when the two are about equally large

With software rendering the view starts as Fast. CircuitForge 3.19 and older open projects with tin pads and show them in gold.

## 3.19.0

Every part in the 3D view can be edited by itself.

- **One part or all of them.** When several parts have the same footprint, a click on one in the 3D view changes only that one: its shape, its place and its angle. **Change** in the panel shows which part it is, and has all parts with this footprint to choose from, each by itself or all together. A click on a row of the list selects them all, as before
- **Use for all** gives the shape of one part to the others with its footprint. **Same as the others** takes its own shape away again
- **Saved and exported.** The project keeps these shapes, a copy of a part takes its shape along, and the checks for touching and too tall parts use it. KiCad projects keep them in both directions
- **The 3D view is there from the start**, as a tab beside the schematic and the PCB. If you close the tab, it stays closed the next time too, until you open it with Ctrl+3

Only shapes that all parts with a footprint share are remembered for other projects. CircuitForge 3.18 and older open such a project, but show the shared shape for every part.

## 3.18.1

- **Every library part can be chosen.** When you pick another part for one that was read, the window shows a list of the pins: what each is connected to, and which pin of the new part it becomes. The program fills in what it can tell, and you choose the rest. Before, **Use this part** stayed grey when the pins had other names
- **Change part** in the draft of a picture works for all parts, not only for unknown ones. In the schematic, right-click any part and choose **Use another library part**
- A part number that lost its first character in a picture, such as 4LS47, is recognised, and a DIP switch gets as many switches as its name says
- **The Library panel can be adjusted.** Drag the handle between the list and the picture, down to the end to hide the picture. The program remembers it. The lines between the panels are wider, so they are easier to grab, and the names of the buttons are not cut off any more

## 3.18.0

Circuits that the program reads are made of library parts, which are easy to edit.

- **Proteus projects** open with CircuitForge's own parts instead of copies of the Proteus drawings: resistors, 74LS47, 7-segment displays, DIP switches, terminal blocks and many more. Connections, references, values and the footprints on the PCB stay as they were. A part whose match is not certain keeps its drawing, and the import report lists it
- **Circuits from pictures, PDF files and descriptions** get the same parts. A part number such as 74LS47 becomes the real part with its pin names
- **Missing parts are searched.** When the library lacks a part, the program recommends similar ones from its library and its collection of more than 22,000 parts. If none fits, links open a search on websites where you can download the part. Import it with **Library > Import parts**
- **Schematic > Use library parts** does the same for a circuit that is open already. You see every exchange first, can choose another part, and Ctrl+Z takes it back
- **The assistant** can do this too: "rebuild it with our library". When you ask for a circuit, it drafts one instead of stopping at a part that it does not know
- New basic parts: 7-segment displays, DIP switches, relay, fuse, lamp, speaker, thermistor, bridge rectifier, optocoupler and others

Check the pins of a display or relay against its datasheet before you order a board, because makers number them differently.

## 3.17.0

Problems sorted by priority, and repairs that do not give up so early.

- **Priorities.** The Messages panel divides the problems into **Critical**, **High**, **Medium** and **Low**, with the number of each. Click the arrow of a group to close it. Point at its name to read what it means. When you change the severity of a rule, its priority follows. Reports show the priority too
- **Overlapping parts are moved apart.** When the pads of two parts on the same net lay on each other, such as a capacitor on a pin of a chip, **Fix** moved the part but did not join the pads with a trace. That left an open connection, so the repair was refused. Now the trace is drawn
- **Force fix** for what **Fix** cannot solve. It may move other parts, draw their traces again, and as the last resort make the board larger on one side. After **Fix all**, **Force repair** does this for everything that is left. You see every change before it is made, and Ctrl+Z takes it back

Problems that moving things cannot solve, such as a part that is too tall, still need a decision from you, and say so.

## 3.16.0

Traces that you draw go around obstacles.

- **Click a pad, move to the other pad, click.** The trace finds its way around pads, traces, vias, holes, cut-outs and the board edge while you move the mouse. It keeps exactly the distance that your design rules ask for and turns the way **Corners** says
- Over copper of another net, the trace stops beside it instead of running across
- **V** puts the via at the closest place where it fits
- When there is no way on the layer, the trace is red and says so. Change the layer with **V**, or click a corner somewhere else
- **Shift+X** or the new button beside **Corners** turns this off. Traces then run where you point, with a warning as before

Other traces stay where they are; they are not pushed aside. Differential pairs do not go around obstacles yet.

## 3.14.1

- **Compare as many 3D shapes as you want**, from 1 to 16. Set the number in **Search 3D shapes**, below the list. The program remembers it. The shapes are arranged in columns that suit the window, and scroll when there is not enough room

## 3.14.0

Noise, fast signals and parts on both sides in the recommendations.

- **Noise.** Switching supplies, their coils, motor drivers, motors and relays keep 10 mm away from sensitive parts such as crystals, microphones and amplifiers, where the board has room for it. Two parts that share a signal stay together
- **Fast signals.** USB, Ethernet, memory and clock lines get short ways, and their traces are drawn before all others. The reasons say how much shorter they are than now, and which one is the longest
- **Parts on both sides.** One more suggestion puts small surface-mount parts on the bottom and looks for the smallest board that works. It says how much smaller the board gets, and recommends it only when that is at least 20% (3% when your goal is the smallest board), because assembling both sides costs more
- **Correct the guesses** on the new **Signals** tab: which parts make noise, which are sensitive, and which nets are fast
- The goal **Best signals** counts noise and fast signals most

Distances and lengths are rules of thumb, not a simulation. Connectors, lights, hot and noisy parts and everything you lock stay on the top. Results that 3.13 kept can still be opened.

## 3.13.1

- **Zoom to selected** in the 3D view works in the Windows download. In 3.13.0 it stopped with an error there, as in 3.12.1

## 3.13.0

Recommendations for the whole board: placement, size, shape and copper layers.

- **Results are kept.** Open **Recommend placements** again and everything is still there, also after you restart the program. Nothing is worked out anew until you press **Suggest again**
- **It works in the background.** Close the window and go on with your board. The bar at the bottom shows the progress and says when the results are ready
- **Sizes and shapes.** Next to placements on your present board, it suggests a smaller or larger one of the same shape, and rectangular, square, long and round boards, or your board with empty corners cut away. It names the best, and also the best one if your board has to stay as it is
- **Copper layers.** It tries 2, 4 and, when they help, 6 layers, recommends a number, and shows which groups of nets belong on each layer: ground, supplies, fast signals, sensitive inputs and the rest. You can choose the number yourself, and every suggestion follows it
- **Your goal.** Choose the smallest board, the lowest cost, the easiest to solder or the best signals
- **Heat and strong currents.** Hot parts keep away from parts that heat can harm, and surface-mount ones get a copper area. Type the current of a net, and its traces get the width it needs
- **Keep what must stay.** Lock connectors, holes or any other part, or the size of the board. Everything else is arranged around them

Heat is estimated with simple rules, not simulated, so check the datasheets of hot parts. A simple board takes about a minute, a dense one up to ten. When a finished board is too dense to be routed again by the program, it says so and advises you to keep it.

## 3.12.2

- **Zoom to selected** works in the Windows download too. In 3.12.1 it stopped with an error there

## 3.12.1

Select parts in the 3D view and bring their models into place.

- **Click a part in the 3D view** and its package is highlighted in the list. Select a package in the list and its parts are highlighted on the board. Parts that are hidden behind something shine through
- **The same selection everywhere.** What you select in 3D is also selected in the PCB and the schematic, and the other way round
- **Clear selection** takes the highlight away. So does the **Esc** key, or a click beside the board
- **A small picture at the bottom right** shows only the selected part on its pads. It turns together with the board
- **Move a model with buttons.** Arrows move it in the direction you see, by the step you choose. Others turn it, lift it, lower it or tip it over. **Undo** takes back the last change
- **Align to pads** puts a model back in the best place in one press. **On the board** lets it touch the board
- **Zoom to selected** is a checkbox that brings the selected part close and makes the others see-through
- **A warning when parts touch** or are too tall for the height you allow. It names the parts and marks them red on the board, and a click on a line shows the place

The check for touching parts compares the boxes around the models, so parts with a round or slanted shape can be reported although a little air is left between them.

## 3.12.0

Find, compare and remember the 3D shapes of packages.

- **Packages from other programs have their shape again.** Parts such as `C_0402 (KiCad)` or `D_SOD-123 (KiCad)` said "No shape" in the 3D view, because an import had changed their names. Projects you already have show them without any change. Small parts that another program draws upright get a body that lies on their pads
- **Search 3D shapes** in the 3D view looks for the selected package among more than 7,000 models of KiCad's library. It starts with the name of the package. With an empty line it lists everything for the same pads, which helps when the name is unknown
- **The shape goes where it belongs.** The program turns and moves it so that its pads lie on yours
- **Compare up to four shapes** beside each other, on the pads of your own footprint, with their sizes and how well the pads match. The best match comes first
- **Your choice is remembered.** The same package gets the same shape in your other projects when you open the 3D view there. This works for model files of your own too, and for how you moved or turned them. **Use typical body** forgets a choice, and a checkbox turns remembering off

A package in the list of the 3D view also stays selected now while the Ctrl key is held.

Models are still only fetched from gitlab.com when you ask for it or have allowed it.

## 3.11.0

Export to KiCad, and a clearer view of one layer at a time.

- **File > Export to KiCad** writes the schematic and the PCB as a KiCad project, which KiCad 7 and newer open. Sheets, connections, symbols, footprints, traces, vias, filled copper areas, inner layers, cut-outs, texts, 3D models, net classes and limits come along
- **Nothing is written over.** The project goes into a new folder, and your CircuitForge project stays as it is. A report says what is different in KiCad
- **Names fit together.** Board and schematic belong to each other in KiCad too, and its check for differences between the two finds none
- All 16 examples were read with KiCad 7, 9 and 10 and have the same connections there. The rule checks of KiCad 9 and 10 find no errors in them
- **Dim the other layers** with the new button beside the layer, with **Ctrl+H**, or in the Layers panel. Only the layer you work on stays clear, and the others are faint behind it

KiCad's lettering looks a little different on the silkscreen. Groups of equal length, accepted violations and settings of the simulation have no place in KiCad's files or are left out.

## 3.10.0

Schematics with several sheets, so that a large design can be read one part at a time.

- **Tabs below the schematic**, one for each sheet. **+** adds one, a double-click renames it, and dragging puts it elsewhere. **Ctrl+Page Down** and **Ctrl+Page Up** go through them. Everything is also in **Schematic > Sheets**
- **Names join the sheets.** Labels and power symbols with the same name are one net on all sheets. A small arrow beside a label shows the numbers of the sheets where the net goes on, and a right-click takes you there
- **Move parts to another sheet**: select them, right-click and choose **Move to sheet**. Wires between them go along. Where the move cuts a wire, labels with the name of the net join both ends, so no connection is lost. One **Ctrl+Z** takes it all back
- The rules check, the bill of materials, the simulation and **Update PCB** see all sheets as one circuit. A click on a message, or on a part of the board, opens the right sheet
- **File > Save schematic as PDF** writes one page for each sheet
- **Projects from KiCad, Altium and Proteus keep their sheets**, with their names, instead of one large page
- A circuit that is made from a document can go on a sheet of its own
- The assistant knows the sheets: "move the power supply to a new sheet"
- The STM32 board with Ethernet is now drawn on four sheets: power and USB, processor, Ethernet, and card and connectors. Its board is the same
- A long project title no longer leaves the title block

The sheets lie side by side. A sheet inside another one, or one circuit that is used several times, is not possible yet.

Projects saved with this version cannot be opened with older ones.

## 3.9.0

Five advanced examples with more than two copper layers, under **File > Open an example**.

- **12 V to 5 V converter for 3 A**, 4 layers, with a simulation. Press **F9** to see it start and take a jump of the load
- **Quiet stepper motor driver** with a TMC2209, 4 layers
- **RP2040 board** with USB-C and 16 MB of memory, 4 layers
- **ESP32 Wi-Fi board** with USB-C and automatic reset, 4 layers
- **STM32 board** with Ethernet, microSD and USB-C, 6 layers. USB and the network lines are differential pairs
- A large schematic gets a larger sheet by itself, from A4 up to A0
- All of them pass both rule checks. None has been built as real hardware yet, so check one against the datasheets before you order it
- New pictures of these boards on the project page

## 3.8.0

Several placements of the whole board to choose from, with a recommendation.

- **Board > Recommend placements** works out up to five ways to place the parts: from input to output, with the supply on its own side, with all connectors on one side, with connectors at any edge for short connections, and with the connectors where they are now
- **Connectors move too.** The program finds out which ones are inputs, outputs, supplies and controls, from their names and from the circuit behind them. It puts them at the edge with the opening outwards, on boards of any shape: round, L-shaped, tall, or with cut-outs
- **A recommendation with its reasons.** With **Draw the traces too**, every placement gets its traces at once. All are compared with the board as it is now: length of the connections, vias, distance between input and output, connectors at the edge, and capacitors beside their supply pins. When your board is as good already, it says so
- **You decide.** Correct what a connector is for, or choose its side because of your housing, and let it suggest again. Nothing changes before you press **Use this placement**, and **Ctrl+Z** takes it back
- Mounting holes, rows of lights and connectors that reach over the edge stay where they are
- The assistant can do it too: "arrange the parts with all connectors on one side"
- **Arrange parts** is still in the **Board** menu, for the selected parts or for all without the connectors. Its button in the toolbar now opens the new window
- Searches for places are faster on large and on round boards

## 3.7.0

Text of your own on the top and bottom silkscreen.

- **Board > Text on the silkscreen** (**T**), then click where the text should be and type it. The board shows it while you type. **Enter** finishes, **Shift+Enter** starts a new line
- **Change its type**: six fonts (Sans, Sans bold, Serif, Serif italic, Script and Plain capitals), with the height, line width and rotation that you want
- **Change its layer**: press **F**, right-click and choose **Move to bottom silkscreen**, or use **Layer** in the Properties panel. Text on the bottom is mirrored, so that it reads well on the finished board
- **Double-click** a text to edit it. Select several to change their font, size or layer at once
- Texts are in the Gerber files, the 3D view and the assembly drawing. The selection filter and the Project panel list them too
- The design rules report text that is too close to a pad, on top of other markings or past the board edge, and **Fix** moves it to the closest free place
- The assistant can write, change and remove texts: "write Rev 2 on the bottom"

Projects saved with this version cannot be opened with older ones.

## 3.6.1

Board edges are as easy to select as everything else.

- **Board edges** in the bar below the board selects the edge of the board and all cut-outs with one click, whatever the filter says. It is in the **Board** menu too
- The filter has a choice **Board edges only**, and its button **Outline** is now called **Edges**
- **Select all** still leaves out the edge of the board, so that moving or deleting everything does not take the board along. When only edges are chosen in the filter, it selects them

## 3.6.0

Differential pairs, for fast signals such as USB, Ethernet and HDMI.

- **Pairs panel.** **Find** makes pairs of nets whose names belong together, such as USB_D+ and USB_D-. You can also right-click two selected traces and choose **Make a differential pair**
- **Width from impedance.** Choose 90 Ω for USB or 100 Ω for Ethernet, and **Work out width** finds the trace width for the layers of your board
- **Route pair** (**D**) draws both traces together, with the same gap around corners and through vias. Start on a pad of one net and click a pad at the other end
- The panel shows how long both traces are and the impedance that they reach. **Match** adds waves to the shorter one
- Three new design rules report a pair whose traces differ in length, run apart for too long, or miss the impedance. **Fix** can repair the length
- **Board > Copper layers** has the distance to the next layer and its dielectric constant. **Usual distances** fills in common values. Ask your board maker for the ones they use
- A new calculator, **Impedance**, for a trace or a pair over a plane or between two
- The assistant can make pairs and set their impedance
- On boards with 4 and more layers, the length through a via now uses these distances instead of equal ones, so the lengths of some groups change a little

Projects saved with this version cannot be opened with older ones.

## 3.5.0

Thousands of parts to search, each with its symbol, footprint and 3D model.

- **Library > Find parts** (**Ctrl+L**) searches 22,445 parts and 15,234 footprints while you type, by name or by purpose, such as `lm358`, `buck converter` or `usb c`. The parts come with the program, so searching needs no internet connection
- One window shows the symbol, the footprint and the part in 3D. The footprints on offer have a pad for every pin of the symbol. **Other footprints** searches all that fit
- **Place in schematic** puts the part on the sheet with its footprint and the address of its datasheet, and it reaches the PCB as usual. **Place on board** does the same for a footprint alone. **Add to my library** keeps a part for all projects
- **3D models** are fetched one by one from KiCad's library on gitlab.com, because all of them take 3.4 GB. The program asks before the first one, and sends only the name of the file. Until a model is there, the 3D view shows a box of the right size, and the checks for height and collisions use that size. **Get 3D models** in the 3D view fetches those that a board lacks
- **Library > Import parts** reads parts for KiCad that you downloaded from a website: symbol, footprint and 3D model from one ZIP file, or single `.kicad_sym` and `.kicad_mod` files
- The list of footprints in the Properties panel ends with **Find another footprint**
- KiCad projects use the collection for footprints and 3D models that are not on this computer
- The parts come from the [KiCad libraries](https://www.kicad.org/libraries/license/) 10.0.9 under CC BY-SA 4.0. Your own designs are free of that licence

## 3.4.0

The board edge can follow the parts.

- **Board > Board edge and cut-outs > Fit board to the parts** makes the board as small as its parts and traces allow, and cuts away empty areas along the sides. It shows the board before and after, with the area that is saved
- You choose the distance to the parts, the corner radius and the smallest area worth cutting away. The board stays in one piece without narrow bridges
- Parts, traces and cut-outs stay where they are. A connector that reaches over the edge on purpose keeps its edge, and copper zones that covered the whole board get its new shape
- The assistant can do it too: "fit the board to the components"

## 3.3.1

Quicker filtering and selecting on the PCB, in the bar below the board.

- **All on** and **All off** switch every kind of the selection filter at once. After **All off**, click the kinds that you want
- **Ctrl+click** a kind or a side to choose only this one, and once more for all of them
- On boards with inner copper, a list chooses a single layer, such as Inner copper 2
- New buttons in the bar: **Select all**, **Unselect all** (**Ctrl+Shift+A**), **Invert**, **Similar** and **Whole net**. **Similar** adds parts of the same value and footprint, traces of the same width and layer, vias of the same size, and zones of the same net and layer
- **Unselect all** and **Invert selection** are in the **Edit** menu too, and also work in the schematic

## 3.3.0

A new look for the chat with the assistant.

- **The chat is a rounded window above the design.** Move it by its head, and drag its edges to change its size. One button pins it to the side like the other panels. Its place is remembered
- **A small chip** in the corner of the design opens the chat. It looks around while the assistant works, so you can close the chat meanwhile. **Assistant > Show the character on the design** hides it
- Your messages and the answers are bubbles. Each step of a task is a card with what was done and why, and a click shows its result
- Below an answer: whether it was written on this computer or online, by which service and model, how long it took, and **What was used**
- **Copy**, **Read aloud**, **Ask again**, and thumbs up or down. The assistant hears with your next question what you thought of the answer
- **Earlier chats** can be opened again, searched and deleted. They are stored on your computer only, and a switch in their list turns that off
- **Speak instead of typing.** Groq, Mistral or Google Gemini writes down what you say, and the text waits in the message until you send it. You are asked before the first recording goes out
- Reading aloud uses a voice of your computer and sends nothing

## 3.2.2

The window fits the screen again when you go from the schematic to the PCB and back.

- With many panels open, the PCB asked for more height than many screens have. The window then became larger than the screen, and its lowest rows were hidden behind the taskbar. Panels now become as low as the screen needs, and scroll when their buttons have no room
- Every panel has the size again that you gave it when you come back from the other view, the 3D view or the production files. Before, some became a little lower or higher with every change

## 3.2.1

Find a part on the other side.

- Right-click a part on the PCB and choose **Show in schematic**, or a part in the schematic and choose **Show in PCB**. **Ctrl+Shift+P** does the same in both directions. The view goes to the part and dims everything else until you click, edit or press **Esc**
- It works for several selected parts at once, and names those that are on one side only

## 3.2.0

Board edges that are easy to draw, with rounded corners and cut-outs.

- **Drag the board into shape.** Select the board edge and drag a square handle to move a corner or a whole side, or a round handle to round all corners at once. Hold **Shift** to round only one. The Properties panel takes the same as numbers: width, height, corner radius, and X, Y and radius of every corner
- **Board > Board edge and cut-outs > Board size and corners** makes the board from typed numbers, as a rectangle or a circle. **Fit around the parts** finds the size by itself. New projects ask for a corner radius too
- **Cut-outs**: rectangles (**Shift+B**), circles, slots with round ends and any other shape. They can be moved, turned, copied, resized and rounded like everything else
- Copper zones, **Route missing connections**, **Arrange parts** and the repairs keep away from cut-outs and rounded corners. The design rules check reports copper, parts and print that reach into a cut-out, and cut-outs that cannot be made
- The Gerber board outline, the drawings, the board pictures and the 3D view show every cut-out and curve
- **Altium, KiCad and Proteus projects bring their cut-outs along.** Until now these were left out. Rounded corners, circles and slots of these programs become shapes whose size and radius can be changed
- The assistant can round the corners of the board, and add and remove cut-outs
- A right-click on a corner offers to round it, also where the curve is far from the corner
- Projects are saved in a new format (9). Older projects open as before; older versions of CircuitForge cannot open new ones

## 3.1.0

Boards with 4 and more copper layers.

- **Board > Copper layers** sets how many copper layers a board has, from 2 to 32, and gives the inner ones names such as GND. Layers can change places, and their copper goes with them. Before copper is deleted with its layer, the window says what is on it, and **Ctrl+Z** brings it back
- **Route on inner layers.** Choose the layer in the toolbar or in the Layers panel, also in the middle of a trace, which places a via. **V** changes to the layer you worked on before. **Shift+PgDown** and **Shift+PgUp** go one layer down or up
- **Planes.** Work on an inner layer and choose **Cover the board with a copper zone**. Vias and pins of its net join it, and all others keep their distance
- **Route missing connections** and **Fix** use free inner layers, bring pads to a plane of their net with a via, and never draw traces through the plane of another net
- The Layers panel shows inner layers in colours of their own. Right-click one and choose **Show no other copper** to see it alone. The selection filter can choose inner copper too
- All checks, the connection lines and the copper zones work on every layer
- Production files hold one Gerber file for each inner layer, in the names of KiCad or Protel, and the drill files say how many layers the holes go through. Comparing Gerber files with the board covers inner layers
- **Imports keep inner layers** from Altium, KiCad and Proteus, with their traces, areas and names. Internal planes of Altium become copper zones, also divided ones
- The assistant knows the layers of the board, and does not mistake a layer that is missing for all of them
- Vias go through the whole board. Blind and buried vias of an imported board become normal ones, and the report counts them
- Projects are saved in a new format (8). Older projects open as before; older versions of CircuitForge cannot open new ones

## 3.0.0

Draw your own parts and keep them in your own library.

- **Footprint editor**: place and move pads, draw the printed outline, and set size, shape, hole, number and position by typing. Start from an empty sheet, from a common package whose dimensions you copy from the datasheet, or from a copy of another footprint
- **Symbol editor**: place pins, draw the body, and give each pin its number, name and type, also in a table. **New symbol** can draw one for you from a list of pins such as `1 VCC power`
- **My parts** in the Library panel holds what you drew. It is there in every project, in the search, for the assistant, and in the list of footprints of a symbol
- Built-in parts stay as they are. **Edit** opens a copy under a new name
- Both editors list problems while you draw, such as pads that touch, two pins with one number, or a missing body. Undo, repeat, rotate and mirror work as in the design
- When you change a part that the open design uses, the program asks whether to update it there. It names the wires whose connections changed, and **Ctrl+Z** takes the update back
- A project keeps a copy of the parts it uses, so it opens on other computers and stays as it is when you change or delete a part in your library
- **Library** menu: new symbol, new footprint, edit the selected part (**Ctrl+Shift+L**), import and export. Importing adds parts and never replaces yours

## 2.11.0

The assistant learns from what you do with its proposals.

- **It notices what became of every proposal**: what you applied, left out, undid, or corrected by hand later. When you correct the same thing twice, such as the footprint of resistors, it keeps to your choice from then on. After the first time it offers to make it a rule at once
- It learns footprints for each kind of part, widths of ground, supply and signal traces, sizes of vias, clearance and layer of zones, and where names are printed
- Kinds of changes that you seldom keep are proposed less, and mistakes that a model made more than once are named to it before it answers. When you change your habits, it follows
- **Assistant > What the assistant remembers** shows what was learned and why. Each entry can be switched off or deleted, and learning can be switched off as a whole. The chat says when something new was learned
- What was learned holds for all projects and all AI services. It stays on your computer until you ask something, and names no part, net or project
- Within a conversation, the assistant also hears when you undo or correct its last changes later

## 2.10.1

Better widths and angles for the traces that the program draws.

- **Fix**, **Fix all**, **Route missing connections** and the assistant choose a width that suits each net. A width that you set for a net or its class comes first, then the width that the net has already. Without either, supplies and ground such as GND, VCC or +5V get 0.5 mm, and signals 0.25 mm. The preview names the widths
- A trace is narrower next to a pad that is smaller than itself. Where a wide supply trace does not fit all the way, it is wide wherever there is room
- **Traces run at 45° steps.** Pieces at odd angles near pads are gone, and corners of 90° or sharper are cut off. Only where a connection would not fit otherwise does a piece keep another angle
- Fixing a trace that is too thin first tries the width that suits the net, and then the least that the rules allow. A net that is routed again keeps its width
- **Tidy traces** also replaces odd angles and sharp corners of existing traces
- The assistant can widen thin supply traces without being told a width, and traces that it draws turn at 45°

## 2.10.0

Traces that belong together get the same length.

- **Groups of equal length**: select the traces of a data bus or of another set of signals, right-click and choose **Equal length > New group**, or use the new **Lengths** panel. It shows how long the traces of every net are, and how much is missing
- **Match lengths** adds waves to the shorter traces until all are as long as the longest one, or as long as you say. The waves have 45° corners, keep every distance of the design rules and are shown before anything changes. Where there is no room, it says how much is missing
- **Remove waves** draws the traces straight again. Matching once more replaces the old waves, so they do not pile up
- A new design rule reports traces of a group that are not equally long, and **Fix all** repairs them
- The length runs along the middle of the traces from pad to pad and includes the way through vias. On a net with more than two pads, the two that are farthest from each other count
- Projects are saved in file format 7. Older projects still open

## 2.8.0

Brings more examples to start from.

- **Ten more example circuits**, each with schematic, routed board and a simulation where it fits: two-LED flasher, 5 V and 3.3 V power supply, automatic night light, motor speed control, LED chaser, microphone preamplifier, LM386 audio amplifier, 1 kHz low-pass filter, 3.3 V to 5 V level shifter, and an Arduino-compatible board
- **File > Open an example** and the start screen show all examples with their schematic, board and a short explanation before you open one

## 2.7.0

The assistant works through a task in several steps, and remembers your corrections.

- **Work on it in steps**: give the assistant a goal, such as "make the LED blink at 2 Hz and check it with a simulation". It makes a plan, uses the calculators and the simulation, tries changes on a copy, looks at what the rule checks say, and goes on until it is done. The chat shows the plan and the result of every step. Type the task and choose the button, or press **Ctrl+Enter**. Messages that plainly ask for it, with words such as "and simulate", start it by themselves
- **Nothing changes before you agree.** At the end the usual preview shows all changes together. You pick the ones you want, and **Ctrl+Z** takes them back
- Numbers in the steps come from the program's own calculators and from ngspice, not from the AI model
- When it needs to know something, it asks, and goes on with your answer. **Stop** ends it at any time and offers what was tried so far. When a service is at its limit, you can go on later
- **It remembers your corrections.** Write "Remember: use 0805 resistors", or accept a rule that it suggests after you correct it. **Assistant > What the assistant remembers** shows the list, to change and delete. The rules hold for all projects and go along with every question
- The assistant learns within a conversation which of its proposals you applied and which you left out
- AI settings has an own order of services for tasks in steps, under **Routing**

## 2.6.0

Drafts circuits from documents.

- **Circuit from a document or picture** in the **Assistant** menu (Ctrl+Shift+I) and in the assistant panel. Give it a PDF, a picture, a photo, a Word file, a text, or only your own words, and it drafts a schematic. You can also drop a file on the chat or paste a picture there
- For a long PDF the program suggests the pages that are likely to show the circuit. You choose the pages, and drag over a drawing to send only that part, which is then sharper
- **You check the draft beside its source** before anything is added. It lists every part and connection with the place where it was found, what could not be read, what the assistant chose by itself, and what the rule checks say. Entries that it is not sure about are marked. Values and connections can be changed, parts left out, and the assistant can be told what to correct
- The program draws the schematic itself from the list of connections and compares the drawing with the list. The draft goes beside what is on the sheet already, and Ctrl+Z takes it back
- Parts that are not in the library get a symbol with the pins from the document
- Before documents go to a service on the internet, a window shows the pictures and the text exactly as they are sent. This is asked apart from design data, and nothing of the design goes along
- AI settings has a third model for each service, **Pictures**. When a model cannot see pictures, the assistant says so, and goes on with another one or with the text of the pages

## 2.5.2

Chooses what a selection takes, and lets the chat edit the design.

- **Selection filter for the PCB**, in a bar below the board and in the **Board** and right-click menus: select only components, traces, vias, zones, the top copper or the bottom copper, or switch each kind and side by itself. It applies to clicks, selection boxes, **Select all** and **Select whole net**, and narrows what is selected already. With **Everything** the whole selection comes back
- Panels and toolbars start in their default places once, because there is a new bar
- **The assistant carries out what you ask for in the chat.** It can now also remove and change copper zones, traces and vias, draw traces and zones, change the board outline, add mounting holes, rename parts and nets, change design rules and net classes, set properties and printed names, and tidy the drawing of the schematic. As before, a preview shows the effect and nothing changes until you choose **Apply**
- A request such as "remove the copper zones not connected to GND" works at once and needs no AI service. Zones without a net are removed; those of other nets are kept, and the preview says so
- When you ask for a change, the preview opens by itself. A model that only describes the change is asked once more to propose it, which helps small models on your own computer
- "Delete this" and similar requests mean what is selected
- The connections of a board without a schematic can be changed from the chat too
- Words such as "zones" in an answer are no longer reported as things that are not in the design

## 2.5.0

Opens projects of Altium Designer.

- **Altium projects** open with **File > Import a project**: schematic with all its sheets, symbols and connections, and the board with footprints, pads, traces, vias, copper areas, silkscreen, net classes and limits. Pick the project (`.PrjPcb`), a schematic (`.SchDoc`) or a board (`.PcbDoc`). The Altium files are only read, never changed, and a report lists what was changed, simplified or left out
- Buses, signal harnesses, sheets that are used several times and parts with several drawings are followed, so the connections are the same as in Altium
- **Update PCB** no longer fails when the net of a copper zone is gone from the schematic. The zone stays and follows its copper, like traces and vias do

## 2.4.0

Opens KiCad projects, and Gerber and drill files of any program.

- **KiCad projects** open with **File > Import a project**: schematic with all its sheets, symbols, connections, board, footprints, pads, traces, vias, copper areas, silkscreen, net classes and limits. KiCad 6 to 10 are supported. The KiCad files are only read, never changed, and a report lists what was changed, simplified or left out
- **Gerber and drill files** open in their own tab with **File > Open Gerber and drill files** (Ctrl+7), as single files, folders or ZIP and TAR archives. The program recognises which layer each file is, and you can correct it. Click a place to see what is there
- **Compare with my board** shows on every layer where the files differ from the open board, for example before you order from an older package
- **The 3D view is a tab** beside the schematic and the PCB instead of a window of its own. It can be closed and opened again with Ctrl+3
- Files of about 40 other programs are recognised, by their content where possible. The message says what the file is and which way there is to open it
- The solder mask and paste margins can differ from the presets, because KiCad projects bring their own
- The design rules check allows clearances to be half a micrometre short, because curves are drawn as short lines and rounded
- Projects use format 6. Projects of older versions open as before; version 2.3 cannot open projects saved by 2.4
- **Several AI services at once.** AI settings now has a switch, a key, a test and a choice of models for each service. When one is at its limit, down or has too little room for the request, the assistant goes on with the next one and says so
- New services: Z.ai, Cloudflare Workers AI, Mistral and OpenRouter, besides Groq, Google Gemini, NVIDIA and Ollama
- **Routing** sets the order of the services for questions, explanations, reviews and fixes, and shows the health of each one. It can also ask the healthiest one first
- **Limits are visible while the assistant works**, in the assistant panel and in the status bar: what is left of the requests and tokens, and when a service may be asked again
- You decide which services may get a design. The window that shows the data lists them, with those that may train models with it unticked unless they are asked first. A service of an earlier version stays the only one that is switched on
- **Large boards are quick to work on.** Moving around, zooming, pointing, dragging and routing no longer redraw the whole board for every movement of the mouse
- Zooming out fast on a large board shows the whole board at once, without an empty area around the old picture
- The rule check of a large board runs in the background, so the window does not freeze after an edit or while a project opens. The Messages panel says when a check is still running
- A rule check in the background can no longer stop halfway without an end, which happened rarely after another calculation was stopped
- Copper zones on large boards are filled several times faster, with the same result
- **Fixing no longer blocks the window.** A bar above the list of problems shows what is being worked on, and the list shows for every problem whether it is waiting, being worked on, repaired or not repairable, and why. You can go on editing meanwhile. Repairs that no longer fit your edits are left out
- **Fix all works through every problem in one go**, without a time limit. **Stop** keeps what was found so far. Vias, traces and part names with the same problem are repaired together instead of one by one
- When most vias of a board are smaller than its rules allow, the bar offers to take their sizes as the rules
- Leaving out a repair in the preview no longer works the others out again
- The Nets panel no longer takes seconds to fill on boards with hundreds of nets

## 2.3.0

Calculates circuits, and helps with placement.

- **Simulation** (Ctrl+5, F9) with ngspice, which comes with the Windows program: operating point, DC sweep, AC response and behaviour over time. Everything runs on your own computer
- Probes are set in the schematic (V). Plots have zoom and a marker, and tables show lows, highs, means, frequencies, and the voltage, current and power of every net and part
- Generic models for resistors, capacitors, inductors, diodes, LEDs, transistors, the 555 timer, dual amplifiers and fixed regulators. SPICE models of manufacturers can be added to the project. Every assumption is listed, and a part without a model is never left out silently
- Explanations when a circuit cannot be calculated, with the parts and nets concerned
- New symbols for voltage and current sources, which stay off the PCB
- **Calculators** (Ctrl+6): trace width, voltage drop, vias, heat, voltage divider, LED resistor, RC filter and decoupling, with formulas, assumptions and limits. The decoupling page checks the supply pins of the open design
- **Board > Arrange parts** suggests places for all or selected parts, and **Board > Tidy traces** suggests shorter ways for existing traces. A preview shows the result and its effect on the rule checks first
- The assistant can propose both, and can explain simulation results
- Projects use format 5. Projects of older versions open as before; version 2.2 cannot open projects saved by 2.3

## 2.2.0

Solves reported problems instead of only describing them.

- **Fix** and **Fix all** in the Messages panel look for repairs of what the rule checks report: missing connections are routed, parts that overlap or lie off the board are moved, traces and vias get the required size, short circuits are routed another way, open supply pins are connected, and more. A preview shows the result first, and Ctrl+Z takes it back. No AI service is needed
- Routing of missing connections on both layers, with vias, within all design rules. Existing traces are not moved
- "Solve my issues in the PCB" and similar messages in the assistant do the same. An AI service is only asked about what is left, and its proposals open as a preview
- The assistant can also propose to route nets, connect and disconnect pins, add and remove parts, choose footprints, flip parts and add copper zones. New parts are placed and routed on the PCB as part of the proposal
- When a proposed change does not work or causes an error, the assistant is told once and can correct it before you see it
- The preview shows the schematic too, and counts the problems of both rule checks
- A review names the errors and warnings of the schematic and of the PCB separately
- The assistant waits when a service asks for a short pause, and sends less when a request is too large. Questions take fewer tokens
- Fixed: a reported problem and a part such as D1 could be mixed up in answers of the assistant

## 2.1.0

Opens Proteus 8 projects.

- **File > Import a project** makes a new project from a `.pdsprj` file: schematic, symbols, connections, board edge, parts, pads, traces, vias, copper areas and silkscreen. **File > Open** accepts these files too. The Proteus file is only read, never changed
- A report lists what was changed, simplified or left out. It stays with the project under **File > Import report**
- The connections are compared after every import. Where Proteus lets two wires touch without joining them, labels take the place of the wires
- Of a panel with several copies of one board, the board that belongs to the schematic is used
- Footprints that came with a board are no longer reported as missing from the library
- KiCad, Altium and EAGLE files are recognised by their content, with a message that they cannot be opened yet
- Tested with projects of Proteus 8.6 and 8.13. Simulation models, inner copper layers, cut-outs and pictures are not taken over

## 2.0.0

Adds an optional AI assistant. Everything else works as before without it.

- Assistant panel (Ctrl+4) for questions about the design, explanations of reported problems, and reviews of the schematic and the PCB
- Works with Groq, Google Gemini, NVIDIA (hosted or your own NIM server) and local models through Ollama, using your own account and choice of model
- The data is shown before it goes to a cloud service. A setting forbids sending design data to other computers
- Answers must follow a fixed form. Names that are not in the design are marked, and the rule checks have the last word
- Proposed changes (moving or turning parts, values, trace widths) are shown as a picture with their effect on the rule checks, and are made only when you approve them. Each can be undone
- Keys are kept in the credential storage of the operating system, never in projects, settings or logs
- **Explain** in the Messages panel shows the exact facts of a problem, with or without a service
- The arrangement of panels returns to its default once, to make room for the assistant

## 1.3.0

Adds copper zones, manufacturing files and a 3D view.

- Copper zones with clearance, thermal spokes, priorities and island handling, filled again after every edit. **Board > Cover the board with a copper zone** makes a ground plane in one step
- Export of Gerber X2 and Excellon files, parts list, placement file and PDF drawings, with a review of what is unfinished
- 3D view (Ctrl+3) with typical bodies for every package, STEP and STL models, and a list of parts without a model
- Eight more design rules: zones without a net, filling, connection or enough spokes; colliding bodies, leads that meet a part, parts past the edge, and parts above a height limit
- References are printed on the board, can be moved or hidden, and are part of the silkscreen checks
- The example board has a ground plane
- Project files use format version 4. Older projects open and are upgraded when saved; earlier versions cannot open projects saved by 1.3

## 1.2.1

- Parts and connections drawn in the schematic now appear on the PCB when you open its tab. Names and values changed on the PCB go back to the schematic. Each update can be undone, and **Schematic > Keep the PCB and schematic in step** turns this off
- Parts that are not ready, for example without a footprint, no longer hold up the others
- F8 and the Update PCB button also work while the PCB tab is open. Before, F8 did nothing there

## 1.2.0

Adds the design rules check for the board.

- 22 rules with severity, measured and required values and an explanation: clearances, short circuits, open connections, trace width, vias, drills, annular rings, holes, board edge, outline, overlapping parts and silkscreen
- Limits for the board, for net classes and for single nets; presets for JLCPCB, OSH Park and AISLER, with their sources
- Checks while you edit, or on request with F7; markers on the board that lead to each problem
- Violations can be accepted with a reason, and are reported again if they get worse
- Reports as a web page or CSV table
- New traces and vias take at least the size that the rules of their net ask for, and routing warns where a trace comes too close
- The outline of the 3 mm LED no longer runs over its pads
- Project files use format version 3. Older projects open and are upgraded when saved; earlier versions cannot open projects saved by 1.2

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
