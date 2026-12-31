#!/bin/bash
# bin/dev-build.sh — Fast dev-loop build on the Cobalt 100 ARM64 VM.
#
# Replaces the historical "build on LXC 200" loop. Cobalt 100 is native
# aarch64 (32 cores, 125 GB RAM), so kernel builds are MUCH faster than
# the LXC 200 cross-compile path (~30 s incremental, ~2–3 min full,
# vs. ~2 min / ~8 min on LXC 200). The board's U-Boot still TFTPs/HTTPs
# from the relay (LXC 200), so after each build we rsync artefacts
# to $LXC200_HOST:/srv/tftp/ via passwordless sudo.
#
# All build steps reuse the EXACT CI scripts under bin/ci-*.sh and
# kernel/common/scripts/stage-kernel.sh — no forked build logic.
#
# Modes:
#   kernel              Stage + build kernel Image natively, push to TFTP.
#   dtb                 Rebuild board/dtb/mono-gw.dtb from DTS, push to TFTP.
#   extract <iso>       Extract vmlinuz/initrd/dtb from an ISO, push to TFTP.
#   iso-live [<iso>]    Extract live artefacts (kernel/initrd/dtb/squashfs)
#                       for the dev_boot_live U-Boot env, push to TFTP.
#                       With no arg, downloads the newest GitHub release.
#   iso                 Run bin/local-build.sh, publish the verified ISO
#                       and signature, and refresh both latest aliases.
#                       Roughly ~40 min cold, ~7 min warm caches.
#   push                Just rsync work/dev-tftp/ -> admin@LXC200:/srv/tftp/.
#   verify [opts...]    Assemble post-patch sources (linux+fdo, vyos-1x,
#                       vyos-build) and run ShellCheck, Ruff, Semgrep CE, and
#                       optional --coderabbit delta review without compiling.
#   help                This message.
#
# Environment:
#   LXC200_HOST         SSH target for TFTP server (user@host; required to push)
#   TFTP_DIR_REMOTE     Path on LXC 200             (default: /srv/tftp)
#   USE_CCACHE          1 to wire ccache (default: 1 if /usr/bin/ccache exists)
#   JOBS                make -j N                   (default: nproc)
#   SSH_KEY             SSH identity                (default: ~/.ssh/admin_key)
#   ISO_RELAY_URL       Board-facing base URL of the relay's iso/ directory,
#                       used to print the `add system image` line after `iso`
#                       (default: https://<LXC200_HOST address>/iso). A
#                       plain-HTTP relay is an explicit local opt-in; set its
#                       URL from .agents/local.md.
#
# Bench values may be set in .agents/local.env (gitignored), with lines like
#   : "${LXC200_HOST:=user@host}"
# so that the environment still wins.
#
# Local staging area: $REPO_ROOT/work/dev-tftp/  (rsync source).

set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$REPO_ROOT"

# ── Defaults ──────────────────────────────────────────────────────────
if [[ -r .agents/local.env ]]; then
    # shellcheck source=/dev/null
    source .agents/local.env
fi
LXC200_HOST="${LXC200_HOST:-}"
TFTP_DIR_REMOTE="${TFTP_DIR_REMOTE:-/srv/tftp}"
SSH_KEY="${SSH_KEY:-$HOME/.ssh/admin_key}"
ISO_RELAY_URL="${ISO_RELAY_URL:-https://${LXC200_HOST#*@}/iso}"
JOBS="${JOBS:-$(nproc)}"
USE_CCACHE="${USE_CCACHE:-1}"

# Local rsync source — single directory we sync to LXC 200.
TFTP_STAGE="$REPO_ROOT/work/dev-tftp"
mkdir -p "$TFTP_STAGE"

# ── Output helpers ────────────────────────────────────────────────────
B='\033[1m'; G='\033[32m'; Y='\033[33m'; R='\033[31m'; N='\033[0m'
hdr()  { echo -e "\n${B}━━━ $* ━━━${N}"; }
info() { echo -e "${B}[•]${N} $*"; }
ok()   { echo -e "${G}[✓]${N} $*"; }
warn() { echo -e "${Y}[!]${N} $*" >&2; }
die()  { echo -e "${R}[✗]${N} $*" >&2; exit 1; }

# ── Native build env ──────────────────────────────────────────────────
# On native aarch64 we DROP CROSS_COMPILE entirely (much faster). The CI
# scripts honour ARCH/CROSS_COMPILE from env, so just set them here.
export ARCH=arm64
if [ "$(uname -m)" = "aarch64" ]; then
    export CROSS_COMPILE=""
else
    export CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}"
    warn "Not on aarch64 — falling back to CROSS_COMPILE=$CROSS_COMPILE"
fi

# Wire ccache for kernel C compiles.
#
# 2026-08-05: point at the SAME CCACHE_DIR the real CI pipeline uses
# (.github/workflows/auto-build.yml's CCACHE_DIR: /home/vyos/cache/ccache)
# instead of ccache's own per-user default (~/.ccache, or ~root/.ccache
# under the iso mode's sudo re-exec). This machine IS the self-hosted CI
# runner (ARM64-runner2), so a local dev build and a real CI run on it
# can now share compiled-object cache even though — after the 2026-08-05
# fresh-clone fix below — they no longer share git checkouts. Compiled
# objects are content-addressed by ccache, so sharing them across two
# independently-cloned checkouts of the same source is safe; sharing
# whole git checkouts across runs is what caused this session's entire
# string of stale-state bugs, including a local-only vyos-build commit
# that silently diverged from upstream (c325427).
export CCACHE_DIR="${CCACHE_DIR:-/home/vyos/cache/ccache}"
if [ "$USE_CCACHE" = "1" ] && command -v ccache >/dev/null 2>&1; then
    export KBUILD_BUILD_TIMESTAMP="${KBUILD_BUILD_TIMESTAMP:-$(date -u +'%Y-%m-%dT%H:%M:%SZ')}"
    export CC="ccache ${CROSS_COMPILE}gcc"
    info "ccache enabled, dir=$CCACHE_DIR (stats: $(ccache -s 2>/dev/null | awk '/cache hit rate/ {print $0; exit}'))"
fi

# CI scripts expect GITHUB_WORKSPACE etc. Provide minimal shims so they
# can be invoked directly from a developer shell.
export GITHUB_WORKSPACE="$REPO_ROOT"
# Namespace these on EUID so a previous sudo-as-root run cannot leave
# /tmp/dev-gh_output owned-by-root and break a subsequent non-root run
# (and vice versa). The `iso` mode re-invokes the script under sudo, so
# both UIDs touch these in normal operation.
export GITHUB_OUTPUT="${GITHUB_OUTPUT:-/tmp/dev-gh_output.$(id -u)}"
export GITHUB_ENV="${GITHUB_ENV:-/tmp/dev-gh_env.$(id -u)}"
export GITHUB_STEP_SUMMARY="${GITHUB_STEP_SUMMARY:-/tmp/dev-gh_step_summary.$(id -u)}"
: > "$GITHUB_OUTPUT"; : > "$GITHUB_ENV"; : > "$GITHUB_STEP_SUMMARY"

# Resolve kernel version/revision via sync-kernel-version.sh (single source of
# truth shared with stage-kernel.sh and bin/common.sh; honors env overrides).
# shellcheck source=../kernel/common/scripts/sync-kernel-version.sh
. "$REPO_ROOT/kernel/common/scripts/sync-kernel-version.sh"
KVER="$KERNEL_VERSION"
KREV="$KERNEL_REVISION"
KSRC="$REPO_ROOT/work/linux-$KVER"

# ── SSH/rsync wrappers ────────────────────────────────────────────────
SSH_OPTS=(-i "$SSH_KEY" -o BatchMode=yes -o StrictHostKeyChecking=accept-new)
ssh_lxc()  { ssh "${SSH_OPTS[@]}" "$LXC200_HOST" "$@"; }
rsync_lxc() {
    rsync -e "ssh ${SSH_OPTS[*]}" --rsync-path="sudo rsync" "$@"
}

check_lxc_reachable() {
    [[ -n "$LXC200_HOST" ]] || die "LXC200_HOST is not set (environment or .agents/local.env)."
    if ! ssh -o ConnectTimeout=5 "${SSH_OPTS[@]}" "$LXC200_HOST" true 2>/dev/null; then
        die "Cannot reach LXC 200 at $LXC200_HOST (key=$SSH_KEY). \
Check that the VM has LAN/Tailscale connectivity to it and that \
$SSH_KEY is authorised on the LXC."
    fi
}

# ── push: rsync staging dir to /srv/tftp on LXC 200 ───────────────────
cmd_push() {
    hdr "Pushing $TFTP_STAGE → $LXC200_HOST:$TFTP_DIR_REMOTE"
    check_lxc_reachable
    if [ -z "$(ls -A "$TFTP_STAGE" 2>/dev/null)" ]; then
        warn "$TFTP_STAGE is empty — nothing to push"
        return 0
    fi
    rsync_lxc -av --info=progress2 "$TFTP_STAGE/" "$LXC200_HOST:$TFTP_DIR_REMOTE/"
    ok "Push complete"
    info "Now from U-Boot console:  run dev_boot   (or: run dev_boot_live)"
}

# ── kernel: stage + build + push ──────────────────────────────────────
cmd_kernel() {
    [ "${STAGE_ONLY:-0}" != "1" ] || die "STAGE_ONLY=1 cannot be used for a kernel build"
    hdr "Stage kernel tree (KERNEL=$KVER)"
    # stage-kernel.sh handles patches, file injection, defconfig fragment
    # merge AND `make olddefconfig` — it is the single source of truth for
    # producing a ready-to-build kernel tree. We do NOT run ci-setup-kernel.sh
    # here: that script writes into the vyos-build checkout (which is
    # root-owned and only meaningful for the package-build pipeline) and is
    # redundant with stage-kernel.sh for direct `make Image` builds.
    bash bin/ci-stage-kernel.sh

    [ -d "$KSRC" ] || die "Staged kernel tree not at $KSRC (stage-kernel.sh failed?)"

    hdr "Building kernel (native arm64, -j$JOBS)"
    local _T0=$SECONDS
    # LOCALVERSION=-<KREV>-vyos is MANDATORY — it is the vermagic suffix every
    # released kernel uses (build-kernel.sh default, CI ships `*-<rev>-vyos`
    # .deb packages). Without it the dev-built kernel reports `6.18.31+`
    # which mismatches every signed -vyos OOT module and breaks fdo.ko
    # insmod on the DUT (kernel LOCALVERSION invariant).
    (
        cd "$KSRC"
        make ARCH="$ARCH" LOCALVERSION="-${KREV}-vyos" -j"$JOBS" Image
    )
    ok "Kernel built in $(( SECONDS - _T0 ))s"

    local img="$KSRC/arch/arm64/boot/Image"
    [ -f "$img" ] || die "Image not produced at $img"
    cp "$img" "$TFTP_STAGE/vmlinuz"
    ok "vmlinuz staged ($(du -h "$TFTP_STAGE/vmlinuz" | cut -f1))"

    # DTB always rebuilt alongside kernel for consistency.
    _rebuild_dtb

    cmd_push
}

_rebuild_dtb() {
    hdr "Compiling LS1046A board DTB"
    bash bin/ci-compile-mono-dtb.sh
    [ -f board/dtb/mono-gw.dtb ] || die "ci-compile-mono-dtb.sh produced no DTB"
    cp board/dtb/mono-gw.dtb "$TFTP_STAGE/mono-gw.dtb"
    ok "mono-gw.dtb staged ($(du -h "$TFTP_STAGE/mono-gw.dtb" | cut -f1))"
}

cmd_dtb() {
    _rebuild_dtb
    cmd_push
}

# ── extract / iso-live: pull artefacts out of an ISO ──────────────────
_find_iso() {
    local explicit="${1:-}"
    if [ -n "$explicit" ]; then
        [ -f "$explicit" ] || die "ISO not found: $explicit"
        echo "$explicit"
        return
    fi
    # Newest local ISO under /tmp or repo root.
    local cand
    cand=$(ls -1t /tmp/vyos-*-arm64.iso "$REPO_ROOT"/vyos-*-arm64.iso 2>/dev/null | head -1 || true)
    if [ -n "$cand" ]; then
        echo "$cand"
        return
    fi
    # Fall back to gh release.
    command -v gh >/dev/null || die "No local ISO and gh not installed — pass <iso> explicitly"
    info "Downloading newest GitHub release ISO …"
    cand=$(gh release view --repo hw-offload/vyos-ls1046a-build --json assets \
            --jq '.assets[] | select(.name|endswith("-arm64.iso")) | .name' | head -1)
    [ -n "$cand" ] || die "Could not find an ISO asset in the latest release"
    if [ ! -f "/tmp/$cand" ]; then
        gh release download --repo hw-offload/vyos-ls1046a-build --pattern "$cand" --dir /tmp
    fi
    echo "/tmp/$cand"
}

_extract_from_iso() {
    # $1 = iso path, $2 = "boot" (vmlinuz/initrd/dtb only) or "live" (also squashfs)
    local iso="$1" mode="$2"
    info "Source ISO: $iso"
    local tmp; tmp=$(mktemp -d)
    # shellcheck disable=SC2064 # expand local tmp path eagerly at registration
    trap "rm -rf '$tmp'" RETURN

    # xorriso extracts the ISO9660 contents without root/loop mount.
    info "Extracting via xorriso …"
    xorriso -osirrox on -indev "$iso" \
        -extract /live/vmlinuz       "$tmp/vmlinuz" \
        -extract /live/initrd.img    "$tmp/initrd.img" \
        -extract /mono-gw.dtb         "$tmp/mono-gw.dtb" \
        2>/dev/null

    [ -f "$tmp/vmlinuz" ]    || die "ISO has no /live/vmlinuz"
    [ -f "$tmp/initrd.img" ] || die "ISO has no /live/initrd.img"
    [ -f "$tmp/mono-gw.dtb" ] || warn "ISO has no /mono-gw.dtb (legacy ISO?) — keeping existing TFTP copy"

    cp "$tmp/vmlinuz"    "$TFTP_STAGE/vmlinuz"
    cp "$tmp/initrd.img" "$TFTP_STAGE/initrd.img"
    [ -f "$tmp/mono-gw.dtb" ] && cp "$tmp/mono-gw.dtb" "$TFTP_STAGE/mono-gw.dtb"

    if [ "$mode" = "live" ]; then
        xorriso -osirrox on -indev "$iso" \
            -extract /live/filesystem.squashfs "$tmp/filesystem.squashfs" 2>/dev/null
        [ -f "$tmp/filesystem.squashfs" ] || die "ISO has no /live/filesystem.squashfs"
        cp "$tmp/filesystem.squashfs" "$TFTP_STAGE/filesystem.squashfs"
        ok "Staged: vmlinuz, initrd.img, mono-gw.dtb, filesystem.squashfs"
    else
        ok "Staged: vmlinuz, initrd.img, mono-gw.dtb"
    fi
}

cmd_extract() {
    local iso; iso=$(_find_iso "${1:-}")
    hdr "Extract boot artefacts from ISO"
    _extract_from_iso "$iso" boot
    cmd_push
}

cmd_iso_live() {
    local iso; iso=$(_find_iso "${1:-}")
    hdr "Extract live-boot artefacts from ISO (kernel + initrd + DTB + squashfs)"
    _extract_from_iso "$iso" live
    cmd_push
    info "On the board's U-Boot console:  run dev_boot_live"
    info "(squashfs is served via HTTP by LXC 200 on :8080)"
}

# ── iso: full ISO build via bin/local-build.sh + publish to LXC 200 ───
#
# Builds the ISO locally using the same CI script chain that
# self-hosted CI uses, then rsyncs the verified .iso and .minisig to
# admin@LXC200:/srv/tftp/iso/ so the running board can pull it with
#   add system image $ISO_RELAY_URL/<file>.iso
# Both latest.iso and latest.iso.minisig point to the just-built pair.
#
# Requires sudo on this VM (local-build.sh installs host build-deps).
cmd_iso() {
    hdr "Full ISO build via bin/local-build.sh"

    if [ "$(id -u)" -ne 0 ]; then
        info "local-build.sh installs apt packages — re-invoking under sudo"
        # Preserve auth env across the sudo boundary.
        exec sudo --preserve-env=LXC200_HOST,TFTP_DIR_REMOTE,SSH_KEY,ISO_RELAY_URL,JOBS,USE_CCACHE,CCACHE_DIR \
            HOME="$HOME" bash "$0" iso "$@"
    fi

    [[ -f "$REPO_ROOT/data/vyos-ls1046a.minisign.key" ]] \
        || die "A Minisign signing key is required to publish an installable ISO"
    check_lxc_reachable

    # Clean any stale ISO so the post-build `ls` picks up only the new one.
    rm -f "$REPO_ROOT"/vyos-*-arm64.iso "$REPO_ROOT"/vyos-*-arm64.iso.minisig

    local _T0=$SECONDS
    bash "$REPO_ROOT/bin/local-build.sh"
    ok "ISO build finished in $(( SECONDS - _T0 ))s"

    # The build leaves exactly one ISO at the repo root; pick it up.
    local iso
    iso=$(ls -1t "$REPO_ROOT"/vyos-*-arm64.iso 2>/dev/null | head -1)
    [ -n "$iso" ] && [ -f "$iso" ] \
        || die "No ISO matching vyos-*-arm64.iso at $REPO_ROOT"
    local iso_name; iso_name=$(basename "$iso")
    info "Built: $iso_name ($(du -h "$iso" | cut -f1))"

    [[ -f "$iso.minisig" ]] || die "Missing ISO signature: $iso.minisig"
    minisign -Vm "$iso" -x "$iso.minisig" \
        -p "$REPO_ROOT/data/vyos-ls1046a.minisign.pub" || die "ISO signature verification failed"

    local remote_dir="$TFTP_DIR_REMOTE/iso" remote_cmd
    hdr "Publishing to $LXC200_HOST:$remote_dir/"
    printf -v remote_cmd 'sudo install -d -m 0755 -o admin -g admin -- %q' "$remote_dir"
    ssh_lxc "$remote_cmd" || die "Could not prepare ISO relay directory"
    rsync_lxc -av --info=progress2 -- "$iso" "$iso.minisig" "$LXC200_HOST:$remote_dir/" \
        || die "Could not upload the ISO and signature"
    printf -v remote_cmd 'sudo ln -sfn -- %q %q && sudo ln -sfn -- %q %q' \
        "$iso_name.minisig" "$remote_dir/latest.iso.minisig" "$iso_name" "$remote_dir/latest.iso"
    ssh_lxc "$remote_cmd" || die "Could not refresh the latest ISO and signature aliases"
    ok "Published"

    local relay_url="${ISO_RELAY_URL%/}"
    [[ "$relay_url" == https://* ]] \
        || warn "ISO_RELAY_URL is not HTTPS; cancel the install unless VyOS validates the .minisig"
    echo
    info "On the running board:"
    echo "    add system image $relay_url/$iso_name"
    info "Or via the stable 'latest' alias:"
    echo "    add system image $relay_url/latest.iso"
}

# ── Dispatch ──────────────────────────────────────────────────────────
case "${1:-help}" in
    kernel)     shift; cmd_kernel    "$@" ;;
    dtb)        shift; cmd_dtb       "$@" ;;
    extract)    shift; cmd_extract   "$@" ;;
    iso-live)   shift; cmd_iso_live  "$@" ;;
    iso)        shift; cmd_iso       "$@" ;;
    push)       shift; cmd_push      "$@" ;;
    verify)     shift; exec bash "$REPO_ROOT/bin/verify-assembled.sh" "$@" ;;
    help|-h|--help)
        # Print only the leading header comment block (lines starting with #).
        awk 'NR>1 && /^#/{sub(/^# ?/,""); print; next} NR>1{exit}' "$0"
        ;;
    *)
        die "Unknown mode: $1   (try: $0 help)"
        ;;
esac
