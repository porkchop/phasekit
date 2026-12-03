"""v0.6.x loop checks: light mode, commit atomicity, wrap-up, pacing, handoff.

Two layers:
- Structural pins on run-until-done.sh / container-setup.sh (delete a
  load-bearing behavior and a pin fails).
- Functional tests that run the real bash loop in a fixture git repo with a
  stub run-phase.sh playing a scripted scenario per iteration — no claude CLI,
  no network (PHASEKIT_NO_UPDATE_CHECK=1).
"""

import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
import _suite_tmp  # noqa: F401  (every test under its own TMPDIR; tests/_suite_tmp.py)
from _layout import STUB_ROOT_LINE, Layout, mark_pinned

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOOP_SCRIPT = os.path.join(REPO_ROOT, "scripts", "run-until-done.sh")
CONTAINER_SCRIPT = os.path.join(REPO_ROOT, "scripts", "container-setup.sh")

HAVE_TOOLS = all(shutil.which(c) for c in ("bash", "git", "jq"))

STUB_RUN_PHASE = """#!/usr/bin/env bash
set -euo pipefail
""" + STUB_ROOT_LINE + """
cd "$ROOT_DIR"
: "${STUB_DIR:?stub state dir must be set}"
n=$(( $(cat "$STUB_DIR/calls" 2>/dev/null || echo 0) + 1 ))
echo "$n" > "$STUB_DIR/calls"
printf 'call=%s iter=%s model=%s mode=%s\\n' \
  "$n" "${PHASEKIT_ITER:-}" "${ANTHROPIC_MODEL-__unset__}" "${CLAUDE_MODE:-}" \
  >> "$STUB_DIR/log"
cat "$1" > "$STUB_DIR/prompt-$n.txt"
sleep 0.05
CALL_N="$n" bash "$ROOT_DIR/scripts/scenario.sh"
"""

VERIFY_OK = "#!/usr/bin/env bash\nPHASEKIT_VERIFY_CONFIGURED=1\nexit 0\n"
VERIFY_FAIL = "#!/usr/bin/env bash\nPHASEKIT_VERIFY_CONFIGURED=1\nexit 1\n"
VERIFY_STUB = "#!/usr/bin/env bash\nPHASEKIT_VERIFY_CONFIGURED=0\nexit 0\n"
# Fails while a file named BAD exists in the repo root.
VERIFY_BAD_FILE = (
    "#!/usr/bin/env bash\nPHASEKIT_VERIFY_CONFIGURED=1\n"
    'ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"\n'
    'if [ -f "$ROOT/BAD" ]; then exit 1; fi\nexit 0\n'
)


def _core_text() -> str:
    """C1 stage 2: the loop is the shim + phasekit_core; name pins read both."""
    loop = Path(LOOP_SCRIPT)
    parts = [loop.read_text()]
    core = loop.parent.parent / "phasekit_core"
    parts += [p.read_text() for p in sorted(core.glob("*.py"))]
    return "\n".join(parts)


def _core():
    """C1 stage 3B: the ported loop's bridge (tests/_core_bridge.py)."""
    import sys
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import _core_bridge
    return _core_bridge


def _scratch_repo(test: unittest.TestCase) -> str:
    """A throwaway git repo with an artifacts/ dir, for one ported function."""
    root = tempfile.mkdtemp(prefix="pk-v060-core-")
    test.addCleanup(shutil.rmtree, root, True)
    os.makedirs(os.path.join(root, "artifacts", "logs"))
    for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@t"),
                 ("config", "user.name", "t"), ("commit", "-q", "--allow-empty", "-m", "initial")):
        subprocess.run(["git", "-C", root, *args], check=True, capture_output=True)
    return root


class LoopStructuralTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = _core_text()

    def test_parses(self) -> None:
        r = subprocess.run(["bash", "-n", LOOP_SCRIPT], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_atomicity_marker_gates_approval_commits(self) -> None:
        # C1 stage 3B: the `-nt "$ITER_START_MARKER"` test is
        # landing.artifact_written_this_iteration — driven on real mtimes —
        # and it (or the pending retry) is what gates the approval commit.
        core = _core()
        root = _scratch_repo(self)
        marker = os.path.join(root, "iter-marker")
        ap = os.path.join(root, "artifacts", "phase-approval.json")
        Path(marker).write_text("")
        Path(ap).write_text("{}\n")
        now = time.time()

        def fresh() -> int:
            return core.call_core("landing.artifact_written_this_iteration", ap, cwd=root,
                                  state={"ITER_START_MARKER": marker}).returncode

        os.utime(ap, (now - 100, now - 100))
        os.utime(marker, (now, now))
        self.assertEqual(fresh(), 1, "an approval older than the iteration marker is stale")
        os.utime(ap, (now + 5, now + 5))
        self.assertEqual(fresh(), 0, "an approval written after the marker is this iteration's")
        os.unlink(ap)
        self.assertEqual(fresh(), 1, "no approval, nothing fresh")
        body = core.core_src("loop._body")
        site = body[body.index('out("Phase approval artifact detected:")') - 300:]
        self.assertIn('retry_pending = S.PENDING_COMMIT_RETRY == "phase-approval" and os.path.isfile(ap)', site)
        self.assertIn("if landing.artifact_written_this_iteration(ap) or retry_pending:", site)
        self.assertIn('S.PENDING_COMMIT_RETRY = "phase-approval" if crc == 1 else ""', site)

    def test_wrapup_sentinel(self) -> None:
        self.assertIn("wrapup-requested", self.text)
        self.assertIn("wrapup_commit", self.text)
        self.assertIn("PHASEKIT_WRAPUP_SENTINEL", self.text)

    def test_light_mode_pins(self) -> None:
        # C1 stage 3B: the same facts against phasekit_core.
        core = _core()
        self.assertIn('os.environ.get("PHASEKIT_ITERATION_MODE", "")', core.core_src("loop.main"))
        # Eligibility rejects the stub sentinel: light_verify_configured, driven.
        root = _scratch_repo(self)
        verify = os.path.join(root, "scripts", "phasekit-verify.sh")
        env = {"PHASEKIT_VERIFY_CMD": ""}

        def configured(**extra) -> int:
            return core.call_core("prompt.light_verify_configured", cwd=root,
                                  env=dict(env, **extra)).returncode

        self.assertEqual(configured(), 1, "no verify script: not eligible")
        os.makedirs(os.path.dirname(verify))
        Path(verify).write_text(VERIFY_STUB)
        self.assertEqual(configured(), 1, "the stub sentinel is not a configured verify")
        Path(verify).write_text(VERIFY_OK)
        self.assertEqual(configured(), 0)
        os.unlink(verify)
        self.assertEqual(configured(PHASEKIT_VERIFY_CMD="true"), 0, "an explicit verify command counts")
        # The escalation record: light-escalation.json, written by the one writer.
        r = core.call_core("prompt.write_light_escalation", "scope", "why", 3, cwd=root)
        self.assertEqual(r.returncode, 0, r.stderr)
        import json
        rec = json.loads(Path(root, "artifacts", "light-escalation.json").read_text())
        self.assertIs(rec["light_escalation"], True)
        self.assertEqual((rec["trigger"], rec["iterations_used"]), ("scope", 3))
        # Model split: the review pass runs with ANTHROPIC_MODEL emptied (the
        # CLI default) and the operator's value restored after it.
        review = core.core_src("prompt.run_light_final_review")
        self.assertLess(review.index('os.environ["ANTHROPIC_MODEL"] = ""'),
                        review.index('rrc = run_turn(review_prompt, "new", "light-review", 0)'))
        self.assertIn('os.environ["ANTHROPIC_MODEL"] = saved', review)
        # The stub sentinel must never appear at line start here — it would
        # confuse greps aimed at verify scripts (stub-reseed machinery).
        for line in self.text.splitlines():
            self.assertFalse(line.startswith("PHASEKIT_VERIFY_CONFIGURED=0"))

    def _cleanup(self, *names: str) -> str:
        """Run loop.cleanup_artifacts over the named artifacts; the survivors."""
        core = _core()
        root = _scratch_repo(self)
        for n in names:
            Path(root, "artifacts", n).write_text("{}\n")
        r = core.call_core("loop.cleanup_artifacts", cwd=root)
        self.assertEqual(r.returncode, 0, r.stderr)
        return root

    def test_light_escalation_is_transient(self) -> None:
        # cleanup_artifacts must clear a stale escalation record on re-runs.
        root = self._cleanup("light-escalation.json")
        self.assertFalse(Path(root, "artifacts", "light-escalation.json").exists())

    def test_deadline_pacing_pins(self) -> None:
        core = _core()
        body = core.core_src("loop._body")
        self.assertIn('os.environ.get("PHASEKIT_SESSION_DEADLINE", "")', body)
        self.assertIn("deadline pacing: not starting iteration", body)
        self.assertIn("threshold = pacing_threshold(pacing_floor, pass_elapsed_total, passes_done,", body)
        # 1.2x average pass duration, integer arithmetic — driven.
        root = _scratch_repo(self)

        def threshold(*args) -> str:
            return core.result_of(core.call_core("loop.pacing_threshold", *args, cwd=root,
                                                 state={"print_result": 1}))

        self.assertEqual(threshold(180, 1000, 2, ""), "600")   # 1000*12 // 20
        self.assertEqual(threshold(180, 1001, 3, ""), "400")   # integer: 12012 // 30
        self.assertEqual(threshold(180, 100, 1, ""), "180")    # the floor wins
        self.assertEqual(threshold(180, 0, 0, "900"), "180")   # no pass yet: the P90 waits

    def test_stranded_recovery_pins(self) -> None:
        # v0.6.3: a stranded (written-but-never-committed) approval/completion
        # is recovered mechanically at loop start. Detection is git-status
        # based, not mtime based (clones/rsync skew mtimes).
        self.assertIn("artifact_never_landed", self.text)
        self.assertIn("--ignored=matching", self.text)
        self.assertIn("Stranded phase-approval.json", self.text)
        self.assertIn("Stranded project-complete.json", self.text)

    def test_verify_budget_advisory_pins(self) -> None:
        # v0.6.4: fail-open budget advisory — tunable ceiling, fires once per
        # session after 2+ over-budget runs, points at the doctrine.
        core = _core()
        main = core.core_src("loop.main")
        self.assertIn('os.environ.get("PHASEKIT_VERIFY_BUDGET_SECONDS", "") or "60"', main)
        self.assertIn("S.VERIFY_BUDGET_SECONDS = int(v) if v.isdigit() else 60", main)
        gate = core.core_src("gate.run_verify_gate")
        self.assertIn("ADVISORY: verify exceeded its budget", gate)
        self.assertIn("'Verify budget' for the fast/slow split", gate)
        self.assertIn("if S.VERIFY_OVER_BUDGET_RUNS >= 2 and S.VERIFY_BUDGET_ADVISED == 0:", gate)
        advise = gate.index("if S.VERIFY_OVER_BUDGET_RUNS >= 2 and S.VERIFY_BUDGET_ADVISED == 0:")
        self.assertIn("S.VERIFY_BUDGET_ADVISED = 1", gate[advise:advise + 200], "once per session")

    def test_session_handoff_pins(self) -> None:
        core = _core()
        self.assertIn('S.art("session-handoff.json")', core.core_src("wrapup.write_session_handoff"))
        self.assertIn("write_session_handoff(", core.core_src("wrapup.wrapup_commit"))
        # cleanup_artifacts must NOT delete the baton — driven beside the
        # per-iteration records it does clear.
        root = self._cleanup("session-handoff.json", "phase-update.json", "phase-blocked.json")
        self.assertTrue(Path(root, "artifacts", "session-handoff.json").exists())
        self.assertFalse(Path(root, "artifacts", "phase-update.json").exists())
        self.assertFalse(Path(root, "artifacts", "phase-blocked.json").exists())


class ContinuePromptStructuralTest(unittest.TestCase):
    def test_orientation_reads_then_deletes_handoff(self) -> None:
        with open(os.path.join(REPO_ROOT, "CONTINUE_PROMPT.txt")) as f:
            text = f.read()
        self.assertIn("session-handoff.json", text)
        self.assertIn("DELETE the file after orienting", text)


class ContainerStructuralTest(unittest.TestCase):
    def setUp(self) -> None:
        with open(CONTAINER_SCRIPT) as f:
            self.text = f.read()

    def test_parses(self) -> None:
        r = subprocess.run(["bash", "-n", CONTAINER_SCRIPT], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_forwards_iteration_mode(self) -> None:
        self.assertIn('-e PHASEKIT_ITERATION_MODE="$PHASEKIT_ITERATION_MODE"', self.text)

    def test_max_iterations_forwarded_only_when_set(self) -> None:
        # An unconditional -e MAX_ITERATIONS=50 would defeat light mode's cap.
        self.assertNotIn('-e MAX_ITERATIONS="${MAX_ITERATIONS:-50}"', self.text)
        self.assertIn('-e MAX_ITERATIONS="$MAX_ITERATIONS"', self.text)

    def test_forwards_session_deadline(self) -> None:
        self.assertIn('-e PHASEKIT_SESSION_DEADLINE="$PHASEKIT_SESSION_DEADLINE"',
                      self.text)


@unittest.skipUnless(HAVE_TOOLS, "bash+git+jq required")
class LoopHarness(unittest.TestCase):
    """Fixture repo + stub run-phase.sh; subclasses hold the actual tests."""

    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="pk-v060-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = os.path.join(self.tmp, "repo")
        self.stub_dir = os.path.join(self.tmp, "stub")
        os.makedirs(os.path.join(self.repo, "scripts"))
        os.makedirs(os.path.join(self.repo, "artifacts"))
        os.makedirs(os.path.join(self.repo, "docs"))
        os.makedirs(self.stub_dir)
        self.layout = Layout(self.repo)
        self.addCleanup(self.layout.cleanup)
        self.layout.put("scripts/run-until-done.sh", src=LOOP_SCRIPT)
        self.layout.put("scripts/run-phase.sh", STUB_RUN_PHASE, executable=True)
        self.layout.put("CONTINUE_PROMPT.txt", "standard continue prompt\n")
        self._write("docs/PHASES.md", "# Phases\n")
        self._write("src.txt", "base\n")
        mark_pinned(self.repo)
        self._git("init", "-q", "-b", "main")
        self._git("config", "user.email", "test@test")
        self._git("config", "user.name", "test")
        self._git("add", "-A")
        self._git("commit", "-qm", "initial")

    def _write(self, rel: str, content: str, executable: bool = False) -> None:
        path = os.path.join(self.repo, rel)
        os.makedirs(os.path.dirname(path) or self.repo, exist_ok=True)
        with open(path, "w") as f:
            f.write(content)
        if executable:
            os.chmod(path, 0o755)

    def _git(self, *args: str) -> str:
        r = subprocess.run(["git", "-C", self.repo, *args],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def _prepare_scenario(self, scenario: str) -> None:
        self._write("scripts/scenario.sh", scenario)
        self._git("add", "-A")
        self._git("commit", "-qm", "fixture setup")

    def _prepare_next_session(self, scenario: str) -> None:
        """A follow-on session's scenario, committed ALONE: `git add -A` here
        would sweep the previous session's stranded artifacts into a fixture
        commit, which no production path does."""
        self._write("scripts/scenario.sh", scenario)
        self._git("add", "scripts/scenario.sh")
        self._git("commit", "-qm", "fixture: next session")

    def _run_loop(self, scenario: str | None, env: dict | None = None) -> subprocess.CompletedProcess:
        if scenario is not None:
            self._prepare_scenario(scenario)
        run_env = dict(os.environ)
        for var in ("ANTHROPIC_MODEL", "PHASEKIT_ITERATION_MODE", "MAX_ITERATIONS",
                    "VERIFY_MAX_ATTEMPTS", "CLAUDE_MODE", "AUTO_PUSH",
                    "PHASEKIT_VERIFY_CMD", "VERIFY_SKIP", "PHASEKIT_WRAPUP_SENTINEL",
                    "PHASEKIT_SESSION_DEADLINE", "PHASEKIT_PACING_FLOOR_SECONDS",
                    "PHASEKIT_VERIFY_BUDGET_SECONDS"):
            run_env.pop(var, None)
        run_env.update({
            "PHASEKIT_NO_UPDATE_CHECK": "1",
            "PHASEKIT_ITER_RETRY": "0",
            "STUB_DIR": self.stub_dir,
        })
        run_env.update(env or {})
        run_env = self.layout.env(run_env)
        return subprocess.run(
            self.layout.loop_cmd(),
            cwd=self.repo, env=run_env, capture_output=True, text=True, timeout=120)

    def _calls(self) -> int:
        path = os.path.join(self.stub_dir, "calls")
        if not os.path.exists(path):
            return 0
        with open(path) as f:
            return int(f.read().strip())

    def _stub_log(self) -> list:
        with open(os.path.join(self.stub_dir, "log")) as f:
            return f.read().splitlines()

    def _messages(self) -> str:
        return self._git("log", "--format=%s")

    def _prompt(self, n: int) -> str:
        with open(os.path.join(self.stub_dir, f"prompt-{n}.txt")) as f:
            return f.read()


class LoopFunctionalTest(LoopHarness):
    # --- phase-commit atomicity ------------------------------------------

    def test_stale_approval_never_drives_a_commit(self) -> None:
        # The durable record of a previously approved phase sits on disk; an
        # iteration that does work but writes NO artifact must not get that
        # work committed under the stale phase's message (the dashboard-
        # documented defect), and must trip the loop contract instead.
        self._write("artifacts/phase-approval.json",
                    '{"suggested_commit_message": "OLD PHASE MESSAGE"}\n')
        self._prepare_scenario('echo "in-flight work" >> src.txt\n')
        before = self._messages()
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("No expected artifact", r.stdout)
        self.assertIn("predates this iteration", r.stdout)
        self.assertEqual(before, self._messages())
        self.assertNotIn("OLD PHASE MESSAGE", self._messages())

    def test_fresh_approval_commits_under_its_own_message(self) -> None:
        scenario = (
            'case "$CALL_N" in\n'
            "  1) echo w1 >> src.txt\n"
            "     jq -n '{suggested_commit_message: \"phase-2: real work\"}'"
            " > artifacts/phase-approval.json ;;\n"
            "  2) echo w2 >> src.txt\n"
            "     jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json ;;\n"
            "esac\n"
        )
        r = self._run_loop(scenario)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("phase-2: real work", self._messages())
        self.assertIn("final: done", self._messages())

    def test_verify_retry_commits_failed_phase_without_rewritten_artifact(self) -> None:
        # Verify fails on the approval commit; next iteration fixes the code
        # but "forgets" to re-touch the artifact. The pending-retry path must
        # still commit — under the SAME phase's message.
        self._write("scripts/phasekit-verify.sh", VERIFY_BAD_FILE, executable=True)
        scenario = (
            'case "$CALL_N" in\n'
            "  1) echo w1 >> src.txt; touch BAD\n"
            "     jq -n '{suggested_commit_message: \"phase-2: gated work\"}'"
            " > artifacts/phase-approval.json ;;\n"
            "  2) rm -f BAD ;;\n"
            "  3) jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json ;;\n"
            "esac\n"
        )
        r = self._run_loop(scenario)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("phase-2: gated work", self._messages())
        self.assertNotIn("BAD", self._git("ls-files"))

    # --- soft wrap-up ------------------------------------------------------

    def test_wrapup_sentinel_stops_loop_after_commit(self) -> None:
        scenario = (
            "echo w >> src.txt\n"
            "jq -n '{suggested_commit_message: \"phase-2: work\"}'"
            " > artifacts/phase-approval.json\n"
            "touch artifacts/wrapup-requested\n"
        )
        r = self._run_loop(scenario)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Wrap-up requested", r.stdout)
        self.assertIn("tree already clean", r.stdout)
        self.assertEqual(self._calls(), 1)
        self.assertIn("phase-2: work", self._messages())
        self.assertFalse(os.path.exists(
            os.path.join(self.repo, "artifacts", "wrapup-requested")))

    def test_stale_wrapup_sentinel_cleared_at_start(self) -> None:
        self._write("artifacts/wrapup-requested", "")
        scenario = (
            "jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json\n"
        )
        r = self._run_loop(scenario)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Clearing stale wrap-up sentinel", r.stdout)
        self.assertEqual(self._calls(), 1)

    def test_wrapup_with_red_verify_falls_through_to_a_labeled_wip_commit(self) -> None:
        """v0.14.2 (foundry-meta #517). Before: a red verify at wrap-up left
        the tree dirty under 'wrapped up cleanly' and the watchdog's
        last-resort commit never fired (the loop was gone) — every such stop
        became a stall row. Now the same LABELED unverified wip commit the
        hard-kill path makes lands instead; the approval's own message is
        never used, the deploy artifacts stay disarmed, the tree is clean."""
        self._write("scripts/phasekit-verify.sh", VERIFY_BAD_FILE, executable=True)
        scenario = (
            "echo w >> src.txt; touch BAD\n"
            "jq -n '{suggested_commit_message: \"phase-2: red\"}'"
            " > artifacts/phase-approval.json\n"
            "jq -n '{armed: true}' > artifacts/ready-to-deploy.json\n"
            "touch artifacts/wrapup-requested\n"
        )
        self._prepare_scenario(scenario)
        before = self._messages()
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        out = r.stdout + r.stderr
        self.assertIn("Wrap-up: verify failed", out)
        self.assertIn("UNVERIFIED wip commit", out)
        self.assertIn("Run wrapped up with UNVERIFIED work committed (soft stop)", out)
        self.assertNotIn("Run wrapped up cleanly", out)
        after = self._messages()
        self.assertNotEqual(before, after)
        self.assertTrue(after.startswith("wip: last-resort deadline commit"), after)
        self.assertIn("RED verify gate", after.splitlines()[0])
        self.assertNotIn("phase-2: red", after)
        committed = self._git("show", "--name-only", "--format=", "HEAD").split()
        self.assertIn("src.txt", committed)
        self.assertNotIn("artifacts/ready-to-deploy.json", committed)
        # The unverified deploy claim is kept OUT exactly as on the kill path
        # (v0.18.0: unstaged, never deleted — it stays on disk for the next
        # verify-gated landing, which judges it with the rest of the tree);
        # the approval stays on disk UNCOMMITTED (a stranded artifact for the
        # next session's verify-gated recovery), so the wip is a plain
        # checkpoint, never an approval-class record.
        self.assertNotIn("artifacts/phase-approval.json", committed)
        self.assertTrue(os.path.exists(os.path.join(self.repo, "artifacts", "ready-to-deploy.json")))
        self.assertIn("?? artifacts/ready-to-deploy.json",
                      self._git("status", "--porcelain", "--untracked-files=all").splitlines())
        self.assertTrue(os.path.exists(os.path.join(self.repo, "artifacts", "phase-approval.json")))
        # Committed work = no stall row; what remains dirty is only artifacts/.
        dirty = [l for l in self._git("status", "--porcelain").splitlines()
                 if "artifacts/" not in l]
        self.assertEqual(dirty, [], dirty)
        handoff = os.path.join(self.repo, "artifacts", "session-handoff.json")
        with open(handoff) as f:
            self.assertIn("UNVERIFIED wip commit", f.read())

    # --- light execution mode ---------------------------------------------

    def test_light_refused_on_stub_verify(self) -> None:
        self._write("scripts/phasekit-verify.sh", VERIFY_STUB, executable=True)
        scenario = (
            "echo w >> src.txt\n"
            "jq -n '{suggested_commit_message: \"done\"}'"
            " > artifacts/project-complete.json\n"
        )
        r = self._run_loop(scenario, env={"PHASEKIT_ITERATION_MODE": "light"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("running standard mode instead", r.stdout)
        self.assertEqual(self._calls(), 1)  # no review pass in standard mode
        self.assertNotIn("PHASEKIT LIGHT MODE", self._prompt(1))

    def test_light_completes_with_default_model_review(self) -> None:
        self._write("scripts/phasekit-verify.sh", VERIFY_OK, executable=True)
        scenario = (
            'case "$CALL_N" in\n'
            "  1) echo w >> src.txt\n"
            "     jq -n '{suggested_commit_message: \"light: done\"}'"
            " > artifacts/project-complete.json ;;\n"
            "  2) jq -n '{suggested_commit_message: \"light: done (reviewed)\"}'"
            " > artifacts/project-complete.json ;;\n"
            "esac\n"
        )
        r = self._run_loop(scenario, env={
            "PHASEKIT_ITERATION_MODE": "light",
            "ANTHROPIC_MODEL": "claude-sonnet-5",
        })
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log = self._stub_log()
        self.assertEqual(len(log), 2)
        self.assertIn("model=claude-sonnet-5", log[0])
        # Review pass: fresh session, model dropped to the CLI default.
        self.assertIn("iter=light-review", log[1])
        self.assertIn("model= ", log[1])
        self.assertIn("mode=new", log[1])
        self.assertIn("PHASEKIT LIGHT MODE", self._prompt(1))
        self.assertIn("FINAL REVIEWER", self._prompt(2))
        self.assertIn("light: done (reviewed)", self._messages())

    def test_light_blocked_escalates(self) -> None:
        self._write("scripts/phasekit-verify.sh", VERIFY_OK, executable=True)
        scenario = (
            "jq -n '{blocked: true, reason: \"needs a schema change\"}'"
            " > artifacts/phase-blocked.json\n"
        )
        r = self._run_loop(scenario, env={"PHASEKIT_ITERATION_MODE": "light"})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("LIGHT ESCALATION", r.stdout + r.stderr)
        esc = os.path.join(self.repo, "artifacts", "light-escalation.json")
        self.assertTrue(os.path.exists(esc))
        with open(esc) as f:
            content = f.read()
        self.assertIn('"phase_blocked"', content)
        self.assertIn("needs a schema change", content)

    def test_light_two_verify_failures_escalate(self) -> None:
        self._write("scripts/phasekit-verify.sh", VERIFY_FAIL, executable=True)
        scenario = (
            'case "$CALL_N" in\n'
            "  1) echo w >> src.txt\n"
            "     jq -n '{suggested_commit_message: \"light try1\"}'"
            " > artifacts/project-complete.json ;;\n"
            "  2) jq -n '{suggested_commit_message: \"light reviewed\"}'"
            " > artifacts/project-complete.json ;;\n"
            "  3) echo w2 >> src.txt\n"
            "     jq -n '{suggested_commit_message: \"light try2\"}'"
            " > artifacts/project-complete.json ;;\n"
            "esac\n"
        )
        self._prepare_scenario(scenario)
        before = self._messages()
        r = self._run_loop(None, env={"PHASEKIT_ITERATION_MODE": "light"})
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertEqual(self._calls(), 3)
        esc = os.path.join(self.repo, "artifacts", "light-escalation.json")
        with open(esc) as f:
            self.assertIn('"verify_failures"', f.read())
        self.assertEqual(before, self._messages())

    def test_light_iteration_cap_escalates(self) -> None:
        self._write("scripts/phasekit-verify.sh", VERIFY_OK, executable=True)
        scenario = (
            'echo "w$CALL_N" >> src.txt\n'
            "jq -n --arg n \"$CALL_N\" '{suggested_commit_message: (\"update \" + $n)}'"
            " > artifacts/phase-update.json\n"
        )
        r = self._run_loop(scenario, env={"PHASEKIT_ITERATION_MODE": "light"})
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(self._calls(), 2)
        esc = os.path.join(self.repo, "artifacts", "light-escalation.json")
        with open(esc) as f:
            self.assertIn('"iteration_cap"', f.read())


class LoopV061FunctionalTest(LoopHarness):
    # --- deadline-aware pacing --------------------------------------------

    def test_pacing_refuses_start_below_floor(self) -> None:
        # Deadline closer than the 3-minute floor: the loop must not start
        # iteration 1 at all — wrap-up path, clean exit, zero claude calls.
        scenario = 'echo ran > "$STUB_DIR/ran"\n'
        deadline = int(time.time()) + 60
        r = self._run_loop(scenario,
                           env={"PHASEKIT_SESSION_DEADLINE": str(deadline)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("deadline pacing: not starting iteration 1", r.stdout)
        self.assertIn("Run wrapped up cleanly (deadline pacing).", r.stdout)
        self.assertEqual(self._calls(), 0)

    def test_pacing_stop_with_red_verify_falls_through_and_says_so(self) -> None:
        """The pacing path shares wrapup_commit, so the same fall-through and
        the honest banner apply there (this is the shape of the 2026-09-06
        xmeo stalls: pacing stop + red verify)."""
        self._write("scripts/phasekit-verify.sh", VERIFY_BAD_FILE, executable=True)
        self._write("src.txt", "dirty\n")
        self._write("BAD", "")
        deadline = int(time.time()) + 60
        r = self._run_loop(None, env={"PHASEKIT_SESSION_DEADLINE": str(deadline)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("deadline pacing: not starting iteration 1", r.stdout)
        self.assertIn("Run wrapped up with UNVERIFIED work committed (deadline pacing)", r.stdout)
        self.assertTrue(self._messages().startswith("wip: last-resort deadline commit"))
        self.assertEqual(self._calls(), 0)

    def test_far_deadline_changes_nothing(self) -> None:
        scenario = (
            "jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json\n"
        )
        deadline = int(time.time()) + 3600
        r = self._run_loop(scenario,
                           env={"PHASEKIT_SESSION_DEADLINE": str(deadline)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("deadline pacing", r.stdout)
        self.assertEqual(self._calls(), 1)

    def test_malformed_deadline_ignored(self) -> None:
        scenario = (
            "jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json\n"
        )
        r = self._run_loop(scenario,
                           env={"PHASEKIT_SESSION_DEADLINE": "five-minutes"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("ignoring non-numeric PHASEKIT_SESSION_DEADLINE",
                      r.stdout + r.stderr)
        self.assertEqual(self._calls(), 1)

    # --- wrap-up handoff baton --------------------------------------------

    def test_handoff_committed_when_wrapup_rescues_interrupted_work(self) -> None:
        # claude "dies" mid-iteration after doing verify-green work; the
        # supervisor's sentinel arrives; the retry pass hits the wrap-up,
        # which must commit the standing work WITH the handoff baton inside.
        self._write("scripts/phasekit-verify.sh", VERIFY_OK, executable=True)
        scenario = (
            "echo rescued-work >> src.txt\n"
            "touch artifacts/wrapup-requested\n"
            "exit 7\n"
        )
        r = self._run_loop(scenario, env={"PHASEKIT_ITER_RETRY": "1"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Wrap-up requested", r.stdout)
        self.assertIn("session wrap-up", self._messages())
        committed = self._git("show", "--name-only", "--format=", "HEAD")
        self.assertIn("src.txt", committed)
        self.assertIn("artifacts/session-handoff.json", committed)
        with open(os.path.join(self.repo, "artifacts", "session-handoff.json")) as f:
            handoff = f.read()
        self.assertIn('"verified": true', handoff)
        self.assertIn("src.txt", handoff)

    def test_handoff_written_and_work_preserved_on_wrapup_verify_failure(self) -> None:
        """Was `test_handoff_uncommitted_on_wrapup_verify_failure` (v0.6.1):
        the baton is unchanged — verified:false, the phase, the pointer at
        phase-verify-failed.json — but since v0.14.2 the standing work is
        preserved as a labeled unverified wip commit rather than left dirty
        (foundry-meta #517)."""
        self._write("scripts/phasekit-verify.sh", VERIFY_BAD_FILE, executable=True)
        scenario = (
            "echo w >> src.txt; touch BAD\n"
            "jq -n '{phase: \"phase-9\", suggested_commit_message: \"phase-9: red\"}'"
            " > artifacts/phase-approval.json\n"
            "touch artifacts/wrapup-requested\n"
        )
        self._prepare_scenario(scenario)
        before = self._messages()
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        after = self._messages()
        self.assertNotEqual(before, after)
        self.assertTrue(after.startswith("wip: last-resort deadline commit"), after)
        self.assertNotIn("phase-9: red", after)  # the approval's message is never used unverified
        with open(os.path.join(self.repo, "artifacts", "session-handoff.json")) as f:
            handoff = f.read()
        self.assertIn('"verified": false', handoff)
        self.assertIn("phase-9", handoff)
        self.assertIn("phase-verify-failed.json", handoff)
        self.assertIn("UNVERIFIED wip commit", handoff)

    def test_the_session_after_a_fallthrough_relands_under_a_fresh_verdict(self) -> None:
        """v0.14.2, the recovery half. Session 1 wraps up with a red verify:
        the fall-through preserves the WORK in a labeled wip commit and leaves
        the (unverified) approval artifact on disk, uncommitted — a stranded
        artifact for the existing verify-gated recovery. Session 2's model
        re-validates and writes a fresh verdict; the loop commits under the
        fresh message. One wip, no duplicate, clean tree at the end."""
        self._write("scripts/phasekit-verify.sh", VERIFY_BAD_FILE, executable=True)
        session1 = (
            "echo w >> src.txt; touch BAD\n"
            "jq -n '{phase: \"phase-2\", suggested_commit_message: \"phase-2: red\"}'"
            " > artifacts/phase-approval.json\n"
            "touch artifacts/wrapup-requested\n"
        )
        r = self._run_loop(session1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self._messages().startswith("wip: last-resort deadline commit"))
        session2 = (
            'case "$CALL_N" in\n'
            # The stub's call counter spans both sessions: session 1 was call 1.
            "  2) rm -f BAD; echo fixed >> src.txt;"
            " jq -n '{phase: \"phase-2\", suggested_commit_message: \"phase-2: re-verified\"}'"
            " > artifacts/phase-approval.json ;;\n"
            "  3) jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json ;;\n"
            "esac\n"
        )
        self._prepare_next_session(session2)
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        msgs = self._messages()
        self.assertIn("phase 2: re-verified", msgs)  # v0.18.0: the prefix is generated from the record
        self.assertIn("final: done", msgs)
        self.assertNotIn("phase-2: red", msgs)  # the red-verify approval never drives a commit
        self.assertEqual(msgs.count("wip: last-resort"), 1)  # no duplicate wip
        dirty = [l for l in self._git("status", "--porcelain").splitlines()
                 if "session-" not in l and "phase-verify-failed" not in l]
        self.assertEqual(dirty, [], dirty)

    def test_a_no_work_stop_after_a_fallthrough_lands_no_second_wip(self) -> None:
        """Re-review finding (v0.14.2): with the approval stranded on disk, a
        later stop that did NO work must not stage it (or the previous
        session's baton) into a wip of its own — HEAD moving with zero work
        would hide a real stall from the orchestrator."""
        self._write("scripts/phasekit-verify.sh", VERIFY_BAD_FILE, executable=True)
        session1 = (
            "echo w >> src.txt; touch BAD\n"
            "jq -n '{phase: \"phase-2\", suggested_commit_message: \"phase-2: red\"}'"
            " > artifacts/phase-approval.json\n"
            "touch artifacts/wrapup-requested\n"
        )
        r = self._run_loop(session1)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        head_after_1 = self._git("rev-parse", "HEAD").strip()
        self.assertTrue(self._messages().startswith("wip: last-resort deadline commit"))
        # Session 2: pacing stop before iteration 1, nothing changed, verify still red.
        deadline = int(time.time()) + 60
        r = self._run_loop(None, env={"PHASEKIT_SESSION_DEADLINE": str(deadline)})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self._calls(), 1)  # no model work in session 2
        self.assertEqual(self._git("rev-parse", "HEAD").strip(), head_after_1, "HEAD moved with zero work")
        self.assertEqual(self._messages().count("wip: last-resort"), 1)
        self.assertIn("leaving work uncommitted", r.stdout + r.stderr)
        self.assertIn("Run wrapped up cleanly (deadline pacing).", r.stdout)
        self.assertTrue(os.path.exists(os.path.join(self.repo, "artifacts", "phase-approval.json")))

    def test_a_fallthrough_wip_never_triggers_the_next_sessions_catchup_squash(self) -> None:
        """Review finding (v0.14.2): in squash mode a wip that carried the
        approval artifact was an approval-class record, so the NEXT session's
        loop-start catch-up squash ran the verify gate with no model work and
        burned a breaker attempt. The approval is unstaged from the wip, so
        no catch-up fires and the first verify of session 2 belongs to the
        model's own work."""
        self._write("scripts/phasekit-verify.sh", VERIFY_BAD_FILE, executable=True)
        target = self._git("rev-parse", "--abbrev-ref", "HEAD").strip()
        env = {"PHASEKIT_SQUASH_TARGET": target, "PHASEKIT_WORK_BRANCH": "iter/1-fixture"}
        session1 = (
            "echo w >> src.txt; touch BAD\n"
            "jq -n '{phase: \"phase-2\", suggested_commit_message: \"phase-2: red\"}'"
            " > artifacts/phase-approval.json\n"
            "touch artifacts/wrapup-requested\n"
        )
        r = self._run_loop(session1, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("UNVERIFIED wip commit", r.stdout + r.stderr)
        self.assertEqual(self._git("rev-parse", "--abbrev-ref", "HEAD").strip(), "iter/1-fixture")
        head_files = self._git("show", "--name-only", "--format=", "HEAD").split()
        self.assertNotIn("artifacts/phase-approval.json", head_files, head_files)
        self.assertEqual(self._git("diff", "--cached", "--name-only").strip(), "",
                         "index not clean after the fall-through")
        branch_only = self._git("log", "--format=%s", target + "..HEAD").strip().splitlines()
        self.assertEqual(len(branch_only), 1, branch_only)  # exactly the wip, nothing approval-class
        session2 = (
            'case "$CALL_N" in\n'
            "  2) rm -f BAD; echo fixed >> src.txt;"
            " jq -n '{phase: \"phase-2\", suggested_commit_message: \"phase-2: re-verified\"}'"
            " > artifacts/phase-approval.json ;;\n"
            "  3) jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json ;;\n"
            "esac\n"
        )
        self._prepare_next_session(session2)
        r = self._run_loop(None, env=env)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("has not reached", r.stdout)  # no catch-up squash at session start
        self.assertIn("phase 2: re-verified", self._git("log", target, "--format=%s"))
        self.assertNotIn("wip: last-resort", self._git("log", target, "--format=%s"))

    def test_an_untracked_baton_is_removed_when_the_iteration_concludes(self) -> None:
        """v0.14.4: a previous killed session's baton (promoted into
        session-handoff.json at start) must not outlive an iteration that
        concluded — untracked, it read as uncommitted work to the supervisor."""
        scenario = (
            "jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json\n"
        )
        self._prepare_scenario(scenario)
        # Written AFTER the fixture commit so it is untracked, as a promoted
        # dead-man baton from a killed session would be.
        self._write("artifacts/session-handoff.json", '{"note": "dead-man baton from a killed session"}\n')
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("removed consumed baton session-handoff.json", r.stdout)
        self.assertFalse(os.path.exists(os.path.join(self.repo, "artifacts", "session-handoff.json")))

    def test_a_red_completion_verify_keeps_the_baton_for_orientation(self) -> None:
        """Review finding: a completion record found at session START (before
        any model orientation) whose commit fails verify must NOT have eaten
        the promoted baton — the session would orient from a dirty tree with
        no note. The baton is deleted only once the completion commit landed,
        and the completion commit never carries it."""
        self._write("scripts/phasekit-verify.sh", VERIFY_BAD_FILE, executable=True)
        self._prepare_scenario("echo fixing >> src.txt\n")
        self._write("BAD", "")
        self._write("src.txt", "stranded work\n")
        self._write("artifacts/project-complete.json", '{"suggested_commit_message": "final: done"}\n')
        self._write("artifacts/session-handoff.json", '{"note": "promoted dead-man baton"}\n')
        r = self._run_loop(None, env={"VERIFY_MAX_ATTEMPTS": "1"})
        self.assertIn("Verify FAILED", r.stdout + r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.repo, "artifacts", "session-handoff.json")),
                        "the baton must survive a red completion commit")
        self.assertNotIn("artifacts/session-handoff.json", self._git("ls-files"))

    def test_a_deleted_tracked_baton_rides_the_completion_commit(self) -> None:
        """Re-review finding: a baton the green wrap-up COMMITTED, which the
        next session read and deleted per its own note, must have its
        deletion committed by the completion — the completion-time reset only
        applies to a baton HEAD does not track, else the tree rests dirty."""
        self._write("artifacts/session-handoff.json", '{"note": "committed by a green wrap-up"}\n')
        self._git("add", "-f", "artifacts/session-handoff.json")
        self._git("commit", "-qm", "wrap-up committed its baton")
        scenario = (
            "rm -f artifacts/session-handoff.json\n"
            "jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json\n"
        )
        r = self._run_loop(scenario)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self._git("status", "--porcelain").strip(), "", "tree must rest clean")
        self.assertNotIn("artifacts/session-handoff.json", self._git("ls-files"))

    def test_a_tracked_baton_is_left_alone_at_completion(self) -> None:
        self._write("artifacts/session-handoff.json", '{"note": "committed by a green wrap-up"}\n')
        self._git("add", "-f", "artifacts/session-handoff.json")
        self._git("commit", "-qm", "wrap-up committed its baton")
        scenario = (
            "jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json\n"
        )
        r = self._run_loop(scenario)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("removed consumed baton", r.stdout)
        self.assertTrue(os.path.exists(os.path.join(self.repo, "artifacts", "session-handoff.json")))

    def test_handoff_survives_cleanup_into_next_session(self) -> None:
        # A baton left by a prior session must still exist when the next
        # session's first iteration runs (cleanup_artifacts leaves it alone);
        # the model, not the wrapper, deletes it after orienting.
        self._write("artifacts/session-handoff.json",
                    '{"stopped_at_phase": "phase-3"}\n')
        scenario = (
            "if [ -f artifacts/session-handoff.json ];"
            ' then echo yes > "$STUB_DIR/handoff-seen"; fi\n'
            "rm -f artifacts/session-handoff.json\n"
            "jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json\n"
        )
        r = self._run_loop(scenario)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.exists(os.path.join(self.stub_dir, "handoff-seen")))


class LoopV063FunctionalTest(LoopHarness):
    # --- stranded-artifact recovery ---------------------------------------

    def test_stranded_approval_committed_at_first_boundary(self) -> None:
        """The live 2026-08-11 pathology: a prior session was killed after
        writing phase-approval.json but before its commit; the loop must still
        land the stranded work under the approval's own message.
        Changed for v0.14.5 (message + timing): the stranded approval now
        lands at loop START, before any model turn (boundary recovery), so the
        model's first turn sees a clean tree with the phase landed and moves
        on — the scenario's first call writes the completion instead of the
        second. Same assertions: both messages land, the approval commit
        carries the stranded work."""
        scenario = (
            "jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json\n"
        )
        self._prepare_scenario(scenario)
        # Simulate the guillotine: work + approval on disk, never committed.
        self._write("src.txt", "base\nstranded work\n")
        self._write("artifacts/phase-approval.json",
                    '{"suggested_commit_message": "phase-7: stranded"}\n')
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Stranded phase-approval.json", r.stdout)
        self.assertIn("phase-7: stranded", self._messages())
        self.assertIn("final: done", self._messages())
        committed = self._git("show", "--name-only", "--format=",
                              "HEAD~1")
        self.assertIn("src.txt", committed)

    def test_landed_approval_with_dirty_tree_not_retried(self) -> None:
        # The inverse guard: an approval that DID land (clean in git status)
        # must never drive a commit of later in-flight work, even with a dirty
        # tree at startup — that is exactly the v0.6.0 wrong-message bug.
        self._write("artifacts/phase-approval.json",
                    '{"suggested_commit_message": "OLD PHASE MESSAGE"}\n')
        self._prepare_scenario('echo w >> src.txt\n')  # commits the approval
        self._write("src.txt", "base\nleftover in-flight work\n")
        before = self._messages()
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("Stranded", r.stdout)
        self.assertIn("No expected artifact", r.stdout)
        self.assertEqual(before, self._messages())
        self.assertNotIn("OLD PHASE MESSAGE", self._messages())

    def test_landed_approval_clean_tree_unchanged(self) -> None:
        # Clean tree + committed (stale) approval: no recovery triggers, the
        # run proceeds exactly as before.
        self._write("artifacts/phase-approval.json",
                    '{"suggested_commit_message": "OLD PHASE MESSAGE"}\n')
        scenario = (
            "jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json\n"
        )
        r = self._run_loop(scenario)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("Stranded", r.stdout)
        self.assertEqual(self._calls(), 1)

    def test_stranded_completion_commits_without_claude(self) -> None:
        # A stranded project-complete.json would be deleted by iteration 1's
        # cleanup_artifacts and silently re-done; the startup recovery must
        # land it (verify-gated) with zero claude calls.
        self._write("scripts/phasekit-verify.sh", VERIFY_OK, executable=True)
        self._prepare_scenario('echo ran > "$STUB_DIR/ran"\n')
        self._write("src.txt", "base\nfinished work\n")
        self._write("artifacts/project-complete.json",
                    '{"suggested_commit_message": "final: stranded completion"}\n')
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Stranded project-complete.json", r.stdout)
        self.assertEqual(self._calls(), 0)
        self.assertIn("final: stranded completion", self._messages())
        committed = self._git("show", "--name-only", "--format=", "HEAD")
        self.assertIn("src.txt", committed)
        self.assertIn("artifacts/project-complete.json", committed)

    def test_stranded_completion_verify_failure_reenters_loop(self) -> None:
        # Startup recovery never lowers the bar: if the stranded completion
        # fails verify, no commit is made and the loop runs so the model can
        # fix and re-complete.
        self._write("scripts/phasekit-verify.sh", VERIFY_BAD_FILE, executable=True)
        scenario = (
            "rm -f BAD\n"
            "jq -n '{suggested_commit_message: \"final: fixed\"}'"
            " > artifacts/project-complete.json\n"
        )
        self._prepare_scenario(scenario)
        self._write("BAD", "")
        self._write("artifacts/project-complete.json",
                    '{"suggested_commit_message": "final: stranded red"}\n')
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Stranded project-complete.json", r.stdout)
        self.assertIn("did not pass the commit gates", r.stdout + r.stderr)
        self.assertEqual(self._calls(), 1)
        self.assertIn("final: fixed", self._messages())
        self.assertNotIn("final: stranded red", self._messages())
        self.assertNotIn("BAD", self._git("ls-files"))


class LoopV064FunctionalTest(LoopHarness):
    # --- verify-budget advisory (fail-open) --------------------------------

    ADVISORY = "ADVISORY: verify exceeded its budget"

    TWO_COMMIT_SCENARIO = (
        'case "$CALL_N" in\n'
        "  1) echo w1 >> src.txt\n"
        "     jq -n '{suggested_commit_message: \"phase-2: work\"}'"
        " > artifacts/phase-approval.json ;;\n"
        "  2) echo w2 >> src.txt\n"
        "     jq -n '{suggested_commit_message: \"final: done\"}'"
        " > artifacts/project-complete.json ;;\n"
        "esac\n"
    )

    SLOW_VERIFY = (
        "#!/usr/bin/env bash\nPHASEKIT_VERIFY_CONFIGURED=1\nsleep 2\nexit 0\n"
    )

    def test_advisory_fires_once_after_two_over_budget_runs(self) -> None:
        self._write("scripts/phasekit-verify.sh", self.SLOW_VERIFY, executable=True)
        r = self._run_loop(self.TWO_COMMIT_SCENARIO,
                           env={"PHASEKIT_VERIFY_BUDGET_SECONDS": "1"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual((r.stdout + r.stderr).count(self.ADVISORY), 1)
        self.assertIn("s > 1s", r.stdout)
        # Fail-open: both commits still landed.
        self.assertIn("phase-2: work", self._messages())
        self.assertIn("final: done", self._messages())

    def test_advisory_silent_on_single_over_budget_run(self) -> None:
        self._write("scripts/phasekit-verify.sh", self.SLOW_VERIFY, executable=True)
        scenario = (
            "echo w >> src.txt\n"
            "jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json\n"
        )
        r = self._run_loop(scenario, env={"PHASEKIT_VERIFY_BUDGET_SECONDS": "1"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(self.ADVISORY, r.stdout + r.stderr)

    def test_advisory_silent_under_budget(self) -> None:
        self._write("scripts/phasekit-verify.sh", VERIFY_OK, executable=True)
        r = self._run_loop(self.TWO_COMMIT_SCENARIO)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(self.ADVISORY, r.stdout + r.stderr)

    def test_malformed_budget_falls_back_to_default(self) -> None:
        # A garbage env value must not abort the loop (set -e arithmetic) —
        # it falls back to the 60s default and stays silent on fast verifies.
        self._write("scripts/phasekit-verify.sh", VERIFY_OK, executable=True)
        r = self._run_loop(self.TWO_COMMIT_SCENARIO,
                           env={"PHASEKIT_VERIFY_BUDGET_SECONDS": "brisk"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(self.ADVISORY, r.stdout + r.stderr)
        self.assertIn("final: done", self._messages())


class LoopV065StructuralTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = _core_text()

    def test_transient_family_pins(self) -> None:
        # C1 stage 3B: the two arrays are ctx.TRANSIENT_SIGNALS /
        # ctx.HIDDEN_TRANSIENTS; the hiding is driven through
        # commit.ensure_transients_excluded.
        core = _core()
        from phasekit_core import ctx
        self.assertIn("def unstage_transient_adds", core.core_src("commit."))
        self.assertIn("commit.heal_tracked_transients()", core.core_src("loop._body"))
        family = ctx.TRANSIENT_SIGNALS
        for sig in ("phase-blocked.json", "phase-verify-failed.json",
                    "spec-change.json", "scope-warning.json",
                    "scope-refusal.json", "light-escalation.json"):
            self.assertIn(sig, family)
        # Visible-on-purpose pair must NOT be status-hidden.
        hidden = ctx.HIDDEN_TRANSIENTS
        self.assertNotIn("phase-blocked.json", hidden)
        self.assertNotIn("phase-verify-failed.json", hidden)
        self.assertIn("spec-change.json", hidden)
        root = _scratch_repo(self)
        r = core.call_core("commit.ensure_transients_excluded", cwd=root)
        self.assertEqual(r.returncode, 0, r.stderr)
        exclude = Path(root, ".git", "info", "exclude").read_text().splitlines()
        self.assertIn("artifacts/spec-change.json", exclude)
        self.assertNotIn("artifacts/phase-blocked.json", exclude)
        self.assertNotIn("artifacts/phase-verify-failed.json", exclude)

    def test_both_commit_paths_unstage_transients(self) -> None:
        core = _core()
        commit_fn = core.core_src("commit._commit_from_artifact")
        self.assertIn("stage_landing_tree(", commit_fn)  # v0.18.0: the one staging step
        self.assertIn("unstage_transient_adds()", core.core_src("commit.stage_landing_tree"))
        self.assertIn("commit.unstage_transient_adds()", core.core_src("wrapup.wrapup_commit"))


class LoopV065FunctionalTest(LoopHarness):
    # --- transient-signal family completion --------------------------------

    COMPLETE_SCENARIO = (
        "echo w >> src.txt\n"
        "jq -n '{suggested_commit_message: \"final: done\"}'"
        " > artifacts/project-complete.json\n"
    )

    def _porcelain(self) -> str:
        return self._git("status", "--porcelain")

    def test_spec_change_never_becomes_tracked(self) -> None:
        # The real task-#100 tracking path: iteration 1's commit touches
        # docs/SPEC.md, so the loop writes spec-change.json AFTER that commit;
        # iteration 2's `git add -A` used to sweep it in. It must end the run
        # untracked, still on disk (the orchestrator consumes it), and
        # invisible to git status.
        self._write("docs/SPEC.md", "# Spec\n")
        scenario = (
            'case "$CALL_N" in\n'
            "  1) echo more >> docs/SPEC.md\n"
            "     jq -n '{suggested_commit_message: \"phase-2: spec work\"}'"
            " > artifacts/phase-approval.json ;;\n"
            "  2) echo w2 >> src.txt\n"
            "     jq -n '{suggested_commit_message: \"final: done\"}'"
            " > artifacts/project-complete.json ;;\n"
            "esac\n"
        )
        r = self._run_loop(scenario)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("spec-change.json", r.stdout + r.stderr)  # signal emitted
        self.assertNotIn("artifacts/spec-change.json", self._git("ls-files"))
        self.assertTrue(os.path.exists(
            os.path.join(self.repo, "artifacts", "spec-change.json")))
        self.assertEqual(self._porcelain(), "")

    def test_tracked_then_deleted_transient_heals(self) -> None:
        # The task-#100 stranding itself: a pre-v0.6.5 history tracks
        # spec-change.json; the orchestrator deleted it from disk at session
        # end. The next run must untrack it mechanically (heal commit) and end
        # with a clean tree.
        self._write("artifacts/spec-change.json", '{"spec_changed": true}\n')
        self._prepare_scenario(self.COMPLETE_SCENARIO)  # commits it (legacy)
        os.remove(os.path.join(self.repo, "artifacts", "spec-change.json"))
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("untracking", (r.stdout + r.stderr).lower())
        self.assertNotIn("artifacts/spec-change.json", self._git("ls-files"))
        self.assertIn("untrack transient signal artifacts", self._messages())
        self.assertEqual(self._porcelain(), "")

    def test_tracked_phase_blocked_heals_without_hiding(self) -> None:
        # The no-churn-exempt pair strands hardest (its staged deletion can
        # never satisfy the gate alone). The heal must untrack it, and it must
        # NOT be status-hidden: once back on disk it shows as untracked.
        self._write("artifacts/phase-blocked.json", '{"blocked": true}\n')
        self._prepare_scenario(self.COMPLETE_SCENARIO)  # commits it (legacy)
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("artifacts/phase-blocked.json", self._git("ls-files"))
        self.assertIn("untrack transient signal artifacts", self._messages())
        self.assertEqual(self._porcelain(), "")
        # Visible-on-purpose: a fresh blocker is not excluded from status.
        self._write("artifacts/phase-blocked.json", '{"blocked": true}\n')
        self.assertIn("phase-blocked.json", self._porcelain())

    def test_leftover_scope_warning_not_committed(self) -> None:
        # A scope-warning.json left on disk from a prior session: add -A must
        # not sweep it into the next commit, and it must not dirty the tree.
        self._write("artifacts/scope-warning.json",
                    '{"scope_warning": true, "files": ["scripts/x.sh"]}\n')
        r = self._run_loop(self.COMPLETE_SCENARIO)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("final: done", self._messages())
        self.assertNotIn("artifacts/scope-warning.json", self._git("ls-files"))
        self.assertEqual(self._porcelain(), "")

    def test_heal_rides_with_stranded_recovery_when_index_dirty(self) -> None:
        # Tracked transient + stranded completion: the heal must not create a
        # commit that sweeps in unrelated staged work; the untracking rides
        # with the stranded-recovery commit instead.
        self._write("artifacts/light-escalation.json", '{"light_escalation": true}\n')
        self._prepare_scenario('echo ran > "$STUB_DIR/ran"\n')  # commits it (legacy)
        os.remove(os.path.join(self.repo, "artifacts", "light-escalation.json"))
        self._write("src.txt", "base\nfinished work\n")
        self._git("add", "src.txt")  # unrelated work already staged
        self._write("artifacts/project-complete.json",
                    '{"suggested_commit_message": "final: stranded completion"}\n')
        r = self._run_loop(None)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self._calls(), 0)
        self.assertIn("final: stranded completion", self._messages())
        # No separate heal commit: the untracking landed inside the recovery
        # commit, and unrelated staged work was never swept into a heal commit.
        self.assertNotIn("untrack transient signal artifacts", self._messages())
        self.assertNotIn("artifacts/light-escalation.json", self._git("ls-files"))
        self.assertEqual(self._porcelain(), "")


if __name__ == "__main__":
    unittest.main()
