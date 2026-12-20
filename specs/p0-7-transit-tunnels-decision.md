# P0-7: Scope Decision Memo — Transit ESP, GRE, IPIP, and 6in4 Forwarding

## Question

`plans/FDO-VENDOR-PARITY.md` ("Vendor release capability map", P0-7) notes that `mono-1.7.2` offloads **untranslated transit ESP (IPv4/IPv6), GRE, IPIP, and 6in4 over IPv4** in 3-tuple ehash tables `(src_ip, dst_ip, ip_proto)` shared with multicast (`docs/flowtable/transit.md`), and `fdo.ko` admits TCP and UDP only (`fdo_flow_offload.c:2252`). `mono-1.7.4` still ships it, so `plans/FDO-MASTER-PLAN.md` §2.1 tracks it as parity row `W3-6` (P7), held by this decision.

Should FDO (formerly ASK2) add hardware offload for transit ESP, GRE, IPIP, and 6in4 forwarding?

## Technical assessment

1. **Kernel `nf_flowtable` admission gap:** Upstream Linux `nf_flowtable` only offloads TCP and UDP flows (`IPPROTO_TCP`, `IPPROTO_UDP`); it does not create `flow_offload` entries for IP protocols `50` (ESP), `47` (GRE), `4` (IPIP), or `41` (6in4). Offloading transit ESP/GRE/IPIP/6in4 would therefore require an out-of-tree conntrack/netfilter hook outside `nf_flowtable`, plus separate lifetime, aging, and firewall-revocation plumbing.
2. **3-tuple key collision & NAT hazard:** Keying on `(src_ip, dst_ip, ip_proto)` without SPI (ESP) or Call-ID/Key (GRE) cannot distinguish multiple peers behind the same gateway or NATed ESP/GRE sessions; `mono-1.7.2` itself restricts transit offload to untranslated traffic only.
3. **Separate 3-tuple ehash table cost:** FDO's production per-port ehash table is a 50-byte dual-lane 5-tuple+VLAN+PPPoE key (`F-259`). Adding a 3-tuple key requires either a second CC/ehash table per port (consuming MURAM arena and KeyGen scheme/group budget) or a soft-parser/LCV split.
4. **Terminated vs transit priority:**
   - **Terminated IPsec ESP** (`xfrmdev_ops` + CAAM) is already in Wave 1 (`W1-1`..`W1-6`).
   - **Terminated 6in4 / 4in6** (`sit` / `ip6_tnl` via `ndo_fill_forward_path`) is already scoped in Wave 3 (`W3-3`, G11).
   - **Software forwarding headroom on LS1046A:** Unencrypted transit ESP/GRE/IPIP/6in4 packets pass through standard L3 forwarding on 4× Cortex-A72 without crypto work (~2–4 Gbit/s in software, or line-rate via VPP AF_XDP on ports owned by VPP).

## Decision: **DEFER / NO-GO for FDO v1**

- **Decision:** Keep transit ESP, GRE, IPIP, and 6in4 on the Linux kernel software path (`fallback_reason: unsupported_feature`). Do **not** add an out-of-tree non-`nf_flowtable` hook or a 3-tuple transit table in FDO.
- **Re-open trigger:** Revisit only if either (a) upstream Linux `nf_flowtable` adds first-class non-TCP/UDP flow offload, or (b) Wave 3 (`W3-5` multicast) already provisions and qualifies a 3-tuple ehash table on silicon and an operator workload demonstrates a concrete transit-tunnel bottleneck that software forwarding cannot carry.
