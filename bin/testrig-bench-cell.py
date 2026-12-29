#!/usr/bin/env python3
"""testrig-bench-cell.py: run one full-bench job's manifest rows on the rig and write one cells.csv line per rep.

  run [--rows-file F] [--dry-run]   rows from $OUTDIR/rows.json (written by the full-bench launcher)
  self-test                         parsers, row semantics and the verdict rules, no rig

The full-bench wrapper (.agents/skills/full-bench) switches the DUT to S0 or S1 with bin/testrig-fdo-mode.sh and
samples fe_arm around this run; this script never changes the mode. It sets up each row's topology at runtime,
measures REPS reps, proves the S1 hardware path (ehash hit deltas, xfrm offload state, CEETM offload, tc in_hw,
WGFP counters) and restores everything it changed, in reverse order, on success, error or SIGTERM. VyOS
configuration is committed and never saved.

Topology (bin/testrig-offload-quick.sh): dell1 10.99.1.112 / fd99:1::112 -- DUT eth3 10.99.1.185 / fd99:1::185;
DUT eth4 10.99.2.185 / fd99:2::185 -- dell2 10.99.2.113 / fd99:2::113. "Up" is LAN to WAN: dell1 to dell2, and
dell2 to dell1 for PPPoE (pppoe10 rides eth3). Down is iperf3 -R, Both is --bidir. The port-to-port rows (routed,
NAT44/66, port forward, VLAN, PPPoE) run one testrig-offload-quick.sh cell per rep with the row's streams and
direction (the bin/fdo-matrix-table.py cell mapping); the rig VLAN pair (10 -> 20) is also the VLAN-translate row.

cells.csv: row,channel,mode,metric,unit,value,verdict,proof_kind,proof_ref,fearm,raw_ref,direction,duration_s,note
fearm is left empty: the launcher merges its sampler verdict. A row that cannot run gets one BLOCKED or
UNSUPPORTED line whose note starts with gated:|needs-driver:|unsupported:|blocked:|cabling:, which full-bench
turns into a recorded reason. If the DUT stops answering, the current row is FAIL, later rows stay open and the
exit code is 4.

Env: FB_CHANNEL FB_MODE (S0|S1) OUTDIR  DUR=30 STEADY_FROM=10 MEASURE_TO=DUR-2 STREAMS=8 REPS=3
     UDP_RATE_MBIT=10000 SHAPER_MBIT=1000 CPS_P99_MS=0.73 FB_ALLOW_SEC_POLICER=1 (F12)
     FB_DUT2_OK=1 + FDO_DUT2 (bond rows borrow dut2 as transit peer over the dut1<->dut2 eth1/eth2 pair;
     DUT2_NS=n106 DUT2_NS_IF on dell2) PPPOE_PASSWORD (bridge-pppoe client on dell2;
     default: PPPOE_USER's secret in dell1 /etc/ppp/chap-secrets)
Hosts, key and GEN_IF come from bin/testrig_env.py. Never touches eth0.
"""
from __future__ import annotations

import contextlib
import csv
import itertools
import json
import os
import re
import secrets
import shlex
import signal
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import testrig_env
import testrig_iperf

FIELDS = ["row", "channel", "mode", "metric", "unit", "value", "verdict", "proof_kind", "proof_ref", "fearm",
          "raw_ref", "direction", "duration_s", "note"]
REASONS = ("gated", "needs-driver", "unsupported", "blocked", "cabling")
FDO_PARAM = "/sys/module/fdo/parameters/"
EHASH = "/sys/kernel/debug/fman_pcd/0/fe_ehash_stats"
WGFP_CTL = "/sys/kernel/debug/dpaa_wgfp/ctl"
NAT66_RULE = 'oifname "eth4" ip6 saddr fd99:1::/64 counter masquerade comment "SRC-NAT66-100"'
G1_4, G2_4, G1_6, G2_6 = "10.99.1.112", "10.99.2.113", "fd99:1::112", "fd99:2::113"
D3_4, D4_4, D3_6, D4_6 = "10.99.1.185", "10.99.2.185", "fd99:1::185", "fd99:2::185"
PORTS = range(5291, 5300)


def env_int(name: str, default: int) -> int:
    return int(os.environ.get(name) or default)


DUR = env_int("DUR", 30)
STEADY_FROM = env_int("STEADY_FROM", 10)
MEASURE_TO = env_int("MEASURE_TO", DUR - 2)
STREAMS = env_int("STREAMS", 8)
REPS = env_int("REPS", 3)
UDP_RATE_MBIT = env_int("UDP_RATE_MBIT", 10000)
SHAPER_MBIT = env_int("SHAPER_MBIT", 1000)


class Abort(Exception):
    """The rest of a feature group cannot run; the reason is recorded for its rows without a result."""

    def __init__(self, reason: str):
        if reason.split(":", 1)[0] not in REASONS:
            reason = "blocked: " + reason
        super().__init__(reason)
        self.reason = reason


class DutLost(Exception):
    pass


class CmdError(Exception):
    def __init__(self, where: str, cmd: str, rc: int, err: str):
        super().__init__(f"{where}: `{cmd[:140]}` rc={rc}: {err.strip()[-300:]}")


class MeasureError(Exception):
    pass


# --------------------------------------------------------------------------- row semantics
class Row:
    def __init__(self, d: dict[str, str]):
        self.d = d
        self.id, self.category, self.flow = d["row_id"], d.get("category", ""), d.get("flow", "")
        self.feature, self.metric, self.unit = d.get("feature", ""), d.get("metric", ""), d.get("unit", "")
        self.hw, self.proof = d.get("hw", ""), d.get("hw_proof", "none") or "none"
        f = self.flow.lower()
        self.direction = "bidir" if f.startswith("both") else "down" if f.startswith("down") else "up"
        m = re.search(r"(\d+) streams?", f) or re.search(r"(\d+) streams?", self.category.lower())
        self.streams = int(m.group(1)) if m else None
        self.v6 = "ipv6" in self.category.lower()

    def __repr__(self) -> str:
        return self.id


def handler_key(r: Row) -> str:
    if r.feature == "udp" and "fragmented" in r.category.lower():
        return "udp-frag"
    return FEATURE_HANDLER.get(r.feature, "")


# --------------------------------------------------------------------------- parsers
def parse_ehash(text: str) -> tuple[dict[str, int], dict[str, int]]:
    """Sampler output -> ({record: pkt_count} at A, at B)."""
    snaps: dict[str, dict[str, int]] = {"A": {}, "B": {}}
    cur = None
    for ln in text.splitlines():
        ln = ln.strip()
        if ln in ("A", "B"):
            cur = ln
        elif ln.startswith("E ") and cur:
            _, rec, cnt = ln.split()
            snaps[cur][rec] = snaps[cur].get(rec, 0) + int(cnt)
    if "A" not in text or "B" not in text:
        raise MeasureError("ehash sampler output incomplete")
    return snaps["A"], snaps["B"]


def ehash_delta(a: dict[str, int], b: dict[str, int]) -> int:
    """A record that is new, or whose count shrank (reused slot), counts in full."""
    return sum(cnt - a[rec] if rec in a and cnt >= a[rec] else cnt for rec, cnt in b.items())


def udp_rate(data: dict[str, Any]) -> tuple[float, float]:
    """iperf3 -u -J -> (received Gbit/s, received pps) summed over both directions for --bidir."""
    if not isinstance(data, dict) or data.get("error"):
        raise MeasureError(f"iperf3 failed: {data.get('error') if isinstance(data, dict) else 'invalid JSON'}")
    end = data.get("end") or {}
    bps = pps = 0.0
    for key, alt in (("sum_received", "sum"), ("sum_received_bidir_reverse", "sum_bidir_reverse")):
        s = end.get(key)
        if s and s.get("seconds"):
            bps += float(s["bits_per_second"])
            if s.get("packets") is not None:
                pps += (s["packets"] - s.get("lost_packets", 0)) / s["seconds"]
            else:
                pps += float(s["bits_per_second"]) / 8 / max(1, data["start"]["test_start"].get("blksize", 1400))
        elif end.get(alt) and end[alt].get("seconds"):
            s = end[alt]
            good = 1 - float(s.get("lost_percent", 0)) / 100
            bps += float(s["bits_per_second"]) * good
            pps += (s.get("packets", 0) - s.get("lost_packets", 0)) / s["seconds"]
        elif key == "sum_received":
            raise MeasureError("iperf3 UDP result has no receiver summary")
    return bps / 1e9, pps


def parse_fixed(text: str) -> dict[str, int]:
    """trex/fdo_fixed.py output -> {tx0, rx0, tx1, rx1}."""
    out = {}
    for m in re.finditer(r"port(\d) tx=(\d+) rx=(\d+)", text):
        out[f"tx{m.group(1)}"], out[f"rx{m.group(1)}"] = int(m.group(2)), int(m.group(3))
    if set(out) != {"tx0", "rx0", "tx1", "rx1"}:
        raise MeasureError("fdo_fixed.py output lacks per-port counters")
    return out


def parse_ping(text: str) -> float:
    rtts = [float(x) for x in re.findall(r"time=([0-9.]+) ms", text)]
    if len(rtts) < 10:
        raise MeasureError(f"only {len(rtts)} ping replies")
    return statistics.median(rtts)


def cps_pick(results: list[dict[str, Any]], p99_ms: float) -> tuple[int | None, int | None]:
    """Ramp results -> (highest cps with p99 <= p99_ms, highest cps overall), both with < 0.1 % failures."""
    good = [r for r in results if r.get("attempted") and r.get("failed", 0) <= 0.001 * r["attempted"]]
    p99 = [r["cps"] for r in good if r.get("connect_ms_p99") is not None and r["connect_ms_p99"] <= p99_ms]
    return (max(p99) if p99 else None), (max(r["cps"] for r in good) if good else None)


def wg_csv(text: str) -> dict[str, list[float]]:
    """testrig-wireguard.sh CSV -> {dir: [gbps per rep]}."""
    out: dict[str, list[float]] = {}
    for r in csv.DictReader(text.splitlines()):
        try:
            v = float(r["gbps"])
        except (KeyError, TypeError, ValueError):
            continue
        out.setdefault(r["dir"], []).append(v)
    return out


def quick_csv(text: str, cell: str) -> tuple[float, float, str]:
    """testrig-offload-quick.sh CSV -> (gbps, hw_ratio, verdict) of `cell` (its BIDIR=1 tag is `<cell>-bidir`)."""
    for r in csv.reader(text.splitlines()):
        if len(r) >= 11 and r[1] in (cell, f"{cell}-bidir"):
            if r[10] == "SKIP":
                raise Abort(f"blocked: testrig-offload-quick.sh found no path for {cell}")
            try:
                return float(r[2]), float(r[9]), r[10]
            except ValueError as e:
                raise MeasureError(f"bad quick CSV line {r}") from e
    raise MeasureError(f"quick CSV has no line for {cell}")


def dnsperf_qps(text: str) -> float:
    m = re.search(r"Queries per second:\s+([0-9.]+)", text)
    if not m:
        raise MeasureError("dnsperf printed no 'Queries per second'")
    return float(m.group(1))


def iperf2_mbps(text: str) -> float:
    """Sum of the per-receiver final reports of an iperf2 UDP server ('0.0-30.0 sec ... Mbits/sec')."""
    rates = []
    for m in re.finditer(r"0\.0+-\s*(\d+\.\d+) sec\s+\S+ \S+\s+([0-9.]+) ([KMG])bits/sec", text):
        if float(m.group(1)) >= DUR - 2:
            rates.append(float(m.group(2)) * {"K": 1e-3, "M": 1.0, "G": 1e3}[m.group(3)])
    if not rates:
        raise MeasureError("iperf2 receiver printed no final report")
    return sum(rates)


def gap_ms(data: dict[str, Any]) -> float:
    """Longest run of 0.1 s intervals below 10 % of the median rate, in ms (bond failover)."""
    rates = [iv["sum"]["bits_per_second"] for iv in data.get("intervals", [])]
    if len(rates) < 10:
        raise MeasureError("too few intervals for a failover measurement")
    floor = 0.1 * statistics.median(rates)
    run = best = 0
    for r in rates:
        run = run + 1 if r < floor else 0
        best = max(best, run)
    return best * 100.0


# --------------------------------------------------------------------------- verdicts
class Proof:
    def __init__(self, ok: bool = False, seen: bool = False, kind: str = "none", ref: str = "", note: str = ""):
        self.ok, self.seen, self.kind, self.ref, self.note = ok, seen, kind, ref, note


def judge(mode: str, row: Row, value: float | None, proof: Proof | None) -> tuple[str, str, str, str]:
    """-> (verdict, proof_kind, proof_ref, note)."""
    note = proof.note if proof else ""
    if value is None:
        return "FAIL", "none", "", note or "no value"
    if row.unit == "Gbit/s" and row.metric != "min_gbps" and value < 0.05:
        return "FAIL", "none", "", "; ".join(x for x in ("no traffic delivered", note) if x)
    if mode == "S0":
        if proof and proof.seen:
            return "INVALID", proof.kind, proof.ref, "hardware path active in S0; " + note
        return "PASS", "none", "", note
    if row.hw in ("Y", "G"):
        if proof and proof.ok and proof.kind == row.proof:
            return "PASS", proof.kind, proof.ref, note
        return "UNVERIFIED", proof.kind if proof else "none", proof.ref if proof else "", \
            note or f"no {row.proof} proof"
    return "PASS", "none", "", note


class Recorder:
    def __init__(self, path: Path, channel: str, mode: str):
        self.path, self.channel, self.mode = path, channel, mode
        self.touched: set = set()
        new = not path.exists()
        self.f = path.open("a", newline="")
        self.w = csv.DictWriter(self.f, fieldnames=FIELDS, lineterminator="\n")
        if new:
            self.w.writeheader()

    def emit(self, row: Row, value: Any, verdict: str, kind: str = "none", ref: str = "", raw: str = "",
             note: str = "", metric: str = "", unit: str = "", duration: Any = "") -> None:
        v = "" if value is None else (f"{value:.4f}".rstrip("0").rstrip(".") if isinstance(value, float)
                                      else str(value))
        self.w.writerow({"row": row.id, "channel": self.channel, "mode": self.mode,
                         "metric": metric or row.metric, "unit": unit or row.unit, "value": v, "verdict": verdict,
                         "proof_kind": kind, "proof_ref": ref, "fearm": "", "raw_ref": raw,
                         "direction": row.direction, "duration_s": duration, "note": note[:400]})
        self.f.flush()
        self.touched.add(row.id)
        print(f"  {row.id} {self.mode} {verdict} {v} {kind} {note[:100]}", flush=True)

    def reason(self, row: Row, reason: str) -> None:
        if row.id in self.touched:
            return
        if reason.startswith("gated:") and not (self.mode == "S1" and row.hw == "G"):
            reason = "blocked:" + reason.split(":", 1)[1]
        verdict = "UNSUPPORTED" if reason.startswith("unsupported:") else "BLOCKED"
        self.emit(row, None, verdict, note=reason)


# --------------------------------------------------------------------------- rig
class Rig:
    def __init__(self, mode: str, channel: str, outdir: Path, dry: bool):
        self.s = testrig_env.load()
        self.mode, self.channel, self.out, self.dry = mode, channel, outdir, dry
        self.hosts = {"dut": self.s.get("FDO_DUT", ""), "g1": self.s.get("GEN1", ""), "g2": self.s.get("GEN2", ""),
                      "dut2": self.s.get("FDO_DUT2", "")}
        self.local_g2 = os.environ.get("RUN_ON") == "dell2"
        missing = [k for k, v in self.hosts.items() if not v and k != "dut2" and not (k == "g2" and self.local_g2)]
        if missing and not dry:
            sys.exit(f"ERROR: rig hosts unknown: {missing} (testrig.env)")
        self.gen_if = self.s.get("GEN_IF", "enp1s0f0np0")
        self.undo: list[tuple[str, Callable[[], Any]]] = []
        self.nat66_removed = False
        (outdir / "raw").mkdir(parents=True, exist_ok=True)
        self.logf = (outdir / "adapter.log").open("a")
        self.rec: Recorder | None = None

    # ---- shell
    def log(self, msg: str) -> None:
        self.logf.write(f"{time.strftime('%H:%M:%S')} {msg}\n")
        self.logf.flush()

    def argv(self, where: str, cmd: str) -> list[str]:
        if where == "g2" and self.local_g2:
            return ["bash", "-c", cmd]
        return ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=8", "-o", "ServerAliveInterval=5",
                "-o", "ServerAliveCountMax=3", *testrig_env.key_args(self.s), self.hosts[where], cmd]

    def run(self, where: str, cmd: str, *, inp: str | None = None, timeout: int = 120,
            check: bool = True, quiet: bool = False) -> str:
        # stdin can carry secrets (the PPPoE options file), so only its size is logged.
        stdin = "" if inp is None else f"  <<< stdin ({len(inp)} bytes)"
        self.log(f"[{where}] {cmd}{stdin}")
        if self.dry:
            print(f"    [{where}] {cmd}{stdin}")
            return ""
        try:
            p = subprocess.run(self.argv(where, cmd), input=inp, capture_output=True, text=True, timeout=timeout,
                               stdin=None if inp is not None else subprocess.DEVNULL, check=False)
        except subprocess.TimeoutExpired as e:
            raise CmdError(where, cmd, -1, f"timeout after {timeout}s") from e
        self.log(f"  rc={p.returncode} out={'<quiet>' if quiet else repr(p.stdout[-400:])} err={p.stderr[-300:]!r}")
        if check and p.returncode:
            if where == "dut" and p.returncode == 255 and not self.alive():
                raise DutLost(f"DUT unreachable during `{cmd[:80]}`")
            raise CmdError(where, cmd, p.returncode, p.stderr or p.stdout)
        return p.stdout

    def ok(self, where: str, cmd: str, timeout: int = 60) -> bool:
        if self.dry:
            self.run(where, cmd)
            return True
        try:
            self.run(where, cmd, timeout=timeout)
            return True
        except CmdError:
            return False

    def popen(self, where: str, cmd: str, inp: str | None = None) -> subprocess.Popen:
        self.log(f"[{where} &] {cmd}")
        p = subprocess.Popen(self.argv(where, cmd), stdin=subprocess.PIPE if inp else subprocess.DEVNULL,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        if inp:
            assert p.stdin
            p.stdin.write(inp)
            p.stdin.close()
        return p

    def alive(self) -> bool:
        if self.dry:
            return True
        for wait in (0, 15):
            time.sleep(wait)
            try:
                if subprocess.run(self.argv("dut", "true"), capture_output=True, timeout=25,
                                  stdin=subprocess.DEVNULL, check=False).returncode == 0:
                    return True
            except subprocess.TimeoutExpired:
                pass
        return False

    # ---- undo
    def defer(self, desc: str, fn: Callable[[], Any]) -> None:
        self.undo.append((desc, fn))

    def defer_cmd(self, where: str, cmd: str) -> None:
        self.defer(f"[{where}] {cmd}", lambda: self.run(where, cmd, check=False, timeout=180))

    def unwind(self, mark: int = 0) -> None:
        while len(self.undo) > mark:
            desc, fn = self.undo.pop()
            self.log(f"undo: {desc}")
            try:
                fn()
            except Exception as e:  # noqa: BLE001  # keep unwinding: every later step restores something else
                self.log(f"undo failed: {desc}: {e}")
                print(f"WARNING: undo failed: {desc}: {e}", file=sys.stderr)

    @contextlib.contextmanager
    def scope(self) -> Iterator[None]:
        mark = len(self.undo)
        try:
            yield
        finally:
            self.unwind(mark)

    def do(self, where: str, cmd: str, undo: str = "", timeout: int = 120) -> str:
        out = self.run(where, cmd, timeout=timeout)
        if undo:
            self.defer_cmd(where, undo)
        return out

    # ---- DUT configuration
    def _commit(self, lines: list[str], where: str = "dut") -> tuple[bool, str]:
        script = "\n".join(["source /opt/vyatta/etc/functions/script-template", "configure", *lines, "commit",
                            "exit discard", ""])
        out = self.run(where, "vbash -s", inp=script, timeout=300, check=False)
        bad = re.search(r"commit failed|failed|error|invalid|not valid", out, re.IGNORECASE)
        return not bad, out

    def vyos(self, lines: list[str], undo: list[str], where: str = "dut") -> None:
        ok, out = self._commit(lines, where)
        if not ok:
            self._commit(undo, where)
            self.nat66_strip()
            raise Abort(f"blocked: VyOS commit failed on {where}: "
                        f"{' | '.join(ln for ln in out.splitlines() if ln.strip())[-250:]}")

        def back() -> None:
            ok2, out2 = self._commit(undo, where)
            self.nat66_strip()
            if not ok2:
                raise RuntimeError(f"VyOS undo commit failed on {where}: {out2[-200:]}")
        self.defer(f"vyos[{where}]: " + "; ".join(undo)[:120], back)
        self.nat66_strip()

    def exists_active(self, path: str, where: str = "dut") -> bool:
        if self.dry:
            return False
        return self.ok(where, f"cli-shell-api existsActive {path}")

    def free_name(self, path: str, where: str = "dut") -> None:
        if self.exists_active(path, where):
            raise Abort(f"blocked: `{path}` already exists in the running config of {where}; refusing to touch it")

    def nat66_remove(self) -> None:
        """The rig's persistent NAT66 masquerade would turn every routed IPv6 cell into NAT66."""
        if self.dry or "SRC-NAT66-100" not in self.run("dut", "sudo nft list chain ip6 vyos_nat POSTROUTING",
                                                       check=False):
            return
        self.nat66_removed = True
        self.nat66_strip()

        def restore() -> None:
            self.nat66_removed = False
            self.run("dut", "sudo nft list chain ip6 vyos_nat POSTROUTING | grep -q SRC-NAT66-100 || "
                     f"sudo nft add rule ip6 vyos_nat POSTROUTING {NAT66_RULE}")
        self.defer("restore SRC-NAT66-100", restore)

    def nat66_strip(self) -> None:
        if self.nat66_removed:
            self.run("dut", 'h=$(sudo nft -a list chain ip6 vyos_nat POSTROUTING | sed -n "s/.*SRC-NAT66-100.*# '
                     'handle \\([0-9]*\\)/\\1/p"); [ -z "$h" ] || sudo nft delete rule ip6 vyos_nat POSTROUTING '
                     'handle $h', check=False)

    def param(self, name: str, value: str) -> None:
        path = FDO_PARAM + name
        if self.dry:
            self.run("dut", f"echo {value} | sudo tee {path}")
            return
        old = self.run("dut", f"cat {path}", check=False).strip()
        if not old:
            raise Abort(f"unsupported: fdo.{name} is not exposed by this image")
        if old in (value, {"1": "Y", "0": "N"}.get(value, "?")):
            return
        if not self.ok("dut", f"echo {value} | sudo tee {path} >/dev/null"):
            raise Abort(f"blocked: cannot set fdo.{name}={value} at runtime")
        back = {"Y": "1", "N": "0"}.get(old, old)
        self.defer_cmd("dut", f"echo {back} | sudo tee {path} >/dev/null")

    def nft_nat(self, fam: str, oif: str, saddr: str) -> None:
        t = f"{fam} fdob"
        self.do("dut", f"sudo nft delete table {t} 2>/dev/null; sudo nft add table {t} && sudo nft 'add chain {t} "
                f"post {{ type nat hook postrouting priority srcnat ; }}' && sudo nft add rule {t} post oifname "
                f"{oif} {'ip' if fam == 'ip' else 'ip6'} saddr {saddr} masquerade",
                undo=f"sudo nft delete table {t}")

    # ---- generator helpers
    def route(self, where: str, net: str, via: str = "", dev: str = "") -> None:
        fam = "-6" if ":" in net else "-4"
        old = "" if self.dry else self.run(where, f"ip {fam} route show {net}", check=False).strip().splitlines()
        target = f"via {via}" + (f" dev {dev}" if dev else "") if via else f"dev {dev}"
        if old and target in old[0]:
            return
        self.run(where, f"sudo ip {fam} route replace {net} {target}")
        self.defer_cmd(where, f"sudo ip {fam} route replace {old[0]}" if old else f"sudo ip {fam} route del {net}")

    def addr(self, where: str, dev: str, cidr: str) -> None:
        fam = "-6" if ":" in cidr else "-4"
        self.do(where, f"sudo ip {fam} addr replace {cidr} dev {dev}" + (" nodad" if fam == "-6" else ""),
                undo=f"sudo ip {fam} addr del {cidr} dev {dev}")

    def require_tool(self, where: str, tool: str) -> None:
        if not self.ok(where, f"command -v {tool} >/dev/null"):
            raise Abort(f"blocked: {tool} is not installed on {where}")

    def rps(self, on: bool) -> None:
        mask = "$(printf %x $(( (1<<$(nproc)) - 1 )))" if on else "0"
        cmd = f"m={mask}; for q in /sys/class/net/{self.gen_if}/queues/rx-*/rps_cpus; do echo $m | sudo -n tee $q " \
              ">/dev/null; done"
        self.run("g1", cmd)
        if on:
            self.defer("dell1 RPS off", lambda: self.rps(False))

    def server(self, where: str) -> int:
        """An iperf3 server of our own; never 5201 or 5277 (other harnesses)."""
        for p in PORTS:
            if self.dry or not self.run(where, f"ss -Hltn sport = :{p}", check=False).strip():
                pid = f"/tmp/fb-iperf-{p}.pid"
                self.do(where, f"iperf3 -s -p {p} -D -I {pid}",
                        undo=f"[ -f {pid} ] && kill $(cat {pid}) 2>/dev/null; rm -f {pid}; true")
                time.sleep(0 if self.dry else 1)
                return p
        raise Abort(f"blocked: no free iperf3 port 5291-5299 on {where}")

    def server_pair(self) -> int:
        """iperf3 servers on dell1 and dell2 on one port: testrig-offload-quick.sh cells run in both directions."""
        for p in PORTS:
            if self.dry or not any(self.run(w, f"ss -Hltn sport = :{p}", check=False).strip() for w in ("g1", "g2")):
                for w in ("g1", "g2"):
                    pid = f"/tmp/fb-iperf-{p}.pid"
                    self.do(w, f"iperf3 -s -p {p} -D -I {pid}",
                            undo=f"[ -f {pid} ] && kill $(cat {pid}) 2>/dev/null; rm -f {pid}; true")
                time.sleep(0 if self.dry else 1)
                return p
        raise Abort("blocked: no iperf3 port 5291-5299 free on both generators")

    # ---- bridges (mirrors bin/testrig-fdo-bridge.sh)
    def bridge(self, members: list[str], name: str = "FBbr") -> None:
        for m in members:
            if not self.dry and "master" in self.run("dut", f"ip -o link show {m}"):
                raise Abort(f"blocked: {m} is already enslaved")
        self.do("dut", f"sudo ip link add {name} type bridge vlan_filtering 0 && sudo ip link set {name} mtu 1500",
                undo=f"sudo ip link del {name}")
        for m in members:
            self.do("dut", f"sudo ip link set {m} master {name}", undo=f"sudo ip link set {m} nomaster")
        self.run("dut", f"sudo ip link set {name} up")
        self.defer("wait for pppoe10", lambda: self.run(
            "dut", "for i in $(seq 1 90); do ip -o link show pppoe10 2>/dev/null | grep -q UP && exit 0; sleep 1; "
            "done; exit 0", timeout=120, check=False))
        time.sleep(0 if self.dry else 3)

    # ---- measurement
    def iperf(self, row: Row, rep: int, src: str, dst_ip: str, port: int, *, bind: str = "", udp_len: int = 0,
              streams: int | None = None, direction: str | None = None, rate_mbit: int = 0,
              interval: str = "1", dur: int = 0, tag: str = "") -> tuple[dict[str, Any], str]:
        dur = dur or DUR
        cmd = iperf_cmd(dst_ip, port, streams or row.streams or STREAMS, dur, direction or row.direction,
                        bind=bind, udp_len=udp_len, rate_mbit=rate_mbit, interval=interval)
        raw = self.out / "raw" / f"{row.id}-{self.mode}-r{rep}{tag}.json"
        out = self.run(src, cmd, timeout=dur + 90, check=False)
        raw.write_text(out)
        try:
            data = json.loads(out)
        except ValueError as e:
            raise MeasureError(f"iperf3 printed no JSON: {out[-200:]!r}") from e
        return data, str(raw.relative_to(self.out))

    def tcp_gbps(self, data: dict[str, Any], raw: str, row: Row, streams: int | None = None,
                 direction: str | None = None, dur: int = 0) -> tuple[float, int]:
        n = streams or row.streams or STREAMS
        try:
            rep = testrig_iperf.measure_tcp(data, dur or DUR, STEADY_FROM, MEASURE_TO,
                                            direction=direction or row.direction, streams=n,
                                            congestion=testrig_iperf.expected_congestion(n))
        except ValueError as e:
            raise MeasureError(str(e)) from e
        testrig_iperf.report_json(self.out / raw, rep)
        return rep["gbps"], rep["tcp_mss"]


class Ehash:
    """fe_ehash_stats pkt_count delta over the scored window, compared with the packets iperf3 moved."""
    SCRIPT = ("hits(){ sudo cat " + EHASH + " | sed -n 's/.*record_dma=\\(0x[0-9a-f]*\\).*pkt_count=\\([0-9]*\\)"
              ".*/E \\1 \\2/p'; }; sleep $1; echo A; hits; sleep $2; echo B; hits\n")

    def __init__(self, rig: Rig, row: Row, rep: int):
        self.rig, self.row, self.rep = rig, row, rep
        self.p = rig.popen("dut", f"bash -s -- {STEADY_FROM} {MEASURE_TO - STEADY_FROM}", inp=self.SCRIPT)

    def proof(self, gbps: float, pkt_bytes: int) -> Proof:
        try:
            out, err = self.p.communicate(timeout=MEASURE_TO + 60)
        except subprocess.TimeoutExpired:
            self.p.kill()
            return Proof(note="ehash sampler timed out")
        ref = self.rig.out / "raw" / f"{self.row.id}-{self.rig.mode}-r{self.rep}.ehash.txt"
        ref.write_text(out + err)
        try:
            a, b = parse_ehash(out)
        except MeasureError as e:
            return Proof(note=str(e))
        hits = ehash_delta(a, b)
        est = gbps * 1e9 / 8 / max(1, pkt_bytes) * (MEASURE_TO - STEADY_FROM)
        ratio = hits / est if est else 0.0
        return Proof(ok=ratio >= 0.9, seen=ratio > 0.1, kind="ehash", ref=str(ref.relative_to(self.rig.out)),
                     note=f"ehash hits {hits} / est {est:.0f} pkts = {ratio:.2f}")


# --------------------------------------------------------------------------- measuring loops
def reps(rig: Rig, row: Row, one: Callable[[int], tuple[float | None, Proof | None, str]],
         n: int = 0) -> None:
    """one(rep) -> (value, proof, raw_ref). A MeasureError is a FAIL rep; a dead DUT stops the job."""
    assert rig.rec
    for rep in range(1, (n or REPS) + 1):
        if rig.dry:
            rig.rec.emit(row, None, "NOT_RUN", note="dry-run")
            return
        try:
            value, proof, raw = one(rep)
            v, kind, ref, note = judge(rig.mode, row, value, proof)
            rig.rec.emit(row, value, v, kind, ref, raw, note, duration=DUR)
        except MeasureError as e:
            rig.rec.emit(row, None, "FAIL", note=f"rep {rep}: {e}")
        if not rig.alive():
            raise DutLost(f"{row.id} rep {rep}")


def flow(rig: Rig, row: Row, src: str, dst: str, dst_ip: str, *, bind: str = "", udp_len: int = 0,
         prove: bool | None = None, port: int = 0, post: Callable[[int], Proof] | None = None) -> None:
    """One iperf3 row: TCP Gbit/s (steady window) or UDP received Gbit/s, with the ehash proof when the row has one
    (or `post(rep)`, a prover sampled right after each rep)."""
    port = port or rig.server(dst)
    prove = row.proof == "ehash" if prove is None else prove

    def one(rep: int) -> tuple[float | None, Proof | None, str]:
        probe = Ehash(rig, row, rep) if prove else None
        data, raw = rig.iperf(row, rep, src, dst_ip, port, bind=bind, udp_len=udp_len)
        if udp_len:
            gbps, _ = udp_rate(data)
            size = udp_len
        else:
            gbps, size = rig.tcp_gbps(data, raw, row)
        pr = probe.proof(gbps, size) if probe else post(rep) if post else None
        return gbps, pr, raw
    reps(rig, row, one)


# --------------------------------------------------------------------------- handlers
def addrs(v6: bool, kind: str) -> tuple[str, str, str, str]:
    """-> (dell1 address, dell2 address, DUT eth3, DUT eth4) for kind routed|vlan."""
    if kind == "vlan":
        return ("fd99:10::112", "fd99:20::113", "fd99:10::185", "fd99:20::185") if v6 else \
            ("10.99.10.112", "10.99.20.113", "10.99.10.185", "10.99.20.185")
    return (G1_6, G2_6, D3_6, D4_6) if v6 else (G1_4, G2_4, D3_4, D4_4)


def h_routed(rig: Rig, rows: list[Row]) -> None:
    """udp (routed), udp-nat, udp-vlan, udp-pppoe: 1400 B UDP at UDP_RATE_MBIT offered per direction."""
    for (feat, v6), grp in itertools.groupby(rows, key=lambda r: (r.feature, r.v6)):
        grp = list(grp)
        with rig.scope():
            if feat == "udp-pppoe":
                if not rig.ok("dut", "ip -o link show pppoe10 | grep -q UP"):
                    raise Abort("blocked: DUT pppoe10 is not up")
                rig.rps(True)
                far = "fd99:50::1" if v6 else "10.99.50.1"
                for r in grp:
                    flow(rig, r, "g2", "g1", far, bind=G2_6 if v6 else G2_4, udp_len=1400)
                continue
            a1, a2, _, _ = addrs(v6, "vlan" if feat == "udp-vlan" else "routed")
            if feat == "udp-vlan" and not rig.ok("dut", "ip -o addr show eth3.10 | grep -q inet && "
                                                 "ip -o addr show eth4.20 | grep -q inet"):
                raise Abort("blocked: DUT eth3.10/eth4.20 are not configured")
            if feat == "udp-nat":
                rig.nft_nat("ip6" if v6 else "ip", "eth4", "fd99:1::/64" if v6 else "10.99.1.0/24")
            for r in grp:
                flow(rig, r, "g1", "g2", a2, bind=a1, udp_len=1400)


def h_udp_frag(rig: Rig, rows: list[Row]) -> None:
    """M261: 2000 B UDP datagrams, IP-fragmented by dell1, routed through the DUT."""
    for r in rows:
        flow(rig, r, "g1", "g2", G2_4, bind=G1_4, udp_len=2000, prove=False)


def h_bridge(rig: Rig, rows: list[Row]) -> None:
    """bridge, bridge-b7b, udp-bridge: runtime Linux bridge on the DUT (bin/testrig-fdo-bridge.sh topology)."""
    for b7b, grp in itertools.groupby(rows, key=lambda r: r.feature == "bridge-b7b"):
        grp = list(grp)
        with rig.scope():
            rig.param("bridge_offload", "1" if rig.mode == "S1" else "0")
            if b7b:
                # VLAN subinterfaces as bridge members: dell1 tags 10, dell2 tags 20, the DUT bridges the two.
                members = ["eth3.10", "eth4.20"]
                g1if, g2if = f"{rig.gen_if}.10", f"{rig.gen_if}.20"
                for w, d in (("g1", g1if), ("g2", g2if)):
                    if not rig.ok(w, f"ip link show {d} >/dev/null"):
                        raise Abort(f"blocked: {w} has no {d}")
                saved = "" if rig.dry else rig.run("dut", "ip -o addr show eth3.10; ip -o addr show eth4.20")
                for ln in saved.splitlines():
                    m = re.match(r"\d+: (\S+)\s+(inet6?) (\S+)", ln)
                    if m and not m.group(3).startswith("fe80"):
                        rig.do("dut", f"sudo ip addr del {m.group(3)} dev {m.group(1)}",
                               undo=f"sudo ip addr replace {m.group(3)} dev {m.group(1)}")
            else:
                members = ["eth3", "eth4"]
                g1if = g2if = rig.gen_if
            rig.bridge(members)
            for v6, sub in itertools.groupby(grp, key=lambda r: r.v6):
                sub = list(sub)
                net = "fd99:78" if (b7b and v6) else "10.99.78" if b7b else "fd99:77" if v6 else "10.99.77"
                sep = "::" if v6 else "."
                a1, a2 = f"{net}{sep}112", f"{net}{sep}113"
                plen = "/64" if v6 else "/24"
                rig.addr("g1", g1if, a1 + plen)
                rig.addr("g2", g2if, a2 + plen)
                time.sleep(0 if rig.dry else 2)
                if not rig.ok("g1", f"ping -c 3 -W 2 {a2} >/dev/null"):
                    raise Abort("blocked: no path through the runtime bridge")
                for r in sub:
                    flow(rig, r, "g1", "g2", a2, bind=a1, udp_len=1400 if r.feature == "udp-bridge" else 0)


def h_irb(rig: Rig, rows: list[Row]) -> None:
    """F20-F25: eth3 in a runtime bridge that carries the LAN address; routed to and from eth4."""
    with rig.scope():
        rig.param("irb_mixed_profile", "1")
        saved = "" if rig.dry else rig.run("dut", "ip -o addr show eth3")
        rig.bridge(["eth3"])
        for ln in saved.splitlines():
            m = re.match(r"\d+: eth3\s+(inet6?) (\S+)", ln)
            if m and not m.group(2).startswith("fe80"):
                rig.do("dut", f"sudo ip addr del {m.group(2)} dev eth3; sudo ip addr replace {m.group(2)} dev FBbr",
                       undo=f"sudo ip addr del {m.group(2)} dev FBbr; sudo ip addr replace {m.group(2)} dev eth3")
        if rig.dry:
            rig.run("dut", "move eth3 addresses to FBbr")
        rig.nat66_remove()
        time.sleep(0 if rig.dry else 3)
        for r in rows:
            a1, a2, _, _ = addrs(r.v6, "routed")
            flow(rig, r, "g1", "g2", a2, bind=a1)


def pppoe_secret(rig: Rig) -> str:
    """PPPOE_PASSWORD if set, else PPPOE_USER's secret in dell1's /etc/ppp/chap-secrets (as testrig-pppoe-vendor.sh)."""
    pw = rig.s.get("PPPOE_PASSWORD") or os.environ.get("PPPOE_PASSWORD", "")
    if not pw and not rig.dry:
        user = rig.s["PPPOE_USER"]
        pw = rig.run("g1", f"sudo awk -v u={shlex.quote(user)} '{{n=$1; gsub(/\"/, \"\", n)}} n == u {{print $3}}' "
                     "/etc/ppp/chap-secrets", check=False, quiet=True).strip().strip('"')
    if not pw:
        raise Abort(f"blocked: no PPPoE secret: set PPPOE_PASSWORD or add {rig.s.get('PPPOE_USER')} to dell1 "
                    "/etc/ppp/chap-secrets")
    return pw


def h_bridge_pppoe(rig: Rig, rows: list[Row]) -> None:
    """F26-F28: dell2 runs a PPPoE client through the DUT bridge to dell1's PPPoE server (10.99.50.1)."""
    pw = pppoe_secret(rig)
    rig.require_tool("g2", "pppd")
    with rig.scope():
        if rig.mode == "S1":
            rig.param("bridge_pppoe_session", "1")
            rig.param("bridge_offload", "1")
        else:
            rig.param("bridge_offload", "0")
        rig.bridge(["eth3", "eth4"])
        plugin, user = rig.s["PPPOE_PLUGIN"], rig.s["PPPOE_USER"]
        # The secret reaches pppd through a root-only options file, never argv or the log.
        rig.run("g2", "sudo install -m 600 /dev/stdin /run/fb-ppp77.opts", inp=f"user {user}\npassword {pw}\n")
        rig.defer_cmd("g2", "sudo rm -f /run/fb-ppp77.opts")
        rig.do("g2", f"sudo pppd plugin {plugin} {rig.gen_if} file /run/fb-ppp77.opts "
               "unit 77 noipdefault nodefaultroute noauth persist maxfail 3 mtu 1492 mru 1492 updetach",
               undo="[ -f /run/ppp77.pid ] && sudo kill $(head -1 /run/ppp77.pid); true", timeout=60)
        local = "" if rig.dry else rig.run("g2", "ip -4 -o addr show ppp77 | awk '{print $4}' | cut -d/ -f1").strip()
        if not local and not rig.dry:
            raise Abort("blocked: dell2 ppp77 got no address")
        rig.rps(True)
        for r in rows:
            flow(rig, r, "g2", "g1", "10.99.50.1", bind=local or "PPP77")


def h_qinq(rig: Rig, rows: list[Row]) -> None:
    """F29-31 (802.1Q outer, fdo.qinq_offload) and M080-82 (802.1ad): S-tag 100, C-tag 10 on eth3."""
    for feat, grp in itertools.groupby(rows, key=lambda r: r.feature):
        grp = list(grp)
        proto = "802.1q" if feat == "qinq-8021q" else "802.1ad"
        with rig.scope():
            if feat == "qinq-8021q" and rig.mode == "S1":
                rig.param("qinq_offload", "1")
            rig.free_name("interfaces ethernet eth3 vif-s 100")
            rig.vyos([f"set interfaces ethernet eth3 vif-s 100 protocol {proto}",
                      "set interfaces ethernet eth3 vif-s 100 vif-c 10 address 10.99.110.185/24"],
                     ["delete interfaces ethernet eth3 vif-s 100"])
            rig.do("g1", f"sudo ip link add link {rig.gen_if} name fbq100 type vlan proto {proto} id 100 && "
                   "sudo ip link add link fbq100 name fbq100.10 type vlan id 10 && sudo ip link set fbq100 up && "
                   "sudo ip link set fbq100.10 up", undo="sudo ip link del fbq100.10; sudo ip link del fbq100")
            rig.addr("g1", "fbq100.10", "10.99.110.112/24")
            rig.route("g1", "10.99.2.0/24", via="10.99.110.185", dev="fbq100.10")
            rig.route("g2", "10.99.110.0/24", via=D4_4)
            for r in grp:
                flow(rig, r, "g1", "g2", G2_4, bind="10.99.110.112")


def h_ipfix(rig: Rig, rows: list[Row]) -> None:
    """F69: IPFIX (netflow v10) export from eth3/eth4 to dell2 while routed TCP flows."""
    with rig.scope():
        rig.free_name("system flow-accounting")
        rig.vyos(["set system flow-accounting netflow version 10",
                  "set system flow-accounting netflow server 10.99.2.113 port 2055",
                  "set system flow-accounting netflow interface eth3",
                  "set system flow-accounting netflow interface eth4"],
                 ["delete system flow-accounting"])
        rig.nat66_remove()
        for r in rows:
            flow(rig, r, "g1", "g2", G2_4, bind=G1_4)


def h_hwfrag(rig: Rig, rows: list[Row]) -> None:
    """F62/F63: eth4.20 at MTU 1400, DF clear on dell1: the DUT fragments 1472/1452 B datagrams."""
    with rig.scope():
        if not rig.ok("dut", "ip -o addr show eth4.20 | grep -q inet"):
            raise Abort("blocked: DUT eth4.20 is not configured")
        old = "1500" if rig.dry else rig.run("dut", "cat /sys/class/net/eth4.20/mtu").strip()
        rig.do("dut", "sudo ip link set dev eth4.20 mtu 1400", undo=f"sudo ip link set dev eth4.20 mtu {old}")
        pm = "0" if rig.dry else rig.run("g1", "sysctl -n net.ipv4.ip_no_pmtu_disc").strip()
        rig.do("g1", "sudo sysctl -qw net.ipv4.ip_no_pmtu_disc=1",
               undo=f"sudo sysctl -qw net.ipv4.ip_no_pmtu_disc={pm}")
        for r in rows:
            with rig.scope():
                if r.v6 and rig.mode == "S1":
                    rig.param("ipv6_hw_frag", "1")
                a1, a2 = ("fd99:1::112", "fd99:20::113") if r.v6 else (G1_4, "10.99.20.113")
                flow(rig, r, "g1", "g2", a2, bind=a1, udp_len=1452 if r.v6 else 1472)


def h_acl(rig: Rig, rows: list[Row]) -> None:
    """F68: tc-flower exact-match drop on eth3 ingress, TRex 64 B at line rate (needs TRex up on dell1)."""
    if not rig.ok("g1", "pgrep -x t-rex-64 >/dev/null || pgrep -f '_t-rex-64' >/dev/null"):
        raise Abort("blocked: TRex is not running on dell1 (W5 TRex window)")
    hw = "skip_sw" if rig.mode == "S1" else "skip_hw"
    match = "protocol ip flower ip_proto udp src_ip 10.99.1.112 dst_ip 10.99.2.113 src_port 1025 dst_port 5000"
    for r in rows:
        with rig.scope():
            have = "" if rig.dry else rig.run("dut", "tc qdisc show dev eth3", check=False)
            if "clsact" not in have and "ingress" not in have:
                rig.do("dut", "sudo tc qdisc add dev eth3 clsact", undo="sudo tc qdisc del dev eth3 clsact")
            if not rig.ok("dut", f"sudo tc filter add dev eth3 ingress pref 49999 {match} {hw} action drop"):
                raise Abort(f"unsupported: eth3 rejects a {hw} flower drop rule")
            rig.defer_cmd("dut", "sudo tc filter del dev eth3 ingress pref 49999")
            secs = 10

            def one(rep: int, r: Row = r, secs: int = secs) -> tuple[float | None, Proof | None, str]:
                out = rig.run("g1", f"cd /opt/trex && sudo python3 fdo_fixed.py 64 1 100% {secs} 0 2>&1",
                              timeout=secs + 120, check=False)
                raw = rig.out / "raw" / f"{r.id}-{rig.mode}-r{rep}.trex.txt"
                st = rig.run("dut", "tc -s filter show dev eth3 ingress", check=False)
                raw.write_text(out + "\n--- tc\n" + st)
                c = parse_fixed(out)
                mpps = max(0, c["tx0"] - c["rx1"]) / secs / 1e6
                in_hw = "in_hw" in st and "not_in_hw" not in st
                return mpps, Proof(ok=in_hw, seen=in_hw, kind="tc-hw", ref=str(raw.relative_to(rig.out)),
                                   note=f"tx0={c['tx0']} rx1={c['rx1']} in_hw={in_hw}"), str(raw.relative_to(rig.out))
            reps(rig, r, one)


def h_ceetm(rig: Rig, rows: list[Row]) -> None:
    """M144-150, F65-67: HTB on eth3+eth4, `offload` in S1 (CEETM) and software in S0; DSCP-classified leaves."""
    off = " offload" if rig.mode == "S1" else ""

    def tree(dev: str, mbit: int, leaves: list[tuple[str, str, str]], dscp: dict[int, str]) -> None:
        """Port root, one channel at `mbit` (rate == ceil), leaves; unclassified traffic goes to the last leaf."""
        rate = f"{mbit}mbit"
        dflt = leaves[-1][0].split(":")[1]
        root = "" if rig.dry else rig.run("dut", f"tc qdisc show dev {dev} root", check=False)
        if root and not re.match(r"qdisc (mq|pfifo_fast|noqueue|fq_codel|fq) ", root):
            raise Abort(f"blocked: {dev} already has a configured root qdisc ({root.split()[1]})")
        rig.do("dut", f"sudo tc qdisc replace dev {dev} root handle 1: htb default {dflt}{off} && sudo tc class add "
               f"dev {dev} parent 1: classid 1:1 htb rate {rate} ceil {rate}", undo=f"sudo tc qdisc del dev {dev} root")
        for cid, extra, child in leaves:
            rig.run("dut", f"sudo tc class add dev {dev} parent 1:1 classid {cid} htb rate {rate} ceil {rate} {extra}")
            if child:
                rig.run("dut", f"sudo tc qdisc replace dev {dev} parent {cid} {child}")
        if dscp:
            have = "" if rig.dry else rig.run("dut", f"tc qdisc show dev {dev}", check=False)
            if "clsact" in have:
                raise Abort(f"blocked: {dev} already has a clsact qdisc; refusing to share it")
            rig.do("dut", f"sudo tc qdisc add dev {dev} clsact", undo=f"sudo tc qdisc del dev {dev} clsact")
            for d, cid in dscp.items():
                rig.run("dut", f"sudo tc filter add dev {dev} egress protocol ip flower ip_dscp {d} action skbedit "
                        f"priority {cid}")

    def proof(dev: str, ref: str) -> Proof:
        q = rig.run("dut", f"tc -s qdisc show dev {dev}; tc -s class show dev {dev}", check=False)
        (rig.out / ref).write_text(q)
        off_on = bool(re.search(r"qdisc htb 1: root .*offload", q))
        sent = bool(re.search(r"class htb 1:[1-9][0-9]* parent 1:1 .*\n\s*Sent [1-9]", q))
        return Proof(ok=off_on and sent, seen=off_on, kind="ceetm", ref=ref,
                     note="" if off_on and sent else f"htb offload={off_on} leaf traffic={sent}")

    for r in rows:
        with rig.scope():
            f = r.flow.lower()
            if r.feature == "ceetm" and "latency" not in f:
                mbit = 10000 if "highest" in f else SHAPER_MBIT
                for d in ("eth3", "eth4"):
                    tree(d, mbit, [("1:10", "prio 0", "" if off else "fq_codel")], {})
                dev = "eth3" if r.direction == "down" else "eth4"
                flow(rig, r, "g1", "g2", G2_4, bind=G1_4, prove=False,
                     post=lambda rep, r=r, dev=dev: proof(dev, f"raw/{r.id}-{rig.mode}-r{rep}.tc.txt"))
                continue
            if r.feature == "ceetm" or r.feature == "ceetm-wred":
                mbit = 2000 if "2 gbit" in f else SHAPER_MBIT
                if r.feature == "ceetm-wred":
                    child = "red limit 400000 min 30000 max 90000 avpkt 1000 burst 55 probability 0.1"
                elif "fifo" in f or off:
                    child = "pfifo limit 1000" if not off else ""
                else:
                    child = "fq_codel"
                tree("eth4", mbit, [("1:10", "prio 0", child)], {})
                port = rig.server("g2")

                def one(rep: int, r: Row = r, port: int = port) -> tuple[float | None, Proof | None, str]:
                    load = rig.popen("g1", f"timeout {DUR + 30}s iperf3 -c {G2_4} -B {G1_4} -p {port} -P 8 "
                                     f"-t {DUR} -J")
                    time.sleep(STEADY_FROM)
                    out = rig.run("g1", f"ping -i 0.02 -c 200 -W 1 {G2_4}", timeout=60, check=False)
                    load.communicate(timeout=DUR + 60)
                    raw = f"raw/{r.id}-{rig.mode}-r{rep}.ping.txt"
                    (rig.out / raw).write_text(out)
                    return parse_ping(out), proof("eth4", f"raw/{r.id}-{rig.mode}-r{rep}.tc.txt"), raw
                reps(rig, r, one)
                continue
            if r.feature == "ceetm-wbfs":
                # two weighted leaves 3:1 (quantum), DSCP 10 -> 1:10, DSCP 20 -> 1:20; F65 records |share - 75 %|
                tree("eth4", SHAPER_MBIT, [("1:10", "quantum 30000", "" if off else "pfifo"),
                                           ("1:20", "quantum 10000", "" if off else "pfifo")], {10: "1:10", 20: "1:20"})
                want = 0.75
            else:  # ceetm-prio: strict priority, high class prio 0 vs low prio 1
                tree("eth4", SHAPER_MBIT, [("1:10", "prio 0", "" if off else "pfifo"),
                                           ("1:20", "prio 1", "" if off else "pfifo")], {10: "1:10", 20: "1:20"})
                want = 0.0
            ports = (rig.server("g2"), rig.server("g2"))

            def one2(rep: int, r: Row = r, ports: tuple[int, int] = ports,
                     want: float = want) -> tuple[float | None, Proof | None, str]:
                rate = f"{SHAPER_MBIT}M"
                ps = [rig.popen("g1", f"timeout {DUR + 30}s iperf3 -c {G2_4} -B {G1_4} -p {p} -u -l 1400 -b {rate} "
                                f"-S {tos} -t {DUR} -J") for p, tos in zip(ports, (40, 80))]
                rates = []
                for i, p in enumerate(ps):
                    out, _ = p.communicate(timeout=DUR + 60)
                    (rig.out / "raw" / f"{r.id}-{rig.mode}-r{rep}-c{i}.json").write_text(out)
                    try:
                        rates.append(udp_rate(json.loads(out))[0])
                    except ValueError as e:
                        raise MeasureError(f"class {i}: {e}") from e
                raw = f"raw/{r.id}-{rig.mode}-r{rep}-c0.json"
                pr = proof("eth4", f"raw/{r.id}-{rig.mode}-r{rep}.tc.txt")
                pr.note = f"class rates {rates[0]:.3f}/{rates[1]:.3f} Gbit/s"
                if r.feature == "ceetm-wbfs":
                    tot = sum(rates)
                    return (abs(rates[0] / tot - want) * 100 if tot else None), pr, raw
                return rates[0], pr, raw
            reps(rig, r, one2)


def h_cps(rig: Rig, rows: list[Row]) -> None:
    """M218/M219: testrig-cps.py ramp dell1 -> dell2 through the DUT (routed)."""
    p99 = float(os.environ.get("CPS_P99_MS") or 0.73)
    ramp = [int(x) for x in (os.environ.get("CPS_RAMP") or "2000 5000 10000 15000 20000 25000 30000 35000").split()]
    with rig.scope():
        for w in ("g1", "g2"):
            if w == "g2" and rig.local_g2:
                rig.run("g2", f"cp {HERE}/testrig-cps.py /tmp/fb-cps.py")
            else:
                src = (HERE / "testrig-cps.py").read_text()
                rig.run(w, "cat > /tmp/fb-cps.py", inp=src)
        port = 8095
        rig.do("g2", f"setsid nohup python3 /tmp/fb-cps.py serve {port} 8 > /tmp/fb-cps-serve.log 2>&1 < /dev/null & "
               "echo $! > /tmp/fb-cps.pid", undo="[ -f /tmp/fb-cps.pid ] && kill -- -$(cat /tmp/fb-cps.pid) "
               "2>/dev/null; pkill -f 'fb-cps.py serve' ; rm -f /tmp/fb-cps.pid; true")
        time.sleep(0 if rig.dry else 2)
        cache: dict[int, tuple[int | None, int | None, str]] = {}

        def ramp_run(rep: int) -> tuple[int | None, int | None, str]:
            if rep in cache:
                return cache[rep]
            res = []
            for rate in ramp:
                out = rig.run("g1", f"python3 /tmp/fb-cps.py run {G1_4} {G2_4} {port} {rate} 10 0 8", timeout=120,
                              check=False)
                try:
                    j = json.loads(out.strip().splitlines()[-1])
                except (ValueError, IndexError):
                    break
                res.append(j)
                if j.get("failed", 0) > 0.01 * max(1, j.get("attempted", 1)):
                    break
            raw = f"raw/cps-{rig.mode}-r{rep}.jsonl"
            (rig.out / raw).write_text("".join(json.dumps(x) + "\n" for x in res))
            a, b = cps_pick(res, p99)
            cache[rep] = (a, b, raw)
            return cache[rep]
        for r in rows:
            def one(rep: int, r: Row = r) -> tuple[float | None, Proof | None, str]:
                a, b, raw = ramp_run(rep)
                v = a if "p99" in r.flow else b
                if v is None:
                    raise MeasureError("no ramp step met the failure/latency bound")
                return float(v), None, raw
            reps(rig, r, one)


def h_host(rig: Rig, rows: list[Row]) -> None:
    """M258-260: TCP to and from the DUT's own eth3 address (iperf3 server on the DUT)."""
    rig.require_tool("dut", "iperf3")
    with rig.scope():
        port = rig.server("dut")
        for r in rows:
            flow(rig, r, "g1", "dut", D3_4, bind=G1_4, prove=False, port=port)


def h_wgfp(rig: Rig, rows: list[Row]) -> None:
    """F17-19: testrig-wireguard.sh wg-v4 with dpaa_wgfp spread on (S1: WGFP=1, counters gate every attempt)."""
    with rig.scope():
        wgfp = rig.mode == "S1"
        if wgfp:
            cur = "" if rig.dry else rig.run("dut", f"sudo cat {WGFP_CTL}", check=False)
            if not rig.dry and not cur:
                raise Abort(f"unsupported: {WGFP_CTL} is not present")
            m = re.search(r"spread\s*[=:]?\s*(\d)", cur)
            rig.do("dut", f"echo 'spread 1' | sudo tee {WGFP_CTL} >/dev/null",
                   undo=f"echo 'spread {m.group(1) if m else 1}' | sudo tee {WGFP_CTL} >/dev/null")
        dirs = " ".join(dict.fromkeys(r.direction for r in rows))
        csvp = rig.out / "raw" / f"wg-spread-{rig.mode}.csv"
        log = rig.out / "raw" / f"wgfp-counters-{rig.mode}.tsv"
        script = HERE / "testrig-wireguard.sh"
        knobs = {
            "WGFP": str(int(wgfp)),
            "DIRS": dirs,
            "REPS": str(REPS),
            "DUR": str(DUR),
            "STEADY_FROM": str(STEADY_FROM),
            "MEASURE_TO": str(MEASURE_TO),
            "STREAMS": str(STREAMS),
            "OUT": str(csvp),
        }
        if wgfp:
            knobs["WGFP_COUNTER_LOG"] = str(log)
        if rig.dry:
            print("    [local] " + " ".join(f"{k}={shlex.quote(v)}" for k, v in knobs.items())
                  + f" {script.name} run wg-v4")
            for r in rows:
                assert rig.rec
                rig.rec.emit(r, None, "NOT_RUN", note="dry-run")
            return
        csvp.unlink(missing_ok=True)
        log.unlink(missing_ok=True)
        rig.log(f"[local] {' '.join(f'{k}={shlex.quote(v)}' for k, v in knobs.items())} {script} run wg-v4")
        try:
            p = subprocess.run(
                [str(script), "run", "wg-v4"],
                env=dict(os.environ, **knobs),
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=REPS * 3 * (DUR + 90) + 600,
                check=False,
            )
            rc = p.returncode
            out = p.stdout + p.stderr
        except subprocess.TimeoutExpired as e:
            rc = -1
            out = ((e.stdout or "") if isinstance(e.stdout, str) else "") + "\nTIMEOUT"
        (rig.out / "raw" / f"wg-spread-{rig.mode}.log").write_text(out)
        if rc != 0:
            for r in rows:
                assert rig.rec
                rig.rec.emit(r, None, "FAIL",
                             note=f"testrig-wireguard.sh failed (rc={rc}); see raw log")
        else:
            got = wg_csv(csvp.read_text()) if csvp.exists() else {}
            for r in rows:
                vals = got.get(r.direction, [])
                assert rig.rec
                if not vals:
                    rig.rec.emit(r, None, "FAIL", note="testrig-wireguard.sh produced no result; see raw log")
                pr = Proof(ok=True, seen=True, kind="wgfp", ref=str(log.relative_to(rig.out))) \
                    if wgfp and log.exists() and log.stat().st_size else None
                for v in vals:
                    verdict, kind, ref, note = judge(rig.mode, r, v, pr)
                    rig.rec.emit(r, v, verdict, kind, ref, str(csvp.relative_to(rig.out)), note, duration=DUR)
        if not rig.alive():
            raise DutLost("after wireguard run")


# ---- IPsec (native xfrm; topology and liveness from bin/testrig-ipsec-wedge.sh, offload from tests/fdo_ipsec_esn.py)
CIPHERS = {
    "gcm": lambda: f"aead 'rfc4106(gcm(aes))' 0x{secrets.token_hex(20)} 128",
    "cbc": lambda: f"enc 'cbc(aes)' 0x{secrets.token_hex(16)} auth-trunc 'hmac(sha256)' 0x{secrets.token_hex(32)} 128",
    "ctr": lambda: f"enc 'rfc3686(ctr(aes))' 0x{secrets.token_hex(20)} auth-trunc 'hmac(sha256)' "
                   f"0x{secrets.token_hex(32)} 128",
    "3des": lambda: f"enc 'cbc(des3_ede)' 0x{secrets.token_hex(24)} auth-trunc 'hmac(sha1)' 0x{secrets.token_hex(20)} 96",
}


def ipsec_variant(r: Row) -> tuple[str, str, int]:
    """-> (variant, cipher, tunnels)."""
    c = r.category
    cipher = "cbc" if "CBC" in c else "ctr" if "CTR" in c else "3des" if "3DES" in c else "gcm"
    variant = "natt" if "NAT-T" in c else "v6" if "IPv6" in c else "frag" if "fragmented" in c else \
        "esn" if "ESN" in c else "rekey" if r.feature == "ipsec-rekey" else \
        "policer" if r.feature == "ipsec-sec-policer" else "plain"
    m = re.search(r"(\d+) tunnels", c)
    return variant, cipher, int(m.group(1)) if m else 1


class Tunnel:
    def __init__(self, rig: Rig, idx: int, variant: str, cipher: str):
        v6 = variant == "v6"
        self.rig, self.idx, self.variant, self.cipher, self.v6 = rig, idx, variant, cipher, v6
        self.L, self.R = (D4_6, G2_6) if v6 else (D4_4, G2_4)
        self.src = G1_6 if v6 else G1_4
        self.rin = f"fd99:201::{0x113 + idx:x}" if v6 else f"10.99.201.{113 + idx}"
        self.plen = "/128" if v6 else "/32"
        self.reqid = 7700 + idx
        self.spi_out, self.spi_in = 0x7701 + 2 * idx * 16, 0x7702 + 2 * idx * 16
        self.hw = rig.mode == "S1"

    def sa(self, src: str, dst: str, spi: int, key: str, *, offload_dir: str = "") -> str:
        esn = " flag esn" if self.variant == "esn" else ""
        win = "0" if offload_dir == "out" else "32"
        encap = " encap espinudp 4500 4500 0.0.0.0" if self.variant == "natt" else ""
        off = f" offload packet dev eth4 dir {offload_dir}" if offload_dir else ""
        return (f"sudo ip xfrm state add src {src} dst {dst} proto esp spi {spi:#x} reqid {self.reqid} mode tunnel "
                f"{key}{esn} replay-window {win}{encap}{off}")

    def pol(self, lin: str, rin: str, lo: str, ro: str, spi_out: int, *, offload: bool, fwd: bool) -> list[str]:
        off = " offload packet dev eth4" if offload else ""
        out = []
        for d, s, t, ts, td, spi in (("out", lin, rin, lo, ro, spi_out), ("in", rin, lin, ro, lo, 0),
                                     *((("fwd", rin, lin, ro, lo, 0),) if fwd else ())):
            tmpl = f"tmpl src {ts} dst {td} proto esp" + (f" spi {spi:#x}" if spi else "")
            out.append(f"sudo ip xfrm policy add src {s}{self.plen} dst {t}{self.plen} dir {d} {tmpl} mode tunnel "
                       f"reqid {self.reqid} level required" + (off if d != "fwd" else ""))
        return out

    def delpol(self, lin: str, rin: str) -> str:
        return "; ".join(f"sudo ip xfrm policy delete src {s}{self.plen} dst {t}{self.plen} dir {d} 2>/dev/null"
                         for d, s, t in (("out", lin, rin), ("in", rin, lin), ("fwd", rin, lin))) + "; true"

    def up(self) -> None:
        rig = self.rig
        k_out, k_in = CIPHERS[self.cipher](), CIPHERS[self.cipher]()
        clear_d = f"{self.delpol(self.src, self.rin)}; sudo ip xfrm state deleteall reqid {self.reqid}; true"
        clear_g = f"{self.delpol(self.rin, self.src)}; sudo ip xfrm state deleteall reqid {self.reqid}; true"
        rig.run("dut", clear_d)
        rig.run("g2", clear_g)
        rig.defer_cmd("dut", clear_d)
        rig.defer_cmd("g2", clear_g)
        dut = [self.sa(self.L, self.R, self.spi_out, k_out, offload_dir="out" if self.hw else ""),
               self.sa(self.R, self.L, self.spi_in, k_in, offload_dir="in" if self.hw else ""),
               *self.pol(self.src, self.rin, self.L, self.R, self.spi_out, offload=self.hw, fwd=True)]
        peer = [self.sa(self.R, self.L, self.spi_in, k_in), self.sa(self.L, self.R, self.spi_out, k_out),
                *self.pol(self.rin, self.src, self.R, self.L, self.spi_in, offload=False, fwd=False)]
        rig.run("dut", " && ".join(dut))
        rig.run("g2", " && ".join(peer))
        rig.addr("g2", "lo", self.rin + self.plen)

    def rekey(self) -> None:
        """New SPIs and keys on both ends, out policies switched to them, old SAs deleted."""
        rig = self.rig
        k_out, k_in = CIPHERS[self.cipher](), CIPHERS[self.cipher]()
        old_out, old_in = self.spi_out, self.spi_in
        self.spi_out, self.spi_in = old_out + 8, old_in + 8
        rig.run("dut", " && ".join([self.sa(self.L, self.R, self.spi_out, k_out, offload_dir="out" if self.hw else ""),
                                    self.sa(self.R, self.L, self.spi_in, k_in, offload_dir="in" if self.hw else "")]))
        rig.run("g2", " && ".join([self.sa(self.R, self.L, self.spi_in, k_in),
                                   self.sa(self.L, self.R, self.spi_out, k_out)]))
        upd = lambda lin, rin, lo, ro, spi, off: self.pol(lin, rin, lo, ro, spi, offload=off, fwd=False)[0] \
            .replace("policy add", "policy update")
        rig.run("dut", upd(self.src, self.rin, self.L, self.R, self.spi_out, self.hw))
        rig.run("g2", upd(self.rin, self.src, self.R, self.L, self.spi_in, False))
        time.sleep(1)
        for w, a, b in (("dut", (self.L, self.R, old_out), (self.R, self.L, old_in)),
                        ("g2", (self.R, self.L, old_in), (self.L, self.R, old_out))):
            rig.run(w, "; ".join(f"sudo ip xfrm state delete src {s} dst {d} proto esp spi {spi:#x}"
                                 for s, d, spi in (a, b)), check=False)


def h_ipsec(rig: Rig, rows: list[Row]) -> None:
    """M123-143, F01-F13: native xfrm tunnels DUT eth4 <-> dell2; S1 = FDO inline ESP (offload packet)."""
    if rig.mode == "S1":
        p = "" if rig.dry else rig.run("dut", f"cat {FDO_PARAM}ipsec", check=False).strip()
        if not rig.dry and p != "Y":
            raise Abort(f"unsupported: fdo.ipsec={p or 'absent'}; S1 inline ESP needs the module default (1)")
        feat = "" if rig.dry else rig.run("dut", "ethtool -k eth4", check=False)
        if not rig.dry and not re.search(r"esp-hw-offload: on", feat):
            raise Abort("unsupported: eth4 esp-hw-offload is not on")
    # frag (F10/F11) runs last within the job: it is the historical wedge trigger
    order = sorted(rows, key=lambda r: ipsec_variant(r)[0] == "frag")
    for key, grp in itertools.groupby(order, key=ipsec_variant):
        variant, cipher, ntun = key
        grp = list(grp)
        if variant == "policer" and os.environ.get("FB_ALLOW_SEC_POLICER") != "1":
            raise_for = Abort("blocked: F12 offers 2x the SEC policer CIR; set FB_ALLOW_SEC_POLICER=1 after "
                              "maintainer approval")
            for r in grp:
                assert rig.rec
                rig.rec.reason(r, raise_for.reason)
            continue
        with rig.scope():
            v6 = variant == "v6"
            fam = "-6" if v6 else "-4"
            q = "" if rig.dry else rig.run("g2", f"tc qdisc show dev {rig.gen_if} root", check=False)
            if "pfifo_fast" not in q:
                rig.do("g2", f"sudo tc qdisc replace dev {rig.gen_if} root pfifo_fast",
                       undo=f"sudo tc qdisc del dev {rig.gen_if} root 2>/dev/null; true")
            tuns = [Tunnel(rig, i, variant, cipher) for i in range(ntun)]
            for t in tuns:
                t.up()
            rnet = "fd99:201::/64" if v6 else "10.99.201.0/24"
            lnet = "fd99:1::/64" if v6 else "10.99.1.0/24"
            mtu = "" if variant == "frag" else " mtu 1380 advmss " + ("1300" if v6 else "1320")
            old = "" if rig.dry else rig.run("dut", f"ip {fam} route show {rnet}", check=False).strip()
            rig.do("dut", f"sudo ip {fam} route replace {rnet} via {tuns[0].R} dev eth4{mtu}",
                   undo=f"sudo ip {fam} route replace {old}" if old else f"sudo ip {fam} route del {rnet}")
            rig.route("g2", lnet, via=tuns[0].L)
            rig.route("g1", rnet, via=D3_6 if v6 else D3_4)
            if variant == "natt":
                sock = ("sudo nohup python3 -c 'import socket,time;s=socket.socket(2,2);s.setsockopt(17,100,2);"
                        "s.bind((str(),4500));time.sleep(1e9)' >/dev/null 2>&1 & echo $! > /tmp/fb-natt.pid")
                for w in ("dut", "g2"):
                    rig.do(w, sock, undo="[ -f /tmp/fb-natt.pid ] && sudo kill $(cat /tmp/fb-natt.pid); "
                           "sudo rm -f /tmp/fb-natt.pid; true")
            rig.nat66_remove()
            if not rig.ok("g1", f"ping {fam} -c 3 -W 2 {tuns[0].rin} >/dev/null"):
                raise Abort(f"blocked: no path through the {variant} tunnel")
            ports = [rig.server("g2") for _ in tuns]

            def xproof(ref: str, ntun: int = ntun) -> Proof:
                st = rig.run("dut", "sudo ip -s xfrm state", check=False)
                (rig.out / ref).write_text(st)
                n = st.count("crypto offload parameters")
                return Proof(ok=n >= 2 * ntun, seen=n > 0, kind="xfrm-offload", ref=ref,
                             note=f"{n}/{2 * ntun} SAs offloaded")

            for r in grp:
                if variant == "policer":
                    def one_p(rep: int, r: Row = r, tuns: list[Any] = tuns,
                              ports: list[int] = ports) -> tuple[float | None, Proof | None, str]:
                        cir = int(rig.run("dut", f"cat {FDO_PARAM}sec_rate_cir", check=False).strip() or 740000)
                        mbit = int(2 * cir * 64 * 8 / 1e6) + 1
                        data, raw = rig.iperf(r, rep, "g1", tuns[0].rin, ports[0], bind=tuns[0].src, udp_len=64,
                                              streams=8, direction="up", rate_mbit=mbit)
                        _, pps = udp_rate(data)
                        pr = xproof(f"raw/{r.id}-{rig.mode}-r{rep}.xfrm.txt")
                        pr.note += f"; offered {2 * cir} pps (2x CIR)"
                        return pps, pr, raw
                    reps(rig, r, one_p)
                elif variant == "rekey":
                    def one_k(rep: int, r: Row = r, tuns: list[Any] = tuns,
                              ports: list[int] = ports) -> tuple[float | None, Proof | None, str]:
                        rekey_err: list[BaseException] = []

                        def _do_rekey(tuns: list[Any] = tuns) -> None:
                            try:
                                tuns[0].rekey()
                            except BaseException as exc:  # noqa: BLE001
                                rekey_err.append(exc)

                        timer = threading.Timer(12, _do_rekey)
                        timer.start()
                        try:
                            data, raw = rig.iperf(r, rep, "g1", tuns[0].rin, ports[0], bind=tuns[0].src,
                                                  direction="up")
                        finally:
                            timer.cancel()
                            timer.join()
                        if rekey_err:
                            raise MeasureError(f"rekey failed during trial: {rekey_err[0]}") from rekey_err[0]
                        if data.get("error"):
                            raise MeasureError(f"iperf3 failed: {data['error']}")
                        rates = [iv["sum"]["bits_per_second"] / 1e9 for iv in data.get("intervals", [])][2:-1]
                        if not rates:
                            raise MeasureError("no iperf intervals")
                        pr = xproof(f"raw/{r.id}-{rig.mode}-r{rep}.xfrm.txt")
                        pr.note += f"; median {statistics.median(rates):.2f} Gbit/s"
                        return min(rates), pr, raw
                    reps(rig, r, one_k)
                else:
                    def one(rep: int, r: Row = r, ntun: int = ntun, tuns: list[Any] = tuns,
                            ports: list[int] = ports) -> tuple[float | None, Proof | None, str]:
                        if ntun == 1:
                            data, raw = rig.iperf(r, rep, "g1", tuns[0].rin, ports[0], bind=tuns[0].src)
                            gbps, _ = rig.tcp_gbps(data, raw, r)
                        else:
                            n = max(1, (r.streams or STREAMS) // ntun)
                            res: list[Any] = [None] * ntun

                            def go(i: int, tuns: list[Any] = tuns, ports: list[int] = ports) -> None:
                                try:
                                    res[i] = rig.iperf(r, rep, "g1", tuns[i].rin, ports[i], bind=tuns[i].src,
                                                       streams=n, tag=f"-t{i}")
                                except Exception as e:  # noqa: BLE001  # collected below
                                    res[i] = e
                            th = [threading.Thread(target=go, args=(i,)) for i in range(ntun)]
                            for t in th:
                                t.start()
                            for t in th:
                                t.join()
                            gbps = 0.0
                            for x in res:
                                if isinstance(x, Exception):
                                    raise MeasureError(str(x))
                                gbps += rig.tcp_gbps(x[0], x[1], r, streams=n)[0]
                            raw = res[0][1]
                        return gbps, xproof(f"raw/{r.id}-{rig.mode}-r{rep}.xfrm.txt"), raw
                    reps(rig, r, one)


# ---- W7 ad hoc software features (hw=P: S1 is the CPU path with FDO armed)
def tunnel_flow(rig: Rig, rows: list[Row], dst_ip: str, bind: str = G1_4) -> None:
    for r in rows:
        flow(rig, r, "g1", "g2", dst_ip, bind=bind, prove=False)


def h_nat64(rig: Rig, rows: list[Row]) -> None:
    if not rig.ok("dut", "test -d /opt/vyatta/share/vyatta-cfg/templates/nat64 && command -v jool >/dev/null"):
        raise Abort("unsupported: no NAT64 translator (jool) in this image")
    with rig.scope():
        rig.free_name("nat64 source rule 91")
        rig.vyos(["set nat64 source rule 91 source prefix 64:ff9b::/96",
                  f"set nat64 source rule 91 translation pool 1 address {D4_4}",
                  "set nat64 source rule 91 translation pool 1 port 1024-65535"], ["delete nat64 source rule 91"])
        rig.route("g1", "64:ff9b::/96", via=D3_6)
        tunnel_flow(rig, rows, "64:ff9b::a63:271", bind=G1_6)


def h_nptv6(rig: Rig, rows: list[Row]) -> None:
    with rig.scope():
        rig.free_name("nat66 source rule 91")
        rig.vyos(["set nat66 source rule 91 outbound-interface name eth4",
                  "set nat66 source rule 91 source prefix fd99:1::/64",
                  "set nat66 source rule 91 translation address fd99:aa::/64"], ["delete nat66 source rule 91"])
        rig.route("g2", "fd99:aa::/64", via=D4_6)
        tunnel_flow(rig, rows, G2_6, bind=G1_6)


def h_tunnel(rig: Rig, rows: list[Row]) -> None:
    """gre, sit, vxlan, l2tp: DUT eth4 <-> dell2 tunnel; dell1 sends to dell2's tunnel address."""
    for feat, grp in itertools.groupby(rows, key=lambda r: r.feature):
        grp = list(grp)
        with rig.scope():
            if feat == "gre":
                name, cfg = "tun91", ["set interfaces tunnel tun91 encapsulation gre",
                                      f"set interfaces tunnel tun91 source-address {D4_4}",
                                      f"set interfaces tunnel tun91 remote {G2_4}",
                                      "set interfaces tunnel tun91 address 10.99.92.1/30"]
                peer = f"sudo ip tunnel add fbt mode gre local {G2_4} remote {D4_4} && sudo ip addr add 10.99.92.2/30 " \
                       "dev fbt && sudo ip link set fbt up"
                path, dst, src, lnet = "interfaces tunnel tun91", "10.99.92.2", G1_4, G1_4 + "/32"
            elif feat == "sit":
                name, cfg = "tun92", ["set interfaces tunnel tun92 encapsulation sit",
                                      f"set interfaces tunnel tun92 source-address {D4_4}",
                                      f"set interfaces tunnel tun92 remote {G2_4}",
                                      "set interfaces tunnel tun92 address fd99:92::1/64"]
                peer = f"sudo ip tunnel add fbt mode sit local {G2_4} remote {D4_4} && sudo ip addr add fd99:92::2/64 " \
                       "dev fbt nodad && sudo ip link set fbt up"
                path, dst, src, lnet = "interfaces tunnel tun92", "fd99:92::2", G1_6, G1_6 + "/128"
            elif feat == "vxlan":
                name, cfg = "vxlan91", ["set interfaces vxlan vxlan91 vni 91", f"set interfaces vxlan vxlan91 remote {G2_4}",
                                        f"set interfaces vxlan vxlan91 source-address {D4_4}",
                                        "set interfaces vxlan vxlan91 port 4789",
                                        "set interfaces vxlan vxlan91 address 10.99.93.1/24"]
                peer = f"sudo ip link add fbt type vxlan id 91 remote {D4_4} local {G2_4} dstport 4789 && " \
                       "sudo ip addr add 10.99.93.2/24 dev fbt && sudo ip link set fbt up"
                path, dst, src, lnet = "interfaces vxlan vxlan91", "10.99.93.2", G1_4, G1_4 + "/32"
            else:  # l2tp: L2TPv3 over UDP (the Mono row is L2TP/PPTP; VyOS has no PPTP client)
                name, cfg = "l2tpeth91", ["set interfaces l2tpv3 l2tpeth91 encapsulation udp",
                                          f"set interfaces l2tpv3 l2tpeth91 source-address {D4_4}",
                                          f"set interfaces l2tpv3 l2tpeth91 remote {G2_4}",
                                          "set interfaces l2tpv3 l2tpeth91 tunnel-id 91",
                                          "set interfaces l2tpv3 l2tpeth91 peer-tunnel-id 92",
                                          "set interfaces l2tpv3 l2tpeth91 session-id 91",
                                          "set interfaces l2tpv3 l2tpeth91 peer-session-id 92",
                                          "set interfaces l2tpv3 l2tpeth91 source-port 1701",
                                          "set interfaces l2tpv3 l2tpeth91 destination-port 1701",
                                          "set interfaces l2tpv3 l2tpeth91 address 10.99.94.1/24"]
                peer = (f"sudo ip l2tp add tunnel tunnel_id 92 peer_tunnel_id 91 encap udp local {G2_4} remote {D4_4} "
                        "udp_sport 1701 udp_dport 1701 && sudo ip l2tp add session tunnel_id 92 session_id 92 "
                        "peer_session_id 91 name fbt && sudo ip addr add 10.99.94.2/24 dev fbt && sudo ip link set fbt up")
                path, dst, src, lnet = "interfaces l2tpv3 l2tpeth91", "10.99.94.2", G1_4, G1_4 + "/32"
            rig.free_name(path)
            rig.vyos(cfg, [f"delete {path}"])
            undo = "sudo ip l2tp del tunnel tunnel_id 92 2>/dev/null; sudo ip link del fbt 2>/dev/null; true"
            rig.run("g2", undo)
            rig.do("g2", peer, undo=undo)
            rig.route("g2", lnet, dev="fbt")
            net = dst.rsplit(".", 1)[0] + ".0/24" if "." in dst else "fd99:92::/64"
            rig.route("g1", net if feat != "gre" else "10.99.92.0/30", via=D3_6 if ":" in dst else D3_4)
            if feat == "sit":
                rig.nat66_remove()
            if not rig.ok("g1", f"ping -c 3 -W 2 {dst} >/dev/null"):
                raise Abort(f"blocked: no path through {name}")
            tunnel_flow(rig, grp, dst, bind=src)


def h_openvpn(rig: Rig, rows: list[Row]) -> None:
    """M117-122: site-to-site OpenVPN over UDP, TLS (DCO needs TLS); DUT passive, dell2 active."""
    rig.require_tool("g2", "openvpn")
    for dco, grp in itertools.groupby(rows, key=lambda r: "DCO" in r.category):
        grp = list(grp)
        with rig.scope():
            if dco and not rig.ok("dut", "modinfo ovpn-dco-v2 >/dev/null 2>&1 || modinfo ovpn >/dev/null 2>&1"):
                raise Abort("unsupported: no ovpn-dco module in this image")
            d = "/tmp/fb-ovpn"
            rig.do("g2", f"rm -rf {d} && mkdir -p {d} && cd {d} && "
                   "openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:prime256v1 -nodes -days 2 -subj /CN=fbca "
                   "-keyout ca.key -out ca.crt 2>/dev/null && for n in dut peer; do openssl req -newkey ec -pkeyopt "
                   "ec_paramgen_curve:prime256v1 -nodes -subj /CN=fb$n -keyout $n.key -out $n.csr 2>/dev/null && "
                   "openssl x509 -req -in $n.csr -CA ca.crt -CAkey ca.key -CAcreateserial -days 2 -out $n.crt "
                   "2>/dev/null && openssl pkcs8 -topk8 -nocrypt -in $n.key -out $n.p8; done", undo=f"rm -rf {d}")
            body = lambda f, d=d: "" if rig.dry else "".join(
                ln for ln in rig.run("g2", f"cat {d}/{f}").splitlines() if not ln.startswith("-----"))
            rig.free_name("interfaces openvpn vtun91")
            rig.free_name("pki ca FBCA")
            rig.vyos([f"set pki ca FBCA certificate '{body('ca.crt')}'",
                      f"set pki certificate FBDUT certificate '{body('dut.crt')}'",
                      f"set pki certificate FBDUT private key '{body('dut.p8')}'",
                      "set interfaces openvpn vtun91 mode site-to-site",
                      "set interfaces openvpn vtun91 protocol udp",
                      f"set interfaces openvpn vtun91 local-host {D4_4}",
                      f"set interfaces openvpn vtun91 remote-host {G2_4}",
                      "set interfaces openvpn vtun91 local-port 1191",
                      "set interfaces openvpn vtun91 remote-port 1191",
                      "set interfaces openvpn vtun91 local-address 10.99.91.1",
                      "set interfaces openvpn vtun91 remote-address 10.99.91.2",
                      "set interfaces openvpn vtun91 tls ca-certificate FBCA",
                      "set interfaces openvpn vtun91 tls certificate FBDUT",
                      "set interfaces openvpn vtun91 tls role passive",
                      "set interfaces openvpn vtun91 encryption data-ciphers aes256gcm",
                      *(["set interfaces openvpn vtun91 offload dco"] if dco else [])],
                     ["delete interfaces openvpn vtun91", "delete pki certificate FBDUT", "delete pki ca FBCA"])
            rig.do("g2", f"cd {d} && sudo openvpn --daemon fbovpn --writepid {d}/pid --dev fbt --dev-type tun "
                   f"--proto udp --local {G2_4} --lport 1191 --remote {D4_4} 1191 --ifconfig 10.99.91.2 10.99.91.1 "
                   "--tls-client --ca ca.crt --cert peer.crt --key peer.key --data-ciphers AES-256-GCM "
                   "--verify-x509-name fbdut name --ping 5 --log openvpn.log",
                   undo=f"[ -f {d}/pid ] && sudo kill $(cat {d}/pid); true")
            if not rig.dry and not rig.ok("g2", "for i in $(seq 1 30); do ip link show fbt >/dev/null 2>&1 && "
                                          "ping -c 1 -W 1 10.99.91.1 >/dev/null && exit 0; sleep 1; done; exit 1",
                                          timeout=60):
                raise Abort("blocked: OpenVPN tunnel did not come up (see dell2 /tmp/fb-ovpn/openvpn.log)")
            rig.route("g2", G1_4 + "/32", dev="fbt")
            rig.route("g1", "10.99.91.0/24", via=D3_4)
            tunnel_flow(rig, grp, "10.99.91.2")


def h_suricata(rig: Rig, rows: list[Row]) -> None:
    """M151-169: VyOS Suricata (IDS on eth3/eth4). M152 is the IDS-off baseline; IPS (inline) is not offered."""
    ips = [r for r in rows if "IPS" in r.category]
    for r in ips:
        assert rig.rec
        rig.rec.reason(r, "unsupported: VyOS Suricata runs IDS only (af-packet); no inline IPS mode")
    rest = [r for r in rows if r not in ips]
    base = [r for r in rest if "ids off" in r.flow.lower()]
    ids = [r for r in rest if r not in base]
    with rig.scope():
        rig.nat66_remove()
        for r in base:
            flow(rig, r, "g1", "g2", G2_4, bind=G1_4, prove=False)
        if not ids:
            return
        if not rig.ok("dut", "test -d /opt/vyatta/share/vyatta-cfg/templates/service/suricata && "
                      "command -v suricata >/dev/null"):
            raise Abort("unsupported: Suricata is not in this image")
        rig.free_name("service suricata")
        rig.vyos(["set service suricata interface eth3", "set service suricata interface eth4",
                  "set service suricata address-group home-net address 10.99.1.0/24",
                  "set service suricata address-group external-net group '!home-net'"],
                 ["delete service suricata"])
        if not rig.ok("dut", "for i in $(seq 1 60); do pgrep -x Suricata-Main >/dev/null || pgrep -x suricata "
                      ">/dev/null && exit 0; sleep 1; done; exit 1", timeout=90):
            raise Abort("blocked: suricata did not start")
        for r in ids:
            flow(rig, r, "g1", "g2", G2_4, bind=G1_4, prove=False)


def h_dns(rig: Rig, rows: list[Row]) -> None:
    """M170: DNS forwarding (PowerDNS recursor in VyOS) answering an authoritative test zone; dnsperf on dell1."""
    rig.require_tool("g1", "dnsperf")
    with rig.scope():
        rig.free_name("service dns forwarding")
        rig.vyos(["set service dns forwarding listen-address 10.99.1.185",
                  "set service dns forwarding allow-from 10.99.1.0/24",
                  "set service dns forwarding cache-size 10000",
                  "set service dns forwarding authoritative-domain fb.test records a www address 10.99.2.113"],
                 ["delete service dns forwarding"])
        rig.do("g1", "printf 'www.fb.test A\\n%.0s' $(seq 1 1000) > /tmp/fb-dns.txt", undo="rm -f /tmp/fb-dns.txt")
        for r in rows:
            def one(rep: int, r: Row = r) -> tuple[float | None, Proof | None, str]:
                out = rig.run("g1", f"dnsperf -s {D3_4} -d /tmp/fb-dns.txt -l {DUR} -c 64 -Q 500000 -T 4",
                              timeout=DUR + 60, check=False)
                raw = f"raw/{r.id}-{rig.mode}-r{rep}.dnsperf.txt"
                (rig.out / raw).write_text(out)
                return dnsperf_qps(out), None, raw
            reps(rig, r, one)


def h_mcast(rig: Rig, rows: list[Row]) -> None:
    """M304-306: PIM-SM on eth3/eth4 (RP = DUT), iperf2 UDP to 239.1.1.1; value = receiver Gbit/s."""
    for w in ("g1", "g2"):
        if not rig.ok(w, "iperf -v 2>&1 | grep -q 'iperf version 2'"):
            raise Abort(f"blocked: iperf2 is not installed on {w}")
    with rig.scope():
        rig.free_name("protocols pim")
        rig.vyos(["set protocols pim interface eth3", "set protocols pim interface eth4",
                  "set protocols pim interface eth3 igmp", "set protocols pim interface eth4 igmp",
                  f"set protocols pim rp address {D3_4} group 239.0.0.0/8"], ["delete protocols pim"])
        for r in rows:
            def one(rep: int, r: Row = r) -> tuple[float | None, Proof | None, str]:
                pairs = {"up": [("g1", G1_4, "g2", G2_4, "239.1.1.1")],
                         "down": [("g2", G2_4, "g1", G1_4, "239.1.1.2")]}
                use = pairs["up"] + pairs["down"] if r.direction == "bidir" else pairs[r.direction]
                rx = [rig.popen(dst, f"timeout {DUR + 15}s iperf -s -u -B {grp} -i 1 -f m") for _, _, dst, _, grp in use]
                time.sleep(3)
                tx = [rig.popen(src, f"iperf -c {grp} -u -b 2000M -l 1400 -T 4 -t {DUR} -B {sip} -P 4")
                      for src, sip, _, _, grp in use]
                for p in tx:
                    p.communicate(timeout=DUR + 60)
                total = 0.0
                text = ""
                for p in rx:
                    out, _ = p.communicate(timeout=DUR + 60)
                    text += out
                    total += iperf2_mbps(out) / 1000
                raw = f"raw/{r.id}-{rig.mode}-r{rep}.iperf2.txt"
                (rig.out / raw).write_text(text)
                return total, None, raw
            reps(rig, r, one)


BOND_PORTS = ("eth1", "eth2")  # dut1 eth1/eth2 <-> dut2 eth1/eth2, 1G copper
BOND_SRC, BOND_DST = "10.99.61.112", "10.99.62.113"  # fresh prefixes: dut2 mirrors dut1's 10.99.x.185 plan


def h_bond(rig: Rig, rows: list[Row]) -> None:
    """M253-257: 802.3ad bond91 over the dut1<->dut2 eth1/eth2 1G pair, routed end to end:
    dell1 (10.99.61.112) -> dut1 eth3 -> bond91 -> dut2 -> dut2 eth4 -> dell2 netns n106 (10.99.62.113).
    dut1 is the device under test (mode, ehash proof); dut2 is a transit peer and is only touched with
    FB_DUT2_OK=1. Everything is additive (new names and prefixes) and undone in reverse.
    Failover = dut1 member link down under load, gap timed on 0.1 s intervals."""
    if not rig.hosts.get("dut2"):
        raise Abort("cabling: set FDO_DUT2 in testrig.env (dut2 is the bond peer, plan section 7)")
    if os.environ.get("FB_DUT2_OK") != "1":
        raise Abort("blocked: the bond rows borrow dut2 as transit peer; run with FB_DUT2_OK=1 once dut2 is idle")
    ns = rig.s.get("DUT2_NS", "n106")
    nsif = rig.s.get("DUT2_NS_IF", "enp1s0f1np1")  # n106 port cabled to dut2 eth4
    if not rig.dry and rig.ok("dut2", "pgrep -x iperf3 >/dev/null"):
        raise Abort("blocked: dut2 is busy (iperf3 running); not borrowing it")
    if not rig.dry:
        for where in ("dut", "dut2"):
            down = rig.run(where, " ; ".join(f"cat /sys/class/net/{p}/operstate" for p in BOND_PORTS), check=False)
            if down.split() != ["up", "up"]:
                raise Abort(f"cabling: {where} {'/'.join(BOND_PORTS)} not both up ({down.split()})")
    nsx = f"sudo ip netns exec {ns}"
    with rig.scope():
        for where in ("dut", "dut2"):
            rig.free_name("interfaces bonding bond91", where)
            for p in BOND_PORTS:
                if not rig.dry and rig.run(where, f"cli-shell-api showCfg interfaces ethernet {p} 2>/dev/null | "
                                                  "grep -E 'address|vif|bond-group'", check=False).strip():
                    raise Abort(f"blocked: {where} {p} is configured; the bond needs bare members")
        bond = ["set interfaces bonding bond91 mode 802.3ad", "set interfaces bonding bond91 hash-policy layer3+4",
                *[f"set interfaces bonding bond91 member interface {p}" for p in BOND_PORTS]]
        rig.vyos([*bond, "set interfaces bonding bond91 address 10.99.60.185/24",
                  "set protocols static route 10.99.62.0/24 next-hop 10.99.60.106",
                  f"set protocols static route {BOND_SRC}/32 next-hop {G1_4}"],
                 ["delete interfaces bonding bond91", "delete protocols static route 10.99.62.0/24",
                  f"delete protocols static route {BOND_SRC}/32"])
        rig.vyos([*bond, "set interfaces bonding bond91 address 10.99.60.106/24",
                  "set interfaces ethernet eth4 address 10.99.62.185/24",
                  "set protocols static route 10.99.61.0/24 next-hop 10.99.60.185"],
                 ["delete interfaces bonding bond91", "delete interfaces ethernet eth4 address 10.99.62.185/24",
                  "delete protocols static route 10.99.61.0/24"], where="dut2")
        rig.addr("g1", rig.gen_if, f"{BOND_SRC}/32")
        rig.route("g1", "10.99.62.0/24", via=D3_4)
        rig.do("g2", f"{nsx} ip addr replace {BOND_DST}/24 dev {nsif} && "
                     f"{nsx} ip route replace 10.99.61.0/24 via 10.99.62.185",
               undo=f"{nsx} ip route del 10.99.61.0/24; {nsx} ip addr del {BOND_DST}/24 dev {nsif}; true")
        if not rig.ok("g1", f"for i in $(seq 1 40); do ping -c 1 -W 1 -I {BOND_SRC} {BOND_DST} >/dev/null && exit 0; "
                            "sleep 1; done; exit 1", timeout=80):
            raise Abort("blocked: dell1 -> bond91 -> dut2 -> n106 path did not come up")
        port = next((p for p in PORTS if rig.dry or not rig.run("g2", f"{nsx} ss -Hltn sport = :{p}",
                                                                   check=False).strip()), 0)
        if not port:
            raise Abort("blocked: no free iperf3 port 5291-5299 in n106")
        pid = f"/tmp/fb-iperf-n106-{port}.pid"
        rig.do("g2", f"{nsx} iperf3 -s -B {BOND_DST} -p {port} -D -I {pid}",
               undo=f"[ -f {pid} ] && sudo kill $(cat {pid}) 2>/dev/null; sudo rm -f {pid}; true")
        time.sleep(0 if rig.dry else 1)
        for r in rows:
            if r.feature == "bond-failover":
                def one_f(rep: int, r: Row = r) -> tuple[float | None, Proof | None, str]:
                    victim = BOND_PORTS[rep % 2]
                    probe = Ehash(rig, r, rep) if r.proof == "ehash" else None
                    t = threading.Timer(12, lambda: rig.run("dut", f"sudo ip link set {victim} down"))
                    t.start()
                    try:
                        data, raw = rig.iperf(r, rep, "g1", BOND_DST, port, bind=BOND_SRC, streams=8,
                                              direction="up", interval="0.1")
                    finally:
                        t.join()
                        rig.run("dut", f"sudo ip link set {victim} up", check=False)
                        time.sleep(10)
                    pr = None
                    if probe:
                        try:
                            pr = probe.proof(*rig.tcp_gbps(data, raw, r, streams=8))
                        except MeasureError as e:  # the gap is the measurement; only the proof is lost
                            pr = Proof(note=f"ehash estimate: {e}")
                    return gap_ms(data), pr, raw
                reps(rig, r, one_f)
            elif "per link" in r.flow.lower():
                def one_l(rep: int, r: Row = r) -> tuple[float | None, Proof | None, str]:
                    def tx() -> list[int]:
                        return [int(rig.run("dut", f"cat /sys/class/net/{p}/statistics/tx_bytes").strip() or 0)
                                for p in BOND_PORTS]
                    probe = Ehash(rig, r, rep) if r.proof == "ehash" else None
                    a = tx()
                    t0 = time.time()
                    data, raw = rig.iperf(r, rep, "g1", BOND_DST, port, bind=BOND_SRC, direction="up")
                    b = tx()
                    secs = time.time() - t0
                    per = [(y - x) * 8 / secs / 1e9 for x, y in zip(a, b)]
                    pr = probe.proof(*rig.tcp_gbps(data, raw, r)) if probe else Proof()
                    pr.note = "; ".join(x for x in (f"members {per[0]:.2f}/{per[1]:.2f} Gbit/s", pr.note) if x)
                    return max(per), pr, raw
                reps(rig, r, one_l)
            else:
                flow(rig, r, "g1", "g2", BOND_DST, bind=BOND_SRC, port=port)


QUICK_TYPE = {"routed": "unicast", "nat44": "nat", "nat66": "nat", "dnat": "port-forward", "vlan": "vlan-vlan",
              "vlan-port": "vlan-port", "pppoe": "pppoe"}
# (up, down, bidir) cells per flow type; the same mapping as bin/fdo-matrix-table.py QUICK.
QUICK_CELLS = {
    "unicast": ("unicast-v{f}", "unicast-v{f}-rev", "unicast-v{f}"),
    "nat": ("nat-v{f}", "nat-v{f}-rev", "nat-v{f}"),
    "vlan-vlan": ("vlan-v{f}", "vlan-v{f}-rev", "vlan-v{f}"),
    "vlan-port": ("vlanport-v{f}", "portvlan-v{f}", "vlanport-v{f}"),
    "pppoe": ("pppoe-up-v{f}", "pppoe-down-v{f}", "pppoe-up-v{f}"),
    "port-forward": ("portfwd-up-v{f}", "portfwd-down-v{f}", "portfwd-down-v{f}"),
}
QUICK_REASON = {
    "pppoe-dnat": "needs-driver: testrig-offload-quick.sh has no port-forward-over-PPPoE cell",
    "pppoe-combo": "needs-driver: NAT+PPPoE+VLAN (wanfull-*) runs only inside testrig-fdo-wan.sh "
                   "(RIG_WAN_LIVE_APPROVED=1); full-bench maps it from that job's quick-wan CSVs",
}
RSS_FAIL = "generator X710 RSS check failed"


def quick_cell(r: Row) -> tuple[str, bool]:
    up, down, both = QUICK_CELLS[QUICK_TYPE[r.feature]]
    fam = "6" if r.v6 or r.feature == "nat66" else "4"
    return {"up": up, "down": down, "bidir": both}[r.direction].format(f=fam), r.direction == "bidir"


def h_quick(rig: Rig, rows: list[Row]) -> None:
    """Port-to-port rows (routed, NAT44/66, port forward, VLAN, PPPoE): one bin/testrig-offload-quick.sh cell per
    rep with the row's stream count and direction, on a private iperf3 port pair. The quick harness sets up and
    clears its own NAT rules and samples fe_ehash_stats; its hw_ratio is the ehash proof."""
    assert rig.rec
    todo = []
    for r in rows:
        if r.feature in QUICK_REASON:
            rig.rec.reason(r, QUICK_REASON[r.feature])
        else:
            todo.append(r)
    if not todo:
        return
    port = rig.server_pair()
    script = HERE / "testrig-offload-quick.sh"
    rss_done = [False]
    for r in todo:
        cell, bidir = quick_cell(r)
        n = r.streams or STREAMS
        knobs = {"DUT_KIND": "fdo", "DUR": str(DUR), "STEADY_FROM": str(STEADY_FROM), "MEASURE_TO": str(MEASURE_TO),
                 "STREAMS": str(n), "BIDIR": "1" if bidir else "0", "IPERF_PORT": str(port)}
        if rig.dry:
            print("    [local] " + " ".join(f"{k}={v}" for k, v in knobs.items()) + f" {script.name} {cell}")

        def one(rep: int, r: Row = r, cell: str = cell, knobs: dict[str, str] = knobs
                ) -> tuple[float | None, Proof | None, str]:
            tag = f"{r.id}-{rig.mode}-r{rep}"
            out = rig.out / "raw" / f"{tag}.quick.csv"
            env = dict(os.environ, **knobs, OUT=str(out), J=str(rig.out / "raw" / f"{tag}.quick"),
                       SKIP_RSS_CHECK="1" if rss_done[0] else "0")
            rig.log(f"[local] {' '.join(f'{k}={v}' for k, v in knobs.items())} {script} {cell}")
            try:
                p = subprocess.run([str(script), cell], env=env, capture_output=True, text=True,
                                   stdin=subprocess.DEVNULL, timeout=DUR + 300, check=False)
            except subprocess.TimeoutExpired as e:
                raise MeasureError(f"{script.name} {cell} timed out") from e
            (rig.out / "raw" / f"{tag}.quick.log").write_text(p.stdout + p.stderr)
            if "RSS sanity check failed" in p.stderr:
                raise Abort(f"blocked: {RSS_FAIL}; run bin/testrig-gen-tune.sh globr")
            rss_done[0] = True
            if p.returncode:
                raise MeasureError(f"{script.name} {cell} rc={p.returncode}: {p.stderr.strip()[-200:]}")
            gbps, ratio, verdict = quick_csv(out.read_text() if out.exists() else "", cell)
            ref = str(out.relative_to(rig.out))
            return gbps, Proof(ok=ratio >= 0.9 and "REORDER" not in verdict, seen=ratio > 0.1, kind="ehash",
                               ref=ref, note=f"{cell} x{knobs['STREAMS']}: hw_ratio {ratio:.2f} {verdict}"), ref
        try:
            reps(rig, r, one)
        except Abort as e:
            if RSS_FAIL in e.reason:
                raise
            rig.rec.reason(r, e.reason)


FEATURE_HANDLER = {
    "routed": "quick", "nat44": "quick", "nat66": "quick", "dnat": "quick", "vlan": "quick", "vlan-port": "quick",
    "pppoe": "quick", "pppoe-dnat": "quick", "pppoe-combo": "quick",
    "udp": "routed", "udp-nat": "routed", "udp-vlan": "routed", "udp-pppoe": "routed",
    "udp-bridge": "bridge", "bridge": "bridge", "bridge-b7b": "bridge",
    "irb": "irb", "bridge-pppoe": "bridge-pppoe", "qinq-8021q": "qinq", "qinq-8021ad": "qinq",
    "ipfix": "ipfix", "hw-frag": "hw-frag", "acl-drop": "acl", "ceetm": "ceetm", "ceetm-wbfs": "ceetm",
    "ceetm-prio": "ceetm", "ceetm-wred": "ceetm", "cps": "cps", "host-path": "host", "wgfp-spread": "wgfp",
    "ipsec-esp": "ipsec", "ipsec-rekey": "ipsec", "ipsec-sec-policer": "ipsec",
    "nat64": "nat64", "nptv6": "nptv6", "openvpn": "openvpn", "suricata": "suricata", "dns": "dns",
    "gre": "tunnel", "sit": "tunnel", "vxlan": "tunnel", "l2tp": "tunnel", "mcast": "mcast",
    "bond": "bond", "bond-failover": "bond",
}
HANDLERS: dict[str, Callable[[Rig, list[Row]], None]] = {
    "routed": h_routed, "udp-frag": h_udp_frag, "bridge": h_bridge, "irb": h_irb, "bridge-pppoe": h_bridge_pppoe,
    "qinq": h_qinq, "ipfix": h_ipfix, "hw-frag": h_hwfrag, "acl": h_acl, "ceetm": h_ceetm, "cps": h_cps,
    "host": h_host, "wgfp": h_wgfp, "ipsec": h_ipsec, "nat64": h_nat64, "nptv6": h_nptv6, "openvpn": h_openvpn,
    "suricata": h_suricata, "dns": h_dns, "tunnel": h_tunnel, "mcast": h_mcast, "bond": h_bond, "quick": h_quick,
}
# Handlers whose routed IPv6 traffic must not be masqueraded by the rig's persistent NAT66 rule.
NAT66_FREE = {"routed", "bridge", "host", "ipsec", "tunnel", "qinq", "ceetm"}


# --------------------------------------------------------------------------- main
def cmd_run(rows_file: Path, dry: bool) -> int:
    mode, channel = os.environ.get("FB_MODE", ""), os.environ.get("FB_CHANNEL", "")
    outdir = Path(os.environ.get("OUTDIR") or ".")
    if mode not in ("S0", "S1") or channel not in ("rolling", "trixie"):
        sys.exit("ERROR: FB_MODE must be S0|S1 and FB_CHANNEL rolling|trixie")
    if not (STEADY_FROM < MEASURE_TO <= DUR):
        sys.exit("ERROR: require STEADY_FROM < MEASURE_TO <= DUR")
    rows = [Row(d) for d in json.loads(rows_file.read_text())]
    unknown = [r.id for r in rows if handler_key(r) not in HANDLERS]
    if unknown:
        sys.exit(f"ERROR: no handler for rows {unknown}")
    rig = Rig(mode, channel, outdir, dry)
    rig.rec = Recorder(outdir / "cells.csv", channel, mode)

    def term(signum: int, _frame: Any) -> None:
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, term)
    rc = 0
    groups: dict[str, list[Row]] = {}
    for r in rows:
        groups.setdefault(handler_key(r), []).append(r)
    print(f"{channel} {mode}: {len(rows)} rows in {len(groups)} handler groups -> {outdir}/cells.csv", flush=True)
    try:
        if not dry and not rig.alive():
            sys.exit("ERROR: DUT unreachable before the run")
        for key, grp in groups.items():
            print(f"== {key}: {' '.join(r.id for r in grp)}", flush=True)
            try:
                with rig.scope():
                    if key in NAT66_FREE:
                        rig.nat66_remove()
                    HANDLERS[key](rig, grp)
            except Abort as e:
                for r in grp:
                    rig.rec.reason(r, e.reason)
            except CmdError as e:
                for r in grp:
                    rig.rec.reason(r, f"blocked: setup failed: {e}")
            for r in grp:
                if r.id not in rig.rec.touched:
                    rig.rec.reason(r, "blocked: handler produced no result")
    except DutLost as e:
        cur = next((r for r in rows if r.id not in rig.rec.touched), None)
        print(f"DUT LOST: {e}", file=sys.stderr)
        if cur:
            rig.rec.emit(cur, None, "FAIL", note=f"DUT stopped answering ({e}); later rows left open")
        rc = 4
    finally:
        rig.unwind(0)
    return rc


def iperf_cmd(dst_ip: str, port: int, n: int, dur: int, direction: str, *, bind: str = "", udp_len: int = 0,
              rate_mbit: int = 0, interval: str = "1") -> str:
    """iperf3 client command; TCP always names testrig_iperf's congestion control."""
    flags = {"up": "", "down": " -R", "bidir": " --bidir"}[direction]
    if udp_len:
        flags += f" -u -l {udp_len} -b {max(1, (rate_mbit or UDP_RATE_MBIT) // n)}M"
    else:
        cc = testrig_iperf.congestion_arg(n)
        flags += " -Z" + (f" {cc}" if cc else "")
    b = f" -B {bind}" if bind else ""
    return (f"timeout --signal=TERM --kill-after=5s {dur + 30}s iperf3 -c {dst_ip}{b} -p {port} -P {n} "
            f"-t {dur} -i {interval}{flags} -J")


def self_test() -> int:
    mk = lambda **k: Row({"row_id": "X", "category": "", "flow": "Up", "feature": "udp", "metric": "gbps",
                          "unit": "Gbit/s", "hw": "Y", "hw_proof": "ehash", **k})
    r = mk(flow="Down · 1 stream", category="Bridge IPv6")
    assert (r.direction, r.streams, r.v6) == ("down", 1, True)
    assert mk(flow="Both · 8 streams").direction == "bidir" and mk(flow="Up").streams is None
    assert handler_key(mk(category="Fragmented UDP, routed")) == "udp-frag"
    assert handler_key(mk(feature="bridge-b7b")) == "bridge" and handler_key(mk(feature="nope")) == ""
    assert ipsec_variant(mk(category="IPsec AES-GCM, 4 tunnels", feature="ipsec-esp")) == ("plain", "gcm", 4)
    assert ipsec_variant(mk(category="IPsec 3DES + SHA", feature="ipsec-esp"))[1] == "3des"
    assert ipsec_variant(mk(category="IPsec + NAT-T", feature="ipsec-esp"))[0] == "natt"
    assert ipsec_variant(mk(category="IPsec AES-GCM, SA rekey under load", feature="ipsec-rekey"))[0] == "rekey"
    assert ipsec_variant(mk(category="IPsec AES-GCM, fragmented ESP", feature="ipsec-esp"))[0] == "frag"
    a, b = parse_ehash("A\nE 0x10 100\nE 0x20 50\nB\nE 0x10 400\nE 0x20 10\nE 0x30 7\n")
    assert ehash_delta(a, b) == 300 + 10 + 7
    try:
        parse_ehash("A\nE 0x1 1\n")
        raise AssertionError("incomplete sampler output accepted")
    except MeasureError:
        pass
    udp = {"start": {"test_start": {"blksize": 1400}},
           "end": {"sum_received": {"seconds": 10, "bits_per_second": 5e9, "packets": 1000, "lost_packets": 0},
                   "sum_received_bidir_reverse": {"seconds": 10, "bits_per_second": 2e9, "packets": 500,
                                                  "lost_packets": 100}}}
    g, p = udp_rate(udp)
    assert abs(g - 7.0) < 1e-9 and abs(p - 140.0) < 1e-9
    old = {"start": {"test_start": {}}, "end": {"sum": {"seconds": 10, "bits_per_second": 4e9, "lost_percent": 25,
                                                         "packets": 100, "lost_packets": 25}}}
    assert abs(udp_rate(old)[0] - 3.0) < 1e-9
    with tempfile.TemporaryDirectory() as td:
        rig = Rig("S0", "rolling", Path(td), True)
        rig.run("g2", "sudo install -m 600 /dev/stdin /run/x", inp="password hunter2\n")
        rig.logf.close()
        assert "hunter2" not in (Path(td) / "adapter.log").read_text()
        rig.hosts["dut2"] = "x"
        os.environ.pop("FB_DUT2_OK", None)
        try:
            h_bond(rig, [])
            raise AssertionError("bond borrowed dut2 without FB_DUT2_OK")
        except Abort as e:
            assert "FB_DUT2_OK" in str(e)
    f = parse_fixed("port0 tx=1000 rx=5 tx_pps=1\nport1 tx=900 rx=10 tx_pps=1\n")
    assert (f["tx0"], f["rx1"]) == (1000, 10)
    assert parse_ping("".join(f"64 bytes: time={x} ms\n" for x in range(1, 12))) == 6
    res = [{"attempted": 100, "failed": 0, "cps": 2000, "connect_ms_p99": 0.5},
           {"attempted": 100, "failed": 0, "cps": 5000, "connect_ms_p99": 1.2},
           {"attempted": 100, "failed": 5, "cps": 9000, "connect_ms_p99": 3}]
    assert cps_pick(res, 0.73) == (2000, 5000)
    assert wg_csv("ts,cell,dir,rep,gbps\n1,wg-v4,up,1,2.5\n1,wg-v4,up,2,2.7\n1,wg-v4,down,1,x\n") == {"up": [2.5, 2.7]}
    assert dnsperf_qps("  Queries per second:   123456.7\n") == 123456.7
    assert iperf2_mbps("[  3] 0.0000-30.0012 sec  3.2 GBytes  912 Mbits/sec  0.01 ms 0/1 (0%)\n") == 912
    ivs = {"intervals": [{"sum": {"bits_per_second": v}} for v in [9e8] * 10 + [0, 0, 0] + [9e8] * 5]}
    assert gap_ms(ivs) == 300
    ok, seen = Proof(True, True, "ehash", "raw/x"), Proof(False, True, "ehash", "raw/x", "ratio 0.3")
    assert judge("S1", mk(), 9.0, ok)[0] == "PASS"
    assert judge("S1", mk(), 9.0, seen)[0] == "UNVERIFIED"
    assert judge("S1", mk(hw="P", hw_proof="none"), 9.0, None)[0] == "PASS"
    assert judge("S0", mk(), 4.0, seen)[0] == "INVALID"
    assert judge("S0", mk(), 4.0, Proof(note="ratio 0.0"))[0] == "PASS"
    assert judge("S0", mk(), 0.01, None)[0] == "FAIL"
    assert judge("S1", mk(unit="ms", metric="latency_ms", hw_proof="ceetm"), 0.01,
                 Proof(True, True, "ceetm", "raw/t"))[0] == "PASS"
    assert set(FEATURE_HANDLER.values()) <= set(HANDLERS)
    assert quick_cell(mk(feature="nat66", flow="Down · 1 stream")) == ("nat-v6-rev", False)
    assert " -Z -C cubic -J" in iperf_cmd("10.0.0.1", 5201, 1, 30, "down")
    assert " -R -Z -C bbr -J" in iperf_cmd("10.0.0.1", 5201, 8, 30, "down")
    assert " -C " not in iperf_cmd("10.0.0.1", 5201, 1, 30, "up", udp_len=64)
    assert quick_cell(mk(feature="dnat", flow="Both", category="Port forward IPv6")) == ("portfwd-down-v6", True)
    assert quick_cell(mk(feature="vlan-port", flow="Down")) == ("portvlan-v4", False)
    assert quick_cell(mk(feature="pppoe", flow="Up · 4 streams")) == ("pppoe-up-v4", False)
    qcsv = ("ts,cell,gbps,dut_busy,dut_softirq,gen_cpu,retrans,hw_pkts,data_pkts_est,hw_ratio,verdict\n"
            "1,nat-v4,9.1,5,3,20,0,100,110,0.91,HW\n1,vlan-v4-bidir,12.5,5,3,20,0,1,110,0.01,SW\n"
            "1,pppoe-up-v4,0,0,0,0,0,0,0,0,SKIP\n")
    assert quick_csv(qcsv, "nat-v4") == (9.1, 0.91, "HW") and quick_csv(qcsv, "vlan-v4")[2] == "SW"
    for bad, exc in (("pppoe-up-v4", Abort), ("unicast-v4", MeasureError)):
        try:
            quick_csv(qcsv, bad)
            raise AssertionError(f"quick_csv accepted {bad}")
        except exc:
            pass
    assert Abort("oops").reason == "blocked: oops" and Abort("cabling: x").reason == "cabling: x"
    print("self-test OK")
    return 0


def main(argv: list[str]) -> int:
    import argparse
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("run")
    p.add_argument("--rows-file", type=Path)
    p.add_argument("--dry-run", action="store_true")
    sub.add_parser("self-test")
    a = ap.parse_args(argv)
    if a.cmd == "self-test":
        return self_test()
    return cmd_run(a.rows_file or Path(os.environ.get("OUTDIR") or ".") / "rows.json", a.dry_run)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
