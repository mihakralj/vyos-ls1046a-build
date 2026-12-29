#!/usr/bin/env python3
"""T-FR-P2: Backend-neutral dataplane capability and fallback JSON schema (v1).

Implements the contract defined in specs/frontier-backend-capability-schema.md:
  - Single capability, state, counter, and fallback vocabulary shared across
    VyOS CLI operational commands, VyView (read-only GUI), and CI tooling.
  - Supports fdo-dpaa1, vpp-afxdp, vpp-dpdk, mtk-ppe, dpaa2-eth, and kernel-sw.
  - Strict fail-closed validation: rejects unknown states, unknown fallback
    reasons, negative counters, or degraded states without degraded_reason.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Dict, Iterable, List, Mapping, Optional, Sequence

SCHEMA_VERSION = 1

VALID_BACKENDS = (
    "fdo-dpaa1",
    "vpp-afxdp",
    "vpp-dpdk",
    "mtk-ppe",
    "dpaa2-eth",
    "xdp-generic",
    "kernel-sw",
)

VALID_STATES = (
    "active",
    "idle",
    "degraded",
    "unsupported",
    "blocked",
)

VALID_FALLBACK_REASONS = (
    "control_plane_punt",
    "packet_gate_warmup",
    "unsupported_feature",
    "mtu_or_frag",
    "table_full",
    "policy_bypass",
    "backend_fault",
)

CANONICAL_FEATURES = (
    "routed_unicast",
    "nat44",
    "nat66",
    "vlan_8021q",
    "vlan_qinq",
    "pppoe",
    "bridge_l2",
    "ipsec_esp",
    "wireguard_fp",
    "qos_ceetm",
    "multicast",
    "tunnels_6in4_4in6",
)

REQUIRED_COUNTER_KEYS = (
    "hw_flows_active",
    "hw_flows_max",
    "hw_packets",
    "hw_bytes",
    "sw_fallback_packets",
    "insert_errors",
    "delete_errors",
)

# FDO YNL get-info fallback counter (kernel/fdo/uapi/fdo.yaml) to canonical P2
# reason. board/scripts/frontier-telemetry.py carries the same map.
FDO_FALLBACK_MAP: Dict[str, str] = {
    "admission-gate": "packet_gate_warmup",
    "policy-fenced": "policy_bypass",
    "unsupported-proto": "unsupported_feature",
    "unsupported-action": "unsupported_feature",
    "neigh-unresolved": "backend_fault",
    "port-unengaged": "policy_bypass",
    "max-flows": "table_full",
    "hw-error": "backend_fault",
}


def map_fdo_fallback_reasons(raw_counters: Mapping[str, int]) -> Dict[str, int]:
    """Aggregate FDO-specific fallback counter names into canonical P2 keys."""
    mapped: Dict[str, int] = {}
    for key, val in raw_counters.items():
        if val is None:
            continue
        count = int(val)
        if count < 0:
            raise ValueError(f"negative fallback counter for {key!r}: {count}")
        canonical = FDO_FALLBACK_MAP.get(key)
        if canonical is None:
            if key in VALID_FALLBACK_REASONS:
                canonical = key
            else:
                canonical = "unsupported_feature"
        if count > 0:
            mapped[canonical] = mapped.get(canonical, 0) + count
    return mapped


def build_fdo_port(
    ifname: str,
    *,
    families: Sequence[str] = (),
    driver: str = "fsl_dpa",
    max_offload_mtu: int = 9000,
    killswitches: Optional[Mapping[str, bool]] = None,
    counters: Optional[Mapping[str, int]] = None,
    raw_fallbacks: Optional[Mapping[str, int]] = None,
    vpp_owned: bool = False,
    vpp_running: bool = True,
    caam_live: bool = True,
    blocked_reason: Optional[str] = None,
    degraded_reason: Optional[str] = None,
    active_features: Optional[Iterable[str]] = None,
) -> Dict[str, Any]:
    """Build a single LS1046A FDO port record conforming to schema v1."""
    ks = dict(killswitches or {})
    act = set(active_features or ())
    fams = [f for f in families if f in ("ipv4", "ipv6")]

    if vpp_owned:
        return build_vpp_port(
            ifname,
            driver=driver,
            families=fams,
            max_offload_mtu=1766,
            counters=counters,
            raw_fallbacks=raw_fallbacks,
            degraded_reason=None if vpp_running else "vpp-not-running",
        )

    engaged = bool(fams)
    if blocked_reason:
        port_state = "blocked"
    elif degraded_reason:
        port_state = "degraded"
    elif engaged:
        port_state = "active"
    else:
        port_state = "idle"

    def _feat(name: str, supported: bool, ks_key: Optional[str] = None) -> str:
        if not supported:
            return "unsupported"
        if blocked_reason:
            return "blocked"
        if degraded_reason:
            return "degraded"
        if ks_key is not None and not ks.get(ks_key, True):
            return "idle"
        if not engaged:
            return "idle"
        if name in act or name in ("routed_unicast", "nat44", "nat66", "vlan_8021q", "pppoe", "bridge_l2", "ipsec_esp"):
            return "active"
        return "idle"

    features = {
        "routed_unicast": _feat("routed_unicast", True),
        "nat44": _feat("nat44", True, "nat44_offload"),
        "nat66": _feat("nat66", True, "nat66_offload"),
        "vlan_8021q": _feat("vlan_8021q", True, "vlan_offload"),
        "vlan_qinq": "unsupported",
        "pppoe": _feat("pppoe", True, "pppoe_offload"),
        "bridge_l2": _feat("bridge_l2", True, "bridge_offload"),
        "ipsec_esp": (
            _feat("ipsec_esp", caam_live, "ipsec")
            if caam_live
            else "unsupported"
        ),
        "wireguard_fp": "active" if "wireguard_fp" in act else ("blocked" if blocked_reason else "idle"),
        "qos_ceetm": "active" if "qos_ceetm" in act else ("blocked" if blocked_reason else "idle"),
        "multicast": "unsupported",
        "tunnels_6in4_4in6": "unsupported",
    }

    c_in = dict(counters or {})
    norm_counters = {k: int(c_in.get(k, 0)) for k in REQUIRED_COUNTER_KEYS}
    fallbacks = map_fdo_fallback_reasons(raw_fallbacks or {})

    port: Dict[str, Any] = {
        "ifname": ifname,
        "driver": driver,
        "owner": "fdo-dpaa1" if engaged and not blocked_reason else "kernel-sw",
        "state": port_state,
        "max_offload_mtu": int(max_offload_mtu),
        "families": fams,
        "features": features,
        "counters": norm_counters,
        "fallback_reasons": fallbacks,
    }
    if degraded_reason:
        port["degraded_reason"] = degraded_reason
    if blocked_reason:
        port["blocked_reason"] = blocked_reason
    return port


def build_vpp_port(
    ifname: str,
    *,
    driver: str = "fsl_dpa",
    owner: str = "vpp-afxdp",
    families: Sequence[str] = ("ipv4", "ipv6"),
    max_offload_mtu: int = 1766,
    counters: Optional[Mapping[str, int]] = None,
    raw_fallbacks: Optional[Mapping[str, int]] = None,
    degraded_reason: Optional[str] = None,
) -> Dict[str, Any]:
    """Build a VPP-owned port record conforming to schema v1."""
    c_in = dict(counters or {})
    norm_counters = {k: int(c_in.get(k, 0)) for k in REQUIRED_COUNTER_KEYS}
    features = {k: "unsupported" for k in CANONICAL_FEATURES}
    features["routed_unicast"] = "active"
    features["vlan_8021q"] = "active"
    port: Dict[str, Any] = {
        "ifname": ifname,
        "driver": driver,
        "owner": owner,
        "state": "degraded" if degraded_reason else "active",
        "max_offload_mtu": int(max_offload_mtu),
        "families": [f for f in families if f in ("ipv4", "ipv6")],
        "features": features,
        "counters": norm_counters,
        "fallback_reasons": map_fdo_fallback_reasons(raw_fallbacks or {}),
    }
    if degraded_reason:
        port["degraded_reason"] = degraded_reason
    return port


def build_kernel_sw_port(
    ifname: str,
    *,
    driver: str = "generic",
    families: Sequence[str] = ("ipv4", "ipv6"),
    max_offload_mtu: int = 1500,
) -> Dict[str, Any]:
    """Build a pure Linux kernel software port record (all offload unsupported)."""
    return {
        "ifname": ifname,
        "driver": driver,
        "owner": "kernel-sw",
        "state": "idle",
        "max_offload_mtu": int(max_offload_mtu),
        "families": [f for f in families if f in ("ipv4", "ipv6")],
        "features": {k: "unsupported" for k in CANONICAL_FEATURES},
        "counters": {k: 0 for k in REQUIRED_COUNTER_KEYS},
        "fallback_reasons": {},
    }


def build_capability_document(
    *,
    board_id: str,
    backend_id: str,
    driver: str,
    version: str,
    firmware: str,
    backend_state: str,
    ports: Sequence[Mapping[str, Any]],
    degraded_reason: Optional[str] = None,
    flows: Optional[Mapping[str, int]] = None,
    raw_fallbacks: Optional[Mapping[str, int]] = None,
) -> Dict[str, Any]:
    """Assemble a complete T-FR-P2 capability JSON document."""
    backend: Dict[str, Any] = {
        "id": backend_id,
        "driver": driver,
        "version": version,
        "firmware": firmware,
        "state": backend_state,
    }
    if degraded_reason:
        backend["degraded_reason"] = degraded_reason
    # FDO counts flows and fallbacks per backend, not per port.
    if flows is not None:
        backend["flows"] = {k: int(flows.get(k, 0)) for k in ("active", "max")}
    if raw_fallbacks is not None:
        backend["fallback_reasons"] = map_fdo_fallback_reasons(raw_fallbacks)
    return {
        "schema_version": SCHEMA_VERSION,
        "board_id": board_id,
        "backend": backend,
        "ports": [dict(p) for p in ports],
    }


def validate_capability_document(doc: Mapping[str, Any]) -> List[str]:
    """Validate a capability document against T-FR-P2 schema v1.

    Returns a list of error strings (empty list on PASS).
    """
    errors: List[str] = []
    if doc.get("schema_version") != SCHEMA_VERSION:
        errors.append(f"schema_version must be {SCHEMA_VERSION}, got {doc.get('schema_version')!r}")
    if not isinstance(doc.get("board_id"), str) or not doc["board_id"]:
        errors.append("board_id must be a non-empty string")

    backend = doc.get("backend")
    if not isinstance(backend, Mapping):
        errors.append("backend must be an object")
    else:
        if backend.get("id") not in VALID_BACKENDS:
            errors.append(f"backend.id {backend.get('id')!r} not in {VALID_BACKENDS}")
        b_state = backend.get("state")
        if b_state not in VALID_STATES:
            errors.append(f"backend.state {b_state!r} not in {VALID_STATES}")
        if b_state == "degraded" and not backend.get("degraded_reason"):
            errors.append("backend.state=='degraded' requires non-empty degraded_reason")
        for req in ("driver", "version", "firmware"):
            if not isinstance(backend.get(req), str):
                errors.append(f"backend.{req} must be a string")
        for opt, keys in (("flows", ("active", "max")), ("fallback_reasons", VALID_FALLBACK_REASONS)):
            for ck, val in (backend.get(opt) or {}).items():
                if ck not in keys:
                    errors.append(f"backend.{opt} has unknown key {ck!r}")
                if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                    errors.append(f"backend.{opt}.{ck} must be a non-negative int, got {val!r}")

    ports = doc.get("ports")
    if not isinstance(ports, list):
        errors.append("ports must be a list")
        return errors

    seen_ifnames = set()
    for idx, port in enumerate(ports):
        pfx = f"ports[{idx}]"
        if not isinstance(port, Mapping):
            errors.append(f"{pfx} must be an object")
            continue
        ifname = port.get("ifname")
        if not isinstance(ifname, str) or not ifname:
            errors.append(f"{pfx}.ifname must be a non-empty string")
        elif ifname in seen_ifnames:
            errors.append(f"duplicate port ifname {ifname!r} (violates single-owner invariant)")
        else:
            seen_ifnames.add(ifname)

        owner = port.get("owner")
        if owner not in VALID_BACKENDS:
            errors.append(f"{pfx}.owner {owner!r} not in {VALID_BACKENDS}")
        p_state = port.get("state")
        if p_state not in VALID_STATES:
            errors.append(f"{pfx}.state {p_state!r} not in {VALID_STATES}")
        if p_state == "degraded" and not port.get("degraded_reason"):
            errors.append(f"{pfx}: state=='degraded' requires non-empty degraded_reason")

        mtu = port.get("max_offload_mtu")
        if not isinstance(mtu, int) or mtu < 1280:
            errors.append(f"{pfx}.max_offload_mtu must be an int >= 1280, got {mtu!r}")

        fams = port.get("families")
        if not isinstance(fams, list) or any(f not in ("ipv4", "ipv6") for f in fams):
            errors.append(f"{pfx}.families must contain only 'ipv4'/'ipv6'")

        feats = port.get("features")
        if not isinstance(feats, Mapping):
            errors.append(f"{pfx}.features must be an object")
        else:
            for fk, fv in feats.items():
                if fk not in CANONICAL_FEATURES:
                    errors.append(f"{pfx}.features has unknown feature {fk!r}")
                if fv not in VALID_STATES:
                    errors.append(f"{pfx}.features.{fk} has invalid state {fv!r}")
            for req_f in CANONICAL_FEATURES:
                if req_f not in feats:
                    errors.append(f"{pfx}.features missing canonical feature {req_f!r}")

        ctrs = port.get("counters")
        if not isinstance(ctrs, Mapping):
            errors.append(f"{pfx}.counters must be an object")
        else:
            for ck in REQUIRED_COUNTER_KEYS:
                val = ctrs.get(ck)
                if not isinstance(val, int) or isinstance(val, bool) or val < 0:
                    errors.append(f"{pfx}.counters.{ck} must be a non-negative int, got {val!r}")

        fbs = port.get("fallback_reasons")
        if not isinstance(fbs, Mapping):
            errors.append(f"{pfx}.fallback_reasons must be an object")
        else:
            for rk, rv in fbs.items():
                if rk not in VALID_FALLBACK_REASONS:
                    errors.append(f"{pfx}.fallback_reasons has unknown reason {rk!r}")
                if not isinstance(rv, int) or isinstance(rv, bool) or rv < 0:
                    errors.append(f"{pfx}.fallback_reasons.{rk} must be a non-negative int")

    return errors


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--validate", type=Path, help="Validate a JSON capability document")
    args = parser.parse_args(argv)
    if args.validate:
        doc = json.loads(args.validate.read_text(encoding="utf-8"))
        errs = validate_capability_document(doc)
        if errs:
            for err in errs:
                print(f"ERROR: {err}", file=sys.stderr)
            return 1
        print(f"OK: {args.validate} conforms to T-FR-P2 capability schema v{SCHEMA_VERSION}")
        return 0
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
