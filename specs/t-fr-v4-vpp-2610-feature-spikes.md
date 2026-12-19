# T-FR-V4: VPP 26.10 New Feature Spike Memos

Evaluated by source inspection of FDio VPP `stable/2610` (`69027bb0929940ae153b3267b9c5c195c0c5a543`, `/mnt/builds/ask2-review/vpp2610/vpp-stable-2610/src/plugins/`; ASK2 in this historical record = FDO). No board tests have been run yet; all decisions below are source-based gates ahead of `T-FR-V3`.

---

## 1. `soft-rss` (`src/plugins/soft-rss/`)

- **What it does:** Software Toeplitz RSS classifier and worker-thread handoff node (`soft_rss.h`, `node.c`). Includes an explicit ARM64 NEON indirection table path (`#if defined(__aarch64__) uint8x16x4_t reta_neon;`) and up to 4 custom match rules per IPv4/IPv6.
- **Relevance to LS1046A (P6 multi-worker limit):** DPAA1 `af_xdp` zero-copy currently binds a single RX queue per port (P6), leaving extra VPP worker cores idle on single-port ingress. `soft-rss` lets one RX thread fan frames out across 2–3 worker cores by L3/L4 Toeplitz hash with NEON acceleration.
- **Cost / risk:** Cross-core frame handoff (`vlib_buffer_enqueue_to_thread`) adds L2 cache-line bouncing on Cortex-A72; on 4 cores (1 main + 3 workers, or 1 main + 1 RX + 2 workers), net throughput gain must beat single-worker direct processing under multi-flow load.
- **Decision:** **GO (benchmark after `T-FR-V3` passes).** Keep disabled by default in `startup.conf.j2`; run an A/B throughput + CPU measurement on device B (1 worker vs `soft-rss` across 2–3 workers) before deciding whether to expose it in VyOS VPP config.

---

## 2. `sfdp_services` (`src/plugins/sfdp_services/`)

- **What it does:** Stateful Flow Data Plane (SFDP) service graph framework (`acl`, `base`, `dot1q`, `geneve`, `reass`, `snort`) replacing ad-hoc per-plugin session tables with a unified flow-table pipeline.
- **Relevance to VyOS Frontier:** VyOS currently configures VPP NAT44/DET44, ACLs, and Suricata (kernel-side) through legacy VPP plugins (`nat44_ei_plugin.so`, `det44_plugin.so`, `acl_plugin.so`). Upstream `vyos-1x` has no CLI or API integration for SFDP yet.
- **Decision:** **NO-GO for now.** Do not enable `sfdp_services` in `startup.conf.j2`; revisit only if upstream VyOS adopts SFDP for VPP firewall/NAT/IPS.

---

## 3. `npol` (`src/plugins/npol/`)

- **What it does:** Network Policy engine (`npol.rst`) providing IP sets and directional RX/TX allow/deny/log rules (designed primarily for Calico/VPP Kubernetes network policies).
- **Relevance to VyOS Frontier:** Overlaps with VPP's existing `acl_plugin.so`, which VyOS `vpp_acl` already drives. No `vyos-1x` consumer exists, and enabling unused policy plugins adds binary/memory footprint.
- **Decision:** **NO-GO.** Keep disabled in `startup.conf.j2`.

---

## 4. `ip6_dad_autoremove` (`src/plugins/ip6_dad_autoremove/`)

- **What it does:** Small production plugin (`FEATURE.yaml`) that automatically removes an IPv6 address from a VPP interface when Duplicate Address Detection (DAD) detects a conflict (enabled automatically whenever loaded).
- **Relevance to VyOS Frontier:** VyOS VPP uses `linux-cp` (`linux_cp_plugin.so` + `linux_nl_plugin.so`), where the Linux kernel owns interface addresses, DAD state, and netlink synchronization. Having VPP independently delete an IPv6 address out from under `linux-cp` / VyOS config risks config-vs-datapath desynchronization unless `linux-nl` propagates the removal cleanly.
- **Decision:** **NO-GO by default.** Keep disabled in `startup.conf.j2` (since `default { disable }` already excludes it); revisit only if an LCP IPv6 DAD conflict test shows the Linux kernel's own DAD handling on the LCP tap is insufficient.
