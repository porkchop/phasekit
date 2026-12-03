"""Branch-per-iteration: the squash onto the target, the merge-back, the rest.

Ported from scripts/run-until-done.sh at 395cd98, lines 1256-1716:
auto_push_if_enabled, write_branch_integrity_block, write_landing_block,
squash_applies_to, squash_pending, merge_back_from_target,
repair_half_squash, ensure_work_branch, squash_to_target,
clear_consumed_batons_at_completion, rest_on_target, catchup_squash,
ensure_squashed_or_block. Plumbing only (commit-tree / update-ref): the
working tree and the index are never touched by a squash.
"""

import os
import re
import shutil
import time

from . import jsonio, journal, gate, commit, landing
from .ctx import (S, out, err, git, git_ok, git_out, rev, current_branch, squash_mode, now_iso,
                  mktemp_d, TRANSIENT_SIGNALS)


def write_branch_integrity_block(reason, next_step):
    """write_branch_integrity_block (1337-1357)."""
    jsonio.write(S.art("phase-blocked.json"), {
        "blocked": True,
        "blocker_kind": "branch-integrity",
        "reason": reason,
        "summary": "branch-per-iteration: " + reason,
        "target": S.SQUASH_TARGET,
        "branch": current_branch(),
        "next_step": next_step,
        "ts": now_iso(),
    })
    S.BRANCH_INTEGRITY_BLOCKED = 1
    err("run-until-done: BLOCKED (branch-integrity) — %s. See artifacts/phase-blocked.json." % reason)


def write_landing_block(paths, why=None):
    """write_landing_block (1359-1377)."""
    why = why or "the worktree differs from HEAD in paths no loop commit can carry"
    jsonio.write(S.art("phase-blocked.json"), {
        "blocked": True,
        "blocker_kind": "landing",
        "reason": "the completion cannot land: " + why + ("" if paths == "" else " (" + paths + ")"),
        "summary": "landing: " + why,
        "branch": current_branch(),
        "next_step": "make the listed paths match HEAD (they are changes no loop commit can carry — the loop never lands what it cannot verify), then re-run: the committed completion lands at the next start",
        "ts": now_iso(),
    })
    S.BRANCH_INTEGRITY_BLOCKED = 1
    err("run-until-done: BLOCKED (landing) — the completion cannot land: %s%s. See artifacts/phase-blocked.json." % (why, " (%s)" % paths if paths else ""))


def squash_applies_to(path):
    """squash_applies_to (1379-1386)."""
    return squash_mode() and os.path.basename(path) in ("phase-approval.json", "project-complete.json")


def squash_pending():
    """squash_pending (1388-1402)."""
    if not squash_mode():
        return False
    for f in ("phase-approval.json", "project-complete.json"):
        hb = rev("HEAD:artifacts/" + f)
        if not hb:
            continue
        tb = rev("refs/heads/%s:artifacts/%s" % (S.SQUASH_TARGET, f))
        if hb != tb:
            return True
    return False


def merge_back_from_target():
    """merge_back_from_target (1404-1415)."""
    head = git_out("rev-parse", "HEAD")
    if not head:
        return False
    tree = git_out("rev-parse", head + "^{tree}")
    if not tree:
        return False
    r = git("commit-tree", tree, "-p", head, "-p", "refs/heads/" + S.SQUASH_TARGET,
            "-m", "chore(workflow): merge-back %s after squash (phasekit v0.14.0)" % S.SQUASH_TARGET,
            "-m", commit.phasekit_trailers("merge-back"))
    if r.returncode != 0:
        return False
    m = r.stdout.strip()
    return git_ok("update-ref", "-m", "phasekit merge-back", "refs/heads/" + current_branch(), m, head)


def repair_half_squash():
    """repair_half_squash (1417-1437)."""
    if not squash_mode():
        return True
    if not git_ok("rev-parse", "-q", "--verify", "refs/heads/" + S.SQUASH_TARGET):
        return True
    if git_ok("merge-base", "--is-ancestor", "refs/heads/" + S.SQUASH_TARGET, "HEAD"):
        return True
    body = git_out("log", "-1", "--format=%B", "refs/heads/" + S.SQUASH_TARGET)
    found = [m.group(1) for m in re.finditer(r"^phasekit-squash: [^@\n]*@([0-9a-f]{7,40})$", body, re.M)]
    frm = found[-1] if found else ""
    if not frm:
        return True
    if not git_ok("rev-parse", "-q", "--verify", frm + "^{commit}"):
        return True
    if not git_ok("merge-base", "--is-ancestor", frm, "HEAD"):
        return True
    if git_out("rev-parse", "refs/heads/%s^{tree}" % S.SQUASH_TARGET) != git_out("rev-parse", frm + "^{tree}"):
        return True
    out("Branch-per-iteration: completing an interrupted squash (merge-back was missing).")
    return merge_back_from_target()


def ensure_work_branch():
    """ensure_work_branch (1439-1529). True = HEAD is on a work branch."""
    if not squash_mode():
        return True
    T = S.SQUASH_TARGET
    cur = current_branch()
    if not git_ok("rev-parse", "-q", "--verify", "refs/heads/" + T):
        write_branch_integrity_block("PHASEKIT_SQUASH_TARGET='%s' is not a local branch" % T,
                                     "create or fetch branch '%s', or unset PHASEKIT_SQUASH_TARGET, then re-run" % T)
        return False
    if cur == "HEAD":
        write_branch_integrity_block("detached HEAD — the loop needs a work branch",
                                     "check out '%s' (the loop creates the work branch) or an existing work branch, then re-run" % T)
        return False
    want = os.environ.get("PHASEKIT_WORK_BRANCH", "")
    if cur == T:
        if not want:
            want = "iter/" + time.strftime("%Y%m%dT%H%M%SZ", time.gmtime())
        if git_ok("rev-parse", "-q", "--verify", "refs/heads/" + want):
            trees = git_out("log", "-n", "500", "--format=%T", "refs/heads/" + T).splitlines()
            if git_out("rev-parse", "refs/heads/%s^{tree}" % want) not in trees:
                art_rel = os.path.relpath(S.ARTIFACTS_DIR, S.ROOT_DIR) if S.ARTIFACTS_DIR else "artifacts"
                real = []
                for p in git_out("diff", "--no-renames", "--name-only",
                                 "refs/heads/%s...refs/heads/%s" % (T, want)).splitlines():
                    if not p:
                        continue
                    if p in (art_rel + "/session-handoff.json", art_rel + "/session-interrupted.json"):
                        continue
                    if any(p == art_rel + "/" + s for s in TRANSIENT_SIGNALS):
                        continue
                    real.append(p)
                if real:
                    write_branch_integrity_block(
                        "work branch '%s' already exists with content '%s' does not carry (differs in: %s), while HEAD is on '%s'"
                        % (want, T, " ".join(real[:5]), T),
                        "check out '%s' and re-run (the loop squashes it at the next approval), or retire the branch by hand" % want)
                    return False
                out("Branch-per-iteration: re-entering '%s' — it differs from '%s' only by transient signals or batons." % (want, T))
            if not git_ok("checkout", "-q", want):
                write_branch_integrity_block("could not check out work branch '%s'" % want, "resolve the checkout failure by hand, then re-run")
                return False
            if not git_ok("merge-base", "--is-ancestor", "refs/heads/" + T, "HEAD"):
                if not git_ok("merge", "-q", "--no-edit", "refs/heads/" + T):
                    git("merge", "--abort")
                    write_branch_integrity_block("could not bring '%s' into re-entered work branch '%s'" % (T, want),
                                                 "merge %s into '%s' by hand, then re-run" % (T, want))
                    return False
        else:
            if not git_ok("checkout", "-q", "-b", want):
                write_branch_integrity_block("could not create work branch '%s'" % want, "resolve the checkout failure by hand, then re-run")
                return False
            sha = git_out("rev-parse", "HEAD")
            journal.set_fields(work_base={"branch": want, "sha": sha})
        out("Branch-per-iteration: work branch '%s' (squash target '%s')." % (want, T))
    elif want and cur != want:
        write_branch_integrity_block("HEAD is on '%s' but PHASEKIT_WORK_BRANCH='%s'" % (cur, want),
                                     "check out '%s' (or '%s', and the loop will create/enter '%s'), then re-run" % (want, T, want))
        return False
    else:
        out("Branch-per-iteration: on work branch '%s' (squash target '%s')." % (cur, T))
    repair_half_squash()
    if not git_ok("merge-base", "--is-ancestor", "refs/heads/" + T, "HEAD"):
        write_branch_integrity_block("'%s' moved out-of-band (its tip is not an ancestor of the work branch)" % T,
                                     "git merge %s into the work branch by hand (resolve conflicts, re-verify), then re-run" % T)
        return False
    return True


def squash_to_target(msg, verified=1, facts=""):
    """squash_to_target (1531-1636). True = squashed or nothing to do."""
    if not squash_mode():
        return True
    T = S.SQUASH_TARGET
    work = current_branch()
    if work in ("HEAD", T):
        write_branch_integrity_block("cannot squash: HEAD is on '%s', not a work branch" % work,
                                     "check out '%s' and re-run (the loop creates the work branch)" % T)
        return False
    if not git_ok("rev-parse", "-q", "--verify", "refs/heads/" + T):
        write_branch_integrity_block("PHASEKIT_SQUASH_TARGET='%s' is not a local branch" % T,
                                     "create or fetch branch '%s', then re-run" % T)
        return False
    repair_half_squash()
    old_target = git_out("rev-parse", "refs/heads/" + T)
    head = git_out("rev-parse", "HEAD")
    tree = git_out("rev-parse", head + "^{tree}")
    if not git_ok("merge-base", "--is-ancestor", old_target, head):
        write_branch_integrity_block(
            "squash refused: '%s' moved out-of-band (tip %s is not an ancestor of '%s')" % (T, git_out("rev-parse", "--short", old_target), work),
            "git merge %s into '%s' by hand (resolve conflicts, re-verify), then re-run — the squash retries at the next boundary" % (T, work))
        return False
    if tree == git_out("rev-parse", old_target + "^{tree}"):
        out("Branch-per-iteration: '%s' already carries this tree — nothing to squash." % T)
        return True
    if git_ok("rev-parse", "-q", "--verify", "refs/remotes/origin/" + T):
        if shutil.which("timeout"):
            import subprocess
            ok = subprocess.run(["timeout", "20", "git", "fetch", "-q", "origin", T],
                                capture_output=True).returncode == 0
        else:
            ok = git_ok("fetch", "-q", "origin", T)
        if not ok:
            out("  (branch-per-iteration: remote fetch unavailable — last-seen origin/%s used for the guard)" % T)
        remote_target = git_out("rev-parse", "refs/remotes/origin/" + T)
        if not git_ok("merge-base", "--is-ancestor", remote_target, head):
            write_branch_integrity_block(
                "squash refused: origin/%s (%s) is ahead of the work branch" % (T, git_out("rev-parse", "--short", remote_target)),
                "git fetch, then git merge origin/%s into '%s' by hand (resolve conflicts, re-verify), then re-run" % (T, work))
            return False
    if str(verified) != "1":
        dirty = landing.boundary_dirty_paths()
        sq_dirty = " ".join(ln[3:] for ln in dirty[:8])
        if sq_dirty:
            if landing.boundary_final():
                write_landing_block(sq_dirty)
                return False
            err("Branch-per-iteration: squash deferred — the worktree differs from HEAD (%s), and the catch-up squash judges exactly the tree it lands; the next verify-gated commit carries the difference (v0.18.2)." % sq_dirty)
            return False
        out("Branch-per-iteration: squash caught up at a boundary — running the verify gate on the branch tree first.")
        if not gate.run_verify_gate():
            err("Branch-per-iteration: squash deferred — the verify gate is red (artifacts/phase-verify-failed.json); the next approval carries this work.")
            return False
    trailer = "phasekit-squash: %s@%s" % (work, git_out("rev-parse", "--short", head))
    if facts:
        trailer = trailer + "\n" + facts
    r = git("commit-tree", tree, "-p", old_target, "-m", msg, "-m", trailer)
    if r.returncode != 0:
        write_branch_integrity_block("git commit-tree failed while squashing", "inspect the repository (git fsck), then re-run")
        return False
    s = r.stdout.strip()
    if not git_ok("update-ref", "-m", "phasekit squash (%s)" % work, "refs/heads/" + T, s, old_target):
        write_branch_integrity_block("'%s' moved while the squash was in progress" % T, "re-run — the guard re-evaluates at the next boundary")
        return False
    if not merge_back_from_target():
        write_branch_integrity_block("merge-back failed after squashing to %s" % git_out("rev-parse", "--short", s),
                                     "re-run — repair_half_squash completes the merge-back at the next boundary")
        return False
    out("Branch-per-iteration: squashed '%s' onto '%s' as %s (was %s)." % (
        work, T, git_out("rev-parse", "--short", s), git_out("rev-parse", "--short", old_target)))
    return True


def clear_consumed_batons_at_completion():
    """clear_consumed_batons_at_completion (1638-1653)."""
    f = S.art("session-handoff.json")
    if not os.path.isfile(f):
        return
    if git_ok("ls-files", "--error-unmatch", "--", f):
        return
    try:
        os.unlink(f)
        out("run-until-done: removed consumed baton session-handoff.json — the iteration concluded, nothing is in flight")
    except OSError:
        pass


def rest_on_target():
    """rest_on_target (1655-1672)."""
    if not squash_mode():
        return
    work = current_branch()
    if work in (S.SQUASH_TARGET, "HEAD"):
        return
    if git_out("rev-parse", "HEAD^{tree}") != git_out("rev-parse", "refs/heads/%s^{tree}" % S.SQUASH_TARGET):
        return
    if git_ok("checkout", "-q", S.SQUASH_TARGET):
        out("Branch-per-iteration: iteration complete — resting on '%s' (work branch '%s' kept)." % (S.SQUASH_TARGET, work))
        clear_consumed_batons_at_completion()
    else:
        err("  WARN: branch-per-iteration: could not check out '%s' at completion — HEAD stays on '%s'." % (S.SQUASH_TARGET, work))


def catchup_squash(verified=0):
    """catchup_squash (1674-1700)."""
    src = "phase-approval.json"
    fallback = "chore(workflow): approved phase (squash caught up at a boundary)"
    pcb = rev("HEAD:artifacts/project-complete.json")
    if pcb and pcb != rev("refs/heads/%s:artifacts/project-complete.json" % S.SQUASH_TARGET):
        src = "project-complete.json"
        fallback = "chore(workflow): project completion record (squash caught up at a boundary)"
    d = mktemp_d()
    p = os.path.join(d, src)
    r = git("show", "HEAD:artifacts/" + src, binary=True)
    with open(p, "wb") as fh:
        fh.write(r.stdout if r.returncode == 0 else b"")
    msg = jsonio.field_r(p, "suggested_commit_message", "")
    if not msg:
        msg = commit.summary_line(p)
    if not msg:
        msg = fallback
    obj = jsonio.load(p)
    S.FACTS_ITERATION = commit.normalize_iteration_label(obj.get("iteration") if isinstance(obj, dict) else None)
    try:
        composed = commit.compose_commit_message(msg, p)
    except Exception:  # noqa: BLE001 — the bash's `2>/dev/null || true`
        composed = msg
    msg = composed or fallback
    out("Branch-per-iteration: an approval-class commit on the work branch has not reached '%s' — squashing now." % S.SQUASH_TARGET)
    facts = commit.phasekit_trailers("squash", p)
    S.FACTS_ITERATION = ""
    ok = squash_to_target(msg, verified, facts)
    shutil.rmtree(d, ignore_errors=True)
    return ok


def ensure_squashed_or_block(verified=0, completion=""):
    """ensure_squashed_or_block (1702-1716)."""
    if not squash_mode():
        return True
    if squash_pending():
        if not catchup_squash(verified):
            return False
    if completion == "completion":
        rest_on_target()
    return True


def auto_push_if_enabled():
    """auto_push_if_enabled (1256-1286)."""
    if os.environ.get("AUTO_PUSH", "") != "1":
        return
    out("AUTO_PUSH=1 — pushing to remote...")
    import subprocess
    import sys
    sys.stdout.flush()
    if squash_mode():
        if (subprocess.run(["git", "push", "-u", "origin", "HEAD"], stderr=subprocess.STDOUT).returncode == 0
                and subprocess.run(["git", "push", "origin", S.SQUASH_TARGET], stderr=subprocess.STDOUT).returncode == 0):
            out("  Pushed (work branch + %s)." % S.SQUASH_TARGET)
        else:
            err("  WARN: git push failed (commits are local; continuing loop)")
        return
    if subprocess.run(["git", "push"], stderr=subprocess.STDOUT).returncode == 0:
        out("  Pushed.")
    else:
        err("  WARN: git push failed (commit is local; continuing loop)")
