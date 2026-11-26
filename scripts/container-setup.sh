#!/usr/bin/env bash
set -euo pipefail
# PHASEKIT_TRACE=1 turns on bash xtrace so every wrapper command is visible.
# Forwarded into the container so the in-container scripts also trace.
[[ "${PHASEKIT_TRACE:-}" == "1" ]] && set -x

# Container setup script for scaffold unattended execution.
#
# Builds from .devcontainer/ using Anthropic's reference devcontainer
# with scaffold-specific additions (Python, pyyaml, entrypoint wrapper).
#
# The container includes a firewall (init-firewall.sh) that restricts
# outbound network access to whitelisted domains only. The firewall is
# best-effort network hygiene, not a hard security boundary.
#
# Usage:
#   bash scripts/container-setup.sh [build|setup|run|shell]
#
# Commands:
#   build   Build the container image (default)
#   setup   Build and open an interactive shell for claude login (no API key required)
#   run     Build and run the phase loop
#   shell   Build and open an interactive shell
#
# Authentication (pick one):
#   Option A — API key (pay-per-token):
#     ANTHROPIC_API_KEY   Set this env var before running 'run' or 'shell'
#
#   Option B — Claude Code subscription (flat-rate):
#     1. Run 'setup' and execute 'claude login' inside the container
#     2. Run 'run' or 'shell' without ANTHROPIC_API_KEY
#     Credentials persist in a named Docker volume between runs.
#
# Environment:
#   ANTHROPIC_API_KEY   Optional — API key for pay-per-token auth
#   MAX_ITERATIONS      Phase loop iteration limit (default: run-until-done.sh's
#                       — 50 standard, 2 light; forwarded only when set)
#   PHASEKIT_ITERATION_MODE  "light" = reduced-ceremony loop for small triaged
#                       tasks (v0.6.0; see docs/EXECUTION_MODES.md)
#   PHASEKIT_SESSION_DEADLINE  Epoch seconds of the supervisor's hard kill;
#                       enables deadline-aware iteration pacing (v0.6.1)
#   PHASEKIT_CONTRACTS_MOUNT  HOST path to a provider's contracts tree
#                       (index.json + one directory per dependency slug).
#                       Bind-mounted read-only at /contracts and announced to
#                       the in-container tooling via PHASEKIT_CONTRACTS_DIR.
#                       Optional: unset means "no provider", which is the
#                       normal standalone case and changes nothing (v0.7.0;
#                       see docs/CONTRACTS.md)
#   IMAGE_NAME          Docker image name (default: scaffold-runner)
#   CLAUDE_VOLUME       Named volume for ~/.claude credentials (default: scaffold-claude-config)
#   GIT_USER_NAME       Git author name (default: Scaffold Runner)
#   GIT_USER_EMAIL      Git author email (default: scaffold-runner@localhost)
#   SKIP_PLAYWRIGHT_MCP Set to 1 to skip Playwright MCP injection (default: inject)
#   PLAYWRIGHT_MCP_VERSION  Override @playwright/mcp version for builds (default: in Dockerfile)
#
# Rootless Docker support:
#   PHASEKIT_ROOTLESS_DOCKER  Set to 1 to run the container as UID 0 (container
#                             root). Under rootless Docker this maps back to the
#                             unprivileged host user, so files written to the
#                             bind-mounted /workspace are owned by that host user
#                             instead of an unmapped subordinate UID. Fixes
#                             "Permission denied" on /workspace under rootless.
#   PHASEKIT_CONTAINER_USER   Lower-level override for the container user passed
#                             to `docker run --user`. Accepts "root" or a raw
#                             "uid:gid" (e.g. "1001:1001"). Takes precedence over
#                             PHASEKIT_ROOTLESS_DOCKER. Default: unset (image's
#                             built-in non-root `node` user, UID 1000).
#
# Session bounds (v0.21.2):
#   PHASEKIT_SESSION_MEMORY      The session container's --memory, and its
#                                --memory-swap (no swap past it). A docker size
#                                from 6m (10g, 1.5g, 512m). Default: 10g.
#   PHASEKIT_SESSION_PIDS_LIMIT  The session container's --pids-limit, an integer
#                                from 1 to 999999999. Default: 8192.
#   A malformed value falls back to the default with one stderr line, never to
#   unbounded.

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# v0.19.0: the engine (this checkout) vs the project. A vendored project runs
# its own copy of this script from its own tree: one directory, nothing below
# changes. A pinned project (.phasekit-version, no vendored loop) runs the
# engine's copy with PHASEKIT_PROJECT_DIR naming the project (the CLI's
# `phasekit run` sets it): the project is mounted at /workspace, the engine
# READ-ONLY at /opt/phasekit, the image is never rebuilt per dispatch, and the
# session gets its own Claude config root (see project_config_mounts).
ENGINE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
if [[ -n "${PHASEKIT_PROJECT_DIR:-}" ]]; then
  ROOT_DIR="$(cd "$PHASEKIT_PROJECT_DIR" 2>/dev/null && pwd)" || {
    echo "Error: PHASEKIT_PROJECT_DIR='$PHASEKIT_PROJECT_DIR' is not a directory." >&2
    exit 1
  }
else
  ROOT_DIR="$ENGINE_DIR"
fi
PINNED=0
if [[ "$ROOT_DIR" != "$ENGINE_DIR" ]]; then PINNED=1; fi
ENGINE_CONTAINER_DIR="/opt/phasekit"

# v0.21.2: the session container is bounded, as every runner container has been
# since v0.21.1 (enrich-project.py runner_bounds). Before this the session ran
# unbounded: on 2026-10-28 a test run inside one took about 25 GB plus all host
# swap, and the host OOM killer took the operator's own processes first. The
# swap bound equals the memory bound, so a session never spills into host swap.
# A bad value falls back to the default, never to unbounded: docker reads a pid
# limit of 0 (or -1) as UNLIMITED, the worst failure because it looks contained,
# and a memory size it truncates to 0 bytes (0.5, 0.9b) as no bound at all.
# Memory is therefore judged in BYTES the way docker computes them (number x
# unit, truncated) and must lie in [6 MiB, 2^62): 6 MiB is docker's own
# minimum. The pid limit is judged as a digit STRING (at most 9 significant
# digits) so bash arithmetic, which wraps silently at 64 bits, never sees a
# value that could wrap to 0 or below.
# v0.22.0: the session's bounds come from the ONE launcher module
# (scripts/phasekit-launch.py, the `session` role) every phasekit container
# shares, so there is one validator and one set of defaults. If the module
# cannot answer, the session does not start: an unbounded session is the
# 2026-10-28 host OOM, and a second copy of the defaults here is the drift
# that left it unbounded.
LAUNCH_PY="$SCRIPT_DIR/phasekit-launch.py"
SESSION_KILLED_RC=137  # 128 + SIGKILL: a supervisor's docker kill, or the memory bound
session_bounds() {
  local out=""
  out="$("${PHASEKIT_PYTHON:-python3}" "$LAUNCH_PY" bounds --role session)" || out=""
  read -r SESSION_MEMORY SESSION_PIDS_LIMIT <<< "$out" || true
  # Checked here too: a wrapper or shim answering `0 0` (docker: unbounded)
  # or a line of its own noise must be refused, not passed to docker.
  if ! [[ "${SESSION_MEMORY:-}" =~ ^[0-9]+(\.[0-9]+)?[bkmgtpBKMGTP]?[bB]?$ && "$SESSION_MEMORY" =~ [1-9] \
          && "${SESSION_PIDS_LIMIT:-}" =~ ^[1-9][0-9]{0,8}$ ]]; then
    echo "phasekit: could not read the session's bounds from $LAUNCH_PY; refusing to start an unbounded session" >&2
    exit 1
  fi
}

IMAGE_NAME="${IMAGE_NAME:-scaffold-runner}"
CLAUDE_VOLUME="${CLAUDE_VOLUME:-scaffold-claude-config}"
COMMAND="${1:-build}"

# Container-side mount point for cross-project contracts (v0.7.0). Fixed, not
# configurable: the in-container tooling learns the path from the
# PHASEKIT_CONTRACTS_DIR env var we set alongside the mount, so there is one
# way to name it. Must match DEFAULT_MOUNT_DIR in scripts/phasekit-contracts.py.
CONTRACTS_CONTAINER_DIR="/contracts"

# Per-project session directory (v0.18.8; auto-memory alone since v0.18.7).
# Every project is mounted at /workspace and every session shares one config
# volume, so Claude Code's per-directory state — <config>/projects/-workspace/:
# the session transcripts (<id>.jsonl), each session's own files, and the
# auto-memory (memory/) — was ONE directory for every project. Transcripts
# were the dangerous half: `claude -c` resumes "the most recent conversation
# in this directory", so one project's later turn could resume ANOTHER
# project's conversation (2026-10-06: 15 of 585 attributable transcripts held
# two projects' turns, interleaved by concurrent sessions appending to one
# file). The loop now resumes by explicit id (scripts/run-phase.sh); this is
# the storage half: each session gets its own directory of the same volume
# MOUNTED over that whole path (docker's volume-subpath, Docker >= 26 /
# API 1.45): project-sessions/<key>, where <key> is this checkout's directory
# name. /workspace, the volume and CLAUDE_CONFIG_DIR are unchanged, and a host
# session never runs this script.
#
# Nothing is moved or deleted. The shared directory stays where it is, as the
# legacy copy (its transcripts are never resumed again — the loop resumes by
# id, and a project's id names a conversation in its own directory). A
# project's own directory is created the first time it runs, atomically (a
# killed seed leaves no half directory), with its memory/ CARRIED OVER: a copy
# of v0.18.7's project-memory/<key> when the project has one, else of the
# shared memory. project-memory/<key> stays in place too. Own directory or
# none, never another project's: when it cannot be prepared, or docker is too
# old for a subpath, the session gets an empty throwaway directory (tmpfs:
# transcripts and memory last the container's life — the loop's later turns
# still resume within it, and the next run starts fresh) and a warning. The
# key is the directory NAME, so two checkouts with one name share a directory
# (the fleet keeps one checkout per project under one directory).
CLAUDE_CONFIG_CONTAINER_DIR="/home/node/.claude"
CLAUDE_PROJECT_CONTAINER_DIR="$CLAUDE_CONFIG_CONTAINER_DIR/projects/-workspace"
PROJECT_SESSIONS_SUBDIR="project-sessions"
# v0.18.7's per-project memory: read once, to carry a project's memory over.
PROJECT_MEMORY_SUBDIR="project-memory"
PROJECT_SESSIONS_MIN_API="1.45"
# Run by `sh` in a throwaway container: $1 = the key, $2 = where the config
# volume is mounted. Prints `seeded:<project-memory|shared|none>` (where the
# memory came from) or `exists`.
PROJECT_SESSIONS_SEED_SH='set -eu
key=$1; vol=$2
shared="$vol/projects/-workspace"
v187="$vol/'"$PROJECT_MEMORY_SUBDIR"'/$key"
base="$vol/'"$PROJECT_SESSIONS_SUBDIR"'"
dst="$base/$key"
# The mountpoint must exist before docker mounts over it: docker would create
# it as the daemon user, and a non-root session could then not write beside it.
mkdir -p "$shared" "$base"
if [ -d "$dst" ]; then
  echo exists
else
  work="$base/.seed/$key"
  mkdir -p "$work"
  # A killed seed leaves its directory here: cleared once it is an hour old,
  # never while another run may still be filling it.
  find "$work" -mindepth 1 -maxdepth 1 -mmin +60 -exec rm -rf {} +
  tmp=$(mktemp -d "$work/XXXXXX")
  mkdir "$tmp/memory"
  from=none
  if [ -d "$v187" ]; then
    cp -R "$v187/." "$tmp/memory/"
    from=project-memory
  elif [ -d "$shared/memory" ]; then
    cp -R "$shared/memory/." "$tmp/memory/"
    from=shared
  fi
  chmod 755 "$tmp" "$tmp/memory"
  if mv -T "$tmp" "$dst" 2>/dev/null; then
    echo "seeded:$from"
  else
    rm -rf "$tmp"
    [ -d "$dst" ]
    echo exists
  fi
  rmdir "$work" "$base/.seed" 2>/dev/null || true
fi'
PROJECT_SESSIONS_ARGS=()

# A Claude config root per project (v0.19.0, pinned projects only; closes
# v0.18.8's known limit). v0.18.8 still mounted the WHOLE config volume at
# /home/node/.claude, so a session running shell commands could read every
# other project's transcripts, memory, history, shell snapshots and caches.
# A pinned session instead gets, of that volume, exactly:
#   * project-config/<key>        mounted AS /home/node/.claude (its own
#                                 settings, .claude.json, history, caches);
#   * project-sessions/<key>      over projects/-workspace, as v0.18.8 — the
#                                 transcripts and memory carried over, nothing
#                                 moved or deleted;
#   * .credentials.json           the SHARED login, one file, mounted over the
#                                 root's placeholder. Read-write on purpose: a
#                                 session that refreshes an expired token writes
#                                 the new pair back for everyone (Claude Code
#                                 renames its staging file over the target;
#                                 over a mount point that is EBUSY, and its
#                                 writer then writes in place — probed). A
#                                 read-only or copied login would strand the
#                                 rotated refresh token in one session and log
#                                 the whole fleet out.
# Nothing else of the volume is visible. A fresh root is seeded atomically
# with a copy of the shared settings.json and a .claude.json that marks
# /workspace trusted and onboarding done (no other state). Vendored projects
# keep v0.18.8's mounts exactly.
PROJECT_CONFIG_SUBDIR="project-config"
# Appended to PROJECT_SESSIONS_SEED_SH (same throwaway container, same $1 $2).
# Prints `config:seeded|exists` and `creds:present|absent`.
PROJECT_CONFIG_SEED_SH='cbase="$vol/'"$PROJECT_CONFIG_SUBDIR"'"
cfg="$cbase/$key"
if [ -d "$cfg" ]; then
  echo config:exists
else
  cwork="$cbase/.seed/$key"
  mkdir -p "$cwork"
  find "$cwork" -mindepth 1 -maxdepth 1 -mmin +60 -exec rm -rf {} +
  ctmp=$(mktemp -d "$cwork/XXXXXX")
  if [ -f "$vol/settings.json" ]; then cp "$vol/settings.json" "$ctmp/settings.json"; fi
  # The session works in /workspace as every fleet session has: onboarded and
  # trusted (an untrusted workspace ignores the project settings allow-list).
  printf "%s\n" "{\"hasCompletedOnboarding\": true, \"projects\": {\"/workspace\": {\"hasTrustDialogAccepted\": true}}}" > "$ctmp/.claude.json"
  chmod 600 "$ctmp/.claude.json"
  chmod 755 "$ctmp"
  if mv -T "$ctmp" "$cfg" 2>/dev/null; then
    echo config:seeded
  else
    rm -rf "$ctmp"
    [ -d "$cfg" ]
    echo config:exists
  fi
  rmdir "$cwork" "$cbase/.seed" 2>/dev/null || true
fi
mkdir -p "$cfg/projects/-workspace"
if [ ! -e "$cfg/.credentials.json" ]; then
  : > "$cfg/.credentials.json"
  chmod 600 "$cfg/.credentials.json"
fi
if [ -f "$vol/.credentials.json" ]; then
  echo creds:present
  # when the shared OAuth access token expires (epoch ms; not a secret)
  echo "creds-expires:$(jq -r '"'"'.claudeAiOauth.expiresAt // 0'"'"' "$vol/.credentials.json" 2>/dev/null || echo 0)"
else
  echo creds:absent
fi'

project_sessions_key() {
  local k
  k="$(basename "$ROOT_DIR")"
  k="${k//[^A-Za-z0-9._-]/_}"
  k="${k#"${k%%[!.]*}"}"   # no leading dot: never `.`, `..` or a hidden name
  [[ -n "$k" ]] || k="_default"
  printf '%s' "$k"
}

# True unless an API version docker reports — the client's or the server's,
# whichever is lower — is older than the subpath minimum (an unreadable one is
# tried; docker then reports its own error).
docker_supports_volume_subpath() {
  local v maj min
  for v in $(docker version --format '{{.Client.APIVersion}} {{.Server.APIVersion}}' \
               2>/dev/null || true); do
    [[ "$v" =~ ^([0-9]+)\.([0-9]+)$ ]] || continue
    maj="${BASH_REMATCH[1]}"; min="${BASH_REMATCH[2]}"
    if (( maj < ${PROJECT_SESSIONS_MIN_API%%.*} \
          || (maj == ${PROJECT_SESSIONS_MIN_API%%.*} && min < ${PROJECT_SESSIONS_MIN_API#*.}) )); then
      return 1
    fi
  done
  return 0
}

# Sets PROJECT_SESSIONS_ARGS to this session's mount. $1 = the docker --user
# spec ("" = the image's own user): the directory is created by the user the
# session runs as, with the volume where the session mounts it (so a fresh
# volume is first populated, and owned, as the session sees it).
project_sessions_mount() {
  local user_spec="$1" key out
  key="$(project_sessions_key)"
  local fallback=(--mount "type=tmpfs,dst=$CLAUDE_PROJECT_CONTAINER_DIR,tmpfs-mode=1777")
  local prep=(--rm --network none --cap-drop=ALL
              -v "$CLAUDE_VOLUME":"$CLAUDE_CONFIG_CONTAINER_DIR" --entrypoint /bin/sh)
  if [[ -n "$user_spec" ]]; then
    prep+=(--user "$user_spec")
    if [[ "$user_spec" == "0:0" ]]; then
      prep+=(--cap-add=DAC_OVERRIDE)
    fi
  fi
  # Prepared even when the mount below cannot be used: it also creates the
  # mountpoint the tmpfs needs, as the session's user.
  local seed="$PROJECT_SESSIONS_SEED_SH"
  if [[ "$PINNED" == 1 ]]; then
    seed="$PROJECT_SESSIONS_SEED_SH
$PROJECT_CONFIG_SEED_SH"
  fi
  if ! out="$(docker run "${prep[@]}" "$IMAGE_NAME" -c "$seed" sh "$key" \
                "$CLAUDE_CONFIG_CONTAINER_DIR" 2>&1)"; then
    if [[ "$PINNED" == 1 ]]; then
      echo "container: sessions: could not prepare $PROJECT_CONFIG_SUBDIR/$key in '$CLAUDE_VOLUME' (${out:0:200}); refusing — a pinned session never mounts the whole config volume" >&2
      return 1
    fi
    echo "container: sessions: could not prepare $PROJECT_SESSIONS_SUBDIR/$key in '$CLAUDE_VOLUME' (${out:0:200}); this session's transcripts and memory are empty and not kept" >&2
    PROJECT_SESSIONS_ARGS=("${fallback[@]}")
    return 0
  fi
  if [[ "$PINNED" == 1 ]]; then
    project_config_mounts "$key" "$out" "$user_spec" || return 1
    return 0
  fi
  if ! docker_supports_volume_subpath; then
    echo "container: sessions: docker's API is older than $PROJECT_SESSIONS_MIN_API (no volume-subpath); this session's transcripts and memory are empty and not kept — upgrade Docker for a per-project session directory" >&2
    PROJECT_SESSIONS_ARGS=("${fallback[@]}")
    return 0
  fi
  if [[ "$CLAUDE_VOLUME" == *,* ]]; then
    echo "container: sessions: '$CLAUDE_VOLUME' contains a comma, which a --mount value cannot carry; this session's transcripts and memory are empty and not kept" >&2
    PROJECT_SESSIONS_ARGS=("${fallback[@]}")
    return 0
  fi
  if [[ "$CLAUDE_VOLUME" == /* ]]; then
    # A host directory used as the config "volume": the same layout, bound.
    PROJECT_SESSIONS_ARGS=(--mount "type=bind,src=$CLAUDE_VOLUME/$PROJECT_SESSIONS_SUBDIR/$key,dst=$CLAUDE_PROJECT_CONTAINER_DIR")
  else
    PROJECT_SESSIONS_ARGS=(--mount "type=volume,src=$CLAUDE_VOLUME,dst=$CLAUDE_PROJECT_CONTAINER_DIR,volume-subpath=$PROJECT_SESSIONS_SUBDIR/$key")
  fi
  case "$out" in
    *seeded:project-memory*) echo "container: sessions: $PROJECT_SESSIONS_SUBDIR/$key (first run: memory carried over from $PROJECT_MEMORY_SUBDIR/$key)" ;;
    *seeded:shared*)         echo "container: sessions: $PROJECT_SESSIONS_SUBDIR/$key (first run: memory seeded with a copy of the shared memory)" ;;
    *seeded*)                echo "container: sessions: $PROJECT_SESSIONS_SUBDIR/$key (first run: empty)" ;;
    *)                       echo "container: sessions: $PROJECT_SESSIONS_SUBDIR/$key" ;;
  esac
}

# A pinned session's login must outlive the session (v0.19.0, review M4).
# Its .credentials.json is a FILE mount: it pins the file's inode. Claude Code
# writes credentials by renaming a staging file over the target wherever it
# can — every whole-volume session does (a vendored project's, `setup`, a
# supervisor's own containers) — and refresh tokens ROTATE (measured
# 2026-10-07). A pinned session that refreshed after such a rename would
# present the rotated-away refresh token from its stale inode. So a pinned
# session never refreshes: it starts only with a token valid through its
# session (PHASEKIT_SESSION_DEADLINE, else two hours) plus a margin. When the
# shared token expires sooner, it is refreshed FIRST, here: a throwaway,
# networked container gives a copy of the login (marked expired) to a tiny
# `claude -p` (haiku) in a throwaway config dir, then writes the refreshed
# login back IN PLACE (same inode: every running pinned session sees it).
# Nothing is printed but the new expiry. Serialised by a lock in the volume,
# with the expiry re-checked under it. PHASEKIT_LOGIN_REFRESH=0: refuse
# instead of refreshing. An unbounded pinned session (`shell`, a run with no
# PHASEKIT_SESSION_DEADLINE) is guaranteed two hours; past that it may refresh
# itself, which is safe only while no whole-volume writer has renamed the file
# since it started.
LOGIN_REFRESH_SH='set -eu
vol=$1; need_ms=$2
# One refresher at a time, across every pinned prep sharing this volume, and a
# re-check under the lock: a concurrent prep that already refreshed leaves
# nothing to do (refresh tokens rotate: a second refresh would present a
# rotated-away token).
exec 9>>"$vol/.phasekit-login.lock"
flock -w 180 9
cur=$(jq -r '"'"'.claudeAiOauth.expiresAt // 0'"'"' "$vol/.credentials.json")
if [ "$cur" -le "$need_ms" ]; then
  tmp=$(mktemp -d /tmp/phasekit-login.XXXXXX)
  trap '"'"'rm -rf "$tmp"'"'"' EXIT
  jq '"'"'.claudeAiOauth.expiresAt = 0'"'"' "$vol/.credentials.json" > "$tmp/.credentials.json"
  chmod 600 "$tmp/.credentials.json"
  HOME=$tmp CLAUDE_CONFIG_DIR=$tmp timeout 120 claude -p ok --model haiku --no-session-persistence >/dev/null 2>&1 || true
  if jq -e '"'"'(.claudeAiOauth.accessToken | length > 20) and (.claudeAiOauth.refreshToken | length > 20) and (.claudeAiOauth.expiresAt > 0)'"'"' "$tmp/.credentials.json" >/dev/null 2>&1; then
    cat "$tmp/.credentials.json" > "$vol/.credentials.json"
  fi
fi
jq -r '"'"'.claudeAiOauth.expiresAt // 0'"'"' "$vol/.credentials.json"'

# $1 = the seed's output, $2 = the docker --user spec. Returns 1 to refuse.
ensure_login_outlives_session() {
  local out="$1" user_spec="$2" exp_ms now need line
  line="$(grep -o 'creds-expires:[0-9]*' <<<"$out" | head -n1)" || line=""
  exp_ms="${line#creds-expires:}"
  [[ "$exp_ms" =~ ^[0-9]+$ && "$exp_ms" -gt 0 ]] || return 0   # not an OAuth login (API key, or unreadable)
  now="$(date +%s)"
  need=$(( now + 7200 ))
  if [[ "${PHASEKIT_SESSION_DEADLINE:-}" =~ ^[0-9]+$ ]]; then need="$PHASEKIT_SESSION_DEADLINE"; fi
  need=$(( need + 900 ))
  if (( exp_ms / 1000 > need )); then return 0; fi
  if [[ "${PHASEKIT_LOGIN_REFRESH:-1}" == "0" ]]; then
    echo "container: login: the shared login expires before this session would end; refusing (PHASEKIT_LOGIN_REFRESH=0) — a pinned session never refreshes it itself" >&2
    return 1
  fi
  echo "container: login: the shared login expires before this session would end — refreshing it first (in place)"
  local run=(--rm -v "$CLAUDE_VOLUME":"$CLAUDE_CONFIG_CONTAINER_DIR" --entrypoint /bin/sh)
  if [[ -n "$user_spec" ]]; then
    run+=(--user "$user_spec" -e HOME=/home/node)
    [[ "$user_spec" == "0:0" ]] && run+=(--cap-add=DAC_OVERRIDE)
  fi
  exp_ms="$(docker run "${run[@]}" "$IMAGE_NAME" -c "$LOGIN_REFRESH_SH" sh "$CLAUDE_CONFIG_CONTAINER_DIR" \
               "$(( need * 1000 ))" 2>/dev/null | tail -n1)" || exp_ms=0
  if [[ "$exp_ms" =~ ^[0-9]+$ ]] && (( exp_ms / 1000 > need )); then
    echo "container: login: refreshed"
    return 0
  fi
  echo "container: login: could not refresh the shared login (run 'setup' to log in again); refusing — a pinned session never starts on a login that expires inside it" >&2
  return 1
}

# Pinned sessions: sets PROJECT_SESSIONS_ARGS to the per-project config root,
# its transcripts, and the shared login (see PROJECT_CONFIG_SEED_SH). $1 = the
# key, $2 = the seed's output. Returns 1 (refuse) when the root cannot be
# mounted alone — never the whole volume.
project_config_mounts() {
  local key="$1" out="$2" user_spec="${3:-}" creds=0
  case "$out" in *creds:present*) creds=1 ;; esac
  if [[ "$creds" == 1 ]]; then
    ensure_login_outlives_session "$out" "$user_spec" || return 1
  fi
  if [[ "$CLAUDE_VOLUME" == *,* ]]; then
    echo "container: config: '$CLAUDE_VOLUME' contains a comma, which a --mount value cannot carry; refusing" >&2
    return 1
  fi
  if [[ "$CLAUDE_VOLUME" == /* ]]; then
    PROJECT_SESSIONS_ARGS=(
      --mount "type=bind,src=$CLAUDE_VOLUME/$PROJECT_CONFIG_SUBDIR/$key,dst=$CLAUDE_CONFIG_CONTAINER_DIR"
      --mount "type=bind,src=$CLAUDE_VOLUME/$PROJECT_SESSIONS_SUBDIR/$key,dst=$CLAUDE_PROJECT_CONTAINER_DIR")
    if [[ "$creds" == 1 ]]; then
      PROJECT_SESSIONS_ARGS+=(--mount "type=bind,src=$CLAUDE_VOLUME/.credentials.json,dst=$CLAUDE_CONFIG_CONTAINER_DIR/.credentials.json")
    fi
  else
    if ! docker_supports_volume_subpath; then
      echo "container: config: docker's API is older than $PROJECT_SESSIONS_MIN_API (no volume-subpath); refusing — a pinned session gets its own config root or none. Upgrade Docker (>= 26), or set CLAUDE_VOLUME to a host directory." >&2
      return 1
    fi
    PROJECT_SESSIONS_ARGS=(
      --mount "type=volume,src=$CLAUDE_VOLUME,dst=$CLAUDE_CONFIG_CONTAINER_DIR,volume-subpath=$PROJECT_CONFIG_SUBDIR/$key"
      --mount "type=volume,src=$CLAUDE_VOLUME,dst=$CLAUDE_PROJECT_CONTAINER_DIR,volume-subpath=$PROJECT_SESSIONS_SUBDIR/$key")
    if [[ "$creds" == 1 ]]; then
      PROJECT_SESSIONS_ARGS+=(--mount "type=volume,src=$CLAUDE_VOLUME,dst=$CLAUDE_CONFIG_CONTAINER_DIR/.credentials.json,volume-subpath=.credentials.json")
    fi
  fi
  local how="own config root $PROJECT_CONFIG_SUBDIR/$key"
  case "$out" in *config:seeded*) how="$how (first run: seeded with the shared settings.json)" ;; esac
  if [[ "$creds" == 1 ]]; then
    echo "container: config: $how + $PROJECT_SESSIONS_SUBDIR/$key; the shared login is mounted as one file"
  else
    echo "container: config: $how + $PROJECT_SESSIONS_SUBDIR/$key; no shared login in '$CLAUDE_VOLUME' (ANTHROPIC_API_KEY, or run setup)"
  fi
  return 0
}

# Resolve the container user (see header docs).
#
# The image normally runs as the non-root `node` user (UID 1000). That is the
# right default under standard ("rootful") Docker, where container UID 1000 ==
# host UID 1000. But under *rootless* Docker the daemon runs in a user
# namespace: container UID 1000 maps to a high subordinate UID on the host that
# the launching user cannot chown/modify. Files the container writes into the
# bind-mounted /workspace then appear owned by that unmapped UID, producing
# errors like "Permission denied" on .claude/settings.local.json or
# artifacts/logs that even `chmod -R a+rwX` can't fully repair.
#
# Running as container root (UID 0) sidesteps this: under rootless Docker,
# container UID 0 maps back to the unprivileged *host* user who started the
# daemon, so /workspace writes are owned by that host user. The rootless
# security boundary is preserved — "root" here is not real host root.
#
# PHASEKIT_CONTAINER_USER (explicit) wins over the PHASEKIT_ROOTLESS_DOCKER=1
# convenience flag, which is just shorthand for PHASEKIT_CONTAINER_USER=root.
CONTAINER_USER="${PHASEKIT_CONTAINER_USER:-}"
if [[ -z "$CONTAINER_USER" && "${PHASEKIT_ROOTLESS_DOCKER:-}" == "1" ]]; then
  CONTAINER_USER="root"
fi

require_cmd() {
  command -v "$1" >/dev/null 2>&1 || {
    echo "Error: $1 is required but not found." >&2
    exit 1
  }
}

require_cmd docker

build_image() {
  echo "Building container image: $IMAGE_NAME"
  local build_args=()
  if [[ -n "${PLAYWRIGHT_MCP_VERSION:-}" ]]; then
    build_args+=(--build-arg "PLAYWRIGHT_MCP_VERSION=$PLAYWRIGHT_MCP_VERSION")
  fi
  # The ENGINE's Dockerfile (in a vendored project, its own vendored copy —
  # the same directory, as before).
  docker build "${build_args[@]}" -t "$IMAGE_NAME" "$ENGINE_DIR/.devcontainer/"
  echo "Image built successfully: $IMAGE_NAME"
}

# A pinned run never builds or retags the shared image per dispatch (a
# project on an older engine could otherwise retag the image every project
# runs): the image is built by `build` (maintenance, a release), from the
# engine. Only when it does not exist at all is it built here, from this
# engine — the one-time first run of a standalone install.
pinned_image() {
  if [[ "${PHASEKIT_IMAGE_PREBUILT:-}" == "1" ]] || docker image inspect "$IMAGE_NAME" >/dev/null 2>&1; then
    echo "Image: $IMAGE_NAME (not rebuilt per dispatch; \`container-setup.sh build\` rebuilds it)"
    return 0
  fi
  echo "Image $IMAGE_NAME not found — building it once from the engine ($ENGINE_DIR/.devcontainer)"
  build_image
}

check_auth() {
  # Warn if neither API key nor persisted credentials are available.
  if [[ -n "${ANTHROPIC_API_KEY:-}" ]]; then
    return 0
  fi

  # Check if the named volume exists and has credentials.
  if docker volume inspect "$CLAUDE_VOLUME" >/dev/null 2>&1; then
    return 0
  fi

  echo "Warning: No authentication found." >&2
  echo "Either set ANTHROPIC_API_KEY or run 'setup' first to log in with your Claude subscription." >&2
  echo "Continuing anyway — Claude will fail if no credentials are available at runtime." >&2
}

# Push credentials (v0.24.1, row 1300 option B): the host's ssh-agent socket
# and GH_TOKEN / GITHUB_TOKEN enter a container ONLY when AUTO_PUSH=1 — the one
# setting under which the loop pushes (run-until-done.sh auto_push_if_enabled
# tests `== "1"`, so this does too). Until v0.24.0 they crossed whenever the
# host had them, so a session that never pushes still held a credential that
# could. Unset, or any other value: none of them cross, and one stderr line
# names what was withheld (names only, never a value). The same rule holds at
# every door: PHASEKIT_FORWARD_ENV refuses these names (here and in
# scripts/enrich-project.py), the runner gate never gets them, `phasekit land
# --in-runner` gets them only with --push (which is AUTO_PUSH=1), and
# `phasekit launch-argv` crosses one only alongside --set AUTO_PUSH=1.
#
# A BACKSTOP, not the fix: the command guard (.claude/hooks/
# deny-dangerous-commands.sh) still matches patterns, so a push it fails to
# recognise is stopped here only because nothing to push WITH is present.
# Option A (a real shell parser in the guard) stays open on row 1300.
#
# The names are phasekit-launch.py PUSH_CREDENTIAL_NAMES; tests pin the two
# lists equal.
PUSH_CREDENTIAL_NAMES=(SSH_AUTH_SOCK GH_TOKEN GITHUB_TOKEN)
is_push_credential() {
  local _pc_n
  for _pc_n in "${PUSH_CREDENTIAL_NAMES[@]}"; do
    [[ "$1" == "$_pc_n" ]] && return 0
  done
  return 1
}
push_credential_args() {
  PUSH_CREDENTIAL_ARGS=()
  local _pc_withheld=() _pc_name
  for _pc_name in "${PUSH_CREDENTIAL_NAMES[@]}"; do
    if [[ "$_pc_name" == SSH_AUTH_SOCK ]]; then
      # The socket only, and only when it is one: no key is ever copied.
      # Requires a running ssh-agent on the host with the right key loaded.
      [[ -n "${SSH_AUTH_SOCK:-}" && -S "${SSH_AUTH_SOCK:-}" ]] || continue
    else
      [[ -n "${!_pc_name:-}" ]] || continue
    fi
    if [[ "${AUTO_PUSH:-}" != "1" ]]; then
      _pc_withheld+=("$_pc_name")
    elif [[ "$_pc_name" == SSH_AUTH_SOCK ]]; then
      PUSH_CREDENTIAL_ARGS+=(-v "$SSH_AUTH_SOCK:/ssh-agent" -e SSH_AUTH_SOCK=/ssh-agent)
    else
      # By NAME (v0.18.2): docker reads the value from its own environment.
      export "${_pc_name?}"
      PUSH_CREDENTIAL_ARGS+=(-e "$_pc_name")
    fi
  done
  if [[ ${#_pc_withheld[@]} -gt 0 ]]; then
    echo "container: AUTO_PUSH is not 1 — push credentials withheld: ${_pc_withheld[*]} (set AUTO_PUSH=1 to forward them)" >&2
  fi
  return 0
}

run_container() {
  local cmd=("$@")
  echo "Starting container from: $ROOT_DIR"

  session_bounds
  local docker_args=(
    --rm
    --memory "$SESSION_MEMORY"
    --memory-swap "$SESSION_MEMORY"
    --pids-limit "$SESSION_PIDS_LIMIT"
    --cap-drop=ALL
    --cap-add=NET_ADMIN
    --cap-add=NET_RAW
    --cap-add=SETUID
    --cap-add=SETGID
  )
  if [[ "$PINNED" == 1 ]]; then
    # The config root is project_config_mounts' (below): never the volume.
    docker_args+=(
      -v "$ROOT_DIR":/workspace
      -v "$ENGINE_DIR":"$ENGINE_CONTAINER_DIR":ro
      -e PHASEKIT_PROJECT_DIR=/workspace
      -e CLAUDE_CONFIG_DIR=/home/node/.claude
    )
    echo "Engine: $ENGINE_DIR -> $ENGINE_CONTAINER_DIR (read-only)"
  else
    docker_args+=(
      -v "$CLAUDE_VOLUME":/home/node/.claude
      -v "$ROOT_DIR":/workspace
      -e CLAUDE_CONFIG_DIR=/home/node/.claude
    )
  fi

  # Forward MAX_ITERATIONS only when the caller set it — run-until-done.sh
  # owns the default (50 standard, 2 light). Unconditionally injecting 50 here
  # would silently defeat light mode's iteration cap.
  if [[ -n "${MAX_ITERATIONS:-}" ]]; then
    docker_args+=(-e MAX_ITERATIONS="$MAX_ITERATIONS")
  fi

  # Optional deterministic container name. An outer supervisor (e.g. the
  # foundry orchestrator's run-session.sh) sets PHASEKIT_CONTAINER_NAME so it
  # can `docker kill` the container if the bounded session times out — GNU
  # `timeout` kills the wrapper process tree but NOT the docker-run child's
  # container, which otherwise keeps running (and spending) as an orphan.
  # Unset → docker assigns a random name, exactly as before.
  if [[ -n "${PHASEKIT_CONTAINER_NAME:-}" ]]; then
    docker_args+=(--name "$PHASEKIT_CONTAINER_NAME")
  fi

  # Allocate an interactive TTY only when we actually have one. Under
  # non-interactive invocation — OpenClaw over `ssh host '…'`, a cron/systemd
  # unit, or any pipe — stdin/stdout are not terminals, and `docker run -t`
  # aborts with "the input device is not a TTY" (requiring the `ssh -tt`
  # workaround). The autonomous loop reads its prompt from a file (run-phase.sh)
  # and pipes claude's output, so it needs neither -i nor -t. Interactive
  # terminal use still gets both, preserving Ctrl-C and live output.
  if [[ -t 0 && -t 1 ]]; then
    docker_args+=(-it)
  fi

  # Optional rootless-Docker mode: run as the requested container user (UID 0
  # for "root"). We deliberately keep HOME pointed at /home/node so every asset
  # baked into the image for the node user stays reachable under the new UID:
  #   - the Claude credential volume mounted at /home/node/.claude
  #   - CLAUDE_CONFIG_DIR (already /home/node/.claude)
  #   - the Playwright browser cache (/home/node/.cache/ms-playwright)
  #   - the default git identity (/home/node/.gitconfig)
  #   - the ssh known_hosts mount (/home/node/.ssh/known_hosts, below)
  # Without this, a root process would default to HOME=/root and silently miss
  # all of them (lost login, no browser, "Author identity unknown" on commit).
  if [[ -n "$CONTAINER_USER" ]]; then
    local user_spec="$CONTAINER_USER"
    [[ "$user_spec" == "root" ]] && user_spec="0:0"
    docker_args+=(--user "$user_spec")
    docker_args+=(-e HOME=/home/node)
    echo "Container user override: running as '$user_spec' (HOME=/home/node)"
    # The image bakes /home/node (and its .gitconfig, caches, .claude mount)
    # owned by the `node` user (UID 1000). Running as UID 0 does NOT bypass
    # those permissions here because --cap-drop=ALL removes CAP_DAC_OVERRIDE —
    # so container-root cannot write its own $HOME and git aborts with
    # "could not lock config file /home/node/.gitconfig: Permission denied".
    # Restore just that one capability for the root case. In rootless Docker,
    # container UID 0 maps to the unprivileged host user, so DAC_OVERRIDE stays
    # contained to that user's namespace and grants no host privilege.
    if [[ "$user_spec" == "0:0" ]]; then
      docker_args+=(--cap-add=DAC_OVERRIDE)
      # Claude Code refuses --permission-mode bypassPermissions (the autonomous
      # loop's mode, set in run-phase.sh) when running as UID 0, unless
      # IS_SANDBOX=1 declares the environment sandboxed. This container is
      # genuinely sandboxed (default-deny firewall + --cap-drop=ALL), so the
      # declaration is honest and is required for root-mode autonomous runs.
      docker_args+=(-e IS_SANDBOX=1)
    fi
  fi

  # Pass API key only if set — omitting it lets Claude use stored subscription credentials.
  if [[ -n "${ANTHROPIC_API_KEY:-}" ]]; then
    # v0.18.2: by NAME — docker reads the value from its own environment; a
    # value on docker's command line is readable in the host process table.
    export ANTHROPIC_API_KEY
    docker_args+=(-e ANTHROPIC_API_KEY)
  fi

  if [[ -n "${GIT_USER_NAME:-}" ]]; then
    docker_args+=(-e GIT_USER_NAME="$GIT_USER_NAME")
  fi
  if [[ -n "${GIT_USER_EMAIL:-}" ]]; then
    docker_args+=(-e GIT_USER_EMAIL="$GIT_USER_EMAIL")
  fi
  if [[ -n "${SKIP_PLAYWRIGHT_MCP:-}" ]]; then
    docker_args+=(-e SKIP_PLAYWRIGHT_MCP="$SKIP_PLAYWRIGHT_MCP")
  fi

  # AUTO_PUSH=1 enables `git push` after every phase commit inside the loop.
  # See scripts/run-until-done.sh and docs/EXECUTION_MODES.md for the contract.
  if [[ -n "${AUTO_PUSH:-}" ]]; then
    docker_args+=(-e AUTO_PUSH="$AUTO_PUSH")
  fi

  # Per-project model choice (v0.4.5): forward so run-phase.sh can pass
  # `--model` to the claude CLI. Empty/unset = CLI default.
  if [[ -n "${ANTHROPIC_MODEL:-}" ]]; then
    docker_args+=(-e ANTHROPIC_MODEL="$ANTHROPIC_MODEL")
  fi

  # Per-iteration execution mode (v0.6.0): light = reduced ceremony for small
  # triaged tasks. Forwarded like ANTHROPIC_MODEL — set per-session by the
  # orchestrator, never a committed setting. See docs/EXECUTION_MODES.md.
  if [[ -n "${PHASEKIT_ITERATION_MODE:-}" ]]; then
    docker_args+=(-e PHASEKIT_ITERATION_MODE="$PHASEKIT_ITERATION_MODE")
  fi

  # Session deadline for iteration pacing (v0.6.1): epoch seconds of the
  # supervisor's hard kill (run-session computes start + MAX_MINUTES). The
  # loop refuses to start an iteration it likely can't finish before this.
  if [[ -n "${PHASEKIT_SESSION_DEADLINE:-}" ]]; then
    docker_args+=(-e PHASEKIT_SESSION_DEADLINE="$PHASEKIT_SESSION_DEADLINE")
  fi
  # v0.29.0 (audit D3): whether the landing writes the phase-close evidence
  # file; unset, the tree decides (see evidence_files_enabled in the loop).
  if [[ -n "${PHASEKIT_EVIDENCE_FILES:-}" ]]; then
    docker_args+=(-e PHASEKIT_EVIDENCE_FILES="$PHASEKIT_EVIDENCE_FILES")
  fi
  # v0.32.0 (audit B9): the phase bound's two knobs (partial commits /
  # sessions under one phase before the next checkpoint must re-plan);
  # defaults live in the loop, so forwarding is only needed on an override.
  if [[ -n "${PHASEKIT_PHASE_BOUND_PARTIALS:-}" ]]; then
    docker_args+=(-e PHASEKIT_PHASE_BOUND_PARTIALS="$PHASEKIT_PHASE_BOUND_PARTIALS")
  fi
  if [[ -n "${PHASEKIT_PHASE_BOUND_SESSIONS:-}" ]]; then
    docker_args+=(-e PHASEKIT_PHASE_BOUND_SESSIONS="$PHASEKIT_PHASE_BOUND_SESSIONS")
  fi
  # Deadline-watchdog tuning knobs (v0.13.0) ride beside the deadline they
  # qualify; defaults are computed in-loop, so forwarding is only needed when
  # an operator overrides them.
  if [[ -n "${PHASEKIT_WRAPUP_LEAD_SECONDS:-}" ]]; then
    docker_args+=(-e PHASEKIT_WRAPUP_LEAD_SECONDS="$PHASEKIT_WRAPUP_LEAD_SECONDS")
  fi
  if [[ -n "${PHASEKIT_LASTRESORT_LEAD_SECONDS:-}" ]]; then
    docker_args+=(-e PHASEKIT_LASTRESORT_LEAD_SECONDS="$PHASEKIT_LASTRESORT_LEAD_SECONDS")
  fi
  # Branch-per-iteration + squash-to-target (v0.14.0): the supervisor names
  # the integration branch and (optionally) the iteration's work branch per
  # session. Unset = the loop's commit paths are unchanged.
  if [[ -n "${PHASEKIT_SQUASH_TARGET:-}" ]]; then
    docker_args+=(-e PHASEKIT_SQUASH_TARGET="$PHASEKIT_SQUASH_TARGET")
  fi
  if [[ -n "${PHASEKIT_WORK_BRANCH:-}" ]]; then
    docker_args+=(-e PHASEKIT_WORK_BRANCH="$PHASEKIT_WORK_BRANCH")
  fi

  # Project build environment (v0.14.3). A supervisor names, in
  # PHASEKIT_FORWARD_ENV, the comma-separated NAMES of project-specific keys it
  # has already placed in this script's process env — an operator-held env
  # file the orchestrator reads, e.g. the backend URL a client bakes at build
  # time. This is the one door for non-PHASEKIT_ project keys: the allowlist
  # above stays fixed, the names travel as a list, the VALUES travel only in
  # the process env (never a file, never a log), and the witness below names
  # keys only. A listed name that is unset is skipped silently — the project's
  # own build then fails honestly; a malformed name is skipped loudly. The list
  # itself is forwarded too, so the loop can say which keys it was given.
  if [[ -n "${PHASEKIT_FORWARD_ENV:-}" ]]; then
    local _fwd_list _fwd_name _fwd_names=() _fwd_shown
    # Newlines are separators too (a YAML block scalar is a natural source).
    IFS=',' read -r -a _fwd_list <<< "${PHASEKIT_FORWARD_ENV//$'\n'/,}"
    for _fwd_name in "${_fwd_list[@]}"; do
      # Trim the EDGES only: interior whitespace makes a name malformed, and
      # malformed is loud, never silently repaired into a different name.
      _fwd_name="${_fwd_name#"${_fwd_name%%[![:space:]]*}"}"
      _fwd_name="${_fwd_name%"${_fwd_name##*[![:space:]]}"}"
      [[ -n "$_fwd_name" ]] || continue
      if [[ ! "$_fwd_name" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]]; then
        # The loud path must not become the leak: a token written as
        # NAME=value (env-file syntax pasted into the list) is shown by its
        # name part only, and any token is cut at 40 characters.
        _fwd_shown="${_fwd_name%%=*}"
        [[ "$_fwd_shown" == "$_fwd_name" ]] || _fwd_shown="$_fwd_shown=…"
        echo "container: PHASEKIT_FORWARD_ENV: skipping malformed name '${_fwd_shown:0:40}' (names only — no '=', no spaces)" >&2
        continue
      fi
      case "$_fwd_name" in
        HOME|PATH|CLAUDE_CONFIG_DIR|IS_SANDBOX)
          # docker's last -e wins: a project key with one of these names would
          # silently override what this script set for the container.
          echo "container: PHASEKIT_FORWARD_ENV: refusing '$_fwd_name' — the container script owns that name" >&2
          continue ;;
      esac
      if is_push_credential "$_fwd_name"; then
        # v0.24.1: a push credential crosses only through its own door, and
        # only under AUTO_PUSH=1 (push_credential_args) — never this list.
        echo "container: PHASEKIT_FORWARD_ENV: refusing '$_fwd_name' — a push credential crosses only with AUTO_PUSH=1, never through this list" >&2
        continue
      fi
      if [[ -n "${!_fwd_name:-}" ]]; then
        # v0.18.2: `-e NAME` — docker reads the value from its own
        # environment. `-e NAME=value` put the value on docker's command
        # line, readable by every account on the host in the process table
        # (seen on foundry-worker, 2026-09-30); the promise above is "values
        # travel only in the process env".
        export "${_fwd_name?}"
        docker_args+=(-e "$_fwd_name")
        _fwd_names+=("$_fwd_name")
      fi
    done
    docker_args+=(-e PHASEKIT_FORWARD_ENV="$PHASEKIT_FORWARD_ENV")
    if [[ ${#_fwd_names[@]} -gt 0 ]]; then
      echo "container: forwarding project env: ${_fwd_names[*]}"
    else
      echo "container: PHASEKIT_FORWARD_ENV is set but none of its names are set in the environment — nothing forwarded" >&2
    fi
  fi

  # Cross-project contracts (v0.7.0). A provider — the Foundry orchestrator, or
  # a human running standalone — points PHASEKIT_CONTRACTS_MOUNT at a host
  # directory holding index.json plus one directory per dependency slug. We
  # bind-mount it read-only at the fixed container path /contracts and tell the
  # in-container tooling where it landed.
  #
  # Unset is the ordinary case and must stay a no-op: phasekit is a public tool
  # that works with no orchestrator at all, so "no mount" can never be an error
  # here. The refusal lives on the consumer side, triggered by the repo's own
  # contracts.yaml declaration — never by the mount's absence.
  #
  # Set-but-unusable IS an error, and a loud one. A provider that passes a path
  # we silently drop is exactly the META_REPO_PATH failure — an export with no
  # consumer, unnoticed for months — reproduced inside the feature built to
  # prevent it. Fail before spending a single token.
  if [[ -n "${PHASEKIT_CONTRACTS_MOUNT:-}" ]]; then
    if [[ ! -d "$PHASEKIT_CONTRACTS_MOUNT" ]]; then
      echo "Error: PHASEKIT_CONTRACTS_MOUNT is set to '$PHASEKIT_CONTRACTS_MOUNT' but that is not a directory." >&2
      echo "       A provider must pass a readable contracts tree (index.json + one dir per slug)," >&2
      echo "       or leave the variable unset. See docs/CONTRACTS.md." >&2
      exit 1
    fi
    if [[ ! -r "$PHASEKIT_CONTRACTS_MOUNT/index.json" ]]; then
      # "No dependencies" is a manifest with zero entries, never an empty
      # directory: an empty dir is indistinguishable from a broken bind mount,
      # whereas a manifest is the provider ASSERTING that it checked.
      echo "Error: PHASEKIT_CONTRACTS_MOUNT '$PHASEKIT_CONTRACTS_MOUNT' has no readable index.json." >&2
      echo "       A provider with no dependencies to offer must still ship an index.json with" >&2
      echo "       zero entries — silence and never-reached must not look alike." >&2
      exit 1
    fi
    docker_args+=(-v "$PHASEKIT_CONTRACTS_MOUNT":"$CONTRACTS_CONTAINER_DIR":ro)
    docker_args+=(-e PHASEKIT_CONTRACTS_DIR="$CONTRACTS_CONTAINER_DIR")
    echo "Contracts mount: $PHASEKIT_CONTRACTS_MOUNT -> $CONTRACTS_CONTAINER_DIR (read-only)"
  fi

  # CLAUDE_MODE controls whether the inner loop starts a fresh session (`new`,
  # default) or resumes this project's last recorded conversation by id
  # (`continue`; v0.18.8 — never "the most recent conversation", see
  # scripts/run-phase.sh). Forward so users can manually continue a run that
  # crashed mid-iteration without editing scripts:
  #   CLAUDE_MODE=continue bash scripts/container-setup.sh run
  if [[ -n "${CLAUDE_MODE:-}" ]]; then
    docker_args+=(-e CLAUDE_MODE="$CLAUDE_MODE")
  fi

  # v0.19.0: the guard probe's bound, read by run-phase.sh in the container.
  if [[ -n "${PHASEKIT_GUARD_PROBE_TIMEOUT:-}" ]]; then
    docker_args+=(-e PHASEKIT_GUARD_PROBE_TIMEOUT="$PHASEKIT_GUARD_PROBE_TIMEOUT")
  fi

  # PHASEKIT_ITER_RETRY caps per-iteration retries on transient claude CLI
  # failures (filter trips, 5xx, etc.). See scripts/run-until-done.sh.
  if [[ -n "${PHASEKIT_ITER_RETRY:-}" ]]; then
    docker_args+=(-e PHASEKIT_ITER_RETRY="$PHASEKIT_ITER_RETRY")
  fi

  # PHASEKIT_TRACE=1 enables bash xtrace inside the wrappers (loud but useful
  # for diagnosing loop behavior).
  if [[ -n "${PHASEKIT_TRACE:-}" ]]; then
    docker_args+=(-e PHASEKIT_TRACE="$PHASEKIT_TRACE")
  fi

  # Push credentials — the ssh-agent socket, GH_TOKEN, GITHUB_TOKEN — only
  # under AUTO_PUSH=1 (v0.24.1; push_credential_args above).
  push_credential_args
  docker_args+=(${PUSH_CREDENTIAL_ARGS[@]+"${PUSH_CREDENTIAL_ARGS[@]}"})

  # Mount known_hosts so the container trusts the same host keys as the host
  # (avoids prompts for `git@github.com` etc. on first connection).
  if [[ -f "$HOME/.ssh/known_hosts" ]]; then
    docker_args+=(-v "$HOME/.ssh/known_hosts:/home/node/.ssh/known_hosts:ro")
  fi

  # Per-project session directory (v0.18.8; see PROJECT_SESSIONS_SEED_SH
  # above). Last, after every refusal above, so a refused session prepares
  # nothing.
  local sessions_user="$CONTAINER_USER"
  if [[ "$sessions_user" == "root" ]]; then
    sessions_user="0:0"
  fi
  project_sessions_mount "$sessions_user" || exit 1
  docker_args+=("${PROJECT_SESSIONS_ARGS[@]}")

  local rc=0
  docker run "${docker_args[@]}" "$IMAGE_NAME" "${cmd[@]}" || rc=$?
  if [[ "$rc" == "$SESSION_KILLED_RC" ]]; then
    # The pid bound never SIGKILLs (a fork past it fails with EAGAIN), so it is
    # not named. PID 1 is the loop's bash, which a cgroup OOM spares, so the
    # module names an outside kill first (phasekit-launch.py exit_reason).
    local why=""
    why="$("${PHASEKIT_PYTHON:-python3}" "$LAUNCH_PY" reason --role session "$rc" 2>/dev/null)" || true
    echo "phasekit: ${why:-the session container was SIGKILLed (exit $rc)}" >&2
  fi
  return "$rc"
}

case "$COMMAND" in
  build)
    build_image
    ;;
  setup)
    # The login is the SHARED credential every project's session mounts: a
    # pinned project's setup logs in to the whole volume, as a vendored one does.
    PINNED=0
    build_image
    echo ""
    echo "=== Claude Code Login Setup ==="
    echo "Run 'claude login' inside the container to authenticate with your subscription."
    echo "The login flow will display a URL — open it in your browser to complete auth."
    echo "Credentials are stored in the '$CLAUDE_VOLUME' Docker volume and persist between runs."
    echo ""
    run_container bash
    ;;
  run)
    if [[ "$PINNED" == 1 ]]; then
      pinned_image
      check_auth
      # /opt/phasekit/bin first on PATH: `phasekit` in the container is the
      # mounted engine (the loop also puts its own shim first).
      run_container bash -c 'export PATH="'"$ENGINE_CONTAINER_DIR"'/bin:$PATH"; exec bash "$0" "$@"' \
        "$ENGINE_CONTAINER_DIR/scripts/run-until-done.sh"
    else
      build_image
      check_auth
      run_container bash scripts/run-until-done.sh
    fi
    ;;
  shell)
    if [[ "$PINNED" == 1 ]]; then
      pinned_image
      check_auth
      run_container bash -c 'export PATH="'"$ENGINE_CONTAINER_DIR"'/bin:$PATH"; exec bash'
    else
      build_image
      check_auth
      run_container bash
    fi
    ;;
  *)
    echo "Unknown command: $COMMAND" >&2
    echo "Usage: $0 [build|setup|run|shell]" >&2
    exit 1
    ;;
esac
