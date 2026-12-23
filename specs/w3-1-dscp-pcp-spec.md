# W3-1 (`G12` / `#21`): DSCP→PCP Offload Contract & Pre-Silicon Gate

**Status: Host compiler, conflict-resolution model, and wire-test vectors implemented; silicon MURAM map write gated on cold-boot wire-PCP capture.**

## 1. Silicon Mechanism & Linux Ownership

- **Linux owner:** VLAN netdev `egress-qos-map` (`vlan_dev_priv(dev)->egress_priority_map`) combined with DSCP→`skb->priority` classification (`tc skbedit` / nft `meta priority`). Never use CDX-style port-global CLI state.
- **Microcode opcode:** `INSERT_VLAN_HDR` (`0x42`) control word bit 30 (`0x40000000`) enables a lookup in an 8-entry, FMan-global MURAM map indexed by `DSCP >> 3` (3-bit PCP per entry), located through the eHash node's global-memory offset (§3; vendor source, index expression not yet silicon-verified).
- **Per-port homogeneity invariant (fail-closed):** `fdo.ko` may set bit 30 **only** when every active VLAN netdev on that physical egress port maps DSCP→PCP identically. This is necessary but not sufficient: the map is shared by every port on the FMan, so §3.3 adds a single-owner-port rule. If two VLANs on the same physical port define conflicting `egress-qos-map` tables, flows on the conflicting VLAN MUST clear bit 30 and fall back to software (`fallback_reason: unsupported_feature`).
- **Scope exclusions:** Untagged egress (802.1p priority-tagged VID 0) is out of scope unless a VLAN netdev explicitly requests VID 0.

## 2. Pre-Silicon Cold-Boot Gate (device A)

Before enabling bit 30 writes in `fdo.ko` / `fman_pcd.c`:
1. Capture wire PCP bits on tagged egress (`eth4.20`) for EF (DSCP `46` → PCP `5`), AF41 (`34` → `4`), AF31 (`26` → `3`), AF21 (`18` → `2`), and BE (`0` → `0`).
2. Verify on a stacked (2-tag) egress frame whether bit 30 updates the outer S-tag PCP, inner C-tag PCP, or both.
3. Confirm single-tag `num_hdrs=1` records with no DSCP→PCP map remain byte-identical (bit 30 == 0).

## 3. Addendum: DSCP→PCP Table Placement, Ownership, and Enable Path

This addendum records the source and manual cross-check run before any MURAM write path for bit 30. It replaces the earlier "64-entry per-port MURAM table allocator" premise (and the matching rows in `plans/FDO-MASTER-PLAN.md` and `specs/wave3-new-classes-design.md`): the microcode 210.10.1 `INSERT_VLAN_HDR` (`0x42`) lookup does not use a per-port, per-record, or 64-entry table, and no new allocator is required.

### 3.1 Table format

- **Structure:** vendor `en_dscp_vlanpcp_map_cfg` (`sdk_fman/inc/Peripherals/fm_ehash.h`): `uint8_t dscp_vlanpcp[MAX_VLAN_PCP + 1]` with `MAX_VLAN_PCP = 7`, packed. That is **8 entries, 1 byte each, 8 bytes total**.
- **Index:** the header comment states that the 64 DSCP values are divided into 8 groups (`0-7`, `8-15`, …) and each group maps to one PCP, so the entry is selected by `DSCP >> 3` (the IP precedence / class-selector bits, equal to `TOS >> 5`). The CDX setter `set_dscp_vlan_pcp_map_cfg(dscp, vlan_pcp)` bounds its index with `ARRAY_SIZE(dscp_vlanpcp) == 8`, consistent with a group index.
- **Entry value:** a PCP `0..7` in the low 3 bits of each byte; the setter writes each byte with `WRITE_UINT8`, so there is no endianness question.
- **Consequence for Linux:** a Linux DSCP→priority→`egress-qos-map` composition that gives different PCPs to two DSCPs in the same group of 8 (for example AF41 `34` and EF `46` are in different groups, but AF41 `34` and CS4 `32` share group 4) cannot be represented. Such a mapping must fail closed to software.
- **Not to be confused with HMCD `0x0B`:** the DPAA RM §5.12.10.8 VLAN Priority Update Command Descriptor (`VPriHdrRepMode = 001`) uses a 32-byte, 64 × 4-bit `IP_DSCP_to_VPri_Table` pointed to by its own 24-bit `IntHdrRepPtr`. That is a true 64-entry per-descriptor table, but it belongs to the standard HMCT chain on the CC path, not to the eHash FE opcode set FDO emits. Its existence is the likely source of the "64-entry" premise.

### 3.2 Location and how the microcode finds it

The map is the first member of the FMan-global `en_exthash_global_mem` block (`dscp_vlanpcp_map` at `+0x00`, then `en_SEC_failure_stats` from `+0x08`, which the microcode updates read-modify-write). The microcode locates that block through the eHash node, not through the `0x42` record:

- `en_exthash_node` word 2 carries `int_buf_pool_addr:16` (MURAM offset `>> 8`) and `global_mem_offset:12` (`>> 8`). The vendor writes `global_mem_offset = EN_INTERNAL_BUFF_POOL_SIZE >> 8 = 0x80`, placing the block at `int_buf_pool + 0x8000`.
- In this kernel, `fman_pcd_ehash_int_buf_get()` already reserves `FMAN_EHASH_INT_BUF_TOTAL = (256 * 128) + 256` bytes (pool plus `FMAN_EHASH_GLOBAL_MEM_SIZE = 256`), 256-byte aligned, from the 64 KiB PCD MURAM reservation, and zeroes it with `memset_io`. The live root AD written by `fman_pcd_fe_enter_write_vendor_node()` sets word 2 to `(fe_int_buf_off >> 8) << 16 | 0x80 << 4 | hash_mask_bits`, so the DSCP→PCP map is at MURAM offset `fe_int_buf_off + 0x8000 + 0x00` today, zero-filled (every group maps to PCP 0).
- The `0x42` control word only carries the enable: `dscp_vlanpcp_map_enable:1` at bit 30 (`0x40000000`), next to `num_hdrs:6` and `statptr:24`. There is no table pointer in the record.

```mermaid
flowchart LR
    REC["eHash flow record<br/>0x42 ctrl word<br/>bit 30 = 1"] -->|enable only| UC["Microcode 210.10.1<br/>INSERT_VLAN_HDR"]
    NODE["Root AD / en_exthash_node word 2<br/>int_buf_pool_addr, global_mem_offset = 0x80"] --> UC
    UC -->|"fe_int_buf_off + 0x8000 + (DSCP >> 3)"| MAP["en_exthash_global_mem<br/>+0x00..0x07 dscp_vlanpcp[8]<br/>+0x08.. SEC failure stats (ucode RMW)"]
    MAP --> PCP["PCP written into inserted tag"]
```

### 3.3 Allocator, ownership, and lifetime

- **No allocation.** The 8 bytes already exist inside the refcounted FE internal-buffer block. A per-port `fman_muram_alloc`/`gen_pool` table would be unreachable: nothing in the `0x42` record or the eHash node can point the microcode at it. MURAM budget is unchanged.
- **Scope is per FMan, not per port.** Every flow record with bit 30 set, on every egress port of that FMan, reads the same 8 bytes. The vendor control plane (`control_tx.c`, `gDscpVlanPcpMapCtx.portid`) therefore allowed exactly one owner port at a time, refused enable on a second port until the first disabled, reset the map to zero on both enable and disable, and set bit 30 only on flows whose egress port equals the owner (`cdx_get_tx_dscp_vlanpcp_map_enable(portid)`).
- **Lifetime is the FE internal-buffer block.** The block is freed by `fman_pcd_ehash_int_buf_put()` when the last eHash table is destroyed and re-zeroed on the next `fman_pcd_ehash_int_buf_get()`. The map must therefore be kept as a software shadow in `struct fman_pcd` and replayed on every `int_buf_get`, exactly as F-328 replays `fe_dscp_map[]` for the DSCP→FQID table.
- **Write discipline:** write only bytes `+0x00..+0x07` with byte stores; never touch `+0x08` onward (SEC failure counters owned by the microcode); serialize under `pcd->fe_lock`, the lock that already guards `fe_int_buf_*`.

### 3.4 Required change to F-350 and fdo.ko (not implemented)

- `fman_pcd_fe_flow_add` keeps returning `-EOPNOTSUPP` for `dscp_pcp_map` unless all of the following hold, and otherwise fails closed: the FE internal-buffer block is live; a DSCP→PCP owner port is registered on this FMan; the flow's physical egress port is that owner; and the shadow has been written and read back equal.
- A new owner API in `fman_pcd.c` (`set`/`clear` of an 8-byte map for one port) replaces the "allocator": set refuses a second owner (`-EBUSY`), validates each entry `<= 7` (`-EINVAL`), writes the shadow, writes the 8 MURAM bytes, reads them back with `ioread8` and compares (`-EIO` and shadow cleared on mismatch). Clear and port teardown zero the bytes, clear the owner, and must first remove or downgrade every live flow with bit 30 (flows keep a stale enable otherwise).
- `fdo.ko`'s current check (`fdo_vlan_port_dscp_pcp_homogeneous`) is necessary but not sufficient: it compares sibling VLAN `egress-qos-map` tables on one physical port, while the hardware table is FMan-wide and indexed by DSCP group. It must additionally require that the flow's egress port is the FMan owner and that the operator-supplied DSCP→PCP map is constant within each group of 8.
- Defaults stay off: `fdo.dscp_pcp_offload=0`, and F-350 stays fail-closed until operator approval of §3.6 and the board proof below.

### 3.5 Cold-board proof sequence (device A, cold boot, operator-run)

1. Cold boot; record `int_buf ... off=` from `/sys/kernel/debug/fman_pcd/<fman-id>/fe_ehash` and the 8 map bytes at `off + 0x8000` (a read-only `fe_ehash` line printing them and the following 8 SEC-counter bytes is part of the implementation; no such dump exists today). Expect the map all zero and keep the SEC bytes as a baseline.
2. With `dscp_pcp_offload=0`, offload one tagged flow on `eth4.20` and confirm the record's `0x42` control word has bit 30 clear and is byte-identical to the pre-change record.
3. Register the owner map for `eth4` with distinct groups (for example group 5 → 5, group 4 → 4, group 3 → 3, group 2 → 2, group 0 → 0, others → 1); read back the 8 bytes and confirm the SEC counter bytes are unchanged.
4. Enable `dscp_pcp_offload=1`, offload one flow per class (EF `46`, AF41 `34`, AF31 `26`, AF21 `18`, BE `0`) a few packets each, and capture wire PCP on the generator. Also send CS4 `32` to prove the group-of-8 index (expected PCP equal to AF41's group).
5. Repeat on a stacked `vif-s`/`vif-c` egress (if `qinq_offload=1` is approved) to settle which tag bit 30 rewrites.
6. Attempt owner registration on a second port; expect `-EBUSY` and no MURAM change. Clear the owner; confirm the bytes return to zero and flows with bit 30 were removed or fell back.
7. Destroy and re-create the eHash table (int-buf refcount to 0 and back); confirm the shadow is replayed and read back.

### 3.6 Evidence

- Vendor SDK `sdk/linux/drivers/net/ethernet/freescale/sdk_fman/inc/Peripherals/fm_ehash.h` (we-are-mono/ASK checkout): `struct en_ehash_insert_vlan_hdr` bit 30 `dscp_vlanpcp_map_enable`; `en_dscp_vlanpcp_map_cfg` (8 bytes, DSCP groups of 8); `en_exthash_global_mem`; `en_exthash_node` word 2 `global_mem_offset`/`int_buf_pool_addr`; `EN_INTERNAL_BUFF_POOL_SIZE (256*128)`.
- Vendor SDK `fm_pcd.c` (allocates pool plus global data in one 256-aligned MURAM block) and `fm_ehash.c` (`global_mem_offset = EN_INTERNAL_BUFF_POOL_SIZE >> 8`; `en_global_muram_mem = pIntMuramPtr + EN_INTERNAL_BUFF_POOL_SIZE`).
- we-are-mono/ASK history before commit `86508a8e` (`cdx: remove the FCI control plane`): `cdx/cdx_ehash.c` `set_dscp_vlan_pcp_map_cfg`/`reset_dscp_vlan_pcp_map_cfg`; `cdx/control_tx.c` single-owner `gDscpVlanPcpMapCtx.portid`. Before `c7d077c4`: `patches/kernel/010-ask-fman-dpaa-ehash.patch` `ExternalHashSetDscpVlanpcpMapCfg` writes 8 bytes at `en_global_muram_mem->dscp_vlanpcp_map`.
- This kernel: `drivers/net/ethernet/freescale/fman/fman_pcd.c` `FMAN_EHASH_GLOBAL_MEM_SIZE`, `fman_pcd_ehash_int_buf_get/put`, `fman_pcd_fe_enter_write_vendor_node` (word 2 `0x80 << 4`), `fman_pcd_ehash_encode_node`.
- LS1046A DPAA RM §5.12.10.8 and §5.12.10.8.1 (pp. 1047-1048): HMCD `0x0B` and the 32-byte `IP_DSCP_to_VPri_Table`, outer-most tag only; a separate mechanism.
- Vendor VLAN record oracle (qdrant, routed VLAN on the vendor board): `0x42` control word `0x01048670`, bit 30 clear; no live vendor capture of bit 30 exists.
- Not verified: the microcode's actual index expression and which tag it rewrites in a 2-tag insert; both are source-comment or untested claims until step 4 and step 5 of §3.5 pass on silicon.
- Inconsistency to resolve separately: `fman_pcd_ehash_encode_node()` places `global_mem_offset` in bits `[11:0]` and `hash_mask_bits` in `[15:12]` of the DDR template, while the live root AD and the vendor little-endian bitfield order place `hash_mask_bits` in `[3:0]` and `global_mem_offset` in `[15:4]`. Both encode offset `0x80`; only the live root AD layout is board-exercised.

### 3.7 Open decisions

1. **Source of the 8-entry map.** Linux has no kernel object for DSCP→PCP: `egress-qos-map` maps `skb->priority`, and DSCP→priority lives in tc or nft rules that `fdo.ko` cannot read. Options: (a) an explicit operator map per FMan (module parameter or debugfs, owner port plus 8 PCPs), with VyOS CLI wiring later; (b) derive it from `egress-qos-map` assuming priority equals DSCP class selector. Recommendation: (a), because (b) silently disagrees with the software path whenever the operator's DSCP→priority rule is not the class selector.
2. **Owner semantics.** Options: (a) vendor single owner port per FMan; (b) allow several ports when their maps are byte-identical. Recommendation: (a) first; (b) adds refcounting with no proven user.
3. **Group-of-8 granularity.** Linux can express per-DSCP PCPs the hardware cannot. Recommendation: fail closed to software (`unsupported_feature`) for any flow on the owner port when the configured map is not constant within a group, rather than approximating.
