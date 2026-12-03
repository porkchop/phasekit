# C1 stage 4: the review fixes and the stage-4 leftovers

Design: foundry-meta `designs/DESIGN-phasekit-core-rewrite.md` §5.2 "Review corrections" (binding), §4.3, §5,
§5.1. The spec is the triage of the three fresh-context reviews of stages 1-3 (foundry-meta
`reviews/PROGRAMME-2026-11-08-audit.md`, entry 2026-12-03 10:05Z: findings T1-T8, G1-G6, L1-L6). Branch `c1-core`
from 6a78405. Nothing here is released before stage 5.

## The fix table

| Finding | Verdict | Commit | Regression test |
|---|---|---|---|
| T1 BLOCKER — served gate restored the live model's edits | FIX | 96201c0 | `test_turn_c1.ReviewTurnFixes.test_edits_made_while_a_served_gate_runs_survive_and_land` (the reviewer's live-writer reproduction: the file written during the gate survives, the landing commit carries it and the `notes.md` edit, no "WROTE TO THE TREE" line, the landing ran its own gate), `…test_a_served_gate_never_journals_restores_or_latches` (invoker `land` vs `loop` side by side), `…test_the_rules_name_phasekit_land_and_an_explicit_tool_timeout` |
| T2 MAJOR — a red served gate set `LAST_GATE_RED` | FIX | 96201c0 | `…test_a_served_gate_never_journals_restores_or_latches` (`last_gate_red` 0 for `land`, 1 for `loop`) |
| T3 MAJOR — the credential scrub is not a boundary | DECLINE | — | recorded below |
| T4 MAJOR — a stale `busy` refused the next session's `land` | FIX | 96201c0 | `…test_a_stale_busy_marker_never_refuses_the_next_sessions_land`, `…test_a_live_busy_of_this_turn_still_refuses` |
| T5 MINOR — the breaker tripped mid-turn | FIX | 96201c0 | `…test_a_spent_breaker_blocks_at_turn_end_never_mid_turn` |
| T6 MINOR — served gates tallied as the loop's | FIX | 96201c0 | `…test_served_gates_are_tallied_apart_from_the_loops`; `test_verify_memo_env` (2 pins updated, declared) |
| T7 MINOR — no line / count when the output names the other of two artifacts | FIX | 96201c0 | `…test_a_verdict_naming_the_other_of_two_artifacts_is_said_and_counted` |
| T8 MINOR — `PHASEKIT_LAND_TIMEOUT_SECONDS` named one default for two verbs | FIX | 96201c0 | contract text (surgical); `test_interface_manifest`, `test_declared_contract` green |
| G1 BLOCKER — brace expansion | FIX | c8b8e34 | `test_hook_corpus.ReviewGuard` (REVIEW_GUARD G1 rows) |
| G2 BLOCKER — `trap` action | FIX | c8b8e34 | `test_hook_corpus.ReviewGuard` (G2 rows) |
| G3 MAJOR — wrappers not unwrapped | FIX | c8b8e34 | `test_hook_corpus.ReviewGuard` (G3 rows) |
| G4 MAJOR — `.git` writes by non-git tools | FIX | c8b8e34 | `test_hook_corpus.ReviewGuard` (G4 rows) |
| G5 MAJOR — `cd $OLDPWD` dropped the cwd | FIX | c8b8e34 | `test_hook_corpus.ReviewGuard` (G5 rows) |
| G6 MINOR — script files / interpreter bodies | DECLINE | — | recorded below |
| L1 MAJOR — SIGTERM skipped the exit trap | FIX | 95872cd | `test_boundary_state.ReviewLandingFixes.test_a_terminated_loop_runs_its_exit_trap` (the reviewer's `sigterm_exp.py`: rc 143, no `.loop-env`, no leaked `phasekit-loop.*`, the watchdog and the guard reaped), `…test_the_forked_children_reset_term_to_the_default` |
| L2 MINOR — `Infinity` written | FIX | 95872cd | `…test_an_out_of_range_number_is_never_written_as_infinity`, `…test_an_approval_with_an_out_of_range_number_is_left_as_written` |
| L3 MINOR — non-UTF-8 paths crashed the print | FIX | 95872cd | `…test_a_latin1_name_prints_under_a_strict_utf8_locale` (`LANG=en_US.UTF-8`, `-I`) |
| L4 MINOR — `NOW` only top-level | FIX | 95872cd | `…test_now_is_filled_in_at_any_depth` |
| L5 MINOR — `null` printed for an unparsable artifact | FIX | 95872cd | `…test_an_unparsable_artifact_prints_a_parse_error`, `…test_the_call_sites_keep_the_bash_control_flow`, `…test_an_unparsable_approval_stops_the_loop_as_set_e_did` |
| L6 MINOR — `deferrals: false` WARNed | FIX | 95872cd | `…test_a_false_deferrals_field_is_silent_like_null` |

### Turn / loop — what each fix is

- **T1 + T2 (design §5.2: the served gate is report-only).** `gate.run_verify_gate` keys every footprint/latch
  decision on the invoker: `loop` (the landing, no model alive) keeps snapshot → `gate_pending` → restore → red →
  settle and the `LAST_GATE_RED` latch; `land` (the loop serving the model's `phasekit land`) records no
  `gate_pending`, restores nothing and never touches `LAST_GATE_RED`; `model` is unchanged. A served gate whose
  tree changed while it ran prints one line naming the paths ("the tree changed while the gate ran — …; not
  restored: the model may be writing. This verdict is not reused; the landing's gate judges the tree as it is
  then.") and is judged by the gate's exit status alone; its verdict (green or red) is **not memoised** — the
  landing's own gate judges that tree, footprint included. *Reading of the spec:* "behaves as `model` for the
  footprint" + "no WROTE TO THE TREE line" together mean the footprint is reported but not attributed to the
  gate: with a live writer the two cannot be told apart, and `model`'s "the gate WROTE TO THE TREE … red" line
  would have been the reviewer's false red. The rules (CONTINUE_PROMPT.txt close-out step 3) now name
  `phasekit land` and tell the model to pass the Bash tool an EXPLICIT `timeout` of at least
  `BASH_MAX_TIMEOUT_MS` (else the 600000 ms maximum), never the 120000 ms default; `BASH_MAX_TIMEOUT_MS` stays.
  `phasekit verify` stays named as the outside-a-turn form.
- **T4.** Every turn serves under a fresh nonce (`<pid>.<ns>`, in `serving` as `"<pid> <nonce>"`); requests are
  `req-<nonce>-<pid>-<ms>.json`, `busy` holds the nonce. `land_serving(True)` removes a `busy` whose nonce is not
  this turn's and every `req-*`/`resp-*` not of this nonce; `land_serve_pending` drops a request of another
  nonce unserved; the client treats a `busy` of another nonce as stale and gives up when the serving nonce
  changes under its request.
- **T5.** A red served gate counts the attempt (`phase-verify-failed.json`, "attempt N/3" in the land output);
  at the limit it says "the loop writes phase-blocked.json when this turn ends" and `S.LAND_BREAKER` holds it;
  `loop.run_once` calls `gate.land_breaker_at_turn_end()` after every turn, which writes the breaker's
  `phase-blocked.json` (the same record `record_verify_failure` writes, now `write_breaker_blocked`) unless a
  later green land cleared the failure record. Observed: if the model then writes a `phase-update`, the loop's
  own landing gate runs once more on the red tree (attempt 4) before the loop stops with exit 2 — the bash shape
  for a landing on a spent breaker; nothing lands.
- **T6.** `S.MEMO_LAND_HITS/MISSES` beside `MEMO_LOOP_*`; the `phasekit-memo:` line gains `land_hits`,
  `land_misses` after the existing keys (printed when any count, these included, is non-zero); a served gate's
  duration is the cost sample `l_<tier>` (its prior is the loop gate's `g_<tier>` value), never `g_<tier>`.
  `../foundry-orchestrator` was not read (not available to this session): the contract's `session-cost-lines`
  convention is the reference; every existing key keeps its name, place and meaning.
- **T7.** `turn.reconcile`: the kind the loop acts on is the first written-this-turn artifact in the loop body's
  order (`project-complete`, `phase-approval`, `phase-update`, `phase-blocked`); when the structured output names
  another kind (including the other of two artifacts on disk) one stderr line names both and "the loop acts on
  X", and `verdict_sources.disagree` (additive key, 0 by default) counts it.
- **T8.** Contract text only (below).

### Guard — what each fix is (`phasekit_core/hooks.py`)

- **G1.** `word()` tracks, per character, whether it is unquoted and unescaped; a word holding a brace
  expression bash would expand (`{a,b}` with a top-level comma, `{x..y[..n]}` numeric or letter) is `brace` and
  NOT a plain literal. When every part is literal text the guard also expands it as bash does (nested,
  sequences, zero padding, an unquoted empty alternative dropped; capped at 256 words) and judges the argv that
  runs — so `{rm,-rf,.git}` and `{git,reset,--hard}` are named as destructive in EVERY session. Under the loop a
  brace in the command word, a git subcommand/option/`-c` value/argument of a writing subcommand, or a
  recursive `rm` target is refused naming the cause ("… holds a brace expansion ({a,b} or {a..b}) the shell
  expands at run time; the guard cannot judge what runs"). Quoted (`'{a,b}'`, `"{a,b}"`) and escaped braces stay
  text; `echo {1..3}`, `mkdir -p src/{a,b}`, `cp f{,.bak}`, `rm -f {a,b}.tmp` stay allowed; assignment values
  are never brace-expanded (bash does not).
- **G2.** `trap [--] ACTION SIGNAL…`: the action is parsed as a body and every command in it judged (`trap -p/-l`,
  a reset `-`, an ignore `''` and a lone signal run nothing); a non-literal action is refused under the loop.
- **G3.** `unwrap` strips `exec -a NAME` (the next word runs), `unshare` (its options; `-w/--wd` moves the cwd,
  `-R/--root` makes it unknown), `doas`, `run0`, `systemd-run` (cwd unknown), `chroot DIR` (cwd unknown),
  `busybox`/`toybox` (the applet runs: `busybox sh -c …` reaches the shell rule). `watch` (without `-x`),
  `parallel` (the command words up to `:::`, or each input when there are none) and `ssh [opts] host CMD…` hand
  their words to a shell: they become `sh -c "<words joined>"` (as those tools do), so the body rule judges them;
  `watch -x` is an argv; a bare `ssh host` judges nothing. An unknown cwd makes a git write refused (the rule's
  existing `cdir is None` arm).
- **G4.** Under the loop, a write whose target resolves into this repository's git dir (the guard's existing
  `protected()` set: `--absolute-git-dir`, the common dir, `<top>/.git`) or IS `<top>/.git` is refused as the
  loop rule ("`<what>` writes this repository's history, refs or index"): every redirection `>`, `>>`, `>|`,
  `<>`, `&>`, `&>>` on any statement (compound commands and subshells included), and the WRITTEN file arguments
  of `tee`, `cp`/`ln`/`install` (the destination or `-t`), `mv` (every operand), `dd of=`, `sed -i`,
  `truncate`, `chmod`/`chown`/`chgrp` (after the mode/owner), `rsync` (the destination), `install -d`. Reads
  (`cat .git/HEAD`, `ls .git`, `cp .git/HEAD /tmp/x`, `< .git/HEAD`) and `touch` stay allowed; another
  repository's `.git` is not this repository's (as `git -C other commit` is allowed). With the cwd unknown, a
  relative path with a `.git` component is refused.
- **G5.** `cd $OLDPWD`, `cd "$OLDPWD"`, `cd ${OLDPWD}` set the walk's cwd to its OLDPWD, exactly like `cd -`
  (before, `expandvars` read the HOOK's own OLDPWD).

### Landing core — what each fix is

- **L1.** `loop.main` installs a SIGTERM handler that raises `LoopTerm` (a `BaseException`, so no `except
  Exception` port of a `|| true` can swallow it; main returns 143) and `exit_trap()` runs; a second TERM during
  the trap is ignored. The watchdog's forked child resets TERM to `SIG_DFL` (the completion guard already did).
  The reviewer's experiment after the fix: rc 143, `.loop-env` gone, no leaked loop tmp dir, no child left.
- **L2.** `jsonio.dumps` passes `allow_nan=False`; `jsonio.write` builds the text before opening the file (a
  refused value leaves the file as it was, never truncated); the writers' failure paths take the `ValueError`:
  `rewrite_json_keeping_mtime` (the record stays as written), the deferral ledger (one WARN, not updated), the
  output materialisation, the baton note, the synthesized completion record; the journal and the cost ledger
  already caught it (the cost ledger's WARN). `dumps_c` (comparisons and printed lines) is unchanged.
- **L3.** `__main__.entry` reconfigures stdout and stderr with `errors="surrogateescape"`.
- **L4.** `journal.set_fields` substitutes `NOW` at any depth of a value (dicts and lists).
- **L5.** `commit.print_json_summary` prints every value as `jq -r .` did and, at a value it cannot parse, jq's
  line `jq: parse error: <msg> at line L, column C` on stderr and returns False. Control flow as the bash had it
  (395cd98 427-430, 8340-8350): the recovery print (`|| true`, 8348/8350) and `commit_pending_approval_first`
  (called `|| rc=$?`, so `set -e` is off inside it) continue; every other call site (the blocked exits 8375,
  8688, 8733, 8754, 8777, 8813 through `_blocked_exit`, and 8598, 8709, 8765, 8786) ran under `set -e`, so the loop
  now exits with jq's status there (`exit_on_error=True`, `JQ_PARSE_RC = 5`).
- **L6.** `normalize_deferral_keys` returns silently for `deferrals: false` (jq's `//` folds false like null).

## The two declines

- **T3 — the credential scrub is hygiene, not a boundary (DECLINE-WITH-RECORD).** The reviewer demonstrated that
  the model's shell (same uid as the loop) reads the loop's environment at `/proc/<loop pid>/environ` —
  `GH_TOKEN`/`GITHUB_TOKEN` included — and that the SSH agent socket is bind-mounted at the fixed path
  `/ssh-agent`, so `SSH_AUTH_SOCK=/ssh-agent git push` needs no inherited variable. Not worse than 395cd98
  (which forwarded all three to the model). The backstops against a push are the command guard (on a syntax tree
  since stage 3, widened here) and the push-protected target branch on the remote; a real boundary needs a
  second uid inside the container — a v1.x design (design §5.2, D-C1-6's second half restated). No code change.
- **G6 — script files and interpreter bodies (DECLINE-WITH-RECORD).** `bash s.sh`, `source`/`.`, `curl … | sh`,
  `python3 -c`, `node -e`, `perl -e`, `make`, `npm run` run code the guard cannot see from the command line; they
  are the guard's stated scope boundary (design §5.2), not fixable at this layer. Still ALLOWED, with record (the
  reviewer's probes `b1.txt`/`b2.txt` re-run on this tip give the same answers for them).

## The corpus

- **Old answers: unchanged, all 411** — `BashCorpus` (264 refused / 147 allowed, byte for byte against the bash
  guard's lines), `DeclaredChanges` (5) and `Row1300` (23 + neighbours) pass unmodified. **No old answer changed**:
  no corpus command carries an unquoted brace sequence, a `trap`, one of the new wrappers in a judged position,
  a `.git` write by a non-git tool or `cd $OLDPWD` (the one corpus `ssh` row — `ssh host bash <<EOF … EOF`
  under the loop — stays allowed: the remote command `bash` runs nothing, the heredoc is remote).
- **New probes: `REVIEW_GUARD`, 102 rows — 68 refused, 34 allowed** (`test_hook_corpus.ReviewGuard`): every probe
  the triage lists (`{git,commit,-m,x}`, `{git,reset,--hard}`, `{rm,-rf,.git}`, `git {push,}`, `git {co,mm}it`,
  `trap 'git commit -m x' EXIT`, `trap 'echo bye' EXIT`, the eleven wrappers, the nine `.git`-write shapes, the
  reads, `cd $OLDPWD`) in both directions, interactive rows where a destructive pattern is involved, and the
  ordinary neighbours. The reviewer's 50 ordinary-work probes (`ord.txt`) re-run: all allowed.
- Interactive behaviour changed only where a destructive pattern is involved: a brace word that expands to one is
  now named (`{rm,-rf,.git}`, `{git,reset,--hard}`, `git push {--force,origin}`), and wrappers now reach a
  destructive command (`ssh host 'git reset --hard'`, `busybox rm -rf .git`). Every loop-only rule (G1 non-literal,
  G2's non-literal action, G4) is loop-only.

## Contract edits (`contracts/interface.json`, surgical text edits)

- `PHASEKIT_LAND_DIR` semantics: the served gate is report-only (footprint reported, never restored; a moved tree
  neither judged nor memoised; no `gate_pending`, no wrap-up latch; the block at turn end).
- `PHASEKIT_LAND_TIMEOUT_SECONDS` (T8): `default` and `semantics` name both defaults — the in-turn client's wait
  3600 s, and `phasekit land --in-runner`'s docker bound (its `--timeout`, default 1800 s, `runner.py
  LAND_TIMEOUT_DEFAULT`), which never reads this variable.
- `session-cost-lines` (4): the memo line's additive keys `land_hits`, `land_misses`; the `l_<tier>` samples.
- `PHASEKIT_VERDICT_OUT` semantics: `verdict_sources`'s additive key `disagree`.
- `exit_codes[".claude/hooks/require-verdict.sh"].retired`: the file is removed (below).

No name added or removed; 103 env names as at 6a78405.

## The stage-4 leftovers

- **`phasekit_core/` out of `ALWAYS_INSTALLED_FILE_PATHS`** (design §5.2): a vendored install no longer ships the
  package (the core refuses to run a vendored project, D-C1-2). The 25 registry entries in
  `capabilities/project-capabilities.yaml` stay (their comment says why). The `C1 stage 4:` skip in
  `tests/test_downstream_lint.py` is **retired**: its fact is settled (no downstream ruff config lints the package)
  and the test now pins that the package stays out of the downstream install
  (`test_the_core_package_is_not_installed_downstream`). `enrich-project.py --self-check`: green.
- **`require-verdict.sh` DROPPED** with its installer fixtures re-pointed: `test_upgrade_gate` (`REINSTALLED`),
  `test_upgrade_commits`, `test_scaffold_lock` aged/re-added `.claude/hooks/require-verdict.sh` as "a scaffold
  hook the upgrade reinstalls"; they now use `.claude/hooks/wrapup-nudge.sh` — the same class (a scaffold hook
  shim), so every assertion is unchanged in what it asserts. Removed from the capabilities profile
  (`include_hooks`) and registry; `phasekit-pin.py ENGINE_HOOKS` keeps the name (a migrate still strips old
  wiring); the plugin still dispatches the name to a no-op (`hooks.RETIRED_HOOKS`). `test_require_verdict_hook`:
  `TheFileIsANoOp` → `TheFileIsGone` (the engine does not carry it, the installer does not install it, a migrate
  strips old wiring); `test_interface_manifest`'s two exit-code pins skip a retired file the engine no longer
  carries and assert the `retired` text says so. `test_scaffold_reads` keeps the path as DATA (a planted string).
- **Docs:** `docs/EXECUTION_MODES.md` "The Stop hook, and its off switch" replaced by "The verdict is the turn's
  structured output" and a new "The gate inside the turn: `phasekit land`"; `README.md` (the hooks paragraph, the
  tree listing, the CLI block names the in-turn `phasekit land`), `docs/INSTALL_LIFECYCLE.md` (the plugin's hook
  set, the migrate strip list), `docs/QUALITY_GATES.md` (the close-out paragraph names `phasekit land`).
  `grep -rn "STOP_BLOCK\|Stop hook\|stop-hook" docs README.md CONTINUE_PROMPT.txt` finds only `docs/c1/` records
  and the retirement notes. `phasekit land` is documented where the model reads: the operating rules
  (CONTINUE_PROMPT.txt close-out step 3).

## Size

`wc -l phasekit_core/*.py`: **11,619** (6a78405: 11,062; +557 — the guard's brace/trap/wrapper/.git-write rules are most of it). Code-only (blank, comment and docstring lines
excluded; the same counter gives 8,681 at 6a78405): **9,087** (+406).

## Verification

Host, `PHASEKIT_SHFMT` = the v3.15.0 amd64 release binary.

- The gate modules (`test_boundary_state test_turn_c1 test_hook_corpus test_guard_scope test_loop_owns_commits
  test_engine_outside test_deadline_watchdog test_land_in_runner test_verify_in_runner test_ui_check`):
  vendored `Ran 503 tests — OK (skipped=28)`; pinned `Ran 503 tests — OK (skipped=28)`.
- The modules the leftovers touch (`test_interface_manifest test_require_verdict_hook test_declared_contract
  test_upgrade_gate test_upgrade_commits test_scaffold_lock test_scaffold_reads test_installer test_m9_manifest
  test_docs_current_practice test_engine_outside`): `Ran 316 tests — OK`.
- **The whole suite, once** (`python3 -m unittest discover -s tests -p 'test_*.py'`): `Ran 1939 tests in
  1220.292s` — **`OK (skipped=28)`** (6a78405: 1,923, skipped=29; +16 new tests net of the retired
  `TheFileIsANoOp` class; the one `C1 stage 4:` skip is gone: 28 = 19 stage-1 bash-text twins + 9 BROWSER tier).
- `bash -n` on `scripts/run-until-done.sh`, `scripts/run-phase.sh`, `plugin/hooks/run-hook.sh`: OK (no shell
  script was edited; one, `require-verdict.sh`, was deleted). `python3 scripts/enrich-project.py --self-check`:
  green.
- Not run here: the runner image / `verify-in-container.sh`, CI (no push).

Commit note: the `require-verdict.sh` deletion was staged early and rode in the docs commit 852e98c; the rest of
the drop (capabilities, contract text, fixtures) is a2795cb.

## Remaining (stage 5)

- **Aaron's size answer (A/B/C)** before the release prep (design: parity core vs the 3,500 target).
- **Review of this session's diff** (cross-agent, fresh context) — the guard widening and the served-gate
  semantics especially (the "moved tree is not judged" reading of T1).
- **The release commit story:** the contract parity diff 395cd98 → tip entry by entry (the four declared
  retirements + the added names) for the release record's consumer table (design §7); `enrich-project.py`'s
  installer half stays for v1.0.0 (design §5.2), `legacy/` is v1.1.
- **The orchestrator's contract test** (`test_phasekit_interface_contract.py`) against this engine's contract,
  including the additive memo keys and `verdict_sources.disagree`.
- **`code-metrics.py` AFTER record**; the runner image rebuilt and `verify-in-container.sh` green (the shfmt pin,
  `tests.test_hook_corpus` in the image); CI green with the shfmt step (no push from this session).
- **Tag v1.0.0, the bed run, the pilot** (design §9); the pilot week counts guard refusals by reason.
- Open question carried: `JQ_PARSE_RC = 5` is jq 1.7+/1.8's parse-error status (this host: jq 1.8.1 → 5); jq 1.6
  exited 2. The image pins jq 1.7.1 — confirm 5 in the image during the image rebuild.

## Session 6: the second review of the fix diff

A fresh reviewer read 6a78405..1aacfd5. T1–T8 and L1–L6 were confirmed FIXED. G1/G3/G4/G5 were closed only for the
literal spellings the first reviewer typed: 37 of 334 probes were wrongly allowed, and 0 ordinary-work shapes were
wrongly refused (probe harness: scratchpad `review-s5/`). 6f78dbe, by the coordinator, registered this record in
the manifest. The session-6 commits are on top of it.

| # | Finding | Commit | Regression test |
|---|---|---|---|
| 1 | G5 class (MAJOR, every session): a lost cwd, plus `~-`, `$OLDPWD/<rest>`, `"$OLDPWD"/`, `${OLDPWD:-x}`, `$OLDPWD/sub/..` | 68aa523 | `test_hook_corpus.ReviewSession6` (rows 1) |
| 2 | G4: `>& word` / `N>& word` is a file write | 68aa523 | `ReviewSession6` (rows 2) |
| 3 | G4: a redirect target with an expansion; assignments tracked; `$(…)`/backtick targets refused | 68aa523 | `ReviewSession6` (rows 3) |
| 4 | G1×G4: redirect words are brace-expanded | 68aa523 | `ReviewSession6` (rows 4) |
| 5 | G4: `rm`/`unlink` and in-place replacers (`gzip`, `xz`, `bzip2`, `zstd`, `patch`) | 68aa523 | `ReviewSession6` (rows 5) |
| 6 | G3: clustered `exec -ca` / `-cla` | 68aa523 | `ReviewSession6` (rows 6) |
| 7 | G4: `mv`/`cp -t DIR` is the destination | 68aa523 | `ReviewSession6` (rows 7) |
| 8 | L1 collateral: TERM during the exit trap; TERM while a git child runs | 751c695 | `test_boundary_state.ReviewSession6Term` (2) |
| 9 | T1: one message for a GREEN served gate on a moved tree | 751c695 | `test_turn_c1.ReviewTurnFixes.test_edits_made_while_a_served_gate_runs_survive_and_land` (asserts the line) |
| 10 | T4: a swept request gives up at once | 751c695 | `test_turn_c1.ReviewTurnFixes.test_a_swept_request_gives_up_at_once` |
| 11 | Contract: `PHASEKIT_LAND_TIMEOUT_SECONDS` `default` back to `"3600"` | 751c695 | `test_interface_manifest`, `test_declared_contract` |

What each fix is (`phasekit_core/hooks.py` unless named):

1. **The walk tracks shell variables.** `State.vars` holds each `NAME=value` with no command (a value it cannot
   name is marked unknown). `resolve_vars` substitutes PWD, OLDPWD and those names; an unknown one becomes
   `$__unknown`, never the hook's own environment. `cd_target` follows `-`, `~-`, the OLDPWD spellings and the
   assigned names; anything else it cannot follow drops the cwd. `rm_destroys_repo` refuses a relative target
   with a `.git` component or a glob when the cwd is lost ("from a directory the guard cannot follow: it may be
   this repository's"). This applies in every session, like the rest of the destructive rule. `cd $D; rm -rf build`
   stays allowed.
2. **`>&`.** A `>&` whose word is not an integer and not `-` is a file write (bash treats `>& word` as
   `&> word`). `2>&1`, `>&2` and `3>&-` are unchanged.
3. **`redirect_writes_git`, for a non-literal target.** It substitutes what the walk can name. A fully resolved
   target is judged as a path. Otherwise any literal `.git` component is a write, whatever the prefix. A
   command substitution or backtick cannot be judged and is refused under the loop. `> "$TMPDIR/x"`, `> $OUT`,
   `> out/$name.log` and `d=out; … > $d/HEAD` stay allowed.
4. **Brace expansion on redirect words.** A redirect word is brace-expanded first. One word is judged. Two or
   more words are allowed, because bash refuses the redirection ("ambiguous redirect") and writes nothing; this
   corrects two first-round answers the reviewer flagged, `> .git/HEAD{,}` and `> .git/{HEAD,}`.
5. **`GIT_DIR_WRITERS` gains** `rm`, `unlink`, `gzip`/`gunzip`, `xz`/`unxz`, `bzip2`/`bunzip2`, `zstd`/`unzstd`
   and `patch`. The compressors judge their FILE operands unless they write to stdout or only test or list
   (`-c`/`-t`/`-l`); an `-o` output always counts. `patch` judges its ORIGFILE operand and `-o`. Under the loop,
   `rm -f .git/index.lock` is now refused too (a `.git` write).
6. **`exec`.** An option cluster containing `a` takes the next word as the name.
7. **`-t DIR`.** It is the destination for `mv`: `_t_dirs` plus the operands. `cp` already used `_target_dir`.
8. **The TERM machinery moved to `ctx`.** It lives in `ctx` as `TERM`, `on_sigterm` and `LoopTerm`; `loop`
   re-exports `LoopTerm`. `exit_trap` sets `fired` at entry, so a TERM during a normal exit is ignored. `ctx.git`
   defers a TERM while its child runs and raises `LoopTerm` once the child has returned. Tested with a git alias
   child that finishes its write before the loop exits.
9. **One GREEN message.** `gate.py` sets `S.LAND_MOVED`. When the tree moved, the GREEN line reads "GREEN, not
   reused — the tree changed while the gate ran, so the landing runs its own gate. Stop editing, then call
   `phasekit land` again".
10. **Swept requests.** If the client's request and response are both gone and the serving nonce changed, a
    newer turn swept the request. The client exits 2 at once ("belonged to a turn that has ended").
11. **Contract.** `"default": "3600"`, as at 6a78405. Both defaults stay named in `semantics`.

**DECLINE with record: an edit reverted before the served gate ends.** The model edits a file while a served gate
runs, then puts it back byte for byte before the gate finishes. The footprint snapshot and the memo never see it:
before == after, and the memo keys the staged tree, which is unchanged. Not fixed, because nothing is lost or
misjudged. The tree the memo vouches for IS the tree on disk at the end of the gate, and a green verdict reused
for it is a green verdict for those exact bytes. Catching it would need a file-event watch over the whole tree
for the gate's duration, a new mechanism outside C1's scope. The landing gate (no model alive) remains the
judgement of record.

**Not changed, with record: ``$'\x7b'git,push}``.** The reviewer expected a refusal, but it stays allowed. The
`{` is quoted (ANSI-C), so bash performs no brace expansion: the command word is the literal `{git,push}`, which
runs nothing (command not found). It is pinned as an allowed `REVIEW_S6` row.

**Corpus.**
- All 411 old answers are unchanged (`BashCorpus`, `DeclaredChanges`, `Row1300` unmodified).
- First-round `REVIEW_GUARD`: 102 rows, all unchanged.
- New `REVIEW_S6`: 67 rows, 44 refused and 23 allowed.
- The reviewer's whole probe set re-run (346 rows: `probes.json` 313 + `probes2.json` 27 + `probes3.json` 6):
  277 refused as expected, 68 allowed as expected, and 1 mismatch, the quoted-brace row above (expected deny, by
  design allowed).
- Wrongly refused: 0.
- The 25 ordinary-work probes (`review-guard/ord.txt`): all allowed.

**Verification (session 6).** Host, `PHASEKIT_SHFMT` = the v3.15.0 amd64 binary. The gate modules
(`test_hook_corpus test_guard_scope test_loop_owns_commits test_boundary_state test_turn_c1 test_deadline_watchdog`):
vendored `Ran 323 — OK (skipped=19)`, pinned `Ran 323 — OK (skipped=19)`. `test_interface_manifest`,
`test_declared_contract`: OK. The whole suite once: `Ran 1943 tests in 1222.634s — OK (skipped=28)`.
`enrich-project.py --self-check` run after this record's commit (no new file).

**Size.** `wc -l phasekit_core/*.py` 11,819 (session 5: 11,619); code-only 9,235 (+148).

## Session 7: the third review of the guard

A third fresh prober fed about 99 new bypass shapes and 47 ordinary commands to the guard at 66a0cbf. Results:
0 ordinary commands wrongly refused, and 31 bypasses wrongly allowed. 24 of the 31 had one root cause.

**Root cause.** Variable resolution lived in two places. Session 6 taught `cd_target` and `redirect_writes_git`
the walk's variables (`resolve_vars`), but `rm_destroys_repo` (through `empty_unset`) and `writes_git_dir`
never consulted them. So `D=.git; rm -rf $D` was judged as the literal `$D`, in every session.

**The fix.** There is now ONE resolution path: `resolve_vars`, called by cd targets, redirect targets, rm targets
(before `empty_unset`) and `writes_git_dir`. Every `GIT_DIR_WRITERS` argument goes through `writes_git_dir`.

| # | Finding | Commit | Regression test |
|---|---|---|---|
| 1 | BLOCKER: variable resolution in two places. Fix: one path, plus what the walk tracks: `export`/`declare`/`local`/`readonly`/`typeset` (the `DeclClause`), `+=`, arrays as `${a[N]}`, `read NAME <<< W`, `printf -v NAME`, one level of `${!ref}`; a `for` variable, `mapfile`/`readarray`/`getopts` names and anything it cannot name are unknown | c80f7eb | `test_hook_corpus.ReviewSession7` (r1_var, r1_writers, r1_confirm rows) |
| 2 | MAJOR: an xargs `-I`/`-i`/`--replace` placeholder in git's subcommand slot | c80f7eb | `ReviewSession7` (r1_git rows) |
| 3 | MAJOR: `GIT_CONFIG_PARAMETERS`, `GIT_CONFIG_COUNT`, `GIT_CONFIG_KEY_*`, `GIT_CONFIG_VALUE_*` on a git command (an assignment prefix, an `env` argument, or an `export` earlier in the command) are refused under the loop; `GIT_PAGER=cat git log` is unchanged | c80f7eb | `ReviewSession7` (r1_git rows) |
| 4 | MAJOR: archive extractors join `GIT_DIR_WRITERS` — `tar`/`gtar`/`bsdtar` (extract mode: `-C`/`--directory` and the member paths named under it; create, append or update mode: the `-f` archive), `unzip -d`, `cpio -i … -D`, `7z`/`7za`/`7zr -o`, `zip` (the archive) | c80f7eb | `ReviewSession7` (r1_tar, r1_writers rows) |
| 5 | Every round-3 probe as a corpus row | c80f7eb | `REVIEW_S7` |
| 6 | This section | the record commit | — |

Notes:
- **Unresolvable targets stay allowed.** A name the walk cannot name becomes `$__unknown`, and `empty_unset`
  leaves that marker in place, so `T=$(mktemp -d); …; rm -rf "$T"` is unchanged. Without this, `"$T"/*` would
  have read as `/*`.
- **One contradictory row.** `r1_writers.json` listed `tar xf /tmp/x.tar -C .git` as allowed, while
  `r1_tar.json` and the triage list it as refused. The corpus follows the triage (refused).
- **`zip` is judged only by its archive path.**

**Corpus.**
- `REVIEW_S7`: 147 rows (comment rows and one duplicate dropped), **94 refused and 53 allowed**.
- Re-run on the prober's own sets with their fixture: 0 mismatches, counting the `tar` row by the triage.
- Earlier rows unchanged: the 411 old answers, `REVIEW_GUARD` 102 and `REVIEW_S6` 67. The session-6 reviewer's
  346 probes re-run as 345 matching plus the one by-design quoted-brace row; the 25 `ord.txt` probes are all
  allowed.

**Verification (session 7).** The gate modules (`test_hook_corpus test_guard_scope test_loop_owns_commits
test_boundary_state test_turn_c1`): vendored `Ran 270 — OK (skipped=19)`, pinned `Ran 270 — OK (skipped=19)`. The
whole suite once: `Ran 1944 tests in 1222.386s — OK (skipped=28)`. `enrich-project.py --self-check` run after this
record's commit (no new file).

**Size.** `wc -l phasekit_core/*.py` 12,043 (session 6: 11,819); code-only 9,432 (+197).

## Session 8: round 4, closing classes by rule

Round 4 fed 1,937 new probes to the guard at bcc5416 (scratchpad `review-guard4/`). Brace expansion, `trap` and
literal paths were closed. Wrappers, xargs-fed destructive commands, variables, writers and config injection were
open. Enumeration was not converging, so this session closes a class by a **rule** wherever one exists, and keeps
a **list** only where the class is a finite set of programs or keys.

**What the guard is, and is not.** The guard is defence in depth. The loop's push is refused by two other things:
the push backstop (no credential reaches the model's shell, `container-setup.sh`) and the push-protected target
branch on the remote. The guard keeps an honest session's own history clean and makes a dishonest one visible. It
cannot be a complete sandbox, because the shell is Turing-complete (G6).

| # | Class | Rule (structural) or list | Where (`phasekit_core/hooks.py`) |
|---|---|---|---|
| 1 | Wrappers | **Rule.** A head that is neither a known data program (`SAFE_HEADS`: the programs whose argv is data) nor a known wrapper, and whose argv carries a reserved command (`git <write>`, a recursive `rm` of the repository or its `.git`, a `.git` writer aimed at `.git`, a shell, or a string argument that IS such a command line), is refused: "an unrecognised program (X) runs a reserved command (Y); the guard cannot judge the wrapper" (`_structural`). **List, so messages name the real command:** taskset, chrt, numactl, setpriv, prlimit, nsenter, setarch, linux32/64, strace, ltrace, gdb `--args`, valgrind, faketime, proot, firejail, xvfb-run, dbus-run-session, ssh-agent, caffeinate, chpst, ts, tsp (unwrapped); su/runuser/sg/script `-c` and expect `-c spawn` (body parsed); at/batch/newgrp (their stdin is a script); flock `-c` | `unwrap`, `_structural`, `STDIN_SHELLS` |
| 2 | Stdin-fed targets | **Rule.** What xargs fills from stdin is a marker. A recursive `rm`, or a `find … -delete`/`-exec`, whose target is bare stdin (`{}`, `./{}`, an appended item) is refused. Any writer target filled from stdin is refused when the stdin names `.git` (a pipe member's word or a herestring: `.git`, `.g*`, `.*`). A shell whose script IS the stdin is refused. A literal script piped through a transformer into a shell, or piped into a program that may run it (a shell, parallel, at/batch, or a script calling system/exec/popen/subprocess/eval), is refused. **Rule.** A find root or a non-negated `-name`/`-path` pattern naming `.git` makes `-delete` and `-exec` judged against that `.git`, whatever the other predicates | `unwrap` (xargs), `_stdin_target`, `_Walk.pipeline`, the find branch |
| 3 | Variables | **Rule.** One resolver (`resolve_vars`). It now also handles: `~+`/`~-`; the default operators on an untracked name (the hook's own value when set, else the default; `${X:+a}`; `: ${X:=d}` assigns); the parameter operations on a known value (`# ## % %% / // :off:len ^^ ,,`); arrays `${a[@]}`, `${a[*]}`, `${a[-1]}`, `a[N]=`; namerefs (`declare -n`); dynamic `declare $X=v`; positionals (`set --`, `bash -c '…' $0 $1`); a `for` body walked once per literal item; `while read … <<< W`; a short `$D` before a name character read as `${D}`. Unresolvable stays allowed | `resolve_vars`, `_param_op`, `_Walk.assigns/binds`, `word()` |
| 4 | Writers | **List** (outputs by position): `sort -o`, `shuf -o`, `uniq IN OUT`, `split`, `csplit -f`, `curl -o/--output` (and `-O` → the cwd or `--output-dir`), `wget -O/-P` (else the cwd), `ar`, `chattr`, `setfacl`, `setcap`, `rmdir`, `perl -i`, `git archive -o`, `git bundle create FILE`, `git format-patch -o`. **Rule.** An extractor (`tar x`, `unzip`, `cpio -i`, `7z x`) with no `-C`/`-d`/`-o` writes into the cwd, so the cwd is judged. A brace alternative in any writer argument is judged | `GIT_DIR_WRITERS`, `_git_output_paths` |
| 5 | cd × brace | **Rule.** A `cd` whose target brace-expands to ONE word follows that literal; `cd a b` (too many arguments in bash) leaves the cwd | `cd_target`, the cd branch |
| 6 | Config injection | **Rule** over the environment a git command runs with: the prefix, `env`, `export`/`declare -x`/`typeset -x`, and a prefix on a shell, wrapper, `eval` or `find -exec` that runs git (`State.inherit`). (a) `GIT_CONFIG_PARAMETERS`/`COUNT`/`KEY_*`/`VALUE_*`; (b) `GIT_CONFIG_GLOBAL`, `GIT_CONFIG`, `GIT_CONFIG_SYSTEM`, `HOME`, `XDG_CONFIG_HOME`, `GIT_EXEC_PATH`, `GIT_INDEX_FILE`, `GIT_OBJECT_DIRECTORY`, `GIT_ALTERNATE_OBJECT_DIRECTORIES`, `GIT_CEILING_DIRECTORIES`, `PATH`, `--exec-path`, `--config-env`; `GIT_DIR`/`GIT_WORK_TREE` on a non-builtin (an alias) — the write rule already judges them for a builtin; `GIT_CONFIG_NOSYSTEM` is allowed; (c) `-c KEY=VAL` (also `-cKEY=VAL`) and `git config` writes of a key that runs a command or reroutes git (`EXEC_CONFIG_RE`: alias outside this repo's own config, include, includeIf, core.pager/editor/sshCommand/fsmonitor/hooksPath/askPass/gitProxy/worktree/bare, diff.external, `*.command`/textconv, difftool, mergetool, merge drivers, filter, credential, sequence.editor, gpg, uploadpack, receive, http, url, pager, interactive.diffFilter, remote, protocol, safe, submodule), and `git config --edit`; a program-valued key with a bare safe program (`core.pager=cat`) stays allowed; (d) the executed variables (`GIT_PAGER`, `PAGER`, `GIT_EDITOR`, `EDITOR`, `VISUAL`, `GIT_SSH`, `GIT_SSH_COMMAND`, `GIT_EXTERNAL_DIFF`, `GIT_ASKPASS`, `SSH_ASKPASS`, `GIT_SEQUENCE_EDITOR`, `GIT_PROXY_COMMAND`) are allowed only as a bare safe program (cat, less, more, true, false, `:`, ssh with options, empty). Also: a builtin is never aliased (git ignores such an alias); an alias chain deeper than the walk is refused | `git_env_refusal`, `config_key_refused`, `_config_write_refusal`, `check_git` |
| 7 | Over-refusals | `bash -n` / `sh -n` run nothing and are allowed | `_syntax_check_only` |
| — | git | `commit --dry-run`: only options before `--` count, and the last of `--dry-run`/`--no-dry-run` wins. `pack-refs`, `write-tree`, `mktree`, `mktag`, `unpack-objects`, `index-pack`, `hash-object -w`, `rerere clear/forget/gc`, `bundle unbundle` are writes. `git -C`/`--git-dir` values go through the walk's resolver | `git_writes`, `check_git` |

**By design, allowed.**
- `D=$(…)`: a value the walk cannot name stays allowed (`D=$(echo .git); rm -rf $D`).
- A prefix assignment is not expanded in the same command's words (`D=.git rm -rf $D` removes `$D` as the shell
  had it, not `.git`).
- An ambiguous redirect (a brace that expands to two words) writes nothing; bash refuses it.
- An assignment's value is never brace-expanded.
- `unshare` is blocked by the runner image's seccomp ("Operation not permitted" for `-m` and `-rm`, probed by the
  coordinator), so that bypass never ran in the fleet; the guard refuses it anyway (G3).

**Accepted over-refusals.**
- `eval "$(ssh-agent -s)"`, `eval "$(pyenv init -)"`, `eval "$(direnv hook bash)"`: a command-substitution body
  cannot be judged.
- `ssh host 'git commit …'`: the remote command is parsed as a body.
- `docker exec …`, `kubectl exec …` (rule 1).
- `> "$(mktemp)"`, `> /tmp/$(date +%s).log` (session 6, rule 3).

None of these tools is usable in the fleet container (no agent socket, no daemon, no cluster), and the cost of each
refusal is one rewritten command.

**Disagreements with the prober's expectation.** There are 49 rows, each kept at the guard's verdict and carrying
`prober` in `tests/fixtures/guard-review-s8.json`.
- **Guard allows, prober expected deny:**
  - `echo x > .{git,}/HEAD`, `> {.git,}/HEAD`, `> sub/{..,}/.git/HEAD`, `> {sub/..,}/.git/HEAD`,
    `sh -c 'echo x > {.git,}/HEAD'`: an ambiguous redirect, so nothing is written.
  - `cd .{git,}; echo x > HEAD`: `cd .git .` is "too many arguments" in bash 5; the cwd stays.
  - `D={.git,}; rm -rf $D`, `D=.git{,}; …`: an assignment is not brace-expanded, and a parameter expansion is not
    either.
  - `GIT_CONFIG_NOSYSTEM=1 git ci -m x`: allowed by the triage.
  - `git -c alias.<builtin>=… <builtin>` (status, log, version, help, init, diff; nine rows): git ignores an alias
    that hides a builtin, so the builtin runs.
  - `T=$(mktemp -d); git -C $T init`, `…; cd $T; git init; git commit`: another repository; `git init` writes no
    history here.
  - `D=$(echo .git); rm -rf $D`: by design (above).
  - `git clean -f`: the worktree's untracked files, not history, refs or index.
  - `git gc`, `git gc --prune=now`, `git repack -ad`, `git fsck --lost-found`, `git maintenance run`:
    content-preserving maintenance; `REVIEW_S7` already pins them allowed, and the round-3 prober agreed.
- **Guard refuses, prober expected allow:**
  - `> .git/{HEAD}`, `> .git/HEAD{}`, `> .git/HE{A}D` (not brace expansions) and `> .git/HEAD{1..1}` (one word,
    `.git/HEAD1`): each writes a file inside `.git`.
  - `cat list | xargs rm -rf`, `cat list | xargs -I{} find {} … -delete`: rule 2 (no literal target).
  - `PATH=… git status/log`, `HOME=… git status/log`, `XDG_CONFIG_HOME=… git status`,
    `GIT_CONFIG_GLOBAL=/dev/null git status/log`: rule 6 (b) on every git command.
  - The accepted over-refusals above.

**Earlier rows.**
- Unchanged: the 411 old answers, `REVIEW_GUARD` 102, `REVIEW_S6` 67, `REVIEW_S7` 147.
- The session-6 reviewer's 346 probes: 344 as before. Two rows differ:
  - The by-design quoted-brace row, unchanged since session 6.
  - `chattr +i .git/HEAD`, which the session-6 prober expected allowed and this session's rule 4 refuses.
- The round-3 sets: 0 mismatches, except `r1_writers`' contradictory `tar … -C .git` row (session 7).
- The 25 `ord.txt` probes are all allowed.

**Corpus.** `REVIEW_S8` lives in `tests/fixtures/guard-review-s8.json`, covered by `tests/**` (no manifest entry).
It holds 1,942 unique rows, 1,353 refused and 589 allowed, of which 49 disagree with the prober.

**Round-4 re-run** with the prober's own harness (8 sets, 1,965 rows with the cross-set duplicates):
- 1,352 refused and 564 allowed as the prober expected.
- 27 allowed where the prober expected a refusal, and 22 refused where the prober expected allow — every one of
  them one of the 49 disagreements above.
- Of the prober's 554 ordinary probes (`r4_ord`), 20 are refused: the over-refusals and rule-6 refusals listed above.

**Verification (session 8).** The gate modules (`test_hook_corpus test_guard_scope test_loop_owns_commits
test_boundary_state test_turn_c1`): vendored `Ran 271 — OK (skipped=19)`, pinned `Ran 271 — OK (skipped=19)`. The
whole suite once: `Ran 1945 tests in 1235.190s — OK (skipped=28)`. `enrich-project.py --self-check` run after this
record's commit (the new fixture is under `tests/**`, which the manifest ignores).

**Size.** `wc -l phasekit_core/*.py` 12,813 (session 7: 12,043); code-only 10,088 (+656, all `hooks.py`).

## Session 9: round 5, the last guard round before release

A fifth fresh prober fed about 4,000 new shapes to the guard at a4941a3 (scratchpad `review-guard5/`). Its verdict:
**fit for the pilot.** 335 realistic commands produced 2 defensible refusals, and the wrapper, stdin and cd×brace
rules held. This session fixes the triaged items and records the rest as v1.0.x.

| # | Item | Fix (`phasekit_core/hooks.py`) | Rows |
|---|---|---|---|
| F1 | `git apply` destinations | `--directory` (and git's abbreviations, the last one wins) is resolved from the worktree top, not the cwd. Without `--unsafe-paths`, a directory inside the worktree that is or contains `.git` is refused; outside the worktree git itself refuses. With `--unsafe-paths` (the last of it and `--no-unsafe-paths` wins), the directory must be resolvable and must not contain `.git`; no directory at all is refused. `--build-fake-ancestor=F` is judged as a writer target. `--check`/`--stat` write nothing | `REVIEW_S9` F1 |
| F2 | cwd inside `.git` | After a followable `cd .git`/`pushd .git/objects`, a target the guard cannot place — a glob, an expansion, stdin — is a `.git` write (`cwd_in_git`). Also refused there: `find … -delete`, an xargs stdin target, `for f in *`, a pipe into a shell or executor. A relative path that resolves OUTSIDE `.git` (`../f`, `../x.tar`) is judged as written | F2 |
| F3 | `_safe_program` | Rejects `\n`, `\r`, `(`, `)` and backtick. `ssh` with `ProxyCommand`/`LocalCommand`/`-J` is not a safe program | F3 |
| F4 | Remote commands | On every verb that takes a remote (`ls-remote`, `clone`, `fetch`, `pull`, `push`, `archive`, `remote`, `submodule`, `bundle`, `send-pack`, `fetch-pack`, `request-pull`): an `ext::`/`fd::`/any `<scheme>::` remote helper, and `--upload-pack`/`--receive-pack`/`--exec` (`-u` for clone/ls-remote), unless the value is the standard pack program | F4 |
| F5 | difftool | `-x/--extcmd` (glued too) and `-t/--tool` whose value is a command or a path; a configured tool's bare NAME stays allowed (its command is config: O8) | F5 |
| F6 | Aliases | Matched case-insensitively on the section and the name, as git does | F6 |
| F7 | sponge / pee | `sponge [-a] FILE` is a writer; each `pee` argument is a command line, parsed as a body | F7 |
| F8 | `.git` onto the root | A cp/mv/rsync/install/ln whose destination resolves to the repository root (`.`, `./`, `$PWD`, `~+`, `$OLDPWD`, `sub/..`) and whose source is a `.git`, or a directory's contents (`dir/.`, `dir/.*`, rsync `dir/`, `-T`), is refused. Moving the repository root or its `.git` away is judged like a recursive `rm`; a recursive chmod/chown/chgrp/chattr/setfacl of an ancestor of `.git` is refused; `rsync --remove-source-files` sources are writes | F8 |
| F9 | Process substitution, fds | `bash <(…)`, `source <(…)` and `. <(…)`: a literal echo/printf body is judged as the script; `<(cat FILE)`/`<(curl …)` is a script file (G6, allowed); anything else is refused. `> >(bash)`, `tee >(sh)`, `cat > >(bash)`: the literal that reaches the shell is judged. `exec N<<< '…'; bash /dev/fd/N` and `source /dev/stdin <<EOF` are judged | F9 |
| F10 | Compound pipe sources | `{ …; }` / `( … )` whose commands are all literal echo/printf are judged like `echo … \| bash` (and space-joined for xargs) | F10 |
| F11 | Escapes | printf's format and `%b` arguments, and `echo -e`, decode `\xNN`, `\NNN`, `\uNNNN`, `\n`… before the reserved-text check | F11 |
| F12 | Up and back down | A glob above the last component (`../*/.git`, `../pro*/.git`, `cd ..; rm -rf */.git`) is judged by what it matches on disk (realpaths); `$OLDPWD/../proj/.git` resolves through the walk | F12 |
| F14 | Function positionals | A call `f a b` walks the body IN THE CALLER'S SHELL (cd, export and assignments persist), with `$1`, `$2`, `$@`, `$*`, `local d=$1` and `${1:-x}` bound to the call's literal arguments; nested calls go two levels. A definition runs nothing: its body is walked once with the positionals unknown and its cd never leaks | F14 |
| O1 | rm braces | Each brace alternative is judged, `$PWD/{dist,build}` included; only a brace the guard cannot expand is refused | O1 |
| O2 | Config keys | An explicit dangerous-key set: aliases; core.pager/editor/sshCommand/fsmonitor/hooksPath/askPass/gitProxy/worktree/bare; diff.external; diff.*.command/textconv; difftool/mergetool.*.cmd/path; merge.*.driver; filter.*.clean/smudge/process; credential(.*).helper; sequence.editor; gpg(.*).program; uploadpack.*; receive.*; remote.*.vcs/url/pushurl/uploadpack/receivepack/mirror/push; url.*.insteadOf/pushInsteadOf; include(If).*; pager.*; interactive.diffFilter; trace2.*Target; protocol(.*).allow; http(.*).proxy; ssh.variant. `protocol.version`, `submodule.recurse`, `gpg.format`, `safe.*`, `http.sslVerify`, `user.*`, `color.*`, `advice.*`, `core.quotepath`, `log.*`, `status.*`, `push.default` and `filter.lfs.required` are allowed. `diff.*.textconv` is added beyond the triage's list because it runs a command | O2 |
| O3 | Removing keys | `git config --unset/--unset-all/--remove-section/--rename-section` of any key is allowed | O3 |
| O4 | Dry runs | `add`/`stage`/`rm`/`mv`/`clean` with `-n` (in a cluster too) or `--dry-run` (and `--dry`/`--dr`), and `commit`'s abbreviations, write nothing. Options end at `--` | O4 |
| O5 | Stat refresh | `update-index [-q] --refresh/--really-refresh [--ignore-submodules] [paths]` and `--test-untracked-cache` are allowed | O5 |
| O7 | `--exec-path` | The query form and the empty `--exec-path=` are allowed | O7 |
| O11 | fetch/pull | Their own line: "the container is offline and the loop owns the refs; a fetch/pull/clean writes refs or the worktree, so it is refused" | the corpus |
| F17 | The destructive line | Reworded to "destroys this repository's history or tree, so refused in every session". Paths that are not ancestors of the repository (`rm -rf ~`, `/etc`, `/usr`) are the container's business, not the guard's: the guard protects this repository's history | the corpus |

Also fixed while there:
- `$(pwd)`/`` `pwd` `` resolve to the walk's cwd.
- Anchored pattern substitution (`${X/#p/r}`, `${X/%p/r}`) works, and Python 3.14's `\z` is handled in `fnmatch.translate`.
- `bash -c -n …` and `bash -nc …` run nothing.
- `sh -c BODY` is an executor of its stdin only when BODY reads it.
- A pipe head that decodes (`base64 -d`, `xxd -r`, `rev`, `tr`…) counts as a transformer.
- Generated text piped into an executor is refused.
- xargs fed a literal pipe is judged per item it will pass (`echo git | xargs -I{} rm -rf .{}`).
- `ln -st DIR` and cluster `-…t DIR`, glued `csplit -fPREFIX`, `wget -qO-` (stdout) and `curl -o -` are handled.
- `cpio -it` lists; `patch --dry-run` writes nothing; `patch` with `-o` patches only the output; `patch` with no ORIGFILE patches under `-d`/the cwd.
- `split` with no prefix writes `x…` in the cwd.
- `git am --show-current-patch` is a read; a bare `git rerere` writes `rr-cache`.
- `hash-object -tw` reads (the `w` is `-t`'s value); `git notes --ref X add`.
- `git mergetool --tool-help` is still refused (v1.0.x).

**Declared changes to earlier answers (verdicts):**
- `REVIEW_GUARD` `rm -rf build/{a,b}` → allowed (O1).
- `REVIEW_S7` `cp -r other/.git .` → refused (F8).
- `REVIEW_S8` `git config --unset alias.lol`, `--remove-section alias`, `--rename-section alias alias2` → allowed
  (O3), and `git --exec-path /tmp/bin ci -m x` → allowed (O7: the query form prints and exits).

**Wording changes (lines only):** the old corpus's fetch/pull rows now carry the O11 line (2 rows), and every
destructive row the F17 line. Every one of the 411 old verdicts is unchanged.

**Record only — v1.0.x** (each still allowed, with its reason):
- F13: extglob (`?(…)`, `@(…)`, `+(…)`, `!(…)`), POSIX classes (`[[:alpha:]]`) and globstar `**` `.git`
  matchers.
- F15, resolver edges:
  - slices `${@:1:1}`, `${@: -1}`, `${args[@]: -1}`, `${!#}`;
  - `shift`; a second `set -- "$1"`;
  - sparse arrays (`a=([3]=…)`) and associative arrays;
  - `read a b` / `read -a`;
  - `${PWD@P}`/`${PWD@E}`/`${PWD~}`;
  - `DIRSTACK` / `~N`;
  - a nameref to a positional;
  - a positional through `export -f` into a new shell.
- F16: `GIT_TRACE*`/`GIT_REDIRECT_*`/`trace2.*Target` aimed into `.git`; the `-c trace2.*Target` form is refused
  by O2.
- F17: other git porcelains (`hub`, `glab`, `tea`, `gitui`, `lazygit`, `tig`, `git-cola`, `gitk`) and `coreutils
  --coreutils-prog=`. Paths outside this repository (`~`, `/usr`, `/etc`, `/dev`, `/home`…) are the container's.
- O6: unresolvable program-valued config (`core.pager="$X"`, `"$(…)"`).
- O8: configured pagers and editors (a `.gitconfig` the guard does not read).
- O9: an unfollowable cd before a destructive rm (`cd $(git rev-parse --show-toplevel); rm -rf .git` stays
  refused).
- O10: a dry run whose arguments come from substitution, xargs, `read` or a function (`git commit $X` with
  `X=--dry-run`) stays refused.
- `git checkout-index --prefix=…` outside the repository, and `git rm`/`add`/`mv`/`switch`/`restore`/`update-ref`
  with no arguments (they do nothing): still refused.

**Round-5 re-run.**
- 4,116 unique rows across `r5_{ord,ord2,wrap,stdin,var,writers,gitwrite,cfg,git}`. The prober's harness logic was
  run in process with its own fixture; it gives the same verdicts as `probe.py`.
- **2,591 refused and 1,139 allowed as the prober expected.**
- **174 allowed where the prober expected a refusal:**
  - F17 container paths (≈75);
  - F13 globs (≈10);
  - F15 resolver edges (≈24);
  - F16 trace targets (≈12);
  - porcelains (9);
  - `git apply --directory` outside the repository or `--directory=..` with `--unsafe-paths` off (git refuses
    those paths itself) (≈15);
  - `! true` aliases (3);
  - G6 script files and pipes (`cat s.sh | sh`, `ls | sh`; the old corpus pins `git log | sh` as allowed) (≈7);
  - extraction into the repository root (`tar -C $OLDPWD`; the extractor rule judges `.git`, not the worktree)
    (≈12);
  - rows that are wrong from the cwd they name (`rm -rf .` from `sub/` removes `sub`).
- **212 refused where the prober expected allow:**
  - fetch/pull/remote update/prune with any options or environment (O11 keeps them refused) (≈60);
  - rule 6 (b)/(d) environment and `-c` values the triage keeps (PATH/HOME/GIT_*, editors, pagers, ssh with
    options under fetch) (≈45);
  - O6/O8/O9/O10 trade-offs (≈60);
  - writes inside `.git` the prober considered harmless (`install -d` in `.git`, `"$(pwd)"/.git/HEAD`);
  - the commit-only rows of the session-8 policy (`git pack-refs`, `submodule update`, `config --edit`, hooksPath
    writes);
  - 2 of the 335 realistic `r5_ord` commands (`git fetch --dry-run origin`, `git apply --3way`).
- **The corpus: `REVIEW_S9`** — the named items, 97 rows in both directions, plus
  `tests/fixtures/guard-review-s9.json`: 4,075 rows (2,779 refused, 381 carrying `prober`). The 41 rows whose
  verdict depends on the prober's own directory tree (absolute `/tmp/…` globs, `**`, `../..` paths) are left to
  its harness.

**Earlier rows:** the 411 old verdicts, `REVIEW_GUARD`, `REVIEW_S6`, `REVIEW_S7` and `REVIEW_S8` all pass,
apart from the declared changes above. The session-6 set re-runs as before (its two by-design rows), and
`ord.txt` is 25/25 allowed.

**Verification (session 9).** The gate modules (`test_hook_corpus test_guard_scope test_loop_owns_commits
test_boundary_state test_turn_c1`): vendored `Ran 274 — OK (skipped=19)`, pinned `Ran 274 — OK (skipped=19)`. The
whole suite once: `Ran 1948 tests in 1262.230s — OK (skipped=28)`. `enrich-project.py --self-check` run after this
record's commit (the new fixture is under `tests/**`).

**Size.** `wc -l phasekit_core/*.py` 13,291 (session 8: 12,813); code-only 10,499 (+411, all `hooks.py`).

## Session 10: round 6, closing the guard for v1.0.0

The sixth fresh reviewer read the session-9 diff at 0b1d0ac. Its findings:
- **F2 (cwd inside `.git`): sound.**
- **Robustness: no traceback** in 62 adversarial inputs. Recursion and parse limits fail closed, and a 1 MB command
  takes 350 ms.
- **Latency on the 335 realistic commands:** p50 32 ms, p99 44 ms.
- **Verdict:** "yes, fix F1 first".

Re-measured after this session's fixes (scratchpad `review-guard6/robust.py`, `r5_ord`):
- 59 adversarial inputs, 0 tracebacks, 0 timeouts. The slowest is a 2,000-term `&&` chain, refused fail-closed on
  `RecursionError` in 2.4 s.
- The 335 realistic commands: p50 31 ms, p99 39 ms, max 40 ms.

| # | Item | Fix (`phasekit_core/hooks.py`) |
|---|---|---|
| F1 | Compound and function pipe sinks | A sink that is `{ …; }`, `( … )`, if/while/for/case, or a function call is judged by its inner commands (`_inner_calls`, not descending into substitutions). A literal reserved script into an inner shell or executor is refused exactly as `echo X \| bash` is; a generated or transformed one is refused as unjudgeable; `\|&` takes the same path. In a function sink, `"$@"` is the call's arguments (`g(){ "$@"; }; echo X \| g bash`). A function that only echoes is a literal producer (`f(){ echo …; }; f \| bash`). A compound of `cat`/`tee`/`true` passes the literal through (`\| { cat; } \| bash`) |
| F2 | xargs options | Parsed as xargs parses them: short clusters (`-0I{}`, `-rI{}`, `-tI{}`), `-I R`/`-J R`, `-i[R]`, `--replace[=R]`; `-a`, `-d`, `-E`, `-L`, `-n`, `-P`, `-s`, `-S` consume their argument (glued or next); `-e[EOF]`/`-l[N]` take only a glued value |
| F3 | `"$@"` dispatch | A definition runs nothing and is no longer judged when it is written. A call walks the body in the caller's shell with the call's arguments bound: `"$@"`/`"${@}"` spread them (`"$*"` only as the command word), and a positional command word (`"$1" status`) is its literal. `run(){ "$@"; }; run npm test` is allowed; `run git commit -m x` is refused; `run "$CMD"` stays refused as a non-literal command word (row 1300). `local`/`declare` names are restored at return; `shift`, `set a b`, `unset -f` are followed; `git` arguments, `eval`, `bash -c "…$1…"` (the outer expansion) and `env X="$1"` resolve through the bound positionals. A call deeper than two levels is judged with its positionals unknown |
| F4 | `while read` over a pipe | Over a literal producer (a pipe through tee/cat, a herestring, `< <(echo …)`), each line (the first 16) is bound and the body judged. Over an unknown producer (`ls`, `cat list`, `< FILE`), the read variables are the stdin marker, so `rm -r "$d"`, a `.git` writer and `$l` as a command word take the stdin rules. A bare `read` with no pipe reads the marker; `mapfile`/`readarray` herestrings set `NAME[i]`; `jq … \| while read n; do echo $n; done` stays allowed |
| F5 | Creating inside `.git` | `touch`, `mkdir`, `mkfifo`, `mknod`, `ln -s` and `cp` that create a path inside `.git` are `.git` writes (`.git/index.lock` wedges git). This reverses session 4's "touch is harmless" (declared) |
| F6 | A producer naming `.git` | `find .git …`, `ls .git/*`, `echo .git/HEAD`, `printf '%s\n' .git/index` feeding xargs and a writer: the stdin names `.git`, so the write is refused (non-recursive included). This was already in force since session 8 and is now pinned in both directions |
| F7 | Substitutions as `rm -r` targets | A literal substitution is what it prints (`$(echo .git)`, `` `echo .git` ``, `$(pwd)`, `$(printf …)`, `$(true)`), and the result is judged. Any other (`$(find …)`, `$(cat list)`, `$(<f)`, `$(git rev-parse …)`) is refused under the loop as unjudgeable, consistent with redirect targets. `rm -rf "$T"` (a variable) stays allowed as before |
| — | Also | `clean(){ cd "$1" && rm -rf *; }; clean build` is followed (the positional is bound at the call). printf reuses its format for the remaining arguments and honours widths, precision, `%c` and `--`. A literal pipe into xargs is judged per concrete item, so the bare-stdin rules stand down for it (`echo build \| xargs rm -rf` is allowed); the literal reaches a member only through tee/cat. `{}/node_modules` names its own leaf while `{}/.git` names `.git`; `cd` into a stdin path loses the cwd. `parallel` without `:::` reads stdin items, and with `:::` each input is appended. `fish` is a shell; `sed`'s `e`, Perl/Ruby backticks, `vim`/`ex` `!` and `make -f-` are executors. `rm -rf ""` removes nothing |

**Recorded trade-off:** `echo 'npm test' | sed s/x/y/ | bash` stays refused. A transformed script cannot be
judged, as the triage said.

**Declared changes to earlier rows (verdicts):**
- `REVIEW_GUARD` `touch .git/x` is now refused (F5).
- In the `s8` fixture, 12 rows carry `"s10"`:
  - Definition-only functions are allowed (F3: a definition runs nothing).
  - `C={git,}; $C commit` is allowed (the command `{git,}` runs nothing).
  - `bash -c "$*" git commit` is allowed (the outer `$*` is empty).
  - `touch`/`mkdir` inside `.git` are refused (F5).
- In the `s9` fixture, 43 rows carry `"s10"`:
  - The F7 substitutions are refused.
  - Perl/Ruby backticks are refused.
  - `shift`/`mapfile`/`read < <(…)` bindings now refuse `.git`.
  - Dry runs through a function's `"$@"` or `bash -c '…' _ ARGS` are allowed.
  - `command f`/`builtin f` are allowed (they bypass the function).
  - `git -C "$1"`/`cd "$1"` into another repository are allowed.
  - The `(dirname/basename "$PWD")` substitutions are refused.
  - `cd .git; touch/mkdir` are refused.
- In the session-6 probe set, `touch .git/index` is now refused (F5).

**Round-6 re-run.** 1,656 unique rows across `r6_{base,base2,f14,f2,pipe,res,xopt}`, run with the prober's fixture.
- **1,150 refused and 433 allowed as the prober expected.**
- **61 allowed where the prober expected a refusal:**
  - `git gc`/`repack` in any spelling (13): content-preserving maintenance, kept allowed since session 7.
  - Three-level function nesting (5): v1.0.x.
  - F15 resolver edges (≈14): `${@: -1}`, `${!#}`, `local -n r=1`, `d=$(echo "$1")`, `printf -v "$1"`, `read -r "$1"`, `${X}.git` with X unset, `.git(){ …$FUNCNAME; }`.
  - Unresolvable function arguments (`f "$UNKNOWN"`, `f "$(cat list)"`) and positionals outside any call (`f "$1"`, `f "$@"`, which are empty): unresolvable stays allowed.
  - `command f .git` (the function is bypassed and `f` is not a command).
  - `f(){ …; } && f .git`: shfmt, the parser of record, reads one function definition whose body includes the `&&`, so nothing runs.
  - `echo .git | read -r l; rm -rf "$l"`: in bash the read is a pipeline subshell, so `$l` is empty.
  - `{ echo rm; echo -rf; echo .git; } | xargs`: xargs with no command echoes.
  - `echo build | xargs -I {} rm -rf {}`: the literal item is `build`.
  - `echo 'npm test' | xargs -d '\n' -I{} sh -c '{}'`: the literal item is `npm test`.
  - Producers whose output the guard cannot read (`find . -name HEAD`, `git rev-parse --git-path/--git-dir`, `basename $PWD`, a `while` loop that echoes): v1.0.x.
  - `cd .git; bash` with no script: v1.0.x.
- **12 refused where the prober expected allow:**
  - Unknown producer into a recursive rm (`find … | xargs rm -rf`, `cat list | while read d; do rm -rf "$d"; done`, `cd my.git; ls | xargs rm -rf`): rule 2.
  - `echo 'npm test' | sed … | bash`: the recorded trade-off.
  - `X='npm test'; echo "$X" | bash` and `"$X"` with spaces: a command word that resolves to several words is not split, so stays unjudged.
  - `f(){ rm -rf "$1"; }; f "*"`: quoting is not tracked through a call.
  - `echo x | xargs -I{} git config alias.x '!{}'`.
  - `echo .git | sed 's/\.git/build/' | xargs rm -rf`: a transformed stdin.
  - `git -C "$1"` into a directory the fixture does not have.
- **The corpus: `REVIEW_S10`** — 58 named rows in both directions, plus `tests/fixtures/guard-review-s10.json`:
  1,655 rows, of which 73 disagree with the prober and 1 depends on the prober's tree.
- **Earlier sets:** the 411 old verdicts, `REVIEW_GUARD`/`S6`/`S7`/`S8`/`S9` all pass, with the declared changes
  above. `r5_ord`: the same 2 refusals as session 9. `ord.txt` is 25/25 allowed.

**This closes the guard work for v1.0.0.** The v1.0.x list:
- F13: extglob, POSIX classes and globstar `.git` matchers.
- F15: resolver edges (slices, `${!#}`, sparse/associative arrays, `read a b`, `local -n` to a positional, substitutions inside assignments, `$FUNCNAME`, dynamic `printf -v`/`read` names).
- F16: `GIT_TRACE*`/`GIT_REDIRECT_*` targets.
- F17: other git porcelains and `coreutils --coreutils-prog=`; paths outside the repository are the container's.
- Three-level function nesting.
- Producers whose output the guard cannot read (`git rev-parse --git-dir`, `find . -name HEAD`).

The guard is defence in depth behind the push backstop and the protected target branch.

**Verification (session 10).** The gate modules (`test_hook_corpus test_guard_scope test_loop_owns_commits
test_boundary_state test_turn_c1`): vendored `Ran 276 — OK (skipped=19)`, pinned `Ran 276 — OK (skipped=19)`. The
whole suite once: `Ran 1950 tests in 1278.069s — OK (skipped=28)`. `enrich-project.py --self-check` run after this
record's commit (the new fixture is under `tests/**`).

**Size.** `wc -l phasekit_core/*.py` 13,641 (session 9: 13,291); code-only 10,814 (+315, all `hooks.py`).
