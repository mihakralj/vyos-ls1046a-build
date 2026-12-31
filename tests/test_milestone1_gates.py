"""Host regression tests for Milestone 1 release-contract gates.

Covers:
  - T-OA-A3: NetFlow software flow-accounting offload-bypass warning
  - T-OA-A4 / T-OA-B2: Static handler-to-backend audit & post-ISO manifest gate
  - T-OA-B1: Required-package gate (positive + per-package negative tests)
  - T-OA-B3: Isolated netns nose2 vyos-1x unit-test restoration
  - T-OA-B4: Per-build upstream resolution and release provenance
  - T-OA-B6 / T-OA-A5: Exact-ISO qualification record validation
  - T-OA-B7: README minisign public key & fingerprint match data/vyos-ls1046a.minisign.pub
"""

from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import yaml
from _vpn_package_fixtures import required_gate_with_vpn_fixtures, write_vpn_rootfs

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_module(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod
    spec.loader.exec_module(mod)
    return mod


# ── T-OA-A3: NetFlow offload bypass commit-time warning ──────────────────────

def _load_guard_module():
    # Minimal stub for `vyos.ConfigError` so the module loads without full VyOS install.
    import types
    if "vyos" not in sys.modules:
        vyos_mod = types.ModuleType("vyos")
        vyos_mod.ConfigError = type("ConfigError", (Exception,), {})
        sys.modules["vyos"] = vyos_mod
    return _load_module(
        "fdo_inspection_guard_m1",
        REPO_ROOT / "data/vyos-1x-files/python/vyos/fdo_inspection_guard.py",
    )


def test_netflow_warning_fires_on_offloaded_port_and_vlan():
    guard = _load_guard_module()
    eth = {"eth3": {"offload": {"ipv4": {}, "ipv6": {}}}}
    flow = {"netflow": {"interface": ["eth3.10"]}}
    msg = guard.format_netflow_offload_warning(flow, ethernet=eth)
    assert msg is not None
    assert "eth3.10 <-> eth3" in msg
    assert "fdo-ipfix-exporter" in msg


def test_netflow_warning_fires_on_bridge_member_and_stays_silent_when_clean():
    guard = _load_guard_module()
    eth = {"eth4": {"offload": {"ipv4": {}}}}
    bridges = {"br0": {"member": {"interface": {"eth4": {}}}}}
    assert guard.format_netflow_offload_warning(
        {"netflow": {"interface": ["br0"]}}, ethernet=eth, bridges=bridges
    ) is not None
    assert guard.format_netflow_offload_warning(
        {"netflow": {"interface": ["eth1"]}}, ethernet=eth, bridges=bridges
    ) is None


@pytest.mark.parametrize("ifname", ["br0", "br0.10", "br0.10.20", "bond1.5", "pppoe0", "pppoe1", "peth0"])
def test_guards_see_through_stacked_interfaces(ifname):
    guard = _load_guard_module()
    topology = {
        "br0": {"member": {"interface": {"eth3": {}}}},
        "bond1": {"member": {"interface": ["eth3"]}},
        "pppoe0": {"source_interface": "eth3.35"},
        "pppoe1": {"source_interface": "br0.7"},
        "peth0": {"source_interface": "eth3"},
        "loop0": {"source_interface": "loop0"},
    }
    eth = {"eth3": {"offload": {"ipv4": {}}}}
    assert "eth3" in guard.resolve_base_ifaces(ifname, topology)
    with pytest.raises(guard.ConfigError):
        guard.verify_suricata_offload_guard({"interface": [ifname]}, ethernet=eth, bridges=topology)
    firewall = {"ipv4": {"forward": {"filter": {"rule": {"10": {
        "action": "queue", "inbound_interface": {"name": ifname}}}}}}}
    with pytest.raises(guard.ConfigError):
        guard.verify_queue_offload_guard(firewall, ethernet=eth, bridges=topology)
    assert guard.resolve_base_ifaces("loop0", topology) == {"loop0"}
    assert guard.resolve_base_ifaces("br1.10", topology) == {"br1.10", "br1"}


def test_ethernet_checks_the_queue_guard_before_arming():
    patch = (REPO_ROOT / "data/vyos-1x-091-offload-guard-lower-interfaces.patch").read_text()
    ethernet = patch.split("+++ b/src/conf_mode/interfaces_ethernet.py")[1].split("diff --git")[0]
    assert "+            verify_queue_offload_guard(" in ethernet


# ── T-OA-A4 & T-OA-B2: Post-ISO manifest & handler-to-backend auditor ────────

STAGED_VERSIONS = {
    "vyatta-cfg": "0.103.0+vyos1",
    "libvyatta-cfg1": "0.103.0+vyos1",
    "strongswan": "6.2.0-2+vyos0",
    "strongswan-swanctl": "6.2.0-2+vyos0",
    "charon-systemd": "6.2.0-2+vyos0",
    "libstrongswan": "6.2.0-2+vyos0",
    "python3-vici": "6.2.0-2+vyos0",
    "openssh-client": "1:10.6p2-1+vyos0",
    "openssh-server": "1:10.6p2-1+vyos0",
    "openssh-sftp-server": "1:10.6p2-1+vyos0",
    "wireguard-tools": "1.0.20260223-2+vyos0",
    "vyos-http-api-tools": "2.9+mcp1",
    "libbpf1": "1:1.8.0-1",
    "libxdp1": "1.6.3-1",
    "iproute2": "7.3.0-1",
    "squid": "7.8-1",
    "squid-common": "7.8-1",
    "haproxy": "3.4.9-1",
}

FEED_VERSIONS = {
    "vpp": "25.10.0-81~vyos20261212015742.5d0538fb9",
    "frr": "10.7.1-0",
    "nftables": "1.0.9-1",
    "libnftnl11": "1.2.6-2",
    "conntrack": "1:1.4.8-2+b1",
    "ethtool": "1:6.10-1",
}


@pytest.fixture
def iso_manifest_module(monkeypatch):
    mod = _load_module("ci_verify_iso_manifest", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    monkeypatch.setattr(mod, "staged_package_versions", lambda _: STAGED_VERSIONS)
    monkeypatch.setenv("FEED_PACKAGE_PINS", " ".join(
        f"{package}={version}" for package, version in FEED_VERSIONS.items()
    ))
    return mod


@pytest.mark.host
def test_manifest_git_workspace_is_not_a_command_argument(iso_manifest_module, tmp_path, monkeypatch):
    workspace = tmp_path / "build workspace"
    workspace.mkdir()
    subprocess.run(["git", "init", "--quiet"], cwd=workspace, check=True)
    run = subprocess.run

    def run_git(argv, *, cwd, **kwargs):
        assert argv == ["git", "rev-parse", "--show-toplevel"]
        return run(argv, cwd=cwd, **kwargs)

    monkeypatch.setattr(iso_manifest_module.subprocess, "run", run_git)
    assert iso_manifest_module._git_cmd(workspace, "rev-parse", "--show-toplevel") == str(workspace)


def _make_complete_rootfs(root: Path, kver: str = "7.4.0-rc6-1-vyos") -> None:
    (root / "var/lib/dpkg").mkdir(parents=True)
    pkgs = [
        ("vyos-1x", "1.5-rolling"),
        (f"linux-image-{kver}", "7.4.0-rc6-1+b1"),
        (f"vyos-fdo-modules-{kver}", "2.1.0"),
        ("accel-ppp-ng", "1.12.0"),
        ("jool", "4.1.15-1vyos"),
        ("nat-rtsp", "0.0+5aeee02-vyos"),
        ("vyos-ipt-netflow", "2.6+6135551-vyos"),
        *STAGED_VERSIONS.items(),
        *FEED_VERSIONS.items(),
        ("suricata", "7.0.10-1"),
        ("openssl", "3.5.9-1"),
        *((p, "1") for p in ("e2fsprogs", "util-linux-extra", "wtmpdb", "libpam-wtmpdb",
                             "lastlog2", "libpam-lastlog2", "openssl-provider-fips")),
    ]
    stanzas = [
        f"Package: {p}\nStatus: install ok installed\nVersion: {v}\n"
        for p, v in pkgs
    ]
    (root / "var/lib/dpkg/status").write_text("\n".join(stanzas), encoding="utf-8")

    mod_dir = root / f"lib/modules/{kver}/extra"
    mod_dir.mkdir(parents=True)
    for ko in (
        "fdo.ko.xz",
        "jool.ko.xz",
        "jool_common.ko.xz",
        "jool_siit.ko.xz",
        "nf_conntrack_rtsp.ko.xz",
        "nf_nat_rtsp.ko.xz",
        "ipt_NETFLOW.ko.xz",
        "ipoe.ko.xz",
        "vlan_mon.ko.xz",
    ):
        (mod_dir / ko).write_bytes(b"fake-ko")
    (root / f"lib/modules/{kver}/modules.builtin").write_text(
        "kernel/net/ipv4/ip_tunnel.ko\n", encoding="utf-8"
    )

    for rel in (
        "usr/local/bin/fdo-ipfix-exporter",
        "usr/local/bin/fdo-check",
        "usr/local/bin/vyos-offload-fdo",
        "usr/share/ynl/specs/fdo.yaml",
        "etc/modules-load.d/fdo.conf",
        "usr/bin/jool",
        "usr/bin/jool_siit",
        "usr/bin/joold",
        "usr/lib/ipsec/plugins/libstrongswan-ml.so",
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("#!/bin/sh\n", encoding="utf-8")

    conf_mode = root / "usr/libexec/vyos/conf_mode"
    conf_mode.mkdir(parents=True)
    (conf_mode / "nat64.py").write_text(
        "from vyos.utils.kernel import check_kmod\ndef verify(): check_kmod(['jool'])\n",
        encoding="utf-8",
    )
    (conf_mode / "intel_qat.py").write_text(
        "from vyos.utils.kernel import check_kmod\ndef verify(): check_kmod(['qat_4xxx'])\n",
        encoding="utf-8",
    )


@pytest.fixture
def complete_rootfs(tmp_path, iso_manifest_module, monkeypatch):
    root = tmp_path / "rootfs"
    _make_complete_rootfs(root)
    vpn = iso_manifest_module.ci_vpn_packages
    pins = vpn.load_pins()
    write_vpn_rootfs(root, pins)
    monkeypatch.setattr(vpn, "load_pins", lambda: pins)
    return root


def test_iso_manifest_gate_rejects_unreviewed_feed_version(tmp_path, iso_manifest_module, complete_rootfs):
    mod = iso_manifest_module
    rootfs = complete_rootfs
    out = tmp_path / "out"
    status_p = rootfs / "var/lib/dpkg/status"
    status_p.write_text(status_p.read_text().replace(FEED_VERSIONS["vpp"], "25.10.0-99"))
    assert mod.main(["--rootfs-dir", str(rootfs), "--out-dir", str(out),
                     "--prefix", "vyos-new-feed", "--workspace", str(REPO_ROOT)]) == 1
    manifest = json.loads((out / "vyos-new-feed.release-manifest.json").read_text())
    assert manifest["installed_packages"]["vpp"] == "25.10.0-99"
    assert manifest["installed_packages"]["ethtool"] == FEED_VERSIONS["ethtool"]

    status_p.write_text(status_p.read_text().replace(
        f"Package: ethtool\nStatus: install ok installed\nVersion: {FEED_VERSIONS['ethtool']}\n", ""
    ))
    assert mod.main(["--rootfs-dir", str(rootfs), "--out-dir", str(out),
                     "--prefix", "vyos-missing-feed", "--workspace", str(REPO_ROOT)]) == 1
    manifest = json.loads((out / "vyos-missing-feed.release-manifest.json").read_text())
    assert any("ethtool" in error for error in manifest["audit"]["errors"])


@pytest.mark.host
def test_iso_manifest_gate_passes_complete_rootfs(tmp_path, iso_manifest_module, complete_rootfs, monkeypatch):
    mod = iso_manifest_module
    rootfs = complete_rootfs
    out = tmp_path / "out"
    monkeypatch.setenv("GITHUB_REF_NAME", "trixie")

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-test-arm64",
        "--workspace", str(REPO_ROOT),
        "--build-version", "2026.12.20-2202-trixie",
        "--kunit", "true",
        "--kasan", "false",
    ])
    assert rc == 0
    manifest = json.loads((out / "vyos-test-arm64.release-manifest.json").read_text())
    assert manifest["kernel_release"] == "7.4.0-rc6-1-vyos"
    assert manifest["audit"]["error_count"] == 0
    assert manifest["key_packages"]["headscale"]
    assert manifest["vpn_packages"]["tailscale"]["architecture"] == "arm64"
    assert manifest["audit"]["feed_package_candidates"] == FEED_VERSIONS
    assert manifest["source_branch"] == "trixie"
    assert manifest["build_profile"] == {"kunit": True, "kasan": False}
    # T-FR-C1/C6: every Frontier userland layer is recorded, even when absent
    for layer in ("openssh-server", "wireguard-tools", "nftables", "iproute2", "libbpf1", "libxdp1"):
        assert layer in manifest["key_packages"]
    assert "jool" in manifest["audit"]["handler_kmods_verified"]
    assert "qat_4xxx" in manifest["audit"]["handler_kmods_excluded"]
    assert (out / "vyos-test-arm64.packages.txt").is_file()
    assert (out / "vyos-test-arm64.modules.txt").is_file()
    assert (out / "vyos-test-arm64.dpkg-status").is_file()


@pytest.mark.host
def test_iso_manifest_gate_rejects_missing_vpn_package(tmp_path, iso_manifest_module, complete_rootfs, capsys):
    status = complete_rootfs / "var/lib/dpkg/status"
    status.write_text("\n\n".join(
        stanza for stanza in status.read_text().split("\n\n")
        if not stanza.startswith("Package: headscale\n")
    ))
    assert iso_manifest_module.main([
        "--rootfs-dir", str(complete_rootfs), "--out-dir", str(tmp_path / "out"),
        "--prefix", "no-headscale", "--workspace", str(REPO_ROOT),
    ]) == 1
    assert "headscale: expected one dpkg stanza, found 0" in capsys.readouterr().err


@pytest.mark.host
@pytest.mark.skipif(not all(shutil.which(tool) for tool in ("mksquashfs", "xorriso", "unsquashfs")),
                    reason="ISO and squashfs tools are required")
def test_iso_manifest_extracts_vpn_payload_and_masks(tmp_path, iso_manifest_module, complete_rootfs):
    live = tmp_path / "iso-root/live"
    live.mkdir(parents=True)
    subprocess.run(["mksquashfs", str(complete_rootfs), str(live / "filesystem.squashfs"),
                    "-noappend", "-processors", "1"], check=True, capture_output=True)
    iso = tmp_path / "test.iso"
    subprocess.run(["xorriso", "-as", "mkisofs", "-o", str(iso), str(live.parent)],
                   check=True, capture_output=True)
    out = tmp_path / "out"
    assert iso_manifest_module.main(["--iso", str(iso), "--out-dir", str(out), "--prefix", "vpn-iso",
                                    "--workspace", str(REPO_ROOT)]) == 0
    manifest = json.loads((out / "vpn-iso.release-manifest.json").read_text())
    assert manifest["vpn_packages"]["headscale"]["masked_units"] == ["headscale.service"]


def test_iso_manifest_records_and_verifies_locally_built_vpp(
    tmp_path, iso_manifest_module, complete_rootfs, monkeypatch
):
    mod = iso_manifest_module
    rootfs = complete_rootfs
    out = tmp_path / "out"
    status = rootfs / "var/lib/dpkg/status"
    status.write_text(status.read_text().replace(FEED_VERSIONS["vpp"], "26.10") +
                      "\nPackage: libvppinfra\nStatus: install ok installed\nVersion: 26.10\n"
                      "\nPackage: vpp-plugin-core\nStatus: install ok installed\nVersion: 26.10\n")
    monkeypatch.setenv("BUILD_VPP_2610", "1")
    monkeypatch.setenv("VPP_COMMIT", "a" * 40)
    monkeypatch.setattr(mod, "staged_package_versions", lambda _: {
        **STAGED_VERSIONS, "vpp": "26.10", "libvppinfra": "26.10", "vpp-plugin-core": "26.10",
    })
    args = ["--rootfs-dir", str(rootfs), "--out-dir", str(out),
            "--prefix", "vpp-local", "--workspace", str(REPO_ROOT)]
    assert mod.main(args) == 0
    manifest = json.loads((out / "vpp-local.release-manifest.json").read_text())
    assert manifest["revisions"]["package_source_commits"]["vpp"] == "a" * 40
    assert manifest["installed_packages"]["vpp"] == "26.10"

    content = status.read_text()
    plugin = "\nPackage: vpp-plugin-core\nStatus: install ok installed\nVersion: 26.10\n"
    status.write_text(content.replace(plugin, ""))
    assert mod.main(args) == 1
    manifest = json.loads((out / "vpp-local.release-manifest.json").read_text())
    assert any("vpp-plugin-core" in error for error in manifest["audit"]["errors"])

    status.write_text(content)
    status.write_text(status.read_text().replace("Version: 26.10\n", "Version: 25.10\n"))
    assert mod.main(args) == 1
    manifest = json.loads((out / "vpp-local.release-manifest.json").read_text())
    assert any("staged package 'vpp'" in error for error in manifest["audit"]["errors"])


def test_iso_manifest_gate_fails_on_missing_handler_kmod_or_package(tmp_path, iso_manifest_module, complete_rootfs):
    mod = iso_manifest_module
    rootfs = complete_rootfs
    out = tmp_path / "out"

    # Deliberately add a handler requiring an unshipped kmod and drop jool.ko
    (rootfs / "usr/libexec/vyos/conf_mode/custom_feat.py").write_text(
        "from vyos.utils.kernel import verify_kmod\n"
        "KMODS = ['missing_backend_mod']\n"
        "verify_kmod(KMODS)\n",
        encoding="utf-8",
    )
    (rootfs / "lib/modules/7.4.0-rc6-1-vyos/extra/jool.ko.xz").unlink()

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-incomplete",
        "--workspace", str(REPO_ROOT),
    ])
    assert rc == 1
    manifest = json.loads((out / "vyos-incomplete.release-manifest.json").read_text())
    errs = "\n".join(manifest["audit"]["errors"])
    assert "missing_backend_mod" in errs
    assert "jool" in errs


def test_iso_manifest_gate_rejects_legacy_ask_artifacts(tmp_path, iso_manifest_module, complete_rootfs):
    mod = iso_manifest_module
    rootfs = complete_rootfs
    out = tmp_path / "out"

    status_p = rootfs / "var/lib/dpkg/status"
    status_p.write_text(
        status_p.read_text() + "\nPackage: ask-modules-7.4.0-rc6-1-vyos\nStatus: install ok installed\nVersion: 2.0.0\n",
        encoding="utf-8",
    )
    (rootfs / "lib/modules/7.4.0-rc6-1-vyos/extra/ask.ko").write_bytes(b"stale-ko")
    ynl_p = rootfs / "usr/share/ynl/specs/ask.yaml"
    ynl_p.parent.mkdir(parents=True, exist_ok=True)
    ynl_p.write_text("name: ask\n")
    conf_p = rootfs / "etc/modules-load.d/ask.conf"
    conf_p.parent.mkdir(parents=True, exist_ok=True)
    conf_p.write_text("ask\n", encoding="utf-8")

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-legacy-ask",
        "--workspace", str(REPO_ROOT),
    ])
    assert rc == 1
    manifest = json.loads((out / "vyos-legacy-ask.release-manifest.json").read_text())
    errs = "\n".join(manifest["audit"]["errors"])
    assert "ask-modules-" in errs
    assert "ask.ko" in errs
    assert "usr/share/ynl/specs/ask.yaml" in errs
    assert "etc/modules-load.d/ask.conf" in errs


def test_iso_manifest_gate_rejects_downgraded_strongswan_607(tmp_path, iso_manifest_module, complete_rootfs):
    mod = iso_manifest_module
    rootfs = complete_rootfs
    out = tmp_path / "out"

    status_p = rootfs / "var/lib/dpkg/status"
    status_p.write_text(status_p.read_text().replace(STAGED_VERSIONS["strongswan"], "6.0.7-1+vyos0"))

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-old-ss",
        "--workspace", str(REPO_ROOT),
    ])
    assert rc == 1
    manifest = json.loads((out / "vyos-old-ss.release-manifest.json").read_text())
    errs = "\n".join(manifest["audit"]["errors"])
    assert "VERSION MISMATCH for staged package 'strongswan'" in errs
    assert "6.0.7-1+vyos0" in errs


def test_iso_manifest_gate_rejects_http_api_tools_without_mcp(tmp_path, iso_manifest_module, complete_rootfs):
    mod = iso_manifest_module
    rootfs = complete_rootfs
    out = tmp_path / "out"

    status_p = rootfs / "var/lib/dpkg/status"
    status_p.write_text(status_p.read_text().replace("2.9+mcp1", "2.9"))

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-no-mcp",
        "--workspace", str(REPO_ROOT),
    ])
    assert rc == 1
    manifest = json.loads((out / "vyos-no-mcp.release-manifest.json").read_text())
    errs = "\n".join(manifest["audit"]["errors"])
    assert "STOCK package 'vyos-http-api-tools'" in errs and "+mcp" in errs


def test_iso_manifest_gate_rejects_bookworm_openssh_92(tmp_path, iso_manifest_module, complete_rootfs):
    mod = iso_manifest_module
    rootfs = complete_rootfs
    out = tmp_path / "out"

    status_p = rootfs / "var/lib/dpkg/status"
    status_p.write_text(status_p.read_text().replace(STAGED_VERSIONS["openssh-server"], "1:9.2p1-2+deb12u10"))

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-old-ssh",
        "--workspace", str(REPO_ROOT),
    ])
    assert rc == 1
    manifest = json.loads((out / "vyos-old-ssh.release-manifest.json").read_text())
    errs = "\n".join(manifest["audit"]["errors"])
    assert "VERSION MISMATCH for staged package 'openssh-server'" in errs


def test_openssh_pq_kex_patch_present():
    patch = (REPO_ROOT / "data/vyos-1x-066-ssh-pq-kex.patch").read_text(encoding="utf-8")
    assert "mlkem768x25519-sha256" in patch
    assert "sntrup761x25519-sha512@openssh.com" in patch


def test_ipsec_hybrid_mlkem_patch_present():
    patch = (REPO_ROOT / "data/vyos-1x-067-ipsec-hybrid-mlkem.patch").read_text(encoding="utf-8")
    assert "additional-key-exchange" in patch
    assert "'-ke1_'" in patch


# ── T-OA-B1: Required-package gate negative tests ────────────────────────────

def _build_dummy_deb(dest: Path, pkg: str, ver: str = "1.0-1") -> Path:
    stage = dest.parent / f".stage-{pkg}"
    (stage / "DEBIAN").mkdir(parents=True, exist_ok=True)
    (stage / "DEBIAN/control").write_text(
        f"Package: {pkg}\nVersion: {ver}\nArchitecture: arm64\n"
        f"Maintainer: test <test@local>\nDescription: test\n",
        encoding="utf-8",
    )
    subprocess.run(
        ["dpkg-deb", "--root-owner-group", "--build", str(stage), str(dest)],
        check=True,
        capture_output=True,
    )
    return dest


@pytest.mark.host
def test_required_package_gate_passes_and_rejects_any_missing_artifact(tmp_path):
    pkg_dir = tmp_path / "packages"
    pkg_dir.mkdir()
    script = required_gate_with_vpn_fixtures(tmp_path, pkg_dir)
    required = {
        "linux-image": "linux-image-7.4.0-rc6-1-vyos_7.4.0-rc6-1_arm64.deb",
        "vyos-fdo-modules": "vyos-fdo-modules-7.4.0-rc6-1-vyos_2.1.0_arm64.deb",
        "accel-ppp-ng": "accel-ppp-ng_1.12.0_arm64.deb",
        "jool": "jool_4.1.15-1vyos_arm64.deb",
        "nat-rtsp": "nat-rtsp_0.0+5aeee02-vyos_arm64.deb",
        "vyos-ipt-netflow": "vyos-ipt-netflow_2.6+6135551-vyos_arm64.deb",
        "vyos-1x": "vyos-1x_1.5_arm64.deb",
        "vyatta-cfg": "vyatta-cfg_0.103.0+vyos1_arm64.deb",
        "libvyatta-cfg1": "libvyatta-cfg1_0.103.0+vyos1_arm64.deb",
        "strongswan": "strongswan_6.2.0-2+vyos0_all.deb",
        "strongswan-swanctl": "strongswan-swanctl_6.2.0-2+vyos0_arm64.deb",
        "charon-systemd": "charon-systemd_6.2.0-2+vyos0_arm64.deb",
        "libstrongswan": "libstrongswan_6.2.0-2+vyos0_arm64.deb",
        "python3-vici": "python3-vici_6.2.0-2+vyos0_all.deb",
        "openssh-common": "openssh-common_10.6p2-1+vyos0_arm64.deb",
        "openssh-client": "openssh-client_10.6p2-1+vyos0_arm64.deb",
        "openssh-server": "openssh-server_10.6p2-1+vyos0_arm64.deb",
        "openssh-sftp-server": "openssh-sftp-server_10.6p2-1+vyos0_arm64.deb",
        "wireguard-tools": "wireguard-tools_1.0.20260223-2+vyos0_arm64.deb",
        "vyos-http-api-tools": "vyos-http-api-tools_2.9+mcp1_arm64.deb",
        "libbpf1": "libbpf1_1.8.0-1_arm64.deb",
        "libxdp1": "libxdp1_1.6.3-1_arm64.deb",
        "iproute2": "iproute2_7.3.0-1_arm64.deb",
        "squid": "squid_7.8-1_arm64.deb",
        "squid-common": "squid-common_7.8-1_all.deb",
        "haproxy": "haproxy_3.4.9-1_arm64.deb",
    }
    for label, fname in required.items():
        _build_dummy_deb(pkg_dir / fname, label)

    ok = subprocess.run(["bash", str(script), str(pkg_dir)], capture_output=True, text=True, check=False)
    assert ok.returncode == 0, ok.stdout + ok.stderr

    # Negative test: removing ANY single required artifact fails and names it
    for label, fname in required.items():
        target = pkg_dir / fname
        backup = tmp_path / f"bak-{fname}"
        target.rename(backup)
        try:
            bad = subprocess.run(["bash", str(script), str(pkg_dir)], capture_output=True, text=True, check=False)
            assert bad.returncode != 0, f"Gate unexpectedly passed without {label}"
            assert label in (bad.stdout + bad.stderr), f"Gate error did not name {label}"
        finally:
            backup.rename(target)



# ── T-OA-B3 & T-OA-B4: vyos-1x test restoration & input pinning ──────────────

def test_vyos1x_setup_restores_isolated_nose2_and_keeps_completeness_deps():
    text = (REPO_ROOT / "bin/ci-setup-vyos1x.sh").read_text(encoding="utf-8")
    assert "unshare --net" in text
    assert "python3 -m nose2 -v" in text
    assert "sed -i '/accel-ppp-ng/d' debian/control" not in text
    for kept in ("nat64", "system conntrack modules rtsp", "ipt-netflow"):
        assert f"'{kept}'" not in text and f" {kept} " not in text


@pytest.mark.host
@pytest.mark.parametrize("broken_patch", [False, True])
def test_vyos1x_hook_patches_files_before_packaging_adjustments(tmp_path, broken_patch):
    source = (REPO_ROOT / "bin/ci-setup-vyos1x.sh").read_text(encoding="utf-8")
    hook = re.search(r"^pre_build_hook = '''\n(.*?)\n'''$", source, re.MULTILINE | re.DOTALL)
    assert hook
    # Do not remove the runner's shared cache when executing the hook in a test.
    script = "\n".join(line for line in hook[1].splitlines()
                       if not line.lstrip().startswith("rm -f /tmp/xml_cache.json "))
    upstream = tmp_path / "vyos-1x"
    (upstream / "data").mkdir(parents=True)
    (upstream / "debian").mkdir()
    staging = tmp_path / "ls1046a-patches"
    staging.mkdir()
    (staging / "reftree.cache").touch()

    makefile = upstream / "Makefile"
    control = upstream / "debian/control"
    original_makefile = "all: clean copyright\n\ntest:\n\tPYTHONPATH=python/ python3 -m nose2 -v\n"
    original_control = 'Depends:\n pdns-recursor,\n# For "qat"\n vyos-qat,\n# End "qat"\n jool\n'
    makefile.write_text(original_makefile, encoding="utf-8")
    control.write_text(original_control, encoding="utf-8")
    subprocess.run(["git", "init", "-q"], cwd=upstream, check=True)
    subprocess.run(["git", "add", "Makefile", "debian/control"], cwd=upstream, check=True)

    extra_test = "\tPYTHONPATH=python/ python3 -m unittest discover\n"
    makefile.write_text(original_makefile + extra_test, encoding="utf-8")
    control.write_text(
        original_control.replace(" pdns-recursor,\n", " pdns-recursor,\n python3-dnspython,\n"),
        encoding="utf-8",
    )
    patch = subprocess.check_output(["git", "diff", "--binary"], cwd=upstream)
    (staging / "vyos-1x-079-test.patch").write_bytes(patch)
    makefile.write_text(original_makefile, encoding="utf-8")
    control.write_text(original_control, encoding="utf-8")

    if broken_patch:
        (staging / "vyos-1x-010-broken.patch").write_text("not a patch\n", encoding="utf-8")
    result = subprocess.run(["bash", "-c", script], cwd=upstream, capture_output=True, text=True, check=False)
    if broken_patch:
        assert result.returncode != 0
        assert "::error::vyos-1x-010-broken.patch" in result.stderr
        assert "vyos-1x-079-test.patch" not in result.stderr
        assert makefile.read_text(encoding="utf-8") == original_makefile
        assert control.read_text(encoding="utf-8") == original_control
        return
    assert result.returncode == 0, result.stderr
    built_makefile = makefile.read_text(encoding="utf-8")
    assert "all: clean\n" in built_makefile
    assert "unshare --net" in built_makefile
    assert extra_test in built_makefile
    built_control = control.read_text(encoding="utf-8")
    assert "python3-dnspython" in built_control
    assert "vyos-qat" not in built_control
    assert "jool" in built_control


def test_publish_uses_resolved_sources_and_signed_manifest():
    wf = (REPO_ROOT / ".github/workflows/auto-build.yml").read_text(encoding="utf-8")
    for package in ("vyos_build", "vyos_1x"):
        assert f"steps.resolve_inputs.outputs.{package}_commit" in wf
        assert f"ref: ${{{{ needs.build_iso.outputs.{package}_commit }}}}" in wf
    assert "release-manifest.json.minisig" in wf
    assert ".sha256" in wf


def test_trixie_resolver_selects_numeric_kernel_and_peeled_debian_tags(tmp_path, monkeypatch):
    mod = _load_module("ci_resolve_trixie_inputs", REPO_ROOT / "bin/ci-resolve-trixie-inputs.py")

    def fetch(*args):
        if args[0] == "curl":
            return json.dumps({"releases": [
                {"moniker": "stable", "version": "7.4.10"},
                {"moniker": "mainline", "version": "7.5-rc12"},
                {"moniker": "mainline", "version": "7.5-rc9"},
                {"moniker": "linux-next", "version": "next-20261216"},
            ]})
        if args[-1] == "refs/heads/rolling":
            sha = "1" * 40 if args[-2].endswith("vyos-build.git") else "2" * 40
            return f"{sha}\trefs/heads/rolling\n"
        versions = {
            "strongswan.git": ("6.2.0-9", "6.2.0-10"),
            "openssh.git": ("1%10.6p2-1", "1%10.7p1-1"),
            "wireguard.git": ("1.0.20210914-2", "1.0.20260223-2"),
        }
        old, new = versions[args[-2].split("/")[-1]]
        refs = {old: "3", new: "4", f"{new}^{{}}": "5", f"{new}_bpo13+1": "6"}
        return "".join(f"{sha * 40}\trefs/tags/debian/{tag}\n" for tag, sha in refs.items())

    monkeypatch.setattr(mod, "fetch", fetch)
    env, out = tmp_path / "env", tmp_path / "outputs"
    monkeypatch.setenv("GITHUB_ENV", str(env))
    monkeypatch.setenv("GITHUB_OUTPUT", str(out))
    mod.main()
    values = dict(line.split("=", 1) for line in env.read_text().splitlines())
    assert values["KERNEL_VERSION"] == "7.5-rc12"
    assert values["STRONGSWAN_TAG"] == "debian/6.2.0-10"
    assert values["OPENSSH_DEB_VER"] == "1:10.7p1-1"
    assert values["OPENSSH_COMMIT"] == "5" * 40
    assert values["WIREGUARD_TOOLS_PKG_VER"] == "1.0.20260223-2+vyos0"
    assert out.read_text().splitlines() == [
        "vyos_build_commit=" + "1" * 40, "vyos_1x_commit=" + "2" * 40,
    ]


def test_trixie_resolver_retries_transient_fetch_failures(monkeypatch):
    mod = _load_module("ci_resolve_trixie_inputs", REPO_ROOT / "bin/ci-resolve-trixie-inputs.py")
    calls, sleeps = [], []
    outcomes = {
        "busy": [subprocess.CalledProcessError(128, "git"), subprocess.TimeoutExpired("git", 60), "ok\n"],
        "no-refs": [subprocess.CalledProcessError(2, "git")],
        "down": [subprocess.CalledProcessError(128, "git")] * 10,
    }

    def check_output(args, **_kwargs):
        calls.append(args[-1])
        result = outcomes[args[-1]].pop(0)
        if isinstance(result, Exception):
            raise result
        return result

    monkeypatch.setattr(mod.subprocess, "check_output", check_output)
    monkeypatch.setattr(mod.time, "sleep", sleeps.append)
    assert mod.fetch("git", "ls-remote", "--exit-code", "repo", "busy") == "ok\n"
    assert sleeps == list(mod.RETRY_DELAYS[:2])
    with pytest.raises(subprocess.CalledProcessError):
        mod.fetch("git", "ls-remote", "--exit-code", "repo", "no-refs")
    assert calls.count("no-refs") == 1
    with pytest.raises(subprocess.CalledProcessError):
        mod.fetch("git", "ls-remote", "--exit-code", "repo", "down")
    assert calls.count("down") == len(mod.RETRY_DELAYS) + 1


@pytest.mark.host
@pytest.mark.parametrize(
    ("mode", "calls"),
    [
        ("create", ["api", "release create"]),
        ("rerun", ["api", "release upload", "release edit"]),
        ("missing", []),
        ("api_error", ["api"]),
        ("upload_error", ["api", "release upload"]),
    ],
)
def test_release_publish_validates_assets_and_stops_on_errors(tmp_path, mode, calls):
    workflow = yaml.safe_load((REPO_ROOT / ".github/workflows/auto-build.yml").read_text())
    step = next(s for s in workflow["jobs"]["publish"]["steps"]
                if s.get("name") == "Release publishing: publish release")
    image = "candidate.iso"
    assets = [image, f"{image}.minisig", f"{image}.sha256", *(
        f"candidate.{s}" for s in ("release-manifest.json", "release-manifest.json.minisig",
                                 "packages.txt", "modules.txt", "dpkg-status", "spdx.json")
    )]
    for path in [*assets, "notes.md"]:
        if mode != "missing" or path != assets[-1]:
            (tmp_path / path).touch()
    stub = """
gh() {
  printf '%s\\0' "$@" >> gh-args
  printf '\\n' >> gh-args
  if [[ $1 == api ]]; then
    [[ $MODE != api_error ]] || return 42
    [[ $MODE == create ]] || printf '%s\\n' "$RELEASE_TAG"
  elif [[ $2 == upload && $MODE == upload_error ]]; then
    return 43
  fi
}
"""
    latest = "true" if mode == "create" else "false"
    env = {**os.environ, "MODE": mode, "IMAGE_ISO": image, "IMAGE_NAME": "candidate",
           "RELEASE_NOTES": "notes.md", "RELEASE_TITLE": "Release title", "RELEASE_TAG": "tag",
           "RELEASE_LATEST": latest, "RELEASE_PRERELEASE": "false", "GITHUB_REPOSITORY": "owner/repo"}
    result = subprocess.run(["bash", "-e", "-o", "pipefail", "-c", stub + step["run"]],
                            cwd=tmp_path, env=env, text=True, capture_output=True, timeout=5, check=False)
    assert (result.returncode == 0) == (mode in {"create", "rerun"}), result.stderr
    log = tmp_path / "gh-args"
    args = [line.rstrip("\0").split("\0") for line in log.read_text().splitlines()] if log.exists() else []
    assert [" ".join(a[:1 if a[0] == "api" else 2]) for a in args] == calls
    if mode in {"create", "rerun"}:
        assert args[1][-len(assets):] == assets
        assert f"--latest={latest}" in args[-1]
    if mode == "create":
        assert "--verify-tag" in args[1]
    elif mode == "rerun":
        assert "--clobber" in args[1] and "--draft=false" in args[-1]


# ── T-OA-B6 / T-OA-A5: Exact-ISO qualification validator ───────────────────────

def test_qualify_iso_template_and_validation(tmp_path):
    qmod = _load_module("qualify_iso", REPO_ROOT / "bin/qualify-iso.py")
    iso = tmp_path / "vyos-2026.12.06-0000-trixie-arm64.iso"
    iso.write_bytes(b"fake-iso-bytes")

    tpl = qmod.build_template(iso, "dell1/dell2 -> dut1 (.185)", "cold")
    # Template starts PENDING -> must fail validation
    assert qmod.validate_record(tpl, qmod.sha256_file(iso))

    # Fill all required gates as PASS -> passes
    for gate in tpl["gates"].values():
        gate["status"] = "PASS"
        gate["summary"] = "verified on cold boot"
        gate["command"] = "fdo-check"
        gate["evidence_ref"] = "qualification.log"
    tpl["a5_smoketests"]["passed"] = 120
    tpl["a5_smoketests"]["expected_failures"] = [
        {"test": "test_nat64_vpp", "reason": "non-goal in S1", "owner": "T-OA-A5"}
    ]
    assert qmod.validate_record(tpl, qmod.sha256_file(iso)) == []

    # A PASS without provenance, or with no smoketest executed, is rejected
    for field in ("command", "evidence_ref"):
        saved, tpl["gates"]["fdo-check"][field] = tpl["gates"]["fdo-check"][field], " "
        assert any(field in e for e in qmod.validate_record(tpl, qmod.sha256_file(iso)))
        tpl["gates"]["fdo-check"][field] = saved
    for passed in (0, None, True, "120"):
        tpl["a5_smoketests"]["passed"] = passed
        assert any("positive count" in e for e in qmod.validate_record(tpl, qmod.sha256_file(iso)))
    tpl["a5_smoketests"]["passed"] = 120

    # Warm boot rejected
    tpl["boot_type"] = "warm"
    assert any("cold" in e for e in qmod.validate_record(tpl, qmod.sha256_file(iso)))
    tpl["boot_type"] = "cold"

    # Unreviewed A5 failure rejected
    tpl["a5_smoketests"]["failed_unreviewed"] = ["test_broken_cli"]
    assert any("unreviewed" in e for e in qmod.validate_record(tpl, qmod.sha256_file(iso)))
    tpl["a5_smoketests"]["failed_unreviewed"] = []

    # Wrong ISO SHA256 rejected
    assert any("mismatch" in e for e in qmod.validate_record(tpl, "0" * 64))


# ── T-OA-B7: README minisign provenance matches pubkey ───────────────────────

def test_readme_publishes_exact_minisign_key_and_verification():
    pub_lines = (REPO_ROOT / "data/vyos-ls1046a.minisign.pub").read_text().strip().splitlines()
    assert len(pub_lines) == 2
    key_id = pub_lines[0].split()[-1]
    pubkey = pub_lines[1].strip()

    readme = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    assert key_id in readme
    assert pubkey in readme
    assert "sha256sum -c" in readme
    assert "minisign -Vm" in readme


def test_native_trixie_build_host_and_apt_policy():
    workflow = (REPO_ROOT / ".github/workflows/auto-build.yml").read_text(encoding="utf-8")
    assert "DEBIAN_DIST: trixie" in workflow
    assert "bash bin/ci-check-build-distro.sh" in workflow
    assert "sudo -E bash bin/ci-run-trixie-step.sh {0}" in workflow
    assert "bash bin/ci-prepare-trixie-chroot.sh" in workflow

    checker = (REPO_ROOT / "bin/ci-check-build-distro.sh").read_text(encoding="utf-8")
    assert "VERSION_CODENAME" in checker
    assert '[[ "$ARCH" != arm64 ]]' in checker

    setup = (REPO_ROOT / "bin/ci-setup-vyos-build.sh").read_text(encoding="utf-8")
    assert "includes.chroot_before_packages includes.chroot" in setup
    prefs = (REPO_ROOT / "data/apt-preferences/upstream-vyos").read_text(encoding="utf-8")
    assert "Pin: release n=rolling" in prefs
    assert "Pin-Priority: -1" in prefs

    packages = (REPO_ROOT / "bin/ci-pick-packages.sh").read_text(encoding="utf-8")
    assert "snapshot.debian.org" not in packages
    assert 'apt-cache policy libhtp2' in packages


def test_strongswan_starter_not_shipped():
    # strongswan-starter's unit runs /usr/lib/ipsec/charon, which ships in the excluded strongswan-charon;
    # VyOS runs charon-systemd + swanctl, so the starter only adds a unit that fails at boot.
    ss = (REPO_ROOT / "bin/ci-build-strongswan.sh").read_text(encoding="utf-8")
    assert re.search(r"^\s+strongswan-starter\s*$", ss, re.MULTILINE) is None
    pick = (REPO_ROOT / "bin/ci-pick-packages.sh").read_text(encoding="utf-8")
    assert re.search(r"^\s+strongswan-starter\s*$", pick, re.MULTILINE)


def test_ci_review_invariants_strongswan_nose2_and_manifest_age(monkeypatch, tmp_path):
    # Fix #1: strongswan-charon conflicts with charon-systemd in packages.chroot
    ss = (REPO_ROOT / "bin/ci-build-strongswan.sh").read_text(encoding="utf-8")
    assert re.search(r"^\s+strongswan-charon\s*$", ss, re.MULTILINE) is None
    assert "sed -i '/libldap2-dev/d; /libnm-dev/d'" in ss
    deps = (REPO_ROOT / "bin/ci-install-deps.sh").read_text(encoding="utf-8")
    assert "systemd-dev" in deps
    pick = (REPO_ROOT / "bin/ci-pick-packages.sh").read_text(encoding="utf-8")
    assert "strongswan-charon" in pick
    assert "rm -f packages/*.deb" in pick

    # Fix #2 & #3: strongSwan build deps + python3-nose2 in Debian main block
    deps = (REPO_ROOT / "bin/ci-install-deps.sh").read_text(encoding="utf-8")
    for pkg in ("libcap-dev", "libgcrypt20-dev", "libssl-dev", "bison"):
        assert pkg in deps, f"Missing {pkg} in ci-install-deps.sh"
    v1x_deps = (REPO_ROOT / "bin/ci-install-vyos1x-deps.sh").read_text(encoding="utf-8")
    main_block, vyos_block = v1x_deps.split("# VyOS-repo-only packages", 1)
    assert "python3-nose2" in main_block and "python3-nose2" not in vyos_block

    # A cached build need not leave an upstream checkout, but provenance must
    # still record the source SHA that keyed the cache.
    mod = _load_module("ci_verify_iso_manifest_age", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    monkeypatch.setenv("VYOS1X_COMMIT", "1" * 40)
    assert mod._vyos1x_revision(tmp_path) == {"resolved_commit": "1" * 40}

    # Fix #6: ci-build-oot-kmods.sh exports LOCALVERSION for standalone runs
    oot = (REPO_ROOT / "bin/ci-build-oot-kmods.sh").read_text(encoding="utf-8")
    assert 'LOCALVERSION="${KVER#"$KERNEL_BASE"}"' in oot
    assert re.search(r"^export LOCALVERSION$", oot, re.MULTILINE)
