"""Host tests for T-FR-X2: the NATPT_4to6/NATPT_6to4 (0x51/0x52) one-flow probe."""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.host

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/fdo-natpt-probe.py"
BOOT_ID = "0f4c7d1e-2b3a-4c5d-8e9f-a0b1c2d3e4f5"


@pytest.fixture(scope="module")
def probe():
    assert SCRIPT.is_file(), f"{SCRIPT} missing"
    spec = importlib.util.spec_from_file_location("fdo_natpt_probe", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    yield mod
    sys.modules.pop(spec.name, None)


@pytest.fixture
def no_commands(probe, monkeypatch):
    calls = []

    def refuse(argv, timeout=30):
        calls.append(argv)
        raise AssertionError(f"unexpected command {argv}")

    monkeypatch.setattr(probe, "run_cmd", refuse)
    return calls


def _peer_args(direction="4to6"):
    return ["--direction", direction, "--peer", "gen1", "--peer-if", "enp1s0f0np0",
            "--peer-v4", "10.99.1.15", "--peer-v6", "fd00:99:1::15",
            "--peer-mac", "02:00:00:00:00:15"]


def _sysroot(tmp_path, *, natpt=False, boot_id=BOOT_ID):
    (tmp_path / "proc/sys/kernel/random").mkdir(parents=True)
    (tmp_path / "proc/sys/kernel/random/boot_id").write_text(boot_id + "\n")
    (tmp_path / "sys/class/net/eth3/statistics").mkdir(parents=True)
    for name in ("rx_errors", "tx_errors", "rx_dropped", "tx_dropped"):
        (tmp_path / f"sys/class/net/eth3/statistics/{name}").write_text("0\n")
    (tmp_path / "sys/module/fdo/parameters").mkdir(parents=True)
    pcd = tmp_path / "sys/kernel/debug/fman_pcd/0"
    pcd.mkdir(parents=True)
    (pcd / "fe_flow").write_text(FE_FLOW_BASE)
    (pcd / "fe_ehash_stats").write_text(EHASH_BASE)
    (tmp_path / "sys/kernel/debug/fdo").mkdir(parents=True)
    (tmp_path / "run").mkdir()
    if natpt:
        (tmp_path / "sys/kernel/debug/fdo/natpt").write_text("natpt none\n")
        (tmp_path / "sys/module/fdo/parameters/natpt_probe").write_text("N\n")
    return tmp_path


EHASH_BASE = (
    "tbl[0] idx=17 keysz=13 record_dma=0x8a001000 bucket_head_now=0x00000000"
    "8a001000 bucket_pad_now=0x0000000000000000 pkt_count=40 pkt_bytes=4000 "
    "timestamp=0x00000000\n"
)
EHASH_HIT = EHASH_BASE + (
    "tbl[0] idx=99 keysz=13 record_dma=0x8a002000 bucket_head_now=0x00000000"
    "8a002000 bucket_pad_now=0x0000000000000000 pkt_count={n} pkt_bytes={b} "
    "timestamp=0x00000000\n"
)
FE_FLOW_BASE = (
    "tbl[0] flow[0] bucket=0x0011 rec=0x8a001000 0a63010f0a6301b9119c40b7d8 "
    "flags=0x1052 opc_off=4 param_off=72 opcodes=0421410100000000000000000000"
    "0000 record160=" + "00" * 160 + "\n"
    "total flows: 1\n"
)
ETHTOOL = """NIC statistics:
     rx_packets: 100
     rx_errors: 0
     rx dma error: 0
     rx frame physical error: 0
     tx_packets: 90
"""


def _natpt_flow_line(probe, direction, record_dma="0x8a002000", opcodes=None, param=None):
    opc = opcodes if opcodes is not None else probe.expected_opcodes(direction)
    prm = param if param is not None else probe.natpt_param(
        direction, "fd00:99:1::b9" if direction == "4to6" else "10.99.1.185",
        "fd00:99:1::15" if direction == "4to6" else "10.99.1.15")
    record = bytearray(160)
    record[4:4 + len(opc)] = opc
    record[72:72 + len(prm)] = prm
    return (f"tbl[0] flow[1] bucket=0x0022 rec={record_dma} 0a63010f0a6301b911"
            f"9c40b7d8 flags=0x1052 opc_off=4 param_off=72 opcodes="
            f"{(bytes(opc) + bytes(16 - len(opc))).hex()} record160={record.hex()}\n")


# --- argument validation -------------------------------------------------------------


@pytest.mark.parametrize("iface", ["eth0", "eth0.10", "eth0.4094"])
def test_eth0_is_refused_even_in_dry_run(probe, no_commands, iface, capsys):
    rc = probe.main(["--iface", iface, "--dry-run", *_peer_args()])
    assert rc == 2
    assert "eth0" in capsys.readouterr().err
    assert no_commands == []


@pytest.mark.parametrize("bad", [
    ["--iface", "eth3", "--direction", "both"],
    ["--iface", "eth3", "--direction", "4to6", "--count", "0"],
    ["--iface", "eth3", "--direction", "4to6", "--count", "6"],
    ["--iface", "eth3", "--direction", "4to6", "--peer-v4", "fd00::1"],
    ["--iface", "eth3", "--direction", "4to6", "--peer-v6", "10.0.0.1"],
    ["--iface", "eth3", "--direction", "4to6", "--peer-mac", "02:00:00:00:00"],
    ["--iface", "eth3", "--direction", "4to6", "--sport", "70000"],
    ["--iface", "br0", "--direction", "4to6"],
    ["--iface", "eth3", "--direction", "4to6", "--cold-boot-id", "yes"],
])
def test_bad_arguments_exit_2(probe, no_commands, bad):
    argv = [*_peer_args(), *bad]
    assert probe.main(argv) == 2
    assert no_commands == []


def test_direction_is_required(probe, no_commands):
    assert probe.main(["--iface", "eth3", "--dry-run"]) == 2


# --- cold-boot confirmation ----------------------------------------------------------


def test_live_run_without_cold_boot_confirmation_is_refused(probe, no_commands, tmp_path, capsys):
    root = _sysroot(tmp_path, natpt=True)
    rc = probe.main(["--iface", "eth3", *_peer_args(), "--sysroot", str(root)])
    assert rc == 2
    assert "cold" in capsys.readouterr().err.lower()
    assert no_commands == []
    assert not list((root / "run").iterdir())


def test_cold_boot_id_mismatch_is_refused(probe, no_commands, tmp_path, capsys):
    root = _sysroot(tmp_path, natpt=True, boot_id="11111111-2222-3333-4444-555555555555")
    rc = probe.main(["--iface", "eth3", *_peer_args(), "--cold-boot-id", BOOT_ID,
                     "--sysroot", str(root)])
    assert rc == 2
    assert "boot_id" in capsys.readouterr().err
    assert no_commands == []


def test_second_run_on_the_same_boot_is_refused(probe, no_commands, tmp_path, capsys):
    root = _sysroot(tmp_path, natpt=True)
    (root / f"run/fdo-natpt-probe.{BOOT_ID}").write_text("4to6\n")
    rc = probe.main(["--iface", "eth3", *_peer_args(), "--cold-boot-id", BOOT_ID,
                     "--sysroot", str(root)])
    assert rc == 2
    assert "cold boot again" in capsys.readouterr().err


# --- dry run -------------------------------------------------------------------------


@pytest.mark.parametrize("direction,opcode", [("4to6", "51"), ("6to4", "52")])
def test_dry_run_prints_the_plan_and_touches_nothing(probe, no_commands, tmp_path, capsys,
                                                     direction, opcode):
    missing = tmp_path / "does-not-exist"
    rc = probe.main(["--iface", "eth3", "--dry-run", *_peer_args(direction),
                     "--sysroot", str(missing)])
    out = capsys.readouterr().out
    assert rc == 0
    assert no_commands == []
    assert not missing.exists()
    assert f"04 11 {opcode} 41 01" in out
    assert "cold-boot-id" in out
    assert "/sys/kernel/debug/fdo/natpt" in out
    assert "fe_ehash_stats" in out
    assert "tcpdump" in out and "ssh" in out
    assert "cleanup" in out.lower()
    assert "dry run: nothing touched" in out
    word = probe.natpt_param(direction, "fd00::1" if direction == "4to6" else "10.0.0.1",
                             "fd00::2" if direction == "4to6" else "10.0.0.2")[:4].hex()
    assert word in out


# --- encoders ------------------------------------------------------------------------


def test_natpt_param_4to6_word_and_template(probe):
    p = probe.natpt_param("4to6", "fd00:99:1::b9", "fd00:99:1::15")
    assert p[:4] == bytes.fromhex("01280000")      # HLU | 40 << 16
    assert len(p) == 44
    tmpl = p[4:]
    assert tmpl[0] >> 4 == 6
    assert tmpl[4:6] == b"\0\0"                      # payload length: microcode's
    assert tmpl[6] == 17                             # next header UDP
    assert tmpl[7] == 0                              # hop limit: carried over


def test_natpt_param_6to4_word_and_template(probe):
    p = probe.natpt_param("6to4", "10.99.1.185", "10.99.1.15")
    assert p[:4] == bytes.fromhex("01140001")      # TLU | 20 << 16 | IPID start 1
    assert len(p) == 24
    tmpl = p[4:]
    assert tmpl[0] == 0x45
    assert tmpl[2:4] == b"\0\0" and tmpl[4:6] == b"\0\0"   # length, id: microcode's
    assert tmpl[6:8] == bytes.fromhex("4000")      # DF
    assert tmpl[8] == 0 and tmpl[9] == 0           # TTL, protocol: microcode's
    assert tmpl[10:12] == b"\0\0"                  # checksum: microcode's
    assert tmpl[12:16] == bytes([10, 99, 1, 185])


def test_expected_opcodes_never_lead_with_strip_eth(probe):
    for direction in ("4to6", "6to4"):
        opc = probe.expected_opcodes(direction)
        assert opc[0] != 0x11
        assert opc[-1] == 0x01


# --- parsers and verdicts ------------------------------------------------------------


def test_parsers_read_fixture_dumps(probe):
    stats = probe.parse_ehash_stats(EHASH_HIT.format(n=3, b=180))
    assert stats["0x8a002000"]["pkt_count"] == 3
    assert stats["0x8a001000"]["pkt_bytes"] == 4000
    flows = probe.parse_fe_flow(FE_FLOW_BASE)
    assert flows[0]["rec"] == "0x8a001000"
    assert flows[0]["opcodes"][:4] == bytes.fromhex("04214101")
    assert probe.natpt_records(flows) == []
    eth = probe.parse_ethtool(ETHTOOL)
    assert eth["rx frame physical error"] == 0 and eth["rx_packets"] == 100


def test_readback_finds_the_new_natpt_record(probe):
    after = FE_FLOW_BASE + _natpt_flow_line(probe, "4to6")
    rec, reason = probe.find_programmed_record(
        probe.parse_fe_flow(FE_FLOW_BASE), probe.parse_fe_flow(after), "4to6",
        probe.natpt_param("4to6", "fd00:99:1::b9", "fd00:99:1::15"))
    assert rec == "0x8a002000", reason


def test_readback_rejects_a_wrong_opcode_list(probe):
    after = FE_FLOW_BASE + _natpt_flow_line(probe, "4to6", opcodes=bytes.fromhex("1151410100"))
    rec, reason = probe.find_programmed_record(
        probe.parse_fe_flow(FE_FLOW_BASE), probe.parse_fe_flow(after), "4to6",
        probe.natpt_param("4to6", "fd00:99:1::b9", "fd00:99:1::15"))
    assert rec is None and "opcode" in reason


def _obs(probe, **kw):
    base = {"missing_interface": None, "programmed": True, "readback_reason": "",
            "record_dma": "0x8a002000", "sent": 3, "hits": 3, "captured": 3, "captured_bad": 0,
            "error_deltas": {}, "new_klog": []}
    base.update(kw)
    return probe.Observation(**base)


def test_verdict_pass_needs_hits_and_wire_proof(probe):
    verdict, reasons = probe.evaluate(_obs(probe))
    assert verdict == "PASS", reasons


@pytest.mark.parametrize("kw,verdict,needle", [
    ({"missing_interface": "no /sys/kernel/debug/fdo/natpt"}, "INCONCLUSIVE", "natpt"),
    ({"programmed": False, "readback_reason": "opcode mismatch"}, "INCONCLUSIVE", "opcode"),
    ({"hits": 0, "captured": 0}, "INCONCLUSIVE", "no HIT"),
    ({"hits": 5}, "INCONCLUSIVE", "foreign"),
    ({"hits": 3, "captured": 0}, "FAIL", "no translated frame"),
    ({"captured_bad": 1}, "FAIL", "checksum"),
    ({"error_deltas": {"rx frame physical error": 2}}, "FAIL", "rx frame physical error"),
    ({"new_klog": ["fman: FE wedge detected"]}, "FAIL", "kernel log"),
    ({"hits": 3, "captured": 2}, "INCONCLUSIVE", "partial"),
])
def test_verdict_rules(probe, kw, verdict, needle):
    got, reasons = probe.evaluate(_obs(probe, **kw))
    assert got == verdict
    assert any(needle in r for r in reasons), reasons


def test_error_deltas_from_fixture_counter_dumps(probe):
    before = probe.parse_ethtool(ETHTOOL)
    after = probe.parse_ethtool(ETHTOOL.replace("rx dma error: 0", "rx dma error: 4")
                                .replace("rx_packets: 100", "rx_packets: 103"))
    assert probe.error_deltas(before, after) == {"rx dma error": 4}


def test_capture_counts_good_and_bad_frames(probe):
    text = (
        "12:00:00.1 IP6 (flowlabel 0x0, hlim 63, next-header UDP (17) payload length: 25) "
        "fd00:99:1::b9.40000 > fd00:99:1::15.47064: [udp sum ok] UDP, length 17\n"
        "12:00:00.3 IP6 (flowlabel 0x0, hlim 63, next-header UDP (17) payload length: 25) "
        "fd00:99:1::b9.40000 > fd00:99:1::15.47064: [bad udp cksum 0x1 -> 0x2!] UDP, length 17\n"
    )
    assert probe.parse_capture(text) == (1, 1)


# --- live path against fixture state -------------------------------------------------


def test_missing_interface_reports_inconclusive_read_only(probe, tmp_path, monkeypatch, capsys):
    root = _sysroot(tmp_path, natpt=False)
    calls = []

    def fake(argv, timeout=30):
        calls.append(argv)
        if argv[:2] == ["ethtool", "-S"]:
            return 0, ETHTOOL
        if argv[0] == "dmesg":
            return 0, "boot line\n"
        if argv[:2] == ["ip", "-j"]:
            return 0, json.dumps([{"addr_info": [
                {"family": "inet", "local": "10.99.1.185", "scope": "global"},
                {"family": "inet6", "local": "fd00:99:1::b9", "scope": "global"}]}])
        raise AssertionError(argv)

    monkeypatch.setattr(probe, "run_cmd", fake)
    before = {p: p.read_text() for p in root.rglob("*") if p.is_file()}
    rc = probe.main(["--iface", "eth3", *_peer_args(), "--cold-boot-id", BOOT_ID,
                     "--sysroot", str(root)])
    out = capsys.readouterr().out
    assert rc == 3
    assert "VERDICT: INCONCLUSIVE" in out
    assert "/sys/kernel/debug/fdo/natpt" in out
    assert not any(c[0] == "ssh" for c in calls)
    assert {p: p.read_text() for p in root.rglob("*") if p.is_file()} == before


def test_present_interface_programs_one_flow_and_cleans_up(probe, tmp_path, monkeypatch, capsys):
    root = _sysroot(tmp_path, natpt=True)
    natpt = root / "sys/kernel/debug/fdo/natpt"
    param = root / "sys/module/fdo/parameters/natpt_probe"
    fe_flow = root / "sys/kernel/debug/fman_pcd/0/fe_flow"
    stats = root / "sys/kernel/debug/fman_pcd/0/fe_ehash_stats"
    writes = []
    real_write = probe.Board.write

    def board_write(self, rel, text):
        writes.append((rel, text.strip()))
        real_write(self, rel, text)
        if rel.endswith("fdo/natpt") and text.startswith("add"):
            fe_flow.write_text(FE_FLOW_BASE.replace("total flows: 1\n", "")
                               + _natpt_flow_line(probe, "4to6") + "total flows: 2\n")
            stats.write_text(EHASH_HIT.format(n=0, b=0))
        if rel.endswith("fdo/natpt") and text.startswith("del"):
            fe_flow.write_text(FE_FLOW_BASE)
            stats.write_text(EHASH_BASE)

    def fake(argv, timeout=30):
        if argv[:2] == ["ethtool", "-S"]:
            return 0, ETHTOOL
        if argv[0] == "dmesg":
            return 0, "boot line\n"
        if argv[:2] == ["ip", "-j"]:
            return 0, json.dumps([{"addr_info": [
                {"family": "inet", "local": "10.99.1.185", "scope": "global"},
                {"family": "inet6", "local": "fd00:99:1::b9", "scope": "global"}]}])
        if argv[0] == "ssh":
            stats.write_text(EHASH_HIT.format(n=3, b=180))
            return 0, "".join(
                "t IP6 (hlim 63) fd00:99:1::b9.40000 > fd00:99:1::15.47064: "
                "[udp sum ok] UDP, length 17\n" for _ in range(3))
        raise AssertionError(argv)

    monkeypatch.setattr(probe.Board, "write", board_write)
    monkeypatch.setattr(probe, "run_cmd", fake)
    rc = probe.main(["--iface", "eth3", *_peer_args(), "--cold-boot-id", BOOT_ID,
                     "--sysroot", str(root)])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "VERDICT: PASS" in out
    adds = [w for w in writes if w[1].startswith("add")]
    assert len(adds) == 1 and " 4to6 " in adds[0][1] and "eth3" in adds[0][1]
    assert any(w[1] == "del" for w in writes)
    assert param.read_text().strip() in ("N", "0")
    assert natpt.exists()
    assert (root / f"run/fdo-natpt-probe.{BOOT_ID}").exists()
