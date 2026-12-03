"""The cost ledger (artifacts/logs/cost-ledger.json) — the part the landing
needs: samples and their P90s.

Ported from scripts/run-until-done.sh at 395cd98: _cost_write (6550-6576),
cost_sample (6578-6583), cost_count (6585-6590), cost_p90 (6592-6600),
cost_value (6602-6615). The session record, the `phasekit-cost:` line and the
memo line are stage 2 (docs/c1/STAGE1.md).
"""

import fcntl
import os
import time

from . import jsonio
from .ctx import S, err

_WARNED = [False]


def _file():
    return os.path.join(S.ARTIFACTS_DIR, "logs", "cost-ledger.json")


def _cost_write(fn):
    logs = os.path.join(S.ARTIFACTS_DIR, "logs")
    try:
        os.makedirs(logs, exist_ok=True)
    except OSError:
        pass
    tmp = os.path.join(logs, ".cost-ledger.%d.tmp" % os.getpid())
    lock = os.path.join(logs, ".cost-ledger.lock")
    ok = False
    lfd = None
    try:
        try:
            lfd = os.open(lock, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
            deadline = time.monotonic() + 5
            while True:
                try:
                    fcntl.flock(lfd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        break
                    time.sleep(0.05)
        except OSError:
            lfd = None
        try:
            cur = jsonio.load(_file())
            if not isinstance(cur, dict):
                cur = {}
            new = fn(cur)
            with open(tmp, "w", encoding="utf-8") as fh:
                fh.write(jsonio.dumps(new) + "\n")
            os.replace(tmp, _file())
            ok = True
        except (OSError, ValueError, TypeError):
            ok = False
    finally:
        if lfd is not None:
            os.close(lfd)
    if not ok:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        if not _WARNED[0]:
            _WARNED[0] = True
            err("phasekit-cost: WARN — artifacts/logs/cost-ledger.json could not be written; this session's samples are lost (priors stand in)")


def cost_sample(metric, value):
    """cost_sample: append, keep the last 20."""
    if not str(value).isdigit():
        return

    def f(cur):
        cur["schema"] = 1
        samples = cur.get("samples")
        if not isinstance(samples, dict):
            samples = {}
        arr = samples.get(metric)
        arr = list(arr) if isinstance(arr, list) else []
        arr.append(int(value))
        samples[metric] = arr[-20:]
        cur["samples"] = samples
        return cur
    _cost_write(f)


def cost_count(metric):
    v = jsonio.load(_file())
    arr = jsonio.get(v, "samples", metric) if isinstance(v, dict) else None
    return len(arr) if isinstance(arr, list) else 0


def cost_p90(metric):
    """cost_p90: the P90 (floor) of the samples, "" when none."""
    v = jsonio.load(_file())
    if not isinstance(v, dict):
        return ""
    arr = jsonio.get(v, "samples", metric)
    if not isinstance(arr, list):
        return ""
    nums = sorted(x for x in arr if isinstance(x, (int, float)) and not isinstance(x, bool))
    if not nums:
        return ""
    idx = ((len(nums) * 9) + 9) // 10 - 1
    val = int(nums[idx] // 1)
    return str(val) if val >= 0 else ""


def cost_value(metric):
    """cost_value: the measured P90, else the prior."""
    v = cost_p90(metric)
    if v != "":
        return v
    if metric == "g_full":
        return "300"
    if metric == "g_fast":
        return "60"
    if metric == "w":
        return "60"
    if metric == "m":
        return str(int(cost_value("g_full")) + 120)
    if metric == "r":
        return str(int(cost_value("g_full")) + 300)
    if metric.startswith("l_"):     # C1 stage 4 (T6): a served gate's prior is the loop gate's
        return cost_value("g_" + metric[2:])
    return "0"
