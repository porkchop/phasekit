# C1 stage 3, part A: hooks, the parser and the push backstop

Design: foundry-meta `designs/DESIGN-phasekit-core-rewrite.md` §1.1, §4.4 (b), §5, §6, §8. Branch `c1-core`
(stage 2 = d57ec07). Nothing here is released before stage 5. `docs/c1/STAGE2.md` stands; this file
supersedes its "hooks.py + parser" line of the stage 3 worklist. Part B (session 4) has the rest of stage 3.

## What part A delivers

| Piece | Replaces (395cd98) / new |
|---|---|
| `phasekit_core/hooks.py` | `.claude/hooks/deny-dangerous-commands.sh` (1-1095: the command guard, `guard_main`/`judge`), `.claude/hooks/wrapup-nudge.sh` (1-199: `nudge_main`, same markers, cadence and texts), `plugin/hooks/run-hook.sh`'s duties (the plugin's business check and a vendored project's step-aside: `plugin_steps_aside`; the guard probe: `probe_main`). Stdlib only, imports nothing else from the package. |
| `plugin/hooks/run-hook.sh` | A thin dispatcher: `python3 -I -B` into `phasekit_core.hooks` (`main(ROOT, "plugin", NAME)`), the package found through **`plugin/phasekit_core`**, a new link to `../phasekit_core` beside `plugin/agents` and `plugin/hooks/scripts`, so a plugin cache copy carries the package too. The pinned engine stays read-only (the module writes nothing in the engine). Without python3 or the package: the probe fails closed, the guard refuses under the loop and allows interactively, the nudge is silent. |
| `.claude/hooks/deny-dangerous-commands.sh`, `wrapup-nudge.sh` | Shims for a VENDORED project's own settings wiring: `main(ROOT, "direct", NAME)` with ROOT two directories up (the project root; the plugin root through `plugin/hooks/scripts`). |
| `.claude/hooks/require-verdict.sh` | Retired: an unwired no-op (drains stdin, exit 0). |
| `tests/test_hook_corpus.py` | NEW: the hook corpus (below), fail-closed without shfmt, the image pin. |
| `.devcontainer/Dockerfile`, `scripts/verify-in-container.sh` | shfmt v3.15.0 installed like jq; a stale image exits 3. |
| `scripts/run-phase.sh` | The push-credential scrub; the guard-probe key names `phasekit_core/hooks.py` instead of the three hook scripts; "and stop hook" left two refusal lines. |

### The parse (design §5)

Each Bash command is parsed by `shfmt -ln=bash --to-json` (mvdan/sh v3.15.0; `-ln=bash` given explicitly so no
`.editorconfig` can change the dialect; run with cwd `/`). The walk (`_Walk`) reaches every command: `Stmts`
of lists (`&&`/`||`/`;`), pipelines (every member a subshell for the cwd; an `echo`/`printf` head passed through
`tee`/`cat` is what a shell member reads), `Subshell`, `Block`, `FuncDecl` bodies, `IfClause`/`WhileClause`/
`ForClause`/`CaseClause` bodies, `TimeClause`/`CoprocClause`, every `CmdSubst` (`$(…)`, backticks) and
`ProcSubst` (`<(…)`, `>(…)`) in words, assignments, redirects, test/arith/decl clauses, heredoc bodies fed to a
local shell (the bash guard's line rule) and herestrings fed to one; `bash -c`/`sh -c` strings, `eval`
arguments, `!`-aliases and piped `echo` text are parsed again (depth > 5 is never a silent pass). A word is
rendered as the shell passes it (quotes removed, `$'…'` decoded; an expansion keeps its source text, as the
old lexer did) and carries `lit` — a plain literal (Lit / `'…'` / `$'…'` / `"…"` holding only literal text).
Every RULE after the lexer is the bash guard's, ported function by function (`unwrap`, `git_writes`,
`destructive_push`, `destructive_git`, `check_git`, `protected`, `empty_unset`, `rm_destroys_repo`,
`check_words`, `echoed_text`, `piped_script`) with its refusal lines byte for byte.

"Under the loop" is unchanged: `PHASEKIT_ARTIFACTS_DIR` and `PHASEKIT_ITER_MARKER` both non-empty (the two
variables the loop exports before its first turn; their paths need not exist).

**Fail-closed under the loop:** no shfmt (`PHASEKIT_SHFMT` set but not an executable file counts as none —
never a silent fallback to PATH), shfmt exiting non-zero, a nesting deeper than 5 re-parses, or any internal
failure ⇒ refused with ONE line naming the cause ("the command guard cannot judge this command (…)"; the line
also carries "the loop owns every commit" and "write your verdict", which the guard tests pin). **Row-1300
denials under the loop** (the parse, not a regex): a command word that is not a plain literal (`$G`,
`${GIT:-git}`, `$(which git)`, `git$(true)`, `$CMD`, `$EDITOR`) — judged as git first when a git subcommand
follows (the v0.18.3 rule, now seeing the whole word), refused otherwise; a git subcommand word, a `-c` value or
an option that is not a literal; a non-literal argument of a git subcommand that can write (anything outside
`READ_ONLY_SUBS`) when the rules did not already refuse it; `xargs` feeding `git` its subcommand; an `env -S`
string that is not a literal. `git -C $(pwd)` / `--git-dir=$(…)` are unresolvable directories, so the loop
rule refuses a write there (as it did for the quoted forms). Interactive sessions keep the v0.18.3 scope (the
expansion rule is the loop's only); when the parse cannot run there, the destructive regex stands in.

## The corpus (`tests/test_hook_corpus.py`)

Recorded by running `tests/test_guard_scope.py` and `tests/test_loop_owns_commits.py`'s guard classes (60
tests) with a guard that judged every call with BOTH the d57ec07 bash hook and the new module: 471 calls. Left
out: 29 runs without python3 (C1-DEVIATION 9), 2 raw payloads (the legacy `CLAUDE_TOOL_INPUT` one and the
empty one) and 2 commands of a configured-alias fixture, each judged by its own test — 33 records. De-duplicated by (command, session, cwd, env): **416 commands**.

| Set | Count | Holds |
|---|---:|---|
| bash-DENIED, reproduced with the same line byte for byte | **264** | `BashCorpus` (the expected line is built from the bash `_deny` templates copied into the test) |
| bash-ALLOWED, reproduced | **147** | `BashCorpus` |
| declared changes | 5 | `DeclaredChanges`: under the loop an unparsable command (2) and an 8-deep `bash -c` now refuse naming the cause (the bash fell back to a regex, `git (write)`); `$EDITOR notes.md` (row 1300); `echo $(echo ")"); git push;` named exactly (`git push`, was the regex's `git (write)`) |
| row-1300 shapes the bash ALLOWED, now refused | **23** | `Row1300` (21 under the loop; the two cwd-stack shapes also as `rm -rf .git` interactively) |
| fail-closed proven | 411 + 6 + 1 | `FailClosed`: the whole corpus without shfmt (every loop command refused with "shfmt is not installed"; every interactive one = the regex verdict), both entry points (shim and plugin dispatcher) through a subprocess, the unusable override; plus `GuardFailsOpenNarrowly` (no shfmt; no python3) in `test_loop_owns_commits` |

The corpus classes SKIP with a `C1 stage 3:` reason when neither `PHASEKIT_SHFMT` nor PATH provides shfmt; so
do the guard classes of `test_guard_scope` / `test_loop_owns_commits` (`_GuardBase.needs_shfmt`). The
fail-closed classes run without it.

Test changes in the guard modules (same name = same fact unless stated): `test_guard_scope` —
`test_major5_…` (`$EDITOR notes.md` under the loop now refused; interactively still allowed),
`TheFallbackAgrees` (the fallback is now the no-parser path: `test_without_shfmt` replaces
`test_without_python3`, `git status` under the loop now refused; `test_one_source_for_the_regex` replaces
`…regexes`: one constant in hooks.py, the loop regex retired), `ReviewRound1.test_major1…` and
`ReviewRound5.test_major3…` run without shfmt instead of without python3; `test_loop_owns_commits` —
`test_without_python3_the_loop_refuses_and_a_human_is_not_wedged` (replaces `…a_regex_stands_in`),
`test_without_shfmt_the_loop_refuses_every_command_and_says_why` (new), `test_the_wrapup_nudge` and
`test_the_guard_reads_stdin_first` read `hooks.py`.

## Retirements (design §1.1) and contract edits

| Retirement | Done |
|---|---|
| (i) the Stop hook, `.stop-hook-blocks`, `PHASEKIT_STOP_BLOCK_LIMIT` | `Stop` left `plugin/hooks/hooks.json`, `templates/settings.template.json`, `.claude/settings.json`; the probe no longer requires it (`hooks.PROBE_WIRING`) and its key no longer stats it; `.stop-hook-blocks` left `ctx.TRANSIENT_SIGNALS` (iteration cleanup still deletes a pre-C1 leftover); the file is a no-op; `phasekit hook` usage text. Contract: `"retired": "v1.0.0 (C1, design 1.1): …"` on the env entry `PHASEKIT_STOP_BLOCK_LIMIT`, the artifact `.stop-hook-blocks` and the exit-code entry `.claude/hooks/require-verdict.sh`; `PHASEKIT_VERDICT_ARTIFACTS` says the hook that read it is retired. Kept installed (capabilities, marked RETIRED): the installer tests (`test_scaffold_lock`, `test_upgrade_commits`, `test_upgrade_gate`, `test_scaffold_reads`) use it as their scaffold-hook fixture — dropping the file belongs with those fixtures (release). |
| (ii) compact-reanchor | **Already retired in v0.29.0** (no hook, no registration — `docs/archive/INCIDENTS.md` "Compaction re-anchor"; `scripts/phasekit-pin.py ENGINE_HOOKS` still strips its old wiring). `REANCHOR_NOTE` in `run-phase.sh` is a different mechanism: the v0.18.8 prompt prefix for a turn whose conversation cannot be resumed (an unrecorded or refused session id); `tests/test_session_resume.py` pins it 8 times and it is the re-ask's fallback when `--resume` fails. **Not removed** — nothing of compact-reanchor is left to retire; no contract entry names it. |
| (iii) the verdict schema drops `scope-refusal`, `light-escalation` (§4.4 b) | `verdict-schema.json` enum = the four session-written kinds; `turn.py` still never materialises a loop-owned kind named in an output (now schema-invalid anyway); contract `PHASEKIT_VERDICT_SCHEMA` text; `test_turn_c1` pin. |

Other contract edits: env **added** `PHASEKIT_SHFMT` (kind `consumed`, read by `phasekit_core/hooks.py`,
`container_forwarded: false` — a dev/test override; 101 → 102); `GH_TOKEN`, `GITHUB_TOKEN`, `SSH_AUTH_SOCK`
semantics name the scrub (still forwarded into the container; the contract never listed `session` in their
`read_by`); `CLAUDE_TOOL_INPUT`, `PHASEKIT_ARTIFACTS_DIR`, `PHASEKIT_ITER_MARKER` read_by gain
`phasekit_core/hooks.py`; exit codes of `deny-dangerous-commands.sh` describe the fail-closed refusals.

## The push backstop (design §5)

`scripts/run-phase.sh` runs `unset GH_TOKEN GITHUB_TOKEN SSH_AUTH_SOCK` once, after its setup and before its
first `claude` start — every `claude` the loop starts is started there (the turn, the verdict re-ask via
`CLAUDE_MODE=continue`, the light review, the pinned guard probe, `claude --version`), and the loop's own
process keeps them for `auto_push_if_enabled`. Tests (`tests/test_turn_c1.py`): `PushCredentialScrub` (a fake
`claude` reports which of the three names it has — none; the one `unset` precedes all three `claude` starts in
the file) and `TheLoopKeepsThePushCredentials` (the loop's child sees all three). Fixtures use obvious
placeholders; nothing prints a value.

Listed, not scrubbed (they are credential-shaped, but not push credentials, or `claude` needs them):
`ANTHROPIC_API_KEY` / `CLAUDE_CODE_OAUTH_TOKEN` (the CLI's own login), `AWS_ACCESS_KEY_ID` /
`AWS_SECRET_ACCESS_KEY` (the `AKIA…` shape `gate.redact_credentials` redacts), any project key a supervisor
forwards with `PHASEKIT_FORWARD_ENV` (it refuses the three push names already).

## The image

`.devcontainer/Dockerfile`: `ARG SHFMT_VERSION=3.15.0`, `SHFMT_SHA256_AMD64=f2492d84…5e41`,
`SHFMT_SHA256_ARM64=80d76b68…435a` (GitHub's asset digests, `gh api repos/mvdan/sh/releases/tags/v3.15.0`),
downloaded from `https://github.com/mvdan/sh/releases/download/v${SHFMT_VERSION}/shfmt_v${SHFMT_VERSION}_linux_${ARCH}`
to `/usr/local/bin/shfmt`, `sha256sum -c` before `chmod`, `shfmt --version` asserted, one parse smoke.
`scripts/verify-in-container.sh`: the image's `shfmt --version` must equal `v` + the Dockerfile's
`SHFMT_VERSION`, else exit 3; `tests.test_hook_corpus` joins the default targets. Not built in this session.

## Deviations (`C1-DEVIATION` in code)

- **New 9:** without python3 the hooks cannot run: under the loop the guard refuses every command (fail-closed,
  as without shfmt); in an interactive session it allows (the bash guard's no-python regex is gone — python3
  is the engine's own requirement now). `plugin/hooks/run-hook.sh`, the shims.
- **New 10:** the interactive regex fallback reads the whole command text: a failed parse cannot say which
  heredoc a shell reads (the bash split heredocs with its own lexer first). `hooks.regex_verdict`.
- **New 11:** a substitution's commands are judged where the walk meets them (with the cwd of that point, as a
  shell runs them), not in a pre-pass from the chain's start; when one command holds several violations the
  first in source order names the refusal. No corpus verdict or line changed. `hooks._Walk.substs`.
- **New 12:** a subshell, a pipeline member and a backgrounded command restore the whole walk state (cwd,
  OLDPWD, the pushd stack); the bash restored only the cwd of a `( … )`. `hooks._Walk.cmd`.
- Open: 1, 2, 4, 5, 6, 7, 8 as in STAGE1.md / STAGE2.md.

## Size

`wc -l phasekit_core/*.py`: 8,849 (stage 2: 7,360; +1,489 — `hooks.py` is 1,484). Code-only (blank,
comment and docstring lines excluded; the same counter gives 5,965 at d57ec07): 7,142 (+1,177, all
`hooks.py`). Design §6 budgets `hooks.py` at ≈ 400: the ported rules alone (unwrap, git_writes, the push/tag/
clean/rm/find rules, check_git, empty_unset) are ~560 code lines verbatim from the bash guard's Python, the
AST walk ~150, the nudge ~110, the dispatcher and probe ~120. A size finding for the stage-3 acceptance re-set.

## Not yet ported (stage 3 part B, session 4)

Unchanged from STAGE2.md except the hooks line, which part A closed:

- **refusals.py:** `roadmap_open_refusals` + record, `rules_register_refusals` + record,
  `acceptance_ledger_refusals` + `acceptance_ledger_base` + record, `lint_refusals` + record,
  `rotate_learnings` (+ the LEARNINGS start-note text); the `once` mode of every `record_*_refusal`
  (deviation 4).
- **gate.py advisories:** `hermetic_tests_advisory`, `scaffold_reads_advisory`.
- **loop.py advisories:** `check_for_scaffold_update`.
- **runner.py:** `enrich-project.py`'s runner harness fold.
- **vendored refusal at the shim** (D-C1-2), with the matrix moving to the pinned layout.
- **the skipped pins** (`C1 stage 3:` decorators across LAYOUT_MODULES, incl. `test_wrapup_nudge_hook`'s three
  loop-side pins) and `tests/test_interface_manifest.py` (the consumer table; it will also see
  `PHASEKIT_SHFMT` and the `retired` entries).
- Release-side, not stage 3: the docs that still describe the Stop hook / `PHASEKIT_STOP_BLOCK_LIMIT`
  (README, `docs/EXECUTION_MODES.md`, QUALITY_GATES) and dropping `require-verdict.sh` with the installer
  fixtures.

## Gate results (session 3)

Host, `PHASEKIT_SHFMT` = the v3.15.0 amd64 release binary (digest verified), each module run singly, both
layouts (`PHASEKIT_TEST_LAYOUT=vendored|pinned`), identical counts:

| Module | Ran | Result (both layouts) |
|---|---:|---|
| `test_boundary_state` | 94 | OK (skipped=19, the stage-1 bash-text twins) — 255 s / 253 s |
| `test_guard_scope` | 45 | OK |
| `test_loop_owns_commits` | 75 | OK (skipped=11, unchanged stage-3 bash pins) |
| `test_wrapup_nudge_hook` | 42 | OK (skipped=3, the loop-side pins → part B) |
| `test_require_verdict_hook` (rewritten) | 19 | OK |
| `test_turn_c1` | 21 | OK |
| `test_declared_surface` | 30 | OK (skipped=20, unchanged) |
| `test_declared_contract` | 18 | OK |
| `test_engine_outside` | 78 | OK |
| `test_session_resume` | 27 | OK |
| `test_hook_corpus` (new) | 9 | OK |
| `test_hook_registration_sync` | 10 | OK |
| `test_prompt_split` | 17 | OK |

Without shfmt (`env -u PHASEKIT_SHFMT`): `test_hook_corpus` + `test_guard_scope` + the four guard classes of
`test_loop_owns_commits` — Ran 70, OK (skipped=60: every parse-dependent test skips with its `C1 stage 3:`
reason; the fail-closed and no-parser tests run and pass). `bash -n` on every touched script;
`python3 scripts/enrich-project.py --self-check` green (hooks.py, plugin/phasekit_core, STAGE3A.md
registered; tests are ignored by glob). The Python 3.11 runner image was not rebuilt (shfmt is new in it).
