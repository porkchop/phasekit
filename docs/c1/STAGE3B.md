# C1 stage 3, part B: the leftovers and the whole suite

Design: foundry-meta `designs/DESIGN-phasekit-core-rewrite.md` §1.1, §5.1, §6, §7, §8, §11 (D-C1-2). Branch
`c1-core` (stage 3A = 618c4b8). Nothing here is released before stage 5. `docs/c1/STAGE3A.md` stands; this file
closes its "Not yet ported (stage 3 part B)" list.

## What part B delivers

| Piece | Replaces (395cd98) / new |
|---|---|
| `refusals.py` | `roadmap_open_refusals` + `record_roadmap_open_refusal` (3612-3699), `rules_register_refusals` + `record_rules_register_refusal` (3701-3749, 4292-4320), `acceptance_ledger_refusals` / `acceptance_ledger_base` / `keep_bad_ledger_out` + `record_acceptance_ledger_refusal` (3751-3850, the keep-out WARN text verbatim), `lint_refusals` + `record_lint_refusal` (3869-3966), `rotate_learnings` (1886-2091). Every `record_*_refusal` takes `once` (the wrap-up's dedupe: a refusal of these very lines already standing spends no breaker attempt) — **closes C1-DEVIATION 4**. The landing chain (`landing_refusals`) now records every refusal in the bash order. |
| `learnings.py` (new) | `rotate_learnings`' heredoc `ROTATE_PY` (1894-2081) moved verbatim, run as the bash ran it: a child `python3` in the project, stdout+stderr together (deviation 1's `-I` boot, as the plan reader). |
| `gate.py` | `hermetic_tests_advisory` (5886-5912; the two EREs are constants `HERMETIC_TEST_PATH_ERE` / `HERMETIC_HISTORY_READ_ERE`, byte-identical to `contracts/interface.json` `facts.hermetic_tests`, pinned by `test_declared_surface.HermeticTests`) and `scaffold_reads_advisory` (5914-5951; the `scaffold_reads`/`process_reads` record, null on a failed scan), once per session after the gate, never for `VERIFY_INVOKER=model`. |
| `loop.py` | `check_for_scaffold_update` (93-142, with `PHASEKIT_CANONICAL_ORIGIN`; `sort -V` as a digit-run key), the LEARNINGS size note (8029-8048, both texts). |
| `wrapup.py` | the wrap-up's roadmap / rules / ledger / lint arms (7395-7442) and their handoff branches (7544-7553) — stage 2 computed them and dropped the result. |
| `cli.py` | `phasekit verify` calls `rules_register_refusals("verdict")` (it passed no mode: a tree with only a phase-update was judged as a verdict). |
| `runner.py` (new) | `scripts/enrich-project.py`'s runner harness, moved verbatim (see below). |
| `scripts/run-until-done.sh` | the vendored refusal (D-C1-2, below). |
| `hooks.py` | the guard probe requires `shfmt` under the loop (design §5.1, below). |
| `.github/workflows/ci.yml`, `tests/install-shfmt.sh` (new) | CI installs the pinned shfmt before the tests (below). |

### The checkers run in process (design §6)

`refusals.run_tool(tool, argv, stdin_text)` runs `scripts/phasekit-roadmap.py added`, `phasekit-rules.py check`,
`phasekit-spec.py check` and `phasekit-lint.py check` **in the loop's process** (`runpy.run_path(…, run_name=
"__main__")` with `sys.argv` set, stdout/stderr captured, stdin fed; `SystemExit` is the exit code, any other
exception is exit 1 with its traceback on the captured stderr). All four are import-safe: module level is
constants only; `phasekit-lint.py`'s one global (`_SCAFFOLD_PATHS`) is reset by each call and every call loads a
fresh module. **No checker needed the subprocess fallback.** Two programs stay children, as in the bash:
`learnings.py` (the rotation heredoc — the bash ran it as `python3 -` in the project; its relative paths and
`sys.exit` are its contract) and `phasekit-surface.py scaffold-reads` (the bash bounded it with `timeout 60`;
an in-process call cannot be bounded). **New C1-DEVIATION 13:** an in-process checker runs under the loop's
interpreter flags (`-I -B`: no PYTHON* environment, no user site, no bytecode) where `python3 <tool>` honoured
them.

### runner.py — the decision (design §6)

Design §6 lists `runner.py` (≈ 250 lines) as replacing "`enrich-project.py` `runner_argv`/`_supervise`/
`_run_project_gate`/`_project_land` on `phasekit-launch.py`", and the release commit as deleting
`enrich-project.py`'s runner half and moving its installer half to `legacy/`. Part B does the move and leaves the
deletion/`legacy/` split to the release:

- `phasekit_core/runner.py` = `enrich-project.py` at 395cd98 lines 1538-2969 (the upgrade gate's section through
  `_prune_empty_parents`: the gate policy, `runner_argv`, `_supervise`, `_run_project_gate`, `run_upgrade_gate`,
  `run_project_gate`, the whole `land --in-runner` harness and `_project_land`), 2984-3022 (`_snapshot`,
  `_restore`, `_pending_dir`) and `VERIFY_DEST_PATH` / `VERIFY_STUB_SENTINEL` / `verify_gate_is_stub`
  (4022, 4039-4052) — **verbatim**; the one body change is the launcher's path (`scripts/phasekit-launch.py`
  found from the package's engine instead of the script's own directory). 1,526 lines (1,026 code): the move is
  the harness as it is; the ≈ 250 target was a rewrite budget, not a move's.
- `enrich-project.py` keeps the installer and loads every name from the package (`_load_runner`, one
  `globals().update`), so `enrich.run_upgrade_gate` & co. are the one definition its callers
  (`phasekit-pin.py`, `phasekit.sh`) and tests see. Without the package the installer exits naming the
  incomplete engine (as for the launcher). `wc -l scripts/enrich-project.py`: **4,798 → 3,338**.
- Pins that read `ENRICH` for the harness now read `runner.py` (`test_verify_in_runner`/`test_land_in_runner`
  OneComposer: one `"docker", "run"` composer, in runner.py; none left in the installer);
  `test_interface_manifest` reads `runner.py` as standing for `scripts/enrich-project.py` (the contract still
  names the installer, which loads it — no contract edit) and keeps it out of the loop's sources;
  `test_declared_surface`'s commit sweep skips it (an installer harness, not a loop commit surface).

### The vendored refusal (D-C1-2) — the fact used

`scripts/run-until-done.sh` refuses, **exit 2**, one stderr line naming `` `phasekit migrate --pin <tag>` ``,
before anything runs (no artifact, no commit; the `verify`/`scope`/`visual-changes` re-entries too), when
**`PHASEKIT_PROJECT_DIR` is unset AND `$ROOT_DIR/.scaffold/manifest.json` is a file**.

Why that fact: the design's literal rule ("`PHASEKIT_PROJECT_DIR` unset ⇒ refuse") would refuse the suite's
vendored TEST layout (ENGINE_DIR == ROOT_DIR, no `PHASEKIT_PROJECT_DIR`) and a phasekit checkout running its own
tree. What only an INSTALLED vendored project has is the manifest `enrich-project.py` writes; it is the same
fact `phasekit-pin.py migrate` requires ("has no .scaffold/manifest.json: not a vendored phasekit project") and
`cmd_init` refuses on. A pinned project whose tree still carries a manifest is not refused (`PHASEKIT_PROJECT_DIR`
is set). Three fixtures plant a manifest to exercise the scaffold-reads advisory
(`test_scaffold_reads.TheLoopRecordsItAndStaysGreen` ×2, `test_project_tests.TheLoopRecordsIt`): they now run
pinned (`H.Repo(…, pinned=True)`) in both layouts.

Tests: `tests/test_engine_outside.py VendoredRunTargetRetired` (refused with the line for the loop and two
re-entries; a tree without a manifest still runs; a pinned project with a manifest is not refused; the contract
declares it). Contract: new convention `vendored-run-target` (marker `phasekit migrate --pin <tag>`, declared in
the shim) carrying `"retired": "v1.0.0 (C1, design 1.1, D-C1-2): the vendored layout as a RUN target …"` — the
design's fourth retirement; exit code 2 of `run-until-done.sh` and `PHASEKIT_PROJECT_DIR`'s default name it.

### The probe requires shfmt (design §5.1)

`hooks.probe_main` under the loop (`PHASEKIT_ARTIFACTS_DIR` and `PHASEKIT_ITER_MARKER` both set) first requires
`shfmt_path()` (no usable parser ⇒ `FAIL no usable shell parser under the loop: shfmt (mvdan/sh v3.15.0) is not
installed …`), then that the guard ALLOWS a plain read (`git status`, exit 0) — without it a guard that refuses
everything (which a parser-less guard does under the loop) passes the two refusal checks and proves nothing.
Either failure is the existing fail-closed path: `run-phase.sh` refuses the turn, exit 7, no model call.
Interactive probes are unchanged. Tests: `test_engine_outside.PluginDispatcher`
`test_under_the_loop_the_probe_requires_shfmt` (runs without shfmt) and `…_passes_with_shfmt`.

Host-without-shfmt behaviour: every pinned loop run goes through the probe, so `_layout.Layout.env()` (pinned)
and `test_engine_outside`'s `HostLoopPinned` / `GuardFailsClosed` skip with `_layout.NEEDS_SHFMT`
("needs shfmt (design 5.1): …"), never fail. `EngineFixture.env` forwards `PHASEKIT_SHFMT`.

**CI:** `tests/install-shfmt.sh <dir>` reads `SHFMT_VERSION` and `SHFMT_SHA256_AMD64` from the Dockerfile's `ARG`
lines (one source), downloads the release asset, `sha256sum -c` BEFORE `chmod`, asserts `--version`, runs one
parse, and prints `PHASEKIT_SHFMT=<path>`; both CI jobs (`test`, `pinned-layout`) run it into `$GITHUB_ENV`
before their test steps. Pinned by `test_hook_corpus.TheImageCarriesThePinnedParser.
test_ci_installs_the_same_pinned_parser_before_every_test_step` (the sed patterns match the Dockerfile lines, the
digest check precedes chmod, the step precedes every test step in both jobs, and a host `PHASEKIT_SHFMT` binary
has the Dockerfile's amd64 digest). The workflow was not run (no push).

## The fixture pattern (the known red)

`tests/test_ui_check.py`'s pinned engine copied a file list with `scripts/run-until-done.sh` and without
`phasekit_core/`, so `ui-check --update --phase` died `No module named 'phasekit_core'`. One helper now carries
the package with the shim: **`tests/_layout.py put_core(engine)` / `copy_engine_files(engine, rels)`** —
`Layout.put` (every LAYOUT_MODULE), `test_ui_check._Project` (both layouts) and `test_verify_in_runner`'s pinned
engine (stage 2's hand copy, replaced) use it. `test_phasekit_launch.ReviewR1` (the installer copied alone)
carries the package for the runner harness. `test_ui_check` joins `LAYOUT_MODULES` (it builds engines through the
layout helper; `test_engine_outside.LayoutCoverage` requires it). Other hand-built engines in the suite
(`test_engine_outside`'s store, `test_contracts_*`) install whole engines, not file lists.

## Contract edits (`contracts/interface.json`, surgical)

- env: `PHASEKIT_VERDICT_ARTIFACTS` kind `both` → `exported` and its `read_by` (the retired
  `require-verdict.sh` only) removed; `.claude/hooks/require-verdict.sh` left the `read_by` of
  `PHASEKIT_ARTIFACTS_DIR` and `PHASEKIT_ITER_MARKER` (the retired hook reads nothing);
  `PHASEKIT_LAND_TIMEOUT_SECONDS` declared (consumed, read by the loop's `phasekit land` client, default 3600,
  not forwarded; distinct from `land --in-runner`'s 1800 s bound) — 102 → 103 names.
- `PHASEKIT_PROJECT_DIR` default and run-until-done exit code 2 name the vendored refusal; new convention
  `vendored-run-target` (retired, above).
- Not edited: conventions whose `declared_in` names a shim. One mapping, `tests/_core_bridge.py declared_text`
  (shim text + the package; a hook shim + `hooks.py`; asserting the shim still names its module), serves every
  test that reads a `declared_in` file; three markers that lived in bash comments are now in docstrings
  (`iteration N phase P:` in `commit.compose_commit_message`, `artifacts/iterations/<N>/<phase>.json` in
  `write_phase_evidence`, the two test-rule markers in `gate.scaffold_reads_advisory`). Found, pre-existing at
  395cd98, not changed: `declared-surface` names `scripts/phasekit-surface.py`, which does not carry its marker
  (no test reads that pair).

## Deviations (`C1-DEVIATION` in code)

- **Closed: 4** (the wrap-up's `once` dedupe).
- **New 13:** in-process checkers run under the loop's `-I -B` (above).
- Open: 1, 2, 5, 6, 7, 8, 9, 10, 11, 12 as in STAGE1-3A.

Latent bash behaviour found and reproduced (not in kickoff §10): none new — the one candidate (the wrap-up
appeared to clear a roadmap refusal) was the bash's `_wshape` holding the roadmap lines too; the port keeps both
standing.

## The skipped pins (all `C1 stage 3:` skips are gone)

Every `@unittest.skip("C1 stage 3: …")` across `tests/` was rewritten as a Python assertion of the same fact
against the package (by driving the ported function — `tests/_core_bridge.py call_core` / a fresh-python driver
— or, for order and wiring facts, `inspect.getsource` of the ported function), or re-pointed when the
fact moved (the conventions' declaring text, `declared_text`). None was retired as a lost fact; the retirements
are of bash-only mechanics, each named in the test: `test_learnings_budget` (the rotation runs
`refusals.rotate_learnings`), `test_verify_memo_env.test_garbage_counters_read_as_zero` (the counters are ints in
`ctx.S`, no shell text to garble), `test_deadline_watchdog.ForkVisibility` (rewritten, not retired: an AST
call-graph pin over the forked child's reach — the bash's definition-order hazard is gone, the class of "a name
the kill path cannot resolve" is not). The `needs shfmt` skips are conditional (renamed from `C1 stage 3:` to
`needs shfmt (design 5.1): …`) and do not fire on a host with the parser.

By the numbers (skips decorated `C1 stage 3:` at 618c4b8 → now): roadmap 14, rules 13, ledger 6, learnings 6
classes, deferral once 1, declared surface 20, loop owns commits 11, iteration facts 4, branch squash 4, watchdog
4, v060 8, v066 4, contracts gate 6, completion order 4, nudge 3, scaffold lock 1, output discipline 1, scaffold
reads 3, project tests 4 — **all run**. Group rewrites were fanned out to three helper sessions (test files only;
every package change is this session's) and reviewed here.

**`C1 stage 4:` skips: exactly one** — `tests/test_downstream_lint.py
test_the_core_package_meets_the_downstream_lint`: `phasekit_core/` is in `ALWAYS_INSTALLED_FILE_PATHS` (a vendored
install ships it) but is written to the engine's style, not a downstream ruff config (~700 lines over 100
columns, 2 unchained raises in `hooks.py`). With D-C1-2 the release decides whether a vendored install ships the
package at all (`legacy/` pins the vendored on-ramps to the last bash release); if it does, it is reflowed then.
The shipped scripts keep the lint.

Other skips in the suite (unchanged, not stage 3): `test_boundary_state` 19 (the stage-1 bash-text twins, each
`C1 stage 1: rewritten … CoreStructuralPins.<name>`), `test_ui_check` 9 (the BROWSER tier, image only).

## The whole suite

Module by module first (73 modules; the 38 `LAYOUT_MODULES` in both layouts; 112 runs, 3,085 tests, host,
`PHASEKIT_SHFMT` = the v3.15.0 amd64 release binary, digest verified): 8 runs red, all fixed in commit 942c38c and
re-run green — the last readers of the loop's bash text (`test_commit_gate_v048`, `test_push_credentials`,
`test_verify_memo_env`), the runner move (`test_m9_self_check`'s synthetic engine, `test_declared_surface`'s
commit sweep), the vendored refusal (`test_verify_in_runner` vendored: `phasekit verify` in an installed vendored
project now refuses first), and the package's downstream lint (above).

| Module | vendored | pinned | this stage |
|---|---|---|---|
| `test_ac_convention` | 5: OK | — | pass (unchanged) |
| `test_adopted_checks` | 22: OK | — | pass (unchanged) |
| `test_boundary_state` | 94: OK (skipped=19) | 94: OK (skipped=19) | pass (unchanged) |
| `test_branch_squash` | 42: OK | 42: OK | rewritten/edited |
| `test_claude_md_imports` | 13: OK | — | pass (unchanged) |
| `test_commit_gate_v048` | 5: red → fixed, re-run OK | — | rewritten/edited |
| `test_completion_commit_order` | 8: OK | 8: OK | rewritten/edited |
| `test_completion_key_order` | 6: OK | 6: OK | pass (unchanged) |
| `test_contracts_awareness_v070` | 21: OK | 21: OK | pass (unchanged) |
| `test_contracts_gate_v070` | 40: OK | 40: OK | rewritten/edited |
| `test_contracts_mount_v070` | 24: OK | — | pass (unchanged) |
| `test_contracts_v070` | 28: OK | — | pass (unchanged) |
| `test_deadline_watchdog` | 54: OK | 54: OK | rewritten/edited |
| `test_deadman_handoff` | 13: OK | 13: OK | pass (unchanged) |
| `test_declared_contract` | 18: OK | 18: OK | pass (unchanged) |
| `test_declared_surface` | 33: red → fixed, re-run OK | 33: red → fixed, re-run OK | rewritten/edited |
| `test_deferral_shape` | 15: OK | 15: OK | rewritten/edited |
| `test_doc_ownership` | 23: OK | — | pass (unchanged) |
| `test_docs_current_practice` | 4: OK | — | pass (unchanged) |
| `test_downstream_lint` | 4: red → fixed, re-run OK | — | rewritten/edited; 1 `C1 stage 4:` skip |
| `test_engine_outside` | 84: OK | 84: OK | rewritten/edited |
| `test_evidence_optin` | 12: OK | 12: OK | pass (unchanged) |
| `test_forward_env` | 9: OK | — | pass (unchanged) |
| `test_guard_scope` | 45: OK | 45: OK | pass (unchanged) |
| `test_hook_corpus` | 10: OK | — | rewritten/edited |
| `test_hook_registration_sync` | 10: OK | — | pass (unchanged) |
| `test_installer` | 11: OK | — | pass (unchanged) |
| `test_interface_manifest` | 25: OK | — | rewritten/edited |
| `test_iteration_facts` | 44: OK | 44: OK | rewritten/edited |
| `test_land_in_runner` | 33: OK | 33: OK | rewritten/edited |
| `test_landing_rules_v0300` | 34: OK | — | rewritten/edited |
| `test_learnings_budget` | 73: OK | 73: OK | rewritten/edited |
| `test_lint_checker` | 43: OK | — | pass (unchanged) |
| `test_loop_owns_commits` | 75: OK | 75: OK | rewritten/edited |
| `test_m9_manifest` | 27: OK | — | pass (unchanged) |
| `test_m9_self_check` | 4: red → fixed, re-run OK | — | rewritten/edited |
| `test_meta_retired` | 4: OK | 4: OK | pass (unchanged) |
| `test_multiphase_invariance` | 15: OK | 15: OK | pass (unchanged) |
| `test_mutation_run` | 24: OK | — | pass (unchanged) |
| `test_no_verdict_retry` | 15: OK | 15: OK | pass (unchanged) |
| `test_output_discipline` | 18: OK | 18: OK | rewritten/edited |
| `test_phase_bound_v0320` | 14: OK | — | pass (unchanged) |
| `test_phasekit_launch` | 30: OK | — | rewritten/edited |
| `test_post_completion` | 29: OK | 29: OK | pass (unchanged) |
| `test_project_sessions` | 16: OK | — | pass (unchanged) |
| `test_project_tests` | 24: OK | 24: OK | rewritten/edited |
| `test_prompt_split` | 17: OK | — | pass (unchanged) |
| `test_push_credentials` | 24: red → fixed, re-run OK | — | rewritten/edited |
| `test_require_verdict_hook` | 19: OK | 19: OK | pass (unchanged) |
| `test_roadmap` | 66: OK | — | rewritten/edited |
| `test_roadmap_completion` | 21: OK | 21: OK | rewritten/edited |
| `test_rules_landing` | 17: OK | 17: OK | rewritten/edited |
| `test_rules_register` | 56: OK | — | rewritten/edited |
| `test_run_until_done_v060` | 55: OK | 55: OK | rewritten/edited |
| `test_run_until_done_v066` | 12: OK | 12: OK | rewritten/edited |
| `test_scaffold_lock` | 22: OK | 22: OK | rewritten/edited |
| `test_scaffold_reads` | 18: OK | 18: OK | rewritten/edited |
| `test_session_bounds` | 11: OK | — | pass (unchanged) |
| `test_session_resume` | 27: OK | 27: OK | pass (unchanged) |
| `test_spec_ledger` | 22: OK | 22: OK | rewritten/edited |
| `test_stack_profiles` | 27: OK | — | pass (unchanged) |
| `test_status` | 6: OK | — | pass (unchanged) |
| `test_suite_tmpdir` | 7: OK | 7: OK | pass (unchanged) |
| `test_tests_measure` | 42: OK | — | rewritten/edited |
| `test_turn_c1` | 21: OK | 21: OK | pass (unchanged) |
| `test_ui_check` | 27: OK (skipped=9) | 27: OK (skipped=9) | rewritten/edited |
| `test_ui_landing` | 11: OK | 11: OK | pass (unchanged) |
| `test_upgrade_commits` | 19: OK | — | pass (unchanged) |
| `test_upgrade_gate` | 73: OK | — | rewritten/edited |
| `test_verify_in_runner` | 40: red → fixed, re-run OK | 40: OK | rewritten/edited |
| `test_verify_memo_env` | : red → fixed, re-run OK | — | rewritten/edited |
| `test_version_awareness` | 7: OK | — | pass (unchanged) |
| `test_wrapup_nudge_hook` | 42: OK | 42: OK | rewritten/edited |

Then the whole suite, once each, in the background (`python3 -m unittest discover -s tests -p 'test_*.py'`):

- **plain** (`PHASEKIT_SHFMT` set): `Ran 1923 tests in 1262.757s` — **`OK (skipped=29)`**, exit 0.
- **no-identity** (the release runbook's `env -u EMAIL -u GIT_AUTHOR_NAME … HOME=$(mktemp -d) GIT_CONFIG_NOSYSTEM=1
  GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=user.useConfigOnly GIT_CONFIG_VALUE_0=true`):
  `Ran 1923 tests in 1262.259s` — **`OK (skipped=29)`**, exit 0.

The 29 skips = 19 + 9 above + the one `C1 stage 4:`. Not run here: the runner image (`verify-in-container.sh`;
no docker in this session) and CI (no push).

## Size

`wc -l phasekit_core/*.py`: **11,062** (3A: 8,849; +2,213 — `runner.py` 1,526 moved, `learnings.py` 193 moved,
the rest the refusals/advisories/probe). Code-only (blank, comment and docstring lines excluded; same counter as
3A): **8,681** (3A: 7,142) — of which `runner.py` 1,026 and `learnings.py` 149 are moves, so the loop's own code
grew 364 (refusals + advisories + the scaffold nudge + the probe rule). `wc -l scripts/enrich-project.py`:
**4,798 → 3,338**. Design §6 budgets ≈ 3,300 for the whole package; with hooks (3A's finding) and the moved
harness the acceptance re-set after stage 3 stands as the kickoff's.

## Remaining (stage 4)

- **Contract parity:** the declared retirements are the contract's only diff (now four: the Stop hook trio, the
  no-verdict retry, the schema kinds, the vendored run target) — a diff of `contracts/interface.json` 395cd98 →
  tip, entry by entry, plus the added names (`PHASEKIT_SHFMT`, the stage-2 four, `PHASEKIT_LAND_TIMEOUT_SECONDS`)
  in the release record's consumer table (design §7).
- **The orchestrator's contract test** (`test_phasekit_interface_contract.py`, 1,093 lines) against this
  engine's contract.
- **The deletion pass** (the release commit): `require-verdict.sh` with its installer fixtures, the docs that
  still describe the Stop hook / `PHASEKIT_STOP_BLOCK_LIMIT`, `enrich-project.py`'s installer half to `legacy/`
  (design §6), and the downstream-lint decision for `phasekit_core/` (the one `C1 stage 4:` skip).
- **`code-metrics.py` AFTER** record; the runner image rebuilt and `verify-in-container.sh` green (shfmt pin,
  `tests.test_hook_corpus`); CI green with the shfmt step.
- **Review** of stages 1-3 (cross-agent), against design §10's list.
