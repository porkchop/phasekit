#!/usr/bin/env python3
"""The landing rules: four engine rules refused at a landing on growth only (v0.30.0).

WHY THIS EXISTS
---------------
The 2026-11-08 whole-system audit measured what two months of advisories had not
moved: source comments narrating which phase or criterion a line serves (30–61 %
of comment lines; "iteration" 905 times in one project's src/), compatibility
aliases kept "for one iteration" that nothing removed, tests that read source or
doc files as text (214 of 275 test files in one repo), and nothing bounding the
size of a doc, a module or a phase record. The one budget the loop maintains
mechanically (LEARNINGS, v0.19.5) held from the day it shipped; the advisories
never changed a count. So the rules are refused at the landing — but ONLY their
growth: the first landing after the engine moves records a baseline per rule per
file (`artifacts/lint-baseline.json`, tracked, the project's), a landing whose
changed paths RAISE a count is refused for exactly those paths, and a landing that
keeps a count equal or lower passes and rewrites the baseline downward. The debt
is never a refusal of the work, only its growth is; the baseline is the diet's
shopping list (foundry-meta designs/DESIGN-phasekit-landing-rules-and-tiers.md).

THE RULES
---------
  no-provenance   a COMMENT in a code root (source or test) that cites a phase,
                  iteration, criterion or roadmap id: `AC#n`, `AC-En`,
                  `iteration n`, `phase n`, `Rn` (followed by a space or a
                  separator), or `Provenance:` anywhere. A citation inside a
                  string literal (`key = "AC#3"`: a supervisor's own data) is
                  code, not a diary entry. Counted per line.
  no-text-reads   a TEST file's line that opens a source, markup, style or doc
                  file as text (`read_text(`, `readFileSync(`, `readFile(`,
                  `open(...).read()`) naming a path under a code root or docs/,
                  or a source-shaped file name. Reading a fixture, the declared
                  surface through `$PHASEKIT_CONTRACT`, a temporary path or a
                  file under artifacts/ is not counted. Counted per line.
  alias-expires   a compatibility alias the project declared in a phase record
                  (`aliases_added: [{"name", "in", "until"}]`, `until` an
                  iteration number) that is still present in its file at a
                  landing of a LATER iteration — judged only when that file is
                  among the changed paths. The declaration is primary; a rename
                  the record did not declare is detected heuristically
                  (`export { X as Y }`, `Y = X  # alias`, `// alias`), recorded
                  for one iteration, and its expiry is a NOTE, never a refusal.
  sizes           a doc under docs/ over 40 KB; a module in a code root over
                  600 lines; a section of docs/PHASES.md over 60 lines. Each
                  is one measure per file (or per PHASES section); it is a
                  finding only when it CROSSES the limit (under it, or absent,
                  at the baseline; over it now). A measure already over the
                  limit is recorded and never refused: it is the diet's work.

Exempt everywhere: artifacts/, docs/archive/, docs/acceptance.json, .phasekit*,
CHANGELOG*, a path with a `fixtures` or `__snapshots__` segment, and files that
are not text. Code roots: src app server packages orchestrator worker scripts
tests test (those that exist).

GROWTH ONLY, PER FILE
---------------------
With a baseline, only the paths named by `--paths` are judged: a count above the
baseline's is a finding (the file's lines are listed); a count at or below it
passes, and `--update` rewrites that file's entry downward (a deleted file's
entry goes). Paths not named are not judged and not rewritten. A new file starts
from 0.

A NEWBORN STARTS FROM ZERO; AN EXISTING TREE IS ADOPTED (v0.31.0)
-----------------------------------------------------------------
With no baseline on disk the project is a NEWBORN: `check` judges the WHOLE tree
against an empty baseline, whatever `--paths` says, so every violation is a
finding (a module already over its size limit is a crossing from zero), and a
green `--update` writes the empty baseline with `origin: born clean`. (v0.30.0 wrote the first
baseline over the tree and judged nothing, which grandfathered whatever a
from-zero project's first landing built: bed run c4 kept a text-reading test
for ever.) An EXISTING tree with debt is adopted deliberately by its on-ramp —
`phasekit init`, `migrate`, `upgrade`, the vendored `bootstrap`/`adopt` — which
runs `baseline --write --origin TEXT`: the counts as they stand become the
baseline, and `origin` records who adopted it and when. `--write` refuses to
replace a baseline that exists (`--force`): a rewritten baseline is a growth the
next landing would measure from.

Usage:
  python3 scripts/phasekit-lint.py check --repo DIR [--paths FILE|-] [--iteration N]
                                          [--record FILE]... [--update] [--json]
  python3 scripts/phasekit-lint.py baseline --repo DIR [--json]
  python3 scripts/phasekit-lint.py baseline --repo DIR --write [--origin TEXT] [--force]

Exit codes:
  0  `check`: no new violation in the judged paths (the baseline was written or
     updated when --update was given); `baseline`: printed or written
  2  usage error (argparse); `baseline --write` over a baseline that exists
     without --force
  3  `check`: findings — one `path:line: rule — detail` per line on stdout
     (`--json`: in `findings`); nothing was written
  5  could not complete: the repo path is not a directory, the baseline or a
     --record is not JSON or cannot be read, --paths cannot be read, or an
     unexpected internal error. Never means "no findings".
"""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path

EXIT_OK = 0
EXIT_USAGE = 2
EXIT_FINDINGS = 3
EXIT_FILE = 5

SCHEMA = 1
BASELINE_REL = "artifacts/lint-baseline.json"
PHASES_REL = "docs/PHASES.md"
CODE_ROOTS = ("src", "app", "server", "packages", "orchestrator", "worker", "scripts",
              "tests", "test")
CODE_EXT = (".py", ".ts", ".tsx", ".mts", ".js", ".mjs", ".cjs", ".jsx", ".sh", ".bash",
            ".go", ".rs", ".rb", ".php", ".java", ".kt", ".swift", ".c", ".h", ".cpp",
            ".hpp", ".cs")
DOC_LIMIT_BYTES = 40 * 1024
MODULE_LIMIT_LINES = 600
PHASES_SECTION_LIMIT_LINES = 60
RULES = ("no-provenance", "no-text-reads", "alias-expires", "sizes")

PROVENANCE_RE = re.compile(
    r"(?i:\bAC#\d|\bAC-E\d|\biteration[ -]\d+|\bphase[ -]\d+|\bProvenance:)"
    r"|(?<![A-Za-z0-9_./-])R\d{1,4}(?=[ :,.;)\]])")
READ_CALL_RE = re.compile(
    r"read_text\(|readFileSync\(|readFile\(|readTextFile\(|open\([^)]*\)\s*\.read\(")
READ_TARGET_RE = re.compile(
    r"""['"`](?:[^'"`]*/)?(?:docs|src|app|server|packages|orchestrator|worker|scripts)/"""
    r"""[^'"`]*['"`]"""
    r"""|['"`][^'"`]*\.(?:md|py|ts|tsx|js|mjs|cjs|jsx|sh|html|css|scss|yaml|yml|toml)['"`]""")
READ_EXEMPT_RE = re.compile(
    r"fixtures|__snapshots__|PHASEKIT_CONTRACT|artifacts/|tmp|TMPDIR|\.tmp\b|scratch",
    re.IGNORECASE)
ALIAS_TS_RE = re.compile(r"^\s*export\s*\{[^}]*\b(?P<src>\w+)\s+as\s+(?P<name>\w+)\b[^}]*\}")
ALIAS_COMMENT_RE = re.compile(
    r"^\s*(?:export\s+(?:const|let|var)\s+)?(?P<name>\w+)\s*=\s*(?P<src>\w+)\s*;?\s*"
    r"(?:#|//).*\balias\b",
    re.IGNORECASE)
PHASES_HEADING_RE = re.compile(r"^#{2,3}\s+(?P<title>.+?)\s*$")


class LintError(Exception):
    """Could not complete (exit 5)."""


# --- the tree --------------------------------------------------------------

def _rel(repo: Path, p: Path) -> str:
    return p.relative_to(repo).as_posix()


# phasekit's own files inside a VENDORED project (the engine's scripts, hooks and
# agents, `scaffold` class in .scaffold/manifest.json) are not the project's
# code: never judged, never in the baseline. The manifest is read when present;
# the engine's shipped script names cover a tree without one.
ENGINE_FILE_RE = re.compile(
    r"^(?:scripts/(?:run-until-done\.sh|run-phase\.sh|verify-phase\.sh|verify-in-container\.sh"
    r"|verify-container\.sh|container-setup\.sh|enrich-project\.py|phasekit[-.][^/]*)"
    r"|\.scaffold/.*|\.claude/hooks/.*|\.claude/agents/.*|CONTINUE_PROMPT\.txt)$")
_SCAFFOLD_PATHS: set[str] = set()


def load_scaffold_manifest(repo: Path) -> None:
    """Remember the `scaffold`-class paths of a vendored project's manifest (none: nothing)."""
    _SCAFFOLD_PATHS.clear()
    try:
        data = json.loads((repo / ".scaffold" / "manifest.json").read_text(encoding="utf-8"))
        for entry in data.get("files") or []:
            if isinstance(entry, dict) and entry.get("ownership") == "scaffold":
                _SCAFFOLD_PATHS.add(str(entry.get("path")))
    except (OSError, ValueError, AttributeError):
        pass


def is_exempt(rel: str) -> bool:
    parts = rel.split("/")
    if rel.startswith("artifacts/") or rel.startswith("docs/archive/"):
        return True
    if ENGINE_FILE_RE.match(rel) or rel in _SCAFFOLD_PATHS:
        return True
    if rel == "docs/acceptance.json" or parts[-1].startswith(".phasekit"):
        return True
    if parts[-1].upper().startswith("CHANGELOG"):
        return True
    if "fixtures" in parts or "__snapshots__" in parts or "node_modules" in parts:
        return True
    return any(part.startswith(".") and part not in (".", "") for part in parts[:-1])


def in_code_root(rel: str) -> bool:
    return rel.split("/", 1)[0] in CODE_ROOTS and "/" in rel


def is_code_file(rel: str) -> bool:
    return in_code_root(rel) and rel.endswith(CODE_EXT) and not is_exempt(rel)


def is_test_file(rel: str) -> bool:
    if not is_code_file(rel):
        return False
    parts = rel.split("/")
    name = parts[-1]
    if any(p in ("tests", "test", "__tests__", "spec") for p in parts[:-1]):
        return True
    return bool(re.match(r"test_.*\.py$|.*_test\.py$|.*\.(test|spec)\.[a-z]+$", name))


def is_doc_file(rel: str) -> bool:
    return rel.startswith("docs/") and rel.endswith(".md") and not is_exempt(rel)


def read_lines(path: Path) -> list[str] | None:
    """The file's lines, or None when it is not a regular UTF-8 text file."""
    try:
        st = os.lstat(path)
        if not stat.S_ISREG(st.st_mode):
            return None
        data = path.read_bytes()
    except OSError:
        return None
    if b"\0" in data[:8192]:
        return None
    try:
        return data.decode("utf-8").splitlines()
    except UnicodeDecodeError:
        return None


def tracked_or_present(repo: Path) -> list[str]:
    """Every file the project owns, relative, excluding exempt paths: in a git
    repository the tracked files plus the untracked ones .gitignore does not
    ignore (a gitignored build product under a code root is not the project's
    code — a newborn judged over it could never land); elsewhere, a walk."""
    out: list[str] = []
    try:
        r = subprocess.run(["git", "-C", str(repo), "ls-files", "-z", "--cached", "--others",
                            "--exclude-standard"], capture_output=True, timeout=120)
    except (OSError, subprocess.SubprocessError):
        r = None
    if r is not None and r.returncode == 0:
        for raw in r.stdout.split(b"\0"):
            if not raw:
                continue
            rel = raw.decode("utf-8", "surrogateescape")
            if not is_exempt(rel) and (repo / rel).is_file():
                out.append(rel)
        return sorted(set(out))
    for root, dirs, files in os.walk(repo):
        dirs[:] = [d for d in dirs if d not in (".git", "node_modules", ".venv", "venv")]
        for f in files:
            rel = _rel(repo, Path(root) / f)
            if not is_exempt(rel):
                out.append(rel)
    return sorted(out)


# --- the measures ----------------------------------------------------------

HASH_COMMENT_EXT = (".py", ".sh", ".bash", ".rb", ".yaml", ".yml", ".toml")
SLASH_COMMENT_RE = re.compile(r"(?:^|\s)(//|/\*|\*)")
HASH_COMMENT_RE = re.compile(r"(?:^|\s)#")


def comment_part(line: str, rel: str) -> str:
    """The comment portion of a code line (`''` when it has none): a `#` at the start or
    after whitespace for hash-comment languages, `//`, `/*` or a leading `*` for the rest.
    A citation inside a string literal (`key = "AC#3"`, a supervisor's own data) is code,
    not a diary entry; the audit measured comment density, and that is what is refused."""
    stripped = line.lstrip()
    if rel.endswith(HASH_COMMENT_EXT):
        m = HASH_COMMENT_RE.search(line)
    else:
        m = SLASH_COMMENT_RE.search(line)
        if stripped.startswith(("*", "/*", "//")):
            return stripped
    return line[m.start():] if m else ""


def provenance_lines(lines: list[str], rel: str = "x.py") -> list[tuple[int, str]]:
    out = []
    for i, ln in enumerate(lines, 1):
        if "Provenance:" in ln or PROVENANCE_RE.search(comment_part(ln, rel)):
            out.append((i, ln.rstrip()))
    return out


def text_read_lines(lines: list[str]) -> list[tuple[int, str]]:
    out = []
    for i, ln in enumerate(lines, 1):
        if not READ_CALL_RE.search(ln) or READ_EXEMPT_RE.search(ln):
            continue
        if READ_TARGET_RE.search(ln):
            out.append((i, ln.rstrip()))
    return out


def alias_lines(lines: list[str]) -> list[tuple[int, str, str]]:
    """(line, alias name, source name) for every heuristically detected alias."""
    out = []
    for i, ln in enumerate(lines, 1):
        if re.search(r"\bfrom\s+['\"]", ln):
            continue  # a re-export from another module is not an alias of this one
        m = ALIAS_TS_RE.match(ln) or ALIAS_COMMENT_RE.match(ln)
        if m and m.group("src") != "default" and m.group("name") != m.group("src"):
            out.append((i, m.group("name"), m.group("src")))
    return out


def phases_sections(lines: list[str]) -> dict[str, int]:
    """Section title -> line count, for docs/PHASES.md level-2/3 headings."""
    sections: dict[str, int] = {}
    title = None
    count = 0
    for ln in lines:
        m = PHASES_HEADING_RE.match(ln)
        if m:
            if title is not None:
                sections[title] = count
            title = m.group("title")[:80]
            count = 0
            continue
        if title is not None:
            count += 1
    if title is not None:
        sections[title] = count
    return sections


def measure_file(repo: Path, rel: str) -> dict:
    """Every rule's measure for one file: counts and the lines behind them."""
    if not (is_code_file(rel) or is_doc_file(rel) or rel == PHASES_REL):
        # Not a file any rule reads: present or not, nothing to measure — and
        # nothing to load (a newborn is judged over the whole tree at every
        # landing attempt; data and build directories must not be read for it).
        return {"present": (repo / rel).is_file()}
    lines = read_lines(repo / rel)
    out: dict = {"present": lines is not None}
    if lines is None:
        return out
    if is_code_file(rel):
        out["no-provenance"] = provenance_lines(lines, rel)
        out["aliases"] = alias_lines(lines)
        out["module_lines"] = len(lines)
    if is_test_file(rel):
        out["no-text-reads"] = text_read_lines(lines)
    if is_doc_file(rel):
        with contextlib.suppress(OSError):
            out["doc_bytes"] = (repo / rel).stat().st_size
    if rel == PHASES_REL:
        out["phases_sections"] = phases_sections(lines)
    return out


def size_measures(rel: str, m: dict) -> dict[str, int]:
    """The `sizes` entries one file contributes: key -> measure."""
    out: dict[str, int] = {}
    if "module_lines" in m:
        out[rel] = m["module_lines"]
    if "doc_bytes" in m:
        out[rel] = m["doc_bytes"]
    for title, n in (m.get("phases_sections") or {}).items():
        out[f"{rel}#{title}"] = n
    return out


def size_limit(key: str) -> tuple[int, str]:
    if "#" in key:
        return PHASES_SECTION_LIMIT_LINES, "lines in the section"
    if key.startswith("docs/"):
        return DOC_LIMIT_BYTES, "bytes"
    return MODULE_LIMIT_LINES, "lines"


# --- the baseline ----------------------------------------------------------

def empty_baseline() -> dict:
    return {"schema": SCHEMA,
            "note": ("the landing rules' baseline, per rule per file, maintained by phasekit "
                     "run-until-done.sh at every verdict landing (v0.30.0): a landing is refused "
                     "when a count rises in a path it changed; equal or lower rewrites the entry "
                     "downward; never hand-edited"),
            "rules": {"no-provenance": {}, "no-text-reads": {}, "sizes": {}},
            "aliases": []}


def read_baseline(path: Path) -> dict | None:
    if not path.exists():
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LintError(f"{BASELINE_REL} cannot be read as JSON ({type(exc).__name__})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("rules"), dict):
        raise LintError(f"{BASELINE_REL} is not a baseline object (no `rules`)")
    base = empty_baseline()
    for rule in ("no-provenance", "no-text-reads", "sizes"):
        entries = data["rules"].get(rule)
        if entries is None:
            entries = {}
        if not isinstance(entries, dict):
            raise LintError(f"{BASELINE_REL}: rules.{rule} is not an object")
        base["rules"][rule] = {str(k): int(v) for k, v in entries.items()
                               if isinstance(v, (int, float))}
    aliases = data.get("aliases") or []
    base["aliases"] = [a for a in aliases if isinstance(a, dict)]
    origin = data.get("origin")
    base["origin"] = origin if isinstance(origin, str) and origin else None
    return base


def write_baseline(path: Path, base: dict) -> None:
    out: dict = {"schema": SCHEMA, "note": base["note"]}
    if base.get("origin"):
        out["origin"] = base["origin"]  # v0.31.0: who wrote the first baseline, and when
    out["rules"] = {r: dict(sorted(base["rules"][r].items()))
                    for r in ("no-provenance", "no-text-reads", "sizes")}
    out["aliases"] = sorted(base["aliases"], key=lambda a: (str(a.get("in")), str(a.get("name"))))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(out, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError as exc:
        raise LintError(f"cannot write {BASELINE_REL}: {os.strerror(exc.errno or 0)}") from exc


def full_baseline(repo: Path) -> dict:
    base = empty_baseline()
    for rel in tracked_or_present(repo):
        m = measure_file(repo, rel)
        if not m.get("present"):
            continue
        if m.get("no-provenance"):
            base["rules"]["no-provenance"][rel] = len(m["no-provenance"])
        if m.get("no-text-reads"):
            base["rules"]["no-text-reads"][rel] = len(m["no-text-reads"])
        for key, n in size_measures(rel, m).items():
            limit, _ = size_limit(key)
            if n > limit:
                base["rules"]["sizes"][key] = n
    return base


# --- aliases ---------------------------------------------------------------

def _int_or_none(v) -> int | None:
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v
    if isinstance(v, str) and re.fullmatch(r"\s*(?:iteration[-_ ]*)?(\d+)\s*", v, re.I):
        return int(re.search(r"\d+", v).group(0))
    return None


def record_aliases(path: Path, shown: str) -> tuple[list[dict], list[str]]:
    """A record's declared aliases, and findings for malformed declarations."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as exc:
        raise LintError(f"cannot read {shown} as JSON ({type(exc).__name__})") from exc
    if not isinstance(data, dict) or data.get("aliases_added") is None:
        return [], []
    raw = data["aliases_added"]
    if not isinstance(raw, list):
        return [], [f"{shown}: `aliases_added` must be an array of {{name, in, until}} "
                    f"objects (or absent); got {type(raw).__name__}"]
    out, bad = [], []
    for i, a in enumerate(raw):
        if not isinstance(a, dict):
            bad.append(f"{shown}: aliases_added[{i}] is not an object")
            continue
        name, where, until = a.get("name"), a.get("in"), _int_or_none(a.get("until"))
        if not (isinstance(name, str) and name.strip()) or not (isinstance(where, str)
                                                                 and where.strip()):
            bad.append(f"{shown}: aliases_added[{i}] needs a non-empty `name` and `in` (a path)")
            continue
        if until is None:
            bad.append(f"{shown}: aliases_added[{i}] ({name}) needs `until`, the last iteration "
                       "number the alias may live through")
            continue
        out.append({"name": name.strip(), "in": where.strip(), "until": until})
    return out, bad


def merge_aliases(base: dict, declared: list[dict], detected: list[dict]) -> list[str]:
    """Declared aliases replace a same-named entry; detected ones fill gaps. Notes."""
    notes = []
    by_key = {(a.get("name"), a.get("in")): a for a in base["aliases"]}
    for a in declared:
        by_key[(a["name"], a["in"])] = dict(a, declared=True)
    for a in detected:
        if (a["name"], a["in"]) not in by_key:
            by_key[(a["name"], a["in"])] = dict(a, declared=False)
            notes.append(f"{a['in']}:{a['line']}: alias `{a['name']}` (of `{a['src']}`) was not "
                         f"declared in the record; recorded until iteration {a['until']} — "
                         "declare it in `aliases_added` to choose its expiry")
    base["aliases"] = list(by_key.values())
    return notes


def expired_aliases(repo: Path, base: dict, iteration: int | None,
                    judged: set[str]) -> tuple[list[str], list[str]]:
    """(findings, notes) for aliases past their `until` that are still present in a JUDGED
    file — a session that touched nothing in a file is never refused for it. A declared
    alias past its expiry is a finding; one the heuristic detected (never declared) is a
    note, as the design says a disputed heuristic is never a refusal. The baseline is pruned
    of aliases whose file or name is gone."""
    findings: list[str] = []
    notes: list[str] = []
    keep = []
    for a in base["aliases"]:
        name, where, until = a.get("name"), a.get("in"), _int_or_none(a.get("until"))
        if not isinstance(name, str) or not isinstance(where, str) or until is None:
            continue
        if where not in judged:
            keep.append(a)
            continue
        lines = read_lines(repo / where)
        if lines is None:
            continue  # the file is gone: so is the alias
        hits = [i for i, ln in enumerate(lines, 1) if re.search(rf"\b{re.escape(name)}\b", ln)]
        if not hits:
            continue  # removed: pruned
        keep.append(a)
        if iteration is None or until >= iteration:
            continue
        text = (f"{where}:{hits[0]}: alias-expires — `{name}` was declared until iteration "
                f"{until} and is still present at iteration {iteration}; remove it (and its "
                "callers), or re-declare it in this record's `aliases_added` with a later `until` "
                "and say why")
        if a.get("declared", False):
            findings.append(text)
        else:
            notes.append(text + " (detected, never declared: a note, not a refusal)")
    base["aliases"] = keep
    return findings, notes


# --- check -----------------------------------------------------------------

def read_paths(spec: str | None) -> list[str] | None:
    if spec is None:
        return None
    try:
        text = sys.stdin.read() if spec == "-" else Path(spec).read_text(encoding="utf-8")
    except OSError as exc:
        raise LintError(f"cannot read --paths {spec}: {os.strerror(exc.errno or 0)}") from exc
    return [ln.strip() for ln in text.splitlines() if ln.strip()]


def judge(repo: Path, base: dict, paths: list[str], iteration: int | None,
          declared: list[dict],
          since: str = "at the last landing") -> tuple[list[str], list[str], dict]:
    """Findings, notes, and the baseline as it would be rewritten for the judged paths.
    `since` names what the baseline's count is ("at the last landing"; a newborn's
    "for a newborn, judged from zero")."""
    findings: list[str] = []
    notes: list[str] = []
    next_base = {"note": base["note"], "origin": base.get("origin"),
                 "rules": {r: dict(base["rules"][r])
                           for r in ("no-provenance", "no-text-reads", "sizes")},
                 "aliases": list(base["aliases"])}
    detected: list[dict] = []
    judged: set[str] = set()
    for rel in paths:
        while rel.startswith("./"):
            rel = rel[2:]
        if not rel or is_exempt(rel):
            continue
        judged.add(rel)
        m = measure_file(repo, rel)
        if not m.get("present"):
            for rule in ("no-provenance", "no-text-reads"):
                next_base["rules"][rule].pop(rel, None)
            for key in list(next_base["rules"]["sizes"]):
                if key == rel or key.startswith(rel + "#"):
                    next_base["rules"]["sizes"].pop(key, None)
            continue
        for rule in ("no-provenance", "no-text-reads"):
            hits = m.get(rule) or []
            before = base["rules"][rule].get(rel, 0)
            if len(hits) > before:
                findings.append(f"{rel}: {rule} — {len(hits)} line(s), up from {before} {since}; "
                                "the lines:")
                findings.extend(f"{rel}:{i}: {rule} — {ln.strip()[:120]}" for i, ln in hits)
            elif hits:
                next_base["rules"][rule][rel] = len(hits)
            else:
                next_base["rules"][rule].pop(rel, None)
        measures = size_measures(rel, m)
        for key, n in measures.items():
            limit, unit = size_limit(key)
            before = base["rules"]["sizes"].get(key, 0)
            # A CROSSING is refused: under the limit (or absent) at the last landing,
            # over it now. A measure already over the limit at the baseline is the
            # maintenance lane's work, never a refusal (a 15,000-line module and a
            # 100 KB PHASES.md gain lines at every phase; refusing that is a stall).
            if n > limit and before <= limit:
                shown = key.replace("#", " section `", 1) + ("`" if "#" in key else "")
                findings.append(f"{rel}: sizes — {shown} is {n} {unit} (limit {limit}), up from "
                                f"{before or 'under the limit'} {since}; split it, or "
                                "move what does not belong")
            elif n > limit:
                next_base["rules"]["sizes"][key] = n
            else:
                next_base["rules"]["sizes"].pop(key, None)
        for k in [k for k in next_base["rules"]["sizes"]
                  if k.startswith(rel + "#") and k not in measures]:
            next_base["rules"]["sizes"].pop(k, None)  # a PHASES section renamed or removed
        for line, name, src in m.get("aliases") or []:
            detected.append({"name": name, "src": src, "in": rel, "line": line,
                             "until": (iteration + 1) if iteration is not None else 0})
    notes.extend(merge_aliases(next_base, declared, detected))
    expired, expired_notes = expired_aliases(repo, next_base, iteration, judged)
    findings.extend(expired)
    notes.extend(expired_notes)
    return findings, notes, next_base


def cmd_check(args) -> int:
    repo = _repo(args.repo)
    base_path = repo / BASELINE_REL
    base = read_baseline(base_path)
    declared: list[dict] = []
    record_findings: list[str] = []
    for rec in args.record or []:
        p = Path(rec)
        p = p if p.is_absolute() else Path.cwd() / p
        aliases, bad = record_aliases(p, _shown(repo, p))
        declared.extend(aliases)
        record_findings.extend(bad)
    iteration = _int_or_none(args.iteration) if args.iteration is not None else None
    if base is None:
        # v0.31.0 (B1 gap): no baseline means a NEWBORN — the whole tree is judged
        # against an empty baseline, whatever --paths says, so every violation is a
        # finding (a module already over its size limit is a crossing from zero);
        # a green --update writes the empty baseline with origin "born clean". An
        # existing tree is adopted by its on-ramp (`baseline --write`), never here.
        newborn = (f"no {BASELINE_REL} yet: a newborn — the whole tree is judged against an "
                   "empty baseline, every violation refuses")
        findings, notes, next_base = judge(repo, empty_baseline(), tracked_or_present(repo),
                                           iteration, declared,
                                           since="for a newborn (judged from zero)")
        findings = record_findings + findings
        if findings:
            return _emit(args, findings, [newborn], written=False)
        if args.update:
            next_base["origin"] = (f"born clean: written by the first landing on {_today()}; "
                                   "the tree carried no violation")
            write_baseline(base_path, next_base)
            return _emit(args, [], [f"{BASELINE_REL} written: born clean — the first landing "
                                     "found no violation in the tree"], written=True)
        return _emit(args, [], [newborn + "; the first green landing writes it"], written=False)
    paths = read_paths(args.paths)
    if paths is None:
        paths = tracked_or_present(repo)
    findings, notes, next_base = judge(repo, base, paths, iteration, declared)
    findings = record_findings + findings
    if findings:
        return _emit(args, findings, notes, written=False)
    if args.update:
        write_baseline(base_path, next_base)
    return _emit(args, [], notes, written=bool(args.update))


def _emit(args, findings: list[str], notes: list[str], written: bool) -> int:
    if args.json:
        print(json.dumps({"schema": SCHEMA, "baseline": BASELINE_REL, "findings": findings,
                          "notes": notes, "written": written}, indent=2))
    else:
        for ln in findings:
            print(ln)
        for ln in notes:
            print(f"phasekit lint: {ln}")
        if not findings and not notes:
            print("phasekit lint: no new violation in the judged paths")
    return EXIT_FINDINGS if findings else EXIT_OK


def _today() -> str:
    return time.strftime("%Y-%m-%d", time.gmtime())


def cmd_baseline(args) -> int:
    repo = _repo(args.repo)
    base = full_baseline(repo)
    counts = {rule: (len(base["rules"][rule]), sum(base["rules"][rule].values()))
              for rule in ("no-provenance", "no-text-reads", "sizes")}
    if args.write:
        # v0.31.0: the on-ramps' door — an existing tree is ADOPTED: its counts as
        # they stand become the baseline, and `origin` says who and when. A tree
        # that measures empty is born clean (phasekit init over a fresh project).
        base_path = repo / BASELINE_REL
        if base_path.exists() and not args.force:
            print(f"phasekit lint: {BASELINE_REL} exists; --write replaces it only with --force "
                  "(a rewritten baseline is a growth the next landing would measure from)",
                  file=sys.stderr)
            return EXIT_USAGE
        who = args.origin or "phasekit lint baseline --write"
        total = sum(n for _, n in counts.values())
        kind = "born clean" if total == 0 else "adopted"
        base["origin"] = f"{kind}: measured over the whole tree by {who} on {_today()}"
        write_baseline(base_path, base)
        if args.json:
            print(json.dumps(base, indent=2))
        else:
            summary = "; ".join(f"{rule} {files} file(s), {n} total" for rule, (files, n)
                                in counts.items())
            print(f"phasekit lint: {BASELINE_REL} written ({kind}) — {summary}; origin: "
                  f"{base['origin']}")
        return EXIT_OK
    if args.json:
        print(json.dumps(base, indent=2))
    else:
        for rule, (files, n) in counts.items():
            print(f"{rule}: {files} file(s), {n} total")
    return EXIT_OK


# --- CLI -------------------------------------------------------------------

def _repo(arg: str) -> Path:
    try:
        st = os.stat(arg)
    except OSError as exc:
        raise LintError(f"--repo {arg}: {os.strerror(exc.errno or 0)}") from exc
    if not stat.S_ISDIR(st.st_mode):
        raise LintError(f"--repo {arg} is not a directory")
    repo = Path(arg).resolve()
    load_scaffold_manifest(repo)
    return repo


def _shown(repo: Path, path: Path) -> str:
    try:
        return str(path.resolve().relative_to(repo))
    except ValueError:
        return str(path)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="phasekit lint",
        description="The landing rules, refused on growth only against "
                    "artifacts/lint-baseline.json.")
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("check", help="judge the changed paths against the baseline")
    p.add_argument("--repo", default=".", help="project root (default: .)")
    p.add_argument("--paths", metavar="FILE", help="the changed paths, one per line (- for stdin); "
                                                  "absent: every file")
    p.add_argument("--iteration", metavar="N", help="the landing iteration's number (aliases)")
    p.add_argument("--record", action="append", metavar="FILE",
                   help="a phase record whose `aliases_added` to read (repeatable)")
    p.add_argument("--update", action="store_true",
                   help="write the baseline (first run) or rewrite the judged entries downward")
    p.add_argument("--json", action="store_true", help="print the result as JSON")
    b = sub.add_parser("baseline", help="measure the whole tree (prints; --write adopts it)")
    b.add_argument("--repo", default=".", help="project root (default: .)")
    b.add_argument("--json", action="store_true", help="print the baseline as JSON")
    b.add_argument("--write", action="store_true",
                   help="ADOPT the tree: write the measured counts as the baseline, with an origin")
    b.add_argument("--origin", metavar="TEXT",
                   help="with --write: who adopts (an on-ramp's name; default: this command)")
    b.add_argument("--force", action="store_true",
                   help="with --write: replace a baseline that exists")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    handler = {"check": cmd_check, "baseline": cmd_baseline}[args.cmd]
    try:
        return handler(args)
    except LintError as exc:
        print(f"phasekit lint: {exc}", file=sys.stderr)
        return EXIT_FILE
    except Exception as exc:  # noqa: BLE001 — never let a traceback become a verdict
        print(f"phasekit lint: internal error ({type(exc).__name__}: {exc})", file=sys.stderr)
        return EXIT_FILE


if __name__ == "__main__":
    sys.exit(main())
