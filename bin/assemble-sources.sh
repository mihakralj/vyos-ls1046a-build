#!/usr/bin/env bash
# assemble-sources.sh — Materialize the complete post-patch, pre-compile source
# trees (linux + fdo.ko, vyos-1x, vyos-build + includes.chroot) as git repos
# tagged with:
#   verify-base       pristine upstream checkout before any LS1046A changes
#   verify-assembled  final source after overlays, --3way patches, F_*.py fixups,
#                     and Kconfig resolution (ready to verify or compile)
#   verify-baseline   (optional, --with-baseline) final assembled source built
#                     from a baseline git ref of this repo (e.g. origin/main on
#                     rolling, or HEAD^1 on main) for net-delta CodeRabbit review
#
# Reuses bin/ci-setup-vyos1x.sh, bin/ci-setup-kernel.sh, and
# bin/ci-setup-vyos-build.sh directly against an isolated staging workspace so
# patch selection, fixup ordering, and Kconfig checks never drift from CI.
#
# Usage:
#   bin/assemble-sources.sh [options]
#
# Options:
#   --out DIR             Output workspace (default: $REPO_ROOT/work/assembled)
#   --pinned              Use resolved build inputs instead of querying live
#                         rolling HEADs
#   --skip-kconfig        Skip kernel merge_config.sh / olddefconfig check
#   --with-baseline [REF] Also assemble baseline REF into tag `verify-baseline`
#                         (auto-detects origin/main, main, or HEAD^1 if omitted)
#   --source-ref REF      Assemble from committed git REF instead of working tree
#   --only LIST           Comma-separated subset: vyos-build,vyos-1x,linux
#   -h, --help            Show this help
# shellcheck disable=SC2030,SC2031
set -euo pipefail

# Bypass any root-owned ~/.cache/ccache left by privileged build jobs when
# running Kconfig / syntax probes unprivileged on self-hosted runners.
export CCACHE_DISABLE=1

# The tags and commits here are scratch. A user's tag.gpgsign would make every
# plain `git tag` open an editor, and commit.gpgsign would sign with their key.
export GIT_CONFIG_COUNT=2
export GIT_CONFIG_KEY_0=tag.gpgsign GIT_CONFIG_VALUE_0=false
export GIT_CONFIG_KEY_1=commit.gpgsign GIT_CONFIG_VALUE_1=false

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
OUT_DIR="${REPO_ROOT}/work/assembled"
PINNED=0
SKIP_KCONFIG=0
WITH_BASELINE=0
BASELINE_REF=""
SOURCE_REF=""
ONLY_SET="vyos-build,vyos-1x,linux"

while [[ "$#" -gt 0 ]]; do
    case "$1" in
        --out)
            OUT_DIR="${2:?--out requires DIR}"
            shift 2
            ;;
        --pinned)
            PINNED=1
            shift
            ;;
        --skip-kconfig)
            SKIP_KCONFIG=1
            shift
            ;;
        --with-baseline)
            WITH_BASELINE=1
            if [[ "$#" -gt 1 ]] && [[ ! "$2" =~ ^-- ]]; then
                BASELINE_REF="$2"
                shift 2
            else
                shift
            fi
            ;;
        --only)
            ONLY_SET="${2:?--only requires comma-separated list}"
            shift 2
            ;;
        --source-ref)
            SOURCE_REF="${2:?--source-ref requires git REF}"
            shift 2
            ;;
        -h|--help)
            sed -n '2,28p' "$0" | sed 's/^# \?//'
            exit 0
            ;;
        *)
            echo "ERROR: unknown option '$1' (try --help)" >&2
            exit 2
            ;;
    esac
done

want_tree() {
    [[ ",${ONLY_SET}," == *",$1,"* ]]
}

mkdir -p "$OUT_DIR"
OUT_DIR="$(cd "$OUT_DIR" && pwd)"
CACHE_BASE="${VERIFY_CACHE_DIR:-${XDG_CACHE_HOME:-${HOME:-/tmp}/.cache}}/vyos-verify-git"
mkdir -p "$CACHE_BASE"

hdr() { printf '\n=== %s ===\n' "$*"; }

run_logged() {
    local logfile="$1"
    shift
    if ! "$@" >"$logfile" 2>&1; then
        echo "ERROR: command failed ($*); last 60 lines of $logfile:" >&2
        tail -n 60 "$logfile" >&2 || true
        return 1
    fi
}

git_commit_all() {
    local repo="$1" msg="$2"
    git -C "$repo" -c user.email=verify@local -c user.name=verify add -A
    git -C "$repo" -c user.email=verify@local -c user.name=verify commit -q --allow-empty -m "$msg"
}

# ── Load resolved kernel inputs ──────────────────────────────────────
# shellcheck disable=SC1091
. "$REPO_ROOT/kernel/common/scripts/sync-kernel-version.sh"
: "${RELEASE_CHANNEL:=${DEBIAN_DIST:-trixie}}"

resolve_default_baseline_ref() {
    local branch head_sha main_sha
    if [[ "$(git -C "$REPO_ROOT" rev-parse --is-shallow-repository 2>/dev/null || echo false)" == "true" ]]; then
        git -C "$REPO_ROOT" fetch -q --deepen=20 origin 2>/dev/null || true
    fi
    branch="$(git -C "$REPO_ROOT" rev-parse --abbrev-ref HEAD 2>/dev/null || echo "")"
    head_sha="$(git -C "$REPO_ROOT" rev-parse HEAD 2>/dev/null || echo "")"

    # rolling merges into main, so compare rolling against origin/main.
    # trixie is an independent Debian 13 + mainline-kernel track, so compare
    # trixie (and main) against HEAD^1 on the same kernel series.
    if [[ "$RELEASE_CHANNEL" == "rolling" ]] && [[ "$branch" != "trixie" ]]; then
        if ! git -C "$REPO_ROOT" rev-parse --verify -q 'origin/main^{commit}' >/dev/null 2>&1; then
            git -C "$REPO_ROOT" fetch -q origin main:refs/remotes/origin/main 2>/dev/null || true
        fi
        if git -C "$REPO_ROOT" rev-parse --verify -q 'origin/main^{commit}' >/dev/null 2>&1; then
            main_sha="$(git -C "$REPO_ROOT" rev-parse 'origin/main^{commit}')"
            if [[ "$branch" != "main" ]] && ! git -C "$REPO_ROOT" merge-base --is-ancestor "$head_sha" "$main_sha" 2>/dev/null; then
                echo "origin/main"
                return 0
            fi
        fi
        if git -C "$REPO_ROOT" rev-parse --verify -q 'main^{commit}' >/dev/null 2>&1; then
            main_sha="$(git -C "$REPO_ROOT" rev-parse 'main^{commit}')"
            if [[ "$branch" != "main" ]] && ! git -C "$REPO_ROOT" merge-base --is-ancestor "$head_sha" "$main_sha" 2>/dev/null; then
                echo "main"
                return 0
            fi
        fi
    fi
    if git -C "$REPO_ROOT" rev-parse --verify -q 'HEAD^1^{commit}' >/dev/null 2>&1; then
        echo "HEAD^1"
        return 0
    fi
    return 1
}

if [[ "$WITH_BASELINE" -eq 1 ]] && [[ -z "$BASELINE_REF" ]]; then
    BASELINE_REF="$(resolve_default_baseline_ref || true)"
    if [[ -z "$BASELINE_REF" ]]; then
        echo "WARN: could not auto-resolve baseline ref; skipping verify-baseline assembly" >&2
        WITH_BASELINE=0
    fi
fi
if [[ "$WITH_BASELINE" -eq 1 ]]; then
    if ! git -C "$REPO_ROOT" rev-parse --verify -q "${BASELINE_REF}^{commit}" >/dev/null 2>&1; then
        echo "WARN: baseline ref '${BASELINE_REF}' not present locally; fetching origin/main..." >&2
        git -C "$REPO_ROOT" fetch -q origin main:refs/remotes/origin/main 2>/dev/null || true
    fi
    if ! git -C "$REPO_ROOT" rev-parse --verify -q "${BASELINE_REF}^{commit}" >/dev/null 2>&1; then
        echo "WARN: baseline ref '${BASELINE_REF}' unavailable; skipping verify-baseline assembly" >&2
        WITH_BASELINE=0
    fi
fi

# ── Resolve upstream pins matching auto-build.yml ─────────────────────
RESOLVED_VB_COMMIT="${VYOS_BUILD_COMMIT:-}"
if [[ "$PINNED" -eq 0 ]] && [[ "$RELEASE_CHANNEL" == "rolling" || "$RELEASE_CHANNEL" == "trixie" ]]; then
    live_vb="$(git ls-remote https://github.com/vyos/vyos-build.git refs/heads/rolling 2>/dev/null | awk '{print $1}' | head -1 || true)"
    if [[ "$live_vb" =~ ^[0-9a-f]{40}$ ]]; then
        RESOLVED_VB_COMMIT="$live_vb"
    fi
fi
if [[ ! "$RESOLVED_VB_COMMIT" =~ ^[0-9a-f]{40}$ ]]; then
    echo "ERROR: VYOS_BUILD_COMMIT must resolve to a full commit SHA" >&2
    exit 1
fi

PINNED_VYOS1X_COMMIT="${VYOS1X_COMMIT:-}"
if [[ -z "$PINNED_VYOS1X_COMMIT" && -f "$REPO_ROOT/bin/ci-setup-vyos1x.sh" ]]; then
    PINNED_VYOS1X_COMMIT="$(sed -n 's/^VYOS1X_COMMIT=\([0-9a-f]\{40\}\)$/\1/p' "$REPO_ROOT/bin/ci-setup-vyos1x.sh" | head -1)"
fi
RESOLVED_VYOS1X_COMMIT="$PINNED_VYOS1X_COMMIT"
if [[ "$PINNED" -eq 0 ]]; then
    live_v1x="$(git ls-remote https://github.com/vyos/vyos-1x.git refs/heads/rolling 2>/dev/null | awk '{print $1}' | head -1 || true)"
    if [[ "$live_v1x" =~ ^[0-9a-f]{40}$ ]]; then
        RESOLVED_VYOS1X_COMMIT="$live_v1x"
    fi
fi
if [[ ! "$RESOLVED_VYOS1X_COMMIT" =~ ^[0-9a-f]{40}$ ]]; then
    echo "ERROR: VYOS1X_COMMIT must resolve to a full commit SHA" >&2
    exit 1
fi

# ── Step 1: Prepare cached upstream bare mirrors & base checkouts ──────
STAGE_WS_ROOT="$OUT_DIR/.stage-ws"
mkdir -p "$STAGE_WS_ROOT"
VB_DIR="$STAGE_WS_ROOT/vyos-build"
ln -sfn ".stage-ws/vyos-build" "$OUT_DIR/vyos-build"
V1X_DIR="$OUT_DIR/vyos-1x"
LINUX_DIR="$OUT_DIR/linux"

prepare_cached_repo() {
    local url="$1" commit="$2" mirror="$3" dest="$4" label="$5"
    if [[ ! -d "$mirror" ]]; then
        echo "### Initializing local git mirror for $label ($url)"
        git clone --bare -q "$url" "$mirror"
    fi
    if ! git --git-dir="$mirror" cat-file -e "${commit}^{commit}" 2>/dev/null; then
        echo "### Fetching $label @ $commit into cache"
        git --git-dir="$mirror" fetch -q origin "$commit" 2>/dev/null \
            || git --git-dir="$mirror" fetch -q origin "+refs/heads/*:refs/heads/*" "+refs/tags/*:refs/tags/*"
    fi
    if [[ ! -d "$dest/.git" ]]; then
        rm -rf "$dest"
        git clone -q --shared "$mirror" "$dest"
        git -C "$dest" remote set-url origin "$url"
    fi
    git -C "$dest" fetch -q "$mirror" "$commit" 2>/dev/null || true
    git -C "$dest" reset -q --hard
    git -C "$dest" clean -fdxq
    git -C "$dest" checkout -q -f "$commit"
    git -C "$dest" tag -f verify-base "$commit" >/dev/null
}

hdr "Preparing upstream vyos-build @ ${RESOLVED_VB_COMMIT:0:12}"
prepare_cached_repo "https://github.com/vyos/vyos-build.git" \
    "$RESOLVED_VB_COMMIT" "$CACHE_BASE/vyos-build.git" "$VB_DIR" "vyos-build"

# Resolve target kernel version (defaults.toml on rolling; ci-resolve-trixie-inputs.py on trixie)
RESOLVED_KVER="$KERNEL_VERSION"
RESOLVED_KREV="${KERNEL_REVISION:-1}"
if [[ "$PINNED" -eq 0 ]] && [[ "$RELEASE_CHANNEL" == "rolling" ]] && [[ -f "$VB_DIR/data/defaults.toml" ]]; then
    toml_kver="$(awk -F'"' '/^kernel_version[[:space:]]*=/ {print $2; exit}' "$VB_DIR/data/defaults.toml")"
    toml_krev="$(awk -F'"' '/^kernel_revision[[:space:]]*=/ {print $2; exit}' "$VB_DIR/data/defaults.toml")"
    case "$toml_kver" in
        "${KERNEL_SERIES}".*)
            RESOLVED_KVER="$toml_kver"
            [[ -n "$toml_krev" ]] && RESOLVED_KREV="$toml_krev"
            ;;
        *)
            echo "ERROR: upstream vyos-build kernel '$toml_kver' is outside series $KERNEL_SERIES" >&2
            exit 1
            ;;
    esac
elif [[ "$PINNED" -eq 0 ]] && [[ "$RELEASE_CHANNEL" == "trixie" ]] && [[ -f "$REPO_ROOT/bin/ci-resolve-trixie-inputs.py" ]]; then
    live_trixie_kver="$(python3 - "$REPO_ROOT/bin/ci-resolve-trixie-inputs.py" <<'PY' 2>/dev/null || true
import importlib.util, sys
spec = importlib.util.spec_from_file_location("trixie_inputs", sys.argv[1])
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)
print(mod.kernel_version())
PY
)"
    if [[ -n "$live_trixie_kver" ]]; then
        RESOLVED_KVER="$live_trixie_kver"
        _kbase="${RESOLVED_KVER%%-rc*}"
        KERNEL_SERIES="$(cut -d. -f1-2 <<<"$_kbase")"
    fi
fi

if want_tree "vyos-1x"; then
    hdr "Preparing upstream vyos-1x @ ${RESOLVED_VYOS1X_COMMIT:0:12}"
    prepare_cached_repo "https://github.com/vyos/vyos-1x.git" \
        "$RESOLVED_VYOS1X_COMMIT" "$CACHE_BASE/vyos-1x.git" "$V1X_DIR" "vyos-1x"
fi

prepare_linux_base() {
    local kver="$1" dest="$2"
    local tag="v${kver}"
    local host_cache="${HOME:-/home/vyos}/kernel-git-cache/linux"
    local verify_mirror="$CACHE_BASE/linux.git"
    local ref_repo=""

    if [[ -d "$host_cache/.git" ]]; then
        ref_repo="$host_cache"
    elif [[ -d "$verify_mirror" ]]; then
        ref_repo="$verify_mirror"
    fi

    if [[ ! -d "$dest/.git" ]]; then
        rm -rf "$dest"
        if [[ -n "$ref_repo" ]]; then
            echo "### Initializing assembled linux repo using object alternates from $ref_repo"
            git init -q "$dest"
            mkdir -p "$dest/.git/objects/info"
            if [[ -d "$ref_repo/.git/objects" ]]; then
                printf '%s\n' "$ref_repo/.git/objects" > "$dest/.git/objects/info/alternates"
                if [[ -f "$ref_repo/.git/objects/info/alternates" ]]; then
                    cat "$ref_repo/.git/objects/info/alternates" >> "$dest/.git/objects/info/alternates"
                fi
            else
                printf '%s\n' "$ref_repo/objects" > "$dest/.git/objects/info/alternates"
            fi
            git -C "$dest" remote add origin "https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git"
            if git -C "$ref_repo" rev-parse --verify -q "refs/tags/${tag}^{commit}" >/dev/null 2>&1; then
                local tag_sha
                tag_sha="$(git -C "$ref_repo" rev-parse "refs/tags/${tag}^{commit}")"
                git -C "$dest" update-ref "refs/tags/${tag}" "$tag_sha"
            fi
        else
            echo "### Cloning linux-stable ${tag} into $verify_mirror (first run)"
            git clone --bare --depth=1 --branch "$tag" \
                "https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git" "$verify_mirror"
            git --git-dir="$verify_mirror" fetch --depth=50000 origin "$tag" 2>/dev/null || true
            git clone -q --shared "$verify_mirror" "$dest"
            git -C "$dest" remote set-url origin "https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git"
        fi
    fi

    if ! git -C "$dest" rev-parse --verify -q "refs/tags/${tag}^{commit}" >/dev/null 2>&1; then
        echo "### Fetching linux tag ${tag}"
        git -C "$dest" fetch -q --depth=1 origin "tag" "$tag" \
            || git -C "$dest" fetch -q --depth=1 "https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git" "tag" "$tag"
    fi
    if ! git -C "$dest" cat-file -e "refs/tags/${tag}:Makefile" 2>/dev/null; then
        git -C "$dest" fetch -q --depth=50000 origin "tag" "$tag" 2>/dev/null \
            || git -C "$dest" fetch -q --depth=50000 "https://git.kernel.org/pub/scm/linux/kernel/git/torvalds/linux.git" "tag" "$tag" 2>/dev/null || true
    fi

    git -C "$dest" reset -q --hard
    git -C "$dest" clean -fdxq
    git -C "$dest" checkout -q -f "refs/tags/${tag}"
    git -C "$dest" tag -f verify-base "refs/tags/${tag}^{commit}" >/dev/null
}

if want_tree "linux"; then
    hdr "Preparing upstream linux v${RESOLVED_KVER}"
    prepare_linux_base "$RESOLVED_KVER" "$LINUX_DIR"
fi

# ── Core assembly pass (callable for both baseline ref and current tree) ──
assemble_from_source_root() {
    local src_root="$1" target_tag="$2" run_kconfig="$3"
    local vb_commit="${4:-$RESOLVED_VB_COMMIT}"
    local v1x_commit="${5:-$RESOLVED_VYOS1X_COMMIT}"
    local kver="${6:-$RESOLVED_KVER}"
    local krev="${7:-$RESOLVED_KREV}"
    local stage_ws="$STAGE_WS_ROOT"
    # Upstream commit under the assembled tree; the target's is what scanners compare with.
    local upstream_tag="verify-base"
    [[ "$target_tag" == "verify-assembled" ]] || upstream_tag="${target_tag}-base"

    for entry in bin board data kernel tests versions.lock; do
        rm -rf "${stage_ws:?}/$entry"
        if [[ -e "$src_root/$entry" ]]; then
            ln -s "$src_root/$entry" "$stage_ws/$entry"
        fi
    done

    # Ensure board/dtb/mono-gw.dtb exists for ci-setup-vyos-build.sh even on a
    # checkout where LFS blobs were skipped.
    if [[ ! -f "$stage_ws/board/dtb/mono-gw.dtb" ]]; then
        rm -rf "$OUT_DIR/.stub-board"
        mkdir -p "$OUT_DIR/.stub-board/dtb"
        cp -a "$src_root/board/." "$OUT_DIR/.stub-board/"
        : > "$OUT_DIR/.stub-board/dtb/mono-gw.dtb"
        rm -f "$stage_ws/board"
        ln -s "$OUT_DIR/.stub-board" "$stage_ws/board"
    fi

    # Checkout the exact upstream commits matching this source root.
    prepare_cached_repo "https://github.com/vyos/vyos-build.git" \
        "$vb_commit" "$CACHE_BASE/vyos-build.git" "$VB_DIR" "vyos-build"
    git -C "$VB_DIR" checkout -q -B "assembled-${target_tag}" "$vb_commit"
    git -C "$VB_DIR" tag -f "$upstream_tag" "$vb_commit" >/dev/null

    if want_tree "vyos-1x"; then
        prepare_cached_repo "https://github.com/vyos/vyos-1x.git" \
            "$v1x_commit" "$CACHE_BASE/vyos-1x.git" "$V1X_DIR" "vyos-1x"
        git -C "$V1X_DIR" checkout -q -B "assembled-${target_tag}" "$v1x_commit"
        git -C "$V1X_DIR" tag -f "$upstream_tag" "$v1x_commit" >/dev/null
    fi
    if want_tree "linux"; then
        prepare_linux_base "$kver" "$LINUX_DIR"
        git -C "$LINUX_DIR" checkout -q -B "assembled-${target_tag}" "refs/tags/v${kver}"
        git -C "$LINUX_DIR" tag -f "$upstream_tag" "refs/tags/v${kver}^{commit}" >/dev/null
    fi

    # 1. Stage vyos-1x, kernel, and vyos-build using the real CI setup scripts.
    hdr "[$target_tag] Running CI setup scripts against staging workspace"
    (
        cd "$stage_ws"
        export GITHUB_WORKSPACE="$stage_ws"
        export REPO_ROOT="$stage_ws"
        export VYOS_BUILD_COMMIT="$vb_commit"
        export VYOS1X_COMMIT="$v1x_commit"
        export KERNEL_VERSION="$kver"
        export KERNEL_REVISION="$krev"
        export KERNEL_SERIES
        export RELEASE_CHANNEL
        export MOK_KEY=""
        export MINISIGN_PRIVATE_KEY=""
        export GITHUB_ENV="$OUT_DIR/.gh_env"
        export GITHUB_OUTPUT="$OUT_DIR/.gh_output"
        : > "$GITHUB_ENV"
        : > "$GITHUB_OUTPUT"

        if [[ -f "$stage_ws/bin/ci-setup-vyos1x.sh" ]]; then
            run_logged "$OUT_DIR/setup-vyos1x-${target_tag}.log" bash "$stage_ws/bin/ci-setup-vyos1x.sh"
            sed -i "s|^commit_id = .*|commit_id = \"${v1x_commit}\"|" \
                "$VB_DIR/scripts/package-build/vyos-1x/package.toml"
        fi
        if [[ -f "$stage_ws/bin/ci-setup-kernel.sh" ]]; then
            run_logged "$OUT_DIR/setup-kernel-${target_tag}.log" bash "$stage_ws/bin/ci-setup-kernel.sh"
        fi
        if [[ -f "$stage_ws/bin/ci-setup-vyos-build.sh" ]]; then
            run_logged "$OUT_DIR/setup-vyos-build-${target_tag}.log" bash "$stage_ws/bin/ci-setup-vyos-build.sh"
        fi
    )

    if want_tree "vyos-build"; then
        # Exclude compiled binary artefacts (.dtb, .o) and staged patch copies
        # inside scripts/package-build/{vyos-1x/ls1046a-patches,linux-kernel/patches}
        # from the vyos-build git diff so scanners inspect real vyos-build +
        # chroot scripts/configs rather than raw staged .patch duplicates.
        cat >> "$VB_DIR/.git/info/exclude" <<'VB_EXCL'
*.dtb
*.o
scripts/package-build/vyos-1x/ls1046a-patches/
scripts/package-build/linux-kernel/patches/files/
scripts/package-build/linux-kernel/fman-pcd-fe-static-asserts.h
scripts/package-build/linux-kernel/fman_pcd_fe_test.c
scripts/package-build/linux-kernel/fsl_fmd_shim.c
scripts/package-build/linux-kernel/lp5812/
VB_EXCL
        git_commit_all "$VB_DIR" "assembled (${target_tag}): vyos-build + includes.chroot + hooks"
        git -C "$VB_DIR" tag -f "$target_tag" HEAD >/dev/null
    fi

    # 2. Assemble vyos-1x by executing the exact pre_build_hook from package.toml.
    if want_tree "vyos-1x"; then
        hdr "[$target_tag] Assembling vyos-1x post-patch source tree"
        local v1x_pkg_dir="$VB_DIR/scripts/package-build/vyos-1x"
        local hook_script="$OUT_DIR/.vyos1x-hook-${target_tag}.sh"
        python3 - "$v1x_pkg_dir/package.toml" "$hook_script" <<'PY'
import pathlib, sys
try:
    import tomllib
except ImportError:
    import tomli as tomllib
data = tomllib.loads(pathlib.Path(sys.argv[1]).read_text())
pkgs = [p for p in data.get("packages", []) if p.get("name") == "vyos-1x"]
assert pkgs, "vyos-1x entry missing in package.toml"
pathlib.Path(sys.argv[2]).write_text(pkgs[0]["pre_build_hook"])
PY
        # pre_build_hook expects ../ls1046a-patches relative to vyos-1x cwd.
        rm -rf "$OUT_DIR/ls1046a-patches"
        ln -s "$v1x_pkg_dir/ls1046a-patches" "$OUT_DIR/ls1046a-patches"
        if ! (
            cd "$V1X_DIR"
            bash -e "$hook_script"
        ) >"$OUT_DIR/assemble-vyos1x-${target_tag}.log" 2>&1; then
            echo "ERROR: [$target_tag] vyos-1x pre_build_hook failed; last 60 lines:" >&2
            tail -n 60 "$OUT_DIR/assemble-vyos1x-${target_tag}.log" >&2 || true
            rm -f "$OUT_DIR/ls1046a-patches"
            exit 1
        fi
        rm -f "$OUT_DIR/ls1046a-patches"

        # Fail closed if 3-way merge degraded to leaving conflict markers.
        if git -C "$V1X_DIR" grep -lIE '^<{7} ' -- . >/dev/null 2>&1; then
            echo "ERROR: [$target_tag] conflict markers left in assembled vyos-1x tree:" >&2
            git -C "$V1X_DIR" grep -nIE '^<{7} ' -- . >&2
            exit 1
        fi
        git_commit_all "$V1X_DIR" "assembled (${target_tag}): vyos-1x overlays + patches + shims"
        git -C "$V1X_DIR" tag -f "$target_tag" HEAD >/dev/null
    fi

    # 3. Assemble linux + fdo.ko by executing build-kernel.sh up to bindeb-pkg.
    if want_tree "linux"; then
        hdr "[$target_tag] Assembling linux v${kver} + FDO OOT source tree"
        local kbuild_dir="$VB_DIR/scripts/package-build/linux-kernel"
        ln -sfn "$LINUX_DIR" "$kbuild_dir/linux"

        local precompile_script="$OUT_DIR/.build-kernel-precompile-${target_tag}.sh"
        python3 - "$kbuild_dir/build-kernel.sh" "$precompile_script" "$run_kconfig" <<'PY'
import pathlib, sys
src = pathlib.Path(sys.argv[1]).read_text()
run_kconfig = sys.argv[3] == "1"

# Force ARCH=arm64 even when assembling on an x86_64 verification runner.
src = src.replace("ARCH=$(dpkg --print-architecture)", "ARCH=arm64")

if run_kconfig:
    marker = 'echo "I: Build Debian Kernel package"'
else:
    marker = "TRUSTED_KEYS_FILE=trusted_keys.pem"
    # Also skip the earlier LP5812 olddefconfig when kconfig is skipped.
    src = src.replace("  scripts/config --set-val CONFIG_LEDS_LP5812 y\n  make olddefconfig\n", "")

idx = src.find(marker)
if idx < 0:
    raise SystemExit(f"FATAL: marker {marker!r} not found in build-kernel.sh")
out = src[:idx] + '\necho "### Pre-compile kernel assembly stopped cleanly before bindeb-pkg"\nexit 0\n'
pathlib.Path(sys.argv[2]).write_text(out)
PY
        if ! (
            cd "$kbuild_dir"
            export GITHUB_WORKSPACE="$stage_ws"
            export REPO_ROOT="$stage_ws"
            export KERNEL_FLAVOR="vyos"
            export KERNEL_VERSION="$kver"
            export KERNEL_REVISION="$krev"
            export KERNEL_SUFFIX="-${krev}-vyos"
            export ARCH="arm64"
            if [[ "$(uname -m)" != "aarch64" ]] && [[ "$(uname -m)" != "arm64" ]]; then
                export CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}"
            fi
            bash -e "$precompile_script"
        ) >"$OUT_DIR/assemble-linux-${target_tag}.log" 2>&1; then
            echo "ERROR: [$target_tag] kernel precompile assembly failed; last 60 lines:" >&2
            tail -n 60 "$OUT_DIR/assemble-linux-${target_tag}.log" >&2 || true
            exit 1
        fi

        # Apply the two post-bindeb-pkg shims from ci-build-packages.sh so the
        # pre-compile tree matches the exact definitions fdo.ko compiles against.
        if [[ -f "$LINUX_DIR/drivers/net/ethernet/freescale/dpaa/dpaa_eth.c" ]]; then
            sed -i 's/^extern void \*fman_pcd_ic_vaddr;$/void *fman_pcd_ic_vaddr;/' \
                "$LINUX_DIR/drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"
            sed -i 's/^extern void \*fman_pcd_ic_buf_base;$/void *fman_pcd_ic_buf_base;/' \
                "$LINUX_DIR/drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"
        fi
        local pcd_hdr="$LINUX_DIR/include/linux/fsl/fman_pcd.h"
        if [[ -f "$pcd_hdr" ]]; then
            if ! grep -q 'struct fman_pcd_fe_flow_action {' "$pcd_hdr"; then
                sed -i '/^int fman_pcd_fe_engage/i/* F-094: Structured flow action.\n */\n#define FMAN_FE_FLOW_KEY_MAX   56\nstruct fman_pcd_fe_flow_action {\n\tu8   key[FMAN_FE_FLOW_KEY_MAX];\n\tu8   key_size;\n\tunsigned long enq_off;\n\tu32  flags;\n};\n' "$pcd_hdr"
            fi
            if grep -q 'const u8 \*key, u8 key_size, unsigned long enq_off' "$pcd_hdr"; then
                sed -i 's/const u8 \*key, u8 key_size, unsigned long enq_off);/const struct fman_pcd_fe_flow_action *action);/' "$pcd_hdr"
            fi
        fi

        # Stage board DTS into kernel tree.
        if [[ -f "$stage_ws/board/dtb/mono-gateway-dk.dts" ]]; then
            cp "$stage_ws/board/dtb/mono-gateway-dk.dts" \
                "$LINUX_DIR/arch/arm64/boot/dts/freescale/mono-gateway-dk.dts"
        fi

        # Preserve resolved .config snapshot for inspection and clean transient
        # non-gitignored files before committing post-fixup source.
        if [[ -f "$LINUX_DIR/.config" ]]; then
            cp "$LINUX_DIR/.config" "$OUT_DIR/linux-${target_tag}.config"
        fi
        rm -f "$LINUX_DIR/trusted_keys.pem" "$LINUX_DIR/.scmversion"
        rm -rf "$stage_ws/ask-persistent-keys"

        if git -C "$LINUX_DIR" grep -lIE '^<{7} ' -- \
            drivers/ include/ net/ arch/arm64/boot/dts/freescale/ >/dev/null 2>&1; then
            echo "ERROR: [$target_tag] conflict markers left in assembled linux tree" >&2
            exit 1
        fi

        git_commit_all "$LINUX_DIR" "fixups (${target_tag}): Layer-2 F_*.py + injections + DTS"

        # Stage FDO OOT module sources (kernel/fdo/oot-modules/fdo) into
        # drivers/net/fdo/ as a dedicated commit so every scanner inspects
        # fdo.ko alongside the patched kernel headers in one git tree.
        if [[ -d "$stage_ws/kernel/fdo/oot-modules/fdo" ]]; then
            rm -rf "$LINUX_DIR/drivers/net/fdo"
            mkdir -p "$LINUX_DIR/drivers/net/fdo"
            if git -C "$src_root" rev-parse --is-inside-work-tree >/dev/null 2>&1; then
                git -C "$src_root" ls-files -z -- kernel/fdo/oot-modules/fdo | while IFS= read -r -d '' rel; do
                    sub="${rel#kernel/fdo/oot-modules/fdo/}"
                    mkdir -p "$LINUX_DIR/drivers/net/fdo/$(dirname "$sub")"
                    cp -p "$src_root/$rel" "$LINUX_DIR/drivers/net/fdo/$sub"
                done
            else
                cp -a "$stage_ws/kernel/fdo/oot-modules/fdo/." "$LINUX_DIR/drivers/net/fdo/"
            fi
            git_commit_all "$LINUX_DIR" "oot (${target_tag}): kernel/fdo/oot-modules/fdo"
        fi

        git -C "$LINUX_DIR" tag -f "$target_tag" HEAD >/dev/null
    fi
}

# ── Optional Step 2a: Assemble baseline ref (for delta CodeRabbit review) ─
BASELINE_SHA=""
if [[ "$WITH_BASELINE" -eq 1 ]]; then
    BASELINE_SHA="$(git -C "$REPO_ROOT" rev-parse "${BASELINE_REF}^{commit}")"
    hdr "Assembling baseline ref '${BASELINE_REF}' (${BASELINE_SHA:0:12}) -> tag verify-baseline"
    BASE_WT="$OUT_DIR/.baseline-worktree"
    git -C "$REPO_ROOT" worktree remove --force "$BASE_WT" 2>/dev/null || rm -rf "$BASE_WT"
    git -C "$REPO_ROOT" worktree add -q --detach "$BASE_WT" "$BASELINE_SHA"
    cleanup_wt() {
        git -C "$REPO_ROOT" worktree remove --force "$BASE_WT" 2>/dev/null || rm -rf "$BASE_WT"
    }
    trap cleanup_wt EXIT

    # Resolve the historical baseline ref's own pinned upstream commits from its versions.lock / ci-setup-vyos1x.sh.
    base_vb="$(awk -F'[:=}]' '/VYOS_BUILD_COMMIT:=/ {gsub(/"/,"",$4); print $4; exit}' "$BASE_WT/versions.lock" 2>/dev/null || true)"
    base_kver="$(awk -F'[:=}]' '/KERNEL_VERSION:=/ {gsub(/"/,"",$4); print $4; exit}' "$BASE_WT/versions.lock" 2>/dev/null || true)"
    base_krev="$(awk -F'[:=}]' '/KERNEL_REVISION:=/ {gsub(/"/,"",$4); print $4; exit}' "$BASE_WT/versions.lock" 2>/dev/null || true)"
    base_v1x="$(awk -F'[:=}]' '/VYOS1X_COMMIT:=/ {gsub(/"/,"",$4); print $4; exit}' "$BASE_WT/versions.lock" 2>/dev/null || true)"
    if [[ -z "$base_v1x" ]]; then
        base_v1x="$(sed -n 's/^VYOS1X_COMMIT=\([0-9a-f]\{40\}\)$/\1/p' "$BASE_WT/bin/ci-setup-vyos1x.sh" 2>/dev/null | head -1 || true)"
    fi
    [[ -n "$base_vb" ]] || base_vb="$RESOLVED_VB_COMMIT"
    [[ -n "$base_kver" ]] || base_kver="$RESOLVED_KVER"
    [[ -n "$base_krev" ]] || base_krev="$RESOLVED_KREV"
    [[ -n "$base_v1x" ]] || base_v1x="$RESOLVED_VYOS1X_COMMIT"

    for tree in "$VB_DIR" "$V1X_DIR" "$LINUX_DIR"; do
        git -C "$tree" tag -d verify-baseline verify-baseline-base >/dev/null 2>&1 || true
    done

    # Assemble the baseline on the target's upstream versions, so the delta holds
    # only this repository's changes. When its patches do not apply there, use the
    # upstream versions it was made for.
    baseline_done=0
    declare -A tried=()
    for inputs in \
        "$RESOLVED_VB_COMMIT $RESOLVED_VYOS1X_COMMIT $RESOLVED_KVER $RESOLVED_KREV" \
        "$base_vb $base_v1x $RESOLVED_KVER $RESOLVED_KREV" \
        "$base_vb $base_v1x $base_kver $base_krev"; do
        [[ -z "${tried[$inputs]:-}" ]] || continue
        tried[$inputs]=1
        read -r try_vb try_v1x try_kver try_krev <<<"$inputs"
        # errexit works in the subshell only outside a condition.
        set +e
        ( set -e; assemble_from_source_root "$BASE_WT" "verify-baseline" "0" "$try_vb" "$try_v1x" "$try_kver" "$try_krev" )
        rc=$?
        set -e
        if [[ "$rc" -eq 0 ]]; then
            baseline_done=1
            break
        fi
        echo "WARN: baseline '${BASELINE_REF}' does not assemble on vyos-build ${try_vb:0:12}, vyos-1x ${try_v1x:0:12}, kernel ${try_kver}" >&2
    done
    if [[ "$baseline_done" -eq 0 ]]; then
        echo "WARN: baseline '${BASELINE_REF}' could not be assembled; no delta is available" >&2
        for tree in "$VB_DIR" "$V1X_DIR" "$LINUX_DIR"; do
            git -C "$tree" tag -d verify-baseline verify-baseline-base >/dev/null 2>&1 || true
        done
    fi
    cleanup_wt
    trap - EXIT
fi

# ── Step 2b: Assemble target tree -> tag verify-assembled ────────────────
RUN_KCONFIG_NOW=1
[[ "$SKIP_KCONFIG" -eq 1 ]] && RUN_KCONFIG_NOW=0
if [[ "$RUN_KCONFIG_NOW" -eq 1 ]] && [[ "$(uname -m)" != "aarch64" ]] && [[ "$(uname -m)" != "arm64" ]]; then
    if ! command -v "${CROSS_COMPILE:-aarch64-linux-gnu-}gcc" >/dev/null 2>&1; then
        echo "WARN: aarch64 cross-compiler absent on $(uname -m); skipping Kconfig step" >&2
        RUN_KCONFIG_NOW=0
    fi
fi

if [[ -n "$SOURCE_REF" ]]; then
    SRC_SHA="$(git -C "$REPO_ROOT" rev-parse "${SOURCE_REF}^{commit}")"
    hdr "Assembling committed ref '${SOURCE_REF}' (${SRC_SHA:0:12}) -> tag verify-assembled"
    SRC_WT="$OUT_DIR/.source-worktree"
    git -C "$REPO_ROOT" worktree remove --force "$SRC_WT" 2>/dev/null || rm -rf "$SRC_WT"
    git -C "$REPO_ROOT" worktree add -q --detach "$SRC_WT" "$SRC_SHA"
    cleanup_src_wt() {
        git -C "$REPO_ROOT" worktree remove --force "$SRC_WT" 2>/dev/null || rm -rf "$SRC_WT"
    }
    trap cleanup_src_wt EXIT
    assemble_from_source_root "$SRC_WT" "verify-assembled" "$RUN_KCONFIG_NOW"
    cleanup_src_wt
    trap - EXIT
else
    assemble_from_source_root "$REPO_ROOT" "verify-assembled" "$RUN_KCONFIG_NOW"
fi

# ── Step 3: Emit assembly metadata & touched-file manifests ─────────────
mkdir -p "$OUT_DIR/manifests"
for name in vyos-build vyos-1x linux; do
    want_tree "$name" || continue
    dir="$OUT_DIR/$name"
    git -C "$dir" diff --name-only --diff-filter=ACMR verify-base..verify-assembled \
        > "$OUT_DIR/manifests/${name}-touched.txt"
    if [[ "$WITH_BASELINE" -eq 1 ]] && git -C "$dir" rev-parse --verify -q 'verify-baseline^{commit}' >/dev/null 2>&1; then
        git -C "$dir" diff --name-only verify-baseline..verify-assembled \
            > "$OUT_DIR/manifests/${name}-delta.txt"
    fi
done

python3 - "$OUT_DIR" "$RELEASE_CHANNEL" "$RESOLVED_KVER" "$RESOLVED_KREV" \
    "$RESOLVED_VB_COMMIT" "$RESOLVED_VYOS1X_COMMIT" "$WITH_BASELINE" "$BASELINE_REF" "$BASELINE_SHA" <<'PY'
import json, pathlib, subprocess, sys

out = pathlib.Path(sys.argv[1])
meta = {
    "release_channel": sys.argv[2],
    "kernel_version": sys.argv[3],
    "kernel_revision": sys.argv[4],
    "vyos_build_commit": sys.argv[5],
    "vyos_1x_commit": sys.argv[6],
    "with_baseline": sys.argv[7] == "1",
    "baseline_ref": sys.argv[8],
    "baseline_commit": sys.argv[9],
    "trees": {},
}
for name in ("vyos-build", "vyos-1x", "linux"):
    repo = out / name
    if not (repo / ".git").exists():
        continue
    def rev(ref):
        r = subprocess.run(["git", "-C", str(repo), "rev-parse", ref], capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else ""
    touched = (out / "manifests" / f"{name}-touched.txt")
    delta = (out / "manifests" / f"{name}-delta.txt")
    meta["trees"][name] = {
        "path": str(repo),
        "verify_base": rev("verify-base^{commit}"),
        "verify_assembled": rev("verify-assembled^{commit}"),
        "assembled_tree_sha": rev("verify-assembled^{tree}"),
        "verify_baseline": rev("verify-baseline^{commit}"),
        "touched_files": len(touched.read_text().splitlines()) if touched.exists() else 0,
        "delta_files": len(delta.read_text().splitlines()) if delta.exists() else None,
    }
(out / "assembly-manifest.json").write_text(json.dumps(meta, indent=2) + "\n")
print(json.dumps(meta, indent=2))
PY
