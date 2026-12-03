# C1 stage 1 — the landing core in Python

Design: foundry-meta `designs/DESIGN-phasekit-core-rewrite.md`; kickoff
`kickoffs/KICKOFF-phasekit-C1-core-rewrite.md` §7 stage 1. Branch `c1-core`,
forked from v0.32.0 (395cd98). Nothing here is released before stage 5.

## What stage 1 delivers

- `phasekit_core/` — a stdlib-only Python package (3.11-compatible) beside
  `scripts/` in the engine. `scripts/run-until-done.sh` is a 25-line shim with
  the bash prelude's two facts (ENGINE_DIR = its own `..`; ROOT_DIR =
  `PHASEKIT_PROJECT_DIR` else ENGINE_DIR) that `exec`s
  `${PHASEKIT_PYTHON:-python3} -I -B` with the environment unchanged.
- Every ported function's docstring names the bash function(s) and the line
  range at 395cd98.
- `artifacts/boundary-state.json` is written byte-identically to
  `_boundary_write`'s jq output (pretty, 2-space indent, insertion order, UTF-8
  kept, DEL escaped), same flock (5 s wait) and per-writer tmp under
  `artifacts/logs/`. Checked differentially against the 395cd98 bash over
  begin / advance / memo / kill mark / previous archive / red memo with
  non-ASCII content: identical bytes at every step (timestamps aside).
- The witness lines, the kill probe (`PHASEKIT_BOUNDARY_KILL_PROBE=<step>:<pre|post>`
  and `gate:footprint`), commit subjects, `Phasekit-*` trailers, exit codes and
  recovery order are the bash's.

| Module | Replaces (395cd98) |
|---|---|
| `journal.py` | `_boundary_write`, `boundary_step/get/begin/advance/mark_killed`, `supervising_iteration_json`, `boundary_phase_rested`, `_boundary_kill_probe` |
| `recover.py` | the eight loop-start arms + sha reachability (8280-8340), `artifact_never_landed`, `approval_final_unrecorded`, `_landing_commit_of`, `unstamped_final_approval_is_this_iterations`, `boundary_complete(_here)`, `boundary_same_iteration`, `completion_in_flight`, `kept_out_claim_only` |
| `landing.py` | `land_boundary`/`_land_boundary`, `boundary_prove/do`, `_boundary_derive/_sha_for/_synthesize_completion`, `_boundary_tree_clean/_dirty_paths`, `land_completion_leftovers`, `plain_head_verified/plain_verify_head`, `land_kept_out_claim`, `finish_complete`, the completion-record functions (carried/claims/rides/retire/carry/drop/keep-out/unstage), the post-completion settle (`completion_snapshot_*`, `completion_residue_settle`), `artifact_written_this_iteration`, `has_verdict_artifact` |
| `branch.py` | `squash_to_target`, `repair_half_squash`, `merge_back_from_target`, `ensure_work_branch`, `rest_on_target`, `catchup_squash`, `ensure_squashed_or_block`, `squash_pending`, `squash_applies_to`, `clear_consumed_batons_at_completion`, `write_branch_integrity_block`, `write_landing_block`, `auto_push_if_enabled` |
| `commit.py` | `commit_from_artifact`, `commit_pending_approval_first`, `stage_landing_tree`, `stage_all`, `git_add_all`, `release_stale_index_lock`, `landing_enter/leave`, `staged_touches_security_pair`, `post_verify_commit_gates`, `unstage_transient_adds`, `heal_tracked_transients`, `ensure_transients_excluded`, the iteration facts (`normalize_iteration_label`, `supervising_iteration_label`, `normalize_phase_id`, `verdict_phase_id`, `completion_record_phase`, `completion_phase_as_written`, `record_names_another_iteration`, `this_iterations_approval_phase`, `iteration_base_sha`, `phasekit_trailers`), `changed_paths_since_base`, `compose_commit_message`, `planned_phase_title`, `phase_plan_check`, `phase_ui_check`, `stamp_verdict_facts`, `normalize_deferral_keys`, `_rewrite_json_keeping_mtime`, the key/order jq definitions, the deferral ledger (`_ledger_base_to`, `compose_deferrals_ledger`), `reset_derived_state`, `prepare_verdicts_for_landing`, `evidence_files_enabled`, `write_phase_evidence`, `_stamp_plan_paths/_stamp_ui_landing`, `print_json_summary` |
| `gate.py` | `run_verify_gate`, `run_contracts_gate`, `verify_command_resolve`, the memo (`verify_memo_*`, `_verify_memo_fresh`), the footprint (`gate_status_snapshot`, `gate_footprint_diff/json/restore`, `_gate_git`, `gate_pending_*`, `gate_settle_pending`), `record_verify_failure`, `record/clear_commit_refusal`, `_clear_verify_failed`, `redact_credentials` |
| `refusals.py` | `deferral_shape_refusals` (+record), `maintenance_scope_refusals` (+record), `verify_budget_refusals/_span` (+record), the phase bound (`phase_span_since`, `phase_partials_since`, `phase_sessions_since`, `phase_span_label`, `phase_bound_counts/tripped/refusals`, `has_replan`, `replan_defects`, `record_phase_bound_refusal`, `export_phase_bound_state`) |
| `wrapup.py` | `wrapup_commit`, `deadline_lastresort_commit`, `_wip_phase_source`, `_disarm_deploy_artifact`, `write_session_handoff`, `write_provisional_handoff`, `clear_provisional_handoff_on_exit` |
| `watchdog.py` | `arm_deadline_watchdog` (a forked child, as the bash's forked subshell), `compute_wrapup_lead`, `deadline_take_control`, `claude_turn_pid`, `cost_session_begin/record/update` |
| `ledger.py` | `_cost_write`, `cost_sample`, `cost_count`, `cost_p90`, `cost_value` |
| `loop.py` | the prelude, `cleanup_artifacts`, `clear_scratch_at_iteration_start`, `land_witness`, `write_loop_env_snapshot`, `took_control_this_iteration/inferred`, `record_close_out_sample`, `run_once` (the CLI turn of today: `run-phase.sh <prompt-file>`), `memo_stats_line`, the exit trap, the loop-temp dir and `phasekit` PATH shim, the mode resolution, the loop-start recovery, the main `while`, the no-verdict request |
| `plan.py` | `_phase_plan_py`'s heredoc, verbatim |
| `ctx.py`, `jsonio.py` | the shell globals in one namespace; jq-compatible JSON read/write |

The process model is still today's (one process per phase, `run-phase.sh` per
turn): the state machine of design §2 (continue-after-landing, `TurnRunner`,
structured verdict) is stage 2.

## Not yet ported (stage 2/3 worklist)

(Stage 2 closed the turn, the modes and the re-entries; `docs/c1/STAGE2.md` holds the current list.)

Each absence says so out loud (`run-until-done: C1 stage 1: … is not yet ported`)
when it would have run; none is silent.

- **turn.py / loop.py (stage 2):** the completion turn guard —
  `completion_guard_observe`, `completion_guard_watch`, `completion_guard_start`,
  `completion_guard_stop`, `completion_guard_ended_turn` (7821-7963) and the
  run_once observe after the turn; `committed_record_claims` is ported but has
  no caller yet. Continue-after-landing, `TurnRunner`, the structured verdict.
- **modes.py / prompt.py (stage 2):** light and maintenance modes —
  `light_verify_configured`, `compose_light_prompt`, `compose_maintenance_prompt`,
  `compose_contracts_prompt`, `write_light_escalation`,
  `maybe_escalate_light_commit`, `run_light_final_review`. Stage 1 REFUSES a
  light/maintenance run (exit 1, one line) rather than run it as standard; a
  project with `contracts.yaml` runs without the contracts prompt prefix (one line).
- **cli.py (stage 3):** `phasekit_verify`, `phasekit_scope`, `_name_status_json`,
  `model_env_differences`, the `verify` / `scope` / `visual-changes`
  re-entries of `run-until-done.sh` (stage 1: exit 2 with one line).
- **refusals.py (stage 3):** `roadmap_open_refusals` + `record_roadmap_open_refusal`,
  `rules_register_refusals` + `record_rules_register_refusal`,
  `acceptance_ledger_refusals` + `acceptance_ledger_base` +
  `record_acceptance_ledger_refusal` (`keep_bad_ledger_out` keeps its guard),
  `lint_refusals` + `record_lint_refusal` (the tool-missing WARN is ported),
  `rotate_learnings`; the `once` mode of every `record_*_refusal` (the wrap-up's
  no-second-attempt dedupe). Each keeps the bash's inert guard; when the
  feature is on it prints one `C1 stage 1:` line and refuses nothing.
- **gate.py (stage 3):** `hermetic_tests_advisory`, `scaffold_reads_advisory`.
- **loop.py advisories (stage 3):** `check_for_scaffold_update` (skipped with a
  line when `.scaffold/manifest.json` exists), the LEARNINGS size advisory's
  text (one line instead).
- **hooks.py (stage 3):** untouched — the bash hooks still run.
- **runner.py (stage 3):** `enrich-project.py`'s runner harness.

## White-box tests (mapping)

`Primitives` (24) and `FootprintPrimitives` (7) drove bash functions by name.
They now run **unchanged in body and assertions** against the ported Python
functions through `tests/_core_bridge.py`, which exposes each under its bash
name with the bash calling convention (exit status, the NUL-separated
snapshot files). Same test name → same fact → now judged on `phasekit_core`.

| Old test | New test | Fact (module) |
|---|---|---|
| `Primitives.*` (24) | same name, via the bridge | the journal, memos, deferral keys, derivation, kill probe, synthesis (`journal`, `gate`, `commit`, `landing`) |
| `FootprintPrimitives.*` (7) | same name, via the bridge | snapshot, diff, json, restore (`gate`) |
| `StructuralPins.test_the_runtime_image_pins_a_modern_jq_and_the_suite_can_run_inside_it` | unchanged (not loop text) | the image pins jq |
| `StructuralPins.test_docs_name_the_record_and_the_field` | unchanged | the docs name the record |
| `StructuralPins.test_the_gate_measures_its_footprint_around_the_command_and_restores_before_the_verdict` | `CoreStructuralPins.` same name | snapshot → pending → command → snapshot → probe → restore → clear → verdict order; settle before recovery; literal pathspecs (`gate`, `loop`, `wrapup`) |
| `StructuralPins.test_no_jq_filter_uses_a_variable_named_label` | `CoreStructuralPins.` same name | no jq in the core; the records keep the key `label` |
| `StructuralPins.test_the_contract_declares_the_footprint_keys_and_the_convention` | `CoreStructuralPins.` same name | contract keys + the rule marker in `gate.GATE_FOOTPRINT_RULE` |
| `StructuralPins.test_the_wrapup_commit_keys_the_deferrals_it_sweeps` | `CoreStructuralPins.` same name | prepare before stage (`wrapup`) |
| `StructuralPins.test_the_red_memo_is_honoured_only_at_loop_start` | `CoreStructuralPins.` same name | stranded-only red memo; 5 walk-context resets |
| `StructuralPins.test_the_synthesized_completion_has_no_wall_clock_field` | `CoreStructuralPins.` same name | deterministic synthesis |
| `StructuralPins.test_only_land_boundary_advances_the_record` | `CoreStructuralPins.` same name | one caller of `boundary_advance` |
| `StructuralPins.test_every_entry_point_calls_land_boundary` | `CoreStructuralPins.` same name | three contexts; no landing helper called from the loop |
| `StructuralPins.test_the_record_is_transient_and_hidden` | `CoreStructuralPins.` same name | vocabulary + contract |
| `StructuralPins.test_the_watchdog_names_the_step_it_interrupted` | `CoreStructuralPins.` same name | mark killed before the commit attempts |
| `StructuralPins.test_the_verify_gate_consults_the_memo_after_the_contracts_gate` | `CoreStructuralPins.` same name | contracts, VERIFY_SKIP, memo order |
| `StructuralPins.test_commit_from_artifact_normalizes_deferral_keys_before_staging` | `CoreStructuralPins.` same name | prepare before stage and gate |
| `StructuralPins.test_the_final_unrecorded_discriminator_requires_no_completion_touch_since_the_approval` | `CoreStructuralPins.` same name | oldest-blob anchor, rev-list range |
| `StructuralPins.test_record_writes_are_locked_and_tmp_files_live_under_logs` | `CoreStructuralPins.` same name | lock, tmp under logs, mtime-keeping rewrite |
| `StructuralPins.test_commit_from_artifact_normalizes_both_artifacts_but_only_unlanded_ones` | `CoreStructuralPins.` same name | both artifacts, unlanded only |
| `StructuralPins.test_iteration_start_begins_a_new_boundary_after_cleanup` | `CoreStructuralPins.` same name | cleanup → begin → marker |
| `StructuralPins.test_the_label_is_read_from_the_marker_only_inside_boundary_begin` | `CoreStructuralPins.` same name | two readers of the marker |
| `StructuralPins.test_the_sequence_keeps_every_gate` | `CoreStructuralPins.` same name | every gate on the commit path |
| `StructuralPins.test_completion_is_terminal_at_every_landing_site_and_the_loop_top` | `CoreStructuralPins.` same name | four sites end in `finish_complete`; loop-top order |

The 19 bash-text originals stay in the file, skipped with
`C1 stage 1: rewritten in stage 1 — CoreStructuralPins.<name>`. Totals: 31
white-box tests rerun unchanged via the bridge, 2 unchanged, 19 rewritten,
0 skipped-to-a-later-stage.

## Deviations (`C1-DEVIATION` in code)

1. `_phase_plan_py` runs as `python3 -I -B -c <runpy boot> ENGINE_DIR …` with the
   project as cwd; the bash's `python3 -` put the project directory on
   `sys.path`, the core does not (a project module can no longer shadow the
   stdlib in the plan reader). Output identical.
2. `git commit`'s own stdout/stderr is captured and re-emitted after the
   command instead of streaming (same bytes, same streams; interleaving with
   other output can differ).
3. Light and maintenance modes refuse to run (exit 1) until stage 2 instead of
   running; the `verify`/`scope`/`visual-changes` re-entries exit 2 until stage 3.
4. The wrap-up's `record_*_refusal … once` dedupe is absent: an unchanged
   refusal at wrap-up spends a breaker attempt it would not have spent.
5. JSON edge values the matrix never meets: invalid UTF-8 in a record is
   written as raw bytes (jq substituted U+FFFD); integers beyond 2^53 and
   float spellings follow Python's `json`, not jq 1.7's.
6. The deadline watchdog is a forked Python child (`os.fork`) instead of a bash
   subshell — same timers, same log, same `kill -0` parent check.
7. `PHASEKIT_TRACE=1` traces the shim only (there is no bash body to trace).

## Matrix status at the end of stage 1

`python3 -m unittest tests.test_boundary_state` — **94 tests, OK (19 skipped:
the bash-text StructuralPins, each rewritten as `CoreStructuralPins.<name>`)**
in BOTH layouts:

- `PHASEKIT_TEST_LAYOUT=vendored` (default): Ran 94 in 252 s, OK (skipped=19).
- `PHASEKIT_TEST_LAYOUT=pinned`: Ran 94 in 251 s, OK (skipped=19).

That is every generated `KillPointMatrix` case (all seven entry points:
iteration kill at every pre/post seam, stranded-fresh, catch-up, watchdog,
watchdog-late, wrap-up, pacing), `Regressions`, `CompletionIsTerminal`,
`TerminalRuleBounds`, `GateFootprint`, `SupervisingIterationLabel`, the 31
white-box tests through the bridge, and the 19 rewritten pins.

The other 36 `LAYOUT_MODULES` were not run in stage 1 (not its gate): many
extract bash blocks from `scripts/run-until-done.sh` and will need the same
treatment (bridge or rewrite) — design §8's classification is stage 2/3 work.
