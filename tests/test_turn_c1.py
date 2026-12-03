#!/usr/bin/env python3
"""C1 stage 2 (design §4, §8 "new tests"): the turn.

- the verdict reconciliation's four cases (design §4.2), black-box through
  the loop with the stub run-phase.sh (the matrix's harness contract: ONE
  positional argument; the structured output reaches the loop through
  PHASEKIT_VERDICT_OUT, which the real run-phase.sh fills);
- the `phasekit land` round trip (design §4.3): a model-side call inside the
  turn is served by the loop process, the gate runs once, and the landing's
  own gate is a memo hit on the same tree;
- run-phase.sh asks the CLI for the verdict (--json-schema, the engine's
  schema), hands it the rules as a file (--append-system-prompt-file, the
  same bytes every turn), captures the result event's structured_output, and
  refuses loudly when the CLI does not know a flag;
- the pacing rule that decides continue-after-landing.

Run from the repo root: `python3 -m unittest tests.test_turn_c1`
"""

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import _suite_tmp  # noqa: F401  (every test under its own TMPDIR; tests/_suite_tmp.py)

try:
    from test_run_until_done_v060 import LoopHarness, VERIFY_OK
except ImportError:  # pragma: no cover
    from tests.test_run_until_done_v060 import LoopHarness, VERIFY_OK

REPO_ROOT = Path(__file__).resolve().parent.parent
RUN_PHASE = REPO_ROOT / "scripts" / "run-phase.sh"
SCHEMA = REPO_ROOT / "phasekit_core" / "verdict-schema.json"

APPROVAL = {"phase": "phase-1", "approved": True, "summary": "did it",
            "suggested_commit_message": "phase-1: the thing"}
# The structured output as the CLI's result event carries it.
OUT_APPROVAL = {"verdict": "phase-approval", "artifact": APPROVAL}

COUNTING_VERIFY = ("#!/usr/bin/env bash\nPHASEKIT_VERIFY_CONFIGURED=1\n"
                   'echo run >> "$STUB_DIR/gate-runs"\nexit 0\n')


def _sq(obj):
    return json.dumps(obj).replace("'", "'\\''")


class Reconciliation(LoopHarness):
    """Design §4.2, the four cases."""

    def setUp(self):
        super().setUp()
        self._write("scripts/phasekit-verify.sh", VERIFY_OK, executable=True)

    def _scenario(self, artifact=None, output=None, work=True):
        lines = []
        if work:
            lines.append('echo "work $CALL_N" >> src.txt')
        if artifact is not None:
            lines.append("printf '%%s\\n' '%s' > artifacts/phase-approval.json" % _sq(artifact))
        if output is not None:
            lines.append('[ -n "${PHASEKIT_VERDICT_OUT:-}" ] && printf \'%%s\\n\' \'%s\' > "$PHASEKIT_VERDICT_OUT"' % _sq(output))
        return "\n".join(lines) + "\n"

    def test_the_loop_names_the_schema_and_the_output_file_to_the_turn(self):
        r = self._run_loop('env | grep -E "^PHASEKIT_(VERDICT_SCHEMA|VERDICT_OUT|LAND_DIR)=" > "$STUB_DIR/env"\n',
                           env={"MAX_ITERATIONS": "1"})
        env = dict(l.split("=", 1) for l in Path(self.stub_dir, "env").read_text().splitlines())
        self.assertTrue(env["PHASEKIT_VERDICT_SCHEMA"].endswith("phasekit_core/verdict-schema.json"), env)
        self.assertTrue(os.path.isfile(env["PHASEKIT_VERDICT_SCHEMA"]), r.stdout + r.stderr)
        self.assertTrue(env["PHASEKIT_VERDICT_OUT"].endswith("artifacts/logs/.turn-verdict.json"), env)
        self.assertTrue(env["PHASEKIT_LAND_DIR"].endswith("artifacts/logs/land"), env)

    def test_case1_artifact_and_output_agree(self):
        r = self._run_loop(self._scenario(APPROVAL, OUT_APPROVAL), env={"MAX_ITERATIONS": "1"})
        out = r.stdout + r.stderr
        self.assertIn("the thing", self._messages(), out)
        self.assertNotIn("wrote artifacts/phase-approval.json from it", out)
        self.assertEqual(self._calls(), 1)

    def test_case2_artifact_only_is_todays_behaviour(self):
        r = self._run_loop(self._scenario(APPROVAL, None), env={"MAX_ITERATIONS": "1"})
        out = r.stdout + r.stderr
        self.assertIn("the thing", self._messages(), out)
        self.assertEqual(self._calls(), 1)

    def test_case3_output_only_materialises_the_artifact_and_lands_it(self):
        r = self._run_loop(self._scenario(None, OUT_APPROVAL), env={"MAX_ITERATIONS": "1"})
        out = r.stdout + r.stderr
        self.assertIn("wrote artifacts/phase-approval.json from it", out)
        self.assertNotIn("re-asking once", out)
        self.assertEqual(self._calls(), 1, "no re-ask: the output was the verdict")
        self.assertIn("the thing", self._messages(), out)
        landed = json.loads(self._git("show", "HEAD:artifacts/phase-approval.json"))
        self.assertEqual(landed["phase"], "phase-1")

    def test_case4_neither_reasks_once_by_resume_then_exits_1(self):
        r = self._run_loop(self._scenario(None, None), env={"MAX_ITERATIONS": "1"})
        out = r.stdout + r.stderr
        self.assertIn("re-asking once, in the same conversation, for the verdict", out)
        self.assertEqual(self._calls(), 2)
        log = self._stub_log()
        self.assertIn("mode=continue", log[1], "the re-ask resumes the run's conversation")
        self.assertEqual(r.returncode, 1, out)

    def test_case4_the_reask_answered_by_output_alone_lands(self):
        scenario = ('echo "work $CALL_N" >> src.txt\n'
                    'if [ "$CALL_N" = 2 ]; then printf \'%%s\\n\' \'%s\' > "$PHASEKIT_VERDICT_OUT"; fi\n'
                    % _sq(OUT_APPROVAL))
        r = self._run_loop(scenario, env={"MAX_ITERATIONS": "1"})
        out = r.stdout + r.stderr
        self.assertEqual(self._calls(), 2, out)
        self.assertIn("wrote artifacts/phase-approval.json from it", out)
        self.assertIn("the thing", self._messages(), out)

    def test_an_invalid_output_counts_as_none(self):
        bad = {"verdict": "phase-approval", "artifact": {"summary": "no phase"}}
        r = self._run_loop(self._scenario(None, bad), env={"MAX_ITERATIONS": "1"})
        out = r.stdout + r.stderr
        self.assertNotIn("wrote artifacts/phase-approval.json from it", out)
        self.assertIn("re-asking once", out)

    def test_a_loop_owned_kind_is_never_materialised(self):
        bad = {"verdict": "scope-refusal", "artifact": {"scope_refused": True}}
        r = self._run_loop(self._scenario(None, bad), env={"MAX_ITERATIONS": "1"})
        self.assertFalse(os.path.exists(os.path.join(self.repo, "artifacts", "scope-refusal.json")))
        self.assertIn("re-asking once", r.stdout + r.stderr)


class LandRoundTrip(LoopHarness):
    """Design §4.3: `phasekit land` inside the turn is served by the loop."""

    def setUp(self):
        super().setUp()
        self._write("scripts/phasekit-verify.sh", COUNTING_VERIFY, executable=True)

    def _land_call(self):
        # The turn's `phasekit land`: the engine's run-until-done.sh re-entry
        # (phasekit.sh routes `land` there when PHASEKIT_LAND_DIR is set).
        return ('loop="${PHASEKIT_CONTRACT%/contracts/interface.json}/scripts/run-until-done.sh"\n'
                'bash "$loop" land > "$STUB_DIR/land.out" 2>&1; echo "rc=$?" >> "$STUB_DIR/land.out"\n')

    def test_a_green_land_is_served_by_the_loop_and_reused_by_the_landing(self):
        scenario = ('echo work >> src.txt\n'
                    "printf '%%s\\n' '%s' > artifacts/phase-approval.json\n" % _sq(APPROVAL)
                    + self._land_call())
        r = self._run_loop(scenario, env={"MAX_ITERATIONS": "1"})
        out = r.stdout + r.stderr
        land = Path(self.stub_dir, "land.out").read_text()
        self.assertIn("rc=0", land, land + out)
        self.assertIn("phasekit land: GREEN", land)
        self.assertIn("the thing", self._messages(), out)
        runs = Path(self.stub_dir, "gate-runs").read_text().split()
        self.assertEqual(len(runs), 1, "one gate run per landing: the land call's\n" + out)
        self.assertIn("reusing the green verdict recorded for this exact tree", out)

    def test_a_red_land_spends_a_breaker_attempt_and_says_red(self):
        self._write("scripts/phasekit-verify.sh",
                    "#!/usr/bin/env bash\nPHASEKIT_VERIFY_CONFIGURED=1\n"
                    'echo run >> "$STUB_DIR/gate-runs"\necho "the failure"\nexit 1\n', executable=True)
        scenario = ('echo work >> src.txt\n' + self._land_call()
                    + "cp artifacts/phase-verify-failed.json \"$STUB_DIR/vf.json\" 2>/dev/null || true\n"
                    + "jq -n '{suggested_commit_message: \"wip\"}' > artifacts/phase-update.json\n")
        r = self._run_loop(scenario, env={"MAX_ITERATIONS": "1"})
        land = Path(self.stub_dir, "land.out").read_text()
        self.assertIn("rc=1", land, land + r.stdout + r.stderr)
        self.assertIn("phasekit land: RED", land)
        self.assertIn("the failure", land)
        vf = json.loads(Path(self.stub_dir, "vf.json").read_text())
        self.assertEqual(vf["attempts"], 1)

    def test_outside_a_turn_land_is_refused(self):
        loop = os.path.join(self.repo, "scripts", "run-until-done.sh")
        env = {k: v for k, v in os.environ.items() if k != "PHASEKIT_LAND_DIR"}
        env = self.layout.env(env)
        cmd = self.layout.loop_cmd() + ["land"]
        r = subprocess.run(cmd, cwd=self.repo, env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("not inside a loop turn", r.stderr)
        del loop


FAKE_CLAUDE = r"""#!/usr/bin/env bash
out="${FAKE_ARGV:?}"
: > "$out"
for a in "$@"; do printf '%s\0' "$a" >> "$out"; done
if [[ -n "${FAKE_UNKNOWN:-}" ]]; then echo "error: unknown option '$FAKE_UNKNOWN'" >&2; exit 1; fi
echo '{"type":"system","subtype":"init","session_id":"11111111-2222-3333-4444-555555555555"}'
echo '{"type":"result","subtype":"success","is_error":false,"structured_output":{"verdict":"phase-blocked","artifact":{"reason":"r"}}}'
exit 0
"""


class RunPhaseFlags(unittest.TestCase):
    """The real run-phase.sh with a fake `claude` (vendored scratch project)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pk-turn-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        proj = self.tmp / "proj"
        (proj / "scripts").mkdir(parents=True)
        (proj / "artifacts" / "logs").mkdir(parents=True)
        shutil.copy2(RUN_PHASE, proj / "scripts" / "run-phase.sh")
        subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
        self.proj = proj
        self.bin = self.tmp / "bin"
        self.bin.mkdir()
        (self.bin / "claude").write_text(FAKE_CLAUDE)
        os.chmod(self.bin / "claude", 0o755)
        self.argv_file = self.tmp / "argv"
        self.prompt = self.tmp / "prompt.txt"
        self.prompt.write_text("orientation\n=== OPERATING RULES\nrule one\n")

    def run_phase(self, **extra):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PHASEKIT_", "CLAUDE_"))}
        env.update({"PATH": str(self.bin) + os.pathsep + os.environ["PATH"], "FAKE_ARGV": str(self.argv_file)})
        env.update(extra)
        r = subprocess.run(["bash", str(self.proj / "scripts" / "run-phase.sh"), str(self.prompt)],
                           cwd=str(self.proj), capture_output=True, text=True, env=env, timeout=120)
        argv = [a.decode() for a in self.argv_file.read_bytes().split(b"\0")[:-1]] if self.argv_file.exists() else []
        return r, argv

    def test_the_schema_is_asked_for_and_the_output_captured(self):
        vout = self.proj / "artifacts" / "logs" / ".turn-verdict.json"
        r, argv = self.run_phase(PHASEKIT_VERDICT_SCHEMA=str(SCHEMA), PHASEKIT_VERDICT_OUT=str(vout))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        schema = json.loads(argv[argv.index("--json-schema") + 1])
        self.assertEqual(schema, json.loads(SCHEMA.read_text()))
        self.assertEqual(json.loads(vout.read_text()), {"verdict": "phase-blocked", "artifact": {"reason": "r"}})

    def test_no_schema_without_the_loop(self):
        r, argv = self.run_phase()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("--json-schema", argv)

    def test_the_schema_is_an_object_at_the_top_level(self):
        """The API refuses oneOf/anyOf/allOf at a tool schema's top level
        (claude 2.1.319, 2026-12-03); the loop checks each shape."""
        schema = json.loads(SCHEMA.read_text())
        self.assertEqual(schema["type"], "object")
        for k in ("oneOf", "anyOf", "allOf"):
            self.assertNotIn(k, schema)
        # C1 stage 3 (design 4.4 b): only what the model writes; the two
        # loop-written kinds left the schema.
        self.assertEqual(sorted(schema["properties"]["verdict"]["enum"]),
                         sorted(["phase-approval", "phase-update", "project-complete", "phase-blocked"]))

    def test_an_unreadable_schema_refuses_the_turn(self):
        r, argv = self.run_phase(PHASEKIT_VERDICT_SCHEMA=str(self.tmp / "nope.json"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSING the turn — the verdict schema", r.stderr)
        self.assertEqual(argv, [], "claude never started")

    def test_a_cli_without_the_flag_fails_loudly(self):
        r, _ = self.run_phase(PHASEKIT_VERDICT_SCHEMA=str(SCHEMA), FAKE_UNKNOWN="--json-schema")
        self.assertEqual(r.returncode, 1)
        self.assertIn("does not accept --json-schema", r.stderr)

    def test_the_rules_file_is_byte_stable_across_turns(self):
        r, argv = self.run_phase()
        f = Path(argv[argv.index("--append-system-prompt-file") + 1])
        self.assertEqual(f.read_text(), "rule one\n")
        m1 = f.stat().st_mtime_ns
        r, argv = self.run_phase(CLAUDE_MODE="continue")
        self.assertEqual(f.stat().st_mtime_ns, m1, "rewritten only when its bytes change")


class Pacing(unittest.TestCase):
    """Continue-after-landing (design §2): the next phase starts in the same
    process only while remaining > max(floor, 1.2 x avg pass, ledger P90)."""

    def test_the_threshold(self):
        sys.path.insert(0, str(REPO_ROOT))
        from phasekit_core import loop
        self.assertEqual(loop.pacing_threshold(180, 0, 0, ""), 180)
        self.assertEqual(loop.pacing_threshold(180, 1000, 2, ""), 600)
        self.assertEqual(loop.pacing_threshold(180, 1000, 2, "900"), 900)
        self.assertEqual(loop.pacing_threshold(180, 100, 1, "900"), 900)
        self.assertEqual(loop.pacing_threshold(180, 100, 1, ""), 180)
        # the ledger never seeds the first pass: a session is dispatched to work
        self.assertEqual(loop.pacing_threshold(180, 0, 0, "900"), 180)


PUSH_CREDENTIALS = ("GH_TOKEN", "GITHUB_TOKEN", "SSH_AUTH_SOCK")
# Obviously fake placeholders: a test never carries a real credential.
FAKE_CREDENTIALS = {"GH_TOKEN": "fake-gh-token-placeholder", "GITHUB_TOKEN": "fake-github-token-placeholder",
                    "SSH_AUTH_SOCK": "/nonexistent/fake-agent.sock"}
# Which of the names the process has — presence only, never a value.
NAMES_PROBE = ('for n in GH_TOKEN GITHUB_TOKEN SSH_AUTH_SOCK; do '
               '[ -n "$(printenv "$n")" ] && echo "$n"; done > "%s"\n')


class PushCredentialScrub(unittest.TestCase):
    """C1 stage 3 (design 5 the push backstop, 8 "env scrub"): the model's
    shell has none of the three push credentials while the loop keeps them for
    its own push (auto_push_if_enabled)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pk-scrub-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_claude_is_started_without_them(self):
        proj = self.tmp / "proj"
        (proj / "scripts").mkdir(parents=True)
        (proj / "artifacts" / "logs").mkdir(parents=True)
        shutil.copy2(RUN_PHASE, proj / "scripts" / "run-phase.sh")
        subprocess.run(["git", "-C", str(proj), "init", "-q"], check=True)
        bindir = self.tmp / "bin"
        bindir.mkdir()
        seen = self.tmp / "claude-sees"
        (bindir / "claude").write_text("#!/usr/bin/env bash\n" + NAMES_PROBE % seen + "exit 0\n")
        os.chmod(bindir / "claude", 0o755)
        prompt = self.tmp / "prompt.txt"
        prompt.write_text("orientation\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("PHASEKIT_", "CLAUDE_"))}
        env.update(FAKE_CREDENTIALS, PATH=str(bindir) + os.pathsep + os.environ["PATH"])
        r = subprocess.run(["bash", str(proj / "scripts" / "run-phase.sh"), str(prompt)], cwd=str(proj),
                           capture_output=True, text=True, env=env, timeout=120)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(seen.exists(), "the fake claude never ran")
        self.assertEqual(seen.read_text().split(), [], "a push credential reached the model's process")

    def test_the_one_scrub_precedes_every_claude_start_in_run_phase(self):
        lines = RUN_PHASE.read_text().splitlines()
        scrub = [i for i, ln in enumerate(lines) if ln.strip() == "unset GH_TOKEN GITHUB_TOKEN SSH_AUTH_SOCK"]
        self.assertEqual(len(scrub), 1, "one place, and only one")
        starts = [i for i, ln in enumerate(lines)
                  if re.search(r"(^\s*|\$\(|exec )claude [-\"]", ln) and not ln.lstrip().startswith("#")]
        self.assertEqual(len(starts), 3, [lines[i] for i in starts])     # the probe, --version, the turn
        self.assertTrue(starts)
        self.assertLess(scrub[0], min(starts), [lines[i] for i in starts])


class TheLoopKeepsThePushCredentials(LoopHarness):
    def test_the_loop_hands_them_to_the_turn_boundary_and_keeps_them(self):
        # The stub run-phase.sh is the loop's child: what it sees is what the
        # loop holds (its auto_push_if_enabled reads the same environment).
        self._write("scripts/phasekit-verify.sh", VERIFY_OK, executable=True)
        seen = os.path.join(self.stub_dir, "loop-holds")
        r = self._run_loop(NAMES_PROBE % seen, env=dict(FAKE_CREDENTIALS, MAX_ITERATIONS="1"))
        self.assertEqual(sorted(Path(seen).read_text().split()), sorted(PUSH_CREDENTIALS), r.stdout + r.stderr)
        self.assertNotIn("fake-gh-token-placeholder", r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
