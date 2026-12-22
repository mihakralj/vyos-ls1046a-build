#!/usr/bin/env python3
"""Resolve the reviewed rolling pins and check the exact main merge's scan."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

from ci_download_artifact import download_artifact
from ci_release_scan import release_scan_passed


ID_RE = re.compile(r"[1-9][0-9]*")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
PIN_PATTERNS = {
    "vyos_build_commit": SHA_RE,
    "vyos_1x_commit": SHA_RE,
    "kernel_version": re.compile(r"[0-9]+\.[0-9]+(?:\.[0-9]+)?(?:-rc[0-9]+)?"),
    "kernel_revision": re.compile(r"[0-9]+"),
}


def command(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(arguments, capture_output=True, text=True, check=False)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"{' '.join(arguments)} failed: {detail or result.returncode}")
    return result


def api_lines(repo: str, endpoint: str, jq: str) -> list[dict[str, Any]]:
    result = command(["gh", "api", "--paginate", "--jq", jq, f"repos/{repo}/{endpoint}"])
    values = []
    for line in result.stdout.splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"GitHub API returned invalid JSON for {endpoint}: {exc}") from exc
        if isinstance(value, dict):
            values.append(value)
    return values


def exact_push_run(runs: list[dict[str, Any]], head_sha: str) -> dict[str, Any] | None:
    exact = [
        run for run in runs
        if run.get("event") == "push"
        and run.get("head_branch") == "main"
        and run.get("head_sha") == head_sha
    ]
    return max(exact, key=lambda item: (item.get("run_number", 0), item.get("run_attempt", 0))) if exact else None


def wait_for_exact_run(repo: str, head_sha: str, timeout_seconds: int) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_seconds
    endpoint = (
        "actions/workflows/verify-assembled.yml/runs"
        f"?branch=main&head_sha={head_sha}&per_page=100"
    )
    while True:
        runs = api_lines(repo, endpoint, ".workflow_runs[] | @json")
        run = exact_push_run(runs, head_sha)
        if run:
            if run.get("status") == "completed":
                if run.get("conclusion") != "success":
                    raise RuntimeError(
                        f"verify-assembled run {run.get('id')} for {head_sha} "
                        f"completed with {run.get('conclusion')!r}"
                    )
                return run
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise RuntimeError(f"no successful verify-assembled run completed for main commit {head_sha}")
        time.sleep(min(15, remaining))


def scan_pins(report: dict[str, Any], label: str) -> dict[str, str]:
    if not release_scan_passed(report):
        raise RuntimeError(f"{label} static scan evidence failed or an optional CodeRabbit review was incomplete")
    assembly = report.get("assembly")
    if not isinstance(assembly, dict) or assembly.get("release_channel") != "rolling":
        raise RuntimeError(f"{label} assembled report does not identify the rolling channel")
    pins: dict[str, str] = {}
    for field, pattern in PIN_PATTERNS.items():
        value = assembly.get(field)
        if not isinstance(value, str) or not pattern.fullmatch(value):
            raise RuntimeError(f"{label} assembled report has an invalid {field}")
        pins[field] = value
    return pins


def rolling_scan_pins(repo: str, record: dict[str, Any], destination: Path) -> dict[str, str]:
    release_id = record.get("release_id")
    channels = record.get("channels")
    rolling = channels.get("rolling") if isinstance(channels, dict) else None
    scan = rolling.get("scan") if isinstance(rolling, dict) else None
    if not isinstance(scan, dict) or scan.get("status") != "PASS":
        raise RuntimeError("pairing record rolling scan is not recorded as PASS")
    artifact = scan.get("artifact")
    if (
        not isinstance(release_id, str)
        or not re.fullmatch(r"[0-9]{4}\.[0-9]{2}\.[0-9]{2}-[0-9]{4}", release_id)
        or not isinstance(artifact, dict)
        or artifact.get("name") != f"verify-report-{release_id}-rolling"
        or not ID_RE.fullmatch(str(artifact.get("id") or ""))
    ):
        raise RuntimeError("pairing record rolling scan artifact ID/name is invalid")
    download_artifact(repo, str(artifact["id"]), destination)
    data = (destination / "verify-results.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != scan.get("results_sha256"):
        raise RuntimeError("rolling scan report digest differs from the reviewed record")
    report = json.loads(data)
    if not isinstance(report, dict):
        raise RuntimeError("rolling build scan report is not a JSON object")
    return scan_pins(report, "rolling build")


def validate_main_scan_report(
    report: Any,
    rolling_pins: dict[str, str],
    expected_head_sha: str,
) -> dict[str, str]:
    if not isinstance(report, dict):
        raise RuntimeError("exact-main scan report is not a JSON object")
    pins = scan_pins(report, "exact-main")
    if pins != rolling_pins:
        raise RuntimeError("exact-main assembled verification used source revisions different from the rolling ISO")
    if not SHA_RE.fullmatch(expected_head_sha):
        raise RuntimeError("main merge SHA is invalid")
    return {"main_commit": expected_head_sha, **pins}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--emit-pins", action="store_true", help="Print validated build pins as workflow outputs")
    parser.add_argument("--head-sha")
    parser.add_argument("--output", type=Path)
    parser.add_argument("--timeout-seconds", type=int, default=5400)
    args = parser.parse_args(argv)
    if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("--repo must be owner/name or GITHUB_REPOSITORY must be set")
    if not args.emit_pins and (not args.output or not SHA_RE.fullmatch(args.head_sha or "")):
        parser.error("verification requires --output and a full lowercase Git SHA for --head-sha")
    if args.timeout_seconds < 1:
        parser.error("--timeout-seconds must be positive")

    try:
        if args.record.is_symlink() or not args.record.is_file():
            raise RuntimeError(f"pairing record is not a regular file: {args.record}")
        record = json.loads(args.record.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise RuntimeError("pairing record must be a JSON object")
        with tempfile.TemporaryDirectory(prefix="release-rolling-scan-") as raw_temp:
            rolling_pins = rolling_scan_pins(args.repo, record, Path(raw_temp) / "rolling")
        if args.emit_pins:
            for name, value in rolling_pins.items():
                print(f"{name}={value}")
            return 0

        run = wait_for_exact_run(args.repo, args.head_sha, args.timeout_seconds)
        run_id = str(run.get("id") or "")
        run_attempt = str(run.get("run_attempt") or "")
        run_number = str(run.get("run_number") or "")
        if not all(ID_RE.fullmatch(value) for value in (run_id, run_attempt, run_number)):
            raise RuntimeError("exact-main verification run metadata is invalid")
        artifacts = api_lines(
            args.repo,
            f"actions/runs/{run_id}/artifacts?per_page=100",
            ".artifacts[] | @json",
        )
        artifact_name = f"verify-report-main-{run_number}"
        matches = [
            item for item in artifacts
            if item.get("name") == artifact_name and item.get("expired") is False
        ]
        if len(matches) != 1 or not ID_RE.fullmatch(str(matches[0].get("id") or "")):
            raise RuntimeError(f"exact-main verification artifact is missing or ambiguous: {artifact_name}")
        verification_artifact = matches[0]

        with tempfile.TemporaryDirectory(prefix="release-main-scan-") as raw_temp:
            temp = Path(raw_temp)
            scan_dir = temp / "main-scan"
            download_artifact(args.repo, str(verification_artifact["id"]), scan_dir)
            scan_data = (scan_dir / "verify-results.json").read_bytes()
            input_pins = validate_main_scan_report(json.loads(scan_data), rolling_pins, args.head_sha)
            digest = hashlib.sha256(scan_data).hexdigest()

        output = {
            "schema_version": 1,
            "release_id": record["release_id"],
            "main_verification": {
                "run_id": run_id,
                "run_attempt": run_attempt,
                "run_number": run_number,
                "artifact_id": str(verification_artifact["id"]),
                "artifact_name": artifact_name,
                "results_sha256": digest,
                "status": "PASS",
                "sonar_gate": "PASS",
                **input_pins,
            },
            "published": False,
        }
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(output, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except (OSError, RuntimeError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
