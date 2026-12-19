#!/usr/bin/env python3
"""Verify that a required CodeRabbit review completed for every reviewed target."""

import json
from pathlib import Path
import sys


def resolve_report_path(raw_path):
    workspace = Path.cwd().resolve()
    report_path = (workspace / raw_path).resolve(strict=True)
    report_path.relative_to(workspace)
    if report_path.name != "verify-results.json":
        raise ValueError("report path must name verify-results.json")
    if not report_path.is_file():
        raise ValueError("report path must be a regular file")
    return report_path


def main():
    try:
        if len(sys.argv) != 2:
            raise ValueError("usage: ci-check-coderabbit.py <verify-results.json>")
        report_path = resolve_report_path(sys.argv[1])
        report = json.loads(report_path.read_text(encoding="utf-8"))
        review = report["coderabbit"]
        targets = review["targets"]
    except (IndexError, KeyError, OSError, TypeError, ValueError, json.JSONDecodeError) as error:
        print(f"ERROR: invalid CodeRabbit report: {error}", file=sys.stderr)
        return 1
    if review["status"] != "ran" or not targets:
        print("ERROR: required CodeRabbit review did not run", file=sys.stderr)
        return 1
    incomplete = [target["target"] for target in targets if target["status"] != "review_completed"]
    if incomplete:
        print(f"ERROR: CodeRabbit review did not complete: {', '.join(incomplete)}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
