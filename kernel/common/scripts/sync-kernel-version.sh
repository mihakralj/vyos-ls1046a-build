#!/usr/bin/env bash
# sync-kernel-version.sh — resolve KERNEL_VERSION / KERNEL_SERIES / KERNEL_REVISION
# from versions.lock, the only kernel pin (T-FR-C1/C2), and compare or update
# it against live upstream vyos-build rolling on request.
#
# Source this from any pipeline script that needs the current upstream pin:
#   . kernel/common/scripts/sync-kernel-version.sh
#   echo "Building kernel ${KERNEL_VERSION}-${KERNEL_REVISION}-vyos"
#
# Or run directly:
#   bash kernel/common/scripts/sync-kernel-version.sh                    # prints resolved values
#   bash kernel/common/scripts/sync-kernel-version.sh --check            # exits 1 on mismatch with versions.lock
#   bash kernel/common/scripts/sync-kernel-version.sh --update           # rewrites versions.lock in place
#   bash kernel/common/scripts/sync-kernel-version.sh --fetch --update   # fetches live upstream rolling/data/defaults.toml first
#   bash kernel/common/scripts/sync-kernel-version.sh --fetch --check    # compares versions.lock against live upstream
#
# Override hierarchy (highest precedence first):
#   1. KERNEL_VERSION already set in env        → respected, no override
#   2. --fetch / SYNC_FETCH_UPSTREAM=1          → live vyos/vyos-build rolling/data/defaults.toml
#   3. versions.lock pin                        → what every build uses
# A vyos-build checkout's data/defaults.toml is never a source: CI writes the
# resolved pin into it (bin/ci-setup-vyos-build.sh) so its consumers agree.

set -euo pipefail

_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
_REPO_ROOT="$(cd "$_SCRIPT_DIR/../../.." && pwd)"
_VERSIONS_LOCK="${VERSIONS_LOCK:-$_REPO_ROOT/versions.lock}"
_UPSTREAM_URL="${VYOS_UPSTREAM_DEFAULTS_URL:-https://raw.githubusercontent.com/vyos/vyos-build/rolling/data/defaults.toml}"

# ── Parse CLI args before resolution (only when executed directly) ─────
_IS_CLI=0
_CLI_CMD="print"
_FETCH_UPSTREAM="${SYNC_FETCH_UPSTREAM:-0}"
if [[ "${BASH_SOURCE[0]}" == "${0}" ]]; then
    _IS_CLI=1
    _CMD_SET=0
    for _arg in "$@"; do
        case "$_arg" in
            --fetch|fetch)
                _FETCH_UPSTREAM=1
                ;;
            print|--check|check|--update|update)
                if [[ "$_CMD_SET" == "1" ]]; then
                    echo "usage: $0 [--fetch] [print|--check|--update]" >&2
                    exit 2
                fi
                _CLI_CMD="$_arg"
                _CMD_SET=1
                ;;
            -h|--help)
                echo "usage: $0 [--fetch] [print|--check|--update]"
                exit 0
                ;;
            *)
                echo "usage: $0 [--fetch] [print|--check|--update]" >&2
                exit 2
                ;;
        esac
    done
fi

# ── Helpers ────────────────────────────────────────────────────────────
_extract_toml_field() {
    local field="$1" toml="$2"
    [[ -f "$toml" ]] || return 1
    awk -F'"' -v f="$field" '$0 ~ "^[[:space:]]*" f "[[:space:]]*=" { print $2; exit }' "$toml"
}

_extract_lock_field() {
    local field="$1" lock="$2"
    [[ -f "$lock" ]] || return 1
    awk -F'[:=}]' -v f="$field" '$0 ~ f ":=" { gsub(/"/, "", $4); print $4; exit }' "$lock"
}

_valid_kver() {
    [[ "$1" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?(-rc[0-9]+)?$ ]]
}

_derive_kseries() {
    local v="$1"
    if [[ "$v" =~ ^([0-9]+\.[0-9]+) ]]; then
        printf '%s\n' "${BASH_REMATCH[1]}"
        return 0
    fi
    return 1
}

_valid_krev() {
    [[ "$1" =~ ^[0-9]+$ ]]
}

_valid_sha1() {
    [[ "$1" =~ ^[0-9a-fA-F]{40}$ ]]
}

_valid_sha256() {
    [[ "$1" =~ ^[0-9a-fA-F]{64}$ ]]
}

# ── Resolve the authoritative value ───────────────────────────────────
_UPSTREAM_KVER=""
_TOML_KREV=""
_FETCHED_TMP=""

if [[ -n "${KERNEL_VERSION:-}" ]]; then
    _UPSTREAM_KVER="$KERNEL_VERSION"
    _SOURCE="env"
elif [[ "$_FETCH_UPSTREAM" == "1" ]]; then
    _FETCHED_TMP="$(mktemp)"
    if ! curl -fsSL --max-time 15 "$_UPSTREAM_URL" -o "$_FETCHED_TMP"; then
        rm -f "$_FETCHED_TMP"
        echo "sync-kernel-version: ERROR — failed to fetch $_UPSTREAM_URL" >&2
        return 1 2>/dev/null || exit 1
    fi
    _UPSTREAM_KVER="$(_extract_toml_field kernel_version "$_FETCHED_TMP" 2>/dev/null || true)"
    _TOML_KREV="$(_extract_toml_field kernel_revision "$_FETCHED_TMP" 2>/dev/null || true)"
    rm -f "$_FETCHED_TMP"
    if ! _valid_kver "$_UPSTREAM_KVER"; then
        echo "sync-kernel-version: ERROR — invalid kernel_version '${_UPSTREAM_KVER}' in $_UPSTREAM_URL" >&2
        return 1 2>/dev/null || exit 1
    fi
    if [[ -n "$_TOML_KREV" ]] && ! _valid_krev "$_TOML_KREV"; then
        echo "sync-kernel-version: ERROR — invalid kernel_revision '${_TOML_KREV}' in $_UPSTREAM_URL" >&2
        return 1 2>/dev/null || exit 1
    fi
    _SOURCE="upstream ($_UPSTREAM_URL)"
elif _UPSTREAM_KVER="$(_extract_lock_field KERNEL_VERSION "$_VERSIONS_LOCK" 2>/dev/null || true)" && [[ -n "$_UPSTREAM_KVER" ]]; then
    _SOURCE="versions.lock"
else
    echo "sync-kernel-version: ERROR — could not determine KERNEL_VERSION" >&2
    echo "  tried env KERNEL_VERSION and $_VERSIONS_LOCK" >&2
    return 1 2>/dev/null || exit 1
fi

if ! _valid_kver "$_UPSTREAM_KVER"; then
    echo "sync-kernel-version: ERROR — invalid KERNEL_VERSION '${_UPSTREAM_KVER}' (source: $_SOURCE)" >&2
    return 1 2>/dev/null || exit 1
fi

# Derive series (X.Y) from full version (X.Y.Z, X.Y-rcN, or X.Y.0-rcN)
_UPSTREAM_SERIES="$(_derive_kseries "$_UPSTREAM_KVER")"

# Optional source provenance pins (T-FR-C2): validated fail-closed if set.
if [[ -z "${KERNEL_SOURCE_COMMIT:-}" ]]; then
    KERNEL_SOURCE_COMMIT="$(_extract_lock_field KERNEL_SOURCE_COMMIT "$_VERSIONS_LOCK" 2>/dev/null || true)"
fi
if [[ -n "${KERNEL_SOURCE_COMMIT:-}" ]] && ! _valid_sha1 "$KERNEL_SOURCE_COMMIT"; then
    echo "sync-kernel-version: ERROR — invalid KERNEL_SOURCE_COMMIT '${KERNEL_SOURCE_COMMIT}'" >&2
    return 1 2>/dev/null || exit 1
fi
if [[ -z "${KERNEL_SOURCE_SHA256:-}" ]]; then
    KERNEL_SOURCE_SHA256="$(_extract_lock_field KERNEL_SOURCE_SHA256 "$_VERSIONS_LOCK" 2>/dev/null || true)"
fi
if [[ -n "${KERNEL_SOURCE_SHA256:-}" ]] && ! _valid_sha256 "$KERNEL_SOURCE_SHA256"; then
    echo "sync-kernel-version: ERROR — invalid KERNEL_SOURCE_SHA256 '${KERNEL_SOURCE_SHA256}'" >&2
    return 1 2>/dev/null || exit 1
fi

# Export for any caller that sourced us
export KERNEL_VERSION="$_UPSTREAM_KVER"
export KERNEL_SERIES="$_UPSTREAM_SERIES"
export KERNEL_SOURCE_COMMIT="${KERNEL_SOURCE_COMMIT:-}"
export KERNEL_SOURCE_SHA256="${KERNEL_SOURCE_SHA256:-}"

# VyOS internal kernel revision (vyos-build T9591): the release string is
# <kernel_version>-<kernel_revision>-vyos, e.g. 6.18.64-1-vyos.
# Same precedence as the version: env, fetched upstream, versions.lock, then 1.
if [[ -z "${KERNEL_REVISION:-}" ]]; then
    KERNEL_REVISION="$_TOML_KREV"
    [[ -n "${KERNEL_REVISION:-}" ]] || KERNEL_REVISION="$(_extract_lock_field KERNEL_REVISION "$_VERSIONS_LOCK" 2>/dev/null || true)"
    KERNEL_REVISION="${KERNEL_REVISION:-1}"
fi
if ! _valid_krev "$KERNEL_REVISION"; then
    echo "sync-kernel-version: ERROR — invalid KERNEL_REVISION '${KERNEL_REVISION}'" >&2
    return 1 2>/dev/null || exit 1
fi
export KERNEL_REVISION

# ── CLI mode (only when not sourced) ──────────────────────────────────
if [[ "$_IS_CLI" == "1" ]]; then
    case "$_CLI_CMD" in
        print|"")
            printf 'KERNEL_VERSION=%s\nKERNEL_SERIES=%s\nKERNEL_REVISION=%s\nSOURCE=%s\n' \
                "$KERNEL_VERSION" "$KERNEL_SERIES" "$KERNEL_REVISION" "$_SOURCE"
            if [[ -n "${KERNEL_SOURCE_COMMIT:-}" ]]; then
                printf 'KERNEL_SOURCE_COMMIT=%s\n' "$KERNEL_SOURCE_COMMIT"
            fi
            if [[ -n "${KERNEL_SOURCE_SHA256:-}" ]]; then
                printf 'KERNEL_SOURCE_SHA256=%s\n' "$KERNEL_SOURCE_SHA256"
            fi
            ;;
        --check|check)
            lock_kver="$(_extract_lock_field KERNEL_VERSION "$_VERSIONS_LOCK" 2>/dev/null || echo "")"
            lock_kseries="$(_extract_lock_field KERNEL_SERIES "$_VERSIONS_LOCK" 2>/dev/null || echo "")"
            lock_krev="$(_extract_lock_field KERNEL_REVISION "$_VERSIONS_LOCK" 2>/dev/null || echo "")"
            if [[ "$lock_kver" == "$KERNEL_VERSION" && "$lock_kseries" == "$KERNEL_SERIES" && "$lock_krev" == "$KERNEL_REVISION" ]]; then
                echo "OK — versions.lock matches upstream (${KERNEL_VERSION}-${KERNEL_REVISION}, source: $_SOURCE)"
                exit 0
            else
                echo "MISMATCH — versions.lock=${lock_kver}-${lock_krev} (series ${lock_kseries})  upstream=${KERNEL_VERSION}-${KERNEL_REVISION} (series ${KERNEL_SERIES}, source: $_SOURCE)"
                echo "  run: bash kernel/common/scripts/sync-kernel-version.sh --fetch --update"
                exit 1
            fi
            ;;
        --update|update)
            lock_kver="$(_extract_lock_field KERNEL_VERSION "$_VERSIONS_LOCK" 2>/dev/null || echo "")"
            lock_kseries="$(_extract_lock_field KERNEL_SERIES "$_VERSIONS_LOCK" 2>/dev/null || echo "")"
            lock_krev="$(_extract_lock_field KERNEL_REVISION "$_VERSIONS_LOCK" 2>/dev/null || echo "")"
            if [[ "$lock_kver" == "$KERNEL_VERSION" && "$lock_kseries" == "$KERNEL_SERIES" && "$lock_krev" == "$KERNEL_REVISION" ]]; then
                echo "versions.lock already at ${KERNEL_VERSION}-${KERNEL_REVISION} — no changes"
                exit 0
            fi
            # Rewrite pinned version, series, and revision in place
            sed -i \
                -e "s|^: \"\${KERNEL_VERSION:=.*}\"|: \"\${KERNEL_VERSION:=$KERNEL_VERSION}\"|" \
                -e "s|^: \"\${KERNEL_SERIES:=.*}\"|: \"\${KERNEL_SERIES:=$KERNEL_SERIES}\"|" \
                -e "s|^: \"\${KERNEL_REVISION:=.*}\"|: \"\${KERNEL_REVISION:=$KERNEL_REVISION}\"|" \
                "$_VERSIONS_LOCK"
            echo "versions.lock updated: ${lock_kver}-${lock_krev} → ${KERNEL_VERSION}-${KERNEL_REVISION} (source: $_SOURCE)"
            ;;
    esac
fi
