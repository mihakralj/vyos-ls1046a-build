# SPDX-License-Identifier: GPL-2.0-or-later
"""Tests for the dpkg-status to SPDX SBOM converter."""

import importlib.util
import json
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location("ci_dpkg_sbom", ROOT / "bin/ci-dpkg-sbom.py")
assert SPEC is not None and SPEC.loader is not None
sbom = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(sbom)

STATUS = """\
Package: zlib1g
Status: install ok installed
Architecture: arm64
Version: 1:1.2.13.dfsg-1
Maintainer: Mark Brown <broonie@debian.org>
Description: compression library
 multi-line description

Package: removed-pkg
Status: deinstall ok config-files
Architecture: arm64
Version: 1.0

Package: accel-ppp-ng
Status: install ok installed
Architecture: arm64
Version: 1.13.0
Maintainer: VyOS maintainers and contributors <maintainers@vyos.io>
Homepage: https://github.com/accel-ppp/accel-ppp
"""


def test_only_installed_packages_are_listed_and_sorted():
    names = [fields["Package"] for fields in sbom.parse_status(STATUS)]
    assert names == ["accel-ppp-ng", "zlib1g"]


def test_document_links_every_package_with_purl(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    status = tmp_path / "x.dpkg-status"
    status.write_text(STATUS, encoding="utf-8")
    sidecar = tmp_path / "x.iso.sha256"
    sidecar.write_text("a" * 64 + "  x.iso\n", encoding="utf-8")
    out = tmp_path / "x.spdx.json"

    assert sbom.main([
        "--dpkg-status", str(status), "--name", "vyos-x", "--version", "x",
        "--namespace", "https://example.invalid/x", "--iso-sha256-file", str(sidecar),
        "--output", str(out),
    ]) == 0

    document = json.loads(out.read_text(encoding="utf-8"))
    packages = {p["SPDXID"]: p for p in document["packages"]}
    contained = {r["relatedSpdxElement"] for r in document["relationships"] if r["relationshipType"] == "CONTAINS"}
    assert contained == set(packages) - {"SPDXRef-Image"}
    assert packages["SPDXRef-Image"]["checksums"][0]["checksumValue"] == "a" * 64
    purls = {p["externalRefs"][0]["referenceLocator"] for p in packages.values() if "externalRefs" in p}
    assert "pkg:deb/debian/zlib1g@1%3A1.2.13.dfsg-1?arch=arm64" in purls


def test_rejects_status_without_installed_packages(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    status = tmp_path / "empty.dpkg-status"
    status.write_text("Package: gone\nStatus: deinstall ok config-files\nVersion: 1\n", encoding="utf-8")
    assert sbom.main([
        "--dpkg-status", str(status), "--name", "n", "--version", "v",
        "--namespace", "https://example.invalid/n", "--output", str(tmp_path / "o.json"),
    ]) == 1


def test_rejects_paths_outside_the_working_directory(tmp_path, monkeypatch):
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.chdir(work)
    (tmp_path / "outside.dpkg-status").write_text(STATUS, encoding="utf-8")
    (work / "x.dpkg-status").write_text(STATUS, encoding="utf-8")
    common = ["--name", "n", "--version", "v", "--namespace", "https://example.invalid/n"]
    assert sbom.main(["--dpkg-status", "../outside.dpkg-status", "--output", "o.json", *common]) == 2
    assert sbom.main(["--dpkg-status", "x.dpkg-status", "--output", "../o.json", *common]) == 2
    assert not (tmp_path / "o.json").exists()


def test_supplier_parses_maintainer_without_backtracking():
    assert sbom.supplier("VyOS Maintainers <maintainers@vyos.io>") == (
        "Organization: VyOS Maintainers (maintainers@vyos.io)"
    )
    assert sbom.supplier("  <root@example.org>  ") == "Organization: root@example.org (root@example.org)"
    assert sbom.supplier("Name <unterminated@example.org") == "Organization: Name <unterminated@example.org"
    assert sbom.supplier("   ") == "NOASSERTION"
    hostile = "<" * 50_000 + "x"
    assert sbom.supplier(hostile) == f"Organization: {hostile}"
