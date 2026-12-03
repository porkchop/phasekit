# C1 stage 2 — the turn

Design: foundry-meta `designs/DESIGN-phasekit-core-rewrite.md` §2, §4, §6, §8; kickoff §7 stage 2 row.
Branch `c1-core` (stage 1 = 91ee807). Nothing here is released before stage 5. Stage 1's record
(`docs/c1/STAGE1.md`) stands; this file supersedes its "Not yet ported" list.

## What stage 2 delivers

| Module | Replaces (395cd98) / new |
|---|---|
| `turn.py` | `run_once` (7965-7996) as `TurnRunner` (Protocol, design §4.1) + `CliTurnRunner`; the completion turn guard `completion_guard_observe/_watch/_start/_stop/_ended_turn` (7842-7963), `_completion_commit_time` (3166-3172); NEW: the verdict reconciliation (§4.2), the `phasekit land` service while a turn runs (§4.3), `BASH_MAX_TIMEOUT_MS` for a bounded session |
| `prompt.py` | `compose_light_prompt`, `compose_maintenance_prompt`, `compose_contracts_prompt`, `light_verify_configured`, `write_light_escalation`, `maybe_escalate_light_commit`, `run_light_final_review` (texts byte for byte); NEW: `VERDICT_REASK_PROMPT` (§4.2 case 4) |
| `cli.py` | `phasekit_verify` (5564-5743), `phasekit_scope` (5470-5553), `_name_status_json` (5555-5562), `model_env_differences` (5767-5801), the `visual-changes`/`verify`/`scope` re-entries (7998-8027); NEW: `phasekit land` client + server (§4.3) |
| `verdict-schema.json` | NEW: the verdict schema (engine file, registered) |
| `loop.py` | the mode resolution (8075-8125), the light review and escalations at every landing site, the completion-guard reading after every turn, the reconciliation + re-ask, `pacing_threshold` (8432-8449) |
| `wrapup.py` | `promote_deadman_baton` (the loop-start promotion, 8160-8172, factored out unchanged) |
| `commit.py` | `evidence_driver` (5280-5290) |
| `scripts/run-phase.sh` | `--json-schema` (from `PHASEKIT_VERDICT_SCHEMA`), the result event's `structured_output` captured to `PHASEKIT_VERDICT_OUT`, the rules as `--append-system-prompt-file` (`artifacts/logs/.system-rules.md`, rewritten only when its bytes change); loud failure for an unreadable schema or a CLI without either flag |
| `scripts/phasekit.sh` | `land` routes to the loop's re-entry inside a turn (`PHASEKIT_LAND_DIR` set) |

**The matrix harness contract holds**: the loop still calls `scripts/run-phase.sh <prompt-file>` with ONE
positional argument; every new fact rides the environment (`PHASEKIT_VERDICT_SCHEMA`,
`PHASEKIT_VERDICT_OUT`, `PHASEKIT_LAND_DIR`, `BASH_MAX_TIMEOUT_MS`), so `STUB_RUN_PHASE` in
`tests/test_boundary_state.py` is unchanged.

### The verdict (design §4.2)

The CLI rejects a top-level `oneOf`/`anyOf`/`allOf` in a tool input schema (probed on claude **2.1.319**,
2026-12-03: `API Error: 400 … input_schema does not support oneOf, allOf, or anyOf at the top level`).
The schema is therefore ONE object — `verdict` (enum of the six verdict artifacts) + `artifact`
(the file's JSON) — and the loop enforces the oneOf: each session kind's required key
(phase-approval `phase`, project-complete `summary`, phase-blocked `reason`). The two loop-owned
kinds (`scope-refusal`, `light-escalation`) are in the enum because the design names six, but an
output naming one is never materialised (it reads as "no output").

Reconciliation per turn: artifact(s) written this turn AND output → the artifact on disk (a
disagreement is named on stderr, the file wins); artifact only → today's behaviour; output only →
the loop writes `artifacts/<kind>.json` from it (one stdout line) and the landing proceeds; neither
→ on a dirty tree, ONE re-ask in the same conversation (`continue` = `--resume <id>`) with
`VERDICT_REASK_PROMPT`, then exit 1 as before. The re-ask keeps today's gates exactly (no take-control,
no pending retry, no claiming committed completion, no verdict, dirty tree). The counts ride the
session's cost-ledger record as `verdict_sources` (the `phasekit-cost:` line is printed at arm time,
before any turn, so it cannot carry them).

### `phasekit land` (design §4.3)

The loop exports `PHASEKIT_LAND_DIR=artifacts/logs/land` to every turn and marks it `serving` while
the turn runs. `phasekit land [--tier]` (the model's Bash) writes `req-<id>.json` and waits; the loop
polls the running turn every 0.2 s and serves requests in ITS process: `cli.phasekit_verify(…,
invoker="land")` — the same preparation, refusals and staging as `phasekit verify`, then
`gate.run_verify_gate` with the loop's rules (`VERIFY_INVOKER="land"` behaves as the loop: footprint
restored, memo on green, `phase-verify-failed.json` + a breaker attempt on red; no 600 s skip). The
output goes back in `resp-<id>.json`; exit 0 green / 1 red / 2 refused or not served / 3 a gate
already in progress (the `busy` marker). The landing's own gate is then a memo hit on the same tree
(`tests/test_turn_c1.py LandRoundTrip`: one gate run per landing).

### Continue-after-landing (design §2)

The bash loop already ran every pass of a session in one process and resumed the run's conversation
by id for every pass after the first (v0.18.8); stage 1 ported that shape. Stage 2 makes the pacing
rule one named function (`loop.pacing_threshold`: max(floor, 1.2 × average pass, the ledger's pass
P90 once a pass is done)) and tests it. The phase bound needs no extra check after a REST: a landing
restarts its counters, and a checkpoint at the bound is refused at its own landing as before.

## Retirements (design §1.1)

| Retirement | Stage 2 |
|---|---|
| No-verdict retry's second prompt + witness line | **Done in code.** New prompt `prompt.VERDICT_REASK_PROMPT` (keeps the facts the tests pin: "without writing a verdict artifact", "already dead. Do not wait for it", phase-update first and "Almost always right"); new witness "re-asking once, in the same conversation, for the verdict" (tests updated: no_verdict_retry, session_resume, roadmap_completion, deadline_watchdog). The contract's loop exit 1 text names the structured verdict. |
| Stop hook, `.stop-hook-blocks`, `PHASEKIT_STOP_BLOCK_LIMIT` | **Pending to stage 3** (with `hooks.py`): unwiring `Stop` touches `plugin/hooks/hooks.json`, `templates/settings.template.json`, `run-phase.sh`'s probe key, `TRANSIENT_SIGNALS`, the contract's env/artifact/exit-code entries and `test_engine_outside`/`test_hook_registration_sync` — more than a surgical edit. Meanwhile the hook and the schema coexist harmlessly (the hook asks for the artifact, the schema for the output). |
| compact-reanchor | stage 3 (hooks) |
| vendored layout as a RUN target | stage 3/5 (the matrix still runs vendored as the default layout) |

## Contract edits (`contracts/interface.json`, surgical text edits)

- env added (4; 97 → 101): `PHASEKIT_VERDICT_SCHEMA`, `PHASEKIT_VERDICT_OUT`, `PHASEKIT_LAND_DIR`
  (kind `both`, set by the loop, read by run-phase.sh / phasekit.sh) and `BASH_MAX_TIMEOUT_MS` (kind
  `exported`, read by the CLI). All `container_forwarded: false` — the loop sets them inside the
  container per turn; `scripts/container-setup.sh` is unchanged. All four (and the per-turn names)
  are ignored by the verify memo's environment comparison (`cli._ENV_IGNORE`).
- artifacts: `phase-approval.json` and `phase-update.json` writers gain `scripts/run-until-done.sh`
  (the materialisation of case 3).
- exit codes: run-phase.sh `1` names the schema refusal and the missing-flag failure; the loop's `1`
  names "neither the artifact nor the structured verdict, after the one re-ask".

## Deviations (`C1-DEVIATION` in code)

- **Closed:** 3 (light/maintenance refused, the re-entries exit 2) — both run.
- **New 8:** the completion turn guard is a forked Python child (`turn.completion_guard_start`), as
  the watchdog (deviation 6) — same 0.5 s poll, same log, stdio detached, reaped at the turn's end.
- Open: 1, 2, 4, 5, 6, 7 as in STAGE1.md.

## Port fixes found by the stage-2 tests

- `refusals.deferral_shape_refusals` returned "" when every record's `deferrals` was not an array
  (the bash echoes those lines before its early return) — such a record LANDED instead of being
  refused. Fixed (`test_deferral_shape`).
- The shim did not name `PHASEKIT_LAND_NONCE`, so `phasekit land --in-runner`
  (`enrich-project.py land_witness_supported`) refused every landing as "predates the landing
  witness" (`test_land_in_runner`: 23 red). The shim now names it in a comment.

## Not yet ported (stage 3 worklist)

Each absence still says so out loud when it would have run.

- **hooks.py + parser (§5):** the three hooks still run as bash; the Stop-hook retirement above;
  compact-reanchor; the credential scrub of the model's shell (`GH_TOKEN`/`GITHUB_TOKEN`/`SSH_AUTH_SOCK`).
- **refusals.py:** `roadmap_open_refusals` + record, `rules_register_refusals` + record,
  `acceptance_ledger_refusals` + `acceptance_ledger_base` + record (`keep_bad_ledger_out`'s checkpoint
  text), `lint_refusals` + record, `rotate_learnings` (and the LEARNINGS start-note text); the `once`
  mode of every `record_*_refusal` (deviation 4).
- **gate.py advisories:** `hermetic_tests_advisory` (the `process_reads` record),
  `scaffold_reads_advisory` (the `scaffold_reads` record).
- **loop.py advisories:** `check_for_scaffold_update`.
- **runner.py:** `enrich-project.py`'s runner harness fold.
- **vendored refusal at the shim** (D-C1-2) — with the matrix moving to the pinned layout.
- **cli.py leftovers:** none of the design's list remain; `docs_size_advisory` is inline in
  `loop._body` (tests/test_prompt_split.py `DocsSizeAdvisory` extracts a bash function — not a
  LAYOUT_MODULE; to be rewritten with the whole-suite pass).
- **The rest of the suite:** `tests/test_interface_manifest.py` reads `scripts/run-until-done.sh` for
  the env names and constants the contract declares (7 red) — the consumer-table rewrite (design §8)
  is stage 3/4.

## White-box tests (mapping, stage 2)

Same test name → same fact → now judged on `phasekit_core`. Two drivers in `tests/_core_bridge.py`:
`call_core` (one ported function, a fresh process in the scratch repo, the bash globals set on `S`)
and `bash_prelude` (a body written in bash keeps its text: each loop function name becomes a bash
function running the Python one; globals exported in, `BRANCH_INTEGRITY_BLOCKED`/`LAST_GATE_RED`/
`WRAPUP_UNVERIFIED` sourced back; `PK_BRIDGE_VERIFY_STUB=1` reproduces test_branch_squash's stub).

| Module (import-broken in stage 1) | Rewritten how | Kept / skipped |
|---|---|---|
| `test_deadman_handoff` | the three legs call `wrapup.write_provisional_handoff`, `clear_provisional_handoff_on_exit`, `promote_deadman_baton` in-process; SourcePins read `loop._body`/`main`/`exit_trap` and `ctx.TRANSIENT_SIGNALS` | 13/13 |
| `test_deadline_watchdog` | `ComputeWrapupLead` → `call_core("watchdog.compute_wrapup_lead")`; `LastResortCommit`, `ReviewFindings0131`, `LastResortCommitAsTheForkSeesIt` → `call_core("wrapup.deadline_lastresort_commit")` (the real trailers and `_wip_phase_source` run where the narrow prelude stubbed them); the pins read the ported source; TakeControl* black-box unchanged | `ForkVisibility` (4) skipped: a bash-only definition-order hazard (the child is a Python fork of the whole module) |
| `test_branch_squash` | every body unchanged through `bash_prelude` (`branch.*`); `test_flag_off_push_path…`, `test_merge_back_parent_and_tree…`, `test_light_mode_labels…`, `test_checkpoints_never_squash`, `test_only_the_squash_moves_the_target_ref`, `test_work_branch_is_ensured_before_the_heal_commit` read the ported source | 4 loop-order pins skipped to stage 3 (their facts are `CoreStructuralPins`') |
| `test_learnings_budget` | imports again (`refusals.LEARNINGS_BUDGET_BYTES`) | the rotation classes skipped: `rotate_learnings` is stage 3 |

Other rewrites (same assertion, core source or bridge): `test_no_verdict_retry.StructuralTest` (4),
`test_post_completion.StructuralPins` (3), `test_completion_key_order.TheOrderingIsOneDefinition` (3),
`test_evidence_optin.EvidenceFilesEnabled` (3, bridge), `test_guard_scope` (1), `test_meta_retired`
(1, plan.py), `test_loop_owns_commits` (`PlannedTitleParsing`/`PlannedPaths` run plan.py as
`commit._plan` does; `ReviewRound7` feeds `gate.CREDENTIAL_TOKEN_RE` to `grep -E`), `test_suite_tmpdir`
(the one-exit-path pin), `test_deferral_shape` (the refusal-order pin), `test_run_until_done_v060`
(name pins read the shim + the package), `test_engine_outside` (the prompt corpus is `prompt.py`'s
constants), `test_prompt_split` (the rules file). New: `tests/test_turn_c1.py` (18: the four
reconciliation cases + invalid/loop-owned outputs, the land round trip green/red/outside a turn,
run-phase.sh's flags, the pacing rule), added to `LAYOUT_MODULES`.

## LAYOUT_MODULES classification (38 modules, both layouts)

| Module | tests | vendored | pinned | classification |
|---|---:|---|---|---|
| `test_boundary_state` | 94 | OK (skipped=19) | OK (skipped=19) | pass (19 skips = stage-1 bash-text twins) |
| `test_branch_squash` | 42 | OK (skipped=4) | OK (skipped=4) | rewritten (bridge); 4 pins → stage 3 |
| `test_completion_commit_order` | 7 | OK (skipped=4) | OK (skipped=4) | 4 pins → stage 3 |
| `test_completion_key_order` | 6 | OK | OK | rewritten (3) |
| `test_contracts_awareness_v070` | 21 | OK | OK | pass |
| `test_contracts_gate_v070` | 40 | OK (skipped=6) | OK (skipped=6) | 6 pins → stage 3 |
| `test_deadline_watchdog` | 54 | OK (skipped=4)\* | OK (skipped=4)\* | rewritten (call_core); ForkVisibility (4) → stage 3 |
| `test_deadman_handoff` | 13 | OK | OK | rewritten (in-process) |
| `test_declared_contract` | 18 | OK | OK | pass |
| `test_declared_surface` | 30 | OK (skipped=20) | OK (skipped=20) | 20 bash-extraction facts → stage 3 |
| `test_deferral_shape` | 15 | OK (skipped=1) | OK (skipped=1) | pin rewritten; port FIX; once-dedupe → stage 3 |
| `test_engine_outside` | 77 | OK | OK | prompt corpus = prompt.py |
| `test_evidence_optin` | 12 | OK | OK | rewritten (3, bridge) |
| `test_guard_scope` | 45 | OK | OK | rewritten (1) |
| `test_iteration_facts` | 44 | OK (skipped=5) | OK (skipped=5) | 5 → stage 3 (2 pins, ReviewRound5 bridge gap, hermetic advisory) |
| `test_land_in_runner` | 33 | OK | OK | pass (shim names PHASEKIT_LAND_NONCE) |
| `test_learnings_budget` | 73 | OK (skipped=71) | OK (skipped=71) | imports again; rotation → stage 3 |
| `test_loop_owns_commits` | 74 | OK (skipped=11) | OK (skipped=11) | 3 rewritten; 11 bash pins → stage 3 |
| `test_meta_retired` | 4 | OK | OK | rewritten (1) |
| `test_multiphase_invariance` | 15 | OK | OK | pass |
| `test_no_verdict_retry` | 15 | OK | OK | retirement: prompt facts kept, witness renamed; 4 pins rewritten |
| `test_output_discipline` | 18 | OK (skipped=1) | OK (skipped=1) | 1 pin → stage 3 |
| `test_post_completion` | 29 | OK | OK | 3 pins rewritten |
| `test_project_tests` | 24 | OK (skipped=4) | OK (skipped=4) | hermetic advisory (3) + 1 pin → stage 3 |
| `test_require_verdict_hook` | 29 | OK (skipped=3) | OK (skipped=3) | 3 wiring pins → stage 3 (hook retirement) |
| `test_roadmap_completion` | 21 | OK (skipped=14) | OK (skipped=14) | roadmap refusals → stage 3 |
| `test_rules_landing` | 17 | OK (skipped=13) | OK (skipped=13) | rules register → stage 3 |
| `test_run_until_done_v060` | 55 | OK (skipped=8) | OK (skipped=8) | name pins read core; 8 bash-syntax pins → stage 3 |
| `test_run_until_done_v066` | 12 | OK (skipped=4) | OK (skipped=4) | 4 pins → stage 3 |
| `test_scaffold_lock` | 22 | OK (skipped=1) | OK (skipped=1) | 1 pin → stage 3 |
| `test_scaffold_reads` | 18 | OK (skipped=3) | OK (skipped=3) | scaffold-reads advisory → stage 3 |
| `test_session_resume` | 27 | OK | OK | pass (witness renamed) |
| `test_spec_ledger` | 22 | OK (skipped=6) | OK (skipped=6) | acceptance ledger → stage 3 |
| `test_suite_tmpdir` | 7 | OK | OK | 1 pin rewritten |
| `test_turn_c1` | 18 | OK | OK | NEW (stage 2) |
| `test_ui_landing` | 11 | OK | OK | pass |
| `test_verify_in_runner` | 40 | OK | OK\* | pass (pinned fixture copies the package) |
| `test_wrapup_nudge_hook` | 42 | OK (skipped=3) | OK (skipped=3) | 3 pins → stage 3 |

\* The full run had 2 red WatchdogWiring pins in both layouts (a mid-run edit of `loop.py` made
`inspect.getsource` read new text against old line numbers) and 1 red pinned test_verify_in_runner
fixture (the pinned engine copy lacked `phasekit_core/`; fixed in the fixture). Both re-run green:
`python3 -m unittest tests.test_deadline_watchdog.{WatchdogWiring,LastResortCommit,ReviewFindings0131}`
in both layouts; `PHASEKIT_TEST_LAYOUT=pinned python3 -m unittest tests.test_verify_in_runner` (40, OK).
The rest of test_deadline_watchdog (TakeControl*, ComputeWrapupLead) was green in that full run.


Skip reasons are in the decorators, by name, each starting `C1 stage 3:`; nothing was deleted.

## Size

`wc -l phasekit_core/*.py`: 7,360 (stage 1: 6,081; +1,279). Code-only (blank, comment and docstring
lines excluded): 5,963 at the stage-2 test run (stage 1, same count: 4,939; +1,024); ~110 of the
added lines are `prompt.py`'s byte-for-byte prompt texts.
