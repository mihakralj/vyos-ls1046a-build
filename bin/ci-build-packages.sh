#!/bin/bash
# ci-build-packages.sh — Build vyos-1x (+ optionally linux-kernel) packages
# Called by: .github/workflows/auto-build.yml "Build Image Packages" step
# Expects: GITHUB_WORKSPACE set
#
# When ASK_KERNEL_TAG is set, the linux-kernel target is SKIPPED because the
# prebuilt ASK kernel .debs have already been staged into packages/ by
# bin/ci-consume-ask-kernel.sh. Building the kernel locally in that mode
# would just consume 20+ minutes and replace the ASK kernel with a vanilla
# one that lacks fast-path hooks.
#
set -ex -o pipefail

# Source common.sh before changing CWD so it can resolve REPO_ROOT.
# shellcheck source=common.sh
. "${GITHUB_WORKSPACE:-.}/bin/common.sh"

cd "${GITHUB_WORKSPACE:-.}/vyos-build/scripts/package-build"

if [ -n "${ASK_KERNEL_TAG:-}" ]; then
    echo "### ASK kernel in effect ($ASK_KERNEL_TAG) — skipping linux-kernel local build"
    packages="vyos-1x"
else
    packages="linux-kernel vyos-1x"
fi
ignore_packages=(amazon-cloudwatch-agent amazon-ssm-agent xen-guest-agent)

for package in $packages; do
  [ ! -d "$package" ] && continue
  [[ " ${ignore_packages[*]} " == *" ${package} "* ]] && continue
  cd "$package"

  [ "$package" == "keepalived" ] && apt-get install -y libsnmp-dev

  ### RAM-back the kernel build tree on tmpfs (30GB runner disk headroom)
  #
  # A cold kernel build peaks at ~14GB transient (10GB tree + ~2GB debs +
  # ccache growth) on top of ~17GB persistent baseline — beyond the 30GB
  # runner disk at bindeb-pkg time. ENOSPC on runs 31674687093 and
  # 31718015742 (2026-08-13). This host has 94GB RAM.
  #
  # The kernel build compiles the persistent canonical tree at
  # ~/kernel-git-cache/linux (the package dir's `linux` symlink; build.py
  # skips the tarball when it exists), so the ~10GB build tree grows
  # inside the cache — mount the cache on tmpfs (28G) and the whole
  # compile runs in RAM. The mount lives OUTSIDE $GITHUB_WORKSPACE:
  # actions/checkout aborts with EBUSY when workspace cleanup hits a
  # mounted directory (run 31724821391, 2026-08-13), and build.py
  # resolves relative paths from the package dir's physical location
  # (../../../data/defaults.toml — a symlink-swapped cwd broke that on
  # run 31725325868). The on-disk cache copy is moved into the new mount
  # and the disk copy deleted, restoring headroom; the mount persists
  # across runs (no-op when already mounted). Runs as root (job shell is
  # sudo -E bash).
  if [ "$package" == "linux-kernel" ] && [ -z "${ASK_KERNEL_TAG:-}" ]; then
    CACHE="${HOME:-/home/vyos}/kernel-git-cache/linux"
    if [ -d "$CACHE" ] && ! mountpoint -q "$CACHE"; then
      mv "$CACHE" "${CACHE}.disk"
      mkdir -p "$CACHE"
      mount -t tmpfs -o size=28G,mode=755 tmpfs "$CACHE"
      cp -a "${CACHE}.disk/." "$CACHE/"
      rm -rf "${CACHE}.disk"
      echo "### Mounted tmpfs (28G) on $CACHE (kernel git cache + build tree)"
    elif [ -d "$CACHE" ]; then
      echo "### tmpfs already mounted on $CACHE"
    fi
    df -h "$CACHE" 2>/dev/null || true

    # Pin the cache checkout to the kernel version from defaults.toml. The
    # clone step's default (KERNEL_VERSION:-6.18.38 in auto-build.yml) lags
    # upstream bumps; compiling a stale checkout yields linux-image of the
    # wrong version under a newer linux-kernel-cache key (poisons the cache).
    KVER=$(awk -F'"' '/^kernel_version/ {print $2}' "$GITHUB_WORKSPACE/vyos-build/data/defaults.toml" 2>/dev/null | head -1)
    if [ -n "$KVER" ] && [ -d "$CACHE/.git" ]; then
      echo "### Pinning kernel git cache checkout to v${KVER}"
      git -C "$CACHE" fetch --depth=1 origin "tag v${KVER}" 2>/dev/null || true
      git -C "$CACHE" checkout -f "v${KVER}" 2>/dev/null || \
        git -C "$CACHE" checkout -f "refs/tags/v${KVER}" 2>/dev/null || true
      ACTUAL=$(git -C "$CACHE" describe --tags 2>/dev/null || true)
      if [ "$ACTUAL" != "v${KVER}" ]; then
        # A stale-version cache clone silently downgrades build.py to the
        # tarball path (build.py prefers linux/ when it exists, regardless
        # of what version it holds) and the tarball path has no upstream
        # blobs for git apply --3way. Never reuse a wrong-version clone:
        # wipe it and re-clone at the pinned version. (ARM64-runner2
        # failure 2026-08-14: cache stuck at v6.18.38 while the build
        # tracked 6.18.44.)
        echo "::warning::kernel cache at ${ACTUAL:-<unknown>}, want v${KVER} — re-cloning"
        # $CACHE may itself be a tmpfs mountpoint (mounted earlier in this
        # same run, above) — `rm -rf` cannot remove a mountpoint, only its
        # contents, and fails EBUSY. Clear the contents in place when
        # mounted; only rm -rf the directory itself when it is plain disk.
        if mountpoint -q "$CACHE"; then
          find "$CACHE" -mindepth 1 -maxdepth 1 -exec rm -rf {} +
        else
          rm -rf "$CACHE"
        fi
        git clone --depth=1 --branch "v${KVER}" \
          https://git.kernel.org/pub/scm/linux/kernel/git/stable/linux.git "$CACHE"
        git -C "$CACHE" fetch --unshallow 2>/dev/null || git -C "$CACHE" fetch --depth=100000 2>/dev/null || true
      fi
      git -C "$CACHE" describe --tags 2>/dev/null || true
    fi
  fi

  ### linux-kernel .deb + DTB + accel-ppp-ng cache
  #
  # Skip the ~20-minute kernel compile (and the ~3-minute accel-ppp-ng kmod
  # build that depends on it) when none of the inputs that affect the
  # produced .debs have changed.
  #
  # Cache key derivation:
  #   * KVER         — kernel_version from vyos-build/data/defaults.toml
  #                    (pins which upstream tarball gets downloaded)
  #   * KERNEL_HASH  — sha256(first 16 chars) of every input that mutates the
  #                    kernel source tree or .config:
  #                      - data/kernel-config/*.config  (defconfig fragments)
  #                      - data/kernel-patches/*        (kernel patches + DTS
  #                        patchers)
  #                      - bin/ci-setup-kernel.sh       (the integrator that
  #                        appends fragments and injects patches into
  #                        vyos-build/scripts/package-build/linux-kernel/)
  #                      - bin/ci-setup-vyos-build.sh   (also patches
  #                        build-kernel.sh)
  #                      - board/dtb/                   (DTS — the compiled
  #                        DTB ships under the same cache key)
  #                      - bin/ci-build-accel-ppp.sh    (its .deb rides in
  #                        the same cache entry)
  #                      - KUNIT/KASAN values and kernel/fdo/kernel-config,
  #                        kernel/fdo/kasan-config (debug kernels get their
  #                        own entries)
  #
  # Cache scope: every kernel build. The old "excluded when FLAVOR=ask" gate
  # went away with the flavor split (2026-07-26) — it existed for the ASK 1.x
  # SDK userspace tree (cmm, dpa_app, fci, cdx, auto_bridge) that had to be
  # built against $KSRC, and that tree no longer exists. FDO's fdo.ko is an
  # OOT module whose .deb is cached alongside the kernel .debs (see the OOT
  # sources in KERNEL_HASH below). ASK_KERNEL_TAG mode (which consumes a
  # prebuilt kernel from a frozen release) stays excluded — there is no
  # kernel build to cache.
  #
  # Cache layout: one directory per key under $CACHE_DIR/<key>/ containing:
  #   linux-image-<kver>_arm64.deb
  #   linux-headers-<kver>_arm64.deb
  #   linux-libc-dev_<kver>_arm64.deb
  #   mono-gateway-dk.dtb              (mainline DTB — what default/vpp ship)
  #   accel-ppp-ng_*_arm64.deb         (required — missing .deb triggers a
  #                                     cache miss / rebuild; build failure is
  #                                     fatal)
  #
  # 14-day mtime GC matches the vyos-1x cache. .debs are 60-100MB each so the
  # cache footprint stays bounded (~3-4 keys retained ~= 1GB).
  # Validate cached .deb(s) with dpkg-deb --info before trusting a HIT. The
  # content-hash key already detects "source changed" staleness (a MISS is
  # the correct, cheap response to that). This function catches the other
  # kind of staleness: a cache entry whose key still matches but whose
  # payload is truncated/corrupt because a prior job died mid-write (OOM
  # kill, cancelled run, disk full) before completing. Callers evict just
  # the affected entry and fall through to a normal rebuild — never wipe
  # the whole cache root for this.
  cache_debs_intact() {
    local f
    for f in "$@"; do
      [ -f "$f" ] || continue
      if ! dpkg-deb --info "$f" >/dev/null 2>&1; then
        echo "### cache entry corrupt (dpkg-deb --info failed): $f"
        return 1
      fi
    done
    return 0
  }

  SKIP_KERNEL_BUILD=0
  KERNEL_CACHE_KEY=""
  KERNEL_CACHE_HIT_DIR=""
  if [ "$package" == "linux-kernel" ] && [ -z "${ASK_KERNEL_TAG:-}" ]; then
    # F-217: generate the ONE persistent module signing key BEFORE computing the
    # kernel cache hash. Previously the key was generated only inside
    # build-kernel.sh (after cache lookup) under the kernel-source CWD, while
    # OOT signing read a different package-dir key. Generate at the absolute
    # workspace path first; build-kernel.sh and OOT signing both reuse it.
    ASK_PERSIST_DIR="${GITHUB_WORKSPACE}/ask-persistent-keys"
    ASK_PERSIST_PEM="$ASK_PERSIST_DIR/signing_key.pem"
    ASK_PERSIST_X509="$ASK_PERSIST_DIR/signing_key.x509"
    mkdir -p "$ASK_PERSIST_DIR"
    # The workspace is wiped before every checkout; keep the key in the tool cache
    # next to the kernel cache so its cert (hashed below) stays the same.
    ASK_KEY_STORE="${RUNNER_TOOL_CACHE:-/tmp}/ask-persistent-keys"
    if [ ! -f "$ASK_PERSIST_PEM" ] && [ -f "$ASK_KEY_STORE/signing_key.pem" ]; then
      cp -p "$ASK_KEY_STORE/signing_key.pem" "$ASK_PERSIST_PEM"
    fi
    if [ ! -f "$ASK_PERSIST_PEM" ]; then
      echo "I: FDO F-217 — generating persistent module signing key at $ASK_PERSIST_PEM"
      openssl req -new -nodes -utf8 -sha512 -days 36500 -batch -x509 \
        -config <(printf '%s\n' '[req]' 'distinguished_name=req_dn' 'prompt=no' 'x509_extensions=req_ext' '[req_dn]' 'CN=FDO persistent module signing key' '[req_ext]' 'basicConstraints=critical,CA:FALSE' 'keyUsage=digitalSignature' 'subjectKeyIdentifier=hash' 'authorityKeyIdentifier=keyid') \
        -keyout "$ASK_PERSIST_PEM" -out "$ASK_PERSIST_PEM"
    fi
    if [ ! -f "$ASK_PERSIST_X509" ] || [ "$ASK_PERSIST_PEM" -nt "$ASK_PERSIST_X509" ]; then
      openssl x509 -in "$ASK_PERSIST_PEM" -outform DER -out "$ASK_PERSIST_X509"
    fi
    mkdir -p "$ASK_KEY_STORE"
    install -m 600 -p "$ASK_PERSIST_PEM" "$ASK_KEY_STORE/signing_key.pem"
    ASK_PERSIST_SKID=$(openssl x509 -in "$ASK_PERSIST_X509" -inform DER -noout \
      -ext subjectKeyIdentifier 2>/dev/null | tail -1 | tr -d ' ')
    echo "I: FDO F-217 — cache-key signing SKID=${ASK_PERSIST_SKID:-unknown}"

    KVER=$(awk -F'"' '/^kernel_version/ {print $2}' "$GITHUB_WORKSPACE/vyos-build/data/defaults.toml" 2>/dev/null | head -1)
    # T9591: the release string carries kernel_revision (6.18.62-1-vyos); a
    # revision bump of the same upstream version must not replay the old kernel.
    KREV=$(awk -F'"' '/^kernel_revision/ {print $2}' "$GITHUB_WORKSPACE/vyos-build/data/defaults.toml" 2>/dev/null | head -1)
    [ -z "$KREV" ] || KVER="${KVER}-${KREV}"
    KERNEL_HASH=$( {
      # Upstream's own kernel build script (its LOCALVERSION/KDEB_PKGVERSION
      # lines changed under us in T9591).
      cat "$GITHUB_WORKSPACE/vyos-build/scripts/package-build/linux-kernel/build-kernel.sh" 2>/dev/null
      find "$GITHUB_WORKSPACE/data/kernel-config" -maxdepth 1 -name '*.config' -print0 2>/dev/null | sort -z | xargs -0 cat 2>/dev/null
      find "$GITHUB_WORKSPACE/data/kernel-patches" -type f -print0 2>/dev/null | sort -z | xargs -0 cat 2>/dev/null
      # kernel/common/ is the canonical home for kernel config fragments and
      # patches (board/, fixes/, vyos/). Any change here MUST bust the cache;
      # leaving it out caused CI run 26488626587 to silently hit a stale
      # cache entry that predated patches 0078+0079 and was missing the DTB.
      find "$GITHUB_WORKSPACE/kernel/common/kernel-config" -type f -print0 2>/dev/null | sort -z | xargs -0 cat 2>/dev/null
      find "$GITHUB_WORKSPACE/kernel/common/vyos-base"     -type f -print0 2>/dev/null | sort -z | xargs -0 cat 2>/dev/null
      find "$GITHUB_WORKSPACE/kernel/common/patches"       -type f -print0 2>/dev/null | sort -z | xargs -0 cat 2>/dev/null
      find "$GITHUB_WORKSPACE/kernel/common/files"         -type f -print0 2>/dev/null | sort -z | xargs -0 cat 2>/dev/null
      find "$GITHUB_WORKSPACE/kernel/common/scripts"       -type f -print0 2>/dev/null | sort -z | xargs -0 cat 2>/dev/null
      # bin/kernel-fixups/*.py are invoked BY ci-setup-kernel.sh (which IS
      # hashed below) but their own CONTENT was not, so editing a fixup
      # script silently replayed a stale cached kernel .deb built with the
      # OLD fixup logic (discovered 2026-07-22: F-115 v2->v3 change was
      # silently ignored across two full CI cycles because only
      # ci-setup-kernel.sh's *invocation* of F_115.py was hashed, not
      # F_115.py itself). Hash the whole directory so ANY fixup edit busts
      # the cache.
      # Tracked files only: __pycache__ and the previous run's FDO objects
      # changed the key on every run, so the kernel never came from cache.
      git -C "$GITHUB_WORKSPACE" ls-files -z -- bin/kernel-fixups | (cd "$GITHUB_WORKSPACE" && xargs -0 -r cat)
      cat "$GITHUB_WORKSPACE/bin/ci-setup-kernel.sh" 2>/dev/null
      cat "$GITHUB_WORKSPACE/bin/ci-stage-kernel.sh" 2>/dev/null
      cat "$GITHUB_WORKSPACE/bin/ci-setup-vyos-build.sh" 2>/dev/null
      cat "$GITHUB_WORKSPACE/bin/ci-build-accel-ppp.sh" 2>/dev/null
      cat "$GITHUB_WORKSPACE/bin/ci-build-oot-kmods.sh" 2>/dev/null
      git -C "$GITHUB_WORKSPACE" ls-files -z -- kernel/oot-modules/ipt-netflow | (cd "$GITHUB_WORKSPACE" && xargs -0 -r cat)
      cat "$GITHUB_WORKSPACE/bin/ci-compile-mono-dtb.sh" 2>/dev/null
      find "$GITHUB_WORKSPACE/board/dtb" -type f -print0 2>/dev/null | sort -z | xargs -0 cat 2>/dev/null
      # FDO OOT module sources (fdo.ko) are built unconditionally in every
      # single-image build (see the OOT block below) and the resulting
      # vyos-fdo-modules-*.deb is cached/replayed alongside the kernel .debs. Any
      # change to the OOT sources or to this script's OOT build invocation
      # MUST bust the kernel cache, otherwise a stale vyos-fdo-modules-*.deb would
      # be replayed on a hit (cf. the kernel/common staleness trap, run
      # 26488626587). Hashing this script itself also covers the OOT build env.
      git -C "$GITHUB_WORKSPACE" ls-files -z -- kernel/fdo/oot-modules | (cd "$GITHUB_WORKSPACE" && xargs -0 -r cat)
      cat "$GITHUB_WORKSPACE/bin/ci-build-packages.sh" 2>/dev/null
      # F-217: fold the persistent module-signing key's cert into the hash. The
      # kernel embeds this key's cert (CONFIG_MODULE_SIG_KEY) and fdo.ko is
      # signed with it; if the key ever rotates/diverges, a cached vmlinux would
      # trust a dead SKID while fdo.ko is freshly signed -> "Key was rejected"
      # at insmod (image 2323). Hashing the cert busts the kernel cache on any
      # key change so the kernel is rebuilt to embed the current cert.
      cat "$GITHUB_WORKSPACE/ask-persistent-keys/signing_key.x509" 2>/dev/null
      # Debug kernels (KUnit/lockdep, KASAN) share every source above with the
      # production kernel; without these a debug build and the next production
      # build of the same tree reuse one cache entry (run 49709483926 shipped
      # the KUnit kernel of run 49707485343).
      printf "KUNIT=%s KASAN=%s\n" "${KUNIT:-false}" "${KASAN:-false}"
      find "$GITHUB_WORKSPACE/kernel/fdo/kernel-config" "$GITHUB_WORKSPACE/kernel/fdo/kasan-config" -type f -print0 2>/dev/null | sort -z | xargs -0 cat 2>/dev/null
    } | sha256sum | cut -c1-16)
    KERNEL_CACHE_ROOT="${RUNNER_TOOL_CACHE:-/tmp}/linux-kernel-cache"
    mkdir -p "$KERNEL_CACHE_ROOT"
    # GC stale entries (14 days)
    find "$KERNEL_CACHE_ROOT" -maxdepth 1 -mindepth 1 -type d -mtime +14 -exec rm -rf {} + 2>/dev/null || true
    if [ -n "$KVER" ] && [ -n "$KERNEL_HASH" ]; then
      KERNEL_CACHE_KEY="linux-kernel_${KVER}_${KERNEL_HASH}"
      KERNEL_CACHE_HIT_DIR="$KERNEL_CACHE_ROOT/$KERNEL_CACHE_KEY"
      if [ -d "$KERNEL_CACHE_HIT_DIR" ] && \
         ls "$KERNEL_CACHE_HIT_DIR"/linux-image-*_arm64.deb >/dev/null 2>&1 && \
         ls "$KERNEL_CACHE_HIT_DIR"/accel-ppp-ng_*_arm64.deb >/dev/null 2>&1 && \
         ls "$KERNEL_CACHE_HIT_DIR"/jool_*_arm64.deb >/dev/null 2>&1 && \
         ls "$KERNEL_CACHE_HIT_DIR"/nat-rtsp_*_arm64.deb >/dev/null 2>&1 && \
         ls "$KERNEL_CACHE_HIT_DIR"/vyos-ipt-netflow_*_arm64.deb >/dev/null 2>&1; then
        if cache_debs_intact "$KERNEL_CACHE_HIT_DIR"/*.deb; then
          echo "### linux-kernel cache HIT (key=$KERNEL_CACHE_KEY)"
          # Replay .debs into package-build/linux-kernel/ (current cwd)
          for d in "$KERNEL_CACHE_HIT_DIR"/*.deb; do
            [ -f "$d" ] || continue
            cp -v "$d" "./$(basename "$d")"
          done
          # Refresh mtime on a HIT so the GC doesn't evict warm entries
          touch "$KERNEL_CACHE_HIT_DIR"
          SKIP_KERNEL_BUILD=1
        else
          echo "### linux-kernel cache MISS (key=$KERNEL_CACHE_KEY, corrupt entry evicted) — building"
          rm -rf "$KERNEL_CACHE_HIT_DIR"
        fi
      else
        echo "### linux-kernel cache MISS (key=$KERNEL_CACHE_KEY) — building"
      fi
    else
      echo "### linux-kernel cache: could not derive key (KVER='$KVER' KERNEL_HASH='$KERNEL_HASH') — building"
    fi
  fi

  ### vyos-1x .deb cache
  #
  # Cache key derivation (must be deterministic and survive across runs):
  #   * UPSTREAM_SHA — short SHA from the `commit_id = "..."` line of the
  #     vyos-1x entry in `package.toml`. This is the upstream pin in the
  #     vyos-build tree, BEFORE build.py clones+checks-out vyos-1x/. Reading
  #     it from the toml lets us compute the key without first having to
  #     clone vyos-1x (which `./build.py` does on a cache miss).
  #     INVARIANT: any logic that mutates the upstream vyos-1x source tree
  #     before `dpkg-buildpackage` runs MUST be reflected in this hash —
  #     otherwise a stale cached .deb will be replayed and overrule the fix.
  #
  # Cache lives under $RUNNER_TOOL_CACHE (set by GitHub Actions on the
  # self-hosted runner — survives across runs). On non-Actions runs the
  # /tmp fallback cache is volatile by design (local dev iteration).
  #
  # Eviction: 14-day mtime GC at the top of every cache check; harmless to
  # delete entries that are still hot — they'll just be rebuilt on next miss.
  SKIP_VYOS1X_BUILD=0
  if [ "$package" == "vyos-1x" ]; then
    UPSTREAM_SHA=$(awk -F'"' '/^commit_id/ {print $2}' package.toml 2>/dev/null | head -1 | cut -c1-12)
    hash_vyos1x_overlay() {
      TAR_OPTIONS='' LC_ALL=C tar --sort=name --format=gnu --mtime=@0 \
        --owner=0 --group=0 --numeric-owner \
        -C "$1/vyos-1x-files" -cf - . | sha256sum | cut -c1-64
    }
    SOURCE_OVERLAY_HASH=$(hash_vyos1x_overlay "$GITHUB_WORKSPACE/data")
    STAGED_OVERLAY_HASH=$(hash_vyos1x_overlay ls1046a-patches)
    if [ "$SOURCE_OVERLAY_HASH" != "$STAGED_OVERLAY_HASH" ]; then
      echo "::error::vyos-1x overlay changed after staging; rerun bin/ci-setup-vyos1x.sh" >&2
      exit 1
    fi
    PATCH_HASH=$( {
      cat "$GITHUB_WORKSPACE"/data/vyos-1x-*.patch 2>/dev/null &&
      # The staged set differs by release channel (ci-setup-vyos1x.sh).
      printf '%s\n' ls1046a-patches/vyos-1x-*.patch &&
      cat "$GITHUB_WORKSPACE"/bin/ci-setup-vyos1x.sh 2>/dev/null &&
      printf '%s\0%s\0' "$SOURCE_OVERLAY_HASH" "$STAGED_OVERLAY_HASH"
    } | sha256sum | cut -c1-16)
    VYOS1X_DEB_NAMES=(vyos-1x vyos-1x-aws vyos-1x-smoketest
      vyos-1x-vmware vyos-user-utils libvyosconfig0)
    vyos1x_bundle_intact() (
      local dir="$1" deb_name arch
      local -a debs matches
      shopt -s nullglob
      debs=("$dir"/*.deb)
      [ "${#debs[@]}" -eq "${#VYOS1X_DEB_NAMES[@]}" ] || return 1
      for deb_name in "${VYOS1X_DEB_NAMES[@]}"; do
        case "$deb_name" in
          vyos-1x|libvyosconfig0) arch=arm64 ;;
          *) arch=all ;;
        esac
        matches=("$dir/${deb_name}_"*_"${arch}.deb")
        [ "${#matches[@]}" -eq 1 ] || return 1
        [ -f "${matches[0]}" ] && [ ! -L "${matches[0]}" ] || return 1
      done
      cache_debs_intact "${debs[@]}"
    )
    vyos1x_cache_intact() (
      local dir="$1"
      [ -d "$dir" ] && [ ! -L "$dir" ] || return 1
      [ -f "$dir/SHA256SUMS" ] && [ ! -L "$dir/SHA256SUMS" ] || return 1
      vyos1x_bundle_intact "$dir" || return 1
      cd "$dir" || return 1
      export LC_ALL=C
      sha256sum -- *.deb | cmp -s - SHA256SUMS
    )
    for deb_name in "${VYOS1X_DEB_NAMES[@]}"; do
      rm -f -- "${deb_name}_"*.deb "../${deb_name}_"*.deb
    done
    CACHE_DIR="${RUNNER_TOOL_CACHE:-/tmp}/vyos-1x-cache"
    mkdir -p "$CACHE_DIR"
    find "$CACHE_DIR" -mindepth 1 -maxdepth 1 \( -name 'vyos-1x_*' -o -name '.staging.*' \) \
      -mtime +14 -exec rm -rf -- {} + 2>/dev/null || true
    if [ -n "$UPSTREAM_SHA" ] && [ -n "$PATCH_HASH" ]; then
      CACHE_KEY="vyos-1x_v4_${UPSTREAM_SHA}_${PATCH_HASH}"
      CACHE_ENTRY="$CACHE_DIR/$CACHE_KEY"
      if vyos1x_cache_intact "$CACHE_ENTRY"; then
        echo "### vyos-1x cache HIT (key=$CACHE_KEY)"
        for c in "$CACHE_ENTRY"/*.deb; do
          cp -v "$c" "../$(basename "$c")"
        done
        touch "$CACHE_ENTRY"
        SKIP_VYOS1X_BUILD=1
      elif [ -e "$CACHE_ENTRY" ] || [ -L "$CACHE_ENTRY" ]; then
        echo "### vyos-1x cache MISS (key=$CACHE_KEY, incomplete or corrupt entry evicted) — building"
        rm -rf -- "$CACHE_ENTRY"
      else
        echo "### vyos-1x cache MISS (key=$CACHE_KEY) — building"
      fi
    else
      echo "### vyos-1x cache: could not derive key (UPSTREAM_SHA='$UPSTREAM_SHA' PATCH_HASH='$PATCH_HASH') — building"
      CACHE_KEY=""
    fi
  fi

  # Restrict linux-kernel/build.py to only the kernel sub-package.
  #
  # The upstream `package.toml` defines 13 sub-packages (linux-kernel,
  # linux-firmware, accel-ppp-ng, nat-rtsp, qat, igb, ixgbe, ixgbevf, jool,
  # mlnx, realtek-r8126, realtek-r8152, ipt-netflow). With no `--packages`
  # filter, build.py iterates ALL of them, which on the LS1046A target wastes
  # ~5 minutes per build:
  #   * linux-firmware     — full git clone of huge Debian linux-firmware
  #                          tree (~2m); we don't ship the resulting .deb
  #                          (none of our config.boot.* depends on it and
  #                          ci-pick-packages.sh has no opinion either way).
  #   * accel-ppp-ng       — invokes vyos-build/.../build-accel-ppp-ng.sh,
  #                          which on ARM64 ALWAYS fails because it requires
  #                          building VPP from source first. We rebuild
  #                          accel-ppp-ng correctly below via
  #                          bin/ci-build-accel-ppp.sh (no VPP plugin).
  #   * igb/ixgbe/ixgbevf  — Intel x86-cloud NIC OOT modules; the LS1046A
  #                          has no Intel NICs (DPAA1 FMan).
  #   * qat/mlnx/realtek/jool/nat-rtsp/ipt-netflow — none of these are in
  #                          our package-lists or config.boot.* defaults,
  #                          and none of our hooks reference them.
  # `build.py` swallows individual package failures (prints "Failed to build
  # package X" and continues), so dropping these is purely a time saving and
  # does not change the ISO contents.
  #
  # vyos-1x has no sub-packages — invoke unfiltered.
  if [ "$package" == "linux-kernel" ]; then
    # Defensive: nuke any stale linux source tree / symlink left over from a
    # previous build on this persistent self-hosted runner. build.py's
    # build_kernel() guards source download with `if not os.path.exists('linux'):`
    # so a stale `linux -> linux-6.18.29/` symlink (from an interrupted earlier
    # build experiment) silently skips the curl of `linux-{kernel_version}.tar.xz`
    # and reuses whatever happens to be on disk. `make kernelversion` then reads
    # the wrong version from the stale tree → dpkg builds linux-image-6.18.29-vyos
    # while defaults.toml says 6.18.28 → upstream OOT kmods (jool/nat-rtsp/
    # ipt-netflow built against linux-image-6.18.28-vyos) become uninstallable in
    # the chroot. Symptom seen on run 25699468756 (vpp): chroot_install-packages
    # failed with "jool : Depends: linux-image-6.18.28-vyos but it is not installable".
    # This rm is a no-op on hosted runners (fresh workspace) and on cold self-hosted
    # workspaces; it costs nothing on warm ones except the re-download of the
    # canonical tarball from kernel.org (~150MB, ~5s on the Cobalt 100 link).
    if [ "$SKIP_KERNEL_BUILD" -eq 1 ]; then
      echo "### Skipping ./build.py for linux-kernel (cache hit)"
    else
      # Remove stale tarball trees, but PRESERVE the git-cache symlink
      # (bin/clone-kernel.sh -> $CACHE): build.py uses it as the kernel
      # source, and its upstream blobs are what make git apply --3way
      # work for the drifted board series. The blanket `rm -rf linux`
      # (ada0bfe2, stale-symlink defense) silently forced every kernel
      # cache MISS onto the tarball path, where the series cannot
      # bootstrap on a bumped kernel (ARM64-runner2 2026-08-14).
      if [ -L linux ]; then
        if [ "$(readlink -f linux)" != "$(readlink -f "$CACHE")" ]; then
          echo "### Stale linux symlink ($(readlink linux)) — removing"
          rm -f linux
        else
          echo "### Keeping git-cache symlink: linux -> $CACHE"
        fi
      fi
      echo "### Removing stale tarball source trees before kernel build"
      rm -rf linux-[0-9]* linux-*.tar.xz linux-*.tar.sign 2>/dev/null || true
      # F-217/kernel-skew: purge stale kernel .debs from BOTH the package dir
      # and the git-cache parent before building. bindeb-pkg writes into the
      # cache parent (git-cache symlink path); the later lift step copies
      # linux-*_arm64.deb from there, so a PREVIOUS run's .deb (different +b
      # suffix) would otherwise be lifted alongside the fresh one and the guard
      # could pick the wrong file (run 32325140967 picked +b...0140 over the
      # fresh +b...0235). Leave only what THIS build produces.
      rm -f linux-image-*_arm64.deb linux-headers-*_arm64.deb \
            linux-libc-dev_*_arm64.deb linux-image-*-dbg_*_arm64.deb 2>/dev/null || true
      if [ -L linux ] && [ "$(readlink -f linux)" = "$(readlink -f "$CACHE")" ]; then
        rm -f "${CACHE%/linux}"/linux-image-*_arm64.deb \
              "${CACHE%/linux}"/linux-headers-*_arm64.deb \
              "${CACHE%/linux}"/linux-libc-dev_*_arm64.deb \
              "${CACHE%/linux}"/linux-image-*-dbg_*_arm64.deb 2>/dev/null || true
      fi
      ./build.py --packages linux-kernel
    fi
  elif [ "$SKIP_VYOS1X_BUILD" -eq 1 ]; then
    echo "### Skipping ./build.py for vyos-1x (cache hit)"
  else
    # Defensive: reset any pre-existing $package checkout to clean
    # tracked state right before build.py runs. For vyos-1x, ci-setup-
    # vyos1x.sh does an earlier reset in its own "Setup vyos-1x patches"
    # step, but on this persistent self-hosted/local runner that step and
    # this one can be minutes apart with kernel/DTB/vyos-build setup
    # running in between — 2026-08-04 debugging found the vyos-1x checkout
    # re-dirtied (python/vyos/system/grub.py showing modified) by the time
    # build.py's own `git checkout <commit_id>` ran here, even though it
    # was verified clean immediately after the earlier reset. For vpp
    # (no earlier reset exists), the SAME persistent-checkout class of
    # problem showed up as a worse failure: a previous build's incomplete
    # `git am` left .git/rebase-apply behind, which makes every subsequent
    # `git am` in build_cmd's patch loop fail outright with "previous
    # rebase directory still exists" until cleared — plus separate leftover
    # unstaged modifications from a prior successful build. `git am --abort`
    # needs a committer identity; use the same -c override the build_cmd
    # patch loops use (`git -c user.email=... -c user.name=vyos am`)
    # rather than touching
    # global git config. Neither exact intervening re-dirty cause was
    # pinned down; reset again here, closest to the point of actual use,
    # rather than leave it to chance.
    # NOTE: this block runs AFTER `cd "$package"` (line 41), so cwd is
    # already e.g. `.../package-build/vpp/`. build.py's own repo_dir is
    # `Path(repo_name)` == `$package` *relative to that cwd* (e.g.
    # `vpp/vpp/.git` from the repo root, but just `$package/.git`, i.e.
    # `vpp/.git` relative to the already-cd'd-into-vpp/ cwd here). An
    # earlier fix (2026-10-04, reverted same day) mistakenly used
    # "$package/$package" throughout this block -- that double-nests one
    # level too deep relative to the post-cd cwd and silently kept the
    # whole block dead (paths never existed, same net effect as the
    # original bug it was meant to fix). Confirmed via log trace showing
    # a real nested checkout only at .../package-build/vpp/vpp/ (one level
    # below the already-cd'd cwd), i.e. plain "$package" is correct here.
    if [ -d "$package/.git" ]; then
      if [ -d "$package/.git/rebase-apply" ]; then
        git -c user.email=maintainers@vyos.net -c user.name=vyos -C "$package" am --abort || true
      fi
      # 2026-08-04: a plain `reset --hard HEAD` only fixes DIRTY state, not
      # STALE state -- build.py's own `git checkout <commit_id>` never
      # fetches, so a persistent local checkout can silently fall behind
      # its remote branch forever. Hit this exact case for vpp: the local
      # checkout was one commit behind origin/stable/2510, and the missing
      # commit's absence made an otherwise-clean upstream VyOS patch
      # (0001-linux-cp-add-support-for-xfrm-netlink-notifcation.patch)
      # fail to apply -- confirmed by testing the identical patch against
      # a freshly-fetched worktree, where it applied with zero errors.
      # Extract this package's OWN commit_id from package.toml (a toml
      # file can define multiple [[packages]] blocks with different
      # commit_ids -- e.g. vpp/package.toml has both "vyos-vpp-patches"
      # @ rolling and "vpp" @ stable/2510 -- so match name==$package, not
      # just the first commit_id line in the file) and fetch+reset to it.
      # Falls back to a plain HEAD reset if the fetch fails for any
      # reason (offline, ref renamed, etc.) rather than hard-failing.
      PKG_COMMIT_ID=$(awk -v pkg="$package" '
        /^\[\[packages\]\]/ { name=""; cid="" }
        /^name[ \t]*=/ { gsub(/"/,""); n=$0; sub(/^name[ \t]*=[ \t]*/,"",n); name=n }
        /^commit_id[ \t]*=/ { gsub(/"/,""); c=$0; sub(/^commit_id[ \t]*=[ \t]*/,"",c); cid=c }
        name==pkg && cid!="" { print cid; exit }
      ' package.toml 2>/dev/null)
      if [ -n "$PKG_COMMIT_ID" ] && git -C "$package" fetch origin "$PKG_COMMIT_ID" 2>/dev/null; then
        git -C "$package" reset --hard FETCH_HEAD
        echo "### $package: fetched + reset to origin's current $PKG_COMMIT_ID immediately before build.py"
      else
        git -C "$package" reset --hard HEAD
        echo "### $package: fetch unavailable/failed, reset to local HEAD immediately before build.py"
      fi
      git -C "$package" clean -fdq
      # 2026-08-05: git clean -fdq (no -x) never touches gitignored paths.
      # vpp/.gitignore excludes /build-root/build-*/ and /build-root/
      # install-*/ (the actual CMake/ninja build+install trees) precisely
      # so `git clean` won't nuke /build-root/.ccache alongside them --
      # but that means those build-output directories silently persist
      # and accumulate state across every local build attempt on this
      # persistent runner. Traced a real failure to this: "make: ***
      # No rule to make target 'gcc'. Stop." inside build-root/, which
      # did not reproduce when the exact same `make ... pkg-deb` command
      # was rerun by hand once, immediately after -- consistent with a
      # corrupted CMakeCache.txt/build tree from an earlier interrupted
      # run, not a real Makefile bug. Remove just the build-*/install-*
      # trees (glob, not -x) so /build-root/.ccache is preserved.
      rm -rf "$package"/build-root/build-*/ "$package"/build-root/install-*/ 2>/dev/null || true
    fi
    # dev-build.sh exports CC="ccache gcc"; CI sets no CC. Match CI.
    env -u CC ./build.py
  fi

  ### Populate vyos-1x cache after a successful build (cache miss path)
  #
  # cwd here is `vyos-build/scripts/package-build/vyos-1x/` (we cd'd into
  # $package above). build.py's `repo_dir = Path('vyos-1x')` makes the
  # actual git clone live at `./vyos-1x/`. dpkg-buildpackage runs with
  # cwd=repo_dir and emits .debs to repo_dir.parent — which is `./` here.
  # Glob both locations defensively so future refactors of build.py /
  # copy_packages don't silently re-break the guard.
  if [ "$package" == "vyos-1x" ] && [ "$SKIP_VYOS1X_BUILD" -eq 0 ] && [ -n "${CACHE_KEY:-}" ]; then
    (
      stage=$(mktemp -d "$CACHE_DIR/.staging.${CACHE_KEY}.XXXXXXXX")
      trap 'rm -rf -- "$stage"' EXIT
      for deb_name in "${VYOS1X_DEB_NAMES[@]}"; do
        for built in "${deb_name}_"*.deb "../${deb_name}_"*.deb; do
          [ -f "$built" ] || continue
          dest="$stage/$(basename "$built")"
          if [ -e "$dest" ]; then
            if ! cmp -s -- "$built" "$dest"; then
              echo "::error::conflicting vyos-1x build artifacts: $built and $dest" >&2
              exit 1
            fi
          else
            cp -- "$built" "$dest"
          fi
        done
      done
      if ! ls "$stage"/vyos-1x_*_arm64.deb >/dev/null 2>&1; then
        echo "::error::vyos-1x build produced no vyos-1x_*_arm64.deb in either ./ or ../ — refusing to build ISO with unpatched upstream vyos-1x" >&2
        exit 1
      fi
      if ! vyos1x_bundle_intact "$stage"; then
        echo "::error::incomplete or invalid vyos-1x .deb bundle; expected: ${VYOS1X_DEB_NAMES[*]}" >&2
        exit 1
      fi
      (
        cd "$stage" || exit 1
        export LC_ALL=C
        sha256sum -- *.deb > SHA256SUMS
      )
      chmod 755 "$stage"
      if mv -T -n -- "$stage" "$CACHE_ENTRY" && [ ! -e "$stage" ]; then
        echo "### Cached ${#VYOS1X_DEB_NAMES[@]} vyos-1x .deb(s) under key $CACHE_KEY"
      elif vyos1x_cache_intact "$CACHE_ENTRY"; then
        echo "### vyos-1x cache already populated (key=$CACHE_KEY)"
      else
        echo "::error::could not publish complete vyos-1x cache entry: $CACHE_ENTRY" >&2
        exit 1
      fi
    )
  fi

  [ "$package" == "keepalived" ] && apt-get remove -y libsnmp-dev

  # OOT v2 snapshot extraction (post-bindeb-pkg): extract headers .deb into
  # oot-kernel-snapshot/ for OOT module builds (vyos-fdo-modules, jool, etc.).
  # The .debs are in this package dir after build.py's post-processing (bindeb-pkg
  # wrote them to the parent of the kernel source tree; the previous
  # ci-setup-kernel.sh injection ran BEFORE bindeb-pkg and could not find the .debs).
  if [ "$package" == "linux-kernel" ]; then
    FDO_SNAP_DIR="./oot-kernel-snapshot"
    # F-217 fix: MUST be the SAME absolute path the kernel key-gen used
    # (ci-setup-kernel.sh injects ASK_KEY_DIR=${GITHUB_WORKSPACE}/ask-persistent-keys
    # into build-kernel.sh). The old "./ask-persistent-keys" resolved to the
    # package-build/linux-kernel dir — a different location than the kernel
    # source root symlink — so fdo.ko got signed with a different key than the
    # one embedded in vmlinux (image 2323 "Key was rejected by service").
    ASK_KEY_DIR="${GITHUB_WORKSPACE}/ask-persistent-keys"
    ASK_KEY_PEM="$ASK_KEY_DIR/signing_key.pem"
    ASK_KEY_X509="$ASK_KEY_DIR/signing_key.x509"
    KERNEL_DIR="linux"
    if [ -d "$ASK_KEY_DIR" ]; then
      FDO_HEADERS_DEB=$(ls ./linux-headers-*-vyos_*_arm64.deb 2>/dev/null | head -1 || true)
      if [ -z "$FDO_HEADERS_DEB" ]; then
        DEB_PARENT="${CACHE%/linux}"
        FDO_HEADERS_DEB=$(ls "$DEB_PARENT"/linux-headers-*-vyos_*_arm64.deb 2>/dev/null | head -1 || true)
      fi
      if [ -n "$FDO_HEADERS_DEB" ] && [ -f "$ASK_KEY_PEM" ]; then
        echo "I: FDO v2 — extracting $FDO_HEADERS_DEB into $FDO_SNAP_DIR/extracted/"
        rm -rf "$FDO_SNAP_DIR"
        mkdir -p "$FDO_SNAP_DIR/extracted"
        dpkg-deb -x "$FDO_HEADERS_DEB" "$FDO_SNAP_DIR/extracted"
        FDO_KSRC=$(find "$FDO_SNAP_DIR/extracted/usr/src" -maxdepth 1 -type d -name 'linux-headers-*' 2>/dev/null | head -1)
        if [ -n "$FDO_KSRC" ]; then
          ln -sfn "$(readlink -f "$FDO_KSRC")" "$FDO_SNAP_DIR/ksrc"
          mkdir -p "$FDO_KSRC/certs"
          cp "$ASK_KEY_PEM"  "$FDO_KSRC/certs/signing_key.pem"
          cp "$ASK_KEY_X509" "$FDO_KSRC/certs/signing_key.x509"
          # F-217 fix: assert the snapshot signing key is byte-identical to the
          # persistent key vmlinux embedded. If these ever diverge again, fail
          # the build here instead of shipping an fdo.ko the kernel rejects.
          if ! cmp -s "$ASK_KEY_X509" "$FDO_KSRC/certs/signing_key.x509"; then
            echo "::error::FDO F-217: snapshot signing key differs from persistent key ($ASK_KEY_X509)"
            exit 1
          fi
          ASK_KEY_SKID=$(openssl x509 -in "$ASK_KEY_X509" -inform DER -noout \
            -ext subjectKeyIdentifier 2>/dev/null | tail -1 | tr -d ' ')
          echo "I: FDO F-217 — persistent signing key SKID=${ASK_KEY_SKID:-unknown}"
          if [ -d "${KERNEL_DIR}/include/linux/fsl" ]; then
            mkdir -p "$FDO_KSRC/include/linux/fsl"
            cp -av "${KERNEL_DIR}/include/linux/fsl/." "$FDO_KSRC/include/linux/fsl/" 2>&1 | tail -5 || true
            echo "I: FDO v2 — copied include/linux/fsl/ headers into snapshot"
          fi
          for f in qman.h bman.h; do
            if [ -f "${KERNEL_DIR}/include/soc/fsl/$f" ]; then
              mkdir -p "$FDO_KSRC/include/soc/fsl"
              cp "${KERNEL_DIR}/include/soc/fsl/$f" "$FDO_KSRC/include/soc/fsl/$f"
              echo "I: FDO v2 — copied include/soc/fsl/$f into snapshot"
            fi
          done
          touch "$FDO_SNAP_DIR/.done"
          echo "I: FDO v2 — snapshot ready: $FDO_SNAP_DIR/ksrc -> $FDO_KSRC"
          ls -la "$FDO_KSRC/Module.symvers" "$FDO_KSRC/scripts/sign-file" "$FDO_KSRC/certs/signing_key.pem" 2>&1 || true
        else
          echo "WARNING: FDO v2 — extracted .deb but no usr/src/linux-headers-* dir found"
        fi
      else
        echo "WARNING: FDO v2 — snapshot skipped: FDO_HEADERS_DEB='$FDO_HEADERS_DEB' ASK_KEY_PEM='$ASK_KEY_PEM'"
      fi
    fi
  fi

  ### Kernel build validation — fail fast on silent failures
  if [ "$package" == "linux-kernel" ]; then
    # bindeb-pkg writes the .debs to the PARENT of the kernel source dir.
    # Tarball path: parent is this package dir. Git-cache path
    # (linux -> $CACHE): they land in $CACHE's parent instead, and
    # build.py's copy_packages() globs the package dir, finds nothing,
    # and prints "Copied generated .deb packages" anyway. Lift them here
    # so the guard and the cache-staging below see them. Not on a cache hit: the
    # parent then holds whatever the last build left, possibly another kernel.
    if [ "$SKIP_KERNEL_BUILD" -eq 0 ] && [ -L linux ] && [ "$(readlink -f linux)" = "$(readlink -f "$CACHE")" ]; then
      DEB_PARENT="${CACHE%/linux}"
      echo "### Lifting kernel .debs from git-cache parent: $DEB_PARENT"
      cp -v "$DEB_PARENT"/linux-*_arm64.deb . 2>/dev/null || true
    fi
    KERNEL_DEB_COUNT=$(find . -maxdepth 1 -name 'linux-image-*.deb' ! -name '*-dbg*' | wc -l)
    if [ "$KERNEL_DEB_COUNT" -eq 0 ]; then
      echo ""
      echo "###############################################################"
      echo "### FATAL: Kernel build produced NO linux-image .deb files! ###"
      echo "###############################################################"
      echo ""
      echo "The VyOS build.py swallowed the kernel build failure."
      echo "Check build-kernel.sh output above for the actual error."
      echo ""
      echo "Common causes:"
      echo "  - Patch failed to apply"
      echo "  - Kconfig symbol conflict"
      echo "  - Missing kernel dependency"
      echo ""
      exit 1
    fi
    echo "### Kernel build OK: found $KERNEL_DEB_COUNT .deb file(s)"
    ls -lh linux-image-*.deb 2>/dev/null || true

    # F-217/kernel-skew hard guard: a FAILED bindeb-pkg leaves the PREVIOUS
    # run's stale linux-image .deb in the git-cache parent, which the lift step
    # above copies in — so the count check passes while shipping an old kernel
    # (exactly how a broken fixup silently shipped stale vmlinuz + mismatched
    # signing key). Detect it: the produced .deb version MUST carry the
    # per-build +b<suffix> we requested. If it only has the bare KERNEL-1
    # version, the fresh build did not happen -> FAIL instead of masking.
    # A cache hit carries the suffix of the build that filled the cache; its key
    # covers the kernel inputs and the signing cert, and ci-build-iso.sh still
    # compares the ISO's vmlinuz with the .deb.
    if [ -n "${BUILD_VERSION:-}" ] && [ "$SKIP_KERNEL_BUILD" -eq 0 ]; then
      EXPECT_SUFFIX="$(printf "%s" "$BUILD_VERSION" | tr -cd '0-9.' | sed 's/^[.]*//;s/[.]*$//')"
      if [ -n "$EXPECT_SUFFIX" ]; then
        PRODUCED=$(find . -maxdepth 1 -name "linux-image-*-vyos_*+b${EXPECT_SUFFIX}_arm64.deb" ! -name '*-dbg*' -print | head -1)
        if [ -n "$PRODUCED" ]; then
          echo "### F-217: kernel .deb carries per-build version +b${EXPECT_SUFFIX} (fresh build confirmed): $PRODUCED"
        else
          echo "::error::F-217: no linux-image .deb carries the required per-build suffix +b${EXPECT_SUFFIX}"
          echo "::error::The bindeb-pkg build FAILED or only STALE cached .debs were lifted — refusing to ship a mismatched kernel."
          ls -lh linux-image-*.deb 2>/dev/null || true
          exit 1
        fi
      fi
    fi
  fi

  ### Build LS1046A board DTB from kernel source (before cleanup)
  if [ "$package" == "linux-kernel" ] && [ "$SKIP_KERNEL_BUILD" -eq 1 ]; then
    ### Cache-hit DTB replay — kernel source tree does not exist, so we
    ### restore the DTB straight from the cache directory into the
    ### includes.binary / includes.chroot trees. accel-ppp-ng .debs were
    ### already replayed at the top of this iteration alongside the kernel
    ### .debs, so this block has no other side effects.
    echo "### linux-kernel cache HIT: replaying cached DTB (skipping kernel-source-dependent steps)"
    INCLUDES_BIN="$GITHUB_WORKSPACE/vyos-build/data/live-build-config/includes.binary"
    INCLUDES_CHR="$GITHUB_WORKSPACE/vyos-build/data/live-build-config/includes.chroot"
    CACHED_DTB="$KERNEL_CACHE_HIT_DIR/mono-gateway-dk.dtb"
    if [ -f "$CACHED_DTB" ]; then
      mkdir -p "$INCLUDES_BIN" "$INCLUDES_CHR/boot"
      cp "$CACHED_DTB" "$INCLUDES_BIN/mono-gw.dtb"
      cp "$CACHED_DTB" "$INCLUDES_BIN/mono-gw-mainline.dtb"
      cp "$CACHED_DTB" "$INCLUDES_CHR/boot/mono-gw.dtb"
      echo "### DTB replayed from cache: $(stat -c '%s bytes' "$CACHED_DTB")"
    else
      echo "FATAL: linux-kernel cache HIT but cached DTB missing at $CACHED_DTB"
      echo "FATAL: refusing to ship without a board DTB"
      exit 1
    fi
    echo "### accel-ppp-ng .debs (replayed from cache):"
    ls -lh accel-ppp-ng_*_arm64.deb 2>/dev/null || { echo "::error::FATAL: cache HIT but no accel-ppp-ng_*_arm64.deb in cached bundle" >&2; exit 1; }
    echo "### Stock-VyOS OOT kmod .debs (replayed from cache):"
    for oot_glob in "jool_*_arm64.deb" "nat-rtsp_*_arm64.deb" "vyos-ipt-netflow_*_arm64.deb"; do
      ls -lh $oot_glob 2>/dev/null || { echo "::error::FATAL: cache HIT but no ${oot_glob} in cached bundle" >&2; exit 1; }
    done
    echo "### FDO vyos-fdo-modules .deb (replayed from cache):"
    ls -lh vyos-fdo-modules-*.deb 2>/dev/null || { echo "FATAL: cache HIT but no vyos-fdo-modules-*.deb in cached bundle"; echo "FATAL: rm -rf '$KERNEL_CACHE_HIT_DIR' and rebuild to repopulate"; exit 1; }
  elif [ "$package" == "linux-kernel" ]; then
    # Find the actual kernel source tree (has Makefile + arch/arm64).
    # `find -name 'linux-*'` matches both linux-6.6.x/ (the kernel) AND
    # linux-firmware/ (just firmware blobs). We must exclude the latter,
    # and also require the presence of arch/arm64/ to distinguish.
    KSRC=""
    # Git-cache path: the kernel source is the `linux` symlink into
    # ~/kernel-git-cache/linux — no linux-*/ directory exists under
    # the package dir. Accept the symlink when it points at the cache.
    if [ -L linux ] && [ "$(readlink -f linux)" = "$(readlink -f "$CACHE")" ]; then
      if [ -f linux/Makefile ] && [ -d linux/arch/arm64 ]; then
        KSRC="linux"
      fi
    fi
    if [ -z "$KSRC" ]; then
      for candidate in $(find . -maxdepth 1 -type d -name 'linux-*' | sort); do
        case "$(basename "$candidate")" in
          linux-firmware|linux-headers*|linux-libc-dev*|linux-doc*) continue ;;
        esac
        if [ -f "$candidate/Makefile" ] && [ -d "$candidate/arch/arm64" ]; then
          KSRC="$candidate"
          break
        fi
      done
    fi
    if [ -z "$KSRC" ]; then
      echo ""
      echo "################################################################"
      echo "### FATAL: Could not locate kernel source tree under $(pwd)"
      echo "### Directories found:"
      find . -maxdepth 1 -type d -name 'linux-*' | sed 's/^/###   /'
      echo "################################################################"
      exit 1
    fi
    echo "### Kernel source tree: $KSRC"
    if [ -n "$KSRC" ] && [ -d "$KSRC/arch/arm64/boot/dts/freescale" ]; then
      DTS_DIR="$KSRC/arch/arm64/boot/dts/freescale"
      INCLUDES_BIN="$GITHUB_WORKSPACE/vyos-build/data/live-build-config/includes.binary"
      INCLUDES_CHR="$GITHUB_WORKSPACE/vyos-build/data/live-build-config/includes.chroot"

      # Always ensure base DTS is in the kernel tree
      cp "$GITHUB_WORKSPACE/board/dtb/mono-gateway-dk.dts" "$DTS_DIR/mono-gateway-dk.dts"

      # DTB selection (flavor-free since 2026-07-26).
      #
      # The MAINLINE DTB is the one and only primary. The kernel uses mainline
      # DPAA1 + the phylink/SFP state machine; the old SDK DTB forced phylink
      # into fixed/10gbase-r fallback and rejected every SFP+ module with
      # "unsupported SFP module: no common interface modes".
      #
      # The SDK DTB path that used to run under FLAVOR=ask is gone: its inputs
      # (board/dtb/mono-gateway-dk-sdk.dts and board/dtb/sdk-dtsi/) were
      # deleted with the ASK 1.x SDK overlay, so the `if [ -f ... ]` guarding
      # it had been permanently false. ci-compile-mono-dtb.sh already builds
      # only board/dtb/mono-gateway-dk.dts.
      echo "### Building mainline DTB from kernel source"
      MAKE_RC=0
      make -C "$KSRC" freescale/mono-gateway-dk.dtb 2>&1 | tail -10 || MAKE_RC=$?
      MONO_DTB="$DTS_DIR/mono-gateway-dk.dtb"
      if [ -f "$MONO_DTB" ]; then
        cp "$MONO_DTB" "$INCLUDES_BIN/mono-gw.dtb"
        cp "$MONO_DTB" "$INCLUDES_CHR/boot/mono-gw.dtb"
        # Named alias kept for diagnostic parity with the fallback path.
        cp "$MONO_DTB" "$INCLUDES_BIN/mono-gw-mainline.dtb"
        echo "### Mainline DTB built: $(stat -c '%s bytes' "$MONO_DTB") → mono-gw.dtb"
      elif [ -f "$GITHUB_WORKSPACE/board/dtb/mono-gw.dtb" ] \
           && [ "$(stat -c %Y "$GITHUB_WORKSPACE/board/dtb/mono-gw.dtb")" -gt "$(stat -c %Y "$GITHUB_WORKSPACE/board/dtb/mono-gateway-dk.dts")" ]; then
        # ci-compile-mono-dtb.sh ran earlier in this CI run (workflow step
        # "Compile Mono DTB from DTS"; bin/local-build.sh for local builds) and
        # produced board/dtb/mono-gw.dtb FROM the current DTS in this workspace
        # by sparse-cloning linux-stable at the matching kernel tag. We verify
        # by mtime ordering, so a stale committed DTB cannot sneak past. The
        # in-kernel-tree build above blew up because vyos-build's bindeb-pkg
        # wipes .config after packaging, leaving the tree unconfigured for the
        # dtbs target. Re-using the pre-compiled DTB is safe — same DTS, same
        # kernel tag.
        cp "$GITHUB_WORKSPACE/board/dtb/mono-gw.dtb" "$INCLUDES_BIN/mono-gw.dtb"
        cp "$GITHUB_WORKSPACE/board/dtb/mono-gw.dtb" "$INCLUDES_CHR/boot/mono-gw.dtb"
        cp "$GITHUB_WORKSPACE/board/dtb/mono-gw.dtb" "$INCLUDES_BIN/mono-gw-mainline.dtb"
        echo "### Fell back to pre-compiled board/dtb/mono-gw.dtb (mtime > DTS mtime; in-tree make failed rc=$MAKE_RC because bindeb-pkg cleaned .config)"
      else
        # The historical fallback — shipping the possibly-stale committed
        # board/dtb/mono-gw.dtb unconditionally — is exactly how the missing
        # DWC3 USB stability quirks slipped past CI. Refuse instead.
        echo "FATAL: mainline DTB build failed (rc=$MAKE_RC) and no fresh pre-compiled DTB available;"
        echo "FATAL: refusing to ship a stale board/dtb/mono-gw.dtb."
        exit 1
      fi
    fi

    ### FDO OOT kernel modules (fdo.ko)
    #
    # Build and sign the FDO OOT module .ko against the kernel source
    # tree we just compiled. Must run BEFORE the post-build cleanup that
    # deletes $KSRC at the end of this iteration — the OOT build needs
    # Module.symvers, scripts/sign-file, and certs/signing_key.{pem,x509}
    # all of which live inside $KSRC.
    #
    # The signed .ko is packaged as a .deb under $PKG_DIR (the current
    # `linux-kernel/` package-build dir), where bin/ci-pick-packages.sh's
    # `find scripts/package-build -name '*.deb'` sweep will pick it up.
    #
    # Single-image: fdo.ko is built UNCONDITIONALLY and ships dormant in
    # every ISO (the FLAVOR=ask gate was retired with the 2026-06-14 flavor
    # collapse). fdo.ko links only against the common board fman_cc_*/fman_hm_*
    # substrate — the dead ask-flavor in-tree patches stay unapplied — so it
    # compiles in the default build. The operator engages the datapath at
    # runtime per plans/DUAL-DATAPLANE.md.
    FDO_OOT_BUILDER="$GITHUB_WORKSPACE/kernel/fdo/oot-modules/fdo/ci-build.sh"
    if [ -n "$KSRC" ] && [ -x "$FDO_OOT_BUILDER" ]; then
      KSRC_ABS_FDO="$(cd "$KSRC" && pwd)"
      echo "### single-image: building FDO OOT kernel modules (fdo.ko, dormant)"
      # F-069a-FIX: change extern→definition in dpaa_eth.c so the linker
      # can resolve fman_pcd_ic_vaddr.  Both ci-setup-kernel.sh fixups
      # and build-kernel.sh inject extern declarations; exactly one
      # compilation unit must provide the definition.
      if [ -f "$KSRC_ABS_FDO/drivers/net/ethernet/freescale/dpaa/dpaa_eth.c" ]; then
        sed -i 's/^extern void \*fman_pcd_ic_vaddr;$/void *fman_pcd_ic_vaddr;/' "$KSRC_ABS_FDO/drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"
        sed -i 's/^extern void \*fman_pcd_ic_buf_base;$/void *fman_pcd_ic_buf_base;/' "$KSRC_ABS_FDO/drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"
        echo "### F-069a-FIX: extern→definition in dpaa_eth.c"
      fi
      # F-094-FIX: ensure the OOT module's kernel header snapshot has the
      # struct definition and updated signature.  The ci-setup-kernel.sh
      # fixups target the main kernel tree, but the OOT module builds
      # against the snapshot at oot-kernel-snapshot/extracted/.
      # Snapshot lives in this package dir (FDO_SNAP_DIR=${CWD}/oot-kernel-snapshot
      # in the injected build-kernel.sh block), NOT next to the physical
      # kernel tree — on the git-cache path KSRC_ABS_FDO/.. is the cache root.
      SNAP_HDR=$(ls ./oot-kernel-snapshot/extracted/usr/src/linux-headers-*/include/linux/fsl/fman_pcd.h 2>/dev/null | head -1) || true
      if [ -f "$SNAP_HDR" ]; then
        if ! grep -q 'struct fman_pcd_fe_flow_action {' "$SNAP_HDR"; then
          sed -i '/^int fman_pcd_fe_engage/i/* F-094: Structured flow action.\n */\n#define FMAN_FE_FLOW_KEY_MAX   56\nstruct fman_pcd_fe_flow_action {\n\tu8   key[FMAN_FE_FLOW_KEY_MAX];\n\tu8   key_size;\n\tunsigned long enq_off;\n\tu32  flags;\n};\n' "$SNAP_HDR"
          echo "### F-094-FIX: added struct to snapshot header"
        fi
        if grep -q 'const u8 \*key, u8 key_size, unsigned long enq_off' "$SNAP_HDR"; then
          sed -i 's/const u8 \*key, u8 key_size, unsigned long enq_off);/const struct fman_pcd_fe_flow_action *action);/' "$SNAP_HDR"
          echo "### F-094-FIX: updated flow_add signature in snapshot header"
        fi
      fi
      # Cross-build env is already exported by the kernel build above
      # (ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu-). Pass through.
      # Pass the package-relative KSRC so ci-build.sh's snapshot lookup
      # (dirname "$KSRC"/oot-kernel-snapshot) resolves to this package dir
      # on BOTH paths; the absolute physical path (git-cache path) would
      # make it look for the snapshot inside ~/kernel-git-cache/.
      ARCH=arm64 CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}" \
        "$FDO_OOT_BUILDER" "$KSRC" "$(pwd)"
      echo "### FDO OOT module .deb(s) in package dir:"
      ls -lh vyos-fdo-modules-*.deb 2>/dev/null || { echo "FATAL: no vyos-fdo-modules-*.deb produced"; exit 1; }
    else
      echo "FATAL: cannot build FDO OOT modules:"
      echo "FATAL:   KSRC='$KSRC'"
      echo "FATAL:   FDO_OOT_BUILDER='$FDO_OOT_BUILDER' (must be executable)"
      exit 1
    fi

    ### Build accel-ppp-ng ARM64 packages (daemon + kernel modules)
    # Must happen while kernel source tree ($KSRC) still exists
    if [ -n "$KSRC" ] && [ -x "$GITHUB_WORKSPACE/bin/ci-build-accel-ppp.sh" ]; then
      KSRC_ABS_ACCEL="$(cd "$KSRC" && pwd)"
      # bindeb-pkg runs `make clean` which removes .config. Regenerate it
      # so OOT module builds (accel-ppp-ng, fdo.ko) can find the kernel config.
      if [ ! -f "$KSRC_ABS_ACCEL/.config" ]; then
        echo "### Restoring shipped .config from linux-image .deb"
        # olddefconfig with no .config silently falls back to the arch
        # DEFAULT defconfig, which is NOT the shipped kernel config;
        # extract the exact one from /boot/config-* in the image .deb.
        KIMG=$(find . -maxdepth 1 -name 'linux-image-*.deb' ! -name '*-dbg*' | head -1)
        rm -rf /tmp/kimg && mkdir -p /tmp/kimg
        if [ -n "$KIMG" ] && dpkg-deb -x "$KIMG" /tmp/kimg 2>/dev/null; then
          KCONF=$(find /tmp/kimg/boot -name 'config-*' 2>/dev/null | head -1)
          if [ -n "$KCONF" ]; then
            cp "$KCONF" "$KSRC_ABS_ACCEL/.config"
            echo "###   restored $KCONF"
          fi
        fi
        make -C "$KSRC_ABS_ACCEL" olddefconfig ARCH=arm64 2>&1 | tail -3 || true
      fi
      # bindeb-pkg also wiped Module.symvers; the headers snapshot carries
      # the complete one (built-ins + modules). Restore it so modpost can
      # resolve symbols for OOT module builds against this tree.
      if [ ! -f "$KSRC_ABS_ACCEL/Module.symvers" ]; then
        SNAP_SYMVERS=$(find ./oot-kernel-snapshot/extracted/usr/src -maxdepth 2 -name 'Module.symvers' 2>/dev/null | head -1)
        if [ -n "$SNAP_SYMVERS" ]; then
          cp "$SNAP_SYMVERS" "$KSRC_ABS_ACCEL/Module.symvers"
          echo "### Restored Module.symvers from headers snapshot"
        fi
      fi
      echo "### Building accel-ppp-ng ARM64 packages"
      if ! "$GITHUB_WORKSPACE/bin/ci-build-accel-ppp.sh" "$KSRC_ABS_ACCEL" "$(pwd)"; then
        echo "::error::FATAL: accel-ppp-ng build failed — refusing to ship ISO without PPPoE/L2TP" >&2
        exit 1
      fi
      echo "### accel-ppp-ng .debs in package dir:"
      ls -lh accel-ppp-ng_*_arm64.deb 2>/dev/null || { echo "::error::FATAL: no accel-ppp-ng_*_arm64.deb produced" >&2; exit 1; }
    else
      echo "::error::FATAL: cannot build accel-ppp-ng (KSRC='$KSRC', builder='$GITHUB_WORKSPACE/bin/ci-build-accel-ppp.sh')" >&2
      exit 1
    fi

    ### Build stock-VyOS OOT kernel modules (jool, nat-rtsp, vyos-ipt-netflow)
    # T-OA-A1..A3: signed with ask-persistent-keys and SKID/serial-verified
    # against vmlinuz's embedded certificate.
    if [ -n "$KSRC" ] && [ -x "$GITHUB_WORKSPACE/bin/ci-build-oot-kmods.sh" ]; then
      KSRC_ABS_OOT="$(cd "$KSRC" && pwd)"
      echo "### Building stock-VyOS OOT kmods (jool, nat-rtsp, vyos-ipt-netflow)"
      if ! "$GITHUB_WORKSPACE/bin/ci-build-oot-kmods.sh" "$KSRC_ABS_OOT" "$(pwd)" "$(pwd)/patches"; then
        echo "::error::FATAL: stock-VyOS OOT kmod build (jool/nat-rtsp/vyos-ipt-netflow) failed" >&2
        exit 1
      fi
    else
      echo "::error::FATAL: cannot build stock-VyOS OOT kmods (KSRC='$KSRC', builder='$GITHUB_WORKSPACE/bin/ci-build-oot-kmods.sh')" >&2
      exit 1
    fi

    ### Populate linux-kernel cache after a successful build (cache miss path)
    #
    # Captures the linux-image/linux-headers/linux-libc-dev .debs that
    # build.py just produced, the mainline DTB that the `make
    # freescale/mono-gateway-dk.dtb` step just compiled, the accel-ppp-ng
    # .deb that bin/ci-build-accel-ppp.sh just emitted, and the FDO
    # vyos-fdo-modules-*.deb that the OOT build above just signed+packaged, all
    # under one key. Next run with identical inputs (same kernel_version,
    # config fragments, patches, DTS, OOT sources, setup scripts) will replay
    # the entire bundle and skip the ~25-minute combined build. The FDO OOT
    # sources are folded into KERNEL_HASH above so an fdo.ko source edit busts
    # the cache and never replays a stale module.
    #
    # Excludes the -dbg variant (hundreds of MB) — VyOS doesn't ship it
    # and ci-pick-packages.sh ignores it anyway.
    if [ "$SKIP_KERNEL_BUILD" -eq 0 ] && [ -n "${KERNEL_CACHE_KEY:-}" ]; then
      KERNEL_CACHE_NEW_DIR="$KERNEL_CACHE_ROOT/$KERNEL_CACHE_KEY"
      # Stage into a sibling tmp dir then rename, so a partial population
      # never poisons the cache for a concurrent reader.
      KERNEL_CACHE_STAGE="$KERNEL_CACHE_ROOT/.staging.$$.$KERNEL_CACHE_KEY"
      rm -rf "$KERNEL_CACHE_STAGE" "$KERNEL_CACHE_NEW_DIR"
      mkdir -p "$KERNEL_CACHE_STAGE"
      cached_count=0
      for built in linux-image-*_arm64.deb linux-headers-*_arm64.deb linux-libc-dev_*_arm64.deb accel-ppp-ng_*_arm64.deb jool_*_arm64.deb nat-rtsp_*_arm64.deb vyos-ipt-netflow_*_arm64.deb vyos-fdo-modules-*_arm64.deb; do
        [ -f "$built" ] || continue
        case "$built" in *-dbg*) continue ;; esac
        cp "$built" "$KERNEL_CACHE_STAGE/$(basename "$built")"
        cached_count=$((cached_count + 1))
      done
      # DTB for the cache. The cache-HIT replay path (above) REQUIRES a
      # mono-gateway-dk.dtb in the entry and FATALs without it. Prefer the
      # in-tree-built mainline DTB ($MONO_DTB); but when the in-tree `make
      # freescale/mono-gateway-dk.dtb` failed (rc=2 — bindeb-pkg wipes
      # .config after packaging) the DTB-selection block above already fell
      # back to the pre-compiled board/dtb/mono-gw.dtb and copied it to
      # $INCLUDES_BIN/mono-gw.dtb. Cache THAT shipped DTB so the entry is
      # always self-consistent. Without this fallback, a DTB-build failure
      # produced a poisoned cache entry (.debs but no DTB) that the next run
      # HIT and FATAL'd on — a self-perpetuating loop (CI runs 26693861376 /
      # 26693929733 / 26694069303, 2026-05-30).
      DTB_FOR_CACHE=""
      if [ -n "${MONO_DTB:-}" ] && [ -f "$MONO_DTB" ]; then
        DTB_FOR_CACHE="$MONO_DTB"
      elif [ -f "${INCLUDES_BIN:-}/mono-gw.dtb" ]; then
        DTB_FOR_CACHE="$INCLUDES_BIN/mono-gw.dtb"
      fi
      dtb_staged=0
      if [ -n "$DTB_FOR_CACHE" ]; then
        cp "$DTB_FOR_CACHE" "$KERNEL_CACHE_STAGE/mono-gateway-dk.dtb"
        dtb_staged=1
        cached_count=$((cached_count + 1))
      fi
      # INVARIANT: never create a cache entry without a DTB. The replay path
      # FATALs on a DTB-less entry, so a poisoned entry blocks every
      # subsequent run until manually rm -rf'd. Require BOTH .debs AND a DTB.
      if [ "$cached_count" -gt 0 ] && [ "$dtb_staged" -eq 1 ]; then
        mv "$KERNEL_CACHE_STAGE" "$KERNEL_CACHE_NEW_DIR"
        echo "### Cached $cached_count linux-kernel artifact(s) under key $KERNEL_CACHE_KEY"
        ls -lh "$KERNEL_CACHE_NEW_DIR"/ 2>/dev/null || true
      else
        rm -rf "$KERNEL_CACHE_STAGE"
        if [ "$dtb_staged" -eq 0 ]; then
          echo "### WARNING: refusing to cache linux-kernel under key $KERNEL_CACHE_KEY — no DTB available to stage (would poison the cache; replay path FATALs without a DTB)"
        else
          echo "### WARNING: linux-kernel build produced nothing cacheable under key $KERNEL_CACHE_KEY"
        fi
      fi
    fi
  fi

  if [ "$package" == "linux-kernel" ]; then
    # Free the ~10GB kernel build tree (linux-6.18.x/) BEFORE the ISO phase.
    # All tree-dependent work (DTB build, FDO OOT modules, accel-ppp-ng,
    # cache population) has already completed above; only the .debs in the
    # package dir and the staged DTB are needed downstream (Pick Packages /
    # ci-build-iso.sh). Without this, a cold kernel build (~14GB transient
    # peak: 10GB tree + ~2GB debs + ccache) exhausts the 30GB runner disk
    # mid-packaging — seen 2026-08-13 (runs 31674687093 / 31718015742,
    # linux-6.18.44 upstream bump busted the linux-kernel-cache key).
    # Pattern `linux-[0-9]*` matches the tarball-extracted tree only, never
    # linux-firmware/ nor the `linux` symlink to the persistent git cache.
    rm -rf linux-[0-9]* 2>/dev/null || true
    df -h /
  fi

  # clean
  df -Th
  apt-get autoremove -y
  rm -rf "$package" *.gz *.xz "$HOME/.cache/go-build" "$HOME/go/pkg/mod" "$HOME/.rustup"
  df -Th
  cd ..
done

### Source-built VPN packages (data/vpn-packages.json "source" pins)
# Tailscale is built from the pinned commit plus data/tailscale/series with a
# pinned Go toolchain so Frontier patches (wireguard.ko + WGFP) can land; the
# payload must match the reviewed hashes. ci-pick-packages.sh stages the
# cached result.
python3 "$GITHUB_WORKSPACE/bin/ci_vpn_packages.py" build "${RUNNER_TOOL_CACHE:-$HOME/.cache}/frontier-vpn"

### HTTP API virtualenv with MCP SDK
# vyos-http-api-server runs under /usr/share/vyos-http-api-tools/bin/python3,
# not system Python. Rebuild that dh-virtualenv package with mcp==1.8.1 and
# stage the higher-versioned .deb for ci-pick-packages.sh so live-build installs
# it before apt resolves vyos-1x -> vyos-http-api-tools. The MCP endpoint stays
# dormant until `set service https api mcp ...` is explicitly configured.
"$GITHUB_WORKSPACE/bin/ci-build-http-api-tools.sh"

### Newer package versions, trixie channel only. -rolling ships exactly
# upstream's versions from the VyOS repository (versions.lock RELEASE_CHANNEL).
RELEASE_CHANNEL=${RELEASE_CHANNEL:-trixie}
if [ "$RELEASE_CHANNEL" = trixie ]; then
  ### strongSwan 6.1.0 + python3-vici (T-OA-B9 security update)
  # Builds debian/6.1.0-2 + VyOS DMVPN/VICI/ML-KEM patches (IKEv1 disabled by
  # default) into scripts/package-build/strongswan/ so ci-pick-packages.sh sweeps
  # them into vyos-build/packages/ ahead of the upstream 6.0.7-1+vyos0 apt repo.
  "$GITHUB_WORKSPACE/bin/ci-build-strongswan.sh" \
    "$GITHUB_WORKSPACE/vyos-build/scripts/package-build/strongswan"

  ### OpenSSH 10.x (T-FR-PQ4: mlkem768x25519-sha256 hybrid key exchange)
  # Builds the pinned Debian packaging for bookworm into the strongswan package
  # directory so ci-pick-packages.sh sweeps it into vyos-build/packages/ ahead
  # of the bookworm 9.2p1 packages.
  "$GITHUB_WORKSPACE/bin/ci-build-openssh.sh" \
    "$GITHUB_WORKSPACE/vyos-build/scripts/package-build/strongswan"

  ### wireguard-tools (T-FR-N1): current upstream release for bookworm.
  "$GITHUB_WORKSPACE/bin/ci-build-wireguard-tools.sh" \
    "$GITHUB_WORKSPACE/vyos-build/scripts/package-build/strongswan"

  ### squid 7.8: security fixes that VyOS's 7.6 lacks.
  "$GITHUB_WORKSPACE/bin/ci-build-squid.sh" \
    "$GITHUB_WORKSPACE/vyos-build/scripts/package-build/strongswan"
else
  # The vyos-build checkout keeps untracked files: drop a trixie build's
  # .debs, which ci-pick-packages.sh would otherwise sweep into this image.
  find "$GITHUB_WORKSPACE/vyos-build/scripts/package-build/strongswan" \
    -maxdepth 1 -name '*.deb' -print -delete
  echo "### $RELEASE_CHANNEL: strongSwan, OpenSSH, wireguard-tools and squid from the VyOS repository"
fi

### FDO note: the legacy ASK-consume mode userspace rebuild block was removed
### along with ci-consume-ask-kernel.sh and ci-build-ask-userspace.sh. FDO
### uses native VyOS CLI / Netlink / YNL per specs/fdo-architecture-spec.md.
