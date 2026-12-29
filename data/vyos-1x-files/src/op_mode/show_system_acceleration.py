#!/usr/bin/env python3
"""T-FR-X4: Vendor-neutral `show system acceleration` op-mode handler.

Reads backend state using the fixed `fdo-check --capability-json` probe,
validates it against the T-FR-P2 capability schema
(`vyos.frontier_capability`), and renders summary, capabilities, or raw JSON
output. Python helpers accept injected test inputs; the installed CLI exposes
only output-format selection and falls back to a valid `kernel-sw` document
when no hardware backend probe is present.

The installed CLI also merges the fixed `caam-check --capability-json` and
`vpp-check --capability-json` adapter probes. They fail soft: an absent probe
is skipped silently, and a broken one is skipped with a warning on stderr so
the backend document is still reported unchanged.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import subprocess
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

DEFAULT_PROBE_BIN = "/usr/local/bin/fdo-check"
DEFAULT_CAAM_PROBE_BIN = "/usr/local/bin/caam-check"
DEFAULT_VPP_PROBE_BIN = "/usr/local/bin/vpp-check"


def _load_capability_module():
    try:
        from vyos import frontier_capability as mod
        return mod
    except ImportError as import_err:
        repo_mod = (
            Path(__file__).resolve().parents[2]
            / "python"
            / "vyos"
            / "frontier_capability.py"
        )
        spec = importlib.util.spec_from_file_location("frontier_capability", repo_mod)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"Unable to load frontier_capability from {repo_mod}") from import_err
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod


def _fallback_kernel_sw_doc(cap_mod) -> dict[str, Any]:
    return cap_mod.build_capability_document(
        board_id=os.environ.get("FRONTIER_BOARD", "generic"),
        backend_id="kernel-sw",
        driver="linux",
        version=platform.release(),
        firmware="none",
        backend_state="idle",
        ports=[],
    )


def _validate_or_raise(cap_mod, raw: Mapping[str, Any]) -> None:
    errors = cap_mod.validate_capability_document(raw)
    if errors:
        raise ValueError("capability schema validation failed: " + "; ".join(errors))


def _run_json_probe(probe_bin: str, args: Sequence[str]) -> dict[str, Any]:
    exe = Path(probe_bin)
    if not exe.exists():
        raise RuntimeError(f"backend probe not found: {probe_bin}")
    proc = subprocess.run(
        [str(exe), *args],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        cwd="/",
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(
            f"backend probe failed (rc={proc.returncode}): {proc.stderr.strip()}"
        )
    return json.loads(proc.stdout)


def apply_caam_adapter(doc: dict[str, Any], caam_status: Mapping[str, Any]) -> dict[str, Any]:
    """Apply live CAAM availability to IPsec ESP feature states."""
    available = caam_status.get("available")
    if not isinstance(available, bool):
        raise ValueError("CAAM adapter must report a boolean 'available' field")
    for port in doc.get("ports", []):
        if port.get("owner") not in ("fdo-dpaa1", "kernel-sw"):
            continue
        features = port.get("features")
        if not available and isinstance(features, dict) and "ipsec_esp" in features:
            features["ipsec_esp"] = "unsupported"
    return doc


def apply_vpp_adapter(doc: dict[str, Any], vpp_doc: Mapping[str, Any]) -> dict[str, Any]:
    """Merge VPP-owned ports into the capability document."""
    vpp_ports = vpp_doc.get("ports")
    if not isinstance(vpp_ports, list):
        raise ValueError("VPP adapter must report a 'ports' list")
    base_ports = list(doc.get("ports", []))
    owners = {p.get("ifname") for p in vpp_ports if isinstance(p, Mapping)}
    base_ports = [p for p in base_ports if p.get("ifname") not in owners]
    base_ports.extend(dict(p) for p in vpp_ports)
    doc["ports"] = base_ports
    return doc


def _apply_caam_probe(cap_mod, doc: dict[str, Any], probe_bin: str) -> None:
    caam_status = _run_json_probe(probe_bin, ("--capability-json",))
    if not isinstance(caam_status, Mapping):
        raise ValueError("CAAM adapter must report a JSON object")
    apply_caam_adapter(doc, caam_status)


def _apply_vpp_probe(cap_mod, doc: dict[str, Any], probe_bin: str) -> None:
    vpp_doc = _run_json_probe(probe_bin, ("--capability-json",))
    if not isinstance(vpp_doc, Mapping):
        raise ValueError("VPP adapter must report a JSON object")
    errors = cap_mod.validate_capability_document(vpp_doc)
    if errors:
        raise ValueError("VPP adapter schema validation failed: " + "; ".join(errors))
    apply_vpp_adapter(doc, vpp_doc)


def _apply_adapter_probes(
    cap_mod,
    doc: dict[str, Any],
    *,
    caam_probe_bin: str | None,
    vpp_probe_bin: str | None,
    soft_adapters: bool = False,
) -> dict[str, Any]:
    adapters = (
        ("CAAM", caam_probe_bin, _apply_caam_probe),
        ("VPP", vpp_probe_bin, _apply_vpp_probe),
    )
    for label, probe_bin, apply in adapters:
        if not probe_bin:
            continue
        if not soft_adapters:
            apply(cap_mod, doc, probe_bin)
            continue
        if not Path(probe_bin).exists():
            continue
        try:
            apply(cap_mod, doc, probe_bin)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as exc:
            print(f"warning: {label} adapter skipped: {exc}", file=sys.stderr)
    return doc


def load_capability_document(
    cap_mod,
    *,
    input_json: str | None = None,
    probe_cmd: Sequence[str] = (DEFAULT_PROBE_BIN, "--capability-json"),
    caam_probe_bin: str | None = None,
    vpp_probe_bin: str | None = None,
    soft_adapters: bool = False,
) -> dict[str, Any]:
    if input_json:
        in_path = Path(input_json)
        if ".." in in_path.parts:
            raise ValueError("input_json path must not contain parent traversal segments")
        resolved_in = in_path.resolve(strict=True)
        with resolved_in.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        _validate_or_raise(cap_mod, raw)
        return _apply_adapter_probes(
            cap_mod,
            raw,
            caam_probe_bin=caam_probe_bin,
            vpp_probe_bin=vpp_probe_bin,
            soft_adapters=soft_adapters,
        )

    exe = Path(probe_cmd[0])
    if not exe.exists():
        doc = _fallback_kernel_sw_doc(cap_mod)
        _validate_or_raise(cap_mod, doc)
        return _apply_adapter_probes(
            cap_mod,
            doc,
            caam_probe_bin=caam_probe_bin,
            vpp_probe_bin=vpp_probe_bin,
            soft_adapters=soft_adapters,
        )

    proc = subprocess.run(
        list(probe_cmd),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
        cwd="/",
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(
            f"backend probe failed (rc={proc.returncode}): {proc.stderr.strip()}"
        )
    raw = json.loads(proc.stdout)
    _validate_or_raise(cap_mod, raw)
    return _apply_adapter_probes(
        cap_mod,
        raw,
        caam_probe_bin=caam_probe_bin,
        vpp_probe_bin=vpp_probe_bin,
        soft_adapters=soft_adapters,
    )


def format_summary(doc: Mapping[str, Any]) -> str:
    backend = doc["backend"]
    lines = [
        f"Board:          {doc['board_id']}",
        f"Backend:        {backend['id']} ({backend['driver']} {backend['version']})",
        f"Firmware:       {backend['firmware']}",
        f"State:          {backend['state']}",
        f"Schema version: {doc['schema_version']}",
    ]
    if backend.get("degraded_reason"):
        lines.append(f"Degraded:       {backend['degraded_reason']}")
    if backend.get("flows"):
        lines.append(f"HW flows:       {backend['flows'].get('active', 0)}/{backend['flows'].get('max', 0)}")
    if backend.get("fallback_reasons"):
        fb = backend["fallback_reasons"]
        lines.append("Fallback:       " + ", ".join(f"{k}={fb[k]}" for k in sorted(fb)))

    ports = doc.get("ports", [])
    if not ports:
        lines.append("")
        lines.append("Ports: none")
        return "\n".join(lines)

    lines.append("")
    lines.append(
        f"{'Port':<10} {'Owner':<12} {'State':<10} {'Flows':<12} {'HW Pkts':<12} {'SW Fallback':<12} {'Errors'}"
    )
    lines.append(
        f"{'-' * 10} {'-' * 12} {'-' * 10} {'-' * 12} {'-' * 12} {'-' * 12} {'-' * 10}"
    )
    for port in ports:
        c = port.get("counters", {})
        # "-": the backend counts this only as a whole (shown above)
        flows = "-"
        if c.get("hw_flows_max"):
            flows = f"{c.get('hw_flows_active', 0)}/{c['hw_flows_max']}"
        fallback = c.get("sw_fallback_packets") or ("-" if "fallback_reasons" in backend else 0)
        errs = f"{c.get('insert_errors', 0)}/{c.get('delete_errors', 0)}"
        lines.append(
            f"{port['ifname']:<10} {port['owner']:<12} {port['state']:<10} "
            f"{flows:<12} {c.get('hw_packets', 0):<12} "
            f"{fallback:<12} {errs}"
        )
        if port.get("degraded_reason"):
            lines.append(f"  degraded: {port['degraded_reason']}")
        fb = port.get("fallback_reasons", {})
        if fb:
            reasons = ", ".join(f"{k}={fb[k]}" for k in sorted(fb))
            lines.append(f"  fallback: {reasons}")

    return "\n".join(lines)


def format_capabilities(doc: Mapping[str, Any]) -> str:
    backend = doc["backend"]
    lines = [
        f"Backend: {backend['id']} (board: {doc['board_id']}, state: {backend['state']})",
    ]
    ports = doc.get("ports", [])
    if not ports:
        lines.append("No accelerated ports reported.")
        return "\n".join(lines)

    for port in ports:
        lines.append("")
        lines.append(
            f"Port {port['ifname']} (owner={port['owner']}, state={port['state']}, "
            f"max_mtu={port['max_offload_mtu']}):"
        )
        lines.append(f"  {'Feature':<22} {'State':<14}")
        lines.append(f"  {'-' * 22} {'-' * 14}")
        features = port.get("features", {})
        for feat in sorted(features):
            lines.append(f"  {feat:<22} {features[feat]:<14}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Show vendor-neutral dataplane acceleration status."
    )
    parser.add_argument(
        "--action",
        choices=("summary", "capabilities", "json"),
        default="summary",
    )
    args = parser.parse_args(argv)

    cap_mod = _load_capability_module()
    try:
        doc = load_capability_document(
            cap_mod,
            probe_cmd=(DEFAULT_PROBE_BIN, "--capability-json"),
            caam_probe_bin=DEFAULT_CAAM_PROBE_BIN,
            vpp_probe_bin=DEFAULT_VPP_PROBE_BIN,
            soft_adapters=True,
        )
    except (OSError, RuntimeError, ValueError, TypeError, subprocess.SubprocessError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.action == "json":
        print(json.dumps(doc, indent=2, sort_keys=True))
    elif args.action == "capabilities":
        print(format_capabilities(doc))
    else:
        print(format_summary(doc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
