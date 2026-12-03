"""The loop: prelude, loop-start recovery, then turn → verdict → landing.

Ported from scripts/run-until-done.sh at 395cd98: the prelude (1-80, 95-160,
7215-7315), cleanup_artifacts (316-382), clear_scratch_at_iteration_start
(384-406), land_witness (421-425), write_loop_env_snapshot (5745-5765),
took_control_this_iteration / took_control_inferred (5803-5831),
record_close_out_sample (5875-5884), run_once (7965-7996), the advisories and
mode resolution (8029-8278), the recovery block (8273-8390) and the main
`while` (8392-8848).

C1 stage 1: the turn is the CLI turn of today (`run-phase.sh <prompt-file>`),
one process per phase as today; the pieces docs/c1/STAGE1.md lists under "Not
yet ported" are absent and say so when they would have run.
"""

import hmac
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from . import jsonio, journal, gate, branch, commit, recover, landing, ledger, refusals, wrapup
from .ctx import (S, out, err, flush, git, git_ok, git_out, rev, now_s, now_iso, mkdir_p, rm_f, mktemp,
                  newer, read_text, VERDICT_ARTIFACTS)
from .landing import LoopExit

_NOT_PORTED = set()


def not_ported(name, why=""):
    if name in _NOT_PORTED:
        return
    _NOT_PORTED.add(name)
    err("run-until-done: C1 stage 1: %s is not yet ported to phasekit_core%s." % (name, (" (" + why + ")") if why else ""))


def land_witness(*words):
    """land_witness (421-425)."""
    if S.LAND_NONCE:
        out("phasekit-land %s %s" % (S.LAND_NONCE, " ".join(str(w) for w in words)))


def cleanup_artifacts():
    """cleanup_artifacts (316-382)."""
    carried = ""
    pc = S.art("project-complete.json")
    if landing.completion_record_carried():
        carried = S.art("logs/.carried-completion.json")
        try:
            os.replace(pc, carried)
        except OSError:
            carried = ""
    if not git_ok("cat-file", "-e", "HEAD:artifacts/project-complete.json"):
        git("reset", "-q", "--", pc)
    rm_f(S.art("phase-update.json"), S.art("phase-blocked.json"), S.art("light-escalation.json"))
    landing.retire_completion_record()
    if carried:
        try:
            os.replace(carried, pc)
        except OSError:
            pass
    else:
        rm_f(S.art("logs/.carried-completion"))
    rm_f(S.art(".stop-hook-blocks"), S.art(".wrapup-nudge-sent"))
    import glob
    for p in glob.glob(S.art("logs/.wrapup-nudge-*")) + glob.glob(S.art("logs/.clock-last.*")):
        rm_f(p)
    rm_f(S.art(".wrapup-in-progress"))


def clear_scratch_at_iteration_start():
    """clear_scratch_at_iteration_start (384-406)."""
    d = S.art("scratch")
    mark = S.art("logs/.scratch-iteration")
    cur = journal.supervising_iteration_json()
    cur_s = "null" if cur is None else jsonio.dumps_c(cur)
    prev = ""
    if os.path.isfile(mark):
        try:
            with open(mark, "rb") as fh:
                prev = fh.read(200).decode("utf-8", "surrogateescape")
        except OSError:
            prev = ""
    if os.path.isdir(d) and (cur_s == "null" or cur_s != prev):
        try:
            nonempty = bool(os.listdir(d))
        except OSError:
            nonempty = False
        if nonempty:
            shutil.rmtree(d, ignore_errors=True)
            out("run-until-done: cleared artifacts/scratch/ — a new iteration starts (scratch never outlives its iteration; v0.18.2)")
    mkdir_p(d)
    mkdir_p(S.art("logs"))
    try:
        with open(mark, "w") as fh:
            fh.write(cur_s)
    except OSError:
        pass


def check_for_scaffold_update():
    """check_for_scaffold_update (95-160): best-effort, never blocks."""
    if os.environ.get("PHASEKIT_NO_UPDATE_CHECK", "") == "1":
        return
    manifest = os.path.join(S.ROOT_DIR, ".scaffold/manifest.json")
    if not os.path.isfile(manifest):
        return
    not_ported("check_for_scaffold_update", "the release nudge is skipped")


def write_loop_env_snapshot():
    """write_loop_env_snapshot (5745-5765)."""
    if not mkdir_p(S.art("logs")):
        return
    key = os.urandom(32).hex()
    os.environ["PHASEKIT_ENV_KEY"] = key
    p = S.art("logs/.loop-env")
    try:
        kb = os.environb.get(b"PHASEKIT_ENV_KEY", b"")
        with open(p, "w") as f:
            for k in sorted(os.environb):
                f.write(k.decode("utf-8", "replace") + "\t" + hmac.new(kb, os.environb[k], "sha256").hexdigest()[:16] + "\n")
    except OSError:
        rm_f(p)
    S.LOOP_ENV_WRITTEN = 1


def took_control_this_iteration():
    y = S.art("logs/.deadline-yield")
    return (os.path.isfile(y) and S.ITER_START_MARKER and os.path.isfile(S.ITER_START_MARKER)
            and newer(y, S.ITER_START_MARKER))


def took_control_inferred(started, role, rc):
    """took_control_inferred (5809-5831)."""
    if rc == 0 or not S.SESSION_DEADLINE:
        return False
    now = now_s()
    for t in ((S.DEADLINE_BUILDER_TAKE_CONTROL if role == "build" else 0), S.DEADLINE_TAKE_CONTROL):
        t = int(t or 0)
        if t <= 0:
            continue
        inst = int(S.SESSION_DEADLINE) - t
        if started < inst <= now:
            err("deadline watchdog: took control (inferred — the take-control marker artifacts/logs/.deadline-yield is missing; the turn ended with exit %d after the T-%ss take-control point, so the watchdog ended it; see artifacts/logs/deadline-watchdog.log) — not a CLI failure, not retried (v0.18.1)." % (rc, t))
            return True
    return False


def record_close_out_sample():
    """record_close_out_sample (5875-5884)."""
    mk = S.art(".wrapup-nudge-sent")
    if not (os.path.isfile(mk) and S.ITER_START_MARKER and os.path.isfile(S.ITER_START_MARKER) and newer(mk, S.ITER_START_MARKER)):
        return
    try:
        t = int(os.stat(mk).st_mtime)
    except OSError:
        return
    ledger.cost_sample("m", now_s() - t)


def run_once(prompt_file, mode, iter_num, retry):
    """run_once (7965-7996). C1 stage 1: the completion turn guard
    (completion_guard_start/stop/observe) is not yet ported."""
    landing.completion_snapshot_drop()
    env = dict(os.environ)
    env["CLAUDE_MODE"] = "continue" if mode == "continue" else "new"
    env["PHASEKIT_ITER"] = str(iter_num)
    env["PHASEKIT_RETRY_ATTEMPT"] = str(retry)
    flush()
    try:
        rc = subprocess.run([S.RUN_PHASE_SCRIPT, prompt_file], env=env).returncode
    except OSError as e:
        err("run-until-done: %s: %s" % (S.RUN_PHASE_SCRIPT, e))
        rc = 126
    if rc < 0:
        rc = 128 - rc
    return rc


def memo_stats_line():
    """memo_stats_line (6631-6653)."""
    f = S.art("logs/.memo-model-runs")
    hits, misses, runs, reusable, vars_ = S.MEMO_LOOP_HITS, S.MEMO_LOOP_MISSES, 0, 0, []
    if os.path.isfile(f):
        lines = (read_text(f, "") or "").split("\n")
        if lines and lines[-1] == "":
            lines = lines[:-1]
        runs = len(lines)
        reusable = sum(1 for ln in lines if ln == "reusable")
        import re
        vs = set()
        for ln in lines:
            if ln.startswith("shown "):
                for v in ln[6:].split(" "):
                    if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", v):
                        vs.add(v)
        vars_ = sorted(vs)
    if hits + misses + runs <= 0:
        return ""
    return jsonio.dumps_c({"schema": 1, "loop_hits": hits, "loop_misses": misses, "model_runs": runs,
                           "model_reusable": reusable, "model_shown_vars": vars_})


def exit_trap():
    """run_until_done_exit_trap (7215-7252). C1 stage 1: the completion turn
    guard is not yet ported (nothing to stop)."""
    from . import watchdog
    try:
        watchdog.stop()
        wrapup.clear_provisional_handoff_on_exit()
        if S.LOOP_ENV_WRITTEN == 1:
            rm_f(S.art("logs/.loop-env"))
            landing.drop_unclaimed_carried_record()
            landing.drop_unlanded_synthesized_record()
        memo = memo_stats_line() if S.MEMO_TALLY_OWNER == 1 else ""
        if memo:
            out("phasekit-memo: " + memo)
        if S.COST_SESSION_ID:
            ex = "took-control" if S.TOOK_CONTROL == 1 else "yielded"
            watchdog.cost_session_update(S.COST_SESSION_ID, {"exit": ex, "passes": int(S.passes_done or 0),
                                                             "memo": jsonio.loads(memo) if memo else None})
    finally:
        if S.PK_LOOP_TMP:
            shutil.rmtree(S.PK_LOOP_TMP, ignore_errors=True)


def _setup_loop_tmp(first_arg):
    """PK_LOOP_TMP and the `phasekit` shim on PATH (7254-7315)."""
    try:
        S.PK_LOOP_TMP = os.path.realpath(tempfile.mkdtemp(prefix="phasekit-loop."))
    except OSError:
        S.PK_LOOP_TMP = ""
    if first_arg not in ("verify", "scope") and S.PK_LOOP_TMP:
        try:
            import shlex
            os.makedirs(os.path.join(S.PK_LOOP_TMP, "bin"), exist_ok=True)
            nxt = shutil.which("phasekit") or ""
            p = os.path.join(S.PK_LOOP_TMP, "bin", "phasekit")
            with open(p, "w") as fh:
                fh.write("#!/usr/bin/env bash\n")
                fh.write("engine=%s\n" % shlex.quote(S.ENGINE_DIR))
                fh.write("next=%s\n" % (shlex.quote(nxt) if nxt else "''"))
                fh.write('case "${1:-}" in\n')
                fh.write("  verify|scope|facts|scaffold-reads|contracts|roadmap|hook) ;;\n")
                fh.write('  *) if [[ ! -f "$engine/scripts/phasekit-pin.py" && -n "$next" && -x "$next" ]]; then\n')
                fh.write('       exec "$next" "$@"\n')
                fh.write("     fi ;;\n")
                fh.write("esac\n")
                fh.write('PHASEKIT_ENGINE_DIR="$engine" exec bash "$engine/scripts/phasekit.sh" "$@"\n')
            os.chmod(p, 0o755)
            os.environ["PATH"] = os.path.join(S.PK_LOOP_TMP, "bin") + os.pathsep + os.environ.get("PATH", "")
        except OSError:
            pass
    if S.ROOT_DIR != S.ENGINE_DIR:
        os.environ["PHASEKIT_ENGINE_DOCS"] = os.path.join(S.ENGINE_DIR, "docs")


def _int_env(name, default, warn=True):
    v = os.environ.get(name, "")
    if v == "":
        return default
    if v.isdigit():
        return int(v, 10)
    if warn:
        err("WARN: ignoring non-numeric %s='%s' (%d)" % (name, v, default))
    return default


VERDICT_RETRY_PROMPT = """Your previous turn ended without writing a verdict artifact, and this working
tree has uncommitted changes. The loop cannot commit work that nothing claims,
so that work is currently stranded.

Note: anything you had running in the background is already dead — the process
exited when your last turn ended. Do not wait for it and do not restart it now.

Decide what the work in the tree is, and write exactly one artifact:

- artifacts/phase-update.json — you made real progress but the phase is not
  finished. This commits the work and the loop continues. Almost always right.
- artifacts/phase-approval.json — the phase is genuinely complete.
- artifacts/phase-blocked.json — you cannot proceed without external input.
- artifacts/project-complete.json — the whole project is done.

Inspect the tree first (git status, git diff), then write the artifact. Do not
start new work.
The loop owns every commit: never run git commands that write history, refs or the index (commit, add, rm, mv, reset, restore, checkout, switch, stash, merge, rebase, cherry-pick, revert, tag, branch -f/-D, update-ref, worktree, push) — the command guard refuses them. Write your verdict artifact; the loop commits it, verify-gated. To undo an edit of your own, edit the file back (`git show HEAD:<path> > <path>` restores the committed bytes).
"""


def _blocked_exit(header):
    out(header)
    commit.print_json_summary(S.art("phase-blocked.json"))
    raise LoopExit(2)


def main(engine_dir, root_dir, argv):
    """The script body of run-until-done.sh from the prelude to `exit 3`."""
    S.ENGINE_DIR = engine_dir
    S.ROOT_DIR = root_dir
    S.ARTIFACTS_DIR = os.path.join(root_dir, "artifacts")
    S.RUN_PHASE_SCRIPT = os.path.join(engine_dir, "scripts", "run-phase.sh")
    os.environ["PHASEKIT_CONTRACT"] = os.path.join(engine_dir, "contracts", "interface.json")
    first = argv[0] if argv else ""
    S.PROMPT_FILE = first or os.path.join(engine_dir, "CONTINUE_PROMPT.txt")
    S.CLAUDE_MODE = os.environ.get("CLAUDE_MODE", "") or "new"
    S.ITERATION_MODE = os.environ.get("PHASEKIT_ITERATION_MODE", "") or "standard"
    S.LAND_NONCE = os.environ.pop("PHASEKIT_LAND_NONCE", "")
    S.SQUASH_TARGET = os.environ.get("PHASEKIT_SQUASH_TARGET", "")
    v = os.environ.get("PHASEKIT_VERIFY_BUDGET_SECONDS", "") or "60"
    S.VERIFY_BUDGET_SECONDS = int(v) if v.isdigit() else 60
    mkdir_p(S.ARTIFACTS_DIR)
    for c in ("jq", "git"):
        if not shutil.which(c):
            err("Missing required command: " + c)
            return 1
    os.environ["PHASEKIT_VERDICT_ARTIFACTS"] = " ".join(VERDICT_ARTIFACTS)
    os.environ["PHASEKIT_ARTIFACTS_DIR"] = S.ARTIFACTS_DIR
    S.PHASE_BOUND_PARTIALS = _int_env("PHASEKIT_PHASE_BOUND_PARTIALS", 8)
    S.PHASE_BOUND_SESSIONS = _int_env("PHASEKIT_PHASE_BOUND_SESSIONS", 4)
    try:
        _setup_loop_tmp(first)
        return _body(first)
    except LoopExit as e:
        return e.code
    finally:
        exit_trap()


def _body(first):
    if first in ("visual-changes", "verify", "scope"):
        # C1-DEVIATION 3: the model-facing re-entries are stage 3.
        not_ported("`run-until-done.sh %s`" % first, "the model-facing subcommands are stage 3")
        return 2
    iteration = 1
    learnings = os.path.join(S.ROOT_DIR, "docs/LEARNINGS.md")
    warn_kb = os.environ.get("PHASEKIT_LEARNINGS_WARN_KB", "") or "48"
    if os.path.isfile(learnings) and warn_kb.isdigit():
        if os.path.getsize(learnings) // 1024 >= int(warn_kb):
            not_ported("the LEARNINGS size advisory")
    docs = os.path.join(S.ROOT_DIR, "docs")
    dkb = os.environ.get("PHASEKIT_DOC_WARN_KB", "") or "40"
    if dkb.isdigit() and os.path.isdir(docs):
        over = []
        import glob
        for f in sorted(glob.glob(os.path.join(docs, "*.md"))):
            b = os.path.basename(f)
            if b.startswith("LEARNINGS") or "archive" in b.lower():
                continue
            kb = os.path.getsize(f) // 1024
            if kb >= int(dkb):
                over.append("docs/%s %d KB" % (b, kb))
        if over:
            err("run-until-done: note — document(s) over the %s KB advisory budget: %s. Every session pays to carry what it reads; a living document states current behaviour and keeps its history in git (docs/QUALITY_GATES.md \"Spec integrity gate\"). Advisory only." % (dkb, "; ".join(over)))
    if S.ITERATION_MODE not in ("light", "standard", "maintenance"):
        out("run-until-done: PHASEKIT_ITERATION_MODE='%s' is not standard, light or maintenance — running standard mode." % S.ITERATION_MODE)
        S.ITERATION_MODE = "standard"
    if S.ITERATION_MODE in ("light", "maintenance"):
        # C1-DEVIATION 3: refused until stage 2 ports the modes (never run as standard).
        not_ported("%s mode" % S.ITERATION_MODE, "stage 2: compose_light_prompt / compose_maintenance_prompt, the light review and escalation")
        return 1
    S.MAX_ITERATIONS = int(os.environ.get("MAX_ITERATIONS", "") or "50")
    S.VERIFY_MAX_ATTEMPTS = int(os.environ.get("VERIFY_MAX_ATTEMPTS", "") or "3")
    if os.path.isfile(os.path.join(S.ROOT_DIR, "contracts.yaml")):
        not_ported("compose_contracts_prompt", "the prompt does not name the declared contracts")
    S.ITER_START_MARKER = mktemp()
    bp, br = S.art("phase-blocked.json"), S.art("blocker-resolution.json")
    if os.path.isfile(bp) and os.path.isfile(br) and newer(br, bp):
        os.environ["PHASEKIT_BLOCKER_DECISION"] = "1"
        out("run-until-done: an operator decision answers the standing blocker (artifacts/blocker-resolution.json is newer than phase-blocked.json) — read to the session with its prompt")
    os.environ["PHASEKIT_ITER_MARKER"] = S.ITER_START_MARKER
    si, sh = S.art("session-interrupted.json"), S.art("session-handoff.json")
    if os.path.isfile(si):
        if os.path.isfile(sh):
            rm_f(si)
        else:
            os.replace(si, sh)
            err("run-until-done: promoted the previous session's dead-man baton to session-handoff.json (that session ended without concluding its iteration)")
    S.PENDING_COMMIT_RETRY = ""
    S.WRAPUP_SENTINEL = os.environ.get("PHASEKIT_WRAPUP_SENTINEL", "") or S.art("wrapup-requested")
    S.WRAPUP_UNVERIFIED = 0
    S.COMPLETION_COMMIT_IN_PROGRESS = 0
    fwd = os.environ.get("PHASEKIT_FORWARD_ENV", "")
    if fwd:
        out("Project env forwarded by the supervisor: " + fwd.replace("\n", ","))
    if os.path.isfile(S.WRAPUP_SENTINEL):
        out("Clearing stale wrap-up sentinel from a prior run: " + S.WRAPUP_SENTINEL)
        rm_f(S.WRAPUP_SENTINEL)
    rm_f(S.art("logs/.deadline-yield"), S.art("logs/.completion-yield"))
    S.TOOK_CONTROL = 0
    rm_f(S.art("logs/claude.pid"), S.art("logs/.landing-in-flight"))
    landing.drop_unclaimed_carried_record()
    S.SESSION_DEADLINE = os.environ.get("PHASEKIT_SESSION_DEADLINE", "")
    if S.SESSION_DEADLINE and not S.SESSION_DEADLINE.isdigit():
        err("WARN: ignoring non-numeric PHASEKIT_SESSION_DEADLINE='%s'" % S.SESSION_DEADLINE)
        S.SESSION_DEADLINE = ""
    pf = os.environ.get("PHASEKIT_PACING_FLOOR_SECONDS", "") or "180"
    pacing_floor = int(pf) if pf.isdigit() else 180
    if S.SESSION_DEADLINE:
        from . import watchdog
        watchdog.arm_deadline_watchdog(int(S.SESSION_DEADLINE))
    pass_elapsed_total = 0
    passes_done = 0
    last_pass_start = None
    write_loop_env_snapshot()
    rm_f(S.art("logs/.memo-model-runs"))
    S.MEMO_TALLY_OWNER = 1
    rl = os.environ.get("PHASEKIT_ITER_RETRY", "") or "1"
    iter_retry_limit = int(rl) if rl.isdigit() else 1
    retries_used = 0
    if S.CLAUDE_MODE == "new" and os.path.isfile(S.art("phase-verify-failed.json")):
        out("Fresh kickoff (CLAUDE_MODE=new) — clearing stale phase-verify-failed.json from prior run.")
        rm_f(S.art("phase-verify-failed.json"))
    check_for_scaffold_update()
    commit.ensure_transients_excluded()
    clear_scratch_at_iteration_start()
    if not branch.ensure_work_branch():
        err("Stopping: branch-per-iteration preconditions not met (see artifacts/phase-blocked.json).")
        return 2
    commit.heal_tracked_transients()
    gate.gate_settle_pending()

    # --- loop-start recovery (8273-8390) ---
    recover_from, recover_why = recover.recovery_arm()
    land_witness("open", recover_from) if recover_why else land_witness("none")
    if recover_why:
        out(recover_why)
        if os.path.isfile(S.art("project-complete.json")):
            commit.print_json_summary(S.art("project-complete.json"))
        elif os.path.isfile(S.art("phase-approval.json")):
            commit.print_json_summary(S.art("phase-approval.json"))
        crc = landing.land_boundary(recover_from, "stranded", 1)
        land_witness("walked", crc)
        if recover.boundary_complete():
            land_witness("complete")
            landing.finish_complete("boundary-state: the recovered boundary was the project's last — complete; no model turn (v0.14.9).")
        if crc in (0, 2):
            pc = S.art("project-complete.json")
            if landing.boundary_final() and os.path.isfile(pc) and not recover.artifact_never_landed(pc):
                out("Run finished successfully.")
                return 0
        elif S.BRANCH_INTEGRITY_BLOCKED == 1:
            err("Stopping: the landing cannot proceed — the work branch cannot be squashed onto %s, or the completion's tree cannot be judged (see artifacts/phase-blocked.json)." % (S.SQUASH_TARGET or "its target"))
            commit.print_json_summary(S.art("phase-blocked.json"))
            return 2
        else:
            ap, pc = S.art("phase-approval.json"), S.art("project-complete.json")
            if recover.artifact_never_landed(ap):
                S.PENDING_COMMIT_RETRY = "phase-approval"
                err("Stranded phase-approval.json did not pass the commit gates — its commit will be retried at the first iteration boundary.")
            if recover.artifact_never_landed(pc):
                err("Stranded completion did not pass the commit gates — entering the loop to fix and re-complete; the record stays on disk, unstaged, for the repair turn to edit (v0.18.0).")
            elif not recover.artifact_never_landed(ap):
                err("boundary-state: the sequence could not finish (see above) — entering the loop; the next boundary retries it.")

    # --- the main loop (8392-8843) ---
    while iteration <= S.MAX_ITERATIONS:
        if recover.boundary_complete_here():
            landing.finish_complete(
                "boundary-state: this iteration is already complete (record final, step %d, iteration %s, branch %s) — no pass, no wrap-up (v0.14.9). To resume work on a complete project, remove artifacts/project-complete.json (the completion record) and re-run — a supervisor's next-iteration intake does exactly that."
                % (journal.boundary_step(), jsonio.raw(journal.boundary_get("iteration", default="unlabelled")),
                   jsonio.raw(journal.boundary_get("branch", default="?"))))
        now_ts = now_s()
        if last_pass_start is not None:
            pass_elapsed_total += now_ts - last_pass_start
            passes_done += 1
            S.passes_done = passes_done
            ledger.cost_sample("pass", now_ts - last_pass_start)
        last_pass_start = now_ts
        if os.path.isfile(S.WRAPUP_SENTINEL) or S.TOOK_CONTROL == 1:
            if S.TOOK_CONTROL == 1:
                out("=== Wrap-up requested (the deadline watchdog took control) — not starting iteration %d ===" % iteration)
            else:
                out("=== Wrap-up requested (sentinel present) — not starting iteration %d ===" % iteration)
            rm_f(S.WRAPUP_SENTINEL)
            wrapup.wrapup_commit()
            if S.WRAPUP_UNVERIFIED == 1:
                out("Run wrapped up with UNVERIFIED work committed (soft stop) — see the wip commit and session-handoff.json.")
            else:
                out("Run wrapped up cleanly (soft stop).")
            return 0
        if S.SESSION_DEADLINE:
            remaining = int(S.SESSION_DEADLINE) - now_ts
            threshold = pacing_floor
            if passes_done > 0:
                est = pass_elapsed_total * 12 // (passes_done * 10)
                if est > threshold:
                    threshold = est
                p90 = ledger.cost_p90("pass")
                if p90 != "" and int(p90) > threshold:
                    threshold = int(p90)
            if remaining < threshold:
                out("deadline pacing: not starting iteration %d (%ds remain, threshold %ds from %d completed passes)" % (iteration, remaining, threshold, passes_done))
                wrapup.wrapup_commit()
                if S.WRAPUP_UNVERIFIED == 1:
                    out("Run wrapped up with UNVERIFIED work committed (deadline pacing) — see the wip commit and session-handoff.json.")
                else:
                    out("Run wrapped up cleanly (deadline pacing).")
                return 0
        out("=== Iteration %d ===" % iteration)
        verdict_retry_used = 0
        S.LAST_GATE_RED = 0
        cleanup_artifacts()
        journal.boundary_begin(iteration)
        try:
            os.utime(S.ITER_START_MARKER, None)
        except OSError:
            pass
        wrapup.write_provisional_handoff(iteration)
        refusals.export_phase_bound_state()
        turn_started = now_s()
        mode = "new" if (iteration == 1 and S.CLAUDE_MODE == "new" and retries_used == 0) else "continue"
        rc = run_once(S.PROMPT_FILE, mode, iteration, retries_used)
        if took_control_this_iteration() or took_control_inferred(turn_started, "build", rc):
            S.TOOK_CONTROL = 1
            out("deadline watchdog: took control — the model's turn was ended at the take-control point (claude exited %d); landing what stands, then wrapping up (no CLI retry, no verdict retry)." % rc)
            commit.release_stale_index_lock()
            rc = 0
        else:
            record_close_out_sample()
        if rc != 0:
            if retries_used < iter_retry_limit:
                retries_used += 1
                err("Iteration %d: claude exited %d; retrying in continue mode (retry %d/%d)." % (iteration, rc, retries_used, iter_retry_limit))
                continue
            err("Iteration %d: claude exited %d; per-iteration retry budget exhausted." % (iteration, rc))
            return rc
        retries_used = 0
        if (verdict_retry_used == 0 and S.TOOK_CONTROL != 1 and not S.PENDING_COMMIT_RETRY
                and not (landing.completion_record_claims() and landing.completion_landed_at_head())
                and not landing.has_verdict_artifact() and git_out("status", "--porcelain")):
            verdict_retry_used = 1
            err("No verdict artifact and the tree is dirty — asking once for a verdict before giving up.")
            vp = mktemp()
            with open(vp, "w") as fh:
                fh.write(VERDICT_RETRY_PROMPT)
            turn_started = now_s()
            vrc = run_once(vp, "continue", iteration, 0)
            rm_f(vp)
            if took_control_this_iteration() or took_control_inferred(turn_started, "build", vrc):
                S.TOOK_CONTROL = 1
                out("deadline watchdog: took control — the verdict request's turn was ended at the take-control point; wrapping up what stands.")
                commit.release_stale_index_lock()
            if vrc != 0:
                err("  Verdict request exited %d — continuing to the loop's own handling." % vrc)

        ap, pc = S.art("phase-approval.json"), S.art("project-complete.json")
        if landing.completion_record_claims():
            out("Project complete artifact detected:")
            commit.print_json_summary(pc)
            approval_fresh = 1 if (landing.artifact_written_this_iteration(ap) or S.PENDING_COMMIT_RETRY == "phase-approval") else 0
            crc = landing.land_boundary(1, "completion", approval_fresh)
            if recover.boundary_complete():
                landing.finish_complete()
            if crc in (0, 2):
                out("Run finished successfully.")
                return 0
            if os.path.isfile(S.art("phase-blocked.json")):
                _blocked_exit("Final commit blocked; completion not committed:")
            err("Final commit failed verify — re-entering loop to fix before completing.")
            iteration += 1
            continue

        retry_pending = S.PENDING_COMMIT_RETRY == "phase-approval" and os.path.isfile(ap)
        if landing.artifact_written_this_iteration(ap) or retry_pending:
            out("Phase approval artifact detected:")
            commit.print_json_summary(ap)
            crc = landing.land_boundary(1, "iteration", 1)
            if recover.boundary_complete():
                S.PENDING_COMMIT_RETRY = ""
                landing.finish_complete()
            if crc in (0, 2):
                S.PENDING_COMMIT_RETRY = ""
                if landing.boundary_final() and os.path.isfile(pc) and not recover.artifact_never_landed(pc):
                    out("Run finished successfully.")
                    return 0
                if crc == 2 and os.path.isfile(S.art("phase-blocked.json")):
                    _blocked_exit("Phase blocked; no substantive change to commit:")
                iteration += 1
                continue
            S.PENDING_COMMIT_RETRY = "phase-approval" if crc == 1 else ""
            if os.path.isfile(S.art("phase-blocked.json")):
                _blocked_exit("Phase blocked; no substantive change to commit:")
            iteration += 1
            continue

        if os.path.isfile(S.art("phase-update.json")):
            out("Phase update artifact detected:")
            commit.print_json_summary(S.art("phase-update.json"))
            crc = commit.commit_from_artifact(S.art("phase-update.json"), "chore(workflow): update phase plan and roadmap")
            if crc == 0:
                iteration += 1
                continue
            if os.path.isfile(S.art("phase-blocked.json")):
                _blocked_exit("Phase blocked; no substantive change to commit:")
            iteration += 1
            continue

        if os.path.isfile(S.art("phase-blocked.json")):
            out("Phase blocked artifact detected:")
            commit.print_json_summary(S.art("phase-blocked.json"))
            out("Stopping because external input is required.")
            return 2

        if recover.approval_final_unrecorded() and not git_out("status", "--porcelain"):
            out("boundary-state: the landed approval names the final phase and the session wrote no artifact (no next phase) — recording the completion.")
            crc = landing.land_boundary(1, "completion", 1)
            if recover.boundary_complete():
                landing.finish_complete()
            if crc in (0, 2) and os.path.isfile(pc) and not recover.artifact_never_landed(pc):
                out("Run finished successfully.")
                return 0
            if os.path.isfile(S.art("phase-blocked.json")):
                _blocked_exit("Final commit blocked; completion not committed:")
            err("Final commit failed verify — re-entering loop to fix before completing.")
            iteration += 1
            continue

        if S.TOOK_CONTROL == 1:
            out("deadline watchdog: took control before the turn wrote a verdict — wrapping up what stands.")
            wrapup.wrapup_commit()
            if S.WRAPUP_UNVERIFIED == 1:
                out("Run wrapped up with UNVERIFIED work committed (take-control) — see the wip commit and session-handoff.json.")
            else:
                out("Run wrapped up cleanly (take-control).")
            return 0
        out("No expected artifact found in " + S.ARTIFACTS_DIR)
        out("Expected one of:")
        out("  - phase-approval.json")
        out("  - phase-update.json")
        out("  - phase-blocked.json")
        out("  - project-complete.json")
        if os.path.isfile(ap):
            out("(a phase-approval.json exists but predates this iteration — the durable record of a previously approved phase never drives a new commit)")
        return 1

    out("Reached MAX_ITERATIONS=%d without project completion." % S.MAX_ITERATIONS)
    return 3
