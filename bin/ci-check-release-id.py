#!/usr/bin/env python3
"""Reject reuse of a paired release stamp before a candidate build starts."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import datetime
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


STAMP_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}-\d{4}$")
CHANNELS = {"rolling", "trixie"}


def github_json(arguments: list[str]) -> Any:
    if len(arguments) != 1 or not arguments[0].startswith("repos/"):
        raise RuntimeError("GitHub API path must be a repository endpoint")
    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise RuntimeError("GH_TOKEN or GITHUB_TOKEN is required to reserve a candidate stamp")
    endpoint = arguments[0]
    request = Request(
        f"https://api.github.com/{endpoint}",
        headers={
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {token}",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "vyos-frontier-candidate-reservation",
        },
    )
    try:
        # The host is fixed above, so no file:// or other address can be opened.
        with urlopen(request, timeout=30) as response:  # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected
            body = response.read().decode("utf-8")
    except HTTPError as exc:
        if exc.code == 404:
            return None
        raise RuntimeError(f"GitHub API {endpoint} failed with HTTP {exc.code}") from exc
    except (OSError, URLError, TimeoutError) as exc:
        raise RuntimeError(f"GitHub API {endpoint} failed: {exc}") from exc
    try:
        return json.loads(body)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"GitHub API {endpoint} returned invalid JSON: {exc}") from exc


def list_artifacts(repo: str, name: str) -> list[dict[str, Any]]:
    query = urlencode({"per_page": 100, "name": name})
    result = github_json([f"repos/{repo}/actions/artifacts?{query}"])
    if not isinstance(result, dict) or not isinstance(result.get("artifacts"), list):
        raise RuntimeError("GitHub artifact API response is malformed")
    return [item for item in result["artifacts"] if isinstance(item, dict)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-id", required=True, help="Reserved UTC stamp YYYY.MM.DD-HHMM")
    parser.add_argument("--channel", choices=sorted(CHANNELS), required=True)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    args = parser.parse_args(argv)
    if not STAMP_RE.fullmatch(args.release_id):
        parser.error("--release-id must have the form YYYY.MM.DD-HHMM")
    try:
        datetime.strptime(args.release_id, "%Y.%m.%d-%H%M")
    except ValueError:
        parser.error("--release-id must be a valid UTC date and time")
    if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("--repo must be owner/name or GITHUB_REPOSITORY must be set")

    stem = f"vyos-{args.release_id}-{args.channel}-arm64"
    tag = f"{args.release_id}-frontier"
    try:
        existing = list_artifacts(args.repo, stem)
        if existing:
            states = ", ".join(
                f"id={item.get('id')} expired={item.get('expired')}" for item in existing
            )
            raise RuntimeError(
                f"candidate stamp {args.release_id} is already reserved by "
                f"{args.channel} artifact {stem} ({states}); use a new stamp"
            )

        if github_json([f"repos/{args.repo}/git/ref/tags/{tag}"]) is not None:
            raise RuntimeError(f"candidate stamp {args.release_id} already has tag {tag}; use a new stamp")
        record = github_json(
            [f"repos/{args.repo}/contents/release-candidates/{args.release_id}.json?ref=main"]
        )
        if record is not None:
            raise RuntimeError(
                f"candidate stamp {args.release_id} already has an immutable pairing record; use a new stamp"
            )
    except RuntimeError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"Candidate stamp {args.release_id} is unused for {args.channel}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
