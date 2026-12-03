"""The turn: TurnRunner, the CLI runner, the verdict reconciliation and the
completion turn guard (design §4.1, §4.2, §3.2 "the completion guard").

Ported from scripts/run-until-done.sh at 395cd98: run_once (7965-7996) and
the completion turn guard — completion_guard_observe (7842-7905),
completion_guard_watch (7907-7920), completion_guard_start (7922-7932),
completion_guard_stop (7934-7941), completion_guard_ended_turn (7943-7963),
_completion_commit_time (3166-3172). New in C1: the verdict as structured
output and its reconciliation with the artifact (design §4.2), the
`phasekit land` service while a turn runs (design §4.3).
"""

import os
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from typing import Optional, Protocol

from . import jsonio, journal, landing, watchdog
from .ctx import S, out, err, flush, git, git_out, rev, now_s, now_iso, rm_f, mkdir_p, newer

# The verdict kinds and the file each names. The session writes the first
# four — the schema's enum (phasekit_core/verdict-schema.json; C1 stage 3,
# design 4.4 (b): the loop-written two left it). The last two are the loop's
# own (contracts/interface.json writers): an output naming one is never
# materialised (it reads as "no output").
VERDICT_FILES = {
    "phase-approval": "phase-approval.json",
    "phase-update": "phase-update.json",
    "project-complete": "project-complete.json",
    "phase-blocked": "phase-blocked.json",
    "scope-refusal": "scope-refusal.json",
    "light-escalation": "light-escalation.json",
}
SESSION_VERDICTS = ("phase-approval", "phase-update", "project-complete", "phase-blocked")
# The order the loop body acts on the artifacts in (8596 completion, 8706
# approval, 8762 update, 8783 blocked) — the kind a turn's verdict IS.
LOOP_ACTS_ON = ("project-complete", "phase-approval", "phase-update", "phase-blocked")
RECONCILED = {"disagree": False}
# The oneOf of design §4.2, enforced here: the API refuses a top-level
# oneOf in a tool's input schema (claude 2.1.319, probed 2026-12-03:
# "input_schema does not support oneOf, allOf, or anyOf at the top level"),
# so the schema is one object with a `verdict` enum and each shape's
# required keys are checked by the loop.
REQUIRED_KEYS = {
    "phase-approval": ("phase",),
    "phase-update": (),
    "project-complete": ("summary",),
    "phase-blocked": ("reason",),
}
VERDICT_OUT_NAME = "logs/.turn-verdict.json"


def schema_path():
    return os.path.join(S.ENGINE_DIR, "phasekit_core", "verdict-schema.json")


@dataclass
class TurnResult:
    rc: int
    verdict: Optional[dict]          # {"verdict": kind, "artifact": {...}} or None
    session_id: str
    took_control: bool


class TurnRunner(Protocol):
    """Design §4.1. C1's only implementation is CliTurnRunner; C3/C7 add
    others behind the same Protocol without touching loop.py."""

    def run(self, prompt, *, mode, iteration, retry, deadline, schema) -> TurnResult:
        ...


# --- the completion turn guard (v0.18.1, row 831 (a)) -------------------------------
GUARD = {"pid": 0, "base": "", "started": 0, "stash": ""}


def _completion_commit_time():
    """_completion_commit_time (3166-3172): the committer time of the commit
    that put the completion record in HEAD's history, or ""."""
    c = git_out("log", "-1", "--format=%H %ct", "HEAD", "--", "artifacts/project-complete.json")
    return c.split(" ", 1)[1] if " " in c else c


def completion_guard_observe(base, started, end_turn=False):
    """completion_guard_observe (7842-7905). True when a completion commit
    of this turn is observed (and recorded)."""
    b = landing.completion_blob_at_head()
    if not b or b == base:
        return False
    ct = _completion_commit_time()
    if not (ct.isdigit() and int(ct) >= int(started)):
        return False
    r = git("cat-file", "-p", b)
    if r.returncode != 0 or not isinstance(jsonio.loads(r.stdout), dict):
        return False
    if not landing.committed_record_claims(b):
        return False
    gd = git_out("rev-parse", "--git-dir")
    if gd:
        if not gd.startswith("/"):
            gd = os.path.join(S.ROOT_DIR, gd)
        for d in ("rebase-merge", "rebase-apply", "sequencer"):
            if os.path.isdir(os.path.join(gd, d)):
                return False
        for f in ("CHERRY_PICK_HEAD", "MERGE_HEAD", "REVERT_HEAD"):
            if os.path.isfile(os.path.join(gd, f)):
                return False
        if os.path.exists(os.path.join(gd, "index.lock")):
            return False
    if rev("refs/stash") != (GUARD["stash"] or ""):
        return False
    if not landing.boundary_tree_clean():
        return False
    landing.completion_snapshot_take("turn-guard", b)
    if not landing.boundary_tree_clean():
        landing.completion_snapshot_drop()
        return False
    pid, role = 0, ""
    if end_turn:
        t = watchdog.claude_turn_pid()
        if t:
            pid, role = t
        if pid:
            try:
                os.kill(pid, signal.SIGTERM)
            except OSError:
                pass
    rec = {"completion_committed": True, "at": now_iso(), "blob": b,
           "commit": git_out("log", "-1", "--format=%H", "HEAD", "--", "artifacts/project-complete.json"),
           "pid": pid or None, "turn": role or None}
    try:
        jsonio.write(S.art("logs/.completion-yield"), rec)
    except OSError:
        out("completion guard: WARN — could not write artifacts/logs/.completion-yield; the turn is still ended, the loop reads the commit from git")
    if pid:
        out("completion guard: the completion record was committed during the turn — the turn was ended (SIGTERM to claude pid %d, turn %s)" % (pid, role))
        waited = 0
        while waited < 30:
            try:
                os.kill(pid, 0)
            except OSError:
                break
            time.sleep(0.5)
            waited += 1
    elif end_turn:
        out("completion guard: the completion record was committed during the turn — no live turn to end")
    return True


def completion_guard_watch(base, started, parent):
    """completion_guard_watch (7907-7920): the background poll."""
    os.environ["GIT_OPTIONAL_LOCKS"] = "0"
    while True:
        try:
            os.kill(parent, 0)
        except OSError:
            return
        if completion_guard_observe(base, started, True):
            return
        time.sleep(0.5)


def completion_guard_start():
    """completion_guard_start (7922-7932). C1-DEVIATION 8: a forked Python
    child stands in for the bash background subshell (as the watchdog's,
    deviation 6) — same poll, same log, stdio detached."""
    completion_guard_stop()
    mkdir_p(S.art("logs"))
    GUARD["base"] = landing.completion_blob_at_head()
    GUARD["started"] = now_s()
    GUARD["stash"] = rev("refs/stash")
    try:
        with open(S.art("logs/.completion-guard-start"), "a"):
            pass
        os.utime(S.art("logs/.completion-guard-start"), None)
    except OSError:
        pass
    parent = os.getpid()
    flush()
    pid = os.fork()
    if pid == 0:
        try:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            fd = os.open(S.art("logs/completion-guard.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            nul = os.open(os.devnull, os.O_RDONLY)
            os.dup2(nul, 0)
            os.dup2(fd, 1)
            os.dup2(fd, 2)
            completion_guard_watch(GUARD["base"], GUARD["started"], parent)
            sys.stdout.flush()
        except BaseException:  # noqa: BLE001 — the guard never takes the loop down
            pass
        os._exit(0)
    GUARD["pid"] = pid


def completion_guard_stop():
    """completion_guard_stop (7934-7941)."""
    pid = GUARD["pid"]
    if pid:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        try:
            os.waitpid(pid, 0)
        except OSError:
            pass
        GUARD["pid"] = 0


def completion_guard_ended_turn(mk, rc):
    """completion_guard_ended_turn (7943-7963): was the completion committed
    during the turn whose start marker is mk (and the turn ended there)?"""
    y = S.art("logs/.completion-yield")
    if not mk or not os.path.isfile(mk):
        return False
    if os.path.isfile(y) and newer(y, mk):
        return True
    if rc == 0:
        return False
    if not (landing.completion_landed_at_head() and landing.committed_record_claims(landing.completion_blob_at_head())):
        return False
    if not (jsonio.raw(journal.boundary_get("completion_snapshot", "source", default="")) == "turn-guard"
            and jsonio.raw(journal.boundary_get("completion_snapshot", "blob", default="")) == landing.completion_blob_at_head()):
        return False
    ct = _completion_commit_time()
    try:
        mt = int(os.stat(mk).st_mtime)
    except OSError:
        return False
    return ct.isdigit() and int(ct) >= mt


# --- the verdict (design §4.2) ---------------------------------------------------------
def read_output_verdict(path):
    """The turn's structured output as {"verdict", "artifact"}, or None when
    absent or not a valid verdict (unknown kind, a loop-owned kind, a missing
    required key)."""
    v = jsonio.load(path) if path and os.path.isfile(path) else None
    if not isinstance(v, dict):
        return None
    kind, art = v.get("verdict"), v.get("artifact")
    if kind not in SESSION_VERDICTS or not isinstance(art, dict):
        return None
    for k in REQUIRED_KEYS[kind]:
        if k not in art or art[k] in (None, ""):
            return None
    return {"verdict": kind, "artifact": art}


def _artifact_this_turn():
    """The verdict artifacts written this turn — newer than the iteration
    marker, has_verdict_artifact's test (2440-2451) — in the loop's order."""
    from .landing import artifact_written_this_iteration
    return [k for k in SESSION_VERDICTS if artifact_written_this_iteration(S.art(VERDICT_FILES[k]))]


def reconcile(verdict):
    """Design §4.2: the artifact on disk and the turn's structured output.
    Returns the verdict source: "both" (agree, or both present — the artifact
    on disk wins, as every reader of the file expects), "artifact" (case 2),
    "output" (case 3: the artifact is materialised from the output; writer
    scripts/run-until-done.sh) or "none" (case 4: the loop re-asks once)."""
    on_disk = _artifact_this_turn()
    RECONCILED["disagree"] = False
    if on_disk:
        if verdict is None:
            return "artifact"
        acted = next(k for k in LOOP_ACTS_ON if k in on_disk)
        if verdict["verdict"] != acted:
            # C1 stage 4 (review T7, design 4.4 a): also when the output names
            # one of two artifacts written this turn but not the one the loop
            # acts on — one stderr line, counted in verdict_sources.disagree.
            RECONCILED["disagree"] = True
            err("run-until-done: the turn's structured verdict (%s) differs from the artifact it wrote (%s) — the artifact on disk is the verdict (design §4.2)%s."
                % (verdict["verdict"], ", ".join(on_disk),
                   "; the loop acts on %s" % acted if len(on_disk) > 1 else ""))
        return "both"
    if verdict is None:
        return "none"
    p = S.art(VERDICT_FILES[verdict["verdict"]])
    try:
        jsonio.write(p, verdict["artifact"])
    except (OSError, ValueError) as e:
        err("run-until-done: could not materialise artifacts/%s from the turn's structured verdict (%s)." % (VERDICT_FILES[verdict["verdict"]], e))
        return "none"
    out("run-until-done: the turn ended with its verdict as structured output and no artifact — wrote artifacts/%s from it (design §4.2)." % VERDICT_FILES[verdict["verdict"]])
    return "output"


# --- the CLI runner ------------------------------------------------------------------
class CliTurnRunner:
    """The turn through `scripts/run-phase.sh <prompt-file>` (run_once,
    7965-7996): ONE positional argument; everything else in the environment
    (CLAUDE_MODE, PHASEKIT_ITER, PHASEKIT_RETRY_ATTEMPT as today; C1 adds
    PHASEKIT_VERDICT_SCHEMA, PHASEKIT_VERDICT_OUT and PHASEKIT_LAND_DIR).
    While the turn runs the loop serves `phasekit land` requests."""

    POLL = 0.2

    def run(self, prompt, *, mode, iteration, retry, deadline=None, schema=None, extra_env=None):
        from . import cli
        landing.completion_snapshot_drop()
        completion_guard_start()
        vout = S.art(VERDICT_OUT_NAME)
        rm_f(vout)
        env = dict(os.environ)
        if extra_env:
            env.update(extra_env)
        env["CLAUDE_MODE"] = "continue" if mode == "continue" else "new"
        env["PHASEKIT_ITER"] = str(iteration)
        env["PHASEKIT_RETRY_ATTEMPT"] = str(retry)
        if schema:
            env["PHASEKIT_VERDICT_SCHEMA"] = schema
            env["PHASEKIT_VERDICT_OUT"] = vout
        env["PHASEKIT_LAND_DIR"] = cli.land_dir()
        cap_ms = _bash_timeout_ms()
        if cap_ms and not env.get("BASH_MAX_TIMEOUT_MS"):
            env["BASH_MAX_TIMEOUT_MS"] = str(cap_ms)
        cli.land_serving(True)
        flush()
        try:
            proc = subprocess.Popen([S.RUN_PHASE_SCRIPT, prompt], env=env)
            while True:
                try:
                    rc = proc.wait(timeout=self.POLL)
                    break
                except subprocess.TimeoutExpired:
                    cli.land_serve_pending()
        except OSError as e:
            err("run-until-done: %s: %s" % (S.RUN_PHASE_SCRIPT, e))
            rc = 126
        finally:
            cli.land_serving(False)
        if rc < 0:
            rc = 128 - rc
        completion_guard_stop()
        y, gs = S.art("logs/.completion-yield"), S.art("logs/.completion-guard-start")
        if not os.path.isfile(y) or not newer(y, gs):
            saved = os.environ.get("GIT_OPTIONAL_LOCKS")
            os.environ["GIT_OPTIONAL_LOCKS"] = "0"
            so, se = sys.stdout, sys.stderr
            try:
                with open(os.devnull, "w") as dn:
                    sys.stdout = sys.stderr = dn
                    completion_guard_observe(GUARD["base"], GUARD["started"], False)
            except Exception:  # noqa: BLE001 — `|| true`
                pass
            finally:
                sys.stdout, sys.stderr = so, se
                if saved is None:
                    os.environ.pop("GIT_OPTIONAL_LOCKS", None)
                else:
                    os.environ["GIT_OPTIONAL_LOCKS"] = saved
        verdict = read_output_verdict(vout) if schema else None
        sid = ""
        try:
            with open(S.art("logs/claude-session-id")) as fh:
                sid = fh.readline().strip()
        except OSError:
            pass
        return TurnResult(rc=rc, verdict=verdict, session_id=sid, took_control=False)


def _bash_timeout_ms():
    """Design §4.3: a `phasekit land` call waits on the gate inside one Bash
    tool call, so the turn's tool-call ceiling is the project's full-tier
    ceiling — the B4 cap, 25 % of the session's bound — when the session is
    bounded and that is longer than the CLI's own 600 s. 0 = leave it."""
    span = int(S.DEADLINE_SPAN or 0)
    cap_s = span * 25 // 100
    return cap_s * 1000 if cap_s > 600 else 0


RUNNER = CliTurnRunner()
