#!/usr/bin/env python3
"""v0.32.0 (audit B9): the phase bound — a measured bound on one phase.

Pinned against the shipped loop run whole in a scratch repo with a stub model
(the boundary-state harness):
  * partial commits under one phase are counted since the phase's last landing;
    at the bound (PHASEKIT_PHASE_BOUND_PARTIALS, default 8) the NEXT checkpoint
    is REFUSED through the repair channel (label `phase-bound`, the phase, both
    counts and both bounds named) and nothing is committed;
  * a phase-update.json carrying `replan` {kind append|recut, phases, why} whose
    commit changes docs/PHASES.md lands with trailer `Phasekit-Kind: replan` and
    the counters restart there; a replan without a why, one whose commit leaves
    docs/PHASES.md unchanged, or one that is not an object, is refused at any count;
  * a verdict landing is never refused for the bound; a landing starts a new
    span; a bound of 0 disables that counter (a leading zero is a number); a
    tree with no landing, no intake trailer and no known base judges nothing;
  * branch-per-iteration: the target's squash commit and the merge-back after a
    landing are not partials, and the label is the phase in flight (review MAJOR 2);
  * sessions: cost-ledger sessions since the landing, this one excluded, trip the
    second bound (PHASEKIT_PHASE_BOUND_SESSIONS, default 4: the fifth session);
  * the wrap-up at the bound records the refusal once (never on a clean tree),
    banks the standing work as an unverified wip and writes the handoff asking
    for the re-plan; a wrap-up carrying a verdict is not refused;
  * `phasekit verify` reports the same tree RED without running the gate, and
    not when a verdict is on disk beside the update;
  * the rider: a blocker answer newer than the block is exported to the turn as
    PHASEKIT_BLOCKER_DECISION=1 before the iteration's cleanup removes the block.
Run from the repo root: python3 -m unittest tests.test_phase_bound_v0320
"""
import importlib.util
import json
import os
import time
import unittest
from pathlib import Path

import _suite_tmp  # noqa: F401  (every test under its own TMPDIR; tests/_suite_tmp.py)

_spec = importlib.util.spec_from_file_location(
    "pk_boundary_harness_bound", Path(__file__).resolve().parent / "test_boundary_state.py")
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)
Repo = H.Repo

PHASES = "# Phases\n\n## Phase 1 — the first\n\n- build it\n"
ENV_CAPTURE = "env | grep '^PHASEKIT_\\(PHASE_\\|BLOCKER_\\)' | sort > \"$STUB_DIR/env-$CALL_N\"\n"


def approval(phase="phase-1"):
    rec = {"phase": phase, "approved": True, "summary": "built it",
           "suggested_commit_message": f"Phase {phase} (APPROVED): built it", "deferrals": []}
    return ("echo \"work by call $CALL_N\" >> src.txt\n"
            "cat > artifacts/phase-approval.json <<'JSON'\n" + json.dumps(rec) + "\nJSON\n")


def checkpoint(phase=None, extra=None):
    """One partial per call: work, then a phase-update.json."""
    rec = {"note": "progress", "suggested_commit_message": "Phase 2 in progress: a slice"}
    if phase:
        rec["phase"] = phase
    rec.update(extra or {})
    return ("echo \"work by call $CALL_N\" >> src.txt\n"
            "cat > artifacts/phase-update.json <<'JSON'\n" + json.dumps(rec) + "\nJSON\n")


def replan(kind="append", phases=("phase-3",), why="the plan no longer fits", touch_plan=True, phase="phase-2",
           raw=None):
    rec = {"phase": phase, "replan": {"kind": kind, "phases": list(phases)},
           "suggested_commit_message": "Phase 2 re-planned: the rest moves to phase 3"}
    if why is not None:
        rec["replan"]["why"] = why
    if raw is not None:
        rec["replan"] = raw
    plan = "printf '\\n## Phase 3 — the rest\\n\\n- what moved\\n' >> docs/PHASES.md\n" if touch_plan else ""
    return ("echo \"work by call $CALL_N\" >> src.txt\n" + plan +
            "cat > artifacts/phase-update.json <<'JSON'\n" + json.dumps(rec) + "\nJSON\n")


class Base(unittest.TestCase):
    def _repo(self, squash=False):
        repo = Repo(squash=squash)
        self.addCleanup(repo.cleanup)
        repo.write("docs/PHASES.md", PHASES)
        repo.git("add", "-A")
        repo.git("commit", "-qm", "a plan")
        return repo

    def _out(self, r):
        return r.stdout + r.stderr

    def _land_phase_1(self, repo):
        repo.scenario(approval("phase-1"))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "1"}))
        self.assertNotIn("REFUSED", out)
        self.assertIn("phase-approval.json", repo.git("ls-files", "artifacts"), out)
        repo.reset_stub()
        return repo.git("rev-parse", "HEAD")

    def _refusal(self, repo):
        pvf = repo.repo / "artifacts" / "phase-verify-failed.json"
        self.assertTrue(pvf.exists(), "a refusal is recorded")
        rec = json.loads(pvf.read_text())
        self.assertTrue(rec.get("commit_refusal"), rec)
        self.assertEqual(rec.get("label"), "phase-bound", rec)
        return rec

    def _partials(self, repo, since):
        return int(repo.git("rev-list", "--count", "--first-parent", "--no-merges", f"{since}..HEAD"))

    def _kinds(self, repo, since):
        return repo.git("log", "--first-parent", "--format=%(trailers:key=Phasekit-Kind,valueonly)",
                        f"{since}..HEAD").split()


class Partials(Base):
    def test_eight_checkpoints_land_and_the_ninth_is_refused_naming_the_counts(self):
        repo = self._repo()
        landing = self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2"))
        r = repo.run(env={"MAX_ITERATIONS": "9"})
        out = self._out(r)
        self.assertEqual(self._partials(repo, landing), 8, "eight partials land, the ninth does not")
        self.assertIn("REFUSED — the phase bound", out)
        self.assertIn("phase 2 has landed 8 partial commit(s)", out)
        self.assertIn("bounds: 8 partials / 4 sessions", out)
        rec = self._refusal(repo)
        self.assertIn('"replan"', rec["log_tail"])
        self.assertIn("docs/PHASES.md", rec["log_tail"])
        self.assertEqual(repo.verify_calls(), 8, "the ninth never reached the gate")
        self.assertIn("work by call 9", (repo.repo / "src.txt").read_text(), "the work stays on disk")
        self.assertNotIn("work by call 9", repo.git("show", "HEAD:src.txt"), "but is not committed")

    def test_a_replan_lands_with_its_own_trailer_and_restarts_the_counters(self):
        repo = self._repo()
        landing = self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2"))
        repo.run(env={"MAX_ITERATIONS": "8"})
        repo.reset_stub()
        repo.scenario(replan())
        out = self._out(repo.run(env={"MAX_ITERATIONS": "1"}))
        self.assertNotIn("REFUSED", out)
        self.assertEqual(self._partials(repo, landing), 9, "the re-plan committed")
        self.assertEqual(self._kinds(repo, "HEAD~1"), ["replan"])
        self.assertIn("Phase 3 — the rest", repo.git("show", "HEAD:docs/PHASES.md"))
        self.assertFalse((repo.repo / "artifacts" / "phase-verify-failed.json").exists(),
                         "the commit cleared the standing refusal")
        replanned = repo.git("rev-parse", "HEAD")
        repo.reset_stub()
        repo.scenario(checkpoint("phase-2"))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "8"}))
        self.assertNotIn("REFUSED", out, "the counters restarted at the re-plan")
        self.assertEqual(self._partials(repo, replanned), 8)

    def test_a_replan_that_is_not_one_is_refused_at_any_count(self):
        repo = self._repo()
        self._land_phase_1(repo)
        head = repo.git("rev-parse", "HEAD")
        for scenario, defect in ((replan(touch_plan=False), "docs/PHASES.md did not change"),
                                 (replan(why=None), "replan.why is missing"),
                                 (replan(kind="rewrite"), "not append or recut"),
                                 (replan(raw="append"), "replan is not an object")):
            repo.reset_stub()
            repo.scenario(scenario)
            out = self._out(repo.run(env={"MAX_ITERATIONS": "1"}))
            self.assertIn("REFUSED — the phase bound", out)
            self.assertIn(defect, out)
            self.assertEqual(repo.git("rev-parse", "HEAD"), head, defect)
            self._refusal(repo)

    def test_a_verdict_is_never_refused_and_starts_a_new_span(self):
        repo = self._repo()
        landing = self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2"))
        repo.run(env={"MAX_ITERATIONS": "8"})
        repo.reset_stub()
        repo.scenario(approval("phase-2"))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "1"}))
        self.assertNotIn("REFUSED", out)
        self.assertEqual(self._partials(repo, landing), 9, "the ninth is the landing")
        self.assertIn("phase-2", repo.git("show", "HEAD:artifacts/phase-approval.json"))
        new_landing = repo.git("rev-parse", "HEAD")
        repo.reset_stub()
        repo.scenario(checkpoint("phase-3"))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "3"}))
        self.assertNotIn("REFUSED", out, "a landing starts a new span")
        self.assertEqual(self._partials(repo, new_landing), 3)

    def test_the_knobs_a_zero_disables_a_lower_bound_trips_sooner_a_leading_zero_is_a_number(self):
        repo = self._repo()
        self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2"))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "3", "PHASEKIT_PHASE_BOUND_PARTIALS": "2"}))
        self.assertIn("phase 2 has landed 2 partial commit(s)", out)
        self.assertIn("bounds: 2 partials / 4 sessions", out)
        repo = self._repo()
        self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2"))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "10", "PHASEKIT_PHASE_BOUND_PARTIALS": "0"}))
        self.assertNotIn("REFUSED", out, "0 disables the partials bound")
        self.assertEqual(repo.verify_calls(), 10)
        repo = self._repo()
        self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2"))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "3", "PHASEKIT_PHASE_BOUND_PARTIALS": "02"}))
        self.assertIn("bounds: 2 partials", out, "a leading zero is read in base 10, not as an error")
        self.assertNotIn("value too great", out)

    def test_a_tree_with_no_landing_and_no_base_judges_nothing(self):
        repo = self._repo()
        repo.scenario(checkpoint("phase-1"))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "10"}))
        self.assertNotIn("REFUSED", out)
        self.assertNotIn("Phase bound", out)
        self.assertEqual(repo.verify_calls(), 10)

    def test_the_orientation_carries_the_counts(self):
        repo = self._repo()
        self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2") + ENV_CAPTURE)
        repo.run(env={"MAX_ITERATIONS": "3"})
        first = (repo.stub / "env-1").read_text()
        third = (repo.stub / "env-3").read_text()
        self.assertIn("PHASEKIT_PHASE_PARTIALS=0", first)
        self.assertIn("PHASEKIT_PHASE_PARTIALS=2", third)
        self.assertIn("PHASEKIT_PHASE_LABEL=phase 2", third, "the newest Phasekit-Phase trailer names the phase")
        self.assertIn("PHASEKIT_PHASE_BOUND_PARTIALS=8", third)
        self.assertIn("PHASEKIT_PHASE_SESSIONS=0", third, "no deadline, no session record")
        self.assertNotIn("PHASEKIT_BLOCKER_DECISION", third)


class Squash(Base):
    """Branch-per-iteration (the fleet default): a landing is followed by the
    target's squash commit and a merge-back; neither is a partial."""

    def test_the_squash_and_merge_back_are_not_partials_and_the_label_is_the_phase_in_flight(self):
        repo = self._repo(squash=True)
        self._land_phase_1(repo)
        repo.scenario(checkpoint() + ENV_CAPTURE)   # no phase in the record: the trailer decides the label
        r = repo.run(env={"MAX_ITERATIONS": "9"})
        out = self._out(r)
        first = (repo.stub / "env-1").read_text()
        self.assertIn("PHASEKIT_PHASE_PARTIALS=0", first, "the squash and the merge-back are not counted")
        self.assertIn("PHASEKIT_PHASE_LABEL=the phase in flight", first,
                      "the squash commit's Phasekit-Phase (the phase just approved) does not name this span")
        ninth = (repo.stub / "env-9").read_text()
        self.assertIn("PHASEKIT_PHASE_PARTIALS=8", ninth)
        self.assertIn("REFUSED — the phase bound", out)
        self.assertIn("the phase in flight has landed 8 partial commit(s)", out)
        self.assertEqual(repo.verify_calls(), 8)


class Sessions(Base):
    def _deadline(self):
        return {"PHASEKIT_SESSION_DEADLINE": str(int(time.time()) + 1200),
                "PHASEKIT_PACING_FLOOR_SECONDS": "1"}

    def test_the_fifth_session_under_one_phase_is_refused(self):
        repo = self._repo()
        self._land_phase_1(repo)
        time.sleep(1.1)   # a session that starts in the landing's own second is not "after" it
        for n in range(4):
            repo.scenario(checkpoint("phase-2"))
            out = self._out(repo.run(env={"MAX_ITERATIONS": "1", **self._deadline()}))
            self.assertNotIn("REFUSED", out, f"session {n + 1} lands its checkpoint")
            repo.reset_stub()
            time.sleep(1.1)   # the ledger's started_at is whole seconds; the landing's %ct too
        ledger = json.loads((repo.repo / "artifacts" / "logs" / "cost-ledger.json").read_text())
        self.assertGreaterEqual(len(ledger["sessions"]), 4)
        repo.scenario(checkpoint("phase-2"))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "1", **self._deadline()}))
        self.assertIn("REFUSED — the phase bound", out)
        self.assertIn("over 4 earlier session(s)", out)
        self._refusal(repo)
        repo.reset_stub()
        repo.scenario(checkpoint("phase-2"))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "1", "PHASEKIT_PHASE_BOUND_SESSIONS": "0", **self._deadline()}))
        self.assertNotIn("REFUSED", out, "0 disables the sessions bound")


class WrapUp(Base):
    def test_a_wrap_up_at_the_bound_banks_the_work_as_wip_and_asks_for_the_replan(self):
        repo = self._repo()
        landing = self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2"))
        repo.run(env={"MAX_ITERATIONS": "8"})
        repo.reset_stub()
        head = repo.git("rev-parse", "HEAD")
        # the ninth checkpoint is refused in the iteration; the sentinel then
        # brings the wrap-up to the same dirty tree with the record still on disk
        repo.scenario(checkpoint("phase-2") + "touch artifacts/wrapup-requested\n")
        out = self._out(repo.run(env={"MAX_ITERATIONS": "3", "VERIFY_MAX_ATTEMPTS": "2"}))
        self.assertIn("REFUSED — the phase bound", out)
        self.assertIn("Wrap-up: the phase bound refuses this checkpoint", out)
        self.assertIn("no breaker attempt spent", out, "the wrap-up re-records nothing")
        self.assertNotEqual(repo.git("rev-parse", "HEAD"), head, "the work is banked")
        self.assertIn("wip: last-resort", repo.git("log", "-1", "--format=%s"))
        self.assertEqual(self._kinds(repo, "HEAD~1"), ["wip"])
        self.assertEqual(self._partials(repo, landing), 9, "the wip is one more partial")
        self.assertIn("work by call 1", repo.git("show", "HEAD:src.txt"), "this session's work is on the branch")
        rec = self._refusal(repo)
        self.assertEqual(rec["attempts"], 1, "one attempt for the iteration's refusal, none for the wrap-up")
        handoff = json.loads((repo.repo / "artifacts" / "session-handoff.json").read_text())
        self.assertIn("replan", json.dumps(handoff))
        self.assertIn("wip", json.dumps(handoff))

    def test_a_clean_wrap_up_at_the_bound_spends_no_attempt(self):
        repo = self._repo()
        self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2"))
        repo.run(env={"MAX_ITERATIONS": "8"})
        repo.reset_stub()
        head = repo.git("rev-parse", "HEAD")
        repo.scenario("touch artifacts/wrapup-requested\n")   # nothing to commit, no artifact
        out = self._out(repo.run(env={"MAX_ITERATIONS": "3"}))
        self.assertNotIn("phase bound", out)
        self.assertEqual(repo.git("rev-parse", "HEAD"), head)
        self.assertFalse((repo.repo / "artifacts" / "phase-verify-failed.json").exists(),
                         "an empty wrap-up at the bound records no refusal")

    def test_a_wrap_up_carrying_a_verdict_is_not_refused(self):
        repo = self._repo()
        landing = self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2"))
        repo.run(env={"MAX_ITERATIONS": "8"})
        repo.reset_stub()
        repo.scenario(approval("phase-2") + "touch artifacts/wrapup-requested\n")
        out = self._out(repo.run(env={"MAX_ITERATIONS": "3"}))
        self.assertNotIn("REFUSED", out)
        self.assertNotIn("the phase bound refuses", out)
        self.assertIn("phase-2", repo.git("show", "HEAD:artifacts/phase-approval.json"))
        self.assertEqual(self._partials(repo, landing), 9)


class Verify(Base):
    def test_phasekit_verify_reports_the_same_refusal_and_runs_no_gate(self):
        repo = self._repo()
        self._land_phase_1(repo)
        repo.scenario(checkpoint("phase-2"))
        repo.run(env={"MAX_ITERATIONS": "8"})
        repo.reset_stub()
        repo.write("artifacts/phase-update.json", json.dumps({"note": "a ninth", "phase": "phase-2"}) + "\n")
        r = repo.run_verb("verify")
        self.assertEqual(r.returncode, 1, self._out(r))
        self.assertIn("RED — the landing will refuse this checkpoint: the phase bound", r.stderr)
        self.assertIn("8 partial commit(s)", r.stderr)
        self.assertEqual(repo.verify_calls(), 0)
        # a verdict beside the update: the verdict lands first and is never refused — not RED for the bound
        repo.write("artifacts/phase-approval.json", json.dumps(
            {"phase": "phase-2", "approved": True, "summary": "done", "deferrals": []}) + "\n")
        r = repo.run_verb("verify")
        self.assertNotIn("phase bound", r.stderr)
        (repo.repo / "artifacts" / "phase-approval.json").write_text(repo.git("show", "HEAD:artifacts/phase-approval.json") + "\n")
        repo.git("checkout", "--", "artifacts/phase-approval.json")
        # a re-plan on disk with the plan changed: green for the bound
        (repo.repo / "docs" / "PHASES.md").write_text(PHASES + "\n## Phase 3 — the rest\n\n- what moved\n")
        repo.write("artifacts/phase-update.json", json.dumps(
            {"phase": "phase-2", "replan": {"kind": "append", "phases": ["phase-3"], "why": "it grew"}}) + "\n")
        r = repo.run_verb("verify")
        self.assertNotIn("phase bound", r.stderr)


class BlockerDecision(Base):
    """The rider: the supervisor's answer is paired with the block before the
    iteration's cleanup removes phase-blocked.json, and the turn is told."""

    def test_an_answer_newer_than_the_block_is_exported_to_the_turn(self):
        repo = self._repo()
        self._land_phase_1(repo)
        blocked = repo.repo / "artifacts" / "phase-blocked.json"
        answer = repo.repo / "artifacts" / "blocker-resolution.json"
        # the supervisor git-excludes its answer file (the orchestrator writes .git/info/exclude)
        with open(repo.repo / ".git" / "info" / "exclude", "a") as f:
            f.write("artifacts/blocker-resolution.json\n")
        blocked.write_text('{"blocked": true, "reason": "A or B?"}\n')
        answer.write_text('{"resolution": "B", "resolved_at": "2026-11-26T16:57:54Z"}\n')
        now = time.time()
        os.utime(blocked, (now - 100, now - 100))
        os.utime(answer, (now, now))
        repo.scenario(checkpoint("phase-2") + ENV_CAPTURE)
        out = self._out(repo.run(env={"MAX_ITERATIONS": "2"}))
        self.assertIn("an operator decision answers the standing blocker", out)
        self.assertIn("PHASEKIT_BLOCKER_DECISION=1", (repo.stub / "env-1").read_text())
        self.assertIn("PHASEKIT_BLOCKER_DECISION=1", (repo.stub / "env-2").read_text(), "for the whole session")
        self.assertFalse(blocked.exists(), "the loop's cleanup removed the block as before")
        self.assertTrue(answer.exists(), "the answer file is the supervisor's; the loop never removes it")
        self.assertNotIn("blocker-resolution.json", repo.git("ls-files", "artifacts"), "never committed")
        # the question re-asked after the answer: nothing exported
        repo.reset_stub()
        blocked.write_text('{"blocked": true, "reason": "A or B? (again)"}\n')
        os.utime(blocked, (now + 100, now + 100))
        repo.scenario(checkpoint("phase-2") + ENV_CAPTURE)
        self._out(repo.run(env={"MAX_ITERATIONS": "1"}))
        self.assertNotIn("PHASEKIT_BLOCKER_DECISION", (repo.stub / "env-1").read_text())


if __name__ == "__main__":
    unittest.main()
