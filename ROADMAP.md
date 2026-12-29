# Roadmap

Each version is finished, tested and usable before the next one starts.

## Version 1.0: basic PCB editor (this version)

Acceptance: a user can create a board, place footprints, assign nets, route copper traces, add vias, save the project, reopen it, and find all geometry and connections preserved.

| Requirement | Status | Checked by |
| --- | --- | --- |
| The whole workflow above | Done | `test_the_version_1_acceptance_workflow`, using mouse and keyboard events |
| Create, open, save, Save As | Done | `test_save_and_reopen_is_lossless`, `test_save_as_and_close_prompt` |
| Autosave and crash recovery | Done | `test_autosave_and_recovery` |
| Zoom, pan, fit, grid, snapping | Done | `test_view_navigation`, `test_select_move_duplicate_delete` |
| Select, move, rotate, duplicate, delete, multi-selection | Done | `test_select_move_duplicate_delete`, `test_window_selection_direction` |
| Undo and redo | Done | `test_random_edits_undo_to_every_earlier_state` |
| Keyboard shortcuts | Done | `test_every_tool_and_menu_action_runs` |
| Coordinates, distance, measuring | Done | `test_measure_tool` |
| Rectangular and polygon outlines | Done | `test_polygon_outline_and_corner_editing` |
| Placement, rotation, through-hole and surface-mount pads | Done | `test_place_rotate_flip_undo`, `test_footprint_is_sound` |
| Two copper layers, traces, widths, vias | Done | `test_route_through_a_via`, `test_units_grid_and_width_controls` |
| Nets, connectivity, unrouted indicators | Done | `test_net_operations`, `test_rats_form_a_spanning_tree` |
| Layer visibility | Done | `test_canvas_draws_the_layers`, `test_hidden_layers_cannot_be_picked` |
| Example library and example project | Done | `test_library_covers_the_requested_categories`, `test_example_is_complete` |
| Windows program (`.exe`) | Done | CI builds it on Windows, runs all tests there and starts it |
| Used by hand on a Windows desktop | Open | |

## Version 1.1: schematic editor (next)

1. Schematic model, symbols and a symbol library, stored in the same project file (format version 2, with the first migration)
2. Schematic workspace: placing, wiring, junctions, labels, power symbols, annotation
3. Symbol-to-footprint assignment with pin mapping
4. Synchronising with the board, showing the differences before applying them
5. Electrical rules check with configurable rules and documented exceptions

## Later versions

| Version | Scope |
| --- | --- |
| 1.2 | Design rules check: clearances, widths, holes, edges, net classes, presets, live checks, exclusions |
| 1.3 | Gerber, drill, BOM and position export; copper zones; 3D view |
| 2.0 | Optional AI assistant: Groq, Gemini, NVIDIA and local Ollama models, with previews before any change |
| 2.1 | Engineering calculators, placement proposals, assisted routing |
| 2.2 | Simulation with ngspice |
| 3.0 | Multilayer boards, differential pairs, library editors, variants, KiCad exchange |

Also planned: configurable shortcuts, project templates and a Windows installer.
