#!/usr/bin/env bash
#
# phasekit plugin hook dispatcher (v0.19.0; C1 stage 3: a thin dispatcher
# into the engine's package).
#
# The plugin (plugin/hooks/hooks.json) wires phasekit's hooks through this one
# script: `run-hook.sh <name>` runs phasekit_core/hooks.py from the SAME engine
# — plugin/phasekit_core is a link to the engine's package (a plugin cache
# copy carries the files themselves), so the read-only engine is the only
# copy a session can reach. Names: deny-dangerous-commands (PreToolUse Bash),
# wrapup-nudge (PreToolUse + PostToolUse), guard-probe (UserPromptSubmit,
# the loop's fail-closed self-check); require-verdict is retired (C1, design
# 1.1) and dispatches to nothing. The plugin's business check, a vendored
# project's step-aside and the probe live in the module (plugin_steps_aside,
# probe_main).
#
# C1-DEVIATION 9 — without python3 or the package nothing can be judged: the probe fails
# CLOSED (the loop refuses the turn), the guard refuses under the loop and
# allows in an interactive session (a hook never wedges a human), the nudge
# stays silent.

set -u

name="${1:-}"
# Pure bash (no dirname): a hook runs under whatever PATH the session has.
here="${BASH_SOURCE[0]%/*}"
[[ "$here" == "${BASH_SOURCE[0]}" ]] && here="."
here="$(cd "$here" 2>/dev/null && pwd)" || here=""
root="${here%/*}"
py="$(command -v python3 2>/dev/null)" || py=""

if [[ -z "$py" || ! -f "$root/phasekit_core/hooks.py" ]]; then
  cat >/dev/null 2>&1 || true
  why="python3 is not on PATH"
  [[ -n "$py" ]] && why="the engine package is missing at $root/phasekit_core"
  case "$name" in
    guard-probe)
      [[ -n "${PHASEKIT_GUARD_PROBE:-}" ]] || exit 0
      printf 'FAIL %s\n' "$why" > "$PHASEKIT_GUARD_PROBE" 2>/dev/null || true
      echo "phasekit guard probe: FAILED — $why" >&2
      exit 2 ;;
    deny-dangerous-commands)
      if [[ -n "${PHASEKIT_ARTIFACTS_DIR:-}" && -n "${PHASEKIT_ITER_MARKER:-}" ]]; then
        echo "phasekit: the loop owns every commit — the command guard cannot judge this command ($why), so under the loop it is refused." >&2
        exit 2
      fi
      echo "phasekit plugin: the command guard cannot run ($why)" >&2 ;;
  esac
  exit 0
fi
exec "$py" -I -B -c 'import sys; sys.path.append(sys.argv[1]); from phasekit_core.hooks import main; sys.exit(main(sys.argv[1:]))' \
  "$root" plugin "$name"
