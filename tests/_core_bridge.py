#!/usr/bin/env python3
"""C1 stage 1: the white-box bridge.

The white-box classes of tests/test_boundary_state.py (Primitives,
FootprintPrimitives) drove the bash loop's functions by name from a bash
prelude. The loop is now phasekit_core; this bridge exposes the PORTED Python
functions under the bash names, with the bash calling conventions (arguments,
exit status, the files the footprint functions read and write), so those
tests' bodies and assertions run unchanged against the new modules
(docs/c1/STAGE1.md, "White-box tests"). Test-only: never shipped.

Usage (from the test's bash prelude, see CORE_BRIDGE_BLOCK there):
    ROOT_DIR=... ARTIFACTS_DIR=... ENGINE_DIR=... python3 _core_bridge.py <name> [args...]
"""

import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from phasekit_core import commit, gate, journal, landing, jsonio  # noqa: E402
from phasekit_core.ctx import S  # noqa: E402


def _recs(path):
    """A NUL-separated "XY<TAB>path" file → [(xy, path)]."""
    data = Path(path).read_bytes().decode("utf-8", "surrogateescape")
    out = []
    for rec in data.split("\0"):
        if not rec:
            continue
        xy, _, p = rec.partition("\t")
        out.append((xy, p))
    return out


def _write_recs(path, recs):
    with open(path, "wb") as fh:
        for xy, p in recs:
            fh.write(("%s\t%s\0" % (xy, p)).encode("utf-8", "surrogateescape"))


# --- the generic call (C1 stage 2) -------------------------------------------------
# White-box tests that ran ONE bash function in a scratch repo now run the
# ported function the same way: a fresh process, the repo as cwd, the bash
# globals it read set on S, its stdout/stderr and exit status returned.
STATE_INT = {"VERIFY_MAX_ATTEMPTS", "LAST_GATE_RED", "TOOK_CONTROL", "WRAPUP_UNVERIFIED",
             "COMPLETION_COMMIT_IN_PROGRESS", "BRANCH_INTEGRITY_BLOCKED", "LANDING_DEPTH"}


def call_core(func, *args, cwd, state=None, env=None, timeout=120):
    """Run phasekit_core.<module>.<fn>(*args) (func = "module.fn") in a fresh
    process with cwd = the repo; state = {S attribute: value} (ROOT_DIR and
    ARTIFACTS_DIR default from cwd). Returns subprocess.CompletedProcess:
    returncode = the function's (True/None -> 0, False -> 1, an int as is,
    LoopExit -> its code); the return value is printed on stdout's LAST line
    after the marker `__core_result__ ` when print_result is in state."""
    import json
    import subprocess
    st = {"ROOT_DIR": str(cwd), "ARTIFACTS_DIR": os.path.join(str(cwd), "artifacts")}
    st.update(state or {})
    e = dict(os.environ)
    e.update(env or {})
    return subprocess.run([sys.executable, "-B", str(Path(__file__).resolve()), "--call",
                           json.dumps({"func": func, "args": list(args), "state": st})],
                          cwd=str(cwd), env=e, capture_output=True, text=True, timeout=timeout)


def _call(spec):
    import importlib
    import json
    from phasekit_core.landing import LoopExit
    d = json.loads(spec)
    for k, v in d["state"].items():
        if k == "print_result":
            continue
        setattr(S, k, int(v) if k in STATE_INT and str(v).isdigit() else v)
    mod, fn = d["func"].rsplit(".", 1)
    f = getattr(importlib.import_module("phasekit_core." + mod), fn)
    try:
        r = f(*d["args"])
    except LoopExit as e:
        return e.code
    finally:
        sys.stdout.flush()
    if d["state"].get("print_result"):
        if isinstance(r, (tuple, list)):
            print("__core_result__ " + " ".join(str(x) for x in r))
        else:
            print("__core_result__ %s" % ("" if r is None else r))
        return 0
    if r is None or r is True:
        return 0
    if r is False:
        return 1
    if isinstance(r, int):
        return r
    return 0


def result_of(cp):
    """The printed return value of a call_core(..., state={"print_result": 1})."""
    for line in reversed(cp.stdout.splitlines()):
        if line.startswith("__core_result__ "):
            return line[len("__core_result__ "):]
    raise AssertionError("no result: " + cp.stdout + cp.stderr)


# --- the bash prelude (C1 stage 2) ------------------------------------------------
# Tests whose bodies are bash scripts calling the loop's functions by name keep
# their bodies: each name becomes a bash function that runs the PORTED Python
# function through this file. The bash globals the functions read are exported
# to it; the globals they set come back (sourced) after the call.
BASH_GLOBALS = ("ROOT_DIR", "ARTIFACTS_DIR", "ENGINE_DIR", "SQUASH_TARGET", "ITERATION_MODE",
                "VERIFY_MAX_ATTEMPTS", "BRANCH_INTEGRITY_BLOCKED", "WRAPUP_SENTINEL", "ITER_START_MARKER",
                "LAST_GATE_RED", "WRAPUP_UNVERIFIED", "TOOK_CONTROL", "PENDING_COMMIT_RETRY")
BASH_WRITEBACK = ("BRANCH_INTEGRITY_BLOCKED", "LAST_GATE_RED", "WRAPUP_UNVERIFIED")


def bash_prelude(funcs):
    """funcs = {bash name: "module.fn"} -> bash function definitions."""
    me = str(Path(__file__).resolve())
    out = ["__pk_core() { local __o __rc; __o=\"$(mktemp)\"; export %s 2>/dev/null; "
           "python3 -B '%s' --bash \"$1\" \"$__o\" \"${@:2}\"; __rc=$?; "
           "source \"$__o\" 2>/dev/null; rm -f \"$__o\"; return $__rc; }" % (" ".join(BASH_GLOBALS), me)]
    for name, target in funcs.items():
        out.append('%s() { __pk_core %s "$@"; }' % (name, target))
    return "\n".join(out) + "\n"


def _bash_call(target, outfile, args):
    import importlib
    from phasekit_core.landing import LoopExit
    for k in BASH_GLOBALS:
        v = os.environ.get(k)
        if v is not None:
            setattr(S, k, int(v) if k in STATE_INT and v.isdigit() else v)
    if not S.ARTIFACTS_DIR and S.ROOT_DIR:
        S.ARTIFACTS_DIR = os.path.join(S.ROOT_DIR, "artifacts")
    if os.environ.get("PK_BRIDGE_VERIFY_STUB") == "1":
        # test_branch_squash's VERIFY_STUB: a call log and a scripted verdict.
        from phasekit_core import gate as _g, commit as _c

        def _stub():
            os.makedirs(os.path.join(S.ARTIFACTS_DIR, "logs"), exist_ok=True)
            with open(os.path.join(S.ARTIFACTS_DIR, "logs", "verify-calls"), "a") as fh:
                fh.write("verify-stub called\n")
            return os.environ.get("VERIFY_STUB_RC", "0") == "0"
        _g.run_verify_gate = _stub
        _c.print_json_summary = lambda p: sys.stdout.write(open(p).read())
    mod, fn = target.rsplit(".", 1)
    f = getattr(importlib.import_module("phasekit_core." + mod), fn)
    conv = [int(a) if a.isdigit() else a for a in args]
    try:
        r = f(*conv)
        rc = 0 if (r is None or r is True) else 1 if r is False else r if isinstance(r, int) else 0
        if isinstance(r, str):
            sys.stdout.write(r + ("\n" if r else ""))
    except LoopExit as e:
        rc = e.code
    sys.stdout.flush()
    with open(outfile, "w") as fh:
        for k in BASH_WRITEBACK:
            fh.write("%s=%s\n" % (k, getattr(S, k)))
    return rc


def core_src(qualname):
    """The source of phasekit_core.<module>.<fn> (qualname "module.fn"), or of
    the whole module (qualname "module."): structural pins on the PORTED loop
    (C1 stage 3B), the counterpart of the old bash-text extractions."""
    import importlib
    import inspect
    mod, _, fn = qualname.rpartition(".")
    m = importlib.import_module("phasekit_core." + mod)
    return inspect.getsource(getattr(m, fn) if fn else m)


def core_texts():
    """{file name: text} of every phasekit_core module (C1 stage 3B)."""
    return {p.name: p.read_text() for p in sorted((REPO_ROOT / "phasekit_core").glob("*.py"))}


def main(argv):
    if argv and argv[0] == "--call":
        return _call(argv[1])
    if argv and argv[0] == "--bash":
        return _bash_call(argv[1], argv[2], argv[3:])
    S.ROOT_DIR = os.environ["ROOT_DIR"]
    S.ARTIFACTS_DIR = os.environ.get("ARTIFACTS_DIR") or os.path.join(S.ROOT_DIR, "artifacts")
    S.ENGINE_DIR = os.environ.get("ENGINE_DIR") or S.ROOT_DIR
    S.SQUASH_TARGET = os.environ.get("SQUASH_TARGET", "")
    S.ITERATION_MODE = os.environ.get("ITERATION_MODE", "standard") or "standard"
    name, args = argv[0], argv[1:]
    if name == "boundary_begin":
        journal.boundary_begin(int(args[0]))
    elif name == "boundary_advance":
        journal.boundary_advance(int(args[0]), args[1] if len(args) > 1 else "")
    elif name == "boundary_step":
        print(journal.boundary_step())
    elif name == "boundary_mark_killed":
        journal.boundary_mark_killed(args[0] if args else "kill")
    elif name == "verify_memo_record":
        gate.verify_memo_record(*args[:4])
    elif name == "verify_memo_hit":
        return 0 if gate.verify_memo_hit(*args[:4]) else 1
    elif name == "verify_memo_exact_tree":
        return 0 if gate.verify_memo_exact_tree() else 1
    elif name == "verify_memo_record_red":
        gate.verify_memo_record_red(args[0], args[1], args[2], args[3], args[4],
                                    jsonio.loads(args[5]) if len(args) > 5 and args[5] else None)
    elif name == "verify_memo_hit_red":
        return 0 if gate.verify_memo_hit_red(*args[:3]) else 1
    elif name == "normalize_deferral_keys":
        commit.normalize_deferral_keys(args[0])
    elif name == "_boundary_derive":
        final, phase = landing.boundary_derive()
        print("%s %s" % ("true" if final else "false", phase))
    elif name == "_boundary_kill_probe":
        journal.boundary_kill_probe(args[0], args[1])
    elif name == "_boundary_synthesize_completion":
        return 0 if landing.synthesize_completion() else 1
    elif name == "gate_status_snapshot":
        recs = gate.gate_status_snapshot()
        if recs is None:
            Path(args[0]).write_bytes(b"")
            return gate.SNAPSHOT_RC[0] or 1
        _write_recs(args[0], recs)
    elif name == "gate_footprint_diff":
        _write_recs(args[2], gate.gate_footprint_diff(_recs(args[0]), _recs(args[1])))
    elif name == "gate_footprint_json":
        print(jsonio.dumps_c([p for _, p in _recs(args[0])]))
    elif name == "gate_footprint_restore":
        gate.gate_footprint_restore(_recs(args[0]))
    else:
        sys.stderr.write("_core_bridge: unknown function %s\n" % name)
        return 127
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))


# --- the declaring text of a shim (C1 stage 3B) -------------------------------------
# contracts/interface.json names the loop's ENTRY POINTS in `declared_in` (and
# read_by/set_by/writers): scripts/run-until-done.sh and the hook scripts are
# shims now, and the text that declares a convention is the package's. One
# mapping for every test that reads a declared_in file.
def _core_text(names=None):
    d = REPO_ROOT / "phasekit_core"
    files = sorted(p for p in d.glob("*.py") if names is None or p.name in names)
    return "".join(p.read_text(encoding="utf-8") for p in files)


SHIM_MODULES = {
    "scripts/run-until-done.sh": ("phasekit_core.__main__", None),
    ".claude/hooks/deny-dangerous-commands.sh": ("phasekit_core.hooks", ("hooks.py",)),
    ".claude/hooks/wrapup-nudge.sh": ("phasekit_core.hooks", ("hooks.py",)),
}


def declared_text(rel):
    """The text a `declared_in` entry stands for: a shim's own text plus its
    module(s) (asserting the shim still names its module, so the mapping
    cannot go stale); any other file as it is."""
    text = (REPO_ROOT / rel).read_text(encoding="utf-8")
    if rel in SHIM_MODULES:
        module, names = SHIM_MODULES[rel]
        if module not in text:
            raise AssertionError("%s no longer names %s" % (rel, module))
        text += _core_text(names)
    return text
