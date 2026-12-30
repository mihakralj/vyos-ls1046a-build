# W4-2 / W4-3: FE port recovery and same-boot readmit

## 1. Purpose and scope

This addendum answers the two questions that hold W4-2 (port recovery) and
W4-3 (same-boot recovery after an unproven delete) in
[`../plans/FDO-VENDOR-PARITY.md`](../plans/FDO-VENDOR-PARITY.md) P8 and
[`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md) W4-2:

1. Which MURAM bytes recovery writes, and how the driver proves it owns them.
2. How the driver proves that no FMan task, and no DDR ehash walker, can
   still read the workspace or a retired record when it writes.

It also fixes the fail-closed behaviour, the fault-injection tests and the
cold-board proof that must pass before `F-291` is lifted.

By default `fman_pcd_port_recover()` still returns `-EOPNOTSUPP` (`F-291`),
and a deaf FE port needs a cold power cycle. `F-356`
(`bin/kernel-fixups/F_356.py`) implements the ownership checks (3.2), the
write set (3.1), the applicability gate (4.1), the barriers and readback
(4.2) and the D3 injection behind `fsl_dpaa_fman.fe_port_recover` (default
0). `fdo.ko` implements W4-3 readmit (5) behind the `fe_orphan_readmit`
trigger. Neither has run on silicon; section 8 is the outstanding proof.

Out of scope: the FMan-wide wedge class (stuck `INV0`, stalled tasks), which
no per-port recovery can clear (section 4.1); KeyGen scheme or CC tree
rebuilds; any change to the arm-time layout.

## 2. Background: the per-port FE workspace

`fman_pcd_fe_port_set()` arms each FE port with two MURAM allocations and two
params-page words (layout in
[`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md)
§10.5, board-confirmed on port 0x11):

| Object | Size | Board example (port 0x11, tnums 16) |
|---|---|---|
| FE buffer pool | `tnums × BMI_FIFO_UNITS × 2` = `tnums × 0x100 × 2` B, 256-aligned, zeroed | MURAM `0x54400`, 8192 B |
| Management index | `5 + tnums` B: byte 0 cursor `0x04`, bytes 1-3 24-bit pool offset, ring `0..tnums-1`, `0xFF` sentinel | MURAM `0x56500`, 21 B |
| Params page `+0x54` | `internalFEBufferManagementIndexAddr` | `0x00056500` |
| Params page `+0x58` | `internalFEBufferDepletionCounter`, reset to 0 on enable | `0` |

The microcode `FE_ENTER ALLOCATE` takes a slot from the ring and
`FE_EXIT` returns it. A port whose ring is exhausted or whose counter
saturates stops processing FE frames (RX-deaf) while the rest of the FMan
keeps running. W4-2 rebuilds exactly this state.

### 2.1 The F-291 defect

The old recovery (patch 0163) derived the pool base as
`(idx_off - tnums*512) & ~0xff`. The pool and index are separate
`gen_pool` allocations and are not contiguous. On the documented layout the
formula gives `0x54500`, 256 B past the real pool at `0x54400`, so recovery
would zero 256 B of a foreign object and leave the first 256 B of the pool
unreset. `F-291` replaced the function with a refusal.

## 3. Answer 1: the write set and its ownership proof

### 3.1 Exact MURAM write set

Recovery writes these regions and nothing else. Constants are from the
assembled `fman_pcd.c:666-669`: `FMAN_PP_FE_MGMT_IDX_OFF 0x54`,
`FMAN_PP_FE_DEPL_CNT_OFF 0x58`, `FMAN_PCD_BMI_FIFO_UNITS 0x100`,
`FMAN_PCD_FE_PARAMS_PAGE_SIZE 256`.

| # | Region | Bytes written | Value |
|---|---|---|---|
| W1 | Pool `[pool, pool + tnums*0x100*2)` with `pool = ALIGN(pool_raw_off, 256)` | `tnums × 512` | `memset_io` 0 |
| W2 | Index `mgmt_off + 0` | 4 | be32 `0x04000000 \| pool` (cursor 4, 24-bit pool offset) |
| W3 | Index `mgmt_off + 4 .. + 4 + tnums - 1` | `tnums` | `0, 1, …, tnums-1` |
| W4 | Index `mgmt_off + 4 + tnums` | 1 | `0xFF` |
| W5 | Params page `+0x58` | 4 | `0` |

The params page `+0x54` is read and compared but never written. Recovery
keeps the arm-time index offset, so the microcode never sees a changed
pointer. The KeyGen scheme, the CC tree, the `FE_ENTER` AD and the ehash
tables are not touched.

### 3.2 Ownership proof

A `gen_pool` range check alone is not ownership (`F-291` finding). The proof
is the conjunction of the following checks, all done under RTNL (outer) and `pcd->fe_lock`
before the first write. They bind the bytes to be written to the allocation
this driver made for this port, and to the pointer the microcode reads:

1. The port is armed in `fe_port_armed` and not set in `fe_port_faulted`
   (`fman_pcd.c:225`).
2. The `struct fman_pcd_fe_port` record (`fman_pcd.c:707-720`) holds
   `pool_raw_off/size` and `mgmt_off/size` recorded by
   `fman_pcd_fe_port_set()` from its own `fman_pcd_muram_alloc()` calls
   (`fman_pcd.c:789-811`). Offsets are never recomputed from silicon.
3. `gen_pool_has_addr()` holds for both `[mgmt_off, +mgmt_size)` and
   `[pool_raw_off, +pool_raw_size)`, so neither range was freed.
4. Sizes match the arm-time formula: `mgmt_size == 5 + tnums` and
   `pool_raw_size == tnums*512 + 256`.
5. `ioread32be(params + 0x54) == mgmt_off`, non-zero. The microcode reads the
   same pointer this driver allocated.
6. `ioread32be(mgmt) & 0x00FFFFFF == ALIGN(pool_raw_off, 256)`, and
   `pool + tnums*512 <= pool_raw_off + pool_raw_size`. The live index still
   names the owned pool, and W1 stays inside the raw allocation.

Any failed check returns `-EINVAL` or `-ESTALE` with no write, and recovery
does not modify the port.

### 3.3 Readback

After W1-W5 the driver reads back every written byte (full pool, full index,
`+0x58`) and `+0x54`. A mismatch sets the port in `fe_port_faulted`, leaves
RX disabled and returns `-EIO`. A faulted port stays down until a cold boot.

## 4. Answer 2: proving quiescence

### 4.1 Applicability: which wedges recovery may touch

Before quiescing anything, recovery takes a read-only snapshot and refuses
(cold boot required) unless every line holds:

| Check | Register / state | Required |
|---|---|---|
| A1 | `FMFP_EXTC` (FPM `+0x074`) | `INV0` (bit 0, `0x80000000`) clear |
| A2 | `fman_fpm_inv0_faulted()` | false |
| A3 | `FMFP_PS[port]` (FPM `+0x100 + port*4`) | `STL` (bit 8) clear |
| A4 | `FMFP_TSn` scan (FPM `+0x400 + n*4`, n = 0..127) | no task with `STL` (bit 6) set |
| A5 | Params page `+0x58` | non-zero (depletion counted) |

A1-A4 exclude the FMan-wide wedge. On 2026-10-07 every captured wedge showed
`FMFP_EXTC=0x80000000`, `FMFP_PS[port]=0x80800000` (STL) and frozen
`FMFP_TS` tasks, while the eth4 workspace pool at MURAM `0x54900` was all
zero. The stuck tasks never reached the workspace, so rewriting it cannot
help. A5 limits recovery to the depletion signature it was designed for.
How the index cursor byte moves as the ring empties has not been measured,
so the cursor is not used as a trigger. It is logged with the snapshot.

All five reads are register or MURAM reads. None writes `FMFP_DRA`. The
`FMFP_PSn`/`FMFP_TSn` accessors (`fman_get_fpm_port_status()`,
`fman_get_fpm_task_status()`) return all ones for an index out of range,
which reads as stalled and refuses.

Return codes, all before any write or port state change:

| Result | Code |
|---|---|
| Parameter off | `-EOPNOTSUPP` (no hardware access) |
| Record check 3.2(1)-(4) fails, port faulted or not armed | `-EINVAL` |
| Live `+0x54` or index does not name the owned allocation, 3.2(5)-(6) | `-ESTALE` |
| MURAM or RX port missing | `-ENODEV` |
| A1-A4 (wedge class, cold boot) | `-EHOSTDOWN` |
| A5 (nothing depleted) | `-ENODATA` |
| RX port already disabled | `-ENETDOWN` |

Recovery never enables a port it found disabled: an administratively down
port stays down and untouched.

### 4.2 Quiescence sequence

```mermaid
sequenceDiagram
    participant D as fman_pcd_port_recover
    participant P as fman_port (BMI RX)
    participant F as FPM / ehash
    participant M as MURAM
    D->>D: RTNL, then fe_lock; ownership checks 3.2; applicability 4.1
    D->>P: fman_port_rx_enabled, else -ENETDOWN
    D->>P: fman_port_disable: clear FMBM_RCFG.EN
    P-->>D: poll FMBM_RST.BSY 500 x 10 us
    alt BSY still set (F-274 -EBUSY)
        D->>P: fman_port_enable; return -EBUSY, no write
    end
    D->>F: fman_pcd_fe_teardown_sync: INV0 + HC SYNC
    alt -ETIMEDOUT / -EBUSY / -ESHUTDOWN
        D->>P: fman_port_enable; return rc, no write
    end
    D->>D: repeat inv0_faulted, FMFP_PS, FMFP_TS (4.1 A2-A4)
    alt stall or latch
        D->>P: fman_port_enable; return -EHOSTDOWN, no write
    end
    D->>M: W1..W5
    D->>M: full readback
    alt mismatch
        D->>D: set fe_port_faulted; RX stays disabled; -EIO
    else match
        D->>P: fman_port_enable; return 0
    end
```

Each step closes one path to the workspace:

- **No new frames.** Clearing `FMBM_RCFG.EN` stops BMI from starting tasks on
  the port. A single `FMBM_RST.BSY` zero on an enabled port proves nothing
  (2026-12-22, RM 5.5.4.5.2 pp.575-576), so recovery polls only after EN is
  clear. `fman_port_disable()` (`fman_port.c:3321-3392`) does this and returns
  `-EBUSY` on timeout (`F-274`).
- **No in-flight tasks.** BMI/QMI idle does not prove the DDR ehash walker has
  drained (`F-274`/`F-277`). The barrier is a completed `INV0` SYNC. RM §5.7.2
  says a SYNC task stalls until all older tasks finish, and §5.7.3.14 says
  `INVn` is cleared by FMan after execution. `F-307` measured this on silicon
  (2026-11-07 and 2026-11-08, `.185`, power-cycled): with the walker probe,
  a single record kept 1000 with 465 in flight and 0 late, and a 4-record
  chained bucket `0x507f` had 733 in flight and 0 late. A completed `INV0`
  SYNC is therefore the reclamation barrier for DDR ehash records, cumulative
  chains included. Recovery reuses `fman_pcd_fe_teardown_sync()`
  (`fman_pcd.c:3113`), the same `INV0` plus HC barrier that `F-310` already
  requires before freeing a workspace.
- **No stalled task holding a slot.** The A3/A4 rescan after the SYNC
  confirms nothing parked behind the barrier. The scan cannot attribute an
  `FMFP_TSn` entry to a port without the `FMFP_DRA` debug read (FPM `+0xC0`,
  a register write), so any stalled task anywhere refuses recovery. This is
  conservative and is decision D2.

A 5 ms delay or a clean readback is not quiescence (`F-291` finding). The
design uses neither as proof.

### 4.3 After a natural SYNC timeout

`fman_fpm_extc_sync()` (`fman.c:2771-2810`) latches `inv0_faulted` on a
timeout (100000 × 1 µs) or when `INV0` is found already pending. After that,
every ehash insert returns `-ESHUTDOWN` (`F-293`) and A2 refuses recovery.
Same-boot recovery after a natural timeout is impossible by design. Its
records stay quarantined on `quarantined_flows`, and the port stays down
until a cold boot. This is the `F-269` natural-timeout path left open by
`F-307`. It is not closed. It is excluded.

## 5. W4-3: readmit after an unproven delete

A delete whose SYNC fails keeps the record on `quarantined_flows` and
poisons the table (`fman_pcd.c:3886-3975`). `fdo.ko` keeps the key as an
orphan (`fdo_flow_offload.c:3193-3320`) and refuses re-publication of the
same key (`fdo_fe_flow_publish`).

Readmit runs only when `1` is written to the `fdo.fe_orphan_readmit`
parameter (0600); reading it returns the number of orphans readmitted:

1. Each orphan holds `retry_key`, a copy of its flow key. Emergency slots
   (`fdo_fe_emergency[256]`, used when `kzalloc` failed) carry no key and are
   never released.
2. A retry calls `fdo_fe_flow_remove()` again. That runs
   `fman_pcd_ehash_recover()`: a fresh `INV0` SYNC that settles the
   quarantined generation, then frees it.
3. An orphan is released only on a settled result
   (`fdo_fe_del_settled()`: `0`, `-ENOENT`, `-ESTALE`). Any other result,
   including a latched `inv0_faulted`, keeps the orphan.

The barrier argument is the same as 4.2. A completed SYNC issued after the
unlink proves that no walker still holds the record. A retry that cannot
complete a SYNC proves nothing and changes nothing.

## 6. Fail-closed contract

```mermaid
stateDiagram-v2
    [*] --> Refused: fe_port_recover=0 (default)
    [*] --> Checked: fe_port_recover=1
    Checked --> ColdBoot: ownership or applicability fails
    Checked --> Disabled: checks pass
    Disabled --> Healthy: BSY timeout or SYNC failure, re-enable, no write
    Disabled --> Written: BSY clear and SYNC complete
    Written --> Healthy: readback matches, enable
    Written --> Faulted: readback mismatch
    Faulted --> ColdBoot
    Refused --> ColdBoot
```

- Recovery writes only after every check and both barriers pass. If it fails
  before W1, the port is in its pre-call state (re-enabled, deaf or not).
- If it fails after W1, the port is marked faulted and RX stays disabled. It
  is never re-enabled over a workspace whose contents are not proven.
- An `inv0_faulted` latch refuses recovery and readmit for the rest of the
  boot.
- Orphans and emergency slots are never released without a settled delete.

## 7. Fault-injection test plan

Host and KUnit cases. Each must fail on a tree without the check it covers.

| Case | Injection | Expected |
|---|---|---|
| T1 | parameter off | `-EOPNOTSUPP`, no register access |
| T2 | `+0x54 != mgmt_off` | refuse, no write |
| T3 | pool not 256-aligned in the index, or `pool + size` beyond the raw allocation | refuse |
| T4 | wrong `mgmt_size` or `pool_raw_size` | refuse |
| T5 | range freed (`gen_pool_has_addr` false) | refuse |
| T6 | `FMFP_EXTC.INV0` set, `inv0_faulted`, `FMFP_PS.STL`, any `FMFP_TSn.STL` | refuse before disable |
| T7 | `fman_port_disable` returns `-EBUSY` | re-enable, no write |
| T8 | SYNC `-ETIMEDOUT`, `-EBUSY`, `-ESHUTDOWN` (`ehash_sync_inject`) | re-enable, no write, latch as `fman.c` defines |
| T9 | readback mismatch on one pool byte, one index byte, `+0x58` | `fe_port_faulted`, RX disabled, `-EIO` |
| T10 | port already faulted | refuse |
| T11 | layout regression: tnums 16, index `0x56500`, pool `0x54400` | W1 starts at `0x54400`, not `0x54500` |
| R1 | readmit, retry returns `0` / `-ENOENT` / `-ESTALE` | orphan released |
| R2 | readmit, retry returns `-ETIMEDOUT` or `inv0_faulted` | orphan held |
| R3 | emergency slot | never released |

T1-T11 and the D3 injection cases run in `tests/dut/fman_port_recover.c`
against the generated `fman_pcd.c` body (`bin/test-fman-port-recover.py`,
also run by `ci-setup-kernel.sh` after `F-356`); T9 corrupts each of the 21
writes in turn. `tests/fman_port_recover_offset.py` runs T11 and the
harness on a synthetic `F-291` tree. R1-R3 are the `readmit` case of
`tests/fdo_fe_orphan.py`.

## 8. Cold-board proof sequence

Operator-run on a cold-booted DUT, `eth3` only (never `eth0`, no flood). Each
step is one command, and its output is read before the next.

1. Cold power cycle. Record `boot_id`, `pcd-snapshot`, MURAM used, BMan
   free counts, FQ counts, `fe_port` index bytes for `eth3`.
2. Read-only applicability check on the healthy port: expect refusal by A5
   (not depleted) with no write.
3. Enable `fe_port_recover` and write `deplete <port>` to the `fe_recover`
   debugfs node (decision D3); no traffic is needed. Capture A1-A5.
4. If A1-A4 refuse, stop: this is the wedge class, and a cold boot is
   required. Record it and do not retry.
5. Run recovery once (`<port>` to `fe_recover`), read dmesg and the index
   bytes (cursor `0x04`, pool offset, `00..0f`, `ff`), `+0x54` and `+0x58`.
6. Pings over `eth3` pass. Offloaded flow HITs resume in `fe_ehash_stats`.
7. MURAM used, BMan and FQ counts equal step 1.
8. Repeat steps 3-7 five times in the same boot, then cold-cycle and repeat
   once.
9. W4-3 (run in order before final cold boot):
   - **9a (R1 — transient non-INV0 barrier failure):** with `ehash_hc_sync_inject=1` (`F-361`), delete one offloaded flow to quarantine its generation and create an orphan without poisoning `inv0_faulted`. Confirm orphan held and no repeated dmesg retry storm. Write `1` to `fdo.fe_orphan_readmit`; expect `readmitted=1`, orphan count `0`, GC finalizes the flow cleanly, the key is re-publishable, and MURAM is flat.
   - **9b (R2 — fail-closed `INV0` latch, last before cold boot):** with `ehash_sync_inject=1` (`F-282`/`F-293`), delete one offloaded flow to latch `inv0_faulted` and create an orphan. Write `1` to `fdo.fe_orphan_readmit`; expect `readmitted=0` (orphan stays held), re-publication refused (`-ESHUTDOWN`), no repeated dmesg retry storm, and a cold boot clears the fault.

Any warm reboot voids the run. Report every result as cold.

## 9. Evidence

Qdrant (memory):

- 2026-11-06: 0163 formula lands 256 B late (index `0x56500`, pool `0x54400`,
  formula `0x54500`). Allocations are not contiguous. Do not run
  `fe_recover` until ownership and hardware exclusion are proven.
- 2026-11-06 (`F-291`): a `gen_pool` range check is not ownership. Readback
  or a 5 ms delay is not walker quiescence.
- 2026-08-15: `fe_disengage_full` oopsed inactive and hung active.
- 2026-11-04 (`F-274`/`F-277`): BMI/QMI busy clear does not prove ehash
  walker drain.
- 2026-11-07, 2026-11-08 (`F-307`, `.185`, cold): completed `INV0` SYNC is
  the DDR ehash reclamation barrier (single record kept 1000, inflight 465,
  late 0; chained bucket `0x507f`, inflight 733, late 0). Port-disable
  quiescence and the `F-269` natural-timeout path stay open.
- 2026-11-05: `INV0` max polls rise from 1 to 17 under traffic.
  `ehash_sync_inject=3` quarantine and recover verified on silicon.
- 2026-10-07: wedges show `FMFP_EXTC=0x80000000`, `FMFP_PS=0x80800000`,
  frozen `FMFP_TS`. The eth4 pool at `0x54900` was all zero. `FMFP_DRA`
  (FPM `+0xC0`) is a write.
- 2026-12-04: whole-FMan wedge, all ports at `ts 0x00990004`, QMan/BMan not
  starved.
- 2026-12-22: a single `FMBM_RST.BSY` zero on an enabled RX port is not a
  drain proof.

Qdrant (NXP manuals, LS1046ADPAARM):

- 5.5.4.5.2 p.575: `FMBM_RST` per-port `+0x0004`, `BSY` bit 0.
- 5.7.3.14 p.760: `FMFP_EXTC` `+0x074`, `INVn` set by software, cleared by
  FMan after execution.
- 5.7.3.25 p.773: `FMFP_PSn` `+0x100 + x*4`, `STL` bit 8 (not set by
  breakpoint or whole-FMan halt).
- 5.7.3.38 p.783: `FMFP_TSn` `+0x400 + x*4`, `STL` bit 6, `PRK` 7, `INEX` 8,
  `EXEC` 9, `SYNC` 11.
- 5.6.3.2.5 p.721: `FMQM_GS` `BSY_DF`/`BSY_EF`.

Code (assembled tree, `drivers/net/ethernet/freescale/fman/`):

- `fman_pcd.c:666-669` constants, `:707-720` port record, `:737-873` arm,
  `:879-975` delete, `:3113` teardown SYNC, `:3886-3975` delete quarantine,
  `:8089-8098` `F-291` refusal.
- `fman.c:2771-2810` `fman_fpm_extc_sync`.
- `fman_port.c:3321-3392` `fman_port_disable`.
- `kernel/fdo/oot-modules/fdo/fdo_flow_offload.c:3193-3320` orphans.
- Specs: `arch/fman-microcode-210-programming-reference.md` §10.5, §5.3.4;
  `specs/fman-keygen-flow-key-spec.md:772`.

## 10. Decisions (approved)

| # | Decision | Outcome |
|---|---|---|
| D1 | MURAM write set W1-W5 | Approved. Every byte is inside an allocation proven owned by checks 3.2(2)-(6), and the set matches the arm-time writes. |
| D2 | `FMFP_DRA` write to attribute stalled tasks | Declined. Any stalled task refuses; that costs only a cold boot in a case that already needs one. |
| D3 | Depletion induction for the board proof | `deplete <port>` on the `fe_recover` debugfs node: with `fe_port_recover=1`, on an owned port whose `+0x58` is zero, writes `+0x58 = 1` and reads it back (`-EEXIST` if already non-zero). It proves only the recovery path, not recovery from real exhaustion; W4-2 claims only the injected case until a natural few-packet reproduction exists. |
| D4 | Default | `fe_port_recover=0`; readmit runs only on an explicit `fe_orphan_readmit` write. Default on only in a separate commit after section 8 passes on two cold boots. |
| D5 | Park the port's KeyGen scheme | Not done. With `FMBM_RCFG.EN` clear no frame reaches KeyGen for the port. Revisit only if step 6 shows misdirected frames. |
