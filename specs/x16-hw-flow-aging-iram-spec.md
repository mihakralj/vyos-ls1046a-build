# T-FR-X16: Hardware-stamped flow aging and optional IRAM extensions

## 1. Purpose and scope

Offloaded flows are aged out of hardware by the host. Today the host infers
idleness from packet-counter deltas, which costs a full stats read per flow
per GC pass and resolves only to the GC period. X16 lets the FMan record a
last-hit timestamp per flow so the host GC reads one 32-bit word. It also
defines a strictly opt-in path for small microcode extensions in free IRAM.

The work has two steps:

- **Step 1** uses only the shipped microcode (210.10.1) and makes no IRAM
  edits:
  - table-level `TIMESTAMP_EN` and per-entry `SET_TIMESTAMP_ENABLE`;
  - a host-maintained big-endian MURAM timestamp cell referenced from
    `record+280` and copied into `record+272` on each hit;
  - optionally, slot 19 Host Command `0x13` CC aging.
- **Step 2** is opt-in, and requires operator sign-off, legal review and
  `fman-emulator` fuzzing. It delivers expect-gated `0117` word-diff
  routines in the free IRAM words. The candidates are:
  - a DF-preserving `INSERT_L3_HDR` (`0x44`);
  - 1-in-N sFlow sampling;
  - autonomous BFD echo keepalives.

Step 2 is specified here only to the level needed to gate it. Each routine
needs its own spec before implementation.

## 2. Current state in this repository

- `include/linux/fsl/fman_pcd.h` defines `struct fman_ehash_stats_ext`. Its
  fields are `__be64 packet_count`, `__be64 packet_bytes`,
  `__be32 timestamp`, `__be32 reserved`, `__be32 timestamp_counter` and
  `__be32 pad`, at `FMAN_EHASH_STATS_EXT_OFF 256U`. `static_assert`s pin
  `timestamp` at 272 and `timestamp_counter` at 280. The accessors
  `fman_pcd_muram_write_timestamp_be32()` and
  `fman_pcd_muram_read_timestamp_be32()` (`iowrite32be` and `ioread32be`)
  enforce the F-347 byte-order rule documented in
  [`fman-muram-timestamp-contract.md`](fman-muram-timestamp-contract.md).
- `drivers/net/ethernet/freescale/fman/fman_pcd.c` allocates 320 B flow
  records (`FMAN_EHASH_FLOW_REC_SIZE`).
  - It defines the FE word0 flags `FMAN_FE_HASH_UPDATE_TS 0x00020000` and
    `FMAN_FE_HASH_UPDATE_STATS 0x00010000`, and leaves them clear ("0 while
    dormant").
  - The stats getter's comment states that `timestamp@+272` stays 0 in
    production because `TIMESTAMP_EN` and the MURAM timestamp pool are not
    implemented.
  - `packet_count` and `packet_bytes` at `+256` and `+264` are written by
    microcode unconditionally for 320 B records (qdrant T-M8-3
    reconciliation).
- `kernel/fdo/oot-modules/fdo/fdo_flow_offload.c` derives `lastused` from
  `flow_stats_update` deltas. A flow without new packets reports no use, and
  the nf flowtable GC times it out on its own timer.
- The Host Command path is absent in our software:
  - `fmd_host_cmd_send()` returns `-ENXIO`, per the programming reference
    §13.
  - The F-284 opt-in probe showed HC SYNC working through O/H hwport `0x02`
    (about 93 µs). That supersedes an older qdrant note that said there was
    no HC doorbell.
- IRAM is streamed and fully verified on every boot by kernel patch `0117`.
  Runtime delivery through `fsl,firmware-extra` is expect-gated. No IRAM
  extension ships.

## 3. Design

### 3.1 Step 1: timestamp aging without IRAM changes

```mermaid
sequenceDiagram
    participant T as Host tick (fdo GC kthread)
    participant M as MURAM ts cell (4 B, BE)
    participant F as FMan FE (210.10.1)
    participant R as Flow record (320 B)
    participant G as Host GC
    T->>M: fman_pcd_muram_write_timestamp_be32(now_ticks)
    F->>R: on HIT, copy *M to +272 (TIMESTAMP_EN)
    G->>R: read +272 under fe_stats_lock
    G->>G: idle = now_ticks - ts > timeout ? expire : refresh lastused
```

1. **Cell.** Allocate one 4 B MURAM cell per FMan from the owned MURAM pool.
   Each record stores its offset at `+280` as
   `cpu_to_be32(muram_off & 0x00ffffffU)`. The cell holds a
   host-maintained tick (for example, seconds since module load, modulo
   2^32). The host writes it from the existing GC kthread at the GC period.
   The writer never uses `writel()`.
2. **Arming.** Set table-level `TIMESTAMP_EN` (`en_exthash_info.flags`
   bit 1) on tables that carry offloaded flows. Set per-entry
   `SET_TIMESTAMP_ENABLE` (flags bit 13) on insert. The FE word0
   `FMAN_FE_HASH_UPDATE_TS` is set only if the emulator and the board show
   the table flag alone is not enough.
3. **Reader.** `fman_pcd_fe_flow_get_stats_checked()` already returns
   `timestamp` under `fe_stats_lock`. `fdo_flow_offload.c` maps it to
   `lastused`. If `ts == 0` (never hit since arm), it falls back to the
   current counter-delta rule.
4. **Slot 19 aging (optional).** Dispatch slot 19 (w8621, HCOR `0x13`, a
   210-only entry) implements CC-table aging through Host Command opcode
   `0x13` on tables with `Generic_6_Off_IC_AGE_MASK` (`0x2D`). That needs the
   HC path, which is opt-in and behind F-284, and a CC table using the
   `0x2D` AD type, which FDO's ehash does not. It is listed for
   completeness. Step 1 does not depend on it.

### 3.2 Step 2: opt-in IRAM extensions

```mermaid
flowchart TD
    A[Operator opt-in param + signed extension blob] --> B{Legal review recorded?}
    B -- no --> X[Refuse: stock 210.10.1 only]
    B -- yes --> C{fman-emulator fuzz pass for exact blob hash?}
    C -- no --> X
    C -- yes --> D{0117 expect-gate: base IRAM words match 210.10.1 exactly?}
    D -- no --> X
    D -- yes --> E[Write word-diff into free words + free dispatch slot]
    E --> F{Full IRAM readback verify}
    F -- mismatch --> G[Re-stream stock image, refuse extension]
    F -- match --> H[Extension available, each feature still default-off]
```

- **Space.** 210.10.1 uses 12,851 of 16,384 IRAM words (64 KiB). About 3,533
  words remain. Dispatch slots 10, 14 and 23 hold `0xffffffff` (unused).
- **Gate.** The `0117` loader applies a word-diff only when every base word
  it touches, and every word adjacent to a hook, matches the expected stock
  value. Otherwise it streams the stock image unchanged.
- **Candidates.** Each candidate needs its own spec:
  - **M1:** DF-preserving `INSERT_L3_HDR` (`0x44`).
  - **M2:** 1-in-N sampled mirror for sFlow.
  - **M3:** per-flow last-seen timestamp without a host tick, which retires
    Step 1's cell.
  - BFD echo keepalives.

## 4. Dependencies

- `T-FR-X1` (`fman-emulator` CI), per the roadmap diagram in
  [`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md) §3.2. Step 1
  needs replay of the `TIMESTAMP_EN` record update. Step 2 needs fuzzing of
  each blob.
- Step 1 slot 19 aging only: the Host Command path (reference §13, F-284).
- Step 2: operator sign-off and a recorded licence and legal review of
  modifying NXP microcode.

## 5. Silicon facts used

| Fact | Source |
|---|---|
| Record stats layout `+256` `packet_count`, `+264` `packet_bytes`, `+272` `timestamp`, `+280` `timestamp_counter` (24-bit MURAM offset), all big-endian | [`fman-muram-timestamp-contract.md`](fman-muram-timestamp-contract.md); qdrant (F-347 contract) |
| `STATS_EN`/`TIMESTAMP_EN` are table flag bits 0/1. Per-entry `SET_STATS_ENABLE`/`SET_TIMESTAMP_ENABLE` are flag bits 12/13. 320 B extended entry | [`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md) §10; vendor `fm_ehash.h` |
| FE word0 `UPDATE_TS 0x00020000`, `UPDATE_STATS 0x00010000` | `fman_pcd.c` defines; whether `UPDATE_TS` is required in addition to the table flag is **unverified** |
| Counters at `+256`/`+264` are written unconditionally on 210.10.1. `+272` stays 0 without `TIMESTAMP_EN` | qdrant (T-M8-3 reconciliation, live board) |
| The microcode copies the cell word verbatim, without byte-swapping | qdrant (F-347); [`fman-muram-timestamp-contract.md`](fman-muram-timestamp-contract.md) |
| Slot 19: w8621, HCOR `0x13`, 210-only dynamic CC-table update with aging | reference §1.2 |
| Aging requires a Host Command. Opcode `0x13` targets `Generic_6_Off_IC_AGE_MASK (0x2D)` tables. Other HC opcodes `0x00`/`0x01`/`0x02`/`0x03`/`0x04`/`0x10`/`0x11` | reference §5.3.3 |
| HC path absent in our software (`fmd_host_cmd_send()` returns `-ENXIO`). Vendor uses O/H port `0x02` | reference §13; qdrant (F-284 HC SYNC about 93 µs) |
| IRAM is 64 KiB = 16,384 words. 210.10.1 uses 12,851. Slots 10/14/23 unused | qdrant (IRAM budget, mainline `fm_iram_size`) |
| `INSERT_L3_HDR` = `0x44` | vendor `fm_ehash.h` |

## 6. Default-off, safety and fail-closed behaviour

- Step 1 is behind `fdo.ko` parameter `hw_aging=0`. With it off, the
  tables, records and GC behave exactly as today.
- If cell allocation fails, or the first-hit readback disagrees with the
  host tick by more than one GC period, aging falls back to counter deltas
  for that table and the reason is logged. A flow is never expired on a
  timestamp of 0.
- Wrap: tick arithmetic is unsigned modulo 2^32, and the timeout is far
  below 2^31 ticks.
- Step 2 is behind a separate parameter and a separate signed artefact. Any
  gate failure keeps the stock image, and every boot re-streams and
  re-verifies IRAM, so no extension survives a failed check.

## 7. Test plan

Host first:

1. Host unit test of record encoding: the `+280` value is the big-endian
   24-bit offset, and the flag bits are 1 and 13 exactly. Extend the
   existing `static_assert`s rather than duplicate them.
2. Emulator replay (X1): a HIT on an armed record copies the cell into
   `+272` byte-exact. An unarmed record leaves `+272` at 0.
3. GC unit test with a fake clock: idle, active, wrap, and `ts == 0`
   fallback.

Cold-board proof (eth3 or eth4, never eth0):

1. Cold boot, `hw_aging=1`. Start one offloaded UDP flow. Read the record's
   `+272` via debugfs: it tracks the tick within one GC period.
2. Stop the flow. `+272` freezes. The flow expires at the configured
   timeout, and the nf flowtable entry and the hardware record are removed
   together, as `bin/test-nf-flow-revocation.py` checks.
3. Compare GC CPU time with counter-delta aging under many flows.
4. Step 2 is not board-tested until legal review and emulator fuzzing are
   recorded. Then a cold boot shows a stock fallback on a deliberately
   mismatched base word.

## 8. Open questions

1. Is table-level `TIMESTAMP_EN` honoured by the FE-VM path FDO uses, or
   only by the vendor's CC-attached `en_exthash` node?
2. Does the microcode read the cell per HIT or cache it per batch? This
   affects the resolution only, not correctness.
3. Should Step 1 tick at the GC period or faster to support sub-second
   offload timeouts?
