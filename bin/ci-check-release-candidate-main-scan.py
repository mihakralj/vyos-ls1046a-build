#!/usr/bin/env python3
"""Wait for the exact main merge's assembled verification and compare its pins."""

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


ID_RE = re.compile(r"^[1-9]\d*$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def command(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(arguments, capture_output=True, text=True, check=False)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"{' '.join(arguments)} failed: {detail or result.returncode}")
    return result


def api_json(repo: str, endpoint: str) -> Any:
    result = command(["gh", "api", f"repos/{repo}/{endpoint}"])
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"GitHub API returned invalid JSON for {endpoint}: {exc}") from exc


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


def validate_main_scan_report(
    report: Any,
    rolling_manifest: Any,
    expected_head_sha: str,
) -> dict[str, str]:
    if not isinstance(report, dict) or report.get("passed") is not True:
        raise RuntimeError("exact-main assembled verification report did not pass")
    if type(report.get("total_errors")) is not int or report["total_errors"] != 0:
        raise RuntimeError("exact-main assembled verification report must contain zero errors")
    assembly = report.get("assembly")
    if not isinstance(assembly, dict) or assembly.get("release_channel") != "rolling":
        raise RuntimeError("exact-main assembled report does not identify the rolling channel")
    if (
        not isinstance(rolling_manifest, dict)
        or not isinstance(rolling_manifest.get("revisions"), dict)
    ):
        raise RuntimeError("rolling candidate manifest revisions are malformed")
    revisions = rolling_manifest["revisions"]
    vyos_1x = revisions.get("vyos_1x")
    expected_vyos_1x = vyos_1x.get("pinned_commit") if isinstance(vyos_1x, dict) else None
    if (
        assembly.get("vyos_build_commit") != revisions.get("vyos_build_commit")
        or assembly.get("vyos_1x_commit") != expected_vyos_1x
    ):
        raise RuntimeError(
            "exact-main assembled verification used source revisions different from the rolling ISO"
        )
    review = report.get("coderabbit")
    targets = review.get("targets") if isinstance(review, dict) else None
    if (
        not isinstance(review, dict)
        or review.get("status") != "ran"
        or not isinstance(targets, list)
        or not targets
        or any(not isinstance(item, dict) or item.get("status") != "review_completed" for item in targets)
    ):
        raise RuntimeError("exact-main CodeRabbit review did not complete for every scan target")
    if not SHA_RE.fullmatch(expected_head_sha):
        raise RuntimeError("main merge SHA is invalid")
    return {
        "main_commit": expected_head_sha,
        "vyos_build_commit": str(assembly["vyos_build_commit"]),
        "vyos_1x_commit": str(assembly["vyos_1x_commit"]),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--record", type=Path, required=True)
    parser.add_argument("--head-sha", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--timeout-seconds", type=int, default=5400)
    args = parser.parse_args(argv)
    if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("--repo must be owner/name or GITHUB_REPOSITORY must be set")
    if not SHA_RE.fullmatch(args.head_sha):
        parser.error("--head-sha must be a full lowercase Git SHA")
    if args.timeout_seconds < 1:
        parser.error("--timeout-seconds must be positive")

    try:
        record = json.loads(args.record.read_text(encoding="utf-8"))
        if not isinstance(record, dict):
            raise RuntimeError("pairing record must be a JSON object")
        channels = record.get("channels")
        rolling = channels.get("rolling") if isinstance(channels, dict) else None
        if not isinstance(rolling, dict) or not isinstance(rolling.get("artifact"), dict):
            raise RuntimeError("pairing record does not contain rolling artifact metadata")
        artifact = rolling["artifact"]
        artifact_id = str(artifact.get("id") or "")
        release_id = str(record.get("release_id") or "")
        if (
            not ID_RE.fullmatch(artifact_id)
            or artifact.get("name") != f"vyos-{release_id}-rolling-arm64"
        ):
            raise RuntimeError("pairing record rolling artifact ID/name is invalid")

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
            rolling_dir = temp / "rolling"
            scan_dir = temp / "main-scan"
            download_artifact(args.repo, artifact_id, rolling_dir)
            download_artifact(args.repo, str(verification_artifact["id"]), scan_dir)
            stem = artifact["name"]
            manifest_path = rolling_dir / f"{stem}.release-manifest.json"
            scan_path = scan_dir / "verify-results.json"
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            scan = json.loads(scan_path.read_text(encoding="utf-8"))
            input_pins = validate_main_scan_report(scan, manifest, args.head_sha)
            digest = hashlib.sha256(scan_path.read_bytes()).hexdigest()

        output = {
            "schema_version": 1,
            "release_id": release_id,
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
    except (OSError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(json.dumps(output, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
