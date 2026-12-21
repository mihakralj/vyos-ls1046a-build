#!/usr/bin/env python3
"""Reject reuse of a paired release stamp before a candidate build starts."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from typing import Any


STAMP_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}-\d{4}$")
CHANNELS = {"rolling", "trixie"}


def gh_json(arguments: list[str]) -> Any:
    result = subprocess.run(
        ["gh", "api", *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        if "HTTP 404" in detail or "Not Found" in detail:
            return None
        raise RuntimeError(f"gh api {' '.join(arguments)} failed: {detail or result.returncode}")
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"gh api returned invalid JSON: {exc}") from exc


def list_artifacts(repo: str) -> list[dict[str, Any]]:
    result = subprocess.run(
        [
            "gh",
            "api",
            "--paginate",
            "--jq",
            ".artifacts[] | @json",
            f"repos/{repo}/actions/artifacts?per_page=100",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"cannot list workflow artifacts: {detail or result.returncode}")
    artifacts = []
    for line in result.stdout.splitlines():
        try:
            artifact = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"artifact API returned invalid JSON: {exc}") from exc
        if isinstance(artifact, dict):
            artifacts.append(artifact)
    return artifacts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-id", required=True, help="Reserved UTC stamp YYYY.MM.DD-HHMM")
    parser.add_argument("--channel", choices=sorted(CHANNELS), required=True)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    args = parser.parse_args(argv)
    if not STAMP_RE.fullmatch(args.release_id):
        parser.error("--release-id must have the form YYYY.MM.DD-HHMM")
    try:
        from datetime import datetime

        datetime.strptime(args.release_id, "%Y.%m.%d-%H%M")
    except ValueError:
        parser.error("--release-id must be a valid UTC date and time")
    if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("--repo must be owner/name or GITHUB_REPOSITORY must be set")

    stem = f"vyos-{args.release_id}-{args.channel}-arm64"
    tag = f"{args.release_id}-frontier"
    try:
        artifacts = list_artifacts(args.repo)
        existing = [
            item
            for item in artifacts
            if item.get("name") == stem
        ]
        if existing:
            states = ", ".join(
                f"id={item.get('id')} expired={item.get('expired')}" for item in existing
            )
            raise RuntimeError(
                f"candidate stamp {args.release_id} is already reserved by "
                f"{args.channel} artifact {stem} ({states}); use a new stamp"
            )

        if gh_json([f"repos/{args.repo}/git/ref/tags/{tag}"]) is not None:
            raise RuntimeError(f"candidate stamp {args.release_id} already has tag {tag}; use a new stamp")
        record = gh_json(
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
