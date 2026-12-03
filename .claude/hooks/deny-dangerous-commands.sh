#!/usr/bin/env bash
#
# PreToolUse (Bash) command guard (v0.18.2/v0.18.3; C1 stage 3: phasekit_core/hooks.py,
# guard_main — the rules and refusal lines carried over, the parse now mvdan/sh
# `shfmt --to-json`, fail-closed under the loop; design 5).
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
  if [[ -n "${PHASEKIT_ARTIFACTS_DIR:-}" && -n "${PHASEKIT_ITER_MARKER:-}" ]]; then
    echo "phasekit: the loop owns every commit — the command guard cannot judge this command (python3 or phasekit_core is missing), so under the loop it is refused." >&2
    exit 2
  fi
  exit 0
fi
exec "$py" -I -B -c 'import sys; sys.path.append(sys.argv[1]); from phasekit_core.hooks import main; sys.exit(main(sys.argv[1:]))' \
  "$root" direct deny-dangerous-commands
