"""Host tests for T-FR-P2 backend-neutral capability & fallback schema."""

from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent


def _load_fc():
    spec = importlib.util.spec_from_file_location(
        "frontier_capability",
        REPO_ROOT / "data" / "vyos-1x-files" / "python" / "vyos" / "frontier_capability.py",
    )
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


fc = _load_fc()


def test_fdo_and_vpp_mixed_board_validates():
    p_fdo = fc.build_fdo_port(
        "eth3",
        families=["ipv4", "ipv6"],
        counters={
            "hw_flows_active": 124,
            "hw_flows_max": 262144,
            "hw_packets": 98234120,
            "hw_bytes": 141234567890,
            "sw_fallback_packets": 412,
            "insert_errors": 0,
            "delete_errors": 0,
        },
        raw_fallbacks={"control-punt": 310, "packet-gate": 98, "unsupported": 4},
    )
    p_vpp = fc.build_vpp_port("eth4")
    p_sw = fc.build_kernel_sw_port("eth0", driver="fsl_dpa")

    doc = fc.build_capability_document(
        board_id="ls1046a",
        backend_id="fdo-dpaa1",
        driver="fdo",
        version="2.1.0",
        firmware="fman-ucode-210.10.1",
        backend_state="active",
        ports=[p_fdo, p_vpp, p_sw],
    )
    assert fc.validate_capability_document(doc) == []
    assert p_fdo["owner"] == "fdo-dpaa1"
    assert p_fdo["features"]["ipsec_esp"] == "active"
    assert p_fdo["features"]["vlan_qinq"] == "unsupported"
    assert p_fdo["fallback_reasons"] == {
        "control_plane_punt": 310,
        "packet_gate_warmup": 98,
        "unsupported_feature": 4,
    }
    assert p_vpp["owner"] == "vpp-afxdp"
    assert p_vpp["max_offload_mtu"] == 1766
    assert p_sw["owner"] == "kernel-sw"
    assert all(v == "unsupported" for v in p_sw["features"].values())


def test_degraded_without_reason_fails_validation():
    p = fc.build_fdo_port("eth3", families=["ipv4"])
    p["state"] = "degraded"
    doc = fc.build_capability_document(
        board_id="ls1046a",
        backend_id="fdo-dpaa1",
        driver="fdo",
        version="2.1.0",
        firmware="fman-ucode-210.10.1",
        backend_state="active",
        ports=[p],
    )
    errs = fc.validate_capability_document(doc)
    assert any("degraded_reason" in e for e in errs)


def test_duplicate_port_owner_fails_validation():
    p1 = fc.build_fdo_port("eth3", families=["ipv4"])
    p2 = fc.build_vpp_port("eth3")
    doc = fc.build_capability_document(
        board_id="ls1046a",
        backend_id="fdo-dpaa1",
        driver="fdo",
        version="2.1.0",
        firmware="fman-ucode-210.10.1",
        backend_state="active",
        ports=[p1, p2],
    )
    errs = fc.validate_capability_document(doc)
    assert any("duplicate port ifname" in e for e in errs)


def test_unknown_fallback_and_negative_counter_fail_validation():
    p = fc.build_fdo_port("eth3", families=["ipv4"])
    p["fallback_reasons"]["invented_reason"] = 3
    p["counters"]["hw_packets"] = -1
    doc = fc.build_capability_document(
        board_id="ls1046a",
        backend_id="fdo-dpaa1",
        driver="fdo",
        version="2.1.0",
        firmware="fman-ucode-210.10.1",
        backend_state="active",
        ports=[p],
    )
    errs = fc.validate_capability_document(doc)
    assert any("invented_reason" in e for e in errs)
    assert any("hw_packets" in e for e in errs)


def test_blocked_port_by_suricata_stays_kernel_sw():
    p = fc.build_fdo_port(
        "eth3",
        families=["ipv4"],
        blocked_reason="suricata-ips-active",
    )
    assert p["state"] == "blocked"
    assert p["owner"] == "kernel-sw"
    assert p["features"]["routed_unicast"] == "blocked"
    assert p["features"]["multicast"] == "unsupported"


def test_caam_unavailable_marks_ipsec_unsupported():
    p = fc.build_fdo_port("eth3", families=["ipv4"], caam_live=False)
    assert p["features"]["ipsec_esp"] == "unsupported"


def test_configured_vpp_not_running_is_degraded():
    p = fc.build_fdo_port("eth3", families=["ipv4"], vpp_owned=True, vpp_running=False)
    assert p["owner"] == "vpp-afxdp"
    assert p["state"] == "degraded"
    assert p["degraded_reason"] == "vpp-not-running"


def test_fdo_check_capability_json_executes_and_validates():
    import json
    import subprocess

    script = REPO_ROOT / "board" / "scripts" / "fdo-check"
    chk = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True, check=False)
    assert chk.returncode == 0, chk.stderr
    res = subprocess.run(
        ["bash", str(script), "--capability-json"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert res.returncode == 0, res.stderr
    doc = json.loads(res.stdout)
    assert fc.validate_capability_document(doc) == []
    assert doc["board_id"] == "ls1046a"
    assert doc["backend"]["id"] == "fdo-dpaa1"


@pytest.mark.parametrize("origin", ["cwd", "pythonpath"])
def test_fdo_check_ignores_untrusted_python_import_paths(tmp_path, origin):
    untrusted = tmp_path / "untrusted"
    untrusted.mkdir()
    (untrusted / "json.py").write_text('raise RuntimeError("untrusted module loaded")\n')
    script = REPO_ROOT / "board" / "scripts" / "fdo-check"
    result = subprocess.run(
        ["bash", str(script), "--capability-json"],
        cwd=untrusted if origin == "cwd" else tmp_path,
        env={**os.environ, "PYTHONPATH": str(untrusted) if origin == "pythonpath" else ""},
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert fc.validate_capability_document(json.loads(result.stdout)) == []


@pytest.mark.parametrize(("returncode", "state"), [(0, "active"), (3, "degraded")])
def test_fdo_check_uses_vpp_service_liveness(monkeypatch, capsys, returncode, state):
    script = REPO_ROOT / "board" / "scripts" / "fdo-check"
    source = script.read_text().split("exec python3 -I -c '\n", 1)[1].split("\n' \"$0\"", 1)[0]
    monkeypatch.setitem(sys.modules, "frontier_capability", fc)
    monkeypatch.setattr(sys, "argv", ["python3", str(script)])
    monkeypatch.setattr(os, "access", lambda *_: True)
    monkeypatch.setattr(os.path, "isdir", lambda path: path == "/run/vpp")
    monkeypatch.setattr(Path, "is_dir", lambda path: str(path) == "/sys/class/net/eth3")
    monkeypatch.setattr(Path, "is_file", lambda _: False)

    def run(args, **_kwargs):
        if args[0].endswith("vyatta-op-cmd-wrapper"):
            return subprocess.CompletedProcess(args, 0, "set vpp settings interface eth3\n", "")
        assert args == ["systemctl", "is-active", "--quiet", "vpp.service"]
        return subprocess.CompletedProcess(args, returncode, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    exec(compile(source, "<fdo-check capability-json>", "exec"), {})
    assert json.loads(capsys.readouterr().out)["ports"][0]["state"] == state


def test_caam_check_counts_driver_fields(monkeypatch, capsys):
    import glob

    script = REPO_ROOT / "board" / "scripts" / "caam-check"
    source = script.read_text().split("exec python3 -I - <<'PY'\n", 1)[1].split("\nPY\n", 1)[0]
    monkeypatch.setattr(glob, "glob", lambda _: ["job-ring"])
    monkeypatch.setattr(Path, "is_file", lambda _: True)
    monkeypatch.setattr(
        Path,
        "read_text",
        lambda *_args, **_kwargs: (
            "name         : gcm(aes)\ndriver       : gcm-aes-caam\n\n"
            "name         : sha256\ndriver       : sha256-caam\n\n"
            "name         : caam-alias\ndriver       : generic\n"
        ),
    )
    exec(compile(source, "<caam-check capability-json>", "exec"), {})
    result = json.loads(capsys.readouterr().out)
    assert result["available"] is True
    assert result["caam_algorithms"] == 2
