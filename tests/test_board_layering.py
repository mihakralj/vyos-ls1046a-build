"""Host tests for T-FR-P1 board-layer separation (boards/<id>/board.env)."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from _vpn_package_fixtures import write_vpn_rootfs

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_verifier():
    spec = importlib.util.spec_from_file_location(
        "ci_verify_iso_manifest",
        REPO_ROOT / "bin" / "ci-verify-iso-manifest.py",
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def test_ls1046a_board_env_matches_defaults():
    mod = _load_verifier()
    env = mod.load_board_env(REPO_ROOT, "ls1046a")
    assert env["BOARD_ID"] == "ls1046a"
    assert env["BOARD_ARCH"] == "arm64"
    assert env["BOOT_MODEL"] == "uboot-vyos-env"
    assert env["OFFLOAD_BACKEND"] == "fdo-dpaa1"
    assert tuple(env["REQUIRED_KMODS"].split()) == mod.REQUIRED_KMODS
    assert tuple(env["REQUIRED_INSTALLED_PREFIXES"].split()) == mod.REQUIRED_INSTALLED_PREFIXES
    assert tuple(env["REQUIRED_ROOTFS_FILES"].split()) == mod.REQUIRED_ROOTFS_FILES


@pytest.mark.host
def test_synthetic_second_board_overrides_manifest_requirements(tmp_path: Path, monkeypatch):
    mod = _load_verifier()
    if hasattr(mod, "staged_package_versions"):
        monkeypatch.setattr(mod, "staged_package_versions", lambda _d: {})
    if hasattr(mod, "read_feed_pins"):
        monkeypatch.setattr(mod, "read_feed_pins", lambda _w: {})
    if hasattr(mod, "ci_crypto_inventory"):
        monkeypatch.setattr(
            mod.ci_crypto_inventory,
            "build_crypto_inventory",
            lambda *_a, **_kw: ({}, []),
        )

    ws = tmp_path / "ws"
    (ws / "boards" / "bpi-r4").mkdir(parents=True)
    (ws / "versions.lock").write_text(': "${RELEASE_CHANNEL:=trixie}"\n', encoding="utf-8")
    (ws / "boards" / "bpi-r4" / "board.env").write_text(
        "\n".join(
            [
                "BOARD_ID=bpi-r4",
                "BOARD_ARCH=arm64",
                "BOOT_MODEL=uboot-extlinux",
                "OFFLOAD_BACKEND=mtk-ppe",
                'REQUIRED_INSTALLED_PREFIXES="linux-image-"',
                'REQUIRED_KMODS="mtk_eth_soc"',
                'REQUIRED_ROOTFS_FILES="usr/bin/jool"',
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    rootfs = tmp_path / "rootfs"
    (rootfs / "var/lib/dpkg").mkdir(parents=True)
    (rootfs / "lib/modules/7.4.0-vyos/kernel/drivers/net").mkdir(parents=True)
    (rootfs / "usr/bin").mkdir(parents=True)
    (rootfs / "usr/libexec/vyos/conf_mode").mkdir(parents=True)
    (rootfs / "lib/modules/7.4.0-vyos/kernel/drivers/net/mtk_eth_soc.ko").write_bytes(b"")
    (rootfs / "usr/bin/jool").write_bytes(b"")

    stanzas = []
    for pkg in mod.REQUIRED_INSTALLED_PACKAGES:
        if pkg == "vyos-http-api-tools":
            ver = "2.1.0+mcp"
        elif pkg in getattr(mod, "REQUIRED_PACKAGE_VERSION_PREFIXES", {}):
            ver = mod.REQUIRED_PACKAGE_VERSION_PREFIXES[pkg] + "1"
        else:
            ver = "1.0.0-1"
        stanzas.append(f"Package: {pkg}\nStatus: install ok installed\nVersion: {ver}\n")
    stanzas.append("Package: linux-image-7.4.0-vyos\nStatus: install ok installed\nVersion: 7.4.0-1\n")
    (rootfs / "var/lib/dpkg/status").write_text("\n".join(stanzas), encoding="utf-8")
    pins = mod.ci_vpn_packages.load_pins()
    write_vpn_rootfs(rootfs, pins)
    monkeypatch.setattr(mod.ci_vpn_packages, "load_pins", lambda: pins)

    out_dir = tmp_path / "out"
    rc = mod.main(
        [
            "--rootfs-dir",
            str(rootfs),
            "--out-dir",
            str(out_dir),
            "--prefix",
            "test-bpi",
            "--workspace",
            str(ws),
            "--board",
            "bpi-r4",
        ]
    )
    assert rc == 0
    manifest = json.loads((out_dir / "test-bpi.release-manifest.json").read_text(encoding="utf-8"))
    assert manifest["board_id"] == "bpi-r4"
    assert manifest["offload_backend"] == "mtk-ppe"
    assert manifest["audit"]["error_count"] == 0
