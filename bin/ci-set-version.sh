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

# The release channel (versions.lock) names the build and steers later steps.
RELEASE_CHANNEL=$(. ./versions.lock >/dev/null; echo "${RELEASE_CHANNEL:-trixie}")
echo "RELEASE_CHANNEL=$RELEASE_CHANNEL" >> "$GITHUB_ENV"

if [ -n "${INPUT_RELEASE_ID:-}" ]; then
  if [[ ! "$INPUT_RELEASE_ID" =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[0-9]{4}$ ]]; then
    echo "::error::release_id must be YYYY.MM.DD-HHMM"
    exit 1
  fi
  if [[ "$RELEASE_CHANNEL" != rolling && "$RELEASE_CHANNEL" != trixie ]]; then
    echo "::error::release_id is only valid for rolling and trixie builds"
    exit 1
  fi
  if [[ -n "${GITHUB_REF_NAME:-}" && "$GITHUB_REF_NAME" != "$RELEASE_CHANNEL" ]]; then
    echo "::error::release_id must be built from the matching $RELEASE_CHANNEL branch"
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
  build_version="${INPUT_RELEASE_ID}-${RELEASE_CHANNEL}"
  TIMESTAMP=$(date -u -d "$release_datetime" '+%Y-%m-%dT%H:%M:00Z')
elif [ -z "$INPUT_BUILD_VERSION" ]; then
  build_version="$(date -u +%Y.%m.%d-%H%M)-$RELEASE_CHANNEL"
  TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
else
  build_version="$INPUT_BUILD_VERSION"
  TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
fi

echo "build_version=$build_version" >> "$GITHUB_OUTPUT"
echo "TIMESTAMP=$TIMESTAMP" >> "$GITHUB_OUTPUT"
