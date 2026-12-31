# Roadmap

Each version is finished, tested and usable before the next one starts.

## Version 1.0: basic PCB editor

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

## Version 1.1: schematic editor

Acceptance: a user can draw a circuit, pass the electrical rules check, send it to the PCB after seeing the differences, save, reopen, change the schematic and update again.

| Requirement | Status | Checked by |
| --- | --- | --- |
| The whole workflow above | Done | `test_the_version_1_1_workflow`, using mouse and keyboard events |
| Symbols, values, references, properties | Done | `test_place_turn_mirror_and_undo`, `test_part_properties` |
| Wires, junctions and crossings | Done | `test_wires_join_at_ends_and_tees_but_not_at_crossings`, `test_drawing_wires` |
| Ground, power and net labels | Done | `test_labels_and_power_symbols_join_by_name`, `test_power_symbols` |
| Automatic annotation | Done | `test_references_and_annotation`, `test_numbering` |
| Symbol-to-footprint assignment | Done | `test_symbol_is_sound`, `test_pin_mapping_reaches_the_board` |
| PCB connectivity from the schematic | Done | `test_new_board_from_schematic` |
| Synchronising, with a preview | Done | `test_update_dialog_explains_problems_and_can_keep_parts`, `test_renamed_net_keeps_its_copper` |
| Electrical rules: unconnected pins, pin conflicts, outputs together, missing power, duplicate references, missing footprints, invalid pin mappings | Done | `test_unconnected_pins`, `test_pin_types`, `test_supply_rules`, `test_part_rules` |
| Configurable rules and documented exceptions | Done | `test_rules_can_be_changed_and_exceptions_are_documented`, `test_rules_dialog` |
| Clicking a violation highlights the objects | Done | `test_clicking_a_violation_highlights_it_and_it_can_be_accepted` |
| Version 1.0 projects still open | Done | `test_version_1_projects_open` |
| Hierarchical sheets | Planned for 3.0 | |

## Version 1.2: design rules check

Acceptance: a user can set limits for the board, for classes and for single nets, sees violations while editing, can click, understand, fix or accept each one, and can save a report. Nothing in it needs AI or a connection.

| Requirement | Status | Checked by |
| --- | --- | --- |
| Clearances and short circuits | Done | `test_clearance_is_exact`, `test_clearance_agrees_with_a_brute_force_search`, `test_short` |
| Unconnected pads and unrouted nets | Done | `test_unconnected_pads`, `test_an_unrouted_board_lists_every_connection` |
| Trace width, via drill, annular ring | Done | `test_trace_width`, `test_via_sizes`, `test_pad_hole_and_ring` |
| Board edge, hole spacing, outlines | Done | `test_edge_clearance_on_a_notched_board`, `test_hole_spacing`, `test_board_outline` |
| Overlapping footprints, silkscreen | Done | `test_overlapping_parts`, `test_silkscreen` |
| Trace and pad geometry conflicts | Done | `test_trace_over_a_mounting_hole`, `test_open_ends`, `test_hole_clearance_to_a_thin_ring` |
| Global rules, net classes, overrides, severity | Done | `test_net_classes_and_overrides`, `test_severity`, `test_rules_dialog` |
| Manufacturer presets | Done for JLCPCB, OSH Park and AISLER | `test_presets_are_complete_and_sourced` |
| Live and full checks | Done | `test_live_check_marks_and_clears`, `test_checking_on_request` |
| Clickable markers, documented exclusions | Done | `test_clicking_accepting_and_restoring`, `test_accepted_violations` |
| Reports | Done | `test_reports`, `test_report` |
| Rule, severity, objects, location, measured and required value, explanation in every issue | Done | `test_every_rule_has_a_test_and_every_issue_is_complete` |
| Valid boards pass | Done | `test_the_example_is_valid`, `test_every_footprint_is_valid_by_itself` |
| Older projects open | Done | `test_older_projects_get_the_generic_rules` |
| Silkscreen of reference texts | Done in 1.3 | `test_lettering` |

## Version 1.3: manufacturing and 3D

Acceptance: a user can fill ground zones, check the board, look at it in 3D, and export a package that independent programs read as the same board.

| Requirement | Status | Checked by |
| --- | --- | --- |
| The whole workflow above | Done | `test_the_version_1_3_workflow` |
| Gerber layers and board outline | Done | `test_gerbv_draws_what_is_on_the_board`, `test_gerbonara_reads_every_layer`, `test_gerber_syntax` |
| Excellon drill files | Done | `test_drill_files_hold_every_hole` |
| Parts list and placement file | Done | `test_the_parts_list_groups_equal_parts`, `test_placement_file_conventions` |
| Assembly drawings and fabrication PDF | Done | `test_documents` |
| ZIP package | Done | `test_exporting_the_example` |
| Units, origin, file names, angle conventions | Done | `test_the_origin_moves_every_file`, `test_angle_corrections` |
| Zones: planes, clearance, thermal relief, islands, refill | Done | `test_random_boards_keep_every_clearance`, `test_thermal_spokes_join_a_pad_and_leave_gaps`, `test_filling_follows_every_edit` |
| 3D view with thickness, mask, copper, silkscreen, parts | Done | `test_board_pictures`, `test_the_picture_shows_the_board_and_parts` |
| Orbit, zoom, pan, top and bottom | Done | `test_camera` |
| STEP models, missing model indicators | Done | `test_step_files_are_read`, `test_unusable_and_missing_models` |
| Board boundary and collision checks | Done, using the box around a model | `test_colliding_parts`, `test_parts_past_the_edge_and_too_tall` |
| A board made from the files | Open | |

## Version 2.0: AI assistant (this version)

Acceptance: a user can connect a service, see what is sent, ask for an explanation or a review, preview a proposed change, apply it and undo it. Without a service, everything else works as before.

| Requirement | Status | Checked by |
| --- | --- | --- |
| The whole workflow above | Done | `test_the_version_2_workflow` |
| Groq, Gemini, NVIDIA, Ollama behind one interface | Done with simulated servers | `test_a_question_reaches_every_service`, `test_lists_of_models` |
| Used with a real account | Open | |
| Settings: service, key, model, test, timeout, usage, local model | Done | `test_settings_are_kept_but_the_key_is_not_written`, `test_settings_problems` |
| Clear messages for limits and failures | Done | `test_failures_are_explained`, `test_failures_are_shown_and_nothing_is_lost` |
| Keys in the operating system's storage, never in files or logs | Done | `test_keys_are_kept_by_the_operating_system`, the start-up check of the Windows build |
| Explain errors | Done | `test_explaining_a_problem_sends_only_what_surrounds_it`, `test_everything_works_without_a_service` |
| Review schematic and layout, chat | Done | `test_the_version_2_workflow`, `test_earlier_questions_are_remembered_until_cleared` |
| Only relevant data, shown before sending, local-only operation | Done | `test_a_selection_brings_its_neighbours_only`, `test_permission_is_asked_for_and_kept_per_project`, `test_local_only` |
| Answers checked against a schema | Done | `test_answers_in_the_wrong_form_are_refused`, `test_text_from_a_model_stays_text` |
| Preview, approval, undo, checks after changes | Done | `test_a_plan_leaves_the_design_alone_and_reports_the_effect`, `test_a_preview_shows_new_problems` |

## Version 2.1: Proteus projects

| Requirement | State | Checked by |
| --- | --- | --- |
| Open a Proteus project as a new project, original untouched | Done | `test_a_proteus_file_opens_as_a_new_unsaved_project`, `test_the_original_file_is_not_changed` |
| Same connections as in Proteus | Done | `test_every_turn_and_mirror_puts_the_pins_on_the_wires`, `test_wires_that_only_touch_stay_apart`; compared for 79 real projects outside this repository |
| Schematic and PCB belong together | Done | `test_board_and_schematic_belong_together` |
| Report of what was changed or left out | Done | `test_what_cannot_be_kept_is_reported` |
| Damaged files do no harm | Done | `test_damaged_files_never_do_more_than_fail_politely`, `test_open_accepts_a_proteus_file_and_a_bad_one_changes_nothing` |
| Versions other than 8.6 and 8.13 | Open | |

## Version 2.2: solving problems

Asked for by the user on 2026-12-31: "the AI assistant recommends but not solves the issues".

| Requirement | State | Checked by |
| --- | --- | --- |
| "Solve my issues in the PCB" does it, with preview, approval and undo | Done | `test_solving_problems_needs_no_service`, `test_repairs_can_be_turned_down` |
| Route missing connections within the design rules | Done | `test_routes_a_whole_board_with_and_without_a_ground_zone`, `test_uses_a_via_where_nets_have_to_cross`, `test_reports_what_cannot_be_routed` |
| Repairs for board and schematic problems, without side effects | Done | `test_broken_boards_are_repaired`, `test_broken_schematics_are_repaired` |
| What needs a decision is left to the user or proposed by the AI service | Done | `test_inputs_without_a_clear_answer_are_left_to_the_user`, `test_the_service_gets_only_what_is_left` |
| Assistant can wire, route, add and remove parts | Done | `test_wiring_and_new_parts_reach_the_board`, `test_every_action_is_described_to_the_model_and_can_be_tried` |
| Proposals that fail are corrected once | Done | `test_unusable_changes_are_sent_back_once` |
| Small limits of free plans | Done | `test_the_limits_of_a_service_are_kept`, `test_a_short_pause_of_the_service_is_waited_for` |

## Later versions

| Version | Scope |
| --- | --- |
| 2.1 | Done: open Proteus 8 projects |
| 2.2 | Done: repairs of reported problems, routing of missing connections, an assistant that wires and adds parts |
| 2.3 (next) | Engineering calculators, and simulation with ngspice |
| 2.4 (proposed) | Open other projects, part 2: recognise files by their content, import KiCad projects, read Gerber and drill files |
| 2.5 (proposed) | Open other projects, part 3: Altium |
| 2.6 (proposed) | Circuits from documents: read datasheets, PDF files, pictures of circuits and notes, and draft a schematic from them |
| 2.7 (proposed) | Assistant as an agent: work through a task in several steps, and learn from corrections |
| 3.0 | Multilayer boards, differential pairs, library editors, variants, KiCad export |
| 3.x (proposed) | Further import formats, one at a time |

The proposed versions come from notes the user added on 2026-12-30. Their place in the order is open: they do not depend on 2.3, except that the agent is more useful once it has calculators and simulation as tools.

### Notes for 2.4 and 2.5: files of other programs

The user has projects in Proteus, Altium Designer and KiCad, so these come first. Proteus was done first, as the user asked. [docs/file-formats.md](docs/file-formats.md) holds the full list of formats, with what can be expected of each.

- **Recognising** looks at the content, not only at the name. `.brd`, `.sch`, `.pcb`, `.prj` and `.lib` are used by many programs.
- **Importing** creates a new CircuitForge project and a report of everything that was changed, simplified or left out. The original file is never written to.
- **Gerber and drill files** (CircuitForge writes them since 1.3) open as a picture of each layer to compare with the design. They hold shapes, not parts, so a board rebuilt from them is a guess and is marked as one.
- Boards with more than two copper layers can be shown but not edited before 3.0.

### Notes for 2.6 and 2.7: documents and an agent

> we need ability to read and understand the documents and images and the notes and implement the circuits

> ability to improve itself, learn something, act as an agent

- **Circuits from documents.** The user adds a PDF, a picture or a note. The assistant lists the parts and connections it found, says where each one comes from, and marks what it could not read. The draft is checked by the electrical rules and shown as a preview. Needs: pictures and files in `ai.providers.Message`, a model that accepts them, and changes that add symbols and wires in `ai.proposals`.
- **Agent.** The assistant plans a task, uses the program's own tools (rule checks, calculators, placement, routing, simulation), looks at the results and goes on. "Learning" means a list of preferences and corrections that the user can read, change and delete. It does not mean that the program changes its own code.
- The rules of 2.0 stay: the rule checks have the last word, every change to the design is shown first and needs approval, and the user sees what is sent.

Also planned: configurable shortcuts, project templates and a Windows installer.
