#!/usr/bin/env python3
"""v0.30.0 at the landing: the lint baseline (B1), the gate's tier environment and
the completion budget (B4), maintenance mode (B2), the launch-argv verbs and the
on-ramp pointer.

Pinned against the shipped loop run whole in a scratch repo with a stub model
(the boundary-state harness):
  * the first verdict landing writes artifacts/lint-baseline.json over the whole
    tree ONLY when it is clean (v0.31.0: a newborn is judged whole, from zero; an existing
    tree's debt is adopted by its on-ramp), and commits it with the landing; a later landing whose
    changed file RAISES a count is REFUSED before the gate through the repair
    channel (label `lint`, the lines named); equal or lower lands and rewrites
    the entry downward; a missing checker WARNs and lands; `phasekit verify`
    says RED for the same tree and runs no gate; a wrap-up keeps the verdict out;
  * the gate's process sees PHASEKIT_TIER (fast before the record, full with it)
    and PHASEKIT_CHANGED_PATHS naming the session's changed paths;
  * under a session bound, a completion whose full-tier P90 is over 25 % of the
    bound is refused (label `verify-budget`) until the record carries the key
    `full-tier-over-budget`; a key already open lands; a phase commit is never
    refused for it;
  * maintenance mode: the prompt carries the overrides, an added file under a
    code root is refused (label `maintenance-scope`), an edit lands, the gate is
    told full, the completion record is stamped kind: maintenance, a stub gate
    downgrades and an unknown word runs standard, each said once;
  * `phasekit launch-argv reason|bounds` reach the module; `bootstrap`/`adopt`
    print the pointer to `init` before running.

Run from the repo root: python3 -m unittest tests.test_landing_rules_v0300
"""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
import _suite_tmp  # noqa: F401  (every test under its own TMPDIR; tests/_suite_tmp.py)

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOL = REPO_ROOT / "scripts" / "phasekit-lint.py"
CLI = REPO_ROOT / "scripts" / "phasekit.sh"

_spec = importlib.util.spec_from_file_location(
    "pk_boundary_harness_lint", Path(__file__).resolve().parent / "test_boundary_state.py")
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)
Repo = H.Repo

BASELINE = "artifacts/lint-baseline.json"

# A gate that logs the environment the loop hands it, beside the usual run marker.
VERIFY_ENV_LOGGING = """#!/usr/bin/env bash
PHASEKIT_VERIFY_CONFIGURED=1
echo run >> "${STUB_DIR:?}/verify-calls"
printf 'tier=%s\\n' "${PHASEKIT_TIER:-unset}" >> "${STUB_DIR:?}/gate-env"
printf 'paths=%s\\n' "$(printf '%s' "${PHASEKIT_CHANGED_PATHS:-}" | tr '\\n' ',')" >> "${STUB_DIR:?}/gate-env"
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [ -f "$ROOT/BAD" ]; then exit 1; fi
exit 0
"""


def approval(body_lines=(), **extra):
    """A scenario: write src/mod.py from `body_lines`, then an approval record."""
    rec = {"phase": "phase-1", "approved": True, "summary": "built it",
           "suggested_commit_message": "Phase 1 (APPROVED): built it", "deferrals": []}
    rec.update(extra)
    src = "".join(ln + "\n" for ln in body_lines)
    return ("mkdir -p src\n"
            "cat > src/mod.py <<'PY'\n" + src + "PY\n"
            "echo \"work by call $CALL_N\" >> src.txt\n"
            "cat > artifacts/phase-approval.json <<'JSON'\n" + json.dumps(rec) + "\nJSON\n")


def completion(deferrals=None, **extra):
    rec = {"done": True, "summary": "complete", "suggested_commit_message": "Project complete",
           "deferrals": deferrals or []}
    rec.update(extra)
    return ("echo \"work by call $CALL_N\" >> src.txt\n"
            "cat > artifacts/project-complete.json <<'JSON'\n" + json.dumps(rec) + "\nJSON\n")


class Base(unittest.TestCase):
    def _repo(self, tool=True, gate=None, squash=False):
        repo = Repo(squash=squash)
        self.addCleanup(repo.cleanup)
        if tool:
            repo.put_engine("scripts/phasekit-lint.py", TOOL.read_text(), executable=True,
                            commit="the landing rules checker")
        if gate:
            repo.write("scripts/phasekit-verify.sh", gate, executable=True)
            repo.git("add", "-A")
            repo.git("commit", "-qm", "an env-logging gate")
        return repo

    def _out(self, r):
        return r.stdout + r.stderr

    def _landed(self, repo, r, record="phase-approval.json"):
        out = self._out(r)
        self.assertNotIn("REFUSED", out)
        self.assertIn(record, repo.git("ls-files", "artifacts"), out)
        self.assertFalse((repo.repo / "artifacts" / "phase-verify-failed.json").exists(), out)
        return out

    def _refused(self, repo, r, label, record="phase-approval.json", fresh=True):
        out = self._out(r)
        self.assertIn("REFUSED", out)
        pvf = repo.repo / "artifacts" / "phase-verify-failed.json"
        self.assertTrue(pvf.exists(), out)
        rec = json.loads(pvf.read_text())
        self.assertTrue(rec.get("commit_refusal"), rec)
        self.assertEqual(rec.get("label"), label, rec)
        if fresh is True:
            self.assertNotIn(record, repo.git("ls-files", "artifacts"),
                             "a refused landing commits nothing of the record")
        elif fresh:
            self.assertEqual(repo.git("rev-parse", "HEAD"), fresh,
                             "a refused landing commits nothing: HEAD is where it was")
        return rec, out

    def _baseline(self, repo, ref="HEAD"):
        return json.loads(repo.git("show", f"{ref}:{BASELINE}"))

    def _adopt(self, repo, origin="phasekit migrate (the test)"):
        """The on-ramps' door (v0.31.0): the tree's standing debt becomes the baseline,
        committed — a newborn's debt would refuse its first landing."""
        r = subprocess.run([sys.executable, str(TOOL), "baseline", "--write", "--origin", origin,
                            "--repo", str(repo.repo)], capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        repo.git("add", "--", BASELINE)
        repo.git("commit", "-qm", "adopted baseline")


class LintAtLanding(Base):
    def test_a_newborns_first_landing_is_refused_for_every_violation_in_the_tree(self):
        # v0.31.0 (B1 gap): no baseline = a newborn judged from zero. v0.30.0 wrote the
        # baseline over whatever the first landing built and judged nothing (bed run c4
        # kept a text-reading test for ever).
        repo = self._repo()
        repo.write("tests/test_shell.py", "html = open('src/index.html').read()\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "a text-reading test born with the project")
        head = repo.git("rev-parse", "HEAD")
        repo.scenario(approval(["# built for AC#12 in iteration 3", "x = 1"]))
        rec, out = self._refused(repo, repo.run(env={"MAX_ITERATIONS": "1"}), "lint", fresh=head)
        self.assertIn("src/mod.py: no-provenance — 1 line(s), up from 0", out)
        self.assertIn("tests/test_shell.py:1: no-text-reads", out,
                      "the whole tree is judged, not only this landing's paths")
        self.assertIn("a newborn whose whole tree is judged from zero", rec["log_tail"])
        self.assertNotIn(BASELINE, repo.git("ls-files", "artifacts"), "nothing written")
        self.assertEqual(repo.verify_calls(), 0, "refused before the gate runs")

    def test_a_clean_newborns_first_landing_writes_the_baseline_born_clean_and_commits_it(self):
        repo = self._repo()
        repo.scenario(approval(["x = 1"]))
        out = self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        self.assertIn("written: born clean", out)
        self.assertIn(BASELINE, repo.git("ls-files", "artifacts"))
        base = self._baseline(repo)
        self.assertEqual(base["rules"], {"no-provenance": {}, "no-text-reads": {}, "sizes": {}})
        self.assertIn("born clean: written by the first landing on", base["origin"])
        self.assertEqual(repo.verify_calls(), 1)

    def test_an_adopted_trees_debt_lands_and_its_origin_is_kept(self):
        repo = self._repo()
        repo.write("src/old.py", "# AC#1\n# AC#2\n")
        repo.write("tests/test_old.py", "body = open('src/old.py').read()\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "an existing tree with debt")
        self._adopt(repo, origin="phasekit upgrade v0.30.0 -> v0.31.0")
        repo.scenario(approval(["x = 1"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        base = self._baseline(repo)
        self.assertEqual(base["rules"]["no-provenance"], {"src/old.py": 2})
        self.assertEqual(base["rules"]["no-text-reads"], {"tests/test_old.py": 1})
        self.assertIn("adopted: measured over the whole tree by phasekit upgrade v0.30.0 -> v0.31.0",
                      base["origin"])

    def test_a_rise_in_a_changed_file_is_refused_before_the_gate_naming_the_lines(self):
        repo = self._repo()
        repo.write("src/mod.py", "# AC#1\nx = 0\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "debt")
        self._adopt(repo)
        repo.scenario(approval(["# AC#1", "x = 1"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        repo.reset_stub()
        head = repo.git("rev-parse", "HEAD")
        repo.scenario(approval(["# AC#1", "x = 2  # see phase 4", "y = 3  # iteration 9"],
                               phase="phase-2"))
        rec, out = self._refused(repo, repo.run(env={"MAX_ITERATIONS": "1"}), "lint", fresh=head)
        self.assertIn("src/mod.py: no-provenance — 3 line(s), up from 1", out)
        self.assertIn("src/mod.py:2: no-provenance — x = 2  # see phase 4", rec["log_tail"])
        self.assertIn("aliases_added", rec["log_tail"])
        self.assertEqual(repo.verify_calls(), 0, "refused before the gate runs")
        self.assertEqual(self._baseline(repo)["rules"]["no-provenance"], {"src/mod.py": 1},
                         "nothing rewritten by a refusal")

    def test_the_repair_turn_lands_and_a_lower_count_rewrites_the_baseline_downward(self):
        repo = self._repo()
        repo.write("src/mod.py", "# AC#1\n# AC#2\nx = 0\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "debt")
        self._adopt(repo)
        repo.scenario(approval(["# AC#1", "# AC#2", "x = 1"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        repo.reset_stub()
        repo.scenario(
            "if [ \"$CALL_N\" = 1 ]; then\n"
            + approval(["# AC#1", "# AC#2", "# AC#3"], phase="phase-2")
            + "else\n" + approval(["# AC#1", "x = 1"], phase="phase-2") + "fi\n")
        r = repo.run(env={"MAX_ITERATIONS": "2"})
        out = self._out(r)
        self.assertIn("REFUSED", out)
        self.assertIn("phase-approval.json", repo.git("ls-files", "artifacts"), out)
        self.assertEqual(self._baseline(repo)["rules"]["no-provenance"], {"src/mod.py": 1})
        self.assertFalse((repo.repo / "artifacts" / "phase-verify-failed.json").exists(), out)

    def test_an_untouched_file_with_debt_never_refuses(self):
        repo = self._repo()
        repo.write("src/old.py", "# AC#1\n# AC#2\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "old debt")
        self._adopt(repo)
        repo.scenario(approval(["x = 1"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        repo.reset_stub()
        repo.scenario(approval(["x = 2"], phase="phase-2"))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        self.assertEqual(self._baseline(repo)["rules"]["no-provenance"], {"src/old.py": 2})

    def test_a_missing_checker_warns_and_lands(self):
        repo = self._repo(tool=False)
        repo.scenario(approval(["# AC#1"]))
        out = self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        self.assertIn("WARN — landing rules check skipped", out)
        self.assertNotIn(BASELINE, repo.git("ls-files", "artifacts"))

    def test_phasekit_verify_is_red_and_runs_no_gate(self):
        repo = self._repo()
        repo.scenario(approval(["x = 1"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        repo.reset_stub()
        (repo.repo / "src" / "mod.py").write_text("x = 1  # AC#7\n")
        repo.write("artifacts/phase-approval.json", json.dumps(
            {"phase": "phase-2", "approved": True, "summary": "s"}) + "\n")
        r = repo.run_verb("verify")
        self.assertEqual(r.returncode, 1, self._out(r))
        self.assertIn("phasekit verify: RED — the landing will refuse this verdict: the landing rules",
                      r.stderr)
        self.assertIn("src/mod.py:1: no-provenance", r.stderr)
        self.assertEqual(repo.verify_calls(), 0)
        self.assertFalse((repo.repo / "artifacts" / "phase-verify-failed.json").exists())
        self.assertEqual(self._baseline(repo)["rules"]["no-provenance"], {}, "nothing written")

    def test_a_wrap_up_keeps_the_verdict_out_and_spends_no_second_attempt(self):
        repo = self._repo()
        repo.scenario(approval(["x = 1"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        repo.reset_stub()
        repo.scenario(approval(["x = 1  # AC#7"], phase="phase-2")
                      + "touch artifacts/wrapup-requested\n")
        r = repo.run(env={"MAX_ITERATIONS": "3", "VERIFY_MAX_ATTEMPTS": "2"})
        out = self._out(r)
        self.assertIn("committing the rest as a checkpoint", out)
        self.assertIn("work by call 1", repo.git("show", "HEAD:src.txt"), "the work itself is kept")
        self.assertIn("no breaker attempt spent", out)
        pvf = json.loads((repo.repo / "artifacts" / "phase-verify-failed.json").read_text())
        self.assertEqual(pvf["attempts"], 1)
        self.assertEqual(pvf["label"], "lint")
        self.assertIn("phasekit lint check", repo.git("show", "HEAD:artifacts/session-handoff.json"))
        self.assertNotIn("phase-2", repo.git("show", "HEAD:artifacts/phase-approval.json", check=False),
                         "the verdict stayed out of the checkpoint")

    def test_a_violation_a_checkpoint_committed_is_judged_at_the_next_landing(self):
        # A wip/checkpoint commit carries no baseline, so the paths it changed
        # are still "since the baseline last moved" at the next verdict landing.
        repo = self._repo()
        repo.scenario(approval(["x = 1"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        repo.reset_stub()
        repo.scenario("echo 'x = 1  # AC#7' > src/mod.py\n"
                      "echo 'wip' >> src.txt\n"
                      "echo '{\"note\": \"progress\"}' > artifacts/phase-update.json\n")
        out = self._out(repo.run(env={"MAX_ITERATIONS": "1"}))
        self.assertIn("AC#7", repo.git("show", "HEAD:src/mod.py"), "the checkpoint carries the line")
        self.assertNotIn("REFUSED", out, "a checkpoint is never a landing")
        repo.reset_stub()
        repo.scenario("echo 'other' > docs/NOTE.md\n"
                      + "cat > artifacts/phase-approval.json <<'JSON'\n"
                      + json.dumps({"phase": "phase-2", "approved": True, "summary": "later",
                                    "suggested_commit_message": "Phase 2 (APPROVED): later",
                                    "deferrals": []}) + "\nJSON\n")
        head = repo.git("rev-parse", "HEAD")
        rec, out = self._refused(repo, repo.run(env={"MAX_ITERATIONS": "1"}), "lint", fresh=head)
        self.assertIn("src/mod.py:1: no-provenance", out)

    def test_a_refused_landing_restores_the_baseline_to_heads_copy(self):
        # review MAJOR 3: a baseline rewritten (a shrinking file) at a landing
        # that another file's growth then refuses must not stay dirty/staged.
        repo = self._repo()
        repo.write("src/mod.py", "# AC#1\n# AC#2\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "debt")
        self._adopt(repo)
        repo.scenario(approval(["# AC#1", "# AC#2"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        repo.reset_stub()
        head = repo.git("rev-parse", "HEAD")
        repo.scenario(approval(["# AC#1"], phase="phase-2") + "echo '# phase 9' > src/other.py\n")
        self._refused(repo, repo.run(env={"MAX_ITERATIONS": "1"}), "lint", fresh=head)
        self.assertEqual(repo.git("status", "--porcelain", "--", BASELINE), "",
                         "the baseline is HEAD's copy again, unstaged")
        self.assertEqual(self._baseline(repo)["rules"]["no-provenance"], {"src/mod.py": 2})

    def test_phasekit_verify_writes_the_baseline_so_the_landing_reuses_the_memo(self):
        # review MAJOR 5: the first landing's baseline write changed the index
        # tree and missed the verify memo; verify now writes it the same way.
        repo = self._repo()
        repo.write("src/mod.py", "x = 1\n")
        repo.write("artifacts/phase-approval.json", json.dumps(
            {"phase": "phase-1", "approved": True, "summary": "s",
             "suggested_commit_message": "Phase 1 (APPROVED): s", "deferrals": []}) + "\n")
        r = repo.run_verb("verify")
        self.assertEqual(r.returncode, 0, self._out(r))
        self.assertTrue((repo.repo / BASELINE).exists(), "verify wrote the baseline")
        self.assertIn("lint-baseline.json", repo.git("diff", "--cached", "--name-only"),
                      "and staged it, as the landing will")
        written = (repo.repo / BASELINE).read_text()
        # The harness runs `phasekit verify` outside a loop (no env snapshot), so
        # the memo itself is not recorded here; what the memo keys on is the
        # staged tree, and that is what must match: the landing rewrites the
        # same bytes and reports no first-landing write.
        repo.scenario(":\n")
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        # v0.31.0: the landing judges HEAD's copy (none yet), re-derives the same
        # bytes and commits them — the staged tree verify memoised is the one landed.
        self.assertEqual(repo.git("show", f"HEAD:{BASELINE}") + "\n", written,
                         "the landing committed the bytes verify staged")

    def test_a_baseline_planted_in_the_working_tree_does_not_adopt_a_newborn(self):
        # review MAJOR 2 (v0.31.0): the loop judges HEAD's baseline. A file written into
        # the working tree by a session (or anyone) before the first landing is removed
        # before the checker runs, and the newborn is refused for its violations.
        repo = self._repo()
        repo.write("tests/test_shell.py", "html = open('src/index.html').read()\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "a text-reading test born with the project")
        head = repo.git("rev-parse", "HEAD")
        planted = subprocess.run([sys.executable, str(TOOL), "baseline", "--write", "--origin",
                                  "phasekit init v9.9.9", "--repo", str(repo.repo)],
                                 capture_output=True, text=True, timeout=60)
        self.assertEqual(planted.returncode, 0, planted.stdout + planted.stderr)
        self.assertTrue((repo.repo / BASELINE).exists())
        repo.scenario(approval(["x = 1"]))
        rec, out = self._refused(repo, repo.run(env={"MAX_ITERATIONS": "1"}), "lint", fresh=head)
        self.assertIn("tests/test_shell.py:1: no-text-reads", out)
        self.assertFalse((repo.repo / BASELINE).exists(), "the planted file is gone")
        self.assertNotIn(BASELINE, repo.git("ls-files", "artifacts"))

    def test_a_baseline_edited_in_the_working_tree_is_judged_as_heads_copy(self):
        repo = self._repo()
        repo.write("src/mod.py", "# AC#1\nx = 0\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "debt")
        self._adopt(repo)
        head = repo.git("rev-parse", "HEAD")
        # a hand edit raising the allowance to 3 must not let a rise through
        base = json.loads((repo.repo / BASELINE).read_text())
        base["rules"]["no-provenance"]["src/mod.py"] = 3
        (repo.repo / BASELINE).write_text(json.dumps(base) + "\n")
        repo.scenario(approval(["# AC#1", "# AC#2", "x = 1"]))
        rec, out = self._refused(repo, repo.run(env={"MAX_ITERATIONS": "1"}), "lint", fresh=head)
        self.assertIn("src/mod.py: no-provenance — 2 line(s), up from 1", out)
        self.assertEqual(self._baseline(repo)["rules"]["no-provenance"], {"src/mod.py": 1})

    def test_the_lint_refusal_follows_every_other_shape_check_and_precedes_the_gate(self):
        # C1: the chain is refusals.landing_refusals, walked by commit.py
        # before the verify gate
        import inspect
        sys.path.insert(0, str(REPO_ROOT))
        from phasekit_core import commit as core_commit, refusals as core_refusals
        chain = inspect.getsource(core_refusals.landing_refusals)
        i_lint = chain.index('lint_refusals("update")')
        for earlier in ("deferral_shape_refusals", "roadmap_open_refusals", "rules_register_refusals",
                        "acceptance_ledger_refusals", "maintenance_scope_refusals",
                        "verify_budget_refusals"):
            self.assertLess(chain.index(earlier), i_lint, earlier)
        body = inspect.getsource(core_commit._commit_from_artifact)
        self.assertLess(body.index("refusals.landing_refusals()"), body.index("if not gate.run_verify_gate():"))


class TierEnvironment(Base):
    def test_the_gate_sees_the_tier_and_the_changed_paths(self):
        repo = self._repo(gate=VERIFY_ENV_LOGGING)
        repo.scenario(approval(["x = 1"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        env = (repo.stub / "gate-env").read_text()
        self.assertIn("tier=fast", env)
        self.assertIn("src/mod.py", env)
        self.assertIn("src.txt", env)

    def test_the_completion_is_told_full(self):
        repo = self._repo(gate=VERIFY_ENV_LOGGING)
        repo.scenario(completion())
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}), record="project-complete.json")
        self.assertIn("tier=full", (repo.stub / "gate-env").read_text())

    def test_the_variables_never_reach_the_model_turn(self):
        repo = self._repo(gate=VERIFY_ENV_LOGGING)
        repo.scenario("env > \"$STUB_DIR/model-env\"\n" + approval(["x = 1"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}))
        model_env = (repo.stub / "model-env").read_text()
        self.assertNotIn("PHASEKIT_TIER=", model_env)
        self.assertNotIn("PHASEKIT_CHANGED_PATHS=", model_env)


class CompletionBudget(Base):
    def _ledger(self, repo, g_full):
        repo.write("artifacts/logs/cost-ledger.json",
                   json.dumps({"schema": 1, "samples": {"g_full": g_full},
                               "sessions": [{"id": "s1", "bound_s": 1200}]}) + "\n")

    def _deadline(self):
        return {"PHASEKIT_SESSION_DEADLINE": str(int(time.time()) + 1200),
                "PHASEKIT_PACING_FLOOR_SECONDS": "1"}

    def test_a_completion_over_budget_is_refused_until_it_carries_the_key(self):
        repo = self._repo()
        self._ledger(repo, [400, 410, 420])
        repo.scenario(completion())
        rec, out = self._refused(repo, repo.run(env={"MAX_ITERATIONS": "1", **self._deadline()}),
                                 "verify-budget", record="project-complete.json")
        self.assertRegex(out, r"over 25% of this session's bound \(1(199|200)s; the budget is (299|300)s\)")
        self.assertIn('"key": "full-tier-over-budget"', rec["log_tail"])
        self.assertEqual(repo.verify_calls(), 0, "refused before the gate runs")
        repo.reset_stub()
        repo.scenario(completion(deferrals=[{"key": "full-tier-over-budget",
                                             "item": "the full tier takes 420 s at P90",
                                             "reason": "measured", "severity": "MAJOR",
                                             "suggested_task": "diet"}]))
        out = self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1", **self._deadline()}),
                           record="project-complete.json")
        ledger = json.loads(repo.git("show", "HEAD:artifacts/deferrals.json"))
        self.assertIn("full-tier-over-budget", [e["key"] for e in ledger["open"]])

    def test_a_key_already_open_in_the_ledger_is_not_asked_for_again(self):
        repo = self._repo()
        repo.write("artifacts/deferrals.json", json.dumps(
            {"schema": 1, "note": "n", "open": [{"key": "full-tier-over-budget", "item": "i"}],
             "closed": []}) + "\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "an open budget key")
        self._ledger(repo, [900])
        repo.scenario(completion())
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1", **self._deadline()}),
                     record="project-complete.json")

    def test_a_phase_commit_is_never_refused_for_the_budget(self):
        repo = self._repo()
        self._ledger(repo, [900])
        repo.scenario(approval(["x = 1"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1", **self._deadline()}))

    def test_within_budget_standalone_or_unmeasured_nothing_is_refused(self):
        repo = self._repo()
        self._ledger(repo, [100])
        repo.scenario(completion())
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1", **self._deadline()}),
                     record="project-complete.json")
        repo = self._repo()
        repo.write("artifacts/logs/cost-ledger.json",
                   json.dumps({"schema": 1, "samples": {"g_full": [900]}}) + "\n")
        repo.scenario(completion())
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}), record="project-complete.json")
        repo = self._repo()
        repo.scenario(completion())
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1", **self._deadline()}),
                     record="project-complete.json")

    def test_phasekit_verify_reports_the_same_refusal(self):
        repo = self._repo()
        self._ledger(repo, [400])
        repo.write("artifacts/project-complete.json", json.dumps(
            {"done": True, "summary": "s", "deferrals": []}) + "\n")
        r = repo.run_verb("verify", env=self._deadline())
        self.assertEqual(r.returncode, 1, self._out(r))
        self.assertIn("RED — the landing will refuse this completion", r.stderr)
        self.assertIn("full-tier-over-budget", r.stderr)


class MaintenanceMode(Base):
    MODE = {"PHASEKIT_ITERATION_MODE": "maintenance"}

    def test_the_prompt_carries_the_overrides_and_the_gate_is_told_full(self):
        repo = self._repo(gate=VERIFY_ENV_LOGGING)
        repo.write("src/mod.py", "x = 0\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "a module to edit")
        repo.scenario(approval(["x = 1"]))
        out = self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1", **self.MODE}))
        self.assertIn("Maintenance execution mode", out)
        prompt = (repo.stub / "prompt-1.txt").read_text()
        self.assertIn("=== PHASEKIT MAINTENANCE MODE (this session) ===", prompt)
        self.assertIn("The loop owns every commit", prompt)
        self.assertIn("tier=full", (repo.stub / "gate-env").read_text())

    def test_an_added_file_under_a_code_root_is_refused_and_an_edit_lands(self):
        repo = self._repo()
        repo.write("src/mod.py", "x = 1\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "a module")
        repo.scenario("echo 'y = 2' > src/new.py\n" + approval(["x = 2"]))
        rec, out = self._refused(repo, repo.run(env={"MAX_ITERATIONS": "1", **self.MODE}),
                                 "maintenance-scope")
        self.assertIn("src/new.py: added under a code root in a maintenance iteration", out)
        self.assertEqual(repo.verify_calls(), 0)
        repo.reset_stub()
        (repo.repo / "src" / "new.py").unlink()
        repo.scenario("mkdir -p tests && echo 'def test_x(): pass' > tests/test_new.py\n"
                      + approval(["x = 3"]))
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1", **self.MODE}))
        self.assertIn("tests/test_new.py", repo.git("ls-files"))

    def test_the_completion_record_is_stamped_kind_maintenance(self):
        repo = self._repo()
        repo.scenario(completion())
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1", **self.MODE}),
                     record="project-complete.json")
        rec = json.loads(repo.git("show", "HEAD:artifacts/project-complete.json"))
        self.assertEqual(rec.get("kind"), "maintenance")
        repo = self._repo()
        repo.scenario(completion())
        self._landed(repo, repo.run(env={"MAX_ITERATIONS": "1"}), record="project-complete.json")
        rec = json.loads(repo.git("show", "HEAD:artifacts/project-complete.json"))
        self.assertNotIn("kind", rec)

    def test_a_stub_gate_downgrades_and_an_unknown_word_runs_standard(self):
        repo = self._repo()
        repo.write("scripts/phasekit-verify.sh",
                   "#!/usr/bin/env bash\nPHASEKIT_VERIFY_CONFIGURED=0\nexit 0\n", executable=True)
        repo.git("add", "-A")
        repo.git("commit", "-qm", "a stub gate")
        repo.scenario(approval(["x = 1"]))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "1", **self.MODE}))
        self.assertIn("maintenance mode requested but the verify gate is absent or still the stub", out)
        self.assertNotIn("Maintenance execution mode", out)
        repo = self._repo()
        repo.scenario(approval(["x = 1"]))
        out = self._out(repo.run(env={"MAX_ITERATIONS": "1", "PHASEKIT_ITERATION_MODE": "turbo"}))
        self.assertIn("PHASEKIT_ITERATION_MODE='turbo' is not standard, light or maintenance", out)

    def test_a_wrap_up_keeps_the_scope_refusal_and_its_fix_text_and_spends_no_second_attempt(self):
        # review MAJOR 4: the wrap-up funnelled every refusal through the lint
        # recorder, spending a second attempt and overwriting the fix text.
        repo = self._repo()
        repo.write("src/mod.py", "x = 1\n")
        repo.git("add", "-A")
        repo.git("commit", "-qm", "a module")
        repo.scenario("echo 'y = 2' > src/new.py\n" + approval(["x = 2"])
                      + "touch artifacts/wrapup-requested\n")
        r = repo.run(env={"MAX_ITERATIONS": "3", "VERIFY_MAX_ATTEMPTS": "2", **self.MODE})
        out = self._out(r)
        self.assertIn("committing the rest as a checkpoint", out)
        self.assertIn("no breaker attempt spent", out)
        pvf = json.loads((repo.repo / "artifacts" / "phase-verify-failed.json").read_text())
        self.assertEqual(pvf["attempts"], 1)
        self.assertEqual(pvf["label"], "maintenance-scope")
        self.assertIn("Remove the added file(s)", pvf["log_tail"])
        self.assertNotIn("phase-approval.json", repo.git("ls-files", "artifacts"))

    def test_phasekit_verify_reports_a_code_root_addition(self):
        repo = self._repo()
        repo.write("src/new.py", "y = 2\n")
        repo.write("artifacts/phase-approval.json", json.dumps(
            {"phase": "phase-1", "approved": True, "summary": "s"}) + "\n")
        r = repo.run_verb("verify", env=self.MODE)
        self.assertEqual(r.returncode, 1, self._out(r))
        self.assertIn("a maintenance iteration adds no file under a code root", r.stderr)
        self.assertIn("src/new.py", r.stderr)


class LaunchArgvVerbs(unittest.TestCase):
    def _cli(self, *args):
        return subprocess.run(["bash", str(CLI), *args], capture_output=True, text=True,
                              timeout=60, cwd=tempfile.mkdtemp(prefix="pk-cli-"))

    def test_reason_and_bounds_reach_the_module(self):
        r = self._cli("launch-argv", "reason", "--role", "runner", "137")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("SIGKILLed (exit 137)", r.stdout)
        r = self._cli("launch-argv", "bounds", "--role", "runner")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertRegex(r.stdout.strip(), r"^\S+\s+\d+$")

    def test_argv_stays_the_default(self):
        r = self._cli("launch-argv", "--role", "oneshot", "--name", "n", "--json", "--", "true")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(json.loads(r.stdout)[0], "docker")


class OnRampPointer(unittest.TestCase):
    def test_bootstrap_and_adopt_point_at_init_before_running(self):
        for verb in ("bootstrap", "adopt"):
            d = tempfile.mkdtemp(prefix="pk-onramp-")
            r = subprocess.run(["bash", str(CLI), verb, "no-such-profile"], capture_output=True,
                               text=True, timeout=120, cwd=d)
            self.assertIn(f"phasekit {verb}: this creates a VENDORED project (legacy)", r.stderr)
            self.assertIn("phasekit init", r.stderr)
            self.assertNotEqual(r.returncode, 0, "the unknown profile still refuses after the notice")

    def test_bootstrap_adopts_the_trees_debt_as_the_baseline(self):
        # v0.31.0 (B1 gap): the vendored on-ramp writes the baseline over the tree as it
        # stands (the vendored checker measures it), so the first landing judges growth.
        d = Path(tempfile.mkdtemp(prefix="pk-onramp-"))
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(d)]))
        subprocess.run(["git", "init", "-q", str(d)], check=True)
        (d / "src").mkdir()
        (d / "src" / "mod.py").write_text("# AC#1\nx = 1\n")
        r = subprocess.run(["bash", str(CLI), "bootstrap", "docs-only"], capture_output=True,
                           text=True, timeout=300, cwd=d)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("written (adopted)", r.stdout)
        base = json.loads((d / BASELINE).read_text())
        self.assertEqual(base["rules"]["no-provenance"], {"src/mod.py": 1})
        self.assertIn("adopted: measured over the whole tree by phasekit bootstrap on", base["origin"])
        r2 = subprocess.run(["bash", str(CLI), "bootstrap", "docs-only"], capture_output=True,
                            text=True, timeout=300, cwd=d)
        self.assertEqual(r2.returncode, 0, r2.stdout + r2.stderr)
        self.assertNotIn("written", r2.stdout, "a baseline that exists is kept")

    def test_only_the_two_legacy_verbs_carry_the_notice(self):
        src = CLI.read_text()
        case = src[src.index("\n  adopt|bootstrap)"):]
        case = case[:case.index("\n    ;;")]
        self.assertIn("VENDORED project (legacy)", case)
        self.assertEqual(src.count("VENDORED project (legacy)"), 1,
                         "the notice lives in the adopt|bootstrap case and nowhere else")


if __name__ == "__main__":
    unittest.main()
