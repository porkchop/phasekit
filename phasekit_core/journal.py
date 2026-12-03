"""The landing journal: artifacts/boundary-state.json (schema 2).

Ported from the `# --- Boundary state (v0.14.5)` block of
scripts/run-until-done.sh at 395cd98 (lines 2716-2900, 3316-3327). The record
is written byte-identically to `_boundary_write`'s jq output: pretty-printed
with a 2-space indent, keys in insertion order, a trailing newline, through a
per-writer tmp file under artifacts/logs/ and an atomic rename, under an
flock on artifacts/logs/.boundary-state.lock (5 s wait, then write anyway —
the bash's `flock -w 5 9 || true`).
"""

import fcntl
import os
import time

from . import jsonio
from .ctx import S, err, git, git_ok, git_out, current_branch, squash_mode, now_iso

BOUNDARY_STEP_NAMES = ("idle", "approved", "committed", "recorded", "squashed",
                       "merged-back", "armed", "rested")
BOUNDARY_STEP_RESTED = 7


def state_file():
    return os.path.join(S.ARTIFACTS_DIR, "boundary-state.json")


def read():
    """The record as a dict; None when absent or not a JSON object."""
    v = jsonio.load(state_file())
    return v if isinstance(v, dict) else None


def boundary_step():
    """boundary_step (2774-2781): the record's step; 0 when absent or unreadable."""
    rec = read()
    if rec is None:
        return 0
    s = rec.get("step")
    s = jsonio.raw(jsonio.alt(s, 0))
    return int(s) if s in ("0", "1", "2", "3", "4", "5", "6", "7") else 0


def boundary_get(*path, default=None):
    """boundary_get (2783-2787) for a plain path: the value, `default` when the
    record or the key is absent (jq's `// default` folds null/false)."""
    rec = read()
    if rec is None:
        return default
    return jsonio.alt(jsonio.get(rec, *path), default)


def _lock_wait(fd, seconds=5.0):
    deadline = time.monotonic() + seconds
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return True
        except OSError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.05)


def write(fn):
    """_boundary_write (2789-2817). `fn(rec, now)` gets the current record
    ({} when absent or not valid JSON) and returns the new one. Best-effort:
    a failure prints one WARN and the sequence continues."""
    logs = os.path.join(S.ARTIFACTS_DIR, "logs")
    try:
        os.makedirs(logs, exist_ok=True)
    except OSError:
        pass
    tmp = os.path.join(logs, ".boundary-state.%d.tmp" % os.getpid())
    lock = os.path.join(logs, ".boundary-state.lock")
    ok = False
    lfd = None
    try:
        try:
            lfd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            _lock_wait(lfd)
        except OSError:
            lfd = None
        try:
            cur = {}
            text = None
            try:
                with open(state_file(), encoding="utf-8", errors="surrogateescape") as fh:
                    text = fh.read()
            except OSError:
                text = None
            if text is not None:
                v = jsonio.loads(text)
                # `jq -e .` succeeds for any value but null/false
                if v is not None and v is not False:
                    cur = v
            if not isinstance(cur, dict):
                raise ValueError("record is not an object")
            new = fn(cur, now_iso())
            with open(tmp, "w", encoding="utf-8", errors="surrogateescape") as fh:
                fh.write(jsonio.dumps(new) + "\n")
            os.replace(tmp, state_file())
            ok = True
        except (OSError, ValueError, TypeError, KeyError):
            ok = False
    finally:
        if lfd is not None:
            try:
                os.close(lfd)
            except OSError:
                pass
    if ok:
        return True
    try:
        os.unlink(tmp)
    except OSError:
        pass
    err("boundary-state: WARN — could not write artifacts/boundary-state.json; the sequence continues, the record is stale")
    return True


def supervising_iteration_json():
    """supervising_iteration_json (2819-2838): the `iteration` of
    artifacts/iteration-mode.json when it is a number or a string, else None."""
    f = os.path.join(S.ARTIFACTS_DIR, "iteration-mode.json")
    if not os.path.isfile(f):
        return None
    v = jsonio.load(f)
    if isinstance(v, dict):
        it = v.get("iteration")
        if isinstance(it, (int, float, str)) and not isinstance(it, bool):
            return it
    return None


def jq_gt0(v):
    """jq `(v // 0) > 0` under jq's total order (null < false < true <
    numbers < strings < arrays < objects)."""
    v = jsonio.alt(v, 0)
    if v is True:
        return False
    if isinstance(v, (int, float)):
        return v > 0
    return isinstance(v, (str, list, dict))


def _json_eq(a, b):
    return jsonio.dumps_c(a) == jsonio.dumps_c(b)


def boundary_begin(pass_n):
    """boundary_begin (2840-2874): a NEW boundary at step 0; the memos, the
    work base and the read facts carried; the ended boundary kept as
    `previous`; `unlanded` carried only for the same completion commit of the
    same iteration."""
    mode = "squash" if squash_mode() else "plain"
    iteration = supervising_iteration_json()
    ucc = ""
    if git_ok("cat-file", "-e", "HEAD:artifacts/project-complete.json"):
        ucc = git_out("log", "-1", "--format=%H", "HEAD", "--", "artifacts/project-complete.json")
    branch = current_branch()
    target = S.SQUASH_TARGET

    def f(cur, now):
        if jq_gt0(cur.get("step")):
            prev = {k: v for k, v in cur.items() if k not in ("verify_memo", "previous")}
        else:
            prev = jsonio.alt(cur.get("previous"), None)
        new = {
            "schema": 2,
            "pass": int(str(pass_n)),
            "iteration": iteration,
            "branch": branch, "target": target, "mode": mode,
            "phase": None, "final": False,
            "step": 0, "step_name": "idle", "step_at": now, "began_at": now,
            "sha_at_step": {}, "deploy": None, "killed_after": None, "killed_mode": None, "killed_at": None,
            "verify_memo": jsonio.alt(cur.get("verify_memo"), None),
            "verify_red": jsonio.alt(cur.get("verify_red"), None),
            "work_base": jsonio.alt(cur.get("work_base"), None),
            "scaffold_reads": jsonio.alt(cur.get("scaffold_reads"), None),
            "scaffold_reads_at": jsonio.alt(cur.get("scaffold_reads_at"), None),
            "process_reads": jsonio.alt(cur.get("process_reads"), None),
            "process_reads_at": jsonio.alt(cur.get("process_reads_at"), None),
            "previous": prev,
        }
        unl = jsonio.alt(cur.get("unlanded"), None)
        if unl is not None and ucc != "" and (jsonio.alt(jsonio.get(unl, "completion_commit"), "") == ucc):
            cur_it = jsonio.alt(cur.get("iteration"), None)
            if iteration is not None and cur_it is not None:
                same = _json_eq(cur_it, iteration)
            else:
                same = jsonio.alt(cur.get("branch"), "") == branch
            if same:
                new["unlanded"] = unl
        return new

    return write(f)


def boundary_advance(step, sha=""):
    """boundary_advance (2876-2886): monotonic; a lower step is a no-op."""
    if step < boundary_step():
        return True

    def f(cur, now):
        cur["step"] = int(step)
        cur["step_name"] = BOUNDARY_STEP_NAMES[step]
        cur["step_at"] = now
        if sha != "":
            sas = cur.get("sha_at_step")
            if not isinstance(sas, dict):
                sas = {} if sas is None else sas
            sas[str(step)] = sha
            cur["sha_at_step"] = sas
        return cur

    return write(f)


def boundary_mark_killed(mode="kill"):
    """boundary_mark_killed (2888-2896)."""
    if not os.path.isfile(state_file()):
        return True
    step = boundary_step()

    def f(cur, now):
        cur["killed_after"] = step
        cur["killed_mode"] = mode
        cur["killed_at"] = now
        return cur

    return write(f)


def set_fields(**fields):
    """`_boundary_write '.a = $a | .b = $b'` for plain top-level assignments
    (in order). NOW stands for jq's `$now` at any depth of a value (C1 stage
    4, review L4: a nested one was written as an unserialisable object and
    the write dropped silently)."""
    def f(cur, now):
        for k, v in fields.items():
            cur[k] = _with_now(v, now)
        return cur
    return write(f)


def _with_now(v, now):
    if v is NOW:
        return now
    if isinstance(v, dict):
        return {k: _with_now(x, now) for k, x in v.items()}
    if isinstance(v, list):
        return [_with_now(x, now) for x in v]
    return v


def delete_field(key):
    """`_boundary_write 'del(.key)'`."""
    def f(cur, now):
        cur.pop(key, None)
        return cur
    return write(f)


class _Now:
    pass


NOW = _Now()   # a placeholder for jq's `$now` in set_fields


def boundary_kill_probe(step, phase):
    """_boundary_kill_probe (3316-3327): test fault injection only —
    PHASEKIT_BOUNDARY_KILL_PROBE="<step>:<pre|post>" SIGKILLs this process at
    that seam (also "gate:footprint"). Inert unless set."""
    probe = os.environ.get("PHASEKIT_BOUNDARY_KILL_PROBE", "")
    if not probe:
        return
    if probe != "%s:%s" % (step, phase):
        return
    err("boundary-state: KILL PROBE %s:%s — SIGKILL now (test fault injection)" % (step, phase))
    os.kill(os.getpid(), 9)
    time.sleep(5)


def boundary_phase_rested(phase):
    """boundary_phase_rested (2898-2905)."""
    rec = read()
    if rec is None:
        return False
    if jsonio.alt(rec.get("phase"), "") == phase and jsonio.alt(rec.get("step"), 0) == 7:
        return True
    prev = jsonio.alt(rec.get("previous"), {})
    if not isinstance(prev, dict):
        return False
    return jsonio.alt(prev.get("phase"), "") == phase and jsonio.alt(prev.get("step"), 0) == 7
