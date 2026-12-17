# T-FR-K7: Upstream Linux 7.x Feature Spike Memos

Evaluated against the `trixie` Linux `7.4-rc6` source tree (`/mnt/builds/lsf-work/linux-rt`) and LS1046A DPAA1/FMan/CAAM hardware constraints. No dataplane code is changed by these spikes.

---

## Spike 1: Upstream `nf_flowtable` Tunnel Descriptors (`struct flow_offload_tunnel`)

- **Source check (`include/net/netfilter/nf_flow_table.h:110-156, 237-240`):** Linux 7.4-rc6 carries `struct flow_offload_tunnel` (`src_v4`/`dst_v4` or `src_v6`/`dst_v6`, `inner_proto`, `encap_proto`) with `tun_num` / `num_tuns` (up to 2) directly in `struct flow_offload_tuple` and `struct flow_offload_tuple_rhash`.
- **Assessment against ASK2 tunnel gaps (G11 / W3-3):**
  - Eliminates the need for out-of-tree `ndo_fill_forward_path` hacks to recover outer 6in4 (`sit`) / 4in6 (`ip6_tnl`) endpoints inside `ask_flow_offload.c`.
  - Requires `ask.ko` to inspect `tun_num` explicitly: currently `ask.ko` must reject `tun_num > 0` until W3-3 (`INSERT_L3_HDR` `0x44` / `REMOVE_FIRST_IP_HDR` `0x19` + soft-parser arena) is implemented, so tunnelled flows never silently program a plain L3 record.
- **Decision:** **GO (as the Linux 7.x admission interface for W3-3).** Keep `tun_num > 0` rejected in `ask.ko` today; build W3-3 (`sit`/`ip6_tnl`) directly on `struct flow_offload_tunnel` on `trixie` once W1-6 settles.

---

## Spike 2: `XFRM_MSG_MIGRATE_STATE` (Linux 7.2+ / strongSwan 6.x)

- **Source check (`include/uapi/linux/xfrm.h:231`, `net/xfrm/xfrm_user.c:3183, 3589, 3839`):** Linux 7.4-rc6 implements `XFRM_MSG_MIGRATE_STATE` (`xfrm_do_migrate_state`), allowing per-SA endpoint/address migration (MOBIKE / NAT-T roaming) without tearing down and recreating the entire XFRM policy/SA pair.
- **Assessment against ASK2 IPsec offload (`xfrmdev_ops` + CAAM):**
  - `xfrm_state_migrate()` updates outer addresses on an existing `xfrm_state` in place or clones it; a hardware-offloaded SA (`x->xso`) has its outer IP/NAT-T header baked into the CAAM shared descriptor and FMan ehash record.
  - Unless `dpaa_xfrm` / `ask.ko` intercepts migration (or refuses offload on migrating SAs so they fall back cleanly to software until rekey), an in-place address update would leave stale outer IPs in hardware.
- **Decision:** **CONDITIONAL GO (exercise in `T-FR-N2` on 7.4 after W1-6).** Verify `CONFIG_XFRM_MIGRATE=y` on `trixie`, test strongSwan 6.2.0 MOBIKE migration over software CAAM first, and require explicit SA-rebind or offload-withdrawal handling before enabling migration on hardware-offloaded IPsec SAs.

---

## Spike 3: AF_XDP Busy-Poll (`SO_PREFER_BUSY_POLL`) on DPAA1

- **Source check (VPP 26.10 `af_xdp` plugin + DPAA1 `dpaa_eth.c`):** Linux 7.x and VPP 26.10 support `SO_PREFER_BUSY_POLL` to drive NAPI directly from the socket syscall context.
- **Assessment against DPAA1 NAPI behavior:**
  - The DPAA1 driver (`dpaa_eth`) processes QMan DQRR completions through per-CPU QMan software portals (`qman_portal`), **not** a per-queue `napi_struct` bound to an XSK queue (`napi_id` is not linked to individual XSK queues).
  - Enabling `SO_PREFER_BUSY_POLL` therefore has no queue NAPI to poll and only adds extra `recvmsg`/`sendto` syscall overhead on every burst.
- **Decision:** **NO-GO on DPAA1.** Keep AF_XDP busy-poll disabled by default on LS1046A (matches `T-FR-V3` source review). Re-evaluate only on candidate boards with per-queue NAPI (e.g., Intel E810 under `T-FR-P3`).

---

## Spike 4: VPP 26.10 `soft-rss` vs P6 Single-Queue Limit

- **Cross-reference:** Detailed source analysis in `specs/t-fr-v4-vpp-2610-feature-spikes.md`.
- **Decision:** **GO for a bounded P6 experiment on VPP 26.10** (after `T-FR-V3` board gates pass), because `soft-rss` uses ARM64 NEON (`uint8x16x4_t reta_neon`) Toeplitz handoff to distribute frames across VPP worker cores without requiring multi-queue hardware XSK support on DPAA1.
