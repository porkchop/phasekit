"""The loop's one commit path and everything it stamps.

Ported from scripts/run-until-done.sh at 395cd98:
  * the verdict vocabulary helpers: ensure_transients_excluded (208-237),
    unstage_transient_adds (239-272), heal_tracked_transients (274-314);
  * staged_touches_security_pair, post_verify_commit_gates (1718-1814),
    stage_all (1821-1843), stage_landing_tree (2093-2127),
    landing_enter/leave (2141-2152), commit_from_artifact (2154-2400),
    commit_pending_approval_first (2416-2425);
  * deferral keys (3413-3529): _deferral_key_jq, _completion_key_order_jq,
    _rewrite_json_keeping_mtime, normalize_deferral_keys;
  * iteration facts (4315-4560): normalize_iteration_label,
    supervising_iteration_label, normalize_phase_id,
    this_iterations_approval_phase, completion_record_phase,
    record_names_another_iteration, completion_phase_as_written,
    verdict_phase_id, iteration_base_sha, phasekit_trailers;
  * changed_paths_since_base (3850-3867);
  * the plan glue (4914-4964): planned_phase_title, phase_plan_check,
    phase_ui_check; compose_commit_message (4966-5067),
    stamp_verdict_facts (5069-5128), the deferral ledger (5130-5225),
    reset_derived_state (5227-5258), prepare_verdicts_for_landing (5260-5278),
    evidence (5280-5468); release_stale_index_lock, git_add_all (5833-5873).
"""

import fnmatch
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys

from . import jsonio, journal, gate, branch, landing, recover, refusals
from .ctx import (S, out, err, flush, git, git_ok, git_out, rev, current_branch, squash_mode,
                  now_iso, now_s, mktemp, mktemp_d, rm_f, mkdir_p, read_text,
                  TRANSIENT_SIGNALS, HIDDEN_TRANSIENTS)

SYNTH_PREFIX = "phasekit run-until-done.sh — boundary-state step 3"


JQ_PARSE_RC = 5      # jq's exit status for an input it cannot parse (jq 1.7+; 1.6 exited 2)


def print_json_summary(path, exit_on_error=False):
    """print_json_summary (427-430): `jq -r '.' file` — every value in the
    file, a string raw. C1 stage 4 (review L5): an unparsable file prints
    jq's parse-error line on stderr (after the values before it) and returns
    False, where the port printed `null`. `exit_on_error` is the bash's
    `set -e` at a call site without `|| true` (the loop body, 8375-8813): the
    loop exits with jq's status, as the bash did."""
    try:
        with open(path, encoding="utf-8", errors="surrogateescape") as fh:
            text = fh.read()
    except OSError:
        return False
    dec, i, n = json.JSONDecoder(), 0, len(text)
    while True:
        while i < n and text[i] in " \t\n\r":
            i += 1
        if i >= n:
            return True
        try:
            v, i = dec.raw_decode(text, i)
        except ValueError as e:
            line = getattr(e, "lineno", 1)
            col = getattr(e, "colno", 0)
            msg = getattr(e, "msg", str(e))
            err("jq: parse error: %s at line %d, column %d" % (msg, line, col))
            if exit_on_error:
                raise landing.LoopExit(JQ_PARSE_RC)
            return False
        try:
            out(v if isinstance(v, str) else jsonio.dumps(v))
        except ValueError:
            out(json.dumps(v, indent=2, ensure_ascii=False))     # jq prints what it read


# --- the transient vocabulary --------------------------------------------------
def ensure_transients_excluded():
    """ensure_transients_excluded (208-237)."""
    ex = git_out("-C", S.ROOT_DIR, "rev-parse", "--git-path", "info/exclude")
    if not ex:
        return
    if not ex.startswith("/"):
        ex = os.path.join(S.ROOT_DIR, ex)
    if not mkdir_p(os.path.dirname(ex)):
        return
    lines = ["artifacts/logs/", "artifacts/wrapup-requested", "artifacts/scratch/", ".scaffold/manifest.json.lock"]
    lines += ["artifacts/" + s for s in HIDDEN_TRANSIENTS]
    have = set((read_text(ex, "") or "").splitlines())
    for line in lines:
        if line in have:
            continue
        try:
            with open(ex, "a") as fh:
                fh.write(line + "\n")
            have.add(line)
        except OSError:
            pass


def unstage_transient_adds():
    """unstage_transient_adds (239-272)."""
    if str(S.COMPLETION_COMMIT_IN_PROGRESS) == "1":
        if not git_ok("cat-file", "-e", "HEAD:artifacts/session-handoff.json"):
            git("reset", "-q", "--", S.art("session-handoff.json"))
    for sig in TRANSIENT_SIGNALS:
        if git_ok("cat-file", "-e", "HEAD:artifacts/" + sig):
            git("rm", "--cached", "-q", "--ignore-unmatch", "--", S.art(sig))
        else:
            git("reset", "-q", "--", S.art(sig))
    if not git_ok("cat-file", "-e", "HEAD:.scaffold/manifest.json.lock"):
        git("reset", "-q", "--", os.path.join(S.ROOT_DIR, ".scaffold/manifest.json.lock"))


def heal_tracked_transients():
    """heal_tracked_transients (274-314)."""
    if not git_ok("cat-file", "-e", "HEAD"):
        return
    tracked = ["artifacts/" + s for s in TRANSIENT_SIGNALS if git_ok("cat-file", "-e", "HEAD:artifacts/" + s)]
    if not tracked:
        return
    out("Transient signal artifact(s) are tracked from a pre-v0.6.5 history — untracking: " + " ".join(tracked))
    if not git_ok("rm", "--cached", "-q", "--ignore-unmatch", "--", *tracked):
        return
    excl = [":/"] + [":(exclude)artifacts/" + s for s in TRANSIENT_SIGNALS]
    if git_ok("diff", "--cached", "--quiet", "--", *excl):
        if git_ok("commit", "-q", "-m", "chore(workflow): untrack transient signal artifacts (phasekit v0.6.5 heal)",
                  "-m", phasekit_trailers("heal")):
            out("  Heal commit created (index-only; files remain on disk where present).")
        else:
            err("  WARN: heal commit failed — staged untracking left to ride with the next commit.")
    else:
        out("  Index has other staged changes — the untracking will ride with the session's next commit.")


# --- iteration facts ------------------------------------------------------------
def _ws_trim(s):
    return re.sub(r"^\s+|\s+$", "", s)


def itlabel(v):
    """jq `itlabel` (the normalize_iteration_label filter) on a value."""
    if isinstance(v, bool) or v is None:
        return ""
    if isinstance(v, (int, float)):
        if v == int(v):
            return str(int(v))
        return ""
    if isinstance(v, str):
        return re.sub(r"^iteration[-_ ]*", "", _ws_trim(v), count=1, flags=re.I)
    return ""


def normalize_iteration_label(v):
    """normalize_iteration_label (4351-4363): a value (as parsed JSON) → the
    label, or ""."""
    s = itlabel(v)
    s = s.split("\n", 1)[0]
    return s if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", s) else ""


def supervising_iteration_label():
    """supervising_iteration_label (4365-4372)."""
    if S.FACTS_ITERATION:
        return S.FACTS_ITERATION
    return normalize_iteration_label(journal.supervising_iteration_json())


def normalize_phase_id(v):
    """normalize_phase_id (4374-4385)."""
    lines = []
    for ln in v.split("\n"):
        ln = re.sub(r"^[ \t\r\f\v]+", "", ln)
        ln = re.sub(r"^[Pp][Hh][Aa][Ss][Ee][-_ ]*", "", ln)
        lines.append(ln)
    v = "\n".join(lines)
    m = re.search(r"[\s:(,]", v)
    if m:
        v = v[:m.start()]
    if v in ("unknown", "project", "true", "false", "null", ""):
        return ""
    return v if re.fullmatch(r"[A-Za-z0-9._-]{1,64}", v) else ""


def _phase_str(path, key="phase"):
    """`jq -r '.<key> // empty | tostring' f`."""
    obj = jsonio.load(path)
    if not isinstance(obj, dict):
        return ""
    v = jsonio.alt(obj.get(key), None)
    return "" if v is None else jsonio.tostring(v)


def _phase_sn(path, key):
    """`jq -r '.<key> | select(type == "string" or type == "number") | tostring' f`."""
    obj = jsonio.load(path)
    if not isinstance(obj, dict):
        return ""
    v = obj.get(key)
    if isinstance(v, bool) or not isinstance(v, (str, int, float)):
        return ""
    return jsonio.tostring(v)


def _iter_c(path):
    """`jq -c '.iteration // null' f` as a parsed value (None when absent)."""
    obj = jsonio.load(path)
    if not isinstance(obj, dict):
        return None
    return jsonio.alt(obj.get("iteration"), None)


def this_iterations_approval_phase():
    """this_iterations_approval_phase (4387-4403)."""
    ap = S.art("phase-approval.json")
    if not os.path.isfile(ap):
        return ""
    n = supervising_iteration_label()
    if recover.artifact_never_landed(ap) or (n and normalize_iteration_label(_iter_c(ap)) == n):
        return _phase_str(ap)
    return ""


def _plan(*args):
    """_phase_plan_py: `python3 -m phasekit_core.plan <args>` in the project."""
    # C1-DEVIATION 1: -I keeps the project directory off sys.path (the bash
    # `python3 -` in ROOT_DIR had it there); the plan reader's output is unchanged.
    flush()
    boot = ("import sys, runpy; sys.path.insert(0, sys.argv.pop(1)); "
            "runpy.run_module('phasekit_core.plan', run_name='__main__')")
    r = subprocess.run([sys.executable, "-I", "-B", "-c", boot, S.ENGINE_DIR, *args], cwd=S.ROOT_DIR,
                       capture_output=True, text=True, errors="surrogateescape")
    return r.returncode, r.stdout


def completion_record_phase(f, copied="", warn=""):
    """completion_record_phase (4405-4465)."""
    ap = S.art("phase-approval.json")
    if not os.path.isfile(f):
        return ""
    if recover.artifact_never_landed(ap):
        v = _phase_str(ap)
        if normalize_phase_id(v):
            return v
    if copied != "copied" and not record_names_another_iteration(f):
        v = _phase_sn(f, "phase")
        if normalize_phase_id(v):
            return v
    v = this_iterations_approval_phase()
    if (not normalize_phase_id(v) and os.path.isfile(ap)
            and jsonio.field_r(ap, "final_phase", "false") == "true"
            and (not supervising_iteration_label() or _iter_c(ap) is None)
            and recover.unstamped_final_approval_is_this_iterations()):
        v = _phase_str(ap)
    if not normalize_phase_id(v):
        return ""
    if jsonio.field_r(ap, "final_phase", "false") != "true":
        _, later = _plan("later", normalize_phase_id(v))
        if later.strip("\n"):
            if warn == "warn":
                err("run-until-done: WARN — the completion record names no phase and docs/PHASES.md plans a phase after %s (the last approval's): its phase cannot be derived (F5)." % normalize_phase_id(v))
            return ""
    return v


def record_names_another_iteration(f):
    """record_names_another_iteration (4467-4483)."""
    n = supervising_iteration_label()
    if not n:
        return False
    cur = normalize_iteration_label(_iter_c(f))
    if not cur:
        return False
    if re.fullmatch(r"[0-9]{1,15}", cur) and re.fullmatch(r"[0-9]{1,15}", n):
        return int(cur, 10) != int(n, 10)
    return cur != n


def completion_phase_as_written(f):
    """completion_phase_as_written (4485-4501)."""
    if record_names_another_iteration(f):
        return completion_record_phase(f, "copied")
    if recover.artifact_never_landed(S.art("phase-approval.json")):
        v = _phase_str(S.art("phase-approval.json"))
        if normalize_phase_id(v):
            return v
    v = _phase_sn(f, "final_phase")
    if normalize_phase_id(v):
        return v
    return completion_record_phase(f)


def verdict_phase_id(f):
    """verdict_phase_id (4503-4516)."""
    if not os.path.isfile(f):
        return ""
    if "project-complete" in os.path.basename(f):
        v = completion_phase_as_written(f)
    else:
        v = _phase_str(f)
    return normalize_phase_id(v)


_TRAILER_FMT = "%H%x09%(trailers:key=Phasekit-Kind,valueonly,separator=%x2C)%x09%(trailers:key=Phasekit-Iteration,valueonly,separator=%x2C)"


def iteration_base_sha(n):
    """iteration_base_sha (4518-4547)."""
    if n:
        for line in git_out("log", "-n", "400", "--format=" + _TRAILER_FMT, "HEAD").split("\n"):
            parts = line.split("\t")
            if len(parts) >= 3 and parts[1] == "intake" and parts[2] == n:
                return parts[0]
        run = ""
        for c in git_out("log", "-n", "200", "--format=%H", "HEAD", "--", "artifacts/iteration-mode.json").splitlines():
            if not c:
                continue
            r = git("show", "%s:artifacts/iteration-mode.json" % c)
            v = jsonio.loads(r.stdout) if r.returncode == 0 else None
            if not isinstance(v, dict):
                break
            if normalize_iteration_label(jsonio.alt(v.get("iteration"), None)) != n:
                break
            run = c
        if run:
            return run
    c = journal.boundary_get("work_base", "sha", default="")
    c = jsonio.raw(c) if c != "" else ""
    b = journal.boundary_get("work_base", "branch", default="")
    b = jsonio.raw(b) if b != "" else ""
    if c and b == current_branch() and git_ok("cat-file", "-e", c + "^{commit}"):
        return c
    return ""


def phasekit_trailers(kind, f=""):
    """phasekit_trailers (4549-4560)."""
    n = supervising_iteration_label()
    p = verdict_phase_id(f) if f else ""
    lines = []
    if n:
        lines.append("Phasekit-Iteration: " + n)
    if p:
        lines.append("Phasekit-Phase: " + p)
    lines.append("Phasekit-Kind: " + kind)
    return "\n".join(lines)


def changed_paths_since_base():
    """changed_paths_since_base (3850-3867): one path per line, `sort -u`."""
    n = normalize_iteration_label(journal.supervising_iteration_json())
    base = iteration_base_sha(n)
    g = ["-c", "core.quotePath=false"]
    chunks = []
    if base:
        chunks.append(git_out(*g, "diff", "--name-only", base))
    chunks.append(git_out(*g, "diff", "--name-only", "HEAD"))
    chunks.append(git_out(*g, "diff", "--cached", "--name-only"))
    chunks.append(git_out(*g, "ls-files", "--others", "--exclude-standard"))
    lines = [ln for c in chunks for ln in c.split("\n") if ln]
    if not lines:
        return ""
    flush()
    r = subprocess.run(["sort", "-u"], input="\n".join(lines) + "\n", capture_output=True, text=True,
                       errors="surrogateescape")
    return r.stdout.rstrip("\n")


# --- the plan ---------------------------------------------------------------------
def planned_phase_title(p):
    """planned_phase_title (4914-4919)."""
    if not p:
        return ""
    _, o = _plan("title", p)
    return o.split("\n", 1)[0] if o else ""


def phase_plan_check(p, since):
    """phase_plan_check (4921-4938): the plan_paths object (parsed)."""
    _, j = _plan("check", p, since)
    obj = jsonio.loads(j) if j.strip() else None
    if not isinstance(obj, dict):
        obj = {"schema": 1, "phase": (None if p == "" else p), "status": "underivable", "declared": False,
               "globs": [], "changed_count": None, "unplanned": [], "unplanned_count": None,
               "note": "the plan could not be read (python3 unavailable?)"}
    st = jsonio.raw(obj.get("status"))
    pp = p or "?"
    if st == "inside":
        err("plan: phase %s — all %s changed path(s) are inside its planned paths (docs/PHASES.md)." % (pp, jsonio.raw(obj.get("changed_count"))))
    elif st == "outside":
        un = obj.get("unplanned") or []
        cnt = jsonio.raw(obj.get("unplanned_count"))
        more = ", …" if cnt.isdigit() and int(cnt) > 10 else ""
        err("plan: phase %s — %s changed path(s) are OUTSIDE its planned paths (warn only; recorded as plan_paths): %s%s" % (pp, cnt, ", ".join(jsonio.raw(x) for x in un[:10]), more))
    elif st == "no-plan-declared":
        err("plan: phase %s — no plan declared (%s); %s changed path(s), none compared." % (pp, jsonio.raw(jsonio.alt(obj.get("note"), "")), jsonio.raw(obj.get("changed_count"))))
    else:
        err("plan: phase %s — the plan check is underivable (%s)." % (pp, jsonio.raw(jsonio.alt(obj.get("note"), ""))))
    return obj


def phase_ui_check(p, since, n):
    """phase_ui_check (4940-4964): the ui_landing object, or None."""
    if not os.path.isfile(os.path.join(S.ROOT_DIR, "docs/project/ui-pages.json")):
        return None
    _, j = _plan("ui", p, since, n)
    obj = jsonio.loads(j) if j.strip() else None
    if not isinstance(obj, dict):
        obj = {"schema": 1, "phase": (None if p == "" else p), "note": "the UI landing check could not run (python3 unavailable?)",
               "baselines": {"status": "underivable", "declared": False, "pages": [], "invalid": [], "unknown": [], "changed": [], "undeclared": [], "undeclared_count": None},
               "design_review": {"status": "underivable", "record": None, "ui_changed": [], "ui_changed_count": None}}
    pp = p or "?"
    bst = jsonio.raw(jsonio.get(obj, "baselines", "status"))
    if bst == "outside":
        und = jsonio.get(obj, "baselines", "undeclared") or []
        err("ui: phase %s — %s baseline(s) under tests/ui-baselines/ changed or deleted OUTSIDE its `Visual changes:` declaration (warn only; recorded as ui_landing): %s"
            % (pp, jsonio.raw(jsonio.get(obj, "baselines", "undeclared_count")), ", ".join(jsonio.raw(x) for x in und[:10])))
    elif bst == "inside":
        err("ui: phase %s — %d changed baseline(s), all within its `Visual changes:` declaration." % (pp, len(jsonio.get(obj, "baselines", "changed") or [])))
    if jsonio.raw(jsonio.get(obj, "design_review", "status")) == "missing":
        err("ADVISORY design-review: phase %s changed %s UI path(s) (ui_paths in docs/project/ui-pages.json) and docs/project/DESIGN_SYSTEM.md exists, but it carries no %s — run the design-reviewer agent (advisory; never a refusal; recorded as ui_landing)."
            % (pp, jsonio.raw(jsonio.get(obj, "design_review", "ui_changed_count")), jsonio.raw(jsonio.get(obj, "design_review", "record"))))
    return obj


# --- the commit message --------------------------------------------------------------
def _cut_bytes(s, n):
    """`cut -c1-N` (GNU cut counts bytes)."""
    return s.encode("utf-8", "surrogateescape")[:n].decode("utf-8", "surrogateescape")


def summary_line(path, n=120):
    """`jq -r '.summary // empty | tostring' f | sed -n '1p' | cut -c1-N`."""
    obj = jsonio.load(path)
    if not isinstance(obj, dict):
        return ""
    v = jsonio.alt(obj.get("summary"), None)
    if v is None:
        return ""
    return _cut_bytes(jsonio.tostring(v).split("\n", 1)[0], n)


def _sepnorm(s, trim):
    s = s.replace("-", " ").replace("_", " ")
    s = re.sub(r" +", " ", s)
    if trim:
        s = re.sub(r"^ ", "", s)
        s = re.sub(r" $", "", s)
    return s


def compose_commit_message(msg, f):
    """compose_commit_message (4966-5067): the subject prefix `iteration N phase P:`
    (contracts/interface.json conventions commit-subject-prefix)."""
    n = supervising_iteration_label()
    p = verdict_phase_id(f)
    first = msg.split("\n", 1)[0]
    rest = msg.split("\n", 1)[1] if "\n" in msg else ""
    prose = first
    pl = p.lower()
    head, tail = "", ""
    m = re.match(r"^[ \t\n\r\f\v]*([^:]{1,80}):([ \t\n\r\f\v]+(.*))?$", first, re.S)
    if m:
        head, tail = m.group(1), (m.group(3) or "")
    else:
        m = re.match(r"^[ \t\n\r\f\v]*((iteration[-_ ]?[0-9][0-9a-z._-]*[, ]*)?phase[-_ ]?[0-9a-z._-]+)[ \t\n\r\f\v]*$",
                     first.lower(), re.S)
        if m:
            head, tail = m.group(1), ""
    mn = mp = ""
    sh = sn = sp = ""
    if head:
        sh = _sepnorm(head.lower(), True)
        sn = _sepnorm(n.lower(), False)
        sp = _sepnorm(p.lower(), False)
    if head and sp and ((sn and sh == "iteration %s phase %s" % (sn, sp))
                        or (sn and sh == "iteration %s, phase %s" % (sn, sp))
                        or sh == "phase %s" % sp):
        if sh.startswith("iteration"):
            mn = n.lower()
        mp = p.lower()
        prose = tail
    elif head:
        lower = head.lower()
        nl = n.lower()
        m1 = re.match(r"^[ \t\n\r\f\v]*iteration[-_ ]?([0-9a-z._]+)", lower)
        m2 = re.match(r"^[ \t\n\r\f\v]*([0-9a-z._-]+)[ \t\n\r\f\v]*$", lower)
        m3 = re.match(r"^[ \t\n\r\f\v]*phase[-_ ]?([0-9a-z._-]+)[ \t\n\r\f\v]*$", lower)
        if nl and not re.match(r"[0-9]", nl) and m1 and m1.group(1) == nl:
            mn = nl
            mm = re.search(r"phase[-_ ]?([0-9a-z][0-9a-z._]*)", lower)
            if mm:
                mp = mm.group(1)
            prose = tail
        elif pl and m2 and m2.group(1) == pl:
            mp = pl
            prose = tail
        elif re.match(r"^[ \t\n\r\f\v]*(iteration|phase)[-_ ]?[0-9]", lower) or (pl and m3 and m3.group(1) == pl):
            mm = re.search(r"iteration[-_ ]?([0-9][0-9a-z._]*)", lower)
            if mm:
                mn = mm.group(1)
            mm = re.search(r"phase[-_ ]?([0-9a-z][0-9a-z._]*)", lower)
            if mm:
                mp = mm.group(1)
            prose = tail
    disagree = (mn and n and mn != n.lower()) or (mp and p and mp != p.lower())
    if disagree or not re.sub(r"\s", "", prose):
        obj = jsonio.load(f)
        repl = ""
        if isinstance(obj, dict):
            for k in ("iteration_label", "summary"):
                v = obj.get(k)
                if isinstance(v, str) and len(v) > 0:
                    repl = v
                    break
        repl = repl.split("\n", 1)[0]
        repl = re.sub(r"^[ \t\r\f\v]+", "", repl)
        repl = re.sub(r"[ \t\r\f\v]+$", "", repl)
        repl = _cut_bytes(repl, 160)
        if repl:
            prose = repl
    if not re.sub(r"\s", "", prose):
        obj = jsonio.load(f)
        if isinstance(obj, dict):
            prose = jsonio.tostring(jsonio.alt(obj.get("phase"), "approved phase")).rstrip("\n")
        else:
            prose = "approved phase"
    title, sprose, body = "", prose, ""
    if p:
        title = planned_phase_title(p)
    if title:
        sprose, body = title, prose
    elif p:
        err("commit subject: docs/PHASES.md plans no title for phase %s — the record's prose is the subject (v0.18.2)" % p)
    if p and n:
        o = "iteration %s phase %s: %s" % (n, p, sprose)
    elif p:
        o = "phase %s: %s" % (p, sprose)
    elif n and mn and mn != n.lower():
        o = "iteration %s: %s" % (n, prose)
        err("run-until-done: WARN — the phase of %s cannot be derived; the stale iteration in its subject was corrected, the phase left out (F5)." % os.path.basename(f))
    else:
        o = first
        if n:
            err("run-until-done: WARN — the phase of %s cannot be derived; subject kept as written, no Phasekit-Phase trailer (F5)." % os.path.basename(f))
    if disagree:
        err("commit subject corrected: '%s' → '%s' (the record says so)" % (head, o.split(": ", 1)[0]))
    if body and body != title:
        o = o + "\n\n" + body
    if rest:
        return o + "\n" + rest
    return o


# --- the record rewrites --------------------------------------------------------------
def completion_key_order(obj):
    """_completion_key_order_jq (3434-3454)."""
    if not isinstance(obj, dict):
        return obj
    items = list(obj.items())
    a = [kv for kv in items if kv[0] == "iteration"]
    b = [kv for kv in items if kv[0] != "iteration" and not isinstance(kv[1], (list, dict))]
    c = [kv for kv in items if kv[0] != "iteration" and isinstance(kv[1], (list, dict))]
    res = {}
    for k, v in a + b + c:
        res[k] = v
    return res


def rewrite_json_keeping_mtime(path, obj):
    """_rewrite_json_keeping_mtime (3456-3477). True = rewritten."""
    if os.path.basename(path) == "project-complete.json":
        obj = completion_key_order(obj)
    try:
        content = (jsonio.dumps(obj) + "\n").encode("utf-8", "surrogateescape")
    except ValueError:      # a number out of JSON's range (L2): the file stays as written
        return False
    try:
        with open(path, "rb") as fh:
            if fh.read() == content:
                return False
    except OSError:
        pass
    logs = S.art("logs")
    mkdir_p(logs)
    tmp = os.path.join(logs, ".rewrite.%d.tmp" % os.getpid())
    try:
        st = os.stat(path)
        with open(tmp, "wb") as fh:
            fh.write(content)
        os.utime(tmp, ns=(st.st_atime_ns, st.st_mtime_ns))
        os.replace(tmp, path)
        return True
    except OSError:
        rm_f(tmp)
        return False


def _slug(s):
    s = "".join(chr(ord(c) + 32) if "A" <= c <= "Z" else c for c in s)
    s = re.sub(r"[^a-z0-9]+", "-", s)
    s = re.sub(r"^-+|-+$", "", s)
    s = s[:48]
    return re.sub(r"-+$", "", s)


def _first_words(s):
    s = re.sub(r"\s+", " ", s)
    s = _ws_trim(s)
    return " ".join(s.split(" ")[:6])


def keyed(e):
    """The jq `keyed` definition (_deferral_key_jq, 3413-3432)."""
    if not isinstance(e, dict):
        return e
    if len(_ws_trim(jsonio.tostring(jsonio.alt(e.get("key"), "")))) > 0:
        e["key"] = _ws_trim(jsonio.tostring(e["key"]))
        return e
    item = jsonio.tostring(jsonio.alt(e.get("item"), ""))
    m = re.search(r"AC#[0-9]+", item, re.I)
    if m:
        e["key"] = m.group(0).upper()
        e["key_derived"] = "ac"
        return e
    if len(_slug(_first_words(item))) > 0:
        e["key"] = _slug(_first_words(jsonio.tostring(e.get("item"))))
        e["key_derived"] = "slug"
    return e


def normalize_deferral_keys(f):
    """normalize_deferral_keys (3479-3529)."""
    if not os.path.isfile(f):
        return
    obj = jsonio.load(f)
    # `.deferrals // empty`: jq's alternative folds false like null (C1 stage 4, review L6: silent)
    if not isinstance(obj, dict) or obj.get("deferrals") is None or obj.get("deferrals") is False:
        return
    d = obj["deferrals"]
    name = os.path.basename(f)
    if not (isinstance(d, list) and all(isinstance(x, dict) for x in d)):
        err("run-until-done: WARN — %s carries a 'deferrals' field that is not an array of {item, reason, suggested_task, key} objects; left as written — the supervisor's reader will drop what it cannot name (deferred-scope gate)." % name)
        return
    obj["deferrals"] = [keyed(x) for x in d]
    missing = [str(i) for i, x in enumerate(obj["deferrals"])
               if len(jsonio.tostring(jsonio.alt(x.get("key"), ""))) == 0]
    if missing:
        err("run-until-done: WARN — %s deferral entry index %s has no key the loop can derive (no 'key', no AC number, no ASCII words in 'item'); it stays in this record as written but cannot enter the deferral ledger — give it an explicit 'key' (deferred-scope gate)." % (name, ",".join(missing)))
    ungraded = []
    for x in obj["deferrals"]:
        if x.get("severity") is None:
            continue
        s = _ws_trim(jsonio.tostring(x["severity"])).upper()
        if s not in ("BLOCKER", "MAJOR", "MINOR"):
            ungraded.append("%s=%s" % (jsonio.tostring(jsonio.alt(x.get("key"), "?")), jsonio.tostring(x["severity"])))
    if ungraded:
        err("run-until-done: WARN — %s deferral severity outside BLOCKER | MAJOR | MINOR is not a grade (a consumer files nothing for it; deferred-scope gate): %s" % (name, ", ".join(ungraded)))
    if rewrite_json_keeping_mtime(f, obj):
        cur = jsonio.load(f)
        for x in (cur.get("deferrals") if isinstance(cur, dict) else []) or []:
            if isinstance(x, dict) and x.get("key_derived") is not None:
                out("run-until-done: deferred-scope gate — derived key %s (%s) for deferral: %s"
                    % (jsonio.tostring(x.get("key")), jsonio.tostring(x.get("key_derived")),
                       jsonio.tostring(x.get("item"))[:80]))


def stamp_verdict_facts(f):
    """stamp_verdict_facts (5069-5128)."""
    obj = jsonio.load(f)
    if not isinstance(obj, dict):
        return
    kind = "completion" if os.path.basename(f) == "project-complete.json" else "approval"
    raw = journal.supervising_iteration_json()
    n = normalize_iteration_label(raw)
    cur = jsonio.alt(obj.get("iteration"), None)
    msg = ""
    if n and cur is not None and normalize_iteration_label(cur) != n:
        msg = ("run-until-done: record corrected: %s named iteration %s; the supervisor's is %s (the record says so from now on)"
               % (os.path.basename(f), jsonio.dumps_c(cur), jsonio.dumps_c(raw)))
    copied = "copied" if record_names_another_iteration(f) else ""
    base = iteration_base_sha(n)
    rides = ""
    p = ""
    if kind == "completion":
        p = completion_record_phase(f, copied, "warn")
        if (recover.artifact_never_landed(S.art("phase-approval.json"))
                and normalize_phase_id(_phase_str(S.art("phase-approval.json")))):
            rides = "1"
    if copied and kind == "completion" and isinstance(obj.get("phase"), (str, int, float)) and not isinstance(obj.get("phase"), bool):
        msg = "%s; its phase %s is kept as phase_as_written" % (msg, jsonio.dumps_c(obj.get("phase")))
    o = obj
    if copied and kind == "completion":
        ph = o.get("phase")
        if isinstance(ph, (str, int, float)) and not isinstance(ph, bool):
            o["phase_as_written"] = ph
            del o["phase"]
        fp = o.get("final_phase")
        if isinstance(fp, (str, int, float)) and not isinstance(fp, bool):
            del o["final_phase"]
    if n == "":
        pass
    elif jsonio.alt(o.get("iteration"), None) is None:
        o["iteration"] = raw
    elif itlabel(o["iteration"]) != n:
        o["iteration"] = raw
    if base:
        o["base"] = base
    fp = o.get("final_phase")
    if kind == "completion" and rides and p and isinstance(fp, (str, int, float)) and not isinstance(fp, bool):
        o["final_phase"] = p
    if kind == "completion" and jsonio.alt(o.get("final_phase"), None) is None and p:
        o["final_phase"] = p
    if kind == "completion" and jsonio.alt(o.get("recorded_by"), None) is None:
        o["recorded_by"] = ("the session; stamped at landing by phasekit run-until-done.sh (v0.18.0): iteration, base and "
                            "final_phase from the loop, deferrals = the open set in artifacts/deferrals.json")
    if kind == "completion" and S.ITERATION_MODE == "maintenance":
        o["kind"] = "maintenance"
    if rewrite_json_keeping_mtime(f, o) and msg:
        err(msg)


def _last_committed_completion_record():
    c = git_out("log", "-n", "1", "--format=%H", "HEAD", "--", "artifacts/project-complete.json")
    if not c:
        return ""
    r = git("show", "%s:artifacts/project-complete.json" % c)
    if r.returncode == 0:
        return r.stdout
    r = git("show", "%s^:artifacts/project-complete.json" % c)
    return r.stdout if r.returncode == 0 else ""


def _ledger_base(quiet=False):
    """_ledger_base_to (5142-5167): {schema, open, closed}. quiet: the
    caller's `2>/dev/null` (deferral_shape_refusals)."""
    r = git("show", "HEAD:artifacts/deferrals.json")
    v = jsonio.loads(r.stdout) if r.returncode == 0 else None
    if isinstance(v, dict) and isinstance(v.get("open"), list):
        closed = jsonio.alt(v.get("closed"), [])
        closed = [jsonio.tostring(x) for x in closed] if isinstance(closed, list) else []
        return {"schema": 1, "open": v["open"], "closed": closed}
    seed = jsonio.loads(_last_committed_completion_record())
    if seed is not None and seed is not False:
        try:
            ds = jsonio.alt(seed.get("deferrals"), []) if isinstance(seed, dict) else None
            if ds is None:
                raise TypeError
            opened = []
            for x in (ds if isinstance(ds, list) else []):
                if isinstance(x, dict):
                    x = keyed(x)
                    if len(jsonio.tostring(jsonio.alt(x.get("key"), ""))) > 0:
                        opened.append(x)
            res = {"schema": 1, "closed": [], "open": opened}
            if not quiet:
                err("run-until-done: deferral ledger artifacts/deferrals.json started from the last committed completion record (%d open) — v0.18.0" % len(opened))
            return res
        except (TypeError, AttributeError):
            pass
    return {"schema": 1, "open": [], "closed": []}


def _idx(lst, v):
    try:
        return lst.index(v)
    except ValueError:
        return None


def compose_deferrals_ledger():
    """compose_deferrals_ledger (5169-5225)."""
    ledger = S.art("deferrals.json")
    files = []
    pc = ""
    for f in ("phase-approval.json", "project-complete.json"):
        if not recover.artifact_never_landed(S.art(f)):
            continue
        if f == "project-complete.json":
            if not landing.completion_record_rides():
                continue
            pc = S.art(f)
        obj = jsonio.load(S.art(f))
        if not (isinstance(obj, dict) and isinstance(jsonio.alt(obj.get("deferrals"), []), list)
                and isinstance(jsonio.alt(obj.get("closes"), []), list)):
            if isinstance(obj, dict):
                err("run-until-done: WARN — %s: 'deferrals'/'closes' are not arrays; left out of the deferral ledger (v0.18.0)." % f)
            if f == "project-complete.json":
                pc = ""
            continue
        files.append(obj)
    if not files:
        return
    base = _ledger_base()
    st = {"open": list(base["open"]), "closed": list(base["closed"]), "reopened": []}
    for r in files:
        new = [x for x in (r.get("deferrals") or []) if isinstance(x, dict) and len(jsonio.tostring(jsonio.alt(x.get("key"), ""))) > 0]
        cl = [jsonio.tostring(x) for x in (r.get("closes") or [])]
        for e in new:
            k = jsonio.tostring(e.get("key"))
            if _idx(st["closed"], k) is not None:
                st["reopened"].append(k)
            else:
                i = _idx([jsonio.tostring(x.get("key")) if isinstance(x, dict) else jsonio.tostring(None) for x in st["open"]], k)
                if i is None:
                    st["open"].append(e)
                else:
                    st["open"][i] = e
        st["open"] = [x for x in st["open"] if _idx(cl, jsonio.tostring(x.get("key") if isinstance(x, dict) else None)) is None]
        st["closed"] = sorted(set(st["closed"] + cl))
    nxt = {"schema": 1,
           "note": "the OPEN deferrals, maintained by phasekit run-until-done.sh at every approval-class landing (v0.18.0): a record adds entries in `deferrals` and removes keys in `closes` (remembered in `closed`); never hand-edited",
           "open": st["open"], "closed": st["closed"]}
    reopened = sorted(set(st["reopened"]))
    if reopened:
        err("run-until-done: WARN — deferral key(s) %s were closed earlier; a record re-listing them does not reopen them (use a new key) — v0.18.0 deferral ledger." % ", ".join(reopened))
    try:
        content = (jsonio.dumps(nxt) + "\n").encode("utf-8", "surrogateescape")
    except ValueError:      # L2: a number out of JSON's range is never written as `Infinity`
        err("run-until-done: WARN — the deferral ledger was not updated: a deferral carries a number out of JSON's range (deferred-scope gate).")
        content = None
    try:
        with open(ledger, "rb") as fh:
            same = content is None or fh.read() == content
    except OSError:
        same = content is None
    if not same:
        try:
            with open(ledger, "wb") as fh:
                fh.write(content)
        except OSError:
            pass
    if pc:
        obj = jsonio.load(pc)
        if isinstance(obj, dict):
            keep = [x for x in (jsonio.alt(obj.get("deferrals"), []) or [])
                    if not isinstance(x, dict) or len(jsonio.tostring(jsonio.alt(x.get("key"), ""))) == 0]
            obj["deferrals"] = nxt["open"] + keep
            rewrite_json_keeping_mtime(pc, obj)


def reset_derived_state(mode="restore"):
    """reset_derived_state (5227-5258)."""
    for rel in ("artifacts/deferrals.json", "artifacts/lint-baseline.json"):
        full = os.path.join(S.ROOT_DIR, rel)
        if mode == "unstage":
            git("reset", "-q", "--", full)
        elif git_ok("cat-file", "-e", "HEAD:" + rel):
            git("reset", "-q", "--", full)
            git("checkout", "-q", "HEAD", "--", rel)
        else:
            git("reset", "-q", "--", full)
            rm_f(full)
    listing = (git("-C", S.ROOT_DIR, "ls-files", "-z", "--others", "--exclude-standard", "--", "artifacts/iterations").stdout
               + git("-C", S.ROOT_DIR, "diff", "--cached", "--name-only", "-z", "--diff-filter=A", "--", "artifacts/iterations").stdout)
    for p in listing.split("\0"):
        if not p or not fnmatch.fnmatchcase(p, "artifacts/iterations/*/*.json"):
            continue
        git("reset", "-q", "--", os.path.join(S.ROOT_DIR, p))
        if mode != "unstage":
            rm_f(os.path.join(S.ROOT_DIR, p))


def prepare_verdicts_for_landing():
    """prepare_verdicts_for_landing (5260-5278)."""
    for a in ("phase-approval.json", "project-complete.json"):
        if not recover.artifact_never_landed(S.art(a)):
            continue
        if a == "project-complete.json" and not landing.completion_record_rides():
            continue
        normalize_deferral_keys(S.art(a))
        stamp_verdict_facts(S.art(a))
    compose_deferrals_ledger()


# --- the phase-close evidence -------------------------------------------------------
def evidence_driver():
    """evidence_driver (5280-5290): the artifact a landing of the current tree
    is driven by — an unlanded approval first, else an unlanded completion
    record that rides — or ""."""
    ap, pc = S.art("phase-approval.json"), S.art("project-complete.json")
    if recover.artifact_never_landed(ap):
        return ap
    if os.path.isfile(pc) and recover.artifact_never_landed(pc) and landing.completion_record_rides():
        return pc
    return ""


def evidence_files_enabled():
    """evidence_files_enabled (5292-5310)."""
    v = os.environ.get("PHASEKIT_EVIDENCE_FILES", "")
    if v == "1":
        return True
    if v == "0":
        return False
    return not git_ok("-C", S.ROOT_DIR, "check-ignore", "-q", "--", "artifacts/iterations/0/0.json")


def _stamp(f, key, obj, drop_when_none=False):
    """_stamp_plan_paths (5439-5450) / _stamp_ui_landing (5452-5468)."""
    if not os.path.isfile(f):
        return
    rec = jsonio.load(f)
    if not isinstance(rec, dict):
        return
    if obj is None:
        if not drop_when_none or key not in rec:
            return
        del rec[key]
    else:
        rec[key] = obj
    rewrite_json_keeping_mtime(f, rec)
    git("add", "-f", "--", f)


def _evidence_record(since, rel, n, p, base, plan, ui):
    """The EVIDENCE_PY heredoc of write_phase_evidence (5357-5422), in process."""
    raw = subprocess.run(["git", "diff", "--cached", "--no-renames", "--name-status", "-z", since],
                         capture_output=True, check=True, cwd=S.ROOT_DIR).stdout.split(b"\0")
    entries = []
    i = 0
    while i + 1 < len(raw):
        status, path = raw[i].decode("ascii", "replace"), raw[i + 1]
        i += 2
        if path.decode("utf-8", "replace") != rel:
            entries.append((path, status[:1]))
    staged = {}
    live = [pth for pth, st in entries if st != "D"]
    if live:
        wanted = set(live)
        o = subprocess.run(["git", "ls-files", "-s", "-z"], capture_output=True, check=True, cwd=S.ROOT_DIR).stdout.split(b"\0")
        for rec in o:
            if not rec:
                continue
            meta, _, pth = rec.partition(b"\t")
            mode, sha, _ = meta.split(b" ", 2)
            if pth in wanted and mode != b"160000":
                staged[pth] = sha.decode()
    digests = {}
    if staged:
        proc = subprocess.Popen(["git", "cat-file", "--batch"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, cwd=S.ROOT_DIR)
        for pth, sha in staged.items():
            proc.stdin.write(sha.encode() + b"\n"); proc.stdin.flush()
            header = proc.stdout.readline().split()
            size = int(header[2]) if len(header) == 3 else 0
            h, left = hashlib.sha256(), size
            while left:
                chunk = proc.stdout.read(min(left, 1 << 20)); h.update(chunk); left -= len(chunk)
            proc.stdout.read(1)
            digests[pth] = h.hexdigest()
        proc.stdin.close(); proc.wait()
    record = {
        "schema": 1,
        "iteration": n,
        "phase": p or None,
        "base": base or None,
        "since": since,
        "changed": [{"path": pth.decode("utf-8", "replace"), "status": st, "sha256": digests.get(pth)}
                    for pth, st in sorted(entries)],
        "note": "written by phasekit run-until-done.sh at this phase's close (v0.18.0): what the phase changed since `since`; read it from the tree instead of git history (docs/QUALITY_GATES.md 'Hermetic tests')",
    }
    if isinstance(plan, dict):
        record["plan_paths"] = plan
    if isinstance(ui, dict):
        record["ui_landing"] = ui
    with open(os.path.join(S.ROOT_DIR, rel), "w", encoding="utf-8") as fh:
        json.dump(record, fh, indent=1, sort_keys=True)
        fh.write("\n")


def write_phase_evidence(f):
    """write_phase_evidence (5312-5437): artifacts/iterations/<N>/<phase>.json
    (conventions phase-close-evidence)."""
    n = supervising_iteration_label()
    b = os.path.basename(f)
    if b == "phase-approval.json":
        p = verdict_phase_id(f)
        name = p
    elif b == "project-complete.json":
        p = verdict_phase_id(f)
        name = "complete"
    else:
        return
    base = iteration_base_sha(n)
    since = ""
    if squash_mode():
        since = rev("refs/heads/" + S.SQUASH_TARGET)
    else:
        for line in git_out("log", "-n", "400", "--format=" + _TRAILER_FMT, "HEAD").split("\n"):
            parts = line.split("\t")
            if len(parts) >= 3 and parts[1] in ("phase", "completion") and parts[2] == n:
                since = parts[0]
                break
    since = since or base
    if not since:
        since = rev("HEAD")
    plan = phase_plan_check(p, since)
    _stamp(f, "plan_paths", plan)
    ui = phase_ui_check(p, since, n)
    _stamp(f, "ui_landing", ui, drop_when_none=True)
    if not n:
        return
    if not evidence_files_enabled():
        return
    if not p and name != "complete":
        err("run-until-done: WARN — the approval names no usable phase; no phase-close evidence written (F5).")
        return
    if not since:
        return
    rel = "artifacts/iterations/%s/%s.json" % (n, name)
    if not mkdir_p(os.path.join(S.ROOT_DIR, "artifacts/iterations", n)):
        return
    listing = (git("-C", S.ROOT_DIR, "ls-files", "-z", "--others", "--exclude-standard", "--", "artifacts/iterations/" + n).stdout
               + git("-C", S.ROOT_DIR, "diff", "--cached", "--name-only", "-z", "--diff-filter=A", "--", "artifacts/iterations/" + n).stdout)
    for stale in listing.split("\0"):
        if not stale or stale == rel:
            continue
        git("reset", "-q", "--", os.path.join(S.ROOT_DIR, stale))
        rm_f(os.path.join(S.ROOT_DIR, stale))
    try:
        _evidence_record(since, rel, n, p, base, plan, ui)
    except (OSError, subprocess.CalledProcessError, ValueError):
        err("run-until-done: WARN — phase-close evidence %s could not be written; the commit proceeds without it." % rel)
        return
    git("add", "-f", "--", rel)


# --- staging --------------------------------------------------------------------------
def release_stale_index_lock(who="deadline watchdog"):
    """release_stale_index_lock (5833-5852)."""
    lock = git_out("rev-parse", "--git-path", "index.lock")
    if not lock:
        return
    if not lock.startswith("/"):
        lock = os.path.join(S.ROOT_DIR, lock)
    if not os.path.isfile(lock):
        return
    try:
        age = now_s() - int(os.stat(lock).st_mtime)
    except OSError:
        age = 0
    if age < 10:
        return
    try:
        os.unlink(lock)
        err("%s: removed %s (%ds old) — its writer is gone" % (who, lock, age))
    except OSError:
        pass


def git_add_all():
    """git_add_all (5854-5873): (ok, err text)."""
    import time
    e = ""
    for t in range(1, 9):
        r = git("add", "-A")
        e = (r.stdout + r.stderr).rstrip("\n")
        if r.returncode == 0:
            return True, ""
        if "index.lock" not in e:
            return False, e
        if S.VERIFY_INVOKER == "model":
            return False, e
        release_stale_index_lock("run-until-done (staging)")
        if t < 8:
            time.sleep(2)
    return False, e


def stage_all():
    """stage_all (1821-1843)."""
    S.STAGE_FAILED = ""
    S.STAGE_ERR = ""
    S.STAGE_LOCKED = ""
    ok, e = git_add_all()
    S.STAGE_ERR = "" if ok else e
    if "index.lock" in S.STAGE_ERR:
        S.STAGE_LOCKED = git_out("rev-parse", "--git-path", "index.lock") or ".git/index.lock"
    elif S.STAGE_ERR:
        failed = []
        listing = git("ls-files", "-z", "--others", "--exclude-standard").stdout + git("ls-files", "-z", "--modified", "--deleted").stdout
        for sp in listing.split("\0"):
            if not sp:
                continue
            if not git_ok("add", "-A", "--", sp):
                failed.append(sp)
        S.STAGE_FAILED = " ".join(failed)
        if not S.STAGE_FAILED:
            S.STAGE_ERR = ""


def stage_landing_tree(force_add="", kind="landing"):
    """stage_landing_tree (2093-2127)."""
    if kind == "landing":
        refusals.rotate_learnings()
    if force_add:
        git("add", "-f", force_add)
    stage_all()
    git("reset", "-q", "--", S.art("logs"))
    git("reset", "-q", "--", S.art("scratch"))
    git("reset", "-q", "--", S.WRAPUP_SENTINEL or S.art("wrapup-requested"))
    unstage_transient_adds()
    landing.keep_unclaimed_completion_out()
    if kind != "landing":
        reset_derived_state()


def landing_enter():
    """landing_enter (2141-2147)."""
    S.LANDING_DEPTH += 1
    if S.LANDING_DEPTH == 1:
        mkdir_p(S.art("logs"))
        try:
            with open(S.art("logs/.landing-in-flight"), "a"):
                pass
            os.utime(S.art("logs/.landing-in-flight"), None)
        except OSError:
            pass


def landing_leave():
    """landing_leave (2148-2152)."""
    if S.LANDING_DEPTH > 0:
        S.LANDING_DEPTH -= 1
    if S.LANDING_DEPTH == 0:
        rm_f(S.art("logs/.landing-in-flight"))


def staged_touches_security_pair():
    """staged_touches_security_pair (1718-1727)."""
    for p in git_out("diff", "--cached", "--name-only").splitlines():
        if p == ".claude/settings.json" or p.startswith(".github/workflows/") or p == ".phasekit-version":
            return True
    return False


def post_verify_commit_gates(context="iteration"):
    """post_verify_commit_gates (1729-1814). Returns (rc, stderr lines)."""
    lines = []
    staged = git_out("diff", "--cached", "--name-only")
    manifest = os.path.join(S.ROOT_DIR, ".scaffold/manifest.json")
    if os.path.isfile(manifest):
        hits = []
        try:
            m = json.load(open(manifest))
            scaffold = {f["path"] for f in m.get("files", []) if f.get("ownership") == "scaffold"}
            hits = sorted(set(staged.split()) & scaffold)
        except Exception:  # noqa: BLE001 — the bash's `|| true`
            hits = []
        if hits:
            from datetime import datetime, timezone
            with open(S.art("scope-warning.json"), "w") as fh:
                fh.write(json.dumps({"scope_warning": True, "files": hits,
                                     "ts": datetime.now(timezone.utc).isoformat()}) + "\n")
            if context == "iteration" and S.ITERATION_MODE == "light":
                lines.append("run-until-done: light mode — staged changes touch scaffold-class files; escalating to a standard iteration instead of committing.")
                return 4, lines
            lines.append("run-until-done: WARNING — this commit edits scaffold-class files (recorded in artifacts/scope-warning.json; drift-check will also flag them). Proceeding.")
        rm_f(S.art(".scope-check.tmp"))
    if "docs/SPEC.md" in staged.split("\n"):
        ns = git_out("diff", "--cached", "--numstat", "--", "docs/SPEC.md").split()
        a = ns[0] if len(ns) > 0 else "0"
        r = ns[1] if len(ns) > 1 else "0"
        with open(S.art("spec-change.json"), "w") as fh:
            fh.write('{"spec_changed": true, "added_lines": %s, "removed_lines": %s, "ts": "%s"}\n' % (a, r, now_iso()))
        lines.append("run-until-done: note — docs/SPEC.md changed in this commit (+%s/-%s); recorded in artifacts/spec-change.json" % (a, r))
    for lf in staged.split("\n"):
        if not re.fullmatch(r"docs/LEARNINGS[^/]*\.md", lf):
            continue
        full = os.path.join(S.ROOT_DIR, lf)
        if not os.path.isfile(full):
            continue
        hit = False
        for i, line in enumerate((read_text(full, "") or "").splitlines(), 1):
            if re.search(gate.CREDENTIAL_TOKEN_RE + "|" + gate.PRIVATE_KEY_RE, line):
                lines.append("%d:%s" % (i, line))
                hit = True
        if hit:
            lines.append("run-until-done: REFUSED — %s matches a credential pattern (lines above). Remove the secret and retry." % lf)
            return 1, lines
    return 0, lines


def commit_from_artifact(file, fallback_msg, body_note=""):
    """commit_from_artifact (2154-2160): rc 0 committed, 2 nothing
    substantive, 1 refused/red, 4 light escalation."""
    landing_enter()
    try:
        return _commit_from_artifact(file, fallback_msg, body_note)
    finally:
        landing_leave()


def _refuse():
    landing.unstage_verdicts_after_refusal()
    return 1


def _commit_from_artifact(file, fallback_msg, body_note=""):
    """_commit_from_artifact (2162-2400)."""
    prepare_verdicts_for_landing()
    b = os.path.basename(file)
    kind = "phase" if b == "phase-approval.json" else "completion" if b == "project-complete.json" else "update"
    trailer_kind = kind
    msg = jsonio.field_r(file, "suggested_commit_message", "")
    if not msg and kind != "update":
        msg = summary_line(file)
    if not msg:
        msg = fallback_msg
    if kind != "update":
        msg = compose_commit_message(msg, file)
    if body_note:
        msg = msg + "\n\n" + body_note
    stage_landing_tree(file, "checkpoint" if kind == "update" else "landing")
    if S.STAGE_LOCKED:
        err("run-until-done: REFUSED — git's index is locked (%s); nothing was staged" % S.STAGE_LOCKED)
        gate.record_commit_refusal("git add (the git index is locked)",
                                   "git's index is locked: %s exists and is not stale yet, so nothing could be staged. If no git process is running, the loop removes a lock older than 10 s itself at the next attempt; never run git yourself — end your turn and the loop retries the commit." % S.STAGE_LOCKED)
        return _refuse()
    if S.STAGE_FAILED:
        err("run-until-done: REFUSED — git could not stage: %s" % S.STAGE_FAILED)
        gate.record_commit_refusal("git add (paths git cannot stage)",
                                   "git could not stage: %s\n%s\nMake them stageable (an empty or nested repository: remove its .git or move it outside the tree; an unreadable file: fix its permissions) or remove them — the loop commits everything else it finds (the loop owns every commit; never run git add yourself)."
                                   % (S.STAGE_FAILED, "\n".join(S.STAGE_ERR.split("\n")[:5])))
        return _refuse()
    if kind != "update":
        if recover.artifact_never_landed(file):
            write_phase_evidence(file)
    else:
        refusals.keep_bad_ledger_out()
        pb_bad = refusals.phase_bound_refusals(file)
        if pb_bad:
            refusals.record_phase_bound_refusal(pb_bad)
            return _refuse()
        if refusals.has_replan(file):
            trailer_kind = "replan"
    if git_ok("diff", "--cached", "--quiet", "--", ":/",
              ":(exclude)%s" % S.art("phase-blocked.json"),
              ":(exclude)%s" % S.art("phase-verify-failed.json")):
        out("No substantive change staged (only logs or transient signals); skipping commit.")
        return 2
    if kind != "update":
        for check, record in refusals.landing_refusals():
            bad = check()
            if bad:
                record(bad)
                return _refuse()
    if not gate.run_verify_gate():
        return _refuse()
    if staged_touches_security_pair():
        with open(S.art("scope-refusal.json"), "w") as fh:
            fh.write('{"scope_refused": true, "reason": "staged changes touch committed .claude/settings.json or .github/workflows/ — security-critical, never committed by the loop (docs/QUALITY_GATES.md scope containment)", "action": "put those files back as HEAD has them (git show HEAD:<path> > <path>; delete a file HEAD does not have) — never git restore/checkout/reset, the loop owns the index — then re-write your signal artifact; the loop retries the commit", "ts": "%s"}\n' % now_iso())
        err("run-until-done: REFUSED — staged changes touch committed .claude/settings.json or .github/workflows/ (security-critical). See artifacts/scope-refusal.json. (The engine pin .phasekit-version is in this set too: it moves only by `phasekit upgrade`.)")
        return _refuse()
    rm_f(S.art("scope-refusal.json"))
    pvrc, pv_lines = post_verify_commit_gates("iteration")
    for ln in pv_lines:
        err(ln)
    if pvrc != 0:
        if pvrc == 1:
            refused = [ln for ln in pv_lines if ln.startswith("run-until-done: REFUSED —")][:5]
            gate.record_commit_refusal("commit gate (after verify)", "\n".join(refused) + "\nThe commit gates that run after the verify gate refused the staged work. Fix what the line above names (e.g. remove the credential-shaped line from the named docs/LEARNINGS*.md file), then end your turn — the loop retries the commit.")
        landing.unstage_verdicts_after_refusal()
        return pvrc
    pre = rev("HEAD")
    # C1-DEVIATION 2: git's own output is captured and re-emitted after the
    # commit (same bytes and streams; the bash streamed it).
    r = git("commit", "-m", msg, "-m", phasekit_trailers(trailer_kind, file))
    if r.returncode != 0:
        if r.stderr:
            sys.stderr.write(r.stderr)
            sys.stderr.flush()
        err("run-until-done: the commit did not happen (HEAD %s → %s); nothing squashed — the next boundary lands what stands." % (pre[:12], git_out("rev-parse", "--short", "HEAD")))
        if rev("HEAD") == pre:
            red = "\n".join(gate.redact_credentials(r.stderr.rstrip("\n")).split("\n")[-30:])
            gate.record_commit_refusal("git commit (git refused the loop's commit)", red + "\ngit refused the loop's commit of the staged work (a project git hook, the commit identity, signing). Fix what git names — never commit yourself: the loop retries the commit.")
        return _refuse()
    if r.stdout:
        sys.stdout.write(r.stdout)
        sys.stdout.flush()
    if r.stderr:
        sys.stderr.write(r.stderr)
        sys.stderr.flush()
    gate.clear_commit_refusal()
    if kind != "update":
        obj = jsonio.load(file)
        if isinstance(obj, dict) and isinstance(jsonio.alt(obj.get("plan_paths"), None), dict):
            journal.set_fields(plan_paths=obj["plan_paths"])
        if isinstance(obj, dict) and isinstance(jsonio.alt(obj.get("ui_landing"), None), dict):
            journal.set_fields(ui_landing=obj["ui_landing"])
    if branch.squash_applies_to(file):
        if not branch.squash_to_target(msg, 1, phasekit_trailers("squash", file)):
            branch.auto_push_if_enabled()
            return 1
    branch.auto_push_if_enabled()
    return 0


def commit_pending_approval_first():
    """commit_pending_approval_first (2416-2425)."""
    if not recover.artifact_never_landed(S.art("phase-approval.json")):
        return 0
    out("Unlanded phase approval detected before completion — committing the phase under its own message first.")
    print_json_summary(S.art("phase-approval.json"))
    return commit_from_artifact(S.art("phase-approval.json"), "chore(workflow): approve completed phase")
