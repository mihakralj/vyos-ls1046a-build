#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-or-later
# Answer one prompt read from stdin and print the model's text on stdout.
#
# Primary: GitHub Copilot CLI ($COPILOT_BIN from ci-install-copilot.sh),
# authenticated by the job's GITHUB_TOKEN with `copilot-requests: write`.
# It runs as a plain completion: no tools, no MCP servers, no repository
# instructions, no child processes, an empty home and working directory,
# and an environment holding only its token, so other job secrets never
# reach it.
# Fallback: OpenRouter, only while OPENROUTER_KEY is set.
#
# Environment: COPILOT_BIN, GITHUB_TOKEN (or GH_TOKEN), COPILOT_MODEL
# (default gemini-helium), OPENROUTER_KEY, AI_MODEL (OpenRouter model),
# AI_MAX_TOKENS (OpenRouter only, default 4000).
# Exits nonzero with no output when every backend fails.
set -uo pipefail

# One argv string is capped at 128 KiB by the kernel; leave headroom.
prompt=$(head -c 120000)
[[ -n "${prompt//[[:space:]]/}" ]] || { echo "ci-ai-complete: empty prompt" >&2; exit 1; }

token="${GITHUB_TOKEN:-${GH_TOKEN:-}}"
if [[ -x "${COPILOT_BIN:-}" && -n "$token" ]]; then
    work=$(mktemp -d)
    out=$(cd "$work" && env -i HOME="$work" PATH=/usr/bin:/bin CI=true \
        COPILOT_ALLOW_PROCESS_SPAWN=0 COPILOT_AUTO_UPDATE=false GITHUB_TOKEN="$token" \
        timeout 240 "$COPILOT_BIN" -p "$prompt" -s --available-tools= \
        --no-custom-instructions --disable-builtin-mcps --no-auto-update --no-color \
        --model "${COPILOT_MODEL:-gemini-helium}" 2>"$work/err")
    rc=$?
    # The CLI prints notices such as token expiry on stdout, prefixed "! ".
    out=$(printf '%s\n' "$out" | grep -v '^! ' | sed -e '/./,$!d')
    if [[ $rc -eq 0 && -n "${out//[[:space:]]/}" ]]; then
        rm -rf "$work"
        echo "ci-ai-complete: GitHub Copilot (${COPILOT_MODEL:-gemini-helium})" >&2
        printf '%s\n' "$out"
        exit 0
    fi
    echo "::warning::Copilot CLI produced no answer (rc=$rc): $(tail -c 300 "$work/err" | tr '\n' ' ')" >&2
    rm -rf "$work"
fi

if [[ -n "${OPENROUTER_KEY:-}" ]]; then
    work=$(mktemp -d)
    printf '%s' "$prompt" > "$work/prompt"
    jq -n --arg model "${AI_MODEL:-google/gemini-3.7-flash}" --rawfile prompt "$work/prompt" \
        --argjson max "${AI_MAX_TOKENS:-4000}" \
        '{model: $model, temperature: 0.2, max_tokens: $max, messages: [{role: "user", content: $prompt}]}' \
        > "$work/req.json"
    http=$(curl -sS --max-time 120 -o "$work/resp.json" -w '%{http_code}' \
        https://openrouter.ai/api/v1/chat/completions \
        -H "Authorization: Bearer ${OPENROUTER_KEY}" \
        -H "Content-Type: application/json" \
        -H "HTTP-Referer: https://github.com/${GITHUB_REPOSITORY:-hw-offload/vyos-ls1046a-build}" \
        -H "X-Title: VyOS LS1046A CI" \
        -d @"$work/req.json") || http=000
    out=""
    [[ "$http" != 200 ]] || out=$(jq -r '.choices[0].message.content // empty' "$work/resp.json")
    rm -rf "$work"
    if [[ -n "${out//[[:space:]]/}" ]]; then
        echo "ci-ai-complete: OpenRouter (${AI_MODEL:-google/gemini-3.7-flash})" >&2
        printf '%s\n' "$out"
        exit 0
    fi
    echo "::warning::OpenRouter produced no answer (HTTP $http)" >&2
fi
exit 1
