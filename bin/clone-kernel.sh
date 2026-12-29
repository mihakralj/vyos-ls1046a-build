#!/bin/bash
# clone-kernel.sh — Maintain a shallow git clone of linux-stable.
#
# The clone lives in ~/kernel-git-cache/linux/ (persistent across
# runner checkouts).  A symlink is created at the expected location
# so that build-kernel.sh sees it and build.py skips the tarball download.
#
# Benefits:
#   - Real git tags and commit SHAs (enables proper 3-way merges)
#   - Survives `actions/checkout` which does `git clean -fdx`
#   - Incremental: subsequent builds use `git fetch --depth=1` instead of re-cloning
#
# Usage:
#   bin/clone-kernel.sh [version]       # clone or update
#   bin/clone-kernel.sh --force [ver]   # fresh clone

set -e
VERSION="${1:-${KERNEL_VERSION:-}}"
FORCE=0
if [ "${1:-}" = "--force" ]; then
    VERSION="${2:-${KERNEL_VERSION:-}}"
    FORCE=1
fi

if [ -z "$VERSION" ]; then
    # shellcheck disable=SC1091
    VERSION="$(. "$(dirname "$0")/../kernel/common/scripts/sync-kernel-version.sh" && echo "$KERNEL_VERSION")"
fi
TAG="v${VERSION}"
URL="https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git"
CACHE_ROOT="${HOME}/kernel-git-cache"
CACHE_DIR="${CACHE_ROOT}/linux"

# The expected kernel source location (where build.py looks)
WORKSPACE="${GITHUB_WORKSPACE:-$(cd "$(dirname "$0")/.." && pwd)}"
BKDIR="${WORKSPACE}/vyos-build/scripts/package-build/linux-kernel"
KERNEL_SRC="${BKDIR}/linux"

# A damaged cache must not make git fall back to a repository above it.
export GIT_CEILING_DIRECTORIES="$CACHE_ROOT"

update_cache() {
    if ! git -C "$CACHE_DIR" rev-parse --verify --quiet "refs/tags/${TAG}^{commit}" >/dev/null; then
        echo "### Fetching ${TAG}..."
        git -C "$CACHE_DIR" fetch --depth=1 origin tag "$TAG" || return 1
    fi
    git -C "$CACHE_DIR" checkout -f --detach "refs/tags/${TAG}"
}

# Step 1: clone/fetch the kernel into the persistent cache
mkdir -p "$CACHE_ROOT"

if [ -d "${CACHE_DIR}/.git" ] && [ "$FORCE" != "1" ]; then
    echo "### Updating kernel git cache at $CACHE_DIR"
    if ! update_cache; then
        # Keep the cache when the tag itself is unavailable (network, wrong version).
        git ls-remote --exit-code "$URL" "refs/tags/${TAG}" >/dev/null
        echo "::warning::Kernel git cache is damaged; cloning ${TAG} again"
        # The directory can be a mount point: empty it, do not remove it.
        find "$CACHE_DIR" -mindepth 1 -delete
        git clone --depth=1 --branch "$TAG" "$URL" "$CACHE_DIR"
    fi
    cd "$CACHE_DIR"
    # Ensure blob objects are available for git apply --3way.
    # A shallow clone (--depth=1) only has the tree and commit objects,
    # not the individual file blobs referenced by patch index lines.
    # Test with a known file that every kernel has.
    if ! git cat-file -e HEAD:Makefile 2>/dev/null; then
        echo "### Deepening existing clone for --3way blob access..."
        git fetch --unshallow 2>/dev/null || git fetch --depth=100000 2>/dev/null || true
        echo "### Clone depth after deepening: $(git rev-list --count HEAD 2>/dev/null || echo unknown)"
    fi
else
    echo "### Cloning linux-stable ${TAG} into cache (shallow)..."
    [ "$FORCE" = "1" ] && rm -rf "$CACHE_DIR"
    git clone --depth=1 --branch "$TAG" "$URL" "$CACHE_DIR"
    # Deepen to get blob objects needed for git apply --3way.
    # A shallow clone lacks individual file blobs referenced by patch index lines.
    echo "### Deepening clone for --3way blob access..."
    cd "$CACHE_DIR"
    git fetch --unshallow 2>/dev/null || git fetch --depth=100000 2>/dev/null || true
    echo "### Clone depth: $(git rev-list --count HEAD 2>/dev/null || echo unknown)"
fi

if [ "$(git rev-parse HEAD)" != "$(git rev-parse "refs/tags/${TAG}^{commit}")" ]; then
    echo "::error::Kernel checkout is not at the resolved tag ${TAG}" >&2
    exit 1
fi

echo "### Kernel git cache ready: $(cd "$CACHE_DIR" && git describe --tags)"
echo "### Size: $(du -sh "$CACHE_DIR" | cut -f1)"

# Step 2: symlink from the workspace to the cache
mkdir -p "$BKDIR"
if [ -L "$KERNEL_SRC" ]; then
    # Already a symlink — update if needed
    TARGET=$(readlink "$KERNEL_SRC")
    if [ "$TARGET" != "$CACHE_DIR" ]; then
        rm -f "$KERNEL_SRC"
        ln -s "$CACHE_DIR" "$KERNEL_SRC"
    fi
elif [ -d "$KERNEL_SRC" ]; then
    # Legacy: real directory — replace with symlink
    echo "### Replacing legacy kernel directory with symlink to cache"
    rm -rf "$KERNEL_SRC"
    ln -s "$CACHE_DIR" "$KERNEL_SRC"
else
    ln -s "$CACHE_DIR" "$KERNEL_SRC"
fi

echo "### Symlink: $KERNEL_SRC -> $(readlink "$KERNEL_SRC")"
echo "### Done. build.py will use this git clone instead of downloading a tarball."
