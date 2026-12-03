"""The plan in docs/PHASES.md — `_phase_plan_py` at 395cd98 (run-until-done.sh
lines 4587-4912), moved verbatim out of its bash heredoc. Run as a program:
`python3 -m phasekit_core.plan <title|check|later|visual|ui> <phase> [since] [label]`
with the project as the working directory (the bash ran it the same way)."""
import json, os, re, subprocess, sys

mode, pid = sys.argv[1], sys.argv[2]
since = sys.argv[3] if len(sys.argv) > 3 else ""
IMPLICIT = ["artifacts/**", "docs/PHASES.md", "docs/LEARNINGS*.md"]
CAP = 100

def plan_file():
    return "docs/PHASES.md" if os.path.isfile("docs/PHASES.md") else None

# a record ABOUT the phase, not its plan: "progress record …", "status
# update", or the bare word — never a title like "Status page" (round 3)
PROGRESS = re.compile(r"^(progress|status)(\s+(record|records|report|update|updates|log|note|notes)\b|\s*$|\s*[(:\u2014\u2013-])", re.I)

def section(lines, pid):
    """(title, body lines, heading line index) of the heading that PLANS phase pid: `Phase <pid>`
    (or `Meta Phase <pid>`; a bare id only when it is not purely numeric,
    `## M9.4 — …`) followed by a separator. Of those: never a progress or
    status record (`### Phase 109 — progress record …`), then the SHALLOWEST
    level, then the last (a plan that restarts its numbering names the
    current phase last)."""
    if not pid:
        return None
    lead = r"(?:(?:meta[\s_-]*)?phase[\s_-]*)" + ("?" if re.search(r"[A-Za-z]", pid) else "")
    head = re.compile(r"^(#{1,6})\s+(?:\*\*|__)?\s*" + lead + re.escape(pid)
                      + r"(?![A-Za-z0-9._-])\s*(?:\*\*|__)?\s*(?:[—–:\-]|\.\s)\s*(.*?)\s*#*\s*$", re.I)
    fence = False
    found = []
    heads = []
    for i, ln in enumerate(lines):
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence:
            continue
        m = re.match(r"^(#{1,6})\s", ln)
        if m:
            heads.append((i, len(m.group(1))))
        hm = head.match(ln)
        if hm and not PROGRESS.match(re.sub(r"(\*\*|__)", "", hm.group(2)).strip()):
            found.append((i, len(hm.group(1)), hm.group(2)))
    if not found:
        return None
    top = min(f[1] for f in found)
    i, lvl, title = [f for f in found if f[1] == top][-1]
    end = len(lines)
    for j, l2 in heads:
        if j > i and l2 <= lvl:
            end = j
            break
    return title, lines[i + 1:end], i

# Any heading that plans a phase: `Phase <id>` (or `Meta Phase <id>`), or a
# bare id with a letter and a digit (`M9.5`), and a separator — never a
# progress or status record, never `Phase 193 continuation — …` (v0.19.1,
# mode `later`; a bare heading that is not a phase errs toward "later", i.e.
# toward leaving a phase out, never toward a wrong one).
ANY_PHASE = re.compile(r"^#{1,6}\s+(?:\*\*|__)?\s*(?:(?:meta[\s_-]*)?phase[\s_-]*([A-Za-z0-9._]*[0-9][A-Za-z0-9._]*)"
                       r"|([A-Za-z][A-Za-z0-9._]*[0-9][A-Za-z0-9._]*))"
                       r"(?![A-Za-z0-9._-])\s*(?:\*\*|__)?\s*(?:[\u2014\u2013:\-]|\.\s)\s*(.*?)\s*#*\s*$", re.I)

def planned_after(lines, pid, start):
    """Does the plan name a phase other than pid in a heading after line
    `start` (the heading that plans pid)?"""
    fence = False
    for ln in lines[start + 1:]:
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence:
            continue
        m = ANY_PHASE.match(ln)
        if m and (m.group(1) or m.group(2)).lower() != pid.lower() \
           and not PROGRESS.match(re.sub(r"(\*\*|__)", "", m.group(3)).strip()):
            return True
    return False

def clean_title(t):
    t = re.sub(r"(\*\*|__)", "", t).strip()
    t = re.sub(r"\s*[✅✔☑]\s*$", "", t)
    t = re.sub(r"\s*\[(x|done)\]\s*$", "", t, flags=re.I)
    t = re.sub(r"\s*[—–-]+\s*(DONE|APPROVED|COMPLETE|COMPLETED)\b.*$", "", t, flags=re.I)
    t = re.sub(r"\s*\((done|approved|complete|completed)\)\s*$", "", t, flags=re.I)
    t = re.sub(r"\s+", " ", t).strip(" -—–:")
    if len(t) > CAP and re.search(r"\s\([^()]*\)$", t):
        t = re.sub(r"\s\([^()]*\)$", "", t)
    if len(t) > CAP:
        cut = t[:CAP].rsplit(" ", 1)[0].rstrip(" ,;:-—–")
        t = (cut or t[:CAP]) + "…"
    return t

def glob_re(g):
    g = g.strip().strip("`'\"")
    while g.startswith("./"):
        g = g[2:]
    g = g.lstrip("/")
    if not g:
        return None
    dirlike = g.endswith("/") or not re.search(r"[*?\[]", g)
    g = g.rstrip("/")
    out, i = "", 0
    while i < len(g):
        if g.startswith("**/", i):
            out += "(?:.*/)?"; i += 3
        elif g.startswith("**", i):
            out += ".*"; i += 2
        elif g[i] == "*":
            out += "[^/]*"; i += 1
        elif g[i] == "?":
            out += "[^/]"; i += 1
        elif g[i] == "[" and "]" in g[i + 2:]:
            j = g.index("]", i + 2)
            body = g[i + 1:j]
            if body.startswith("!"):
                body = "^" + body[1:]
            out += "[" + body.replace("\\", "\\\\") + "]"; i = j + 1
        else:
            out += re.escape(g[i]); i += 1
    return re.compile("^" + out + ("(?:/.*)?$" if dirlike else "$"))

def declared_globs(body):
    fence, globs, declared = False, [], False
    for ln in body:
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence:
            continue
        m = re.match(r"^\s*(?:[-*+]\s+)?(?:\*\*|__)?planned[ _-]paths(?:\*\*|__)?\s*:(?:\*\*|__)?\s*(.*)$", ln, re.I)
        if not m:
            continue
        declared = True
        rest = m.group(1).strip()
        if re.fullmatch(r"\(?\s*none\s*\)?\.?", rest, re.I) or rest in ("", "-", "—"):
            continue
        for tok in re.split(r"[,\s]+", rest):
            tok = tok.strip().strip("`'\"").rstrip(".;")
            if tok:
                globs.append(tok)
    return declared, globs

rel = plan_file()
lines = open(rel, encoding="utf-8", errors="replace").read().splitlines() if rel else []
sec = section(lines, pid)
if mode == "later":
    # Fail closed: a plan that does not plan pid (or no plan) cannot show
    # that nothing is planned after it.
    if not sec or planned_after(lines, pid, sec[2]):
        print("later")
    sys.exit(0)
if mode == "title":
    if sec:
        t = clean_title(sec[0])
        if t:
            print(t)
    sys.exit(0)
def visual_decl(sec):
    """v0.23.0: the phase's `Visual changes:` declaration (the pages whose
    ui-check baselines it may rewrite) as (declared, pages, invalid). Same
    section and fence rules as `Planned paths:`; `none` declares nothing."""
    fence, declared, pages, invalid = False, False, [], []
    for ln in (sec[1] if sec else []):
        if ln.lstrip().startswith(("```", "~~~")):
            fence = not fence
            continue
        if fence:
            continue
        m = re.match(r"^\s*(?:[-*+]\s+)?(?:\*\*|__)?visual[ _-]changes(?:\*\*|__)?\s*:(?:\*\*|__)?\s*(.*)$", ln, re.I)
        if not m:
            continue
        declared = True
        rest = m.group(1).strip()
        if re.fullmatch(r"\(?\s*none\s*\)?\.?", rest, re.I) or rest in ("", "-", "\u2014"):
            continue
        # Only page ids count (`id` or `id@viewport`); anything else on the line
        # (prose, a `none` beside ids) is `invalid` and the caller refuses the
        # whole declaration, so a sentence can never declare its words as pages.
        for tok in re.split(r"[,\s]+", rest):
            tok = tok.strip().strip("`'\"").rstrip(".;")
            if not tok:
                continue
            if tok.lower() != "none" and re.fullmatch(r"[A-Za-z0-9_.-]+(@(phone|desktop)(-dark)?)?", tok):
                if tok not in pages:
                    pages.append(tok)
            elif tok not in invalid:
                invalid.append(tok)
    return declared, pages, invalid

if mode == "visual":
    declared, pages, invalid = visual_decl(sec)
    print(json.dumps({"schema": 1, "phase": pid or None, "source": rel, "found": bool(sec),
                      "declared": declared, "pages": pages, "invalid": invalid}, sort_keys=True))
    sys.exit(0)
if mode == "ui":
    # v0.24.0 (queue row 2378 items 1 and 2): what a UI phase's landing
    # changed against what it declared — warn and record, never a refusal.
    UI_CONFIG = "docs/project/ui-pages.json"
    BASELINES = "tests/ui-baselines/"
    if not os.path.isfile(UI_CONFIG):
        sys.exit(0)                     # ui-check not opted in: no record at all
    label = sys.argv[4] if len(sys.argv) > 4 else ""
    CAP_LIST = 200
    res = {"schema": 1, "phase": pid or None,
           "baselines": {"status": "underivable", "declared": False, "pages": [], "invalid": [], "unknown": [],
                         "changed": [], "undeclared": [], "undeclared_count": None},
           "design_review": {"status": "underivable", "record": None, "ui_changed": [],
                             "ui_changed_count": None}}
    if not pid or not since:
        res["note"] = "no phase id" if not pid else "no base to compare against"
        print(json.dumps(res, sort_keys=True)); sys.exit(0)
    try:
        raw = subprocess.run(["git", "diff", "--cached", "--no-renames", "--name-status", "-z", since],
                             capture_output=True, check=True).stdout.split(b"\0")
    except Exception:
        res["note"] = "git could not list the changed paths"
        print(json.dumps(res, sort_keys=True)); sys.exit(0)
    entries, i = [], 0
    while i + 1 < len(raw):
        st, pth = raw[i].decode("ascii", "replace")[:1], raw[i + 1].decode("utf-8", "replace")
        i += 2
        if pth:
            entries.append((st, pth))
    # 1. baselines: a changed or deleted tests/ui-baselines/ path must be one
    # the phase declared (`id` covers all its viewports; `id@viewport` one).
    # A NEW baseline (a view captured for the first time) needs no
    # declaration, as for `phasekit ui-check --update`. An invalid
    # declaration covers nothing: ui-check refuses it whole.
    try:
        cfg = json.load(open(UI_CONFIG, encoding="utf-8"))
    except (OSError, ValueError):
        cfg = None
    cfg = cfg if isinstance(cfg, dict) else {}
    views = {}
    for pg in (cfg.get("pages") if isinstance(cfg.get("pages"), list) else []):
        if isinstance(pg, dict) and isinstance(pg.get("id"), str):
            vps = pg.get("viewports") if isinstance(pg.get("viewports"), list) and pg.get("viewports") else ["phone", "desktop"]
            views[pg["id"]] = [str(v) for v in vps]
    declared, pages, invalid = visual_decl(sec)
    # ui-check refuses a declaration naming a page or viewport the config
    # does not have (a prose word that happens to be a valid id): so here
    unknown = [d for d in pages if d.split("@")[0] not in views
               or ("@" in d and d.split("@", 1)[1] not in views[d.split("@")[0]])]
    cover = set() if (invalid or unknown) else set(pages)
    touched = [(st, p) for st, p in entries if p.startswith(BASELINES) and st != "A"]
    undeclared = []
    for st, p in touched:
        m = re.fullmatch(r"([A-Za-z0-9_.-]+)@((?:phone|desktop)(?:-dark)?)\.png", p[len(BASELINES):])
        if not m or not (m.group(1) in cover or "%s@%s" % (m.group(1), m.group(2)) in cover):
            undeclared.append(p)
    b = res["baselines"]
    b.update({"declared": declared, "pages": pages, "invalid": invalid, "unknown": unknown,
              "changed": [{"path": p, "status": st} for st, p in touched][:CAP_LIST],
              "undeclared": undeclared[:CAP_LIST], "undeclared_count": len(undeclared),
              "status": "none" if not touched else ("outside" if undeclared else "inside")})
    # 2. design review: a phase whose changed paths match `ui_paths` (the
    # `Planned paths:` glob dialect), with docs/project/DESIGN_SYSTEM.md
    # present, is expected to carry artifacts/design-review/<N>-<phase>.json
    # (standalone: any `*-<phase>.json`). Advisory only.
    d = res["design_review"]
    globs = [str(g) for g in cfg["ui_paths"]] if isinstance(cfg.get("ui_paths"), list) else []
    pats = [r for r in (glob_re(g) for g in globs) if r]
    ui_changed = sorted({p for st, p in entries if not p.startswith("artifacts/") and any(r.match(p) for r in pats)})
    d["ui_changed"], d["ui_changed_count"] = ui_changed[:20], len(ui_changed)
    rdir = "artifacts/design-review"
    # `<iteration>-<phase>`, bare (7-1.json); the spelled-out forms a
    # reviewer may write (iteration-7-phase-1.json) count too (review round 1)
    have = sorted(os.listdir(rdir)) if os.path.isdir(rdir) else []
    if label:
        want = "%s-%s.json" % (label, pid)
        forms = ["%s%s-%s%s.json" % (a, label, b, pid) for a in ("", "iteration-") for b in ("", "phase-")]
        found = next((n for n in forms if n in have and os.path.isfile(os.path.join(rdir, n))), None)
    else:
        want = "*-%s.json" % pid
        names = [n for n in have if n.endswith("-%s.json" % pid)]
        found = names[-1] if names else None
    if not os.path.isfile("docs/project/DESIGN_SYSTEM.md"):
        d.update({"status": "not-applicable", "note": "no docs/project/DESIGN_SYSTEM.md"})
    elif not ui_changed:
        d.update({"status": "not-applicable", "note": "no changed path matches ui_paths"})
    elif found:
        d.update({"status": "present", "record": rdir + "/" + found})
    else:
        d.update({"status": "missing", "record": rdir + "/" + want})
    print(json.dumps(res, sort_keys=True))
    sys.exit(0)

res = {"schema": 1, "phase": pid or None, "source": rel, "declared": False, "globs": [],
       "status": "underivable", "changed_count": None, "unplanned": [], "unplanned_count": None}
if not pid or not since:
    res["note"] = "no phase id" if not pid else "no base to compare against"
    print(json.dumps(res, sort_keys=True)); sys.exit(0)
try:
    raw = subprocess.run(["git", "diff", "--cached", "--no-renames", "--name-only", "-z", since],
                         capture_output=True, check=True).stdout.split(b"\0")
except Exception:
    res["note"] = "git could not list the changed paths"
    print(json.dumps(res, sort_keys=True)); sys.exit(0)
implicit = [glob_re(g) for g in IMPLICIT]
changed = sorted({p.decode("utf-8", "replace") for p in raw if p})
changed = [p for p in changed if not any(r.match(p) for r in implicit)]
res["changed_count"] = len(changed)
declared, globs = declared_globs(sec[1]) if sec else (False, [])
res["declared"], res["globs"] = declared, globs
if not declared:
    res["status"] = "no-plan-declared"
    res["note"] = ("docs/PHASES.md has no heading for phase %s" % pid) if not sec else "the phase declares no `Planned paths:`"
    print(json.dumps(res, sort_keys=True)); sys.exit(0)
pats = [r for r in (glob_re(g) for g in globs) if r]
unplanned = [p for p in changed if not any(r.match(p) for r in pats)]
res["unplanned_count"] = len(unplanned)
res["unplanned"] = unplanned[:200]
res["status"] = "outside" if unplanned else "inside"
print(json.dumps(res, sort_keys=True))
