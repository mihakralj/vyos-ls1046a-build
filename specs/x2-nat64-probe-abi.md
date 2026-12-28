# T-FR-X2: NATPT probe debugfs ABI

## 1. Purpose and scope

`T-FR-X2` asks whether the 210.10.1 FE opcodes `NATPT_4to6` (`0x51`) and
`NATPT_6to4` (`0x52`) translate IPv4 to IPv6 and back on this board, using
one flow on a cold-booted DUT. If they do, X2b wires a translator (Jool) to
them. If they do not, X2 closes as an evidenced no-go
([`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md) §3.2, P9).

The held probe (`bin/fdo-natpt-probe.py`, commit `9ad5ae1f` on the
`fleet/x2-nat64-probe` worktree) assumed a `/sys/kernel/debug/fdo/natpt`
write interface and a `fdo.natpt_probe` parameter. Neither exists. Every live
run ends INCONCLUSIVE before writing anything. This document defines the
smallest kernel interface that lets the probe install one translation record,
read it back, remove it, and prove the translation happened in FMan.

In scope: the `fman_pcd` record emitter extension, the `fdo.ko` debugfs node,
its locking and teardown, and the proof criteria. Out of scope: translator
admission (X2b), TCP, VLAN or PPPoE combined with translation, MTU slack in
production, and any microcode change.

## 2. What exists today

- **No emitter.** `fman_pcd`'s ehash record builder (assembled
  `fman_pcd.c:3313-3400` and onward) emits `0x01`, `0x04`, `0x05`, `0x11`,
  `0x12`, `0x21`, the NAT opcodes, `0x41` and `0x42`. Nothing emits `0x51` or
  `0x52`. `struct fman_pcd_fe_flow_action` (`include/linux/fsl/fman_pcd.h:419-479`)
  has no field for a replacement L3 header.
- **No raw path.** `fman_pcd_fe_flow_add()` refuses the reserved owner
  `FMAN_PCD_FE_OWNER_DEBUGFS` (`fman_pcd.c:6914-6916`), and the `fman_pcd`
  `fe_flow` debugfs writer refuses any mutation while a port is armed
  (`fman_pcd_fe_debug_mutation_blocked_locked`, `fman_pcd.c:532-543`). A test
  record on an engaged port can only enter through the production add path
  with an FDO owner and token.
- **fdo debugfs is lab-only.** `/sys/kernel/debug/fdo/` exists only when
  `fdo.ko` is built with `CONFIG_NET_FDO_DEBUG_FS`
  (`fdo_debugfs.c:30-38`). Kbuild defines it only from the command line, in
  KUnit debug builds (`Kbuild:23-25`, `ci-build.sh:175`). Production ISOs
  have no fdo debugfs.
- **fdo refuses cross-family NAT.** `fdo_hw.c:243`: "NAT46/NAT64
  (cross-family) are NOT offloadable — no FE family-conversion opcode". That
  comment predates the we-are-mono/ASK finding below. X2 does not change the production
  admission path.
- **we-are-mono/ASK has measured the opcodes.** `docs/flowtable/nat64.md` in we-are-mono/ASK
  reference records both opcodes working on 210.10.1, with the parameter word
  and template rules reused here. It was measured on the vendor stack, not
  on this kernel.

## 3. Record format

The record is the vendor's measured shape (`we-are-mono/ASK:cdx/cdx_ehash.c:2695-2745`,
`create_natpt_hm`). Opcodes, in order:

| Opcode | Name | Parameter |
|---|---|---|
| `0x04` | `UPDATE_ETH_RX_STATS` | be32 `fe_stats_off & 0x00ffffff` (as `fman_pcd.c` already emits) |
| `0x11` | `STRIP_ETH_HDR` | none |
| `0x51` or `0x52` | `NATPT_4to6` / `NATPT_6to4` | word + template (below) |
| `0x41` | `INSERT_L2_HDR` | `0x4000000e` + 14 B Ethernet header, EtherType of the *output* family |
| `0x01` | `ENQUEUE_PKT` | existing TX-FQ terminal |

`0x04` comes first because `0x11` as opcode 0 wedges the RX port on 210.10.1
(`fman_pcd.c:3381-3389`, silicon 2026-10-05). `0x11` is needed because NATPT
does not rewrite the EtherType.

NATPT parameter word (big-endian):

| Bits | Field | 4to6 | 6to4 |
|---|---|---|---|
| 24 | TTL / hop-limit carry and decrement | 1 | 1 |
| 25 | copy TOS when the template TOS is `0xff` | 0 | 0 |
| 26 | take the IPv4 ID from the template | — | 0 |
| 23:16 | template length, exact header size | 40 | 20 |
| 15:0 | first IPv4 identification | 0 | 1 |

Template: a full IPv6 header (4to6) or IPv4 header (6to4) with the translated
addresses. For 4to6 it carries `version 6` and `nexthdr`. For 6to4 it carries
`0x45` and DF (`frag_off 0x4000`), and leaves protocol, total length, ID, TTL
and checksum at zero, because the microcode writes them. A non-zero protocol
or checksum in a 6to4 template corrupts the IPv4 checksum (we-are-mono/ASK measured
table).

## 4. Kernel changes

```mermaid
flowchart LR
    W["write /sys/kernel/debug/fdo/natpt"] --> P["fdo_natpt_write<br/>parse, validate"]
    P --> L1["fdo_natpt_lock<br/>(one slot)"]
    L1 --> L2["fdo_flow_lifecycle_lock"]
    L2 --> L3["fdo_fe_orphan_lock<br/>fdo_fe_flow_publish"]
    L3 --> L4["pcd->fe_lock<br/>fman_pcd_fe_flow_add"]
    L4 --> E["record emitter<br/>04 11 51|52 41 01"]
```

### 4.1 fman_pcd: one action field and one emitter branch

Add to `struct fman_pcd_fe_flow_action`:

```c
u8   natpt_dir;        /* 0 = none, 1 = 4to6 (0x51), 2 = 6to4 (0x52) */
u8   natpt_tmpl_len;   /* 40 for 4to6, 20 for 6to4 */
u32  natpt_word;       /* host order; emitted big-endian */
u8   natpt_tmpl[40];
```

`natpt_dir == 0` keeps every existing record byte-identical. With
`natpt_dir != 0`, `fman_pcd_fe_flow_add()` returns `-EINVAL` unless all of
these hold:

- `tx_fqid != 0` (TX terminal), and `eth_type` is `0x86dd` for 4to6 or
  `0x0800` for 6to4;
- `natpt_tmpl_len` is exactly 40 or 20 for the direction, and
  `natpt_word[23:16] == natpt_tmpl_len`;
- `natpt_word` has no bits set outside 26:24 and 23:0;
- `nat_flags`, `vlan_flags`, `drop_action`, `egress_mtu`, `sec_police`,
  `dscp_fq_map`, `dscp_pcp_map` and `rx_fqid` are all zero.

The emitter branch writes the five opcodes and parameters in section 3 and
checks the parameter area against the record size, as the existing branches
do. It is delivered as fixup `F-357` (`bin/kernel-fixups/F_357.py`, host
gate `tests/test_f357_natpt.py`), which adds `FMAN_PCD_NATPT_4TO6`/`_6TO4`
and `FMAN_PCD_NATPT_TMPL_MAX` to the header so fdo.ko can detect the emitter
at build time. The record keeps the stats counter enabled (`+256`) so the
probe can count HITs, and the ENQUEUE parameter carries no header-expansion
reserve and no MTU check: the probe keeps frames small instead.

### 4.2 fdo.ko: the `natpt` node

Built only under `CONFIG_NET_FDO_DEBUG_FS`, like `fault_fe_add_tcp`
(`fdo_flow_offload.c:1390-1410`).

- Module parameter `natpt_probe`, bool, `0600`, default `N`. While it is `N`,
  writes return `-EPERM`. Setting it to `N` with a live record runs `del`.
- Node `/sys/kernel/debug/fdo/natpt`, mode `0600`, read and write.

Write grammar (one line, at most 255 bytes):

```text
add <iif> <4to6|6to4> udp <src> <sport> <dst> <dport> <tsrc> <tdst> <oif> <dmac>
del
```

- `src`/`dst` are the arriving packet's addresses (IPv4 for 4to6, IPv6 for
  6to4). `tsrc`/`tdst` are the translated addresses in the other family.
  Ports are unchanged: no port rewrite.
- `iif` and `oif` must be FDO-engaged physical DPAA ports (no VLAN or other
  upper device) and must not be `eth0`. `oif` may equal `iif` (hairpin).
  `oif` must already have a hardware TX flow slot (engaged and prewarmed);
  the add does not program a CEETM or confirm-mode TX FQ.
- The add returns `-EOPNOTSUPP` when fdo.ko was built against a kernel
  without `F-357`, and when a G4/WGFP UDP class owns `iif`'s UDP steering.
- Only `udp`. A TCP SYN never reaches a flow entry (we-are-mono/ASK measured table), so
  TCP needs session admission, which is X2b.
- `add` builds the dual-lane key with `fdo_fe_build_key_dual()`, the TX FQ
  with `fdo_hw_flow_get_sink_fqid()`, the ENQ offset with
  `fdo_hw_get_enq_fe_off()`, and the template from section 3. It publishes
  through `fdo_fe_flow_publish()` with owner `FMAN_PCD_FE_OWNER_FDO` and a
  fresh non-zero owner token, with `stats` enabled so `fe_ehash_stats`
  counts HITs.
- `add` with a live or orphaned slot returns `-EBUSY`. An existing record
  with the same key returns the publish error unchanged.

Read output:

```text
natpt abi=1 enabled=<0|1> ucode=<family.major.minor> opcodes=0x51,0x52 max=1
record none
record live iif=<name> port=0x<hw> dir=<4to6|6to4> token=0x<hex> key=<hex>
record orphaned port=0x<hw> rc=<errno>
```

`ucode` comes from `fdo_hw_ucode_get_version()`
(`include/fdo_internal.h:89-103`). The read is always safe and writes
nothing. The probe uses it as its capability check.

### 4.3 Locking

The single slot is protected by a new `fdo_natpt_lock` mutex. Lock order:
`fdo_natpt_lock` → `fdo_flow_lifecycle_lock` → `fdo_fe_orphan_lock` →
`pcd->fe_lock`. The last two are the order `fdo_fe_flow_publish()` already
uses. The writer resolves `iif`/`oif` with `dev_get_by_name()` and holds both
references until it returns. It never takes `rtnl_lock`, so an unregister
that waits for those references only waits for the add to finish. Port
withdraw (`fdo_flow_port_withdraw()`, under rtnl) takes `fdo_natpt_lock`
first, which adds the order rtnl → `fdo_natpt_lock`; no path takes rtnl
while holding `fdo_natpt_lock`. The slot pins the module
(`try_module_get()`) while a record is live or orphaned.

### 4.4 Teardown

`del`, `natpt_probe=N`, port disengage and module exit all call
`fdo_natpt_teardown()`. It deletes through
`fdo_fe_flow_remove_one_retain()` with the slot's token:

- A settled result (`0`, `-ENOENT`, `-ESTALE`) empties the slot.
- Any other result leaves the key on the FE orphan list (`F-269`), sets the
  slot to `orphaned`, and refuses further `add` until `fe_orphan_readmit`
  settles that key or the board is cold-booted. The record may still forward,
  and the probe reports that. A port in FE emergency needs the cold boot.

Disengage of `iif` or `oif` runs the teardown before it touches the port's
tables. `fdo_natpt_exit()` is the first step of `fdo_exit()`, before
`fdo_fe_orphan_exit()` and `fdo_debugfs_exit()`; at that point the module
reference cannot be retaken, so it removes a live record with
`fdo_fe_flow_remove()` directly.

## 5. How the probe proves hardware translation without Jool

```mermaid
sequenceDiagram
    participant O as operator
    participant D as DUT (eth3)
    participant G as peer generator
    O->>D: cold boot, record boot_id; lsmod has no jool
    O->>D: read natpt (capability), baseline fe_ehash_stats, ethtool -S, dmesg
    O->>D: natpt_probe=1; add ... (hairpin on eth3)
    D-->>O: fe_flow readback: 04 11 51|52 41 01 and template
    O->>G: tcpdump; send N <= 5 UDP packets, TTL 64
    G-->>O: N translated frames captured
    O->>D: read HITs, counters, dmesg; del; confirm the record left fe_flow
    O->>G: negative control: send again, expect 0 translated frames
```

PASS needs all of these:

1. **No software translator.** `jool` and `jool_siit` are not loaded, and no
   `JOOL` target exists in nftables or iptables. Linux has no in-tree NAT64,
   so with those absent the kernel cannot emit the translated frame.
2. **The record counted them.** The record's `pkt_count` (record `+256`,
   `FMAN_EHASH_REC_PKT_COUNT_OFF`, `fman_pcd.c:2940`) in `fe_ehash_stats`
   rose by exactly N.
3. **The wire shows translation.** The peer captures N frames in the other
   family with valid IPv4 header and L4 checksums, TTL or hop limit 63, the
   template addresses, DF set and IPv4 IDs 1..N (6to4).
4. **The microcode fingerprint.** Each translated frame is 2 bytes longer
   than its IP packet plus Ethernet header (we-are-mono/ASK "The trailing 2 bytes",
   stock 210.10.1). Linux never emits that, so it attributes the frame to
   the FE handler.
5. **The CPU did not see them.** No new FMan, FDO, QMan or BMan errors in
   dmesg. Port error counters did not move. The peer received no ICMP from
   the DUT for the flow.
6. **Negative control.** After `del`, the same packets produce no translated
   frame.

FAIL: a HIT with no translated frame, a wrong translated header or checksum,
a translated frame after `del`, an error-counter rise or an FMan/FDO log
error. A missing or unusable interface, no HIT, an ICMP error, a missing
fingerprint, a failed capture or a skipped negative control is INCONCLUSIVE.
Exit codes: 0 PASS, 1 FAIL, 3 INCONCLUSIVE, 2 refusal or usage error.

Probe hazards: payloads stay small, since the frame grows by 20 + 2 bytes in
4to6. The 4to6 sender must use a non-zero UDP checksum, because a zero
checksum passes through and IPv6 forbids it. TTL must be above 1, or the
packet goes to the CPU untranslated. No WGFP or G4 UDP class may own the
port's UDP HXS, or the add returns `-EBUSY` (`F-323`, `fman_pcd.c:6936-6958`).

## 6. Evidence

Qdrant:

- 2026-08-23: first hardware NAT44 on `.185`, fused opcode `0x25`/`0x32`
  executed and checksum repair valid. The FE NAT rewrite and forward run in
  one record, as NATPT needs.
- 2026-09-04: NAT44 and NAT66 bidirectional offload at line rate on
  210.10.1. The same record path a NATPT record would use.
- 2026-10-05 (in code at `fman_pcd.c:3381-3389`): `0x11` as opcode 0 wedges
  the RX port; with `0x04` first it executes.
- 2026-10-23: offloaded frames bypass `eth3 rx_packets`, so the probe uses
  record HITs and the peer capture, not DUT RX counters, as the evidence.
- No qdrant entry records a `0x51`/`0x52` run on this project's kernel.

Code and docs:

- `we-are-mono/ASK:docs/flowtable/nat64.md:37-75` (opcodes, parameter word, measured
  behaviour), `:117-142` (trailing 2 bytes), `:401-449` (proof method and
  measured runs). `cdx/cdx_ehash.c:2677-2688` (constants), `:2695-2745`
  (`create_natpt_hm`).
- `include/linux/fsl/fman_pcd.h:419-479` (action), `:575-581` (owners).
- `fman_pcd.c:532-543`, `:2940`, `:3313-3400`, `:6901-6916`, `:7193-7298`.
- `kernel/fdo/oot-modules/fdo/fdo_debugfs.c:30-159`, `Kbuild:23-25`,
  `fdo_flow_offload.c:1390-1410`, `:3193-3340`, `fdo_hw.c:243`.
- Prototype `9ad5ae1f`: `bin/fdo-natpt-probe.py` (proposed node and grammar,
  verdict rules), `tests/test_x2_natpt_probe.py`.

## 7. Decisions

| # | Decision |
|---|---|
| N1 | Writer: `add`/`del` plus the read-only capability line. Lab-only (`CONFIG_NET_FDO_DEBUG_FS`), parameter-gated, one record. |
| N2 | The probe runs on a debug `fdo.ko` loaded on a cold DUT. Production images build without fdo debugfs and carry no natpt symbols. |
| N3 | The `fman_pcd` action field and emitter (`F-357`) serve the probe only. Production fdo admission keeps refusing cross-family NAT until X2 passes. |
| N4 | The probe record is owned by FDO with a fresh token; identified delete protects flowtable flows. |
| N5 | The `fdo_hw.c:243` comment changes only after a PASS, together with X2b. |
| N6 | Board run: one cold boot per direction, `eth3` hairpin, N ≤ 5, smart plug ready for a wedge. |

The node's pure parser and template builder (`fdo_natpt_parse()`,
`fdo_natpt_build()`) are covered by the KUnit suite `fdo_natpt_suite`
(`tests/fdo_test_natpt.c`). The probe script implements section 5 in full:
capability check, translator refusal, pcap analysis of every translated
frame, and the negative control.
