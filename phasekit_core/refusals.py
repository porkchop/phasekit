"""The landing refusals: what a verdict landing (or a checkpoint) must satisfy
before the verify gate runs (scripts/run-until-done.sh at 395cd98).

Stage 1: deferral_shape_refusals + record (3531-3610), maintenance_scope_refusals
+ record (3968-4008), verify_budget_refusals/_span + record (4010-4069), the
phase bound (4071-4249: phase_span_since, phase_partials_since,
phase_sessions_since, phase_span_label, phase_bound_counts,
phase_bound_tripped, has_replan, replan_defects, phase_bound_refusals,
record_phase_bound_refusal, export_phase_bound_state).

Stage 3B: roadmap_open_refusals + record (3612-3699), rules_register_refusals
+ record (3701-3749, 4292-4320), acceptance_ledger_refusals /
acceptance_ledger_base / keep_bad_ledger_out + record (3751-3850),
lint_refusals + record (3869-3966), rotate_learnings (1886-2091; its program
is phasekit_core/learnings.py), and the `once` dedupe of every record_*
(C1-DEVIATION 4 closed). The four checkers run IN PROCESS (run_tool).
"""

import os
import re

from . import jsonio, gate, ledger, commit, recover, landing, journal
from .ctx import S, out, err, flush, git, git_ok, git_out, mktemp_d, rm_f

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


def record_deferral_shape_refusal(text, once=""):
    """record_deferral_shape_refusal (3590-3610)."""
    lines = "\n".join(text.split("\n")[:20])
    _record("deferral entries without item (approval-deferrals)", lines,
            "run-until-done: REFUSED — deferral entries without an `item` (approval-deferrals):",
            "Every deferral entry needs a non-empty `item` naming what was deferred (its AC number when it maps to a criterion) — the contract shape is {item, reason, suggested_task} plus a key (contracts/interface.json approval-deferrals). A supervisor cannot import an entry without one, so it would never reach the planner or the operator. Edit the record(s) named above: give each named entry an `item` (`summary` is not read; keep its key), then end your turn — the loop retries the landing.",
            once)


# --- the tools, in process (design §6) --------------------------------------------
def run_tool(tool, argv, stdin_text=None):
    """`python3 <tool> <argv…>` (the bash's call of each landing checker), run IN
    PROCESS (design §6): the tool runs as `__main__` with sys.argv set, its
    stdout/stderr captured, stdin fed from `stdin_text`. Returns (exit code,
    stdout, stderr). A SystemExit is the exit code (argparse's 2 included);
    any other exception is exit 1 with its traceback on the captured stderr —
    what the interpreter would have done. Every checker (the roadmap reader,
    phasekit-rules.py, -spec.py, -lint.py) is import-safe: no module-level work but
    constants; `phasekit-lint.py`'s one module global (_SCAFFOLD_PATHS) is
    reset by each call, and each run loads a fresh module anyway.
    C1-DEVIATION 13: the tool runs under the loop's interpreter flags (`-I -B`:
    no PYTHON* environment, no user site, no bytecode) where the bash's
    `python3 <tool>` honoured them."""
    import contextlib
    import io
    import runpy
    import sys
    import traceback
    o, e = io.StringIO(), io.StringIO()
    saved = (sys.argv, sys.stdin)
    sys.argv = [tool, *argv]
    sys.stdin = io.StringIO(stdin_text if stdin_text is not None else "")
    rc = 0
    flush()
    try:
        with contextlib.redirect_stdout(o), contextlib.redirect_stderr(e):
            try:
                runpy.run_path(tool, run_name="__main__")
            except SystemExit as x:
                if x.code is None:
                    rc = 0
                elif isinstance(x.code, int):
                    rc = x.code & 0xFF
                else:
                    print(x.code, file=sys.stderr)
                    rc = 1
            except Exception:  # noqa: BLE001 — the interpreter's own: traceback, exit 1
                traceback.print_exc()
                rc = 1
    finally:
        sys.argv, sys.stdin = saved
    return rc, o.getvalue(), e.getvalue()


def _tool_path(name):
    return os.path.join(S.ENGINE_DIR or S.ROOT_DIR, "scripts", name)


def _first_err_line(text):
    return text.split("\n", 1)[0] if text else ""


def _out_lines(text):
    """A captured stdout as `$(…)` then `printf '%s\\n'` gives it back: trailing
    newlines dropped."""
    return text.rstrip("\n")


def _already_recorded(label, text):
    """The `once` test of every record_*_refusal (3600-3606 and its six twins):
    phase-verify-failed.json is a commit refusal with this label whose
    log_tail contains these very lines."""
    v = jsonio.load(S.art("phase-verify-failed.json"))
    if not (isinstance(v, dict) and v.get("commit_refusal") is True and v.get("label") == label):
        return False
    return text in jsonio.tostring(jsonio.alt(v.get("log_tail"), ""))


def _record(label, text, head, body, once, said="(already recorded for these entries; no breaker attempt spent)",
            indent=True):
    """The shape every record_*_refusal shares: the REFUSED head (and, with
    `indent`, the text's lines indented) on stderr; with once="once" (the
    wrap-up) a refusal of this very text already standing is not recorded
    again — the same unchanged record with no repair turn between spends no
    second breaker attempt (the bash's review round 2, MAJOR 1/2). Closes
    C1-DEVIATION 4."""
    err(head)
    if indent:
        for ln in text.split("\n"):
            err("  " + ln)
    if once == "once" and _already_recorded(label, text):
        err("  " + said)
        return
    gate.record_commit_refusal(label, text + "\n" + body)


# --- the roadmap ------------------------------------------------------------------
def roadmap_open_refusals():
    """roadmap_open_refusals (3612-3675): one line per docs/ROADMAP.md entry
    this iteration added under `## Next` and left unresolved at its
    completion; nothing otherwise (fail-open: a WARN when the reader cannot
    run). The reader (`phasekit-roadmap.py added`) runs in process."""
    if not os.path.isfile(os.path.join(S.ROOT_DIR, "docs/ROADMAP.md")):
        return ""
    tool = _tool_path("phasekit-roadmap.py")
    pc, pa = S.art("project-complete.json"), S.art("phase-approval.json")
    recs = []
    if os.path.isfile(pc) and recover.artifact_never_landed(pc) and landing.completion_record_rides():
        obj = jsonio.load(pc)
        synth = (isinstance(obj, dict) and jsonio.tostring(jsonio.alt(obj.get("recorded_by"), "")).startswith(
            "phasekit run-until-done.sh — boundary-state step 3"))
        if not synth:
            recs.append(pc)
    if os.path.isfile(pa) and recover.artifact_never_landed(pa):
        obj = jsonio.load(pa)
        if isinstance(obj, dict) and obj.get("final_phase") is True:
            recs.append(pa)
    if not recs:
        return ""
    if not os.path.isfile(tool):
        err("run-until-done: WARN — roadmap check skipped: %s is missing" % tool)
        return ""
    n = commit.supervising_iteration_label()
    base = commit.iteration_base_sha(n)
    if not base:
        return ""
    d = mktemp_d()
    try:
        base_md = os.path.join(d, "base.md")
        r = git("show", "%s:docs/ROADMAP.md" % base, binary=True)
        if r.returncode == 0:
            with open(base_md, "wb") as fh:
                fh.write(r.stdout)
        rc, o, e = run_tool(tool, ["added", "--repo", S.ROOT_DIR, "--base", base_md])
        if rc != 0:
            err("run-until-done: WARN — roadmap check skipped: the roadmap reader exited %d (%s)" % (rc, _first_err_line(e)))
            return ""
    finally:
        import shutil
        shutil.rmtree(d, ignore_errors=True)
    # `jq -s` over the records: one unreadable or non-object record makes it
    # fail, and the bash's `|| printf '[]'` leaves nothing named open.
    opened = []
    for p in recs:
        obj = jsonio.load(p)
        if not isinstance(obj, dict):
            opened = []
            break
        ro = jsonio.alt(obj.get("roadmap_open"), [])
        if not isinstance(ro, list):
            continue
        for x in ro:
            if (isinstance(x, dict) and isinstance(jsonio.alt(x.get("id"), None), str)
                    and isinstance(jsonio.alt(x.get("reason"), None), str)
                    and len(re.sub(r"^\s+|\s+$", "", x["reason"])) > 0):
                opened.append(re.sub(r"^\s+|\s+$", "", x["id"]))
    added = jsonio.loads(_out_lines(o))
    lines = []
    if isinstance(added, dict):
        for a in jsonio.alt(added.get("added"), []) or []:
            if not isinstance(a, dict) or a.get("id") in opened:
                continue
            lines.append("%s (docs/ROADMAP.md line %s): %s" % (
                jsonio.tostring(a.get("id")), jsonio.tostring(a.get("line")), jsonio.tostring(a.get("title"))[:100]))
    return "\n".join(lines)


def record_roadmap_open_refusal(text, once=""):
    """record_roadmap_open_refusal (3677-3699)."""
    lines = "\n".join(text.split("\n")[:30])
    n = commit.supervising_iteration_label() or "<iteration label>"
    _record("roadmap entries this iteration added left unresolved", lines,
            "run-until-done: REFUSED — docs/ROADMAP.md entries this iteration added under ## Next are still unchecked:",
            "This iteration added the entries above under ## Next of docs/ROADMAP.md and left them unchecked. A supervisor's planner files every unchecked ## Next entry as new work, so each would cost a whole later iteration that only ticks it. Resolve each one before the iteration completes:\n"
            "  - built (here, or already true): phasekit roadmap done R<n> --iteration %s\n"
            "  - decided not to build: phasekit roadmap done R<n> --iteration %s --not-built \"<why>\"\n"
            "  - left for a later iteration on purpose: keep it unchecked and name it in your completion record (artifacts/project-complete.json, or the final phase-approval.json): \"roadmap_open\": [{\"id\": \"R<n>\", \"reason\": \"<why it stays open>\"}]\n"
            "THEN RE-WRITE THE RECORD YOU WROTE (same content is fine; add roadmap_open if you use it): the loop lands only a verdict written after this refusal, so ticking the roadmap alone completes nothing. End your turn — the loop retries the landing." % (n, n),
            once)


# --- the project rules register ------------------------------------------------------
def rules_register_refusals(mode=""):
    """rules_register_refusals (3701-3749): one line per finding of
    `phasekit-rules.py check` (exit 3), run in process; nothing otherwise
    (fail-open with a WARN). mode="verdict" (`phasekit verify`): judge only
    when a verdict record rides."""
    reg = os.path.join(S.ROOT_DIR, "docs/project/RULES.md")
    tool = _tool_path("phasekit-rules.py")
    recs = []
    named = False
    for p in _riding_records():
        recs += ["--record", p]
        obj = jsonio.load(p)
        if isinstance(obj, dict) and obj.get("rules_touched") is not None:
            named = True
    if not os.path.exists(reg) and not os.path.islink(reg) and not named:
        return ""
    if mode == "verdict" and not recs:
        return ""
    if not os.path.isfile(tool):
        err("run-until-done: WARN — rules register check skipped: %s is missing" % tool)
        return ""
    rc, o, e = run_tool(tool, ["check", "--repo", S.ROOT_DIR, *recs])
    if rc == 3:
        return _out_lines(o)
    if rc != 0:
        err("run-until-done: WARN — rules register check skipped: the rules checker exited %d (%s)" % (rc, _first_err_line(e)))
    return ""


def record_rules_register_refusal(text, once=""):
    """record_rules_register_refusal (4292-4320)."""
    lines = "\n".join(text.split("\n")[:30])
    _record("project rules register (docs/project/RULES.md)", lines,
            "run-until-done: REFUSED — the project rules register (docs/project/RULES.md) or a record's rules_touched has findings:",
            "docs/project/RULES.md is this project's rules register (docs/QUALITY_GATES.md \"Project rules register\"), and the landing keeps it honest. Fix each line above:\n"
            "  - a malformed entry: write it as `## <ID> — <the rule in one sentence>` (or `###` under a section heading) followed by the bullets `- Incident:`, `- Implemented in:` and `- Test:`, each once (a level-2 or level-3 heading of that form is an entry; any other heading is a section); a field outside an entry means the heading above it is not of that form;\n"
            "  - a duplicate id: give the newer rule a new id (ids are never reused);\n"
            "  - a Test naming a file or test that does not exist: name the tests that pin the rule now (`path/to/test-file` in backticks, optionally its test name in backticks; several separated by `;`), or write `no test yet` — never delete the rule to silence this;\n"
            "  - a rules_touched id the register does not have: add the rule to docs/project/RULES.md, or correct the id in your record.\n"
            "`phasekit rules check` runs the same check. THEN RE-WRITE THE RECORD YOU WROTE (same content is fine): the loop lands only a verdict written after this refusal. End your turn — the loop retries the landing.",
            once, said="(already recorded for these findings; no breaker attempt spent)")


# --- the acceptance ledger ----------------------------------------------------------
def acceptance_ledger_base():
    """acceptance_ledger_base (3797-3812): the last commit that LANDED the
    ledger (a verdict landing, a squash or merge-back carrying one, or a
    commit the loop did not make) — never a checkpoint; HEAD when nothing
    older qualifies."""
    for line in git_out("-C", S.ROOT_DIR, "log", "-n", "400",
                        "--format=%H%x09%(trailers:key=Phasekit-Kind,valueonly,separator=%x2C)",
                        "HEAD", "--", "docs/acceptance.json").split("\n"):
        if not line:
            continue
        sha, _, kind = line.partition("\t")
        if kind in ("", "phase", "completion", "squash", "merge-back", "intake"):
            return sha
    return "HEAD"


def acceptance_ledger_refusals(mode=""):
    """acceptance_ledger_refusals (3751-3795): one line per finding of
    `phasekit-spec.py check --base <acceptance_ledger_base>` (exit 3), run in
    process; nothing outside ledger mode (fail-open with a WARN)."""
    ledger_f = os.path.join(S.ROOT_DIR, "docs/acceptance.json")
    tool = _tool_path("phasekit-spec.py")
    base = acceptance_ledger_base()
    if not os.path.exists(ledger_f) and not git_ok("-C", S.ROOT_DIR, "cat-file", "-e", base + ":docs/acceptance.json"):
        return ""
    if mode == "verdict" and not _riding_records():
        return ""
    if not os.path.isfile(tool):
        err("run-until-done: WARN — acceptance ledger check skipped: %s is missing" % tool)
        return ""
    if not os.path.exists(ledger_f):
        return ("docs/acceptance.json: the ledger is gone from the tree (it was committed at %s) — a project leaves ledger mode only by an operator's hand, never in a landing" % base[:12])
    rc, o, e = run_tool(tool, ["check", "--repo", S.ROOT_DIR, "--base", base])
    if rc == 3:
        return _out_lines(o)
    if rc != 0:
        err("run-until-done: WARN — acceptance ledger check skipped: the checker exited %d (%s)" % (rc, _first_err_line(e)))
    return ""


def keep_bad_ledger_out():
    """keep_bad_ledger_out (3814-3828): a ledger with findings never rides a
    checkpoint — put back in the INDEX as HEAD has it (the worktree keeps the
    session's edit), one WARN naming the first two findings."""
    f = "docs/acceptance.json"
    if git_ok("-C", S.ROOT_DIR, "diff", "--cached", "--quiet", "--", f):
        return
    bad = acceptance_ledger_refusals()
    if not bad:
        return
    git("-C", S.ROOT_DIR, "reset", "-q", "--", f)
    err("run-until-done: WARN — docs/acceptance.json has findings and stays OUT of this checkpoint commit (the next verdict landing judges it): %s"
        % "".join(ln + " " for ln in bad.split("\n")[:2]))


def record_acceptance_ledger_refusal(text, once=""):
    """record_acceptance_ledger_refusal (3830-3850)."""
    lines = "\n".join(text.split("\n")[:30])
    _record("acceptance ledger (docs/acceptance.json)", lines,
            "run-until-done: REFUSED — the acceptance ledger (docs/acceptance.json) has findings:",
            "docs/acceptance.json is this project's acceptance ledger (docs/QUALITY_GATES.md \"Spec integrity gate\", ledger mode): one entry per criterion, ids append-only, status mutable. Fix each line above:\n"
            "  - a lost id: put the entry back (ids are never deleted or renumbered) and mark it `superseded` with `superseded_by` naming its replacement, or `withdrawn` with a `reason`;\n"
            "  - a malformed entry: `id` is `AC#` + letters, digits, dots, hyphens; `text` non-empty; `status` one of open | met | superseded | withdrawn;\n"
            "  - a duplicate id: give the newer criterion a new id.\n"
            "`phasekit spec check` runs the same check. THEN RE-WRITE THE RECORD YOU WROTE (same content is fine): the loop lands only a verdict written after this refusal. End your turn — the loop retries the landing.",
            once, said="(already recorded for these findings; no breaker attempt spent)")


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


def record_maintenance_scope_refusal(text, once=""):
    """record_maintenance_scope_refusal (3993-4008)."""
    lines = "\n".join(text.split("\n")[:20])
    _record("maintenance-scope", lines,
            "run-until-done: REFUSED — a maintenance iteration adds no file under a code root:",
            "This iteration runs in MAINTENANCE mode (PHASEKIT_ITERATION_MODE=maintenance, the supervisor's grade): it is bounded to docs, tests, ledgers, learnings, contracts, gate scripts and lint-baseline paydown — it may edit and delete under a code root, and may add tests, docs, fixtures and artifacts, but it adds nothing under src/ app/ server/ packages/ orchestrator/ worker/. Remove the added file(s) above (a module split that needs a new file is a product iteration's work: write artifacts/phase-blocked.json saying so instead), THEN RE-WRITE THE RECORD YOU WROTE (same content is fine): the loop lands only a verdict written after this refusal. End your turn — the loop retries the landing.",
            once, said="(already recorded for these findings; no breaker attempt spent)")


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


def record_verify_budget_refusal(line, once=""):
    """record_verify_budget_refusal (4052-4069)."""
    g90 = ledger.cost_p90("g_full")
    cap = verify_budget_span() // 4
    _record("verify-budget", line, "run-until-done: REFUSED — the completion does not fit its session: " + line, (
        "The full verify tier no longer fits the session (docs/QUALITY_GATES.md \"Verify budget\"): its measured P90 (%ss, artifacts/logs/cost-ledger.json) is over 25%% of the bound (%ss). The work is done; the suite is the debt, and a completion names it so the supervisor can file the diet as maintenance work. Add this entry to the \"deferrals\" array of artifacts/project-complete.json (keep every other entry):\n"
        "  {\"key\": \"full-tier-over-budget\", \"item\": \"the full verify tier takes %s s at P90, over 25%% of the session bound (%s s)\", \"reason\": \"measured by the loop's cost ledger; the suite needs a diet by measured duration (docs/QUALITY_GATES.md 'Verify budget', phasekit tests report)\", \"severity\": \"MAJOR\", \"suggested_task\": \"split or diet the full tier until its P90 is under %s s\"}\n"
        "A key already open in artifacts/deferrals.json is not asked for again. Phase commits are never refused for this. THEN RE-WRITE THE RECORD (the entry above is the change): the loop lands only a verdict written after this refusal. End your turn — the loop retries the landing."
        % (g90, cap, g90, cap, cap)), once, said="(already recorded for this refusal; no breaker attempt spent)", indent=False)


def lint_refusals(mode="working"):
    """lint_refusals (3869-3943): the landing rules (`phasekit-lint.py check`,
    run in process) over the paths this landing changes, on GROWTH only
    against artifacts/lint-baseline.json; prints the findings (exit 3),
    nothing otherwise (fail-open with a WARN). mode: update (the commit path:
    staged paths; a green call writes the baseline and stages it), staged
    (the wrap-up: nothing written), working (`phasekit verify`)."""
    tool = _tool_path("phasekit-lint.py")
    recs = []
    for p in _riding_records():
        recs += ["--record", p]
    if not os.path.isfile(tool):
        err("run-until-done: WARN — landing rules check skipped: %s is missing" % tool)
        return ""
    args = []
    n = commit.normalize_iteration_label(journal.supervising_iteration_json())
    if n:
        args += ["--iteration", n]
    if mode == "update":
        args.append("--update")
    # the baseline judged is HEAD's copy, never one planted in the working tree
    if git_ok("cat-file", "-e", "HEAD:artifacts/lint-baseline.json"):
        git("checkout", "-q", "HEAD", "--", "artifacts/lint-baseline.json")
    else:
        rm_f(S.art("lint-baseline.json"))
    g = ("-c", "core.quotePath=false")
    since = git_out("log", "-n", "1", "--format=%H", "HEAD", "--", S.art("lint-baseline.json"))
    rng = git_out(*g, "diff", "--name-only", since, "HEAD") if since else ""
    if mode in ("update", "staged"):
        more = git_out(*g, "diff", "--cached", "--name-only").split("\n")
    else:
        more = (git_out(*g, "diff", "--name-only", "HEAD").split("\n")
                + git_out(*g, "ls-files", "--others", "--exclude-standard").split("\n"))
    # `{ printf '%s\n' "$range"; git …; } | sort -u`: the range is printed even
    # when empty (one blank line); git's own lists add only their names
    paths = sorted(set(rng.split("\n") + [x for x in more if x]))
    rc, o, e = run_tool(tool, ["check", "--repo", S.ROOT_DIR, "--paths", "-", *recs, *args],
                        stdin_text="\n".join(paths) + "\n")
    if rc == 3:
        return _out_lines(o)
    if rc != 0:
        err("run-until-done: WARN — landing rules check skipped: the checker exited %d (%s)" % (rc, _first_err_line(e)))
    elif mode == "update":
        for ln in _out_lines(o).split("\n"):
            if ln.startswith("phasekit lint: "):
                err(ln)
        if os.path.isfile(S.art("lint-baseline.json")):
            git("add", "--", S.art("lint-baseline.json"))
    return ""


def record_lint_refusal(text, once=""):
    """record_lint_refusal (3945-3966)."""
    lines = "\n".join(text.split("\n")[:40])
    _record("lint", lines,
            "run-until-done: REFUSED — the landing rules found NEW violations in the paths this landing changes:",
            "The landing rules (docs/QUALITY_GATES.md \"Landing rules\") refuse a landing only where a count ROSE in a file it changed, against artifacts/lint-baseline.json (the project's own baseline, written by the loop, never hand-edited). Existing debt is never refused; only its growth is — and a project with NO baseline yet is a newborn whose whole tree is judged from zero, so every violation in it refuses until the tree is clean. Fix each line above, in the file it names:\n"
            "  - no-provenance: a source or test line must not cite a phase, iteration, criterion or roadmap id (AC#n, AC-En, iteration n, phase n, Rn, Provenance:) — say what the code does, not which record asked for it; the record and docs/ carry the provenance;\n"
            "  - no-text-reads: a test must not open a source, markup, style or doc file as text — test the behaviour through the module's interface, or read the declared surface through $PHASEKIT_CONTRACT; a fixture under tests/fixtures/ is fine;\n"
            "  - alias-expires: remove the alias and its callers, or declare it in this record's \"aliases_added\": [{\"name\": \"<alias>\", \"in\": \"<path>\", \"until\": <iteration number>}] and say in the record why it must outlive this iteration;\n"
            "  - sizes: a doc over 40 KB, a module over 600 lines or a docs/PHASES.md section over 60 lines may not grow — split it, or move what does not belong.\n"
            "`phasekit lint check` runs the same check. THEN RE-WRITE THE RECORD YOU WROTE (same content is fine): the loop lands only a verdict written after this refusal. End your turn — the loop retries the landing.",
            once, said="(already recorded for these findings; no breaker attempt spent)")


def landing_refusals():
    """The verdict-landing refusal chain of _commit_from_artifact (2253-2313),
    in the bash's order: (check, record) pairs."""
    return [
        (deferral_shape_refusals, record_deferral_shape_refusal),
        (roadmap_open_refusals, record_roadmap_open_refusal),
        (rules_register_refusals, record_rules_register_refusal),
        (acceptance_ledger_refusals, record_acceptance_ledger_refusal),
        (maintenance_scope_refusals, record_maintenance_scope_refusal),
        (verify_budget_refusals, record_verify_budget_refusal),
        (lambda: lint_refusals("update"), record_lint_refusal),
    ]


LEARNINGS_BUDGET_BYTES = 12288   # run-until-done.sh LEARNINGS_BUDGET_BYTES (v0.19.5)


def rotate_learnings():
    """rotate_learnings (1886-2091): keep docs/LEARNINGS.md within its
    budget by moving whole entries to the archive. The rotation program is
    the bash heredoc verbatim (phasekit_core/learnings.py), run as the bash
    ran it: a child python3 in the project, stdout and stderr together.
    Never fails the landing: one stderr line says what happened."""
    active = os.path.join(S.ROOT_DIR, "docs/LEARNINGS.md")
    if not os.path.isfile(active) or os.path.islink(active):
        return
    try:
        sz = os.path.getsize(active)
    except OSError:
        return
    if sz <= LEARNINGS_BUDGET_BYTES:
        return
    import subprocess
    import sys
    flush()
    # C1-DEVIATION 1 (as the plan reader): -I keeps the project off sys.path.
    boot = ("import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); "
            "runpy.run_module('phasekit_core.learnings', run_name='__main__')")
    r = subprocess.run([sys.executable, "-I", "-B", "-c", boot, S.ENGINE_DIR,
                        str(LEARNINGS_BUDGET_BYTES), S.art("scratch")], cwd=S.ROOT_DIR,
                       stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="surrogateescape")
    o = r.stdout.rstrip("\n")
    if r.returncode == 0:
        if o:
            err("run-until-done: learnings budget — " + o)
    else:
        err("run-until-done: learnings budget — docs/LEARNINGS.md is over its budget but was not rotated (nothing moved): "
            + (o.split("\n")[-1] if o else ""))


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


def record_phase_bound_refusal(line, once=""):
    """record_phase_bound_refusal (4221-4236)."""
    _record("phase-bound", line, "run-until-done: REFUSED — the phase bound: " + line, (
        "The plan for this phase no longer fits it (docs/QUALITY_GATES.md \"Major but self-resolvable discovered work\"): %d partial commits or %d sessions under one acceptance is the bound, and grinding more partials under the same acceptance is refused. Write artifacts/phase-update.json with a re-plan AND change docs/PHASES.md in the same turn — either APPEND follow-on phases (what this phase keeps is approvable alone; the rest moves to new phase sections) or RE-CUT this phase's acceptance so a part can approve now:\n"
        "  {\"phase\": \"<this phase>\", \"replan\": {\"kind\": \"append\" | \"recut\", \"phases\": [\"<the phase ids added or re-cut>\"], \"why\": \"<one sentence: why the plan no longer fits>\"}, \"suggested_commit_message\": \"Phase <id> re-planned: <what moved>\"}\n"
        "The loop commits that re-plan checkpoint (trailer Phasekit-Kind: replan) and the counters start again from it. A verdict (phase-approval.json, project-complete.json) is never refused for this: a phase that can approve now should. End your turn — the loop retries the commit."
        % (S.PHASE_BOUND_PARTIALS, S.PHASE_BOUND_SESSIONS)), once,
        said="(already recorded for this refusal; no breaker attempt spent)", indent=False)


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
