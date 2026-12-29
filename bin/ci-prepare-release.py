#!/usr/bin/env python3
"""Fetch and verify an exact candidate pair, then prepare a no-write promotion plan."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ci_download_artifact import download_artifact
from ci_release_notes import read_notes

ROOT = Path(__file__).resolve().parents[1]
VALIDATOR = ROOT / "bin/ci-validate-release-candidates.py"
STAMP_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}-\d{4}$")
SHA_RE = re.compile(r"^[0-9a-f]{40}$")
POSITIVE_INT_RE = re.compile(r"^[1-9]\d*$")
CHANNELS = ("rolling", "trixie")
ARTIFACT_SUFFIXES = (
    ".iso",
    ".iso.minisig",
    ".iso.sha256",
    ".release-manifest.json",
    ".release-manifest.json.minisig",
    ".packages.txt",
    ".modules.txt",
    ".dpkg-status",
    ".spdx.json",
)


def command(arguments: list[str]) -> subprocess.CompletedProcess[str]:
    result = subprocess.run(arguments, capture_output=True, text=True, check=False)
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        raise RuntimeError(f"{' '.join(arguments)} failed: {detail or result.returncode}")
    return result


def json_command(arguments: list[str]) -> Any:
    result = command(arguments)
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"{' '.join(arguments)} returned invalid JSON: {exc}") from exc


def api_artifacts(repo: str, run_id: str) -> list[dict[str, Any]]:
    result = command(
        [
            "gh",
            "api",
            "--paginate",
            "--jq",
            ".artifacts[] | @json",
            f"repos/{repo}/actions/runs/{run_id}/artifacts?per_page=100",
        ]
    )
    artifacts = []
    for line in result.stdout.splitlines():
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            raise RuntimeError(f"artifact API returned invalid JSON: {exc}") from exc
        if isinstance(item, dict):
            artifacts.append(item)
    return artifacts


def resolve_artifact(
    artifacts: list[dict[str, Any]],
    *,
    artifact_id: str,
    artifact_name: str,
    label: str,
) -> None:
    matches = [item for item in artifacts if str(item.get("id")) == artifact_id]
    if len(matches) != 1:
        raise RuntimeError(f"{label}: artifact ID {artifact_id} is not present in the recorded run")
    item = matches[0]
    if item.get("name") != artifact_name:
        raise RuntimeError(f"{label}: artifact ID {artifact_id} has unexpected name {item.get('name')!r}")
    if item.get("expired") is not False:
        raise RuntimeError(f"{label}: recorded artifact {artifact_id} is expired or has unknown expiry")


def verify_run(
    repo: str,
    channel: str,
    run_id: str,
    run_attempt: str,
    expected_commit: str,
    release_id: str,
    candidate_artifact_id: str,
    scan_artifact_id: str,
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    run = json_command(["gh", "api", f"repos/{repo}/actions/runs/{run_id}"])
    if not isinstance(run, dict):
        raise RuntimeError(f"{channel}: workflow run API response is not an object")
    expected_fields = {
        "status": "completed",
        "conclusion": "success",
        "head_branch": channel,
        "head_sha": expected_commit,
        "run_attempt": int(run_attempt),
    }
    for field, expected in expected_fields.items():
        if run.get(field) != expected:
            raise RuntimeError(
                f"{channel}: build run {run_id} {field} is {run.get(field)!r}, expected {expected!r}"
            )
    workflow_path = str(run.get("path") or "").split("@", maxsplit=1)[0]
    if workflow_path and not workflow_path.endswith("/self-hosted-build.yml"):
        raise RuntimeError(f"{channel}: run {run_id} did not use self-hosted-build.yml")
    artifacts = api_artifacts(repo, run_id)
    stem = f"vyos-{release_id}-{channel}-arm64"
    resolve_artifact(
        artifacts,
        artifact_id=candidate_artifact_id,
        artifact_name=stem,
        label=f"{channel} ISO",
    )
    resolve_artifact(
        artifacts,
        artifact_id=scan_artifact_id,
        artifact_name=f"verify-report-{release_id}-{channel}",
        label=f"{channel} scan",
    )
    return run, artifacts


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def write_promotion_outputs(
    *,
    report: dict[str, Any],
    repo: str,
    output_dir: Path,
    artifact_dirs: dict[str, Path],
    notes_file: Path,
) -> None:
    if output_dir.exists():
        raise RuntimeError(f"output directory already exists; refusing to overwrite: {output_dir}")
    reviewed_notes = read_notes(notes_file)
    output_dir.mkdir(parents=True)
    asset_dir = output_dir / "assets"
    asset_dir.mkdir()
    release_id = report["release_id"]
    tag = report["release_tag"]
    parsed = dt.datetime.strptime(release_id, "%Y.%m.%d-%H%M").replace(tzinfo=dt.UTC)
    timestamp = parsed.strftime("%Y-%m-%dT%H:%M:00Z")
    asset_names: list[str] = []
    channel_notes: list[str] = []
    feeds: dict[str, list[dict[str, str]]] = {}

    for channel in CHANNELS:
        candidate = report["channels"][channel]
        artifact_dir = artifact_dirs[channel]
        stem = f"vyos-{release_id}-{channel}-arm64"
        for suffix in ARTIFACT_SUFFIXES:
            source = artifact_dir / f"{stem}{suffix}"
            if source.is_symlink() or not source.is_file():
                raise RuntimeError(f"{channel}: required release asset is missing: {source.name}")
            destination = asset_dir / source.name
            shutil.copyfile(source, destination)
            asset_names.append(source.name)

        version = f"{release_id}-{channel}"
        iso_name = f"{stem}.iso"
        feed_url = f"https://github.com/{repo}/releases/download/{tag}/{iso_name}"
        feeds[f"version{'-trixie' if channel == 'trixie' else ''}.json"] = [
            {"url": feed_url, "version": version, "timestamp": timestamp}
        ]
        qualification = candidate["qualification"]
        scan = candidate["scan"]
        channel_notes.extend(
            [
                f"### {channel.capitalize()}",
                f"- Image: `{version}` (`{iso_name}`)",
                f"- Source commit: `{candidate['source_commit']}`",
                f"- Build run: `{candidate['run']['id']}` attempt `{candidate['run']['attempt']}`",
                f"- ISO SHA-256: `{candidate['iso_sha256']}`",
                f"- Exact-ISO qualification record SHA-256: `{qualification['sha256']}`",
                f"- Pre-build scan report SHA-256: `{scan['results_sha256']}`",
                "",
            ]
        )

    candidate_path = output_dir / f"{release_id}.json"
    candidate_path.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    asset_names.append(candidate_path.name)
    for name, value in feeds.items():
        feed_path = output_dir / name
        feed_path.write_text(json.dumps(value, indent=2) + "\n", encoding="utf-8")
        asset_names.append(name)

    notes = [
        reviewed_notes,
        "",
        "## Images and Checksums",
        "",
        *channel_notes,
    ]
    notes_path = output_dir / "release-notes.md"
    notes_path.write_text("\n".join(notes).rstrip() + "\n", encoding="utf-8")
    (output_dir / "release-assets.txt").write_text("\n".join(asset_names) + "\n", encoding="utf-8")

    plan = {
        "schema_version": 1,
        "release_id": release_id,
        "release_tag": tag,
        "repository": repo,
        "publish": False,
        "feeds": feeds,
        "assets": asset_names,
        "release_notes": notes_path.name,
    }
    (output_dir / "promotion-plan.json").write_text(
        json.dumps(plan, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-id", required=True)
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--rolling-run-id", required=True)
    parser.add_argument("--rolling-run-attempt", required=True)
    parser.add_argument("--rolling-artifact-id", required=True)
    parser.add_argument("--rolling-scan-artifact-id", required=True)
    parser.add_argument("--rolling-commit", required=True)
    parser.add_argument("--rolling-qualification", type=Path, required=True)
    parser.add_argument("--trixie-run-id", required=True)
    parser.add_argument("--trixie-run-attempt", required=True)
    parser.add_argument("--trixie-artifact-id", required=True)
    parser.add_argument("--trixie-scan-artifact-id", required=True)
    parser.add_argument("--trixie-commit", required=True)
    parser.add_argument("--trixie-qualification", type=Path, required=True)
    parser.add_argument("--notes", type=Path, required=True, help="reviewed notes, release-candidates/<release_id>.md")
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args(argv)

    if not STAMP_RE.fullmatch(args.release_id):
        parser.error("--release-id must have the form YYYY.MM.DD-HHMM")
    try:
        dt.datetime.strptime(args.release_id, "%Y.%m.%d-%H%M")
    except ValueError:
        parser.error("--release-id must be a valid UTC date and time")
    if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("--repo must be owner/name or GITHUB_REPOSITORY must be set")
    for channel in CHANNELS:
        for field in ("run_id", "run_attempt", "artifact_id", "scan_artifact_id"):
            if not POSITIVE_INT_RE.fullmatch(str(getattr(args, f"{channel}_{field}"))):
                parser.error(f"--{channel}-{field.replace('_', '-')} must be a positive integer")
        if not SHA_RE.fullmatch(getattr(args, f"{channel}_commit")):
            parser.error(f"--{channel}-commit must be a full lowercase Git SHA")

    try:
        with tempfile.TemporaryDirectory(prefix="release-candidate-") as raw_temp:
            temp = Path(raw_temp)
            artifact_dirs: dict[str, Path] = {}
            scan_dirs: dict[str, Path] = {}
            for channel in CHANNELS:
                run_id = getattr(args, f"{channel}_run_id")
                run_attempt = getattr(args, f"{channel}_run_attempt")
                candidate_artifact_id = getattr(args, f"{channel}_artifact_id")
                scan_artifact_id = getattr(args, f"{channel}_scan_artifact_id")
                expected_commit = getattr(args, f"{channel}_commit")
                run, _ = verify_run(
                    args.repo,
                    channel,
                    run_id,
                    run_attempt,
                    expected_commit,
                    args.release_id,
                    candidate_artifact_id,
                    scan_artifact_id,
                )
                # Bind both artifacts to the same exact run attempt before download.
                if str(run.get("run_attempt")) != run_attempt:
                    raise RuntimeError(f"{channel}: candidate run attempt changed during verification")
                artifact_dirs[channel] = temp / channel
                scan_dirs[channel] = temp / f"{channel}-scan"
                download_artifact(args.repo, candidate_artifact_id, artifact_dirs[channel])
                download_artifact(args.repo, scan_artifact_id, scan_dirs[channel])

            validator_args = [
                sys.executable,
                str(VALIDATOR),
                "--release-id",
                args.release_id,
            ]
            for channel in CHANNELS:
                validator_args.extend(
                    [
                        f"--{channel}-dir",
                        str(artifact_dirs[channel]),
                        f"--{channel}-qualification",
                        str(getattr(args, f"{channel}_qualification")),
                        f"--{channel}-run-id",
                        str(getattr(args, f"{channel}_run_id")),
                        f"--{channel}-run-attempt",
                        str(getattr(args, f"{channel}_run_attempt")),
                        f"--{channel}-artifact-id",
                        str(getattr(args, f"{channel}_artifact_id")),
                        f"--{channel}-scan-report",
                        str(scan_dirs[channel] / "verify-results.json"),
                        f"--{channel}-scan-artifact-id",
                        str(getattr(args, f"{channel}_scan_artifact_id")),
                        f"--{channel}-commit",
                        str(getattr(args, f"{channel}_commit")),
                    ]
                )
            result = command(validator_args)
            report = json.loads(result.stdout)
            write_promotion_outputs(
                report=report,
                repo=args.repo,
                output_dir=args.output_dir,
                artifact_dirs=artifact_dirs,
                notes_file=args.notes,
            )
    except (OSError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    print(f"Read-only promotion plan prepared at {args.output_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
