#!/usr/bin/env python3
"""Host tests for T-FR-X4 (`show system acceleration`) op-mode CLI and XML."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
from types import ModuleType
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
XML_PATH = ROOT / "data/vyos-1x-files/op-mode-definitions/show-system-acceleration.xml.in"
SCRIPT_PATH = ROOT / "data/vyos-1x-files/src/op_mode/show_system_acceleration.py"
CAP_PATH = ROOT / "data/vyos-1x-files/python/vyos/frontier_capability.py"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _load_cap():
    return _load("frontier_capability", CAP_PATH)


def test_prefers_the_installed_capability_module(monkeypatch):
    script = _load("show_system_acceleration", SCRIPT_PATH)
    vyos = ModuleType("vyos")
    vyos.frontier_capability = _load_cap()
    monkeypatch.setitem(sys.modules, "vyos", vyos)
    assert script._load_capability_module() is vyos.frontier_capability


def test_reports_missing_capability_loader(monkeypatch):
    script = _load("show_system_acceleration", SCRIPT_PATH)
    monkeypatch.setitem(sys.modules, "vyos", ModuleType("vyos"))
    monkeypatch.setattr(script.importlib.util, "spec_from_file_location", lambda *_: None)
    with pytest.raises(RuntimeError, match="Unable to load frontier_capability"):
        script._load_capability_module()


def test_xml_definition_well_formed_and_complete():
    tree = ET.parse(XML_PATH)
    root = tree.getroot()
    assert root.tag == "interfaceDefinition"
    accel = root.find("./node[@name='show']/children/node[@name='system']/children/node[@name='acceleration']")
    assert accel is not None
    cmd = accel.findtext("command")
    assert "show_system_acceleration.py --action=summary" in cmd

    leaves = {
        leaf.attrib["name"]: leaf.findtext("command")
        for leaf in accel.findall("./children/leafNode")
    }
    assert "capabilities" in leaves
    assert "--action=capabilities" in leaves["capabilities"]
    assert "json" in leaves
    assert "--action=json" in leaves["json"]


def test_summary_capabilities_and_json_render(tmp_path):
    cap = _load_cap()
    port = cap.build_fdo_port(
        "eth3",
        families=("ipv4", "ipv6"),
        counters={
            "hw_flows_active": 42,
            "hw_flows_max": 65536,
            "hw_packets": 100000,
            "hw_bytes": 64000000,
            "sw_fallback_packets": 12,
            "insert_errors": 0,
            "delete_errors": 0,
        },
        raw_fallbacks={"frag-guard": 12},
    )
    doc = cap.build_capability_document(
        board_id="ls1046a-mono",
        backend_id="fdo-dpaa1",
        driver="fdo",
        version="6.18.60-vyos",
        firmware="210.10.1",
        backend_state="active",
        ports=[port],
    )
    in_file = tmp_path / "cap.json"
    in_file.write_text(json.dumps(doc), encoding="utf-8")

    # Summary mode
    r_sum = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--action=summary", f"--input-json={in_file}"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Backend:        fdo-dpaa1" in r_sum.stdout
    assert "eth3" in r_sum.stdout
    assert "42/65536" in r_sum.stdout
    assert "mtu_or_frag=12" in r_sum.stdout

    # Capabilities mode
    r_cap = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--action=capabilities", f"--input-json={in_file}"],
        capture_output=True,
        text=True,
        check=True,
    )
    assert "Port eth3" in r_cap.stdout
    assert "routed_unicast" in r_cap.stdout

    # JSON mode
    r_json = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--action=json", f"--input-json={in_file}"],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(r_json.stdout)
    assert cap.validate_capability_document(parsed) == []
    assert parsed["backend"]["id"] == "fdo-dpaa1"


def test_missing_probe_falls_back_to_kernel_sw(tmp_path):
    cap = _load_cap()
    missing = tmp_path / "nonexistent-probe"
    r = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--action=json", f"--probe-bin={missing}"],
        capture_output=True,
        text=True,
        check=True,
    )
    parsed = json.loads(r.stdout)
    assert cap.validate_capability_document(parsed) == []
    assert parsed["backend"]["id"] == "kernel-sw"
    assert parsed["backend"]["state"] == "idle"


def test_invalid_capability_json_fails_closed(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"schema_version": 999, "backend": {"id": "bogus"}}), encoding="utf-8")
    r = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--action=summary", f"--input-json={bad}"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert r.returncode == 1
    assert "validation failed" in r.stderr


def _run_probe(tmp_path, body, action):
    probe = tmp_path / "probe"
    probe.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    probe.chmod(0o700)
    return subprocess.run(
        [sys.executable, str(SCRIPT_PATH), f"--action={action}", f"--probe-bin={probe}"],
        capture_output=True, text=True, timeout=15,
    )


def test_probe_supplies_degraded_backend_status(tmp_path):
    cap = _load_cap()
    doc = cap.build_capability_document(
        board_id="ls1046a-mono", backend_id="fdo-dpaa1", driver="fdo",
        version="6.18.60-vyos", firmware="210.10.1", backend_state="degraded",
        degraded_reason="hardware unavailable", ports=[],
    )
    result = _run_probe(
        tmp_path, '[ "$1" = "--capability-json" ] || exit 2\n'
        f"cat <<'DOC'\n{json.dumps(doc)}\nDOC\n", "summary",
    )
    assert result.returncode == 0, result.stderr
    assert "Degraded:       hardware unavailable" in result.stdout
    assert "Ports: none" in result.stdout


def test_live_caam_adapter_updates_ipsec_feature(tmp_path):
    script = _load("show_system_acceleration_caam", SCRIPT_PATH)
    cap = _load_cap()
    port = cap.build_fdo_port("eth3", families=("ipv4", "ipv6"), caam_live=True)
    doc = cap.build_capability_document(
        board_id="ls1046a", backend_id="fdo-dpaa1", driver="fdo",
        version="2.1.0", firmware="210.10.1", backend_state="active", ports=[port],
    )
    input_json = tmp_path / "cap.json"
    input_json.write_text(json.dumps(doc))
    caam = tmp_path / "caam-check"
    caam.write_text("#!/bin/sh\ncat <<'JSON'\n{\"available\": false, \"job_rings\": 0}\nJSON\n")
    caam.chmod(0o700)
    result = script.load_capability_document(
        cap,
        input_json=str(input_json),
        caam_probe_bin=str(caam),
    )
    assert result["ports"][0]["features"]["ipsec_esp"] == "unsupported"


@pytest.mark.parametrize("state", ["idle", "blocked", "unsupported"])
def test_caam_presence_does_not_activate_ipsec(state):
    script = _load("show_system_acceleration_caam_presence", SCRIPT_PATH)
    doc = {"ports": [{"owner": "kernel-sw", "features": {"ipsec_esp": state}}]}
    script.apply_caam_adapter(doc, {"available": True})
    assert doc["ports"][0]["features"]["ipsec_esp"] == state


def test_vpp_adapter_replaces_duplicate_port_owner(tmp_path):
    script = _load("show_system_acceleration_vpp", SCRIPT_PATH)
    cap = _load_cap()
    fdo_port = cap.build_fdo_port("eth3", families=("ipv4", "ipv6"))
    base = cap.build_capability_document(
        board_id="ls1046a", backend_id="fdo-dpaa1", driver="fdo",
        version="2.1.0", firmware="210.10.1", backend_state="active", ports=[fdo_port],
    )
    vpp_port = cap.build_vpp_port("eth3")
    vpp_doc = cap.build_capability_document(
        board_id="ls1046a", backend_id="vpp-afxdp", driver="vpp",
        version="26.10", firmware="none", backend_state="active", ports=[vpp_port],
    )
    merged = script.apply_vpp_adapter(base, vpp_doc)
    assert len(merged["ports"]) == 1
    assert merged["ports"][0]["owner"] == "vpp-afxdp"


@pytest.mark.parametrize(("action", "expected"), [
    ("summary", "Ports: none"),
    ("capabilities", "No accelerated ports reported."),
])
def test_missing_probe_renders_no_ports(tmp_path, action, expected):
    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), f"--action={action}",
         f"--probe-bin={tmp_path / 'missing'}"],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 0, result.stderr
    assert expected in result.stdout


@pytest.mark.parametrize(("body", "error"), [
    ("echo 'not ready' >&2; exit 7\n", "backend probe failed (rc=7): not ready"),
    ("exit 0\n", "backend probe failed (rc=0)"),
    ("echo '{not-json'\n", "Expecting property name"),
    ("echo '{}'\n", "capability schema validation failed"),
])
def test_probe_failure_is_not_reported_as_software_fallback(tmp_path, body, error):
    result = _run_probe(tmp_path, body, "json")
    assert result.returncode == 1
    assert error in result.stderr
    assert result.stdout == ""


def test_input_rejects_parent_segments_even_when_file_exists(tmp_path):
    (tmp_path / "child").mkdir()
    data = tmp_path / "doc.json"
    data.write_text("{}", encoding="utf-8")
    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), f"--input-json={tmp_path / 'child' / '..' / data.name}"],
        capture_output=True, text=True, timeout=5,
    )
    assert result.returncode == 1
    assert "must not contain parent traversal segments" in result.stderr


@pytest.mark.parametrize("option", [
    "--input-json=/tmp/input.json",
    "--probe-bin=/tmp/probe",
    "--caam-probe-bin=/tmp/probe",
    "--vpp-probe-bin=/tmp/probe",
])
def test_privileged_cli_rejects_test_overrides(monkeypatch, capsys, option):
    script = _load("show_system_acceleration_privileged", SCRIPT_PATH)
    monkeypatch.setattr(script.os, "geteuid", lambda: 0)
    monkeypatch.setattr(
        script, "_load_capability_module",
        lambda: pytest.fail("privileged override reached capability loading"),
    )
    assert script.main([option]) == 1
    assert "overrides are unavailable when running as root" in capsys.readouterr().err


def test_privileged_cli_allows_default_probe(monkeypatch, capsys):
    script = _load("show_system_acceleration_privileged_default", SCRIPT_PATH)
    monkeypatch.setattr(script.os, "geteuid", lambda: 0)
    monkeypatch.setattr(script, "_load_capability_module", lambda: object())
    monkeypatch.setattr(script, "load_capability_document", lambda *args, **kwargs: {})
    assert script.main(["--action=json"]) == 0
    assert json.loads(capsys.readouterr().out) == {}
