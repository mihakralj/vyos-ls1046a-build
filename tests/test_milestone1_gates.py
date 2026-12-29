"""Host regression tests for Milestone 1 release-contract gates.

Covers:
  - T-OA-A3: NetFlow software flow-accounting offload-bypass warning
  - T-OA-A4 / T-OA-B2: Static handler-to-backend audit & post-ISO manifest gate
  - T-OA-B1: Required-package gate (positive + per-package negative tests)
  - T-OA-B3: Isolated netns nose2 vyos-1x unit-test restoration
  - T-OA-B4: Pinned vyos-build commit consistency in versions.lock & auto-build.yml
  - T-OA-B6 / T-OA-A5: Exact-ISO qualification record validation
  - T-OA-B7: README minisign public key & fingerprint match data/vyos-ls1046a.minisign.pub
"""

from __future__ import annotations

import functools
import importlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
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

@functools.cache
def _trixie() -> Path:
    """A workspace whose versions.lock is on the trixie channel, which pins
    and version-checks its own packages; rolling checks neither."""
    ws = Path(tempfile.mkdtemp(prefix="trixie-ws-"))
    lock = (REPO_ROOT / "versions.lock").read_text(encoding="utf-8")
    (ws / "versions.lock").write_text(
        lock.replace('RELEASE_CHANNEL:=rolling', 'RELEASE_CHANNEL:=trixie'), encoding="utf-8")
    return ws


def _make_complete_rootfs(root: Path, kver: str = "6.18.65-1-vyos") -> None:
    (root / "var/lib/dpkg").mkdir(parents=True)
    pkgs = [
        ("vyos-1x", "1.5-rolling"),
        (f"linux-image-{kver}", "6.18.65-1+b1"),
        (f"vyos-fdo-modules-{kver}", "2.1.0"),
        ("accel-ppp-ng", "1.12.0"),
        ("jool", "4.1.15-1vyos"),
        ("nat-rtsp", "0.0+5aeee02-vyos"),
        ("vyos-ipt-netflow", "2.6+6135551-vyos"),
        ("strongswan", "6.1.0-2+vyos0"),
        ("strongswan-swanctl", "6.1.0-2+vyos0"),
        ("charon-systemd", "6.1.0-2+vyos0"),
        ("libstrongswan", "6.1.0-2+vyos0"),
        ("python3-vici", "6.1.0-2+vyos0"),
        ("openssh-client", "1:10.6p2-1+vyos0"),
        ("openssh-server", "1:10.6p2-1+vyos0"),
        ("openssh-sftp-server", "1:10.6p2-1+vyos0"),
        ("wireguard-tools", "1.0.20260223-2+vyos0"),
        ("squid", "7.8-1+vyos0"),
        ("squid-common", "7.8-1+vyos0"),
        ("suricata", "7.0.10-1"),
        ("vyos-http-api-tools", "2.9+mcp1"),
        ("openssl", "3.5.9-1"),
    ]
    gate = _load_module("ci_verify_iso_manifest_pins", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    pkgs += gate.read_feed_pins(_trixie()).items()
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
def complete_rootfs(tmp_path, monkeypatch):
    root = tmp_path / "rootfs"
    _make_complete_rootfs(root)
    vpn = importlib.import_module("ci_vpn_packages")
    pins = vpn.load_pins()
    write_vpn_rootfs(root, pins)
    monkeypatch.setattr(vpn, "load_pins", lambda: pins)
    return root


@pytest.mark.host
def test_iso_manifest_gate_passes_complete_rootfs(tmp_path, complete_rootfs):
    mod = _load_module("ci_verify_iso_manifest", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    rootfs = complete_rootfs
    out = tmp_path / "out"

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-test-arm64",
        "--workspace", str(_trixie()),
        "--build-version", "2026.12.06-0000-rolling",
    ])
    assert rc == 0
    manifest = json.loads((out / "vyos-test-arm64.release-manifest.json").read_text())
    assert manifest["kernel_release"] == "6.18.65-1-vyos"
    assert manifest["audit"]["error_count"] == 0
    assert manifest["key_packages"]["headscale"]
    assert manifest["vpn_packages"]["tailscale"]["architecture"] == "arm64"
    # T-FR-C1/C6: every Frontier userland layer is recorded, even when absent
    for layer in ("openssh-server", "wireguard-tools", "nftables", "iproute2", "libbpf1", "libxdp1"):
        assert layer in manifest["key_packages"]
    assert "jool" in manifest["audit"]["handler_kmods_verified"]
    assert "qat_4xxx" in manifest["audit"]["handler_kmods_excluded"]
    assert (out / "vyos-test-arm64.packages.txt").is_file()
    assert (out / "vyos-test-arm64.modules.txt").is_file()
    assert (out / "vyos-test-arm64.dpkg-status").is_file()


@pytest.mark.host
def test_iso_manifest_gate_rejects_missing_vpn_package(tmp_path, complete_rootfs, capsys):
    mod = _load_module("ci_verify_iso_manifest", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    rootfs = complete_rootfs
    status = rootfs / "var/lib/dpkg/status"
    status.write_text("\n\n".join(
        stanza for stanza in status.read_text().split("\n\n")
        if not stanza.startswith("Package: headscale\n")
    ))

    rc = mod.main(["--rootfs-dir", str(rootfs), "--out-dir", str(tmp_path / "out"),
                   "--prefix", "no-headscale", "--workspace", str(_trixie())])
    assert rc == 1
    assert "headscale: expected one dpkg stanza, found 0" in capsys.readouterr().err


@pytest.mark.host
@pytest.mark.skipif(not all(shutil.which(tool) for tool in ("mksquashfs", "xorriso", "unsquashfs")),
                    reason="ISO and squashfs tools are required")
def test_iso_manifest_extracts_vpn_payload_and_masks(tmp_path, complete_rootfs):
    mod = _load_module("ci_verify_iso_manifest", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    live = tmp_path / "iso-root/live"
    live.mkdir(parents=True)
    subprocess.run(["mksquashfs", str(complete_rootfs), str(live / "filesystem.squashfs"),
                    "-noappend", "-processors", "1"], check=True, capture_output=True)
    iso = tmp_path / "test.iso"
    subprocess.run(["xorriso", "-as", "mkisofs", "-o", str(iso), str(live.parent)],
                   check=True, capture_output=True)
    out = tmp_path / "out"
    assert mod.main(["--iso", str(iso), "--out-dir", str(out), "--prefix", "vpn-iso",
                     "--workspace", str(_trixie())]) == 0
    manifest = json.loads((out / "vpn-iso.release-manifest.json").read_text())
    assert manifest["vpn_packages"]["headscale"]["masked_units"] == ["headscale.service"]


def test_iso_manifest_gate_fails_on_missing_handler_kmod_or_package(tmp_path, complete_rootfs):
    mod = _load_module("ci_verify_iso_manifest", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    rootfs = complete_rootfs
    out = tmp_path / "out"

    # Deliberately add a handler requiring an unshipped kmod and drop jool.ko
    (rootfs / "usr/libexec/vyos/conf_mode/custom_feat.py").write_text(
        "from vyos.utils.kernel import verify_kmod\n"
        "KMODS = ['missing_backend_mod']\n"
        "verify_kmod(KMODS)\n",
        encoding="utf-8",
    )
    (rootfs / "lib/modules/6.18.65-1-vyos/extra/jool.ko.xz").unlink()

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-incomplete",
        "--workspace", str(_trixie()),
    ])
    assert rc == 1
    manifest = json.loads((out / "vyos-incomplete.release-manifest.json").read_text())
    errs = "\n".join(manifest["audit"]["errors"])
    assert "missing_backend_mod" in errs
    assert "jool" in errs


def test_iso_manifest_gate_rejects_legacy_ask_artifacts(tmp_path, complete_rootfs):
    mod = _load_module("ci_verify_iso_manifest_legacy", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    rootfs = complete_rootfs
    out = tmp_path / "out"

    status_p = rootfs / "var/lib/dpkg/status"
    status_p.write_text(
        status_p.read_text() + "\nPackage: ask-modules-6.18.65-1-vyos\nStatus: install ok installed\nVersion: 2.0.0\n",
        encoding="utf-8",
    )
    (rootfs / "lib/modules/6.18.65-1-vyos/extra/ask.ko").write_bytes(b"stale-ko")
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
        "--workspace", str(_trixie()),
    ])
    assert rc == 1
    manifest = json.loads((out / "vyos-legacy-ask.release-manifest.json").read_text())
    errs = "\n".join(manifest["audit"]["errors"])
    assert "ask-modules-" in errs
    assert "ask.ko" in errs
    assert "usr/share/ynl/specs/ask.yaml" in errs
    assert "etc/modules-load.d/ask.conf" in errs


def test_iso_manifest_gate_rejects_downgraded_strongswan_607(tmp_path, complete_rootfs):
    mod = _load_module("ci_verify_iso_manifest_ss", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    rootfs = complete_rootfs
    out = tmp_path / "out"

    status_p = rootfs / "var/lib/dpkg/status"
    status_p.write_text(status_p.read_text().replace("6.1.0-2+vyos0", "6.0.7-1+vyos0"))

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-old-ss",
        "--workspace", str(_trixie()),
    ])
    assert rc == 1
    manifest = json.loads((out / "vyos-old-ss.release-manifest.json").read_text())
    errs = "\n".join(manifest["audit"]["errors"])
    assert "OUTDATED security-pinned package 'strongswan'" in errs
    assert "6.0.7-1+vyos0" in errs


def test_iso_manifest_gate_rejects_http_api_tools_without_mcp(tmp_path, complete_rootfs):
    # e951157b purged the staged +mcp .deb, so images shipped stock 2.9 and
    # `service https api mcp` crash-looped vyos-http-api (No module named 'mcp').
    mod = _load_module("ci_verify_iso_manifest_mcp", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    rootfs = complete_rootfs
    out = tmp_path / "out"

    status_p = rootfs / "var/lib/dpkg/status"
    status_p.write_text(status_p.read_text().replace("2.9+mcp1", "2.9"))

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-no-mcp",
        "--workspace", str(_trixie()),
    ])
    assert rc == 1
    manifest = json.loads((out / "vyos-no-mcp.release-manifest.json").read_text())
    errs = "\n".join(manifest["audit"]["errors"])
    assert "'vyos-http-api-tools'" in errs and "+mcp" in errs


@pytest.mark.host
def test_iso_manifest_gate_on_rolling_takes_upstream_versions(tmp_path, complete_rootfs):
    # -rolling ships upstream's strongSwan 6.0.7 and the feed's current VPP.
    mod = _load_module("ci_verify_iso_manifest_rolling", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    rolling = tmp_path / "ws"
    rolling.mkdir()
    lock = (_trixie() / "versions.lock").read_text(encoding="utf-8")
    (rolling / "versions.lock").write_text(
        lock.replace('RELEASE_CHANNEL:=trixie', 'RELEASE_CHANNEL:=rolling'), encoding="utf-8")
    rootfs = complete_rootfs
    status_p = rootfs / "var/lib/dpkg/status"
    pins = mod.read_feed_pins(_trixie())
    status_p.write_text(status_p.read_text().replace("6.1.0-2+vyos0", "6.0.7-1+vyos0")
                        .replace(pins["vpp"], "25.10.0-99"))
    assert mod.main(["--rootfs-dir", str(rootfs), "--out-dir", str(tmp_path / "out"),
                     "--prefix", "vyos-rolling", "--workspace", str(rolling)]) == 0


def test_iso_manifest_gate_rejects_feed_package_drift(tmp_path, complete_rootfs):
    # T-FR-C1: the feed moved VPP from 25.10.0-65 to -68 without a commit here.
    mod = _load_module("ci_verify_iso_manifest_feed", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    pins = mod.read_feed_pins(_trixie())
    assert {"vpp", "frr", "iproute2", "nftables", "libbpf1", "libxdp1"} <= set(pins)
    assert mod.check_feed_pins(dict(pins), pins) == []

    errs = mod.check_feed_pins({**pins, "vpp": "25.10.0-99"}, pins)
    assert len(errs) == 1 and "'vpp'" in errs[0] and "25.10.0-99" in errs[0]
    assert len(mod.check_feed_pins({k: v for k, v in pins.items() if k != "frr"}, pins)) == 1

    # The gate itself fails, and a lock without pins is an error, not a pass.
    rootfs = complete_rootfs
    status_p = rootfs / "var/lib/dpkg/status"
    status_p.write_text(status_p.read_text().replace(pins["vpp"], "25.10.0-99"))
    assert mod.main(["--rootfs-dir", str(rootfs), "--out-dir", str(tmp_path / "out"),
                     "--prefix", "vyos-drift", "--workspace", str(_trixie())]) == 1
    (tmp_path / "versions.lock").write_text("")
    with pytest.raises(SystemExit):
        mod.read_feed_pins(tmp_path)


def test_strongswan_610_pin_and_patches_present():
    lock = (REPO_ROOT / "versions.lock").read_text(encoding="utf-8")
    assert 'STRONGSWAN_TAG:=debian/6.1.0-2' in lock
    assert 'STRONGSWAN_COMMIT:=1dd7e0f9c3e2e2ba224c7707242fb876d41c2455' in lock
    assert 'STRONGSWAN_PKG_VER:=6.1.0-2+vyos0' in lock
    patches = sorted((REPO_ROOT / "data/strongswan-patches").glob("*.patch"))
    assert len(patches) == 5


def test_iso_manifest_gate_rejects_bookworm_openssh_92(tmp_path, complete_rootfs):
    mod = _load_module("ci_verify_iso_manifest_ssh", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    rootfs = complete_rootfs
    out = tmp_path / "out"

    status_p = rootfs / "var/lib/dpkg/status"
    status_p.write_text(status_p.read_text().replace("1:10.6p2-1+vyos0", "1:9.2p1-2+deb12u10"))

    rc = mod.main([
        "--rootfs-dir", str(rootfs),
        "--out-dir", str(out),
        "--prefix", "vyos-old-ssh",
        "--workspace", str(_trixie()),
    ])
    assert rc == 1
    manifest = json.loads((out / "vyos-old-ssh.release-manifest.json").read_text())
    errs = "\n".join(manifest["audit"]["errors"])
    assert "OUTDATED security-pinned package 'openssh-server'" in errs


def test_openssh_pin_and_pq_kex_patch_present():
    lock = (REPO_ROOT / "versions.lock").read_text(encoding="utf-8")
    assert 'OPENSSH_PKG_VER:=1:10.6p2-1+vyos0' in lock
    assert 'OPENSSH_COMMIT:=9445cf858d795b70cc8289d816f0f0e4d5cef06d' in lock
    patch = (REPO_ROOT / "data/vyos-1x-066-ssh-pq-kex.patch").read_text(encoding="utf-8")
    assert "WIREGUARD_TOOLS_PKG_VER:=1.0.20260223-2+vyos0" in lock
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
        "linux-image": "linux-image-6.18.65-1-vyos_6.18.65-1_arm64.deb",
        "vyos-fdo-modules": "vyos-fdo-modules-6.18.65-1-vyos_2.1.0_arm64.deb",
        "accel-ppp-ng": "accel-ppp-ng_1.12.0_arm64.deb",
        "jool": "jool_4.1.15-1vyos_arm64.deb",
        "nat-rtsp": "nat-rtsp_0.0+5aeee02-vyos_arm64.deb",
        "vyos-ipt-netflow": "vyos-ipt-netflow_2.6+6135551-vyos_arm64.deb",
        "vyos-1x": "vyos-1x_1.5_arm64.deb",
        "strongswan": "strongswan_6.1.0-2+vyos0_all.deb",
        "strongswan-swanctl": "strongswan-swanctl_6.1.0-2+vyos0_arm64.deb",
        "charon-systemd": "charon-systemd_6.1.0-2+vyos0_arm64.deb",
        "libstrongswan": "libstrongswan_6.1.0-2+vyos0_arm64.deb",
        "python3-vici": "python3-vici_6.1.0-2+vyos0_all.deb",
        "openssh-common": "openssh-common_10.6p2-1+vyos0_arm64.deb",
        "openssh-client": "openssh-client_10.6p2-1+vyos0_arm64.deb",
        "openssh-server": "openssh-server_10.6p2-1+vyos0_arm64.deb",
        "openssh-sftp-server": "openssh-sftp-server_10.6p2-1+vyos0_arm64.deb",
        "wireguard-tools": "wireguard-tools_1.0.20260223-2+vyos0_arm64.deb",
        "squid": "squid_7.8-1+vyos0_arm64.deb",
        "squid-common": "squid-common_7.8-1+vyos0_all.deb",
        "vyos-http-api-tools": "vyos-http-api-tools_2.9+mcp1_arm64.deb",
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


@pytest.mark.host
def test_required_package_gate_on_rolling_refuses_trixie_builds(tmp_path):
    # -rolling takes strongSwan, OpenSSH, wireguard-tools and squid from the
    # VyOS repository: none of our own builds may reach its image.
    pkg_dir = tmp_path / "packages"
    pkg_dir.mkdir()
    script = required_gate_with_vpn_fixtures(tmp_path, pkg_dir)
    for fname in ("linux-image-6.18.67-1-vyos_6.18.67-1_arm64.deb",
                  "vyos-fdo-modules-6.18.67-1-vyos_2.1.0_arm64.deb", "accel-ppp-ng_1.12.0_arm64.deb",
                  "jool_4.1.15-1vyos_arm64.deb", "nat-rtsp_0.0+5aeee02-vyos_arm64.deb",
                  "vyos-ipt-netflow_2.6+6135551-vyos_arm64.deb", "vyos-1x_1.5_arm64.deb",
                  "vyos-http-api-tools_2.9+mcp1_arm64.deb"):
        _build_dummy_deb(pkg_dir / fname, fname.split("_")[0])
    env = {**os.environ, "RELEASE_CHANNEL": "rolling"}
    ok = subprocess.run(["bash", str(script), str(pkg_dir)], capture_output=True, text=True, env=env, check=False)
    assert ok.returncode == 0, ok.stdout + ok.stderr

    _build_dummy_deb(pkg_dir / "squid_7.8-1+vyos0_arm64.deb", "squid")
    bad = subprocess.run(["bash", str(script), str(pkg_dir)], capture_output=True, text=True, env=env, check=False)
    assert bad.returncode != 0 and "squid_7.8-1+vyos0_arm64.deb" in bad.stdout + bad.stderr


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


def test_vyos_build_pin_is_declared_and_consumed_by_auto_build():
    lock = (REPO_ROOT / "versions.lock").read_text(encoding="utf-8")
    m = re.search(r'^: "\$\{VYOS_BUILD_COMMIT:=([0-9a-f]{40})\}"', lock, re.MULTILINE)
    assert m, "versions.lock must pin VYOS_BUILD_COMMIT to a 40-hex commit SHA"

    wf = (REPO_ROOT / ".github/workflows/auto-build.yml").read_text(encoding="utf-8")
    assert "resolve_vyos_build_pin.outputs.vyos_build_commit" in wf
    # The publish job reads the commit the build job resolved, not the lock again.
    assert "ref: ${{ needs.build_iso.outputs.vyos_build_commit }}" in wf
    assert "release-manifest.json.minisig" in wf
    assert ".sha256" in wf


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
    iso = tmp_path / "vyos-2026.12.06-0000-rolling-arm64.iso"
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


def test_strongswan_starter_not_shipped():
    # strongswan-starter's unit runs /usr/lib/ipsec/charon, which ships in the excluded strongswan-charon;
    # VyOS runs charon-systemd + swanctl, so the starter only adds a unit that fails at boot.
    ss = (REPO_ROOT / "bin/ci-build-strongswan.sh").read_text(encoding="utf-8")
    assert re.search(r"^\s+strongswan-starter\s*$", ss, re.MULTILINE) is None
    pick = (REPO_ROOT / "bin/ci-pick-packages.sh").read_text(encoding="utf-8")
    assert re.search(r"^\s+strongswan-starter\s*$", pick, re.MULTILINE)


def test_ci_review_invariants_strongswan_nose2_and_manifest_age(monkeypatch):
    # Fix #1: strongswan-charon conflicts with charon-systemd in packages.chroot
    ss = (REPO_ROOT / "bin/ci-build-strongswan.sh").read_text(encoding="utf-8")
    assert re.search(r"^\s+strongswan-charon\s*$", ss, re.MULTILINE) is None
    assert "sed -i '/ systemd-dev/d;" in ss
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

    # Fix #4: _resolve_vyos1x_pin populates commit_date & base_age_days even without vyos-1x/.git
    # A caller's VYOS1X_COMMIT (e.g. the G1 patch-stack pin) would replace the file pin and its date.
    monkeypatch.delenv("VYOS1X_COMMIT", raising=False)
    mod = _load_module("ci_verify_iso_manifest_age", REPO_ROOT / "bin/ci-verify-iso-manifest.py")
    info = mod._resolve_vyos1x_pin(REPO_ROOT)
    assert re.fullmatch(r"[0-9a-f]{40}", str(info.get("pinned_commit", "")))
    assert info.get("commit_date"), "commit_date missing without vyos-1x/.git"
    assert isinstance(info.get("base_age_days"), int) and info["base_age_days"] >= 0

    # Fix #6: ci-build-oot-kmods.sh exports LOCALVERSION for standalone runs
    oot = (REPO_ROOT / "bin/ci-build-oot-kmods.sh").read_text(encoding="utf-8")
    assert 'export LOCALVERSION="-${KVER#*-}"' in oot
