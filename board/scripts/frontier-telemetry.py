#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""
Frontier unified drop telemetry collector (T-FR-X5).

Collects read-only drop, fallback, crypto and SFP DOM counters from every
existing kernel surface and emits one document as JSON or Prometheus text
exposition. The counter model (names, units, sources, reset semantics and
drop-reason taxonomy) is specified in specs/frontier-drop-telemetry.md.

Sources: netdev sysfs statistics, the dpaa passive per-cause counters
(/sys/class/net/<if>/dpaa_counters, F-353), /proc/net/softnet_stat,
`tc -s -j qdisc show`, `devlink -s -j trap show`, the fdo genl `get-info`
operation, CAAM controller debugfs and SFP hwmon sysfs. A missing source is
reported as unavailable; a failing source is reported as error. Neither stops
the collection of the other sources.

The collector never opens a file for writing (except the --output file),
never writes sysfs/debugfs/registers, and runs only allowlisted read-only
commands. It deliberately does not read /proc/fqid_stats (each read posts a
QMan management query), fdo `dump-flows` (per-flow cost) or `ethtool -S`
(the dpaa stats read clears driver congestion counters, so it is not a
read-only operation); the counters only `ethtool -S` exposes are reported
unavailable.
"""

from __future__ import annotations

import argparse
import errno
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

SCHEMA = "frontier-telemetry/v1"

Runner = Callable[[Sequence[str]], str | None]
FdoInfoFn = Callable[[], Mapping[str, Any] | None]

READ_ONLY_COMMANDS: tuple[tuple[str, ...], ...] = (
    ("tc", "-s", "-j", "qdisc", "show"),
    ("devlink", "-s", "-j", "trap", "show"),
)
COMMAND_TIMEOUT_S = 5.0

SOURCES = ("netdev", "dpaa", "ethtool", "softnet", "tc", "devlink", "fdo", "caam", "sfp")

# netdev sysfs statistics file -> drop reason. All are kernel u64 counters.
NETDEV_DROP_COUNTERS: dict[str, str] = {
    "rx_dropped": "stack_rx_drop",
    "tx_dropped": "stack_tx_drop",
    "rx_missed_errors": "rx_no_buffer",
    "rx_fifo_errors": "rx_overrun",
    "rx_over_errors": "rx_overrun",
    "rx_crc_errors": "rx_frame_error",
    "rx_length_errors": "rx_frame_error",
    "rx_frame_errors": "rx_frame_error",
    "tx_fifo_errors": "tx_enqueue_reject",
    "tx_aborted_errors": "tx_error",
    "tx_carrier_errors": "tx_error",
}

# /sys/class/net/<if>/dpaa_counters key -> drop reason (F-353). fmbm_* are the
# raw 32-bit FMan BMI port registers (free-running, wrap at 2^32, count only
# while FMBM_RSTC/FMBM_TSTC[EN] is set); the rest are dpaa per-CPU u64 sums.
DPAA_DROP_COUNTERS: dict[str, str] = {
    "fmbm_rbfc": "rx_frame_error",
    "fmbm_rffc": "rx_classifier_discard",
    "fmbm_rfdc": "rx_enqueue_reject",
    "fmbm_rfldec": "rx_dma_error",
    "fmbm_rodc": "rx_no_buffer",
    "fmbm_tfdc": "tx_discard",
    "fmbm_tfledc": "tx_discard",
    "fmbm_tfufdc": "tx_discard",
    "rx_err_dme": "rx_dma_error",
    "rx_err_fpe": "rx_frame_error",
    "rx_err_fse": "rx_frame_error",
    "rx_err_phe": "rx_frame_error",
    "ern_cg_tdrop": "qman_congestion",
    "ern_fq_tdrop": "qman_congestion",
    "ern_wred": "qman_wred",
    "ern_err_cond": "qman_enqueue_reject",
    "ern_early_window": "qman_enqueue_reject",
    "ern_late_window": "qman_enqueue_reject",
    "ern_fq_retired": "qman_enqueue_reject",
    "ern_orp_zero": "qman_enqueue_reject",
}
# BMI frame counters that are not drops (FMBM_RLFC frames are truncated and
# still enqueued).
DPAA_FRAME_COUNTERS = ("fmbm_rfrc", "fmbm_rlfc", "fmbm_tfrc")
DPAA_STATS_ENABLE = {"rx": "fmbm_rstc_en", "tx": "fmbm_tstc_en"}

# Counters exposed only by `ethtool -S`. The dpaa get_ethtool_stats()
# resets cgr_data.congested_jiffies/cgr_congested_count on every read, so the
# command is never run. On F-353 kernels the per-cause BMI, RX-error and ERN
# counters come from the passive `dpaa` source instead; the congestion state
# stays ethtool-only.
ETHTOOL_ONLY_COUNTERS: tuple[str, ...] = (
    "rx dma error", "rx frame physical error", "rx frame size error",
    "rx header error", "qman cg_tdrop", "qman wred", "qman error cond",
    "qman early window", "qman late window", "qman fq tdrop",
    "qman fq retired", "qman orp disabled", "congested (0/1)",
    "bmi_rx_bad", "bmi_rx_large", "bmi_rx_filtered", "bmi_rx_discard",
    "bmi_rx_dma_err", "bmi_rx_out_of_buffers", "bmi_tx_discard",
)
ETHTOOL_UNAVAILABLE_DETAIL = (
    "not collected: dpaa ethtool -S clears its congestion counters on read; "
    "per-cause counters come from the dpaa source (dpaa_counters) when the kernel has it"
)

# fdo genl get-info fallback cause -> canonical P2 fallback reason
# (VALID_FALLBACK_REASONS in vyos/frontier_capability.py).
FDO_FALLBACK_REASONS: dict[str, str] = {
    "admission-gate": "packet_gate_warmup",
    "policy-fenced": "policy_bypass",
    "unsupported-proto": "unsupported_feature",
    "unsupported-action": "unsupported_feature",
    "neigh-unresolved": "backend_fault",
    "port-unengaged": "policy_bypass",
    "max-flows": "table_full",
    "hw-error": "backend_fault",
}
FDO_FLOW_GAUGES = (("num-flows", "active"), ("max-flows", "max"), ("unresolved-flows", "unresolved"))

CAAM_REQUEST_COUNTERS = ("rq_dequeued", "ob_rq_encrypted", "ib_rq_decrypted")
CAAM_BYTE_COUNTERS = ("ob_bytes_encrypted", "ob_bytes_protected",
                      "ib_bytes_decrypted", "ib_bytes_validated")

# hwmon sensor file -> (metric name, divisor to base SI unit).
SFP_SENSORS: dict[str, tuple[str, float]] = {
    "temp1_input": ("frontier_sfp_temperature_celsius", 1000.0),
    "in0_input": ("frontier_sfp_voltage_volts", 1000.0),
    "curr1_input": ("frontier_sfp_bias_amperes", 1000.0),
    "power1_input": ("frontier_sfp_tx_power_watts", 1e6),
    "power2_input": ("frontier_sfp_rx_power_watts", 1e6),
}
_SFP_ALARM_RE = re.compile(r"^(temp1|in0|curr1|power1|power2)_(lcrit|min|max|crit)_alarm$")

HELP: dict[str, tuple[str, str]] = {
    "frontier_drop_packets_total": ("counter", "Packets dropped, by source counter and drop reason."),
    "frontier_softnet_time_squeeze_total": ("counter", "NAPI polls that ran out of budget or time, per CPU."),
    "frontier_port_frames_total": ("counter", "FMan BMI port frame counters that are not drops."),
    "frontier_bmi_counters_enabled": ("gauge", "FMan BMI port statistics enable bit (FMBM_RSTC/TSTC[EN])."),
    "frontier_devlink_trap_packets_total": ("counter", "Packets hit by a devlink drop or exception trap."),
    "frontier_devlink_trap_dropped_total": ("counter", "Packets dropped in hardware as reported by a devlink drop trap."),
    "frontier_offload_fallback_total": ("counter", "Flows declined from hardware offload, by FDO cause."),
    "frontier_offload_flows": ("gauge", "FDO hardware flow table occupancy."),
    "frontier_crypto_requests_total": ("counter", "CAAM controller performance-monitor request counters."),
    "frontier_crypto_bytes_total": ("counter", "CAAM controller performance-monitor byte counters."),
    "frontier_crypto_fault_status": ("gauge", "CAAM controller fault status register (non-zero: fault latched)."),
    "frontier_crypto_fault_detail": ("gauge", "CAAM controller fault detail register."),
    "frontier_crypto_qi_congested_total": ("counter", "Times the CAAM QI congestion group entered congestion."),
    "frontier_sfp_temperature_celsius": ("gauge", "SFP module temperature."),
    "frontier_sfp_voltage_volts": ("gauge", "SFP module supply voltage."),
    "frontier_sfp_bias_amperes": ("gauge", "SFP laser bias current."),
    "frontier_sfp_tx_power_watts": ("gauge", "SFP transmit optical power."),
    "frontier_sfp_rx_power_watts": ("gauge", "SFP receive optical power."),
    "frontier_sfp_alarm": ("gauge", "SFP DOM alarm flag (0/1)."),
    "frontier_source_up": ("gauge", "Telemetry source available (1) or unavailable/error (0)."),
}


class SourceUnavailable(Exception):
    """The source does not exist on this system; not an error."""


def run_read_only(argv: Sequence[str]) -> str | None:
    """Run one allowlisted read-only command; None when it is missing or fails."""
    argv = tuple(argv)
    if argv not in READ_ONLY_COMMANDS:
        raise ValueError(f"command not in read-only allowlist: {argv!r}")
    env = dict(os.environ, LC_ALL="C")
    try:
        res = subprocess.run(list(argv), capture_output=True, text=True,
                             timeout=COMMAND_TIMEOUT_S, check=False, env=env)
    except (FileNotFoundError, PermissionError, subprocess.TimeoutExpired):
        return None
    return res.stdout if res.returncode == 0 else None


def _read_text(path: Path) -> str | None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read()
    except OSError:  # one attribute may be absent or fail (EIO, ENXIO); skip only that one
        return None


def _read_int(path: Path) -> int | None:
    text = _read_text(path)
    if text is None:
        return None
    try:
        return int(text.strip(), 0)
    except ValueError:
        return None


def _metric(name: str, value: Any, source: str, labels: Mapping[str, str], *,
            unit: str, reason: str | None = None, width: int = 64) -> dict[str, Any]:
    mtype = HELP[name][0]
    m: dict[str, Any] = {"name": name, "type": mtype, "unit": unit, "source": source,
                         "labels": dict(labels), "value": value}
    if reason is not None:
        m["reason"] = reason
    if mtype == "counter":
        m["width"] = width
    return m


def _interfaces(root: Path, only: Iterable[str] | None) -> list[str]:
    base = root / "sys/class/net"
    try:
        names = sorted(p.name for p in base.iterdir())
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise SourceUnavailable(f"{base} not present") from exc
    names = [n for n in names if n != "lo"]
    if only is not None:
        wanted = set(only)
        names = [n for n in names if n in wanted]
    return names


def collect_netdev(root: Path, ifaces: Iterable[str] | None) -> list[dict[str, Any]]:
    out = []
    for ifname in _interfaces(root, ifaces):
        stats = root / "sys/class/net" / ifname / "statistics"
        for counter, reason in NETDEV_DROP_COUNTERS.items():
            val = _read_int(stats / counter)
            if val is None:
                continue
            out.append(_metric("frontier_drop_packets_total", val, "netdev",
                               {"source": "netdev", "interface": ifname, "counter": counter},
                               unit="packets", reason=reason))
    if not out:
        raise SourceUnavailable("no netdev statistics found")
    return out


def _parse_kv(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2:
            try:
                out[parts[0]] = int(parts[1], 0)
            except ValueError:
                continue
    return out


def collect_dpaa(root: Path, ifaces: Iterable[str] | None) -> list[dict[str, Any]]:
    out = []
    for ifname in _interfaces(root, ifaces):
        text = _read_text(root / "sys/class/net" / ifname / "dpaa_counters")
        if text is None:
            continue
        vals = _parse_kv(text)
        enabled = {}
        for direction, key in DPAA_STATS_ENABLE.items():
            if key in vals:
                enabled[direction] = bool(vals[key])
                out.append(_metric("frontier_bmi_counters_enabled", int(enabled[direction]), "dpaa",
                                   {"interface": ifname, "direction": direction}, unit="boolean"))

        def counting(key: str, _enabled: Mapping[str, bool] = enabled) -> bool:
            # A disabled BMI counter is frozen, not zero drops: do not report it.
            if not key.startswith("fmbm_"):
                return True
            return _enabled.get("rx" if key.startswith("fmbm_r") else "tx", False)

        for key, reason in DPAA_DROP_COUNTERS.items():
            if key in vals and counting(key):
                out.append(_metric("frontier_drop_packets_total", vals[key], "dpaa",
                                   {"source": "dpaa", "interface": ifname, "counter": key},
                                   unit="packets", reason=reason,
                                   width=32 if key.startswith("fmbm_") else 64))
        for key in DPAA_FRAME_COUNTERS:
            if key in vals and counting(key):
                out.append(_metric("frontier_port_frames_total", vals[key], "dpaa",
                                   {"interface": ifname, "counter": key}, unit="frames", width=32))
    if not out:
        raise SourceUnavailable("no /sys/class/net/<if>/dpaa_counters (kernel without F-353)")
    return out


def collect_ethtool() -> list[dict[str, Any]]:
    raise SourceUnavailable(ETHTOOL_UNAVAILABLE_DETAIL)


def collect_softnet(root: Path) -> list[dict[str, Any]]:
    text = _read_text(root / "proc/net/softnet_stat")
    if text is None:
        raise SourceUnavailable("/proc/net/softnet_stat not present")
    out = []
    for idx, line in enumerate(l for l in text.splitlines() if l.strip()):
        cols = line.split()
        if len(cols) < 3:
            continue
        cpu = str(int(cols[12], 16)) if len(cols) >= 13 else str(idx)
        out.append(_metric("frontier_drop_packets_total", int(cols[1], 16), "softnet",
                           {"source": "softnet", "cpu": cpu, "counter": "dropped"},
                           unit="packets", reason="softnet_backlog", width=32))
        out.append(_metric("frontier_softnet_time_squeeze_total", int(cols[2], 16), "softnet",
                           {"cpu": cpu}, unit="events", width=32))
    return out


def collect_tc(runner: Runner) -> list[dict[str, Any]]:
    text = runner(READ_ONLY_COMMANDS[0])
    if text is None:
        raise SourceUnavailable("tc missing or failed")
    out = []
    for q in json.loads(text):
        if "drops" not in q or "dev" not in q:
            continue
        out.append(_metric("frontier_drop_packets_total", int(q["drops"]), "tc",
                           {"source": "tc", "interface": str(q["dev"]),
                            "qdisc": str(q.get("handle", "")),
                            "parent": str(q.get("parent") or "root"), "kind": str(q.get("kind", "")),
                            "offloaded": "true" if q.get("offloaded") else "false"},
                           unit="packets", reason="qdisc_drop"))
    return out


def collect_devlink(runner: Runner) -> list[dict[str, Any]]:
    text = runner(READ_ONLY_COMMANDS[1])
    if text is None:
        raise SourceUnavailable("devlink missing or failed")
    out = []
    for dev, traps in (json.loads(text).get("trap") or {}).items():
        for trap in traps:
            ttype = trap.get("type")
            if ttype not in ("drop", "exception"):
                continue
            rx = (trap.get("stats") or {}).get("rx") or {}
            pkts = rx.get("packets")
            if pkts is None:
                continue
            labels = {"device": dev, "trap": str(trap.get("name", "")),
                      "group": str(trap.get("group", "")), "type": ttype,
                      "action": str(trap.get("action", ""))}
            out.append(_metric("frontier_devlink_trap_packets_total", int(pkts), "devlink",
                               labels, unit="packets",
                               reason="devlink_trap" if ttype == "drop" else "devlink_exception"))
            # rx.dropped exists only when the driver implements trap_drop_counter_get.
            if ttype == "drop" and rx.get("dropped") is not None:
                out.append(_metric("frontier_devlink_trap_dropped_total", int(rx["dropped"]),
                                   "devlink", labels, unit="packets", reason="devlink_trap"))
    if not out:
        raise SourceUnavailable("no devlink drop or exception traps registered")
    return out


def collect_fdo(root: Path, fdo_info: FdoInfoFn | None) -> list[dict[str, Any]]:
    if fdo_info is None:
        raise SourceUnavailable("fdo source disabled")
    if not (root / "sys/module/fdo").is_dir():
        raise SourceUnavailable("fdo.ko not loaded")
    info = fdo_info()
    if not info:
        raise SourceUnavailable("fdo get-info returned no data")
    out = []
    fallback = info.get("fallback") or {}
    for cause, reason in FDO_FALLBACK_REASONS.items():
        if cause in fallback:
            out.append(_metric("frontier_offload_fallback_total", int(fallback[cause]), "fdo",
                               {"cause": cause}, unit="flows", reason=reason))
    for key, kind in FDO_FLOW_GAUGES:
        if key in info:
            out.append(_metric("frontier_offload_flows", int(info[key]), "fdo",
                               {"kind": kind}, unit="flows"))
    return out


def collect_caam(root: Path) -> list[dict[str, Any]]:
    dbg = root / "sys/kernel/debug"
    try:
        entries = sorted(dbg.iterdir())
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise SourceUnavailable("debugfs not mounted") from exc
    except PermissionError as exc:
        raise SourceUnavailable("debugfs not readable (requires root)") from exc
    out = []
    for entry in entries:
        ctl = entry / "ctl"
        if not (ctl / "rq_dequeued").is_file():
            continue
        dev = {"device": entry.name}
        # Allowlisted counters only: the same directory holds key blobs.
        for name in CAAM_REQUEST_COUNTERS:
            val = _read_int(ctl / name)
            if val is not None:
                out.append(_metric("frontier_crypto_requests_total", val, "caam",
                                   {**dev, "counter": name}, unit="requests"))
        for name in CAAM_BYTE_COUNTERS:
            val = _read_int(ctl / name)
            if val is not None:
                out.append(_metric("frontier_crypto_bytes_total", val, "caam",
                                   {**dev, "counter": name}, unit="bytes"))
        for name, metric in (("fault_status", "frontier_crypto_fault_status"),
                             ("fault_detail", "frontier_crypto_fault_detail")):
            val = _read_int(ctl / name)
            if val is not None:
                out.append(_metric(metric, val, "caam", dev, unit="register"))
        val = _read_int(ctl / "qi_congested")
        if val is not None:
            out.append(_metric("frontier_crypto_qi_congested_total", val, "caam", dev, unit="events"))
    if not out:
        raise SourceUnavailable("no CAAM controller debugfs (ctl/rq_dequeued) found")
    return out


def collect_sfp(root: Path) -> list[dict[str, Any]]:
    base = root / "sys/class/hwmon"
    try:
        hwmons = sorted(base.iterdir())
    except (FileNotFoundError, NotADirectoryError) as exc:
        raise SourceUnavailable(f"{base} not present") from exc
    out = []
    for hw in hwmons:
        name = (_read_text(hw / "name") or "").strip()
        if not name.startswith("sfp"):
            continue
        lbl = {"sfp": name}
        for fname, (metric, div) in SFP_SENSORS.items():
            val = _read_int(hw / fname)
            if val is not None:
                out.append(_metric(metric, val / div, "sfp", lbl, unit=metric.rsplit("_", 1)[1]))
        try:
            files = sorted(p.name for p in hw.iterdir())
        except OSError:
            files = []
        for fname in files:
            if _SFP_ALARM_RE.match(fname):
                val = _read_int(hw / fname)
                if val is not None:
                    out.append(_metric("frontier_sfp_alarm", val, "sfp",
                                       {**lbl, "alarm": fname}, unit="boolean"))
    if not out:
        raise SourceUnavailable("no SFP hwmon (name sfp*) with DOM readings")
    return out


def collect(root: Path = Path("/"), runner: Runner | None = run_read_only,
            fdo_info: FdoInfoFn | None = None,
            interfaces: Iterable[str] | None = None) -> dict[str, Any]:
    """Collect every source; runner=None disables external commands."""
    root = Path(root)
    ifaces = list(interfaces) if interfaces is not None else None

    def no_runner(_argv: Sequence[str]) -> str | None:
        return None

    run = runner if runner is not None else no_runner
    collectors: dict[str, Callable[[], list[dict[str, Any]]]] = {
        "netdev": lambda: collect_netdev(root, ifaces),
        "dpaa": lambda: collect_dpaa(root, ifaces),
        "ethtool": collect_ethtool,
        "softnet": lambda: collect_softnet(root),
        "tc": lambda: collect_tc(run),
        "devlink": lambda: collect_devlink(run),
        "fdo": lambda: collect_fdo(root, fdo_info),
        "caam": lambda: collect_caam(root),
        "sfp": lambda: collect_sfp(root),
    }
    boot_id = (_read_text(root / "proc/sys/kernel/random/boot_id") or "").strip() or None
    doc: dict[str, Any] = {
        "schema": SCHEMA,
        "collected_at": time.time(),
        "boot_id": boot_id,
        "sources": {},
        "metrics": [],
    }
    for name in SOURCES:
        try:
            metrics = collectors[name]()
        except SourceUnavailable as exc:
            doc["sources"][name] = {"status": "unavailable", "detail": str(exc)}
            if name == "ethtool":
                doc["sources"][name]["counters"] = list(ETHTOOL_ONLY_COUNTERS)
            continue
        except Exception as exc:  # noqa: BLE001
            doc["sources"][name] = {"status": "error", "detail": f"{type(exc).__name__}: {exc}"}
            continue
        if metrics:
            doc["sources"][name] = {"status": "available", "detail": f"{len(metrics)} series"}
            doc["metrics"].extend(metrics)
        else:
            doc["sources"][name] = {"status": "unavailable", "detail": "source present, no series"}
    return doc


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _fmt_labels(labels: Mapping[str, str]) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{_escape(str(v))}"' for k, v in labels.items()) + "}"


def _fmt_value(value: Any) -> str:
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, int):
        return str(value)
    return repr(float(value))


def render_prometheus(doc: Mapping[str, Any]) -> str:
    families: dict[str, list[str]] = {}
    for m in doc["metrics"]:
        labels = dict(m["labels"])
        if "reason" in m:
            labels["reason"] = m["reason"]
        families.setdefault(m["name"], []).append(
            f"{m['name']}{_fmt_labels(labels)} {_fmt_value(m['value'])}")
    families["frontier_source_up"] = [
        f'frontier_source_up{{source="{name}"}} {1 if st["status"] == "available" else 0}'
        for name, st in doc["sources"].items()
    ]
    lines: list[str] = []
    for name, samples in families.items():
        mtype, help_text = HELP[name]
        lines.append(f"# HELP {name} {help_text}")
        lines.append(f"# TYPE {name} {mtype}")
        lines.extend(samples)
    return "\n".join(lines) + "\n"


def ynl_fdo_info(spec_path: str, pyynl_dir: str) -> FdoInfoFn:
    """Return a get-info reader over the vendored YNL client (CAP_NET_ADMIN)."""

    def fetch() -> Mapping[str, Any] | None:
        if pyynl_dir not in sys.path:
            sys.path.insert(0, pyynl_dir)
        try:
            from lib import YnlFamily  # type: ignore
        except ImportError as exc:
            raise SourceUnavailable(f"YNL client not available: {exc}") from exc
        try:
            raw = YnlFamily(spec_path, "").do("get-info", {}) or {}
        except PermissionError as exc:
            raise SourceUnavailable("fdo get-info requires CAP_NET_ADMIN") from exc
        except Exception as exc:
            err = exc.errno if isinstance(exc, OSError) else getattr(exc, "error", None)
            if err in (errno.EPERM, errno.EACCES):
                raise SourceUnavailable("fdo get-info requires CAP_NET_ADMIN") from exc
            raise
        if isinstance(raw, dict) and isinstance(raw.get("info"), dict):
            return raw["info"]
        return raw if isinstance(raw, dict) else None

    return fetch


def main(argv: Sequence[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Frontier unified read-only drop telemetry collector")
    ap.add_argument("--format", choices=("prometheus", "json"), default="prometheus")
    ap.add_argument("--root", default="/", help="filesystem root for /sys and /proc (testing)")
    ap.add_argument("--interface", action="append", help="limit to this interface (repeatable)")
    ap.add_argument("--no-commands", action="store_true",
                    help="do not run tc or devlink")
    ap.add_argument("--no-fdo", action="store_true", help="do not query the fdo genl family")
    ap.add_argument("--spec", default="/usr/share/ynl/specs/fdo.yaml")
    ap.add_argument("--pyynl-dir", default="/usr/share/ynl/pyynl")
    ap.add_argument("--output", help="write atomically to this file (node_exporter textfile)")
    args = ap.parse_args(argv)

    doc = collect(
        root=Path(args.root),
        runner=None if args.no_commands else run_read_only,
        fdo_info=None if args.no_fdo else ynl_fdo_info(args.spec, args.pyynl_dir),
        interfaces=args.interface,
    )
    text = render_prometheus(doc) if args.format == "prometheus" else json.dumps(doc, indent=2) + "\n"
    if args.output:
        out = Path(args.output)
        tmp = out.with_name(f".{out.name}.tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out)
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
