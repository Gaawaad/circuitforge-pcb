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
| Several sheets | Done in 3.10 | `test_places_join_on_one_sheet_only_and_names_on_all` |
| Sheets inside other sheets, and sheets that are used several times | Open | |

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

## Version 2.0: AI assistant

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

## Version 2.3: calculators and simulation

Acceptance: a user can calculate a circuit with ngspice, see curves and values at probes, understand a failure, use the calculators, and accept or refuse a suggested placement. Nothing in it needs AI or a connection.

| Requirement | State | Checked by |
| --- | --- | --- |
| Operating point, DC sweep, AC response, over time | Done | `test_divider`, `test_sweep_is_a_straight_line_both_ways`, `test_filter_has_its_corner_where_the_formula_says`, `test_capacitor_charges_after_the_time_constant` |
| The example circuit agrees with the 555 formula | Done | `test_the_example_against_the_555_formula`, `test_the_timer_model_runs_with_other_parts` |
| Probes, plots, settings, export of values | Done | `test_probes_are_picked_on_the_schematic`, `test_the_plot_zooms_and_measures`, `test_settings_are_edited_and_undone`, `test_values_picture_and_report` |
| Models apart from symbols, choice of a model, SPICE models of the user | Done | `test_semiconductors_and_regulators`, `test_a_subcircuit_of_the_user`, `test_a_missing_model_is_said_and_can_be_added` |
| No made-up results: what is missing stops the calculation | Done | `test_what_is_missing_is_said`, `test_damaged_results_are_refused`, `test_results_tell_when_they_are_old` |
| Failures explained with the names of the design | Done | `test_failures_are_explained_with_the_names_of_the_design`, `test_an_oscillator_has_no_steady_state` |
| Model texts cannot run commands or read files | Done | `test_model_texts_that_could_do_more_than_describe_a_part_are_refused`, `test_names_of_the_design_never_reach_the_simulator` |
| ngspice inside the Windows program | Done | The start-up check of the Windows build simulates the example |
| Calculators for trace width, voltage drop, vias, heat, divider, LED, RC filter, decoupling, with formulas and assumptions | Done | `tests/test_calculators.py`, `test_calculators_answer_while_typing` |
| Placement suggestions for a whole board | Done | `test_a_better_arrangement_that_passes_the_checks`, `test_arrange_parts_from_the_menu` |
| Tidying of existing traces | Done | `test_tidied_traces_are_shorter_and_as_wide`, `test_tidy_traces_and_nothing_to_do` |
| Models of real parts from manufacturers in the library | Open, because their licences seldom allow passing them on | |

## Version 2.4: KiCad projects, production files and several AI services

Acceptance: a user can open a KiCad project and get the same connections and the same copper, open the Gerber and drill files of any program, see what each layer is, and compare them with a board. Large boards stay quick, one press repairs all that can be repaired, and the assistant goes on when an AI service is at its limit.

| Requirement | State | Checked by |
| --- | --- | --- |
| KiCad schematics, with several sheets, units and buses | Done | `test_all_sheets_and_units_of_the_schematic_are_joined`; netlists compared with KiCad's own for its sample projects, outside this repository |
| KiCad boards, with net classes and limits | Done | `test_the_board_keeps_its_places_sides_and_copper`, `test_rules_and_production_settings_come_along`, `test_board_and_schematic_belong_together` |
| Original untouched, report of what was changed | Done | `test_any_file_opens_the_whole_project_and_stays_as_it_is`, `test_what_cannot_be_kept_is_reported` |
| Gerber and drill files of any program | Done | `test_shapes_have_the_right_area`, `test_macros`, `test_drill_files_in_different_forms`; about 310 files of some 20 programs compared with gerbv, outside this repository |
| Each layer recognised, and correctable | Done | `test_layers_are_known_by_their_names`, `test_the_kind_of_a_file_can_be_corrected` |
| Comparison with the board | Done | `test_our_own_files_are_the_same_as_the_board`, `test_a_moved_trace_is_found`, `test_comparing_with_the_board` |
| Files of other programs recognised by content | Done | `test_programs_are_told_apart_by_content`, `test_files_that_many_programs_write` |
| 3D view as a tab | Done | `test_the_3d_view_is_a_tab_that_can_be_closed` |
| Large boards stay quick, also when zooming out | Done | `test_a_large_board_is_checked_in_the_background`, `test_moving_the_view_gives_the_same_picture`, `test_zooming_out_fast_leaves_nothing_empty` |
| Fix all beside the user's work, with the state of every problem and no time limit | Done | `test_the_window_stays_usable_and_shows_every_step`, `test_stopping_keeps_what_was_found`, `test_the_reason_is_shown_for_what_is_not_repaired` |
| Repairs fitted to edits made meanwhile | Done | `test_repairs_are_fitted_to_a_changed_design`, `test_a_change_meanwhile_is_kept` |
| Several AI services, the next one when one cannot answer | Done | `test_the_order_and_what_makes_it_move_on`, `test_the_order_can_be_changed`; with simulated services, not with real accounts |
| Limits of the AI services in view while they work | Done | `test_limits_are_shown_while_working`, `test_limits_in_answers_are_understood` |
| Design data only to the services the user allows | Done | `test_all_that_is_sent_can_be_seen_first`, `test_refused_services_are_offered_again_after_the_settings`, `test_nothing_is_sent_after_stop` |
| Damaged files do no harm | Done | `test_damaged_files_never_do_more_than_fail_politely`, `test_a_small_file_cannot_fill_the_memory` |
| Inner layers | Done in 3.1 | `test_kicad_layers_keep_their_names` |
| Long holes, keep-out areas | Planned for 3.x | |
| A board that can be edited, rebuilt from Gerber files | Open; it would be a guess | |

## Version 2.5: Altium projects, edits from the chat and a selection filter

Acceptance: a user can open an Altium project and get the same connections and the same copper, with a report of what is different. The chat carries out edits, and the user chooses which kinds of objects and which side a selection takes.

| Requirement | State | Checked by |
| --- | --- | --- |
| Altium schematics, with several sheets, repeated sheets, buses, harnesses and units | Done | `test_ports_join_only_the_sheet_that_uses_them`, `test_a_supply_counts_everywhere_unless_a_port_brings_it`, `test_repeated_sheets_take_their_nets_from_a_bus`, `test_harnesses_and_buses_reach_other_sheets`, `test_flat_projects_join_their_ports_by_name`, `test_parts_with_several_drawings_are_one_part`; the nets of 7 projects compared with their boards, outside this repository |
| Altium boards, with net classes and limits | Done | `test_the_board_keeps_its_places_sides_and_copper`, `test_rules_and_classes_come_along`; 14 boards compared with what KiCad reads, outside this repository |
| Original untouched, report of what was changed | Done | `test_any_file_opens_the_whole_project_and_stays_as_it_is`, `test_what_cannot_be_kept_is_reported` |
| Files on other computers are never opened | Done | `test_a_project_finds_files_in_folders_but_never_on_other_computers` |
| Damaged files do no harm | Done | `test_damaged_files_never_do_more_than_fail_politely` |
| Edits asked for in the chat, with a preview, also without an AI service | Done | `test_an_order_is_carried_out_without_a_service`, `test_an_order_to_the_model_opens_the_preview`; with simulated answers, not with real models |
| Selecting by kind of object and board side, also within what is selected | Done | `test_select_all_takes_what_the_filter_allows`, `test_a_selection_is_narrowed_and_can_be_changed_again`, `test_a_selection_box_and_clicks_obey_the_filter` |
| Board edges and cut-outs selected with one click | Done with 3.6.1 | `test_the_button_selects_the_board_edges`, `test_select_all_takes_the_board_edge_only_by_itself` |
| Quick choices of what to select: all, none, the rest, similar objects, one kind, one layer | Done with 3.3.1 | `test_all_off_then_only_what_is_wanted`, `test_ctrl_click_chooses_one_kind_or_side_and_all_again`, `test_unselect_all_and_invert`, `test_similar_objects`, `test_one_layer_of_a_board_with_many` |
| Boards of CircuitMaker and CircuitStudio | Open, no files to test with | |
| Inner layers | Done in 3.1 | `test_altium_layers_come_in_the_order_of_the_board` |
| Long holes, keep-out areas | Planned for 3.x | |

## Version 2.6: circuits from documents

Acceptance: a user can give the assistant a PDF, a picture or notes, compare the circuit that it found with the source, correct it, and add it to the schematic.

| Requirement | State | Checked by |
| --- | --- | --- |
| PDF, Word, picture and text files, with suggested pages | Done | `test_pdf_pages_have_text_and_can_be_drawn`, `test_word_files_give_text_tables_and_pictures`, `test_the_pages_with_the_circuit_are_suggested` |
| Pictures in the form of each service, and models that cannot see | Done | `test_pictures_go_out_in_the_form_of_each_service`, `test_models_that_cannot_see_are_told_apart`; with simulated services, not with real accounts |
| Only what the user picked is sent, after it was shown | Done | `test_from_a_pdf_to_the_schematic_and_back`, `test_only_the_marked_part_is_sent`, `test_nothing_goes_out_without_consent` |
| Lists with mistakes are found and sent back once | Done | `test_mistakes_become_doubts`, `test_mistakes_are_sent_back_once_and_the_better_list_wins` |
| The drawing has exactly the listed connections | Done | `test_the_drawing_has_exactly_the_listed_connections`, `test_a_large_draft_is_drawn_correctly_and_soon` |
| Checking and correcting beside the source, before anything is added | Done | `test_wrong_entries_are_put_back`, `test_a_correction_goes_back_with_the_users_changes` |
| How often real models read a circuit correctly | Open; needs accounts and sample documents | |

## Version 2.7: the assistant as an agent

Acceptance: a user can give the assistant a goal, watch it plan, calculate, simulate and try changes on a copy, see the result before anything changes, and have corrections remembered in a list that the user controls.

| Requirement | State | Checked by |
| --- | --- | --- |
| Several steps with the calculators, the simulation, the edits and the rule checks | Done | `test_the_version_2_7_workflow`, `test_a_task_with_simulation_change_and_check`, `test_calculators`, `test_settings_of_a_simulation`; with simulated answers of a model and the real ngspice |
| All of it on a copy, and the preview shows exactly what was tried | Done | `test_the_preview_gets_the_changes_as_they_were_tried`, `test_changes_are_taken_back` |
| New errors are not passed over | Done | `test_new_errors_are_named_before_the_task_ends` |
| Questions to the user, stopping, and going on after a failure | Done | `test_a_question_waits_for_the_answer`, `test_stop_offers_what_was_tried`, `test_trouble_can_be_continued_or_ended` |
| A task always ends, and fits services that take little | Done | `test_a_task_always_ends`, `test_long_tasks_fit_small_services` |
| Only the data that the user shares, after it was shown | Done | `test_only_what_the_user_shares_is_told`, `test_nothing_starts_without_text_service_or_consent` |
| Corrections remembered, readable, changeable and deletable, and only kept when the user agrees | Done | `test_rules_are_kept_changed_and_deleted`, `test_preferences_go_along`, `test_a_preview_that_was_refused_is_known` |
| How well real models work through tasks | Open; needs accounts | |

## Version 2.8: example circuits

Acceptance: a user can look at common circuits before opening one, and every example passes both rule checks and does what its text says.

| Requirement | State | Checked by |
| --- | --- | --- |
| Ten more circuits with schematic and routed board, without rule violations | Done | `test_an_example_has_no_problems` |
| Simulations that agree with the expected voltages, frequencies and gains | Done, except for the Arduino-compatible board, which has none | `test_the_supply_gives_its_voltages`, `test_the_flasher_changes_sides`, `test_the_night_light_waits_for_the_dark`, `test_the_motor_gets_pulses`, `test_the_chaser_goes_on_one_by_one`, `test_gains_and_corner_frequencies`, `test_the_shifter_reaches_both_levels` |
| A window that shows each example before it is opened | Done | `test_an_example_is_chosen_in_the_window` |
| The boards built and measured | Open | |

## Version 2.10: traces of equal length

Asked for by the user on 2026-12-31: "add an option to group the traces when connected on pcb the length of the group be the same".

| Requirement | State | Checked by |
| --- | --- | --- |
| Nets in groups, from selected traces or a list | Done | `test_from_selected_traces_to_equal_lengths`, `test_groups_are_edited_saved_and_deleted` |
| Length from pad to pad, through vias, without branches | Done | `test_length_runs_from_pad_to_pad_without_branches_and_through_vias`, `test_what_is_not_routed_has_no_length` |
| Equal lengths by waves, within the design rules | Done | `test_traces_get_the_same_length_and_no_rule_is_broken`, `test_waves_keep_away_from_other_copper_and_the_edge` |
| What does not fit is said | Done | `test_too_little_room_is_said` |
| Waves can be replaced and taken out | Done | `test_a_chosen_length_and_matching_once_more`, `test_ways_around_something_are_not_taken_for_waves` |
| A design rule with a repair, and an action for the assistant | Done | `test_fix_all_matches_lengths`, `test_the_assistant_can_match_lengths` |
| Differential pairs | Done in 3.6 | |
| Equal delay instead of equal length | Open | |

## Version 2.10.1: widths and angles of traces

Acceptance: what repairs, routing and the assistant draw has a width that suits its net and clean 45° angles, without leaving more connections open than before.

| Requirement | State | Checked by |
| --- | --- | --- |
| The width follows the rules, then the traces of the net, then the kind of net | Done | `test_the_width_comes_from_the_rules_then_the_traces_then_the_kind_of_net`, `test_a_new_connection_has_a_suitable_width_and_clean_angles` |
| Narrower at small pads, and supplies wider where there is room | Done | `test_traces_are_narrower_at_small_pads_and_wider_where_there_is_room`, `test_a_supply_reaches_a_fine_pitch_part` |
| No odd angles and no sharp corners | Done | `test_a_whole_board_has_clean_angles`, `test_sharp_corners_are_cut_where_there_is_room` |
| Repairs keep or improve the width | Done | `test_a_thin_supply_becomes_as_wide_as_suits_it`, `test_a_net_that_is_routed_again_keeps_its_width` |
| Existing traces can be cleaned up | Done | `test_tidying_replaces_odd_angles` |
| The assistant can leave both to the program | Done | `test_the_assistant_can_leave_width_and_corners_to_the_program` |
| Widths from the current of each net | Open; needs currents from the user or the simulation | |

## Version 2.11: the assistant that learns

> i want the AI part works as an agent learn and improved

Acceptance: what the user does with proposals changes later proposals without being told, and the user can see, switch off and delete everything that was learned.

| Requirement | State | Checked by |
| --- | --- | --- |
| Applied, left out, undone and corrected proposals are told apart | Done | `test_a_footprint_that_is_corrected`, `test_trace_widths_and_what_was_left_out`, `test_undone_and_refused_proposals_count` |
| Repeated corrections become a habit that goes along with questions and tasks, also in other projects | Done | `test_it_learns_a_habit_and_uses_it`, `test_a_habit_needs_two_decisions_and_follows_changes` |
| Unwanted kinds of changes and repeated mistakes are learned | Done | `test_kinds_of_changes_that_are_seldom_kept`, `test_mistakes_of_the_model_are_told` |
| Nothing learned names a part, net or project, and only sentences of the program are sent | Done | `test_mistakes_name_nothing_of_the_design`, `test_nothing_unknown_is_told` |
| Readable, can be switched off and deleted | Done | `test_it_learns_a_habit_and_uses_it`, `test_nothing_is_forgotten_by_cancel`, `test_without_learning` |
| How much real models improve by it | Open; needs accounts | |

## Version 3.0: symbol and footprint editors

Acceptance: a user can draw a footprint and a symbol, keep them in a library of their own, use them in the schematic and on the board, change them later, and pass them on.

| Requirement | State | Checked by |
| --- | --- | --- |
| From drawing a part to the board, and back to change it | Done | `test_from_drawing_a_part_to_the_board` |
| Drawing with mouse, keys and typed values | Done | `test_editing_with_mouse_and_keys`, `test_pins_stay_on_the_grid_of_the_schematic`, `test_random_edits_undo_to_the_start` |
| Common packages from the dimensions of a datasheet, symbols from a list of pins | Done | `test_common_packages`, `test_impossible_dimensions_are_explained`, `test_symbols_from_a_list_of_pins`, `test_new_part_dialogs` |
| Every built-in part goes through the editor unchanged | Done | `test_every_footprint_survives_the_editor`, `test_every_symbol_survives_the_editor` |
| Mistakes are named while drawing | Done | `test_problems_of_footprints`, `test_problems_of_symbols` |
| The library is never lost or overwritten | Done | `test_a_damaged_library_is_reported_and_kept`, `test_two_windows_do_not_overwrite_each_other`, `test_unsaved_drawings_are_not_lost` |
| Projects do not depend on the library | Done | `test_a_project_brings_its_own_footprints_along`, `test_projects_without_own_parts_are_saved_as_before` |
| Changed parts reach the open design only after a question | Done | `test_changed_parts_are_brought_to_a_design`, `test_a_changed_symbol_says_which_wires_to_check` |
| Parts can be passed on | Done | `test_exchanging_parts`, `test_importing_never_replaces_anything` |
| Parts from KiCad libraries | Done with 3.5 | `test_a_download_brings_symbol_footprint_and_model` |
| Parts from Altium libraries | Open | |

## Version 3.1: boards with 4 and more copper layers

Acceptance: a user can give a board inner layers, route on them, use them as planes, check and export the board, and open boards of other programs with their inner copper.

| Requirement | State | Checked by |
| --- | --- | --- |
| 2 to 32 copper layers with names, in an order that can be changed | Done | `test_the_dialog_changes_the_layers`, `test_the_dialog_warns_before_copper_goes`, `test_layers_change_with_their_copper_and_come_back` |
| Routing on inner layers | Done | `test_routing_through_a_via_to_a_chosen_layer`, `test_keys_walk_through_the_layers` |
| Planes, connections and rules on every layer | Done | `test_a_plane_leaves_room_for_other_vias_and_joins_its_own`, `test_a_via_joins_every_layer`, `test_copper_is_checked_on_its_own_layer` |
| Automatic routing with planes | Done | `test_pads_reach_a_plane_through_vias`, `test_the_router_uses_free_inner_layers_and_spares_foreign_planes` |
| Production files for every layer | Done | `test_the_package_has_every_layer_and_reads_back`, `test_gerbv_draws_what_is_on_the_board`, `test_gerbonara_reads_every_layer` |
| Inner layers of Altium, KiCad and Proteus | Done | `test_altium_layers_come_in_the_order_of_the_board`, `test_kicad_layers_keep_their_names`, `test_proteus_layers_that_are_used_are_kept`; 8 public sample boards with 4 to 10 layers outside this repository |
| Older projects open | Done | `test_older_files_have_two_layers_and_odd_ones_are_refused` |
| Blind and buried vias | Open; they become normal vias | |
| Distance and material between layers, impedance | Done in 3.6 | |

## Version 3.2: board edge and cut-outs

Asked for by the user on 2026-12-31: "we need easy to create the board edge and the rounded edges and the empty parts in the boards".

Acceptance: a user can make a board of any size with rounded corners and cut-outs, by dragging or by typing, and every check, copper zone and production file respects them.

| Requirement | State | Checked by |
| --- | --- | --- |
| Sides, corners and radii changed by dragging, typing and right-clicking | Done | `test_dragging_sides_and_rounding_corners`, `test_the_dialog`, `test_the_right_click_menu` |
| Cut-outs as rectangles, circles, slots and free shapes | Done | `test_drawing_cutouts`, `test_moving_and_changing_a_cutout` |
| Copper, traces and parts keep away from them | Done | `test_copper_keeps_away_from_cutouts_and_round_corners`, `test_traces_go_around_a_cutout`, `test_parts_are_not_placed_over_a_cutout` |
| Mistakes are reported | Done | `test_cutouts_that_cannot_be_made`, `test_copper_and_markings_in_a_cutout_are_reported` |
| In the production files, pictures and 3D view | Done | `test_production_files_hold_every_edge`, `test_pictures_show_no_board_in_a_cutout` |
| Cut-outs and curves of Altium, KiCad and Proteus projects | Done | `test_curves_of_other_programs_become_round_corners`, `test_cutouts_come_along` |
| Edits asked for in the chat | Done with simulated answers | `test_corners_and_cutouts` |
| Slots with copper on their wall | Open | |

## Version 3.3: a new look for the chat

> we want to make the ai chat some thing like this (with a picture of a rounded chat window)

Acceptance: the chat looks like a conversation, shows what each step did and who answered, stays out of the way of the design, and can be used by voice.

| Requirement | State | Checked by |
| --- | --- | --- |
| A window above the design that moves, changes its size and can be pinned | Done | `test_the_window_opens_moves_pins_and_is_remembered` |
| Step cards with their results | Done | `test_steps_are_cards_that_open_and_stay_open` |
| Service, model, time and what was used below each answer | Done | `test_an_answer_says_who_wrote_it_and_what_was_used` |
| Copy, ask again, thumbs | Done | `test_thumbs_reach_the_model_with_the_next_question`, `test_asking_again_leaves_out_the_answer_before` |
| Voice input, only to services that the user agreed to | Done with simulated services and a simulated microphone | `test_speech_goes_into_the_message_and_is_not_sent`, `test_the_user_is_asked_before_a_recording_goes_out` |
| Answers read aloud | Done | `test_answers_are_read_aloud_when_wanted` |
| Earlier conversations kept and opened again | Done | `test_an_earlier_chat_is_opened_again`, `test_chats_are_searched_deleted_and_not_kept_when_unwanted` |
| Talking hands-free | Open | |

## Version 3.4: a board edge that follows the parts

Asked for by the user on 2026-12-31: "fit the board on the component removing the unrequired area".

| Requirement | State | Checked by |
| --- | --- | --- |
| Empty areas along the sides are cut away | Done | `test_an_l_is_cut_out_of_a_rectangle` |
| Parts, traces and cut-outs keep the chosen distance, and no new problems come up | Done | `test_everything_keeps_its_distance`, `test_examples_have_no_new_problems`, `test_curves_do_not_come_too_close` |
| The board stays in one piece without narrow bridges | Done | `test_the_board_stays_in_one_piece_with_a_bridge` |
| A preview before anything changes | Done | `test_the_dialog_shows_and_makes_it` |
| Edits asked for in the chat | Done with simulated answers | `test_the_assistant_can_do_it` |
| Slanted edges, and holes for empty areas in the middle | Open | |

## Version 3.5: a collection of parts

> we need to improve a way to add the most components available with schematic pinout in pcb and the 3 model and easy to search and import the components

Acceptance: a user finds a common part by typing its name or purpose, sees its symbol, footprint and 3D model, and places it so that every pin has its pad.

| Requirement | State | Checked by |
| --- | --- | --- |
| Thousands of parts that may be passed on, with their licence | Done | `test_the_collection_is_large_and_names_its_licence` |
| Search by name and purpose | Done | `test_the_part_that_is_meant_comes_first`, `test_searching_by_purpose_group_and_pins`, `test_nothing_found_leads_on` |
| Every pin of a symbol has a pad in the footprints that are suggested | Done | `test_every_suggested_footprint_has_a_pad_for_every_pin`; for all parts by `packaging/make_parts.py` |
| From the search to schematic and board | Done | `test_a_part_goes_from_the_search_to_the_board`, `test_a_footprint_is_placed_without_a_schematic` |
| 3D models, fetched after a question and checked | Done | `test_models_are_only_fetched_after_consent`, `test_models_are_fetched_once_and_checked`, `test_a_model_has_its_size_before_it_is_fetched` |
| Import of parts from websites | Done with made-up files | `test_a_download_brings_symbol_footprint_and_model`, `test_a_downloaded_part_is_imported_and_picked` |
| Real downloads of SnapMagic, Ultra Librarian and Component Search Engine | Open; needs accounts there | |
| Prices, stock and order numbers | Open | |

## Version 3.6: differential pairs

Acceptance: a user can make a pair of two nets, get the width for its impedance, route both traces together, and is told when the pair would not work as intended.

| Requirement | State | Checked by |
| --- | --- | --- |
| Pairs found by name, edited, saved and deleted | Done | `test_pairs_are_found_by_their_names`, `test_finding_editing_and_deleting`, `test_pairs_are_saved_and_older_files_open` |
| Distance and material between layers | Done | `test_own_distances_between_layers`, `test_distances_between_layers` |
| Impedance of traces and pairs | Done | `test_a_trace_on_the_surface_agrees_with_the_usual_formula`, `test_a_pair_between_planes_agrees_with_the_exact_result`, `test_the_width_for_an_impedance` |
| Both traces routed together, around corners and through vias | Done | `test_a_pair_is_routed_with_two_clicks`, `test_corners_vias_and_steps_back`, `test_the_distance_stays_the_same_around_corners` |
| What cannot be routed is explained | Done | `test_what_the_tool_refuses`, `test_crossed_ends_are_told` |
| Rules for length, distance and impedance | Done | `test_unequal_halves_get_waves`, `test_traces_that_part_are_reported`, `test_the_impedance_is_checked` |
| A repair for unequal lengths, and actions for the assistant | Done | `test_fix_all_makes_a_pair_equal`, `test_orders_to_the_assistant` |
| Automatic routing of pairs | Open | |
| Pairs and layer distances from KiCad and Altium projects | Open | |
| Solder mask in the impedance | Open | |

## Version 3.7: text on the silkscreen

Acceptance: a user can write text on the top and the bottom of the board, and change its font, size and layer with a click or two.

| Requirement | State | Checked by |
| --- | --- | --- |
| Write with the mouse and the keyboard, and see it on the board at once | Done | `test_writing_a_text_and_changing_it` |
| Six fonts, height, line width, rotation, several lines | Done | `test_every_font_draws_capitals_as_high_as_asked`, `test_lines_are_centred_below_each_other` |
| Change the layer from the keyboard, the menu and the panel, also of several texts | Done | `test_dragging_turning_over_and_the_panel`, `test_the_menu_the_filter_and_hidden_layers`, `test_text_on_the_bottom_is_mirrored_and_flipping_keeps_its_place` |
| Texts are saved, and older projects open | Done | `test_texts_are_saved_and_older_files_open` |
| Texts in Gerber files and pictures of the board | Done | `test_texts_reach_the_production_files_and_pictures` |
| Design rules for texts, and a repair that moves them | Done | `test_the_rules_see_texts_and_a_repair_moves_them` |
| Actions for the assistant | Done | `test_texts_on_the_silkscreen` |
| Accented letters and other scripts, such as Arabic | Open | |
| Texts of imported boards that can be edited | Open | |

## Version 3.8: recommended placements

Asked for by the user on 2027-01-01: "we need to a way to place the components on the board and recommend a better different ways for the placements according to inputs outouts shape of the borad so on".

Acceptance: a user sees several different placements of the whole board that suit its connectors and its shape, learns which one is recommended and why, and uses one with a click.

| Requirement | State | Checked by |
| --- | --- | --- |
| Inputs, outputs, supplies and controls are understood, and can be corrected | Done | `test_connectors_are_understood`, `test_the_circuit_tells_when_the_name_does_not`, `test_corrections_are_used_and_remembered` |
| Connectors at the edge with the opening outwards, on boards of any shape | Done | `test_wires_enter_from_outside`, `test_places_at_every_edge`, `test_the_end_of_a_board_with_a_step`, `test_a_round_board` |
| Several different placements | Done | `test_inputs_and_outputs_at_opposite_ends`, `test_a_tall_board_is_used_from_top_to_bottom`, `test_all_connectors_on_one_side` |
| Comparison with the present board, and a recommendation with reasons | Done | `test_comparing_and_recommending` |
| What the user decides comes first | Done | `test_what_the_user_says_comes_first` |
| A window to compare and use them, which can be stopped and undone | Done | `test_from_the_menu_to_the_board`, `test_stop_keeps_what_is_there` |
| Orders in the chat | Done | `test_the_assistant_can_ask_for_one_kind` |
| Heat and strong currents | Done in 3.13 | `test_heat_is_guessed_and_gets_room` |
| Keep-out areas of a housing | Open | |
| Parts on both sides of the board | Done in 3.14 | `test_parts_on_both_sides_make_the_board_smaller` |
| Connectors at angles other than 90° on round boards | Open | |

## Version 3.9: examples with more than two layers

Acceptance: a user can open finished boards with 4 and 6 copper layers and see how planes, vias below chips and differential pairs are used. Every example passes both rule checks.

| Requirement | State | Checked by |
| --- | --- | --- |
| Four circuits with 4 layers and one with 6, with schematic and routed board, without rule violations | Done | `test_an_example_has_no_problems`, `test_boards_with_inner_layers_use_them` |
| A simulation of the step-down converter that holds 5 V | Done | `test_the_converter_holds_its_voltage` |
| USB and Ethernet as differential pairs | Done | `test_the_network_lines_are_pairs` |
| A sheet that grows with a large schematic | Done | `test_a_large_drawing_gets_a_larger_sheet` |
| Pictures of these boards on the project page | Done | |
| The boards built and measured | Open | |

## Version 3.10: schematics with several sheets

Chosen by the user on 2027-01-01: large designs are split into pages, such as power, processor and connectors.

Acceptance: a user can spread a circuit over several sheets and move parts between them without losing a connection, and every part of the program treats the sheets as one circuit.

| Requirement | State | Checked by |
| --- | --- | --- |
| Places join on one sheet, and names on all | Done | `test_places_join_on_one_sheet_only_and_names_on_all`, `test_draw_on_two_sheets_and_join_them_by_name` |
| Add, rename, order and delete sheets, also with undo | Done | `test_sheets_are_added_named_ordered_and_deleted`, `test_tabs_keys_and_menus`, `test_a_tab_is_dragged_to_another_place` |
| Move parts to another sheet and keep every connection | Done | `test_any_half_of_a_circuit_can_move_to_another_sheet`, `test_parts_move_to_another_sheet_and_back_with_one_undo` |
| One circuit for the board, the rules check and the numbering | Done | `test_the_board_does_not_care_about_sheets`, `test_references_follow_the_order_of_the_sheets` |
| Sheets are saved, and older projects open | Done | `test_files_keep_the_sheets_and_older_ones_get_one` |
| A PDF with one page for each sheet | Done | `test_the_pdf_has_a_page_for_each_sheet` |
| Imported projects keep their sheets | Done | `test_every_sheet_becomes_a_sheet`, `test_a_part_with_units_on_two_sheets_is_drawn_once` |
| Actions for the assistant | Done | `test_the_assistant_sees_and_changes_sheets` |
| An example on four sheets | Done | `test_the_large_example_reads_like_a_plan` |
| Sheets inside other sheets, and one sheet used several times | Open | |
| Buses | Open | |

## Version 3.11: export to KiCad

Acceptance: a user can open any CircuitForge project in KiCad, with the same connections and the same copper, and go on with it there.

| Requirement | State | Checked by |
| --- | --- | --- |
| Schematic with sheets, symbols, labels and supplies | Done | `test_an_example_comes_back_the_same`, `test_a_difficult_schematic_keeps_its_connections`; netlists of all 16 examples compared in KiCad 7, 9 and 10, outside this repository |
| Board with traces, vias, filled zones, inner layers, cut-outs, texts, net classes and limits | Done | `test_a_difficult_board_keeps_everything`, `test_curves_of_the_edge_are_closed`, `test_holes_are_joined_to_the_edge_without_changing_the_area` |
| The same copper and nets in KiCad itself | Done | `test_kicad_draws_the_same_copper_and_finds_the_same_nets`, which needs KiCad and is skipped without it; Gerber files of KiCad 7 and 10 compared, outside this repository |
| Footprint and symbol libraries and 3D models beside the project | Done | `test_models_and_footprints_come_along`, `test_every_footprint_can_be_written` |
| A new folder each time, and a report of what differs | Done | `test_nothing_is_written_over`, `test_a_project_is_exported_from_the_menu` |
| Dim all layers but the one that is worked on | Done | `test_the_other_layers_can_be_dimmed` |
| Opened by hand in KiCad on Windows | Open | |
| Export to Altium or Proteus | Open | |

## Version 3.12: shapes of packages

Acceptance: a user finds a 3D shape for a package from the 3D view, compares several, puts one on the part, and gets it again in the next project.

| Requirement | State | Checked by |
| --- | --- | --- |
| Packages that an import renamed or turned keep their typical body | Done | `test_a_package_keeps_its_body_under_the_name_of_an_import`, `test_a_body_lies_on_its_pads_when_they_are_turned`, `test_a_board_that_comes_back_from_kicad_has_all_its_shapes` |
| Search by name and by pads | Done | `test_models_are_found_by_name_and_by_pads` |
| The shape is turned and moved to the pads | Done | `test_a_model_is_turned_and_moved_to_the_pads` |
| Compare several beside each other, up to 16 as the user chooses (3.14.1) | Done | `test_the_number_of_compared_shapes_is_chosen`, `test_a_shape_is_found_compared_and_placed`, `test_the_selection_says_what_is_compared` |
| Remembered for other projects, own files included | Done | `test_choices_are_remembered_for_the_same_package`, `test_using_a_shape_fetches_it_and_other_projects_get_it`, `test_an_own_model_file_is_copied_for_other_projects` |
| Move, turn and tip a model with buttons, as it is seen (3.12.1) | Done | `test_arrows_move_the_model_as_it_is_seen`, `test_turning_tipping_and_resting` |
| Put a model back on its pads in one press (3.12.1) | Done | `test_a_model_of_the_collection_goes_back_to_its_pads`, `test_align_and_undo` |
| A click in 3D selects the row, and the row selects the parts; cleared with one press (3.12.1) | Done | `test_a_click_selects_the_row_and_the_row_selects_the_parts`, `test_the_selection_is_cleared` |
| One selection for 3D, PCB and schematic (3.12.1) | Done | `test_the_same_parts_are_selected_everywhere` |
| Zoom to the selected part, with the others see-through (3.12.1) | Done | `test_zoom_to_the_selected_part` |
| A warning in 3D when parts touch or are too tall (3.12.1) | Done | `test_parts_that_touch_or_are_too_tall_are_shown` |
| Search on websites of part makers | Open | |

## Version 3.13: recommended size, shape and layers

Asked for by the user on 2027-01-01: "i want a recommendation unit recommends the best placements and the best board sizes and best shapes according to the board shape and recommend more and make this works in the background and recommend the best", and later "recommend the best layer number and best group of traces at each layer" with "an option to chose the layer number".

Acceptance: a user says what matters, goes on working, and later finds the best board with its placement, size, shape and copper layers, with the reasons, and uses it with a click.

| Requirement | State | Checked by |
| --- | --- | --- |
| Results are kept when the window closes and after a restart | Done | `test_the_work_goes_on_while_the_window_is_closed`, `test_results_are_there_after_a_restart`, `test_results_are_kept_on_disk` |
| The search runs in the background | Done | `test_the_work_goes_on_while_the_window_is_closed`, `test_another_project_ends_the_work` |
| Old results are only used while the circuit is the same | Done | `test_a_result_can_be_used_as_long_as_the_circuit_is_the_same`, `test_a_changed_board_cannot_get_old_results` |
| Other sizes and shapes, up to a largest size | Done | `test_smaller_boards_of_other_shapes`, `test_the_largest_size_is_kept`, `test_empty_corners_are_cut_away` |
| The number of copper layers, and the groups of nets on each | Done | `test_few_layers_are_enough_for_a_simple_board`, `test_nets_are_grouped`, `test_every_signal_layer_is_beside_an_area` |
| The user chooses the number of layers | Done | `test_a_chosen_number_of_layers_counts_for_every_suggestion` |
| Goals: smallest, lowest cost, easiest to solder, best signals | Done | `test_the_goal_decides_what_is_best`, `test_good_signals_ask_for_a_layer_of_ground` |
| Heat and strong currents | Done | `test_heat_is_guessed_and_gets_room`, `test_strong_currents_get_wide_traces` |
| Parts, holes and the board size can be locked | Done | `test_locked_parts_keep_their_exact_place`, `test_choices_are_used_and_remembered` |
| Dense boards that the router cannot finish | Partly: the finished board is kept, and placements are shown without traces | `test_a_finished_dense_board_is_not_given_up` |

## Version 3.14: noise, fast signals and both sides

Chosen by the user on 2027-01-01 as the step after 3.13.

Acceptance: the recommendation takes noise and fast signals into account, and says whether parts on the bottom make the board small enough to be worth it.

| Requirement | State | Checked by |
| --- | --- | --- |
| Switching supplies and other noisy parts keep away from sensitive ones | Done | `test_noisy_and_sensitive_parts_are_understood`, `test_sensitive_parts_get_away_from_noise`, `test_parts_that_share_a_signal_belong_together` |
| Short ways for USB, Ethernet and other fast signals | Done | `test_fast_nets_are_found_and_can_be_corrected`, `test_fast_signals_get_short_ways` |
| Parts on both sides, when they make the board enough smaller to be worth it | Done | `test_parts_on_both_sides_make_the_board_smaller`, `test_whether_both_sides_are_worth_it`, `test_only_small_parts_go_to_the_bottom` |
| The user can correct what is noisy, sensitive or fast | Done | `test_choices_are_used_and_remembered` |
| Corrections from the user's own boards | Open | |

## Version 3.16: traces that go around obstacles

Asked for by the user on 2027-01-02: "when make a trace manual from pad to pad the created trace not avoid and other parts and overlaps [...] i want it such as Proteus and other professional PCB programs".

Acceptance: a trace drawn with two clicks, from pad to pad, breaks no design rule wherever there is a way on its layer.

| Requirement | State | Checked by |
| --- | --- | --- |
| Around pads, traces, vias, holes, cut-outs and the board edge while the mouse moves | Done | `test_from_pad_to_pad_past_a_resistor`, `test_around_a_cutout_and_within_the_board`, `test_ways_on_a_real_board_keep_the_rules` |
| At the distance of the rules, with the chosen corners | Done | `test_around_a_wall_at_the_distance_of_the_rules` |
| Vias where they fit | Done | `test_a_via_moves_to_where_it_fits` |
| The window stays responsive on full boards | Done | `test_a_search_goes_on_where_it_stopped`, `test_a_long_search_goes_on_while_the_mouse_rests` |
| It says when there is no way, and can be turned off | Done | `test_no_way_is_said_and_drawn`, `test_it_can_be_switched_off_and_is_remembered` |
| Pushing other traces aside | Open | |
| Differential pairs around obstacles | Open | |

## Version 3.17: priorities and forced repairs

Asked for by the user on 2027-01-02.

Acceptance: important errors such as overlapping parts can be solved by the program, and the list of problems is divided by priority.

| Requirement | State | Checked by |
| --- | --- | --- |
| Parts that overlap with joined pads are moved apart | Done | `test_parts_whose_pads_lay_on_each_other_are_moved_apart_and_joined_by_a_trace` |
| A forced repair for what is left | Done | `test_a_part_without_room_is_forced_to_fit`, `test_force_is_offered_for_what_fix_all_leaves`, `test_one_problem_can_be_forced_from_the_list` |
| The board grows only as the last resort | Done | `test_a_board_gets_larger_on_one_side_only` |
| Problems divided into critical, high, medium and low | Done | `test_priority`, `test_the_list_is_divided_by_priority_and_remembers_closed_groups` |

## Version 3.18: library parts for circuits that were read

Asked for by the user on 2027-01-02: "i want the readed circuit shown in the schematic from our libiraiy componetes to easy edit", "if any missing part in the lib search for it and recommend the part", "i want that general for any image schematic".

Acceptance: a BCD circuit from Proteus opens with library parts only and the same connections, and a missing part leads to recommendations instead of an end.

| Requirement | State | Checked by |
| --- | --- | --- |
| Parts of Proteus files become library parts with the same connections | Done | `test_a_bcd_circuit_becomes_parts_of_the_library`, `test_every_turn_keeps_the_connections`; the user's own file was not available |
| What is not certain stays, and can be chosen | Done | `test_what_is_not_certain_stays`, `test_a_part_that_is_not_certain_can_be_chosen` |
| The same for pictures, documents and descriptions | Done | `test_a_part_number_in_a_picture_becomes_the_real_part`, `test_a_circuit_described_in_the_chat_is_drafted_with_library_parts` |
| Missing parts are searched and recommended | Done | `test_search_recommends`, `test_a_missing_part_is_searched_and_recommended` |
| The assistant exchanges the parts of an open circuit | Done | `test_the_assistant_can_exchange_parts`, `test_rebuilding_with_the_library_needs_no_service` |
| Downloading parts from websites without the browser | Open | |

## Version 3.19: each part by itself in 3D

Acceptance: on a board with several equal parts, a user gives one of them another shape, moves it, saves, and finds it again, while the others stay as they were.

| Requirement | State | Checked by |
| --- | --- | --- |
| A change goes to one part, some, or all with a footprint | Done | `test_changes_go_to_the_footprint_or_to_the_part`, `test_one_of_several_is_edited_in_the_view` |
| The search keeps the part it was opened for | Done | `test_the_search_is_for_the_part_it_was_opened_for` |
| Saved with the project, and gone when the footprint changes | Done | `test_own_models_are_saved_and_leave_with_the_footprint` |
| Kept in KiCad projects | Done | `test_kicad_keeps_them` |
| The tab is there from the start | Done | `test_the_3d_tab_is_there_from_the_start` |

## Version 3.20: a realistic 3D view

Acceptance: a user opens a board in 3D and sees metal, plastic, shadows and detailed parts, can switch each of them off, and can still turn a board of 70 parts smoothly.

| Requirement | State | Checked by |
| --- | --- | --- |
| Metal, plastic and mask look different | Done | `test_metal_is_known_by_its_colour`, `test_bare_metal_and_the_finish_of_the_pads` |
| Shadows, reflections, smooth surfaces and backgrounds | Done | `test_shadow_and_look_are_painted`, `test_shadows_fall_away_from_the_lamp`, `test_round_surfaces_become_smooth_and_edges_stay` |
| Detailed models come by themselves, after consent | Done | `test_detailed_models_need_consent_and_come_once`, `test_sure_shapes_are_of_the_same_kind`, `test_a_chosen_typical_body_is_kept` |
| Gold or tin pads are saved | Done | `test_finish_is_saved_and_old_files_have_gold` |
| Each option has a switch and is remembered | Done | `test_appearance_is_changed_in_the_panel`, `test_look_is_remembered` |
| The board turns to the next view | Done | `test_turning_takes_the_short_way` |

## Later versions

| Version | Scope |
| --- | --- |
| 2.1 | Done: open Proteus 8 projects |
| 2.2 | Done: repairs of reported problems, routing of missing connections, an assistant that wires and adds parts |
| 2.3 | Done: engineering calculators, simulation with ngspice, placement suggestions for a whole board, tidying of traces |
| 2.4 | Done: KiCad projects, Gerber and drill files, recognising files by their content, the 3D view as a tab, speed on large boards, Fix all with live progress, several AI services with limits in view |
| 2.5 | Done: Altium projects, edits asked for in the chat, a selection filter for the PCB |
| 2.6 | Done: circuits from documents, pictures and notes |
| 2.7 | Done: the assistant as an agent, which works through a task in several steps and remembers corrections |
| 2.8 | Done: ten more example circuits and a window to choose one |
| 2.10 | Done: groups of nets whose traces get the same length |
| 2.10.1 | Done: suitable widths and clean 45° angles for the traces that repairs and routing draw |
| 2.11 | Done: the assistant learns from what the user keeps, changes, undoes and leaves out |
| 3.0 | Done: editors for symbols and footprints, with a library of the user's own parts |
| 3.1 | Done: boards with 2 to 32 copper layers |
| 3.2 | Done: rounded corners, cut-outs and an easier way to draw the board edge |
| 3.3 | Done: a new look for the chat, earlier chats, voice input and answers read aloud |
| 3.4 | Done: a board edge that follows the parts |
| 3.5 | Done: a collection of parts with symbol, footprint and 3D model, and the import of downloaded parts |
| 3.6 | Done: differential pairs with impedance |
| 3.7 | Done: text on the top and bottom silkscreen, in several fonts |
| 3.8 | Done: several placements of the whole board from its inputs, outputs and shape, with a recommendation |
| 3.9 | Done: five advanced examples with 4 and 6 copper layers |
| 3.10 | Done: schematics with several sheets |
| 3.11 | Done: export to KiCad, and dimming of the other layers |
| 3.12 | Done: search, comparison and memory for the 3D shapes of packages |
| 3.13 | Done: recommended board size, shape and copper layers, goals, heat, strong currents and locked parts, worked out in the background |
| 3.14 | Done: noise and fast signals, and parts on both sides, in the recommendations |
| 3.16 | Done: traces drawn by hand go around obstacles |
| 3.17 | Done: problems sorted by priority, and forced repairs |
| 3.18 | Done: circuits that are read use library parts, and missing parts are recommended |
| 3.x (idea) | Limits and cost of JLCPCB, OSH Park and AISLER in the recommendations; real prices need up-to-date figures from each maker |
| 3.18.1 | Done: any library part can be chosen, with a list of its pins, and the Library panel can be adjusted |
| 3.19 | Done: each part can have a 3D shape of its own, and the 3D tab is open from the start |
| 3.20 | Done: a realistic 3D view with materials, light, detailed models, board colours, smooth turning and axes |
| 3.20.1 | Done: detailed models are prepared beside the window, which keeps answering |
| 3.x (chosen by the user as next for the 3D view) | Solder joints; layers that can be hidden, pulled apart or cut through; high-quality pictures and a video of the turning board; export of the board with its parts as a STEP file; a right-click menu with all views, turning and flipping |
| 3.x | Design variants, board panels, long holes, keep-out areas |
| 3.x (proposed) | Further import formats, one at a time |

The proposed versions come from notes the user added on 2026-12-30. Their place in the order is open.

### Notes for later versions: files of other programs

The user has projects in Proteus, Altium Designer and KiCad, so these come first. Proteus came with 2.1, KiCad with 2.4 and Altium with 2.5. [docs/file-formats.md](docs/file-formats.md) holds the full list of formats, with what can be expected of each.

- **Recognising** looks at the content, not only at the name. `.brd`, `.sch`, `.pcb`, `.prj` and `.lib` are used by many programs.
- **Importing** creates a new CircuitForge project and a report of everything that was changed, simplified or left out. The original file is never written to.
- **Gerber and drill files** open since 2.4 as a picture of each layer to compare with the design. They hold shapes, not parts, so a board rebuilt from them would be a guess and would be marked as one.
- Boards with more than two copper layers can be edited since 3.1.

### Notes for 2.6 and 2.7: documents and an agent

> we need ability to read and understand the documents and images and the notes and implement the circuits

> ability to improve itself, learn something, act as an agent

- **Circuits from documents.** The user adds a PDF, a picture or a note. The assistant lists the parts and connections it found, says where each one comes from, and marks what it could not read. The draft is checked by the electrical rules and shown as a preview. Needs: pictures and files in `ai.providers.Message`, a model that accepts them, and changes that add symbols and wires in `ai.proposals`.
- **Agent.** The assistant plans a task, uses the program's own tools (rule checks, calculators, placement, routing, simulation), looks at the results and goes on. "Learning" means a list of preferences and corrections that the user can read, change and delete. It does not mean that the program changes its own code.
- The rules of 2.0 stay: the rule checks have the last word, every change to the design is shown first and needs approval, and the user sees what is sent.

Also planned: configurable shortcuts, project templates and a Windows installer.
