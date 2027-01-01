# W3-5 (`G6` / `#25`): Multicast Offload (`REPLICATE_PKT` `0x02`) Specification

**Status: Bounded replication-group model, IPv4/IPv6 multicast MAC derivation, port-down pruning, and `table_full` exhaustion host tests landed; IPv4 routed replication works on silicon; fixes for three defects found there await a board test (A11).**

## 1. Architecture & Hard Bounds

- **Kernel owners:** `ipmr`/`ip6mr` (routed MFC) and bridge switchdev MDB (`SWITCHDEV_OBJ_ID_HOST_MDB` / `SWITCHDEV_OBJ_ID_PORT_MDB`).
- **Bounded replication group, never N unicast records:** Uses microcode opcode `0x02` (`REPLICATE_PKT`) with a root multicast ehash entry pointing to a bounded linked listener chain (`FDO_MC_MAX_LISTENERS = 8` per group, `FDO_MC_MAX_GROUPS = 256`; exhaustion falls back cleanly to software with `fallback_reason: table_full`).
- **Tables & MACs:** Group roots live in the port's existing ROUTED (routed) or L2_DA (bridged) table; there is no separate 3-tuple multicast table (D1). Egress multicast MACs are derived deterministically (`01:00:5e:...` for IPv4, `33:33:...` for IPv6).
- **Local membership:** A group with a host member stays in software (`refused-host`, D3).
- **Lifecycle:** Listener join/leave updates the chain atomically with `FMFP_EXTC` INV0 SYNC before freeing retired listener nodes; port-down immediately prunes affected listeners and tears down empty groups with zero duplicates.

## Addendum: resolved design

This addendum resolves the items that blocked the hardware half of W3-5: the
replicate table and chain layout, ownership and lifetime, the `REPLICATE_PKT`
encoding, delivery to local CPU members, and safe chain retirement. It also
defines how IGMP/MLD snooping and routed membership map onto chains. Facts are
taken from the vendor ASK `cdx` source and the FDO kernel tree. None of them is
yet proven on FDO silicon; the board proofs at the end are the acceptance gate.
§1 states the approved decisions (A9).

The held control-plane prototype (default off, `fdo.mc_offload=0`) defines the
group model, refusal reasons and port-down parking. It left the hardware table
undefined; this addendum is that definition.

### A1. There is no MURAM replicate table

`REPLICATE_PKT` (`0x02`) is an opcode inside an external-hash record, not a
MURAM structure. In the vendor stack both the group root and every member are
DDR records taken from the external-hash table's record allocator
(`ExternalHashTableAllocEntry()`, DMA-coherent DDR). FDO has the same
allocator: `fman_pcd` gives each ehash table a `dma_pool` of 512-byte,
512-aligned blocks (record of up to 320 B plus a 16 B FE context). Chains
therefore consume DDR only and add nothing to the 64 KiB PCD MURAM gen_pool,
whose measured use is about 52.9 KB.

The hardware Frame Replicator (RM §5.12.20, `fman_pcd_replic.c`, used for the
OP2 bridge flood in `arch/fman-pcd.md` §6) is the other mechanism. It keeps its
group descriptor and member ADs in MURAM, needs Host Command CC modification to
change members at runtime, and cannot share a port with IP fragmentation. The
FDO Host Command path implements only the global SYNC opcode, so runtime
membership changes are not possible there. The Frame Replicator is not used for
W3-5.

MURAM is touched only if a dedicated multicast table is created (see A2 and
decision D1): each new EXT_HASH FE costs 28 B from the FE pool (100 slots of
28 B), plus a KeyGen scheme and its CC binding.

### A2. Where the root record lives

The FDO port model is one match-all KeyGen scheme and one ehash table per
engaged port (`FMAN_PCD_FE_PROFILE_ROUTED`, 46-byte dual-lane 5-tuple, or
`FMAN_PCD_FE_PROFILE_L2_DA`, 16-byte DA+SA+TCI+EtherType). KGSE_MV binds one
port per scheme, and the scheme-clone path that would split traffic across two
tables per port is the proven dual-v6 wedge. The vendor uses separate
multicast tables (`cdx_multicast4_cc` key 10 B, `cdx_multicast6_cc` 34 B,
bridged 22 B and 46 B), reached through dedicated distributions.

Recommended (decision D1): install the root in the port's existing table.

- Routed: the root is keyed by the ingress 5-tuple of an observed multicast
  stream (S, G, protocol, ports) in the ROUTED table. A multicast stream has a
  fixed 5-tuple per source, so this is one root per (S,G) stream in practice.
  IGMP, MLD and PIM control frames never share a UDP 5-tuple and keep reaching
  the CPU through the miss path.
- Bridged: the root is keyed by (DA = group MAC, SA = source host, TCI,
  EtherType) in the L2_DA table.

This needs no new FE descriptor, no KeyGen scheme and no MURAM write. The cost
is that roots are learned from traffic, like vendor (S,G) entries, rather than
pre-installed from (*,G) state, and the group's member chain is shared by every
root that maps to the same group.

```mermaid
flowchart LR
    RX[Ingress port RX] --> KG[Port KG scheme]
    KG --> EH[Port ehash table]
    EH -->|hit| ROOT[Root record in DDR<br/>key, root opcodes,<br/>REPLICATE_PKT param]
    EH -->|miss| CPU[Kernel: ipmr, ip6mr, bridge]
    ROOT -->|first_member 48-bit DDR address| M1[Member 1<br/>keyless DDR record]
    M1 -->|next_entry| M2[Member 2]
    M2 -->|next_entry| MN[Member N, N at most 8]
    MN -->|next_entry = 0| END[End of chain]
    M1 --> TX1[Egress port A TX FQ]
    M2 --> TX2[Egress port B TX FQ]
    MN --> TXN[Egress port N TX FQ]
```

### A3. Record encoding

All fields are big-endian. Source: vendor `fm_ehash.h` and `cdx_ehash.c`. The
FDO unicast builder in `fman_pcd.c` already emits the same header.

Record header (8 bytes):

- `flags` (16 bits at +0): bit 15 invalid, bit 13 timestamp, bit 12 stats,
  bits [10:6] opcode-list offset divided by 4, bits [5:0] parameter offset
  divided by 4.
- `next_entry_hi` (16 bits at +2) and `next_entry_lo` (32 bits at +4): a 48-bit
  DDR address. In a bucket record the walker does not follow it on a key
  mismatch. In a member record it is the link to the next member.
- The key starts at +8.

Root record: header, key padded to 4 bytes, an opcode list of up to 16 bytes
(MAX_OPCODES), then parameters in opcode order. The opcode list is:

1. `PREEMPTIVE_CHECKS` (`0x05`) when the vendor emits it.
2. `STRIP_ETH_HDR` (`0x11`), and `STRIP_ALL_VLAN_HDRS` (`0x12`) for tagged
   ingress (routed only).
3. `UPDATE_TTL` (`0x21`) or `UPDATE_HOPLIMIT` (`0x29`), so every routed copy
   is decremented once at the root.
4. `REPLICATE_PKT` (`0x02`), which is always the last opcode.

The `REPLICATE_PKT` parameter is 8 bytes:

| Offset | Field | Meaning |
|---|---|---|
| +0 | `rsvd` (16 bits) | zero |
| +2 | `first_member_flow_addr_hi` (16 bits) | address bits 47:32 |
| +4 | `first_member_flow_addr_lo` (32 bits) | address bits 31:0 |

The vendor host-side pointer that follows this parameter is not read by the
microcode, and FDO keeps it in host memory instead. Because the microcode
fetches the address as one 64-bit field and the CPU republishes it with one
64-bit store (A6), the builder must place this parameter at an 8-byte-aligned
record offset by padding the preceding parameters. The 4-byte offset
granularity in `flags` allows that.

Member record: header with `next_entry` linking to the next member (0 ends the
chain), no key, opcode list at +8, then parameters. Members are never inserted
into a bucket. The opcode list is:

1. Optional `UPDATE_TTL` / `UPDATE_HOPLIMIT`, only for a routed copy taken from
   a bridged root.
2. `INSERT_VLAN_HDR` (`0x42`) for a tagged egress.
3. `INSERT_L2_HDR` (`0x41`): for routed copies, the group MAC derived from G as
   destination and the egress interface MAC as source; for bridged copies, the
   original DA/SA.
4. `ENQUEUE_PKT` (`0x01`) to the egress port's no-confirm TX FQ, with the same
   parameter block (MTU, header expansion, BPID, FQID, statistics) as unicast.

A discarding group is a single member that enqueues to the discard FQ. Members
for the same egress port with the same framing are refused (vendor returns
`-EOPNOTSUPP`). The chain is bounded at 8 members, the vendor
`CDX_MC_MAX_LISTENERS`, matching the prototype's `FDO_MC_MAX_LISTENERS = 8`.

Admission refuses:

- any member whose MTU is below the ingress MTU, because the replicate path
  has no fragmenter and IPv6 has no punt;
- link-local groups (224.0.0.0/24, IPv6 scope 2 or below);
- streams with TTL or hop limit of 1 or less, which the parser punts anyway;
- bridges with br_netfilter or nft bridge rules on the path.

The ingress MAC must also accept the group MAC (F-325 allmulti or an explicit
filter, vendor `cdx_mcast_subscribe_ingress_mac`).

### A4. Ownership and lifetime

`fdo.ko` owns groups, members and roots. `fman_pcd` owns the table and its
`dma_pool`. The FDO-side work this needs:

- `fman_pcd` exports keyless member allocation and free from the ingress
  table's `rec_pool`, and a root insert that takes the first-member address.
  These are new APIs, not MURAM writes.
- Every member of a chain comes from the ingress table that owns the root. A
  group seen on two ingress ports gets one chain per port, so tearing down a
  port never frees memory that another port's walker can still reach.
- Locking reuses the existing order: rtnl, then the multicast mutator mutex,
  then the `fdo_hw` lock, then the FMan `fe_lock`.

Lifetime rules:

- **Egress port down or unregister:** park that port's members (prototype
  behaviour) and republish each affected chain without them (A6). An empty
  chain deletes its root.
- **Ingress port disengage or unregister:** close multicast admission, delete
  every root on the port, run one INV0 SYNC, free all chains, then allow the
  existing FE disengage to destroy the table. `dma_pool_destroy` must never
  run with live member blocks.
- **Netdev retained after a failed unregister:** member records hold no TX FQ
  slot user, so each unregister rebroadcast retries the root deletes and keeps
  the netdev until none is left.
- **Policy revocation (`FLUSH_FLOWS`):** with admission fenced, delete every
  root and forget every learnt verdict. A failed delete reports `UNRESOLVED`
  and keeps the fence. No stream is learnt or installed while it is closed.
  Known limit: a packet parked in NFQUEUE before the revocation and accepted
  after it resumes past the earlier hooks, so it can still teach its stream
  under the old verdict. Do not combine `mc_offload=1` with a forward-hook
  queue rule for multicast.
- **Module unload:** the same flush for every port before the existing table
  teardown. Unload fails closed if a SYNC times out; the retained records stay
  quarantined and are never freed.
- **`fdo.mc_offload` set to 0:** the same per-port flush, and admission stays
  closed.

### A5. Local CPU members

The vendor refuses offload whenever the host is a member: `RTCF_LOCAL` for
routed groups; for bridged groups, `SWITCHDEV_OBJ_ID_HOST_MDB`, snooping off
or no querier. Such groups stay in software. A naive CPU copy sent back to the
ingress RX FQ would be forwarded again by ipmr or the bridge, producing
duplicate frames on the wire.

On kernel 6.18 only part of the duplicate suppression exists:

- IPv4 `ipmr_forward_offloaded()` honours `skb->offload_l3_fwd_mark`, but only
  when the vif devices share a parent id. dpaa/fman implement no
  `ndo_get_port_parent_id`.
- `ip6mr` has no offload-mark check at all.
- The bridge honours `skb->offload_fwd_mark` only on ports registered with
  `switchdev_bridge_port_offload()`, which FDO does not do.

Phase 1 (recommended) therefore refuses host membership with reason
`refused-host`, the same as the vendor. This supersedes the
prototype's `FDO_MC_GF_HOST` member. Phase 2 (decision D3) is
an FDO-owned host FQ as the last member. Its consumer would deliver the frame
locally, marked so the kernel does not forward it again. That needs a port
parent id, bridge port offload and an ip6mr kernel change.

### A6. Membership change and retirement

The key never leaves the table while the group lives, so there are no misses
during a change. The sequence follows the vendor `cdx_mc_group_replace()`
together with the FDO F-269/F-271 barrier semantics:

```mermaid
sequenceDiagram
    participant CP as fdo.ko mutator
    participant DDR as DDR records
    participant FE as FMan FE walker
    CP->>DDR: build new member chain beside the old one
    CP->>CP: dma_wmb()
    CP->>DDR: one 64-bit store of the root first_member address
    Note over FE: frames already in the walker may still read old members
    CP->>FE: FMFP_EXTC INV0 SYNC, up to 3 tries of 100 ms
    alt SYNC completes
        CP->>DDR: free old members and drain the quarantine
    else SYNC times out
        CP->>CP: quarantine old members, poison INV0, count ehash_sync_timeouts
    end
```

- A new chain that was never published is freed on any build failure.
- A new root is fully written, followed by `dma_wmb()`, before its bucket
  head is published. That is the existing unicast insert order.
- Root delete uses the existing F-269 path: unlink, SYNC, then free the root
  and its whole chain. On `-ETIMEDOUT` the root and chain are kept.
- One mutator runs at a time under the multicast mutex. A chain is never
  edited in place.

The quiescence argument: SYNC stalls until preceding FMan tasks complete (RM
§5.7.2). INV0 is the RM's mechanism for live AD changes (RM §5.12.14.1). A frame
that read the old first-member address before the store finishes its walk
before SYNC returns, so no task holds an old member after SYNC. This rests on
the RM and the FDO microcode reference (§5.3.4), not on a silicon trace of a
replicate walk; proof P5 below closes it.

### A7. Membership input

**Routed.** ipmr and ip6mr MFC entries in the default table only (other
tables are refused with `mrt_table`). Both PIM daemons and igmp-proxy program
the kernel MFC, so FDO is daemon-agnostic. An (S,G) entry gives (iif, oif set
filtered by per-vif TTL threshold). A (*,G) entry is a template: a root is
installed only when a stream from a concrete S is seen on the iif, and it uses
the (*,G) oif set. MFC add, change or delete and vif changes republish the
chain (A6). The FDO hardware counters feed `mfc_un.res.pkt/bytes` and
`lastuse` so that PIM (S,G) keepalive and expiry keep working.

**Bridged.** Bridge MDB port entries (`SWITCHDEV_OBJ_ID_PORT_MDB`) give the
member ports per (bridge, VID, group). FDO keeps listening to MDB events
without claiming switchdev, so MDB replay does not happen and the prototype's
`join_lossy` rebuild applies. A bridged group is offloaded only when:

- `multicast_snooping` is on and a querier is active (otherwise the bridge
  floods and software keeps the group);
- no host MDB entry exists;
- no other group on the same VID maps to the same group MAC. IPv4 maps 32
  groups onto each MAC, and the L2_DA key cannot tell them apart.

IGMP reports and MLD messages from a source host to its own group MAC would
match a bridged root keyed only by DA and SA. They would be replicated instead
of reaching snooping. The vendor avoids this with S, G and protocol in its
bridged key. Under the L2_DA key option (D1) the root's `PREEMPTIVE_CHECKS`
must punt IP-option and ICMPv6 frames, or the bridged half waits for the
vendor-style key. This is open item D2.

### A8. Evidence

- qdrant gate: `REPLICATE_PKT`, `multicast replicate MURAM`, `W3-5`,
  `MURAM allocator ownership`, ehash INV0 SYNC retirement and quiescence, and
  two qdrant-docs queries on the FMan Frame Replicator. `REPLICATE_PKT` has
  since been observed on silicon (A11). It does record the walker fact that
  a bucket record's next pointer is not followed on mismatch, the F-269/F-271
  SYNC timeout and quarantine semantics, the MURAM use of about 52.9 KB, and
  the missing IPv6 fragmenter punt (F-262).
- Vendor we-are-mono/ASK:
  - `sdk_fman/inc/Peripherals/fm_ehash.h`: opcodes, `en_ehash_replicate_param`
    and record header bits.
  - `cdx/cdx_ehash.c`: root insert with `wmb()` before add, member builder,
    and replicate parameter.
  - `cdx/dpa_control_mc.c`: chain publish, replace, HC sync and quarantine.
  - `dpa_control_mc.h` and `cdx_mcast_backend.h`: the 8-member bound.
  - `config/pcd/cdx_pcd.xml`: multicast tables and distributions.
  - `docs/flowtable/multicast*.md`: host refusal and eligibility.
- FDO kernel tree:
  - `fman_pcd.c`: per-table `rec_pool` (512 B DDR blocks), unicast record
    builder (same header and opcode values), `fman_pcd_ehash_sync()` (INV0
    plus optional HC SYNC), and the single-table-per-port note.
  - `fman_pcd_hc.c`: Host Command implements only SYNC.
  - `include/linux/fsl/fman_pcd.h`: the ROUTED and L2_DA profiles.
- Kernel 6.18: `net/ipv4/ipmr.c` `ipmr_forward_offloaded()`, `net/ipv6/ip6mr.c`
  (no mark check), and `net/bridge/br_switchdev.c` (hwdom mark).
- `arch/fman-microcode-210-programming-reference.md`: EXT_HASH FE (28 B), FE
  pool, §5.3.4 INV0 barrier. It has no `REPLICATE_PKT` entry.
- The fman-emulator docs do not model `REPLICATE_PKT`, so they provide no
  evidence either way.

### A9. Decisions (approved)

The recommended option of each decision is approved and implemented. No
option that writes MURAM or programs a KeyGen scheme was taken.

- **D1. Root table.** Recommended: reuse the port's existing ROUTED or L2_DA
  table, which needs no MURAM. The alternative is a distinct 3-tuple
  multicast table per family and mode. That alternative costs an EXT_HASH FE
  (28 B MURAM) per table, a KeyGen scheme per port per table out of 32, and a
  second classification path per port that FDO has previously wedged.
  Approving it means approving those MURAM and KeyGen writes.
- **D2. Bridged key.** Recommended: ship routed first. Bridged goes on the
  L2_DA key only after P6 proves that control frames are punted; otherwise it
  waits for a vendor-style (DA, SA, S, G, protocol) key, which falls under D1's
  MURAM approval.
- **D3. Host members.** Recommended: refuse in phase 1 (`refused-host`). Phase 2
  host FQ delivery needs kernel changes (parent id, bridge port offload,
  ip6mr mark).
- **D4. Bound.** Recommended: 8 members per group, the vendor ceiling and the
  prototype's value. 256 groups.
- **D5. Mechanism.** Recommended: ehash `REPLICATE_PKT`, not the Frame
  Replicator.

Implementation (default off, `fdo.mc_offload=1` at load):

- `F-355` (`fman_pcd.c`) adds `fman_pcd_fe_mc_root_add()` and
  `fman_pcd_fe_mc_root_update()` for `FMAN_PCD_FE_OWNER_MC` (`0x05`) roots in
  the ingress port's ROUTED table. The encoders live in
  `include/linux/fsl/fman_pcd_mc.h`. The root carries no `0x3000` statistics
  flag (F-189), so MFC counters are not fed from hardware.
- A root is one UDP stream: the 50-byte routed key with `(S, G)` and the UDP
  ports. A `(*,G)` group installs one root per observed `(S, ports)`.
- `fdo_mc.c` learns a stream at `NF_INET_POST_ROUTING` (last priority), once
  per egress vif. It installs a root only when every chain member was seen
  accepted by both the forward and the postrouting chain, so a per-vif
  firewall verdict is never bypassed. A copy that was NATed, came through
  IPsec, or carries IPv4 options is not admitted.
- Routed `(S,G)` entries are matched without the ingress vif, as the kernel
  MFC does. An `(S,G)` entry that cannot be offloaded blocks the `(*,G)`
  entry for that source instead of falling through to it.
- A root holds a reference on `fdo.ko`: unloading is refused while one is
  installed.
- Reconciliation:
  - A shrinking member set swaps the chain under one SYNC.
  - Growth, a lost admission or a vanished group deletes the root; the
    stream relearns in software.
  - Root deletes run through `fdo_mc_dev_quiesce()` on port disarm, CEETM
    pre-change and unregister.
- Phase 1 refusals:
  - `refused_host`: the router itself is a member on the ingress. The
    worker re-checks this once a second, so a host join can take up to 1 s
    to withdraw a root.
  - `refused_ttl_threshold`: an MFC vif threshold other than 1.
  - `refused_xfrm_policy`: an OUT or FWD IPsec policy exists.
  - TTL punting is off (`ttl_punt=0`): expiring packets would be replicated.
  - `refused_mtu`: a member MTU below the ingress MTU.
  - `refused_dup_egress`: two members on one egress.

### A10. Board proof required

All proofs on cold device A, eth3 only, never eth0, low-rate traffic only.

- **P1.** Before and after MURAM gen_pool use, showing no change under D1's
  recommended option.
- **P2.** One IPv4 (S,G) with two egress members: hardware hit counter
  increments, each member port sees exactly one copy per frame, TTL is
  decremented once, the MAC is 01:00:5e:..., and the CPU sees no copy.
- **P3.** Grow the chain to 8 members: wire copy counts match.
- **P4.** Join and leave under a steady low-rate stream: no loss on
  unaffected members, no duplicates, and `ehash_sync_timeouts` unchanged.
- **P5.** Root delete and chain swap with a frame in flight: no FMan error,
  no stall, and the freed blocks are never re-read. This checks the A6
  quiescence argument on silicon.
- **P6.** IGMP reports and MLD from a source host on a bridged group still
  reach the bridge (gates D2).
- **P7.** IPv6 with `UPDATE_HOPLIMIT` and 33:33 MAC, then member MTU refusal.
- **P8.** Port down and up and module unload with live groups: chains are
  drained and `dma_pool_destroy` completes without warnings.

### A11. Board results

DUT1, `2026.12.31-2221-rolling` (6.18.71), cold boot, ingress eth3, IPv4, 100 packets/s, sequence-numbered, IP and UDP checksums verified at the receivers. `trixie` has not been tested with `mc_offload=1`.

| Test | Result |
| --- | --- |
| P1 | Pass: 26,996 bytes of MURAM free before and after |
| P2 | Pass with two and three members: one copy per frame and port, TTL 16 to 15, MAC `01:00:5e:...`, no reordering; the MFC packet count stands still while the root is installed |
| P3 | Not run (8 members). A VLAN member is refused (`refused_oif`) |
| P4 | Shrinking the set swaps the chain without loss. Growth deletes the root and relearns in software, which loses packets on every member because of defect 1 |
| P5 | Pass at this rate: chain swaps and root deletes under traffic, no FMan error, stall or SYNC timeout |
| P6 | Not run (bridged groups are not installed) |
| P7 | IPv6 fails (defect 2). A member MTU below the ingress MTU withdraws the root, and restoring it reinstalls |
| P8 | Port down fails (defect 3); the other members lose nothing. Live roots hold a reference on `fdo.ko`; unload was not attempted |

Defects found in that image. All three are fixed in the source and covered by host tests; the board test is pending.

1. **Software-forwarded multicast is dropped on 6.18, also with `mc_offload=0`.** 200 of 200 packets lost from a cold boot. `ipmr_forward_finish()` and `ip6mr_forward2_finish()` do not call `skb_clear_tstamp()` as `ip_forward()` does, so `fq` reads the wall-clock receive timestamp as a send time and drops the packet (`FQ_HORIZON_LIMIT`, `horizon_drops`). With the offload on, this loses the packets sent before a root is installed (about 11 at 100 packets/s) and every packet of a refused group. IPv6 behaved the same (1,200 of 1,200 lost). Fix: `fixes/188-ipmr-clear-receive-timestamp.patch`, `rolling` only. On 7.4, `fq` converts the timestamp to the monotonic clock and IPv4 passed 200 of 200.
2. **IPv6 groups are never offloaded.** `fdo_mc_mfc_event()` and `fdo_mc_vif_event()` compare the table with `RT_TABLE_DEFAULT` (253); the ip6mr default is `RT6_TABLE_DFLT`, which is `RT6_TABLE_MAIN` (254). Entries counted as `refused_mroute_table`. Fix: `fdo_mc_dflt_table()`.
3. **A member set down administratively stays in the chain.** `fdo_mc_nd_event()` uses `netif_oper_up()`, which still reads up at `NETDEV_DOWN`, and linkwatch sends no `NETDEV_CHANGE` for a port without `IFF_UP`. The root kept the port for the 6 s it was down and dropped it only at the next `NETDEV_UP`. Fix: `fdo_mc_dev_up()` also checks `netif_running()`.
