"""The landing refusals: what a verdict landing (or a checkpoint) must satisfy
before the verify gate runs.

Ported in stage 1 (scripts/run-until-done.sh at 395cd98): deferral_shape_refusals
+ record (3531-3610), maintenance_scope_refusals + record (3968-4008),
verify_budget_refusals/_span + record (4010-4069), the phase bound
(4071-4249: phase_span_since, phase_partials_since, phase_sessions_since,
phase_span_label, phase_bound_counts, phase_bound_tripped, has_replan,
replan_defects, phase_bound_refusals, record_phase_bound_refusal,
export_phase_bound_state).

NOT yet ported (stage 3; docs/c1/STAGE1.md): roadmap_open_refusals,
rules_register_refusals, acceptance_ledger_refusals / keep_bad_ledger_out,
lint_refusals and their recorders, rotate_learnings. Each keeps the bash's
inert guard (the feature is off: return at once, same output); when the
feature is ON, the port prints one loud `C1 stage 1:` line and refuses
nothing — never silent.
"""

import os
import re

from . import jsonio, gate, ledger, commit, recover, landing
from .ctx import S, out, err, git, git_ok, git_out, mktemp_d

_NOT_PORTED_SAID = set()


def _not_ported(name, why):
    if name in _NOT_PORTED_SAID:
        return
    _NOT_PORTED_SAID.add(name)
    err("run-until-done: C1 stage 1: %s is not yet ported to phasekit_core (%s) — nothing refused by it this run." % (name, why))


def _riding_records():
    """The approval-class records this landing carries (the loop every
    refusal opens with)."""
    recs = []
    for f in ("phase-approval.json", "project-complete.json"):
        p = S.art(f)
        if not os.path.isfile(p) or not recover.artifact_never_landed(p):
            continue
        if f == "project-complete.json" and not landing.completion_record_rides():
            continue
        recs.append(p)
    return recs


def _record_once(label, lines, head, body):
    err(head)
    for ln in lines.split("\n"):
        err("  " + ln)
    gate.record_commit_refusal(label, lines + "\n" + body)


# --- deferral shape -------------------------------------------------------------
def deferral_shape_refusals():
    """deferral_shape_refusals (3531-3588)."""
    lines = []
    files = []
    for f in ("phase-approval.json", "project-complete.json"):
        p = S.art(f)
        if not os.path.isfile(p) or not recover.artifact_never_landed(p):
            continue
        if f == "project-complete.json" and not landing.completion_record_rides():
            continue
        obj = jsonio.load(p)
        if isinstance(obj, dict) and obj.get("deferrals") is not None and not isinstance(obj["deferrals"], list):
            lines.append("artifacts/%s: `deferrals` is not an array of {item, reason, suggested_task} objects" % f)
            continue
        if not (isinstance(obj, dict) and isinstance(jsonio.alt(obj.get("deferrals"), []), list)):
            continue
        files.append((p, obj))
    if not files:
        # the not-an-array lines are the bash's `echo`s, printed before this return
        return "\n".join(lines)
    try:
        base = commit._ledger_base(quiet=True)
    except Exception:  # noqa: BLE001 — the bash's `2>/dev/null || true`
        base = {"open": [], "closed": []}
    opened = jsonio.alt(base.get("open"), []) or []
    closed = [jsonio.tostring(x) for x in (jsonio.alt(base.get("closed"), []) or [])]
    for p, obj in files:
        rec = "artifacts/" + os.path.basename(p)
        for i, e in enumerate(jsonio.alt(obj.get("deferrals"), []) or []):
            bad_item = (not isinstance(e, dict) or not isinstance(jsonio.alt(e.get("item"), None), str)
                        or len(re.sub(r"^\s+|\s+$", "", e["item"])) == 0)
            if not bad_item:
                continue
            if isinstance(e, dict):
                k = jsonio.alt(e.get("key"), None)
                if k is not None:
                    ks = jsonio.tostring(k)
                    match = [x for x in opened if isinstance(x, dict) and jsonio.tostring(jsonio.alt(x.get("key"), "")) == ks]
                    first = match[0] if match else None
                    if not (ks not in closed and first != e):
                        continue
            if not isinstance(e, dict):
                lines.append("%s: deferrals[%d] is not an object" % (rec, i))
            else:
                ks = jsonio.tostring(jsonio.alt(e.get("key"), ""))
                who = ("key %s" % jsonio.tostring(e["key"])) if len(ks) > 0 else "deferrals[%d] (no key)" % i
                fields = ", ".join(k for k in sorted(e.keys()) if k != "key_derived")
                lines.append("%s: deferral %s has no `item` (its fields: %s)" % (rec, who, fields))
    return "\n".join(lines)


def record_deferral_shape_refusal(text):
    """record_deferral_shape_refusal (3590-3610)."""
    lines = "\n".join(text.split("\n")[:20])
    _record_once("deferral entries without item (approval-deferrals)", lines,
                 "run-until-done: REFUSED — deferral entries without an `item` (approval-deferrals):",
                 "Every deferral entry needs a non-empty `item` naming what was deferred (its AC number when it maps to a criterion) — the contract shape is {item, reason, suggested_task} plus a key (contracts/interface.json approval-deferrals). A supervisor cannot import an entry without one, so it would never reach the planner or the operator. Edit the record(s) named above: give each named entry an `item` (`summary` is not read; keep its key), then end your turn — the loop retries the landing.")


# --- the not-yet-ported landing rules (guards only) -----------------------------------
def roadmap_open_refusals():
    """roadmap_open_refusals (3612-3675): guard only in stage 1."""
    if not os.path.isfile(os.path.join(S.ROOT_DIR, "docs/ROADMAP.md")):
        return ""
    _not_ported("roadmap_open_refusals", "docs/ROADMAP.md is present")
    return ""


def rules_register_refusals():
    """rules_register_refusals (3701-3749): guard only in stage 1."""
    reg = os.path.join(S.ROOT_DIR, "docs/project/RULES.md")
    named = any(isinstance(jsonio.load(p), dict) and jsonio.load(p).get("rules_touched") is not None
                for p in _riding_records())
    if not os.path.exists(reg) and not os.path.islink(reg) and not named:
        return ""
    _not_ported("rules_register_refusals", "a rules register or rules_touched is present")
    return ""


def acceptance_ledger_refusals(mode=""):
    """acceptance_ledger_refusals (3751-3795): guard only in stage 1."""
    ledger_f = os.path.join(S.ROOT_DIR, "docs/acceptance.json")
    if not os.path.exists(ledger_f):
        base = git_out("rev-parse", "HEAD")  # C1 stage 1: acceptance_ledger_base is not ported
        if not base or not git_ok("-C", S.ROOT_DIR, "cat-file", "-e", base + ":docs/acceptance.json"):
            return ""
    _not_ported("acceptance_ledger_refusals", "docs/acceptance.json is present")
    return ""


def keep_bad_ledger_out():
    """keep_bad_ledger_out (3814-3822)."""
    if git_ok("-C", S.ROOT_DIR, "diff", "--cached", "--quiet", "--", "docs/acceptance.json"):
        return
    acceptance_ledger_refusals()


def maintenance_scope_refusals(mode=""):
    """maintenance_scope_refusals (3968-3991)."""
    if S.ITERATION_MODE != "maintenance":
        return ""
    if mode == "working":
        added = git_out("ls-files", "--others", "--exclude-standard")
    else:
        added = git_out("diff", "--cached", "--name-only", "--diff-filter=A")
    lines = []
    import fnmatch
    for p in added.split("\n"):
        if not p:
            continue
        if any(fnmatch.fnmatchcase(p, g) for g in ("*/tests/*", "*/test/*", "*/__tests__/*", "*/fixtures/*",
                                                     "*.test.*", "*.spec.*", "*/test_*.py", "*_test.py")):
            continue
        if any(fnmatch.fnmatchcase(p, g) for g in ("src/*", "app/*", "server/*", "packages/*", "orchestrator/*", "worker/*")):
            lines.append("%s: added under a code root in a maintenance iteration (additions there belong to a product iteration)" % p)
    return "\n".join(lines)


def record_maintenance_scope_refusal(text):
    """record_maintenance_scope_refusal (3993-4008)."""
    lines = "\n".join(text.split("\n")[:20])
    _record_once("maintenance-scope", lines,
                 "run-until-done: REFUSED — a maintenance iteration adds no file under a code root:",
                 "This iteration runs in MAINTENANCE mode (PHASEKIT_ITERATION_MODE=maintenance, the supervisor's grade): it is bounded to docs, tests, ledgers, learnings, contracts, gate scripts and lint-baseline paydown — it may edit and delete under a code root, and may add tests, docs, fixtures and artifacts, but it adds nothing under src/ app/ server/ packages/ orchestrator/ worker/. Remove the added file(s) above (a module split that needs a new file is a product iteration's work: write artifacts/phase-blocked.json saying so instead), THEN RE-WRITE THE RECORD YOU WROTE (same content is fine): the loop lands only a verdict written after this refusal. End your turn — the loop retries the landing.")


def verify_budget_span():
    """verify_budget_span (4039-4050)."""
    span = int(S.DEADLINE_SPAN or 0)
    if span <= 0:
        v = jsonio.load(os.path.join(S.ARTIFACTS_DIR, "logs", "cost-ledger.json"))
        s = 0
        if isinstance(v, dict):
            sess = jsonio.alt(v.get("sessions"), [])
            if isinstance(sess, list) and sess and isinstance(sess[-1], dict):
                s = jsonio.alt(sess[-1].get("bound_s"), 0)
        s = jsonio.raw(s)
        span = int(s) if s.isdigit() else 0
    return span


def verify_budget_refusals():
    """verify_budget_refusals (4010-4037)."""
    f = S.art("project-complete.json")
    span = verify_budget_span()
    if span <= 0 or not os.path.isfile(f) or not recover.artifact_never_landed(f):
        return ""
    if not landing.completion_record_rides():
        return ""
    g90 = ledger.cost_p90("g_full")
    if g90 == "":
        return ""
    cap = span // 4
    if not int(g90) > cap:
        return ""

    def has_key(obj, field):
        arr = jsonio.alt(obj.get(field), []) if isinstance(obj, dict) else []
        return isinstance(arr, list) and "full-tier-over-budget" in [
            jsonio.tostring(jsonio.alt(x.get("key"), "")) for x in arr if isinstance(x, dict)]
    if has_key(jsonio.load(f), "deferrals") or has_key(jsonio.load(S.art("phase-approval.json")), "deferrals"):
        return ""
    if has_key(jsonio.load(S.art("deferrals.json")), "open"):
        return ""
    r = git("show", "HEAD:artifacts/deferrals.json")
    if r.returncode == 0 and has_key(jsonio.loads(r.stdout), "open"):
        return ""
    return ("the full verify tier's measured P90 is %ss, over 25%% of this session's bound (%ss; the budget is %ss), and the completion record carries no deferral with key full-tier-over-budget"
            % (g90, span, cap))


def record_verify_budget_refusal(line):
    """record_verify_budget_refusal (4052-4069)."""
    g90 = ledger.cost_p90("g_full")
    cap = verify_budget_span() // 4
    err("run-until-done: REFUSED — the completion does not fit its session: " + line)
    gate.record_commit_refusal("verify-budget", line + "\n" + (
        "The full verify tier no longer fits the session (docs/QUALITY_GATES.md \"Verify budget\"): its measured P90 (%ss, artifacts/logs/cost-ledger.json) is over 25%% of the bound (%ss). The work is done; the suite is the debt, and a completion names it so the supervisor can file the diet as maintenance work. Add this entry to the \"deferrals\" array of artifacts/project-complete.json (keep every other entry):\n"
        "  {\"key\": \"full-tier-over-budget\", \"item\": \"the full verify tier takes %s s at P90, over 25%% of the session bound (%s s)\", \"reason\": \"measured by the loop's cost ledger; the suite needs a diet by measured duration (docs/QUALITY_GATES.md 'Verify budget', phasekit tests report)\", \"severity\": \"MAJOR\", \"suggested_task\": \"split or diet the full tier until its P90 is under %s s\"}\n"
        "A key already open in artifacts/deferrals.json is not asked for again. Phase commits are never refused for this. THEN RE-WRITE THE RECORD (the entry above is the change): the loop lands only a verdict written after this refusal. End your turn — the loop retries the landing."
        % (g90, cap, g90, cap, cap)))


def lint_refusals(mode="working"):
    """lint_refusals (3869-3943): the tool-missing guard only in stage 1."""
    tool = os.path.join(S.ENGINE_DIR or S.ROOT_DIR, "scripts", "phasekit-lint.py")
    if not os.path.isfile(tool):
        err("run-until-done: WARN — landing rules check skipped: %s is missing" % tool)
        return ""
    _not_ported("lint_refusals", "scripts/phasekit-lint.py is present")
    return ""


def landing_refusals():
    """The verdict-landing refusal chain of _commit_from_artifact (2266-2330),
    in the bash's order: (check, record) pairs."""
    return [
        (deferral_shape_refusals, record_deferral_shape_refusal),
        (roadmap_open_refusals, lambda t: None),
        (rules_register_refusals, lambda t: None),
        (acceptance_ledger_refusals, lambda t: None),
        (maintenance_scope_refusals, record_maintenance_scope_refusal),
        (verify_budget_refusals, record_verify_budget_refusal),
        (lambda: lint_refusals("update"), lambda t: None),
    ]


LEARNINGS_BUDGET_BYTES = 12288   # run-until-done.sh LEARNINGS_BUDGET_BYTES (v0.19.5)


def rotate_learnings():
    """rotate_learnings (1886-2091): guard only in stage 1."""
    active = os.path.join(S.ROOT_DIR, "docs/LEARNINGS.md")
    if not os.path.isfile(active) or os.path.islink(active):
        return
    try:
        sz = os.path.getsize(active)
    except OSError:
        return
    if sz <= LEARNINGS_BUDGET_BYTES:
        return
    _not_ported("rotate_learnings", "docs/LEARNINGS.md is over its 12288-byte budget")


# --- the phase bound ----------------------------------------------------------------
def phase_span_since():
    """phase_span_since (4096-4112)."""
    a = git_out("log", "-n", "1", "--format=%H", "HEAD", "--", S.art("phase-approval.json"), S.art("project-complete.json"))
    b = ""
    for line in git_out("log", "-n", "400", "--format=%H%x09%(trailers:key=Phasekit-Kind,valueonly,separator=%x2C)", "HEAD").split("\n"):
        parts = line.split("\t")
        if len(parts) >= 2 and parts[1] in ("intake", "replan"):
            b = parts[0]
            break
    if a and b:
        def cnt(x):
            v = git_out("rev-list", "--count", "--first-parent", "%s..HEAD" % x)
            return int(v) if v.isdigit() else 0
        if cnt(b) < cnt(a):
            a = b
    elif not a:
        a = b
    if not a:
        a = commit.iteration_base_sha(commit.supervising_iteration_label())
    return a


def phase_partials_since(since):
    n = git_out("rev-list", "--count", "--first-parent", "--no-merges", "%s..HEAD" % since)
    return int(n) if n.isdigit() else 0


def phase_sessions_since(since):
    """phase_sessions_since (4126-4139)."""
    import calendar
    import time as _t
    t = git_out("log", "-1", "--format=%ct", since)
    if not t.isdigit():
        return 0
    t = int(t)
    v = jsonio.load(os.path.join(S.ARTIFACTS_DIR, "logs", "cost-ledger.json"))
    if not isinstance(v, dict):
        return 0
    n = 0
    for s in jsonio.alt(v.get("sessions"), []) or []:
        if not isinstance(s, dict):
            continue
        if S.COST_SESSION_ID and jsonio.tostring(jsonio.alt(s.get("id"), "")) == S.COST_SESSION_ID:
            continue
        try:
            ts = calendar.timegm(_t.strptime(jsonio.tostring(jsonio.alt(s.get("started_at"), "")), "%Y-%m-%dT%H:%M:%SZ"))
        except ValueError:
            ts = 0
        if ts > t:
            n += 1
    return n


def phase_span_label(since, f=""):
    """phase_span_label (4141-4151)."""
    p = commit.verdict_phase_id(f) if f else ""
    if not p and since:
        for line in git_out("log", "--first-parent", "--no-merges",
                            "--format=%(trailers:key=Phasekit-Phase,valueonly,separator=%x2C)", "%s..HEAD" % since).split("\n"):
            if line.split():
                p = line
                break
    return ("phase %s" % p) if p else "the phase in flight"


def phase_bound_counts():
    since = phase_span_since()
    if not since:
        return None
    return since, phase_partials_since(since), phase_sessions_since(since)


def phase_bound_tripped(partials, sessions):
    return ((S.PHASE_BOUND_PARTIALS > 0 and partials >= S.PHASE_BOUND_PARTIALS)
            or (S.PHASE_BOUND_SESSIONS > 0 and sessions >= S.PHASE_BOUND_SESSIONS))


def has_replan(f):
    """has_replan (4167-4171)."""
    obj = jsonio.load(f) if f and os.path.isfile(f) else None
    return isinstance(obj, dict) and "replan" in obj


def replan_defects(f, mode="staged"):
    """replan_defects (4173-4200)."""
    obj = jsonio.load(f) or {}
    rp = obj.get("replan")
    if not isinstance(rp, dict):
        return 'replan is not an object: {"kind": "append" | "recut", "phases": [...], "why": "..."}'
    lines = []
    kind = jsonio.tostring(jsonio.alt(rp.get("kind"), ""))
    if kind not in ("append", "recut"):
        lines.append("replan.kind is '%s', not append or recut" % kind)
    phases = jsonio.alt(rp.get("phases"), None)
    if not isinstance(phases, list):
        lines.append("replan.phases is not an array of phase ids")
    elif kind == "append" and not len(phases) > 0:
        lines.append("replan.phases is empty: an append names the phases it adds")
    why = jsonio.alt(rp.get("why"), "")
    if not (isinstance(why, str) and len(re.sub(r"\s", "", why)) > 0):
        lines.append("replan.why is missing: one sentence on why the plan no longer fits the phase")
    if mode == "working":
        if not (git_out("diff", "--name-only", "HEAD", "--", "docs/PHASES.md") or git_out("ls-files", "--others", "--exclude-standard", "--", "docs/PHASES.md")):
            lines.append("the record says replan but docs/PHASES.md is unchanged")
    else:
        if not git_out("diff", "--cached", "--name-only", "--", "docs/PHASES.md"):
            lines.append("the record says replan but docs/PHASES.md did not change in this commit")
    return "\n".join(lines)


def phase_bound_refusals(f="", mode="staged"):
    """phase_bound_refusals (4202-4219)."""
    if f and has_replan(f):
        d = replan_defects(f, mode)
        if d:
            return "the re-plan is not one the loop can accept: " + "; ".join(d.split("\n"))
        return ""
    counts = phase_bound_counts()
    if not counts:
        return ""
    since, partials, sessions = counts
    if not phase_bound_tripped(partials, sessions):
        return ""
    label = phase_span_label(since, f)
    return ("%s has landed %d partial commit(s) over %d earlier session(s) since %s (bounds: %d partials / %d sessions) and this checkpoint carries no re-plan"
            % (label, partials, sessions, since[:12], S.PHASE_BOUND_PARTIALS, S.PHASE_BOUND_SESSIONS))


def record_phase_bound_refusal(line):
    """record_phase_bound_refusal (4221-4236)."""
    err("run-until-done: REFUSED — the phase bound: " + line)
    gate.record_commit_refusal("phase-bound", line + "\n" + (
        "The plan for this phase no longer fits it (docs/QUALITY_GATES.md \"Major but self-resolvable discovered work\"): %d partial commits or %d sessions under one acceptance is the bound, and grinding more partials under the same acceptance is refused. Write artifacts/phase-update.json with a re-plan AND change docs/PHASES.md in the same turn — either APPEND follow-on phases (what this phase keeps is approvable alone; the rest moves to new phase sections) or RE-CUT this phase's acceptance so a part can approve now:\n"
        "  {\"phase\": \"<this phase>\", \"replan\": {\"kind\": \"append\" | \"recut\", \"phases\": [\"<the phase ids added or re-cut>\"], \"why\": \"<one sentence: why the plan no longer fits>\"}, \"suggested_commit_message\": \"Phase <id> re-planned: <what moved>\"}\n"
        "The loop commits that re-plan checkpoint (trailer Phasekit-Kind: replan) and the counters start again from it. A verdict (phase-approval.json, project-complete.json) is never refused for this: a phase that can approve now should. End your turn — the loop retries the commit."
        % (S.PHASE_BOUND_PARTIALS, S.PHASE_BOUND_SESSIONS)))


def export_phase_bound_state():
    """export_phase_bound_state (4238-4249)."""
    for k in ("PHASEKIT_PHASE_PARTIALS", "PHASEKIT_PHASE_SESSIONS", "PHASEKIT_PHASE_LABEL"):
        os.environ.pop(k, None)
    counts = phase_bound_counts()
    if not counts:
        return
    since, partials, sessions = counts
    os.environ["PHASEKIT_PHASE_PARTIALS"] = str(partials)
    os.environ["PHASEKIT_PHASE_SESSIONS"] = str(sessions)
    os.environ["PHASEKIT_PHASE_LABEL"] = phase_span_label(since)
    os.environ["PHASEKIT_PHASE_BOUND_PARTIALS"] = str(S.PHASE_BOUND_PARTIALS)
    os.environ["PHASEKIT_PHASE_BOUND_SESSIONS"] = str(S.PHASE_BOUND_SESSIONS)
