#!/usr/bin/env python3
"""The require-verdict Stop hook is RETIRED (C1 stage 3; design §1.1, §4.2).

The hook answered foundry-orchestrator runs 288/289/290 (2026-08-16): three
sessions did real, green work, ended their own turn while background work
still ran, wrote no verdict, and the loop exited 1 over a dirty tree. Its
invariant — SILENCE IS NOT AN ALLOWED OUTCOME — stays; its mechanism moved:

  * the verdict is the turn's STRUCTURED OUTPUT (run-phase.sh --json-schema),
    reconciled with the artifact on disk (design §4.2 cases 1-3);
  * a turn that ends with neither, on a dirty tree, gets ONE re-ask by
    --resume in the same conversation whose prompt names the state-changing
    moves the hook's message named (background work is dead; phase-update is
    almost always right; phase-blocked is the honest exit), then exit 1 as
    before (case 4).

So this module now pins the retirement (the hook is unwired everywhere, the
file is a no-op, the counter and the limit are declared retired in the
contract and gone from the loop's transient family) and the case-4 behaviour
that replaces it. Mapping from the 29 tests of the hook (395cd98):

  HappyPath (4), InertOutsideTheLoop (5)   -> TheFileIsANoOp (always exit 0,
                                              never a counter, never a line)
  Blocking (7), StaleArtifacts... (3)      -> TheFileIsANoOp (the block cases
                                              now allow) + SilenceIsTheReask
                                              (the moves the block named)
  WiringTest.test_hook_parses/executable   -> kept (the file still ships)
  WiringTest registration (3)              -> Unwired (template, own settings,
                                              plugin, capabilities, probe)
  WiringTest vocabulary/transient/cleanup  -> TheContractDeclaresTheRetirement
  WiringTest prompt teaches the correction -> kept

Run from the repo root: `python3 -m unittest tests.test_require_verdict_hook`
"""

import inspect
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
import _suite_tmp  # noqa: F401  (every test under its own TMPDIR; tests/_suite_tmp.py)
from _layout import hook_argv

try:
    from test_run_until_done_v060 import LoopHarness, VERIFY_OK
except ImportError:  # pragma: no cover
    from tests.test_run_until_done_v060 import LoopHarness, VERIFY_OK

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK = REPO_ROOT / ".claude" / "hooks" / "require-verdict.sh"
SETTINGS_TEMPLATE = REPO_ROOT / "templates" / "settings.template.json"
MANIFEST = REPO_ROOT / "contracts" / "interface.json"
sys.path.insert(0, str(REPO_ROOT))
from phasekit_core import ctx, hooks, loop, prompt  # noqa: E402

VERDICTS = " ".join(ctx.VERDICT_ARTIFACTS)
RETIRED = "v1.0.0 (C1, design 1.1)"


class TheFileIsANoOp(unittest.TestCase):
    """Unwired, the file still ships (a project whose own settings name it is
    never blocked and never errors): exit 0, silent, no counter — whatever the
    loop's environment and whatever the artifacts say."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pk-verdict-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.artifacts = self.tmp / "artifacts"
        self.artifacts.mkdir()
        self.marker = self.tmp / "iter-marker"
        self.marker.touch()

    def run_hook(self, **overrides):
        env = dict(os.environ, PHASEKIT_VERDICT_ARTIFACTS=VERDICTS, PHASEKIT_ARTIFACTS_DIR=str(self.artifacts),
                   PHASEKIT_ITER_MARKER=str(self.marker))
        for k, v in overrides.items():
            if v is None:
                env.pop(k, None)
            else:
                env[k] = v
        return subprocess.run(hook_argv(HOOK), input=json.dumps({"session_id": "x", "hook_event_name": "Stop"}),
                              capture_output=True, text=True, env=env, timeout=30)

    def test_no_verdict_no_longer_blocks_the_stop(self):
        for _ in range(3):
            r = self.run_hook()
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stderr, "")
        self.assertFalse((self.artifacts / ".stop-hook-blocks").exists())

    def test_the_retired_limit_changes_nothing(self):
        for limit in ("0", "1", "lots"):
            with self.subTest(limit=limit):
                self.assertEqual(self.run_hook(PHASEKIT_STOP_BLOCK_LIMIT=limit).returncode, 0)

    def test_a_stale_or_a_fresh_artifact_changes_nothing(self):
        for fresh in (False, True):
            p = self.artifacts / "phase-approval.json"
            p.write_text('{"ok": true}\n')
            t = time.time() + (5 if fresh else -60)
            os.utime(p, (t, t))
            self.assertEqual(self.run_hook().returncode, 0)

    def test_outside_the_loop_too(self):
        for var in ("PHASEKIT_VERDICT_ARTIFACTS", "PHASEKIT_ARTIFACTS_DIR", "PHASEKIT_ITER_MARKER"):
            with self.subTest(unset=var):
                self.assertEqual(self.run_hook(**{var: None}).returncode, 0)

    def test_hook_parses(self):
        r = subprocess.run(["bash", "-n", str(HOOK)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_hook_is_executable(self):
        self.assertTrue(os.access(HOOK, os.X_OK), "hooks must ship executable")

    def test_the_file_says_it_is_retired_and_restates_no_vocabulary(self):
        text = HOOK.read_text(encoding="utf-8")
        self.assertIn("RETIRED (C1 stage 3", text)
        for name in ("project-complete.json", "scope-refusal.json", "light-escalation.json"):
            self.assertNotIn(name, text)


class Unwired(unittest.TestCase):
    def test_no_settings_template_wires_a_stop_hook(self):
        settings = json.loads(SETTINGS_TEMPLATE.read_text(encoding="utf-8"))
        self.assertNotIn("Stop", settings["hooks"])
        self.assertNotIn("require-verdict", SETTINGS_TEMPLATE.read_text(encoding="utf-8"))

    def test_the_scaffolds_own_settings_match_the_template(self):
        own = (REPO_ROOT / ".claude" / "settings.json").read_bytes()
        self.assertEqual(own, SETTINGS_TEMPLATE.read_bytes())

    def test_the_plugin_wires_no_stop_hook_and_dispatches_the_name_to_nothing(self):
        plug = json.loads((REPO_ROOT / "plugin" / "hooks" / "hooks.json").read_text())["hooks"]
        self.assertNotIn("Stop", plug)
        self.assertNotIn("require-verdict", json.dumps(plug))
        self.assertIn("require-verdict", hooks.RETIRED_HOOKS)
        self.assertNotIn("require-verdict", hooks.HOOK_NAMES)
        p = Path(tempfile.mkdtemp(prefix="pk-verdict-disp-"))
        self.addCleanup(shutil.rmtree, p, True)
        (p / ".phasekit-version").write_text("v0.19.0\n")
        r = subprocess.run(["bash", str(REPO_ROOT / "plugin" / "hooks" / "run-hook.sh"), "require-verdict"],
                           input="{}", capture_output=True, text=True, cwd=str(p), timeout=30,
                           env=dict(os.environ, CLAUDE_PROJECT_DIR=str(p), PHASEKIT_ARTIFACTS_DIR=str(p),
                                    PHASEKIT_ITER_MARKER=str(p / "m"), PHASEKIT_VERDICT_ARTIFACTS=VERDICTS))
        self.assertEqual((r.returncode, r.stderr), (0, ""))

    def test_the_guard_probe_no_longer_requires_it(self):
        self.assertNotIn("Stop", [ev for ev, _ in hooks.PROBE_WIRING])
        self.assertNotIn("require-verdict", (REPO_ROOT / "scripts" / "run-phase.sh").read_text())

    def test_capabilities_mark_it_retired(self):
        caps = (REPO_ROOT / "capabilities" / "project-capabilities.yaml").read_text(encoding="utf-8")
        entry = caps.split("  require-verdict:\n", 1)[1].split("\n\n", 1)[0]
        self.assertIn("RETIRED (C1 stage 3", entry)

    def test_the_prompt_teaches_the_correction_before_the_loop_has_to(self):
        text = (REPO_ROOT / "CONTINUE_PROMPT.txt").read_text(encoding="utf-8")
        self.assertIn("BACKGROUND WORK DIES WITH YOUR TURN", text)
        self.assertIn("phase-update.json", text)


class TheContractDeclaresTheRetirement(unittest.TestCase):
    def setUp(self):
        self.m = json.loads(MANIFEST.read_text())

    def test_the_three_entries_are_declared_retired_with_the_version(self):
        env = {e["name"]: e for e in self.m["env"]}
        art = {a["name"]: a for a in self.m["artifacts"]}
        for entry in (env["PHASEKIT_STOP_BLOCK_LIMIT"], art[".stop-hook-blocks"],
                      self.m["exit_codes"][".claude/hooks/require-verdict.sh"]):
            with self.subTest(entry=entry.get("name", "exit codes")):
                self.assertTrue(entry.get("retired", "").startswith(RETIRED), entry)

    def test_the_counter_left_the_transient_family_and_cleanup_still_removes_a_leftover(self):
        self.assertNotIn(".stop-hook-blocks", ctx.TRANSIENT_SIGNALS)
        self.assertNotIn(".stop-hook-blocks", ctx.HIDDEN_TRANSIENTS)
        self.assertIn('S.art(".stop-hook-blocks")', inspect.getsource(loop.cleanup_artifacts))

    def test_the_loop_still_names_the_verdict_set(self):
        # was test_vocabulary_matches_the_loop: the set is ctx's, exported
        # under the name the contract declares (design 4.2 keeps it).
        self.assertEqual(VERDICTS.split(), list(ctx.VERDICT_ARTIFACTS))
        self.assertIn('os.environ["PHASEKIT_VERDICT_ARTIFACTS"] = " ".join(VERDICT_ARTIFACTS)',
                      inspect.getsource(loop))


class SilenceIsTheReask(LoopHarness):
    """Design §4.2 case 4, replayed on the incident's shape: real work in the
    tree, a turn that ends with neither the artifact nor the structured
    verdict."""

    def setUp(self):
        super().setUp()
        self._write("scripts/phasekit-verify.sh", VERIFY_OK, executable=True)

    def test_the_reask_names_the_moves_the_hook_named(self):
        text = prompt.VERDICT_REASK_PROMPT
        self.assertIn("already dead. Do not wait for it", text)      # background work died with the turn
        self.assertIn("artifacts/phase-update.json", text)            # the move all three sessions had
        self.assertIn("Almost always right", text)
        self.assertIn("artifacts/phase-blocked.json", text)           # the honest exit

    def test_one_reask_by_resume_and_its_update_lands(self):
        scenario = ('echo "work $CALL_N" >> src.txt\n'
                    'if [ "$CALL_N" = 2 ]; then jq -n \'{suggested_commit_message: "phase-1: step"}\' '
                    '> artifacts/phase-update.json; fi\n')
        r = self._run_loop(scenario, env={"MAX_ITERATIONS": "1"})
        out = r.stdout + r.stderr
        self.assertEqual(self._calls(), 2, out)
        self.assertIn("mode=continue", self._stub_log()[1], "the re-ask resumes the run's conversation")
        self.assertIn("already dead. Do not wait for it", self._prompt(2))
        self.assertIn("phase-1: step", self._messages(), out)

    def test_silence_twice_is_exit_1_as_before(self):
        r = self._run_loop('echo "work $CALL_N" >> src.txt\n', env={"MAX_ITERATIONS": "1"})
        self.assertEqual(self._calls(), 2)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
