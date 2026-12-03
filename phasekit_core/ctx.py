"""Process-wide state and the shell primitives every module uses.

The bash loop kept its state in shell globals (ENGINE_DIR, ROOT_DIR,
SQUASH_TARGET, ITERATION_MODE, LAST_GATE_RED, the walk-local BOUNDARY_* flags,
...). Stage 1 keeps them in ONE namespace, `S`, so each ported function reads
the same names the bash did; the state machine of stage 2 narrows this.

git runs in the process's working directory, exactly as the bash did (the loop
never `cd`s: the caller starts it in the project; tests do the same).
"""

import os
import subprocess
import sys
import tempfile
import time


class _State:
    """The bash loop's globals (run-until-done.sh at 395cd98, lines 15-75,
    2129-2140, 2766-2772, 8076-8278)."""

    def __init__(self):
        self.ENGINE_DIR = ""
        self.ROOT_DIR = ""
        self.ARTIFACTS_DIR = ""
        self.RUN_PHASE_SCRIPT = ""
        self.PROMPT_FILE = ""
        self.CLAUDE_MODE = "new"
        self.ITERATION_MODE = "standard"
        self.LAND_NONCE = ""
        self.SQUASH_TARGET = ""
        self.BRANCH_INTEGRITY_BLOCKED = 0
        self.VERIFY_BUDGET_SECONDS = 60
        self.VERIFY_OVER_BUDGET_RUNS = 0
        self.VERIFY_BUDGET_ADVISED = 0
        self.HERMETIC_ADVISED = 0
        self.SCAFFOLD_READS_ADVISED = 0
        self.VERIFY_MAX_ATTEMPTS = 3
        self.MAX_ITERATIONS = 50
        self.VERIFY_INVOKER = "loop"
        self.MODEL_ENV_REUSABLE = 0
        self.LAST_GATE_RED = 0
        self.MEMO_LOOP_HITS = 0
        self.MEMO_LOOP_MISSES = 0
        self.MEMO_LAND_HITS = 0         # C1 stage 4 (review T6): served `phasekit land` gates, tallied apart
        self.MEMO_LAND_MISSES = 0
        self.LAND_BREAKER = None
        self.LAND_MOVED = None          # session 6: the paths that moved during the last served gate        # C1 stage 4 (T5): the served gate's spent breaker, blocked at turn end
        self.VERIFY_SECONDS_ACC = 0
        self.DEADLINE_SPAN = 0
        self.DEADLINE_LEAD = 0
        self.DEADLINE_TAKE_CONTROL = 0
        self.DEADLINE_BUILDER_TAKE_CONTROL = 0
        self.FACTS_ITERATION = ""
        self.LANDING_DEPTH = 0
        self.COMPLETION_COMMIT_IN_PROGRESS = 0
        self.PENDING_COMMIT_RETRY = ""
        self.ITER_START_MARKER = ""
        self.WRAPUP_SENTINEL = ""
        self.WRAPUP_UNVERIFIED = 0
        self.TOOK_CONTROL = 0
        self.SESSION_DEADLINE = ""
        self.PHASE_BOUND_PARTIALS = 8
        self.PHASE_BOUND_SESSIONS = 4
        self.LOOP_ENV_WRITTEN = 0
        self.MEMO_TALLY_OWNER = 0
        self.COST_SESSION_ID = ""
        self.PK_LOOP_TMP = ""
        self.passes_done = 0
        # walk-local (land_boundary resets them at entry)
        self.BOUNDARY_APPROVAL_RIDES_COMPLETION = 0
        self.BOUNDARY_STEP2_ATTEMPTED = 0
        self.BOUNDARY_STEP3_ATTEMPTED = 0
        self.BOUNDARY_STEP4_VERIFIED = 0
        self.BOUNDARY_WALK_CONTEXT = ""
        # the stage_all outputs
        self.STAGE_FAILED = ""
        self.STAGE_ERR = ""
        self.STAGE_LOCKED = ""

    def art(self, name):
        return os.path.join(self.ARTIFACTS_DIR, name)


S = _State()

# The transient-signal family and its hidden subset (run-until-done.sh 168-180,
# 188-199). The contract (contracts/interface.json) names the same list.
# C1 stage 3 (design 1.1): `.stop-hook-blocks` left the family with the Stop
# hook (the contract keeps its entry, marked retired); iteration cleanup still
# deletes a leftover counter (loop.cleanup_artifacts).
TRANSIENT_SIGNALS = (
    "phase-blocked.json",
    "phase-verify-failed.json",
    "spec-change.json",
    "scope-warning.json",
    "scope-refusal.json",
    "light-escalation.json",
    ".scope-check.tmp",
    ".wrapup-nudge-sent",
    ".wrapup-in-progress",
    "session-interrupted.json",
    "boundary-state.json",
)
HIDDEN_TRANSIENTS = TRANSIENT_SIGNALS[2:]
VERDICT_ARTIFACTS = (
    "project-complete.json",
    "phase-approval.json",
    "phase-update.json",
    "phase-blocked.json",
    "scope-refusal.json",
    "light-escalation.json",
)


# --- output ------------------------------------------------------------------
def out(msg=""):
    """`echo` to stdout."""
    sys.stdout.write(msg + "\n")
    sys.stdout.flush()


def err(msg=""):
    """`echo ... >&2`."""
    sys.stdout.flush()
    sys.stderr.write(msg + "\n")
    sys.stderr.flush()


def flush():
    sys.stdout.flush()
    sys.stderr.flush()


def now_iso():
    """`date -u +%Y-%m-%dT%H:%M:%SZ`."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def now_s():
    return int(time.time())


# --- SIGTERM (C1 stage 4, review L1; session 6) ------------------------------------
class LoopTerm(BaseException):
    """The loop's exit on a TERM: a BaseException, so no `except Exception`
    on the way out (a `|| true` port) can swallow it; loop.main returns 143."""


TERM = {"armed": False, "fired": False, "defer": 0, "pending": False}


def on_sigterm(signum, frame):
    """bash ran its `trap … EXIT` on a TERM (it never trapped TERM itself; a
    TERM'd bash runs the EXIT trap and exits 128+15). The loop raises
    LoopTerm so `exit_trap()` runs. Session 6: once fired — or once the exit
    trap has begun (it sets `fired`) — a TERM is ignored; while a git child
    runs (`git()`), it is recorded and raised when the child has returned,
    never killing git mid-write (bash let its foreground child finish)."""
    if not TERM["armed"] or TERM["fired"]:
        return
    if TERM["defer"]:
        TERM["pending"] = True
        return
    TERM["fired"] = True
    raise LoopTerm()


# --- git -----------------------------------------------------------------------
def git(*args, env=None, stdin=None, cwd=None, binary=False):
    """Run git; returns CompletedProcess (stdout/stderr text with
    surrogateescape, or bytes when binary). A TERM while git runs waits for
    it (session 6, see on_sigterm)."""
    flush()
    kw = dict(capture_output=True, env=env, cwd=cwd)
    if stdin is not None:
        kw["input"] = stdin
    if not binary:
        kw.update(text=True, errors="surrogateescape")
    TERM["defer"] += 1
    try:
        r = subprocess.run(["git", *args], **kw)
    finally:
        TERM["defer"] -= 1
    if not TERM["defer"] and TERM["pending"] and not TERM["fired"]:
        TERM["pending"] = False
        TERM["fired"] = True
        raise LoopTerm()
    return r


def git_ok(*args, **kw):
    """`git ... >/dev/null 2>&1` as a predicate."""
    return git(*args, **kw).returncode == 0


def git_out(*args, **kw):
    """`$(git ... 2>/dev/null)` — stdout with trailing newlines stripped;
    empty on failure."""
    r = git(*args, **kw)
    if r.returncode != 0:
        return ""
    return r.stdout.rstrip("\n")


def git_out_rc(*args, **kw):
    r = git(*args, **kw)
    return r.returncode, r.stdout.rstrip("\n")


def rev(ref):
    """`git rev-parse -q --verify <ref>` → sha or ""."""
    return git_out("rev-parse", "-q", "--verify", ref)


def current_branch():
    """current_branch (run-until-done.sh 1333-1335)."""
    b = git_out("symbolic-ref", "-q", "--short", "HEAD")
    return b or "HEAD"


def squash_mode():
    """squash_mode (run-until-done.sh 1329-1331)."""
    return S.SQUASH_TARGET != ""


def head_kind(path=None):
    """`git log -1 --format='%(trailers:key=Phasekit-Kind,valueonly,separator=%x2C)' HEAD [-- path]`."""
    args = ["log", "-1", "--format=%(trailers:key=Phasekit-Kind,valueonly,separator=%x2C)", "HEAD"]
    if path:
        args += ["--", path]
    return git_out(*args)


# --- files -----------------------------------------------------------------------
def mtime_ns(path):
    try:
        return os.stat(path).st_mtime_ns
    except OSError:
        return None


def newer(a, b):
    """bash `[[ a -nt b ]]`: a exists and (b missing or a's mtime is later)."""
    ma = mtime_ns(a)
    if ma is None:
        return False
    mb = mtime_ns(b)
    return mb is None or ma > mb


def rm_f(*paths):
    for p in paths:
        try:
            os.unlink(p)
        except IsADirectoryError:
            pass
        except OSError:
            pass


def mkdir_p(path):
    try:
        os.makedirs(path, exist_ok=True)
        return True
    except OSError:
        return False


def read_text(path, default=None):
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as fh:
            return fh.read()
    except OSError:
        return default


def mktemp(suffix=""):
    """The loop's `mktemp` (run-until-done.sh 7268-7274): under the per-run
    PK_LOOP_TMP when there is one."""
    d = S.PK_LOOP_TMP if S.PK_LOOP_TMP and os.path.isdir(S.PK_LOOP_TMP) else None
    fd, p = tempfile.mkstemp(prefix="tmp.", suffix=suffix, dir=d)
    os.close(fd)
    return p


def mktemp_d():
    d = S.PK_LOOP_TMP if S.PK_LOOP_TMP and os.path.isdir(S.PK_LOOP_TMP) else None
    return tempfile.mkdtemp(prefix="tmp.", dir=d)


def tail_lines(path, n):
    """`tail -n N file` as text (with its final newline)."""
    data = read_text(path, "")
    lines = data.splitlines(keepends=True)
    return "".join(lines[-n:]) if n else ""
