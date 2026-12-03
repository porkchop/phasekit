"""The runner harness (C1 stage 3B, design §6 runner.py): every gate and
landing phasekit runs in the runner image — the upgrade/migrate gate,
`phasekit verify --in-runner`, `phasekit land --in-runner`, `phasekit tests
measure` — and the docker supervision under them (runner_argv, _supervise,
_run_project_gate, _project_land on scripts/phasekit-launch.py).

MOVED VERBATIM from scripts/enrich-project.py at 395cd98: lines 1538-2969
(the upgrade gate's section through _prune_empty_parents), 2984-3022
(_snapshot, _restore, _pending_dir) and VERIFY_DEST_PATH /
VERIFY_STUB_SENTINEL / verify_gate_is_stub (4022, 4039-4052). Nothing in the
bodies changed but the launcher module's path (scripts/phasekit-launch.py,
found from this package's engine instead of the script's own directory).
scripts/enrich-project.py keeps its installer half and loads these names from
here (its `_RUNNER` block), so its callers and tests see one definition.
The release commit (design §6) moves the installer half to `legacy/`.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

VERIFY_DEST_PATH = "scripts/phasekit-verify.sh"

# Stub-mode sentinel as rendered by DEFAULT_VERIFY_TEMPLATE. While the on-disk
# verify script still carries this line, `--upgrade` under a stack profile
# re-seeds it from the stack template; once flipped to =1 (or rewritten), the
# gate is configured and is NEVER overwritten by the scaffold.
VERIFY_STUB_SENTINEL = re.compile(r"(?m)^PHASEKIT_VERIFY_CONFIGURED=0\b")


def verify_gate_is_stub(verify_path):
    """True if the on-disk verify script is still in stub mode."""
    try:
        return bool(VERIFY_STUB_SENTINEL.search(Path(verify_path).read_text(
            encoding="utf-8", errors="replace")))
    except OSError:
        return False


# === The upgrade gate (v0.16.0, row 813) ====================================
#
# WHY. Upgrade commits ran no gate, so a scaffold change that broke a
# project's own checks landed silently and surfaced only when the next real
# iteration spent a session and blocked (xmeo-v3, 2026-09-15: 9 red tests on
# master from one upgrade commit). Now the project's pre-commit gate runs on
# the upgraded tree BEFORE the commit; anything but a clean green restores the
# tree byte-for-byte and commits nothing.
#
# WHERE IT RUNS, and why that is a policy rather than a detail. A project's
# gate is written for the runner image (its toolchain, its jq), and on a
# supervisor host it must never run bare — one managed project's suite kills
# every live runner container when started with the docker socket. So:
#
#   auto (default)  the runner image when docker is reachable; the HOST only
#                   when there is no docker CLI at all (a solo user without
#                   docker). A daemon that fails or hangs, or a missing image,
#                   is a refusal with the one-line fix — never a fallback.
#   container       the runner image or nothing
#   host            the host, always
#   off             no gate (also: --no-verify; also: --no-commit)
#
# A project whose gate was not configured BEFORE the upgrade (no script, or
# still the stub) is skipped: there was nothing to verify. The gate runs under
# `bash -eo pipefail -c`, as the loop runs it; it is read-only over the tree
# (the v0.14.10 `verify-gate-read-only` convention), and a footprint makes it
# red and is restored.
#
# A SESSION'S ENVIRONMENT, not a bare container (v0.16.2, row 1137). The gate
# is refused on anything a session would not see, so the container mirrors
# what scripts/container-setup.sh gives a session that a suite can observe:
# HOME=/home/node (the image's baked .gitconfig and Playwright cache) for the
# users that can write it, a global git identity written the way
# .devcontainer/entrypoint.sh writes GIT_USER_NAME/GIT_USER_EMAIL, and a
# contracts provider (PHASEKIT_CONTRACTS_MOUNT, else PHASEKIT_CONTRACTS_DIR on
# the upgrading host) bind-mounted read-only at /contracts. The identity goes
# into the GLOBAL config, never GIT_AUTHOR_*/GIT_COMMITTER_* env: env outranks
# a test's own `git config user.name` in its scratch repo, which a session
# never does. The host branch adds the same identity only when the host has
# none. Not mirrored, deliberately: the firewall and dropped capabilities (the
# entrypoint is bypassed — it needs sudo and NET_ADMIN, and a gate that can
# reach more network is never refused for it), the Claude credential volume
# (a gate gets no credentials), and the ssh agent / tokens (a gate pushes
# nothing). Measured on foundry-orchestrator 2026-09-27: 15 tests red on its
# landed main for want of an identity and a provider, so the upgrade was
# refused on a green tree.
#
# SURVIVING A KILL. Before anything is written, the exact pre-upgrade bytes of
# every path the upgrade may touch are copied OUTSIDE the tree, beside a
# pending record naming the phase. SIGINT/SIGTERM restore in-process; after a
# SIGKILL the next upgrade restores (phase `applied`) or commits (phase
# `verified`) before it plans anything, and `--check` reports the pending
# record as non-zero so a rollout loop cannot mistake it for clean.

UPGRADE_VERIFY_ENV = "PHASEKIT_UPGRADE_VERIFY"
UPGRADE_VERIFY_MODES = ("auto", "container", "host", "off")
UPGRADE_VERIFY_TIMEOUT_ENV = "PHASEKIT_UPGRADE_VERIFY_TIMEOUT"
UPGRADE_VERIFY_TIMEOUT_DEFAULT = 1800
RUNNER_IMAGE_ENV = "PHASEKIT_RUNNER_IMAGE"  # = phasekit-launch.py IMAGE_ENV
RUNNER_IMAGE_DEFAULT = "scaffold-runner"
# v0.21.1: every runner container is bounded. The harness took over the
# orchestrator's private docker runs in v0.20.0/v0.21.0 and dropped their
# `--memory 8g --pids-limit 4096`; these restore them for every caller (the
# upgrade/migrate gate, verify --in-runner, land --in-runner). A bad value falls
# back to the default, never to unbounded: `--pids-limit 0` (or -1) means
# UNLIMITED to docker, the worst failure because it looks contained.
# v0.21.1: every runner container is bounded. The harness took over the
# orchestrator's private docker runs in v0.20.0/v0.21.0 and dropped their
# `--memory 8g --pids-limit 4096`; these restore them for every caller (the
# upgrade/migrate gate, verify --in-runner, land --in-runner). v0.22.0: the
# bounds, their validator, the runner user and mount syntax live in ONE place,
# scripts/phasekit-launch.py (the `runner` role), which every launcher shares.
def _load_launch():
    import importlib.util
    # the engine's scripts/ beside this package (enrich-project.py found it
    # beside itself)
    path = os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(__file__))), "scripts",
                        "phasekit-launch.py")
    spec = importlib.util.spec_from_file_location("phasekit_launch", path)
    module = importlib.util.module_from_spec(spec)
    saved, sys.dont_write_bytecode = sys.dont_write_bytecode, True  # no __pycache__ in a project
    try:
        spec.loader.exec_module(module)
    except (OSError, SyntaxError) as exc:
        sys.exit(f"phasekit: cannot load the launcher module {path} ({exc}); this engine is "
                 "incomplete: reinstall it (`phasekit engines install <tag>`, or re-clone)")
    finally:
        sys.dont_write_bytecode = saved
    return module


LAUNCH = _load_launch()
RUNNER_MEMORY_ENV = LAUNCH.memory_env("runner")
RUNNER_MEMORY_DEFAULT = LAUNCH.ROLES["runner"][0]
RUNNER_PIDS_LIMIT_ENV = LAUNCH.pids_env("runner")
RUNNER_PIDS_LIMIT_DEFAULT = LAUNCH.ROLES["runner"][1]
RUNNER_KILLED_RC = LAUNCH.KILLED_RC
UPGRADE_GATE_TAIL_LINES = 40
EXIT_UPGRADE_GATE_RED = 4
EXIT_UPGRADE_UNCOMMITTED = 5
UNVERIFIED_SUFFIX = " (unverified: --no-verify)"
# The session's mirror (v0.16.2). CONTRACTS_CONTAINER_DIR must match
# container-setup.sh's CONTRACTS_CONTAINER_DIR and phasekit-contracts.py's
# DEFAULT_MOUNT_DIR; RUNNER_HOME is where container-setup.sh pins HOME for a
# --user override.
ENGINE_CONTAINER_DIR = "/opt/phasekit"
# v0.19.2: the declared contract's absolute path, exported to every gate (the
# loop's run-until-done.sh exports the same name to its sessions and gate)
CONTRACT_ENV = "PHASEKIT_CONTRACT"
CONTRACT_REL = "contracts/interface.json"
CONTRACTS_CONTAINER_DIR = "/contracts"
RUNNER_HOME = LAUNCH.HOME
RUNNER_THROWAWAY_HOME = LAUNCH.THROWAWAY_HOME
GATE_GIT_NAME_DEFAULT = "phasekit upgrade"
GATE_GIT_EMAIL_DEFAULT = "phasekit-upgrade@localhost"
RUNNER_START_FAILED_RC = 125  # docker run's own "could not start" (not an exit of this script): infra
# Written before the gate, as .devcontainer/entrypoint.sh writes a session's
# identity; a failure here is the runner's, not the project's.
GATE_SETUP_FAILED_MARK = "phasekit upgrade: the gate's session setup failed"
GATE_IDENTITY_PREAMBLE = (
    'mkdir -p "$HOME" && git config --global user.name "$GIT_USER_NAME" '
    '&& git config --global user.email "$GIT_USER_EMAIL" '
    f'|| {{ echo "{GATE_SETUP_FAILED_MARK} (could not write the git identity under $HOME)" >&2; '
    f'exit {RUNNER_START_FAILED_RC}; }}')
PENDING_SCHEMA = 1


class UpgradeInterrupted(Exception):
    """SIGINT or SIGTERM arrived while the upgrade held the tree."""


@contextlib.contextmanager
def _interruptible():
    """Turn SIGINT/SIGTERM into UpgradeInterrupted for the duration, so the
    tree is restored instead of left half-upgraded. Yields a list the gate
    appends its kill function to."""
    killers = []
    fired = []

    def handler(signum, frame):
        if fired:  # a second signal while restoring must not abort the restore
            return
        fired.append(signum)
        for kill in list(killers):
            try:
                kill()
            except Exception:  # noqa: BLE001 — best effort while unwinding
                pass
        raise UpgradeInterrupted()

    previous = {}
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            previous[sig] = signal.signal(sig, handler)
        except (ValueError, OSError):  # not the main thread
            pass
    try:
        yield killers
    finally:
        for sig, old in previous.items():
            signal.signal(sig, old)


def upgrade_verify_mode(no_verify=False, commit=True):
    """The effective gate mode, or raise ValueError for an unusable env value."""
    if no_verify or not commit:
        return "off"
    raw = (os.environ.get(UPGRADE_VERIFY_ENV) or "auto").strip().lower()
    if raw not in UPGRADE_VERIFY_MODES:
        raise ValueError(f"{UPGRADE_VERIFY_ENV}={raw!r} is not one of "
                         f"{', '.join(UPGRADE_VERIFY_MODES)}")
    return raw


def resolve_upgrade_gate(target):
    """(label, shell command) for this project's gate, or (None, reason)."""
    env_cmd = (os.environ.get("PHASEKIT_VERIFY_CMD") or "").strip()
    if env_cmd:
        return "PHASEKIT_VERIFY_CMD", env_cmd
    script = Path(target) / VERIFY_DEST_PATH
    if not script.is_file():
        return None, "no verify gate was configured (scripts/phasekit-verify.sh absent)"
    if verify_gate_is_stub(script):
        return None, "the verify gate was still the unconfigured stub"
    return VERIFY_DEST_PATH, f"bash {VERIFY_DEST_PATH}"


def _docker_state(image):
    """'absent' (no docker CLI at all) | 'unreachable' | 'no-image' | 'ready'.

    Only a missing CLI licenses the host: a CLI whose daemon fails or hangs is
    the supervisor host on a bad day (a wedged daemon; a non-login shell
    without the rootless DOCKER_HOST), exactly where a bare run is dangerous."""
    if shutil.which("docker") is None:
        return "absent"
    try:
        info = subprocess.run(["docker", "info", "--format", "{{.ServerVersion}}"],
                              capture_output=True, timeout=30)
        if info.returncode != 0:
            return "unreachable"
        img = subprocess.run(["docker", "image", "inspect", image],
                             capture_output=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return "unreachable"
    return "ready" if img.returncode == 0 else "no-image"


def _runner_user():
    """The user the gate runs as in the runner image (scripts/phasekit-launch.py)."""
    return LAUNCH.runner_user()


def _forward_env_args():
    """`-e NAME` for each PHASEKIT_FORWARD_ENV key that is set — the same keys
    scripts/container-setup.sh forwards to a session, so a suite that needs
    them is not red only at upgrade time. By name: docker reads the value from
    this environment, so it never appears in argv.

    v0.24.1: a push credential (LAUNCH.PUSH_CREDENTIAL_NAMES) is refused, with
    one names-only stderr line, as container-setup.sh refuses it: it crosses
    only through runner_argv's own door, under AUTO_PUSH=1."""
    args = []
    raw = (os.environ.get("PHASEKIT_FORWARD_ENV") or "").replace("\n", ",")
    for name in (n.strip() for n in raw.split(",")):
        if name in LAUNCH.PUSH_CREDENTIAL_NAMES:
            print(f"phasekit: PHASEKIT_FORWARD_ENV: refusing '{name}' - a push credential "
                  "crosses only with AUTO_PUSH=1, never through this list", file=sys.stderr)
            continue
        if (re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name or "")
                and name not in ("HOME", "PATH", "CLAUDE_CONFIG_DIR", "IS_SANDBOX",
                                 "PHASEKIT_CONTRACTS_DIR", "PHASEKIT_CONTRACT",
                                 "GIT_USER_NAME", "GIT_USER_EMAIL")
                and os.environ.get(name)):
            args += ["-e", name]
    return args


def _mount_arg(target, dst="/workspace", readonly=False):
    """--mount value; CSV-quoted so a path with ':' or ',' is still one field."""
    return LAUNCH.mount_arg(target, dst, readonly=readonly)


def _git_config_get(key, cwd, env=None):
    """The effective value git reports for `key` from `cwd`, or None."""
    try:
        r = subprocess.run(["git", "config", "--get", key], cwd=str(cwd), env=env,
                           capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    value = (r.stdout or "").strip()
    return value if r.returncode == 0 and value else None


def _gate_git_identity(target):
    """(name, email) the gate's global git config carries: GIT_USER_NAME /
    GIT_USER_EMAIL when set (container-setup.sh's knobs), else what the target
    repo resolves (its own config, then the upgrading user's), else a fixed
    phasekit-upgrade identity."""
    out = []
    for env_name, key, default in (("GIT_USER_NAME", "user.name", GATE_GIT_NAME_DEFAULT),
                                   ("GIT_USER_EMAIL", "user.email", GATE_GIT_EMAIL_DEFAULT)):
        value = (os.environ.get(env_name) or "").strip()
        out.append(value or _git_config_get(key, target) or default)
    return tuple(out)


def _contracts_source():
    """(env var, host path) of the contracts provider to mirror, or (None, None).
    PHASEKIT_CONTRACTS_MOUNT is container-setup.sh's name for it; a host that
    exported PHASEKIT_CONTRACTS_DIR (the checker's own name, as a provider or a
    standalone user sets it) means the same tree."""
    for var in ("PHASEKIT_CONTRACTS_MOUNT", "PHASEKIT_CONTRACTS_DIR"):
        value = (os.environ.get(var) or "").strip()
        if value:  # absolute once: the check, the host gate (cwd=target) and the mount agree
            return var, os.path.abspath(os.path.expanduser(value))
    return None, None


def _contracts_unusable(var, path):
    """container-setup.sh's refusal for a provider it cannot mount, or None."""
    if not os.path.isdir(path):
        return f"{var} is set to '{path}' but that is not a directory"
    if not os.access(os.path.join(path, "index.json"), os.R_OK):
        return (f"{var} '{path}' has no readable index.json (a provider with no "
                "dependencies still ships one with zero entries)")
    return None


def _runner_home(user):
    """HOME for USER in the runner image (scripts/phasekit-launch.py)."""
    return LAUNCH.home_for(user)


def _host_gate_env(target, scratch):
    """The host branch's environment: the upgrader's own, plus a global-scope
    identity only where the host has none (a temp GIT_CONFIG_GLOBAL that
    includes the real global files first), and PHASEKIT_CONTRACTS_DIR from
    PHASEKIT_CONTRACTS_MOUNT when only the mount name was given."""
    env = dict(os.environ)
    var, path = _contracts_source()
    if var == "PHASEKIT_CONTRACTS_MOUNT":  # the same tree the container would mount
        env["PHASEKIT_CONTRACTS_DIR"] = path
    # What a repo with no identity of its own would see: system + global.
    # The ceiling keeps a TMPDIR inside some work tree from lending its identity.
    probe_env = {**env, "GIT_CEILING_DIRECTORIES": str(Path(scratch).parent)}
    missing = [key for key in ("user.name", "user.email")
               if _git_config_get(key, scratch, probe_env) is None]
    if not missing:
        return env
    name, email = _gate_git_identity(target)
    cfg = Path(scratch) / "gitconfig"
    cfg.touch()
    if (env.get("GIT_CONFIG_GLOBAL") or "").strip():
        # absolute: an include resolves relative to the including file (review r1)
        originals = [os.path.abspath(os.path.expanduser(env["GIT_CONFIG_GLOBAL"]))]
    else:
        xdg = env.get("XDG_CONFIG_HOME") or os.path.join(os.path.expanduser("~"), ".config")
        originals = [os.path.join(xdg, "git", "config"), os.path.expanduser("~/.gitconfig")]
    try:
        for original in originals:
            subprocess.run(["git", "config", "--file", str(cfg), "--add", "include.path",
                            original], check=True, capture_output=True, timeout=30)
        for key in missing:
            subprocess.run(["git", "config", "--file", str(cfg), key,
                            name if key == "user.name" else email],
                           check=True, capture_output=True, timeout=30)
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired):
        return env  # the gate then runs as the host is, which is no worse than before
    env["GIT_CONFIG_GLOBAL"] = str(cfg)
    return env


def _tail(text, lines=UPGRADE_GATE_TAIL_LINES):
    return "\n".join((text or "").rstrip().splitlines()[-lines:])


# === THE gate harness (v0.20.0) ===========================================
#
# ONE place composes "run this project's gate" — in the runner image or on the
# host. Its callers: the vendored upgrade gate (above), the pinned upgrade and
# migrate gates (scripts/phasekit-pin.py), and `phasekit verify --in-runner`,
# a MEASUREMENT of the gate in the runner image at an explicit tier.
#
# WHY ONE. foundry-orchestrator's verify-budget witness timed a project's
# fast tier with its own hand-built `docker run`, and that copy drifted from
# the real gate three times in a week: the host's Python 3.14 (2026-10-11), no
# uv on the host (10-13), and on 10-15 37 tests red in the runner because its
# argv neither mounted the pinned engine at /opt/phasekit nor exported
# PHASEKIT_CONTRACT. A supervisor that needs the gate's verdict or its time
# calls the declared CLI; the environment is composed here and nowhere else.
#
# A MEASUREMENT IS NOT A VERDICT. `phasekit verify` (the loop's, model-facing)
# refuses `--tier fast` once artifacts/project-complete.json exists, because
# the loop must never approve on the fast tier. `phasekit verify --in-runner`
# stages nothing, records no memo, spends no breaker attempt and writes no
# artifact, so the loop can never reuse it — and it may therefore time the
# fast tier of a committed, completed tree, which is exactly what a weekly
# budget witness measures. It is read-only over the tree like every gate
# (v0.14.10): a footprint is restored and makes the result red.

GATE_TIERS = ("fast", "full")
# A line the timing wrapper prints after the gate: the mark, a per-run nonce
# (so no gate output can pass for it) and the gate's own milliseconds.
GATE_TIME_MARK = "phasekit-gate-time"
# Container names. Never `phasekit-<project id>-<digits>`: a supervisor reads
# that shape as a live session (foundry-orchestrator's reconcile).
UPGRADE_GATE_NAME = "phasekit-upgrade-gate"
VERIFY_GATE_NAME = "phasekit-verify-gate"


def upgrade_gate_timeout():
    """PHASEKIT_UPGRADE_VERIFY_TIMEOUT, or the default for a non-integer."""
    try:
        return int(os.environ.get(UPGRADE_VERIFY_TIMEOUT_ENV)
                   or UPGRADE_VERIFY_TIMEOUT_DEFAULT)
    except ValueError:
        return UPGRADE_VERIFY_TIMEOUT_DEFAULT


def run_upgrade_gate(target, mode, killers=None, engine=None):
    """The upgrade and migrate gate: the project's gate at its own tier (the
    tree decides), through THE harness. Never raises except
    UpgradeInterrupted. Returns {status: passed|failed|infra, where, label,
    detail, tail, …} (see run_project_gate)."""
    return run_project_gate(target, mode, killers=killers, engine=engine,
                            timeout=upgrade_gate_timeout(), name_prefix=UPGRADE_GATE_NAME)


def run_project_gate(target, mode, *, killers=None, engine=None, tier=None,
                     timeout=UPGRADE_VERIFY_TIMEOUT_DEFAULT, name_prefix=VERIFY_GATE_NAME):
    """THE harness: run the project's gate (scripts/phasekit-verify.sh, or
    PHASEKIT_VERIFY_CMD) where MODE says — auto | container | host — with
    ENGINE (a pinned project's engine directory; None = vendored, the
    project's own copy) and TIER (None = the gate decides from the tree;
    fast | full = passed to the gate as --fast / --full).

    Never raises except UpgradeInterrupted (and ValueError for a TIER the gate
    cannot take — see gate_command). The gate's footprint (anything it changed
    outside ignored paths) is restored and turns the verdict red. Returns
    {status: passed|failed|infra, where, label, detail, tail, output,
    exit_code, timed_out, elapsed_seconds, gate_seconds, footprint, tier,
    failing_tests, failing_tests_format}."""
    gate_command(target, tier)  # a tier the gate cannot take is the caller's error
    try:
        scratch = _gate_scratch(target)
    except OSError as exc:
        return _gate_result("infra", mode, None, tier,
                            f"no usable temporary directory for the gate ({type(exc).__name__})")
    try:
        return _run_project_gate(target, mode, killers, scratch, engine, tier, timeout,
                                 name_prefix)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


def gate_command(target, tier=None):
    """(label, shell command) for this project's gate at TIER, or (None,
    reason) when there is none. A tier is passed to the project's own script
    as --fast / --full — only to a script that parses the flag (the python-uv
    profile's gate since v0.19.3; a project's own gate may); a script that
    does not, a PHASEKIT_VERIFY_CMD override, or a tier that is not fast or
    full is a ValueError."""
    label, command = resolve_upgrade_gate(target)
    if tier is None or label is None:
        return label, command
    if tier not in GATE_TIERS:
        raise ValueError(f"the tier is fast or full, not {tier!r}")
    if label != VERIFY_DEST_PATH:
        raise ValueError(f"a tier cannot be selected for {label} (a one-shot command takes "
                         "no --fast/--full); unset it, or run without a tier")
    if not gate_takes_tier(target, tier):
        raise ValueError(f"{VERIFY_DEST_PATH} does not parse --{tier} (it would ignore it and "
                         "run its own tier, so the measurement would be mislabelled); teach "
                         "the gate --fast/--full (the python-uv profile's gate shows how), "
                         "or run with --tier auto")
    return label, f"{command} --{tier}"


def gate_takes_tier(target, tier):
    """Does the project's own gate parse --fast / --full? Read from its text:
    a script that never names the flag ignores it (four of the five profile
    gates take no arguments), and a tier it ignores would mislabel a
    measurement — so it is refused, never passed blind (review v0.20.0 M1)."""
    try:
        text = (Path(target) / VERIFY_DEST_PATH).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    return re.search(r"(?<![\w-])--" + re.escape(tier) + r"(?![\w-])", text) is not None


def _gate_scratch(target):
    """A scratch dir OUTSIDE the target: phasekit's own files there would read
    as the gate's footprint (a TMPDIR inside the tree, review r2). Falls back
    to the upgrading user's state dir."""
    target = Path(target).resolve()
    tmp = Path(tempfile.gettempdir()).resolve()
    if tmp == target or target in tmp.parents:
        base = _pending_dir(target).parent.parent / "gate-scratch"
        base.mkdir(parents=True, exist_ok=True)
        return tempfile.mkdtemp(prefix="phasekit-upgrade-gate-", dir=str(base))
    return tempfile.mkdtemp(prefix="phasekit-upgrade-gate-")


def _gate_result(status, where, label, tier, detail, tail="", **extra):
    """One result shape for every outcome (an early refusal included)."""
    out = {"status": status, "where": where, "label": label, "detail": detail,
           "tail": tail, "output": "", "exit_code": None, "timed_out": False,
           "elapsed_seconds": None, "gate_seconds": None, "footprint": [],
           "tier": tier or "auto", "failing_tests": [], "failing_tests_format": None}
    out.update(extra)
    return out


def timed_gate_script(command, nonce):
    """The gate command wrapped so the shell that runs it reports the gate's
    own wall time (milliseconds) on a GATE_TIME_MARK line, then exits with the
    gate's status. The command is parsed as one string, as `bash -c` parsed
    it before v0.20.0 (`eval` of its single-quoted text, so a compound
    PHASEKIT_VERIFY_CMD, a heredoc or a stray `)` means what it always
    meant), under `set -e` with pipefail inherited, in a subshell of the
    shell docker or Popen started (so `$PPID` is still the caller)."""
    # bash's own clock (EPOCHREALTIME, bash 5): no external `date`, which a
    # bare host PATH may lack; a shell without it reports no time.
    return ("set +e\n"
            "__pk_t0=${EPOCHREALTIME:-}\n"
            f"__pk_cmd={shlex.quote(command)}\n"
            '( set -e; eval "$__pk_cmd" )\n'
            "__pk_rc=$?\n"
            "__pk_t1=${EPOCHREALTIME:-}\n"
            "__pk_t0=${__pk_t0/[.,]/}\n"
            "__pk_t1=${__pk_t1/[.,]/}\n"
            'if [[ "$__pk_t0" =~ ^[0-9]+$ && "$__pk_t1" =~ ^[0-9]+$ ]]; then\n'
            f"  printf '\\n{GATE_TIME_MARK} {nonce} %s\\n' "
            '"$(( (10#$__pk_t1 - 10#$__pk_t0) / 1000 ))"\n'
            "fi\n"
            'exit "$__pk_rc"\n')


def _split_gate_time(out, nonce):
    """(output without the timing line, the gate's seconds or None)."""
    pat = re.compile(r"\n?^" + re.escape(f"{GATE_TIME_MARK} {nonce} ") + r"(\d+)\n?",
                     re.MULTILINE)
    found = list(pat.finditer(out or ""))
    if not found:
        return out or "", None
    m = found[-1]
    return out[:m.start()] + out[m.end():], int(m.group(1)) / 1000.0


def runner_bounds(*, quiet=False):
    """(memory, pids_limit) for a runner container: the `runner` role's bounds
    (scripts/phasekit-launch.py). Unset, empty or malformed falls back to the
    default with one stderr line; never an unbounded container."""
    return LAUNCH.bounds("runner", quiet=quiet)


def _killed_hint():
    return LAUNCH.exit_reason("runner", RUNNER_KILLED_RC)


def runner_argv(target, image, name, script, engine=None, *, env=(), names=(),
                forward_ssh=False):
    """THE runner invocation: `docker run` of SCRIPT (the project's gate, or
    v0.21.0 the loop's landing pass) in IMAGE with a session's environment —
    the project read-write at /workspace (git safe.directory), the runner user
    (uid 0 under rootless docker, IS_SANDBOX=1), HOME and CLAUDE_CONFIG_DIR as
    container-setup.sh pins them (the image's own config dir: no claude config
    volume, so no login), a global git identity written as the entrypoint
    writes it, the contracts provider read-only at /contracts, the
    PHASEKIT_FORWARD_ENV keys by name, a pinned project's engine read-only at
    /opt/phasekit (on PATH), and PHASEKIT_CONTRACT naming the engine's
    contract (/workspace's own copy when vendored). No docker socket.

    v0.21.0, for the landing pass only: ENV is (name, value) pairs set LAST
    (docker's last -e wins, so a forwarded project key can never override
    one); NAMES are secrets crossed by name (`-e NAME`, only when set — the
    value never reaches argv), as container-setup.sh crosses GH_TOKEN /
    GITHUB_TOKEN; FORWARD_SSH mounts the ssh-agent SOCKET (never a key) and
    known_hosts read-only, as container-setup.sh does for a session's push.
    The gate passes none of them: no credentials, no ssh agent.
    v0.24.1 (row 1300 option B): a push credential — a NAMES entry in
    LAUNCH.PUSH_CREDENTIAL_NAMES, or the FORWARD_SSH socket — crosses only when
    ENV sets AUTO_PUSH=1 (LAUNCH.push_allowed), the one rule every door keeps.

    v0.21.1: every call is bounded (runner_bounds: --memory, --pids-limit)."""
    user = _runner_user()
    mem, pids = runner_bounds()
    git_name, git_email = _gate_git_identity(target)
    session = ["-e", f"HOME={_runner_home(user)}",
               "-e", f"CLAUDE_CONFIG_DIR={RUNNER_HOME}/.claude",
               "-e", f"GIT_USER_NAME={git_name}",
               "-e", f"GIT_USER_EMAIL={git_email}"]
    if LAUNCH.is_root(user):
        session += ["-e", "IS_SANDBOX=1"]
    contracts_var, contracts_path = _contracts_source()
    if contracts_var:
        session += ["--mount", _mount_arg(Path(contracts_path).resolve(),
                                          CONTRACTS_CONTAINER_DIR, readonly=True),
                    "-e", f"PHASEKIT_CONTRACTS_DIR={CONTRACTS_CONTAINER_DIR}"]
    preamble = GATE_IDENTITY_PREAMBLE
    if engine is not None:
        # v0.19.0: a pinned project's gate reaches phasekit as `phasekit`
        # (e.g. `phasekit contracts check`): the engine read-only, on PATH.
        session += ["--mount", _mount_arg(Path(engine).resolve(), ENGINE_CONTAINER_DIR,
                                          readonly=True)]
        preamble += f'\nexport PATH="{ENGINE_CONTAINER_DIR}/bin:$PATH"'
    # v0.19.2: the declared contract by its absolute path, in both layouts
    # (the engine's mount when pinned, the project's own copy when vendored)
    session += ["-e", f"{CONTRACT_ENV}="
                      f"{ENGINE_CONTAINER_DIR if engine is not None else '/workspace'}/{CONTRACT_REL}"]
    push = LAUNCH.push_allowed(env)
    if forward_ssh and push:
        sock = (os.environ.get("SSH_AUTH_SOCK") or "").strip()
        if sock and _is_socket(sock):
            session += ["--mount", _mount_arg(Path(sock), "/ssh-agent"),
                        "-e", "SSH_AUTH_SOCK=/ssh-agent"]
        known = Path(os.path.expanduser("~")) / ".ssh" / "known_hosts"
        if known.is_file():
            session += ["--mount", _mount_arg(known.resolve(),
                                              f"{_runner_home(user)}/.ssh/known_hosts",
                                              readonly=True)]
    for secret in names:
        if os.environ.get(secret) and (push or secret not in LAUNCH.PUSH_CREDENTIAL_NAMES):
            session += ["-e", secret]
    for key, value in env:
        session += ["-e", f"{key}={value}"]
    # Forwarded project keys first: docker's last -e wins, and the names
    # above belong to this script (the forward list also refuses them).
    return ["docker", "run", "--rm", "--name", name, "--entrypoint", "bash",
            "--mount", _mount_arg(Path(target).resolve()), "-w", "/workspace",
            "--user", user,
            "--memory", mem, "--memory-swap", mem, "--pids-limit", str(pids),
            *_forward_env_args(),
            "-e", "GIT_CONFIG_COUNT=1",
            "-e", "GIT_CONFIG_KEY_0=safe.directory",
            "-e", "GIT_CONFIG_VALUE_0=*",
            *session,
            image, "-eo", "pipefail", "-c",
            preamble + "\n" + script]


def _is_socket(path):
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


# Failing test ids in a gate's output. pytest's short summary (on by default:
# -r fE) prints `FAILED <nodeid> - <message>` and `ERROR <nodeid or path> -
# <message>`; unittest prints `FAIL: <name> (<dotted where>)`.
# unittest prints `FAIL: <name> (<where>)` (3.11+: where ends with .name), a
# subTest adds ` (<params>)` or ` [<msg>]`, and a module that fails to import
# is `ERROR: <dotted.module> (unittest.loader._FailedTest.<dotted.module>)`.
# Its final `FAILED (failures=N, errors=M)` is a summary, never an id.
_PYTEST_FAIL_RE = re.compile(r"^(?:FAILED|ERROR) (?!\()(\S.*)$")
_UNITTEST_FAIL_RE = re.compile(
    r"^(?:FAIL|ERROR): ([A-Za-z_][\w.]*) \(([\w.]+)\)(?: \(.*\)| \[.*\])?\s*$")
_UNITTEST_IMPORT_FAILURE = "unittest.loader._FailedTest"


def _pytest_id(rest):
    """The node id at the head of a pytest summary line's remainder. The
    message follows ` - `; a parametrize id may itself contain ` - `, so an
    id with an unclosed `[` runs to the `]` that ends it."""
    head = rest.split(" - ", 1)[0].strip()
    if "[" in head and not head.endswith("]"):
        end = rest.find("] - ")
        if end >= 0:
            return rest[:end + 1].strip()
        if rest.rstrip().endswith("]"):
            return rest.rstrip()
        return None
    return head or None


def failing_test_ids(output):
    """(every failing test id in OUTPUT, in order and once each; the format
    they were read in — pytest | unittest | pytest+unittest — or None)."""
    ids, kinds = [], []
    for line in (output or "").splitlines():
        line = line.rstrip()
        m = _UNITTEST_FAIL_RE.match(line)
        if m:
            name, where = m.groups()
            if where.startswith(_UNITTEST_IMPORT_FAILURE):
                tid = name  # the module that failed to load
            else:
                tid = where if where.endswith("." + name) else f"{where}.{name}"
            kind = "unittest"
        else:
            m = _PYTEST_FAIL_RE.match(line)
            if not m:
                continue
            tid, kind = _pytest_id(m.group(1)), "pytest"
        if tid and tid not in ids:
            ids.append(tid)
            if kind not in kinds:
                kinds.append(kind)
    fmt = "+".join(k for k in ("pytest", "unittest") if k in kinds) or None
    return ids, fmt


def _supervise(argv, cwd, env, name, timeout, killers, on_interrupt=None):
    """Run ARGV (the runner's `docker run` when NAME is its container, else a
    host command) in its own process group, output captured, under TIMEOUT.
    The one supervisor the gate and the landing pass share. Returns (proc,
    output, timed_out, elapsed_seconds); raises OSError when it could not
    start, and UpgradeInterrupted (after ON_INTERRUPT) when a signal stopped
    it. A kill removes the named container (killing the docker CLIENT does not
    stop it) and the whole process group."""
    started = time.monotonic()
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, errors="replace",
                            start_new_session=True)

    def kill():
        if name:
            # a wedged daemon must not turn the harness into a traceback
            # (review v0.20.0 m5): the client is killed below either way
            with contextlib.suppress(OSError, subprocess.SubprocessError):
                subprocess.run(["docker", "rm", "-f", name], capture_output=True, timeout=120)
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass

    killers.append(kill)
    try:
        try:
            out, _ = proc.communicate(timeout=timeout)
            timed_out = False
        except subprocess.TimeoutExpired:
            kill()
            timed_out = True
            try:
                out, _ = proc.communicate(timeout=30)
            except subprocess.TimeoutExpired:  # something escaped the group holds the pipe
                out = ""
        elapsed = round(time.monotonic() - started, 3)
        # A finished host command may still have left background children in
        # its group: they must not write after the caller's checks (review
        # r2). A child that setsid()s out of the group is beyond reach —
        # declined, recorded.
        if not name:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                pass
    except UpgradeInterrupted:
        # The handler has stopped the run (it called kill).
        if on_interrupt is not None:
            with contextlib.suppress(Exception):
                on_interrupt()
        raise
    finally:
        killers.remove(kill)
    return proc, out, timed_out, elapsed


def _run_project_gate(target, mode, killers, scratch, engine, tier, timeout, name_prefix):
    target = Path(target).resolve()
    killers = killers if killers is not None else []
    label, command = gate_command(target, tier)
    if label is None:
        return _gate_result("infra", mode, None, tier, f"no gate to run: {command}")
    image = (os.environ.get(RUNNER_IMAGE_ENV) or RUNNER_IMAGE_DEFAULT).strip()
    where = mode
    if mode in ("auto", "container"):
        state = _docker_state(image)
        if state == "ready":
            where = "container"
        elif mode == "auto" and state == "absent":
            where = "host"
        else:
            why = {"absent": "docker is not installed",
                   "unreachable": "the docker daemon did not answer"}.get(
                       state, f"the runner image '{image}' is not present")
            return _gate_result(
                "infra", "container", label, tier,
                f"{why}; refusing to run the gate on the host. Build the "
                "image (bash scripts/container-setup.sh build), or set "
                f"{UPGRADE_VERIFY_ENV}=host where running it bare is safe")
    contracts_var, contracts_path = _contracts_source()
    if contracts_var:  # host or container: a session would refuse it either way
        unusable = _contracts_unusable(contracts_var, contracts_path)
        if unusable:
            return _gate_result(
                "infra", where, label, tier,
                f"{unusable}; a session would refuse the same mount "
                "(scripts/container-setup.sh). Pass a readable contracts tree, "
                "or leave it unset")

    try:
        before = _dirty_state(target)
    except RuntimeError as exc:
        return _gate_result("infra", where, label, tier,
                            f"cannot observe the tree, so a footprint would go unseen ({exc})")
    before_snap = _snapshot(target, sorted(before)) if before else {}
    index_before = _index_state(target)

    nonce = hashlib.sha256(os.urandom(16)).hexdigest()[:16]
    script = timed_gate_script(command, nonce)
    name = None
    if where == "container":
        name = (f"{name_prefix}-{os.getpid()}-"
                f"{int(datetime.now(timezone.utc).timestamp() * 1000)}")
        argv = runner_argv(target, image, name, script, engine)
        cwd = None
        env = None
    else:
        argv = ["bash", "-eo", "pipefail", "-c", script]
        cwd = str(target)
        env = _host_gate_env(target, scratch)
        if engine is not None:
            env["PATH"] = str(Path(engine) / "bin") + os.pathsep + env.get("PATH", "")
        contract_root = Path(engine if engine is not None else target).resolve()
        env[CONTRACT_ENV] = str(contract_root / CONTRACT_REL)
    def settle():
        """Restore the gate's footprint; return its paths. The index first:
        the worktree restore checks tracked paths out FROM the index, so a
        gate that edited-and-staged a file would otherwise have its own
        content checked back out (review r3)."""
        index_touched = []
        index_after = _index_state(target)
        if index_before is not None and (index_after is None
                                         or index_after[0] != index_before[0]):
            Path(index_before[1]).write_bytes(index_before[2])
            index_touched = ["(the git index)"]
        return _restore_footprint(target, before, before_snap) + index_touched

    try:
        # A measurement interrupted mid-run must leave the tree as it found
        # it, like a finished one: the footprint is settled before re-raising.
        proc, out, timed_out, elapsed = _supervise(argv, cwd, env, name, timeout, killers,
                                                   on_interrupt=settle)
    except OSError as exc:
        return _gate_result("infra", where, label, tier,
                            f"could not start the gate ({type(exc).__name__})")
    out, gate_seconds = _split_gate_time(out, nonce)
    failing, failing_fmt = failing_test_ids(out)
    measured = {"output": out, "exit_code": None if timed_out else proc.returncode,
                "timed_out": timed_out, "elapsed_seconds": elapsed,
                "gate_seconds": gate_seconds, "failing_tests": failing,
                "failing_tests_format": failing_fmt}
    try:
        footprint = settle()
    except RuntimeError as exc:
        return _gate_result("infra", where, label, tier,
                            f"cannot observe the tree after the gate ({exc})", _tail(out),
                            **measured)
    if timed_out:
        verdict = ("failed", f"timed out after {timeout}s")
    elif name and proc.returncode == RUNNER_START_FAILED_RC and GATE_SETUP_FAILED_MARK in (out or ""):
        verdict = ("infra", "the gate's session setup failed in the runner (its git identity "
                            "could not be written; see the tail)")
    elif name and proc.returncode == RUNNER_START_FAILED_RC:
        verdict = ("infra", f"the runner could not start (docker exit {RUNNER_START_FAILED_RC})")
    elif name and proc.returncode == RUNNER_KILLED_RC:
        verdict = ("failed", "the gate was " + _killed_hint())
    elif proc.returncode != 0:
        verdict = ("failed", f"exit {proc.returncode}")
    elif footprint:
        verdict = ("failed",
                   "the gate wrote into the tree (restored): " + ", ".join(footprint[:8])
                   + (" …" if len(footprint) > 8 else "")
                   + ". A verify gate is read-only over the tree; its output belongs "
                   "under an ignored path")
    else:
        verdict = ("passed", "exit 0")
    return _gate_result(verdict[0], where, label, tier, verdict[1], _tail(out),
                        footprint=footprint, **measured)


# === THE landing pass in the runner (v0.21.0) ==============================
#
# `phasekit land --in-runner`: the loop's recovery-only pass (MAX_ITERATIONS=0,
# contract fact recovery_only_run) run inside the runner image through THE
# harness above (runner_argv, _supervise) — the declared way for a supervisor
# to land a stranded verdict artifact. foundry-orchestrator's auto-resolver
# composed this `docker run` itself (run_recovery), the last private copy of a
# runner invocation after v0.20.0 moved its verify onto `phasekit verify
# --in-runner` (deferral resolver-recovery-runs-its-own-docker-argv).
#
# REUSE, NOT A SECOND LANDING. The loop's own loop-start recovery does the
# work: land_boundary, verify-gated, with its boundary record, its kill
# recovery and its branch-per-iteration catch-up. This code only composes the
# runner, refuses what would race it, and reports what happened — from the
# loop's witness lines (PHASEKIT_LAND_NONCE, run-until-done.sh land_witness)
# and git's own before/after.
#
# IT WRITES, and what it may change is declared (LAND_MAY_CHANGE): commits on
# the project's branches (the work branch and its target, the loop's own
# landing), which branch HEAD names (the loop's rest), the loop's records
# under artifacts/, docs/LEARNINGS.md + docs/LEARNINGS-ARCHIVE.md (the
# rotation at a landing, v0.19.5) and git's own files. Any other path whose
# bytes differ after the run from before it is named in `unexpected_changes`.
# It never runs a model: MAX_ITERATIONS=0 shuts the loop, no claude config
# volume is mounted (no login), and `claude` on PATH is a stub that refuses.

LAND_RUNNER_NAME = "phasekit-land-runner"
LAND_TIMEOUT_DEFAULT = 1800
LAND_NONCE_ENV = "PHASEKIT_LAND_NONCE"
LAND_MAY_CHANGE = ("artifacts/", "docs/LEARNINGS.md", "docs/LEARNINGS-ARCHIVE.md")
LAND_STRANDED = ("artifacts/phase-approval.json", "artifacts/project-complete.json")
LAND_BLOCKED = "artifacts/phase-blocked.json"
LAND_NO_MODEL_MARK = "phasekit land: refused a model call"
LAND_NO_MODEL_RC = 97
LAND_LOCK_NAME = "phasekit-land.lock"
# the tokens; the ssh-agent socket crosses by forward_ssh (both only with AUTO_PUSH=1)
LAND_PUSH_SECRETS = tuple(n for n in LAUNCH.PUSH_CREDENTIAL_NAMES if n != "SSH_AUTH_SOCK")
LAND_COMMITS_MAX = 50
LAND_STATUSES = ("landed", "nothing", "refused", "failed", "not-run")
# git's in-progress markers: a landing never runs over a half-done operation
LAND_GIT_BUSY = ("index.lock", "HEAD.lock", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD",
                 "rebase-merge", "rebase-apply", "BISECT_LOG")


def _land_result(status, detail, **extra):
    out = {"status": status, "detail": detail, "exit_code": None, "timed_out": False,
           "elapsed_seconds": None, "recovery": {"open": None, "from_step": None,
                                                  "walk_rc": None},
           "commits": [], "head_before": None, "head_after": None,
           "branch_before": None, "branch_after": None, "stranded_before": [],
           "stranded_after": [], "blocked": False, "unexpected_changes": [],
           "push_requested": False, "running_containers": [], "tail": "", "output": ""}
    out.update(extra)
    return out


def _git_text(target, *args, timeout=120):
    """stdout of `git -C TARGET ARGS` (stripped), or None on any failure."""
    try:
        r = subprocess.run(["git", "-C", str(target), *args], capture_output=True, text=True,
                           timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def _land_refs(target):
    """{refname: sha} of every local branch, HEAD's sha, HEAD's branch."""
    refs = {}
    for line in (_git_text(target, "for-each-ref", "--format=%(objectname) %(refname)",
                           "refs/heads") or "").splitlines():
        sha, _, ref = line.partition(" ")
        if ref:
            refs[ref] = sha
    head = _git_text(target, "rev-parse", "-q", "--verify", "HEAD^{commit}")
    branch = _git_text(target, "symbolic-ref", "-q", "--short", "HEAD")
    return refs, head or None, branch or None


def _land_stranded(target):
    """The verdict artifacts that never landed — the loop's own signature
    (artifact_never_landed): on disk, and not clean in git status."""
    out = []
    for rel in LAND_STRANDED:
        if not (Path(target) / rel).is_file():
            continue
        state = _git_text(target, "status", "--porcelain", "--ignored=matching", "--", rel)
        if state is None:  # git could not answer: never read as landed (review m9)
            out.append(f"{rel} (git status failed)")
        elif state:
            out.append(rel)
    return out


def _land_digest(f):
    """Content + executable bit (a file), the target (a link), or absent —
    comparable with _land_blob_digest (git keeps no other mode bits)."""
    f = Path(f)
    if f.is_symlink():
        return "link:" + os.readlink(f)
    if f.is_file():
        return (hashlib.sha256(f.read_bytes()).hexdigest()
                + (":x" if os.access(f, os.X_OK) else ":-"))
    return "absent"


def _land_blob_digest(target, commit, rel):
    if not commit:
        return "absent"
    tree = _git_text(target, "ls-tree", "-z", commit, "--", rel)
    if not tree:
        return "absent"
    mode = tree.split(" ", 1)[0]
    try:
        blob = subprocess.run(["git", "-C", str(target), "cat-file", "blob",
                               f"{commit}:{rel}"], capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired):
        return "unreadable"
    if blob.returncode != 0:
        return "unreadable"
    if mode == "120000":
        return "link:" + os.fsdecode(blob.stdout)
    return hashlib.sha256(blob.stdout).hexdigest() + (":x" if mode == "100755" else ":-")


def _land_dirty_paths(target):
    """Every path not clean in git status (untracked one by one, ignored
    excluded) with renames split into their two paths, so a staged rename's
    source is snapshotted as absent (review m4). Raises RuntimeError."""
    try:
        r = subprocess.run(["git", "-C", str(target), "status", "--porcelain=v1", "-z",
                            "--untracked-files=all", "--no-renames"],
                           capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"git status: {type(exc).__name__}") from exc
    if r.returncode != 0:
        raise RuntimeError(f"git status: exit {r.returncode}")
    return [os.fsdecode(e[3:]) for e in r.stdout.split(b"\0") if len(e) >= 4]


def _land_snapshot(target):
    return {rel: _land_digest(Path(target) / rel) for rel in _land_dirty_paths(target)}


def _land_may_change(rel):
    return any(rel == p or (p.endswith("/") and rel.startswith(p)) for p in LAND_MAY_CHANGE)


def _land_unexpected(target, before, head_before, head_after):
    """Paths outside LAND_MAY_CHANGE whose bytes differ after the run from
    before it. BEFORE = {path: _land_digest} of every path dirty at the start
    (a clean path's start bytes are HEAD_BEFORE's blob)."""
    try:
        after = _land_dirty_paths(target)
    except RuntimeError:
        return ["(the tree's status could not be read after the run)"]
    candidates = set(before) | set(after)
    if head_before and head_after and head_before != head_after:
        diff = _git_text(target, "diff", "--name-only", "-z", "--no-renames", head_before,
                         head_after)
        candidates |= {p for p in (diff or "").split("\0") if p}
    out = []
    for rel in sorted(candidates):
        if _land_may_change(rel):
            continue
        start = before[rel] if rel in before else _land_blob_digest(target, head_before, rel)
        if start != _land_digest(Path(target) / rel):
            out.append(rel)
    return out


def _land_new_commits(target, refs_before, refs_after):
    """Commits the run created: reachable from a branch now, from none before."""
    after = sorted(set(refs_after.values()) - set(refs_before.values()))
    if not after:
        return []
    listed = _git_text(target, "rev-list", "--reverse", *after, "--not",
                       *sorted(set(refs_before.values())), "--")
    return [c for c in (listed or "").split() if c]


def _containers_mounting(target):
    """Names of the running containers that bind-mount TARGET or a path in
    it — a session (or any runner) working on this tree — or None when
    docker cannot say."""
    target = Path(target).resolve()
    try:
        ps = subprocess.run(["docker", "ps", "-q", "--no-trunc"], capture_output=True,
                            text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if ps.returncode != 0:
        return None
    ids = ps.stdout.split()
    if not ids:
        return []
    try:
        insp = subprocess.run(["docker", "inspect", "--format",
                               "{{.Name}}{{range .Mounts}}\t{{.Type}}|{{.RW}}|{{.Source}}{{end}}",
                               *ids],
                              capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired):
        return None
    # one container may exit between ps and inspect (rc 1, the rest printed)
    if insp.returncode != 0 and not insp.stdout.strip():
        return None
    names = []
    for line in insp.stdout.splitlines():
        name, *mounts = line.split("\t")
        for mount in mounts:
            kind, _, rest = mount.partition("|")
            rw, _, src = rest.partition("|")
            # Only a bind mount names a host path; a tmpfs or volume has none
            # (an empty Source would resolve to the CLI's cwd — review m2).
            if kind != "bind" or not src.strip():
                continue
            try:
                path = Path(src).resolve()
            except (OSError, RuntimeError):
                continue
            # the tree, a path in it, or a WRITABLE parent of it (review m3)
            if path == target or target in path.parents or (
                    rw == "true" and path in target.parents):
                names.append(name.lstrip("/"))
                break
    return names


def _land_git_busy(target):
    """git's own files saying a writer is (or was) mid-operation, or []."""
    gitdir = _git_text(target, "rev-parse", "--absolute-git-dir")
    if not gitdir:
        return ["(not a git work tree)"]
    return [name for name in LAND_GIT_BUSY if os.path.lexists(os.path.join(gitdir, name))]


@contextlib.contextmanager
def _land_lock(target):
    """One landing per tree: a non-blocking flock in the git dir. Yields
    False when another `phasekit land` holds it."""
    import fcntl
    common = _git_text(target, "rev-parse", "--git-common-dir")
    path = Path(target) / common / LAND_LOCK_NAME if common else None
    if path is None:
        yield False
        return
    fd = os.open(str(path), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True
    finally:
        os.close(fd)


def land_witness_supported(loop_path):
    """Does this copy of the loop print the landing witness (v0.21.0+)?"""
    try:
        return LAND_NONCE_ENV in Path(loop_path).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False


def land_script(loop_in_container):
    """The runner's command: `claude` on PATH refuses (the landing pass never
    runs a model), then the loop's recovery-only pass."""
    stub = f'#!/bin/sh\\necho "{LAND_NO_MODEL_MARK} (claude $*)" >&2\\nexit {LAND_NO_MODEL_RC}\\n'
    return ('__pk_nomodel="$(mktemp -d)" '
            f"&& printf '%b' {shlex.quote(stub)} > \"$__pk_nomodel/claude\" "
            '&& chmod +x "$__pk_nomodel/claude" '
            f'|| {{ echo "{GATE_SETUP_FAILED_MARK} (could not place the no-model stub)" >&2; '
            f"exit {RUNNER_START_FAILED_RC}; }}\n"
            'export PATH="$__pk_nomodel:$PATH"\n'
            f"exec bash {loop_in_container}")


_LAND_WITNESS_RE = (r"^phasekit-land {nonce} (none|complete|open (-?\d+)|walked (-?\d+))"
                    r"[ \t]*$\n?")


def _split_land_witness(out, nonce):
    """(output without the witness lines, {open, from_step, walk_rc})."""
    pat = re.compile(_LAND_WITNESS_RE.format(nonce=re.escape(nonce)), re.MULTILINE)
    rec = {"open": None, "from_step": None, "walk_rc": None, "complete": False,
           "coherent": True}
    seq = []
    for m in pat.finditer(out or ""):
        word = m.group(1).split()[0]
        seq.append(word)
        if word == "none":
            rec["open"] = False
        elif word == "complete":
            rec["complete"] = True
        elif word == "open":
            rec["open"], rec["from_step"] = True, int(m.group(2))
        else:
            rec["walk_rc"] = int(m.group(3))
    # The loop prints exactly: none | open, walked[, complete]. Anything else
    # did not come from one loop run, and fails closed (review MAJOR 1).
    rec["coherent"] = seq in ([], ["none"], ["open"], ["open", "walked"],
                              ["open", "walked", "complete"])
    return pat.sub("", out or ""), rec


def land_verdict(rc, timed_out, interrupted, out, rec, stranded_after, timeout):
    """(status, detail) for one landing pass."""
    mid = ("the runner was removed mid-run; the loop's boundary record lets the next "
           "loop start, or another `phasekit land --in-runner`, continue the landing")
    if interrupted:
        return "failed", f"interrupted (SIGINT/SIGTERM): {mid}"
    if timed_out:
        return "failed", f"timed out after {timeout}s: {mid}"
    if rc == RUNNER_START_FAILED_RC and GATE_SETUP_FAILED_MARK in (out or ""):
        return "not-run", "the runner's session setup failed (see the tail)"
    if rc == RUNNER_START_FAILED_RC:
        return "not-run", f"the runner could not start (docker exit {RUNNER_START_FAILED_RC})"
    if rc == RUNNER_KILLED_RC:
        return "failed", f"the runner was {_killed_hint()}: {mid}"
    if LAND_NO_MODEL_MARK in (out or ""):
        return "failed", ("the loop tried to start a model, which the landing pass refuses "
                          "(see the tail); nothing a model would have done happened")
    still = ", ".join(stranded_after)
    if not rec.get("coherent", True):
        return "failed", ("the loop's witness lines are not one run's (repeated or out of "
                          "order) — refusing to read them; see the tail")
    if rec["open"] is None:
        return "failed", (f"the loop exited {rc} before its recovery decided anything (a "
                          "branch-per-iteration refusal, a missing tool — see the tail)")
    if rec["open"] is False:
        if rc == 3 and not stranded_after:
            return "nothing", "no boundary was open: nothing to land"
        return "failed", (f"no boundary was open, yet the loop exited {rc}"
                          + (f" and {still} never landed" if still else ""))
    if rec["walk_rc"] is None:
        return "failed", f"the landing stopped mid-walk (loop exit {rc}); {mid}"
    if rec.get("complete") and rc == 0 and not stranded_after:
        # finish_complete exits 0 whatever the walk's rc (v0.14.9): the
        # completion is committed and the iteration is terminal (review m8)
        if rec["walk_rc"] == 2:
            return "nothing", "the completion had already landed; the iteration is complete"
        return "landed", "the completion landed (verify-gated); the iteration is complete"
    if rec["walk_rc"] in (0, 2) and rc in (0, 3) and not stranded_after:
        if rec["walk_rc"] == 0:
            return "landed", "the open boundary landed (verify-gated) and the tree rested"
        return "nothing", "the open boundary was proven and rested; nothing new to commit"
    return "failed", (f"the landing did not finish (walk rc {rec['walk_rc']}, loop exit {rc})"
                      + (f"; {still} never landed" if still else "")
                      + " — the refusing gate wrote its own record (see the tail)")


def run_project_land(target, *, engine=None, timeout=LAND_TIMEOUT_DEFAULT, killers=None,
                     push=False, squash_target=None, work_branch=None):
    """The loop's recovery-only pass for TARGET in the runner image. ENGINE is
    a pinned project's engine directory (None = vendored: the project's own
    loop). Never raises. Returns _land_result's shape; status is one of
    LAND_STATUSES."""
    try:
        return _project_land(target, engine, timeout, killers, push, squash_target,
                             work_branch)
    except UpgradeInterrupted:
        # only before the runner started: _run_land answers for itself after
        return _land_result("not-run", "interrupted (SIGINT/SIGTERM) before the runner started; "
                                       "nothing ran", push_requested=push)
    except (OSError, RuntimeError) as exc:
        return _land_result("not-run", f"the landing pass could not be set up "
                                       f"({type(exc).__name__}: {exc}); nothing ran",
                            push_requested=push)


def _project_land(target, engine, timeout, killers, push, squash_target, work_branch):
    target = Path(target).resolve()
    killers = killers if killers is not None else []
    loop_host = (Path(engine) if engine is not None else target) / "scripts" / "run-until-done.sh"
    if not loop_host.is_file():
        return _land_result("refused", f"no loop at {loop_host}")
    if not land_witness_supported(loop_host):
        return _land_result("refused", (
            f"this loop ({loop_host}) predates the landing witness (phasekit v0.21.0), so what "
            "it landed could not be reported; bump the pin (phasekit upgrade)"))
    image = (os.environ.get(RUNNER_IMAGE_ENV) or RUNNER_IMAGE_DEFAULT).strip()
    state = _docker_state(image)
    if state != "ready":
        why = {"absent": "docker is not installed",
               "unreachable": "the docker daemon did not answer"}.get(
                   state, f"the runner image '{image}' is not present")
        return _land_result("not-run", f"{why}; the landing pass never runs on the host")
    contracts_var, contracts_path = _contracts_source()
    if contracts_var:
        unusable = _contracts_unusable(contracts_var, contracts_path)
        if unusable:
            return _land_result("not-run", f"{unusable}; a session would refuse the same mount")
    busy = _land_git_busy(target)
    if busy:
        return _land_result("refused", (
            "git says a writer is (or was) mid-operation in this tree: " + ", ".join(busy)
            + " in the git dir. The landing never removes a lock it did not take — finish or "
            "remove it, then run again"))
    with _land_lock(target) as held:
        if not held:
            return _land_result("refused", "another `phasekit land` is running on this tree")
        running = _containers_mounting(target)
        if running is None:
            return _land_result("not-run", ("docker could not list the running containers, so "
                                            "a session on this tree could not be ruled out"))
        if running:
            return _land_result("refused", (
                "a container is working on this tree (" + ", ".join(running) + "): a session's "
                "own loop lands its verdicts — run again once it has ended"),
                running_containers=running)
        return _run_land(target, engine, image, timeout, killers, push, squash_target,
                         work_branch)


def _run_land(target, engine, image, timeout, killers, push, squash_target, work_branch):
    refs_before, head_before, branch_before = _land_refs(target)
    stranded_before = _land_stranded(target)
    try:
        before = _land_snapshot(target)
    except (RuntimeError, OSError) as exc:
        return _land_result("not-run", f"cannot observe the tree, so a change would go unseen "
                                       f"({exc})")
    blocked_before = _land_digest(target / LAND_BLOCKED)
    nonce = hashlib.sha256(os.urandom(16)).hexdigest()[:16]
    env = [("MAX_ITERATIONS", "0"), ("PHASEKIT_NO_UPDATE_CHECK", "1"), (LAND_NONCE_ENV, nonce)]
    if engine is not None:
        env.append(("PHASEKIT_PROJECT_DIR", "/workspace"))
    if squash_target:
        env.append(("PHASEKIT_SQUASH_TARGET", squash_target))
    if work_branch:
        env.append(("PHASEKIT_WORK_BRANCH", work_branch))
    env.append(("AUTO_PUSH", "1" if push else "0"))
    loop = (f"{ENGINE_CONTAINER_DIR}/scripts/run-until-done.sh" if engine is not None
            else "scripts/run-until-done.sh")
    name = f"{LAND_RUNNER_NAME}-{os.getpid()}-{int(datetime.now(timezone.utc).timestamp() * 1000)}"
    argv = runner_argv(target, image, name, land_script(loop), engine, env=env,
                       names=LAND_PUSH_SECRETS if push else (), forward_ssh=push)
    interrupted = False
    proc, out, timed_out, elapsed = None, "", False, None
    try:
        proc, out, timed_out, elapsed = _supervise(argv, None, None, name, timeout, killers)
    except OSError as exc:
        return _land_result("not-run", f"could not start the runner ({type(exc).__name__})",
                            push_requested=push)
    except UpgradeInterrupted:
        interrupted = True
    rc = None if (timed_out or interrupted or proc is None) else proc.returncode
    out, rec = _split_land_witness(out, nonce)
    released = []
    if timed_out or interrupted:
        released = _land_release_own_lock(target)

    def observe():
        refs_after, head_after, branch_after = _land_refs(target)
        try:
            stranded_after = _land_stranded(target)
            blocked_after = _land_digest(target / LAND_BLOCKED)
        except OSError as exc:
            stranded_after, blocked_after = [f"(unreadable: {type(exc).__name__})"], "absent"
        return dict(
            commits=_land_new_commits(target, refs_before, refs_after)[:LAND_COMMITS_MAX],
            head_after=head_after, branch_after=branch_after, stranded_after=stranded_after,
            blocked=blocked_after != "absent" and blocked_after != blocked_before,
            unexpected_changes=_land_unexpected(target, before, head_before, head_after))
    # A signal after the runner ended must not lose the report of a landing
    # that happened: the handler raises once, then ignores (review m5).
    try:
        seen = observe()
    except UpgradeInterrupted:
        interrupted = True
        seen = observe()
    status, detail = land_verdict(rc, timed_out, interrupted, out, rec, seen["stranded_after"],
                                  timeout)
    if released:
        detail += ("; removed " + ", ".join(released) + " that this run's own killed loop left "
                   "(it was absent at the start and no container works on the tree)")
    return _land_result(
        status, detail, exit_code=rc, timed_out=timed_out, elapsed_seconds=elapsed,
        recovery=rec, head_before=head_before, branch_before=branch_before,
        stranded_before=stranded_before, push_requested=push, tail=_tail(out), output=out,
        interrupted=interrupted, **seen)


def _land_release_own_lock(target):
    """After this run's runner was killed: git's index.lock, absent at the start
    (a busy tree is refused), can only be its own loop's — unless another
    container now works on the tree. Removed so the next landing can continue
    (review m6); otherwise left and named by the next refusal."""
    gitdir = _git_text(target, "rev-parse", "--absolute-git-dir")
    if not gitdir:
        return []
    lock = Path(gitdir) / "index.lock"
    if not lock.exists() or _containers_mounting(target) != []:
        return []
    try:
        lock.unlink()
    except OSError:
        return []
    return [".git/index.lock"]


def _dirty_state(target):
    """{path: digest} for every path git reports as not clean, ignored paths
    excluded; {} for a clean tree or a directory that is not a git work tree.
    Raises RuntimeError when git cannot answer for a work tree — a silent {}
    would make footprint detection vacuous."""
    if not (Path(target) / ".git").exists():
        return {}
    try:
        r = subprocess.run(["git", "-C", str(target), "status", "--porcelain=v1", "-z",
                            "--untracked-files=all"], capture_output=True, timeout=120)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(f"git status: {type(exc).__name__}") from exc
    if r.returncode != 0:
        err = os.fsdecode(r.stderr).strip().splitlines()
        raise RuntimeError(f"git status: {err[0] if err else 'exit ' + str(r.returncode)}")
    out = {}
    fields = r.stdout.split(b"\0")
    i = 0
    while i < len(fields):
        entry = fields[i]
        i += 1
        if len(entry) < 4:
            continue
        if entry[:1] in (b"R", b"C"):
            i += 1  # the rename source follows as its own field
        rel = os.fsdecode(entry[3:])
        out[rel] = _digest(Path(target) / rel)
    return out


def _index_state(target):
    """(staged-entries digest, index path, index bytes), or None outside git.
    A gate that runs `git add` changes no worktree digest; this catches it."""
    if not (Path(target) / ".git").exists():
        return None
    ls = subprocess.run(["git", "-C", str(target), "ls-files", "-s", "-z"],
                        capture_output=True)
    where = subprocess.run(["git", "-C", str(target), "rev-parse", "--git-path", "index"],
                           capture_output=True, text=True)
    if ls.returncode != 0 or where.returncode != 0:
        return None
    index = Path(where.stdout.strip())
    if not index.is_absolute():
        index = Path(target) / index
    try:
        data = index.read_bytes()
    except OSError:
        return None
    return hashlib.sha256(ls.stdout).hexdigest(), str(index), data


def _state_digest(target, rel):
    return _digest(Path(target) / rel)


def _digest(f):
    if f.is_symlink():
        return "link:" + os.readlink(f)
    if f.is_file():
        return (hashlib.sha256(f.read_bytes()).hexdigest()
                + f":{stat.S_IMODE(f.stat().st_mode):o}")
    return "absent"


def _restore_footprint(target, before, before_snap):
    """Undo everything the gate changed; return the paths it touched."""
    after = _dirty_state(target)
    touched = sorted(p for p in set(before) | set(after)
                     if before.get(p) != after.get(p))
    for rel in touched:
        if rel in before_snap:
            _restore(target, {rel: before_snap[rel]})
            continue
        # clean before the gate: back to the index (tracked) or gone (untracked)
        tracked = subprocess.run(["git", "-C", str(target), "ls-files", "--error-unmatch",
                                  "--", rel], capture_output=True).returncode == 0
        if tracked:
            subprocess.run(["git", "-C", str(target), "checkout", "--", rel],
                           capture_output=True)
        else:
            f = Path(target) / rel
            if f.is_symlink() or f.is_file():
                f.unlink()
            _prune_empty_parents(target, f.parent)
    return touched


def _prune_empty_parents(target, d):
    target = Path(target).resolve()
    d = Path(d)
    while d != target and target in d.parents:
        try:
            d.rmdir()
        except OSError:
            return
        d = d.parent


def _snapshot(target, paths):
    """The exact current state of each path: file bytes + mode, link, or absent."""
    snap = {}
    for rel in paths:
        f = Path(target) / rel
        if f.is_symlink():
            snap[rel] = ("link", os.readlink(f))
        elif f.is_file():
            snap[rel] = ("file", f.read_bytes(), stat.S_IMODE(f.stat().st_mode))
        else:
            snap[rel] = ("absent",)
    return snap


def _restore(target, snap):
    for rel, rec in snap.items():
        f = Path(target) / rel
        if rec[0] == "absent":
            if f.is_symlink() or f.exists():
                f.unlink()
                _prune_empty_parents(target, f.parent)
        elif rec[0] == "link":
            if f.is_symlink() or f.exists():
                f.unlink()
            f.parent.mkdir(parents=True, exist_ok=True)
            os.symlink(rec[1], f)
        else:
            f.parent.mkdir(parents=True, exist_ok=True)
            tmp = f.with_name(f.name + ".pk-restore")
            tmp.write_bytes(rec[1])
            os.chmod(tmp, rec[2])
            os.replace(tmp, f)


def _pending_dir(target):
    base = os.environ.get("XDG_STATE_HOME") or os.path.join(
        os.path.expanduser("~"), ".local", "state")
    key = hashlib.sha256(str(Path(target).resolve()).encode()).hexdigest()[:16]
    return Path(base) / "phasekit" / "upgrade-pending" / key
