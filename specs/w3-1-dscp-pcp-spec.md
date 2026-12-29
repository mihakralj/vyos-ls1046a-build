# W3-1 (`G12` / `#21`): DSCP→PCP Offload Contract & Pre-Silicon Gate

**Status: Owner map, MURAM write/readback/replay, flow gating and `fdo.ko` owner-port check implemented (F-354), default off; cold-boot board proof (§3.5) pending.**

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

### 3.4 Change to F-350 and fdo.ko (implemented by F-354)

- `fman_pcd_fe_flow_add` keeps returning `-EOPNOTSUPP` for `dscp_pcp_map` unless all of the following hold, and otherwise fails closed: the FE internal-buffer block is live; a DSCP→PCP owner port is registered on this FMan; the flow's physical egress port is that owner; and the shadow has been written and read back equal.
- A new owner API in `fman_pcd.c` (`set`/`clear` of an 8-byte map for one port) replaces the "allocator": set refuses a second owner (`-EBUSY`), validates each entry `<= 7` (`-EINVAL`), writes the shadow, writes the 8 MURAM bytes, reads them back with `ioread8` and compares (`-EIO` and shadow cleared on mismatch). Clear and port teardown zero the bytes, clear the owner, and must first remove or downgrade every live flow with bit 30 (flows keep a stale enable otherwise).
- `fdo.ko`'s current check (`fdo_vlan_port_dscp_pcp_homogeneous`) is necessary but not sufficient: it compares sibling VLAN `egress-qos-map` tables on one physical port, while the hardware table is FMan-wide and indexed by DSCP group. It must additionally require that the flow's egress port is the FMan owner and that the operator-supplied DSCP→PCP map is constant within each group of 8.
- Defaults stay off: `fdo.dscp_pcp_offload=0`, and no owner is registered at boot, so every `dscp_pcp_map` flow keeps failing closed until an operator registers an owner and the board proof below passes.

Implementation (`bin/kernel-fixups/F_354.py`, `fdo_flow_offload.c`):

- `struct fman_pcd` holds `fe_pcp_map[8]`, `fe_pcp_owner` (hw port id, 0 = none), `fe_pcp_usable` and `fe_pcp_verified`. `fman_pcd_ehash_int_buf_get()` replays the shadow right after F-328's DSCP→FQID replay; `fman_pcd_ehash_int_buf_put()` clears `fe_pcp_verified` when the block is freed.
- Writes are eight `iowrite8` stores to `fe_int_buf_off + 0x8000 + 0..7` followed by eight `ioread8` compares; `+0x08` onward is never written. Unowned or unusable maps publish zeros.
- `fman_pcd_dscp_pcp_map_set(fm, port, map, n)` accepts `n = 8` (one PCP per DSCP group) or `n = 64` (per DSCP). A 64-entry map that is not constant within each group of 8 registers the owner as unusable: the bytes stay zero and `fman_pcd_dscp_pcp_port_state()` returns `-EOPNOTSUPP` so `fdo.ko` keeps that port's VLAN-push flows in software. A second owner gets `-EBUSY`; a same-owner update to an unusable map is refused with `-EBUSY` while any record with bit 30 is installed. On `-EIO` with no bit-30 records the shadow and owner are cleared.
- `fman_pcd_dscp_pcp_map_clear(fm, port)` returns `-ENOENT` for a non-owner and `-EBUSY` while any live or quarantined record carries bit 30 (tracked per flow), then zeroes the shadow and MURAM bytes. The owner registration is operator configuration and survives port disarm and table destroy, like F-328's shadow; it is replayed on the next internal-buffer init.
- `fman_pcd_fe_flow_add()` admits `dscp_pcp_map` only for a single-tag PUSH flow whose `action->dscp_pcp_port` equals the owner, with the internal buffer live, the map usable and the readback verified. 2-tag (QinQ) pushes with bit 30 stay refused until §3.5 step 5 settles which tag the microcode rewrites.
- `fdo.ko`, with `dscp_pcp_offload=1` and a VLAN push: resolves the egress physical port's BMI id, queries `fman_pcd_dscp_pcp_port_state()`, and sets bit 30 plus `dscp_pcp_port` only for the owner (still requiring sibling `egress-qos-map` homogeneity). A non-owner port offloads without bit 30, exactly as with the gate off; an unusable owner map or a non-homogeneous owner port falls back with `unsupported_feature`.
- Operator interface: debugfs `/sys/kernel/debug/fman_pcd/<fman-id>/fe_pcp_map`, write `set <port> <8 or 64 PCPs>` or `clear <port>`; reading it, or `fe_ehash`, prints the owner, flags, shadow and the live `dscp_vlanpcp` and following 8 SEC bytes.

### 3.5 Cold-board proof sequence (device A, cold boot, operator-run)

1. Cold boot; record `int_buf ... off=` from `/sys/kernel/debug/fman_pcd/<fman-id>/fe_ehash` and the 8 map bytes at `off + 0x8000` (the `pcp_map` lines of `fe_ehash` or `fe_pcp_map` print them and the following 8 SEC-counter bytes). Expect the map all zero and keep the SEC bytes as a baseline.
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
- Resolved inconsistency: `fman_pcd_ehash_encode_node()` placed `global_mem_offset` in bits `[11:0]` and `hash_mask_bits` in `[15:12]` of its template word 2 (and omitted the word 0 miss type), while the live root AD and the vendor little-endian bitfield order place `hash_mask_bits` in `[3:0]` and `global_mem_offset` in `[15:4]`. The template is only printed by debugfs `fe_ehash` and is never written to hardware, so no flow was affected; F-354 makes it emit the board-proven root AD layout (host check against the live eth4 dump `b2400000 f7080000 04c1080f`).

### 3.7 Decisions (approved)

1. **Source of the 8-entry map:** an explicit operator map per FMan (owner port plus 8 PCPs, or 64 per-DSCP PCPs folded by group) through debugfs `fe_pcp_map` and the exported `fman_pcd_dscp_pcp_map_set()`; VyOS CLI wiring comes later. The map is not derived from `egress-qos-map`, because that silently disagrees with the software path whenever the operator's DSCP→priority rule is not the class selector.
2. **Owner semantics:** the vendor model, a single owner port per FMan; other ports never set bit 30 and a second owner registration gets `-EBUSY`.
3. **Group-of-8 granularity:** a map that is not constant within a DSCP group of 8 is not approximated; flows on the owner port fail closed to software (`unsupported_feature`).
4. **Default:** off (`fdo.dscp_pcp_offload=0`, no owner registered).
