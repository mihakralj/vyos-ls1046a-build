#!/usr/bin/env bash
# sync-kernel-version.sh — resolve KERNEL_VERSION / KERNEL_SERIES / KERNEL_REVISION
# from resolved inputs or the legacy lock (supports -rcN and source commit/SHA256).
set -euo pipefail

_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_REPO_ROOT="$(cd "$_SCRIPT_DIR/../../.." && pwd)"
_VERSIONS_LOCK="${VERSIONS_LOCK:-$_REPO_ROOT/versions.lock}"

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    for _arg in "$@"; do
        case "$_arg" in
            print|--fetch|fetch) ;;
            -h|--help) echo "usage: $0 [print]"; exit 0 ;;
            *) echo "usage: $0 [print]  (no pins on this branch; --check/--update removed)" >&2; exit 2 ;;
        esac
    done
fi

if [[ -n "${KERNEL_VERSION:-}" ]]; then
    _SOURCE="env"
else
    _SOURCE="versions.lock (offline default)"
fi

if [[ -f "$_VERSIONS_LOCK" ]]; then
    # shellcheck source=../../../versions.lock
    . "$_VERSIONS_LOCK" || { echo "sync-kernel-version: ERROR — resolver failed" >&2; return 1 2>/dev/null || exit 1; }
elif [[ -z "${KERNEL_VERSION:-}" ]]; then
    _SOURCE="kernel.org"
    if ! KERNEL_VERSION="$(python3 "$_REPO_ROOT/bin/ci-resolve-trixie-inputs.py" --kernel-version)"; then
        echo "sync-kernel-version: ERROR — cannot resolve latest kernel version" >&2
        return 1 2>/dev/null || exit 1
    fi
fi

if ! [[ "$KERNEL_VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?(-rc[0-9]+)?$ ]]; then
    echo "sync-kernel-version: ERROR — invalid KERNEL_VERSION '${KERNEL_VERSION}' (source: $_SOURCE)" >&2
    return 1 2>/dev/null || exit 1
fi
: "${KERNEL_REVISION:=1}"
[[ "$KERNEL_VERSION" =~ ^([0-9]+\.[0-9]+) ]]
: "${KERNEL_SERIES:=${BASH_REMATCH[1]}}"
if ! [[ "$KERNEL_REVISION" =~ ^[0-9]+$ ]]; then
    echo "sync-kernel-version: ERROR — invalid KERNEL_REVISION '${KERNEL_REVISION}'" >&2
    return 1 2>/dev/null || exit 1
fi
if [[ -n "${KERNEL_SOURCE_COMMIT:-}" ]] && ! [[ "$KERNEL_SOURCE_COMMIT" =~ ^[0-9a-fA-F]{40}$ ]]; then
    echo "sync-kernel-version: ERROR — invalid KERNEL_SOURCE_COMMIT '${KERNEL_SOURCE_COMMIT}'" >&2
    return 1 2>/dev/null || exit 1
fi
if [[ -n "${KERNEL_SOURCE_SHA256:-}" ]] && ! [[ "$KERNEL_SOURCE_SHA256" =~ ^[0-9a-fA-F]{64}$ ]]; then
    echo "sync-kernel-version: ERROR — invalid KERNEL_SOURCE_SHA256 '${KERNEL_SOURCE_SHA256}'" >&2
    return 1 2>/dev/null || exit 1
fi
export KERNEL_VERSION KERNEL_SERIES KERNEL_REVISION
export KERNEL_SOURCE_COMMIT="${KERNEL_SOURCE_COMMIT:-}"
export KERNEL_SOURCE_SHA256="${KERNEL_SOURCE_SHA256:-}"

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    printf 'KERNEL_VERSION=%s\nKERNEL_SERIES=%s\nKERNEL_REVISION=%s\nSOURCE=%s\n' \
        "$KERNEL_VERSION" "$KERNEL_SERIES" "$KERNEL_REVISION" "$_SOURCE"
    if [[ -n "${KERNEL_SOURCE_COMMIT:-}" ]]; then
        printf 'KERNEL_SOURCE_COMMIT=%s\n' "$KERNEL_SOURCE_COMMIT"
    fi
    if [[ -n "${KERNEL_SOURCE_SHA256:-}" ]]; then
        printf 'KERNEL_SOURCE_SHA256=%s\n' "$KERNEL_SOURCE_SHA256"
    fi
fi
