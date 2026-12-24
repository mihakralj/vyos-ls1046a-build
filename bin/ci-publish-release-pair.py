#!/usr/bin/env python3
"""Publish a verified Frontier bundle without rebuilding or replacing assets."""

import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path


FEEDS = {"version.json": ("main", "rolling"), "version-trixie.json": ("trixie", "trixie")}
STAMP = r"\d{4}\.\d{2}\.\d{2}-\d{4}"
DRAFT_LOOKUP_ATTEMPTS = 10
DRAFT_LOOKUP_DELAY = 3.0


def command(*args, payload=None):
    result = subprocess.run(
        args, input=json.dumps(payload) if payload is not None else None,
        text=True, capture_output=True, check=False,
    )
    if result.returncode:
        raise RuntimeError(result.stderr.strip() or f"{args[0]} exited {result.returncode}")
    return result.stdout


def verify_assets(release, expected):
    uploaded = release["assets"]
    names = {asset["name"] for asset in uploaded}
    if len(names) != len(uploaded) or not names <= expected.keys():
        raise RuntimeError("release contains unexpected or duplicate assets")
    for asset in uploaded:
        if asset["state"] != "uploaded" or asset.get("digest") != expected[asset["name"]]:
            raise RuntimeError(f"release asset digest or state mismatch: {asset['name']}")
    return names


def mirror_payload(api, name, branch, channel, path):
    current = api(f"contents/{name}?ref={branch}")
    old = base64.b64decode(current["content"])
    new = path.read_bytes()
    if old == new:
        return None
    version = json.loads(old)[0]["version"]
    stamp = re.fullmatch(rf"({STAMP})-(?:{channel}|frontier)", version)
    if stamp is None or stamp[1] >= json.loads(new)[0]["version"][:15]:
        raise RuntimeError(f"refusing to overwrite an unrecognized or non-older {branch} feed: {version}")
    return {
        "message": f"Mirror Frontier feed for {json.loads(new)[0]['version']}",
        "branch": branch, "sha": current["sha"],
        "content": base64.b64encode(new).decode("ascii"),
    }


def publish(repo, merge_sha, bundle):
    def api(endpoint, *options, method=None, payload=None):
        args = ["gh", "api", f"repos/{repo}/{endpoint}", *options]
        if method:
            args.extend(["-X", method, "--input", "-"])
        return json.loads(command(*args, payload=payload))

    plan = json.loads((bundle / "promotion-plan.json").read_text())
    release_id = plan["release_id"]
    tag = plan["release_tag"]
    if (
        not re.fullmatch(STAMP, release_id)
        or tag != f"{release_id}-frontier"
        or plan["repository"] != repo
        or plan["publish"] is not False
    ):
        raise RuntimeError("promotion bundle does not identify this repository and release")
    files = {}
    for name in plan["assets"]:
        if not re.fullmatch(r"[a-z0-9._-]+", name) or name in files:
            raise RuntimeError(f"invalid or duplicate asset name: {name}")
        files[name] = bundle / ("assets" if name.startswith("vyos-") else "") / name
    if not FEEDS.keys() <= files.keys():
        raise RuntimeError("promotion bundle is missing a channel feed")
    expected = {}
    for name, path in files.items():
        with path.open("rb") as stream:
            expected[name] = "sha256:" + hashlib.file_digest(stream, "sha256").hexdigest()

    releases = [item for page in api("releases?per_page=100", "--paginate", "--slurp") for item in page]
    matches = [item for item in releases if item["tag_name"] == tag]
    if len(matches) > 1:
        raise RuntimeError(f"multiple releases found for {tag}")
    release = matches[0] if matches else None
    already_public = release is not None and not release["draft"]
    for other in releases:
        match = re.fullmatch(rf"({STAMP})-(frontier|rolling|trixie)", other["tag_name"])
        if match and match[1] >= release_id and other["tag_name"] != tag and not other["draft"]:
            if already_public and verify_assets(release, expected) == expected.keys():
                print(f"{tag} is already intact and superseded; no writes")
                return False
            raise RuntimeError(f"release stamp is stale or already public: {other['tag_name']}")

    # The legacy main and trixie writers share this dispatcher.
    workflow = "actions/workflows/self-hosted-build.yml"
    if api(workflow)["state"] != "disabled_manually":
        raise RuntimeError("disable the legacy build dispatcher before publishing")
    for state in ("queued", "in_progress", "requested", "waiting", "pending"):
        if api(f"{workflow}/runs?status={state}&per_page=1")["total_count"]:
            raise RuntimeError("wait for all legacy build runs to finish before publishing")
    mirrors = {
        name: mirror_payload(api, name, branch, channel, files[name])
        for name, (branch, channel) in FEEDS.items()
    }

    refs = api(f"git/matching-refs/tags/{tag}")
    exact = [ref for ref in refs if ref["ref"] == f"refs/tags/{tag}"]
    if exact:
        if api(f"commits/{tag}")["sha"] != merge_sha:
            raise RuntimeError(f"existing tag {tag} does not resolve to the reviewed merge")
    elif release:
        raise RuntimeError(f"existing release {tag} has no matching tag")
    else:
        api("git/refs", method="POST", payload={"ref": f"refs/tags/{tag}", "sha": merge_sha})

    if release is None:
        command(
            "gh", "release", "create", tag, "--repo", repo, "--verify-tag", "--draft",
            "--title", f"VyOS Frontier {release_id}", "--notes-file", str(bundle / "release-notes.md"),
        )
        drafts = []
        for attempt in range(DRAFT_LOOKUP_ATTEMPTS):
            # The releases list is eventually consistent right after creation.
            if attempt:
                time.sleep(DRAFT_LOOKUP_DELAY)
            drafts = [
                item for page in api("releases?per_page=100", "--paginate", "--slurp")
                for item in page if item["tag_name"] == tag
            ]
            if drafts:
                break
        if len(drafts) != 1 or not drafts[0]["draft"]:
            raise RuntimeError(f"could not confirm creation of a unique draft for {tag}")
        release = drafts[0]
    names = verify_assets(release, expected)
    if release["draft"]:
        if names != expected.keys():
            command("gh", "release", "upload", tag, "--repo", repo,
                    *(str(files[name]) for name in files if name not in names))
        if verify_assets(api(f"releases/{release['id']}"), expected) != expected.keys():
            raise RuntimeError("draft release is missing assets")
        command("gh", "release", "edit", tag, "--repo", repo, "--draft=false", "--latest")
    elif names != expected.keys():
        raise RuntimeError("published release is missing assets; refusing to modify it")

    latest = api("releases/latest")
    if latest["tag_name"] != tag or verify_assets(latest, expected) != expected.keys():
        raise RuntimeError(f"{tag} did not become Latest with the verified assets")
    for name in FEEDS:
        public = command(
            "curl", "--fail", "--silent", "--show-error", "--location", "--retry", "5",
            "--max-time", "30",
            f"https://github.com/{repo}/releases/latest/download/{name}",
        )
        if public.encode() != files[name].read_bytes():
            raise RuntimeError(f"public Latest feed differs from the verified bundle: {name}")
    for name, payload in mirrors.items():
        if payload is not None:
            api(f"contents/{name}", method="PUT", payload=payload)
            branch = payload["branch"]
            if base64.b64decode(api(f"contents/{name}?ref={branch}")["content"]) != files[name].read_bytes():
                raise RuntimeError(f"{branch} feed mirror did not persist")
    return not already_public


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle", type=Path)
    args = parser.parse_args()
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    sha = os.environ.get("GITHUB_SHA", "")
    if (
        os.environ.get("GITHUB_EVENT_NAME") != "push"
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
        or not re.fullmatch(r"[\w.-]+/[\w.-]+", repo)
        or not re.fullmatch(r"[0-9a-f]{40}", sha)
    ):
        parser.error("paired publishing requires the exact main push context")
    try:
        created = publish(repo, sha, args.bundle)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            print(f"published={'true' if created else 'false'}", file=output)
    except (OSError, ValueError, KeyError, TypeError, IndexError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
