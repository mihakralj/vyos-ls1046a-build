#!/bin/bash
set -euo pipefail

if ! command -v j2lint >/dev/null 2>&1; then
    # Match the VyOS builder's upstream pin, which has no published wheel.
    # Build only this verified source with the distro-provided build and runtime deps.
    source_url='https://codeload.github.com/aristanetworks/j2lint/tar.gz/341b5d5db86e095b622f09770cb6367a1583620e'
    source_sha256='1cca6bcdca4df7fed3c629d0028b50f210303c775bfd902d96d3b3de17a4cb50'
    python3 -m pip install --break-system-packages --require-hashes \
        --no-index --no-deps --no-build-isolation "${source_url}#sha256=${source_sha256}"
fi
j2lint --version
