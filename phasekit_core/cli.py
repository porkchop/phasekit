"""The model-facing re-entries of run-until-done.sh and `phasekit land`.

Ported from scripts/run-until-done.sh at 395cd98: phasekit_scope (5470-5553),
_name_status_json (5555-5562), phasekit_verify (5564-5743),
model_env_differences (5767-5801) and the `visual-changes` / `verify` /
`scope` dispatch (7998-8027). New in C1 (design §4.3): `phasekit land`, a
verb the model calls inside its turn — the client here writes a request under
artifacts/logs/land/ and waits; the loop process serves it between polls of
the running turn (turn.CliTurnRunner) and runs the gate itself.
"""

import hmac
import json
import os
import re
import subprocess
import sys
import time

from . import commit, gate, jsonio, journal, ledger, refusals, recover, landing
from .ctx import S, out, err, flush, git, git_ok, git_out, rev, now_s, mktemp, rm_f, mkdir_p


# --- phasekit scope -----------------------------------------------------------------
def _name_status_json(a, b):
    """_name_status_json (5555-5562): the changed paths of a..b as
    [{path, status}] (NUL-separated, no renames)."""
    r = git("diff", "--no-renames", "--name-status", "-z", a, b)
    recs = [x for x in r.stdout.split("\0") if x] if r.returncode == 0 else []
    res = []
    for i in range(0, len(recs) - 1, 2):
        res.append({"path": recs[i + 1], "status": recs[i][0:1]})
    return res


_SCOPE_USAGE = "usage: phasekit scope [--iteration N] [--phase P] [--json]"


def phasekit_scope(args):
    """phasekit_scope (5470-5553)."""
    n, p, js = "", "", False
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--iteration":
            n = args[i + 1] if i + 1 < len(args) else ""
            i += 2
        elif a.startswith("--iteration="):
            n = a[len("--iteration="):]
            i += 1
        elif a == "--phase":
            p = args[i + 1] if i + 1 < len(args) else ""
            i += 2
        elif a.startswith("--phase="):
            p = a[len("--phase="):]
            i += 1
        elif a == "--json":
            js = True
            i += 1
        elif a in ("-h", "--help"):
            out(_SCOPE_USAGE)
            return 0
        else:
            err("phasekit scope: unknown argument '%s' (%s)" % (a, _SCOPE_USAGE))
            return 2
    n = commit.normalize_iteration_label(n) if n else commit.supervising_iteration_label()
    if not n:
        err("phasekit scope: no iteration — artifacts/iteration-mode.json names none; pass --iteration N")
        return 2
    if p:
        p = commit.normalize_phase_id(p)
    base = commit.iteration_base_sha(n)
    head = rev("HEAD")
    fmt = ("%H%x09%(trailers:key=Phasekit-Kind,valueonly,separator=%x2C)%x09"
           "%(trailers:key=Phasekit-Iteration,valueonly,separator=%x2C)%x09"
           "%(trailers:key=Phasekit-Phase,valueonly,separator=%x2C)")
    commits = []
    for line in git_out("log", "-n", "400", "--format=" + fmt, "HEAD").split("\n"):
        f = line.split("\t")
        while len(f) < 4:
            f.append("")
        if f[2] == n and f[1] in ("phase", "completion", "squash"):
            commits.append((f[0], f[1], f[3].lower()))
    changed, src, pc = [], "", ""
    if p:
        rel = "artifacts/iterations/%s/%s.json" % (n, p)
        d = os.path.join(S.ROOT_DIR, "artifacts/iterations", n)
        if not os.path.isfile(os.path.join(S.ROOT_DIR, rel)) and os.path.isdir(d):
            for cand in sorted(os.listdir(d)):
                if cand.endswith(".json") and os.path.isfile(os.path.join(d, cand)) and cand[:-5].lower() == p.lower():
                    rel = "artifacts/iterations/%s/%s" % (n, cand)
                    p = cand[:-5]
                    break
        ev = jsonio.load(os.path.join(S.ROOT_DIR, rel)) if os.path.isfile(os.path.join(S.ROOT_DIR, rel)) else None
        if isinstance(ev, dict) and isinstance(ev.get("changed"), list):
            changed = [{"path": (c or {}).get("path") if isinstance(c, dict) else None,
                        "status": (c or {}).get("status") if isinstance(c, dict) else None} for c in ev["changed"]]
            src = "evidence " + rel
            pc = next((c[0] for c in commits if c[2] == p.lower()), "")
        else:
            pc = next((c[0] for c in commits if c[2] == p.lower() and c[1] == "squash"), "")
            if not pc:
                pc = next((c[0] for c in commits if c[2] == p.lower()), "")
            if not pc:
                err("phasekit scope: iteration %s has no evidence file for phase %s (%s) and no commit carries 'Phasekit-Phase: %s'" % (n, p, rel, p))
                return 1
            changed = _name_status_json(pc + "^", pc)
            src = "commit %s (by trailer)" % pc
    else:
        if not base:
            err("phasekit scope: the base of iteration %s cannot be derived (no intake trailer, no artifacts/iteration-mode.json naming it, no recorded work base)" % n)
            return 1
        changed = _name_status_json(base, "HEAD")
        src = base + "..HEAD"
    phases = [{"sha": c[0], "kind": c[1], "phase": (c[2] or None)} for c in reversed(commits)]
    if js:
        out(jsonio.dumps_c({"iteration": n, "phase": p or None, "base": base or None, "head": head,
                            "phase_commit": pc or None, "source": src, "phase_commits": phases,
                            "changed": changed}))
        return 0
    out("iteration %s — base %s, HEAD %s" % (n, base or "(underivable)", head[:12]))
    if p:
        out("phase %s — %sfrom %s" % (p, ("commit %s, " % pc[:12]) if pc else "", src))
    else:
        out("changed " + src)
    if phases:
        out("phase commits (oldest first):")
        for ph in phases:
            out("  %s\t%s\tphase %s" % (ph["kind"], ph["sha"][:12], ph["phase"] if ph["phase"] is not None else "?"))
    if not changed:
        out("  (no changed paths)")
    for c in changed:
        out("%s\t%s" % (jsonio.tostring(c.get("status")), jsonio.tostring(c.get("path"))))
    return 0


# --- phasekit verify ----------------------------------------------------------------
_ENV_IGNORE = {"PWD", "OLDPWD", "SHLVL", "_", "TZ", "CLAUDE_MODE", "PHASEKIT_ITER", "PHASEKIT_RETRY_ATTEMPT",
               "PHASEKIT_PHASE_PARTIALS", "PHASEKIT_PHASE_SESSIONS", "PHASEKIT_PHASE_LABEL",
               "PHASEKIT_BLOCKER_DECISION", "PHASEKIT_ENGINE_DIR",
               "ANTHROPIC_MODEL", "AI_AGENT", "CLAUDECODE", "CLAUDE_PID", "COREPACK_ENABLE_AUTO_PIN",
               "GIT_EDITOR", "NoDefaultCurrentDirectoryInExePath",
               # C1 (design §4.2/§4.3): the per-turn names of the turn itself, not the gate's inputs.
               "PHASEKIT_VERDICT_SCHEMA", "PHASEKIT_VERDICT_OUT", "PHASEKIT_LAND_DIR", "BASH_MAX_TIMEOUT_MS"}


def model_env_differences():
    """model_env_differences (5767-5801): the NAMES (never values) in which
    this process's environment differs from the loop's snapshot."""
    snap = S.art("logs/.loop-env")
    try:
        if os.path.getsize(snap) == 0:
            return "(no loop snapshot)"
    except OSError:
        return "(no loop snapshot)"
    try:
        loop = {}
        with open(snap, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                k, _, h = line.rstrip("\n").partition("\t")
                loop[k] = h
        key = os.environb.get(b"PHASEKIT_ENV_KEY", b"")
        mine = {k.decode("utf-8", "replace"): hmac.new(key, v, "sha256").hexdigest()[:16]
                for k, v in os.environb.items()}

        def ignored(k):
            return k in _ENV_IGNORE or k.startswith("CLAUDE_")
        return " ".join(sorted(k for k in set(loop) | set(mine) if not ignored(k) and loop.get(k) != mine.get(k)))
    except Exception:  # noqa: BLE001 — the bash printed this on any python failure
        return "(comparison unavailable)"


def _first_lines(text, n):
    return [ln for ln in text.split("\n")][:n]


def _unstage_records():
    git("reset", "-q", "--", S.art("phase-approval.json"), S.art("project-complete.json"))


def phasekit_verify(args, invoker="model"):
    """phasekit_verify (5564-5743). invoker "model" is `phasekit verify`
    (spends no breaker attempt, memoised only in the loop's environment);
    "land" is the loop serving `phasekit land` in its own process (design
    §4.3): the loop's gate — the memo on green, phase-verify-failed.json
    and a breaker attempt on red — and no 600 s skip (the wait is the loop's,
    not a tool call's). C1 stage 4 (design §5.2): report-only while the model
    is alive — the footprint is reported, never restored; no gate_pending, no
    LAST_GATE_RED; the spent breaker is blocked at turn end (gate.py)."""
    req = ""
    i = 0
    while i < len(args):
        a = args[i]
        if a == "--tier":
            req = args[i + 1] if i + 1 < len(args) else ""
            i += 2
        elif a.startswith("--tier="):
            req = a[len("--tier="):]
            i += 1
        elif a in ("-h", "--help"):
            out("usage: phasekit verify [--tier fast|full]   (a measurement in the runner image: phasekit verify --in-runner [--tier auto|fast|full] [--json])")
            return 0
        elif a == "--in-runner":
            err("phasekit verify: --in-runner is served by the phasekit CLI, not the loop — run `phasekit verify --in-runner` (v0.20.0) from the host")
            return 2
        else:
            err("phasekit verify: unknown argument '%s' (usage: phasekit verify [--tier fast|full])" % a)
            return 2
    if req and req not in ("fast", "full"):
        err("phasekit verify: --tier is fast or full, not '%s'" % req)
        return 2
    S.VERIFY_INVOKER = "model" if invoker == "model" else "land"
    if invoker == "model":
        v = os.environ.get("VERIFY_MAX_ATTEMPTS", "") or "3"
        S.VERIFY_MAX_ATTEMPTS = int(v) if v.isdigit() else 3
    envdiff = model_env_differences() if invoker == "model" else ""
    S.MODEL_ENV_REUSABLE = 1 if envdiff == "" else 0
    tier = gate.verify_memo_tier()
    if req and req != tier:
        if req == "full":
            err("phasekit verify: the gate runs the FULL tier exactly when artifacts/project-complete.json exists (docs/QUALITY_GATES.md \"Verify budget\") — write the completion record first, then run this again.")
        else:
            err("phasekit verify: artifacts/project-complete.json exists, so the gate runs the FULL tier (docs/QUALITY_GATES.md \"Verify budget\") — the fast tier is the one before the record is written.")
        return 2
    if invoker == "model":
        p90 = ledger.cost_p90("g_" + tier)
        if p90 != "" and int(p90) > 540:
            out("phasekit verify: skipped — the %s tier's measured P90 is %ss, longer than a tool call may run (600 s). End your turn; the loop's commit gate runs the gate itself." % (tier, p90))
            return 3
    lock = git_out("rev-parse", "--git-path", "index.lock")
    if lock:
        if not lock.startswith("/"):
            lock = os.path.join(S.ROOT_DIR, lock)
        if os.path.exists(lock):
            try:
                age = now_s() - int(os.stat(lock).st_mtime)
            except OSError:
                age = 0
            err("phasekit verify: not run — git's index is locked: %s exists (%ds old). Another git command is running in this repository, or one died and left the lock behind. If no git process is running (`pgrep -a git` shows none), remove it — rm -f '%s' — and run phasekit verify again; otherwise wait for it to finish. Nothing was staged or run." % (lock, age, lock))
            return 2
    commit.prepare_verdicts_for_landing()
    bad = refusals.deferral_shape_refusals()
    if bad:
        err("phasekit verify: RED — the landing will refuse deferral entries without an `item` (approval-deferrals: {item, reason, suggested_task} plus a key; `summary` is not read):")
        for ln in _first_lines(bad, 20):
            err("  " + ln)
        err("phasekit verify: give each named entry an `item`, then run it again. The gate was not run.")
        return 1
    bad = refusals.roadmap_open_refusals()
    if bad:
        err("phasekit verify: RED — the landing will refuse this completion: docs/ROADMAP.md entries this iteration added under ## Next are still unchecked:")
        for ln in _first_lines(bad, 30):
            err("  " + ln)
        err("phasekit verify: tick each one built (phasekit roadmap done R<n> --iteration <label>), tick one decided against with --not-built \"<why>\", or name one left for a later iteration in your record's \"roadmap_open\": [{\"id\": \"R<n>\", \"reason\": \"…\"}]; then run it again. The gate was not run.")
        return 1
    bad = refusals.rules_register_refusals("verdict")
    if bad:
        err("phasekit verify: RED — the landing will refuse this verdict: the project rules register (docs/project/RULES.md) or a record's rules_touched has findings:")
        for ln in _first_lines(bad, 30):
            err("  " + ln)
        err("phasekit verify: fix each entry as docs/QUALITY_GATES.md \"Project rules register\" says (`## <ID> — <rule>` with `- Incident:`, `- Implemented in:`, `- Test:`; unique ids; a Test that exists, or `no test yet`) and name only register ids in rules_touched; then run it again (`phasekit rules check` is the same check). The gate was not run.")
        return 1
    bad = refusals.acceptance_ledger_refusals("verdict")
    if bad:
        err("phasekit verify: RED — the landing will refuse this verdict: the acceptance ledger (docs/acceptance.json) has findings:")
        for ln in _first_lines(bad, 30):
            err("  " + ln)
        err("phasekit verify: ids are never deleted or renumbered — put a lost entry back as superseded (superseded_by) or withdrawn (reason); fix malformed entries (docs/QUALITY_GATES.md \"Spec integrity gate\", ledger mode); then run it again (`phasekit spec check` is the same check). The gate was not run.")
        return 1
    bad = refusals.maintenance_scope_refusals("working")
    if bad:
        err("phasekit verify: RED — the landing will refuse this verdict: a maintenance iteration adds no file under a code root:")
        for ln in _first_lines(bad, 20):
            err("  " + ln)
        err("phasekit verify: remove the added file(s) (the work belongs to a product iteration), or edit an existing module instead; then run it again. The gate was not run.")
        return 1
    bad = refusals.verify_budget_refusals()
    if bad:
        err("phasekit verify: RED — the landing will refuse this completion: %s." % bad)
        err("phasekit verify: add a deferral entry with key full-tier-over-budget to artifacts/project-complete.json (the landing's refusal text gives the entry), then run it again. The gate was not run.")
        return 1
    pbf = S.art("phase-update.json") if os.path.isfile(S.art("phase-update.json")) else ""
    if not commit.evidence_driver():
        bad = refusals.phase_bound_refusals(pbf, "working")
        if bad:
            err("phasekit verify: RED — the landing will refuse this checkpoint: the phase bound: %s." % bad)
            err("phasekit verify: write artifacts/phase-update.json with a \"replan\" (kind append or recut, the phases, a why) AND change docs/PHASES.md — or write the phase's verdict, which is never refused for this; then run it again. The gate was not run.")
            return 1
    drv = commit.evidence_driver()
    commit.stage_landing_tree(drv, "landing")
    if S.STAGE_LOCKED:
        _unstage_records()
        err("phasekit verify: not run — git's index is locked (%s) and nothing could be staged; the gate would judge a stale index. If no git process is running (`pgrep -a git` shows none), remove it — rm -f '%s' — and run phasekit verify again." % (S.STAGE_LOCKED, S.STAGE_LOCKED))
        return 2
    if S.STAGE_FAILED:
        _unstage_records()
        e2 = " ".join(S.STAGE_ERR.split("\n")[:2]) + " "
        err("phasekit verify: RED — git cannot stage: %s (%s). Make them stageable (an empty or nested repository: remove its .git or move it outside the tree; an unreadable file: fix its permissions) or remove them; the loop's commit stages everything else it finds." % (S.STAGE_FAILED, e2))
        return 1
    if drv:
        commit.write_phase_evidence(drv)
    bad = refusals.lint_refusals("update")
    if bad:
        _unstage_records()
        commit.reset_derived_state("unstage")
        err("phasekit verify: RED — the landing will refuse this verdict: the landing rules (docs/QUALITY_GATES.md \"Landing rules\") found NEW violations in the paths you changed:")
        for ln in _first_lines(bad, 40):
            err("  " + ln)
        err("phasekit verify: a count may not rise in a file you touched — remove the new citation, text read or alias, or split the file; declare a deliberate alias in the record's aliases_added with an until iteration; then run it again (`phasekit lint check` is the same check). The gate was not run.")
        return 1
    out("phasekit verify: the tree is staged exactly as the commit will stage it; running the gate (%s tier)." % tier)
    if S.MODEL_ENV_REUSABLE != 1:
        out("phasekit verify: this shell's environment is not the loop's (%s) — the verdict is shown, not memoised; the commit gate runs its own." % envdiff)
    green = gate.run_verify_gate()
    if invoker == "model":
        try:
            with open(S.art("logs/.memo-model-runs"), "a") as fh:
                if S.MODEL_ENV_REUSABLE == 1:
                    fh.write("reusable\n")
                elif envdiff.startswith("("):
                    fh.write("shown\n")
                else:
                    fh.write("shown %s\n" % envdiff)
        except OSError:
            pass
    _unstage_records()
    if green:
        if S.MODEL_ENV_REUSABLE == 1:
            out("phasekit verify: GREEN (%s tier). End your turn now and change nothing — the loop's commit gate reuses this verdict for this exact tree." % tier)
        else:
            out("phasekit verify: GREEN (%s tier), not reusable (see above) — end your turn; the commit gate runs the gate itself." % tier)
        return 0
    err("phasekit verify: RED (%s tier) — fix what the output above names, then run it again." % tier)
    return 1


# --- phasekit land (design §4.3) ------------------------------------------------------
LAND_DIR_NAME = "logs/land"
LAND_TIMEOUT_DEFAULT = 3600


def land_dir():
    return S.art(LAND_DIR_NAME)


def land_client(args):
    """`phasekit land [--tier fast|full]` inside a turn: write a request under
    artifacts/logs/land/ and wait for the loop to serve it. Prints the gate's
    output and exits with its status (0 green, 1 red, 2 refused/not served,
    3 a gate already in progress)."""
    d = os.environ.get("PHASEKIT_LAND_DIR", "")
    if not d:
        err("phasekit land: not inside a loop turn (PHASEKIT_LAND_DIR unset) — only `phasekit land --in-runner` is offered outside the loop (the loop's recovery-only pass in the runner image)")
        return 2
    for a in args:
        if a in ("-h", "--help"):
            out("usage: phasekit land [--tier fast|full]   (inside a loop turn: the loop runs the project gate over this tree, exactly as its landing will, and a green verdict is reused by the landing)")
            return 0
    if not os.path.isfile(os.path.join(d, "serving")):
        err("phasekit land: no loop turn is serving land requests right now (%s/serving is absent) — end your turn with your verdict; the landing runs the gate itself." % d)
        return 2
    nonce = _serving_nonce(d)
    if nonce is not None and _read_first(os.path.join(d, "busy")) == nonce:
        err("phasekit land: a gate run for this turn is already in progress — wait for it to finish, then call again.")
        return 3
    rid = "%s-%d-%d" % (nonce or "x", os.getpid(), int(time.time() * 1000))
    req = os.path.join(d, "req-%s.json" % rid)
    resp = os.path.join(d, "resp-%s.json" % rid)
    try:
        with open(req + ".tmp", "w") as fh:
            json.dump({"id": rid, "args": list(args), "at": int(time.time())}, fh)
        os.replace(req + ".tmp", req)
    except OSError as e:
        err("phasekit land: could not write the request (%s)" % e)
        return 2
    to = os.environ.get("PHASEKIT_LAND_TIMEOUT_SECONDS", "")
    limit = int(to) if to.isdigit() else LAND_TIMEOUT_DEFAULT
    end = time.time() + limit
    while time.time() < end:
        if os.path.isfile(resp):
            v = jsonio.load(resp)
            rm_f(resp)
            if not isinstance(v, dict):
                err("phasekit land: unreadable response from the loop")
                return 2
            sys.stdout.write(jsonio.tostring(v.get("output", "")))
            sys.stdout.flush()
            rc = v.get("rc", 2)
            return rc if isinstance(rc, int) else 2
        if os.path.isfile(req) and _serving_nonce(d) != nonce:
            rm_f(req)
            err("phasekit land: the loop stopped serving before it took the request — end your turn with your verdict.")
            return 2
        if not os.path.exists(req) and not os.path.exists(resp) and _serving_nonce(d) != nonce:
            # session 6 (T4): a newer turn swept this request — no one will answer it
            err("phasekit land: this request belonged to a turn that has ended (a newer turn cleared it) — nothing will answer it; end your turn with your verdict.")
            return 2
        time.sleep(0.2)
    rm_f(req)
    err("phasekit land: no answer from the loop in %ds — end your turn with your verdict; the landing runs the gate itself." % limit)
    return 2


def _read_first(path):
    try:
        with open(path) as fh:
            return fh.read().split("\n", 1)[0].strip()
    except OSError:
        return None


def _serving_nonce(d):
    """The serving turn's nonce (the `serving` file: "<loop pid> <nonce>"), or
    None when nothing serves."""
    line = _read_first(os.path.join(d, "serving"))
    if line is None:
        return None
    parts = line.split()
    return parts[1] if len(parts) > 1 else ""


LAND = {"nonce": ""}


def land_serving(on):
    """Mark the land directory served (a turn is running) or not.

    C1 stage 4 (review T4): every turn serves under a fresh nonce; `busy`,
    each request and each response carry it. Turning serving ON clears what a
    previous process left — a `busy` from a loop killed inside a served gate
    (it refused every `phasekit land` of the next session, exit 3), orphan
    `resp-*.json` and `req-*` — by nonce, so a live one is never clobbered."""
    d = land_dir()
    if on:
        mkdir_p(d)
        LAND["nonce"] = "%d.%d" % (os.getpid(), time.time_ns())
        keep = "-" + LAND["nonce"] + "-"
        try:
            for n in os.listdir(d):
                p = os.path.join(d, n)
                if n == "busy" and _read_first(p) != LAND["nonce"]:
                    rm_f(p)
                elif n.startswith(("req-", "resp-")) and not n[n.index("-"):].startswith(keep):
                    rm_f(p)
        except OSError:
            pass
        try:
            with open(os.path.join(d, "serving.tmp"), "w") as fh:
                fh.write("%d %s\n" % (os.getpid(), LAND["nonce"]))
            os.replace(os.path.join(d, "serving.tmp"), os.path.join(d, "serving"))
        except OSError:
            pass
    else:
        rm_f(os.path.join(d, "serving"), os.path.join(d, "busy"))
        try:
            for n in os.listdir(d):
                if n.startswith("req-"):
                    rm_f(os.path.join(d, n))
        except OSError:
            pass


def land_serve_pending():
    """Serve every request waiting in the land directory, one at a time, in
    the loop's process (design §4.3: the loop, not the model's Bash tool, runs
    the gate). Returns the number served."""
    d = land_dir()
    try:
        names = sorted(n for n in os.listdir(d) if n.startswith("req-") and n.endswith(".json"))
    except OSError:
        return 0
    served = 0
    for n in names:
        p = os.path.join(d, n)
        v = jsonio.load(p)
        rm_f(p)
        if not isinstance(v, dict) or not n.startswith("req-%s-" % LAND["nonce"]):
            continue        # not this turn's (T4): a request no live client waits on
        rid = jsonio.tostring(v.get("id", ""))
        args = [a for a in (v.get("args") or []) if isinstance(a, str)]
        busy = os.path.join(d, "busy")
        try:
            with open(busy, "w") as fh:
                fh.write(LAND["nonce"] + "\n")
        except OSError:
            pass
        rc, text = _serve_one(args)
        rm_f(busy)
        rp = os.path.join(d, "resp-%s.json" % rid)
        try:
            with open(rp + ".tmp", "w", encoding="utf-8", errors="surrogateescape") as fh:
                json.dump({"rc": rc, "output": text}, fh)
            os.replace(rp + ".tmp", rp)
        except OSError:
            pass
        served += 1
    return served


def _serve_one(args):
    """Run the gate for one land request with the loop's stdout/stderr
    captured into the response (the turn's own output streams are the
    supervisor's)."""
    cap = mktemp()
    flush()
    saved = (os.dup(1), os.dup(2))
    keep = (S.VERIFY_INVOKER, S.MODEL_ENV_REUSABLE)
    rc = 2
    try:
        fd = os.open(cap, os.O_WRONLY | os.O_TRUNC)
        os.dup2(fd, 1)
        os.dup2(fd, 2)
        os.close(fd)
        try:
            out("phasekit land: the loop runs the project gate over this tree, as its landing will.")
            S.LAND_MOVED = None
            rc = phasekit_verify(args, invoker="land")
            if rc == 0 and S.LAND_MOVED:
                # session 6 (T1): one message — the gate just said this verdict is not reused
                out("phasekit land: GREEN, not reused — the tree changed while the gate ran, so the landing runs its own gate. Stop editing, then call `phasekit land` again (or end your turn with your verdict).")
            elif rc == 0:
                out("phasekit land: GREEN — end your turn with your verdict now and change nothing; the landing reuses this verdict for this exact tree.")
            elif rc == 1:
                err("phasekit land: RED — fix what the output above names, then call `phasekit land` again (each red spends a breaker attempt, as the landing's own gate would).")
        except Exception as e:  # noqa: BLE001 — a request never takes the loop down
            err("phasekit land: the loop could not serve the request (%s)" % e)
            rc = 2
    finally:
        flush()
        os.dup2(saved[0], 1)
        os.dup2(saved[1], 2)
        os.close(saved[0])
        os.close(saved[1])
        S.VERIFY_INVOKER, S.MODEL_ENV_REUSABLE = keep
    text = ""
    try:
        with open(cap, encoding="utf-8", errors="surrogateescape") as fh:
            text = fh.read()
    except OSError:
        pass
    rm_f(cap)
    return rc, text


# --- the re-entries ------------------------------------------------------------------
def visual_changes(phase):
    """`run-until-done.sh visual-changes <phase>` (7998-8005)."""
    flush()
    boot = ("import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); "
            "runpy.run_module('phasekit_core.plan', run_name='__main__')")
    r = subprocess.run([sys.executable, "-I", "-B", "-c", boot, S.ENGINE_DIR, "visual", phase], cwd=S.ROOT_DIR)
    return r.returncode if r.returncode >= 0 else 128 - r.returncode


def reentry(first, rest):
    """The model-facing subcommands (7998-8027): every function is defined,
    nothing else has run — no iteration, no watchdog, no recovery, no branch
    move."""
    if first == "visual-changes":
        return visual_changes(rest[0] if rest else "")
    if not git_ok("rev-parse", "--is-inside-work-tree"):
        err("phasekit %s: %s is not a git working tree" % (first, S.ROOT_DIR))
        return 2
    S.ITER_START_MARKER = ""
    S.WRAPUP_SENTINEL = os.environ.get("PHASEKIT_WRAPUP_SENTINEL", "") or S.art("wrapup-requested")
    if first == "scope":
        return phasekit_scope(rest)
    if first == "land":
        return land_client(rest)
    return phasekit_verify(rest)
