"""The verify gate: the memo, the read-only footprint rule, the red capture.

Ported from scripts/run-until-done.sh at 395cd98: record_verify_failure
(438-558), the footprint block (560-904: redact_credentials,
clear/record_commit_refusal, gate_status_snapshot, gate_footprint_diff/json/
restore, gate_pending_*, gate_settle_pending), run_contracts_gate (906-983),
_clear_verify_failed (985-1003), verify_memo_reusable (1005-1013),
verify_command_resolve (1015-1024), run_verify_gate (1026-1254) and the memo
block (3329-3409).
"""

import base64
import fnmatch
import os
import re
import subprocess
import time

from . import jsonio, journal, ledger, commit
from .ctx import (S, out, err, flush, git, git_ok, git_out, now_iso, now_s, mktemp, rm_f,
                  read_text, TRANSIENT_SIGNALS)

GATE_FOOTPRINT_RULE = ("a verify gate is read-only over tracked files and writes nothing untracked; "
                       "gate output belongs under an ignored path")
GATE_FOOTPRINT_RECIPE = ("write the gate's output under artifacts/logs/ (ignored in every scaffolded project) "
                         "or another ignored path; a measurement the project wants committed is produced in the "
                         "phase's own work, not by the gate; a formatter runs in check mode here, never with a write flag")

CREDENTIAL_TOKEN_RE = r"sk-ant-[A-Za-z0-9_-]{8,}|AKIA[0-9A-Z]{16}|gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9]{22}_[A-Za-z0-9]{59}"
PRIVATE_KEY_RE = r"-----BEGIN [A-Z ]*PRIVATE KEY-----"
_END_KEY_RE = r"-----END [A-Z ]*PRIVATE KEY-----"


def redact_credentials(text):
    """redact_credentials (600-616): the sed program, line by line."""
    res = []
    in_key = False
    for line in text.split("\n"):
        line = re.sub(CREDENTIAL_TOKEN_RE, "[REDACTED]", line)
        line = re.sub(PRIVATE_KEY_RE + ".*" + _END_KEY_RE, "[REDACTED PRIVATE KEY]", line)
        if in_key:
            if re.search(_END_KEY_RE, line):
                in_key = False
            continue
        if re.search(PRIVATE_KEY_RE, line):
            res.append(re.sub(PRIVATE_KEY_RE + ".*", "[REDACTED PRIVATE KEY]", line))
            if not re.search(_END_KEY_RE, line):
                in_key = True
            continue
        res.append(line)
    return "\n".join(res)


# --- the red capture ------------------------------------------------------------
def record_verify_failure(cmd, label, exit_code, log, mode="", footprint=None):
    """record_verify_failure (438-558). exit_code: int or None (null);
    footprint: a list of paths or None."""
    fp_text = ", ".join(footprint) if footprint else ""
    if S.VERIFY_INVOKER == "model":
        if footprint is not None:
            err("  Verify FAILED — the gate WROTE TO THE TREE (gate footprint, NOT restored: a model's verify never rewrites the tree; command exit %s): %s" % (_code(exit_code), fp_text))
            err("  Rule: %s. Fix: %s. Then put the listed paths back (git checkout / rm) yourself." % (GATE_FOOTPRINT_RULE, GATE_FOOTPRINT_RECIPE))
        else:
            err("  Verify FAILED (%s, exit %s) — phasekit verify spends no breaker attempt." % (label, _code(exit_code)))
        err("----- last 50 lines of verify output -----")
        _stderr_raw(_tail(log, 50))
        err("------------------------------------------")
        return
    vf = S.art("phase-verify-failed.json")
    if os.path.isfile(vf) and os.path.getsize(vf) == 0:
        rm_f(vf)
    prior = 0
    if os.path.isfile(vf):
        v = jsonio.load(vf)
        a = jsonio.alt(v.get("attempts"), 0) if isinstance(v, dict) else 0
        a = jsonio.raw(a)
        prior = int(a) if a.isdigit() else 0
    attempts = prior + 1
    if mode in ("memo", "settle"):
        attempts = prior
    tail_output = _tail(log, 200).rstrip("\n")
    rec = {
        "verify_failed": True,
        "command": cmd,
        "label": label,
        "exit_code": exit_code,
        "attempts": attempts,
        "log_tail": tail_output,
        "ts": now_iso(),
    }
    if footprint is not None:
        rec.update({"gate_footprint": footprint, "gate_footprint_rule": GATE_FOOTPRINT_RULE,
                    "gate_footprint_recipe": GATE_FOOTPRINT_RECIPE})
    try:
        jsonio.write(vf, rec)
    except (OSError, ValueError):
        with open(vf, "w") as fh:
            fh.write('{"verify_failed": true, "label": "%s", "exit_code": %s, "attempts": %s, "log_tail": "(unavailable: capture failed)", "ts": "%s"}\n'
                     % (label, _code(exit_code), attempts, now_iso()))
    if footprint is not None:
        err("  Verify FAILED — the gate WROTE TO THE TREE (gate footprint, restored; command exit %s): %s" % (_code(exit_code), fp_text))
        err("  Rule: %s. Fix: %s." % (GATE_FOOTPRINT_RULE, GATE_FOOTPRINT_RECIPE))
    if mode == "memo":
        err("  Verify FAILED — known RED for this exact tree (verify memo); attempts unchanged at %d/%s; see artifacts/phase-verify-failed.json" % (attempts, S.VERIFY_MAX_ATTEMPTS))
        return
    if mode == "settle":
        err("  Verify FAILED — settled from the previous session's kill inside the gate; no attempt spent (attempts %d/%s); see artifacts/phase-verify-failed.json" % (attempts, S.VERIFY_MAX_ATTEMPTS))
        return
    err("  Verify FAILED (attempt %d/%s); see artifacts/phase-verify-failed.json" % (attempts, S.VERIFY_MAX_ATTEMPTS))
    err("----- last 50 lines of verify output -----")
    _stderr_raw(_tail(log, 50))
    err("------------------------------------------")
    if attempts >= int(S.VERIFY_MAX_ATTEMPTS):
        if S.VERIFY_INVOKER == "land":
            # C1 stage 4 (review T5): a served gate spends the attempt but the
            # model is still working — the loop writes the block at turn end.
            S.LAND_BREAKER = {"command": cmd, "attempts": attempts}
            err("  Reached VERIFY_MAX_ATTEMPTS=%s — the loop writes phase-blocked.json when this turn ends; end your turn with your verdict." % S.VERIFY_MAX_ATTEMPTS)
            return
        err("  Reached VERIFY_MAX_ATTEMPTS=%s — writing phase-blocked.json and stopping." % S.VERIFY_MAX_ATTEMPTS)
        write_breaker_blocked(cmd, attempts)


def write_breaker_blocked(cmd, attempts):
    """The breaker's phase-blocked.json (record_verify_failure 540-557)."""
    jsonio.write(S.art("phase-blocked.json"), {
        "blocked": True,
        "reason": "pre-commit verify failed repeatedly",
        "command": cmd,
        "attempts": attempts,
        "next_step": "fix the failing verify: artifacts/phase-verify-failed.json names the command and its output. Only as a last resort, VERIFY_SKIP=1 bypasses the gate for this iteration.",
    })


def land_breaker_at_turn_end():
    """C1 stage 4 (review T5): a served `phasekit land` gate that spent the
    last breaker attempt during the turn is blocked HERE, by the loop, when
    the turn has ended (never mid-turn, where the model's next write could
    drop it). Returns True when it wrote phase-blocked.json."""
    b, S.LAND_BREAKER = S.LAND_BREAKER, None
    if not b or os.path.isfile(S.art("phase-blocked.json")):
        return False
    v = jsonio.load(S.art("phase-verify-failed.json"))
    a = jsonio.raw(jsonio.alt(v.get("attempts"), 0)) if isinstance(v, dict) else "0"
    if not (a.isdigit() and int(a) >= int(S.VERIFY_MAX_ATTEMPTS)):
        return False        # a later green land cleared the failure record
    err("  The turn's served gates reached VERIFY_MAX_ATTEMPTS=%s — writing phase-blocked.json and stopping." % S.VERIFY_MAX_ATTEMPTS)
    write_breaker_blocked(b["command"], int(a))
    return True


def _code(c):
    return "null" if c is None else str(c)


def _tail(path, n):
    try:
        with open(path, "rb") as fh:
            data = fh.read()
    except OSError:
        return ""
    lines = data.splitlines(keepends=True)
    return b"".join(lines[-n:]).decode("utf-8", "surrogateescape")


def _stderr_raw(text):
    import sys
    flush()
    sys.stderr.write(text)
    sys.stderr.flush()


def clear_commit_refusal():
    """clear_commit_refusal (618-627)."""
    v = jsonio.load(S.art("phase-verify-failed.json"))
    if isinstance(v, dict) and v.get("commit_refusal") is True:
        rm_f(S.art("phase-verify-failed.json"))


def record_commit_refusal(label, text):
    """record_commit_refusal (629-648)."""
    t = mktemp()
    with open(t, "w", encoding="utf-8", errors="surrogateescape") as fh:
        fh.write(text + "\n")
    record_verify_failure(label, label, 1, t)
    rm_f(t)
    vf = S.art("phase-verify-failed.json")
    v = jsonio.load(vf)
    if isinstance(v, dict):
        v["commit_refusal"] = True
        jsonio.write(vf, v)


def _clear_verify_failed():
    """_clear_verify_failed (985-1003)."""
    if S.VERIFY_INVOKER != "model":
        v = jsonio.load(S.art("phase-verify-failed.json"))
        if not (isinstance(v, dict) and v.get("commit_refusal") is True):
            rm_f(S.art("phase-verify-failed.json"))
        if S.VERIFY_INVOKER == "loop":      # T2: a served gate never moves the wrap-up's latch
            S.LAST_GATE_RED = 0


# --- the footprint ---------------------------------------------------------------
SNAPSHOT_RC = [0]   # git's status for the last snapshot (the bash function returned it, pipefail)


def gate_status_snapshot(optional_locks=True):
    """gate_status_snapshot (650-672): [(xy, path)], a rename's source as its
    own record; None when git cannot report."""
    env = None
    if not optional_locks:
        env = dict(os.environ, GIT_OPTIONAL_LOCKS="0")
    r = git("-C", S.ROOT_DIR, "status", "--porcelain", "-z", "--untracked-files=all", env=env)
    SNAPSHOT_RC[0] = r.returncode
    if r.returncode != 0:
        return None
    toks = r.stdout.split("\0")
    recs = []
    i = 0
    while i < len(toks):
        rec = toks[i]
        i += 1
        if rec == "":
            continue
        xy, path = rec[:2], rec[3:]
        recs.append((xy, path))
        if xy[0] in "RC" or xy[1] in "RC":
            if i < len(toks):
                recs.append((xy, toks[i]))
                i += 1
    return recs


def gate_footprint_diff(before, after):
    """gate_footprint_diff (674-735)."""
    skip = {"artifacts/" + s for s in TRANSIENT_SIGNALS}
    skip.add("artifacts/session-handoff.json")
    bmap = {}
    for xy, key in before:
        if key not in bmap:
            bmap[key] = xy
    res = []
    seen = set()
    for xy, key in after:
        if key in skip or key.startswith("artifacts/logs/"):
            continue
        if xy == "??" and "D" in bmap.get(key, ""):
            res.append((xy, key))
            continue
        if key in seen:
            continue
        seen.add(key)
        if key not in bmap:
            res.append((xy, key))
        elif bmap[key][1:2] == " " and xy[1:2] not in (" ", "?"):
            if key in ("artifacts/project-complete.json", "artifacts/ready-to-deploy.json",
                       "artifacts/deferrals.json") or fnmatch.fnmatchcase(key, "artifacts/iterations/*/*.json"):
                continue
            res.append(("S" + xy[1:2], key))
    return res


def _gate_git(*args):
    return git("--literal-pathspecs", "-C", S.ROOT_DIR, *args)


def gate_footprint_restore(recs):
    """gate_footprint_restore (753-802)."""
    untracked = []
    for xy, path in recs:
        if xy == "??":
            untracked.append(path)
            continue
        if xy.startswith("S"):
            if _gate_git("checkout", "-q", "--", path).returncode != 0:
                err("  gate footprint: could not restore '%s' from the index — left as is (git status shows it)" % path)
            continue
        ls = _gate_git("ls-files", "-s", "--", path).stdout
        if ls[:6] == "160000":
            err("  gate footprint: '%s' is a submodule — not restored (git status shows it)" % path)
            continue
        _gate_git("reset", "-q", "--", path)
        if _gate_git("cat-file", "-e", "HEAD:" + path).returncode == 0:
            if _gate_git("checkout", "-q", "--", path).returncode != 0:
                err("  gate footprint: could not restore '%s' from HEAD — left as is (git status shows it)" % path)
        else:
            rm_f(os.path.join(S.ROOT_DIR, path))
    for path in untracked:
        if git("-C", S.ROOT_DIR, "check-ignore", "-q", "--", path).returncode == 0:
            err("  gate footprint: '%s' is ignored again now that the tree is restored — kept" % path)
            continue
        full = os.path.join(S.ROOT_DIR, path)
        if path.endswith("/"):
            import shutil
            shutil.rmtree(full, ignore_errors=True)
        else:
            rm_f(full)


def _b64(rec):
    xy, path = rec
    return base64.b64encode(("%s\t%s" % (xy, path)).encode("utf-8", "surrogateescape")).decode("ascii")


def _unb64(line):
    try:
        raw = base64.b64decode(line, validate=False).decode("utf-8", "surrogateescape")
    except (ValueError, TypeError):
        raw = ""
    xy, _, path = raw.partition("\t")
    return (xy, path) if _ else (raw, raw)


def gate_pending_record(before, cmd, label):
    """gate_pending_record (804-829)."""
    paths = [_b64(r) for r in before]

    def f(cur, now):
        cur["gate_pending"] = {"before": paths, "command": cmd, "label": label, "at": now}
        return cur
    journal.write(f)


def gate_pending_clear():
    """gate_pending_clear (831-835)."""
    if not os.path.isfile(journal.state_file()):
        return
    journal.delete_field("gate_pending")


def gate_pending_before():
    """gate_pending_before_file (837-847)."""
    b = journal.boundary_get("gate_pending", "before", default=None)
    if not isinstance(b, list):
        return []
    return [_unb64(x) for x in b if isinstance(x, str) and x != ""]


def gate_pending_restore_now():
    """gate_pending_restore_now (849-869): the footprint as a list, or None."""
    before = gate_pending_before()
    after = gate_status_snapshot()
    if after is None:
        err("  (git status unavailable — the pending gate footprint could not be measured; left as is)")
        return None
    paths = gate_footprint_diff(before, after)
    if not paths:
        return None
    fp = [p for _, p in paths]
    gate_footprint_restore(paths)
    return fp


def gate_settle_pending():
    """gate_settle_pending (871-904)."""
    if not os.path.isfile(journal.state_file()):
        return
    b = journal.boundary_get("gate_pending", "before", default=None)
    if not isinstance(b, list):
        return
    at = jsonio.raw(journal.boundary_get("gate_pending", "at", default="?"))
    cmd = jsonio.raw(journal.boundary_get("gate_pending", "command", default="scripts/phasekit-verify.sh"))
    label = jsonio.raw(journal.boundary_get("gate_pending", "label", default="scripts/phasekit-verify.sh"))
    err("Verify gate: the previous session was killed inside its gate (%s, at %s) — settling that gate's footprint before anything else runs (v0.14.10)." % (label, at))
    fp = gate_pending_restore_now()
    if fp:
        log = mktemp()
        with open(log, "w") as fh:
            fh.write("(no command output: the previous session was killed inside this gate at %s; the footprint below is what that run left on disk)\n" % at)
        record_verify_failure(cmd, label, None, log, "settle", fp)
        rm_f(log)
    else:
        err("  (nothing appeared beyond that gate's before-snapshot — no footprint to settle)")
    gate_pending_clear()


# --- contracts -------------------------------------------------------------------
def run_contracts_gate():
    """run_contracts_gate (906-983). True = pass."""
    checker = os.path.join(S.ENGINE_DIR or S.ROOT_DIR, "scripts", "phasekit-contracts.py")
    if not os.path.isfile(os.path.join(S.ROOT_DIR, "contracts.yaml")):
        return True
    if os.environ.get("PHASEKIT_CONTRACTS_SKIP", "") == "1":
        err("PHASEKIT_CONTRACTS_SKIP=1 — bypassing the cross-project contracts gate (contracts.yaml IS present).")
        return True
    if not os.path.isfile(checker):
        log = mktemp()
        text = ("phasekit-contracts: REFUSING — contracts.yaml declares contract dependencies\n"
                "  but scripts/phasekit-contracts.py is missing, so nothing can verify them.\n"
                "  This repo's phasekit scaffold predates v0.7.0.\n"
                "  Fix with:  phasekit upgrade\n"
                "  (Or remove contracts.yaml if this repo no longer depends on another\n"
                "  project's interface. Committing with a declaration nobody checks is the\n"
                "  exact failure this feature exists to prevent.)\n")
        with open(log, "w") as fh:
            fh.write(text)
        _stderr_raw(text)
        record_verify_failure("phasekit upgrade", "contracts", 5, log)
        rm_f(log)
        return False
    out("Pre-commit verify: cross-project contracts (contracts.yaml)")
    log = mktemp()
    flush()
    with open(log, "wb") as fh:
        st = subprocess.run(["python3", checker, "--repo", S.ROOT_DIR, "check"], stdout=fh,
                            stderr=subprocess.STDOUT).returncode
    if st == 0:
        import sys
        sys.stdout.write(read_text(log, ""))
        sys.stdout.flush()
        rm_f(log)
        return True
    record_verify_failure("phasekit contracts check", "contracts", st, log)
    rm_f(log)
    return False


# --- the memo ----------------------------------------------------------------------
def verify_memo_tier():
    """verify_memo_tier (3331-3341)."""
    if S.ITERATION_MODE == "maintenance":
        return "full"
    return "full" if os.path.isfile(S.art("project-complete.json")) else "fast"


def verify_memo_exact_tree():
    """verify_memo_exact_tree (3343-3351)."""
    if not git_ok("diff", "--quiet"):
        return False
    others = git_out("ls-files", "--others", "--exclude-standard")
    return not [ln for ln in others.splitlines() if ln and not ln.startswith("artifacts/")]


def verify_memo_record(tree, tier, label, cmd):
    """verify_memo_record (3353-3357)."""
    def f(cur, now):
        cur["verify_memo"] = {"tree_sha": tree, "tier": tier, "label": label, "command": cmd, "passed_at": now}
        cur["verify_red"] = None
        return cur
    journal.write(f)


def _verify_memo_fresh(ts):
    """_verify_memo_fresh (3359-3370)."""
    ttl = os.environ.get("PHASEKIT_VERIFY_MEMO_TTL_SECONDS", "86400")
    ttl = int(ttl) if ttl.isdigit() else 86400
    if ttl <= 0:
        return True
    try:
        import calendar
        then = calendar.timegm(time.strptime(ts, "%Y-%m-%dT%H:%M:%SZ"))
    except (ValueError, TypeError):
        return False
    return now_s() - then <= ttl


def _memo(*path):
    v = journal.boundary_get(*path, default="")
    return "" if v == "" else jsonio.raw(v)


def verify_memo_hit(tree, tier, label, cmd):
    """verify_memo_hit (3372-3384)."""
    if not os.path.isfile(journal.state_file()):
        return False
    m = _memo("verify_memo", "tree_sha")
    if not (m and m == tree):
        return False
    if _memo("verify_memo", "label") != label:
        return False
    if _memo("verify_memo", "command") != cmd:
        return False
    if not _verify_memo_fresh(_memo("verify_memo", "passed_at")):
        return False
    m = _memo("verify_memo", "tier")
    return m == "full" or m == tier


def verify_memo_record_red(tree, label, cmd, code, log, footprint=None):
    """verify_memo_record_red (3386-3399)."""
    try:
        with open(log, "rb") as fh:
            data = fh.read()
        tail = b"".join(data.splitlines(keepends=True)[-50:])[-4000:]
        tail_output = tail.decode("utf-8", "replace").rstrip("\n")
    except OSError:
        tail_output = ""

    def f(cur, now):
        cur["verify_red"] = {"tree_sha": tree, "label": label, "command": cmd, "exit_code": int(code),
                             "log_tail": tail_output, "gate_footprint": footprint, "failed_at": now}
        return cur
    journal.write(f)


def verify_memo_hit_red(tree, label, cmd):
    """verify_memo_hit_red (3401-3409)."""
    if not os.path.isfile(journal.state_file()):
        return False
    m = _memo("verify_red", "tree_sha")
    if not (m and m == tree):
        return False
    if _memo("verify_red", "label") != label:
        return False
    if _memo("verify_red", "command") != cmd:
        return False
    return _verify_memo_fresh(_memo("verify_red", "failed_at"))


def verify_memo_reusable():
    """verify_memo_reusable (1005-1013)."""
    if S.VERIFY_INVOKER != "model":
        return True
    return str(S.MODEL_ENV_REUSABLE) == "1"


def verify_command_resolve():
    """verify_command_resolve (1015-1024): (cmd, label, invoke)."""
    v = os.environ.get("PHASEKIT_VERIFY_CMD", "")
    if v:
        return v, "PHASEKIT_VERIFY_CMD", "shell"
    p = os.path.join(S.ROOT_DIR, "scripts", "phasekit-verify.sh")
    if os.path.isfile(p):
        return p, "scripts/phasekit-verify.sh", "bash"
    return "", "", ""


# --- the gate ---------------------------------------------------------------------
def run_verify_gate():
    """run_verify_gate (1026-1254). True = green."""
    if not run_contracts_gate():
        if S.VERIFY_INVOKER == "loop":
            S.LAST_GATE_RED = 1
        return False
    if os.environ.get("VERIFY_SKIP", "") == "1":
        out("VERIFY_SKIP=1 — bypassing pre-commit verify gate.")
        _clear_verify_failed()
        return True
    cmd, label, invoke = verify_command_resolve()
    if not cmd:
        err("WARN: no verify configured (scripts/phasekit-verify.sh not present)")
        err("      see docs/QUALITY_GATES.md 'Pre-commit verification gate' to enable")
        _clear_verify_failed()
        return True
    memo_tree = git_out("write-tree")
    memo_tier = verify_memo_tier()
    if memo_tree and verify_memo_hit(memo_tree, memo_tier, label, cmd):
        out("Pre-commit verify: %s — reusing the green verdict recorded for this exact tree (%s, %s tier, passed %s); not re-run (v0.14.5 verify memo)."
            % (label, memo_tree[:12], jsonio.raw(journal.boundary_get("verify_memo", "tier", default="?")),
               jsonio.raw(journal.boundary_get("verify_memo", "passed_at", default="?"))))
        if S.VERIFY_INVOKER == "loop":
            S.MEMO_LOOP_HITS += 1
        elif S.VERIFY_INVOKER == "land":
            S.MEMO_LAND_HITS += 1
        _clear_verify_failed()
        return True
    if memo_tree and S.BOUNDARY_WALK_CONTEXT == "stranded" and verify_memo_hit_red(memo_tree, label, cmd):
        err("Pre-commit verify: %s — this exact tree (%s) is recorded RED (failed %s); not re-run, no attempt spent (v0.14.5 verify memo). Fix the failure in artifacts/phase-verify-failed.json first."
            % (label, memo_tree[:12], jsonio.raw(journal.boundary_get("verify_red", "failed_at", default="?"))))
        memo_log = mktemp()
        lt = journal.boundary_get("verify_red", "log_tail", default="")
        with open(memo_log, "w", encoding="utf-8", errors="surrogateescape") as fh:
            fh.write(jsonio.raw(lt) + "\n")
        code = jsonio.raw(journal.boundary_get("verify_red", "exit_code", default=1))
        code = int(code) if code.isdigit() else 1
        fp = journal.boundary_get("verify_red", "gate_footprint", default=None)
        record_verify_failure(cmd, label, code, memo_log, "memo", fp if isinstance(fp, list) else None)
        rm_f(memo_log)
        if S.VERIFY_INVOKER == "loop":
            S.LAST_GATE_RED = 1
        return False

    out("Pre-commit verify: %s" % label)
    if S.VERIFY_INVOKER == "loop":
        S.MEMO_LOOP_MISSES += 1
    elif S.VERIFY_INVOKER == "land":
        S.MEMO_LAND_MISSES += 1
    log = mktemp()
    fp_measured = True
    footprint = None
    fp_before = gate_status_snapshot()
    if fp_before is not None:
        # C1 stage 4 (review T1): only the LOOP's gate (no model alive) is
        # journalled for a settle; a served gate's footprint is never restored.
        if S.VERIFY_INVOKER == "loop":
            gate_pending_record(fp_before, cmd, label)
    else:
        fp_measured = False
        err("  (gate footprint: git status unavailable before the gate — not measured this run)")
    gate_tier = verify_memo_tier()
    gate_paths = commit.changed_paths_since_base()
    if len(gate_paths) > 65536:
        err("  (gate: PHASEKIT_CHANGED_PATHS withheld — the changed-path list is %d bytes; the gate runs its current tier)" % len(gate_paths))
        gate_paths = ""
    env = dict(os.environ)
    env.pop("PHASEKIT_PROJECT_DIR", None)
    env["PHASEKIT_CHANGED_PATHS"] = gate_paths
    env["PHASEKIT_TIER"] = gate_tier
    start = now_s()
    flush()
    with open(log, "wb") as fh:
        if invoke == "bash":
            argv = ["bash", cmd]
        else:
            argv = ["bash", "-eo", "pipefail", "-c", cmd]
        status = subprocess.run(argv, stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                env=env).returncode
    if status < 0:
        status = 128 - status
    elapsed = now_s() - start
    if fp_measured:
        fp_after = gate_status_snapshot()
        if fp_after is not None:
            paths = gate_footprint_diff(fp_before, fp_after)
            journal.boundary_kill_probe("gate", "footprint")
            if paths:
                footprint = [p for _, p in paths]
                if S.VERIFY_INVOKER == "loop":
                    gate_footprint_restore(paths)
        else:
            err("  (gate footprint: git status unavailable after the gate — not measured this run)")
        if S.VERIFY_INVOKER == "loop":
            gate_pending_clear()
    land_moved = None
    S.LAND_MOVED = None
    if S.VERIFY_INVOKER == "land" and footprint is not None:
        # T1 (design 5.2): the model is a live writer while a served gate
        # runs — what changed cannot be told from what the gate wrote. It is
        # reported, never restored and never judged here; the landing's own
        # gate (no model alive) judges this tree's footprint.
        land_moved, footprint = footprint, None
        S.LAND_MOVED = land_moved
        out("  (the tree changed while the gate ran — %s; not restored: the model may be writing. This verdict is not reused; the landing's gate judges the tree as it is then.)"
            % ", ".join(land_moved))
    S.VERIFY_SECONDS_ACC += elapsed
    if verify_memo_reusable():
        # T6: a served gate's duration is an `l_<tier>` sample; `g_<tier>` stays the loop's own
        metric = ("l_" if S.VERIFY_INVOKER == "land" else "g_") + memo_tier
        if status == 0 or elapsed > int(ledger.cost_value(metric)):
            ledger.cost_sample(metric, elapsed)
    if S.VERIFY_INVOKER != "model":
        hermetic_tests_advisory()
        scaffold_reads_advisory()
    if int(S.DEADLINE_SPAN or 0) > 0:
        g90 = ledger.cost_p90("g_full")
        if S.VERIFY_BUDGET_ADVISED == 0 and g90 != "" and int(g90) * 1000 > int(S.DEADLINE_SPAN) * 125:
            S.VERIFY_BUDGET_ADVISED = 1
            out("ADVISORY: the full verify tier's measured P90 (%ss) is over 12.5%% of this session's bound (%ss) — the landing does not fit its session; see docs/QUALITY_GATES.md 'Verify budget' for the split by measured duration." % (g90, S.DEADLINE_SPAN))
    if elapsed > int(S.VERIFY_BUDGET_SECONDS):
        if int(S.DEADLINE_SPAN or 0) == 0:
            S.VERIFY_OVER_BUDGET_RUNS += 1
            if S.VERIFY_OVER_BUDGET_RUNS >= 2 and S.VERIFY_BUDGET_ADVISED == 0:
                S.VERIFY_BUDGET_ADVISED = 1
                out("ADVISORY: verify exceeded its budget (%ds > %ss, %d runs this session) — see docs/QUALITY_GATES.md 'Verify budget' for the fast/slow split." % (elapsed, S.VERIFY_BUDGET_SECONDS, S.VERIFY_OVER_BUDGET_RUNS))
    green = status == 0 and footprint is None
    if S.VERIFY_INVOKER == "loop":
        S.LAST_GATE_RED = 0 if green else 1
    if green:
        out("  Verify passed.")
        rm_f(log)
        _clear_verify_failed()
        if memo_tree and verify_memo_exact_tree() and verify_memo_reusable() and land_moved is None:
            verify_memo_record(memo_tree, memo_tier, label, cmd)
        return True
    record_verify_failure(cmd, label, status, log, "", footprint)
    if memo_tree and verify_memo_exact_tree() and verify_memo_reusable() and land_moved is None:
        verify_memo_record_red(memo_tree, label, cmd, status, log, footprint)
    rm_f(log)
    return False


# --- the two advisories after the gate (v0.18.0 / v0.18.3) ------------------------
# contracts/interface.json facts.hermetic_tests declares both (grep -E text)
HERMETIC_TEST_PATH_ERE = r"(^|/)(tests?|spec|__tests__)/|\.(test|spec)\.[A-Za-z]+$|_test\.[A-Za-z]+$|(^|/)test_[^/]*\.py$"
HERMETIC_HISTORY_READ_ERE = ("(rev-list|git log|['\"]log['\"]).{0,120}(--grep|HEAD([^A-Za-z0-9_]|$))|git show [^ -][^ ]*:"
                             "|['\"]show['\"],[[:space:]]*[`'\"][^`'\"]*:|git blame|['\"]blame['\"]"
                             "|git diff [A-Za-z0-9$~^{][^ ]*|['\"]diff['\"],[[:space:]]*[`'\"][^-`'\"]")


def _ere(text):
    """A grep -E pattern as Python re (multiline: `$` is a line's end, `.`
    never crosses one — grep matches line by line). The two EREs above use
    only syntax both share, plus the POSIX class [[:space:]]."""
    return re.compile(text.replace("[[:space:]]", "[ \\t\\n\\r\\f\\v]"), re.M)


def hermetic_tests_advisory():
    """hermetic_tests_advisory (5886-5912): once per session, after the gate,
    name the tracked test files that appear to read git history (an
    ADVISORY line on stdout; never red, never a refusal)."""
    if S.HERMETIC_ADVISED == 1:
        return
    S.HERMETIC_ADVISED = 1
    path_re, read_re = _ere(HERMETIC_TEST_PATH_ERE), _ere(HERMETIC_HISTORY_READ_ERE)
    r = git("-C", S.ROOT_DIR, "ls-files")
    if r.returncode != 0:
        return
    hits = []
    for rel in r.stdout.split("\n"):
        if not rel or not path_re.search(rel) or re.search(r"(^|/)node_modules/", rel):
            continue
        try:
            with open(os.path.join(S.ROOT_DIR, rel), "rb") as fh:
                text = fh.read().decode("utf-8", "surrogateescape")
        except OSError:
            continue
        if read_re.search(text):
            hits.append(rel)
    if not hits:
        return
    n = len(hits)
    out("ADVISORY: %d test files appear to read git history (%s%s) — a test reads the tree and declared fixtures, never the project's history; a fact about the past is a golden file the project commits itself (a session asks `phasekit scope`). See docs/QUALITY_GATES.md \"Hermetic tests\" (a test over a scratch repository it builds itself is fine). Advisory only: the gate is unchanged."
        % (n, ", ".join(hits[:5]), ", …" if n > 5 else ""))


def scaffold_reads_advisory():
    """scaffold_reads_advisory (5914-5951): once per session, after the gate,
    `phasekit-surface.py scaffold-reads --json .` (a child python3, 60 s
    bound, as the bash ran it); records boundary-state.json `scaffold_reads`
    / `process_reads` (+ `_at`; null when the scan failed) and prints the
    tool's lines. Any failure is silent. The two rules it advises on
    (contracts/interface.json conventions): "Tests read the declared surface"
    (scaffold_reads) and "A project's tests test the project" (process_reads)."""
    if S.SCAFFOLD_READS_ADVISED == 1:
        return
    S.SCAFFOLD_READS_ADVISED = 1
    tool = os.path.join(S.ENGINE_DIR or S.ROOT_DIR, "scripts", "phasekit-surface.py")
    if not os.path.isfile(tool):
        return
    flush()
    try:
        r = subprocess.run(["python3", tool, "scaffold-reads", "--json", "."], cwd=S.ROOT_DIR,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True,
                           errors="surrogateescape", timeout=60)
        j = jsonio.loads(r.stdout) if r.returncode == 0 else None
    except (OSError, subprocess.TimeoutExpired):
        j = None
    if not (isinstance(j, dict) and isinstance(j.get("scaffold_reads"), list)):
        journal.set_fields(scaffold_reads=None, scaffold_reads_at=journal.NOW,
                           process_reads=None, process_reads_at=journal.NOW)
        return
    pr = j.get("process_reads")
    journal.set_fields(scaffold_reads=j["scaffold_reads"], scaffold_reads_at=journal.NOW,
                       process_reads=pr if isinstance(pr, list) else None, process_reads_at=journal.NOW)
    for k in ("line", "process_line", "migration_line"):
        line = jsonio.raw(jsonio.alt(j.get(k), ""))
        if line:
            out(line)
