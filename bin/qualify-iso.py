#!/usr/bin/env python3
"""Exact-ISO release qualification record generator and validator (T-OA-B6, T-OA-A5).

Every published release ISO must carry a qualification record bound to its exact
SHA256 digest, declaring the rig, boot type (cold boot required for silicon
gates), and pass/fail verdicts across the required acceptance bundle:
  - fdo-check
  - offload-quick
  - A5-smoketests (with reviewed expected-failure list; zero unreviewed fails)
  - D1-sgmii (reboot cycles + D5 mixed soak: weekly 2.5h, extended 12h)
  - D2-upgrade-rollback (fresh install, upgrade, rollback)
  - D3-transitions (S0/S1/S2 under traffic)
  - G1-lead-gate (host + board lead regression gate)

Usage:
  # Create a template record bound to a built ISO + release-manifest.json:
  bin/qualify-iso.py --template --iso <file.iso> --out <qual.json> \
      --rig "dell1/dell2 -> dut1 (.185)" --boot-type cold

  # Validate a completed qualification record before release promotion:
  bin/qualify-iso.py --check <qual.json> [--iso <file.iso>]
"""

from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple


REQUIRED_GATES: Tuple[str, ...] = (
    "fdo-check",
    "offload-quick",
    "A5-smoketests",
    "D1-sgmii",
    "D2-upgrade-rollback",
    "D3-transitions",
    "G1-lead-gate",
)

VALID_BOOT_TYPES = ("cold", "warm")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def build_template(
    iso_path: Path,
    rig: str,
    boot_type: str,
    manifest_path: Optional[Path] = None,
) -> Dict[str, Any]:
    iso_sha = sha256_file(iso_path)
    manifest: Dict[str, Any] = {}
    if manifest_path and manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    return {
        "schema_version": 1,
        "generated_utc": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "iso": {
            "filename": iso_path.name,
            "sha256": iso_sha,
            "size_bytes": iso_path.stat().st_size,
            "build_version": manifest.get("build_version", ""),
            "kernel_release": manifest.get("kernel_release", ""),
        },
        "rig": rig,
        "boot_type": boot_type,
        "gates": {
            name: {
                "status": "PENDING",
                "command": "",
                "summary": "",
                "evidence_ref": "",
            }
            for name in REQUIRED_GATES
        },
        "a5_smoketests": {
            "passed": 0,
            "failed_unreviewed": [],
            "expected_failures": [
                # Each entry MUST carry: {"test": "...", "reason": "...", "owner": "..."}
            ],
        },
    }


def validate_record(
    record: Dict[str, Any],
    expected_iso_sha256: Optional[str] = None,
) -> List[str]:
    """Validate a qualification record. Returns list of errors (empty = PASS)."""
    errors: List[str] = []

    iso = record.get("iso") or {}
    rec_sha = str(iso.get("sha256") or "").strip().lower()
    if len(rec_sha) != 64 or any(c not in "0123456789abcdef" for c in rec_sha):
        errors.append("iso.sha256 must be a 64-character lowercase hex SHA256 digest")
    elif expected_iso_sha256 and rec_sha != expected_iso_sha256.lower():
        errors.append(
            f"ISO SHA256 mismatch: record has {rec_sha}, actual ISO is {expected_iso_sha256.lower()}"
        )

    if not str(iso.get("filename") or "").strip():
        errors.append("iso.filename is required")

    if not str(record.get("rig") or "").strip():
        errors.append("rig description is required")

    boot_type = str(record.get("boot_type") or "").strip().lower()
    if boot_type != "cold":
        errors.append(
            f"boot_type must be 'cold' for exact-ISO silicon qualification (got '{boot_type}')"
        )

    gates = record.get("gates") or {}
    for gate in REQUIRED_GATES:
        entry = gates.get(gate)
        if not isinstance(entry, dict):
            errors.append(f"MISSING required gate entry: {gate}")
            continue
        status = str(entry.get("status") or "").upper()
        if status != "PASS":
            errors.append(f"Gate '{gate}' is not PASS (status={status or 'EMPTY'})")
        for field in ("command", "summary", "evidence_ref"):
            if not str(entry.get(field) or "").strip():
                errors.append(f"Gate '{gate}' missing non-empty {field}")

    a5 = record.get("a5_smoketests") or {}
    passed = a5.get("passed")
    if not isinstance(passed, int) or isinstance(passed, bool) or passed <= 0:
        errors.append(f"a5_smoketests.passed must be a positive count (got {passed!r})")
    unreviewed = a5.get("failed_unreviewed") or []
    if unreviewed:
        errors.append(
            f"A5 smoketests have {len(unreviewed)} unreviewed failure(s): {', '.join(map(str, unreviewed))}"
        )
    for idx, exp in enumerate(a5.get("expected_failures") or []):
        if not isinstance(exp, dict) or not all(
            str(exp.get(k) or "").strip() for k in ("test", "reason", "owner")
        ):
            errors.append(
                f"a5_smoketests.expected_failures[{idx}] must define non-empty 'test', 'reason', and 'owner'"
            )

    return errors


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--template", action="store_true", help="Emit qualification JSON template for an ISO")
    mode.add_argument("--check", type=Path, help="Validate a completed qualification JSON record")
    parser.add_argument("--iso", type=Path, help="Path to the exact ISO file")
    parser.add_argument("--manifest", type=Path, help="Optional release-manifest.json path (for --template)")
    parser.add_argument("--out", type=Path, help="Output path for --template")
    parser.add_argument("--rig", type=str, default="dell1/dell2 -> dut1 (.185)")
    parser.add_argument("--boot-type", choices=VALID_BOOT_TYPES, default="cold")
    args = parser.parse_args(argv)

    if args.template:
        if not args.iso or not args.iso.is_file():
            print("ERROR: --template requires an existing --iso file", file=sys.stderr)
            return 2
        tpl = build_template(args.iso, args.rig, args.boot_type, args.manifest)
        text = json.dumps(tpl, indent=2) + "\n"
        if args.out:
            args.out.write_text(text, encoding="utf-8")
            print(f"Wrote qualification template -> {args.out}")
        else:
            print(text, end="")
        return 0

    record = json.loads(args.check.read_text(encoding="utf-8"))
    expected_sha = sha256_file(args.iso) if args.iso else None
    errors = validate_record(record, expected_iso_sha256=expected_sha)
    if errors:
        for err in errors:
            print(f"::error::{err}", file=sys.stderr)
        print(f"Qualification check FAILED ({len(errors)} error(s))", file=sys.stderr)
        return 1
    print(f"T-OA-B6 qualification check PASSED for {record['iso']['filename']} ({record['iso']['sha256'][:12]})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
