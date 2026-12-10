#!/usr/bin/env bash
# sync-kernel-version.sh — resolve KERNEL_VERSION / KERNEL_SERIES / KERNEL_REVISION.
#
# trixie branch: there is no kernel pin. The value comes from the versions.lock
# resolver (latest Linux 7.x stable or RC on kernel.org) unless KERNEL_VERSION
# is already set in the environment, which always wins.
#
# Source it:   . kernel/common/scripts/sync-kernel-version.sh
# Or run it:   bash kernel/common/scripts/sync-kernel-version.sh   # prints values
# A vyos-build checkout's data/defaults.toml is never a source: CI writes the
# resolved version into it (bin/ci-setup-vyos-build.sh) so its consumers agree.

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
    _SOURCE="kernel.org (latest 7.x)"
fi

# shellcheck source=../../../versions.lock
. "$_VERSIONS_LOCK" || { echo "sync-kernel-version: ERROR — resolver failed" >&2; return 1 2>/dev/null || exit 1; }

if ! [[ "$KERNEL_VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?(-rc[0-9]+)?$ ]]; then
    echo "sync-kernel-version: ERROR — invalid KERNEL_VERSION '${KERNEL_VERSION}' (source: $_SOURCE)" >&2
    return 1 2>/dev/null || exit 1
fi
if ! [[ "$KERNEL_REVISION" =~ ^[0-9]+$ ]]; then
    echo "sync-kernel-version: ERROR — invalid KERNEL_REVISION '${KERNEL_REVISION}'" >&2
    return 1 2>/dev/null || exit 1
fi
export KERNEL_VERSION KERNEL_SERIES KERNEL_REVISION

if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    printf 'KERNEL_VERSION=%s\nKERNEL_SERIES=%s\nKERNEL_REVISION=%s\nSOURCE=%s\n' \
        "$KERNEL_VERSION" "$KERNEL_SERIES" "$KERNEL_REVISION" "$_SOURCE"
fi
