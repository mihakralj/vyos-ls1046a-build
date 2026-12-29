"""Host tests for board/scripts/frontier-telemetry.py (T-FR-X5 drop telemetry)."""

from __future__ import annotations

import builtins
import errno
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
COLLECTOR_PATH = ROOT / "board/scripts/frontier-telemetry.py"

ETHTOOL_ETH3 = """NIC statistics:
     interrupts [CPU 0]: 10
     interrupts [TOTAL]: 40
     rx dropped [CPU 0]: 1
     rx dropped [TOTAL]: 7
     bpool [TOTAL]: 483
     rx dma error: 2
     rx frame physical error: 0
     rx frame size error: 1
     rx header error: 0
     qman cg_tdrop: 11
     qman wred: 13
     qman error cond: 0
     qman early window: 0
     qman late window: 0
     qman fq tdrop: 3
     qman fq retired: 0
     qman orp disabled: 0
     congestion time (ms): 900
     entered congestion: 4
     congested (0/1): 1
     bmi_rx_frames: 100000
     bmi_rx_bad: 5
     bmi_rx_large: 6
     bmi_rx_filtered: 7
     bmi_rx_discard: 8
     bmi_rx_dma_err: 0
     bmi_rx_out_of_buffers: 4294967295
     bmi_tx_frames: 99999
     bmi_tx_discard: 9
"""

TC_JSON = json.dumps([
    {"kind": "mq", "handle": "0:", "dev": "eth3", "root": True,
     "bytes": 0, "packets": 0, "drops": 17, "overlimits": 0, "requeues": 0,
     "backlog": 0, "qlen": 0},
    {"kind": "fq_codel", "handle": "0:", "dev": "eth3", "parent": ":1", "drops": 9},
    {"kind": "fq_codel", "handle": "0:", "dev": "eth3", "parent": ":2", "drops": 8},
    {"kind": "htb", "handle": "1:", "dev": "eth4", "root": True, "offloaded": True,
     "bytes": 0, "packets": 0, "drops": 2, "overlimits": 0, "requeues": 0,
     "backlog": 0, "qlen": 0},
])

DEVLINK_JSON = json.dumps({"trap": {"platform/1ae0000.ethernet": [
    {"name": "ttl_value_is_too_small", "type": "exception", "generic": True,
     "action": "trap", "group": "l3_exceptions",
     "stats": {"rx": {"bytes": 640, "packets": 10, "dropped": 0}}},
    {"name": "source_mac_is_multicast", "type": "drop", "generic": True,
     "action": "drop", "group": "l2_drops",
     "stats": {"rx": {"bytes": 64, "packets": 1, "dropped": 0}}},
    {"name": "rx_out_of_buffers", "type": "drop", "generic": False,
     "action": "drop", "group": "buffer_drops",
     "stats": {"rx": {"bytes": 0, "packets": 0, "dropped": 21}}},
]}})

FDO_INFO = {
    "num-flows": 12,
    "max-flows": 65536,
    "unresolved-flows": 1,
    "fallback": {
        "admission-gate": 18,
        "policy-fenced": 0,
        "unsupported-proto": 2,
        "unsupported-action": 8,
        "neigh-unresolved": 3,
        "port-unengaged": 4,
        "max-flows": 0,
        "hw-error": 1,
    },
}


DPAA_COUNTERS_ETH3 = """fmbm_rstc_en 1
fmbm_rfrc 100000
fmbm_rbfc 5
fmbm_rlfc 6
fmbm_rffc 7
fmbm_rfdc 8
fmbm_rfldec 0
fmbm_rodc 4294967295
fmbm_tstc_en 1
fmbm_tfrc 99999
fmbm_tfdc 9
fmbm_tfledc 0
fmbm_tfufdc 1
rx_err_dme 2
rx_err_fpe 0
rx_err_fse 1
rx_err_phe 0
ern_cg_tdrop 11
ern_wred 13
ern_err_cond 0
ern_early_window 0
ern_late_window 0
ern_fq_tdrop 3
ern_fq_retired 0
ern_orp_zero 0
"""


def _load():
    spec = importlib.util.spec_from_file_location("frontier_telemetry", COLLECTOR_PATH)
    assert spec and spec.loader, f"collector missing: {COLLECTOR_PATH}"
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


@pytest.fixture
def board_root(tmp_path: Path) -> Path:
    root = tmp_path / "root"
    _write(root / "proc/sys/kernel/random/boot_id", "f1684e13-983e-457e-a4bd-7004ea964bbf\n")
    _write(root / "proc/net/softnet_stat",
           "0000a000 00000005 00000002 00000000 00000000 00000000 00000000 00000000"
           " 00000000 00000000 00000000 00000000 00000000\n"
           "0000b000 00000000 00000001 00000000 00000000 00000000 00000000 00000000"
           " 00000000 00000000 00000000 00000000 00000001\n")
    for ifname, phys in (("eth3", True), ("eth4", True), ("lo", False), ("br0", False)):
        base = root / "sys/class/net" / ifname
        stats = {"rx_dropped": 7, "tx_dropped": 2, "rx_missed_errors": 0,
                 "rx_fifo_errors": 0, "rx_over_errors": 0, "rx_crc_errors": 1,
                 "rx_length_errors": 0, "rx_frame_errors": 0, "tx_fifo_errors": 3,
                 "tx_aborted_errors": 0, "tx_carrier_errors": 0, "rx_packets": 1000}
        for name, val in stats.items():
            _write(base / "statistics" / name, f"{val}\n")
        if phys:
            (base / "device").mkdir(parents=True)
    _write(root / "sys/class/net/eth3/dpaa_counters", DPAA_COUNTERS_ETH3)
    ctl = root / "sys/kernel/debug/1700000.crypto/ctl"
    for name, val in (("rq_dequeued", 42), ("ob_rq_encrypted", 20), ("ib_rq_decrypted", 22),
                      ("ob_bytes_encrypted", 2000), ("ob_bytes_protected", 2000),
                      ("ib_bytes_decrypted", 2200), ("ib_bytes_validated", 2200),
                      ("fault_addr", 0), ("fault_detail", 0), ("fault_status", 3),
                      ("qi_congested", 6)):
        _write(ctl / name, f"{val}\n")
    _write(ctl / "kek", "SECRET-KEY-MATERIAL")
    hw = root / "sys/class/hwmon/hwmon2"
    _write(hw / "name", "sfp_xfi0\n")
    for name, val in (("temp1_input", 41250), ("in0_input", 3300), ("curr1_input", 6),
                      ("power1_input", 562), ("power2_input", 498),
                      ("temp1_max_alarm", 0), ("power2_min_alarm", 1)):
        _write(hw / name, f"{val}\n")
    _write(root / "sys/class/hwmon/hwmon0/name", "cpu_thermal\n")
    (root / "sys/module/fdo").mkdir(parents=True)
    return root


class FakeRunner:
    def __init__(self, outputs: dict[tuple[str, ...], str | None]):
        self.outputs = outputs
        self.calls: list[tuple[str, ...]] = []

    def __call__(self, argv):
        argv = tuple(argv)
        self.calls.append(argv)
        return self.outputs.get(argv)


def _full_runner() -> FakeRunner:
    return FakeRunner({
        ("ethtool", "-S", "eth3"): ETHTOOL_ETH3,
        ("ethtool", "-S", "eth4"): "NIC statistics:\n     qman wred: 1\n",
        ("tc", "-s", "-j", "qdisc", "show"): TC_JSON,
        ("devlink", "-s", "-j", "trap", "show"): DEVLINK_JSON,
    })


def _metric(doc, name, **labels):
    hits = [m for m in doc["metrics"] if m["name"] == name
            and all(m["labels"].get(k) == v for k, v in labels.items())]
    assert len(hits) == 1, f"{name} {labels}: {hits}"
    return hits[0]


def test_full_fixture_collects_every_source(board_root):
    mod = _load()
    runner = _full_runner()
    doc = mod.collect(root=board_root, runner=runner, fdo_info=lambda: FDO_INFO)

    assert doc["schema"] == "frontier-telemetry/v1"
    assert doc["boot_id"] == "f1684e13-983e-457e-a4bd-7004ea964bbf"
    for src in ("netdev", "softnet", "tc", "devlink", "fdo", "caam", "sfp"):
        assert doc["sources"][src]["status"] == "available", (src, doc["sources"][src])

    m = _metric(doc, "frontier_drop_packets_total", source="netdev", interface="eth3",
                counter="rx_dropped")
    assert (m["value"], m["reason"], m["type"], m["unit"]) == (7, "stack_rx_drop", "counter", "packets")
    assert _metric(doc, "frontier_drop_packets_total", source="netdev", interface="eth3",
                   counter="tx_fifo_errors")["reason"] == "tx_enqueue_reject"
    assert not [m for m in doc["metrics"] if m["labels"].get("interface") == "lo"]

    assert _metric(doc, "frontier_drop_packets_total", source="softnet", cpu="0")["value"] == 5
    assert _metric(doc, "frontier_softnet_time_squeeze_total", cpu="1")["value"] == 1
    tc = _metric(doc, "frontier_drop_packets_total", source="tc", interface="eth4", qdisc="1:")
    assert (tc["value"], tc["labels"]["offloaded"], tc["reason"]) == (2, "true", "qdisc_drop")
    trap = _metric(doc, "frontier_devlink_trap_packets_total", trap="source_mac_is_multicast")
    assert (trap["value"], trap["reason"]) == (1, "devlink_trap")
    assert _metric(doc, "frontier_devlink_trap_packets_total",
                   trap="ttl_value_is_too_small")["reason"] == "devlink_exception"

    fb = _metric(doc, "frontier_offload_fallback_total", cause="unsupported-action")
    assert (fb["value"], fb["reason"]) == (8, "unsupported_feature")
    assert _metric(doc, "frontier_offload_fallback_total", cause="neigh-unresolved")["reason"] == "backend_fault"
    assert _metric(doc, "frontier_offload_flows", kind="active")["value"] == 12
    assert _metric(doc, "frontier_offload_flows", kind="max")["value"] == 65536

    assert _metric(doc, "frontier_crypto_fault_status", device="1700000.crypto")["value"] == 3
    assert _metric(doc, "frontier_crypto_qi_congested_total", device="1700000.crypto")["value"] == 6
    assert "SECRET" not in json.dumps(doc)

    assert _metric(doc, "frontier_sfp_temperature_celsius", sfp="sfp_xfi0")["value"] == pytest.approx(41.25)
    assert _metric(doc, "frontier_sfp_rx_power_watts", sfp="sfp_xfi0")["value"] == pytest.approx(498e-6)
    assert _metric(doc, "frontier_sfp_alarm", sfp="sfp_xfi0", alarm="power2_min_alarm")["value"] == 1
    assert not [m for m in doc["metrics"] if m["labels"].get("sfp") == "cpu_thermal"]


def test_dpaa_passive_counters_are_collected(board_root):
    mod = _load()
    doc = mod.collect(root=board_root, runner=_full_runner(), fdo_info=lambda: FDO_INFO)
    assert doc["sources"]["dpaa"]["status"] == "available"

    def drop(counter):
        return _metric(doc, "frontier_drop_packets_total", source="dpaa",
                       interface="eth3", counter=counter)

    rodc = drop("fmbm_rodc")
    assert (rodc["value"], rodc["reason"], rodc["width"]) == (4294967295, "rx_no_buffer", 32)
    assert (drop("fmbm_rfdc")["reason"], drop("fmbm_rfdc")["value"]) == ("rx_enqueue_reject", 8)
    assert drop("fmbm_rbfc")["reason"] == "rx_frame_error"
    assert drop("fmbm_rffc")["reason"] == "rx_classifier_discard"
    assert drop("fmbm_rfldec")["reason"] == "rx_dma_error"
    assert drop("fmbm_tfufdc")["reason"] == "tx_discard"
    ern = drop("ern_wred")
    assert (ern["value"], ern["reason"], ern["width"]) == (13, "qman_wred", 64)
    assert drop("ern_cg_tdrop")["reason"] == "qman_congestion"
    assert drop("ern_orp_zero")["reason"] == "qman_enqueue_reject"
    assert drop("rx_err_fse")["reason"] == "rx_frame_error"
    # FMBM_RLFC frames are truncated and still enqueued: not a drop.
    assert not [m for m in doc["metrics"] if m["labels"].get("counter") == "fmbm_rlfc"
                and m["name"] == "frontier_drop_packets_total"]
    assert _metric(doc, "frontier_port_frames_total", interface="eth3",
                   counter="fmbm_rlfc")["value"] == 6
    assert _metric(doc, "frontier_port_frames_total", interface="eth3",
                   counter="fmbm_rfrc")["width"] == 32
    assert _metric(doc, "frontier_bmi_counters_enabled", interface="eth3",
                   direction="rx")["value"] == 1
    assert not [m for m in doc["metrics"]
                if m["source"] == "dpaa" and m["labels"].get("interface") == "eth4"]
    text = mod.render_prometheus(doc)
    assert ('frontier_drop_packets_total{source="dpaa",interface="eth3",'
            'counter="fmbm_rodc",reason="rx_no_buffer"} 4294967295') in text


def test_dpaa_source_unavailable_without_kernel_export(board_root):
    mod = _load()
    (board_root / "sys/class/net/eth3/dpaa_counters").unlink()
    doc = mod.collect(root=board_root, runner=_full_runner(), fdo_info=lambda: FDO_INFO)
    assert doc["sources"]["dpaa"]["status"] == "unavailable"
    assert "dpaa_counters" in doc["sources"]["dpaa"]["detail"]


def test_dpaa_disabled_bmi_counters_are_not_reported_as_zero_drops(board_root):
    mod = _load()
    path = board_root / "sys/class/net/eth3/dpaa_counters"
    path.write_text(path.read_text().replace("fmbm_rstc_en 1", "fmbm_rstc_en 0"))
    doc = mod.collect(root=board_root, runner=_full_runner(), fdo_info=lambda: FDO_INFO)
    assert _metric(doc, "frontier_bmi_counters_enabled", interface="eth3",
                   direction="rx")["value"] == 0
    assert not [m for m in doc["metrics"] if m["labels"].get("counter", "").startswith("fmbm_r")]
    assert _metric(doc, "frontier_drop_packets_total", source="dpaa", interface="eth3",
                   counter="fmbm_tfdc")["value"] == 9


def test_devlink_drop_trap_hardware_counter(board_root):
    mod = _load()
    doc = mod.collect(root=board_root, runner=_full_runner(), fdo_info=lambda: FDO_INFO)
    m = _metric(doc, "frontier_devlink_trap_dropped_total", trap="rx_out_of_buffers")
    assert (m["value"], m["labels"]["group"], m["reason"]) == (21, "buffer_drops", "devlink_trap")
    assert not [x for x in doc["metrics"] if x["name"] == "frontier_devlink_trap_dropped_total"
                and x["labels"]["trap"] == "ttl_value_is_too_small"]


def test_empty_root_reports_unavailable_without_crashing(tmp_path):
    mod = _load()
    doc = mod.collect(root=tmp_path, runner=FakeRunner({}), fdo_info=lambda: None)
    assert doc["metrics"] == [] or all(m["name"] == "frontier_source_up" for m in doc["metrics"])
    for src, state in doc["sources"].items():
        assert state["status"] == "unavailable", (src, state)
        assert state["detail"]
    text = mod.render_prometheus(doc)
    assert 'frontier_source_up{source="fdo"} 0' in text


def test_source_error_is_isolated(board_root):
    mod = _load()

    def broken_fdo():
        raise OSError("genl family fdo not found")

    runner = _full_runner()
    runner.outputs[("tc", "-s", "-j", "qdisc", "show")] = "{not json"
    doc = mod.collect(root=board_root, runner=runner, fdo_info=broken_fdo)
    assert doc["sources"]["fdo"]["status"] == "error"
    assert "genl family fdo not found" in doc["sources"]["fdo"]["detail"]
    assert doc["sources"]["tc"]["status"] == "error"
    assert doc["sources"]["netdev"]["status"] == "available"


def test_multiqueue_qdiscs_are_distinct_series(board_root):
    mod = _load()
    doc = mod.collect(root=board_root, runner=_full_runner(), fdo_info=lambda: FDO_INFO)
    keys = [(m["name"], tuple(sorted(m["labels"].items()))) for m in doc["metrics"]]
    assert len(keys) == len(set(keys))
    tc = {m["labels"]["parent"]: m["value"] for m in doc["metrics"]
          if m["source"] == "tc" and m["labels"]["interface"] == "eth3"}
    # The root's count already includes its children: sum parent="root" only.
    assert tc == {"root": 17, ":1": 9, ":2": 8}
    samples = [line.rsplit(" ", 1)[0] for line in mod.render_prometheus(doc).splitlines()
               if line and not line.startswith("#")]
    assert len(samples) == len(set(samples))


@pytest.mark.parametrize("err", [errno.EIO, errno.EINVAL, errno.ENXIO, errno.EACCES])
def test_one_unreadable_attribute_does_not_drop_the_source(board_root, monkeypatch, err):
    mod = _load()
    real_open = builtins.open

    def failing_open(file, *args, **kwargs):
        if str(file).endswith("eth3/statistics/rx_crc_errors"):
            raise OSError(err, os.strerror(err))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", failing_open)
    doc = mod.collect(root=board_root, runner=_full_runner(), fdo_info=lambda: FDO_INFO)
    assert doc["sources"]["netdev"]["status"] == "available"
    seen = {m["labels"]["counter"] for m in doc["metrics"]
            if m["source"] == "netdev" and m["labels"]["interface"] == "eth3"}
    assert "rx_dropped" in seen and "rx_crc_errors" not in seen


def test_fdo_module_absent_is_unavailable(board_root):
    mod = _load()
    (board_root / "sys/module/fdo").rmdir()
    called = []
    doc = mod.collect(root=board_root, runner=_full_runner(),
                      fdo_info=lambda: called.append(1) or FDO_INFO)
    assert doc["sources"]["fdo"]["status"] == "unavailable"
    assert called == []


def test_ynl_fdo_info_maps_eperm_to_unavailable(board_root, tmp_path, monkeypatch):
    mod = _load()
    fake_lib = tmp_path / "pyynl"
    (fake_lib / "lib").mkdir(parents=True)
    (fake_lib / "lib/__init__.py").write_text(
        "import errno\n"
        "class FakeNlError(Exception):\n"
        "    def __init__(self):\n"
        "        self.error = errno.EPERM\n"
        "class YnlFamily:\n"
        "    def __init__(self, *_a):\n"
        "        pass\n"
        "    def do(self, *_a):\n"
        "        raise FakeNlError()\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(sys, "path", list(sys.path))
    reader = mod.ynl_fdo_info("/unused/fdo.yaml", str(fake_lib))
    doc = mod.collect(root=board_root, runner=_full_runner(), fdo_info=reader)
    assert doc["sources"]["fdo"]["status"] == "unavailable"
    assert "CAP_NET_ADMIN" in doc["sources"]["fdo"]["detail"]


def test_collector_never_writes_and_runs_only_read_only_commands(board_root, monkeypatch):
    mod = _load()
    real_open = builtins.open
    real_os_open = os.open

    def guarded_open(file, mode="r", *args, **kwargs):
        assert not set(str(mode)) & set("wax+"), f"write open of {file} mode {mode}"
        return real_open(file, mode, *args, **kwargs)

    def guarded_os_open(path, flags, *args, **kwargs):
        assert not flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND), path
        return real_os_open(path, flags, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", guarded_open)
    monkeypatch.setattr(os, "open", guarded_os_open)
    runner = _full_runner()
    doc = mod.collect(root=board_root, runner=runner, fdo_info=lambda: FDO_INFO)
    mod.render_prometheus(doc)
    for argv in runner.calls:
        assert argv in mod.READ_ONLY_COMMANDS, argv


def test_ethtool_stats_never_invoked_because_dpaa_read_clears(board_root):
    """dpaa get_ethtool_stats() resets its congestion counters on every read."""
    mod = _load()
    runner = _full_runner()
    doc = mod.collect(root=board_root, runner=runner, fdo_info=lambda: FDO_INFO)
    assert not [c for c in runner.calls if c[0] == "ethtool"], runner.calls
    with pytest.raises(ValueError):
        mod.run_read_only(["ethtool", "-S", "eth3"])
    eth = doc["sources"]["ethtool"]
    assert eth["status"] == "unavailable"
    assert "clears" in eth["detail"]
    assert {"qman wred", "qman cg_tdrop", "bmi_rx_out_of_buffers"} <= set(eth["counters"])
    assert not [m for m in doc["metrics"] if m["source"] == "ethtool"]


def test_default_runner_refuses_non_allowlisted_commands():
    mod = _load()
    with pytest.raises(ValueError):
        mod.run_read_only(["ethtool", "-s", "eth3", "speed", "1000"])
    with pytest.raises(ValueError):
        mod.run_read_only(["tc", "qdisc", "del", "dev", "eth3", "root"])
    with pytest.raises(ValueError):
        mod.run_read_only(["ethtool", "-S", "eth3;reboot"])


def test_prometheus_text_format(board_root):
    mod = _load()
    doc = mod.collect(root=board_root, runner=_full_runner(), fdo_info=lambda: FDO_INFO)
    text = mod.render_prometheus(doc)
    assert "# TYPE frontier_drop_packets_total counter" in text
    assert "# TYPE frontier_sfp_temperature_celsius gauge" in text
    assert text.count("# TYPE frontier_drop_packets_total") == 1
    assert ('frontier_drop_packets_total{source="netdev",interface="eth3",'
            'counter="rx_dropped",reason="stack_rx_drop"} 7') in text
    assert 'frontier_source_up{source="ethtool"} 0' in text
    assert 'frontier_source_up{source="netdev"} 1' in text
    assert text.endswith("\n")


def test_cli_json_and_prometheus(board_root, capsys):
    mod = _load()
    rc = mod.main(["--root", str(board_root), "--no-commands", "--no-fdo", "--format", "json"])
    assert rc == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["sources"]["ethtool"]["status"] == "unavailable"
    assert doc["sources"]["fdo"]["status"] == "unavailable"
    assert doc["sources"]["netdev"]["status"] == "available"
    rc = mod.main(["--root", str(board_root), "--no-commands", "--no-fdo"])
    assert rc == 0
    assert "# TYPE frontier_drop_packets_total counter" in capsys.readouterr().out


def test_command_runner_returns_none_when_a_tool_fails(monkeypatch):
    mod = _load()
    argv = next(iter(mod.READ_ONLY_COMMANDS))
    results = [mod.subprocess.CompletedProcess(argv, 0, "[]", ""), mod.subprocess.CompletedProcess(argv, 1, "x", ""),
               FileNotFoundError(), mod.subprocess.TimeoutExpired(argv, 1)]

    def run(*args, **kwargs):
        result = results.pop(0)
        if isinstance(result, Exception):
            raise result
        return result
    monkeypatch.setattr(mod.subprocess, "run", run)
    assert [mod.run_read_only(argv) for _ in range(4)] == ["[]", None, None, None]


def test_malformed_kernel_text_is_skipped(board_root):
    mod = _load()
    _write(board_root / "sys/class/net/eth3/statistics/rx_dropped", "garbage\n")
    _write(board_root / "proc/net/softnet_stat", "0000a000 00000005\n0000b000 00000003 00000001\n")
    assert mod._parse_kv("good 1\nbad value\nthree word line\n") == {"good": 1}
    doc = mod.collect(root=board_root, runner=None)
    dropped = [m for m in doc["metrics"] if m["labels"].get("interface") == "eth3"
               and m["labels"].get("counter") == "rx_dropped"]
    assert dropped == []
    assert _metric(doc, "frontier_drop_packets_total", source="softnet")["value"] == 3


def test_interface_filter_and_atomic_output_file(board_root, tmp_path):
    mod = _load()
    out = tmp_path / "frontier.prom"
    assert mod.main(["--root", str(board_root), "--no-commands", "--no-fdo", "--interface", "eth4",
                     "--output", str(out)]) == 0
    text = out.read_text()
    assert 'interface="eth4"' in text and 'interface="eth3"' not in text
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".")] == []


def test_unreadable_debugfs_and_incomplete_tool_output(board_root, monkeypatch):
    mod = _load()
    runner = FakeRunner({
        mod.READ_ONLY_COMMANDS[0]: json.dumps([{"kind": "mq"}]),
        mod.READ_ONLY_COMMANDS[1]: json.dumps({"trap": {"pci/0": [{"type": "control"}, {"type": "drop"}]}}),
    })
    real = Path.iterdir

    def iterdir(path):
        if path == board_root / "sys/kernel/debug":
            raise PermissionError
        return real(path)
    monkeypatch.setattr(Path, "iterdir", iterdir)
    sources = mod.collect(root=board_root, runner=runner)["sources"]
    assert sources["tc"]["detail"] == "source present, no series"
    assert "no devlink drop" in sources["devlink"]["detail"]
    assert "requires root" in sources["caam"]["detail"]
