#!/usr/bin/env bash
set -euo pipefail

step=${1:?expected a generated step script}
scratch=${PATCH_ROT_SCRATCH:?missing patch-rot workspace}
summary=$(mktemp "${RUNNER_TEMP:?}/patch-rot-summary.XXXXXXXX")
trap 'rm -f -- "$summary"' EXIT

# Suppress workflow commands from branch-controlled or upstream-controlled output.
read -r resume < /proc/sys/kernel/random/uuid
printf '::stop-commands::%s\n' "$resume"
rc=0
bwrap --unshare-all --unshare-user --disable-userns --share-net \
  --die-with-parent --new-session --cap-drop ALL \
  --clearenv --setenv PATH /work/tools:/usr/local/bin:/usr/bin:/bin \
  --setenv HOME /tmp --setenv GITHUB_STEP_SUMMARY /step-summary \
  --setenv GIT_CONFIG_COUNT 2 \
  --setenv GIT_CONFIG_KEY_0 merge.mergiraf.driver \
  --setenv GIT_CONFIG_VALUE_0 'mergiraf merge --git %O %A %B -l %L' \
  --setenv GIT_CONFIG_KEY_1 merge.mergiraf.recursive --setenv GIT_CONFIG_VALUE_1 binary \
  --setenv CHECK_REPO "$GITHUB_REPOSITORY" --setenv CHECK_BRANCH "$CHECK_BRANCH" \
  --ro-bind /usr /usr --symlink usr/bin /bin --symlink usr/lib /lib \
  --ro-bind /etc/alternatives /etc/alternatives \
  --ro-bind /etc/ssl/certs /etc/ssl/certs \
  --ro-bind /etc/resolv.conf /etc/resolv.conf --ro-bind /etc/hosts /etc/hosts \
  --dev /dev --proc /proc --tmpfs /tmp \
  --bind "$scratch" /work --chdir /work \
  --ro-bind "$PWD/.github/scripts" /work/.github/scripts \
  --ro-bind "$step" /step.sh --bind "$summary" /step-summary \
  /bin/bash -eo pipefail /step.sh || rc=$?
printf '::%s::\n' "$resume"

if [[ -s "$summary" ]]; then
  { printf '\n'; sed 's/^/    /' "$summary"; printf '\n'; } >> "$GITHUB_STEP_SUMMARY"
fi
exit "$rc"
