#!/bin/bash
set -euo pipefail

if ! command -v j2lint >/dev/null 2>&1; then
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
    python3 -m pip install --break-system-packages --no-index --no-deps --only-binary=:all: \
        "$temp/wheels/j2lint-0.1-py3-none-any.whl"
fi
j2lint --version
