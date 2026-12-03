"""The landing walk: seven steps, each PROVEN from git/disk before the journal
advances, the kill probe at every seam.

Ported from scripts/run-until-done.sh at 395cd98:
  * the completion-record functions (2453-2615): completion_record_carried,
    completion_record_claims, drop_unclaimed_carried_record,
    completion_record_rides, keep_unclaimed_completion_out,
    unstage_verdicts_after_refusal, drop_unlanded_synthesized_record,
    retire_completion_record, carry_completion_record,
    committed_record_claims;
  * boundary_final (2970-2976), finish_complete (3080-3105);
  * the post-completion residue (3155-3314): completion_blob_at_head,
    completion_landed_at_head, completion_snapshot_take/ensure/drop,
    completion_residue_settle;
  * the landing sequence (5950-6514): _boundary_tree_clean,
    _boundary_dirty_paths, _boundary_synthesize_completion, _boundary_derive,
    boundary_prove, _boundary_sha_for, boundary_do,
    land_completion_leftovers, plain_head_verified, plain_verify_head,
    land_kept_out_claim, land_boundary / _land_boundary.
"""

import fnmatch
import os
import shutil
import subprocess
import time

from . import jsonio, journal, gate, branch, commit, recover, ledger
from .ctx import (S, out, err, git, git_ok, git_out, rev, current_branch, squash_mode, now_s,
                  mkdir_p, rm_f, mktemp, head_kind, TRANSIENT_SIGNALS)
from .journal import BOUNDARY_STEP_NAMES, BOUNDARY_STEP_RESTED

SYNTH_RECORDED_BY = ("phasekit run-until-done.sh — boundary-state step 3 (the approval carried final_phase: true "
                     "and no completion record existed)")


class LoopExit(Exception):
    """`exit N` from inside a function: unwinds to the entry point, which runs
    the exit trap (run_until_done_exit_trap) exactly as bash's EXIT trap."""

    def __init__(self, code):
        super().__init__(code)
        self.code = code


def artifact_written_this_iteration(path):
    """artifact_written_this_iteration (2427-2438): bash `[[ -f f && f -nt
    $ITER_START_MARKER ]]` (an empty marker path counts as missing: true)."""
    from .ctx import newer
    return os.path.isfile(path) and newer(path, S.ITER_START_MARKER)


def has_verdict_artifact():
    """has_verdict_artifact (2440-2451)."""
    from .ctx import VERDICT_ARTIFACTS
    return any(artifact_written_this_iteration(S.art(n)) for n in VERDICT_ARTIFACTS)


# --- the completion record --------------------------------------------------------
def completion_record_carried():
    """completion_record_carried (2453-2461)."""
    return os.path.isfile(S.art("project-complete.json")) and os.path.isfile(S.art("logs/.carried-completion"))


def completion_record_claims():
    """completion_record_claims (2463-2476)."""
    pc = S.art("project-complete.json")
    if not os.path.isfile(pc):
        return False
    if not completion_record_carried():
        return True
    from .ctx import newer
    return newer(pc, S.art("logs/.carried-completion"))


def drop_unclaimed_carried_record():
    """drop_unclaimed_carried_record (2478-2492)."""
    if not completion_record_carried():
        return
    if completion_record_claims():
        return
    retire_completion_record()
    rm_f(S.art("logs/.carried-completion"))
    err("run-until-done: the carried completion record was not re-written this session — removed at exit (it claims nothing; v0.18.0).")


def completion_record_rides():
    """completion_record_rides (2494-2501)."""
    if completion_record_claims():
        return True
    if completion_record_carried():
        return False
    return jsonio.raw(journal.boundary_get("final", default=False)) == "true"


def keep_unclaimed_completion_out():
    """keep_unclaimed_completion_out (2503-2510)."""
    pc = S.art("project-complete.json")
    if not os.path.isfile(pc):
        return
    if completion_record_rides():
        return
    git("reset", "-q", "--", pc)


def _synthesized(pc):
    obj = jsonio.load(pc)
    rb = jsonio.tostring(jsonio.alt(obj.get("recorded_by"), "")) if isinstance(obj, dict) else ""
    return rb.startswith(commit.SYNTH_PREFIX)


def unstage_verdicts_after_refusal():
    """unstage_verdicts_after_refusal (2512-2534)."""
    git("reset", "-q", "--", S.art("phase-approval.json"), S.art("project-complete.json"))
    commit.reset_derived_state()
    pc = S.art("project-complete.json")
    if os.path.isfile(pc) and recover.artifact_never_landed(pc) and not _synthesized(pc):
        carry_completion_record()


def drop_unlanded_synthesized_record():
    """drop_unlanded_synthesized_record (2536-2548)."""
    pc = S.art("project-complete.json")
    if not (os.path.isfile(pc) and recover.artifact_never_landed(pc)):
        return
    if not _synthesized(pc):
        return
    retire_completion_record()
    err("run-until-done: the completion record the loop synthesized did not land — removed at exit (the approval re-records it at the next start; v0.18.0).")


def retire_completion_record():
    """retire_completion_record (2550-2579)."""
    pc = S.art("project-complete.json")
    if not os.path.isfile(pc):
        return
    if recover.completion_in_flight():
        if recover.artifact_never_landed(pc):
            if git_ok("checkout", "-q", "HEAD", "--", "artifacts/project-complete.json"):
                err("run-until-done: the completion record on disk differed from the committed one — restored to HEAD's bytes, never deleted (the completion is committed; v0.18.2).")
        return
    if not git_ok("cat-file", "-e", "HEAD:artifacts/project-complete.json"):
        git("reset", "-q", "--", pc)
    rm_f(pc)


def carry_completion_record():
    """carry_completion_record (2581-2595)."""
    mkdir_p(S.art("logs"))
    if not completion_record_carried():
        err("run-until-done: the completion record's landing was refused — kept on disk, unstaged (never deleted); the repair turn edits it and re-writes it once the gate is green (v0.18.0).")
    marker = S.art("logs/.carried-completion")
    r = git("hash-object", "--", S.art("project-complete.json"))
    try:
        with open(marker, "w") as fh:
            fh.write(r.stdout if r.returncode == 0 else "")
        st = os.stat(S.art("project-complete.json"))
        os.utime(marker, ns=(st.st_atime_ns, st.st_mtime_ns))
    except OSError:
        pass


def committed_record_claims(blob):
    """committed_record_claims (2597-2615)."""
    import re
    m = S.art("logs/.carried-completion")
    if not os.path.isfile(m):
        return True
    try:
        with open(m, "rb") as fh:
            carried = fh.read(64).decode("ascii", "replace")
    except OSError:
        carried = ""
    carried = "".join(carried.split())
    if re.fullmatch(r"[0-9a-f]{40,64}", carried):
        if carried != blob:
            return True
        if not completion_record_claims():
            return False
        return git_out("hash-object", "--", S.art("project-complete.json")) == blob
    return completion_record_claims()


def boundary_final():
    """boundary_final (2970-2976)."""
    if jsonio.raw(journal.boundary_get("final", default=False)) == "true":
        return True
    return completion_record_claims()


# --- the tree --------------------------------------------------------------------
def boundary_dirty_paths():
    """_boundary_dirty_paths (5957-5989): the porcelain lines that keep the
    tree from resting."""
    sentinel_rel = ""
    if S.WRAPUP_SENTINEL:
        try:
            sentinel_rel = os.path.relpath(os.path.realpath(S.WRAPUP_SENTINEL), os.path.realpath(S.ROOT_DIR))
        except ValueError:
            sentinel_rel = ""
    res = []
    r = git("status", "--porcelain", "--ignore-submodules=dirty")
    for line in r.stdout.split("\n"):
        if not line:
            continue
        path = line[3:]
        if path.startswith('"'):
            path = path[1:]
        if path.endswith('"'):
            path = path[:-1]
        if sentinel_rel and path == sentinel_rel:
            continue
        if (fnmatch.fnmatchcase(path, "artifacts/logs/*") or fnmatch.fnmatchcase(path, "artifacts/scratch/*")
                or path in ("artifacts/session-handoff.json", "artifacts/session-interrupted.json", "artifacts/wrapup-requested")):
            continue
        if path == "artifacts/project-complete.json":
            if not completion_record_rides():
                continue
        elif (path in ("artifacts/deferrals.json", "artifacts/iterations/")
              or fnmatch.fnmatchcase(path, "artifacts/iterations/*/*.json")
              or fnmatch.fnmatchcase(path, "artifacts/iterations/*/")):
            if line[:2] in ("??", " M"):
                continue
        if any(path == "artifacts/" + s for s in TRANSIENT_SIGNALS):
            continue
        res.append(line)
    return res


def boundary_tree_clean():
    """_boundary_tree_clean (5952-5955)."""
    return not boundary_dirty_paths()


# --- step actions ------------------------------------------------------------------
def synthesize_completion():
    """_boundary_synthesize_completion (5991-6017)."""
    ap = S.art("phase-approval.json")
    if not os.path.isfile(ap):
        return False
    obj = jsonio.load(ap)
    if not isinstance(obj, dict):
        return False
    phase = jsonio.alt(obj.get("phase"), "unknown")
    rec = {
        "done": True,
        "summary": "Project complete — final phase " + jsonio.tostring(phase) + " approved: " + jsonio.tostring(jsonio.alt(obj.get("summary"), "")),
        "suggested_commit_message": "chore(workflow): project completion record (final phase " + jsonio.tostring(phase) + " approved)",
        "deferrals": jsonio.alt(obj.get("deferrals"), []),
        "final_phase": phase,
        "iteration": jsonio.alt(obj.get("iteration"), None),
        "recorded_by": SYNTH_RECORDED_BY,
    }
    try:
        jsonio.write(S.art("project-complete.json"), commit.completion_key_order(rec))
    except (OSError, ValueError):
        return False
    out("boundary-state: the approval carries final_phase: true and no completion record exists — recorded artifacts/project-complete.json from it (step 3).")
    return True


def boundary_derive():
    """_boundary_derive (6019-6048): (final, phase)."""
    ap = S.art("phase-approval.json")
    phase, final = "", False
    if os.path.isfile(ap):
        phase = jsonio.field_r(ap, "phase", "")
        if jsonio.field_r(ap, "final_phase", "false") == "true":
            if recover.artifact_never_landed(ap) or recover.approval_final_unrecorded():
                final = True
    if completion_record_claims():
        final = True
        phase = commit.completion_phase_as_written(S.art("project-complete.json"))
    if not phase:
        phase = "project" if final else "unknown"
    return final, phase


def plain_head_verified():
    """plain_head_verified (6282-6300)."""
    if str(S.BOUNDARY_STEP4_VERIFIED) == "1":
        return True
    if not git_ok("rev-parse", "-q", "--verify", "HEAD"):
        return True
    tree = git_out("rev-parse", "HEAD^{tree}")
    if not tree:
        return False
    memo = journal.boundary_get("verify_memo", "tree_sha", default="")
    memo = jsonio.raw(memo) if memo != "" else ""
    if not (memo and memo == tree):
        return False
    pa = journal.boundary_get("verify_memo", "passed_at", default="")
    return gate._verify_memo_fresh(jsonio.raw(pa) if pa != "" else "")


def boundary_prove(step):
    """boundary_prove (6050-6102): pure; True iff git/disk prove the step."""
    pc, ap = S.art("project-complete.json"), S.art("phase-approval.json")
    if step == 1:
        if not (os.path.isfile(ap) or os.path.isfile(pc)):
            return False
        d_final, d_phase = boundary_derive()
        rp = journal.boundary_get("phase", default="")
        rp = jsonio.raw(rp) if rp != "" else ""
        rf = jsonio.raw(journal.boundary_get("final", default=False))
        return rp == d_phase and rf == ("true" if d_final else "false")
    if step == 2:
        if S.BOUNDARY_WALK_CONTEXT == "iteration" and str(S.BOUNDARY_STEP2_ATTEMPTED) != "1":
            return False
        return (not recover.artifact_never_landed(ap)) or (str(S.BOUNDARY_APPROVAL_RIDES_COMPLETION) == "1" and boundary_final())
    if step == 3:
        if boundary_final():
            if not (os.path.isfile(pc) and not recover.artifact_never_landed(pc)
                    and not recover.artifact_never_landed(ap)):
                return False
            if str(S.BOUNDARY_STEP3_ATTEMPTED) == "1":
                return True
            return boundary_tree_clean()
        return True
    if step == 4:
        if squash_mode():
            return not branch.squash_pending()
        return plain_head_verified()
    if step == 5:
        if squash_mode():
            return git_ok("merge-base", "--is-ancestor", "refs/heads/" + S.SQUASH_TARGET, "HEAD")
        return True
    if step == 6:
        return True
    if step == 7:
        if not boundary_tree_clean():
            return False
        if os.path.isfile(S.art("session-interrupted.json")):
            return False
        if boundary_final():
            if squash_mode() and current_branch() != S.SQUASH_TARGET:
                return False
            ho = S.art("session-handoff.json")
            if os.path.isfile(ho) and not git_ok("ls-files", "--error-unmatch", "--", ho):
                return False
        return True
    return False


def boundary_sha_for(step):
    """_boundary_sha_for (6104-6112)."""
    if step == 2:
        if recover.artifact_never_landed(S.art("phase-approval.json")):
            return ""
        return git_out("rev-parse", "HEAD")
    if step in (3, 5, 7):
        return git_out("rev-parse", "HEAD")
    if step == 4:
        return git_out("rev-parse", "refs/heads/" + S.SQUASH_TARGET) if squash_mode() else ""
    return ""


def boundary_do(step, context, any_age):
    """boundary_do (6114-6237): 0 done, 2 nothing to commit, 1 refused/red,
    4 light escalation."""
    ap, pc = S.art("phase-approval.json"), S.art("project-complete.json")
    if step == 1:
        if jsonio.field_r(ap, "final_phase", "false") == "true" and recover.artifact_never_landed(ap):
            drop_unclaimed_carried_record()
        final, phase = boundary_derive()

        def f(cur, now):
            cur["phase"] = phase
            cur["final"] = final
            cur["context"] = context
            return cur
        journal.write(f)
        if final and not os.path.isfile(pc):
            if not synthesize_completion():
                return 1
        return 0
    if step == 2:
        if (str(any_age) != "1" and not artifact_written_this_iteration(ap)
                and S.PENDING_COMMIT_RETRY != "phase-approval"):
            out("boundary-state: the uncommitted phase-approval.json predates this iteration — it rides the completion commit (v0.12.3 freshness rule), not its own.")
            S.BOUNDARY_APPROVAL_RIDES_COMPLETION = 1
            return 0
        S.BOUNDARY_APPROVAL_RIDES_COMPLETION = 0
        S.BOUNDARY_STEP2_ATTEMPTED = 1
        if boundary_final() and not os.path.isfile(pc):
            if not synthesize_completion():
                return 1
        if context == "iteration":
            out("Phase approval artifact drives the commit (fresh this iteration).")
            return commit.commit_from_artifact(ap, "chore(workflow): approve completed phase")
        return commit.commit_pending_approval_first()
    if step == 3:
        if not os.path.isfile(pc):
            rp = journal.boundary_get("phase", default="")
            rp = jsonio.raw(rp) if rp != "" else ""
            ap_phase = jsonio.field_r(ap, "phase", "")
            if rp and rp != ap_phase:
                err("boundary-state: record names phase '%s' as final but the approval on disk is '%s' — not synthesizing a completion record from a stale record" % (rp, ap_phase))
                return 1
            if not recover.artifact_never_landed(ap) and not recover.approval_final_unrecorded():
                err("boundary-state: a commit since this approval landed already touched project-complete.json — a resumed project, not an unrecorded completion; not synthesizing")
                return 1
            if not synthesize_completion():
                return 1
        S.BOUNDARY_STEP3_ATTEMPTED = 1
        if completion_landed_at_head():
            return land_completion_leftovers()
        return commit.commit_from_artifact(pc, "chore(workflow): final session work + project completion record")
    if step == 4:
        if not squash_mode():
            return 0 if plain_verify_head() else 1
        return 0 if branch.catchup_squash(0) else 1
    if step == 5:
        branch.repair_half_squash()
        if not git_ok("merge-base", "--is-ancestor", "refs/heads/" + S.SQUASH_TARGET, "HEAD"):
            branch.write_branch_integrity_block(
                "'%s' moved out-of-band after the squash (its tip is not an ancestor of the work branch)" % S.SQUASH_TARGET,
                "git merge %s into the work branch by hand (resolve conflicts, re-verify), then re-run" % S.SQUASH_TARGET)
            return 1
        return 0
    if step == 6:
        rd = S.art("ready-to-deploy.json")
        present, mtime = False, None
        if os.path.isfile(rd):
            present = True
            try:
                mtime = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(os.stat(rd).st_mtime))
            except OSError:
                mtime = None

        def f(cur, now):
            cur["deploy"] = {"ready_to_deploy_present": present, "ready_to_deploy_mtime": mtime, "observed_at": now}
            return cur
        journal.write(f)
        return 0
    if step == 7:
        rm_f(S.art("session-interrupted.json"))
        if boundary_final():
            branch.clear_consumed_batons_at_completion()
            branch.rest_on_target()
            if journal.boundary_get("unlanded", default=None) is not None:
                journal.delete_field("unlanded")
        return 0
    return 1


def _dirty_names(n, quotes=True, sep=", "):
    names = []
    for ln in boundary_dirty_paths():
        p = ln[3:]
        if quotes:
            if p.startswith('"'):
                p = p[1:]
            if p.endswith('"'):
                p = p[:-1]
        names.append(p)
    return names[:n]


def land_completion_leftovers():
    """land_completion_leftovers (6239-6280)."""
    paths = ", ".join(_dirty_names(50))
    head0 = rev("HEAD")
    t0 = now_s()
    cc = git_out("log", "-1", "--format=%h", "HEAD", "--", "artifacts/project-complete.json")
    out("boundary-state: the completion record is committed (%s) but the tree is not — the rest of the iteration's work lands through the loop's verify-gated completion commit (the loop owns every commit; v0.18.2): %s" % (cc or "?", paths or "(unnamed)"))
    rc = commit.commit_from_artifact(
        S.art("project-complete.json"), "chore(workflow): the rest of the iteration's work",
        "The completion record was already committed (%s); this commit lands what that commit did not carry (phasekit v0.18.2: at a completion the loop checks the whole tree, whoever committed)." % (cc or "?"))
    if rc == 2 and rev("HEAD") == head0 and boundary_dirty_paths():
        rc = 1
    if rc in (0, 2) or rev("HEAD") != head0:
        journal.delete_field("unlanded")
        return rc
    why = "a commit gate refused it"
    vf = S.art("phase-verify-failed.json")
    if rc == 4:
        why = "light mode: the change touches scaffold-class files (escalated)"
    elif os.path.isfile(S.art("scope-refusal.json")):
        why = "a commit gate refused it (artifacts/scope-refusal.json)"
    elif os.path.isfile(vf) and int(os.stat(vf).st_mtime) >= t0:
        lbl = jsonio.field_r(vf, "label", "the verify gate")
        why = "refused by %s — artifacts/phase-verify-failed.json says why" % commit._cut_bytes(lbl.split("\n", 1)[0], 80)
    plist = _dirty_names(10 ** 9)
    ccfull = git_out("log", "-1", "--format=%H", "HEAD", "--", "artifacts/project-complete.json")

    def f(cur, now):
        cur["unlanded"] = {"paths": plist, "reason": why, "completion_commit": (ccfull or None), "at": now}
        return cur
    journal.write(f)
    err("boundary-state: NOT landed — the work the completion commit %s did not carry could not be verified (%s); it stays in the tree, named in boundary-state.json `unlanded`, and the walk stops at step 3 (never a red tree on the target; the next turn repairs it): %s" % (cc or "?", why, paths or "(unnamed)"))
    return rc


def plain_verify_head():
    """plain_verify_head (6302-6320)."""
    dirty = " ".join(ln[3:] for ln in boundary_dirty_paths()[:8])
    if dirty:
        if boundary_final():
            branch.write_landing_block(dirty)
            return False
        err("boundary-state: HEAD (%s) was not made by the loop's verify-gated commit, and the worktree differs from it (%s) — its tree cannot be judged exactly here; the boundary waits for the next verify-gated commit (v0.18.2)." % (git_out("rev-parse", "--short", "HEAD"), dirty))
        return False
    out("boundary-state: HEAD (%s) was not made by the loop's verify-gated commit — running the verify gate on its tree before the boundary counts (v0.18.2)." % git_out("rev-parse", "--short", "HEAD"))
    if not gate.run_verify_gate():
        return False
    S.BOUNDARY_STEP4_VERIFIED = 1
    return True


def land_kept_out_claim():
    """land_kept_out_claim (6347-6380)."""
    import glob
    out("boundary-state: the last unverified commit kept the deploy claim out — landing it with its tree, verify-gated (v0.18.0).")
    if not git_ok("add", "-f", "--", S.art("ready-to-deploy.json")):
        return False
    learn = glob.glob(os.path.join(S.ROOT_DIR, "docs/LEARNINGS*.md")) or [os.path.join(S.ROOT_DIR, "docs/LEARNINGS*.md")]
    git("add", "--", *learn)
    lines = []
    rc = 0
    if gate.run_verify_gate():
        rc, lines = commit.post_verify_commit_gates("wrapup")
    else:
        rc = 1
    for ln in lines:
        err(ln)
    if rc != 0:
        refused = [ln for ln in lines if ln.startswith("run-until-done: REFUSED —")]
        if refused:
            gate.record_commit_refusal("commit gate (after verify)", "\n".join(refused[:5]) + "\nThe commit gates that run after the verify gate refused the deploy claim's landing. Fix what the line above names, then end your turn — the loop retries.")
        git("reset", "-q", "--", S.art("ready-to-deploy.json"), *learn)
        return False
    r = git("commit", "-q", "-m", "chore(workflow): land the deploy claim the last unverified commit kept out",
            "-m", commit.phasekit_trailers("claim"))
    if r.returncode != 0:
        red = "\n".join(gate.redact_credentials(r.stderr.rstrip("\n")).split("\n")[-30:])
        gate.record_commit_refusal("git commit (git refused the loop's commit)", red + "\ngit refused the loop's commit of the kept-out deploy claim (a project git hook, the commit identity, signing). Fix what git names — never commit yourself: the loop retries.")
        return False
    gate.clear_commit_refusal()
    return True


# --- the walk ----------------------------------------------------------------------
def land_boundary(frm=1, context="iteration", any_age=1):
    """land_boundary (6382-6388)."""
    commit.landing_enter()
    try:
        return _land_boundary(frm, context, any_age)
    finally:
        commit.landing_leave()


def _wip_rode_approval():
    if head_kind("artifacts/phase-approval.json") == "wip":
        return True
    s = git_out("log", "-1", "--format=%s", "HEAD", "--", "artifacts/phase-approval.json")
    return s.startswith("wip: last-resort deadline commit (phasekit deadline watchdog) — ")


def _land_boundary(frm, context, any_age):
    """_land_boundary (6390-6514): 0 rested with new work, 2 rested with
    nothing new, 1 stopped, 4 light escalation."""
    ap, pc = S.art("phase-approval.json"), S.art("project-complete.json")
    walk_start = now_s()
    walk_gate = S.VERIFY_SECONDS_ACC
    S.BOUNDARY_APPROVAL_RIDES_COMPLETION = 0
    S.BOUNDARY_STEP2_ATTEMPTED = 0
    S.BOUNDARY_STEP3_ATTEMPTED = 0
    S.BOUNDARY_STEP4_VERIFIED = 0
    S.BOUNDARY_WALK_CONTEXT = context
    did = False
    if not os.path.isfile(journal.state_file()):
        journal.boundary_begin(0)
    recorded = journal.boundary_step()
    ka = journal.boundary_get("killed_after", default=None)
    killed = (", killed after step %s" % jsonio.raw(ka)) if ka is not None else ""
    out("boundary-state: landing from step %d (%s) — context %s; record was at step %d (%s)%s."
        % (frm, BOUNDARY_STEP_NAMES[frm], context, recorded, BOUNDARY_STEP_NAMES[recorded], killed))
    if context == "stranded":
        journal.set_fields(recovered_at=journal.NOW)
    if (context == "stranded" and not squash_mode()
            and not recover.artifact_never_landed(ap) and not recover.artifact_never_landed(pc)
            and _wip_rode_approval()):
        out("boundary-state: the approval rode an unverified wip — running the verify gate before its boundary counts (v0.18.0).")
        if not gate.run_verify_gate():
            S.BOUNDARY_WALK_CONTEXT = ""
            err("boundary-state: stopped at step 0 (before the walk) — the approval that rode the wip is red; record stays at step %d." % journal.boundary_step())
            return 1
    if (context == "stranded" and recover.kept_out_claim_only()
            and not recover.artifact_never_landed(ap) and not recover.artifact_never_landed(pc)
            and not recover.approval_final_unrecorded()):
        if not land_kept_out_claim():
            S.BOUNDARY_WALK_CONTEXT = ""
            err("boundary-state: stopped at step 0 (before the walk) — the kept-out deploy claim did not pass the verify gate; it stays on disk, unstaged; record stays at step %d." % journal.boundary_step())
            return 1
        did = True
    prior = S.COMPLETION_COMMIT_IN_PROGRESS
    if boundary_final() or context == "stranded":
        S.COMPLETION_COMMIT_IN_PROGRESS = 1
    if boundary_final():
        completion_residue_settle()
    for step in range(1, BOUNDARY_STEP_RESTED + 1):
        name = BOUNDARY_STEP_NAMES[step]
        if step == BOUNDARY_STEP_RESTED and boundary_final():
            completion_residue_settle()
        if not boundary_prove(step):
            act_blob = completion_blob_at_head()
            rc = boundary_do(step, context, any_age)
            if rc == 0:
                did = True
                if step in (2, 3) and boundary_final():
                    nb = completion_blob_at_head()
                    if nb and nb != act_blob:
                        completion_snapshot_ensure()
            elif rc == 2:
                pass
            else:
                S.COMPLETION_COMMIT_IN_PROGRESS = prior
                S.BOUNDARY_WALK_CONTEXT = ""
                err("boundary-state: stopped at step %d (%s) — rc %d; record stays at step %d (%s)."
                    % (step, name, rc, journal.boundary_step(), jsonio.raw(journal.boundary_get("step_name", default="idle"))))
                return rc
            if step == 1 and boundary_final():
                S.COMPLETION_COMMIT_IN_PROGRESS = 1
            if not boundary_prove(step):
                S.COMPLETION_COMMIT_IN_PROGRESS = prior
                S.BOUNDARY_WALK_CONTEXT = ""
                err("boundary-state: step %d (%s) could not be proven after its action — stopping; record stays at step %d." % (step, name, journal.boundary_step()))
                return 1
        journal.boundary_kill_probe(step, "pre")
        sha = boundary_sha_for(step)
        journal.boundary_advance(step, sha)
        journal.boundary_kill_probe(step, "post")
        if step == 3 and boundary_final():
            completion_residue_settle()
    S.COMPLETION_COMMIT_IN_PROGRESS = prior
    S.BOUNDARY_WALK_CONTEXT = ""
    if boundary_final() and journal.boundary_get("unlanded", default=None) is not None:
        journal.delete_field("unlanded")
    out("boundary-state: rested (step %d) — %s for phase %s%s."
        % (BOUNDARY_STEP_RESTED, "final boundary" if boundary_final() else "phase boundary",
           jsonio.raw(journal.boundary_get("phase", default="unknown")),
           "" if did else " (nothing new to commit)"))
    if did:
        w = now_s() - walk_start - (S.VERIFY_SECONDS_ACC - walk_gate)
        ledger.cost_sample("w", max(w, 0))
        return 0
    return 2


def finish_complete(why=""):
    """finish_complete (3080-3105): the ONE exit of a complete iteration."""
    rm_f(S.art("logs/.carried-completion"))
    if why:
        out(why)
    if squash_mode() and current_branch() != S.SQUASH_TARGET:
        branch.rest_on_target()
    if not boundary_prove(BOUNDARY_STEP_RESTED):
        err("boundary-state: the completion landed (record final, step %d) but the tree did not rest (step 7 unproven: HEAD on '%s'; changes the completion commit did not carry — older work, a deletion, or a later turn's own; a write made after it in the turn that committed it is restored since v0.18.1, the verify gate's footprint at the gate since v0.14.10) — left as is, nothing else runs (v0.14.9):"
            % (journal.boundary_step(), current_branch()))
        st = git("status", "--porcelain").stdout
        for ln in st.split("\n"):
            if ln:
                err("  " + ln)
    out("Run finished successfully.")
    raise LoopExit(0)


# --- writes after the completion commit ---------------------------------------------
def completion_blob_at_head():
    return rev("HEAD:artifacts/project-complete.json")


def completion_landed_at_head():
    pc = S.art("project-complete.json")
    return os.path.isfile(pc) and completion_blob_at_head() != "" and not recover.artifact_never_landed(pc)


def completion_snapshot_take(src, blob):
    """completion_snapshot_take (3194-3218)."""
    if not blob:
        return
    c = git_out("log", "-1", "--format=%H", "HEAD", "--", "artifacts/project-complete.json")
    snap = gate.gate_status_snapshot(optional_locks=False)
    if snap is None:
        err("boundary-state: git status unavailable — no snapshot at the completion commit (a later write is left for the rest to name)")
        return
    before = [gate._b64(r) for r in snap]

    def f(cur, now):
        cur["completion_snapshot"] = {"blob": blob, "commit": (c or None), "source": src, "at": now, "before": before}
        return cur
    journal.write(f)


def completion_snapshot_ensure():
    """completion_snapshot_ensure (3220-3232)."""
    if not completion_landed_at_head():
        return
    blob = completion_blob_at_head()
    cur = journal.boundary_get("completion_snapshot", "blob", default="")
    if (jsonio.raw(cur) if cur != "" else "") == blob:
        return
    completion_snapshot_take("landing", blob)


def completion_snapshot_drop():
    """completion_snapshot_drop (3234-3242)."""
    if not os.path.isfile(journal.state_file()):
        return
    if journal.boundary_get("completion_snapshot", default=None) is None:
        return
    journal.delete_field("completion_snapshot")


def completion_residue_settle():
    """completion_residue_settle (3244-3314)."""
    if not boundary_final():
        return
    blob = completion_blob_at_head()
    cur = journal.boundary_get("completion_snapshot", "blob", default="")
    if not (blob and (jsonio.raw(cur) if cur != "" else "") == blob):
        return
    raw_before = journal.boundary_get("completion_snapshot", "before", default=None)
    before = [gate._unb64(x) for x in raw_before if isinstance(x, str) and x] if isinstance(raw_before, list) else []
    after = gate.gate_status_snapshot()
    if after is None:
        return
    paths = gate.gate_footprint_diff(before, after)
    if not paths:
        return
    stamp = "%s-%d-%d" % (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), os.getpid(), int.from_bytes(os.urandom(2), "big") % 32768)
    d = os.path.join(S.ARTIFACTS_DIR, "logs", "post-completion", stamp)
    keep, left = [], []
    if mkdir_p(os.path.join(d, "untracked")):
        for xy, path in paths:
            ok = False
            if xy == "??":
                r = subprocess.run(["cp", "-a", "--parents", "--", path.rstrip("/"), os.path.join(d, "untracked") + "/"],
                                   cwd=S.ROOT_DIR, capture_output=True)
                ok = r.returncode == 0
            else:
                r = gate._gate_git("diff", "--binary", "HEAD", "--", path)
                if r.returncode == 0:
                    with open(os.path.join(d, "tracked.patch"), "a", encoding="utf-8", errors="surrogateescape") as fh:
                        fh.write(r.stdout)
                    ok = True
            if ok:
                keep.append((xy, path))
            else:
                left.append(path)
    else:
        left = [p for _, p in paths]
    if keep:
        gate.gate_footprint_restore(keep)
        was = {}
        for xy, k in before:
            was[k] = xy
        now_map = {}
        r2 = gate.gate_status_snapshot()
        if r2 is not None:
            for xy, k in r2:
                now_map[k] = xy
        done = []
        for xy, k in keep:
            if k in now_map and now_map[k] != was.get(k, ""):
                left.append(k)
            elif xy == "??" and (os.path.exists(os.path.join(S.ROOT_DIR, k.rstrip("/"))) or os.path.islink(os.path.join(S.ROOT_DIR, k.rstrip("/")))):
                left.append(k)
            else:
                done.append(k)
        if done:
            rel = os.path.relpath(d, S.ROOT_DIR)

            def f(cur, now):
                pcmp = jsonio.alt(cur.get("post_completion"), {})
                prev = jsonio.alt(pcmp.get("restored"), []) if isinstance(pcmp, dict) else []
                cs = cur.get("completion_snapshot")
                cur["post_completion"] = {"restored": sorted(set(list(prev) + done)), "residue": rel,
                                          "commit": jsonio.alt(jsonio.get(cs, "commit"), None), "at": now}
                return cur
            journal.write(f)
            cc = journal.boundary_get("completion_snapshot", "commit", default="?")
            err("boundary-state: %d path(s) were written AFTER the completion commit %s — the iteration is terminal, so they are restored to the committed state and named, never landed (v0.18.1); the bytes are kept under %s/: %s"
                % (len(done), jsonio.raw(cc)[:12], rel, ", ".join(done)))
    if left:
        err("boundary-state: WARN — %d path(s) written after the completion commit are NOT restored (their bytes could not be kept under artifacts/logs/post-completion/ — a restore never discards what the residue did not keep — or git could not restore them: a submodule, a refused checkout) — left as is: %s"
            % (len(left), " ".join(left)))
