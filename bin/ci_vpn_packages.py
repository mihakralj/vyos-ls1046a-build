# SPDX-License-Identifier: GPL-2.0-or-later
"""Stage the reviewed stock VPN packages and verify their installed state."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import NotRequired, TypedDict

PIN_PATH = Path(__file__).resolve().parents[1] / "data/vpn-packages.json"
UNIT_DIR = "etc/systemd/system"
VENDOR_UNIT_DIRS = ("usr/lib/systemd/system", "lib/systemd/system")
UNIT_DIRS = (UNIT_DIR, *VENDOR_UNIT_DIRS, "usr/local/lib/systemd/system", "run/systemd/system")
# Read by the patched vyos-build strip hook (data/vyos-build-018-*.patch).
STRIP_KEEP_LIST = "usr/share/vyos-frontier/strip-keep-packages"


class Artifact(TypedDict):
    url: str
    sha256: str
    size: int


class Notice(Artifact):
    path: str


class Package(Artifact):
    version: str
    files: dict[str, str]
    units: list[str]
    notice: NotRequired[Notice]


class Pins(TypedDict):
    architecture: str
    packages: dict[str, Package]


def load_pins() -> Pins:
    pins: Pins = json.loads(PIN_PATH.read_text(encoding="utf-8"))
    if pins.get("architecture") != "arm64" or set(pins.get("packages", {})) != {"tailscale", "headscale"}:
        raise ValueError(f"{PIN_PATH}: expected ARM64 pins for Tailscale and Headscale")
    return pins


def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def verify_artifact(path: Path, pin: Artifact) -> None:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"{path}: expected a regular pinned artifact")
    if path.stat().st_size != pin["size"] or sha256(path) != pin["sha256"]:
        raise ValueError(f"{path}: size or SHA-256 does not match the reviewed pin")


def deb_fields(path: Path) -> list[str]:
    return subprocess.check_output(
        ["dpkg-deb", "--show", r"--showformat=${Package}\t${Version}\t${Architecture}", "--", str(path)],
        text=True,
    ).split("\t")


def verify_fields(path: Path, actual: list[str], expected: list[str]) -> None:
    if actual != expected:
        raise ValueError(f"{path}: expected package metadata {expected}, got {actual}")


def vpn_debs(pkg_dir: Path, pins: Pins) -> dict[str, list[tuple[Path, list[str]]]]:
    if not pkg_dir.is_dir():
        raise ValueError(f"package directory does not exist: {pkg_dir}")
    found: dict[str, list[tuple[Path, list[str]]]] = {name: [] for name in pins["packages"]}
    for path in sorted(pkg_dir.glob("*.deb")):
        fields = deb_fields(path)
        basename_pkg = path.name.partition("_")[0]
        for name in {fields[0], basename_pkg} & found.keys():
            found[name].append((path, fields))
    return found


def verify_staged(pkg_dir: Path, pins: Pins) -> None:
    found = vpn_debs(pkg_dir, pins)
    for name, pin in pins["packages"].items():
        if len(found[name]) != 1:
            raise ValueError(f"{name}: expected one staged .deb, found {len(found[name])} in {pkg_dir}")
        path, fields = found[name][0]
        expected = [name, pin["version"], pins["architecture"]]
        verify_fields(path, fields, expected)
        if path.name != "_".join(expected) + ".deb":
            raise ValueError(f"{path}: noncanonical Debian package filename")
        verify_artifact(path, pin)


def fetch(cache: Path, basename: str, pin: Artifact, fields: list[str] | None = None) -> Path:
    entry = cache / pin["sha256"]
    entry.mkdir(parents=True, exist_ok=True)
    path = entry / basename
    with tempfile.TemporaryDirectory(dir=entry) as tmp:
        artifact = path
        if not (path.exists() or path.is_symlink()):
            artifact = Path(tmp) / basename
            subprocess.run(
                ["curl", "--proto", "=https", "--proto-redir", "=https", "--tlsv1.2",
                 "--fail", "--silent", "--show-error", "--location", "--retry", "3",
                 "--connect-timeout", "15", "--max-time", "300",
                 "--output", str(artifact), "--", pin["url"]],
                check=True,
            )
        verify_artifact(artifact, pin)
        if fields is not None:
            verify_fields(artifact, deb_fields(artifact), fields)
        if artifact != path:
            artifact.replace(path)
    return path


def stage(pkg_dir: Path, includes: Path, cache: Path, pins: Pins) -> None:
    for name, candidates in vpn_debs(pkg_dir, pins).items():
        if candidates:
            raise ValueError(f"{name}: competing staged VPN package(s): "
                             + ", ".join(str(path) for path, _ in candidates))

    for name, pin in pins["packages"].items():
        fields = [name, pin["version"], pins["architecture"]]
        filename = "_".join(fields) + ".deb"
        shutil.copyfile(fetch(cache, filename, pin, fields), pkg_dir / filename)
        if notice := pin.get("notice"):
            dest = includes / notice["path"]
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(fetch(cache, f"{name}-copyright", notice), dest)
        print(f"### Staged verified stock VPN package: {filename}")
    keep = includes / STRIP_KEEP_LIST
    keep.parent.mkdir(parents=True, exist_ok=True)
    keep.write_text("".join(f"{name}\n" for name in pins["packages"]), encoding="utf-8")


def payload_hashes(pin: Package) -> dict[str, str]:
    hashes = pin["files"].copy()
    if notice := pin.get("notice"):
        hashes[notice["path"]] = notice["sha256"]
    return hashes


def iso_targets(pins: Pins) -> set[str]:
    return {
        path for pin in pins["packages"].values()
        for path in (*payload_hashes(pin), *(f"{UNIT_DIR}/{unit}" for unit in pin["units"]))
    }


def verify_installed(
    status: str, paths: set[str], root: Path, pins: Pins
) -> tuple[dict[str, object], list[str]]:
    stanzas: dict[str, list[dict[str, str]]] = {name: [] for name in pins["packages"]}
    for stanza in status.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in stanza.splitlines()
                      if line and not line[0].isspace() and ": " in line)
        name = fields.get("Package")
        if name is not None and name in stanzas:
            stanzas[name].append(fields)

    inventory: dict[str, object] = {}
    errors: list[str] = []
    for name, pin in pins["packages"].items():
        records = stanzas[name]
        record = records[0] if len(records) == 1 else {}
        if len(records) != 1:
            errors.append(f"{name}: expected one dpkg stanza, found {len(records)}")
        else:
            for field, expected in (("Version", pin["version"]), ("Architecture", pins["architecture"]),
                                    ("Status", "install ok installed")):
                if record.get(field) != expected:
                    errors.append(f"{name}: expected {field} {expected}, got {record.get(field)!r}")

        file_hashes: dict[str, str | None] = {}
        for rel, expected_digest in payload_hashes(pin).items():
            path = root / rel
            digest = sha256(path) if path.is_file() and not path.is_symlink() else None
            file_hashes[rel] = digest
            if digest != expected_digest:
                errors.append(f"{name}: {rel} missing or differs from pinned payload")

        masked_units = []
        for unit in pin["units"]:
            if not any(f"{directory}/{unit}" in paths for directory in VENDOR_UNIT_DIRS):
                errors.append(f"{name}: missing vendor unit {unit}")
            mask = root / UNIT_DIR / unit
            if mask.is_symlink() and str(mask.readlink()) == "/dev/null":
                masked_units.append(unit)
            else:
                errors.append(f"{name}: {unit} is not masked to /dev/null")
        for rel in sorted(paths):
            directory, _, unit = rel.rpartition("/")
            if unit in pin["units"] and directory.endswith((".wants", ".requires", ".upholds")):
                if any(directory.startswith(f"{unit_dir}/") for unit_dir in UNIT_DIRS):
                    errors.append(f"{name}: unexpected boot dependency {rel}")

        inventory[name] = {
            "version": record.get("Version"),
            "architecture": record.get("Architecture"),
            "pinned_deb_sha256": pin["sha256"],
            "installed_file_sha256": file_hashes,
            "masked_units": masked_units,
        }
    return inventory, errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    stage_parser = sub.add_parser("stage")
    stage_parser.add_argument("packages", type=Path)
    stage_parser.add_argument("includes", type=Path)
    stage_parser.add_argument("cache", type=Path)
    sub.add_parser("check").add_argument("packages", type=Path)
    sub.add_parser("apt-specs").add_argument("packages", type=Path)
    args = parser.parse_args()
    try:
        pins = load_pins()
        if args.command == "stage":
            stage(args.packages, args.includes, args.cache, pins)
        elif args.command == "check":
            verify_staged(args.packages, pins)
            print("### Stock VPN package integrity gate PASSED")
        else:
            verify_staged(args.packages, pins)
            print(" ".join(f"{name}={pin['version']}" for name, pin in pins["packages"].items()))
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        print(f"::error::FATAL: stock VPN packages: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
