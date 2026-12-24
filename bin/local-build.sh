#!/bin/bash
# Local VyOS ISO build orchestrator — runs each ci-*.sh step in sequence,
# mimicking the env that .github/workflows/auto-build.yml provides.
#
# Modes:
#   (no arg)    — full ISO build (default flow)
#   fdo-mod     — build only the FDO OOT kernel module against an
#                 existing dev-loop kernel tree (alias: ask-mod). Inputs:
#                   $KSRC  — absolute path to the kernel source tree
#                            (default: /opt/kernel-ls1046a-build/work/linux-*)
#                   $PKG_DIR — where the .deb should land
#                              (default: $WORKSPACE)
#                 No vyos-build / live-build / ISO; ~30 second iteration
#                 against a pre-built kernel.
set -e -o pipefail

# Resolve this repo's root from the script's location, so the script
# works whether invoked from /workspace (legacy docker bind), /home/vyos/...
# (native on the runner VM), or anywhere else.
WORKSPACE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
cd "$WORKSPACE"

# ─── Mode dispatch: fdo-mod (OOT-module-only fast iteration) ───────────
if [ "${1:-}" = "fdo-mod" ] || [ "${1:-}" = "ask-mod" ]; then
    # Resolve KSRC: explicit env wins, then the standard dev-loop location.
    if [ -z "${KSRC:-}" ]; then
        # Pick the newest linux-* dir under the dev-loop kernel workspace.
        KSRC=$(ls -1d /opt/kernel-ls1046a-build/work/linux-[0-9]* 2>/dev/null | sort -V | tail -1)
    fi
    if [ -z "${KSRC:-}" ] || [ ! -d "$KSRC" ]; then
        echo "FATAL: fdo-mod mode requires a built kernel source tree."
        echo "       Set KSRC=/path/to/linux-X.Y.Z or build the dev-loop kernel first:"
        echo "         cd /opt/kernel-ls1046a-build && bash bin/build-local.sh kernel"
        exit 1
    fi
    PKG_DIR="${PKG_DIR:-$WORKSPACE}"
    BUILDER="$WORKSPACE/kernel/fdo/oot-modules/fdo/ci-build.sh"
    if [ ! -x "$BUILDER" ]; then
        echo "FATAL: $BUILDER missing or not executable"
        exit 1
    fi
    echo "============================================================"
    echo "==> fdo-mod: building FDO OOT module"
    echo "==>   KSRC    = $KSRC"
    echo "==>   PKG_DIR = $PKG_DIR"
    echo "============================================================"
    # Use the same cross-build env as the dev-loop kernel build.
    ARCH=arm64 CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}" \
        bash "$BUILDER" "$KSRC" "$PKG_DIR"
    echo
    echo "============================================================"
    echo "FDO OOT module build complete"
    echo "============================================================"
    ls -la "$PKG_DIR"/vyos-fdo-modules-*.deb 2>/dev/null || true
    exit 0
fi

# Top-level workflow env vars (auto-build.yml `env:` block)
export DEBIAN_MIRROR="http://deb.debian.org/debian/"
export DEBIAN_SECURITY_MIRROR="http://deb.debian.org/debian-security"
export VYOS_MIRROR="https://packages.vyos.net/repositories/rolling/"
export OCAML_VERSION="4.14.2"
export DEBIAN_DIST="${DEBIAN_DIST:-trixie}"

# Fake GitHub Actions env so ci-set-version.sh and friends work
export GITHUB_WORKSPACE="$WORKSPACE"
export GITHUB_REPOSITORY=local/vyos-ls1046a-build
export GITHUB_REPOSITORY_OWNER=local
export GITHUB_OUTPUT=/tmp/gh_output
export GITHUB_ENV=/tmp/gh_env
export GITHUB_STEP_SUMMARY=/tmp/gh_step_summary
export REPO_OWNER_ID=0
export REPO_OWNER=local
: > "$GITHUB_OUTPUT"
: > "$GITHUB_ENV"
: > "$GITHUB_STEP_SUMMARY"

# Helper: source $GITHUB_ENV after each step so subsequent ones see exported vars
sync_env() { while IFS='=' read -r k v; do [ -n "$k" ] && export "$k=$v"; done < "$GITHUB_ENV"; }

step() {
  local name="$1"; shift
  echo
  echo "============================================================"
  echo "==> $name"
  echo "============================================================"
  "$@"
  sync_env
}

# Step 1: host base deps (already mostly in vyos-builder image, but re-run is cheap)
step "Verify native Trixie build host" bash "$WORKSPACE/bin/ci-check-build-distro.sh"
step "Install host base deps" bash -c '
apt-get update -qq
apt-get install -y --no-install-recommends \
  libsystemd-dev libglib2.0-dev libip4tc-dev libipset-dev libnfnetlink-dev \
  libnftnl-dev libnl-nf-3-dev libpopt-dev libpcap-dev libbpf-dev \
  bubblewrap git-lfs kpartx clang llvm cmake \
  protobuf-compiler python3-cracklib python3-protobuf libwtmpdb-dev systemd-dev \
  libreadline-dev liblua5.3-dev byacc flex \
  dosfstools mtools zstd u-boot-tools \
  libpcre2-dev xorriso minisign \
  libxml2-dev libtclap-dev \
  python3-tomli python3-jinja2 python3-yaml python3-toml python3-git \
  python3-pystache pbuilder \
  python3-setuptools python3-pip python3-build python3-wheel \
  python3-stdeb dh-python debhelper devscripts equivs quilt \
  fakeroot rsync curl ca-certificates jq
'

step "Set version" env INPUT_BUILD_BY="" INPUT_BUILD_VERSION="" bash bin/ci-set-version.sh
step "Resolve current trixie source inputs" python3 bin/ci-resolve-trixie-inputs.py

# 2026-08-05: always fresh-clone, never reuse an existing checkout. This
# used to be `if [ ! -d vyos-build/.git ]` (clone once, reuse forever on
# this persistent local runner) -- the exact mechanism behind an entire
# session's worth of stale-state bugs, including a local-only commit
# (c325427) that silently diverged from real upstream and made a genuine
# patch look redundant. vyos-1x/vpp nest inside vyos-build/scripts/
# package-build/ and get cloned fresh by build.py's own `if not exists`
# check, so freshening vyos-build here cascades to them automatically --
# no separate fix needed there. This makes local `dev-build.sh iso` do
# the same clone-fresh-every-run process real CI always has, at the cost
# of the clone+extract time on every local iso build (mitigated by
# --depth=1 and a shared ccache for the actual compile time -- see the
# CCACHE_DIR wiring in dev-build.sh).
step "Clone vyos-build (fresh, always)" bash -c '
rm -rf vyos-build
git clone --depth=1 --branch rolling https://github.com/vyos/vyos-build.git vyos-build
git -C vyos-build fetch --depth=1 origin "$VYOS_BUILD_COMMIT"
git -C vyos-build checkout --detach "$VYOS_BUILD_COMMIT"
'

step "Install vyos-1x build deps (VyOS apt repo)" bash -c '
install -m 0644 vyos-build/docker/vyos-dev.key /usr/share/keyrings/vyos-dev-archive-keyring.asc
echo "deb [trusted=yes signed-by=/usr/share/keyrings/vyos-dev-archive-keyring.asc] https://packages.vyos.net/repositories/rolling rolling main" \
  > /etc/apt/sources.list.d/vyos-dev.list
apt-get update -qq
apt-get install -y --no-install-recommends \
  libzmq3-dev pylint whois \
  python3-pyudev python3-systemd python3-pam python3-pyroute2 \
  python3-voluptuous python3-lxml python3-xmltodict python3-coverage \
  python3-netaddr python3-netifaces python3-paramiko python3-passlib \
  python3-psutil python3-tabulate python3-zmq python3-fastapi \
  python3-vici python3-certbot-nginx python3-hurry.filesize \
  python3-nose2 python3-jmespath python3-pyhumps
'

step "Install j2lint" bash bin/ci-install-j2lint.sh

step "Bootstrap OCaml/opam" bash -c '
if [ ! -x /usr/bin/opam ]; then
  apt-get install -y --no-install-recommends opam build-essential bubblewrap unzip
fi
if [ ! -d /opt/opam ]; then
  opam init --root=/opt/opam --comp=4.14.2 --disable-sandboxing --no-setup --yes
fi
eval "$(opam env --root=/opt/opam --set-root)"
opam install -y re pcre2 num ctypes ctypes-foreign ctypes-build containers \
  fileutils xml-light mustache yojson fmt logs
opam pin add -y -n vyos1x-config "https://github.com/vyos/vyos1x-config.git#52132ad2c0992bf6f17a06173384030d93a29053"
opam pin add -y -n vyconf "https://github.com/vyos/vyconf.git#e25b13ae3040d02326f01bf9bedd097795fb3a62"
opam install -y vyos1x-config vyconf
rm -f /usr/lib/libvyosconfig.so.0 /usr/lib/libvyosconfig.so
'

export OCAML_VERSION=4.14.2

step "Setup vyos-1x patches" bash bin/ci-setup-vyos1x.sh

# FDO (rewrite-in-progress): the legacy ASK kernel staging steps
# (local-stage-ask-kernel.sh, ci-consume-ask-kernel.sh, ci-setup-kernel-ask.sh)
# were removed on the ask20 branch. The kernel is now always built locally
# from the upstream-tracked source via ci-setup-kernel.sh + ci-build-packages.sh.

step "Setup kernel config and patches" bash bin/ci-setup-kernel.sh
step "Compile Mono DTB" bash bin/ci-compile-mono-dtb.sh
step "Setup vyos-build" bash bin/ci-setup-vyos-build.sh

# auto-build.yml's "Clone Linux Kernel (git repo, not tarball)" step —
# without this, ci-build-packages.sh's package-build/linux-kernel/linux
# symlink is never created, build.py silently falls back to the plain
# kernel.org tarball (no git blob history), and every series patch that
# needs `git apply --3way` fails with "repository lacks the necessary
# blob to perform 3-way merge". local-build.sh had never called this
# (CI-only step); missing here, not a regression from this session.
KVER_FOR_CLONE="${KERNEL_VERSION:-$(awk -F'"' '/^[[:space:]]*kernel_version[[:space:]]*=/{print $2; exit}' vyos-build/data/defaults.toml 2>/dev/null)}"
# shellcheck source=../kernel/common/scripts/sync-kernel-version.sh
[ -n "$KVER_FOR_CLONE" ] || KVER_FOR_CLONE="$(. ./kernel/common/scripts/sync-kernel-version.sh && echo "$KERNEL_VERSION")"
step "Clone Linux Kernel (git repo, not tarball)" bash bin/clone-kernel.sh "$KVER_FOR_CLONE"

if [[ "${SKIP_VERIFY:-0}" != "1" ]]; then
  step "Verify assembled post-patch sources (pre-compile gate)" bash bin/verify-assembled.sh
fi

step "Build image packages" bash bin/ci-build-packages.sh
step "Pick packages" bash bin/ci-pick-packages.sh
step "Install extra packages" bash bin/ci-install-extra-packages.sh

BUILD_VERSION="$(grep '^build_version=' "$GITHUB_OUTPUT" | tail -1 | cut -d= -f2)"
export BUILD_VERSION
echo "BUILD_VERSION=$BUILD_VERSION"
step "Build VyOS ISO" bash bin/ci-build-iso.sh

echo
echo "============================================================"
echo "BUILD COMPLETE"
echo "============================================================"
ls -la "$WORKSPACE"/*.iso 2>/dev/null || true
