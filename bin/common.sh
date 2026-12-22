#!/bin/bash
# bin/common.sh — shared environment for the CI scripts.
#
# Resolves KERNEL_VERSION/KERNEL_SERIES per the override chain in
# kernel/common/scripts/sync-kernel-version.sh.
#
# Sets and exports:
#   KERNEL_VERSION, KERNEL_SERIES, REPO_ROOT, KERNEL_SCRIPTS_DIR
#
# Safe to source repeatedly.
#
# The default|ask|vpp FLAVOR variable was removed 2026-07-26. The flavor
# split was retired on 2026-06-14 in favour of a single flavor-neutral
# dual-dataplane image (mainline/RSS at boot, FDO or VPP engaged at runtime
# per plans/DUAL-DATAPLANE.md). FLAVOR had resolved to "default" in every
# build since: no workflow set it and data/flavor.pin never existed, so every
# ask/vpp branch it guarded was unreachable.

# ── Resolve repo root ──────────────────────────────────────────────────
# Use BASH_SOURCE so this works from any CWD.
_BC_SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="${REPO_ROOT:-$(cd "$_BC_SCRIPT_DIR/.." && pwd)}"
export REPO_ROOT

# ── Kernel version resolution ─────────────────────────────────────────
KERNEL_SCRIPTS_DIR="$REPO_ROOT/kernel/common/scripts"
export KERNEL_SCRIPTS_DIR

# CI supplies its resolved kernel; local invocations resolve current upstream.
if [[ -f "$KERNEL_SCRIPTS_DIR/sync-kernel-version.sh" ]]; then
    # shellcheck source=../kernel/common/scripts/sync-kernel-version.sh
    . "$KERNEL_SCRIPTS_DIR/sync-kernel-version.sh"
fi
export KERNEL_VERSION KERNEL_SERIES KERNEL_REVISION

# ── Status banner (only when sourced from an interactive script) ──────
if [[ "${BC_QUIET:-0}" != "1" ]]; then
    echo "## bin/common.sh: KERNEL_VERSION=$KERNEL_VERSION"
fi