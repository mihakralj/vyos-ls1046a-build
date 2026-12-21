"""Shared scan evidence policy for Frontier promotion."""

from typing import Any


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
