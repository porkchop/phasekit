"""The deadline watchdog: sentinel at T-L, take-control at T-T_y, the
last-resort wip at T-60 s — a forked child process, as the bash's forked
subshell was (it watches the loop's pid and exits when the loop is gone; the
loop's exit trap kills it).

Ported from scripts/run-until-done.sh at 395cd98: compute_wrapup_lead
(6707-6745), claude_turn_pid (7027-7048), deadline_take_control
(7050-7085), arm_deadline_watchdog (7087-7177), cost_session_begin
(7179-7213), cost_session_record/update (6617-6629).
"""

import os
import signal
import sys
import time

from . import jsonio, ledger, recover, wrapup
from .ctx import S, out, now_iso, now_s, mkdir_p


def compute_wrapup_lead(span):
    """compute_wrapup_lead (6707-6745): (lead, take_control, uncapped, cap)."""
    g = int(ledger.cost_value("g_full"))
    w = int(ledger.cost_value("w"))
    m = int(ledger.cost_value("m"))
    r = int(ledger.cost_value("r"))
    floor = 300
    ty = g + w + 60
    lu = ty + m
    if S.ITERATION_MODE == "light":
        lu += r
    cap = span * 25 // 100
    if cap < floor:
        lead = floor
        if lead > span // 2:
            lead = span // 2
    else:
        lead = min(max(lu, floor), cap)
    ov = os.environ.get("PHASEKIT_WRAPUP_LEAD_SECONDS", "")
    if ov and ov.isdigit():
        lead = int(ov)
    window = 60 if lead >= 180 else lead // 3
    if ty > lead - window:
        ty = lead - window
    lr = os.environ.get("PHASEKIT_LASTRESORT_LEAD_SECONDS", "") or "60"
    lr = int(lr) if lr.isdigit() else 60
    if ty <= lr:
        ty = 0
    return lead, ty, lu, cap


def cost_session_record(sid, rec):
    """cost_session_record (6617-6623)."""
    def f(cur):
        cur["schema"] = 1
        sess = [x for x in (cur.get("sessions") or []) if not (isinstance(x, dict) and x.get("id") == sid)]
        sess.append(dict(rec, id=sid))
        cur["sessions"] = sess[-20:]
        return cur
    ledger._cost_write(f)


def cost_session_update(sid, rec):
    """cost_session_update (6625-6629)."""
    def f(cur):
        cur["sessions"] = [dict(x, **rec) if isinstance(x, dict) and x.get("id") == sid else x
                           for x in (cur.get("sessions") or [])]
        return cur
    ledger._cost_write(f)


def cost_session_begin(span, lead, ty, lu, cap):
    """cost_session_begin (7179-7213): the `phasekit-cost:` line."""
    at_cap = lu > cap
    g = ledger.cost_p90("g_full")
    heavy = g != "" and (lu > cap or int(g) * 1000 > span * 125)
    v = jsonio.load(os.path.join(S.ARTIFACTS_DIR, "logs", "cost-ledger.json"))
    recent = 0
    if isinstance(v, dict):
        recent = sum(1 for x in (v.get("sessions") or [])[-4:] if isinstance(x, dict) and x.get("heavy") is True)
    S.COST_SESSION_ID = "%s-%d" % (time.strftime("%Y%m%dT%H%M%SZ", time.gmtime()), os.getpid())
    samples = {}
    if isinstance(v, dict) and isinstance(v.get("samples"), dict):
        samples = {k: (len(x) if isinstance(x, list) else 0) for k, x in v["samples"].items()}

    def num(s):
        return None if s == "" else int(s)
    line = {"schema": 1, "mode": S.ITERATION_MODE, "bound_s": span, "lead_s": lead, "take_control_s": ty,
            "lead_uncapped_s": lu, "lead_cap_s": cap, "at_cap": at_cap, "heavy": heavy,
            "heavy_in_previous_4": recent,
            "p90_s": {k: num(ledger.cost_p90(k)) for k in ("g_full", "g_fast", "w", "m", "r", "pass")},
            "samples": samples}
    out("phasekit-cost: " + jsonio.dumps_c(line))
    if at_cap:
        out("phasekit-cost: the lead this project's close-out needs (%ds) is over the cap (%ds = 25%% of the bound) — the lead stays at the cap (fork F1); the full tier needs to be split by measured duration (docs/QUALITY_GATES.md \"Verify budget\")" % (lu, cap))
    rec = {"started_at": now_iso()}
    for k in ("mode", "bound_s", "lead_s", "take_control_s", "lead_uncapped_s", "lead_cap_s", "at_cap", "heavy"):
        rec[k] = line[k]
    rec["exit"] = "running"
    rec["passes"] = 0
    cost_session_record(S.COST_SESSION_ID, rec)


def claude_turn_pid():
    """claude_turn_pid (7027-7048): (pid, role) or None."""
    try:
        parts = open(S.art("logs/claude.pid")).read().split()
    except OSError:
        return None
    if not parts or not parts[0].isdigit():
        return None
    pid, role = int(parts[0]), (parts[1] if len(parts) > 1 else "?")
    try:
        os.kill(pid, 0)
    except OSError:
        return None
    try:
        with open("/proc/%d/cmdline" % pid, "rb") as fh:
            args = fh.read().split(b"\0")
        a0 = os.path.basename(args[0].decode("utf-8", "replace")) if args else ""
        a1 = os.path.basename(args[1].decode("utf-8", "replace")) if len(args) > 1 else ""
        if a0 != "claude" and not (a0 in ("node", "bash", "sh") and a1 == "claude"):
            return None
    except OSError:
        pass
    return pid, role


def deadline_take_control(which, tminus):
    """deadline_take_control (7050-7085)."""
    turn = claude_turn_pid()
    if not turn:
        return
    pid, role = turn
    if which == "builder" and role == "light-review":
        return
    if recover.boundary_complete():
        return
    try:
        jsonio.write(S.art("logs/.deadline-yield"),
                     {"took_control": True, "at": now_iso(), "t_minus_s": int(tminus), "pid": pid, "turn": role})
    except OSError:
        out("deadline watchdog: WARN — could not write artifacts/logs/.deadline-yield; ending the turn anyway (the loop reads the take-control from its own plan and says so)")
    if not os.path.isfile(S.WRAPUP_SENTINEL):
        try:
            open(S.WRAPUP_SENTINEL, "a").close()
        except OSError:
            pass
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    out("deadline watchdog: took control at T-%ss — the model had not yielded; its turn was ended (SIGTERM to claude pid %d, turn %s); the loop lands what is verified" % (tminus, pid, role))
    for _ in range(30):
        try:
            os.kill(pid, 0)
        except OSError:
            return
        time.sleep(0.5)
    out("deadline watchdog: claude pid %d is still alive 15s after SIGTERM — the last-resort commit remains the backstop" % pid)


WATCHDOG_PID = [0]


def _child(parent, deadline, lead, ty, tcb, lastresort, arm_at):
    def alive():
        try:
            os.kill(parent, 0)
            return True
        except OSError:
            return False

    def sleep_until(target):
        while True:
            left = target - now_s()
            if left <= 0:
                return
            if not alive():
                os._exit(0)
            time.sleep(min(left, 15))
    if lead > 0:
        sleep_until(arm_at)
        if not alive():
            os._exit(0)
        if not os.path.isfile(S.WRAPUP_SENTINEL):
            try:
                open(S.WRAPUP_SENTINEL, "a").close()
                out("deadline watchdog: wrap-up sentinel self-armed at T-%ds" % lead)
            except OSError:
                pass
    if tcb > 0:
        sleep_until(deadline - tcb)
        if not alive():
            os._exit(0)
        deadline_take_control("builder", tcb)
    if ty > 0:
        sleep_until(deadline - ty)
        if not alive():
            os._exit(0)
        deadline_take_control("any", ty)
    if lastresort <= 0:
        os._exit(0)
    sleep_until(deadline - lastresort)
    if not alive():
        os._exit(0)
    if S.COST_SESSION_ID:
        cost_session_update(S.COST_SESSION_ID, {"exit": "killed"})
    if os.path.isfile(S.art(".wrapup-in-progress")):
        out("deadline watchdog: wrap-up commit in progress — standing down")
        os._exit(0)
    if os.path.isfile(S.art("logs/.landing-in-flight")):
        out("deadline watchdog: the loop's own landing is in flight — standing down (a kill now leaves its verdicts on disk for the next start's verify-gated landing)")
        os._exit(0)
    wrapup.deadline_lastresort_commit()
    os._exit(0)


def arm_deadline_watchdog(deadline):
    """arm_deadline_watchdog (7087-7177)."""
    span = deadline - now_s()
    if span <= 0:
        return
    lead, ty, lu, cap = compute_wrapup_lead(span)
    lr = os.environ.get("PHASEKIT_LASTRESORT_LEAD_SECONDS", "") or "60"
    lastresort = int(lr) if lr.isdigit() else 60
    tcb = 0
    if S.ITERATION_MODE == "light" and ty > 0:
        bwin = 60 if lead >= 180 else lead // 3
        tcb = ty + int(ledger.cost_value("r"))
        if tcb > lead - bwin:
            tcb = lead - bwin
        if not tcb > ty:
            tcb = 0
    S.DEADLINE_LEAD, S.DEADLINE_TAKE_CONTROL, S.DEADLINE_BUILDER_TAKE_CONTROL, S.DEADLINE_SPAN = lead, ty, tcb, span
    os.environ["PHASEKIT_TAKE_CONTROL_SECONDS"] = str(ty)
    os.environ["PHASEKIT_BUILDER_TAKE_CONTROL_SECONDS"] = str(tcb)
    arm_at = deadline - lead
    out("deadline watchdog: armed — sentinel at T-%ds, last-resort commit at T-%ds (span %ds), take control at T-%ds%s"
        % (lead, lastresort, span, ty, (" (build turn T-%ds)" % tcb) if tcb > 0 else ""))
    cost_session_begin(span, lead, ty, lu, cap)
    mkdir_p(S.art("logs"))
    parent = os.getpid()
    sys.stdout.flush()
    sys.stderr.flush()
    # C1-DEVIATION 6: a forked Python child stands in for the forked bash subshell.
    pid = os.fork()
    if pid == 0:
        try:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)      # C1 stage 4 (L1): not the loop's TERM handler
            fd = os.open(S.art("logs/deadline-watchdog.log"), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            nul = os.open(os.devnull, os.O_RDONLY)
            os.dup2(nul, 0)
            os.dup2(fd, 1)
            os.dup2(fd, 2)
            _child(parent, deadline, lead, ty, tcb, lastresort, arm_at)
        except BaseException:  # noqa: BLE001 — a watchdog never takes the loop down
            pass
        os._exit(0)
    WATCHDOG_PID[0] = pid


def stop():
    """The exit trap's half (7217-7220): kill and reap the watchdog."""
    pid = WATCHDOG_PID[0]
    if not pid:
        return
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError:
        pass
    try:
        os.waitpid(pid, 0)
    except OSError:
        pass
    WATCHDOG_PID[0] = 0
