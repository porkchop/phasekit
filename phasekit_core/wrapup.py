"""The session's end without a verdict: the wrap-up commit, the last-resort
wip, the batons.

Ported from scripts/run-until-done.sh at 395cd98: write_session_handoff
(2617-2649), write_provisional_handoff (2651-2690),
clear_provisional_handoff_on_exit (2692-2714), deadline_lastresort_commit
(6747-6959), _wip_phase_source (6961-6968), _disarm_deploy_artifact
(6970-7025), wrapup_commit (7317-7581).
"""

import glob
import os
import time

from . import jsonio, journal, gate, branch, commit, recover, landing, refusals
from .ctx import (S, out, err, git, git_ok, git_out, now_iso, rm_f, newer, VERDICT_ARTIFACTS)


def write_session_handoff(verified, next_step):
    """write_session_handoff (2617-2649)."""
    phase = "unknown"
    ap = S.art("phase-approval.json")
    if os.path.isfile(ap):
        phase = jsonio.field_r(ap, "phase", "unknown") or "unknown"
    files = [ln for ln in git_out("diff", "--cached", "--name-only").split("\n") if ln and not ln.startswith("artifacts/")][:8]
    files_s = "".join(f + " " for f in files)
    in_flight = "uncommitted work in: " + (files_s or "(only artifacts/ signals)")
    jsonio.write(S.art("session-handoff.json"), {
        "stopped_at_phase": phase,
        "in_flight": in_flight,
        "verified": bool(verified),
        "next_step": next_step,
        "note": "ephemeral wrap-up baton: read to orient, then delete (stopped_at_phase = last APPROVED phase; the session stopped somewhere after it)",
        "ts": now_iso(),
    })


def write_provisional_handoff(it):
    """write_provisional_handoff (2651-2690)."""
    phase = "unknown"
    ap = S.art("phase-approval.json")
    if os.path.isfile(ap):
        phase = jsonio.field_r(ap, "phase", "unknown") or "unknown"
    jsonio.write(S.art("session-interrupted.json"), {
        "stopped_at_phase": phase,
        "in_flight": "iteration %s (%s mode) was IN FLIGHT when this session ended; whatever `git status` shows now is that iteration's unverified work-in-progress" % (it, S.ITERATION_MODE),
        "verified": False,
        "next_step": "audit the dirty tree as IN-PROGRESS IMPLEMENTATION from an interrupted session: re-derive what is verified, keep it, finish the rest or edit it back (the loop owns every commit: never git checkout/reset/stash) — do not read the tree as intentional resting state",
        "note": "dead-man baton: written at iteration start, removed when the iteration concludes with a verdict — you are reading it because the previous session was killed or exited without concluding (stopped_at_phase = last APPROVED phase). Ephemeral: delete after orienting.",
        "ts": now_iso(),
    })


def promote_deadman_baton():
    """The dead-man promotion at loop start (run-until-done.sh 8160-8172): a
    session-interrupted.json that survived to this start is promoted into the
    baton slot, unless a real wrap-up baton exists (it wins)."""
    si, sh = S.art("session-interrupted.json"), S.art("session-handoff.json")
    if os.path.isfile(si):
        if os.path.isfile(sh):
            rm_f(si)
        else:
            os.replace(si, sh)
            err("run-until-done: promoted the previous session's dead-man baton to session-handoff.json (that session ended without concluding its iteration)")


def clear_provisional_handoff_on_exit():
    """clear_provisional_handoff_on_exit (2692-2714)."""
    f = S.art("session-interrupted.json")
    if not os.path.isfile(f):
        return
    if not (S.ITER_START_MARKER and os.path.isfile(S.ITER_START_MARKER)):
        return
    for a in VERDICT_ARTIFACTS:
        p = S.art(a)
        if os.path.isfile(p) and newer(p, S.ITER_START_MARKER):
            rm_f(f)
            return
    err("run-until-done: dead-man handoff left in place (no verdict this iteration) — the next session orients from it")


def _disarm_deploy_artifact(name):
    """_disarm_deploy_artifact (6970-7025)."""
    p = S.art(name)
    if os.path.exists(p) and not jsonio.is_object_file(p):
        if git_ok("cat-file", "-e", "HEAD:artifacts/" + name):
            if not git_ok("diff", "--quiet", "HEAD", "--", "artifacts/" + name):
                git("checkout", "-q", "HEAD", "--", "artifacts/" + name)
            ts = git_out("log", "-1", "--format=%ct", "HEAD", "--", "artifacts/" + name)
            if ts.isdigit():
                try:
                    os.utime(p, (int(ts), int(ts)))
                except OSError:
                    pass
        else:
            rm_f(p)
    git("reset", "-q", "--", p)


def _wip_phase_source():
    ap = S.art("phase-approval.json")
    return ap if os.path.isfile(ap) and recover.artifact_never_landed(ap) else ""


def deadline_lastresort_commit(mode="kill"):
    """deadline_lastresort_commit (6747-6959)."""
    if mode == "wrapup":
        why = "the session wrapped up (pacing or soft stop) with a RED verify gate (phasekit wrap-up fall-through)"
        in_flight = "the verify gate was red when the session wrapped up; the standing work was preserved as an UNVERIFIED wip commit (v0.14.2 fall-through)"
        note_tail = " A last-resort wip commit preserved this tree at wrap-up because the verify gate was red; the next session's gates judge it."
    else:
        why = "the session was about to be killed at its bound"
        in_flight = "an iteration was IN FLIGHT when the session was killed at its deadline; the last-resort watchdog committed the tree seconds beforehand"
        note_tail = " A last-resort wip commit preserved this tree seconds before the kill; only the final moments of work can be missing."
    in_flight_marks = lambda: os.path.isfile(S.art("logs/.landing-in-flight")) or os.path.isfile(S.art(".wrapup-in-progress"))  # noqa: E731
    if mode == "kill" and in_flight_marks():
        out("deadline watchdog: the loop's own landing or wrap-up is in flight — standing down (nothing written)")
        return
    if not git_out("status", "--porcelain"):
        return
    if recover.boundary_complete():
        out("deadline watchdog: the iteration is complete (record final, step %d) — standing down; nothing to preserve (v0.14.9)" % journal.boundary_step())
        return
    _disarm_deploy_artifact("ready-to-deploy.json")
    _disarm_deploy_artifact("project-complete.json")
    baton = S.art("session-interrupted.json")
    ts = now_iso()
    cur = jsonio.load(baton)
    if os.path.isfile(baton) and cur is not None and cur is not False:
        try:
            cur["note"] = (cur.get("note") if cur.get("note") is not None else "") + note_tail
            cur["ts"] = ts
            jsonio.write(baton, cur)
        except (TypeError, AttributeError, OSError, ValueError):
            pass
    else:
        next_step = "audit the last wip commit as IN-PROGRESS IMPLEMENTATION from a killed session: re-derive what is verified, keep it, finish the rest or edit it back (never git checkout/reset/stash — the loop owns every commit); an uncommitted artifacts/phase-approval.json, project-complete.json or ready-to-deploy.json on disk is the session's own (the wip kept them out, unstaged) — the loop lands them verify-gated with the rest of the tree, do not delete or rebuild them (a completion whose landing was refused and never re-claimed is removed at the next start)"
        note = "dead-man baton written by the deadline watchdog (v0.13.0): the loop was killed before it could conclude. Ephemeral: delete after orienting."
        if mode == "wrapup":
            next_step = "audit the last wip commit as UNVERIFIED work from a session whose verify gate was red at wrap-up; the approval artifact (if any) was left on disk uncommitted for the stranded-artifact recovery to re-verify"
            note = "baton written by the wrap-up fall-through (v0.14.2): the session ended by pacing or soft stop with a red verify gate. Ephemeral: delete after orienting."
        try:
            jsonio.write(baton, {"stopped_at_phase": "unknown", "in_flight": in_flight, "verified": False,
                                 "next_step": next_step, "note": note, "ts": ts})
        except OSError:
            pass
    journal.boundary_mark_killed(mode)
    for a in ("phase-approval.json", "project-complete.json"):
        if recover.artifact_never_landed(S.art(a)):
            commit.normalize_deferral_keys(S.art(a))
    said = False
    for _ in range(5):
        pending = False
        if mode == "kill" and in_flight_marks():
            out("deadline watchdog: the loop's own landing or wrap-up began — standing down")
            return
        if journal.boundary_get("gate_pending", "before", default=None) is not None:
            pending = True
            if not said:
                said = True
                out("deadline watchdog: a verify gate is running — committing the index as it stands (its worktree writes are the next start's settle)")
        if not pending:
            if not git_ok("add", "-A"):
                time.sleep(2)
                continue
            refusals.keep_bad_ledger_out()
        _disarm_deploy_artifact("ready-to-deploy.json")
        _disarm_deploy_artifact("project-complete.json")
        if not pending:
            git("reset", "-q", "--", S.art("phase-approval.json"))
        if mode == "wrapup":
            git("reset", "-q", "--", S.art("phase-approval.json"))
            git("reset", "-q", "--", S.art("session-handoff.json"), S.art("session-interrupted.json"))
        commit.unstage_transient_adds()
        if not pending:
            commit.reset_derived_state()
            git("reset", "-q", "--", os.path.join(S.ROOT_DIR, ".claude/settings.json"), os.path.join(S.ROOT_DIR, ".github/workflows"))
            learn = glob.glob(os.path.join(S.ROOT_DIR, "docs/LEARNINGS*.md")) or [os.path.join(S.ROOT_DIR, "docs/LEARNINGS*.md")]
            git("reset", "-q", "--", *learn)
        git("reset", "-q", "--", S.art("logs"))
        git("reset", "-q", "--", S.art("scratch"))
        git("reset", "-q", "--", S.WRAPUP_SENTINEL)
        if not git_ok("diff", "--cached", "--quiet", "--", S.art("ready-to-deploy.json"), S.art("project-complete.json")):
            time.sleep(1)
            continue
        if git_ok("diff", "--cached", "--quiet"):
            return
        kept = ("deploy artifacts and verdicts kept out (unstaged: this commit carries HEAD's ready-to-deploy.json, "
                "project-complete.json and phase-approval.json, the session's copies stay on disk for the verify-gated landing)")
        if git_ok("commit", "-q", "--no-verify",
                  "-m", "wip: last-resort deadline commit (phasekit deadline watchdog) — %s; unverified in-progress work preserved, %s" % (why, kept),
                  "-m", commit.phasekit_trailers("wip", _wip_phase_source())):
            short = git_out("rev-parse", "--short", "HEAD")
            if mode == "wrapup":
                err("wrap-up fall-through: last-resort commit landed %s — unverified work preserved on the branch instead of a dirty tree" % short)
            else:
                err("deadline watchdog: last-resort commit landed %s — the kill strands nothing but the final seconds" % short)
            return
        time.sleep(2)
    err("deadline watchdog: last-resort commit could not land (index contention?) — tree left as-is")


def _keep_out_verdicts():
    git("reset", "-q", "--", S.art("phase-approval.json"), S.art("project-complete.json"))


def wrapup_commit():
    """wrapup_commit (7317-7581)."""
    if recover.boundary_complete():
        out("Wrap-up: the iteration is complete (record final, step %d) — nothing to wrap up; nothing else runs (v0.14.9)." % journal.boundary_step())
        return
    try:
        with open(S.art(".wrapup-in-progress"), "a"):
            pass
        os.utime(S.art(".wrapup-in-progress"), None)
    except OSError:
        pass
    commit.prepare_verdicts_for_landing()
    if recover.artifact_never_landed(S.art("phase-approval.json")) or recover.artifact_never_landed(S.art("project-complete.json")):
        refusals.rotate_learnings()
    commit.stage_all()
    if S.STAGE_LOCKED:
        err("Wrap-up: git's index is locked (%s) — committing what is staged" % S.STAGE_LOCKED)
    elif S.STAGE_FAILED:
        err("Wrap-up: git could not stage: %s — committing the rest as a checkpoint (verdicts kept out); the baton names them" % S.STAGE_FAILED)
        _keep_out_verdicts()
    git("reset", "-q", "--", S.art("logs"))
    git("reset", "-q", "--", S.art("scratch"))
    git("reset", "-q", "--", S.WRAPUP_SENTINEL)
    commit.unstage_transient_adds()
    landing.keep_unclaimed_completion_out()
    drv = ""
    if recover.artifact_never_landed(S.art("phase-approval.json")):
        drv = S.art("phase-approval.json")
    elif (os.path.isfile(S.art("project-complete.json")) and recover.artifact_never_landed(S.art("project-complete.json"))
          and landing.completion_record_rides()):
        drv = S.art("project-complete.json")
    if S.STAGE_FAILED:
        drv = ""
    shape = note = ""
    road = rules = wledger = wlint = ""
    if drv:
        shape = refusals.deferral_shape_refusals()
        if shape:
            refusals.record_deferral_shape_refusal(shape, "once")
            err("Wrap-up: the verdicts stay out (deferral entries without an `item`); committing the rest as a checkpoint.")
            _keep_out_verdicts()
            drv = ""
            note = "; ALSO your verdict was kept out because deferral entries lack an `item` (%s) — give each an `item`, keep its key" % "".join(ln + " " for ln in shape.split("\n")[:3])
    if drv:
        road = refusals.roadmap_open_refusals()
        if road:
            refusals.record_roadmap_open_refusal(road, "once")
            err("Wrap-up: the verdicts stay out (roadmap entries this iteration added are unresolved); committing the rest as a checkpoint.")
            _keep_out_verdicts()
            drv = ""
            note = "; ALSO your verdict was kept out because docs/ROADMAP.md entries this iteration added are still unchecked (%s) — tick each built one (phasekit roadmap done), tick one decided against with --not-built, or name one left open in the record's roadmap_open" % "".join(ln.split(" ")[0] + " " for ln in road.split("\n")[:3])
    if drv:
        rules = refusals.rules_register_refusals()
        if rules:
            refusals.record_rules_register_refusal(rules, "once")
            err("Wrap-up: the verdicts stay out (the project rules register or a record's rules_touched has findings); committing the rest as a checkpoint.")
            _keep_out_verdicts()
            drv = ""
            note = "; ALSO your verdict was kept out because the project rules register (docs/project/RULES.md) or the record's rules_touched has findings (%s) — fix them (phasekit rules check)" % "".join(ln + " " for ln in rules.split("\n")[:2])
    if drv:
        wledger = refusals.acceptance_ledger_refusals()
        if wledger:
            refusals.record_acceptance_ledger_refusal(wledger, "once")
            err("Wrap-up: the verdicts stay out (the acceptance ledger has findings); committing the rest as a checkpoint.")
            _keep_out_verdicts()
            drv = ""
            note = "; ALSO your verdict was kept out because the acceptance ledger (docs/acceptance.json) has findings (%s) — fix them (phasekit spec check)" % "".join(ln + " " for ln in wledger.split("\n")[:2])
    if drv:
        wlint = refusals.maintenance_scope_refusals()
        if wlint:
            refusals.record_maintenance_scope_refusal(wlint, "once")
        else:
            wlint = refusals.verify_budget_refusals()
            if wlint:
                refusals.record_verify_budget_refusal(wlint, "once")
            else:
                wlint = refusals.lint_refusals("staged")
                if wlint:
                    refusals.record_lint_refusal(wlint, "once")
        if wlint:
            err("Wrap-up: the verdicts stay out (the landing rules, the maintenance scope or the verify budget refuse them); committing the rest as a checkpoint.")
            git("reset", "-q", "--", S.art("phase-approval.json"), S.art("project-complete.json"), S.art("lint-baseline.json"))
            drv = ""
            note = "; ALSO your verdict was kept out because the landing rules, the maintenance scope or the verify budget refuse it (%s) — fix it (phasekit lint check; artifacts/phase-verify-failed.json says how)" % "".join(ln + " " for ln in wlint.split("\n")[:2])
    if drv:
        if recover.artifact_never_landed(drv):
            commit.write_phase_evidence(drv)
    else:
        commit.reset_derived_state()
        refusals.keep_bad_ledger_out()
    if git_ok("diff", "--cached", "--quiet", "--", ":/",
              ":(exclude)%s" % S.art("phase-blocked.json"), ":(exclude)%s" % S.art("phase-verify-failed.json")):
        out("Wrap-up: tree already clean — nothing substantive to commit.")
        return
    upd = ""
    if not drv:
        if os.path.isfile(S.art("phase-update.json")):
            upd = S.art("phase-update.json")
        bound = refusals.phase_bound_refusals(upd)
        if bound:
            refusals.record_phase_bound_refusal(bound, "once")
            h0 = git_out("rev-parse", "HEAD")
            rc, lines = commit.post_verify_commit_gates("wrapup")
            for ln in lines:
                err(ln)
            if rc == 0:
                deadline_lastresort_commit("wrapup")
            if git_out("rev-parse", "HEAD") != h0:
                write_session_handoff(False, "the phase bound refused the wrap-up's checkpoint; the standing work was banked as an UNVERIFIED wip commit (one more partial) — write artifacts/phase-update.json with a replan (append or recut, with a why) AND change docs/PHASES.md, then end your turn; the loop lands the re-plan (artifacts/phase-verify-failed.json names the counts and the recipe)" + note)
                err("Wrap-up: the phase bound refuses this checkpoint — the work is banked as an unverified wip %s; the next session must re-plan (phase-verify-failed.json + session-handoff.json record the state)." % git_out("rev-parse", "--short", "HEAD"))
            else:
                write_session_handoff(False, "the phase bound refused the wrap-up's checkpoint and the work could not be banked (see the session log) — it is on disk, uncommitted: write artifacts/phase-update.json with a replan (append or recut, with a why) AND change docs/PHASES.md, then end your turn; the loop lands the re-plan with the standing work" + note)
                err("Wrap-up: the phase bound refuses this checkpoint — leaving the work uncommitted (phase-verify-failed.json + session-handoff.json record the state).")
            return
    if commit.staged_touches_security_pair():
        write_session_handoff(False, "put the changed .claude/settings.json / .github/workflows/ files back as HEAD has them (edit them back: git show HEAD:<path> > <path>) — the loop never commits them — then redo the phase work without touching them")
        err("Wrap-up: staged changes touch committed .claude/settings.json or .github/workflows/ — leaving work uncommitted (security-critical, never committed by the loop). Handoff note written.")
        return
    if str(S.TOOK_CONTROL) == "1" and str(S.LAST_GATE_RED) == "1":
        out("Wrap-up: the gate refused this work moments ago and no turn has run since (take-control) — not re-running it; the red stands.")
        green = False
    else:
        green = gate.run_verify_gate()
    if not green:
        rc, lines = commit.post_verify_commit_gates("wrapup")
        for ln in lines:
            err(ln)
        if rc == 0:
            h0 = git_out("rev-parse", "HEAD")
            deadline_lastresort_commit("wrapup")
            if git_out("rev-parse", "HEAD") != h0:
                write_session_handoff(False, "the verify gate was RED at wrap-up and the standing work was preserved as an UNVERIFIED wip commit (fall-through); the approval artifact, if any, is on disk uncommitted for the stranded-artifact recovery: audit the wip, fix the verify failure recorded in artifacts/phase-verify-failed.json, then land the work properly" + note)
                err("Wrap-up: verify failed — standing work preserved as an UNVERIFIED wip commit %s (fall-through); the next session's gates judge it. phase-verify-failed.json + session-handoff.json record the state." % git_out("rev-parse", "--short", "HEAD"))
                S.WRAPUP_UNVERIFIED = 1
                return
        write_session_handoff(False, "fix the verify failure recorded in artifacts/phase-verify-failed.json, then write your verdict (phase-update.json at least) — the loop commits the standing work" + note)
        err("Wrap-up: verify failed — leaving work uncommitted (phase-verify-failed.json + session-handoff.json record the state for the next session).")
        return
    rc, lines = commit.post_verify_commit_gates("wrapup")
    for ln in lines:
        err(ln)
    if rc != 0:
        write_session_handoff(False, "the post-verify commit gates refused the staged work (see the REFUSED line in the session log — e.g. remove a credential-shaped line from docs/LEARNINGS.md), then write your verdict (phase-update.json at least) — the loop commits the standing work")
        err("Wrap-up: post-verify gates refused the staged work — leaving it uncommitted (session-handoff.json records the state).")
        return
    if rules:
        write_session_handoff(True, "standing work was committed at wrap-up as a checkpoint, but NOT your verdict: the project rules register (docs/project/RULES.md) or the record's rules_touched has findings (artifacts/phase-verify-failed.json names them) — fix each one (`phasekit rules check` is the same check), re-write your record, and end your turn; the loop lands the verdict")
    elif road:
        write_session_handoff(True, "standing work was committed at wrap-up as a checkpoint, but NOT your verdict: docs/ROADMAP.md entries this iteration added under ## Next are still unchecked (artifacts/phase-verify-failed.json names them) — tick each built one (phasekit roadmap done R<n> --iteration <label>), tick one decided against with --not-built \"<why>\", or name one left for a later iteration in the record's roadmap_open, and end your turn; the loop lands the verdict")
    elif shape:
        write_session_handoff(True, "standing work was committed at wrap-up as a checkpoint, but NOT your verdict: its deferral entries lack an `item` (artifacts/phase-verify-failed.json names them) — give each an `item`, keep its key, and end your turn; the loop lands the verdict")
    elif wledger:
        write_session_handoff(True, "standing work was committed at wrap-up as a checkpoint, but NOT your verdict: the acceptance ledger (docs/acceptance.json) has findings (artifacts/phase-verify-failed.json names them) — fix each one (`phasekit spec check` is the same check), re-write your record, and end your turn; the loop lands the verdict")
    elif wlint:
        write_session_handoff(True, "standing work was committed at wrap-up as a checkpoint, but NOT your verdict: the landing rules, the maintenance scope or the verify budget refuse it (artifacts/phase-verify-failed.json names the lines and the fix; `phasekit lint check` is the same check) — fix it, re-write your record, and end your turn; the loop lands the verdict")
    elif S.STAGE_FAILED:
        write_session_handoff(True, "standing work was committed at wrap-up EXCEPT paths git cannot stage: %s — make them stageable (an empty or nested repository: remove its .git or move it outside the tree; an unreadable file: fix its permissions) or remove them, then continue from the next unapproved phase" % S.STAGE_FAILED)
    else:
        write_session_handoff(True, "standing work was committed at wrap-up; re-orient and continue from the next unapproved phase")
    git("add", "-f", S.art("session-handoff.json"))
    kind = "wrapup"
    if not drv and refusals.has_replan(S.art("phase-update.json")):
        kind = "replan"
    r = git("commit", "-m", "chore(workflow): session wrap-up — soft stop before session end", "-m", commit.phasekit_trailers(kind, upd))
    if r.returncode != 0:
        if git_ok("diff", "--cached", "--quiet"):
            out("Wrap-up: staged work was already landed by a concurrent last-resort commit — nothing left to commit.")
        else:
            err("Wrap-up: commit failed (index contention?) — gated, staged work left for the next session.")
        return
    if r.stdout:
        import sys
        sys.stdout.write(r.stdout)
        sys.stdout.flush()
    # the bash's `_wshape` held the roadmap lines too (7397): both stand
    if not (S.STAGE_FAILED or shape or road or rules or wledger or wlint):
        gate.clear_commit_refusal()
    branch.auto_push_if_enabled()
