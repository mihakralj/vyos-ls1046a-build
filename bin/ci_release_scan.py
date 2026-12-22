"""Shared scan evidence policy for Frontier promotion."""

import re
from typing import Any


def manifest_vyos_1x_commit(revisions: dict[str, Any], channel: str) -> str:
    field = {"rolling": "pinned_commit", "trixie": "resolved_commit"}.get(channel)
    vyos_1x = revisions.get("vyos_1x")
    commit = vyos_1x.get(field) if isinstance(vyos_1x, dict) and field else None
    return commit if isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit) else ""


def release_scan_passed(report: dict[str, Any]) -> bool:
    errors = report.get("total_errors")
    counts = report.get("counts")
    if report.get("passed") is not True or type(errors) is not int or errors != 0:
        return False
    if not isinstance(counts, dict):
        return False
    for tool in ("ShellCheck", "Ruff", "Semgrep", "VyOS-Sanity"):
        result = counts.get(tool)
        if not isinstance(result, dict) or type(result.get("error")) is not int or result["error"] != 0:
            return False
    review = report.get("coderabbit")
    if not isinstance(review, dict):
        return False
    targets = review.get("targets")
    if review.get("status") == "skipped":
        return targets == [] and review.get("reason") == "not requested (pass --coderabbit to run)"
    return (
        review.get("status") == "ran"
        and isinstance(targets, list)
        and bool(targets)
        and all(isinstance(item, dict) and item.get("status") == "review_completed" for item in targets)
    )
