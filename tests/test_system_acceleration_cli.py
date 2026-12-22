#!/usr/bin/env python3
"""Host tests for T-FR-X4 (`show system acceleration`) op-mode CLI and XML."""

from __future__ import annotations

import importlib.util
import json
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


def test_summary_capabilities_and_json_render(monkeypatch, capsys):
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
    script = _load("show_system_acceleration_render", SCRIPT_PATH)
    monkeypatch.setattr(script, "_load_capability_module", lambda: cap)
    monkeypatch.setattr(script, "load_capability_document", lambda _cap_mod: doc)

    assert script.main(["--action=summary"]) == 0
    summary = capsys.readouterr().out
    assert "Backend:        fdo-dpaa1" in summary
    assert "eth3" in summary
    assert "42/65536" in summary
    assert "mtu_or_frag=12" in summary

    assert script.main(["--action=capabilities"]) == 0
    capabilities = capsys.readouterr().out
    assert "Port eth3" in capabilities
    assert "routed_unicast" in capabilities

    assert script.main(["--action=json"]) == 0
    parsed = json.loads(capsys.readouterr().out)
    assert cap.validate_capability_document(parsed) == []
    assert parsed["backend"]["id"] == "fdo-dpaa1"


def test_missing_probe_falls_back_to_kernel_sw(tmp_path):
    cap = _load_cap()
    missing = tmp_path / "nonexistent-probe"
    script = _load("show_system_acceleration_missing_probe", SCRIPT_PATH)
    doc = script.load_capability_document(
        cap, probe_cmd=(str(missing), "--capability-json")
    )
    assert cap.validate_capability_document(doc) == []
    assert doc["backend"]["id"] == "kernel-sw"
    assert doc["backend"]["state"] == "idle"


def test_invalid_capability_json_fails_closed(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text(json.dumps({"schema_version": 999, "backend": {"id": "bogus"}}), encoding="utf-8")
    script = _load("show_system_acceleration_invalid_json", SCRIPT_PATH)
    with pytest.raises(ValueError, match="capability schema validation failed"):
        script.load_capability_document(_load_cap(), input_json=str(bad))


def _write_probe(tmp_path, body):
    probe = tmp_path / "probe"
    probe.write_text("#!/bin/sh\n" + body, encoding="utf-8")
    probe.chmod(0o700)
    return str(probe)


def test_probe_supplies_degraded_backend_status(tmp_path):
    cap = _load_cap()
    doc = cap.build_capability_document(
        board_id="ls1046a-mono", backend_id="fdo-dpaa1", driver="fdo",
        version="6.18.60-vyos", firmware="210.10.1", backend_state="degraded",
        degraded_reason="hardware unavailable", ports=[],
    )
    script = _load("show_system_acceleration_degraded_probe", SCRIPT_PATH)
    probe = _write_probe(
        tmp_path,
        '[ "$1" = "--capability-json" ] || exit 2\n'
        f"cat <<'DOC'\n{json.dumps(doc)}\nDOC\n",
    )
    result = script.load_capability_document(
        _load_cap(), probe_cmd=(probe, "--capability-json")
    )
    summary = script.format_summary(result)
    assert "Degraded:       hardware unavailable" in summary
    assert "Ports: none" in summary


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
    script = _load("show_system_acceleration_missing_probe_render", SCRIPT_PATH)
    result = script.load_capability_document(
        _load_cap(), probe_cmd=(str(tmp_path / "missing"), "--capability-json")
    )
    rendered = (
        script.format_capabilities(result)
        if action == "capabilities"
        else script.format_summary(result)
    )
    assert expected in rendered


@pytest.mark.parametrize(("body", "error", "exception_type"), [
    pytest.param(
        "echo 'not ready' >&2; exit 7\n",
        "backend probe failed (rc=7): not ready",
        RuntimeError,
    ),
    pytest.param("exit 0\n", "backend probe failed (rc=0)", RuntimeError),
    pytest.param("echo '{not-json'\n", "Expecting property name", json.JSONDecodeError),
    pytest.param("echo '{}'\n", "capability schema validation failed", ValueError),
])
def test_probe_failure_is_not_reported_as_software_fallback(
    tmp_path, body, error, exception_type
):
    script = _load("show_system_acceleration_probe_failure", SCRIPT_PATH)
    probe = _write_probe(tmp_path, body)
    with pytest.raises(exception_type) as exc_info:
        script.load_capability_document(
            _load_cap(), probe_cmd=(probe, "--capability-json")
        )
    assert error in str(exc_info.value)


def test_input_rejects_parent_segments_even_when_file_exists(tmp_path):
    (tmp_path / "child").mkdir()
    data = tmp_path / "doc.json"
    data.write_text("{}", encoding="utf-8")
    script = _load("show_system_acceleration_parent_path", SCRIPT_PATH)
    with pytest.raises(ValueError, match="input_json path must not contain parent traversal segments"):
        script.load_capability_document(
            _load_cap(), input_json=str(tmp_path / "child" / ".." / data.name)
        )


@pytest.mark.parametrize("option", [
    "--input-json=/tmp/input.json",
    "--probe-bin=/tmp/probe",
    "--caam-probe-bin=/tmp/probe",
    "--vpp-probe-bin=/tmp/probe",
])
def test_cli_rejects_runtime_path_overrides(capsys, option):
    script = _load("show_system_acceleration_path_override", SCRIPT_PATH)
    with pytest.raises(SystemExit) as exc_info:
        script.main([option])
    assert exc_info.value.code == 2
    assert "unrecognized arguments" in capsys.readouterr().err


def test_privileged_cli_allows_default_probe(monkeypatch, capsys):
    script = _load("show_system_acceleration_privileged_default", SCRIPT_PATH)
    monkeypatch.setattr(script.os, "geteuid", lambda: 0)
    monkeypatch.setattr(script, "_load_capability_module", lambda: object())
    monkeypatch.setattr(script, "load_capability_document", lambda *args, **kwargs: {})
    assert script.main(["--action=json"]) == 0
    assert json.loads(capsys.readouterr().out) == {}
