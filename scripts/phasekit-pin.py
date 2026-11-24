#!/usr/bin/env python3
"""phasekit's engine outside the repository (v0.19.0): pins, the engine store,
and the verbs that work on a PINNED project.

A pinned project tracks `.phasekit-version` (one release tag) and none of
phasekit's engine files: the loop, the hooks, the agents, the scaffold docs and
the container setup live in a read-only engine checkout outside the tree,
`<store>/<tag>/`, filled by `git archive <tag>` from the canonical clone. A
vendored project (scripts/run-until-done.sh in its own tree) keeps working
exactly as before; nothing here touches one except `migrate`, which converts it.

Verbs (run by scripts/phasekit.sh; all operate on the project around the cwd):

  resolve                 print the engine directory for this project's pin
                          (fetching it first unless offline — see below)
  engines install TAG     fill <store>/TAG (idempotent; verified, read-only)
  engines list            the installed engines
  engines path TAG        print <store>/TAG (exit 6 when not installed)
  init [PROFILE]          a NEW pinned project: the pin, the project's own docs,
                          its gate, settings (permissions only); one commit
  migrate [--discard-local] [--dry-run]
                          a VENDORED project -> pinned: delete exactly the
                          manifest's scaffold entries and .scaffold/, write the
                          pin, strip the hook wiring from .claude/settings.json,
                          run the gate under the engine, one commit. Idempotent.
  check                   the pinned project's health (exit 0 / 3 / 6)
  upgrade [--to TAG]      a pin bump through the project's gate, one commit
  plugin install|status   the Claude Code plugin for interactive sessions
  docs                    print the engine's docs directory
  verify-runner [--tier auto|fast|full] [--json] [--timeout S]
                          (v0.20.0; `phasekit verify --in-runner`) run the
                          project's gate in the runner image exactly as the
                          upgrade gate does — a MEASUREMENT, never a verdict
                          the loop reuses; either layout
  land-runner [--json] [--timeout S] [--push] [--squash-target B] [--work-branch B]
                          (v0.21.0; `phasekit land --in-runner`) the loop's
                          recovery-only pass (MAX_ITERATIONS=0) in the runner
                          image through the same harness: lands a stranded
                          verdict artifact, verify-gated; either layout

Auto-fetch: a pin the store lacks is installed on first use from the canonical
clone's own tags (git objects, so the bytes are the tag's tree); a tag the
clone lacks is fetched from the clone's `origin` first. PHASEKIT_NO_AUTO_FETCH=1
(offline use) turns both off: the verb then fails with exit 6 naming
`phasekit engines install TAG`. Never a network fetch of anything but git tags.

Exit codes: 0 ok; 1 error; 2 usage / not a project of the right kind; 3 check
found a leftover (a tracked engine path, stale hook wiring); 4 the gate was
red and nothing changed (verify-runner: the gate was not green); 5
verify-runner only: the gate did not run (no runner, no gate, an unusable
contracts provider, interrupted); 6 the pinned engine is not installed (and was not
fetched). land-runner: 0 landed, 3 nothing to land, 4 failed, 5 not run, 7 refused
(contracts/interface.json facts.land_in_runner).
"""

import argparse
import contextlib
import importlib.util
import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ENGINE = Path(__file__).resolve().parent.parent
PIN_FILE = ".phasekit-version"
VERSION_FILE = ".engine-version"
COMMIT_FILE = ".engine-commit"
TAG_RE = re.compile(r"^v(\d+)\.(\d+)\.(\d+)$")
# The first engine that can run a project from outside its tree.
MIN_ENGINE = (0, 19, 0)
NO_AUTO_FETCH_ENV = "PHASEKIT_NO_AUTO_FETCH"
STORE_ENV = "PHASEKIT_ENGINE_STORE"
ENGINE_LOCK_ENV = "PHASEKIT_ENGINE_DIR"
PLUGIN_NAME = "phasekit"
MARKETPLACE_NAME = "phasekit"
MIGRATE_SUBJECT = "chore(phasekit): migrate to the engine outside the repo"
PIN_SUBJECT = "chore(phasekit): pin"
INIT_SUBJECT = "chore(phasekit): init"
# The engine's container-side mount and its docs, for prompts and messages.
ENGINE_CONTAINER_DIR = "/opt/phasekit"

EXIT_OK = 0
EXIT_ERROR = 1
EXIT_USAGE = 2
EXIT_LEFTOVER = 3
EXIT_GATE_RED = 4
EXIT_NOT_RUN = 5
EXIT_NOT_INSTALLED = 6
EXIT_REFUSED = 7  # land-runner only: it would race a writer


class PinError(Exception):
    def __init__(self, message, code=EXIT_ERROR):
        super().__init__(message)
        self.code = code


def say(msg):
    print(msg, flush=True)


def warn(msg):
    print(msg, file=sys.stderr, flush=True)


# --- the enrich engine (profiles, templates, the gate runner) ----------------

_ENRICH = None


def enrich():
    """scripts/enrich-project.py as a module (its name has a hyphen)."""
    global _ENRICH
    if _ENRICH is None:
        spec = importlib.util.spec_from_file_location(
            "phasekit_enrich", ENGINE / "scripts" / "enrich-project.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _ENRICH = module
    return _ENRICH


# --- versions, the store, the canonical clone --------------------------------

def surface():
    """scripts/phasekit-surface.py as a module (the read-vs-literal lexer)."""
    spec = importlib.util.spec_from_file_location(
        "phasekit_surface_pin", ENGINE / "scripts" / "phasekit-surface.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def parse_tag(tag):
    m = TAG_RE.match(tag or "")
    return tuple(int(x) for x in m.groups()) if m else None


def engine_version(engine=ENGINE):
    """The release tag an engine checkout IS, or its describe string, or None.

    A store engine records its tag at install (.engine-version); the canonical
    clone answers with `git describe` (a tag only when it sits exactly on one).
    """
    engine = Path(engine)
    f = engine / VERSION_FILE
    if f.is_file():
        v = f.read_text(encoding="utf-8").strip()
        return v or None
    if (engine / ".git").exists():
        r = subprocess.run(["git", "-C", str(engine), "describe", "--tags", "--always"],
                           capture_output=True, text=True)
        if r.returncode == 0:
            return r.stdout.strip() or None
    return None


def store_dir():
    env = (os.environ.get(STORE_ENV) or "").strip()
    if env:
        return Path(env).expanduser().resolve()
    if (ENGINE / ".git").exists():
        return ENGINE / "engines"
    if ENGINE.parent.name == "engines":
        return ENGINE.parent
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    return Path(base) / "phasekit" / "engines"


def canonical_clone():
    """The phasekit git clone that holds the release tags."""
    env = (os.environ.get("PHASEKIT_HOME") or "").strip()
    candidates = [Path(env).expanduser()] if env else []
    candidates += [ENGINE, store_dir().parent]
    base = os.environ.get("XDG_DATA_HOME") or os.path.join(os.path.expanduser("~"), ".local", "share")
    candidates.append(Path(base) / "phasekit")
    for c in candidates:
        if (c / ".git").exists() and (c / "scripts" / "run-until-done.sh").is_file():
            return c.resolve()
    return None


def auto_fetch_allowed():
    return os.environ.get(NO_AUTO_FETCH_ENV) != "1"


def _git(cwd, *args, check=False):
    r = subprocess.run(["git", "-C", str(cwd), *args], capture_output=True, text=True)
    if check and r.returncode != 0:
        raise PinError(f"git {' '.join(args)}: {(r.stderr or '').strip()}")
    return r


def tag_commit(clone, tag):
    r = _git(clone, "rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}")
    return r.stdout.strip() if r.returncode == 0 else None


def validate_tag(tag):
    v = parse_tag(tag)
    if v is None:
        raise PinError(f"'{tag}' is not a release tag (vMAJOR.MINOR.PATCH)", EXIT_USAGE)
    if v < MIN_ENGINE:
        raise PinError(
            f"{tag} predates the engine outside the repository (v0.19.0): it cannot run a "
            "pinned project. Pin v0.19.0 or later.", EXIT_USAGE)
    return v


def engine_ok(path, tag):
    path = Path(path)
    return (path / "scripts" / "run-until-done.sh").is_file() and \
        (path / VERSION_FILE).is_file() and \
        (path / VERSION_FILE).read_text(encoding="utf-8").strip() == tag


def _make_read_only(root):
    for dirpath, dirnames, filenames in os.walk(root, topdown=False):
        for name in filenames:
            p = os.path.join(dirpath, name)
            if os.path.islink(p):
                continue
            mode = os.lstat(p).st_mode
            os.chmod(p, stat.S_IMODE(mode) & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
        mode = os.lstat(dirpath).st_mode
        os.chmod(dirpath, stat.S_IMODE(mode) & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))


def _make_writable(root):
    for dirpath, _dirnames, filenames in os.walk(root):
        os.chmod(dirpath, stat.S_IMODE(os.lstat(dirpath).st_mode) | stat.S_IWUSR)
        for name in filenames:
            p = os.path.join(dirpath, name)
            if not os.path.islink(p):
                os.chmod(p, stat.S_IMODE(os.lstat(p).st_mode) | stat.S_IWUSR)


def _safe_members(tar, dest):
    dest = os.path.realpath(dest)
    for m in tar.getmembers():
        name = m.name
        if name.startswith("/") or ".." in Path(name).parts:
            raise PinError(f"refusing archive member {name!r}")
        if not (m.isfile() or m.isdir() or m.issym()):
            raise PinError(f"refusing archive member {name!r} (type {m.type!r})")
        if m.issym():
            link = os.path.normpath(os.path.join(os.path.dirname(name), m.linkname))
            if m.linkname.startswith("/") or link.startswith(".."):
                raise PinError(f"refusing symlink {name!r} -> {m.linkname!r} out of the engine")
        target = os.path.realpath(os.path.join(dest, name))
        if not (target == dest or target.startswith(dest + os.sep)):
            raise PinError(f"refusing archive member {name!r} outside the engine")
        yield m


def _sweep_stale_installs(store):
    """A killed install leaves its .install-* directory; one an hour old is no
    install in progress."""
    import time
    for d in Path(store).glob(".install-*"):
        try:
            if time.time() - d.stat().st_mtime > 3600:
                _make_writable(d)
                shutil.rmtree(d, ignore_errors=True)
        except OSError:
            pass


def install_engine(tag, quiet=False, allow_fetch=None):
    """Install TAG into the store; returns its path. Idempotent.

    The bytes come from `git archive` of the tag's commit in the canonical
    clone: git's object store is content-addressed, so what lands is exactly
    the tree the tag names. A tag the clone lacks is fetched from the clone's
    own `origin` first (auto-fetch, unless PHASEKIT_NO_AUTO_FETCH=1). The
    engine is extracted beside its final path, checked, made read-only and
    renamed into place in one step, so a reader never sees half an engine.
    """
    validate_tag(tag)
    store = store_dir()
    final = store / tag
    if engine_ok(final, tag):
        if not quiet:
            warn(f"phasekit engines: {tag} already installed at {final}")
        return final
    if final.exists():
        raise PinError(f"{final} exists but is not a complete {tag} engine; move it aside "
                       "and run `phasekit engines install " + tag + "` again")
    clone = canonical_clone()
    if clone is None:
        raise PinError("no phasekit clone holds the release tags here (install phasekit: "
                       "install.sh, or set PHASEKIT_HOME to a phasekit clone)",
                       EXIT_NOT_INSTALLED)
    commit = tag_commit(clone, tag)
    if commit is None:
        fetch = auto_fetch_allowed() if allow_fetch is None else allow_fetch
        if not fetch:
            raise PinError(f"tag {tag} is not in {clone} and fetching is off "
                           f"({NO_AUTO_FETCH_ENV}=1); run `git -C {clone} fetch --tags` "
                           f"and `phasekit engines install {tag}`", EXIT_NOT_INSTALLED)
        if not quiet:
            warn(f"phasekit engines: fetching tags into {clone} for {tag}")
        r = _git(clone, "fetch", "--tags", "--quiet", "origin")
        commit = tag_commit(clone, tag)
        if commit is None:
            detail = (r.stderr or "").strip().splitlines()
            raise PinError(f"tag {tag} does not exist in {clone} or its origin"
                           + (f" ({detail[-1]})" if detail else ""), EXIT_NOT_INSTALLED)
    store.mkdir(parents=True, exist_ok=True)
    _sweep_stale_installs(store)
    tmp = Path(tempfile.mkdtemp(prefix=f".install-{tag}-", dir=str(store)))
    os.chmod(tmp, 0o755)  # mkdtemp's 0700 would hide the engine from a container user
    try:
        proc = subprocess.run(["git", "-C", str(clone), "archive", "--format=tar", commit],
                              capture_output=True)
        if proc.returncode != 0:
            raise PinError(f"git archive {tag}: {proc.stderr.decode(errors='replace').strip()}")
        import io
        with tarfile.open(fileobj=io.BytesIO(proc.stdout), mode="r:") as tar:
            members = list(_safe_members(tar, tmp))
            for m in members:
                tar.extract(m, path=str(tmp), set_attrs=True)
        if not (tmp / "scripts" / "run-until-done.sh").is_file():
            raise PinError(f"{tag} has no scripts/run-until-done.sh — not a phasekit engine")
        (tmp / VERSION_FILE).write_text(tag + "\n", encoding="utf-8")
        (tmp / COMMIT_FILE).write_text(commit + "\n", encoding="utf-8")
        _make_read_only(tmp)
        try:
            os.rename(tmp, final)
        except OSError:
            if engine_ok(final, tag):  # another install won the race
                _make_writable(tmp)
                shutil.rmtree(tmp, ignore_errors=True)
                return final
            raise
    except BaseException:
        if tmp.exists():
            _make_writable(tmp)
            shutil.rmtree(tmp, ignore_errors=True)
        raise
    if not quiet:
        warn(f"phasekit engines: installed {tag} ({commit[:12]}) at {final} (read-only)")
    return final


# --- projects ----------------------------------------------------------------

def project_root(start=None):
    start = Path(start or os.getcwd())
    r = _git(start, "rev-parse", "--show-toplevel")
    if r.returncode != 0:
        return None
    return Path(r.stdout.strip()).resolve()


def layout(root):
    """pinned | vendored | none — the pin wins (see scripts/phasekit.sh pk_layout)."""
    root = Path(root)
    if (root / PIN_FILE).is_file():
        return "pinned"
    if (root / "scripts" / "run-until-done.sh").is_file():
        return "vendored"
    return "none"


def read_pin(root):
    p = Path(root) / PIN_FILE
    try:
        pin = p.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise PinError(f"cannot read {p}: {exc}") from exc
    if parse_tag(pin) is None:
        raise PinError(f"{p} holds {pin!r}, not a release tag (vMAJOR.MINOR.PATCH)", EXIT_USAGE)
    return pin


def resolve_engine(root, fetch=True):
    """The engine directory that runs this pinned project."""
    lock = (os.environ.get(ENGINE_LOCK_ENV) or "").strip()
    if lock and (Path(lock) / "scripts" / "run-until-done.sh").is_file():
        return Path(lock).resolve()  # a running loop's own engine, whatever the pin says now
    pin = read_pin(root)
    validate_tag(pin)
    if is_store_engine(ENGINE, pin):
        return ENGINE  # this CLI IS that engine (in the container: /opt/phasekit)
    candidate = store_dir() / pin
    if engine_ok(candidate, pin):
        return candidate
    if fetch and auto_fetch_allowed():
        warn(f"phasekit: {root.name} pins {pin}, which is not installed — installing it")
        return install_engine(pin, quiet=False)
    raise PinError(f"{root.name} pins {pin}, which is not installed here: run "
                   f"`phasekit engines install {pin}`", EXIT_NOT_INSTALLED)


def require_project(kind):
    root = project_root()
    if root is None:
        raise PinError("not inside a git repository", EXIT_USAGE)
    lay = layout(root)
    if kind and lay != kind:
        raise PinError(f"{root} is not a {kind} phasekit project (it is {lay})", EXIT_USAGE)
    return root


# --- settings, templates -----------------------------------------------------

# The hooks phasekit itself wires in a vendored project (the plugin provides
# them in a pinned one). A project's OWN hooks under .claude/hooks/ are its
# business: never stripped, never a leftover.
# v0.29.0: compact-reanchor retired (0 fires in 574 session logs); it stays in
# this STRIP list so a migrate still removes a pre-v0.29.0 project's wiring.
ENGINE_HOOKS = ("deny-dangerous-commands", "require-verdict", "wrapup-nudge", "compact-reanchor")
_ENGINE_HOOK_RE = re.compile(r"(^|[\s/\"'])\.claude/hooks/(" + "|".join(ENGINE_HOOKS) + r")\.sh\b")


def _is_engine_hook(command):
    return isinstance(command, str) and _ENGINE_HOOK_RE.search(command) is not None


def strip_hook_wiring(settings):
    """settings.json minus every hook entry that runs a .claude/hooks/ script
    (phasekit's vendored wiring); other hooks, and every other key, untouched."""
    out = dict(settings)
    hooks = settings.get("hooks")
    if not isinstance(hooks, dict):
        return out
    new_hooks = {}
    for event, groups in hooks.items():
        if not isinstance(groups, list):
            new_hooks[event] = groups
            continue
        kept_groups = []
        for group in groups:
            if not isinstance(group, dict) or not isinstance(group.get("hooks"), list):
                kept_groups.append(group)
                continue
            kept = [h for h in group["hooks"]
                    if not (isinstance(h, dict) and _is_engine_hook(h.get("command")))]
            if kept:
                g = dict(group)
                g["hooks"] = kept
                kept_groups.append(g)
        if kept_groups:
            new_hooks[event] = kept_groups
    if new_hooks:
        out["hooks"] = new_hooks
    else:
        out.pop("hooks", None)
    return out


def stale_hook_paths(settings):
    found = []
    hooks = settings.get("hooks") if isinstance(settings, dict) else None
    if not isinstance(hooks, dict):
        return found
    for groups in hooks.values():
        for group in groups if isinstance(groups, list) else []:
            for h in (group.get("hooks") or []) if isinstance(group, dict) else []:
                if isinstance(h, dict) and _is_engine_hook(h.get("command")):
                    found.append(h["command"])
    return found


def dump_settings(data):
    return json.dumps(data, indent=2, ensure_ascii=False) + "\n"


# --- the gate ------------------------------------------------------------------

def run_gate(root, engine):
    """The project's gate under ENGINE (the v0.16 upgrade gate: footprint
    restored and red, host or runner image per PHASEKIT_UPGRADE_VERIFY)."""
    e = enrich()
    try:
        mode = e.upgrade_verify_mode()
    except ValueError as exc:
        raise PinError(str(exc), EXIT_USAGE) from exc
    if mode == "off":
        return {"status": "passed", "where": "off", "label": None, "detail": "gate off", "tail": ""}
    label, _cmd = e.resolve_upgrade_gate(root)
    if label is None:
        return {"status": "passed", "where": mode, "label": None,
                "detail": f"no gate to run ({_cmd})", "tail": ""}
    return e.run_upgrade_gate(root, mode, engine=engine)


def report_gate(result, what):
    status = result.get("status")
    where = result.get("where")
    if status == "passed":
        say(f"  gate: {result.get('label') or 'none'} — {result.get('detail')} ({where})")
        return True
    warn(f"phasekit {what}: the gate was not green ({status}, {where}): {result.get('detail')}")
    tail = result.get("tail") or ""
    if tail:
        warn("  --- gate output (tail) ---")
        for line in tail.splitlines():
            warn("  " + line)
    return False


# --- the landing rules' baseline (v0.31.0, B1 gap) ----------------------------------
# The checker judges a project with NO artifacts/lint-baseline.json as a newborn:
# the whole tree against an empty baseline, every violation refusing the first
# landing. So an EXISTING tree is adopted by its on-ramp — here, deliberately, the
# counts as they stand, with an `origin` saying which on-ramp and when — and a
# fresh tree measures empty ("born clean").

BASELINE_REL = "artifacts/lint-baseline.json"


def lint_tool_for(engine):
    """The checker that writes an adopted baseline for a project pinned to ENGINE:
    None when the engine has no landing rules at all (before v0.30.0 — a baseline
    written now would never be maintained, and would turn the debt added under
    that engine into "growth" at the first landing after a later upgrade; so none
    is written and that upgrade adopts); the engine's own checker when it has the
    adoption door (v0.31.0+); else this phasekit's (a v0.30.x engine maintains the
    file but cannot write one from the tree)."""
    own = Path(engine) / "scripts" / "phasekit-lint.py"
    if not own.is_file():
        return None
    try:
        if "--write" in own.read_text(encoding="utf-8"):
            return own
    except OSError:
        pass
    mine = ENGINE / "scripts" / "phasekit-lint.py"
    return mine if mine.is_file() else None


def write_lint_baseline(root, engine, origin):
    """Write the baseline over the tree as it stands when the project has none.
    Returns the written path (relative) or None (one exists, or the engine has no
    landing rules)."""
    if (root / BASELINE_REL).exists():
        return None
    tool = lint_tool_for(engine)
    if tool is None:
        say(f"  note: {Path(engine).name} has no landing rules; no baseline is written "
            "(the upgrade that brings them adopts the tree then)")
        return None
    r = subprocess.run([sys.executable, str(tool), "baseline", "--write", "--origin", origin,
                        "--repo", str(root)], capture_output=True, text=True)
    if r.returncode != 0:
        tail = ((r.stderr or r.stdout).strip().splitlines() or ["(no output)"])[-1]
        raise PinError(f"the landing rules' baseline could not be written: {tail}")
    say("  " + (r.stdout.strip().replace("phasekit lint: ", "", 1) or f"wrote: {BASELINE_REL}"))
    if _git(root, "check-ignore", "-q", "--", BASELINE_REL).returncode == 0:
        warn(f"  WARNING: {BASELINE_REL} is ignored by .gitignore — it cannot ride this commit, "
             "and a fresh clone is judged as a newborn; track it")
    return BASELINE_REL


# --- commits -------------------------------------------------------------------

def _changed_paths(root):
    r = _git(root, "diff-index", "--cached", "--no-renames", "--name-only",
             "--ignore-submodules=none", "HEAD")
    return [p for p in r.stdout.splitlines() if p] if r.returncode == 0 else None


def _has_head(root):
    return _git(root, "rev-parse", "--verify", "--quiet", "HEAD").returncode == 0


def stage_exactly(root, paths):
    """Stage exactly PATHS, deletions included (idempotent)."""
    for p in paths:
        r = _git(root, "add", "--all", "--", p)
        if r.returncode != 0 and _git(root, "ls-files", "--", p).stdout.strip():
            raise PinError(f"could not stage {p}: {(r.stderr or '').strip()}")


def commit_exactly(root, paths, subject, body=None):
    """Stage exactly PATHS (deletions included) and commit only them. The
    index must hold nothing else (callers require a clean tree first)."""
    stage_exactly(root, paths)
    if _has_head(root):
        changed = _changed_paths(root)
        if changed is None:
            raise PinError("could not read the index")
        stray = sorted(set(changed) - set(_expand(root, paths)))
        if stray:
            raise PinError("the index holds changes this command did not make: " + ", ".join(stray[:8]))
        if not changed:
            return None
    args = ["commit", "-q", "-m", subject]
    if body:
        args += ["-m", body]
    r = _git(root, *args)
    if r.returncode != 0:
        raise PinError("commit failed: " + ((r.stderr or r.stdout or "").strip().splitlines() or ["?"])[-1])
    return _git(root, "rev-parse", "--short=12", "HEAD").stdout.strip()


def _expand(root, paths):
    """Every file path under PATHS that git knows (tracked or now staged)."""
    out = set()
    for p in paths:
        out.add(p.rstrip("/"))
        r = _git(root, "ls-files", "--cached", "--", p)
        out.update(x for x in r.stdout.splitlines() if x)
        r = _git(root, "diff-index", "--cached", "--no-renames", "--name-only", "HEAD", "--", p) \
            if _has_head(root) else None
        if r is not None:
            out.update(x for x in r.stdout.splitlines() if x)
    return out


def tree_dirty(root):
    r = _git(root, "status", "--porcelain", "--untracked-files=all")
    if r.returncode != 0:
        raise PinError("git status failed: " + (r.stderr or "").strip())
    return [line for line in r.stdout.splitlines() if line]


# --- verbs -------------------------------------------------------------------

def cmd_resolve(_args):
    root = require_project("pinned")
    say(str(resolve_engine(root)))
    return EXIT_OK


def cmd_engines(args):
    if args.action == "install":
        if not args.tag:
            raise PinError("usage: phasekit engines install TAG", EXIT_USAGE)
        install_engine(args.tag, allow_fetch=True)
        return EXIT_OK
    if args.action == "path":
        if not args.tag:
            raise PinError("usage: phasekit engines path TAG", EXIT_USAGE)
        validate_tag(args.tag)
        p = store_dir() / args.tag
        if not engine_ok(p, args.tag):
            raise PinError(f"{args.tag} is not installed: run `phasekit engines install {args.tag}`",
                           EXIT_NOT_INSTALLED)
        say(str(p))
        return EXIT_OK
    store = store_dir()
    rows = []
    if store.is_dir():
        for d in sorted(store.iterdir(), key=lambda p: parse_tag(p.name) or (0, 0, 0)):
            if parse_tag(d.name) and engine_ok(d, d.name):
                commit = (d / COMMIT_FILE).read_text().strip()[:12] if (d / COMMIT_FILE).is_file() else "?"
                rows.append(f"{d.name}\t{commit}\t{d}")
    say(f"engine store: {store}")
    for row in rows:
        say(row)
    if not rows:
        say("(no engines installed)")
    return EXIT_OK


def own_release_tag(explicit=None):
    if explicit:
        validate_tag(explicit)
        return explicit
    v = engine_version(ENGINE)
    if v and parse_tag(v):
        validate_tag(v)
        return v
    raise PinError(f"this phasekit ({v or 'unknown version'}) is not a release; pass --pin vX.Y.Z "
                   "(an installed or fetchable release tag)", EXIT_USAGE)


def render_pinned_files(root, profile, tag):
    """Write the project-owned files a pinned project starts with (never
    overwriting one that exists). Returns the written paths."""
    e = enrich()
    manifest = e.load_manifest()
    resolved = e.resolve_profile(manifest.get("profiles", {}), profile)
    specs = [s for s in e.enumerate_install_targets(manifest, resolved)
             if s.get("ownership") != "scaffold"]
    written = []
    for spec in specs:
        rel = spec["path"]
        dest = root / rel
        if dest.exists():
            say(f"  keep (exists): {rel}")
            continue
        src = e.REPO_ROOT / (spec.get("rendered_from") or rel)
        if not src.exists():
            warn(f"  warning: template missing: {src}")
            continue
        if rel == ".claude/settings.json":
            data = json.loads(e.render_template_text(src, root.name, layout="pinned"))
            text = dump_settings(strip_hook_wiring(data))
        elif spec.get("rendered_from"):
            text = e.render_template_text(src, root.name, layout="pinned")
        else:
            text = src.read_text(encoding="utf-8")
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")
        if rel.endswith(".sh"):
            os.chmod(dest, 0o755)
        written.append(rel)
        say(f"  wrote: {rel}")
    (root / PIN_FILE).write_text(tag + "\n", encoding="utf-8")
    written.append(PIN_FILE)
    say(f"  wrote: {PIN_FILE} ({tag})")
    return written


# --- phase evidence (v0.29.0, audit D3) -----------------------------------------
# The loop's phase-close evidence files (artifacts/iterations/<N>/<P>.json) are
# the loop's record, not project content: the run ledger, the session logs and
# a supervisor's database hold what they duplicated, and a tracked copy is read
# by no test (median read 0 on the largest fleet project, 2,070 files). A new
# project ignores the directory from its first commit; an existing one stops
# tracking it with `phasekit evidence untrack`, at rest, gated like a migrate.
EVIDENCE_IGNORE_LINE = "artifacts/iterations/"
EVIDENCE_IGNORE_BLOCK = ("\n# phasekit v0.29.0: phase-close evidence is the loop's record, "
                         "not project content\n" + EVIDENCE_IGNORE_LINE + "\n")
EVIDENCE_SUBJECT = "chore(phasekit): untrack phase evidence (artifacts/iterations/)"


def gitignore_ignores_evidence(root):
    r = _git(root, "check-ignore", "-q", "--", "artifacts/iterations/0/0.json")
    return r.returncode == 0


def _path_ignored(root, rel):
    probe = rel.rstrip("/") + "/0.probe" if rel.endswith("/") else rel
    return _git(root, "check-ignore", "-q", "--", probe).returncode == 0


def seed_evidence_ignore(root, extra=()):
    """Append the ignore block to .gitignore for the evidence directory and
    any EXTRA path the tree does not already ignore (a path left untracked
    but not ignored would be swept back in by the loop's next landing).
    Returns the path written, or None when nothing was needed."""
    lines = [rel for rel in [EVIDENCE_IGNORE_LINE, *extra] if not _path_ignored(root, rel)]
    if not lines:
        return None
    gi = root / ".gitignore"
    text = gi.read_text(encoding="utf-8") if gi.is_file() else ""
    if text and not text.endswith("\n"):
        text += "\n"
    block = ("# phasekit v0.29.0: phase-close evidence is the loop's record, not project content\n"
             + "\n".join(lines) + "\n")
    gi.write_text(text + ("\n" if text else "") + block, encoding="utf-8")
    return ".gitignore"


def cmd_evidence(args):
    if args.action != "untrack":
        raise PinError("usage: phasekit evidence untrack [--path P]... [--dry-run]", EXIT_USAGE)
    refuse_under_loop("evidence untrack")
    root = require_project(None)
    if not _has_head(root):
        raise PinError("the repository has no commits yet", EXIT_USAGE)
    dirty = tree_dirty(root)
    if dirty:
        raise PinError("the working tree is not clean (commit or stash first): "
                       + "; ".join(dirty[:6]), EXIT_USAGE)
    extras = [p.strip() for p in (args.path or []) if p.strip()]
    paths = [EVIDENCE_IGNORE_LINE] + [p.rstrip("/") + ("/" if (root / p).is_dir() else "")
                                      for p in extras]
    tracked = []
    tracked_paths = []
    for p in paths:
        under = [t for t in _git(root, "ls-files", "--", p).stdout.splitlines() if t]
        if under:
            tracked_paths.append(p)
        tracked += under
    to_ignore = [p for p in paths if not _path_ignored(root, p)]
    if not tracked and not to_ignore:
        say(f"phasekit evidence untrack: {root.name} tracks no evidence under {', '.join(paths)} "
            "and already ignores it — nothing to do")
        return EXIT_OK
    say(f"phasekit evidence untrack: {root.name}")
    say(f"  untrack {len(tracked)} file(s) under {', '.join(paths)} (kept on disk)")
    for line in to_ignore:
        say(f"  add `{line}` to .gitignore")
    if args.dry_run:
        for t in tracked[:40]:
            say(f"    - {t}")
        if len(tracked) > 40:
            say(f"    … {len(tracked) - 40} more")
        return EXIT_OK
    lay = layout(root)
    engine = resolve_engine(root) if lay == "pinned" else root
    gi = root / ".gitignore"
    gi_before = gi.read_bytes() if gi.is_file() else None
    index_path = Path(_git(root, "rev-parse", "--git-path", "index").stdout.strip())
    if not index_path.is_absolute():
        index_path = root / index_path
    index_bytes = index_path.read_bytes() if index_path.is_file() else None

    def restore():
        reset = _git(root, "reset", "-q", "--", ".")
        if index_bytes is not None:
            try:
                index_path.write_bytes(index_bytes)
            except OSError as exc:
                warn(f"phasekit evidence untrack: could not restore the git index ({exc}); "
                     "run `git reset` before committing anything")
        elif reset.returncode != 0:
            warn("phasekit evidence untrack: `git reset` failed; run it before committing anything")
        if gi_before is None:
            try:
                gi.unlink()
            except FileNotFoundError:
                pass
        else:
            gi.write_bytes(gi_before)

    try:
        staged = []
        if tracked:
            # only the paths that match something: `git rm` is fatal on a
            # pathspec that matches no file (review M3)
            r = _git(root, "rm", "-q", "-r", "--cached", "--", *tracked_paths)
            if r.returncode != 0:
                raise PinError("git rm --cached failed: " + (r.stderr or "").strip())
            staged += paths
        if to_ignore:
            seed_evidence_ignore(root, paths[1:])
            stage_exactly(root, [".gitignore"])
            staged.append(".gitignore")
        result = run_gate(root, engine)
        if not report_gate(result, "evidence untrack"):
            restore()
            warn("phasekit evidence untrack: nothing changed (the tree is as it was).")
            return EXIT_GATE_RED
        # The index already holds exactly this command's changes (the removals
        # and .gitignore); commit_exactly would `git add --all` the paths and
        # re-stage what was just untracked, so commit the index as it stands,
        # after checking it holds nothing else.
        changed = _changed_paths(root)
        if changed is None:
            raise PinError("could not read the index")
        allowed = set(tracked) | {".gitignore"}
        stray = sorted(set(changed) - allowed)
        if stray:
            raise PinError("the index holds changes this command did not make: "
                           + ", ".join(stray[:8]))
        body = (f"Untracked {len(tracked)} phase-close evidence file(s); the files stay on disk, "
                "ignored. The loop writes no new ones in a tree that ignores artifacts/iterations/ "
                "(phasekit v0.29.0). The run ledger, the session logs and the supervisor's records "
                "hold what they duplicated.")
        r = _git(root, "commit", "-q", "-m", EVIDENCE_SUBJECT, "-m", body)
        if r.returncode != 0:
            last = ((r.stderr or r.stdout or "").strip().splitlines() or ["?"])[-1]
            raise PinError("commit failed: " + last)
        sha = _git(root, "rev-parse", "--short=12", "HEAD").stdout.strip()
    except PinError:
        restore()
        raise
    say(f"phasekit evidence untrack: done{(' — commit ' + sha) if sha else ''}")
    return EXIT_OK


# --- phasekit spec migrate (v0.29.0, audit D2) -----------------------------------
_SPEC_TOOL = None


def spec_tool(engine):
    """scripts/phasekit-spec.py of ENGINE as a module (its name has a hyphen)."""
    global _SPEC_TOOL
    if _SPEC_TOOL is None:
        path = Path(engine) / "scripts" / "phasekit-spec.py"
        if not path.is_file():
            raise PinError(f"this project's engine has no acceptance-ledger tool ({path}); "
                           "it needs phasekit v0.29.0 or later", EXIT_USAGE)
        spec = importlib.util.spec_from_file_location("phasekit_spec_tool", path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        _SPEC_TOOL = module
    return _SPEC_TOOL


SPEC_MIGRATE_SUBJECT = "chore(phasekit): enter acceptance-ledger mode (docs/acceptance.json)"


def cmd_spec_migrate(args):
    """SPEC criteria → docs/acceptance.json; the SPEC archived; a living
    skeleton written; the project's gate run; ONE commit. Red: byte-for-byte
    restore (exit 4). An operator's command, at rest."""
    refuse_under_loop("spec migrate")
    root = require_project(None)
    if not _has_head(root):
        raise PinError("the repository has no commits yet", EXIT_USAGE)
    dirty = tree_dirty(root)
    if dirty:
        raise PinError("the working tree is not clean (commit or stash first): "
                       + "; ".join(dirty[:6]), EXIT_USAGE)
    lay = layout(root)
    engine = resolve_engine(root) if lay == "pinned" else ENGINE
    tool = spec_tool(engine)
    try:
        plan = tool.migrate_plan(root)
    except tool.MigrateError as exc:
        code = EXIT_USAGE if exc.code == tool.EXIT_EXISTS else EXIT_ERROR
        raise PinError(str(exc), code) from exc
    c = plan["counts"]
    say(f"phasekit spec migrate: {root.name} -> ledger mode")
    say(f"  {len(plan['entries'])} criteria -> {tool.LEDGER} ({c['met']} met, "
        f"{c['superseded']} superseded, {c['withdrawn']} withdrawn; "
        f"{c['skipped_lines']} id-less line(s) stay in the archive)")
    say(f"  {tool.SPEC} ({plan['spec_bytes']} bytes) -> {plan['archive']}; living skeleton "
        f"{plan['skeleton_bytes']} bytes")
    missing = plan.get("cited_not_captured") or []
    if missing:
        say(f"  {len(missing)} id(s) the SPEC cites were NOT captured as criteria: "
            + ", ".join(missing[:30]) + (" …" if len(missing) > 30 else ""))
        if not args.allow_missing:
            raise PinError(f"refused — {len(missing)} cited id(s) would be missing from the ledger "
                           "(listed above); give each a numbered or `AC#<id>` line the SPEC cites, "
                           "or pass --allow-missing (they stay in the archive only)", EXIT_USAGE)
    if args.dry_run:
        for e in plan["entries"][:40]:
            say(f"    {e['id']} [{e['status']}] {e['text'][:80]}")
        if len(plan["entries"]) > 40:
            say(f"    … {len(plan['entries']) - 40} more")
        return EXIT_OK
    gate_engine = engine if lay == "pinned" else root
    spec_path = root / tool.SPEC
    spec_before = spec_path.read_bytes()
    index_path = Path(_git(root, "rev-parse", "--git-path", "index").stdout.strip())
    if not index_path.is_absolute():
        index_path = root / index_path
    index_bytes = index_path.read_bytes() if index_path.is_file() else None

    def restore():
        reset = _git(root, "reset", "-q", "--", ".")
        if index_bytes is not None:
            try:
                index_path.write_bytes(index_bytes)
            except OSError as exc:
                warn(f"phasekit spec migrate: could not restore the git index ({exc}); "
                     "run `git reset` before committing anything")
        elif reset.returncode != 0:
            warn("phasekit spec migrate: `git reset` failed; run it before committing anything")
        for rel in (tool.LEDGER, plan["archive"]):
            try:
                (root / rel).unlink()
            except FileNotFoundError:
                pass
            e_prune_empty_parents(root, (root / rel).parent)
        spec_path.write_bytes(spec_before)

    try:
        written = tool.apply_migration(root, plan)
        stage_exactly(root, written)
        result = run_gate(root, gate_engine)
        if not report_gate(result, "spec migrate"):
            restore()
            warn("phasekit spec migrate: nothing changed (the tree is as it was).")
            return EXIT_GATE_RED
        body = (f"{len(plan['entries'])} acceptance criteria moved from docs/SPEC.md into "
                f"{tool.LEDGER} ({c['met']} met, {c['superseded']} superseded, "
                f"{c['withdrawn']} withdrawn; {c['skipped_lines']} id-less line(s) archived). "
                f"The SPEC is archived at {plan['archive']} and docs/SPEC.md is now a "
                "living document (phasekit v0.29.0, ledger mode).")
        sha = commit_exactly(root, written, SPEC_MIGRATE_SUBJECT, body=body)
    except PinError:
        restore()
        raise
    say(f"phasekit spec migrate: done{(' — commit ' + sha) if sha else ''}. Next: a session "
        "edits docs/SPEC.md into current behaviour and marks open criteria `open` in the ledger.")
    return EXIT_OK


def cmd_init(args):
    cwd = Path(os.getcwd()).resolve()
    root = project_root(cwd)
    if root is None:
        r = subprocess.run(["git", "init", "-q", str(cwd)], capture_output=True, text=True)
        if r.returncode != 0:
            raise PinError("git init failed: " + r.stderr.strip())
        root = cwd
        say(f"phasekit init: initialised a git repository at {root}")
    lay = layout(root)
    if lay == "vendored" or (root / ".scaffold" / "manifest.json").exists():
        raise PinError(f"{root} is a vendored phasekit project: run `phasekit migrate` instead",
                       EXIT_USAGE)
    if lay == "pinned":
        say(f"phasekit init: {root.name} is already pinned to {read_pin(root)} — nothing to do")
        if not args.no_plugin:
            plugin_install(quiet=True)
        return EXIT_OK
    tag = own_release_tag(args.pin)
    engine = resolve_engine_for_tag(tag)
    if _has_head(root):
        staged = _changed_paths(root)
    else:
        staged = [p for p in _git(root, "diff", "--cached", "--name-only").stdout.splitlines() if p]
    if staged:
        raise PinError("the index holds staged changes; commit or unstage them first", EXIT_USAGE)
    say(f"phasekit init: {root.name} on phasekit {tag} (profile {args.profile})")
    written = render_pinned_files(root, args.profile, tag)
    (root / "artifacts").mkdir(exist_ok=True)
    # v0.29.0: a new project never tracks phase-close evidence.
    gi = seed_evidence_ignore(root)
    if gi:
        written.append(gi)
        say(f"  wrote: {gi} (+ {EVIDENCE_IGNORE_LINE})")
    # v0.31.0 (B1 gap): the landing rules' baseline, measured now — empty for a
    # fresh project (born clean), the standing counts for a repository init
    # adopts — so the first landing judges only what it adds.
    try:
        b = write_lint_baseline(root, engine, f"phasekit init {tag}")
    except PinError as exc:
        warn(f"phasekit init: {exc}; the project is initialised without it — run "
             "`phasekit lint baseline --write --origin 'phasekit init'` and commit before the "
             "first landing, or it is judged as a newborn")
        b = None
    if b:
        written.append(b)
    sha = None
    if not args.no_commit:
        sha = commit_exactly(root, written, f"{INIT_SUBJECT} {tag} ({args.profile})")
    say(f"phasekit init: done{(' — commit ' + sha) if sha else ''}. The engine is read-only at "
        f"{engine}; this repository carries only its pin.")
    if not args.no_plugin:
        plugin_install(quiet=False)
    say("Next: fill docs/SPEC.md and docs/PHASES.md, then `phasekit loop` (host) or "
        "`phasekit run` (container). Upgrade later with `phasekit upgrade`.")
    return EXIT_OK


def is_store_engine(path, tag):
    """An immutable engine for TAG (a store install, or one mounted from it).
    The canonical clone is never one: it is writable and moves with
    self-update, so a project never runs from it — even on its own tag."""
    return engine_ok(path, tag)


def resolve_engine_for_tag(tag):
    if is_store_engine(ENGINE, tag):
        return ENGINE
    p = store_dir() / tag
    if engine_ok(p, tag):
        return p
    return install_engine(tag)


def load_manifest_entries(root):
    path = root / ".scaffold" / "manifest.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise PinError(f"cannot read {path}: {exc}") from exc
    files = data.get("files") or []
    if not isinstance(files, list):
        raise PinError(f"{path}: unexpected manifest shape")
    return data, files


def migrate_plan(root):
    """(scaffold paths to delete, locally changed ones, settings before/after)."""
    e = enrich()
    _data, files = load_manifest_entries(root)
    delete, changed = [], []
    for entry in files:
        if entry.get("ownership") != "scaffold":
            continue
        rel = entry["path"]
        delete.append(rel)
        p = root / rel
        if not p.exists():
            continue
        if entry.get("local") == "kept":
            changed.append((rel, "kept locally"))
            continue
        current = e.sha256_normalized(p) if entry.get("text", True) else e.sha256_strict(p)
        if entry.get("sha256") and current != entry["sha256"]:
            changed.append((rel, "edited since phasekit wrote it"))
    settings_path = root / ".claude" / "settings.json"
    before = after = None
    if settings_path.is_file():
        before = json.loads(settings_path.read_text(encoding="utf-8"))
        after = strip_hook_wiring(before)
    return sorted(set(delete)), changed, before, after


def migrate_preflight(root):
    """v0.19.2: before anything is deleted or the gate runs, refuse a project
    whose OWN code files (tests, scripts, source; never the engine files the
    migration deletes) read an engine file by its in-tree path — the
    declared contract included. After the migration those paths are gone, so
    each such read fails at the gate (ENOENT) or later. Decided by the
    scaffold-reads lexer, so a path in prose, a comment, a planted sample or
    fixture data is never named. A scan that cannot run is said and skipped:
    the gate still decides."""
    try:
        mod = surface()
        reads = mod.migration_reads(root)
        lines, remedy = mod.migration_lines(reads), mod.REMEDY
    except Exception as exc:  # noqa: BLE001 - the pre-flight never stands in for the gate
        warn(f"phasekit migrate: the pre-flight scan could not run ({type(exc).__name__}); "
             "the gate decides")
        return
    try:
        # v0.19.3: information only — the migration does not break a test that
        # reads a process document, so this never refuses
        preads = mod.process_reads(root)
        say(f"phasekit migrate: pre-flight: {len(preads)} test file(s) read process documents "
            "(the `process-reads` advisory; information only — docs/QUALITY_GATES.md \"A "
            "project's tests test the project\")")
    except Exception:  # noqa: BLE001 - information never stands in for the gate
        pass
    if reads:
        raise PinError(
            f"{len(reads)} project file(s) read engine files by their in-tree path; the "
            "migration deletes those files, so these reads would fail:\n"
            + "\n".join(f"  {line}" for line in lines)
            + f"\nRemedy: {remedy}. Switch them, then re-run — or pass --force to migrate "
            "anyway (the gate then decides).", EXIT_USAGE)


def cmd_migrate(args):
    refuse_under_loop("migrate")
    root = require_project(None)
    lay = layout(root)
    has_manifest = (root / ".scaffold" / "manifest.json").is_file()
    if lay == "pinned" and not has_manifest:
        say(f"phasekit migrate: {root.name} is already pinned to {read_pin(root)} — nothing to do")
        return EXIT_OK
    if not has_manifest:
        raise PinError(f"{root} has no .scaffold/manifest.json: not a vendored phasekit project "
                       "(a new project: `phasekit init`)", EXIT_USAGE)
    tag = own_release_tag(args.pin)
    if not _has_head(root):
        raise PinError("the repository has no commits yet", EXIT_USAGE)
    dirty = tree_dirty(root)
    if dirty:
        raise PinError("the working tree is not clean (commit or stash first): "
                       + "; ".join(dirty[:6]), EXIT_USAGE)
    delete, changed, before, after = migrate_plan(root)
    if changed and not args.discard_local:
        lines = "\n".join(f"  {p}: {why}" for p, why in changed)
        raise PinError("these engine files carry local changes the migration would discard "
                       "(the engine's copy replaces them):\n" + lines
                       + "\nMove what you need into project-owned files (docs/project/<NAME>.md), "
                       "then re-run, or pass --discard-local.", EXIT_USAGE)
    if not args.force:
        migrate_preflight(root)
    tracked = set(_git(root, "ls-files").stdout.splitlines())
    to_remove = [p for p in delete if p in tracked or (root / p).exists()]
    say(f"phasekit migrate: {root.name} -> pinned {tag}")
    say(f"  delete {len(to_remove)} engine file(s) the manifest names (scaffold class) and .scaffold/")
    settings_changed = before is not None and after != before
    if settings_changed:
        say("  strip the engine hook wiring from .claude/settings.json (permissions unchanged)")
    say(f"  write {PIN_FILE} = {tag}")
    if args.dry_run:
        for p in to_remove:
            say(f"    - {p}")
        return EXIT_OK
    engine = resolve_engine_for_tag(tag)

    # Snapshot for the red path: every byte this command touches.
    snap = {}
    for rel in to_remove + [".claude/settings.json"]:
        p = root / rel
        if p.is_file():
            snap[rel] = (p.read_bytes(), stat.S_IMODE(p.stat().st_mode))
    scaffold_dir = root / ".scaffold"
    scaffold_snap = {}
    if scaffold_dir.is_dir():
        for p in scaffold_dir.rglob("*"):
            if p.is_file():
                scaffold_snap[str(p.relative_to(root))] = (p.read_bytes(), stat.S_IMODE(p.stat().st_mode))

    # v0.19.4: the index as it was (HEAD-identical: the tree was clean). The
    # paths are staged before the gate, so a red path must put the index back
    # even when `git reset` cannot run (a stale index.lock left by a killed gate).
    index_path = Path(_git(root, "rev-parse", "--git-path", "index").stdout.strip())
    if not index_path.is_absolute():
        index_path = root / index_path
    index_bytes = index_path.read_bytes() if index_path.is_file() else None
    had_baseline = (root / BASELINE_REL).exists()
    had_artifacts = (root / "artifacts").is_dir()

    def restore():
        reset = _git(root, "reset", "-q", "--", ".")
        if not had_baseline:
            with contextlib.suppress(FileNotFoundError):
                (root / BASELINE_REL).unlink()
            if not had_artifacts:
                with contextlib.suppress(OSError):
                    (root / "artifacts").rmdir()
        if index_bytes is not None:
            try:
                index_path.write_bytes(index_bytes)
            except OSError as exc:
                warn(f"phasekit migrate: could not restore the git index ({exc}); "
                     "run `git reset` before committing anything")
        elif reset.returncode != 0:
            warn("phasekit migrate: `git reset` failed; run it before committing anything")
        for rel, (data, mode) in {**snap, **scaffold_snap}.items():
            p = root / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
            os.chmod(p, mode)
        try:
            (root / PIN_FILE).unlink()
        except FileNotFoundError:
            pass

    try:
        for rel in to_remove:
            p = root / rel
            if p.is_file() or p.is_symlink():
                p.unlink()
                e_prune_empty_parents(root, p.parent)
        if scaffold_dir.exists():
            shutil.rmtree(scaffold_dir)
        if settings_changed:
            (root / ".claude" / "settings.json").write_text(dump_settings(after), encoding="utf-8")
        (root / PIN_FILE).write_text(tag + "\n", encoding="utf-8")
        # v0.31.0 (B1 gap): the tree's standing debt becomes its baseline now,
        # with an origin — never grandfathered by the first landing (a SPEC-only
        # tree measures empty, so a from-zero project is judged from zero).
        b = write_lint_baseline(root, engine, f"phasekit migrate {tag}")
        paths = sorted(set(to_remove) | {".scaffold", PIN_FILE} | ({b} if b else set())
                       | ({".claude/settings.json"} if settings_changed else set()))
        # .scaffold/ may hold tracked files the manifest does not list (the
        # manifest itself, a once-tracked lock): stage the directory whole.
        # v0.19.4: staged BEFORE the gate, so the gate judges the tree the
        # commit will hold — a project test that walks `git ls-files` and opens
        # each path otherwise hits ENOENT on every deleted engine file (xmeo-v3,
        # 2026-10-10). A red gate's restore() resets the index to HEAD.
        stage_exactly(root, paths)
        result = run_gate(root, engine)
        if not report_gate(result, "migrate"):
            restore()
            warn("phasekit migrate: nothing changed (the tree is as it was).")
            return EXIT_GATE_RED
        sha = commit_exactly(root, paths, f"{MIGRATE_SUBJECT} ({tag})",
                             body=f"Removed {len(to_remove)} vendored engine file(s) and .scaffold/; "
                                  f"phasekit {tag} runs this project from outside the tree "
                                  f"({PIN_FILE}).")
    except BaseException:
        restore()
        raise
    say(f"phasekit migrate: done — commit {sha}. Push when ready (nothing was pushed).")
    return EXIT_OK


def e_prune_empty_parents(root, d):
    root = Path(root).resolve()
    d = Path(d)
    while d.resolve() != root and d.is_dir():
        try:
            d.rmdir()
        except OSError:
            return
        d = d.parent


def plugin_status():
    """(installed?, detail). None when the claude CLI is absent."""
    claude = shutil.which("claude")
    if claude is None:
        return None, "the claude CLI is not on PATH"
    try:
        r = subprocess.run([claude, "plugin", "list", "--json"], capture_output=True, text=True,
                           timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return False, f"`claude plugin list` failed ({type(exc).__name__})"
    if r.returncode != 0:
        return False, "`claude plugin list` failed: " + (r.stderr or "").strip()[:200]
    try:
        rows = json.loads(r.stdout or "[]")
    except ValueError:
        return False, "`claude plugin list --json` printed no JSON"
    for row in rows if isinstance(rows, list) else []:
        if isinstance(row, dict) and str(row.get("id", "")).split("@")[0] == PLUGIN_NAME:
            if row.get("enabled") is False:
                return False, f"{row.get('id')} is installed but disabled (`claude plugin enable {row.get('id')}`)"
            return True, str(row.get("id"))
    return False, "not installed"


def marketplace_root():
    """The directory that holds .claude-plugin/marketplace.json: the canonical
    clone when there is one (it moves with self-update), else this engine."""
    clone = canonical_clone()
    for c in (clone, ENGINE):
        if c is not None and (c / ".claude-plugin" / "marketplace.json").is_file():
            return c
    return None


def plugin_install(quiet=False):
    """Install the plugin for interactive Claude Code, once per machine
    (user scope). Idempotent: an installed plugin is left as it is."""
    if os.environ.get("PHASEKIT_NO_PLUGIN") == "1":
        return EXIT_OK
    installed, detail = plugin_status()
    if installed is None:
        if not quiet:
            say(f"phasekit plugin: skipped — {detail}; install Claude Code, then "
                "`phasekit plugin install`")
        return EXIT_OK
    if installed:
        if not quiet:
            say(f"phasekit plugin: installed ({detail})")
        return EXIT_OK
    src = marketplace_root()
    if src is None:
        warn("phasekit plugin: no .claude-plugin/marketplace.json found to install from")
        return EXIT_ERROR
    claude = shutil.which("claude")
    steps = [[claude, "plugin", "marketplace", "add", str(src)],
             [claude, "plugin", "install", f"{PLUGIN_NAME}@{MARKETPLACE_NAME}"]]
    for argv in steps:
        try:
            r = subprocess.run(argv, capture_output=True, text=True, timeout=120)
        except (OSError, subprocess.TimeoutExpired) as exc:
            warn(f"phasekit plugin: `{' '.join(argv[1:])}` failed ({type(exc).__name__})")
            return EXIT_ERROR
        if r.returncode != 0:
            warn(f"phasekit plugin: `{' '.join(argv[1:])}` failed: "
                 + ((r.stderr or r.stdout or "").strip().splitlines() or ["?"])[-1])
            return EXIT_ERROR
    installed, detail = plugin_status()
    if installed:
        say(f"phasekit plugin: installed {detail} (from {src}) — interactive Claude Code "
            "sessions in a pinned project now get phasekit's guard and agents")
        return EXIT_OK
    warn(f"phasekit plugin: install reported success but the plugin is {detail}")
    return EXIT_ERROR


def cmd_plugin(args):
    if args.action == "install":
        return plugin_install(quiet=False)
    installed, detail = plugin_status()
    say(f"phasekit plugin: {'installed' if installed else 'NOT installed'} — {detail}")
    return EXIT_OK if installed else EXIT_LEFTOVER


def cmd_check(args):
    """A pinned project's health. 0 clean; 3 a leftover (a tracked engine
    path, `.scaffold/`, stale hook wiring); 6 the pinned engine is not
    installed (never fetched here: check reports, it does not change). The
    plugin's absence is a loud warning, not an exit code (a CI box runs no
    interactive sessions)."""
    root = require_project("pinned")
    pin = read_pin(root)
    validate_tag(pin)
    rc = EXIT_OK
    lock = (os.environ.get(ENGINE_LOCK_ENV) or "").strip()
    if is_store_engine(ENGINE, pin):
        engine = ENGINE
    elif lock and is_store_engine(lock, pin):
        engine = Path(lock)
    else:
        engine = store_dir() / pin
        if not engine_ok(engine, pin):
            warn(f"phasekit check: {root.name} pins {pin}, which is NOT installed here — run "
                 f"`phasekit engines install {pin}` (a pinned verb also fetches it on first use)")
            return EXIT_NOT_INSTALLED
    say(f"phasekit check: {root.name} pins {pin}; engine {engine}")
    # Leftovers: anything the engine's manifest calls scaffold, tracked here.
    e = enrich()
    try:
        manifest = e.load_manifest()
        scaffold_paths = {s["path"] for s in e.enumerate_install_targets(
            manifest, e.resolve_profile(manifest.get("profiles", {}), "default"))
            if s.get("ownership") == "scaffold"}
        for sec in ("agents", "hooks", "scripts", "docs"):
            for entry in (manifest.get(sec) or {}).values():
                p = entry.get("source") or entry.get("path")
                if p and entry.get("ownership") == "scaffold":
                    scaffold_paths.add(p)
    except Exception as exc:  # the check must report, not crash
        warn(f"phasekit check: could not read the engine manifest ({exc})")
        scaffold_paths = set()
    tracked = set(_git(root, "ls-files").stdout.splitlines())
    leftovers = sorted(p for p in tracked if p in scaffold_paths or p.startswith(".scaffold/"))
    if leftovers:
        warn(f"LEFTOVER: {len(leftovers)} engine path(s) are tracked in this pinned project "
             "(the engine provides them; delete them): " + ", ".join(leftovers[:10])
             + (" …" if len(leftovers) > 10 else ""))
        rc = EXIT_LEFTOVER
    settings = root / ".claude" / "settings.json"
    if settings.is_file():
        try:
            stale = stale_hook_paths(json.loads(settings.read_text(encoding="utf-8")))
        except ValueError:
            stale = []
            warn("phasekit check: .claude/settings.json is not valid JSON")
        if stale:
            warn("LEFTOVER: .claude/settings.json still wires vendored hook paths (the plugin "
                 "provides the hooks): " + ", ".join(stale))
            rc = EXIT_LEFTOVER
    try:
        # v0.19.3: the test-subject advisories (scaffold-reads, process-reads,
        # criterion-suites) — printed, never an exit code
        for line in surface().check_lines(root):
            say(line)
    except Exception:  # noqa: BLE001 - an advisory never fails the check
        pass
    installed, detail = plugin_status()
    if installed is False:
        warn("WARNING: the phasekit plugin is not installed for interactive Claude Code "
             f"({detail}) — an interactive session in this project runs WITHOUT phasekit's "
             "command guard. Run `phasekit plugin install` (the loop is unaffected: it passes "
             "the engine's plugin itself).")
    elif installed is None:
        warn(f"note: {detail}; the phasekit plugin cannot be checked")
    if rc == EXIT_OK:
        say("phasekit check: clean")
    return rc


def refuse_under_loop(verb):
    """A pin moves only by an operator: never from inside a loop session (the
    engine that started an iteration finishes it; the loop never commits a
    session's pin change, and `phasekit upgrade` would commit one itself)."""
    if os.environ.get("PHASEKIT_ITER_MARKER"):
        raise PinError(f"`phasekit {verb}` is an operator's command; it refuses to run inside a "
                       "phasekit loop session", EXIT_USAGE)


def cmd_upgrade(args):
    """A pin bump: install the target engine, write the pin, run the project's
    gate under the NEW engine, commit one line. Red: the pin is put back and
    nothing changes (exit 4)."""
    refuse_under_loop("upgrade")
    root = require_project("pinned")
    old = read_pin(root)
    if args.to:
        new = args.to
        validate_tag(new)
    else:
        new = latest_tag()
    if parse_tag(new) <= parse_tag(old) and not args.to:
        say(f"phasekit upgrade: {root.name} is on {old}; the newest release here is {new} — nothing to do")
        return EXIT_OK
    if new == old:
        say(f"phasekit upgrade: {root.name} already pins {new} — nothing to do")
        return EXIT_OK
    staged = _changed_paths(root)
    if staged:
        raise PinError("the index holds staged changes; commit or unstage them first", EXIT_USAGE)
    pin_status = _git(root, "status", "--porcelain", "--", PIN_FILE).stdout.strip()
    if pin_status:
        raise PinError(f"{PIN_FILE} has uncommitted changes", EXIT_USAGE)
    engine = resolve_engine_for_tag(new)
    say(f"phasekit upgrade: {root.name} {old} -> {new} (engine {engine})")
    old_bytes = (root / PIN_FILE).read_bytes()
    (root / PIN_FILE).write_text(new + "\n", encoding="utf-8")
    wrote = None

    def put_back():
        (root / PIN_FILE).write_bytes(old_bytes)
        if wrote:
            with contextlib.suppress(FileNotFoundError):
                (root / wrote).unlink()

    try:
        # v0.31.0 (B1 gap): a project the new engine would otherwise judge as a
        # newborn (no baseline yet) has its standing debt adopted here, in the
        # pin-bump commit, with an origin.
        wrote = write_lint_baseline(root, engine, f"phasekit upgrade {old} -> {new}")
        result = run_gate(root, engine)
        if not report_gate(result, "upgrade"):
            put_back()
            warn(f"phasekit upgrade: the pin stays {old}; nothing changed.")
            return EXIT_GATE_RED
        sha = commit_exactly(root, [PIN_FILE] + ([wrote] if wrote else []),
                             f"{PIN_SUBJECT} {old} -> {new}")
    except BaseException:
        put_back()
        raise
    say(f"phasekit upgrade: done — commit {sha}" + ("" if not args.push else ""))
    if args.push:
        r = _git(root, "push")
        say("  push: ok" if r.returncode == 0 else "  note: push failed; the commit is local")
    return EXIT_OK


def latest_tag():
    clone = canonical_clone()
    tags = []
    if clone is not None:
        tags = [t for t in _git(clone, "tag", "-l", "v*").stdout.split() if parse_tag(t)]
    store = store_dir()
    if store.is_dir():
        tags += [d.name for d in store.iterdir() if parse_tag(d.name) and engine_ok(d, d.name)]
    own = engine_version(ENGINE)
    if own and parse_tag(own):
        tags.append(own)
    tags = [t for t in set(tags) if parse_tag(t) >= MIN_ENGINE]
    if not tags:
        raise PinError("no release v0.19.0 or later is known here (phasekit self-update)", EXIT_ERROR)
    return max(tags, key=parse_tag)


def cmd_docs(_args):
    root = project_root()
    if root is not None and layout(root) == "pinned":
        say(str(resolve_engine(root) / "docs"))
    else:
        say(str(ENGINE / "docs"))
    return EXIT_OK


# --- phasekit verify --in-runner (v0.20.0) ------------------------------------

VERIFY_RUNNER_SCHEMA = "phasekit-verify-in-runner/1"
VERIFY_RUNNER_KEYS = ("schema", "status", "exit_code", "timed_out", "tier", "elapsed_seconds",
                      "gate_seconds", "failing_tests", "failing_tests_format", "footprint",
                      "label", "where", "layout", "engine", "image", "detail", "tail")


def _verify_runner_report(result, lay, engine_tag):
    e = enrich()
    report = {k: result.get(k) for k in VERIFY_RUNNER_KEYS}
    report.update(schema=VERIFY_RUNNER_SCHEMA, layout=lay, engine=engine_tag,
                  image=(os.environ.get(e.RUNNER_IMAGE_ENV) or e.RUNNER_IMAGE_DEFAULT).strip())
    return report


def cmd_verify_runner(args):
    """`phasekit verify --in-runner`: the project's gate in the runner image,
    composed by THE harness the upgrade and migrate gates use (the pinned
    engine read-only at /opt/phasekit, PHASEKIT_CONTRACT, the contracts
    provider, a git identity, the runner user). A measurement: it stages
    nothing, records nothing the loop reads, and is therefore allowed the
    fast tier of a tree that carries artifacts/project-complete.json (which
    `phasekit verify` refuses, so the loop never approves on fast). Read-only
    over the tree: a footprint is restored and the result is red."""
    root = project_root()
    if root is None:
        raise PinError("not inside a git repository", EXIT_USAGE)
    lay = layout(root)
    if lay == "none":
        raise PinError(f"{root} is not a phasekit project (no .phasekit-version or "
                       "scripts/run-until-done.sh)", EXIT_USAGE)
    if args.timeout is not None and args.timeout <= 0:
        raise PinError("--timeout is a positive number of seconds", EXIT_USAGE)
    refuse_under_loop("verify --in-runner")
    # Review v0.20.0 M3: the footprint restore treats every change made while
    # the gate runs as the gate's. On a tree something else is writing (a
    # live session) that would revert its work — so only a CLEAN tree is
    # measured: a clone, or a project at rest. Dirt is refused, never restored.
    dirty = _git(root, "status", "--porcelain", "--untracked-files=all")
    if dirty.returncode != 0:
        raise PinError(f"cannot read the tree's status: {(dirty.stderr or '').strip()}", EXIT_USAGE)
    if dirty.stdout.strip():
        raise PinError("the tree is not clean (uncommitted, staged or untracked changes) — a "
                       "measurement runs on a clean tree only: a clone of the commit to measure, "
                       "or a project at rest, never a tree a session is writing", EXIT_USAGE)
    e = enrich()
    tier = None if args.tier == "auto" else args.tier
    try:
        e.gate_command(root, tier)
    except ValueError as exc:
        raise PinError(str(exc), EXIT_USAGE) from exc
    engine, engine_tag = None, None
    if lay == "pinned":
        engine = resolve_engine(root)
        engine_tag = engine_version(engine) or read_pin(root)
    timeout = args.timeout or e.UPGRADE_VERIFY_TIMEOUT_DEFAULT
    try:
        with e._interruptible() as killers:
            result = e.run_project_gate(root, "container", killers=killers, engine=engine,
                                        tier=tier, timeout=timeout,
                                        name_prefix=e.VERIFY_GATE_NAME)
    except e.UpgradeInterrupted:
        warn("phasekit verify --in-runner: interrupted — the runner was stopped and the "
             "gate's footprint restored; nothing was measured")
        return EXIT_NOT_RUN
    report = _verify_runner_report(result, lay, engine_tag)
    status = result["status"]
    if args.json:
        if result.get("output"):
            sys.stderr.write(result["output"] if result["output"].endswith("\n")
                             else result["output"] + "\n")
            sys.stderr.flush()
        say(json.dumps(report, sort_keys=False))
    else:
        if result.get("output"):
            sys.stdout.write(result["output"] if result["output"].endswith("\n")
                             else result["output"] + "\n")
        word = {"passed": "GREEN", "failed": "RED"}.get(status, "NOT RUN")
        timing = ""
        if report["elapsed_seconds"] is not None:
            timing = f" in {report['elapsed_seconds']:.1f}s"
            if report["gate_seconds"] is not None:
                timing += f" (the gate itself {report['gate_seconds']:.1f}s)"
        say(f"phasekit verify --in-runner: {word} — {report['tier']} tier, "
            f"{report['label'] or 'no gate'} in {report['image']} "
            f"({lay}{', engine ' + engine_tag if engine_tag else ''}): "
            f"{report['detail']}{timing}")
        if report["failing_tests"]:
            say(f"  failing ({len(report['failing_tests'])}):")
            for tid in report["failing_tests"]:
                say(f"    {tid}")
        say("  (a measurement: nothing was staged or recorded; the loop's commit gate "
            "never reuses it)")
    return {"passed": EXIT_OK, "failed": EXIT_GATE_RED}.get(status, EXIT_NOT_RUN)


# --- phasekit land --in-runner (v0.21.0) --------------------------------------

LAND_RUNNER_SCHEMA = "phasekit-land-in-runner/1"
LAND_RUNNER_KEYS = ("schema", "status", "exit_code", "timed_out", "elapsed_seconds", "recovery",
                    "commits", "head_before", "head_after", "branch_before", "branch_after",
                    "stranded_before", "stranded_after", "blocked", "unexpected_changes",
                    "push_requested", "running_containers", "layout", "engine", "image",
                    "detail", "tail")
LAND_EXIT = {"landed": EXIT_OK, "nothing": EXIT_LEFTOVER, "failed": EXIT_GATE_RED,
             "not-run": EXIT_NOT_RUN, "refused": EXIT_REFUSED}


def _branch_arg(root, value, flag):
    if value and _git(root, "check-ref-format", "--branch", value).returncode != 0:
        raise PinError(f"{flag} {value!r} is not a branch name", EXIT_USAGE)
    return value or None


def cmd_land_runner(args):
    """`phasekit land --in-runner`: the loop's recovery-only pass (contract
    fact recovery_only_run) for this project, inside the runner image,
    composed by THE harness (scripts/enrich-project.py runner_argv; the
    landing pass is run_project_land). It lands a stranded verdict artifact
    exactly as a session's loop start would — verify-gated, with the boundary
    record — and reports what happened. It writes (commits), so it refuses
    while anything else is writing the tree: a container mounting it, a git
    operation in progress, another landing, a loop session."""
    root = project_root()
    if root is None:
        raise PinError("not inside a git repository", EXIT_USAGE)
    lay = layout(root)
    if lay == "none":
        raise PinError(f"{root} is not a phasekit project (no .phasekit-version or "
                       "scripts/run-until-done.sh)", EXIT_USAGE)
    if args.timeout is not None and args.timeout <= 0:
        raise PinError("--timeout is a positive number of seconds", EXIT_USAGE)
    refuse_under_loop("land --in-runner")
    squash = _branch_arg(root, args.squash_target if args.squash_target is not None
                         else os.environ.get("PHASEKIT_SQUASH_TARGET"), "--squash-target")
    work = _branch_arg(root, args.work_branch if args.work_branch is not None
                       else os.environ.get("PHASEKIT_WORK_BRANCH"), "--work-branch")
    if work and not squash:
        raise PinError("--work-branch needs --squash-target (branch-per-iteration names both)",
                       EXIT_USAGE)
    e = enrich()
    engine, engine_tag = None, None
    if lay == "pinned":
        engine = resolve_engine(root)
        engine_tag = engine_version(engine) or read_pin(root)
    with e._interruptible() as killers:
        result = e.run_project_land(root, engine=engine,
                                    timeout=args.timeout or e.LAND_TIMEOUT_DEFAULT,
                                    killers=killers, push=args.push, squash_target=squash,
                                    work_branch=work)
    report = {k: result.get(k) for k in LAND_RUNNER_KEYS}
    report.update(schema=LAND_RUNNER_SCHEMA, layout=lay, engine=engine_tag,
                  image=(os.environ.get(e.RUNNER_IMAGE_ENV) or e.RUNNER_IMAGE_DEFAULT).strip())
    status = result["status"]
    output = result.get("output") or ""
    if args.json:
        if output:
            sys.stderr.write(output if output.endswith("\n") else output + "\n")
            sys.stderr.flush()
        say(json.dumps(report, sort_keys=False))
    else:
        if output:
            sys.stdout.write(output if output.endswith("\n") else output + "\n")
        word = {"landed": "LANDED", "nothing": "NOTHING TO LAND", "failed": "FAILED",
                "refused": "REFUSED", "not-run": "NOT RUN"}[status]
        say(f"phasekit land --in-runner: {word} — {report['detail']}"
            f" ({lay}{', engine ' + engine_tag if engine_tag else ''}, {report['image']})")
        for sha in report["commits"]:
            say(f"  commit {sha[:12]}")
        if report["stranded_after"]:
            say("  still never landed: " + ", ".join(report["stranded_after"]))
        if report["unexpected_changes"]:
            warn("  WARNING: changed outside what a landing may change: "
                 + ", ".join(report["unexpected_changes"]))
    return LAND_EXIT[status]


def main(argv=None):
    p = argparse.ArgumentParser(prog="phasekit", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="verb", required=True)
    sub.add_parser("resolve")
    pe = sub.add_parser("engines")
    pe.add_argument("action", nargs="?", default="list", choices=["install", "list", "path"])
    pe.add_argument("tag", nargs="?")
    pi = sub.add_parser("init")
    pi.add_argument("profile", nargs="?", default="default")
    pi.add_argument("--pin", help="the release tag to pin (default: this phasekit's own)")
    pi.add_argument("--no-commit", action="store_true")
    pi.add_argument("--no-plugin", action="store_true")
    pm = sub.add_parser("migrate")
    pm.add_argument("--pin")
    pm.add_argument("--dry-run", action="store_true")
    pm.add_argument("--discard-local", action="store_true")
    pm.add_argument("--force", action="store_true",
                    help="skip the pre-flight that refuses project files reading engine paths")
    sub.add_parser("check")
    pu = sub.add_parser("upgrade")
    pu.add_argument("--to")
    pu.add_argument("--push", action="store_true")
    pu.add_argument("--yes", action="store_true", help="accepted for symmetry with the vendored upgrade")
    pp = sub.add_parser("plugin")
    pp.add_argument("action", nargs="?", default="status", choices=["install", "status"])
    sub.add_parser("docs")
    psm = sub.add_parser("spec-migrate")
    psm.add_argument("--dry-run", action="store_true")
    psm.add_argument("--allow-missing", action="store_true",
                     help="migrate even when ids the SPEC cites were not captured as criteria")
    pev = sub.add_parser("evidence")
    pev.add_argument("action", nargs="?", default="untrack", choices=["untrack"])
    pev.add_argument("--path", action="append",
                     help="another tracked path under artifacts/ to untrack with the evidence "
                          "(repeatable; the gate judges the result)")
    pev.add_argument("--dry-run", action="store_true")
    pv = sub.add_parser("verify-runner")
    pv.add_argument("--in-runner", action="store_true",
                    help="accepted: the spelling `phasekit verify --in-runner` passes it")
    pv.add_argument("--tier", default="auto", choices=["auto", "fast", "full"],
                    help="auto: the gate decides from the tree; fast/full: passed to "
                         "scripts/phasekit-verify.sh as --fast/--full")
    pv.add_argument("--json", action="store_true",
                    help="one JSON object on stdout; the gate's output goes to stderr")
    pv.add_argument("--timeout", type=int, default=None,
                    help="seconds before the gate is stopped and read as red (default 1800)")
    pl = sub.add_parser("land-runner")
    pl.add_argument("--in-runner", action="store_true",
                    help="accepted: the spelling `phasekit land --in-runner` passes it")
    pl.add_argument("--json", action="store_true",
                    help="one JSON object on stdout; the loop's output goes to stderr")
    pl.add_argument("--timeout", type=int, default=None,
                    help="seconds before the runner is removed and the result is failed "
                         "(default 1800)")
    pl.add_argument("--push", action="store_true",
                    help="AUTO_PUSH=1, with the ssh-agent socket, known_hosts and "
                         "GH_TOKEN/GITHUB_TOKEN (by name) crossed as a session gets them")
    pl.add_argument("--squash-target", default=None,
                    help="branch-per-iteration's integration branch (default: "
                         "$PHASEKIT_SQUASH_TARGET)")
    pl.add_argument("--work-branch", default=None,
                    help="branch-per-iteration's work branch (default: $PHASEKIT_WORK_BRANCH)")
    args = p.parse_args(argv)
    handlers = {"resolve": cmd_resolve, "engines": cmd_engines, "init": cmd_init,
                "migrate": cmd_migrate, "check": cmd_check, "upgrade": cmd_upgrade,
                "plugin": cmd_plugin, "docs": cmd_docs, "evidence": cmd_evidence,
                "spec-migrate": cmd_spec_migrate,
                "verify-runner": cmd_verify_runner,
                "land-runner": cmd_land_runner}
    try:
        return handlers[args.verb](args)
    except PinError as exc:
        warn(f"phasekit {args.verb}: {exc}")
        return exc.code


if __name__ == "__main__":
    sys.exit(main())
