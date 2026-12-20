#!/bin/bash
# ci-set-version.sh — Set build version, timestamp, and builder identity
# Called by: .github/workflows/auto-build.yml "Set env variables" step
# Inputs (env): INPUT_BUILD_BY, INPUT_BUILD_VERSION, REPO_OWNER_ID, REPO_OWNER
# Outputs: writes to $GITHUB_ENV and $GITHUB_OUTPUT
set -ex -o pipefail

if [ -n "$INPUT_BUILD_BY" ]; then
  echo "BUILD_BY=$INPUT_BUILD_BY" >> "$GITHUB_ENV"
  echo "BUILD_BY=$INPUT_BUILD_BY" >> "$GITHUB_OUTPUT"
else
  echo "BUILD_BY=${REPO_OWNER_ID}+${REPO_OWNER}@users.noreply.github.com" >> "$GITHUB_ENV"
  echo "BUILD_BY=${REPO_OWNER_ID}+${REPO_OWNER}@users.noreply.github.com" >> "$GITHUB_OUTPUT"
fi

if [ -n "${INPUT_RELEASE_ID:-}" ]; then
  if [[ ! "$INPUT_RELEASE_ID" =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[0-9]{4}$ ]]; then
    echo "::error::release_id must be YYYY.MM.DD-HHMM"
    exit 1
  fi
  if [[ -n "${GITHUB_REF_NAME:-}" && "$GITHUB_REF_NAME" != trixie ]]; then
    echo "::error::release_id must be built from the matching trixie branch"
    exit 1
  fi
  if [[ -n "${INPUT_BUILD_VERSION:-}" ]]; then
    echo "::error::Do not set both release_id and build_version"
    exit 1
  fi
  if [[ "${INPUT_PUBLISH:-false}" == true ]]; then
    echo "::error::Shared release_id candidate builds must not publish individually"
    exit 1
  fi

  release_datetime="${INPUT_RELEASE_ID:0:4}-${INPUT_RELEASE_ID:5:2}-${INPUT_RELEASE_ID:8:2} ${INPUT_RELEASE_ID:11:2}:${INPUT_RELEASE_ID:13:2}:00"
  parsed_release_id=$(date -u -d "$release_datetime" '+%Y.%m.%d-%H%M' 2>/dev/null || true)
  if [[ "$parsed_release_id" != "$INPUT_RELEASE_ID" ]]; then
    echo "::error::release_id is not a valid UTC date and time: $INPUT_RELEASE_ID"
    exit 1
  fi
  build_version="${INPUT_RELEASE_ID}-trixie"
  TIMESTAMP=$(date -u -d "$release_datetime" '+%Y-%m-%dT%H:%M:00Z')
elif [ -z "$INPUT_BUILD_VERSION" ]; then
  build_version="$(date -u +%Y.%m.%d-%H%M)-trixie"
  TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
else
  build_version="$INPUT_BUILD_VERSION"
  TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
fi

echo "build_version=$build_version" >> "$GITHUB_OUTPUT"
echo "TIMESTAMP=$TIMESTAMP" >> "$GITHUB_OUTPUT"

# PREVIOUS_SUCCESS_BUILD_TIMESTAMP feeds the publish job's `git log --since`
# call to compose the release notes.
# On nxp-sdk: read version-nxp.json.
# On trixie: read version-trixie.json. On main/other branches: version.json.
# Fall back to the epoch on the very first build when no feed exists yet.
FEED_FILE="version.json"
if [[ "${GITHUB_REF_NAME:-}" == nxp-sdk* ]] && [ -s version-nxp.json ]; then
    FEED_FILE="version-nxp.json"
elif [ "${GITHUB_REF_NAME:-}" = trixie ] && [ -s version-trixie.json ]; then
    FEED_FILE="version-trixie.json"
fi

if [ -s "$FEED_FILE" ]; then
    if command -v jq >/dev/null 2>&1; then
        PREV_TS=$(jq -r '.[0].timestamp // empty' "$FEED_FILE")
    else
        PREV_TS=$(python3 -c 'import json,sys; d=json.load(open(sys.argv[1])); print(d[0].get("timestamp","") if isinstance(d,list) and d else "")' "$FEED_FILE")
    fi
else
    PREV_TS=""
fi
[ -z "$PREV_TS" ] && PREV_TS="1970-01-01T00:00:00Z"
echo "PREVIOUS_SUCCESS_BUILD_TIMESTAMP=$PREV_TS" >> "$GITHUB_OUTPUT"

# TX-1: propagate DEBIAN_SNAPSHOT mirror pins from versions.lock when set.
if [ -f versions.lock ]; then
  # shellcheck source=../versions.lock
  . ./versions.lock
  if [ -n "${DEBIAN_SNAPSHOT:-}" ]; then
    echo "DEBIAN_SNAPSHOT=$DEBIAN_SNAPSHOT" >> "$GITHUB_ENV"
    echo "DEBIAN_MIRROR=$DEBIAN_MIRROR" >> "$GITHUB_ENV"
    echo "DEBIAN_SECURITY_MIRROR=$DEBIAN_SECURITY_MIRROR" >> "$GITHUB_ENV"
  fi
fi
