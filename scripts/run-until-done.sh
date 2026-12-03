#!/usr/bin/env bash
set -euo pipefail
# The phasekit loop (C1: the core rewrite). The loop is the Python package
# phasekit_core/ beside scripts/ in the engine; this file is its fixed entry
# point and keeps the prelude's two facts exactly as they were:
#   ENGINE_DIR = this script's own checkout (its parent directory);
#   ROOT_DIR   = PHASEKIT_PROJECT_DIR when set (the pinned layout), else
#                ENGINE_DIR (a vendored project carries its engine).
# The environment is passed through unchanged; `-I -B` keeps the project's
# own modules off the import path and writes no bytecode into either tree.
# PHASEKIT_TRACE=1 traces this shim (docs/EXECUTION_MODES.md) — C1-DEVIATION 7:
# there is no bash loop body left to trace.
# The landing witness (PHASEKIT_LAND_NONCE, v0.21.0) is printed by
# phasekit_core/loop.py; `phasekit land --in-runner` (scripts/enrich-project.py
# land_witness_supported) reads this file for the name to know the loop has it.
[[ "${PHASEKIT_TRACE:-}" == "1" ]] && set -x
ENGINE_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
if [[ -n "${PHASEKIT_PROJECT_DIR:-}" ]]; then
  ROOT_DIR="$(cd "$PHASEKIT_PROJECT_DIR" 2>/dev/null && pwd)" || {
    echo "run-until-done: PHASEKIT_PROJECT_DIR='$PHASEKIT_PROJECT_DIR' is not a directory" >&2
    exit 2
  }
else
  ROOT_DIR="$ENGINE_DIR"
fi
exec "${PHASEKIT_PYTHON:-python3}" -I -B -c \
  'import sys; sys.path.insert(0, sys.argv[1]); from phasekit_core.__main__ import entry; entry()' \
  "$ENGINE_DIR" "$ROOT_DIR" "$@"
