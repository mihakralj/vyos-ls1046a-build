#!/usr/bin/env python3
"""Resolve the moving upstream source inputs once, before a trixie CI build."""

import json
import os
import re
import subprocess
import sys
import time

# Salsa answers "busy, try again in a minute" with HTTP 503 under load.
RETRY_DELAYS = (15, 30, 60, 120)


def fetch(*args):
    for delay in RETRY_DELAYS:
        try:
            return subprocess.check_output(args, text=True, timeout=60)
        except (subprocess.CalledProcessError, subprocess.TimeoutExpired) as error:
            # git ls-remote --exit-code returns 2 when no ref matches: not transient.
            if args[0] == "git" and getattr(error, "returncode", None) == 2:
                raise
            print(f"::warning::{args[0]} {args[-1]} failed ({error}); retrying in {delay}s",
                  file=sys.stderr, flush=True)
            time.sleep(delay)
    return subprocess.check_output(args, text=True, timeout=60)


def kernel_version():
    releases = json.loads(fetch("curl", "-fsSL", "--max-time", "30",
                                "https://www.kernel.org/releases.json"))["releases"]
    versions = {}
    for release in releases:
        if release["moniker"] not in ("mainline", "stable"):
            continue
        version = release["version"]
        match = re.fullmatch(r"(\d+)\.(\d+)(?:\.(\d+))?(?:-rc(\d+))?", version)
        if not match:
            raise ValueError(f"unrecognized kernel.org release: {version}")
        major, minor, patch, rc = match.groups()
        versions[version] = (int(major), int(minor), int(patch or 0), rc is None, int(rc or 0))
    if not versions:
        raise ValueError("kernel.org returned no mainline or stable release")
    return max(versions, key=versions.__getitem__)


def git_refs(repo, pattern):
    refs = {}
    for line in fetch("git", "ls-remote", "--exit-code", repo, pattern).splitlines():
        sha, ref = line.split("\t")
        if not re.fullmatch(r"[0-9a-f]{40}", sha):
            raise ValueError(f"{repo}: invalid object ID for {ref}")
        refs[ref] = sha
    return refs


def rolling_commit(repo):
    ref = "refs/heads/rolling"
    return git_refs(f"https://github.com/vyos/{repo}.git", ref)[ref]


def debian_source(repo):
    prefix = "refs/tags/debian/"
    refs = git_refs(repo, f"{prefix}*")
    latest = ""
    chosen = ""
    for ref in refs:
        if not ref.startswith(prefix) or ref.endswith("^{}"):
            continue
        # Debian's git-buildpackage tag encoding: epoch ':' -> '%', '~' -> '_'.
        version = ref.removeprefix(prefix).replace("%", ":").replace("_", "~")
        if (not re.fullmatch(r"(?:\d+:)?\d[0-9A-Za-z.+~:-]*-\d[0-9A-Za-z.+~]*", version)
                or "~bpo" in version or "ubuntu" in version):
            continue
        if chosen:
            compared = subprocess.run(["dpkg", "--compare-versions", version, "gt", latest], timeout=5)
            if compared.returncode == 1:
                continue
            compared.check_returncode()
        chosen, latest = ref, version
    if not chosen:
        raise ValueError(f"{repo}: no Debian release tag found")
    return chosen.removeprefix("refs/tags/"), refs.get(chosen + "^{}", refs[chosen]), latest


def resolve():
    inputs = {
        "KERNEL_VERSION": kernel_version(),
        "VYOS_BUILD_COMMIT": rolling_commit("vyos-build"),
        "VYOS1X_COMMIT": rolling_commit("vyos-1x"),
    }
    for name, repo in (
        ("STRONGSWAN", "debian/strongswan"),
        ("OPENSSH", "ssh-team/openssh"),
        ("WIREGUARD_TOOLS", "debian/wireguard"),
    ):
        tag, sha, version = debian_source(f"https://salsa.debian.org/{repo}.git")
        inputs[f"{name}_COMMIT"] = sha
        inputs[f"{name}_PKG_VER"] = f"{version}+vyos0"
        if name == "OPENSSH":
            inputs["OPENSSH_DEB_VER"] = version
        else:
            inputs[f"{name}_TAG"] = tag
    if os.environ.get("BUILD_VPP_2610") == "1":
        branch = os.environ.get("VPP_REF", "stable/2610")
        ref = f"refs/heads/{branch}"
        subprocess.run(["git", "check-ref-format", ref], check=True, capture_output=True, timeout=5)
        commit = os.environ.get("VPP_COMMIT") or git_refs(
            "https://github.com/FDio/vpp.git", ref
        )[ref]
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise ValueError("VPP_COMMIT must be a full commit SHA")
        inputs["VPP_REF"] = branch
        inputs["VPP_COMMIT"] = commit
    return inputs


def main(argv=()):
    try:
        if list(argv) == ["--kernel-version"]:
            print(kernel_version())
            return
        if argv:
            raise ValueError(f"unknown arguments: {' '.join(argv)}")
        inputs = resolve()
        with open(os.environ["GITHUB_ENV"], "a", encoding="utf-8") as env:
            for name, value in inputs.items():
                print(f"{name}={value}", file=env)
                print(f"### {name}={value}")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"vyos_build_commit={inputs['VYOS_BUILD_COMMIT']}", file=output)
            print(f"vyos_1x_commit={inputs['VYOS1X_COMMIT']}", file=output)
    except (KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(f"::error::Cannot resolve trixie build inputs: {error}") from error


if __name__ == "__main__":
    main(sys.argv[1:])
