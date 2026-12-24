#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: 2026 Miha Kralj
"""Convert an ISO's dpkg status snapshot into an SPDX 2.3 JSON SBOM."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import quote

SPDX_ID_UNSAFE = re.compile(r"[^A-Za-z0-9.-]+")
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")


def parse_status(text: str) -> list[dict[str, str]]:
    """Return installed packages from dpkg status text, sorted by name and arch."""
    packages: dict[tuple[str, str], dict[str, str]] = {}
    for stanza in re.split(r"\n\s*\n", text):
        fields: dict[str, str] = {}
        last = None
        for line in stanza.splitlines():
            if line[:1] in (" ", "\t"):
                if last is not None:
                    fields[last] += "\n" + line.strip()
                continue
            key, sep, value = line.partition(":")
            if not sep:
                continue
            last = key.strip()
            fields[last] = value.strip()
        if not fields.get("Package") or not fields.get("Version"):
            continue
        if fields.get("Status", "").split()[-1:] != ["installed"]:
            continue
        packages[(fields["Package"], fields.get("Architecture", ""))] = fields
    return [packages[key] for key in sorted(packages)]


def spdx_id(prefix: str, *parts: str) -> str:
    return "SPDXRef-" + prefix + "-" + SPDX_ID_UNSAFE.sub("-", "-".join(parts)).strip("-")


def supplier(maintainer: str) -> str:
    text = maintainer.strip()
    if text.endswith(">"):
        name, bracket, email = text[:-1].rpartition("<")
        if bracket and email and ">" not in email:
            return f"Organization: {name.strip() or email} ({email})"
    return f"Organization: {maintainer}" if maintainer.strip() else "NOASSERTION"


def purl(fields: dict[str, str]) -> str:
    ref = f"pkg:deb/debian/{quote(fields['Package'], safe='.+-_')}@{quote(fields['Version'], safe='.+~-_')}"
    arch = fields.get("Architecture")
    return f"{ref}?arch={quote(arch, safe='')}" if arch else ref


def build_document(
    packages: list[dict[str, str]],
    name: str,
    version: str,
    namespace: str,
    created: str,
    iso_sha256: str | None,
) -> dict:
    root_id = "SPDXRef-Image"
    root = {
        "SPDXID": root_id,
        "name": name,
        "versionInfo": version,
        "supplier": "Organization: VyOS Frontier",
        "downloadLocation": "NOASSERTION",
        "filesAnalyzed": False,
        "licenseConcluded": "NOASSERTION",
        "licenseDeclared": "NOASSERTION",
        "copyrightText": "NOASSERTION",
        "primaryPackagePurpose": "OPERATING-SYSTEM",
    }
    if iso_sha256:
        root["checksums"] = [{"algorithm": "SHA256", "checksumValue": iso_sha256}]
    spdx_packages = [root]
    relationships = [
        {"spdxElementId": "SPDXRef-DOCUMENT", "relationshipType": "DESCRIBES", "relatedSpdxElement": root_id}
    ]
    for fields in packages:
        element = spdx_id("Package", fields["Package"], fields.get("Architecture", ""))
        package = {
            "SPDXID": element,
            "name": fields["Package"],
            "versionInfo": fields["Version"],
            "supplier": supplier(fields.get("Maintainer", "")),
            "downloadLocation": "NOASSERTION",
            "filesAnalyzed": False,
            "licenseConcluded": "NOASSERTION",
            "licenseDeclared": "NOASSERTION",
            "copyrightText": "NOASSERTION",
            "externalRefs": [
                {"referenceCategory": "PACKAGE-MANAGER", "referenceType": "purl", "referenceLocator": purl(fields)}
            ],
        }
        if fields.get("Homepage"):
            package["homepage"] = fields["Homepage"]
        spdx_packages.append(package)
        relationships.append(
            {"spdxElementId": root_id, "relationshipType": "CONTAINS", "relatedSpdxElement": element}
        )
    return {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "SPDXID": "SPDXRef-DOCUMENT",
        "name": f"{name}-{version}",
        "documentNamespace": namespace,
        "creationInfo": {"created": created, "creators": ["Tool: vyos-frontier-ci-dpkg-sbom"]},
        "packages": spdx_packages,
        "relationships": relationships,
    }


def creation_time() -> str:
    epoch = os.environ.get("SOURCE_DATE_EPOCH")
    moment = dt.datetime.fromtimestamp(int(epoch), dt.UTC) if epoch else dt.datetime.now(dt.UTC)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def read_sha256(path: Path) -> str:
    words = path.read_text(encoding="utf-8").split()
    digest = words[0].lower() if words else ""
    if not SHA256_RE.fullmatch(digest):
        raise ValueError(f"{path}: not a SHA-256 sidecar")
    return digest


def workdir_path(raw: Path, *, existing: bool) -> Path:
    """Resolve a CLI path and require it to stay inside the working directory."""
    root = Path.cwd().resolve()
    path = (root / raw).resolve(strict=existing)
    if not path.is_relative_to(root) or (existing and not path.is_file()):
        raise ValueError(f"{raw} must be a regular file inside {root}")
    return path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dpkg-status", type=Path, required=True)
    parser.add_argument("--name", required=True, help="Image name, e.g. vyos-2026.12.19-0114-rolling-arm64")
    parser.add_argument("--version", required=True)
    parser.add_argument("--namespace", required=True, help="Unique SPDX document namespace URI")
    parser.add_argument("--iso-sha256-file", type=Path, help="Optional sha256sum sidecar of the ISO")
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args(argv)

    try:
        status_path = workdir_path(args.dpkg_status, existing=True)
        sha256_path = workdir_path(args.iso_sha256_file, existing=True) if args.iso_sha256_file else None
        output_path = workdir_path(args.output, existing=False)
    except (OSError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2
    packages = parse_status(status_path.read_text(encoding="utf-8"))
    if not packages:
        print(f"ERROR: no installed packages in {status_path}", file=sys.stderr)
        return 1
    digest = read_sha256(sha256_path) if sha256_path else None
    document = build_document(packages, args.name, args.version, args.namespace, creation_time(), digest)
    output_path.write_text(json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    print(f"### SBOM: {len(packages)} packages -> {output_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
