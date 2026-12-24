#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Install the pinned standalone Copilot CLI binary for CI AI summaries.
# The npm platform package is a single native executable, so no Node is
# needed; the tarball is checked against the registry's sha512 integrity.
# Prints the binary path and, under Actions, exports COPILOT_BIN.
set -euo pipefail

VERSION=1.0.129
case "$(uname -m)" in
    x86_64)
        arch=x64
        integrity='sha512-1LcDFLzfkcIRhGK4nyaPLaASjb28THwld+Q1ZLLihVL1ok1AjRk0y7BRzvVvaefQnd1nDTAybAuq/6/XGqw8Rw=='
        ;;
    aarch64)
        arch=arm64
        integrity='sha512-5kkwnnEWwznzaC6Bc/75+a9K6KQXs2bPmi30ga4cdiyp9AAinluh3ewnQLq7Qs65U1MC8Ro8HQE56+LwDMvmZA=='
        ;;
    *)
        echo "Unsupported architecture: $(uname -m)" >&2
        exit 1
        ;;
esac

dest="${1:-${RUNNER_TEMP:-/tmp}/copilot-cli}"
mkdir -p "$dest"
tarball="$dest/copilot-linux-${arch}-${VERSION}.tgz"
curl --proto '=https' --tlsv1.2 -fsSL --retry 3 --max-time 300 -o "$tarball" \
    "https://registry.npmjs.org/@github/copilot-linux-${arch}/-/copilot-linux-${arch}-${VERSION}.tgz"
actual="sha512-$(openssl dgst -sha512 -binary "$tarball" | base64 -w0)"
if [[ "$actual" != "$integrity" ]]; then
    echo "Copilot CLI tarball integrity mismatch: $actual" >&2
    exit 1
fi
tar -xzf "$tarball" -C "$dest" package/copilot
rm -f "$tarball"
bin="$dest/package/copilot"
chmod 0755 "$bin"
"$bin" --version >&2
[[ -z "${GITHUB_ENV:-}" ]] || echo "COPILOT_BIN=$bin" >> "$GITHUB_ENV"
echo "$bin"
