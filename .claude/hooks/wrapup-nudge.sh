#!/usr/bin/env bash
#
# PreToolUse + PostToolUse wrap-up nudge and session clock (v0.13.x/v0.28.0;
# C1 stage 3: phasekit_core/hooks.py, nudge_main — same markers, cadence and
# messages).
#
# This file is the path a VENDORED project's own .claude/settings.json wires
# (a pinned project runs the plugin's plugin/hooks/run-hook.sh, which reaches
# the same module). It finds the package two directories up: the project root
# of a vendored project, the plugin root through plugin/hooks/scripts (whose
# plugin/phasekit_core links the engine's package).
#
# C1-DEVIATION 9 — without python3 or the package: the guard refuses under the loop and allows
# in an interactive session; the nudge stays silent (a hook never wedges a
# human; the loop's guard probe is what refuses a turn without its guard).

set -u
here="${BASH_SOURCE[0]%/*}"
[[ "$here" == "${BASH_SOURCE[0]}" ]] && here="."
root="$(cd "$here/../.." 2>/dev/null && pwd)" || root=""
py="$(command -v python3 2>/dev/null)" || py=""
if [[ -z "$py" || ! -f "$root/phasekit_core/hooks.py" ]]; then
  cat >/dev/null 2>&1 || true
  exit 0
fi
exec "$py" -I -B -c 'import sys; sys.path.append(sys.argv[1]); from phasekit_core.hooks import main; sys.exit(main(sys.argv[1:]))' \
  "$root" direct wrapup-nudge
