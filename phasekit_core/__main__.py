"""Entry point: `python3 -I -B -c '<boot>' ENGINE_DIR ROOT_DIR [args...]`
(scripts/run-until-done.sh, the shim, computes both directories exactly as the
bash prelude did and passes the environment through unchanged)."""

import sys

from . import loop


def entry():
    # C1 stage 4 (review L3): bash printed a path's bytes whatever the locale;
    # under a strict UTF-8 stdout (LANG=en_US.UTF-8, no UTF-8 mode) a
    # non-UTF-8 file name read with surrogateescape crashed the print.
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors="surrogateescape")
        except (AttributeError, ValueError):
            pass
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
