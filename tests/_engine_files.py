"""C1 (the core rewrite): an engine directory built from a file list.

The shipped loop `scripts/run-until-done.sh` is a shim over the `phasekit_core`
package beside `scripts/` (and scripts/enrich-project.py loads its runner
harness from it), so a fixture that builds an engine by copying shipped files
must carry the package too, or the shim dies `No module named 'phasekit_core'`.
One helper for every such fixture (tests/_layout.py Layout.put uses it).
Test-only: never shipped. Not a layout harness (tests/_layout.py is).
"""

import shutil
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent


def put_core(engine, replace=False):
    """C1 (the core rewrite): the shipped loop `scripts/run-until-done.sh` is a
    shim over the `phasekit_core` package beside `scripts/` — an engine
    directory that carries the shim must carry the package too, or the shim
    dies `No module named 'phasekit_core'`. Every fixture that builds an
    engine from a file list goes through here (or `copy_engine_files`)."""
    pkg = Path(engine) / "phasekit_core"
    if pkg.exists():
        if not replace:
            return pkg
        shutil.rmtree(pkg)
    shutil.copytree(REPO_ROOT / "phasekit_core", pkg,
                    ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    return pkg


def copy_engine_files(engine, rels, copy=shutil.copy2):
    """Copy shipped engine files `rels` (paths relative to the phasekit repo)
    into the engine directory `engine`, and the package with the loop's shim
    (`put_core`). For fixtures that build an engine by hand rather than
    through a `Layout`."""
    engine = Path(engine)
    for rel in rels:
        dest = engine / rel
        dest.parent.mkdir(parents=True, exist_ok=True)
        copy(REPO_ROOT / rel, dest)
    if "scripts/run-until-done.sh" in rels:
        put_core(engine)
