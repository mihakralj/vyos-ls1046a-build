#!/usr/bin/env python3
"""Verify that a required CodeRabbit review completed for every reviewed target."""

import json
from pathlib import Path
import sys


def main():
    report = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
    review = report["coderabbit"]
    targets = review["targets"]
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
