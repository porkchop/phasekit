#!/usr/bin/env bash
# CI (C1 stage 3B, design 5.1): install the command guard's parser — the SAME
# shfmt the runner image ships. The version and the amd64 digest are read from
# .devcontainer/Dockerfile's ARGs (one source of truth; tests/test_hook_corpus.py
# pins that this file reads them), the download is checked with sha256sum
# before it is made executable, and the version is asserted.
#   bash tests/install-shfmt.sh <dest-dir>     prints PHASEKIT_SHFMT=<path>
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."
dest="${1:?usage: $0 <dest-dir>}"
v="$(sed -n 's/^ARG SHFMT_VERSION=//p' .devcontainer/Dockerfile)"
sha="$(sed -n 's/^ARG SHFMT_SHA256_AMD64=//p' .devcontainer/Dockerfile)"
[[ -n "$v" && -n "$sha" ]] || { echo "install-shfmt: the Dockerfile's SHFMT ARGs are missing" >&2; exit 1; }
mkdir -p "$dest"
bin="$dest/shfmt"
curl -fsSL --retry 3 --retry-all-errors -o "$bin" \
  "https://github.com/mvdan/sh/releases/download/v${v}/shfmt_v${v}_linux_amd64"
echo "${sha}  ${bin}" | sha256sum -c - >&2
chmod 0755 "$bin"
[[ "$("$bin" --version)" == "v${v}" ]] || { echo "install-shfmt: $bin is not v${v}" >&2; exit 1; }
printf 'git$(true) push\n' | "$bin" -ln=bash --to-json >/dev/null
echo "PHASEKIT_SHFMT=$bin"
