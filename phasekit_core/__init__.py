"""phasekit_core — the phasekit loop as a Python package (C1, the core rewrite).

Design: foundry-meta designs/DESIGN-phasekit-core-rewrite.md. The entry point
is unchanged: scripts/run-until-done.sh is a shim that runs this package from
ENGINE_DIR. Stage 1 (docs/c1/STAGE1.md) ports the landing core; what is not
yet ported says so when it would have run. Stdlib only; Python 3.11+.
"""
