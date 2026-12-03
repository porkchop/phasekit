"""v0.4.8 commit-gate checks: scope containment + SPEC attestation.

Structural pins on run-until-done.sh (the gate is bash embedded in the loop;
these pin the load-bearing behaviors so deleting them fails tests) plus a
functional test of the scaffold-class scope scanner's python core.
"""

import json
import os
import subprocess
import tempfile
import unittest
import _suite_tmp  # noqa: F401  (every test under its own TMPDIR; tests/_suite_tmp.py)

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO_ROOT, "scripts", "run-until-done.sh")


class CommitGateStructuralTest(unittest.TestCase):
    # C1: the gate is phasekit_core (commit.post_verify_commit_gates, the
    # security pair, the scope refusal) behind the shim; the pins read it.
    def setUp(self) -> None:
        import inspect
        import sys
        sys.path.insert(0, REPO_ROOT)
        from phasekit_core import commit
        self.commit = commit
        self.gates = inspect.getsource(commit.post_verify_commit_gates)
        self.pair = inspect.getsource(commit.staged_touches_security_pair)
        self.landing = inspect.getsource(commit._commit_from_artifact)

    def test_parses(self) -> None:
        r = subprocess.run(["bash", "-n", SCRIPT], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_hard_refusal_pair_and_explanation_artifact(self) -> None:
        self.assertIn('p == ".claude/settings.json" or p.startswith(".github/workflows/")', self.pair)
        self.assertIn("scope-refusal.json", self.landing)
        # Refusal must explain recovery, not just refuse — and (v0.18.2, the
        # loop owns every commit) a recovery the model can run: editing the
        # files back, never a git index write the command guard refuses.
        self.assertIn("put those files back as HEAD has them (git show HEAD:<path> > <path>", self.landing)
        for p in sorted(os.listdir(os.path.join(REPO_ROOT, "phasekit_core"))):
            if p.endswith(".py"):
                with open(os.path.join(REPO_ROOT, "phasekit_core", p)) as f:
                    self.assertNotIn("git restore --staged", f.read(), p)

    def test_scaffold_warning_proceeds_not_blocks(self) -> None:
        self.assertIn("scope-warning.json", self.gates)
        self.assertIn("Proceeding", self.gates)

    def test_spec_attestation_records_numstat(self) -> None:
        self.assertIn("spec-change.json", self.gates)
        self.assertIn('"--numstat", "--", "docs/SPEC.md"', self.gates)
        # Attestation must never gate: no return in its branch.
        branch = self.gates[self.gates.index('if "docs/SPEC.md" in staged'):]
        branch = branch[:branch.index("for lf in staged")]
        self.assertIn("spec-change.json", branch)
        self.assertNotIn("return", branch)


class ScopeScannerFunctionalTest(unittest.TestCase):
    def test_scaffold_intersection(self) -> None:
        # Reproduce the embedded python core against a fixture manifest.
        with tempfile.TemporaryDirectory() as root:
            manifest = os.path.join(root, "manifest.json")
            with open(manifest, "w") as f:
                json.dump({"files": [
                    {"path": "scripts/phasekit.sh", "ownership": "scaffold"},
                    {"path": "docs/SPEC.md", "ownership": "bootstrap-frozen"},
                ]}, f)
            code = (
                "import json, os, sys\n"
                "manifest = json.load(open(sys.argv[1]))\n"
                "scaffold = {f['path'] for f in manifest.get('files', [])\n"
                "            if f.get('ownership') == 'scaffold'}\n"
                "hits = sorted(set(os.environ.get('STAGED_FILES', '').split()) & scaffold)\n"
                "print(json.dumps(hits))\n"
            )
            env = dict(os.environ)
            env["STAGED_FILES"] = "scripts/phasekit.sh docs/SPEC.md src/app.js"
            r = subprocess.run(["python3", "-c", code, manifest],
                               capture_output=True, text=True, env=env)
            self.assertEqual(json.loads(r.stdout), ["scripts/phasekit.sh"])


if __name__ == "__main__":
    unittest.main()
