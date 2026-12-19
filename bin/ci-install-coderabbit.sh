#!/bin/sh
set -eu

installed() {
    command -v coderabbit >/dev/null 2>&1 || [ -x "$HOME/.local/bin/coderabbit" ]
}

if installed; then
    exit 0
fi

installer=$(mktemp)
trap 'rm -f -- "$installer"' EXIT
curl --proto '=https' --tlsv1.2 -fsSL https://cli.coderabbit.ai/install.sh -o "$installer"
sh "$installer"
if ! installed; then
    echo "ERROR: CodeRabbit installer did not produce an executable" >&2
    exit 1
fi
