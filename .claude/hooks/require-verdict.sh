#!/usr/bin/env bash
#
# RETIRED (C1 stage 3; design 1.1 of foundry-meta
# designs/DESIGN-phasekit-core-rewrite.md): the Stop hook that refused to let a
# loop session end without a verdict artifact (v0.8.0, the 2026-08-16 silence
# incident). The verdict is now the turn's STRUCTURED OUTPUT
# (phasekit_core/verdict-schema.json, run-phase.sh --json-schema): silence is
# refused by the schema and by the loop's one re-ask in the same conversation
# (phasekit_core/prompt.py VERDICT_REASK_PROMPT), not by a hook.
#
# Nothing wires this file any more (plugin/hooks/hooks.json,
# templates/settings.template.json); it stays a no-op so a project whose own
# settings still name it is never blocked and never errors. Its counter
# (artifacts/.stop-hook-blocks) and PHASEKIT_STOP_BLOCK_LIMIT are retired with
# it (contracts/interface.json, "retired").
cat >/dev/null 2>&1 || true
exit 0
