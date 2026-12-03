#!/usr/bin/env python3
"""Tests for the wrapup-nudge PostToolUse hook (deadline post-mortem class (a)).

The incident being replayed: xmeo-v3 runs 388/390 (2026-08-21). The
supervisor's wrap-up timer fired at T-minus-300s and touched the sentinel —
and the session never saw it, because the loop polls the sentinel only
BETWEEN iterations and one model turn spanned the whole remaining deadline.
The wrapper's own diagnostic: "the wrap-up sentinel was never observed: one
iteration spanned the deadline." The session was killed mid-sentence with
real, uncommitted work.

The hook is the mid-turn seam: PostToolUse fires after every tool call, and
exit 2 surfaces stderr to the model while the turn continues. Properties:
  (a) cheap and silent when no sentinel exists (the overwhelming case)
  (b) once per iteration — marker file, `-nt` freshness against the loop's
      own iteration marker, cleared by the loop at iteration start
  (c) inert outside the loop, fail-open on anything unreadable

Run from the repo root: `python3 -m unittest tests.test_wrapup_nudge_hook`
"""

import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
import _suite_tmp  # noqa: F401  (every test under its own TMPDIR; tests/_suite_tmp.py)
from _layout import hook_argv

REPO_ROOT = Path(__file__).resolve().parent.parent
HOOK = REPO_ROOT / ".claude" / "hooks" / "wrapup-nudge.sh"
LOOP_SCRIPT = REPO_ROOT / "scripts" / "run-until-done.sh"
SETTINGS_TEMPLATE = REPO_ROOT / "templates" / "settings.template.json"
SETTINGS_LOCAL = REPO_ROOT / ".claude" / "settings.json"

NUDGE = 2  # exit code whose stderr PostToolUse surfaces to the model
QUIET = 0


def _core():
    """C1 stage 3B: the ported loop's bridge (tests/_core_bridge.py)."""
    import sys
    sys.path.insert(0, str(Path(__file__).resolve().parent))
    import _core_bridge
    return _core_bridge


def _cleanup_artifacts(test, *names):
    """Run the ported loop.cleanup_artifacts over a scratch repo holding the
    named artifacts (paths under artifacts/); returns the repo root."""
    root = Path(tempfile.mkdtemp(prefix="pk-nudge-cleanup-"))
    test.addCleanup(shutil.rmtree, root, True)
    (root / "artifacts" / "logs").mkdir(parents=True)
    for args in (("init", "-q", "-b", "main"), ("config", "user.email", "t@t"),
                 ("config", "user.name", "t"), ("commit", "-q", "--allow-empty", "-m", "i")):
        subprocess.run(["git", "-C", str(root), *args], check=True, capture_output=True)
    for n in names:
        (root / "artifacts" / n).write_text("1\n")
    r = _core().call_core("loop.cleanup_artifacts", cwd=root)
    test.assertEqual(r.returncode, 0, r.stderr)
    return root


def _assert_cleanup_at_iteration_start(test):
    """The loop runs cleanup_artifacts at every iteration's start, before the
    iteration marker the hooks compare against is re-stamped."""
    body = _core().core_src("loop._body")
    start = body.index('out("=== Iteration %d ===" % iteration)')
    clean = body.index("cleanup_artifacts()", start)
    test.assertLess(clean, body.index("os.utime(S.ITER_START_MARKER, None)", start))
    test.assertLess(clean - start, 200)


class HookFixture(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pk-nudge-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.artifacts = self.tmp / "artifacts"
        self.artifacts.mkdir()
        self.iter_marker = self.tmp / "iter-marker"
        self.iter_marker.touch()
        self.sentinel = self.artifacts / "wrapup-requested"

    def env(self, **overrides):
        env = dict(os.environ)
        env.update({
            "PHASEKIT_ARTIFACTS_DIR": str(self.artifacts),
            "PHASEKIT_ITER_MARKER": str(self.iter_marker),
            # v0.28.0: no clock unless a test sets a deadline (the suite may
            # itself run inside a timed phasekit session).
            "PHASEKIT_SESSION_DEADLINE": None,
            "PHASEKIT_TAKE_CONTROL_SECONDS": None,
            "PHASEKIT_BUILDER_TAKE_CONTROL_SECONDS": None,
            "PHASEKIT_ITERATION_MODE": None,
        })
        env.update(overrides)
        for key, value in list(env.items()):
            if value is None:
                env.pop(key)
        return env

    def run_hook(self, **overrides):
        return subprocess.run(
            hook_argv(HOOK),
            input="{}",
            capture_output=True,
            text=True,
            timeout=30,
            env=self.env(**overrides),
        )

    # -- happy path ----------------------------------------------------------

    def test_no_sentinel_means_silence(self):
        result = self.run_hook()
        self.assertEqual(result.returncode, QUIET)
        self.assertEqual(result.stderr, "")

    def test_no_sentinel_creates_no_marker(self):
        self.run_hook()
        self.assertFalse((self.artifacts / ".wrapup-nudge-sent").exists())

    # -- the nudge -----------------------------------------------------------

    def test_sentinel_present_nudges_once(self):
        self.sentinel.touch()
        first = self.run_hook()
        self.assertEqual(first.returncode, NUDGE)
        self.assertIn("phase-update.json", first.stderr)
        second = self.run_hook()
        self.assertEqual(second.returncode, QUIET,
                         "a second tool call in the same iteration must not be nagged")
        self.assertEqual(second.stderr, "")

    def test_the_nudge_names_the_state_changing_move(self):
        # Property (b) of require-verdict applies here too: feedback that
        # names no action just burns attention in the session's last minutes.
        self.sentinel.touch()
        result = self.run_hook()
        self.assertIn("artifacts/phase-update.json", result.stderr)
        self.assertIn("end your turn", result.stderr)

    def test_a_stale_marker_from_a_previous_iteration_does_not_silence(self):
        # The loop clears the marker at iteration start, but the freshness
        # test must hold even if it did not: a marker OLDER than the current
        # iteration's start is evidence about a previous iteration only.
        self.sentinel.touch()
        marker = self.artifacts / ".wrapup-nudge-sent"
        marker.touch()
        past = time.time() - 3600
        os.utime(marker, (past, past))
        self.iter_marker.touch()  # iteration started after that marker
        result = self.run_hook()
        self.assertEqual(result.returncode, NUDGE)

    # -- per agent (v0.18.0) ---------------------------------------------------

    def run_payload(self, payload, **overrides):
        return subprocess.run(hook_argv(HOOK), input=json.dumps(payload), capture_output=True,
                              text=True, timeout=30, env=self.env(**overrides))

    def test_a_subagent_cannot_spend_the_main_agents_nudge(self):
        # xmeo run 999: a code-review subagent received the nudge, called it
        # "a stale hook artifact", and the once-marker then kept the MAIN
        # agent from ever hearing it. The harness names a subagent's calls
        # (agent_id in the payload; probed in scaffold-runner, 2026-09-28).
        # Red on v0.17.0: one marker for every agent.
        self.sentinel.touch()
        sub = self.run_payload({"hook_event_name": "PreToolUse", "tool_name": "Bash",
                                "agent_id": "a792fdc7043f0daaf", "agent_type": "general-purpose"})
        self.assertEqual(sub.returncode, NUDGE)
        main = self.run_payload({"hook_event_name": "PreToolUse", "tool_name": "Bash"})
        self.assertEqual(main.returncode, NUDGE, "the main agent still hears its own nudge")
        again = self.run_payload({"hook_event_name": "PreToolUse", "tool_name": "Bash"})
        self.assertEqual(again.returncode, QUIET, "the refusal stays once per agent")
        self.assertTrue((self.artifacts / ".wrapup-nudge-sent").exists(), "the main agent's marker")
        self.assertTrue((self.artifacts / "logs" / ".wrapup-nudge-sent.a792fdc7043f0daaf").exists())

    def test_post_tool_use_repeats_at_most_once_a_minute_pre_tool_use_never(self):
        self.sentinel.touch()
        post = {"hook_event_name": "PostToolUse", "tool_name": "Bash"}
        self.assertEqual(self.run_payload(post).returncode, NUDGE)
        self.assertEqual(self.run_payload(post).returncode, QUIET, "not within the minute")
        last = self.artifacts / "logs" / ".wrapup-nudge-last.main"
        past = time.time() - 61
        os.utime(last, (past, past))
        self.assertEqual(self.run_payload({"hook_event_name": "PreToolUse"}).returncode, QUIET)
        self.assertEqual(self.run_payload(post).returncode, NUDGE, "a minute later, feedback again")

    def test_the_nudge_names_the_close_out_order(self):
        self.sentinel.touch()
        result = self.run_hook()
        self.assertIn("`phasekit verify`", result.stderr)
        self.assertLess(result.stderr.index("Write your verdict"), result.stderr.index("`phasekit verify`"))

    def test_custom_sentinel_path_is_honoured(self):
        custom = self.tmp / "elsewhere"
        custom.touch()
        result = self.run_hook(PHASEKIT_WRAPUP_SENTINEL=str(custom))
        self.assertEqual(result.returncode, NUDGE)

    def test_custom_sentinel_absent_is_silent_even_if_default_exists(self):
        # An explicit override owns the decision completely; the default path
        # must not be consulted behind its back.
        self.sentinel.touch()
        custom = self.tmp / "elsewhere"  # never created
        result = self.run_hook(PHASEKIT_WRAPUP_SENTINEL=str(custom))
        self.assertEqual(result.returncode, QUIET)

    # -- inert outside the loop ----------------------------------------------

    def test_no_artifacts_dir_means_no_opinion(self):
        self.sentinel.touch()
        result = self.run_hook(PHASEKIT_ARTIFACTS_DIR=None)
        self.assertEqual(result.returncode, QUIET)

    def test_no_iter_marker_means_no_opinion(self):
        self.sentinel.touch()
        result = self.run_hook(PHASEKIT_ITER_MARKER=None)
        self.assertEqual(result.returncode, QUIET)

    def test_a_marker_path_that_does_not_exist_means_no_opinion(self):
        self.sentinel.touch()
        result = self.run_hook(PHASEKIT_ITER_MARKER=str(self.tmp / "never"))
        self.assertEqual(result.returncode, QUIET)

    def test_unwritable_artifacts_dir_stays_silent_not_nagging(self):
        # Cannot record the nudge => cannot bound it => the fail direction is
        # SILENCE, never a nag on every tool call to the kill.
        if os.geteuid() == 0:
            self.skipTest("root bypasses directory permissions; case is unreachable")
        self.sentinel.touch()
        self.artifacts.chmod(0o555)
        self.addCleanup(self.artifacts.chmod, 0o755)
        result = self.run_hook()
        self.assertEqual(result.returncode, QUIET)


class SessionClock(HookFixture):
    """v0.28.0: with no sentinel, the hook tells the model the time after a
    tool call — as PostToolUse additionalContext (exit 0, never an error), at
    the first call of an iteration, then every 300 s (60 s inside the last
    15 minutes), per agent. Inert without a deadline; the nudge wins."""

    POST = {"hook_event_name": "PostToolUse", "tool_name": "Bash"}

    def clock(self, remaining=1800, payload=None, **overrides):
        overrides.setdefault("PHASEKIT_SESSION_DEADLINE", str(int(time.time()) + remaining))
        return self.run_payload(payload or self.POST, **overrides)

    @staticmethod
    def context(result):
        if not result.stdout.strip():
            return ""
        out = json.loads(result.stdout)
        return out["hookSpecificOutput"]["additionalContext"]

    def test_no_deadline_means_no_clock(self):
        result = self.run_payload(self.POST)
        self.assertEqual((result.returncode, result.stdout, result.stderr), (QUIET, "", ""))

    def test_the_first_tool_call_hears_the_time_as_context_not_as_an_error(self):
        result = self.clock()
        self.assertEqual(result.returncode, QUIET)
        self.assertEqual(result.stderr, "")
        out = json.loads(result.stdout)
        self.assertEqual(out["hookSpecificOutput"]["hookEventName"], "PostToolUse")
        self.assertRegex(self.context(result), r"\[phasekit clock\] T-\d+s \(\d+ min\)")
        self.assertTrue((self.artifacts / "logs" / ".clock-last.main").exists())

    def test_the_take_control_point_is_named_when_the_loop_exported_it(self):
        result = self.clock(PHASEKIT_TAKE_CONTROL_SECONDS="420")
        self.assertIn("T-420s", self.context(result))
        self.assertIn("`phasekit verify`", self.context(result))
        self.assertNotIn("build turn", self.context(result))
        self.assertNotIn("T-0s", self.context(self.clock(PHASEKIT_TAKE_CONTROL_SECONDS="0")))

    def test_light_mode_names_the_build_turns_earlier_point(self):
        result = self.clock(PHASEKIT_TAKE_CONTROL_SECONDS="420",
                            PHASEKIT_BUILDER_TAKE_CONTROL_SECONDS="700",
                            PHASEKIT_ITERATION_MODE="light")
        self.assertIn("T-700s", self.context(result))
        standard = self.clock(PHASEKIT_TAKE_CONTROL_SECONDS="420",
                              PHASEKIT_BUILDER_TAKE_CONTROL_SECONDS="700")
        self.assertNotIn("T-700s", self.context(standard))

    def test_every_five_minutes_then_every_minute_near_the_end(self):
        self.assertTrue(self.context(self.clock()))
        self.assertEqual(self.clock().stdout, "", "a second call right after is silent")
        last = self.artifacts / "logs" / ".clock-last.main"
        past = time.time() - 200
        os.utime(last, (past, past))
        self.assertEqual(self.clock().stdout, "", "200 s is inside the 300 s cadence")
        past = time.time() - 301
        os.utime(last, (past, past))
        self.assertTrue(self.context(self.clock()), "301 s later the clock speaks again")
        past = time.time() - 61
        os.utime(last, (past, past))
        self.assertEqual(self.clock(remaining=1800).stdout, "",
                         "61 s is still quiet with 30 min left")
        self.assertTrue(self.context(self.clock(remaining=600)),
                        "61 s is a tick inside the last 15 min")

    def test_pre_tool_use_never_carries_the_clock(self):
        result = self.clock(payload={"hook_event_name": "PreToolUse", "tool_name": "Bash"})
        self.assertEqual((result.returncode, result.stdout, result.stderr), (QUIET, "", ""))
        self.assertFalse((self.artifacts / "logs" / ".clock-last.main").exists())

    def test_a_subagent_keeps_its_own_cadence(self):
        sub = dict(self.POST, agent_id="a792fdc7043f0daaf")
        self.assertTrue(self.context(self.clock(payload=sub)))
        self.assertTrue((self.artifacts / "logs" / ".clock-last.a792fdc7043f0daaf").exists())
        self.assertTrue(self.context(self.clock()), "the main agent's first call still hears it")

    def test_a_passed_deadline_says_so(self):
        self.assertIn("deadline has passed", self.context(self.clock(remaining=-5)))

    def test_the_wrap_up_nudge_wins_over_the_clock(self):
        self.sentinel.touch()
        result = self.clock()
        self.assertEqual(result.returncode, NUDGE)
        self.assertEqual(result.stdout, "")
        self.assertIn("phase-update.json", result.stderr)

    def test_the_loop_clears_the_cadence_markers_at_iteration_start(self):
        # C1 stage 3B: loop.cleanup_artifacts, driven; the loop runs it at
        # every iteration's start.
        root = _cleanup_artifacts(self, "logs/.clock-last.main", "logs/.clock-last.a792fdc7043f0daaf")
        self.assertEqual(sorted((root / "artifacts" / "logs").glob(".clock-last.*")), [])
        _assert_cleanup_at_iteration_start(self)

    def test_the_loop_exports_the_take_control_point_before_its_env_snapshot(self):
        # The export lives in arm_deadline_watchdog; what matters is that the
        # loop CALLS it before it snapshots its environment (a later export
        # would make every model `phasekit verify` non-reusable).
        core = _core()
        arm_body = core.core_src("watchdog.arm_deadline_watchdog")
        self.assertIn('os.environ["PHASEKIT_TAKE_CONTROL_SECONDS"] = str(ty)', arm_body)
        body = core.core_src("loop._body")
        self.assertLess(body.index("watchdog.arm_deadline_watchdog(int(S.SESSION_DEADLINE))"),
                        body.index("\n    write_loop_env_snapshot()"))


class RegistrationSync(unittest.TestCase):
    """The hook exists, ships, and the loop clears its marker."""

    def test_hook_is_executable(self):
        self.assertTrue(HOOK.is_file())
        self.assertTrue(os.access(HOOK, os.X_OK))

    def test_registered_in_both_settings_files_on_both_boundaries(self):
        # PostToolUse catches the tail of a completed call; PreToolUse catches
        # the model ABOUT TO LAUNCH work that will not fit inside the deadline
        # (Aaron's straddling-tool case, 08-21). Both boundaries, one script,
        # one once-per-iteration marker between them.
        for path in (SETTINGS_TEMPLATE, SETTINGS_LOCAL):
            hooks = json.loads(path.read_text())["hooks"]
            for event in ("PostToolUse", "PreToolUse"):
                entries = hooks.get(event) or []
                commands = [h.get("command")
                            for entry in entries for h in entry.get("hooks", [])]
                self.assertIn("./.claude/hooks/wrapup-nudge.sh", commands,
                              f"{path}:{event}")

    def test_loop_clears_the_marker_at_iteration_start(self):
        # C1 stage 3B: loop.cleanup_artifacts, driven. Beside the (retired)
        # stop-hook counter, on the same lifecycle — one clearing site, not a
        # parallel mechanism; v0.18.0: the per-subagent markers, same site.
        root = _cleanup_artifacts(self, ".wrapup-nudge-sent", ".stop-hook-blocks",
                                  "logs/.wrapup-nudge-a792fdc7043f0daaf")
        for rel in (".wrapup-nudge-sent", ".stop-hook-blocks", "logs/.wrapup-nudge-a792fdc7043f0daaf"):
            self.assertFalse((root / "artifacts" / rel).exists(), rel)
        self.assertIn('rm_f(S.art(".stop-hook-blocks"), S.art(".wrapup-nudge-sent"))',
                      _core().core_src("loop.cleanup_artifacts"))
        _assert_cleanup_at_iteration_start(self)

if __name__ == "__main__":
    unittest.main()
