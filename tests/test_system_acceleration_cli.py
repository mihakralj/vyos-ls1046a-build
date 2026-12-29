"""Host tests for T-FR-X4 (`show system acceleration`) op-mode CLI and XML."""

from __future__ import annotations

import importlib.util
import json
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from types import ModuleType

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
        raw_fallbacks={"admission-gate": 12},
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
    monkeypatch.setattr(script, "load_capability_document", lambda _cap_mod, **_kwargs: doc)

    assert script.main(["--action=summary"]) == 0
    summary = capsys.readouterr().out
    assert "Backend:        fdo-dpaa1" in summary
    assert "eth3" in summary
    assert "42/65536" in summary
    assert "packet_gate_warmup=12" in summary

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


VPP_CHECK = ROOT / "board/scripts/vpp-check"
CAAM_CHECK = ROOT / "board/scripts/caam-check"
SMOKETEST_PATH = (
    ROOT / "data/vyos-1x-files/smoketest/scripts/cli/test_op-mode_show_system_acceleration.py"
)


def _fdo_doc(cap, *, caam_live=True):
    return cap.build_capability_document(
        board_id="ls1046a", backend_id="fdo-dpaa1", driver="fdo",
        version="2.1.0", firmware="210.10.1", backend_state="active",
        ports=[
            cap.build_fdo_port("eth3", families=("ipv4", "ipv6"), caam_live=caam_live),
            cap.build_fdo_port("eth4", families=("ipv4",), caam_live=caam_live),
        ],
    )


def _vpp_doc(cap, *ifnames):
    return cap.build_capability_document(
        board_id="ls1046a", backend_id="vpp-afxdp", driver="vpp",
        version="26.10", firmware="none", backend_state="active",
        ports=[cap.build_vpp_port(name) for name in ifnames],
    )


def _json_probe(tmp_path, name, payload, *, rc=0):
    probe = tmp_path / name
    body = payload if isinstance(payload, str) else json.dumps(payload)
    probe.write_text(
        "#!/bin/sh\n"
        '[ "$1" = "--capability-json" ] || exit 2\n'
        f"cat <<'DOC'\n{body}\nDOC\nexit {rc}\n",
        encoding="utf-8",
    )
    probe.chmod(0o700)
    return str(probe)


def _default_cli(monkeypatch, tmp_path, *, fdo, caam, vpp):
    script = _load("show_system_acceleration_default_cli", SCRIPT_PATH)
    cap = _load_cap()
    monkeypatch.setattr(script, "_load_capability_module", lambda: cap)
    monkeypatch.setattr(script, "DEFAULT_PROBE_BIN", fdo)
    monkeypatch.setattr(script, "DEFAULT_CAAM_PROBE_BIN", caam, raising=False)
    monkeypatch.setattr(script, "DEFAULT_VPP_PROBE_BIN", vpp, raising=False)
    return script, cap


def test_default_cli_merges_caam_and_vpp_probes(monkeypatch, tmp_path, capsys):
    cap = _load_cap()
    script, cap = _default_cli(
        monkeypatch, tmp_path,
        fdo=_json_probe(tmp_path, "fdo-check", _fdo_doc(cap)),
        caam=_json_probe(tmp_path, "caam-check", {"available": False, "job_rings": 0}),
        vpp=_json_probe(tmp_path, "vpp-check", _vpp_doc(cap, "eth4")),
    )
    assert script.main(["--action=json"]) == 0
    out = capsys.readouterr()
    doc = json.loads(out.out)
    assert cap.validate_capability_document(doc) == []
    ports = {p["ifname"]: p for p in doc["ports"]}
    assert ports["eth3"]["owner"] == "fdo-dpaa1"
    assert ports["eth3"]["features"]["ipsec_esp"] == "unsupported"
    assert ports["eth4"]["owner"] == "vpp-afxdp"
    assert out.err == ""


def test_default_cli_skips_absent_caam_and_vpp_probes(monkeypatch, tmp_path, capsys):
    cap = _load_cap()
    fdo_doc = _fdo_doc(cap)
    script, cap = _default_cli(
        monkeypatch, tmp_path,
        fdo=_json_probe(tmp_path, "fdo-check", fdo_doc),
        caam=str(tmp_path / "missing-caam-check"),
        vpp=str(tmp_path / "missing-vpp-check"),
    )
    assert script.main(["--action=json"]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == fdo_doc
    assert out.err == ""


@pytest.mark.parametrize("broken", ["caam-rc", "caam-shape", "vpp-json", "vpp-schema"])
def test_default_cli_fails_soft_on_broken_adapter_probe(monkeypatch, tmp_path, capsys, broken):
    cap = _load_cap()
    fdo_doc = _fdo_doc(cap)
    caam = {"available": False}
    vpp = _vpp_doc(cap, "eth4")
    caam_rc = 0
    if broken == "caam-rc":
        caam_rc = 1
    elif broken == "caam-shape":
        caam = {"available": "no"}
    elif broken == "vpp-json":
        vpp = "{not-json"
    else:
        vpp = {"schema_version": 999}
    script, cap = _default_cli(
        monkeypatch, tmp_path,
        fdo=_json_probe(tmp_path, "fdo-check", fdo_doc),
        caam=_json_probe(tmp_path, "caam-check", caam, rc=caam_rc),
        vpp=_json_probe(tmp_path, "vpp-check", vpp),
    )
    assert script.main(["--action=json"]) == 0
    out = capsys.readouterr()
    doc = json.loads(out.out)
    assert cap.validate_capability_document(doc) == []
    adapter = broken.split("-", 1)[0]
    assert f"warning: {adapter.upper()} adapter skipped" in out.err
    ports = {p["ifname"]: p for p in doc["ports"]}
    if adapter == "caam":
        assert ports["eth4"]["owner"] == "vpp-afxdp"
        assert ports["eth3"]["features"]["ipsec_esp"] == "active"
    else:
        assert ports["eth4"]["owner"] == "fdo-dpaa1"
        assert ports["eth3"]["features"]["ipsec_esp"] == "unsupported"


def test_default_cli_main_probe_failure_still_fails_closed(monkeypatch, tmp_path, capsys):
    cap = _load_cap()
    script, _ = _default_cli(
        monkeypatch, tmp_path,
        fdo=_json_probe(tmp_path, "fdo-check", "{}"),
        caam=_json_probe(tmp_path, "caam-check", {"available": True}),
        vpp=_json_probe(tmp_path, "vpp-check", _vpp_doc(cap)),
    )
    assert script.main(["--action=json"]) == 1
    assert "capability schema validation failed" in capsys.readouterr().err


def _vpp_check_source():
    text = VPP_CHECK.read_text(encoding="utf-8")
    assert "exec python3 -I -c '\n" in text
    return text.split("exec python3 -I -c '\n", 1)[1].split("\n' \"$0\"", 1)[0]


def test_vpp_check_capability_json_executes_and_validates(tmp_path):
    import subprocess

    result = subprocess.run(
        ["bash", str(VPP_CHECK), "--capability-json"],
        cwd=tmp_path, capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    doc = json.loads(result.stdout)
    assert _load_cap().validate_capability_document(doc) == []
    assert doc["backend"]["id"] == "vpp-afxdp"


def test_fdo_check_capability_json_non_ls1046a_and_partial_ynl(monkeypatch, tmp_path, capsys):
    import os
    import subprocess

    fdo_check = ROOT / "board/scripts/fdo-check"
    result = subprocess.run(
        ["bash", str(fdo_check), "--capability-json"],
        cwd=tmp_path, capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    doc = json.loads(result.stdout)
    cap = _load_cap()
    assert cap.validate_capability_document(doc) == []
    assert doc["backend"]["id"] in ("kernel-sw", "fdo-dpaa1")

    text = fdo_check.read_text(encoding="utf-8")
    src = text.split("exec python3 -I -c '\n", 1)[1].split("\n' \"$0\"", 1)[0]
    monkeypatch.setitem(sys.modules, "frontier_capability", cap)
    monkeypatch.setattr(sys, "argv", ["python3", str(fdo_check)])
    monkeypatch.setattr(os, "access", lambda *_: True)

    orig_is_dir = Path.is_dir
    orig_is_file = Path.is_file
    orig_read_bytes = Path.read_bytes
    monkeypatch.setattr(
        Path, "is_file",
        lambda self: True if str(self) == "/proc/device-tree/compatible" else orig_is_file(self),
    )
    monkeypatch.setattr(
        Path, "read_bytes",
        lambda self: b"fsl,ls1046a\x00" if str(self) == "/proc/device-tree/compatible" else orig_read_bytes(self),
    )
    monkeypatch.setattr(
        Path, "is_dir",
        lambda self: True if str(self) in ("/sys/module/fdo", "/sys/class/net/eth3", "/sys/class/net/eth4") else False if str(self).startswith("/sys/class/net/eth") else orig_is_dir(self),
    )

    def run(args, **_kwargs):
        if args[0].endswith("vyatta-op-cmd-wrapper"):
            return subprocess.CompletedProcess(
                args, 0,
                "set interfaces ethernet eth3 offload ipv4\n"
                "set interfaces ethernet 'eth4' offload 'ipv4'\n"
                "set vpp settings interface 'eth4'\n",
                "",
            )
        if args[0].endswith("/ynl") and "get-info" in args:
            return subprocess.CompletedProcess(args, 0, json.dumps({"info": {"num-flows": 3, "max-flows": 64}}), "")
        if args[0].endswith("/ynl") and "get-port-stats" in args:
            return subprocess.CompletedProcess(
                args, 0,
                json.dumps({"ifname": "eth3", "hw-rx-packets": 5, "hw-tx-packets": 7, "hw-rx-bytes": 100, "hw-tx-bytes": 200}),
                "",
            )
        return subprocess.CompletedProcess(args, 0, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    exec(compile(src, "<fdo-check capability-json>", "exec"), {})  # noqa: S102
    parsed = json.loads(capsys.readouterr().out)
    assert cap.validate_capability_document(parsed) == []
    assert parsed["board_id"] == "ls1046a"
    assert parsed["backend"]["firmware"] == "unknown"
    assert parsed["backend"]["flows"] == {"active": 3, "max": 64}
    by_if = {p["ifname"]: p for p in parsed["ports"]}
    assert by_if["eth3"]["counters"]["hw_packets"] == 12
    assert by_if["eth4"]["owner"] == "vpp-afxdp"


@pytest.mark.parametrize(("returncode", "state"), [(0, "active"), (3, "degraded")])
def test_vpp_check_maps_configured_vpp_interfaces(monkeypatch, capsys, returncode, state):
    import os
    import subprocess

    cap = _load_cap()
    monkeypatch.setitem(sys.modules, "frontier_capability", cap)
    monkeypatch.setattr(sys, "argv", ["python3", str(VPP_CHECK)])
    monkeypatch.setattr(os, "access", lambda *_: True)

    def run(args, **_kwargs):
        if args[0].endswith("vyatta-op-cmd-wrapper"):
            return subprocess.CompletedProcess(
                args, 0,
                "set interfaces ethernet eth0 address 'dhcp'\n"
                "set vpp settings interface eth3\n"
                "set vpp settings interface eth3 driver 'xdp'\n"
                "set vpp settings interface 'eth4'\n",
                "",
            )
        if args[0] == "systemctl":
            assert args == ["systemctl", "is-active", "--quiet", "vpp.service"]
            return subprocess.CompletedProcess(args, returncode, "", "")
        return subprocess.CompletedProcess(args, 1, "", "")

    monkeypatch.setattr(subprocess, "run", run)
    exec(compile(_vpp_check_source(), "<vpp-check capability-json>", "exec"), {})  # noqa: S102
    doc = json.loads(capsys.readouterr().out)
    assert cap.validate_capability_document(doc) == []
    assert [p["ifname"] for p in doc["ports"]] == ["eth3", "eth4"]
    assert {p["owner"] for p in doc["ports"]} == {"vpp-afxdp"}
    assert {p["state"] for p in doc["ports"]} == {state}
    assert doc["backend"]["state"] == state


def test_caam_check_capability_json_ignores_working_directory_modules(tmp_path):
    import subprocess

    (tmp_path / "json.py").write_text('raise RuntimeError("untrusted module loaded")\n')
    result = subprocess.run(
        ["bash", str(CAAM_CHECK), "--capability-json"],
        cwd=tmp_path, capture_output=True, text=True, timeout=15, check=False,
    )
    assert result.returncode == 0, result.stderr
    assert isinstance(json.loads(result.stdout)["available"], bool)


def _run_smoketest(monkeypatch, tmp_path, *, caam_available, vpp_ifaces):
    import contextlib
    import io
    import unittest

    cap = _load_cap()
    script, cap = _default_cli(
        monkeypatch, tmp_path,
        fdo=_json_probe(tmp_path, "fdo-check", _fdo_doc(cap)),
        caam=_json_probe(tmp_path, "caam-check", {"available": caam_available}),
        vpp=_json_probe(tmp_path, "vpp-check", _vpp_doc(cap, *vpp_ifaces)),
    )

    class _TestCase(unittest.TestCase):
        def op_mode(self, path):
            assert path[:3] == ["show", "system", "acceleration"]
            action = path[3] if len(path) > 3 else "summary"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                assert script.main([f"--action={action}"]) == 0
            return buf.getvalue().rstrip("\n")

    class _Query:
        def list_nodes(self, path):
            assert path == ["vpp", "settings", "interface"]
            return list(vpp_ifaces)

    shim = ModuleType("base_vyostest_shim")
    shim.VyOSUnitTestSHIM = type("VyOSUnitTestSHIM", (), {"TestCase": _TestCase})
    vyos = ModuleType("vyos")
    vyos.frontier_capability = cap
    configquery = ModuleType("vyos.configquery")
    configquery.ConfigTreeQuery = _Query
    monkeypatch.setitem(sys.modules, "base_vyostest_shim", shim)
    monkeypatch.setitem(sys.modules, "vyos", vyos)
    monkeypatch.setitem(sys.modules, "vyos.frontier_capability", cap)
    monkeypatch.setitem(sys.modules, "vyos.configquery", configquery)
    smoke = _load("smoketest_show_system_acceleration", SMOKETEST_PATH)
    monkeypatch.setattr(smoke, "CAAM_PROBE", script.DEFAULT_CAAM_PROBE_BIN)
    suite = unittest.defaultTestLoader.loadTestsFromModule(smoke)
    result = unittest.TestResult()
    suite.run(result)
    return suite, result


@pytest.mark.parametrize(("caam_available", "vpp_ifaces"), [(False, ("eth4",)), (True, ())])
def test_smoketest_expectations_pass_on_default_wiring(
    monkeypatch, tmp_path, caam_available, vpp_ifaces
):
    import os

    assert os.access(SMOKETEST_PATH, os.X_OK)
    suite, result = _run_smoketest(
        monkeypatch, tmp_path, caam_available=caam_available, vpp_ifaces=vpp_ifaces
    )
    assert suite.countTestCases() >= 4
    assert result.errors == [] and result.failures == []
    skipped = {test.id().rsplit(".", 1)[1] for test, _ in result.skipped}
    if caam_available:
        assert skipped == {"test_caam_unavailable_disables_ipsec", "test_vpp_interfaces_owned_by_vpp"}
    else:
        assert skipped == set()
