"""Entry point: `python3 -I -B -c '<boot>' ENGINE_DIR ROOT_DIR [args...]`
(scripts/run-until-done.sh, the shim, computes both directories exactly as the
bash prelude did and passes the environment through unchanged)."""

import sys

from . import loop


def entry():
    argv = sys.argv[1:]
    if len(argv) < 2:
        sys.stderr.write("phasekit_core: usage: ENGINE_DIR ROOT_DIR [args...]\n")
        sys.exit(2)
    engine_dir, root_dir, rest = argv[0], argv[1], argv[2:]
    rc = loop.main(engine_dir, root_dir, rest)
    sys.stdout.flush()
    sys.stderr.flush()
    sys.exit(rc)


if __name__ == "__main__":
    entry()
