# Wave 3 (W3-1..W3-5): Silicon Cross-Check and Pre-Implementation Design

Status: **Design & qdrant gate complete; `fdo.ko` edits deferred until W1-6 settles.**

All silicon claims below were cross-checked against qdrant (`2026-10-31` FMan microcode/engine usage audit, `2026-10-08` F-259 50-byte key acceptance, `2026-10-15`/`2026-10-20` F-266 PEN-cycle + `$nia` soft-parser findings), `arch/fman-microcode-210-programming-reference.md`, `specs/fman-keygen-flow-key-spec.md`, and `plans/FDO-VENDOR-PARITY.md` (P0-7).

## Shared silicon invariants (binding for all Wave 3 classes)

- **No microcode edits:** Every Wave 3 class uses existing microcode 210.10.1 opcodes and/or the 1984 B soft-parser code RAM.
- **Soft-parser load rule (`FMPR_RPIMAC` @ `0x01AC7844`):** Never write parser code RAM while `PEN=1`. Always execute `PEN 1→0` → wait `PSTAT=0` → load code/data → `PEN 0→1` (`F-266`). Soft-parser punt/redirect programs MUST write `$nia` (RA bytes 93–95, `095F`), not `$hpnia` alone.
- **50-byte routed key (`F-259`):** Current production key is `[46 B dual-lane | VLAN1 TCI (gec[6]=0x81FF0500) | PPPoE SID (gec[7]=0x81FF0802)]`. Single-tag records MUST remain byte-identical when new classes are added.
- **Cold-boot verification:** Every Wave 3 bring-up runs one variable at a time on a cold-booted device A (`eth3`/`eth4`, never `eth0`).

---

## W3-1: G12 DSCP→PCP

- **Parity scope:** Beyond `mono-1.7.2` (removed in `mono-1.7.2`); legacy CDX 5.03.1 evidence only (`control_tx.c` `DSCP_VLANPCP_MAP_CFG`, `cdx_ehash.c:279` `ExternalHashSetDscpVlanpcpMapCfg`, `create_vlan_ins_hm()` bit 30 on `INSERT_VLAN_HDR` `0x42`).
- **Linux owner:** VLAN netdev `egress-qos-map` (`vlan_dev_priv(dev)->egress_priority_map`) + DSCP-to-`skb->priority` (`tc skbedit` / nft `meta priority`), **not** CDX port-global state.
- **Silicon mechanism:**
  - `INSERT_VLAN_HDR` (`0x42`) supports a DSCP-to-PCP lookup bit (bit 30) referencing an 8-entry, FMan-global MURAM map indexed by `DSCP >> 3` (`specs/w3-1-dscp-pcp-spec.md` §3).
  - `fdo.ko` may enable bit 30 only when all active VLANs on that physical egress port share an identical DSCP→PCP mapping; if two VLANs on the same physical port define conflicting `egress-qos-map` tables, flows on the conflicting VLAN must fall back to software (`fallback_reason: unsupported_feature`).
  - Untagged egress (802.1p priority-tagged VID=0) is explicitly out of scope unless a VLAN netdev requests VID 0.
- **Status:** implemented default-off as an operator-owned map with a single owner port per FMan (`F-354`, spec §3.4, §3.7).
- **Board gate:** capture wire PCP bits per DSCP class (EF/AF/BE) on tagged egress and verify which tag bit 30 updates on a stacked frame before enabling it on a production image; QinQ with bit 30 stays refused until then.

---

## W3-2: G12 QinQ / 802.1ad

- **Parity scope:** `mono-1.7.2` supports up to two stacked 802.1Q tags; 802.1ad (`0x88A8` S-tag) is beyond `mono-1.7.2` parity.
- **Linux owner:** VyOS `vif-s` (`802.1ad` or `802.1Q` outer) + `vif-c` (`802.1Q` inner) stacked VLAN netdevs; later, VLAN-aware bridge (`br0`) for QinQ bridging.
- **Silicon mechanism:**
  - **Key:** Current `F-259` 50-byte key extracts only `VLAN1` TCI (`gec[6]=0x81FF0500`). Distinguishing stacked ingress requires extracting both outer (`VLAN1`) and inner (`VLAN2`) TCIs (or a dedicated QinQ GEC slot), while verifying FMan hard-parser `FMPR_PxCTPID` recognizes `0x88A8` as `VLAN1` (TPID1) on the ingress port.
  - **Actions:** `STRIP_FIRST_VLAN_HDR` (`0x18`, unused today) + `STRIP_VLAN_HDR` (`0x12`) for double-pop; `INSERT_VLAN_HDR` (`0x42`) already accepts a multi-header count with explicit per-tag TPID (`0x88A8`/`0x8100`) and TCI (`cdx_ehash.c:1772-1793`).
  - **Alignment / A050385:** Pushing/popping 8 bytes (`±8 B`) stays 8-byte aligned (unlike single-tag `±4 B`), avoiding the F-308 `vlan-port` misalignment penalty; single-to-double (`±4 B`) inherits the existing adaptive margin.
  - **PPPoE over QinQ:** Explicitly refused (stays in software), matching vendor `pppoe.md:267`.
- **Verification order:** Routed 802.1Q-in-802.1Q first, then 802.1ad-in-802.1Q, then QinQ bridging; assert single-tag records remain byte-identical.

---

## W3-3: G11 6in4 and 4in6 Tunnels (Soft-Parser Arena)

- **Parity scope:** In-scope G11 parity (`mono-1.7.2` `docs/flowtable/tunnels.md`, `cdx_ehash.c:2866-2925`).
- **Linux owner:** `sit` (6in4, IPv4 protocol `41` / `0x29`) and `ip6_tnl` (`ipip6` / 4in6, IPv6 next header `4`) via `ndo_fill_forward_path` (and on Linux 7.4+, `struct flow_offload_tunnel` in `nf_flow_table.h`).
- **Silicon mechanism:**
  - **Soft-parser arena (`T-M6-SP1`/`SP2`):** Reserve a contiguous, owned layout in the 1984 B parser code RAM (loaded via the proven `F-266` PEN-cycle loader) housing:
    1. Existing TCP SYN/FIN/RST punt (`0x40`..`0x60`),
    2. IPv4 protocol `0x29` (6in4) soft-parser hook advancing parse offset into the inner IPv6 header (mirroring `cdx_sp.xml`),
    3. IPv6 next-header `0x04` (4in6) hook advancing into the inner IPv4 header.
  - **Encap / Decap opcodes:**
    - Encap: `INSERT_L3_HDR` (`0x44`) with pre-built outer IPv4/IPv6 header template. **Known microcode 210.10.1 limit:** `0x44` does not dynamically copy outer DF from inner packets; flows requiring dynamic outer DF or unsupported IPv4 options/IPv6 extension headers fall back to software.
    - Decap: `REMOVE_FIRST_IP_HDR` (`0x19`) followed by standard inner TTL/hop-limit decrement (`0x21`/`0x29`) and L2 rewrite (`0x41`).
  - **Revocation:** Tunnel endpoint route/neighbour change or `sit`/`ip6tnl` netdev down triggers `fdo_flow_offload` flush of all flows referencing that tunnel netdev.
- **Verification order:** One tunnel type at a time — 6in4 (`sit`) first, then 4in6 (`ip6_tnl`). Wire-capture encap/decap bytes, TTL/hop-limit, MTU/oversize fallback, and neighbour-change revocation.

---

## W3-4: PPPoE-Session Bridging & PPPoE Relay

- **PPPoE-session bridging:** Blocked on `W2-3` (cold-boot de-risk gate for short non-IP bridge frames, EtherTypes `0x8863`/`0x8864`). Linux owner is bridge FDB (`fdo_bridge.c`); no new FE opcodes required once non-IP bridge frames pass `W2-3` without FE hit-path freeze.
- **PPPoE relay (`REPLACE_PPPOE_HDR` `0x45`):**
  - `mono-1.7.2` deleted PPPoE relay as dead code (`pppoe.md:450-452`).
  - Legacy CDX 5.03.1 used a `cdx_sp.xml` hook redirecting non-LCP PPPoE frames via `ccbase + 0x30` to `PPPOE_RELAY_TABLE`.
  - **Linux owner gap:** VyOS / mainline Linux has no in-kernel PPPoE session-to-session relay owner (only userspace `pppoe-relay`). Without a kernel/VyOS owner to drive session creation, keepalive/PADT teardown, and invalidation, **PPPoE relay closes as an evidenced no-go** unless a kernel owner is introduced first.

---

## W3-5: G6 Multicast (`REPLICATE_PKT` `0x02`)

- **Parity scope:** In-scope G6 parity (`mono-1.7.2` `cdx_ehash.c:559-573`, `dpa_control_mc.c:899-911`).
- **Linux owner:** Kernel `ipmr`/`ip6mr` (MFC) for routed multicast; bridge MDB (`switchdev` `SWITCHDEV_OBJ_ID_HOST_MDB` / `SWITCHDEV_OBJ_ID_PORT_MDB`) for bridged multicast.
- **Silicon mechanism:**
  - **Bounded replication group, never N unicast records:** Use microcode opcode `0x02` (`REPLICATE_PKT`) with a root multicast ehash entry pointing to a linked listener chain (each listener carries its own egress MAC/VLAN/TTL rewrite and TX FQID).
  - **Hard bounds:** Cap listeners per group (e.g., `FDO_MC_MAX_LISTENERS = 16`, matching `dpa_control_mc.c` bounded pool) and total multicast groups; exhaustion cleanly falls back to software (`fallback_reason: table_full`).
  - **Tables:** Distinct 3-tuple `(S, G, ingress_if)` / `(*, G, ingress_if)` lookup entries separate from the 5-tuple unicast table, with explicit copy-to-CPU listener when local host membership exists.
  - **Lifecycle:** Listener join/leave updates the chain atomically with `FMFP_EXTC` INV0 SYNC before freeing retired listener nodes; port-down / link-down immediately removes affected listeners and tears down empty groups.
- **Verification order:** IPv4 routed MFC first, then IPv6 routed MFC, then bridge MDB; verify exact wire copy count (zero duplicates), join/leave churn, port-down teardown, and group-exhaustion fallback.
