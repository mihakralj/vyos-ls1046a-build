#!/usr/bin/env python3
"""T-FR-X4: Vendor-neutral `show system acceleration` op-mode handler.

Reads backend state via `fdo-check --capability-json` (or an explicit
`--input-json` file for host tests), validates it against the T-FR-P2
capability schema (`vyos.frontier_capability`), and renders summary,
capabilities, or raw JSON output. Falls back to a valid `kernel-sw`
document when no hardware backend probe is present.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Mapping, Optional, Sequence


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


def _fallback_kernel_sw_doc(cap_mod) -> Dict[str, Any]:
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


def load_capability_document(
    cap_mod,
    *,
    input_json: Optional[str] = None,
    probe_cmd: Sequence[str] = ("/usr/local/bin/fdo-check", "--capability-json"),
) -> Dict[str, Any]:
    if input_json:
        in_path = Path(input_json)
        if ".." in in_path.parts:
            raise ValueError("input_json path must not contain parent traversal segments")
        resolved_in = in_path.resolve(strict=True)
        with resolved_in.open("r", encoding="utf-8") as fh:
            raw = json.load(fh)
        _validate_or_raise(cap_mod, raw)
        return raw

    exe = Path(probe_cmd[0])
    if not exe.exists():
        doc = _fallback_kernel_sw_doc(cap_mod)
        _validate_or_raise(cap_mod, doc)
        return doc

    proc = subprocess.run(
        list(probe_cmd),
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(
            f"backend probe failed (rc={proc.returncode}): {proc.stderr.strip()}"
        )
    raw = json.loads(proc.stdout)
    _validate_or_raise(cap_mod, raw)
    return raw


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
        flows = f"{c.get('hw_flows_active', 0)}/{c.get('hw_flows_max', 0)}"
        errs = f"{c.get('insert_errors', 0)}/{c.get('delete_errors', 0)}"
        lines.append(
            f"{port['ifname']:<10} {port['owner']:<12} {port['state']:<10} "
            f"{flows:<12} {c.get('hw_packets', 0):<12} "
            f"{c.get('sw_fallback_packets', 0):<12} {errs}"
        )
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


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Show vendor-neutral dataplane acceleration status."
    )
    parser.add_argument(
        "--action",
        choices=("summary", "capabilities", "json"),
        default="summary",
    )
    parser.add_argument(
        "--input-json",
        default=None,
        help="Read capability JSON from file instead of invoking backend probe.",
    )
    parser.add_argument(
        "--probe-bin",
        default="/usr/local/bin/fdo-check",
        help="Backend probe binary path (default: /usr/local/bin/fdo-check).",
    )
    args = parser.parse_args(argv)

    cap_mod = _load_capability_module()
    try:
        doc = load_capability_document(
            cap_mod,
            input_json=args.input_json,
            probe_cmd=(args.probe_bin, "--capability-json"),
        )
    except Exception as exc:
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
