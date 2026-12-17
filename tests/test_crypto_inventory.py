"""T-FR-PQ8: Post-quantum crypto inventory and default-hybrid enforcement tests."""
from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_mod():
    spec = importlib.util.spec_from_file_location(
        "ci_crypto_inventory", REPO_ROOT / "bin/ci_crypto_inventory.py"
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec and spec.loader
    spec.loader.exec_module(mod)
    return mod


def _make_trixie_crypto_rootfs(root: Path):
    pkgs = {
        "openssh-server": "1:10.6p2-1+vyos0",
        "openssl": "3.5.9-1",
        "libssl3t64": "3.5.9-1",
        "strongswan": "6.2.0-2+vyos0",
        "libstrongswan": "6.2.0-2+vyos0",
        "wireguard-tools": "1.0.20260223-2+vyos0",
    }
    files = {
        "usr/lib/ipsec/plugins/libstrongswan-ml.so",
        "etc/strongswan.d/charon/ml.conf",
        "etc/ssh/sshd_config",
        "etc/ssl/openssl.cnf",
        "usr/libexec/vyos/conf_mode/service_ssh.py",
        "usr/libexec/vyos/conf_mode/interfaces_wireguard.py",
        "usr/lib/python3/dist-packages/vyos/template.py",
    }
    for rel, content in (
        ("etc/strongswan.d/charon/ml.conf", "ml {\n  load = yes\n}\n"),
        ("etc/ssh/sshd_config", "# default KexAlgorithms\n"),
        ("etc/ssl/openssl.cnf", "# default Groups\n"),
        ("usr/libexec/vyos/conf_mode/service_ssh.py", "pq = ['mlkem768x25519-sha256']\n"),
        ("usr/libexec/vyos/conf_mode/interfaces_wireguard.py", "def verify_wireguard_preshared_keys(w): pass\n"),
        ("usr/lib/python3/dist-packages/vyos/template.py", "tmp += '-ke1_' + p\n"),
    ):
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
    return pkgs, files


def test_trixie_crypto_inventory_passes_and_records_versions(tmp_path):
    mod = _load_mod()
    pkgs, files = _make_trixie_crypto_rootfs(tmp_path)
    inv, errors = mod.build_crypto_inventory(pkgs, files, tmp_path, is_rolling=False)
    assert errors == []
    assert inv["packages"]["openssh-server"] == "1:10.6p2-1+vyos0"
    assert inv["packages"]["openssl"] == "3.5.9-1"
    assert inv["packages"]["strongswan"] == "6.2.0-2+vyos0"
    assert inv["ipsec"]["ml_plugin_present"] is True
    assert inv["ipsec"]["ml_plugin_enabled"] is True
    assert inv["ssh"]["default_kex_hybrid"] == "mlkem768x25519-sha256"
    assert inv["tls"]["default_group_hybrid"] == "X25519MLKEM768"
    assert inv["wireguard"]["psk_policy_present"] is True


def test_fails_when_sshd_config_drops_pq_kex(tmp_path):
    mod = _load_mod()
    pkgs, files = _make_trixie_crypto_rootfs(tmp_path)
    (tmp_path / "etc/ssh/sshd_config").write_text(
        "KexAlgorithms curve25519-sha256,ecdh-sha2-nistp256\n", encoding="utf-8"
    )
    inv, errors = mod.build_crypto_inventory(pkgs, files, tmp_path, is_rolling=False)
    assert any("KexAlgorithms" in e for e in errors)
    assert inv["ssh"]["pq_hybrid_present"] is False


def test_fails_when_strongswan_ml_plugin_missing_or_disabled(tmp_path):
    mod = _load_mod()
    pkgs, files = _make_trixie_crypto_rootfs(tmp_path)
    files.remove("usr/lib/ipsec/plugins/libstrongswan-ml.so")
    _inv, errors = mod.build_crypto_inventory(pkgs, files, tmp_path, is_rolling=False)
    assert any("libstrongswan-ml.so" in e for e in errors)

    files.add("usr/lib/ipsec/plugins/libstrongswan-ml.so")
    (tmp_path / "etc/strongswan.d/charon/ml.conf").write_text("ml {\n  load = no\n}\n", encoding="utf-8")
    _inv, errors = mod.build_crypto_inventory(pkgs, files, tmp_path, is_rolling=False)
    assert any("ml.conf" in e for e in errors)


def test_fails_when_openssl_drops_pq_groups_or_downgrades(tmp_path):
    mod = _load_mod()
    pkgs, files = _make_trixie_crypto_rootfs(tmp_path)
    (tmp_path / "etc/ssl/openssl.cnf").write_text("Groups = X25519:P-256\n", encoding="utf-8")
    _inv, errors = mod.build_crypto_inventory(pkgs, files, tmp_path, is_rolling=False)
    assert any("Groups" in e for e in errors)

    (tmp_path / "etc/ssl/openssl.cnf").write_text("# default\n", encoding="utf-8")
    pkgs["openssl"] = "3.0.22-1~deb12u1"
    pkgs["libssl3t64"] = "3.0.22-1~deb12u1"
    _inv, errors = mod.build_crypto_inventory(pkgs, files, tmp_path, is_rolling=False)
    assert any("below 3.5" in e for e in errors)


def test_fails_when_wireguard_psk_policy_missing(tmp_path):
    mod = _load_mod()
    pkgs, files = _make_trixie_crypto_rootfs(tmp_path)
    (tmp_path / "usr/libexec/vyos/conf_mode/interfaces_wireguard.py").write_text(
        "def verify(w): pass\n", encoding="utf-8"
    )
    _inv, errors = mod.build_crypto_inventory(pkgs, files, tmp_path, is_rolling=False)
    assert any("verify_wireguard_preshared_keys" in e for e in errors)


def test_rolling_allows_debian12_openssl_and_no_ml_plugin_but_enforces_ssh_and_wg(tmp_path):
    mod = _load_mod()
    pkgs = {
        "openssh-server": "1:9.2p1-2+deb12u3",
        "openssl": "3.0.22-1~deb12u1",
        "libssl3": "3.0.22-1~deb12u1",
        "strongswan": "6.0.7-1",
        "libstrongswan": "6.0.7-1",
        "wireguard-tools": "1.0.20210914-1",
    }
    files = {"etc/ssh/sshd_config", "usr/libexec/vyos/conf_mode/interfaces_wireguard.py"}
    (tmp_path / "etc/ssh").mkdir(parents=True)
    (tmp_path / "etc/ssh/sshd_config").write_text("# default\n", encoding="utf-8")
    (tmp_path / "usr/libexec/vyos/conf_mode").mkdir(parents=True)
    (tmp_path / "usr/libexec/vyos/conf_mode/interfaces_wireguard.py").write_text(
        "def verify_wireguard_preshared_keys(w): pass\n", encoding="utf-8"
    )
    inv, errors = mod.build_crypto_inventory(pkgs, files, tmp_path, is_rolling=True)
    assert errors == []
    assert inv["ssh"]["default_kex_hybrid"] == "sntrup761x25519-sha512@openssh.com"
