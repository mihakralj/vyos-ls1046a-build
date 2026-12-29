#!/usr/bin/env python3
"""Re-fetch and verify the exact immutable artifacts named by a merged pair record."""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from ci_download_artifact import download_artifact
from ci_release_scan import manifest_vyos_1x_commit, release_scan_passed

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_KEY = ROOT / "data/vyos-ls1046a.minisign.pub"
MINISIGN = Path(shutil.which("minisign") or "minisign")
CHANNELS = ("rolling", "trixie")
STAMP_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}-\d{4}$")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ID_RE = re.compile(r"^[1-9]\d*$")
ASSET_SUFFIXES = (
    ".iso",
    ".iso.minisig",
    ".iso.sha256",
    ".release-manifest.json",
    ".release-manifest.json.minisig",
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


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def regular_file(path: Path, label: str) -> None:
    if path.is_symlink() or not path.is_file():
        raise RuntimeError(f"{label} is missing or not a regular file: {path}")


def verify_signature(path: Path) -> None:
    regular_file(path, "signed file")
    signature = Path(f"{path}.minisig")
    regular_file(signature, "Minisign signature")
    command(
        [
            str(MINISIGN),
            "-V",
            "-q",
            "-p",
            str(PUBLIC_KEY),
            "-m",
            str(path),
            "-x",
            str(signature),
        ]
    )


def read_artifacts(repo: str, run_id: str) -> list[dict[str, Any]]:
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
    try:
        return [json.loads(line) for line in result.stdout.splitlines()]
    except json.JSONDecodeError as exc:
        raise RuntimeError(f"run {run_id} artifact listing is invalid JSON: {exc}") from exc


def download_exact(
    *,
    repo: str,
    channel: str,
    release_id: str,
    candidate: dict[str, Any],
    temp: Path,
) -> tuple[Path, Path, dict[str, Any]]:
    if not isinstance(candidate, dict):
        raise RuntimeError(f"{channel}: pairing record candidate is malformed")
    run = candidate.get("run")
    artifact = candidate.get("artifact")
    scan = candidate.get("scan")
    if not all(isinstance(item, dict) for item in (run, artifact, scan)):
        raise RuntimeError(f"{channel}: pairing record candidate metadata is malformed")
    scan_artifact = scan.get("artifact")
    if not isinstance(scan_artifact, dict):
        raise RuntimeError(f"{channel}: pairing record scan artifact is malformed")
    run_id = str(run.get("id") or "")
    run_attempt = str(run.get("attempt") or "")
    if not ID_RE.fullmatch(run_id) or not ID_RE.fullmatch(run_attempt):
        raise RuntimeError(f"{channel}: pairing record workflow run ID/attempt is invalid")
    expected_run = json_command(["gh", "api", f"repos/{repo}/actions/runs/{run_id}"])
    if (
        not isinstance(expected_run, dict)
        or expected_run.get("status") != "completed"
        or expected_run.get("conclusion") != "success"
        or expected_run.get("head_branch") != channel
        or expected_run.get("head_sha") != candidate.get("source_commit")
        or str(expected_run.get("run_attempt")) != run_attempt
    ):
        raise RuntimeError(f"{channel}: recorded workflow run no longer matches the pairing record")
    path = str(expected_run.get("path") or "").split("@", maxsplit=1)[0]
    if path and not path.endswith("/self-hosted-build.yml"):
        raise RuntimeError(f"{channel}: recorded run is not from self-hosted-build.yml")

    artifacts = read_artifacts(repo, run_id)
    stem = f"vyos-{release_id}-{channel}-arm64"
    expected_artifacts = (
        (artifact, stem, "ISO"),
        (scan_artifact, f"verify-report-{release_id}-{channel}", "scan"),
    )
    for metadata, name, label in expected_artifacts:
        artifact_id = str(metadata.get("id") or "")
        if not ID_RE.fullmatch(artifact_id) or metadata.get("name") != name:
            raise RuntimeError(f"{channel}: recorded {label} artifact ID/name is invalid")
        matches = [item for item in artifacts if str(item.get("id")) == artifact_id]
        if len(matches) != 1 or matches[0].get("name") != name or matches[0].get("expired") is not False:
            raise RuntimeError(f"{channel}: recorded {label} artifact is missing, expired, or mismatched")

    artifact_dir = temp / channel
    scan_dir = temp / f"{channel}-scan"
    download_artifact(repo, str(artifact["id"]), artifact_dir)
    download_artifact(repo, str(scan_artifact["id"]), scan_dir)

    for suffix in ASSET_SUFFIXES:
        regular_file(artifact_dir / f"{stem}{suffix}", f"{channel} release asset")
    iso = artifact_dir / f"{stem}.iso"
    manifest_path = artifact_dir / f"{stem}.release-manifest.json"
    actual_sha = sha256_file(iso)
    if actual_sha != candidate.get("iso_sha256"):
        raise RuntimeError(f"{channel}: downloaded ISO SHA-256 differs from the reviewed record")
    checksum = (artifact_dir / f"{stem}.iso.sha256").read_text(encoding="ascii").strip()
    if checksum != f"{actual_sha}  {iso.name}":
        raise RuntimeError(f"{channel}: ISO checksum sidecar does not match")
    verify_signature(iso)
    verify_signature(manifest_path)

    spdx_path = artifact_dir / f"{stem}.spdx.json"
    try:
        spdx = json.loads(spdx_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{channel}: SPDX SBOM is unreadable: {exc}") from exc
    image_pkgs = [
        pkg for pkg in (spdx.get("packages") if isinstance(spdx, dict) else None) or []
        if isinstance(pkg, dict) and pkg.get("SPDXID") == "SPDXRef-Image"
    ]
    image_checksums = image_pkgs[0].get("checksums") if len(image_pkgs) == 1 else None
    if (
        not isinstance(spdx, dict)
        or spdx.get("spdxVersion") != "SPDX-2.3"
        or not isinstance(image_checksums, list)
        or not any(
            isinstance(c, dict)
            and c.get("algorithm") == "SHA256"
            and c.get("checksumValue") == actual_sha
            for c in image_checksums
        )
    ):
        raise RuntimeError(f"{channel}: SPDX SBOM does not match the reviewed ISO SHA-256")

    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{channel}: release manifest is unreadable: {exc}") from exc
    if not isinstance(manifest, dict):
        raise RuntimeError(f"{channel}: release manifest must be a JSON object")
    profile = manifest.get("build_profile")
    iso_data = manifest.get("iso")
    revisions = manifest.get("revisions")
    if (
        type(manifest.get("schema_version")) is not int
        or manifest.get("schema_version") != 1
        or manifest.get("build_version") != f"{release_id}-{channel}"
        or manifest.get("source_branch") != channel
        or profile != {"kunit": False, "kasan": False}
        or not isinstance(iso_data, dict)
        or iso_data.get("filename") != iso.name
        or iso_data.get("sha256") != actual_sha
        or not isinstance(revisions, dict)
        or revisions.get("repo_commit") != candidate.get("source_commit")
        or not isinstance(manifest.get("audit"), dict)
        or type(manifest["audit"].get("error_count")) is not int
        or manifest["audit"].get("error_count") != 0
    ):
        raise RuntimeError(f"{channel}: downloaded manifest does not match the reviewed production candidate")
    if iso_data.get("size_bytes") != iso.stat().st_size:
        raise RuntimeError(f"{channel}: manifest ISO size does not match")

    scan_report = scan_dir / "verify-results.json"
    regular_file(scan_report, f"{channel} scan report")
    if sha256_file(scan_report) != scan.get("results_sha256"):
        raise RuntimeError(f"{channel}: scan report digest differs from the reviewed record")
    try:
        results = json.loads(scan_report.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{channel}: scan report is unreadable: {exc}") from exc
    if not isinstance(results, dict):
        raise RuntimeError(f"{channel}: scan report must be a JSON object")
    assembly = results.get("assembly")
    if (
        not release_scan_passed(results)
        or not isinstance(assembly, dict)
        or assembly.get("release_channel") != channel
    ):
        raise RuntimeError(f"{channel}: exact pre-build scan is incomplete or failed")

    revisions = manifest["revisions"]
    vyos_build_commit = revisions.get("vyos_build_commit")
    vyos_1x_commit = manifest_vyos_1x_commit(revisions, channel)
    if (
        not isinstance(vyos_build_commit, str)
        or not re.fullmatch(r"[0-9a-f]{40}", vyos_build_commit)
        or not vyos_1x_commit
        or assembly.get("vyos_build_commit") != vyos_build_commit
        or assembly.get("vyos_1x_commit") != vyos_1x_commit
    ):
        raise RuntimeError(f"{channel}: scan input revisions do not match the signed ISO manifest")
    qualification = candidate.get("qualification")
    if not isinstance(qualification, dict) or qualification.get("status") != "PASS":
        raise RuntimeError(f"{channel}: exact-ISO qualification is not recorded as PASS")
    if not SHA256_RE.fullmatch(str(qualification.get("sha256") or "")):
        raise RuntimeError(f"{channel}: qualification reference digest is invalid")
    return iso, manifest_path, results


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--record", type=Path, required=True, help="Reviewed pairing record merged to main")
    parser.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY"))
    parser.add_argument("--output", type=Path, required=True, help="Local shadow report output path")
    parser.add_argument("--bundle", type=Path, help="Generate the verified release bundle in a new directory")
    args = parser.parse_args(argv)
    if not args.repo or not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", args.repo):
        parser.error("--repo must be owner/name or GITHUB_REPOSITORY must be set")
    if not PUBLIC_KEY.is_file() or not MINISIGN.is_file() or not os.access(MINISIGN, os.X_OK):
        parser.error("repository Minisign public key or executable is unavailable")
    try:
        record = json.loads(args.record.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"ERROR: cannot read pairing record: {exc}", file=sys.stderr)
        return 1
    release_id = record.get("release_id") if isinstance(record, dict) else None
    channels = record.get("channels") if isinstance(record, dict) else None
    if (
        not isinstance(release_id, str)
        or not STAMP_RE.fullmatch(release_id)
        or record.get("release_tag") != f"{release_id}-frontier"
        or record.get("schema_version") != 2
        or record.get("validation_status") != "PASS"
        or not isinstance(channels, dict)
        or set(channels) != set(CHANNELS)
    ):
        print("ERROR: pairing record schema, tag, or channels are invalid", file=sys.stderr)
        return 1
    try:
        dt.datetime.strptime(release_id, "%Y.%m.%d-%H%M")
    except ValueError:
        print("ERROR: pairing record release_id is not a valid date", file=sys.stderr)
        return 1

    checks = []
    try:
        with tempfile.TemporaryDirectory(prefix="release-shadow-") as raw_temp:
            temp = Path(raw_temp)
            for channel in CHANNELS:
                iso, manifest, _scan = download_exact(
                    repo=args.repo,
                    channel=channel,
                    release_id=release_id,
                    candidate=channels[channel],
                    temp=temp,
                )
                checks.append(
                    {
                        "channel": channel,
                        "iso": iso.name,
                        "iso_sha256": sha256_file(iso),
                        "manifest_sha256": sha256_file(manifest),
                        "scan_results_sha256": sha256_file(
                            temp / f"{channel}-scan" / "verify-results.json"
                        ),
                        "scan_status": "PASS",
                    }
                )
            if args.bundle:
                prepare = runpy.run_path(str(ROOT / "bin/ci-prepare-release.py"))
                prepare["write_promotion_outputs"](
                    report=record,
                    repo=args.repo,
                    output_dir=args.bundle,
                    artifact_dirs={channel: temp / channel for channel in CHANNELS},
                    notes_file=args.record.with_suffix(".md"),
                )
    except (OSError, RuntimeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1

    report = {
        "schema_version": 1,
        "release_id": release_id,
        "release_tag": record["release_tag"],
        "shadow_status": "PASS",
        "published": False,
        "channels": checks,
    }
    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    except OSError as exc:
        print(f"ERROR: cannot write shadow report: {exc}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
