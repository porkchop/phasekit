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


def main(argv):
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
