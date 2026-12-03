#!/usr/bin/env python3
"""The declared surface is TRUE of the loop (v0.18.3; queue row 1194, Aaron 2026-09-30).

contracts/interface.json `facts` publishes what downstream tests used to parse
out of phasekit's vendored files (commit surfaces and their gates, the
LEARNINGS credential scan, the completion-record lifecycle, the container's
secret forwarding, …) — four fix rows (1182, 1229, 1281, 1291) paid for
that coupling. This suite is what makes the facts a contract: each one is
checked against the loop's BEHAVIOUR (the real functions, run in a scratch
repository) or, where only structure can say it, against phasekit's own
source. phasekit may read its own internals; consumers read the facts.

A reshape of the loop that keeps every fact true passes here and cannot break
a consumer. A reshape that changes a fact fails here until the fact (and its
`version`) changes with it — a visible contract change, never a silent one.

Run from the repo root: python3 -m unittest tests.test_declared_surface
"""

import json
import os
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import _suite_tmp  # noqa: F401  (every test under its own TMPDIR; tests/_suite_tmp.py)
from _layout import engine_dir_for

REPO_ROOT = Path(__file__).resolve().parent.parent
CONTAINER = REPO_ROOT / "scripts" / "container-setup.sh"
MANIFEST = REPO_ROOT / "contracts" / "interface.json"
FACTS = json.loads(MANIFEST.read_text())["facts"]

import importlib.util  # noqa: E402

_spec = importlib.util.spec_from_file_location(
    "pk_boundary_harness_ds", Path(__file__).resolve().parent / "test_boundary_state.py")
H = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(H)


# C1 (the core rewrite): the loop is the Python package phasekit_core/ (the
# shim scripts/run-until-done.sh exec's it). Where this suite read or ran bash
# extracted from the loop, it now drives the PORTED function in a scratch repo
# (tests/_core_bridge.py call_core, or the small driver below) or, where only
# structure can say it, reads the ported source through `ast` (phasekit
# reading its OWN loop; every ported function's docstring names the bash
# function it replaces).
sys.path.insert(0, str(REPO_ROOT))
from phasekit_core import (branch as core_branch, commit as core_commit, gate as core_gate,  # noqa: E402
                           journal as core_journal, landing as core_landing, loop as core_loop,
                           watchdog as core_watchdog, wrapup as core_wrapup)
from phasekit_core.ctx import TRANSIENT_SIGNALS, VERDICT_ARTIFACTS  # noqa: E402
from _core_bridge import call_core  # noqa: E402

PACKAGE = REPO_ROOT / "phasekit_core"


def core_src(qualname):
    """A ported function's source ("module.fn")."""
    import importlib
    import inspect
    mod, _, name = qualname.rpartition(".")
    return inspect.getsource(getattr(importlib.import_module("phasekit_core." + mod), name))


def core_fn_ast(qualname):
    import ast
    import textwrap
    return ast.parse(textwrap.dedent(core_src(qualname))).body[0]


def call_name(node):
    """`f(...)` / `mod.f(...)` -> "f" (None for anything else)."""
    import ast
    f = node.func
    return f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else None


GIT_FUNCS = {"git", "git_ok", "git_out", "git_out_rc"}
WRITE_SUBS = {"commit", "commit-tree", "merge", "cherry-pick", "revert", "am", "rebase", "pull"}


def git_subcommand(node, consts=None, vararg=None, funcs=GIT_FUNCS):
    """The git subcommand a call runs — a git primitive (ctx.git and friends,
    or a wrapper found by package_git_funcs) or a subprocess argv list
    starting with git — as (verb, [the literal args after it]); None when the
    call runs no git. Options before the verb (-c v, -C dir, --flags) are
    skipped; `*name` expands a local literal list (consts); "pass" when the
    verb comes from the enclosing function's own *args (a wrapper); "?" for a
    non-literal where the verb stands (never a silent pass)."""
    import ast
    name = call_name(node)
    args = None
    if name in funcs:
        args = list(node.args)
    elif name in ("run", "Popen", "check_call", "check_output") and node.args \
            and isinstance(node.args[0], (ast.List, ast.Tuple)):
        elts = node.args[0].elts
        lits = [e.value if isinstance(e, ast.Constant) else None for e in elts]
        if "git" not in lits:
            return None
        args = list(elts[lits.index("git") + 1:])
    if args is None:
        return None
    flat = []
    for a in args:
        if isinstance(a, ast.Starred) and isinstance(a.value, ast.Name):
            if a.value.id == vararg:
                flat.append("pass")
                continue
            if consts and a.value.id in consts:
                flat.extend(consts[a.value.id])
                continue
        flat.append(a.value if isinstance(a, ast.Constant) and isinstance(a.value, str) else None)
    i = 0
    while i < len(flat):
        a = flat[i]
        if a == "pass":
            return "pass"
        if a is None:
            return "?"
        if a in ("-c", "-C"):
            i += 2
            continue
        if a.startswith("-"):
            i += 1
            continue
        return a, [x for x in flat[i + 1:] if isinstance(x, str)]
    return "?"


def _local_lists(fn):
    """name -> [str] for `name = [literal, ...]` assignments in a function."""
    import ast
    out = {}
    for st in ast.walk(fn):
        if isinstance(st, ast.Assign) and len(st.targets) == 1 and isinstance(st.targets[0], ast.Name) \
                and isinstance(st.value, (ast.List, ast.Tuple)) \
                and all(isinstance(e, ast.Constant) and isinstance(e.value, str) for e in st.value.elts):
            out[st.targets[0].id] = [e.value for e in st.value.elts]
    return out


def _package_functions():
    """[(path, top-level def)] of the LOOP's modules. hooks.py is the command
    guard / nudge (a hook process, never the loop) and runs only read-only git
    queries through its own helper; it is not a commit surface."""
    import ast
    for path in sorted(PACKAGE.glob("*.py")):
        if path.name in ("hooks.py", "runner.py"):
            continue   # runner.py: the installer's runner harness (C1 stage 3B), not the loop
        for top in ast.parse(path.read_text(encoding="utf-8")).body:
            if isinstance(top, (ast.FunctionDef, ast.AsyncFunctionDef)):
                yield path, top


def package_git_funcs():
    """GIT_FUNCS plus every wrapper that passes its own *args to git (e.g.
    gate._gate_git), to a fixpoint."""
    import ast
    funcs = set(GIT_FUNCS)
    while True:
        more = set()
        for _, top in _package_functions():
            vararg = top.args.vararg.arg if top.args.vararg else None
            for node in ast.walk(top):
                if isinstance(node, ast.Call) and git_subcommand(node, _local_lists(top), vararg, funcs) == "pass":
                    more.add(top.name)
        if more <= funcs:
            return funcs
        funcs |= more


def commit_makers():
    """{"module.fn": [lineno of each history-writing git call]} over the
    package (the bash test's regex over every loop function, now over the AST)."""
    import ast
    funcs = package_git_funcs()
    makers = {}
    for path, top in _package_functions():
        consts = _local_lists(top)
        vararg = top.args.vararg.arg if top.args.vararg else None
        for node in ast.walk(top):
            if not isinstance(node, ast.Call):
                continue
            sub = git_subcommand(node, consts, vararg, funcs)
            if sub in (None, "pass"):
                continue
            assert sub != "?", f"{path.name}:{node.lineno}: a git call whose subcommand is not a literal"
            verb, rest = sub
            if verb not in WRITE_SUBS:
                continue
            if verb == "commit" and "--dry-run" in rest or verb == "merge" and "--abort" in rest:
                continue
            makers.setdefault(f"{path.stem}.{top.name}", []).append(node.lineno)
    return makers


def synthesize(pattern):
    """A string the (simple) declared ERE matches: classes take their first
    member, {n} / {n,} repeat n times, * and ? take none."""
    out, i = [], 0
    while i < len(pattern):
        c = pattern[i]
        if c == "[":
            j = pattern.index("]", i + 1)
            body = pattern[i + 1:j]
            atom = body[0]
            i = j + 1
        elif c == "\\":
            atom = pattern[i + 1]
            i += 2
        else:
            atom = c
            i += 1
        n = 1
        if i < len(pattern) and pattern[i] == "{":
            j = pattern.index("}", i)
            n = int(pattern[i + 1:j].split(",")[0])
            i = j + 1
        elif i < len(pattern) and pattern[i] in "*?":
            n = 0
            i += 1
        elif i < len(pattern) and pattern[i] == "+":
            i += 1
        out.append(atom * n)
    return "".join(out)


def _is_session(argv):
    """The session's `docker run`, not v0.18.7's memory-preparing one before it
    (the session is the run that mounts the project at /workspace)."""
    return any(a.endswith(":/workspace") for a in argv)


GATES_DRIVER = """
import sys
sys.path.insert(0, sys.argv[1])
from phasekit_core import commit
from phasekit_core.ctx import S
S.ROOT_DIR, S.ARTIFACTS_DIR, S.ENGINE_DIR, S.ITERATION_MODE = sys.argv[2:6]
rc, lines = commit.post_verify_commit_gates(sys.argv[6])
for ln in lines:
    sys.stderr.write(ln + "\\n")
sys.exit(rc)
"""


class _Gates(unittest.TestCase):
    """post_verify_commit_gates, the real function, in a scratch repository."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="pk-ds-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.repo = self.tmp / "repo"
        (self.repo / "artifacts").mkdir(parents=True)
        (self.repo / "docs").mkdir()
        (self.repo / "base.txt").write_text("base\n")
        for a in (["init", "-q"], ["config", "user.email", "t@t"], ["config", "user.name", "t"],
                  ["add", "-A"], ["commit", "-qm", "base"]):
            subprocess.run(["git", "-C", str(self.repo), *a], check=True, capture_output=True)

    def stage(self, rel, text):
        p = self.repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        subprocess.run(["git", "-C", str(self.repo), "add", "--", rel], check=True)

    def gates(self, context="iteration", mode="standard"):
        """commit.post_verify_commit_gates in a fresh process, the repo as cwd:
        its lines on stderr (where the commit surfaces print them), its rc as
        the exit status."""
        return subprocess.run([sys.executable, "-B", "-c", GATES_DRIVER, str(REPO_ROOT), str(self.repo),
                               str(self.repo / "artifacts"), str(engine_dir_for(self.repo)), mode, context],
                              cwd=str(self.repo), capture_output=True, text=True, timeout=60)


class LearningsCredentialScan(_Gates):
    F = FACTS["learnings_credential_scan"]

    def test_the_declared_ere_is_the_patterns_joined_and_the_loops_own(self):
        self.assertEqual(self.F["ere"], "|".join(self.F["patterns"]))
        self.assertEqual(self.F["patterns"], self.F["token_patterns"] + [self.F["private_key_pattern"]])
        # the loop's own constants (gate.py), the ones the gate scans with
        self.assertEqual(core_gate.CREDENTIAL_TOKEN_RE + "|" + core_gate.PRIVATE_KEY_RE, self.F["ere"])
        self.assertEqual(core_gate.CREDENTIAL_TOKEN_RE, "|".join(self.F["token_patterns"]))
        self.assertIn("gate.CREDENTIAL_TOKEN_RE + \"|\" + gate.PRIVATE_KEY_RE",
                      core_src("commit.post_verify_commit_gates"))

    def test_every_declared_pattern_refuses_a_staged_learnings_file(self):
        for pat in self.F["patterns"]:
            with self.subTest(pattern=pat):
                control = synthesize(pat)
                self.assertRegex(control, pat)
                self.stage("docs/LEARNINGS.md", f"- 2026-09-30: a pasted log line {control} here\n")
                r = self.gates()
                self.assertEqual(r.returncode, 1, r.stderr)
                self.assertIn("REFUSED", r.stderr)

    def test_the_staged_files_selector(self):
        control = synthesize(self.F["token_patterns"][0])
        sel = re.compile(self.F["staged_files_ere"])
        for rel, refused in (("docs/LEARNINGS.md", True), ("docs/LEARNINGS-archive.md", True),
                             ("docs/notes/LEARNINGS.md", False), ("LEARNINGS.md", False),
                             ("docs/NOTES.md", False)):
            with self.subTest(path=rel):
                self.setUp()
                self.assertEqual(bool(sel.search(rel)), refused)
                self.stage(rel, f"x {control}\n")
                self.assertEqual(self.gates().returncode, 1 if refused else 0, rel)

    def test_prose_passes(self):
        self.stage("docs/LEARNINGS.md", "- never paste an sk-ant key or a github_pat_ token here\n")
        self.assertEqual(self.gates().returncode, 0)

    def test_the_wrapup_context_refuses_too(self):
        self.stage("docs/LEARNINGS.md", synthesize(self.F["private_key_pattern"]) + "\n")
        self.assertEqual(self.gates("wrapup").returncode, 1)


class ScopeWarning(_Gates):
    F = FACTS["scope_warning"]

    def _manifest(self):
        self.stage(".scaffold/manifest.json", json.dumps({"files": [
            {"path": "scripts/owned.sh", "ownership": self.F["manifest_ownership"]},
            {"path": "docs/SPEC.md", "ownership": "bootstrap-frozen"}]}))
        subprocess.run(["git", "-C", str(self.repo), "commit", "-qm", "m"], check=True)

    def test_a_staged_scaffold_owned_path_is_recorded_and_the_commit_proceeds(self):
        self._manifest()
        self.stage("scripts/owned.sh", "edited\n")
        self.stage("docs/SPEC.md", "project\n")
        r = self.gates()
        self.assertEqual(r.returncode, 0, r.stderr)
        rec = json.loads((self.repo / self.F["record"]).read_text())
        self.assertEqual(sorted(rec), sorted(self.F["record_keys"]))
        self.assertEqual(rec["files"], ["scripts/owned.sh"])

    def test_light_mode_escalates_in_context_iteration_only(self):
        self._manifest()
        self.stage("scripts/owned.sh", "edited\n")
        self.assertEqual(self.gates("iteration", "light").returncode, 4)
        self.assertEqual(self.gates("wrapup", "light").returncode, 0)

    def test_no_hit_writes_nothing(self):
        self._manifest()
        self.stage("src.txt", "x\n")
        self.assertEqual(self.gates().returncode, 0)
        self.assertFalse((self.repo / self.F["record"]).exists())


class SpecChange(_Gates):
    def test_a_staged_spec_is_recorded_never_refused(self):
        F = FACTS["spec_change"]
        self.stage("docs/SPEC.md", "a\nb\n")
        self.assertEqual(self.gates().returncode, 0)
        rec = json.loads((self.repo / F["record"]).read_text())
        self.assertEqual(sorted(rec), sorted(F["record_keys"]))
        self.assertEqual((rec["spec_changed"], rec["added_lines"]), (True, 2))


class CommitSurfaces(unittest.TestCase):
    F = FACTS["commit_surfaces"]
    # where each declared surface lives TODAY — phasekit's own knowledge, never
    # published (C1: the ported functions; each docstring names its bash twin)
    WHERE = {"phase": "commit._commit_from_artifact", "wrapup": "wrapup.wrapup_commit",
             "kept_out_claim": "landing.land_kept_out_claim", "wip": "wrapup.deadline_lastresort_commit",
             "heal": "commit.heal_tracked_transients", "squash": "branch.squash_to_target",
             "reentry_merge": "branch.ensure_work_branch", "merge_back": "branch.merge_back_from_target"}
    CALLS = {"verify": "run_verify_gate", "security_pair": "staged_touches_security_pair",
             "post_verify": "post_verify_commit_gates"}

    def test_every_commit_the_loop_makes_is_a_declared_surface(self):
        self.assertEqual({s["id"] for s in self.F["surfaces"]}, set(self.WHERE))
        self.assertEqual(set(commit_makers()), set(self.WHERE.values()),
                         "a new commit path must be declared in facts.commit_surfaces")

    def test_the_commit_sweep_sees_every_spelling(self):
        """Non-vacuity: the AST sweep finds a commit however the package spells
        the git call, and a non-literal subcommand is never a silent pass."""
        import ast
        for code, verb in (('git("commit", "-m", m)', "commit"), ('git_ok("-c", "a=b", "merge", "x")', "merge"),
                           ('git_out("commit-tree", t)', "commit-tree"),
                           ('subprocess.run(["timeout", "5", "git", "-C", d, "rebase", "x"])', "rebase"),
                           ('git("merge", "--abort")', "merge"), ('git("status")', "status")):
            with self.subTest(code=code):
                self.assertEqual(git_subcommand(ast.parse(code).body[0].value)[0], verb)
        self.assertEqual(git_subcommand(ast.parse("git(sub, x)").body[0].value), "?")
        fn = ast.parse('def f():\n    g = ["-c", "x=y"]\n    git_out(*g, "merge", "t")\n').body[0]
        self.assertEqual(git_subcommand(fn.body[1].value, _local_lists(fn))[0], "merge")
        self.assertIn("_gate_git", package_git_funcs(), "a wrapper passing its *args to git is a git call")

    def test_each_surface_runs_exactly_its_declared_gates(self):
        import ast
        makers = commit_makers()

        funcs = package_git_funcs()

        def own_commit(c, consts=None):
            sub = git_subcommand(c, consts, None, funcs)
            return (isinstance(sub, tuple) and sub[0] in WRITE_SUBS
                    and not (sub[0] == "merge" and "--abort" in sub[1]))
        for s in self.F["surfaces"]:
            where = self.WHERE[s["id"]]
            node = core_fn_ast(where)
            calls = [c for c in ast.walk(node) if isinstance(c, ast.Call)]
            self.assertIn(where, makers, where)
            commit_at = min(c.lineno for c in calls if own_commit(c, _local_lists(node)))
            for gate, call in self.CALLS.items():
                with self.subTest(surface=s["id"], gate=gate):
                    sites = [c for c in calls if call_name(c) == call]
                    self.assertEqual(bool(sites), gate in s["gates"], where)
                    ignored = [st for st in ast.walk(node) if isinstance(st, ast.Expr)
                               and isinstance(st.value, ast.Call) and call_name(st.value) == call]
                    self.assertEqual(ignored, [], "a gate whose verdict is ignored")
                    if sites:
                        self.assertLess(min(c.lineno for c in sites), commit_at,
                                        f"{s['id']}: {gate} runs before the commit")
            if "post_verify" in s["gates"]:
                ctxs = {c.args[0].value for c in calls if call_name(c) == self.CALLS["post_verify"]}
                self.assertEqual(ctxs, {s["post_verify_context"]}, s["id"])
            no_verify = any(isinstance(n, ast.Constant) and n.value == "--no-verify" for n in ast.walk(node))
            self.assertEqual(no_verify, s["id"] == "wip", s["id"])

    def test_the_post_verify_members(self):
        import ast
        body = core_src("commit.post_verify_commit_gates")
        for member, marker in (("scope_warning", 'S.art("scope-warning.json")'),
                               ("spec_change", 'S.art("spec-change.json")'),
                               ("learnings_credential_scan", 'gate.CREDENTIAL_TOKEN_RE + "|" + gate.PRIVATE_KEY_RE')):
            self.assertIn(member, self.F["post_verify"]["members"])
            self.assertIn(marker, body)
        rcs = {str(r.value.elts[0].value) for r in ast.walk(core_fn_ast("commit.post_verify_commit_gates"))
               if isinstance(r, ast.Return) and isinstance(r.value, ast.Tuple)}
        self.assertEqual(rcs, set(self.F["post_verify"]["returns"]))

    def test_the_wip_commit_never_carries_what_the_gates_refuse(self):
        """Behaviour: the watchdog's last-resort commit, in a scratch repo
        whose tree changes LEARNINGS files, .claude/settings.json and a
        workflow beside ordinary work — the wip carries the work only."""
        tmp = Path(tempfile.mkdtemp(prefix="pk-ds-wip-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        run = lambda *a: subprocess.run(["git", "-C", str(tmp), *a], check=True, capture_output=True,  # noqa: E731
                                        text=True).stdout
        run("init", "-q"); run("config", "user.email", "t@t"); run("config", "user.name", "t")
        refused = ("docs/LEARNINGS.md", "docs/LEARNINGS-archive.md", ".claude/settings.json",
                   ".github/workflows/ci.yml")
        for rel in refused + ("src.txt",):
            (tmp / rel).parent.mkdir(parents=True, exist_ok=True)
            (tmp / rel).write_text("base\n")
        (tmp / "artifacts").mkdir()
        run("add", "-A"); run("commit", "-qm", "base")
        for rel in refused + ("src.txt",):
            (tmp / rel).write_text("changed\n")
        r = call_core("wrapup.deadline_lastresort_commit", "kill", cwd=tmp,
                      state={"ENGINE_DIR": str(engine_dir_for(tmp)),
                             "WRAPUP_SENTINEL": str(tmp / "artifacts" / "wrapup-requested")})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("deadline watchdog: last-resort commit landed", r.stderr)
        self.assertTrue(run("log", "-1", "--format=%s").startswith("wip: last-resort deadline commit"))
        carried = set(run("show", "--name-only", "--format=", "HEAD").split())
        self.assertIn("src.txt", carried)
        for rel in refused:
            self.assertNotIn(rel, carried, rel)
            self.assertEqual((tmp / rel).read_text(), "changed\n", "left on disk, uncommitted")


class CompletionRecord(unittest.TestCase):
    """retire_completion_record, the real function, around a stubbed in-flight answer."""

    def _run(self, in_flight, committed, on_disk):
        tmp = Path(tempfile.mkdtemp(prefix="pk-ds-cr-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "artifacts").mkdir()
        run = lambda *a: subprocess.run(["git", "-C", str(tmp), *a], check=True, capture_output=True)  # noqa: E731
        run("init", "-q"); run("config", "user.email", "t@t"); run("config", "user.name", "t")
        (tmp / "f").write_text("x\n")
        pc = tmp / "artifacts" / "project-complete.json"
        if committed:
            pc.write_text('{"summary": "committed"}\n')
        run("add", "-A"); run("commit", "-qm", "base")
        if on_disk is not None:
            pc.write_text(on_disk)
        # landing.retire_completion_record, the real function (and the real
        # recover.artifact_never_landed), around a stubbed completion_in_flight
        driver = ("import sys\nsys.path.insert(0, sys.argv[1])\n"
                  "from phasekit_core import landing, recover\nfrom phasekit_core.ctx import S\n"
                  "S.ROOT_DIR, S.ARTIFACTS_DIR = sys.argv[2], sys.argv[2] + '/artifacts'\n"
                  "recover.completion_in_flight = lambda: sys.argv[3] == '1'\n"
                  "landing.retire_completion_record()\n")
        r = subprocess.run([sys.executable, "-B", "-c", driver, str(REPO_ROOT), str(tmp), "1" if in_flight else "0"],
                           cwd=str(tmp), capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        return pc

    def test_removed_at_iteration_start_unless_this_iterations_completion_is_landing(self):
        self.assertTrue(FACTS["completion_record"]["removed_at_iteration_start"])
        self.assertFalse(self._run(False, False, '{"summary": "untracked"}\n').exists())
        self.assertFalse(self._run(False, True, None).exists(), "an EARLIER committed completion goes")
        kept = self._run(True, True, '{"summary": "edited"}\n')
        self.assertEqual(kept.read_text(), '{"summary": "committed"}\n', "restored, never deleted")

    def test_the_loop_retires_it_at_every_iteration_start_and_drops_a_stale_carry(self):
        self.assertIn("recover.completion_in_flight()", core_src("landing.retire_completion_record"),
                      "the stub above stands where the real function calls it")
        self.assertIn("landing.retire_completion_record()", core_src("loop.cleanup_artifacts"))
        body = core_src("loop._body")
        self.assertRegex(body, r"\n\s+cleanup_artifacts\(\)\n\s+journal\.boundary_begin\(iteration\)\n",
                         "every iteration starts with the cleanup, then the new boundary")
        self.assertIn("retire_completion_record()", core_src("landing.drop_unclaimed_carried_record"))
        start = body.index("landing.drop_unclaimed_carried_record()")
        self.assertLess(start, body.index("while iteration <= S.MAX_ITERATIONS:"), "loop start")
        self.assertIn("landing.drop_unclaimed_carried_record()", core_src("loop.exit_trap"), "session exit")
        self.assertIn("exit_trap()", core_src("loop.main"), "the exit trap runs at every exit")


class _LoopRun(unittest.TestCase):
    def repo(self):
        repo = H.Repo(squash=False)
        self.addCleanup(repo.cleanup)
        return repo


class RecoveryOnlyRun(_LoopRun):
    def test_max_iterations_zero_runs_no_model_turn(self):
        F = FACTS["recovery_only_run"]
        repo = self.repo()
        repo.scenario(H.APPROVE_SCENARIO)
        r = repo.run(env={F["env"]: str(F["value"])})
        self.assertEqual(r.returncode, 3, "nothing to recover: the limit, not a completion\n" + r.stdout)
        self.assertEqual(list(repo.stub.glob("prompt-*.txt")), [], "no model turn")


class LearningsSizeAdvisory(_LoopRun):
    def test_the_threshold_is_whole_kib_at_or_over(self):
        F = FACTS["learnings_size_advisory"]
        # the default, then the declared env overriding it (1 KiB)
        for env, kb in (({}, F["default_kb"]), ({F["env"]: "1"}, 1)):
            for size, noted in ((kb * 1024, True), (kb * 1024 - 1, False)):
                with self.subTest(env=env, size=size):
                    repo = self.repo()
                    repo.write("docs/LEARNINGS.md", "x" * size)
                    repo.git("add", "-A"); repo.git("commit", "-qm", "l")
                    r = repo.run(env={"MAX_ITERATIONS": "0", **env})
                    self.assertEqual(f"advisory threshold {kb} KB" in r.stderr, noted, r.stderr[-400:])


class BoundarySteps(unittest.TestCase):
    def test_the_step_names_in_order(self):
        self.assertEqual(list(core_journal.BOUNDARY_STEP_NAMES), FACTS["boundary_steps"]["names"])
        self.assertEqual(core_journal.BOUNDARY_STEP_NAMES[core_journal.BOUNDARY_STEP_RESTED], "rested")


class HermeticTests(unittest.TestCase):
    F = FACTS["hermetic_tests"]

    def test_the_declared_eres_select_what_they_say(self):
        grep = lambda ere, s: subprocess.run(["grep", "-qE", ere], input=s, text=True).returncode == 0  # noqa: E731
        self.assertTrue(grep(self.F["test_path_ere"], "tests/tooling/x.test.ts"))
        self.assertFalse(grep(self.F["test_path_ere"], "src/app.ts"))
        self.assertTrue(grep(self.F["history_read_ere"], "git('rev-list', '--grep=^iteration 57', 'HEAD')"))
        self.assertFalse(grep(self.F["history_read_ere"], "expect(add(1, 2)).toBe(3)"))

    # gate.hermetic_tests_advisory is being ported (docs/c1/STAGE3A.md "Not
    # yet ported": gate.py advisories); these run as soon as it exists.
    @unittest.skipUnless(hasattr(core_gate, "hermetic_tests_advisory"),
                         "awaits the port of gate.hermetic_tests_advisory (docs/c1/STAGE3A.md 'Not yet ported')")
    def test_the_declared_eres_are_the_loops_constants(self):
        """The loop's two EREs (gate.py constants, grep -E text) are the
        declared ones byte for byte."""
        self.assertEqual(core_gate.HERMETIC_TEST_PATH_ERE, self.F["test_path_ere"])
        self.assertEqual(core_gate.HERMETIC_HISTORY_READ_ERE, self.F["history_read_ere"])

    @unittest.skipUnless(hasattr(core_gate, "hermetic_tests_advisory"),
                         "awaits the port of gate.hermetic_tests_advisory (docs/c1/STAGE3A.md 'Not yet ported')")
    def test_the_declared_eres_are_the_loops(self):
        """Behaviour: for each (path, line) the loop's advisory names the file
        exactly when grep -E with the DECLARED EREs selects it (a tracked test
        path, not under node_modules/, whose text reads history)."""
        grep = lambda ere, s: subprocess.run(["grep", "-qE", ere], input=s, text=True).returncode == 0  # noqa: E731
        reads = ["git('rev-list', '--grep=^iteration 57', 'HEAD')", "execSync('git log -1 HEAD')",
                 "git show HEAD~1:src/a.ts", "run(['git', 'show', 'v1:docs/x.md'])", "git blame src/a.ts",
                 "git diff HEAD~2 -- src", "git(['diff', 'HEAD~1'])"]
        plain = ["expect(add(1, 2)).toBe(3)", "HEAD_COUNT = 3", "git diff --stat", "git status"]
        paths = ["tests/tooling/x.test.ts", "src/app.ts", "spec/a_spec.rb", "pkg/util_test.go",
                 "tests/test_cli.py", "node_modules/dep/tests/y.test.js", "lib/x.spec.js"]
        for path in paths:
            for line in reads + plain:
                expected = (grep(self.F["test_path_ere"], path) and not path.startswith("node_modules/")
                            and grep(self.F["history_read_ere"], line))
                with self.subTest(path=path, line=line):
                    tmp = Path(tempfile.mkdtemp(prefix="pk-ds-h-"))
                    self.addCleanup(shutil.rmtree, tmp, True)
                    (tmp / path).parent.mkdir(parents=True, exist_ok=True)
                    (tmp / path).write_text(line + "\n")
                    (tmp / "artifacts").mkdir()
                    subprocess.run(["git", "init", "-q", str(tmp)], check=True)
                    subprocess.run(["git", "-C", str(tmp), "add", "-A"], check=True)
                    r = call_core("gate.hermetic_tests_advisory", cwd=tmp)
                    self.assertEqual(r.returncode, 0, r.stderr)
                    named = "ADVISORY: 1 test files appear to read git history (" + path + ")"
                    self.assertEqual(named in r.stdout + r.stderr, bool(expected), r.stdout + r.stderr)


def _leading_literal(node):
    """The literal a printed string starts with: "x", "x %d" % v, "x" + v, f"x{v}"."""
    import ast
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Mod, ast.Add)):
        return _leading_literal(node.left)
    if isinstance(node, ast.JoinedStr) and node.values:
        return _leading_literal(node.values[0])
    return None


def print_sites():
    """[(module.fn, stream, text)] for every out()/err() call in the package
    (ctx.out = stdout, ctx.err = stderr — the bash `echo` and `echo >&2`)."""
    import ast
    sites = []
    for path in sorted(PACKAGE.glob("*.py")):
        for top in ast.parse(path.read_text(encoding="utf-8")).body:
            if not isinstance(top, ast.FunctionDef):
                continue
            for node in ast.walk(top):
                if isinstance(node, ast.Call) and call_name(node) in ("out", "err") and node.args:
                    text = _leading_literal(node.args[0])
                    if text is not None:
                        sites.append((f"{path.stem}.{top.name}",
                                      "stdout" if call_name(node) == "out" else "stderr", text))
    return sites


class LoopLines(unittest.TestCase):
    def test_every_declared_line_is_printed_on_its_declared_stream(self):
        import ast
        all_sites = print_sites()
        self.assertTrue(any(t.startswith("=== Iteration ") for _, _, t in all_sites), "the sweep is not vacuous")
        for key, line in FACTS["loop_lines"]["lines"].items():
            with self.subTest(line=key):
                sites = [(fn, stream) for fn, stream, t in all_sites if t.startswith(line["prefix"])]
                self.assertTrue(sites, key)
                if line["stream"].startswith("artifacts/logs/"):
                    # printed by the last-resort commit, which the watchdog's
                    # forked child runs with its stdout AND stderr on the log
                    self.assertEqual({fn for fn, _ in sites}, {"wrapup.deadline_lastresort_commit"}, key)
                    arm = core_src("watchdog.arm_deadline_watchdog")
                    opened = arm.index('os.open(S.art("' + line["stream"][len("artifacts/"):] + '")')
                    for fd in ("os.dup2(fd, 1)", "os.dup2(fd, 2)"):
                        self.assertLess(opened, arm.index(fd), fd)
                        self.assertLess(arm.index(fd), arm.index("_child("), fd)
                    # the kill-mode call is the forked child's alone; every other caller is wrap-up mode
                    callers = 0
                    for path in sorted(PACKAGE.glob("*.py")):
                        for top in ast.parse(path.read_text(encoding="utf-8")).body:
                            if not isinstance(top, ast.FunctionDef):
                                continue
                            for c in ast.walk(top):
                                if isinstance(c, ast.Call) and call_name(c) == "deadline_lastresort_commit":
                                    callers += 1
                                    mode = c.args[0].value if c.args else "kill"
                                    self.assertEqual(mode == "kill", f"{path.stem}.{top.name}" == "watchdog._child",
                                                     f"{path.stem}.{top.name}")
                    self.assertGreater(callers, 1)
                    continue
                for fn, stream in sites:
                    self.assertEqual(stream, line["stream"], f"{key}: {fn}")


class VerifyBreaker(unittest.TestCase):
    def test_the_breaker_reason(self):
        """Behaviour: gate.record_verify_failure at its last attempt writes
        phase-blocked.json with the declared reason."""
        tmp = Path(tempfile.mkdtemp(prefix="pk-ds-vb-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "artifacts").mkdir()
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        log = tmp / "verify.log"
        log.write_text("FAIL\n")
        r = call_core("gate.record_verify_failure", "bash scripts/phasekit-verify.sh", "verify", 1, str(log),
                      cwd=tmp, state={"VERIFY_MAX_ATTEMPTS": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        blocked = json.loads((tmp / "artifacts" / "phase-blocked.json").read_text())
        self.assertEqual(blocked["reason"], FACTS["verify_breaker"]["reason"])


class ScaffoldManifest(unittest.TestCase):
    def test_the_engine_writes_what_is_declared(self):
        F = FACTS["scaffold_manifest"]
        spec = importlib.util.spec_from_file_location("pk_engine_ds", REPO_ROOT / "scripts" / "enrich-project.py")
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        self.assertEqual(m.NORMALIZATION_RECIPE, F["normalization_recipe"])
        self.assertEqual(m.SCHEMA_VERSION_CURRENT, F["schema_version"])
        self.assertEqual(set(m.OWNERSHIP_CLASSES_SCAFFOLD_SIDE) | {m.OWNERSHIP_CLASS_ORPHAN}, set(F["ownership"]))
        tmp = Path(tempfile.mkdtemp(prefix="pk-ds-m-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        subprocess.run(["git", "init", "-q", str(tmp)], check=True)
        r = subprocess.run([sys.executable, str(REPO_ROOT / "scripts" / "enrich-project.py"), str(tmp),
                            "--profile", "default"], capture_output=True, text=True, timeout=300)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        man = json.loads((tmp / F["path"]).read_text())
        self.assertEqual(list(man), F["keys"])
        for e in man["files"]:
            self.assertTrue(set(F["file_keys_always"]) <= set(e), e)
            self.assertTrue(set(e) <= set(F["file_keys_always"]) | set(F["file_keys_optional"]), e)
            self.assertIn(e["ownership"], F["ownership"])
        self.assertNotIn(F["path"], {e["path"] for e in man["files"]})


STUB_DOCKER = """#!/usr/bin/env bash
printf '%s\\n' "$@" >> "$DOCKER_ARGS_LOG"
printf 'ENV:ANTHROPIC_API_KEY=%s\\n' "${ANTHROPIC_API_KEY:+set}" >> "$DOCKER_ARGS_LOG"
printf -- '---\\n' >> "$DOCKER_ARGS_LOG"
exit 0
"""


class Container(unittest.TestCase):
    F = FACTS["container"]
    SECRET = "sk-ant-" + "q" * 20

    def _run(self, extra):
        tmp = Path(tempfile.mkdtemp(prefix="pk-ds-c-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "bin").mkdir()
        (tmp / "home").mkdir()
        stub = tmp / "bin" / "docker"
        stub.write_text(STUB_DOCKER)
        stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
        log = tmp / "log"
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("PHASEKIT_", "CLAUDE_", "ANTHROPIC_", "GH_", "GITHUB_"))}
        env.update({"PATH": f"{tmp / 'bin'}{os.pathsep}{os.environ['PATH']}", "DOCKER_ARGS_LOG": str(log),
                    "HOME": str(tmp / "home")}, **extra)
        p = subprocess.run(["bash", str(CONTAINER), "shell"], capture_output=True, text=True, env=env)
        runs = [b.strip().splitlines() for b in log.read_text().split("---\n") if b.strip()]
        runs = [c for c in runs if c and c[0] == "run" and _is_session(c)]
        self.assertEqual(len(runs), 1, p.stdout + p.stderr)
        return p, runs[0]

    def test_secrets_cross_by_name_never_on_the_command_line(self):
        self.assertFalse(self.F["value_on_command_line"])
        push = self.F["push_credentials"]
        for name in self.F["secrets_forwarded_by_name"]:
            with self.subTest(name=name):
                # v0.24.1: a push credential crosses only with AUTO_PUSH=1
                extra = {"AUTO_PUSH": "1"} if name in push["names"] else {}
                _, argv = self._run({name: self.SECRET, **extra})
                self.assertNotIn(self.SECRET, "\n".join(a for a in argv if not a.startswith("ENV:")))
                envs = [argv[i + 1] for i, a in enumerate(argv) if a == "-e" and i + 1 < len(argv)]
                self.assertIn(name, envs)

    def test_push_credentials_are_withheld_without_auto_push(self):
        push = self.F["push_credentials"]
        self.assertEqual(push["only_when"], "AUTO_PUSH=1")
        for name in push["names"]:
            if name == "SSH_AUTH_SOCK":
                continue  # needs a real socket: tests/test_push_credentials.py
            with self.subTest(name=name):
                p, argv = self._run({name: self.SECRET})
                envs = [argv[i + 1] for i, a in enumerate(argv) if a == "-e" and i + 1 < len(argv)]
                self.assertNotIn(name, envs)
                line = next((ln for ln in p.stderr.splitlines() if push["withheld_note"] in ln), "")
                self.assertIn(name, line.split(push["withheld_note"], 1)[-1].split())
                self.assertNotIn(self.SECRET, p.stdout + p.stderr)
        p, argv = self._run({self.F["forward_env"]["env"]: ",".join(push["names"])})
        for name in push["names"]:
            self.assertIn(f"refusing '{name}'", p.stderr)

    def test_forward_env_reserved_names_are_refused(self):
        fe = self.F["forward_env"]
        p, argv = self._run({fe["env"]: ",".join(fe["reserved_names"])})
        for n in fe["reserved_names"]:
            self.assertIn(f"refusing '{n}'", p.stderr)

    def test_iteration_mode_only_when_set_and_the_claude_config_and_caps(self):
        _, argv = self._run({})
        self.assertFalse(any(a.startswith("PHASEKIT_ITERATION_MODE") for a in argv))
        _, argv2 = self._run({"PHASEKIT_ITERATION_MODE": "light"})
        self.assertIn("PHASEKIT_ITERATION_MODE=light", argv2)
        cc = self.F["claude_config"]
        self.assertIn(f"{cc['volume_default']}:{cc['mount']}", argv)
        self.assertIn(f"CLAUDE_CONFIG_DIR={cc['CLAUDE_CONFIG_DIR']}", argv)
        caps = self.F["capabilities"]
        for c in caps["drop"]:
            self.assertIn(f"--cap-drop={c}", argv)
        for c in caps["add"]:
            self.assertIn(f"--cap-add={c}", argv)


class TheSurfaceIsPrintable(unittest.TestCase):
    def test_phasekit_facts_json_is_the_section(self):
        r = subprocess.run(["bash", str(REPO_ROOT / "scripts" / "phasekit.sh"), "facts", "--json"],
                           cwd=str(REPO_ROOT), capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout), FACTS)

    def test_every_fact_names_a_proof_that_exists(self):
        for name, fact in FACTS.items():
            if not isinstance(fact, dict):
                continue
            for ref in fact["proven_by"]:
                with self.subTest(fact=name, ref=ref):
                    path, _, cls = ref.partition("::")
                    self.assertTrue((REPO_ROOT / path).is_file(), ref)
                    if cls:
                        self.assertIn(f"\nclass {cls}(", (REPO_ROOT / path).read_text(), ref)


class TheContractCarriesNoKeyMaterialText(unittest.TestCase):
    """v0.18.4: the declared surface ships in every project and is pushed through
    Foundry's mirror, whose secret scan HOLDS a range that adds a private-key
    header (its pattern list is foundry-orchestrator's orchestrator/secret_lint.py;
    the v0.18.3 upgrade commits would have held seven mirrors). The facts keep
    the exact pattern — JSON decodes `\\u002d` to `-` — but the FILE's bytes never
    spell the header out."""

    def test_no_private_key_header_in_the_raw_bytes(self):
        raw = MANIFEST.read_text()
        self.assertNotIn("-----BEGIN", raw)
        self.assertNotIn("-----END", raw)
        # the shapes a mirror's secret scan keys on (review: the line pattern
        # is just the header word followed by dashes, BEGIN or END)
        self.assertIsNone(re.search(r"PRIVATE KEY-", raw))
        self.assertIsNone(re.search(r"sk-ant-[A-Za-z0-9_-]{8,}", raw))
        self.assertIsNone(re.search(r"AKIA[0-9A-Z]{16}", raw))
        self.assertIsNone(re.search(r"gh[pousr]_[A-Za-z0-9]{20,}", raw))

    def test_the_decoded_pattern_is_still_the_loops(self):
        F = FACTS["learnings_credential_scan"]
        self.assertTrue(F["private_key_pattern"].startswith("-----BEGIN "))
        self.assertTrue(F["ere"].endswith(F["private_key_pattern"]))


if __name__ == "__main__":
    unittest.main()
