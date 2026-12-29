# T-FR-P2: Backend-Neutral Dataplane Capability and Fallback Schema

## Goal

Define a single platform-independent capability, state, counter, and fallback contract shared by VyOS CLI operational commands, VyView (read-only GUI), and CI/qualification tooling across all Frontier dataplane backends:

- **LS1046A FDO (`fdo-dpaa1`, formerly ASK2)** — reference out-of-tree backend (`fdo.ko` + FMan PCD/FE-VM + WGFP + CAAM)
- **Upstream `nf_flowtable` HW offload** (e.g., MediaTek MT7988A PPE, switchdev NICs)
- **VPP AF_XDP / DPDK (`vpp-afxdp`, `vpp-dpdk`)** — userspace dataplane
- **Linux kernel software path (`kernel-sw`)** — universal fallback

FDO behavior does not change; `fdo.ko` and `fdo-check` map onto this schema without altering dataplane code.

## Ownership boundaries

1. **One dataplane owner per physical port at any instant** (enforced by `plans/DUAL-DATAPLANE.md`): a port is owned by either `kernel-sw`, a hardware offload backend (`fdo-dpaa1`, `mtk-ppe`, etc.), or `vpp-*`, never two simultaneously.
2. **Linux kernel networking tables remain the source of truth** for routing (FIB), neighbours (ARP/ND), conntrack, firewall policy, bridge FDB/MDB, VLAN/PPPoE/tunnel netdevs, and XFRM SAs. Hardware backends are derived caches that must withdraw on kernel state change.
3. **Fail-closed fallback**: any packet class, encapsulation, MTU, or resource limit not supported by the active backend must stay on or return cleanly to `kernel-sw` with a machine-readable `fallback_reason`. Silent drops are defects, never valid fallbacks.

## Capability & status JSON schema (v1)

```json
{
  "schema_version": 1,
  "board_id": "ls1046a",
  "backend": {
    "id": "fdo-dpaa1",
    "driver": "fdo",
    "version": "2.1.0",
    "firmware": "fman-ucode-210.10.1",
    "state": "active"
  },
  "ports": [
    {
      "ifname": "eth3",
      "driver": "fsl_dpa",
      "owner": "fdo-dpaa1",
      "state": "active",
      "max_offload_mtu": 9000,
      "families": ["ipv4", "ipv6"],
      "features": {
        "routed_unicast": "active",
        "nat44": "active",
        "nat66": "active",
        "vlan_8021q": "active",
        "vlan_qinq": "unsupported",
        "pppoe": "active",
        "bridge_l2": "active",
        "ipsec_esp": "active",
        "wireguard_fp": "idle",
        "qos_ceetm": "idle",
        "multicast": "unsupported",
        "tunnels_6in4_4in6": "unsupported"
      },
      "counters": {
        "hw_flows_active": 124,
        "hw_flows_max": 262144,
        "hw_packets": 98234120,
        "hw_bytes": 141234567890,
        "sw_fallback_packets": 412,
        "insert_errors": 0,
        "delete_errors": 0
      },
      "fallback_reasons": {
        "control_plane_punt": 310,
        "packet_gate_warmup": 98,
        "unsupported_feature": 4
      }
    }
  ]
}
```

`backend` may also carry two optional objects for counters that a backend keeps globally rather than per port: `flows` (`active`, `max`) and `fallback_reasons` (the canonical reason keys below). `fdo-dpaa1` reports both there; its per-port `hw_flows_*` and fallback counters stay zero.

## Enumerated states and fallback reasons

### Feature / port states

| State | Meaning |
|---|---|
| `active` | Supported by hardware, configured/engaged, and currently accelerating traffic |
| `idle` | Supported by hardware and available, but not engaged or no matching flows/config |
| `degraded` | Engaged, but operating with reduced capacity or a tripped guard (must emit a `degraded_reason`) |
| `unsupported` | Not implemented or not present on this silicon/backend; traffic stays in `kernel-sw` |
| `blocked` | Disabled due to mutual exclusion (e.g., VPP owns port, Suricata IPS active, or NetFlow/sFlow bypass guard) |

### Canonical fallback reasons

| Reason key | Meaning |
|---|---|
| `control_plane_punt` | TCP SYN/FIN/RST, ICMP/ND/ARP, PPPoE LCP, IKE/NAT-T, or router-local traffic punted to kernel |
| `packet_gate_warmup` | Flow below minimum packet threshold (`ct packets < N`) prior to offload admission |
| `unsupported_feature` | Encapsulation, protocol, or header combination unsupported by backend (e.g., QinQ, IPv4 options, unsupported tunnel) |
| `mtu_or_frag` | Frame exceeds backend MTU/fragmentation contract (e.g., DF-set oversize needing ICMP PTB, or VPP AF_XDP >1766 B) |
| `table_full` | Hardware flow table, MURAM arena, or SA slot budget exhausted |
| `policy_bypass` | Explicitly excluded by user/system policy (conntrack untracked, Suricata IPS, per-family offload off) |
| `backend_fault` | Hardware or driver fault fenced the port into software-only mode (requires operator recovery) |

## Adapter mapping for existing and candidate backends

| Backend | Primary source | Capability producer |
|---|---|---|
| `fdo-dpaa1` | `fdo` genl (`dump-flows`, `get-info`), `/sys/kernel/debug/fman_pcd/`, `ethtool -S` | `fdo-check` / VyOS op-mode adapter |
| `vpp-afxdp` / `vpp-dpdk` | VyOS `vpp settings interface` config and `vpp.service` liveness; VPP API (`show hardware-interfaces`, `show runtime`, `show buffers`) for future counters | `vpp-check --capability-json` (VPP-owned ports, zero counters today) |
| `mtk-ppe` / `switchdev` | `nft list flowtables`, `tc -s`, `devlink`, `/sys/kernel/debug/ppe0/` | Generic `nf_flowtable` adapter |
| `kernel-sw` | `ip -s link`, `/proc/net/nf_conntrack` | Base Linux adapter (all offload features report `unsupported`) |

## `show system acceleration` composition

The VyOS op-mode command `show system acceleration [capabilities|json]` builds one document from fixed, root-owned probes; callers cannot select probe paths or input files.

1. Base document: `fdo-check --capability-json`. When the probe is not installed, a `kernel-sw` document with no ports is reported. A probe that is installed but fails, or emits a document that fails validation, makes the command exit 1 (fail closed).
2. CAAM adapter: `caam-check --capability-json` reports `{"available", "job_rings", "caam_algorithms"}`. When `available` is false, `ipsec_esp` becomes `unsupported` on every `fdo-dpaa1` and `kernel-sw` port. A true value never promotes a feature.
3. VPP adapter: `vpp-check --capability-json` emits a validated `vpp-afxdp` document. Each VPP port replaces the base port with the same `ifname`, preserving the single-owner invariant.

Both adapters fail soft. An absent probe is skipped silently. A probe that fails, times out, or emits an invalid document is skipped with `warning: <CAAM|VPP> adapter skipped: <reason>` on stderr, and stdout still carries the valid base document. All probes run with working directory `/` and with `python3 -I`, so neither the caller's directory nor `PYTHONPATH` can inject modules into the root-run probes. The vyos-1x smoketest `test_op-mode_show_system_acceleration.py` checks the installed composition on the image.
