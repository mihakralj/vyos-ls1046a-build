#!/bin/bash
set -euo pipefail

mode=install
wheel_dir=
case "${1:-}" in
    "")
        ;;
    --build-wheel-only)
        if [[ $# -ne 2 || "$2" != /* ]]; then
            echo "Usage: $0 [--build-wheel-only ABSOLUTE_DIRECTORY]" >&2
            exit 2
        fi
        mode=build-wheel-only
        wheel_dir=$2
        ;;
    *)
        echo "Usage: $0 [--build-wheel-only ABSOLUTE_DIRECTORY]" >&2
        exit 2
        ;;
esac

if [[ "$mode" == install ]] && command -v j2lint >/dev/null 2>&1; then
    j2lint --version
    exit 0
fi

# The Trixie chroot cannot create user namespaces.
# Its workflow builds this wheel on the host and passes it in for installation.
wheel=${J2LINT_WHEEL:-}
if [[ "$mode" == install && -n "$wheel" ]]; then
    [[ -f "$wheel" ]] || { echo "Pinned j2lint wheel is missing: $wheel" >&2; exit 1; }
else
    # Newer wheels fail VyOS template lint. Build the exact upstream pin offline.
    source_url='https://codeload.github.com/aristanetworks/j2lint/tar.gz/341b5d5db86e095b622f09770cb6367a1583620e'
    source_sha256='1cca6bcdca4df7fed3c629d0028b50f210303c775bfd902d96d3b3de17a4cb50'
    temp=$(mktemp -d)
    trap 'rm -r -- "$temp"' EXIT
    mkdir "$temp/wheels"
    curl --proto '=https' --tlsv1.2 -fsSL "$source_url" -o "$temp/source.tar.gz"
    printf '%s  %s\n' "$source_sha256" "$temp/source.tar.gz" | sha256sum --check

    bwrap --unshare-all --unshare-user --disable-userns --die-with-parent --new-session --cap-drop ALL \
        --clearenv --setenv PATH /usr/bin:/bin --setenv HOME /tmp \
        --ro-bind /usr /usr --ro-bind /bin /bin --ro-bind /lib /lib --ro-bind-try /lib64 /lib64 \
        --dev /dev --proc /proc --tmpfs /tmp --chdir /tmp \
        --ro-bind "$temp/source.tar.gz" /source.tar.gz --bind "$temp/wheels" /wheels \
        /bin/bash -ec '
            mkdir source
            tar -xzf /source.tar.gz --strip-components=1 -C source
            python3 -m build --no-isolation --wheel --outdir /wheels source
        '
    wheel="$temp/wheels/j2lint-0.1-py3-none-any.whl"

    if [[ "$mode" == build-wheel-only ]]; then
        install -d -m 0755 -- "$wheel_dir"
        install -m 0644 -- "$wheel" "$wheel_dir/j2lint-0.1-py3-none-any.whl"
        echo "Built pinned j2lint wheel: $wheel_dir/j2lint-0.1-py3-none-any.whl"
        exit 0
    fi
fi

if [[ -z "$wheel" ]]; then
    echo "Pinned j2lint wheel was not produced" >&2
    exit 1
fi
if [[ "$(basename -- "$wheel")" != j2lint-0.1-py3-none-any.whl ]]; then
    echo "Pinned j2lint wheel must be named j2lint-0.1-py3-none-any.whl: $wheel" >&2
    exit 1
fi
(
    cd -- "$(dirname -- "$wheel")"
    python3 -m pip install --break-system-packages --no-index --no-deps --only-binary=':all:' --force-reinstall ./j2lint-0.1-py3-none-any.whl
)
j2lint --version
