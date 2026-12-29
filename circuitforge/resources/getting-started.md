# Getting started

This guide makes a tiny board with an LED, a resistor and a connector. It takes about ten minutes. To look around first, choose **File > Open example board**.

## 1. Create a project

Choose **File > New project**. Give it a name, a folder and a board size, for example 40 x 30 mm. The board outline appears on the canvas.

To draw the outline yourself, press **B** for a rectangle or **P** for any other shape. With **P**, click each corner and then click the first corner again.

## 2. Move around

- Turn the mouse wheel to zoom.
- Drag with the right or middle button to pan.
- Press **Home** to fit the board.
- Press **G** for the next grid size and **U** to switch between mm and mil.

## 3. Place the parts

Press **A** and type part of a footprint name in the Library panel. Place these three:

1. `R_0805`
2. `LED_0805`
3. `PinHeader_1x02`

Select one, press **Enter** or choose **Place on board**, then click on the board. **R** rotates and **F** moves the part to the other side. **Esc** stops placing.

Click a part to select it, and drag to move it. The Properties panel shows its reference, value and position, and lets you type exact numbers.

## 4. Connect the pads

A net is a group of pads that must be joined by copper. Press **C**, then click two pads that belong together:

1. Connector pad 1 and resistor pad 1
2. Resistor pad 2 and LED pad 2 (the anode)
3. LED pad 1 (the cathode) and connector pad 2

Thin lines show what still needs routing. To give a net a proper name such as `VCC` or `GND`, select it in the Nets panel and choose **Rename**. You can also set nets pad by pad in the Properties panel.

## 5. Route the traces

Pick a trace width in the toolbar and press **X**.

1. Click a pad to start. Pads on the same net are circled.
2. Click to add corners.
3. Click the destination pad to finish.

While routing:

- **/** swaps the corner to the other side.
- **V** drops a via and continues on the other copper layer.
- **W** changes the trace width.
- **Backspace** goes back one step.
- **Enter** ends the trace where it is, and **Esc** cancels it.

A trace turns red where it would touch copper of another net, and it cannot be placed there. The spacing between traces is not checked in this version, so leave a sensible gap yourself.

## 6. Check and save

The Messages panel lists what is left to do. Click a line to see the place on the board. When nothing is unrouted, press **Ctrl+S**.

The previous save is kept next to the project as a `.bak` file. If the application or computer stops unexpectedly, you are offered your unsaved work the next time you start.

## Good to know

- Traces attached to a part follow it when it moves. Turn this off under **Edit > Traces follow moved parts**.
- Drag a selection box to the right to select what is fully inside it, or to the left to select everything it touches.
- Click the same spot again to reach an object underneath.
- **H** highlights a net, **M** measures a distance, and **F2** lists all shortcuts.
- The library footprints are generic. Compare them with the datasheet of the part you will buy.
- This version does not export manufacturing files yet.
