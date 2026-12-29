#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: 2026 Miha Kralj
"""Check pull-request commit trailers without executing pull-request code."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path


SHA = re.compile(r"^[0-9a-f]{40}$")
REPOSITORY = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


# Dependabot signs off with an address that is neither its author nor committer.
DEPENDABOT_SIGNOFF = ("dependabot[bot]", "support@github.com")
DEPENDABOT_ID = 49699333
GITHUB_WEB_FLOW_ID = 19864447


def is_dependabot(item):
    """True only for a commit that GitHub signed and attributes to Dependabot."""
    def account(role):
        value = item.get(role)
        return value.get("id") if isinstance(value, dict) else None

    verification = item["commit"].get("verification")
    return (isinstance(verification, dict) and verification.get("verified") is True
            and account("author") == DEPENDABOT_ID and account("committer") == GITHUB_WEB_FLOW_ID)


def identity(value):
    if not isinstance(value, dict):
        raise ValueError("commit identity is missing")
    name, email = value.get("name"), value.get("email")
    if not isinstance(name, str) or not name.strip() or not isinstance(email, str) or not email.strip():
        raise ValueError("commit identity has no name or email")
    return name.strip().casefold(), email.strip().casefold()


def check_commits(commits, expected_count, expected_head):
    if not isinstance(expected_count, int) or isinstance(expected_count, bool) or not 1 <= expected_count <= 250:
        raise ValueError("pull request must contain 1–250 commits; GitHub limits this API to 250")
    if not isinstance(expected_head, str) or not SHA.fullmatch(expected_head):
        raise ValueError("pull request head SHA is invalid")
    if not isinstance(commits, list) or len(commits) != expected_count:
        raise ValueError("commit list is incomplete or changed; rerun the check")
    if not isinstance(commits[-1], dict) or commits[-1].get("sha") != expected_head:
        raise ValueError("pull request head changed; rerun the check")

    errors = []
    for item in commits:
        if not isinstance(item, dict) or not isinstance(item.get("sha"), str) or not SHA.fullmatch(item["sha"]):
            raise ValueError("commit SHA is missing or invalid")
        data = item.get("commit")
        if not isinstance(data, dict) or not isinstance(data.get("message"), str):
            raise ValueError(f"{item['sha']}: commit message or metadata is missing")
        identities = {identity(data.get("author")), identity(data.get("committer"))}
        if is_dependabot(item):
            identities.add(DEPENDABOT_SIGNOFF)
        result = subprocess.run(
            ["git", "interpret-trailers", "--parse", "--no-divider"],
            input=data["message"], text=True, capture_output=True, check=True,
        )
        signed = set()
        for line in result.stdout.splitlines():
            field, separator, value = line.partition(":")
            if not separator or field.strip().casefold() != "signed-off-by":
                continue
            name, opener, remainder = value.rpartition("<")
            email, closer, suffix = remainder.partition(">")
            if opener and closer and name.strip() and email.strip() and not suffix.strip():
                signed.add((name.strip().casefold(), email.strip().casefold()))
        if not identities.intersection(signed):
            errors.append(f"{item['sha']}: no Signed-off-by trailer matching the author or committer")
    return errors


def main():
    repository = os.environ["GITHUB_REPOSITORY"]
    if not REPOSITORY.fullmatch(repository):
        raise ValueError("invalid GitHub repository")
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text(encoding="utf-8"))
    number = event["number"]
    if not isinstance(number, int) or isinstance(number, bool) or number <= 0:
        raise ValueError("invalid pull request number")
    pull = event["pull_request"]
    result = subprocess.run(
        ["gh", "api", "--paginate", "--slurp",
         f"repos/{repository}/pulls/{number}/commits?per_page=100"],
        text=True, capture_output=True, check=True,
    )
    pages = json.loads(result.stdout)
    if not isinstance(pages, list) or not all(isinstance(page, list) for page in pages):
        raise ValueError("GitHub returned an invalid commit list")
    errors = check_commits(
        [commit for page in pages for commit in page],
        pull["commits"], pull["head"]["sha"],
    )
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    print(f"DCO trailers verified for {pull['commits']} commits.")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, KeyError, TypeError, ValueError, subprocess.CalledProcessError) as exc:
        print(f"DCO check failed: {exc}", file=sys.stderr)
        if isinstance(exc, subprocess.CalledProcessError) and exc.stderr:
            print(exc.stderr.strip(), file=sys.stderr)
        sys.exit(1)
