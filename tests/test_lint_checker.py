#!/usr/bin/env python3
"""The landing rules checker, scripts/phasekit-lint.py (v0.30.0, audit B1).

Pinned against the shipped script run as a subprocess over scratch trees:
  * no baseline: a newborn — the whole tree is judged against an empty baseline
    (v0.31.0); a green `--update` writes it "born clean"; `baseline --write`
    adopts an existing tree's counts with an origin;
  * growth in a judged path is a finding naming the lines, and nothing is
    written; equal or lower passes and `--update` rewrites the entry downward;
    an unjudged path is neither judged nor rewritten; a deleted path's entry goes;
  * each rule's shape: provenance citations, text reads in tests only (with the
    exemptions), sizes over the limit only when larger than the baseline, aliases
    declared with an expiry (and the heuristic that fills a missing declaration);
  * exempt paths, malformed inputs and the exit codes.

Run from the repo root: python3 -m unittest tests.test_lint_checker
"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
import _suite_tmp  # noqa: F401  (every test under its own TMPDIR; tests/_suite_tmp.py)

REPO_ROOT = Path(__file__).resolve().parent.parent
TOOL = REPO_ROOT / "scripts" / "phasekit-lint.py"
BASELINE = "artifacts/lint-baseline.json"


def run(repo, *args, stdin=None):
    return subprocess.run([sys.executable, str(TOOL), *args, "--repo", str(repo)],
                          capture_output=True, text=True, input=stdin, timeout=60)


class Tree:
    def __init__(self):
        self.dir = Path(tempfile.mkdtemp(prefix="lint-"))

    def write(self, rel, content):
        p = self.dir / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def baseline(self):
        return json.loads((self.dir / BASELINE).read_text())

    def seed(self, extra=None):
        """A tree with one clean module (and `extra`, debt included) ADOPTED as the
        baseline — the on-ramps' door, since a newborn's debt refuses (v0.31.0)."""
        self.write("src/clean.py", "def f():\n    return 1\n")
        for rel, body in (extra or {}).items():
            self.write(rel, body)
        r = run(self.dir, "baseline", "--write", "--origin", "the test")
        assert r.returncode == 0, r.stdout + r.stderr
        return self


class NoBaseline(unittest.TestCase):
    """v0.31.0 (B1 gap): no baseline means a newborn — judged whole, from zero."""

    def setUp(self):
        self.t = Tree()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.t.dir)]))

    def test_a_newborn_is_judged_whole_against_an_empty_baseline_whatever_the_paths(self):
        self.t.write("src/a.py", "# built for AC#12 in iteration 3\n")
        self.t.write("tests/test_a.py", "body = open('src/a.py').read()\n")
        r = run(self.t.dir, "check", "--paths", "-", stdin="src/other.py\n")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("src/a.py: no-provenance — 1 line(s), up from 0 for a newborn (judged from zero)",
                      r.stdout)
        self.assertIn("tests/test_a.py:1: no-text-reads", r.stdout)
        self.assertIn("a newborn — the whole tree is judged against an empty baseline", r.stdout)
        self.assertNotIn("at the last landing", r.stdout, "there was no last landing")
        self.assertFalse((self.t.dir / BASELINE).exists(), "a finding writes nothing")
        r = run(self.t.dir, "check", "--update")
        self.assertEqual(r.returncode, 3, "--update changes nothing about a refusal")
        self.assertFalse((self.t.dir / BASELINE).exists())

    def test_a_newborn_in_a_git_repository_is_judged_over_what_git_owns_only(self):
        # A gitignored build product under a code root is not the project's code: a
        # newborn judged over it could never land (review MINOR 4).
        subprocess.run(["git", "init", "-q", str(self.t.dir)], check=True)
        self.t.write(".gitignore", "app/static/\n")
        self.t.write("app/static/bundle.js", "x = 1\n" * 700)
        self.t.write("app/main.js", "const x = 1;\n")
        self.t.write("tests/test_b.py", "body = open('app/main.js').read()\n")  # untracked, not ignored
        r = run(self.t.dir, "check", "--update")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("tests/test_b.py:1: no-text-reads", r.stdout, "untracked files are the project's")
        self.assertNotIn("bundle.js", r.stdout, "an ignored file is not")
        (self.t.dir / "tests" / "test_b.py").unlink()
        r = run(self.t.dir, "check", "--update")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.t.baseline()["rules"]["sizes"], {})

    def test_a_newborn_over_a_size_limit_is_refused_as_a_crossing(self):
        self.t.write("src/big.py", "x = 1\n" * 601)
        r = run(self.t.dir, "check", "--update")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("src/big.py: sizes — src/big.py is 601 lines (limit 600)", r.stdout)

    def test_a_clean_newborn_without_update_is_judged_and_nothing_is_written(self):
        self.t.write("src/a.py", "x = 1\n")
        r = run(self.t.dir, "check")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("the first green landing writes it", r.stdout)
        self.assertFalse((self.t.dir / BASELINE).exists())

    def test_a_clean_newborns_update_writes_an_empty_baseline_born_clean(self):
        self.t.write("src/a.py", "x = 1\n")
        r = run(self.t.dir, "check", "--update")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("written: born clean", r.stdout)
        base = self.t.baseline()
        self.assertEqual(base["schema"], 1)
        self.assertEqual(base["rules"], {"no-provenance": {}, "no-text-reads": {}, "sizes": {}})
        self.assertEqual(base["aliases"], [])
        self.assertTrue(base["origin"].startswith("born clean: written by the first landing on 20"),
                        base["origin"])

    def test_baseline_write_adopts_the_tree_with_an_origin(self):
        self.t.write("src/a.py", "# built for AC#12 in iteration 3\nx = 1  # phase 4\n")
        self.t.write("tests/test_a.py", "body = open('src/a.py').read()\n")
        self.t.write("src/big.py", "x = 1\n" * 601)
        r = run(self.t.dir, "baseline", "--write", "--origin", "phasekit migrate v9.9.9")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("written (adopted) — no-provenance 1 file(s), 2 total; no-text-reads 1 file(s), "
                      "1 total; sizes 1 file(s), 601 total", r.stdout)
        base = self.t.baseline()
        self.assertEqual(base["rules"]["no-provenance"], {"src/a.py": 2})
        self.assertEqual(base["rules"]["no-text-reads"], {"tests/test_a.py": 1})
        self.assertEqual(base["rules"]["sizes"], {"src/big.py": 601})
        self.assertEqual(base["aliases"], [])
        self.assertRegex(base["origin"], r"^adopted: measured over the whole tree by phasekit migrate "
                                         r"v9\.9\.9 on \d{4}-\d{2}-\d{2}$")
        # and the adopted debt is then growth-only: the same tree passes, a rise is refused
        r = run(self.t.dir, "check", "--paths", "-", stdin="src/a.py\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.t.write("src/a.py", "# AC#1\n# AC#2\n# AC#3\n")
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/a.py\n")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertEqual(self.t.baseline()["origin"], base["origin"], "a refusal keeps the origin")
        self.t.write("src/a.py", "# AC#1\n")
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/a.py\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.t.baseline()["origin"], base["origin"], "a rewrite keeps the origin")

    def test_baseline_write_over_a_clean_tree_says_born_clean(self):
        self.t.write("src/a.py", "x = 1\n")
        r = run(self.t.dir, "baseline", "--write", "--origin", "phasekit init v9.9.9")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("written (born clean)", r.stdout)
        self.assertRegex(self.t.baseline()["origin"], r"^born clean: measured over the whole tree by "
                                                      r"phasekit init v9\.9\.9 on \d{4}-\d{2}-\d{2}$")

    def test_baseline_write_refuses_to_replace_one_without_force(self):
        self.t.seed({"src/a.py": "# AC#1\n"})
        before = (self.t.dir / BASELINE).read_text()
        r = run(self.t.dir, "baseline", "--write", "--origin", "again")
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("exists; --write replaces it only with --force", r.stderr)
        self.assertEqual((self.t.dir / BASELINE).read_text(), before)
        r = run(self.t.dir, "baseline", "--write", "--origin", "again", "--force")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("by again on", self.t.baseline()["origin"])

    def test_the_baseline_verb_measures_without_writing(self):
        self.t.write("src/a.py", "# AC#1\n")
        r = run(self.t.dir, "baseline", "--json")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["rules"]["no-provenance"], {"src/a.py": 1})
        self.assertFalse((self.t.dir / BASELINE).exists())


class GrowthOnly(unittest.TestCase):
    def setUp(self):
        self.t = Tree().seed({"src/a.py": "# AC#1\n# AC#2\n", "src/other.py": "# AC#9\n"})
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.t.dir)]))

    def test_a_rise_in_a_judged_path_is_refused_naming_the_lines_and_writes_nothing(self):
        before = (self.t.dir / BASELINE).read_text()
        self.t.write("src/a.py", "# AC#1\n# AC#2\nx = 1  # see iteration 7\n")
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/a.py\n")
        self.assertEqual(r.returncode, 3, r.stdout + r.stderr)
        self.assertIn("src/a.py: no-provenance — 3 line(s), up from 2", r.stdout)
        self.assertIn("src/a.py:3: no-provenance — x = 1  # see iteration 7", r.stdout)
        self.assertEqual((self.t.dir / BASELINE).read_text(), before)

    def test_equal_passes_and_lower_rewrites_downward(self):
        self.t.write("src/a.py", "# AC#1\n# AC#2\nx = 2\n")
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/a.py\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.t.baseline()["rules"]["no-provenance"]["src/a.py"], 2)
        self.t.write("src/a.py", "# AC#1\nx = 2\n")
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/a.py\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.t.baseline()["rules"]["no-provenance"]["src/a.py"], 1)
        self.t.write("src/a.py", "x = 2\n")
        run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/a.py\n")
        self.assertNotIn("src/a.py", self.t.baseline()["rules"]["no-provenance"])

    def test_without_update_a_pass_writes_nothing(self):
        before = (self.t.dir / BASELINE).read_text()
        self.t.write("src/a.py", "x = 2\n")
        r = run(self.t.dir, "check", "--paths", "-", stdin="src/a.py\n")
        self.assertEqual(r.returncode, 0)
        self.assertEqual((self.t.dir / BASELINE).read_text(), before)

    def test_an_unjudged_path_is_neither_judged_nor_rewritten(self):
        self.t.write("src/other.py", "# AC#9\n# AC#10\n# AC#11\n")
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/a.py\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.t.baseline()["rules"]["no-provenance"]["src/other.py"], 1)

    def test_a_new_file_starts_from_zero(self):
        self.t.write("src/new.py", "# phase 3\n")
        r = run(self.t.dir, "check", "--paths", "-", stdin="src/new.py\n")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("src/new.py: no-provenance — 1 line(s), up from 0", r.stdout)

    def test_a_deleted_path_loses_its_entry(self):
        (self.t.dir / "src/a.py").unlink()
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/a.py\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("src/a.py", self.t.baseline()["rules"]["no-provenance"])

    def test_no_paths_judges_every_file(self):
        self.t.write("src/other.py", "# AC#9\n# AC#10\n")
        r = run(self.t.dir, "check")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("src/other.py", r.stdout)

    def test_a_relative_path_spelling_is_normalised(self):
        self.t.write("src/a.py", "# AC#1\n# AC#2\n# AC#3\n")
        r = run(self.t.dir, "check", "--paths", "-", stdin="./src/a.py\n")
        self.assertEqual(r.returncode, 3, r.stdout)


class Provenance(unittest.TestCase):
    def setUp(self):
        self.t = Tree().seed()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.t.dir)]))

    def _count(self, body, rel="src/x.ts"):
        self.t.write(rel, body)
        r = run(self.t.dir, "check", "--paths", "-", stdin=rel + "\n")
        return r.returncode, r.stdout

    def test_each_citation_shape_counts(self):
        for line, rel in (("// AC#12", "src/x.ts"), ("// AC-E3 says", "src/x.ts"),
                          ("# iteration 12 built this", "src/x.py"), ("// phase 7", "src/x.ts"),
                          ("// roadmap R250 ", "src/x.ts"), ("// Provenance: iteration 3", "src/x.ts"),
                          ("/* Phase-12 */", "src/x.ts"), ("// R12: the entry", "src/x.ts"),
                          ("# AC#4", "scripts/tool.sh"), ("  # phase 2 of 3", "src/x.py")):
            rc, out = self._count(line + "\n", rel=rel)
            self.assertEqual(rc, 3, (line, rel, out))

    def test_ordinary_code_does_not_count(self):
        for line in ("const phaseName = 'build';", "R2D2 = 3", "x = R / 2", "// phase approval",
                     "iteration_mode = read()", "const r1 = 1;", "path = 'docs/R1.md'",
                     'key = "AC#3"', "label = 'iteration-331'", "phase: str = 'phase-7'",
                     "assert rec['key'] == 'AC#12'"):
            rc, out = self._count(line + "\n")
            self.assertEqual(rc, 0, (line, out))

    def test_a_trailing_comment_counts_and_a_literal_does_not_in_both_comment_styles(self):
        rc, _ = self._count("x = 1  # built for AC#3\n", rel="src/x.py")
        self.assertEqual(rc, 3)
        rc, _ = self._count('key = "AC#3"  # the ledger key\n', rel="src/x.py")
        self.assertEqual(rc, 0)
        rc, _ = self._count("const k = 'AC#3'; // see AC#3\n", rel="src/x.ts")
        self.assertEqual(rc, 3)
        rc, _ = self._count("const k = 'AC#3';\n", rel="src/x.ts")
        self.assertEqual(rc, 0)
        rc, _ = self._count(" * built in iteration 12\n", rel="src/x.ts")
        self.assertEqual(rc, 3)
        rc, _ = self._count("doc = 'Provenance: iteration 3'\n", rel="src/x.py")
        self.assertEqual(rc, 3, "Provenance: counts anywhere")

    def test_only_code_roots_are_judged(self):
        rc, _ = self._count("# AC#1\n", rel="README.md")
        self.assertEqual(rc, 0)
        rc, _ = self._count("AC#1 is met\n", rel="docs/DESIGN.md")
        self.assertEqual(rc, 0)
        rc, _ = self._count("# AC#1\n", rel="scripts/tool.py")
        self.assertEqual(rc, 3)

    def test_exempt_paths_are_never_judged(self):
        for rel in ("artifacts/x.py", "src/fixtures/a.py", "tests/__snapshots__/a.ts",
                    "docs/archive/old.md", "src/.hidden/a.py"):
            rc, _ = self._count("# AC#1\n", rel=rel)
            self.assertEqual(rc, 0, rel)


class TextReads(unittest.TestCase):
    def setUp(self):
        self.t = Tree().seed()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.t.dir)]))

    def _rc(self, body, rel="tests/a.test.ts"):
        self.t.write(rel, body)
        r = run(self.t.dir, "check", "--paths", "-", stdin=rel + "\n")
        return r.returncode, r.stdout

    def test_a_test_reading_source_or_docs_as_text_counts(self):
        for line in ("const s = readFileSync('src/app.ts', 'utf8');",
                     "text = Path('docs/SPEC.md').read_text()",
                     "body = open('scripts/run.sh').read()",
                     "const css = await readFile('app/style.css', 'utf8');",
                     "const html = readFileSync(join(root, 'index.html'), 'utf8');"):
            rc, out = self._rc(line + "\n")
            self.assertEqual(rc, 3, (line, out))

    def test_fixtures_contract_temporaries_and_artifacts_do_not_count(self):
        for line in ("const s = readFileSync('tests/fixtures/sample.ts');",
                     "c = json.loads(Path(os.environ['PHASEKIT_CONTRACT']).read_text())",
                     "out = Path(tmp, 'src/gen.py').read_text()",
                     "rec = open('artifacts/phase-approval.json').read()",
                     "data = readFileSync('data.json', 'utf8')",
                     "const x = readFileSync(somePath);"):
            rc, out = self._rc(line + "\n")
            self.assertEqual(rc, 0, (line, out))

    def test_a_non_test_file_is_not_judged_by_this_rule(self):
        rc, out = self._rc("const s = readFileSync('src/app.ts', 'utf8');\n", rel="src/load.ts")
        self.assertEqual(rc, 0, out)

    def test_test_files_are_recognised_by_directory_and_by_name(self):
        for rel in ("test/x.js", "src/__tests__/x.ts", "src/x.spec.ts", "src/test_x.py",
                    "src/x_test.py"):
            rc, out = self._rc("const s = readFileSync('src/app.ts', 'utf8');\n", rel=rel)
            self.assertEqual(rc, 3, (rel, out))


class Sizes(unittest.TestCase):
    def setUp(self):
        self.t = Tree()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.t.dir)]))

    def test_a_module_already_over_the_limit_is_never_refused_and_a_crossing_is(self):
        self.t.seed({"src/big.py": "x = 1\n" * 650, "src/mid.py": "x = 1\n" * 599})
        self.assertEqual(self.t.baseline()["rules"]["sizes"], {"src/big.py": 650})
        # over at the baseline: gaining lines is the diet's problem, never a refusal
        self.t.write("src/big.py", "x = 1\n" * 651)
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/big.py\n")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.t.baseline()["rules"]["sizes"], {"src/big.py": 651})
        # under at the baseline, over now: a crossing is refused
        self.t.write("src/mid.py", "x = 1\n" * 601)
        r = run(self.t.dir, "check", "--paths", "-", stdin="src/mid.py\n")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("src/mid.py: sizes — src/mid.py is 601 lines (limit 600), up from under the "
                      "limit", r.stdout)
        # shrinking rewrites the entry; under the limit removes it
        self.t.write("src/big.py", "x = 1\n" * 620)
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/big.py\n")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.t.baseline()["rules"]["sizes"], {"src/big.py": 620})
        self.t.write("src/big.py", "x = 1\n" * 10)
        run(self.t.dir, "check", "--paths", "-", "--update", stdin="src/big.py\n")
        self.assertEqual(self.t.baseline()["rules"]["sizes"], {})
        # and back over again later is a crossing once more
        self.t.write("src/big.py", "x = 1\n" * 601)
        r = run(self.t.dir, "check", "--paths", "-", stdin="src/big.py\n")
        self.assertEqual(r.returncode, 3, r.stdout)

    def test_a_new_module_over_the_limit_is_refused(self):
        self.t.seed()
        self.t.write("src/big.py", "x = 1\n" * 601)
        r = run(self.t.dir, "check", "--paths", "-", stdin="src/big.py\n")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("up from under the limit", r.stdout)

    def test_a_doc_over_40_kb_and_a_phases_section_over_60_lines(self):
        self.t.seed()
        self.t.write("docs/BIG.md", "x" * (40 * 1024 + 1) + "\n")
        r = run(self.t.dir, "check", "--paths", "-", stdin="docs/BIG.md\n")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("docs/BIG.md: sizes — docs/BIG.md is 40962 bytes (limit 40960)", r.stdout)
        phases = ("# Phases\n\n## Phase 1 — small\n" + "line\n" * 10
                  + "## Phase 2 — big\n" + "line\n" * 61)
        self.t.write("docs/PHASES.md", phases)
        r = run(self.t.dir, "check", "--paths", "-", stdin="docs/PHASES.md\n")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("docs/PHASES.md section `Phase 2 — big` is 61 lines in the section "
                      "(limit 60)", r.stdout)

    def test_a_phases_section_at_baseline_passes_and_a_renamed_one_is_pruned(self):
        phases = "## Phase 2 — big\n" + "line\n" * 70
        self.t.seed({"docs/PHASES.md": phases})
        self.assertEqual(self.t.baseline()["rules"]["sizes"], {"docs/PHASES.md#Phase 2 — big": 70})
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="docs/PHASES.md\n")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.t.write("docs/PHASES.md", "## Phase 2 — renamed\n" + "line\n" * 5)
        r = run(self.t.dir, "check", "--paths", "-", "--update", stdin="docs/PHASES.md\n")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.t.baseline()["rules"]["sizes"], {})

    def test_exempt_docs_are_not_measured(self):
        self.t.seed()
        self.t.write("docs/archive/OLD.md", "x" * (50 * 1024))
        r = run(self.t.dir, "check", "--paths", "-", stdin="docs/archive/OLD.md\n")
        self.assertEqual(r.returncode, 0, r.stdout)


class Aliases(unittest.TestCase):
    def setUp(self):
        self.t = Tree().seed({"src/mod.ts": "export function newName() {}\n"})
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.t.dir)]))

    def _record(self, aliases):
        p = self.t.write("artifacts/phase-approval.json",
                         json.dumps({"phase": "p", "approved": True, "aliases_added": aliases}))
        return str(p)

    def test_a_declared_alias_is_recorded_and_expires_after_its_until(self):
        self.t.write("src/mod.ts", "export function newName() {}\nexport { newName as oldName };\n")
        rec = self._record([{"name": "oldName", "in": "src/mod.ts", "until": 5}])
        r = run(self.t.dir, "check", "--paths", "-", "--iteration", "5", "--record", rec,
                "--update", stdin="src/mod.ts\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("was not declared", r.stdout)
        self.assertEqual(self.t.baseline()["aliases"],
                         [{"name": "oldName", "in": "src/mod.ts", "until": 5, "declared": True}])
        r = run(self.t.dir, "check", "--paths", "-", "--iteration", "iteration-6",
                stdin="src/clean.py\n")
        self.assertEqual(r.returncode, 0, "a file this landing did not touch is never refused")
        r = run(self.t.dir, "check", "--paths", "-", "--iteration", "iteration-6",
                stdin="src/mod.ts\n")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("src/mod.ts:2: alias-expires — `oldName` was declared until iteration 5 "
                      "and is still present at iteration 6", r.stdout)

    def test_a_removed_alias_is_pruned_and_a_re_declaration_extends_it(self):
        self.t.write("src/mod.ts", "export function newName() {}\nexport { newName as oldName };\n")
        rec = self._record([{"name": "oldName", "in": "src/mod.ts", "until": 5}])
        run(self.t.dir, "check", "--paths", "-", "--iteration", "5", "--record", rec, "--update",
            stdin="src/mod.ts\n")
        rec = self._record([{"name": "oldName", "in": "src/mod.ts", "until": "8"}])
        r = run(self.t.dir, "check", "--paths", "-", "--iteration", "6", "--record", rec,
                "--update", stdin="src/mod.ts\n")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.t.baseline()["aliases"][0]["until"], 8)
        self.t.write("src/mod.ts", "export function newName() {}\n")
        r = run(self.t.dir, "check", "--paths", "-", "--iteration", "9", "--update",
                stdin="src/mod.ts\n")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.t.baseline()["aliases"], [])

    def test_an_undeclared_alias_is_detected_and_recorded_for_one_iteration_with_a_note(self):
        self.t.write("src/mod.ts", "export function newName() {}\nexport { newName as oldName };\n")
        self.t.write("src/py.py", "def new(): ...\nold = new  # alias kept for callers\n")
        r = run(self.t.dir, "check", "--paths", "-", "--iteration", "3", "--update",
                stdin="src/mod.ts\nsrc/py.py\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("src/mod.ts:2: alias `oldName` (of `newName`) was not declared", r.stdout)
        self.assertIn("src/py.py:2: alias `old` (of `new`) was not declared", r.stdout)
        aliases = {(a["name"], a["until"], a["declared"]) for a in self.t.baseline()["aliases"]}
        self.assertEqual(aliases, {("oldName", 4, False), ("old", 4, False)})
        # past its until, in a judged file: a NOTE for a detected alias, never a refusal
        r = run(self.t.dir, "check", "--paths", "-", "--iteration", "5", stdin="src/mod.ts\n")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("alias-expires — `oldName` was declared until iteration 4", r.stdout)
        self.assertIn("(detected, never declared: a note, not a refusal)", r.stdout)

    def test_a_re_export_from_another_module_is_not_an_alias(self):
        self.t.write("src/index.ts", "export { default as Thing } from './thing';\n"
                                     "export { a as b } from './a';\n")
        r = run(self.t.dir, "check", "--paths", "-", "--iteration", "3", "--update",
                stdin="src/index.ts\n")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.t.baseline()["aliases"], [])

    def test_without_an_iteration_nothing_expires(self):
        self.t.write("src/mod.ts", "export { newName as oldName };\n")
        rec = self._record([{"name": "oldName", "in": "src/mod.ts", "until": 1}])
        run(self.t.dir, "check", "--paths", "-", "--record", rec, "--update", stdin="src/mod.ts\n")
        r = run(self.t.dir, "check", "--paths", "-", stdin="src/clean.py\n")
        self.assertEqual(r.returncode, 0, r.stdout)

    def test_a_malformed_declaration_is_a_finding(self):
        rec = self._record([{"name": "x"}, "nope", {"name": "y", "in": "src/mod.ts"}])
        r = run(self.t.dir, "check", "--paths", "-", "--record", rec, stdin="src/clean.py\n")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("aliases_added[0] needs a non-empty `name` and `in`", r.stdout)
        self.assertIn("aliases_added[1] is not an object", r.stdout)
        self.assertIn("aliases_added[2] (y) needs `until`", r.stdout)
        rec = self.t.write("artifacts/x.json", json.dumps({"aliases_added": {"a": 1}}))
        r = run(self.t.dir, "check", "--paths", "-", "--record", str(rec), stdin="src/clean.py\n")
        self.assertEqual(r.returncode, 3, r.stdout)
        self.assertIn("must be an array", r.stdout)

    def test_a_record_without_aliases_added_is_silent(self):
        rec = self.t.write("artifacts/phase-approval.json", json.dumps({"phase": "p"}))
        r = run(self.t.dir, "check", "--paths", "-", "--record", str(rec), stdin="src/clean.py\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class ExitCodes(unittest.TestCase):
    def setUp(self):
        self.t = Tree()
        self.addCleanup(lambda: subprocess.run(["rm", "-rf", str(self.t.dir)]))

    def test_usage(self):
        r = subprocess.run([sys.executable, str(TOOL)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        r = subprocess.run([sys.executable, str(TOOL), "check", "--bogus"], capture_output=True,
                           text=True)
        self.assertEqual(r.returncode, 2)

    def test_a_missing_repo_a_bad_baseline_and_a_bad_record_cannot_complete(self):
        r = run(self.t.dir / "nope", "check")
        self.assertEqual(r.returncode, 5)
        self.assertIn("phasekit lint:", r.stderr)
        self.t.write(BASELINE, "{not json")
        r = run(self.t.dir, "check")
        self.assertEqual(r.returncode, 5, r.stderr)
        self.assertIn("cannot be read as JSON", r.stderr)
        self.t.write(BASELINE, json.dumps({"schema": 1, "rules": {"sizes": []}}))
        r = run(self.t.dir, "check")
        self.assertEqual(r.returncode, 5, r.stderr)
        (self.t.dir / BASELINE).unlink()
        self.t.seed()
        r = run(self.t.dir, "check", "--record", str(self.t.dir / "missing.json"))
        self.assertEqual(r.returncode, 5, r.stderr)
        r = run(self.t.dir, "check", "--paths", str(self.t.dir / "missing.txt"))
        self.assertEqual(r.returncode, 5, r.stderr)

    def test_a_binary_file_is_skipped(self):
        self.t.seed()
        (self.t.dir / "src/blob.py").write_bytes(b"\0\1\2 AC#1")
        r = run(self.t.dir, "check", "--paths", "-", stdin="src/blob.py\n")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_json_output(self):
        self.t.seed()
        self.t.write("src/n.py", "# AC#1\n")
        r = run(self.t.dir, "check", "--paths", "-", "--json", stdin="src/n.py\n")
        self.assertEqual(r.returncode, 3)
        data = json.loads(r.stdout)
        self.assertEqual(data["baseline"], BASELINE)
        self.assertTrue(any("src/n.py" in f for f in data["findings"]))
        self.assertFalse(data["written"])


class Registration(unittest.TestCase):
    def test_the_checker_ships_downstream(self):
        import importlib.util
        spec = importlib.util.spec_from_file_location(
            "enrich", REPO_ROOT / "scripts/enrich-project.py")
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        self.assertIn("scripts/phasekit-lint.py", mod.ALWAYS_INSTALLED_FILE_PATHS)
        manifest = (REPO_ROOT / "capabilities/project-capabilities.yaml").read_text()
        self.assertIn("path: scripts/phasekit-lint.py", manifest)
        self.assertTrue(os.access(TOOL, os.X_OK), "the checker is executable")


if __name__ == "__main__":
    unittest.main()
