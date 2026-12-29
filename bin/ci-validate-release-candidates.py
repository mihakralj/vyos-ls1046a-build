#!/usr/bin/env python3
"""Read-only validation of a paired rolling/trixie release candidate.

The inputs are the extracted CI artifacts and exact-ISO qualification records.
On success, emit a JSON summary to stdout. This tool never publishes or changes
its inputs.
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from ci_release_scan import manifest_vyos_1x_commit, release_scan_passed

ROOT = Path(__file__).resolve().parents[1]
PUBLIC_KEY = ROOT / "data/vyos-ls1046a.minisign.pub"
MINISIGN = Path(shutil.which("minisign") or "minisign")
RELEASE_ID_RE = re.compile(r"^\d{4}\.\d{2}\.\d{2}-\d{4}$")
COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def read_json(path: Path, label: str, errors: list[str]) -> dict[str, Any] | None:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        errors.append(f"{label}: cannot read JSON ({exc})")
        return None
    if not isinstance(value, dict):
        errors.append(f"{label}: expected a JSON object")
        return None
    return value


def require_regular_file(path: Path, label: str, errors: list[str]) -> bool:
    if path.is_symlink() or not path.is_file():
        errors.append(f"{label}: required regular file is missing: {path.name}")
        return False
    return True


def verify_signature(
    path: Path,
    signature: Path,
    label: str,
    minisign: Path,
    public_key: Path,
    errors: list[str],
) -> None:
    if not require_regular_file(path, label, errors):
        return
    if not require_regular_file(signature, f"{label} signature", errors):
        return
    try:
        result = subprocess.run(
            [
                str(minisign),
                "-V",
                "-q",
                "-p",
                str(public_key),
                "-m",
                str(path),
                "-x",
                str(signature),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError as exc:
        errors.append(f"{label}: could not run Minisign ({exc})")
        return
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()
        errors.append(f"{label}: Minisign verification failed: {detail or 'invalid signature'}")


def validate_channel(
    channel: str,
    release_id: str,
    artifact_dir: Path,
    qualification_path: Path,
    run_id: str,
    run_attempt: str,
    artifact_id: str,
    scan_report_path: Path,
    scan_artifact_id: str,
    expected_commit: str,
    minisign: Path,
    public_key: Path,
    errors: list[str],
) -> dict[str, Any] | None:
    stem = f"vyos-{release_id}-{channel}-arm64"
    iso = artifact_dir / f"{stem}.iso"
    iso_sig = artifact_dir / f"{stem}.iso.minisig"
    checksum = artifact_dir / f"{stem}.iso.sha256"
    manifest_path = artifact_dir / f"{stem}.release-manifest.json"
    manifest_sig = artifact_dir / f"{stem}.release-manifest.json.minisig"
    spdx_path = artifact_dir / f"{stem}.spdx.json"
    for path, label in (
        (iso, f"{channel} ISO"),
        (iso_sig, f"{channel} ISO signature"),
        (checksum, f"{channel} ISO checksum"),
        (manifest_path, f"{channel} release manifest"),
        (manifest_sig, f"{channel} manifest signature"),
        (spdx_path, f"{channel} SPDX SBOM"),
        (qualification_path, f"{channel} qualification record"),
        (scan_report_path, f"{channel} assembled-source scan report"),
    ):
        require_regular_file(path, label, errors)

    if not iso.is_file() or iso.is_symlink():
        return None

    iso_sha = sha256_file(iso)
    if spdx_path.is_file() and not spdx_path.is_symlink():
        spdx = read_json(spdx_path, f"{channel} SPDX SBOM", errors)
        if spdx is not None:
            image_pkgs = [
                pkg for pkg in (spdx.get("packages") or [])
                if isinstance(pkg, dict) and pkg.get("SPDXID") == "SPDXRef-Image"
            ]
            checksums = image_pkgs[0].get("checksums") if len(image_pkgs) == 1 else None
            if (
                spdx.get("spdxVersion") != "SPDX-2.3"
                or not isinstance(checksums, list)
                or not any(
                    isinstance(c, dict)
                    and c.get("algorithm") == "SHA256"
                    and c.get("checksumValue") == iso_sha
                    for c in checksums
                )
            ):
                errors.append(f"{channel} SPDX SBOM does not record matching ISO SHA-256")
    if checksum.is_file() and not checksum.is_symlink():
        try:
            checksum_text = checksum.read_text(encoding="ascii").strip()
        except (OSError, UnicodeDecodeError) as exc:
            errors.append(f"{channel} ISO checksum: cannot read ({exc})")
        else:
            expected_line = f"{iso_sha}  {iso.name}"
            if checksum_text != expected_line:
                errors.append(f"{channel} ISO checksum does not match {iso.name}")

    verify_signature(iso, iso_sig, f"{channel} ISO", minisign, public_key, errors)
    verify_signature(
        manifest_path,
        manifest_sig,
        f"{channel} release manifest",
        minisign,
        public_key,
        errors,
    )
    manifest_is_regular = manifest_path.is_file() and not manifest_path.is_symlink()
    qualification_is_regular = qualification_path.is_file() and not qualification_path.is_symlink()
    manifest = read_json(manifest_path, f"{channel} release manifest", errors) if manifest_is_regular else None
    qualification = (
        read_json(qualification_path, f"{channel} qualification record", errors)
        if qualification_is_regular
        else None
    )
    scan_is_regular = scan_report_path.is_file() and not scan_report_path.is_symlink()
    scan = (
        read_json(scan_report_path, f"{channel} assembled-source scan report", errors)
        if scan_is_regular
        else None
    )

    source_commit = ""
    vyos_build_commit = ""
    vyos_1x_commit = ""
    if manifest is not None:
        expected_version = f"{release_id}-{channel}"
        if type(manifest.get("schema_version")) is not int or manifest.get("schema_version") != 1:
            errors.append(f"{channel} manifest schema_version must be 1")
        if manifest.get("build_version") != expected_version:
            errors.append(f"{channel} manifest build_version must be {expected_version}")
        if manifest.get("source_branch") != channel:
            errors.append(f"{channel} manifest source_branch must be {channel}")
        profile = manifest.get("build_profile")
        if not isinstance(profile, dict) or profile.get("kunit") is not False or profile.get("kasan") is not False:
            errors.append(f"{channel} candidate must be a production build (KUnit and KASAN disabled)")
        recorded_iso = manifest.get("iso")
        if not isinstance(recorded_iso, dict):
            errors.append(f"{channel} manifest iso field must be an object")
        else:
            if recorded_iso.get("filename") != iso.name:
                errors.append(f"{channel} manifest filename does not match {iso.name}")
            if recorded_iso.get("sha256") != iso_sha:
                errors.append(f"{channel} manifest SHA-256 does not match the ISO")
            if recorded_iso.get("size_bytes") != iso.stat().st_size:
                errors.append(f"{channel} manifest size does not match the ISO")
        audit = manifest.get("audit")
        if (
            not isinstance(audit, dict)
            or type(audit.get("error_count")) is not int
            or audit.get("error_count") != 0
        ):
            errors.append(f"{channel} manifest audit must report zero errors")
        revisions = manifest.get("revisions")
        if not isinstance(revisions, dict):
            errors.append(f"{channel} manifest revisions field must be an object")
        else:
            source_commit = str(revisions.get("repo_commit") or "")
            if not COMMIT_RE.fullmatch(source_commit):
                errors.append(f"{channel} manifest must record a full repository commit SHA")
            elif source_commit != expected_commit:
                errors.append(f"{channel} manifest commit does not match the expected source commit")
            vyos_build_commit = str(revisions.get("vyos_build_commit") or "")
            vyos_1x_commit = manifest_vyos_1x_commit(revisions, channel)
            if not COMMIT_RE.fullmatch(vyos_build_commit):
                errors.append(f"{channel} manifest must record a full vyos-build commit SHA")
            if not vyos_1x_commit:
                errors.append(f"{channel} manifest must record a full vyos-1x commit SHA")

    if scan is not None:
        if scan.get("passed") is not True:
            errors.append(f"{channel} assembled-source scan did not pass")
        if type(scan.get("total_errors")) is not int or scan.get("total_errors") != 0:
            errors.append(f"{channel} assembled-source scan must report zero errors")
        assembly = scan.get("assembly")
        if not isinstance(assembly, dict) or assembly.get("release_channel") != channel:
            errors.append(f"{channel} scan assembly must identify the {channel} channel")
        else:
            trees = assembly.get("trees")
            if not isinstance(trees, dict) or not {"linux", "vyos-build", "vyos-1x"} <= set(trees):
                errors.append(f"{channel} scan must contain all assembled source trees")
            if assembly.get("vyos_build_commit") != vyos_build_commit:
                errors.append(f"{channel} scan vyos-build pin does not match the ISO manifest")
            if assembly.get("vyos_1x_commit") != vyos_1x_commit:
                errors.append(f"{channel} scan vyos-1x pin does not match the ISO manifest")
        if not release_scan_passed(scan):
            errors.append(f"{channel} static scan evidence failed or an optional CodeRabbit review was incomplete")

    if qualification is not None:
        qual_iso = qualification.get("iso")
        expected_version = f"{release_id}-{channel}"
        qualification_shape_valid = True
        if not isinstance(qual_iso, dict):
            errors.append(f"{channel} qualification iso field must be an object")
            qualification_shape_valid = False
        else:
            if qual_iso.get("filename") != iso.name:
                errors.append(f"{channel} qualification record names the wrong ISO")
            if qual_iso.get("sha256") != iso_sha:
                errors.append(f"{channel} qualification SHA-256 does not match the ISO")
            if qual_iso.get("build_version") != expected_version:
                errors.append(f"{channel} qualification record build_version must be {expected_version}")
        gates = qualification.get("gates")
        smoke = qualification.get("a5_smoketests", {})
        if not isinstance(gates, dict):
            errors.append(f"{channel} qualification gates field must be an object")
            qualification_shape_valid = False
        elif (
            not isinstance(smoke, dict)
            or not isinstance(smoke.get("failed_unreviewed", []), list)
            or not isinstance(smoke.get("expected_failures", []), list)
        ):
            errors.append(f"{channel} qualification A5 fields have an invalid shape")
            qualification_shape_valid = False
        if qualification_shape_valid:
            try:
                checked = subprocess.run(
                    [
                        sys.executable,
                        str(ROOT / "bin/qualify-iso.py"),
                        "--check",
                        str(qualification_path),
                        "--iso",
                        str(iso),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
            except OSError as exc:
                errors.append(f"{channel} exact-ISO qualification could not run ({exc})")
            else:
                if checked.returncode:
                    detail = (checked.stderr or checked.stdout).strip()
                    errors.append(
                        f"{channel} exact-ISO qualification failed: {detail or 'qualification check failed'}"
                    )

    return {
        "channel": channel,
        "build_version": f"{release_id}-{channel}",
        "iso": iso.name,
        "iso_sha256": iso_sha,
        "source_commit": source_commit,
        "run": {"id": run_id, "attempt": run_attempt},
        "artifact": {"id": artifact_id, "name": stem},
        "qualification": {
            "status": "PASS",
            "filename": qualification_path.name,
            "sha256": sha256_file(qualification_path)
            if qualification_is_regular
            else None,
        },
        "scan": {
            "status": "PASS",
            "run": {"id": run_id, "attempt": run_attempt},
            "artifact": {
                "id": scan_artifact_id,
                "name": f"verify-report-{release_id}-{channel}",
            },
            "results_sha256": sha256_file(scan_report_path) if scan_is_regular else None,
        },
        "build_profile": {"kunit": False, "kasan": False},
    }


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--release-id", required=True, help="Shared YYYY.MM.DD-HHMM candidate ID")
    parser.add_argument("--rolling-dir", type=Path, required=True, help="Extracted rolling artifact directory")
    parser.add_argument("--rolling-qualification", type=Path, required=True, help="Exact-ISO rolling qualification JSON")
    parser.add_argument("--rolling-run-id", required=True, help="GitHub Actions run ID for the rolling build")
    parser.add_argument("--rolling-run-attempt", required=True, help="Run attempt for the rolling build")
    parser.add_argument("--rolling-artifact-id", required=True, help="GitHub artifact ID for the rolling ISO")
    parser.add_argument("--rolling-scan-report", type=Path, required=True, help="Extracted rolling verify-results.json")
    parser.add_argument("--rolling-scan-artifact-id", required=True, help="GitHub artifact ID for the rolling scan report")
    parser.add_argument("--rolling-commit", required=True, help="Expected full source commit SHA for rolling")
    parser.add_argument("--trixie-dir", type=Path, required=True, help="Extracted trixie artifact directory")
    parser.add_argument("--trixie-qualification", type=Path, required=True, help="Exact-ISO trixie qualification JSON")
    parser.add_argument("--trixie-run-id", required=True, help="GitHub Actions run ID for the trixie build")
    parser.add_argument("--trixie-run-attempt", required=True, help="Run attempt for the trixie build")
    parser.add_argument("--trixie-artifact-id", required=True, help="GitHub artifact ID for the trixie ISO")
    parser.add_argument("--trixie-scan-report", type=Path, required=True, help="Extracted trixie verify-results.json")
    parser.add_argument("--trixie-scan-artifact-id", required=True, help="GitHub artifact ID for the trixie scan report")
    parser.add_argument("--trixie-commit", required=True, help="Expected full source commit SHA for trixie")
    args = parser.parse_args(argv)

    if not RELEASE_ID_RE.fullmatch(args.release_id):
        parser.error("--release-id must have the form YYYY.MM.DD-HHMM")
    try:
        dt.datetime.strptime(args.release_id, "%Y.%m.%d-%H%M")
    except ValueError:
        parser.error("--release-id must be a valid UTC date and time")
    for channel in ("rolling", "trixie"):
        for field in ("run_id", "run_attempt", "artifact_id", "scan_artifact_id"):
            value = getattr(args, f"{channel}_{field}")
            if not re.fullmatch(r"[1-9]\d*", value):
                parser.error(f"--{channel}-{field.replace('_', '-')} must be a positive integer")
        if not COMMIT_RE.fullmatch(getattr(args, f"{channel}_commit")):
            parser.error(f"--{channel}-commit must be a full lowercase Git commit SHA")
    if not PUBLIC_KEY.is_file():
        parser.error(f"Repository Minisign public key does not exist: {PUBLIC_KEY}")
    if not MINISIGN.is_file() or not MINISIGN.stat().st_mode & 0o111:
        parser.error(f"Minisign executable is missing or not executable: {MINISIGN}")

    errors: list[str] = []
    candidates: dict[str, Any] = {}
    for (
        channel,
        artifact_dir,
        qualification_path,
        run_id,
        run_attempt,
        artifact_id,
        scan_report_path,
        scan_artifact_id,
        expected_commit,
    ) in (
        (
            "rolling",
            args.rolling_dir,
            args.rolling_qualification,
            args.rolling_run_id,
            args.rolling_run_attempt,
            args.rolling_artifact_id,
            args.rolling_scan_report,
            args.rolling_scan_artifact_id,
            args.rolling_commit,
        ),
        (
            "trixie",
            args.trixie_dir,
            args.trixie_qualification,
            args.trixie_run_id,
            args.trixie_run_attempt,
            args.trixie_artifact_id,
            args.trixie_scan_report,
            args.trixie_scan_artifact_id,
            args.trixie_commit,
        ),
    ):
        candidate = validate_channel(
            channel,
            args.release_id,
            artifact_dir,
            qualification_path,
            run_id,
            run_attempt,
            artifact_id,
            scan_report_path,
            scan_artifact_id,
            expected_commit,
            MINISIGN,
            PUBLIC_KEY,
            errors,
        )
        if candidate is not None:
            candidates[channel] = candidate

    if errors:
        for error in errors:
            print(f"::error::{error}", file=sys.stderr)
        print(f"Candidate pair validation FAILED ({len(errors)} error(s))", file=sys.stderr)
        return 1

    print(
        json.dumps(
            {
                "schema_version": 2,
                "validated_utc": dt.datetime.now(dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "release_id": args.release_id,
                "release_tag": f"{args.release_id}-frontier",
                "validation_status": "PASS",
                "channels": candidates,
            },
            indent=2,
            sort_keys=True,
        )
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
