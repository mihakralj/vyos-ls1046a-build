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

candidate_id=""
if [[ "${INPUT_BUILD_VERSION:-}" =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[0-9]{4}$ ]]; then
  candidate_id="$INPUT_BUILD_VERSION"
  if [[ -n "${GITHUB_REF_NAME:-}" && "$GITHUB_REF_NAME" != trixie ]]; then
    echo "::error::Candidate stamp must be built from the matching trixie branch"
    exit 1
  fi
  if [[ "${INPUT_PUBLISH:-false}" == true ]]; then
    echo "::error::Paired candidate builds must not publish individually"
    exit 1
  fi

  release_datetime="${candidate_id:0:4}-${candidate_id:5:2}-${candidate_id:8:2} ${candidate_id:11:2}:${candidate_id:13:2}:00"
  parsed_candidate_id=$(date -u -d "$release_datetime" '+%Y.%m.%d-%H%M' 2>/dev/null || true)
  if [[ "$parsed_candidate_id" != "$candidate_id" ]]; then
    echo "::error::Candidate stamp is not a valid UTC date and time: $candidate_id"
    exit 1
  fi
  build_version="${candidate_id}-trixie"
  TIMESTAMP=$(date -u -d "$release_datetime" '+%Y-%m-%dT%H:%M:00Z')
elif [[ "${INPUT_BUILD_VERSION:-}" =~ ^[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[0-9]{4}-(rolling|trixie)$ ]] \
  && [[ "${GITHUB_REF_NAME:-}" != main ]] \
  && [[ "${INPUT_PUBLISH:-false}" != true ]]; then
  echo "::error::Use the shared YYYY.MM.DD-HHMM stamp as build_version for paired candidates"
  exit 1
elif [ -z "$INPUT_BUILD_VERSION" ]; then
  build_version="$(date -u +%Y.%m.%d-%H%M)-trixie"
  TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
else
  build_version="$INPUT_BUILD_VERSION"
  TIMESTAMP=$(date -u +%Y-%m-%dT%H:%M:%SZ)
fi

echo "build_version=$build_version" >> "$GITHUB_OUTPUT"
echo "TIMESTAMP=$TIMESTAMP" >> "$GITHUB_OUTPUT"
echo "candidate_id=$candidate_id" >> "$GITHUB_OUTPUT"
echo "RELEASE_CHANNEL=trixie" >> "$GITHUB_ENV"

# TX-1: a snapshot must override the workflow's live mirror defaults.
if [ -n "${DEBIAN_SNAPSHOT:-}" ]; then
  if [[ ! "$DEBIAN_SNAPSHOT" =~ ^[0-9]{8}T[0-9]{6}Z$ ]]; then
    echo "::error::Invalid DEBIAN_SNAPSHOT: expected YYYYMMDDTHHMMSSZ" >&2
    exit 1
  fi
  DEBIAN_MIRROR="https://snapshot.debian.org/archive/debian/${DEBIAN_SNAPSHOT}/"
  DEBIAN_SECURITY_MIRROR="https://snapshot.debian.org/archive/debian-security/${DEBIAN_SNAPSHOT}/"
  echo "DEBIAN_SNAPSHOT=$DEBIAN_SNAPSHOT" >> "$GITHUB_ENV"
  echo "DEBIAN_MIRROR=$DEBIAN_MIRROR" >> "$GITHUB_ENV"
  echo "DEBIAN_SECURITY_MIRROR=$DEBIAN_SECURITY_MIRROR" >> "$GITHUB_ENV"
fi
