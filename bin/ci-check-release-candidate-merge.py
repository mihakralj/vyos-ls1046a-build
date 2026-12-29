#!/usr/bin/env python3
"""Read-only shadow check for a paired candidate report merged to main."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

from ci_release_notes import read_notes

RELEASE_ID_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}-\d{4}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")
ROLLING_FEED_FILES = {"version.json"}
TRIXIE_FEED_FILES = {"version-trixie.json"}
CHANNELS = ("rolling", "trixie")
# Paths that may change between a qualified ISO's source commit and the promotion
# tip without altering ISO content: docs, tests, the bench harness, and CI/release
# tooling. The exact ISO bytes are still re-verified by digest and signature; this
# only lets the release tag sit on a newer tooling commit. Every such path is
# reported in the shadow summary. Anything not matched here is a build input.
TOOLING_PREFIXES = (
    ".semgrep/",
    "arch/",
    "docs/",
    "LICENSES/",
    "perf/",
    "plans/",
    "specs/",
    "tests/",
    "bin/qual-",
    "bin/testrig-",
)
TOOLING_FILES = {
    ".codacy.yml",
    ".coderabbit.yaml",
    ".gitleaks.toml",
    "bin/assemble-sources.sh",
    "bin/ci-ai-complete.sh",
    "bin/ci-check-coderabbit.py",
    "bin/ci-coderabbit-review.py",
    "bin/ci-check-coverage.py",
    "bin/ci-check-dco.py",
    "bin/ci-check-release-candidate-artifacts.py",
    "bin/ci-check-release-candidate-main-scan.py",
    "bin/ci-check-release-candidate-merge.py",
    "bin/ci-check-release-id.py",
    "bin/ci-codacy-report.py",
    "bin/ci-dpkg-sbom.py",
    "bin/ci-install-coderabbit.sh",
    "bin/ci-install-copilot.sh",
    "bin/ci-install-verify-tools.sh",
    "bin/ci-lead-regression-gate.sh",
    "bin/ci-prepare-release.py",
    "bin/ci-publish-release-pair.py",
    "bin/ci-sonar-badges.py",
    "bin/ci-sonar-gate.py",
    "bin/ci-validate-release-candidates.py",
    "bin/ci_crypto_inventory.py",
    "bin/ci_download_artifact.py",
    "bin/ci_release_notes.py",
    "bin/ci_release_scan.py",
    "bin/dev-build.sh",
    "bin/fdo-matrix-table.py",
    "bin/hubitat-power-cycle.sh",
    "bin/kernel-replay.sh",
    "bin/kernel-roundtrip.sh",
    "bin/local-build.sh",
    "bin/minisign",
    "bin/qdrant-reconcile.sh",
    "bin/qualify-iso.py",
    "bin/test-fixups.sh",
    "bin/testrig_iperf.py",
    "bin/verify-assembled.sh",
    "bin/vpp-patch-replay.sh",
    "sonar-project.properties",
}
# Workflows that produce ISO artifacts are build inputs; verification/release
# governance workflows under .github/ may evolve between build and promotion.
STRICT_GITHUB_FILES = {
    ".github/workflows/auto-build.yml",
    ".github/workflows/self-hosted-build.yml",
}


def is_tooling_path(path: str) -> bool:
    if path in STRICT_GITHUB_FILES:
        return False
    if path.startswith(".github/"):
        return True
    return path.endswith(".md") or path in TOOLING_FILES or path.startswith(TOOLING_PREFIXES)


def git_output(arguments: list[str], errors: list[str]) -> str | None:
    result = subprocess.run(
        ["git", *arguments],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        errors.append(f"git {' '.join(arguments)} failed: {detail or result.returncode}")
        return None
    return result.stdout


def require_ancestor(ancestor: str, descendant: str, label: str, errors: list[str]) -> bool:
    result = subprocess.run(
        ["git", "merge-base", "--is-ancestor", ancestor, descendant],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode == 0:
        return True
    if result.returncode == 1:
        errors.append(f"{label}: source commit is not an ancestor of {descendant}")
    else:
        detail = (result.stderr or result.stdout).strip()
        errors.append(f"{label}: git ancestry check failed: {detail or result.returncode}")
    return False


def read_record(path: Path, errors: list[str]) -> dict[str, Any] | None:
    if path.is_symlink() or not path.is_file():
        errors.append(f"candidate report is not a regular file: {path}")
        return None
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        errors.append(f"cannot read candidate report {path}: {exc}")
        return None
    if not isinstance(report, dict):
        errors.append(f"candidate report must be a JSON object: {path}")
        return None
    return report


def validate_report(path: Path, report: dict[str, Any], errors: list[str]) -> dict[str, Any] | None:
    release_id = report.get("release_id")
    if not isinstance(release_id, str) or not RELEASE_ID_RE.fullmatch(release_id):
        errors.append(f"{path}: invalid release_id")
        return None
    if path.name != f"{release_id}.json":
        errors.append(f"{path}: filename must be {release_id}.json")
    try:
        dt.datetime.strptime(release_id, "%Y.%m.%d-%H%M")
    except ValueError:
        errors.append(f"{path}: release_id is not a valid date and time")
    if (
        type(report.get("schema_version")) is not int
        or report.get("schema_version") != 2
        or report.get("validation_status") != "PASS"
    ):
        errors.append(f"{path}: expected a successful schema-2 phase-2 validation report")
    if report.get("release_tag") != f"{release_id}-frontier":
        errors.append(f"{path}: public release_tag must be {release_id}-frontier")

    validated_text = report.get("validated_utc")
    try:
        validated = dt.datetime.fromisoformat(str(validated_text))
        if validated.tzinfo is None:
            raise ValueError("timestamp has no timezone")
    except ValueError:
        errors.append(f"{path}: validated_utc must be an ISO-8601 timestamp with timezone")
    else:
        age = dt.datetime.now(dt.UTC) - validated.astimezone(dt.UTC)
        if age < dt.timedelta(0) or age > dt.timedelta(days=90):
            errors.append(f"{path}: validation report must be less than 90 days old")

    channels = report.get("channels")
    if not isinstance(channels, dict) or set(channels) != set(CHANNELS):
        errors.append(f"{path}: channels must contain exactly rolling and trixie")
        return None

    source_commits: dict[str, str] = {}
    for channel in CHANNELS:
        candidate = channels[channel]
        if not isinstance(candidate, dict):
            errors.append(f"{path}: {channel} candidate must be an object")
            continue
        stem = f"vyos-{release_id}-{channel}-arm64"
        if candidate.get("channel") != channel:
            errors.append(f"{path}: {channel} candidate channel does not match")
        if candidate.get("build_version") != f"{release_id}-{channel}":
            errors.append(f"{path}: {channel} build_version does not match release_id")
        if candidate.get("iso") != f"{stem}.iso":
            errors.append(f"{path}: {channel} ISO filename does not match")
        if not SHA256_RE.fullmatch(str(candidate.get("iso_sha256") or "")):
            errors.append(f"{path}: {channel} ISO SHA-256 is invalid")
        source_commit = str(candidate.get("source_commit") or "")
        if not COMMIT_RE.fullmatch(source_commit):
            errors.append(f"{path}: {channel} source commit is invalid")
        else:
            source_commits[channel] = source_commit

        run = candidate.get("run")
        artifact = candidate.get("artifact")
        qualification = candidate.get("qualification")
        scan = candidate.get("scan")
        if not isinstance(run, dict) or any(
            not re.fullmatch(r"[1-9]\d*", str(run.get(field) or ""))
            for field in ("id", "attempt")
        ):
            errors.append(f"{path}: {channel} run ID/attempt is invalid")
        if (
            not isinstance(artifact, dict)
            or not re.fullmatch(r"[1-9]\d*", str(artifact.get("id") or ""))
            or artifact.get("name") != stem
        ):
            errors.append(f"{path}: {channel} artifact ID/name is invalid")
        if (
            not isinstance(qualification, dict)
            or qualification.get("status") != "PASS"
            or not SHA256_RE.fullmatch(str(qualification.get("sha256") or ""))
        ):
            errors.append(f"{path}: {channel} exact-ISO qualification is not recorded as PASS")
        if (
            not isinstance(scan, dict)
            or scan.get("status") != "PASS"
            or not SHA256_RE.fullmatch(str(scan.get("results_sha256") or ""))
        ):
            errors.append(f"{path}: {channel} assembled-source scan is not recorded as PASS")
        elif isinstance(run, dict):
            scan_run = scan.get("run")
            scan_artifact = scan.get("artifact")
            if not isinstance(scan_run, dict) or {
                "id": str(scan_run.get("id") or ""),
                "attempt": str(scan_run.get("attempt") or ""),
            } != {
                "id": str(run.get("id") or ""),
                "attempt": str(run.get("attempt") or ""),
            }:
                errors.append(f"{path}: {channel} scan must come from the ISO build run attempt")
            if (
                not isinstance(scan_artifact, dict)
                or not re.fullmatch(r"[1-9]\d*", str(scan_artifact.get("id") or ""))
                or scan_artifact.get("name") != f"verify-report-{release_id}-{channel}"
            ):
                errors.append(f"{path}: {channel} scan artifact ID/name is invalid")
        if candidate.get("build_profile") != {"kunit": False, "kasan": False}:
            errors.append(f"{path}: {channel} candidate is not recorded as a production build")

    if set(source_commits) != set(CHANNELS):
        return None
    return {
        "release_id": release_id,
        "report": path.as_posix(),
        "source_commits": source_commits,
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-sha", required=True, help="main SHA before this push")
    parser.add_argument("--head-sha", required=True, help="main SHA after this push")
    parser.add_argument("--record-dir", type=Path, default=Path("release-candidates"))
    args = parser.parse_args(argv)
    if not COMMIT_RE.fullmatch(args.base_sha) or not COMMIT_RE.fullmatch(args.head_sha):
        parser.error("--base-sha and --head-sha must be full commit SHAs")

    errors: list[str] = []
    changed_text = git_output(["diff", "--name-only", "-z", args.base_sha, args.head_sha], errors)
    added_text = git_output(
        ["diff", "--diff-filter=A", "--name-only", "-z", args.base_sha, args.head_sha],
        errors,
    )
    if changed_text is None or added_text is None:
        return 1
    changed = [path for path in changed_text.split("\0") if path]
    added = {path for path in added_text.split("\0") if path}
    report_paths = [
        path
        for path in changed
        if path.startswith(f"{args.record_dir.as_posix()}/") and path.endswith(".json")
    ]
    report_names = set(report_paths)
    if not report_paths:
        errors.append("this push contains no candidate report to shadow-check")
    if set(report_paths) != added.intersection(report_paths):
        errors.append("candidate reports must be new immutable files, not edits or deletions")

    results: list[dict[str, Any]] = []
    for report_name in report_paths:
        path = Path(report_name)
        report = read_record(path, errors)
        if report is None:
            continue
        validated = validate_report(path, report, errors)
        if validated is None:
            continue
        try:
            read_notes(path.with_suffix(".md"))
        except (OSError, RuntimeError, UnicodeDecodeError) as exc:
            errors.append(str(exc))
            continue
        source_commits = validated["source_commits"]
        rolling_commit = source_commits["rolling"]
        trixie_commit = source_commits["trixie"]
        if not require_ancestor(rolling_commit, args.head_sha, f"{path}: rolling", errors):
            continue
        trixie_ref = "refs/remotes/origin/trixie"
        trixie_tip_output = git_output(["rev-parse", "--verify", trixie_ref], errors)
        if trixie_tip_output is None:
            continue
        trixie_tip = trixie_tip_output.strip()
        if not require_ancestor(trixie_commit, trixie_tip, f"{path}: trixie", errors):
            continue
        drift_text = git_output(
            ["diff", "--name-only", "-z", rolling_commit, args.head_sha],
            errors,
        )
        if drift_text is None:
            continue
        drift = [item for item in drift_text.split("\0") if item]
        unexpected = [
            item
            for item in drift
            if item not in report_names
            and item not in ROLLING_FEED_FILES
            and not is_tooling_path(item)
        ]
        if unexpected:
            errors.append(
                f"{path}: main differs from the ISO's rolling source in build inputs: "
                + ", ".join(sorted(unexpected))
            )
            continue
        trixie_drift_text = git_output(
            ["diff", "--name-only", "-z", trixie_commit, trixie_tip],
            errors,
        )
        if trixie_drift_text is None:
            continue
        trixie_drift = [item for item in trixie_drift_text.split("\0") if item]
        trixie_unexpected = [
            item
            for item in trixie_drift
            if item not in TRIXIE_FEED_FILES and not is_tooling_path(item)
        ]
        if trixie_unexpected:
            errors.append(
                f"{path}: trixie differs from the ISO's source in build inputs: "
                + ", ".join(sorted(trixie_unexpected))
            )
            continue
        results.append(
            {
                "release_id": validated["release_id"],
                "candidate_report": report_name,
                "rolling_commit": rolling_commit,
                "trixie_commit": trixie_commit,
                "main_commit": args.head_sha,
                "allowed_differences": sorted(drift),
                "trixie_allowed_differences": sorted(trixie_drift),
                "tooling_differences": sorted(item for item in drift if is_tooling_path(item)),
                "trixie_tooling_differences": sorted(
                    item for item in trixie_drift if is_tooling_path(item)
                ),
                "shadow_status": "PASS",
                "published": False,
            }
        )

    if errors:
        for error in errors:
            print(f"::error::{error}", file=sys.stderr)
        print(f"Release candidate shadow check FAILED ({len(errors)} error(s))", file=sys.stderr)
        return 1

    print(json.dumps({"shadow_checks": results}, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
