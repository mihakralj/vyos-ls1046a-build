#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""fdo-natpt-probe - one-flow cold-device probe of FE opcodes NATPT_4to6 (0x51)
and NATPT_6to4 (0x52) on an FDO-engaged LS1046A port (T-FR-X2).

Runs on the DUT as root. One invocation probes one direction with one UDP
flow and a few packets (at most 5, 0.2 s apart), then removes the record:

  1. refuse eth0, refuse without the boot_id recorded after a cold power
     cycle, refuse a second run in the same boot, refuse while a software
     translator (jool, jool_siit, a JOOL nftables/iptables target) exists;
  2. read-only baseline: fman_pcd fe_flow / fe_ehash_stats, ethtool -S and
     sysfs error counters of the port, kernel log;
  3. read the natpt node's capability line; when the node is absent or does
     not offer abi=1 with opcodes 0x51,0x52, report INCONCLUSIVE with the
     reason and stop (nothing is written);
  4. program one hairpin record through that node, read it back (the node's
     record line, the opcode list and template in fe_flow);
  5. over SSH on the peer: capture with tcpdump to pcap, send the packets;
  6. read the counters again, delete the record, restore the module
     parameter, verify the slot is empty and the record left fe_flow;
  7. negative control: send the same packets again and expect no
     translated frame; print the verdict.

Hairpin flow (peer = generator on the probed port):
  4to6  peer IPv4 sport -> DUT IPv4 dport, leaves as DUT IPv6 -> peer IPv6
  6to4  peer IPv6 sport -> DUT IPv6 dport, leaves as DUT IPv4 -> peer IPv4

Expected record opcodes: 04 (UPDATE_ETH_RX_STATS; 0x11 must never be opcode
0 on 210.10.1), 11 (STRIP_ETH_HDR; NATPT writes no EtherType), 51|52, 41
(INSERT_L2_HDR with the other family's EtherType), 01 (ENQUEUE_PKT). The
NATPT parameter is one word (flags 31:24, template length 23:16, 6to4 IPv4
ID start 15:0) and the replacement L3 header; protocol, length, ID, TTL and
checksum stay 0 in the template because the microcode writes them.

Programming interface (specs/x2-nat64-probe-abi.md), debug fdo.ko only:
  /sys/module/fdo/parameters/natpt_probe   bool, default N; gates writes
  /sys/kernel/debug/fdo/natpt              CONFIG_NET_FDO_DEBUG_FS only
    write "add <iif> <4to6|6to4> udp <src> <sport> <dst> <dport> <tsrc> <tdst> <oif> <dmac>"
          one record at most, stats enabled, owner FDO with a fresh token
    write "del"                            identified FE delete
    read  "natpt abi=1 enabled=<0|1> ucode=<f.M.m> opcodes=0x51,0x52 max=1"
          then "record none", "record live ..." or "record orphaned ..."

Verdict: PASS (exit 0) when the record counts exactly the packets sent, the
peer captures the same number of translated frames (other family, TTL or hop
limit 63, the template addresses, valid IPv4 header and UDP checksums, DF and
IPv4 IDs 1..N for 6to4), each 2 bytes longer than its IP packet plus Ethernet
header (the 210.10.1 NATPT fingerprint), no ICMP error from the DUT, and the
negative control after "del" captures nothing. FAIL (exit 1) on a HIT with no
translated frame, a wrong translated header or checksum, a translated frame
after "del", a port error counter increase or an FMan/FDO kernel-log error.
INCONCLUSIVE (exit 3) otherwise. Refusals and usage errors exit 2.

Usage:
  sudo bin/fdo-natpt-probe.py --iface eth3 --direction 4to6 \\
      --peer USER@GEN1 --peer-if IF --peer-v4 A.B.C.D --peer-v6 X::Y \\
      --peer-mac MAC --cold-boot-id BOOT_ID [--count 3] [--dry-run] [--json]
"""

from __future__ import annotations

import argparse
import ipaddress
import json
import os
import re
import shlex
import signal
import socket
import struct
import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path

NATPT_4TO6 = 0x51
NATPT_6TO4 = 0x52
OPC_UPDATE_ETH_RX_STATS = 0x04
OPC_STRIP_ETH_HDR = 0x11
OPC_INSERT_L2_HDR = 0x41
OPC_ENQUEUE_PKT = 0x01
NATPT_TTL_CARRY = 1 << 24
IPID_START = 1
MAX_PACKETS = 5
SEND_GAP_S = 0.2
SEND_TTL = 64
PAYLOAD = b"fdo-natpt-probe!" * 2      # keeps every frame above the 60-byte pad
FINGERPRINT = 2                         # 210.10.1 NATPT frames carry 2 extra bytes
CAPTURE_S = 8

NATPT_NODE = "/sys/kernel/debug/fdo/natpt"
NATPT_PARAM = "/sys/module/fdo/parameters/natpt_probe"
FDO_MODULE = "/sys/module/fdo"
BOOT_ID = "/proc/sys/kernel/random/boot_id"
MARKER = "/run/fdo-natpt-probe.{boot_id}"

NODE_RE = re.compile(
    r"^natpt abi=(\d+) enabled=([01]) ucode=(\S+) opcodes=(\S+) max=(\d+)$")
RECORD_RE = re.compile(r"^record (none|live|orphaned)\b(.*)$")
TRANSLATOR_MODULES = ("jool", "jool_siit")
UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
MAC_RE = re.compile(r"^[0-9a-fA-F]{2}(:[0-9a-fA-F]{2}){5}$")
ERR_RE = re.compile(r"err|drop|fail|discard", re.IGNORECASE)
KLOG_RE = re.compile(
    r"(BUG:|WARNING:|Call trace|(fman|fdo|qman|bman|dpaa).*(err|fail|wedge|timeout|stall))", re.IGNORECASE)
FLOW_RE = re.compile(
    r"tbl\[(\d+)\] flow\[(\d+)\] bucket=0x([0-9a-f]+) rec=(0x[0-9a-f]+) ([0-9a-f]+) "
    r"flags=0x([0-9a-f]+) opc_off=(\d+) param_off=(\d+) opcodes=([0-9a-f]+) "
    r"record160=([0-9a-f]+)")
STATS_RE = re.compile(
    r"tbl\[(\d+)\] idx=(\d+) keysz=(\d+) record_dma=(0x[0-9a-f]+) .*?"
    r"pkt_count=(\d+) pkt_bytes=(\d+)")


class Refusal(Exception):
    """A safety precondition failed; nothing was changed."""


def run_cmd(argv: list[str], timeout: int = 30, binary: bool = False):
    """Run argv; returns (rc, stdout) as text, or as bytes with binary=True."""
    empty = b"" if binary else ""
    try:
        p = subprocess.run(argv, capture_output=True, text=not binary, timeout=timeout,
                           check=False)
    except FileNotFoundError:
        return 127, empty
    except subprocess.TimeoutExpired as e:
        out = e.stdout or empty
        if not binary and isinstance(out, bytes):
            out = out.decode(errors="replace")
        return 124, out
    return p.returncode, p.stdout


class Board:
    """File access on the DUT, rooted at --sysroot (host tests use a fixture tree)."""

    def __init__(self, sysroot: str):
        self.root = Path(sysroot)

    def path(self, rel: str) -> Path:
        return self.root / rel.lstrip("/")

    def exists(self, rel: str) -> bool:
        return self.path(rel).exists()

    def read(self, rel: str) -> str:
        return self.path(rel).read_text()

    def write(self, rel: str, text: str) -> None:
        with open(self.path(rel), "w") as f:
            f.write(text)


# --- encoders ------------------------------------------------------------------------


def expected_opcodes(direction: str) -> bytes:
    natpt = NATPT_4TO6 if direction == "4to6" else NATPT_6TO4
    return bytes([OPC_UPDATE_ETH_RX_STATS, OPC_STRIP_ETH_HDR, natpt,
                  OPC_INSERT_L2_HDR, OPC_ENQUEUE_PKT])


def natpt_param(direction: str, tsrc: str, tdst: str, tos: int = 0) -> bytes:
    """Parameter word plus replacement L3 header, as the vendor's measured encoder."""
    if direction == "4to6":
        word = NATPT_TTL_CARRY | (40 << 16)
        tmpl = struct.pack("!IHBB16s16s", (6 << 28) | (tos << 20), 0, socket.IPPROTO_UDP, 0,
                           socket.inet_pton(socket.AF_INET6, tsrc),
                           socket.inet_pton(socket.AF_INET6, tdst))
    else:
        word = NATPT_TTL_CARRY | (20 << 16) | IPID_START
        tmpl = struct.pack("!BBHHHBBH4s4s", 0x45, tos, 0, 0, 0x4000, 0, 0, 0,
                           socket.inet_pton(socket.AF_INET, tsrc),
                           socket.inet_pton(socket.AF_INET, tdst))
    return struct.pack("!I", word) + tmpl


# --- parsers -------------------------------------------------------------------------


def parse_ehash_stats(text: str) -> dict[str, dict[str, int]]:
    out = {}
    for m in STATS_RE.finditer(text):
        out[m.group(4)] = {"tbl": int(m.group(1)), "idx": int(m.group(2)),
                           "pkt_count": int(m.group(5)), "pkt_bytes": int(m.group(6))}
    return out


def parse_fe_flow(text: str) -> list[dict]:
    flows = []
    for m in FLOW_RE.finditer(text):
        flows.append({"tbl": int(m.group(1)), "rec": m.group(4), "key": m.group(5),
                      "flags": int(m.group(6), 16), "opc_off": int(m.group(7)),
                      "param_off": int(m.group(8)), "opcodes": bytes.fromhex(m.group(9)),
                      "record160": bytes.fromhex(m.group(10))})
    return flows


def parse_ethtool(text: str) -> dict[str, int]:
    out = {}
    for line in text.splitlines():
        name, sep, value = line.strip().rpartition(":")
        if sep and name and value.strip().lstrip("-").isdigit():
            out[name.strip()] = int(value)
    return out


def parse_natpt_node(text: str) -> dict | None:
    """The natpt node's capability line and record line, or None if malformed."""
    lines = text.strip().splitlines()
    m = NODE_RE.match(lines[0].strip()) if lines else None
    if not m:
        return None
    out = {"abi": int(m.group(1)), "enabled": m.group(2) == "1", "ucode": m.group(3),
           "opcodes": m.group(4).split(","), "max": int(m.group(5)), "record": None,
           "fields": {}}
    r = RECORD_RE.match(lines[1].strip()) if len(lines) > 1 else None
    if r:
        out["record"] = r.group(1)
        out["fields"] = dict(kv.split("=", 1) for kv in r.group(2).split() if "=" in kv)
    return out


def pcap_frames(data: bytes) -> list[tuple[int, bytes]]:
    """(wire length, captured bytes) per frame of an Ethernet pcap stream."""
    if len(data) < 24:
        return []
    magic = data[:4]
    if magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        end = ">"
    elif magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        end = "<"
    else:
        return []
    if struct.unpack(end + "I", data[20:24])[0] != 1:
        return []
    frames, off = [], 24
    while off + 16 <= len(data):
        incl, orig = struct.unpack(end + "II", data[off + 8:off + 16])
        if off + 16 + incl > len(data):
            break
        frames.append((orig, data[off + 16:off + 16 + incl]))
        off += 16 + incl
    return frames


def _csum(data: bytes) -> int:
    if len(data) % 2:
        data += b"\0"
    total = sum(struct.unpack(f"!{len(data) // 2}H", data))
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return total


def _udp_ok(pseudo: bytes, udp: bytes) -> bool:
    return len(udp) >= 8 and udp[6:8] != b"\0\0" and _csum(pseudo + udp) == 0xFFFF


@dataclass
class Capture:
    translated: int = 0
    fingerprint: int = 0
    icmp_errors: int = 0
    faults: list[str] = field(default_factory=list)


def analyze_capture(data: bytes, f: dict, sport: int, dport: int) -> Capture:
    """Check each translated frame against the PASS criteria (spec section 5)."""
    cap = Capture()
    want_src = socket.inet_pton(socket.AF_INET6 if f["cap"] == "ip6" else socket.AF_INET,
                                f["tsrc"])
    want_dst = socket.inet_pton(socket.AF_INET6 if f["cap"] == "ip6" else socket.AF_INET,
                                f["tdst"])
    for orig, fr in pcap_frames(data):
        if len(fr) < 14:
            continue
        etype, l3 = struct.unpack("!H", fr[12:14])[0], fr[14:]
        if etype == 0x0800 and len(l3) > (l3[0] & 15) * 4 >= 20 and l3[9] == 1:
            cap.icmp_errors += l3[(l3[0] & 15) * 4] in (3, 4, 5, 11, 12)
            continue
        if etype == 0x86DD and len(l3) >= 41 and l3[6] == 58:
            cap.icmp_errors += 1 <= l3[40] <= 4
            continue
        n = cap.translated + 1
        if f["cap"] == "ip6" and etype == 0x86DD and len(l3) >= 48 and l3[6] == 17:
            iplen, src, dst, hop = 40 + struct.unpack("!H", l3[4:6])[0], l3[8:24], l3[24:40], l3[7]
            udp = l3[40:iplen]
            pseudo = src + dst + struct.pack("!IxxxB", len(udp), 17)
            faults = []
        elif f["cap"] == "ip" and etype == 0x0800 and len(l3) >= 28 and l3[9] == 17:
            ihl = (l3[0] & 15) * 4
            iplen, src, dst, hop = struct.unpack("!H", l3[2:4])[0], l3[12:16], l3[16:20], l3[8]
            udp = l3[ihl:iplen]
            pseudo = src + dst + struct.pack("!xBH", 17, len(udp))
            faults = []
            if l3[0] != 0x45 or _csum(l3[:ihl]) != 0xFFFF:
                faults.append("bad IPv4 header checksum")
            if not struct.unpack("!H", l3[6:8])[0] & 0x4000:
                faults.append("DF clear")
            if struct.unpack("!H", l3[4:6])[0] != IPID_START + cap.translated:
                faults.append(f"IPv4 ID {struct.unpack('!H', l3[4:6])[0]}, "
                              f"want {IPID_START + cap.translated}")
        else:
            continue
        if udp[:4] != struct.pack("!HH", sport, dport):
            continue
        cap.translated = n
        if (src, dst) != (want_src, want_dst):
            faults.append("addresses differ from the template")
        if hop != SEND_TTL - 1:
            faults.append(f"TTL/hop limit {hop}, want {SEND_TTL - 1}")
        if not _udp_ok(pseudo, udp):
            faults.append("bad UDP checksum")
        if orig - 14 - iplen == FINGERPRINT:
            cap.fingerprint += 1
        cap.faults += [f"frame {n}: {x}" for x in faults]
    return cap


def opcode_list(opcodes: bytes) -> bytes:
    end = opcodes.find(bytes([OPC_ENQUEUE_PKT]))
    return opcodes if end < 0 else opcodes[:end + 1]


def natpt_records(flows: list[dict]) -> list[dict]:
    return [f for f in flows if {NATPT_4TO6, NATPT_6TO4} & set(opcode_list(f["opcodes"]))]


def error_deltas(before: dict[str, int], after: dict[str, int]) -> dict[str, int]:
    return {k: after[k] - before.get(k, 0) for k in after
            if ERR_RE.search(k) and after[k] > before.get(k, 0)}


def find_programmed_record(before: list[dict], after: list[dict], direction: str,
                           param: bytes) -> tuple[str | None, str]:
    old = {f["rec"] for f in before}
    new = [f for f in after if f["rec"] not in old]
    want = expected_opcodes(direction)
    match = [f for f in new if f["opcodes"].startswith(want)]
    if not new:
        return None, "no new ehash record in fe_flow after add"
    if not match:
        got = " ".join(opcode_list(f["opcodes"]).hex(" ") for f in new)
        return None, f"opcode readback mismatch: got [{got}], want [{want.hex(' ')}]"
    if len(match) > 1:
        return None, f"{len(match)} new NATPT records; expected exactly one"
    if param not in match[0]["record160"]:
        return None, "NATPT word and template not found in the record readback"
    return match[0]["rec"], ""


# --- verdict -------------------------------------------------------------------------


@dataclass
class Observation:
    missing_interface: str | None
    programmed: bool
    readback_reason: str
    record_dma: str | None
    sent: int
    hits: int | None
    captured: int
    error_deltas: dict[str, int]
    new_klog: list[str]
    frame_faults: list[str] = field(default_factory=list)
    fingerprint: int = 0
    icmp_errors: int = 0
    negative: int | None = None
    capture_error: str = ""
    baseline: dict = field(default_factory=dict)


def evaluate(o: Observation) -> tuple[str, list[str]]:
    if o.missing_interface:
        return "INCONCLUSIVE", [f"missing interface: {o.missing_interface}"]
    if not o.programmed:
        return "INCONCLUSIVE", [f"record not programmed: {o.readback_reason}"]
    fail = [f"port counter {k} +{v}" for k, v in sorted(o.error_deltas.items())]
    fail += [f"kernel log: {line}" for line in o.new_klog]
    fail += [f"translated {x}" for x in o.frame_faults]
    if o.negative:
        fail.append(f"{o.negative} translated frame(s) after del: the record still forwards")
    if o.capture_error:
        return "INCONCLUSIVE", fail + [f"peer capture failed: {o.capture_error}"]
    if (o.hits or 0) >= 1 and o.captured == 0:
        fail.append(f"record counted {o.hits} HIT(s) but no translated frame reached the peer")
    if fail:
        return "FAIL", fail
    if not o.hits:
        return "INCONCLUSIVE", ["no HIT on the record: key or steering, not a silicon result"]
    if o.hits > o.sent:
        return "INCONCLUSIVE", [f"{o.hits} HITs for {o.sent} sent: foreign traffic matched"]
    if o.icmp_errors:
        return "INCONCLUSIVE", [f"{o.icmp_errors} ICMP error(s) from the DUT: the CPU saw the flow"]
    if o.fingerprint < o.captured:
        return "INCONCLUSIVE", [(f"{o.captured - o.fingerprint} of {o.captured} frame(s) "
                                 f"lack the {FINGERPRINT}-byte NATPT fingerprint")]
    if o.negative is None:
        return "INCONCLUSIVE", ["negative control after del did not run"]
    if o.hits == o.sent and o.captured == o.sent:
        msg = (f"{o.sent} sent, {o.hits} HITs, {o.captured} translated frames with valid "
               "headers, checksums and fingerprint; none after del")
        return "PASS", [msg]
    return "INCONCLUSIVE", [f"partial: {o.sent} sent, {o.hits} HITs, {o.captured} captured"]


# --- arguments -----------------------------------------------------------------------


def _ip(version: int):
    def conv(text: str) -> str:
        try:
            addr = ipaddress.ip_address(text)
        except ValueError as e:
            raise argparse.ArgumentTypeError(str(e)) from None
        if addr.version != version:
            raise argparse.ArgumentTypeError(f"{text} is not IPv{version}")
        return str(addr)
    return conv


def _ranged(lo: int, hi: int):
    def conv(text: str) -> int:
        try:
            v = int(text, 0)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text} is not an integer") from None
        if not lo <= v <= hi:
            raise argparse.ArgumentTypeError(f"{v} outside {lo}..{hi}")
        return v
    return conv


def _match(regex: re.Pattern, what: str):
    def conv(text: str) -> str:
        if not regex.match(text.lower()):
            raise argparse.ArgumentTypeError(f"{text} is not a {what}")
        return text.lower()
    return conv


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0],
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--iface", required=True, help="FDO-engaged DUT port (never eth0)")
    p.add_argument("--direction", required=True, choices=("4to6", "6to4"))
    p.add_argument("--count", type=_ranged(1, MAX_PACKETS), default=3,
                   help=f"packets to send (1..{MAX_PACKETS}, default 3)")
    p.add_argument("--sport", type=_ranged(1, 65535), default=40000)
    p.add_argument("--dport", type=_ranged(1, 65535), default=47064)
    p.add_argument("--fman", type=_ranged(0, 1), default=0)
    p.add_argument("--peer", required=True, help="SSH target of the generator on --iface")
    p.add_argument("--peer-if", required=True, help="generator interface facing --iface")
    p.add_argument("--peer-v4", required=True, type=_ip(4))
    p.add_argument("--peer-v6", required=True, type=_ip(6))
    p.add_argument("--peer-mac", required=True, type=_match(MAC_RE, "MAC address"))
    p.add_argument("--dut-v4", type=_ip(4), help="default: first global IPv4 of --iface")
    p.add_argument("--dut-v6", type=_ip(6), help="default: first global IPv6 of --iface")
    p.add_argument("--cold-boot-id", type=_match(UUID_RE, "boot_id"),
                   help="/proc/sys/kernel/random/boot_id recorded right after the cold "
                        "power cycle; required for a live run")
    p.add_argument("--dry-run", action="store_true", help="print the plan; touch nothing")
    p.add_argument("--json", action="store_true", help="also print the evidence as JSON")
    p.add_argument("--sysroot", default="/", help=argparse.SUPPRESS)
    return p


def validate_iface(iface: str) -> None:
    if iface == "eth0" or iface.startswith("eth0."):
        raise Refusal(f"refusing {iface}: eth0 is the SSH lifeline; probe eth3")
    if not re.fullmatch(r"eth[1-9][0-9]*", iface):
        raise Refusal(f"refusing {iface}: expected a physical FMan port such as eth3")


# --- flow description ----------------------------------------------------------------


def flow(args, dut_v4: str, dut_v6: str) -> dict:
    common = {"dut_v4": dut_v4, "dut_v6": dut_v6}
    if args.direction == "4to6":
        return {"src": args.peer_v4, "dst": dut_v4, "tsrc": dut_v6, "tdst": args.peer_v6,
                "family": "AF_INET", "cap": "ip6", **common}
    return {"src": args.peer_v6, "dst": dut_v6, "tsrc": dut_v4, "tdst": args.peer_v4,
            "family": "AF_INET6", "cap": "ip", **common}


def add_line(args, f: dict) -> str:
    return (f"add {args.iface} {args.direction} udp {f['src']} {args.sport} {f['dst']} "
            f"{args.dport} {f['tsrc']} {f['tdst']} {args.iface} {args.peer_mac}\n")


def peer_remote(args, f: dict) -> str:
    """One shell line for the peer: pcap to stdout in the background, send, wait."""
    filt = (f"({f['cap']} and src host {f['tsrc']} and dst host {f['tdst']} and udp "
            f"src port {args.sport} and udp dst port {args.dport}) or "
            f"(icmp and src host {f['dut_v4']}) or (icmp6 and src host {f['dut_v6']})")
    ttl = ("socket.IPPROTO_IP,socket.IP_TTL" if f["family"] == "AF_INET"
           else "socket.IPPROTO_IPV6,socket.IPV6_UNICAST_HOPS")
    sender = (f"import socket,time; s=socket.socket(socket.{f['family']},socket.SOCK_DGRAM); "
              f"s.setsockopt({ttl},{SEND_TTL}); "
              f"s.bind((\"{f['src']}\",{args.sport})); "
              f"[(s.sendto({PAYLOAD!r},(\"{f['dst']}\",{args.dport})),"
              f"time.sleep({SEND_GAP_S})) for _ in range({args.count})]")
    return ("sudo -n true && command -v tcpdump >/dev/null || exit 97; "
            f"sudo -n timeout {CAPTURE_S} tcpdump -n -U -w - -i {shlex.quote(args.peer_if)} "
            f"{shlex.quote(filt)} 2>/dev/null & sleep 1; "
            f"python3 -c {shlex.quote(sender)} || exit 98; wait; exit 0")


def peer_argv(args, f: dict) -> list[str]:
    return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=5", args.peer,
            peer_remote(args, f)]


def peer_round(args, f: dict) -> tuple[Capture, str]:
    argv = peer_argv(args, f)
    print(f"traffic: {shlex.join(argv)}")
    rc, out = run_cmd(argv, timeout=CAPTURE_S + 22, binary=True)
    err = "" if rc == 0 else {97: "no passwordless sudo or tcpdump on the peer",
                              98: "peer sender failed"}.get(rc, f"ssh exit {rc}")
    return analyze_capture(out, f, args.sport, args.dport), err


def software_translator(board: Board) -> str | None:
    """A loaded Jool or a JOOL rule could emit the translated frame instead of the FE."""
    if board.exists("/proc/modules"):
        for line in board.read("/proc/modules").splitlines():
            if line.split(" ", 1)[0] in TRANSLATOR_MODULES:
                return f"kernel module {line.split(' ', 1)[0]} is loaded"
    for argv in (["nft", "list", "ruleset"], ["iptables-save"], ["ip6tables-save"]):
        rc, out = run_cmd(argv)
        if rc == 0 and re.search(r"\bjool", out, re.IGNORECASE):
            return f"{argv[0]} has a JOOL rule"
    return None


def print_plan(args) -> None:
    dut_v4 = args.dut_v4 or "0.0.0.0"
    dut_v6 = args.dut_v6 or "::"
    f = flow(args, dut_v4, dut_v6)
    param = natpt_param(args.direction, f["tsrc"], f["tdst"])
    pcd = f"/sys/kernel/debug/fman_pcd/{args.fman}"
    note = "" if args.dut_v4 and args.dut_v6 else f" (DUT addresses read from {args.iface} at run time)"
    print(f"plan: NATPT_{args.direction} one-flow probe on {args.iface}{note}")
    print("  preflight: refuse eth0; require root and --cold-boot-id equal to "
          f"{BOOT_ID}; refuse when {MARKER.format(boot_id='<boot_id>')} exists; "
          "refuse while jool/jool_siit is loaded or a JOOL nft/iptables rule exists")
    print(f"  baseline (read-only): {pcd}/fe_flow, {pcd}/fe_ehash_stats, "
          f"ethtool -S {args.iface}, /sys/class/net/{args.iface}/statistics/*, dmesg")
    print(f"  detect: {FDO_MODULE}, {pcd}/fe_flow, {NATPT_NODE} reads 'natpt abi=1 ... "
          f"opcodes=0x51,0x52' and 'record none', {NATPT_PARAM}; otherwise INCONCLUSIVE, "
          "nothing written")
    print(f"  arm: {NATPT_PARAM} <- 1 if it is off; {NATPT_NODE} <- {add_line(args, f).strip()}")
    print(f"  expected opcodes: {expected_opcodes(args.direction).hex(' ')}")
    print(f"  NATPT param word: 0x{param[:4].hex()}  template: {param[4:].hex()}")
    print(f"  readback: {NATPT_NODE} 'record live ... dir={args.direction}' and one new "
          f"{pcd}/fe_flow record with those opcodes and that template")
    print(f"  traffic ({args.count} UDP packets, TTL {SEND_TTL}, {SEND_GAP_S}s apart), "
          f"ssh {args.peer}: {peer_remote(args, f)}")
    print(f"  check: TTL/hop limit {SEND_TTL - 1}, template addresses, checksums, "
          f"{'DF and IPv4 ID 1..N, ' if args.direction == '6to4' else ''}"
          f"frame = Ethernet + IP + {FINGERPRINT} bytes, no ICMP error from the DUT")
    print(f"  after: {pcd}/fe_ehash_stats pkt_count of the record, counters, dmesg")
    print(f"  cleanup: {NATPT_NODE} <- del; restore {NATPT_PARAM}; confirm 'record none' "
          "and that the record left fe_flow")
    print("  negative control: same packets again; expect no translated frame")
    print("dry run: nothing touched")


# --- live run ------------------------------------------------------------------------


def interface_addrs(iface: str) -> tuple[str | None, str | None]:
    rc, out = run_cmd(["ip", "-j", "addr", "show", "dev", iface])
    v4 = v6 = None
    if rc == 0:
        for link in json.loads(out or "[]"):
            for a in link.get("addr_info", []):
                if a.get("scope") != "global":
                    continue
                if a.get("family") == "inet" and v4 is None:
                    v4 = a.get("local")
                if a.get("family") == "inet6" and v6 is None:
                    v6 = a.get("local")
    return v4, v6


def snapshot(board: Board, args) -> dict:
    pcd = f"/sys/kernel/debug/fman_pcd/{args.fman}"
    snap = {"flows_text": "", "stats": {}, "flows": [], "counters": {}, "klog": []}
    if board.exists(f"{pcd}/fe_flow"):
        snap["flows_text"] = board.read(f"{pcd}/fe_flow")
        snap["flows"] = parse_fe_flow(snap["flows_text"])
    if board.exists(f"{pcd}/fe_ehash_stats"):
        snap["stats"] = parse_ehash_stats(board.read(f"{pcd}/fe_ehash_stats"))
    rc, out = run_cmd(["ethtool", "-S", args.iface])
    if rc == 0:
        snap["counters"].update(parse_ethtool(out))
    stat_dir = f"/sys/class/net/{args.iface}/statistics"
    for name in ("rx_errors", "tx_errors", "rx_dropped", "tx_dropped"):
        if board.exists(f"{stat_dir}/{name}"):
            snap["counters"][f"sysfs {name}"] = int(board.read(f"{stat_dir}/{name}").strip())
    rc, out = run_cmd(["dmesg"])
    snap["klog"] = out.splitlines() if rc == 0 else []
    return snap


def detect_interface(board: Board, args, snap: dict) -> str | None:
    pcd = f"/sys/kernel/debug/fman_pcd/{args.fman}"
    if not board.exists(FDO_MODULE):
        return "fdo.ko is not loaded"
    if not board.exists(f"{pcd}/fe_flow") or not board.exists(f"{pcd}/fe_ehash_stats"):
        return f"{pcd}/fe_flow or fe_ehash_stats missing (debugfs not mounted?)"
    if not board.exists(NATPT_NODE):
        return (f"fdo.ko has no NATPT programming interface ({NATPT_NODE}); load a "
                "CONFIG_NET_FDO_DEBUG_FS fdo.ko")
    if not board.exists(NATPT_PARAM):
        return f"{NATPT_NODE} exists but {NATPT_PARAM} does not"
    node = parse_natpt_node(board.read(NATPT_NODE))
    if node is None:
        return f"{NATPT_NODE} capability line not recognised"
    if node["abi"] != 1 or not {"0x51", "0x52"} <= set(node["opcodes"]):
        return f"{NATPT_NODE} offers abi={node['abi']} opcodes={','.join(node['opcodes'])}"
    if node["record"] != "none":
        return f"{NATPT_NODE} slot is not empty (record {node['record']}); cold boot"
    if "no ehash tables" in snap["flows_text"]:
        return f"no ehash table: {args.iface} is not FDO-engaged"
    return None


def new_klog(before: list[str], after: list[str]) -> list[str]:
    tail = after[len(before):] if after[:len(before)] == before else after
    return [line for line in tail if KLOG_RE.search(line)]


def live(args) -> int:
    board = Board(args.sysroot)
    if not args.cold_boot_id:
        raise Refusal("refusing a live run without --cold-boot-id: cold power-cycle the DUT "
                      f"(a warm reboot keeps BMI/MURAM state), record {BOOT_ID}, pass it")
    if args.sysroot == "/" and os.geteuid() != 0:
        raise Refusal("run as root (debugfs and module parameters)")
    boot_id = board.read(BOOT_ID).strip()
    if boot_id != args.cold_boot_id:
        raise Refusal(f"boot_id {boot_id} != --cold-boot-id {args.cold_boot_id}: the DUT "
                      "rebooted since the confirmed cold boot")
    marker = MARKER.format(boot_id=boot_id)
    if board.exists(marker):
        raise Refusal(f"{marker} exists: one probe flow per boot; cold boot again")
    if not board.exists(f"/sys/class/net/{args.iface}"):
        raise Refusal(f"{args.iface} does not exist")
    translator = software_translator(board)
    if translator:
        raise Refusal(f"{translator}: a software translator could fake a PASS; remove it")

    before = snapshot(board, args)
    existing = natpt_records(before["flows"])
    baseline = {"ehash_records": len(before["flows"]),
                "records_with_natpt_opcode": [f["rec"] for f in existing]}
    print(f"baseline: {len(before['flows'])} ehash record(s), "
          f"{len(existing)} already carrying 0x51/0x52")
    missing = detect_interface(board, args, before)
    if missing:
        return report(Observation(missing, False, "", None, 0, None, 0, {}, [],
                                  baseline=baseline), args)

    v4, v6 = interface_addrs(args.iface)
    dut_v4, dut_v6 = args.dut_v4 or v4, args.dut_v6 or v6
    if not dut_v4 or not dut_v6:
        raise Refusal(f"{args.iface} needs a global IPv4 and IPv6 address (or --dut-v4/--dut-v6)")
    f = flow(args, dut_v4, dut_v6)
    param = natpt_param(args.direction, f["tsrc"], f["tdst"])

    obs = Observation(None, False, "", None, 0, None, 0, {}, [], baseline=baseline)
    old_param = board.read(NATPT_PARAM).strip()
    cleanup_notes = []
    prev = {s: signal.signal(s, _raise_interrupt) for s in (signal.SIGINT, signal.SIGTERM)}
    board.write(marker, args.direction + "\n")
    try:
        if old_param not in ("Y", "1"):
            board.write(NATPT_PARAM, "1\n")
        line = add_line(args, f)
        print(f"program: {NATPT_NODE} <- {line.strip()}")
        try:
            board.write(NATPT_NODE, line)
        except OSError as e:
            obs.readback_reason = f"add refused: {e}"
        if not obs.readback_reason:
            armed = snapshot(board, args)
            print(f"readback: {board.read(NATPT_NODE).strip()}")
            rec, reason = find_programmed_record(before["flows"], armed["flows"],
                                                 args.direction, param)
            obs.programmed, obs.readback_reason, obs.record_dma = rec is not None, reason, rec
        if obs.programmed:
            hits0 = armed["stats"].get(obs.record_dma, {}).get("pkt_count", 0)
            cap, obs.capture_error = peer_round(args, f)
            obs.sent = args.count
            obs.captured, obs.frame_faults = cap.translated, cap.faults
            obs.fingerprint, obs.icmp_errors = cap.fingerprint, cap.icmp_errors
            after = snapshot(board, args)
            rec_after = after["stats"].get(obs.record_dma)
            obs.hits = None if rec_after is None else rec_after["pkt_count"] - hits0
            obs.error_deltas = error_deltas(before["counters"], after["counters"])
            obs.new_klog = new_klog(before["klog"], after["klog"])
    finally:
        try:
            board.write(NATPT_NODE, "del\n")
        except OSError as e:
            cleanup_notes.append(f"del failed: {e}")
        try:
            if old_param not in ("Y", "1"):
                board.write(NATPT_PARAM, old_param + "\n")
        except OSError as e:
            cleanup_notes.append(f"restore {NATPT_PARAM} failed: {e}")
        left = [r for r in natpt_records(snapshot(board, args)["flows"])
                if r["rec"] not in baseline["records_with_natpt_opcode"]]
        if left:
            cleanup_notes.append(f"record(s) still present: {[r['rec'] for r in left]}")
        node = parse_natpt_node(board.read(NATPT_NODE)) if board.exists(NATPT_NODE) else None
        if node is not None and node["record"] != "none":
            cleanup_notes.append(f"{NATPT_NODE} reads record {node['record']}")
        for s, h in prev.items():
            signal.signal(s, h)
    for note in cleanup_notes:
        print(f"CLEANUP INCOMPLETE: {note}; cold boot before any other experiment")
    if obs.programmed and not cleanup_notes and not obs.capture_error:
        print("negative control: the same packets with the record deleted")
        neg, err = peer_round(args, f)
        obs.negative = neg.translated
        if err:
            obs.negative, obs.capture_error = None, f"negative control: {err}"
    obs.baseline["cleanup"] = cleanup_notes or "clean"
    return report(obs, args)


def _raise_interrupt(signum, frame):
    raise KeyboardInterrupt(f"signal {signum}")


def report(obs: Observation, args) -> int:
    verdict, reasons = evaluate(obs)
    for r in reasons:
        print(f"evidence: {r}")
    print(f"VERDICT: {verdict} (NATPT_{args.direction} on {args.iface})")
    if args.json:
        print(json.dumps({"verdict": verdict, "reasons": reasons, "direction": args.direction,
                          "iface": args.iface, **asdict(obs)}, indent=2, sort_keys=True))
    return {"PASS": 0, "FAIL": 1}.get(verdict, 3)


def main(argv: list[str] | None = None) -> int:
    try:
        args = build_parser().parse_args(argv)
    except SystemExit as e:
        return e.code if isinstance(e.code, int) else 2
    try:
        validate_iface(args.iface)
        if args.dry_run:
            print_plan(args)
            return 0
        return live(args)
    except Refusal as e:
        print(f"fdo-natpt-probe: {e}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
