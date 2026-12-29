"""Host tests for T-FR-X2: the NATPT_4to6/NATPT_6to4 (0x51/0x52) one-flow probe."""

from __future__ import annotations

import importlib.util
import ipaddress
import json
import re
import struct
import subprocess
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

    def refuse(argv, timeout=30, **kw):
        calls.append(argv)
        raise AssertionError(f"unexpected command {argv}")

    monkeypatch.setattr(probe, "run_cmd", refuse)
    return calls


def _peer_args(direction="4to6"):
    return ["--direction", direction, "--peer", "gen1", "--peer-if", "enp1s0f0np0",
            "--peer-v4", "10.99.1.15", "--peer-v6", "fd00:99:1::15",
            "--peer-mac", "02:00:00:00:00:15"]


def _sysroot(tmp_path, *, natpt=False, boot_id=BOOT_ID, modules=None):
    modules = MODULES if modules is None else modules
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
    (tmp_path / "proc/modules").write_text(modules)
    if natpt:
        (tmp_path / "sys/kernel/debug/fdo/natpt").write_text(natpt if isinstance(natpt, str)
                                                             else NODE_NONE)
        (tmp_path / "sys/module/fdo/parameters/natpt_probe").write_text("N\n")
    return tmp_path


NODE_HEAD = "natpt abi=1 enabled={e} ucode=210.10.1 opcodes=0x51,0x52 max=1\n"
NODE_NONE = NODE_HEAD.format(e=0) + "record none\n"
NODE_LIVE = NODE_HEAD.format(e=1) + (
    "record live iif=eth3 port=0x10 dir=4to6 token=0x2a key=0a63010f\n")
MODULES = "fdo 520192 0 - Live 0x0000000000000000\nfman_pcd 98304 1 fdo, Live 0x0\n"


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


def _sum16(data: bytes) -> int:
    data += b"\0" * (len(data) % 2)
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return total


def _udp(src: bytes, dst: bytes, sport=40000, dport=47064, payload=b"x" * 32, v6=True):
    udp = struct.pack("!HHHH", sport, dport, 8 + len(payload), 0) + payload
    pseudo = src + dst + (struct.pack("!IxxxB", len(udp), 17) if v6
                          else struct.pack("!xBH", 17, len(udp)))
    return udp[:6] + struct.pack("!H", 0xFFFF - _sum16(pseudo + udp)) + udp[8:]


def _frame_6(hlim=63, src="fd00:99:1::b9", dst="fd00:99:1::15", corrupt=False):
    s, d = ipaddress.IPv6Address(src).packed, ipaddress.IPv6Address(dst).packed
    udp = _udp(s, d)
    if corrupt:
        udp = udp[:-1] + bytes([udp[-1] ^ 1])
    return b"\x02" * 12 + b"\x86\xdd" + struct.pack("!IHBB", 0x60000000, len(udp), 17,
                                                     hlim) + s + d + udp


def _frame_4(ipid=1, ttl=63, df=True, src="10.99.1.185", dst="10.99.1.15"):
    s, d = ipaddress.IPv4Address(src).packed, ipaddress.IPv4Address(dst).packed
    udp = _udp(s, d, v6=False)
    hdr = struct.pack("!BBHHHBBH", 0x45, 0, 20 + len(udp), ipid, 0x4000 if df else 0,
                      ttl, 17, 0) + s + d
    hdr = hdr[:10] + struct.pack("!H", 0xFFFF - _sum16(hdr)) + hdr[12:]
    return b"\x02" * 12 + b"\x08\x00" + hdr + udp


def _icmp6_unreach():
    s = ipaddress.IPv6Address("fd00:99:1::b9").packed
    d = ipaddress.IPv6Address("fd00:99:1::15").packed
    return (b"\x02" * 12 + b"\x86\xdd" + struct.pack("!IHBB", 0x60000000, 8, 58, 64)
            + s + d + bytes([1, 4, 0, 0, 0, 0, 0, 0]))


def _pcap(frames, extra=2, little=True):
    e = "<" if little else ">"
    out = struct.pack(e + "IHHiIII", 0xA1B2C3D4, 2, 4, 0, 0, 65535, 1)
    for i, fr in enumerate(frames):
        out += struct.pack(e + "IIII", i, 0, len(fr), len(fr) + extra) + fr
    return out


FLOW_46 = {"cap": "ip6", "tsrc": "fd00:99:1::b9", "tdst": "fd00:99:1::15"}
FLOW_64 = {"cap": "ip", "tsrc": "10.99.1.185", "tdst": "10.99.1.15"}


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
            "record_dma": "0x8a002000", "sent": 3, "hits": 3, "captured": 3,
            "error_deltas": {}, "new_klog": [], "fingerprint": 3, "negative": 0}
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
    ({"hits": 3, "captured": 0, "fingerprint": 0}, "FAIL", "no translated frame"),
    ({"frame_faults": ["frame 1: bad UDP checksum"]}, "FAIL", "checksum"),
    ({"negative": 2}, "FAIL", "after del"),
    ({"negative": None}, "INCONCLUSIVE", "negative control"),
    ({"icmp_errors": 1}, "INCONCLUSIVE", "ICMP"),
    ({"fingerprint": 1}, "INCONCLUSIVE", "fingerprint"),
    ({"capture_error": "ssh exit 255"}, "INCONCLUSIVE", "peer capture"),
    ({"error_deltas": {"rx frame physical error": 2}}, "FAIL", "rx frame physical error"),
    ({"new_klog": ["fman: FE wedge detected"]}, "FAIL", "kernel log"),
    ({"hits": 3, "captured": 2, "fingerprint": 2}, "INCONCLUSIVE", "partial"),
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


def test_capture_4to6_checks_each_translated_frame(probe):
    good = probe.analyze_capture(_pcap([_frame_6(), _frame_6(), _icmp6_unreach()]),
                                 FLOW_46, 40000, 47064)
    assert (good.translated, good.fingerprint, good.icmp_errors, good.faults) == (2, 2, 1, [])
    bad = probe.analyze_capture(_pcap([_frame_6(hlim=64), _frame_6(corrupt=True)], extra=0,
                                      little=False), FLOW_46, 40000, 47064)
    assert bad.translated == 2 and bad.fingerprint == 0
    assert any("hop limit 64" in f for f in bad.faults), bad.faults
    assert any("frame 2: bad UDP checksum" in f for f in bad.faults), bad.faults


def test_capture_6to4_checks_df_and_ipid_sequence(probe):
    good = probe.analyze_capture(_pcap([_frame_4(ipid=1), _frame_4(ipid=2)]),
                                 FLOW_64, 40000, 47064)
    assert (good.translated, good.fingerprint, good.faults) == (2, 2, [])
    bad = probe.analyze_capture(_pcap([_frame_4(ipid=7, df=False)]), FLOW_64, 40000, 47064)
    assert any("DF clear" in f for f in bad.faults) and any("ID 7" in f for f in bad.faults)


def test_capture_ignores_garbage_and_foreign_ports(probe):
    assert probe.analyze_capture(b"not a pcap", FLOW_46, 40000, 47064).translated == 0
    other = probe.analyze_capture(_pcap([_frame_6()]), FLOW_46, 40001, 47064)
    assert other.translated == 0


def test_natpt_node_parser(probe):
    node = probe.parse_natpt_node(NODE_LIVE)
    assert node["abi"] == 1 and node["opcodes"] == ["0x51", "0x52"]
    assert node["record"] == "live" and node["fields"]["dir"] == "4to6"
    assert probe.parse_natpt_node("natpt none\n") is None


# --- live path against fixture state -------------------------------------------------


IP_ADDR = json.dumps([{"addr_info": [
    {"family": "inet", "local": "10.99.1.185", "scope": "global"},
    {"family": "inet6", "local": "fd00:99:1::b9", "scope": "global"}]}])


def _fake_board_cmds(calls, ssh=None, ruleset=""):
    def fake(argv, timeout=30, **kw):
        calls.append(argv)
        if argv[:2] == ["ethtool", "-S"]:
            return 0, ETHTOOL
        if argv[0] == "dmesg":
            return 0, "boot line\n"
        if argv[:2] == ["ip", "-j"]:
            return 0, IP_ADDR
        if argv[0] == "nft":
            return 0, ruleset
        if argv[0] in ("iptables-save", "ip6tables-save"):
            return 127, ""
        if argv[0] == "ssh" and ssh is not None:
            assert kw.get("binary") is True
            return ssh()
        raise AssertionError(argv)
    return fake


def _snapshot_files(root):
    return {p: p.read_text() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("node", [False, "natpt none\n",
                                  NODE_HEAD.format(e=0).replace("0x51,0x52", "0x51")
                                  + "record none\n",
                                  NODE_HEAD.format(e=0) + "record orphaned port=0x10 rc=-5\n"])
def test_missing_or_unusable_interface_is_inconclusive_read_only(probe, tmp_path, monkeypatch,
                                                                  capsys, node):
    root = _sysroot(tmp_path, natpt=node)
    calls = []
    monkeypatch.setattr(probe, "run_cmd", _fake_board_cmds(calls))
    before = _snapshot_files(root)
    rc = probe.main(["--iface", "eth3", *_peer_args(), "--cold-boot-id", BOOT_ID,
                     "--sysroot", str(root)])
    out = capsys.readouterr().out
    assert rc == 3
    assert "VERDICT: INCONCLUSIVE" in out
    assert "/sys/kernel/debug/fdo/natpt" in out
    assert not any(c[0] == "ssh" for c in calls)
    assert _snapshot_files(root) == before


@pytest.mark.parametrize("modules,ruleset", [
    (MODULES + "jool 172032 0 - Live 0x0\n", ""),
    (MODULES, "table inet t { chain c { ip6 daddr 64:ff9b::/96 jool instance default } }"),
])
def test_software_translator_is_refused(probe, tmp_path, monkeypatch, capsys, modules, ruleset):
    root = _sysroot(tmp_path, natpt=True, modules=modules)
    calls = []
    monkeypatch.setattr(probe, "run_cmd", _fake_board_cmds(calls, ruleset=ruleset))
    before = _snapshot_files(root)
    rc = probe.main(["--iface", "eth3", *_peer_args(), "--cold-boot-id", BOOT_ID,
                     "--sysroot", str(root)])
    assert rc == 2
    assert "software translator" in capsys.readouterr().err
    assert not any(c[0] == "ssh" for c in calls)
    assert _snapshot_files(root) == before


def _live(probe, tmp_path, monkeypatch, negative_frames):
    root = _sysroot(tmp_path, natpt=True)
    fe_flow = root / "sys/kernel/debug/fman_pcd/0/fe_flow"
    stats = root / "sys/kernel/debug/fman_pcd/0/fe_ehash_stats"
    writes, state = [], {"live": False, "rounds": 0}
    real_write = probe.Board.write

    def board_write(self, rel, text):
        writes.append((rel, text.strip()))
        if not rel.endswith("fdo/natpt"):
            return real_write(self, rel, text)
        if text.startswith("add"):
            state["live"] = True
            real_write(self, rel, NODE_LIVE)
            fe_flow.write_text(FE_FLOW_BASE.replace("total flows: 1\n", "")
                               + _natpt_flow_line(probe, "4to6") + "total flows: 2\n")
            stats.write_text(EHASH_HIT.format(n=0, b=0))
        elif text.startswith("del"):
            state["live"] = False
            real_write(self, rel, NODE_HEAD.format(e=1) + "record none\n")
            fe_flow.write_text(FE_FLOW_BASE)
            stats.write_text(EHASH_BASE)

    def ssh():
        state["rounds"] += 1
        if state["live"]:
            stats.write_text(EHASH_HIT.format(n=3, b=270))
            return 0, _pcap([_frame_6()] * 3)
        return 0, _pcap([_frame_6()] * negative_frames + [_icmp6_unreach()])

    calls = []
    monkeypatch.setattr(probe.Board, "write", board_write)
    monkeypatch.setattr(probe, "run_cmd", _fake_board_cmds(calls, ssh=ssh))
    rc = probe.main(["--iface", "eth3", *_peer_args(), "--cold-boot-id", BOOT_ID,
                     "--sysroot", str(root)])
    return rc, root, writes, state


def test_present_interface_programs_one_flow_and_cleans_up(probe, tmp_path, monkeypatch, capsys):
    rc, root, writes, state = _live(probe, tmp_path, monkeypatch, negative_frames=0)
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "VERDICT: PASS" in out
    assert state["rounds"] == 2 and "negative control" in out
    adds = [w for w in writes if w[1].startswith("add")]
    assert len(adds) == 1 and " 4to6 " in adds[0][1] and "eth3" in adds[0][1]
    assert any(w[1] == "del" for w in writes)
    assert (root / "sys/module/fdo/parameters/natpt_probe").read_text().strip() in ("N", "0")
    assert "record none" in (root / "sys/kernel/debug/fdo/natpt").read_text()
    assert (root / f"run/fdo-natpt-probe.{BOOT_ID}").exists()


def test_translated_frames_after_del_fail(probe, tmp_path, monkeypatch, capsys):
    rc, _, _, state = _live(probe, tmp_path, monkeypatch, negative_frames=1)
    out = capsys.readouterr().out
    assert rc == 1, out
    assert state["rounds"] == 2
    assert "after del" in out


SETTLE_HARNESS = r"""
#include <assert.h>
#include <errno.h>
#include <stdbool.h>
#include <stdint.h>
typedef uint8_t u8;
#define FDO_FE_KEY_SIZE_DUAL 4
#define lockdep_assert_held(m) assert(*(m))
#define mutex_lock(m) (*(m) = true)
#define mutex_unlock(m) (*(m) = false)
struct fdo_flow_key { u8 port_id; };
enum { NATPT_NONE, NATPT_LIVE, NATPT_ORPHANED };
static struct { int state; struct fdo_flow_key key; int rc; } fdo_natpt_slot;
static struct { bool emergency; } fdo_fe_emergency[256];
static bool fdo_natpt_lock = true, fdo_fe_orphan_lock, listed;
static void fdo_fe_build_key_dual(const struct fdo_flow_key *key, u8 *k) { k[0] = key->port_id; }
static bool fdo_fe_orphan_present_locked(u8 port, const u8 *k)
{
	assert(fdo_fe_orphan_lock && port == 0x10 && k[0] == 0x10);
	return listed;
}
#include "body.h"
int main(void)
{
	fdo_natpt_slot.key.port_id = 0x10;
	fdo_natpt_slot.state = NATPT_LIVE;
	fdo_natpt_settle_locked();
	assert(fdo_natpt_slot.state == NATPT_LIVE);
	fdo_natpt_slot.state = NATPT_ORPHANED;
	fdo_natpt_slot.rc = -ESHUTDOWN;	/* delete skipped, nothing recorded */
	fdo_natpt_settle_locked();
	assert(fdo_natpt_slot.state == NATPT_ORPHANED);
	fdo_natpt_slot.rc = -EAGAIN;
	listed = true;
	fdo_natpt_settle_locked();
	assert(fdo_natpt_slot.state == NATPT_ORPHANED);
	listed = false;
	fdo_fe_emergency[0x10].emergency = true;	/* key never recorded */
	fdo_natpt_settle_locked();
	assert(fdo_natpt_slot.state == NATPT_ORPHANED);
	fdo_fe_emergency[0x10].emergency = false;
	fdo_natpt_settle_locked();
	assert(fdo_natpt_slot.state == NATPT_NONE && !fdo_fe_orphan_lock);
	return 0;
}
"""


def test_readmitted_key_frees_the_probe_slot(tmp_path):
    src = (ROOT / "kernel/fdo/oot-modules/fdo/fdo_flow_offload.c").read_text()
    body = re.search(r"^static void fdo_natpt_settle_locked\(void\)\n\{.*?^\}\n", src, re.MULTILINE | re.DOTALL)
    assert body, "an orphaned probe slot is never re-evaluated"
    for user in ("static int fdo_natpt_add(", "static int fdo_natpt_show("):
        fn = src[src.index(user):]
        assert "fdo_natpt_settle_locked();" in fn[:fn.index("\n}\n")], user
    (tmp_path / "body.h").write_text(body.group())
    (tmp_path / "t.c").write_text(SETTLE_HARNESS)
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                    str(tmp_path / "t.c"), "-o", str(tmp_path / "t")], check=True)
    subprocess.run([str(tmp_path / "t")], check=True, timeout=30)
