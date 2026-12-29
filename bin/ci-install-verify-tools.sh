#!/usr/bin/env bash
# ci-install-verify-tools.sh — Bootstrap Ruff and Semgrep CE into an isolated
# cached venv (plus verify ShellCheck / Mergiraf availability) without touching
# system Python packages. Works unprivileged on dev hosts and under sudo in CI.
set -euo pipefail

CACHE_BASE="${VERIFY_CACHE_DIR:-${XDG_CACHE_HOME:-${HOME:-/tmp}/.cache}}"
VERIFY_LOCK="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)/.github/requirements/verify-tools.txt"
# One venv per lock file version: a changed pin installs into a new directory,
# so it never replaces tools that another branch's build is running.
LOCK_SHA="$(sha256sum "$VERIFY_LOCK" | cut -d' ' -f1)"
VERIFY_VENV="${VERIFY_VENV_DIR:-${CACHE_BASE}/vyos-verify-venv-${LOCK_SHA:0:12}}"
VERIFY_STAMP="$VERIFY_VENV/.verify-tools.sha256"
mkdir -p "$(dirname "$VERIFY_VENV")"
exec 9>"${VERIFY_VENV}.lock"
flock 9

# Ensure shellcheck is installed when running on a fresh CI runner.
if ! command -v shellcheck >/dev/null 2>&1; then
    if [[ "$(id -u)" -eq 0 ]] && command -v apt-get >/dev/null 2>&1; then
        apt-get update -qq
        apt-get install -y --no-install-recommends shellcheck
    elif command -v sudo >/dev/null 2>&1 && sudo -n true 2>/dev/null; then
        sudo apt-get update -qq
        sudo apt-get install -y --no-install-recommends shellcheck
    else
        echo "ERROR: shellcheck is not installed and sudo is unavailable" >&2
        exit 1
    fi
fi

# Bootstrap isolated Python venv for ruff + semgrep (idempotent & cached).
NEED_INSTALL=0
if [[ "$(cat "$VERIFY_STAMP" 2>/dev/null)" != "$LOCK_SHA" ]] \
    || [[ ! -x "$VERIFY_VENV/bin/ruff" ]] || [[ ! -x "$VERIFY_VENV/bin/semgrep" ]]; then
    NEED_INSTALL=1
fi

if [[ "$NEED_INSTALL" -eq 1 ]]; then
    UV_BIN="$(command -v uv 2>/dev/null || true)"
    if [[ -z "$UV_BIN" ]] && [[ -x "${HOME:-/nonexistent}/.local/bin/uv" ]]; then
        UV_BIN="${HOME}/.local/bin/uv"
    fi
    if [[ -n "$UV_BIN" ]]; then
        echo "### Bootstrapping verification venv via uv at $VERIFY_VENV" >&2
        [[ -x "$VERIFY_VENV/bin/python" ]] || "$UV_BIN" venv -q "$VERIFY_VENV"
        "$UV_BIN" pip install -q --python "$VERIFY_VENV/bin/python" --no-deps --require-hashes -r "$VERIFY_LOCK"
    else
        echo "### Bootstrapping verification venv via python3 -m venv at $VERIFY_VENV" >&2
        [[ -x "$VERIFY_VENV/bin/python3" ]] || python3 -m venv "$VERIFY_VENV"
        "$VERIFY_VENV/bin/pip" install -q --no-deps --require-hashes -r "$VERIFY_LOCK"
    fi
    printf '%s\n' "$LOCK_SHA" > "$VERIFY_STAMP"
fi

# Ensure mergiraf is installed on PATH or inside $VERIFY_VENV/bin (needed by
# git apply --3way whenever upstream vyos-build / vyos-1x hunks drift).
if ! PATH="$VERIFY_VENV/bin:$PATH" command -v mergiraf >/dev/null 2>&1; then
    MERGIRAF_VERSION="v0.17.0"
    arch="$(uname -m)"
    case "$arch" in
        aarch64|arm64)
            tarball="mergiraf_aarch64-unknown-linux-gnu.tar.gz"
            sha256="df1f8111acb6df3fa6b9fa9977bd18b7ef8fc1f814b8d81f426602f9fb4f547a"
            ;;
        x86_64|amd64)
            tarball="mergiraf_x86_64-unknown-linux-gnu.tar.gz"
            sha256="8affcef50b86ce7ed450147f894ba3688bf3925bcbc2a9b3af2074d27e79e7c9"
            ;;
        *) tarball=""; sha256="" ;;
    esac
    if [[ -n "$tarball" ]]; then
        mkdir -p "$VERIFY_VENV/bin"
        tmp="$(mktemp -d)"
        curl --proto '=https' --tlsv1.2 -fsSL \
            "https://codeberg.org/mergiraf/mergiraf/releases/download/${MERGIRAF_VERSION}/${tarball}" \
            -o "$tmp/m.tar.gz"
        echo "${sha256}  $tmp/m.tar.gz" | sha256sum -c - >&2
        tar -xzf "$tmp/m.tar.gz" -C "$tmp"
        install -m 0755 "$tmp"/mergiraf*/mergiraf "$VERIFY_VENV/bin/mergiraf" 2>/dev/null \
            || install -m 0755 "$tmp/mergiraf" "$VERIFY_VENV/bin/mergiraf"
        rm -rf "$tmp"
    fi
fi

# Configure mergiraf git driver for the current user if missing.
if ! git config --get merge.mergiraf.driver >/dev/null 2>&1; then
    git config --global merge.mergiraf.name "Mergiraf conflict resolver" 2>/dev/null || true
    git config --global merge.mergiraf.driver "mergiraf merge --git %O %A %B -l %L" 2>/dev/null || true
    git config --global merge.mergiraf.recursive binary 2>/dev/null || true
fi

# Print resolved bin dir on stdout when --print-bin is passed.
if [[ "${1:-}" == "--print-bin" ]]; then
    printf '%s\n' "$VERIFY_VENV/bin"
else
    echo "shellcheck: $(shellcheck --version | awk '/^version:/ {print $2}')"
    echo "ruff:       $("$VERIFY_VENV/bin/ruff" --version)"
    echo "semgrep:    $("$VERIFY_VENV/bin/semgrep" --version)"
fi
