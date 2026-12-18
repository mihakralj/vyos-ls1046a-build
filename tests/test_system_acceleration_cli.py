#!/usr/bin/env python3
"""Host tests for T-FR-X4 (`show system acceleration`) op-mode CLI and XML."""

from __future__ import annotations

import importlib.util
import json
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
XML_PATH = ROOT / "data/vyos-1x-files/op-mode-definitions/show-system-acceleration.xml.in"
SCRIPT_PATH = ROOT / "data/vyos-1x-files/src/op_mode/show_system_acceleration.py"
CAP_PATH = ROOT / "data/vyos-1x-files/python/vyos/frontier_capability.py"


def _load_cap():
    spec = importlib.util.spec_from_file_location("frontier_capability", CAP_PATH)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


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
