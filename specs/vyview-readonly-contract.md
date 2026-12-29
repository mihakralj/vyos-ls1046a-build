# T-FR-U1 / U3: VyView Read-Only Architecture, Threat Model & Data Contract

## 1. Architectural Boundary

VyView (`github.com/hw-offload/vyview`) is the integrated, **read-only** operational telemetry GUI for VyOS Frontier. Configuration, image installation, reboot, reset, and save remain exclusively in the VyOS CLI and authenticated configuration API.

Binding invariants (`plans/FDO-MASTER-PLAN.md` §2.1, §4.10 Workstream U):

1. **Read-only by construction:** VyView registers zero HTTP `POST`/`PUT`/`PATCH`/`DELETE` routes that mutate router configuration, system images, power state, or kernel offload state.
2. **Allowlist-only op-mode access:** Every VyOS operational query passes through the same read-only verb allowlist enforced by the MCP server (`_READ_ONLY_OP_VERBS = {'show', 'monitor', 'ping', 'traceroute'}` in `data/vyos-1x-files/src/services/api/mcp/tools.py`). Mutating verbs (`set`, `delete`, `commit`, `save`, `reboot`, `poweroff`, `add`, `reset`, `configure`, `install`) are rejected unconditionally.
3. **No second control plane:** VyView never writes to FDO generic netlink (`fdo` genl), `nft`, `tc`, `ip xfrm`, or debugfs. Production debugfs (`/sys/kernel/debug/fman_pcd/`) is never used as a control or required production data surface.
4. **Capability honesty:** Every panel distinguishes `active`, `idle`, `degraded`, `unsupported`, and `blocked` states using the T-FR-P2 JSON schema (`specs/frontier-backend-capability-schema.md`), and never infers hardware hits from configuration alone.

## 2. Threat Model & Secret Redaction

| Threat | Mitigation |
|---|---|
| Privilege escalation / unintended mutation via GUI | No mutating endpoints compiled into the router; op-mode calls restricted to `_READ_ONLY_OP_VERBS`; process runs unprivileged where possible |
| Secret leakage (IPsec PSKs, WireGuard private keys, password hashes, API keys, RADIUS secrets) | Reuse `strip_mcp_secrets()` (`data/vyos-1x-files/src/services/api/mcp/redaction.py`), which subtracts known-public material (SSH public keys, X.509 certs, CRLs) from VyOS `strip_config`'s secret list and **fails closed** to full redaction on any internal mismatch |
| Hardware-key exposure in offload diagnostics | FDO genl (`fdo.yaml`) and `frontier_capability.py` never export AES/HMAC/WireGuard key bytes |
| Stale or misleading counters | Every panel displays snapshot timestamp and backend poll lag (e.g., FDO YNL ~2.3 s silicon poll cadence) and flags stale snapshots visually |

## 3. Authoritative Data-Source Map

| Frontier Panel (`T-FR-U2`) | Read-Only Source | Notes |
|---|---|---|
| Per-port dataplane & capabilities | `frontier_capability.py` v1 JSON (`fdo` genl `get-info`/`dump-flows`, VPP API, `ip -s link`) | Distinguishes `fdo-dpaa1`, `vpp-afxdp`, `kernel-sw`, `blocked`, and `unsupported` |
| Hardware-hit & fallback counters | `fdo` genl `get-info` / `dump-flows` mapped to canonical P2 `fallback_reasons` | Never uses netdev-TX proxy counters |
| Routing & BGP/OSPF state | FRR `vtysh -c "show ... json"` / VyOS `show ip route` | Read-only op-mode only |
| IPsec SA, rekey & offload status | `swanctl --list-sas` + `ip -s xfrm state` (keys stripped) + `fdo` IPsec stats | Zero raw key material |
| WireGuard & WGFP status | `wg show` (private keys omitted) + WGFP counters | Shows PSK configured boolean, never PSK value |
| QoS CEETM drops & shaping | `tc -s qdisc` / `tc -s class` | Read-only stats |
| Unified drops, offload fallbacks, CAAM faults, SFP DOM (`T-FR-X5`) | `frontier-telemetry --format json` (schema `frontier-telemetry/v1`, `specs/frontier-drop-telemetry.md`) | Per-source `available`/`unavailable`/`error`; offloaded CEETM drops appear only in netdev `tx_fifo_errors`, not qdisc software stats; `ethtool -S` is never run (dpaa stats read clears counters); QMan/BMI per-cause drops come from the passive `dpaa` source (`/sys/class/net/<if>/dpaa_counters`, F-353) and are `unavailable` on kernels without it |
| Platform health, versions & PQ status | `.release-manifest.json` (`crypto_inventory`, kernel/package versions), `fdo-check`, thermal/fan sysfs | Read-only |

## 4. T-FR-U3 Per-Feature Acceptance Checklist

Every new Frontier dataplane feature (including Wave 3 `W3-1`–`W3-5`) must satisfy before closure:

1. Feature key is present in `frontier_capability.py` (`CANONICAL_FEATURES`) and reports `active`, `idle`, `degraded`, `blocked`, or `unsupported` honestly.
2. Any new fallback cause maps to one of the 7 canonical `VALID_FALLBACK_REASONS` keys.
3. No secret material appears in the serialized JSON or panel payload.
4. Host test validates the serialized payload with `frontier_capability.validate_capability_document()`.
