"""Loop-start recovery: which landing, if any, the previous session left open.

`recovery_arm()` is the eight `elif` arms of run-until-done.sh at 395cd98
(lines 8280-8340) plus the sha-reachability check that follows them, as one
function returning (from_step, why). The predicates it reads are ported here
with the bash names.
"""

import os

from . import jsonio, journal, landing, branch, commit
from .ctx import S, err, git, git_ok, git_out, current_branch, squash_mode, head_kind, TRANSIENT_SIGNALS


def artifact_never_landed(path):
    """artifact_never_landed (1816-1819 region, line 527 of the branch block):
    the file exists and git status names it (untracked, modified, ignored)."""
    if not os.path.isfile(path):
        return False
    r = git("status", "--porcelain", "--ignored=matching", "--", path)
    return r.returncode == 0 and r.stdout != ""


def _landing_commit_of(rel):
    """_landing_commit_of (2936-2948): the OLDEST commit in the path's history
    carrying HEAD's blob of it."""
    blob = git_out("rev-parse", "-q", "--verify", "HEAD:" + rel)
    if not blob:
        return ""
    out = ""
    for c in git_out("log", "--format=%H", "--", rel).splitlines():
        if not c:
            continue
        if git_out("rev-parse", "-q", "--verify", "%s:%s" % (c, rel)) != blob:
            continue
        out = c
    return out


def approval_final_unrecorded():
    """approval_final_unrecorded (2907-2934)."""
    ap = S.art("phase-approval.json")
    if not os.path.isfile(ap):
        return False
    if jsonio.field_r(ap, "final_phase", "false") != "true":
        return False
    if artifact_never_landed(ap):
        return False
    if os.path.isfile(S.art("project-complete.json")):
        return False
    if git_ok("cat-file", "-e", "HEAD:artifacts/project-complete.json"):
        return False
    ap_commit = _landing_commit_of("artifacts/phase-approval.json")
    if not ap_commit:
        return False
    return git_out("rev-list", "%s..HEAD" % ap_commit, "--", "artifacts/project-complete.json") == ""


def unstamped_final_approval_is_this_iterations():
    """unstamped_final_approval_is_this_iterations (2950-2968)."""
    ap_commit = _landing_commit_of("artifacts/phase-approval.json")
    if not ap_commit:
        return False
    pc = S.art("project-complete.json")
    if os.path.isfile(pc) and not artifact_never_landed(pc):
        rc_commit = _landing_commit_of("artifacts/project-complete.json")
        return rc_commit != "" and rc_commit == ap_commit
    if git_ok("cat-file", "-e", "HEAD:artifacts/project-complete.json"):
        return False
    return git_out("rev-list", "%s..HEAD" % ap_commit, "--", "artifacts/project-complete.json") == ""


def boundary_complete():
    """boundary_complete (2978-2998): final, step >= 6, the completion record
    on disk and landed at HEAD."""
    if not os.path.isfile(journal.state_file()):
        return False
    if jsonio.raw(journal.boundary_get("final", default=False)) != "true":
        return False
    if journal.boundary_step() < 6:
        return False
    pc = S.art("project-complete.json")
    if not os.path.isfile(pc):
        return False
    return not artifact_never_landed(pc)


def boundary_same_iteration(block=""):
    """boundary_same_iteration (3014-3030). block: "" or "previous"."""
    rec = journal.read() or {}
    b = rec if block == "" else jsonio.alt(rec.get(block), None)
    if not isinstance(b, dict):
        b = {}
    schema = jsonio.raw(jsonio.alt(b.get("schema"), 1))
    schema = int(schema) if schema.isdigit() else 1
    if schema >= 2:
        r = b.get("iteration")
        cur = journal.supervising_iteration_json()
        # `.iteration | tojson` of a missing block is "null"
        if r is not None and cur is not None:
            return jsonio.dumps_c(r) == jsonio.dumps_c(cur)
    br = jsonio.alt(b.get("branch"), None)
    br = jsonio.raw(br) if br is not None else ""
    return br != "" and br == current_branch()


def boundary_complete_here():
    """boundary_complete_here (3000-3012)."""
    return boundary_complete() and boundary_same_iteration()


def completion_in_flight():
    """completion_in_flight (3032-3078)."""
    if not git_ok("cat-file", "-e", "HEAD:artifacts/project-complete.json"):
        return False
    if not os.path.isfile(journal.state_file()):
        return False
    rc = git_out("log", "-1", "--format=%H", "HEAD", "--", "artifacts/project-complete.json")
    if not rc:
        return False
    base = commit.iteration_base_sha(commit.supervising_iteration_label())
    if base:
        if rc == base:
            if git_out("log", "-1", "--format=%(trailers:key=Phasekit-Kind,valueonly,separator=%x2C)", base) == "intake":
                return False
        elif not git_ok("merge-base", "--is-ancestor", base, rc):
            return False
    rec = journal.read() or {}
    for blk in ("", "previous"):
        if not boundary_same_iteration(blk):
            continue
        b = rec if blk == "" else jsonio.alt(rec.get(blk), {})
        if not isinstance(b, dict):
            b = {}
        uc = jsonio.get(b, "unlanded", "completion_commit")
        uc = "" if uc is None or uc is False else jsonio.raw(uc)
        if uc and uc == rc:
            return True
        if jsonio.raw(jsonio.alt(b.get("final"), False)) != "true":
            continue
        st = jsonio.raw(jsonio.alt(b.get("step"), 0))
        st = int(st) if st in ("0", "1", "2", "3", "4", "5", "6", "7") else 0
        if 1 <= st < 6:
            return True
    return False


def kept_out_claim_only():
    """kept_out_claim_only (6322-6345)."""
    if head_kind() != "wip":
        return False
    found = False
    r = git("status", "--porcelain", "--untracked-files=all")
    for line in r.stdout.splitlines():
        if not line:
            continue
        path = line[3:]
        if path.startswith('"'):
            path = path[1:]
        if path.endswith('"'):
            path = path[:-1]
        if (path.startswith("artifacts/logs/") or path.startswith("artifacts/scratch/")
                or path in ("artifacts/session-handoff.json", "artifacts/session-interrupted.json",
                            "artifacts/wrapup-requested")):
            continue
        if path == "artifacts/ready-to-deploy.json":
            found = True
            continue
        if _glob_learnings(path):
            continue
        if any(path == "artifacts/" + sig for sig in TRANSIENT_SIGNALS):
            continue
        if path == "artifacts/deferrals.json" or _iter_json(path):
            continue
        return False
    return found


def _glob_learnings(path):
    import fnmatch
    return fnmatch.fnmatchcase(path, "docs/LEARNINGS*.md")


def _iter_json(path):
    import fnmatch
    return fnmatch.fnmatchcase(path, "artifacts/iterations/*/*.json")


def recovery_arm():
    """The loop-start recovery's arm (8280-8340): (from_step, why); why "" =
    nothing to recover. Also discards a record whose sha_at_step is
    unreachable (with the loud line), exactly as the bash."""
    pc = S.art("project-complete.json")
    ap = S.art("phase-approval.json")
    frm, why = 0, ""
    if landing.completion_record_claims() and artifact_never_landed(pc):
        frm, why = 1, "Stranded project-complete.json from a prior session detected — attempting its final commit before starting."
    elif artifact_never_landed(ap):
        frm, why = 1, "Stranded phase-approval.json from a prior session detected — landing it before starting (v0.14.5: at loop start, before any orientation; verify-gated as always)."
    elif branch.squash_pending():
        frm, why = 2, "Branch-per-iteration: an approval-class commit on the work branch has not reached '%s' — catching up before starting." % S.SQUASH_TARGET
    elif approval_final_unrecorded():
        frm, why = 1, "The landed phase-approval.json names the final phase (final_phase: true) and no commit since it has recorded a completion — recording it before starting."
    elif completion_in_flight() and not boundary_complete():
        frm, why = 1, "The committed completion record is this iteration's and its landing never finished — continuing it before starting (v0.18.2)."
    elif kept_out_claim_only():
        frm, why = 2, "The last commit is an unverified wip that kept the deploy claim out — landing the claim with its tree and proving the boundary before starting (v0.18.0)."
    elif (os.path.isfile(ap) and not artifact_never_landed(ap) and not os.path.isfile(pc)
          and not journal.boundary_phase_rested(jsonio.field_r(ap, "phase", "unknown"))
          and landing.boundary_tree_clean()):
        frm, why = 2, "The landed phase-approval.json (phase %s) has no rested boundary on record — proving its sequence before starting." % jsonio.field_r(ap, "phase", "unknown")
    recorded = journal.boundary_step()
    if 1 <= recorded < journal.BOUNDARY_STEP_RESTED:
        ok = True
        rec_branch = journal.boundary_get("branch", default="")
        rec_branch = jsonio.raw(rec_branch) if rec_branch != "" else ""
        sas = journal.boundary_get("sha_at_step", default={})
        values = []
        if isinstance(sas, dict):
            values = [jsonio.raw(v) for v in sas.values()]
        for sha in values:
            if not sha:
                continue
            if git_ok("merge-base", "--is-ancestor", sha, "HEAD"):
                continue
            if squash_mode() and git_ok("merge-base", "--is-ancestor", sha, "refs/heads/" + S.SQUASH_TARGET):
                continue
            if (rec_branch and git_ok("rev-parse", "-q", "--verify", "refs/heads/" + rec_branch)
                    and git_ok("merge-base", "--is-ancestor", sha, "refs/heads/" + rec_branch)):
                continue
            ok = False
            break
        if ok:
            if not why:
                frm = 1
                why = ("boundary-state.json records step %d (%s) for phase %s — the previous session ended mid-sequence; continuing it before starting."
                       % (recorded, journal.BOUNDARY_STEP_NAMES[recorded],
                          jsonio.raw(journal.boundary_get("phase", default="unknown"))))
        else:
            err("boundary-state: the record's sha_at_step names commits neither HEAD, the target nor the recorded work branch reaches (an operator moved HEAD?) — discarding the record; recovery uses git's own evidence only.")

            def f(cur, now):
                cur["step"] = 0
                cur["step_name"] = "idle"
                cur["discarded_at"] = now
                cur["discarded_reason"] = "sha_at_step unreachable from HEAD, the target or the recorded work branch"
                return cur
            journal.write(f)
    return frm, why
