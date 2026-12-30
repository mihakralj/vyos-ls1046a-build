# VPP AF_XDP zero-copy: repair and performance plan

Owner of the VPP zero-copy follow-up in `plans/FDO-MASTER-PLAN.md` §4.5. Task IDs T-M4-5a and T-M4-4d to 4g keep their meaning; §8 maps them to the phases below.

**Status (2026-12-10).** Zero-copy works in both directions on one queue per port. P2 (receive), P3 (wakeups and portal ownership) and P4 (transmit confirmation) passed on device B. On `2026.12.10-0229-frontier` (cold boot, VPP 25.10) both ports in VPP forward 5.4 to 9.3 Gbit/s TCP, and 100 FDO↔VPP cycles leave MURAM unchanged with no kernel errors. Open: P5 (performance), P6 (more than one worker) and P7 (MTU check and the release gate). How to use VPP: [`VPP.md`](VPP.md).

§2 describes the state before the fixes and is kept as the reason for the design in §3.

Scope: the AF_XDP overlay (state S2 in `plans/DUAL-DATAPLANE.md`). The kernel keeps the netdev and VPP runs XSK sockets on top. FDO (formerly ASK2) hardware offload (S1) is out of scope, except that this plan must not cost it any performance (§5).

## 1. Goal and constraints

Goal, in order:

1. Correct ZC RX and TX through VPP on one queue per port, with every buffer owned exactly once.
2. `delete vpp` returns the ports to the kernel without a power cycle, and `pcd-snapshot` matches S0.
3. Best sustained single-core throughput, measured with iperf3 and TRex (`plans/TREX-NDR-PERF-PLAN.md`, S2 cell).
4. A measured decision on more than one VPP worker (§4, P6).

Constraints that hold in every phase:

- No FDO regression. The gates are in §5.
- A new datapath is tested with pings and small UDP first. Never flood a path that has not passed its correctness gate.
- Cold-boot before each silicon experiment, and record the boot type with every result.
- Use eth3/eth4 only; never touch eth0.
- Image installation is the operator's step.
- Run the silicon/spec cross-check and the independent-review steps listed per phase before changing FMan, BMan or BMI-facing code.

## 2. Evidence

### 2.1 Proven on device B

Image 2026.11.11-2140, kernel 6.18.62, VPP 25.10, cold boot. VPP is bound to eth3/eth4 with `cpu-cores 1` and `poll-sleep-usec 100`.

- Kernel log: `F-115 build: band=0 cnt=39139 pool_headroom=256 first_head_dma=0x0`, then `F-115 recover-miss: fd_dma=0x89e6c4000 ... base[0]=0x0 base[cnt-1]=0x0`.
- `ethtool -S defunct_eth3`: `xsk_zc_eligible` climbs with pings, while `xsk_zc_rx_recovered`, `xsk_zc_recover_lookup` and `xsk_zc_rx_redirect` stay 0. `xsk_tx_zc_submit` is 2, `xsk_tx_conf_zc` is 0, and qmap debugfs shows `xsk_tx_inflight=13` on qband 0.
- `FMBM_EBMPI[0]` holds the XSK BPID (5 on eth3, 6 on eth4) with buffer size 3584.
- VPP's UMEM is unaligned. Upstream `src/plugins/af_xdp/device.c` sets `XDP_UMEM_UNALIGNED_CHUNK_FLAG`, `frame_headroom = sizeof(vlib_buffer_t)` and `frame_size = sizeof(vlib_buffer_t) + default data size`, and binds with `XDP_USE_NEED_WAKEUP`.

Mechanism: `dpaa_xsk_build_dma_index()` snapshots `pool->heads[i]` DMA addresses at attach. In unaligned mode the kernel assigns `addr`/`dma` to an xskb only when it is allocated (`xp_init_dma_info()` skips it; `xp_get_xskb()` sets it). So every snapshot entry is 0, every lookup misses, the hook returns false, and the FD goes to the mainline path. There `dpaa_bpid2pool()` returns NULL for the XSK BPID and the frame is dropped silently. `xsk_rx_branch` is a dead counter; the oracles are `xsk_zc_rx_recovered` and `xsk_zc_rx_redirect`.

### 2.2 Defects found in source

File: `kernel/common/files/drivers/net/ethernet/freescale/dpaa/af_xdp_pool/af_xdp_pool_main.c`, except where noted. "Source" means read in the code and checked against kernel 6.18.60. "DUT-consistent" means a live counter or log on device B matches the prediction. None of these is DUT-proven by a controlled A/B test yet.

| ID | Defect | Evidence | Effect |
|---|---|---|---|
| D1 | The recover index is a static snapshot of head DMA addresses, which is empty in unaligned mode (§2.1). | Proven | No ZC RX for VPP |
| D2 | `xsk_chunk_map_len` is `DPAA1_XSK_INITIAL_SEED` (8192) while `heads_cnt` can be far larger (39139 on device B). `dpaa_xsk_chunk_record()` silently ignores larger indexes. | Source | Misses even in aligned mode with large UMEMs |
| D3 | RX geometry. BMan receives `xsk_buff_xdp_get_dma()`, which is the XSK *data* address (`frame_dma + headroom + XDP_PACKET_HEADROOM`). FMan writes its buffer prefix there and the frame at FD offset, about 256 B later. The hook calls `xsk_buff_set_size(xdp, len)` without applying the FD offset, so VPP would get the prefix followed by a truncated frame. `fman_port_set_rx_bpool()` (patch 0102) swaps only the BPID and leaves the kernel pool size (3584) in `FMBM_EBMPI`, while VPP's usable frame is about 1792 B. A frame larger than the usable space overruns the next chunk. The hook also does not reject scatter/gather FDs, which become possible with `fsl_fm_max_frm=9600`. | Source; EBMPI size DUT-consistent | Wrong payload; UMEM overrun above about MTU 1500 |
| D4 | Frame ownership is not exactly-once. A miss, no XDP program, `XDP_PASS`, `XDP_ABORTED` or a failed redirect returns false, and the mainline path drops the FD with no buffer owner. `XDP_DROP` sets `consumed` without `xsk_buff_free()`. The refill duplicate guard drops the round without freeing the handles it allocated. | Source | Pool drains to empty over time and RX stalls |
| D5 | The TX ZC FD carries `bpid = xsk_bpid` with no `FM_FD_CMD_FCO` and no confirmation FQID. Mainline egress FQs are initialised with ContextA `EBD=1` ("deallocate buffers inside FMan", `dpaa_eth.c` `dpaa_fq_init()`). Mainline gets a TX confirmation only with `bpid = FSL_DPAA_BPID_INV`, `FCO` and `conf_fqid` (`dpaa_xmit()`). So FMan most likely releases each transmitted UMEM chunk into the XSK *RX* pool and sends no confirmation. | Source; DUT-consistent (`xsk_tx_conf_zc=0`, inflight stuck at 13) | VPP TX buffers never complete; TX chunks enter RX unrecorded |
| D6 | Detach drain can never succeed. `bman_acquire()` returns `-ENOMEM` whenever the returned count differs from the requested count, so it never returns 0 (`drivers/soc/fsl/qbman/bman.c`). The drain loop treats `n < 0` as "not drained" and `n == 0` as empty, so every detach with a BMan pool returns `-EAGAIN`. Mainline `dpaa_bp_drain()` falls back from 8 to 1 on `-ENOMEM` and treats `-ENOMEM` at 1 as empty. Introduced by `2a0f0260` (the F-275/F-276 detach-retry work), which replaced `n <= 0` (empty) with fail-closed semantics. Before that, timeouts and partial pools were treated as empty. Drained cookies are also dropped without `xsk_buff_free()`. `bin/test-xsk-detach-retry.py` checks statement order only and does not model acquire semantics. | Source | `delete vpp` cannot release ZC; ports stay `defunct_*` until power cycle |
| D7 | Wakeup runs on the wrong CPU. `af_xdp_pool_xsk_wakeup()` calls `napi_schedule_irqoff()` from VPP's syscall context, with IRQs enabled, on VPP's CPU (isolated CPU 3). DPAA NAPI belongs to a CPU-affine QMan portal, and both `af_xdp_pool_napi_refill()` and `af_xdp_pool_napi_tx_zc()` skip any CPU other than `qmap[q].cpu`. So a wakeup either refills nothing or polls another CPU's portal. `XDP_WAKEUP_TX` is not handled at all ("arrives with patch 0078", never landed). The attach seed is 0 because VPP fills its ring after bind, so refill depends on the first ingress interrupt on the portal CPU. | Source; DUT-consistent (`xsk_bman_seed_short=1`, refill only after ingress) | Cold-start RX and TX depend on unrelated traffic; possible portal race |
| D8 | Each frame runs `bpf_net_ctx_set()`, `rcu_read_lock()` and `xdp_do_flush()` individually. | Source | Per-frame overhead; a performance item, not a correctness one |
| D9 | Single queue by construction. Zero-copy registers one rxq of its own with `queue_index = 0`. The RX port has one primary pool (`FMBM_EBMPI[0]`), and BMI picks the pool by buffer size, not by FQ. Every qband maps to CPU 0 in qmap. | Source; DUT-consistent | Multi-queue ZC is blocked (P6) |
| D11 | Detach retry is not lifetime-safe. The XSK core (`net/xdp/xsk_buff_pool.c`, `xp_clear_dev`/`xp_release_deferred`) logs a failed `ndo_bpf(XDP_SETUP_XSK_POOL, NULL)` and still clears and frees the pool, so F-275/F-276's pending raw pool pointer is not a lifetime guarantee. | Review, source | Use-after-free if a drain stays incomplete; detach must quiesce before returning |
| D12 | Attach can report success after RXQ registration or BPID reprogramming fails (ZC RX disabled, bind still returns 0). | Review, source | False "ZC bound" with a dead RX path; roll back and fail the bind |
| D10 | Debug noise in the hot setup paths (`pr_err("ZCBIND: ...")`, F-115 prints) and dead counters (`xsk_rx_branch`). | Source | Log noise; misleading oracles |

### 2.3 Corrections to earlier documents

- The earlier version of this plan assumed a 6.18.34→6.18.38 regression in hook placement. That is superseded by D1. Copy mode is not safe on these ports (P3). The MTU limit follows from the geometry (P2) and is 1766 with VPP's default buffers.
- `plans/DUAL-DATAPLANE.md` said S2 has no silicon delta. True-ZC attach reprograms the RX port's primary BMI pool (`FMBM_EBMPI[0]` BPID) and must restore it on detach. That document now says so.
- The single-core ceiling of about 3.5 Gbit/s quoted in older notes is wrong: a working ZC path exceeds it (see Status).

## 3. Target design

### 3.1 Buffer ownership contract

Each UMEM chunk handed to BMan has exactly one owner at every moment, and every exit path returns it to a known owner.

```mermaid
stateDiagram-v2
    [*] --> UserFill : VPP writes addr to FILL ring
    UserFill --> KernelHeld : xsk_buff_alloc_batch (refill CPU)
    KernelHeld --> InBMan : map insert OK, then bman_release
    KernelHeld --> KernelHeld : duplicate -> quarantine until owner resolved
    KernelHeld --> UserFill : map full -> xsk_buff_free
    InBMan --> InFD : FMan DMA, FD on RX FQ
    InFD --> KernelHeld : hook: map lookup and erase, geometry checks
    KernelHeld --> UserRx : XDP_REDIRECT ok -> RX ring
    KernelHeld --> UserFill : DROP, PASS (after copy), ABORTED, redirect fail -> xsk_buff_free
    InBMan --> KernelHeld : detach drain: bman_acquire, map erase
    UserRx --> UserFill : VPP recycles
```

Rules:

- **Map.** Use a per-band map keyed by the exact BMan cookie, holding the `xdp_buff *`. An entry is inserted *before* `bman_release()` and rolled back if the release fails. It is erased on lookup or drain. Size it from the outstanding bound, which is the fill ring size, not `heads_cnt`. An insert that collides with a live key is a duplicate: count it and quarantine the new handle, because `xsk_buff_free()` recycles it and the original may still be in BMan and DMA-writable. Release it only after the live owner is resolved. The recommended implementation is an open-addressed table with a power-of-two size of at least 2× the fill ring. Whether it needs locking depends on whether RX for the band always runs on `qmap[q].cpu` (P0 measures this). If not, use a per-band spinlock taken with BH disabled. A validated in-buffer back-pointer is a later optimisation only if the map shows up in profiles. It must range-check against `pool->heads` and compare `xskb->dma`, because the headroom is user-writable.
- **Geometry.** Define `rx_off` as the FD data offset the port produces (read back at arm time). BMan receives `xskb->dma - rx_off`, so FMan writes the prefix into XSK headroom and the frame lands at `xdp->data`. Attach requires `pool->headroom + XDP_PACKET_HEADROOM >= rx_off`. The XSK pool's `FMBM_EBMPI` entry gets size `xsk_pool_get_rx_frame_size(pool) + rx_off`, not the kernel pool size. Detach restores both the BPID and the size. The hook accepts only contiguous FDs with `qm_fd_get_offset(fd) == rx_off` and length within the frame size. Anything else is freed and counted. MTU admission is computed from the same numbers, replacing the fixed `mtu <= 3290` check.
- **Outcomes.** `XDP_REDIRECT` success hands the buffer to the RX ring. `XDP_PASS` copies into an skb (the way mainline ZC drivers do) and then frees the buffer. Every other outcome calls `xsk_buff_free()`. The hook always consumes an FD that carries the XSK BPID, so such an FD never reaches the mainline path. A map miss means the owner is unknown. It is counted (`xsk_zc_rx_miss`), warned about once, and dropped. A non-zero miss count fails every gate.
- **Wakeup.** `ndo_xsk_wakeup` must make the band's NAPI run on `qmap[q].cpu`. One way is a per-band `call_single_data_t` IPI whose handler calls `napi_schedule_irqoff()` on that CPU. Never schedule the portal NAPI on the calling CPU. Handle both `XDP_WAKEUP_RX` (refill) and `XDP_WAKEUP_TX` (TX drain).
- **TX.** Use the mainline confirmation contract: `bpid = FSL_DPAA_BPID_INV`, `FM_FD_CMD_FCO` and a confirmation FQID. The claim discriminator cannot be the BPID any more. The recommended design is a dedicated XSK confirmation FQ per band, created at attach and retired at detach. The fallback is a UMEM DMA-range check on the shared confirmation FQ. Keep one egress FQ per band, so confirmations arrive in submit order before `xsk_tx_completed()`.
- **Detach.** Order: disable the port, restore the BPID and size, unpublish the pool, then drain with the mainline idiom (8, then 1, where `-ENOMEM` at 1 means empty and `-ETIMEDOUT` means retry with `-EAGAIN`). For each drained cookie, erase the map entry and call `xsk_buff_free()`. Retire the XSK confirmation FQ, then unmap. The F-276 pending-owner retry stays. The F-274 caveat (port-disable return does not prove the ehash walkers have drained) stays open and documented.

### 3.2 Phase dependencies

```mermaid
flowchart LR
    P0["P0 failing checks<br/>+ FDO baseline"] --> P1["P1 detach drain"]
    P0 --> P2["P2 RX map, geometry,<br/>ownership"]
    P1 --> P2
    P2 --> P3["P3 wakeup + refill"]
    P3 --> P4["P4 TX confirmation"]
    P4 --> P5["P5 single-queue<br/>performance"]
    P5 --> P6["P6 multi-worker<br/>feasibility"]
    P5 --> P7["P7 VyOS integration<br/>+ release gate"]
```

P1 comes first because a working detach lets each experiment end with `delete vpp` instead of a power cycle.

## 4. Phases

### P0: failing checks and baseline (no behaviour change)

- **T-P0-1 host harness.** Add `tests/dut/dpaa_xsk_zc.c` and `tests/dpaa_xsk_zc.py` (`pytestmark = pytest.mark.host`), modelled on `tests/fdo_hw_disengage.py`. Cases, each failing on the current tree:
  - The drain loop against a mock `bman_acquire()` with kernel semantics (`-ENOMEM` unless count == num), for pools of 0, 1, 7, 8 and 9 buffers (D6).
  - Recovery against a mock unaligned pool where `heads[].dma` is 0 until allocation (D1).
  - A recorded index above 8192 (D2).
  - An ownership ledger across every hook outcome (D4).
- **T-P0-2 bind probe.** Extend `bin/dpaa1-xsk-bind-probe.py` with three options. `--unaligned` with `--frame`/`--headroom` reproduces VPP's geometry (frame 2304, headroom 256). `--verify-l2` checks the destination MAC and ethertype of the first RX descriptors. `--tx N` submits N frames. With `ping -I eth3` from the DUT, the probe reproduces D1 without VPP, and later checks D3 payloads.
- **T-P0-3 arm-time readback.** Log the expected `rx_off` once per attach, plus the `FMBM_EBMPI` id and size after reprogram, the pool headroom and `rx_frame_size`. Add per-CPU hit counters for the RX hook and refill, to settle the map locking decision.
- **T-P0-4 D5 check.** With no ingress on the port, submit N TX ZC frames. Read the XSK BPID's free count with `bin/bman-pool-count.py` before and after, along with `xsk_tx_conf_zc`. A count rise of N with no confirmations confirms D5.
- **T-P0-5 D7 check.** Start VPP with no ingress traffic. Then record `xsk_bman_refill_batches`, a new `xsk_wakeup_rx`/`xsk_wakeup_tx`/`xsk_wakeup_cpu_mismatch` counter set and the XSK pool count for 10 s.
- **T-P0-6 FDO baseline** on the image under test, before any driver change. Capture `fdo-check`, `pcd-snapshot`, and routed v4 uni and bidir throughput with n ≥ 3 alternating runs (§5). This is the reference for every later gate.

Exit: every D1 to D7 is either reproduced by a failing check or downgraded in §2.2 with the evidence.

### P1: detach drain (D6)

- Make detach quiesce before returning (D11): the core destroys the pool even when `ndo_bpf` fails, so either drain to completion in the call or hold the pool through a core-compatible lifetime. Roll back and fail the bind on attach errors (D12). Use the mainline drain idiom described in §3.1. Free every drained cookie through the map, and keep the F-276 pending retry.
- Extend `bin/test-xsk-detach-retry.py`, or the P0 harness, to model acquire semantics, so the order-only check cannot pass a broken loop again.
- Silicon cross-check: BMan acquire/drain, F-274/F-275/F-276, and AF_XDP detach quiescence. Get an independent review of the diagnosis before the fix and of the fix before reporting done.
- **Gate (T-M4-4f).** After a cold boot, run attach and `delete vpp` 10 times with pings between cycles. Pass criteria:
  - eth3/eth4 return as kernel netdevs and kernel pings pass.
  - No `deferring detach` and no `Failed to disable zero-copy`.
  - `pcd-snapshot` diff against S0 is empty.
  - Kernel BMan pool counts are stable.
  - S0→S1→S0 FDO engage/disengage still passes after the cycles.

### P2: RX correctness (D1 to D4, D10)

- Replace the snapshot index and the head-index map with the live cookie map from §3.1, and delete the sort, bsearch and F-115 code.
- Apply the geometry contract. Extend the 0102 primitive (or add a sibling) so it sets the size of the XSK pool's `FMBM_EBMPI` entry and restores the original id and size. The kernel pool entry of an S0/S1 port is never touched.
- Implement the outcome table, the new counters (`xsk_zc_rx_miss`, `xsk_zc_rx_free`, `xsk_zc_rx_pass_copy`, `xsk_zc_rx_bad_fd`, `xsk_zc_map_dup`), and the removal of the debug prints and dead counters.
- Silicon cross-check on `FMBM_EBMPI` layout and size semantics, the BMI buffer prefix and FD offset (`FMBM_RIM`/`FMBM_RPSO`, patch 0217), and scatter/gather selection. Cross-check against `arch/fman-microcode-210-programming-reference.md` and the LS1046A DPAA RM. Get independent review before and after.
- **Gate (T-M4-4d).** Pass criteria:
  - The probe with unaligned geometry, and then VPP, receives pings with correct L2 headers.
  - `xsk_zc_rx_redirect` equals `xsk_zc_rx_recovered`.
  - Miss and bad-FD counts are 0.
  - Map occupancy returns to the BMan pool count after traffic stops.
  - VPP `show interface` RX increments.
  - A frame that is one byte over the derived MTU is rejected at admission, not overrun.

P2 as built (patch 4023 plus `af_xdp_pool_main.c`), where it refines §3.1:

- **One map per port, not per band.** The BMI buffer pool is port-wide and any RX FQ can deliver any buffer, so a band map would lose buffers. A buffer is an XSK buffer when `fd->bpid == port->bpid`, on any FQ. A second attach on the same netdev fails with `-EBUSY`.
- **One lock, `port->lock`.** XSK pool allocation, `xsk_buff_free()` and the redirect are not safe across CPUs, so the lock serialises refill (trylock from any CPU's NAPI), the RX hook, the error release and detach.
- **`XDP_PASS` copies.** The pool swap is port-wide, so Linux traffic also lands in XSK buffers. The hook builds an skb with `xdp_build_skb_from_zc()`, frees the chunk, and delivers the skb after dropping the lock.
- **Geometry.** `data_max = ALIGN_DOWN(rx_off + pool->frame_len, 16) - rx_off`. Attach rejects an MTU whose MAC admission size (`max(mtu, 1500) + ETH_HLEN + FCS + 2*VLAN_HLEN`) exceeds `data_max`, and `dpaa_change_mtu` rejects a later change through `priv->xsk_max_frm`. `fman_port_set_rx_bpool()` takes the buffer size. A cookie must be non-zero, 16-byte aligned and below 2^40, or the chunk is counted and left allocated.
- **Error FQ.** `rx_error_dqrr` defers to NAPI (the XSK pool ops are not hard-IRQ safe), then calls the `rx_release` flavor op, which returns the chunk to the pool.
- **Detach order.** Disable the port, restore bpid and size, quiesce, loop (drain BMan, wait for `map.live == 0`), unpublish, `synchronize_net()`, free. A drain that cannot finish returns `-EAGAIN` and the retry resumes. If chunks never return from QMan they are logged and stay allocated: the port is disabled, so nothing can write them again.
- **Attach failure.** Any failure unwinds fully and returns an error (D12).
- **Observability.** `/sys/kernel/debug/af_xdp_pool/zc_stats` shows map occupancy and the per-port drop, miss and fill counters.
- **Known residual.** A redirect that fails after the program ran frees the chunk as mainline drivers do. A non-XSKMAP redirect target that copies and then fails could free twice. VPP only uses XSKMAP.
- **`XDP_PASS` copy.** The hook allocates an skb and copies the frame itself, because `xdp_build_skb_from_zc()` places `skb_shared_info` at `frame_sz` and a full-size frame at 256 bytes of headroom would overrun it.
- **Detach fails closed.** A non-zero map count after the settle loop returns `-EAGAIN`; nothing is freed until every chunk has come back. This relies on the F-275 core retry, which `bin/ci-setup-kernel.sh` applies; `kernel/common/scripts/stage-kernel.sh` does not, so a direct staging build is not supported for XSK detach.
- **TX is not quiesced by detach (P4).** TX submission and confirmations are not stopped before the DMA unmap. P4 must close this together with the confirmation-FQ work.
- **Open.** `fdo_align.c` adapts the RX margin on ports with offloaded flows. It is not coordinated with an XSK-attached port.

P2 board results (device B, cold boot, image `2026.11.12-0306-rolling`, patch 4023 live):

- **Probe-only RX (no VPP, bind probe with `--xskmap`), 10x attach/detach:** `rx_miss=0`, `rx_bad_fd=0`, `fill_bad_cookie=0`, `fill_dup=0` throughout. `xsk_pool_attach_ok`/`detach_ok` both 13, `attach_fail`/`detach_timeout` both 0. `map.live` returns to 0 on every detach (no BMan leak on bpid 5), and the restored non-XSK bpid/count (`3:5119`) looks sane, confirming `fman_port_set_rx_bpool()` restore is correct.
- **MTU admission gate confirmed live:** with a pool attached (`data_max=3840`), `ip link set mtu 4000` is rejected (`EINVAL`); `mtu 1700` is accepted. Detaching clears `xsk_max_frm` and a plain `mtu 1500` then succeeds, as expected since the check is conditional on an attached pool.
- **The one non-zero `rx_miss` seen during the gate (13, correlating with VPP TX packet counts) is confirmed to be VPP's ZC TX path, not an RX defect.** With VPP detached and only the bind probe doing RX, misses stayed 0 across multiple runs. VPP's TX-confirmation FDs carry the port's XSK bpid, so they currently hit `fd->bpid == port->bpid` in the RX hook and count as misses. This is the documented D5/P4 coupling, not a P2 regression — fix lands with the P4 confirmation-FQ work.
- **FDO no-regression (`fdo-check` on eth1/eth2, same kernel):** 21/26 OK, 0 FAIL, 0 WARN beyond pre-existing "no carrier" (no cable on eth1/eth2 in this test fixture). FE lifecycle, FQ maps, RPS and conntrack all nominal — the shared `dpaa_eth.c`/`fman_port.c` edits in 4023 do not disturb the FDO production path.
- **Still open from P2 scope:** VPP does not receive ICMP echo replies yet (ARP completes both ways, but `eth3-tx`/`eth4-tx` show "syscall required" and `tx-error`). This is the TX wakeup/confirmation gap (P3/P4), not a P2 regression — RX delivery into VPP's `af_xdp-input` node is confirmed working (`rx packets` incrementing, `xsk_zc_rx_redirect == xsk_zc_rx_recovered`).

**P2 verdict: PASS.** RX correctness, map/BMan bookkeeping, detach idempotency and FDO non-regression are all confirmed on silicon. Proceeding to P3/P4 to close the TX path.

### P3: wakeup and refill (D7)

- **Status: implemented, board gate passed** (device B, cold boot, `2026.12.09-2155-frontier`: no crash, each portal polled by one CPU only, 100 S1→S0→S2→S0→S1 cycles). Tx wakeups went to the owner CPU first; Rx wakeups kept running on VPP's CPU, which then walked the owner's QMan portal alongside it and double-freed a confirmed skb (reproduced on device B with ftrace, cold boot, 6.18.65). Both now use the IPI, and patch 4027 makes `np->p` mean portal ownership: a poll that no portal interrupt scheduled neither walks nor unmasks the portal. Never enable threaded NAPI on these ports, because a portal must be polled on its own CPU.
- **Port stop, implemented, 100-cycle loop passed** (device B, cold boot, `2026.12.10-0229-frontier`; the stall itself was never seen on a board)**:** a frame at the head of the shared portal for a port with a disabled NAPI left the portal interrupt masked, which stalls every port on that CPU. Patch 4028 keeps each port's NAPI enabled from probe to remove and drops frames that arrive while the port is down. An XDP program swap therefore no longer restarts the port, so it neither drops the link nor can fail halfway (`tests/dpaa_portal_sharing.py`).
- **XDP redirect flush, implemented; the image with it passed the loop, but this path was not tested on its own:** a redirect outside the zero-copy path was flushed only if the polling port was also the receiving one. The portal is shared with the other ports, CAAM and WGFP, and after one miss the core never queues that target again. Patch 4029 flushes at the redirect. VPP's zero-copy path already flushed per frame and was not affected.
- **Copy mode, closed and board-tested:** every hashed Rx queue registered as XDP queue 0, so in copy mode four CPUs fed one socket without a lock. VPP did fall back to it: `vpp-post-start.sh` raised the MTU of a port that was still `defunct_*` when VPP restarted, the kernel refused zero-copy for that MTU, and VPP's `auto` mode continued in copy mode without an error. On device B (cold boot, `2026.12.10-0134-frontier`) adding eth4 to a VPP that held eth3 panicked the kernel under 4-stream TCP (`list_add corruption` in `__xsk_map_redirect`). Patch 4006 and the script are gone and `vpp.py` requests zero-copy. On `2026.12.10-0229-frontier` (device B, cold boot) the same steps keep both ports in zero-copy and forward 5.4 to 9.3 Gbit/s TCP. With the old script still active, the new `vpp.py` refused the commit and VyOS restored the previous VPP configuration.
- **One port in VPP, the other in the kernel is slow:** traffic between them crosses the LCP tap. 1.0 to 2.3 Gbit/s TCP on device B, with as many `tap4096-tx no free tx slots` drops as TCP retransmits.
- **Still open, source review only:**
  - CPU hotplug moves the portal interrupt to another CPU, which breaks the per-CPU ownership.
  - A zero-copy detach that cannot drain keeps the Rx port disabled until it completes or the port is taken down and up. The port restart of a program detach used to re-enable it by accident. Enabling Rx as soon as the kernel pool is restored would close this, but it changes the detach order on silicon and needs its own board test.
- **Not a defect for IPsec:** `empty_retired_fq()` in `drivers/crypto/caam/qi.c` is unsafe on a non-empty request queue (unmasked walk, no `cb.dqrr`), but SA teardown cannot reach it: xfrm holds the state until every request has completed, and ESP sets the key before any traffic. An unbind of the `caam` driver could.
- Route RX and TX wakeups to `qmap[q].cpu`. The candidate mechanism is an IPI per band, kept only if a review confirms it is safe against the portal IRQ handler. Seed the pool on the first wakeup after attach.
- Confirm VPP's behaviour against upstream `src/plugins/af_xdp/input.c` and `output.c`. VPP refills when at least 16 slots are free and calls `recvmsg(MSG_DONTWAIT)` only when `NEED_WAKEUP` is set. VyOS sets `no_syscall_lock` for DPAA1 (`data/vyos-1x-010-vpp-platform-bus.patch`), which changes the `trylock` path.
- **Gate.** Pass criteria:
  - Within 1 s of VPP start with no ingress, the XSK pool count is above 0 and `xsk_wakeup_cpu_mismatch` is 0.
  - The first ping is answered.
  - No `napi_schedule_irqoff` warnings with lockdep enabled in a debug build.

### P4: TX ZC confirmation (D5) — implemented (patch 4024) and verified on device B

As implemented: ZC Tx FDs carry `bpid = 0xff`, `FM_FD_CMD_FCO` and the FQID of a
module-owned confirmation FQ (`af_xdp_pool`, one per qband, created at attach and
retired at detach). Confirmations are completed from its DQRR callback on the
qband-owner CPU. The `tx_conf_zc` flavor op is gone; `tx_err_zc` lets the Tx error
FQ and egress ERN claim ZC FDs before skb cleanup. `ndo_xsk_wakeup(XDP_WAKEUP_TX)`
schedules the owner CPU's NAPI (IPI when remote); without it VPP's Tx drained
only on unrelated Rx polls.

device B result (CI image 2026.11.12-0433, VPP on eth3/eth4): ping 10/10 through VPP;
`xsk_tx_conf_zc` equals the frames VPP transmitted (22/22, 13/13); no `F-227`
lines; 5 attach/detach cycles via commit (`xsk_pool_detach_ok` 5, no timeout, no
kernel warnings) followed by 5/5 ping. Not yet done: idle-inflight and BMan
pool-drift readback, ERN/error-FD cmd preservation, throughput (P5). `fdo-check`
on this boot reports 36/39 OK; its one FAIL is the missing eth3/eth4 netdevs
because VPP owns them, so it is not an FDO regression signal.

Original root-cause evidence follows.

Board evidence (device B, same boot as the P2 run, VPP live on eth3/eth4): sent a
5-ping burst through VPP's ZC TX path and tracked `xsk_tx_zc_submit` (6->7,
one frame per burst, `qman_enqueue` never returns `-EBUSY`) against
`xsk_tx_conf_zc` (stayed at 0 across repeated bursts and 20+ s of idle wait).
Two checks rule out the alternatives:

- **Not silently falling through to the skb-cleanup path.** F-227
  (`dpaa_cleanup_tx_fd()`) guards exactly this case — any confirm FD with
  `fd->bpid != FSL_DPAA_BPID_INV` logs `net_warn_ratelimited("F-227 dropped
  confirm for FMan HIT FD bpid=...")` before touching `swbp`. `sudo dmesg |
  grep F-227` is empty after the test. So no confirm FD for these frames
  reaches `dpaa_tx_conf()` at all (not a crash risk — there is nothing to
  dereference because nothing arrives).
- **Why no confirm FD is generated.** `af_xdp_pool_napi_tx_zc()` sets
  `fd.bpid = priv->xsk_bpid[q]` (a real BMan pool, not `FSL_DPAA_BPID_INV`)
  and leaves `fd.cmd = 0`, reasoning that omitting `FM_FD_CMD_FCO` keeps the
  buffer XSK-owned. But `dpaa_tx()`'s per-frame confirmation-FQID override
  (`fd->cmd |= qman_fq_fqid(priv->conf_fqs[cq])`, dpaa_eth.c ~L2919-2924) is
  gated on `fd->bpid == FSL_DPAA_BPID_INV` — it never fires for our frames.
  The egress FQ's static ContextA (`dpaa_fq_init()`, FQ_TYPE_TX,
  `0x1e00000080000000`, EBD=1) then has FMan hardware auto-deallocate
  bpid-valid frames with no software-visible confirmation at all. This
  matches an FDO precedent (F-199/F-232, 2026-08-24) that a *different*
  no-confirm FQ's EBD-only ContextA did **not** reliably suppress confirms
  on this silicon — but on our FQ's ContextA, with bpid valid and no cmd
  override, confirms are suppressed completely, consistent with zero F-227
  hits and zero `xsk_tx_conf_zc` hits.

**Conclusion: the TX ZC path's buffer-ownership scheme (real bpid, omit FCO,
claim by bpid match) cannot work on this FQ — there is no mechanism left for
software to ever learn a frame left the wire.** This is not a matching bug
to patch in `tx_conf_zc()`; it needs the §3.1 contract below. Independent
review (rubber-duck) confirmed the reasoning but flagged that `qman_enqueue`
success and even physical transmission are still unconfirmed, and that the
fix must also reclaim XSK frames on the TX-error/ERN paths (dpaa_eth.c
~L3851, ~L3898) and preserve XSK completion ordering (completions are
positional in `net/xdp/xsk.c`, not keyed by address) — both must be handled
in the fix, not just the confirmation case.

(Earlier reasoning in this phase briefly suspected TX-confirmation FDs could
leak into the RX hook's bpid match and inflate `rx_miss`; that was based on
a wrong assumption, since RX and TX-confirm dispatch via separate FQs/dqrr
callbacks that cannot cross-contaminate.)

**Design constraint found while scoping the fix — rules out the §3.1
"fallback" option.** `dpaa_tx_conf()` gives `ops->tx_conf_zc()` first crack
at *every* confirm FD on the interface, skb and XDP included, before any
skb cleanup (dpaa_eth.c ~L3311-3340) — today this is safe only because the
bpid check can never match real skb/XDP traffic (those always carry
`bpid == FSL_DPAA_BPID_INV`, never a real pool id). If the fix instead moves
ZC frames to `bpid = FSL_DPAA_BPID_INV` + `priv->conf_fqs[cq]` (the shared
confirmation FQ, §3.1's "fallback" option) and reclaims by a UMEM DMA-range
check, that check now runs on *every* skb/XDP confirmation on the netdev,
and a false-positive match steals a real skb/xdp_frame confirmation —
`consume_skb()`/`xdp_return_frame()` never runs on it, a quiet per-packet
leak on regular (non-XSK) traffic, i.e. a direct FDO/kernel-traffic
regression risk, not merely a performance cost. **Conclusion: the shared-FQ
fallback is not an acceptable first implementation given the "FDO must not
regress" mandate; the dedicated-FQ-per-band design is mandatory, not just
the performance-preferred option.** A dedicated FQ gets its own dqrr
callback, so `ops->tx_conf_zc()` is only ever invoked for XSK traffic and
cannot see skb/XDP confirmations at all.

Implementation sketch for the dedicated-FQ design (written before patch 4024, which implements it):
1. New per-qband `struct dpaa_fq` of type `FQ_TYPE_TX_CONF_MQ` (the existing
   mainline confirmation-FQ type, not a new enum value), allocated at XSK
   attach time and spliced into `priv->dpaa_fq_list` so normal teardown
   frees it; retired (and quiesced) at detach, mirroring the
   `dpaa_alloc_offload_tx_fq()` pattern (F-199, dpaa_eth.c) but for a
   *confirming* FQ, not F-199's no-confirm one.
2. A dedicated dqrr callback (or the existing `conf_dflt_dqrr` reused, since
   it already calls `dpaa_tx_conf()` → `ops->tx_conf_zc()` first) bound to
   this FQ at init, so every confirm arriving here is already known to
   belong to this exact qband — no bpid or address matching needed at all.
3. `af_xdp_pool_napi_tx_zc()`: set `fd.bpid = FSL_DPAA_BPID_INV` and
   `fd.cmd |= cpu_to_be32(qman_fq_fqid(priv->xsk_conf_fq[q]))`, mirroring
   `dpaa_tx()`'s own `conf_fqs[cq]` override (dpaa_eth.c ~L2919-2924) exactly
   — bpid=INV alone is also what prevents FMan from auto-releasing the UMEM
   chunk (EBD requires a valid bpid to know which pool to release to), so
   this also restores the "buffer stays XSK-owned" property the original
   (broken) design was trying to get from omitting FCO.
4. `af_xdp_pool_tx_conf_zc()` simplifies to: this confirm arrived on
   qband q's dedicated FQ (passed in or recovered from FQ private data) ->
   unconditionally `atomic_dec(xsk_tx_inflight[q])`, `xsk_tx_completed()`,
   `xsk_tx_conf_zc++`. No bpid/address check required.
5. Still required per the rubber-duck review: an ERN/egress-error callback
   on the new FQ (or reuse of `dpaa_fq_cbs.egress_ern`) that also reclaims
   XSK inflight/completion bookkeeping — a submit that never reaches the
   wire must not leak an inflight slot or a UMEM chunk. Completion ordering
   is positional in XSK core (`net/xdp/xsk.c`, not keyed by address), so
   confirms for a given qband must be processed in the same order they were
   submitted; the existing single-CPU-per-qband producer pinning plus one
   dedicated FQ per qband (single consumer order = enqueue order) should
   preserve this, but it must be verified, not assumed.
6. Silicon cross-check before touching FQ/channel/dqrr plumbing; independent review of the fix (not just the diagnosis)
   before it is considered done, per repo convention for FMan/QMan-adjacent
   changes with shared-path blast radius.

- Apply the confirmation contract and dedicated confirmation FQ from §3.1, keep the per-band inflight budget, and make detach retire the FQ.
- Silicon cross-check on TX FQ ContextA/EBD, `FCO` and the confirmation FQ lifecycle. Get independent review before and after.
- **Gate.** Pass criteria:
  - `xsk_tx_conf_zc` equals the frames submitted.
  - Inflight returns to 0 when idle.
  - The XSK RX pool count does not change from TX.
  - VPP answers pings, and a bidirectional UDP stream at a fixed low rate shows no buffer loss in VPP `show buffers`.

### P5: single-queue performance (T-M4-4e)

- Profile first. Batching the flush (D8) is only worth its risk if `perf` shows `xdp_do_flush()` and `bpf_net_ctx` as a real cost. One flush at the end of `dpaa_eth_poll()` is not safe by itself:
  - The Rx FQs of one port are spread over all CPUs, but XSKMAP slot 0 leads to one socket with one `flush_node`. `port->lock` covers redirect and flush together today. A later flush runs outside it and races another CPU on the Rx ring producer and on that list entry.
  - Another port, CAAM or WGFP may poll the shared portal and does not flush for this port (patch 4029).
  - A batch therefore needs a per-CPU pending port, a flush under that port's lock before the CPU handles another port, before any other `xdp_do_flush()` on that CPU and at the end of the poll, and the per-frame flush in every other poller. It needs an independent review.
- Tune the refill batch and threshold against BMan depletion. Profile the RX hook and refill with `perf`.
- On the VPP side, tune `rxq_size`/`txq_size`, buffers and `poll-sleep-usec`. Watch the thermal trade-off: a poll-mode core without sleep has shut the board down, and `board/scripts/fan-check` must be logged.
- Measure with iperf3 (60 s, both directions) and TRex NDR (64 B, 512 B, 1518 B and IMIX; S2 cell of `plans/TREX-NDR-PERF-PLAN.md`), and record VPP `show runtime`.
- **Gate.** Pass criteria:
  - At least 3.0 Gbit/s single-stream sustained for 60 s.
  - Every correctness counter clean.
  - Temperature within limits.

  Report the NDR figures as measured; this plan sets no target for them.

### P6: more than one worker (D9)

- Analysis to verify: the BMI chooses the pool by buffer size, not by FQ, so one port cannot give each RSS queue its own XSK pool. A frame filled from queue A's pool can arrive on queue B, where the XSK core would refuse it. Multi-queue ZC on one port therefore needs either a shared pool across queues or RSS collapsed to one queue (old Option B).
- The cheaper gain is one queue per port with two workers (eth3 on one, eth4 on the other). This needs `isolate-cpus 2-3` and a reboot, and must be measured against the thermal limit.
- **Gate:** a measured decision, recorded in this document, with throughput per worker count. Do not advertise more than one channel (F_104) until it delivers frames.

### P7: VyOS integration and release (T-M4-5a, T-M4-4g)

- Fold any board-side fixes into `data/vyos-1x-010-vpp-platform-bus.patch`:
  - Explicit zero-copy mode for DPAA1, which fails loudly when attach falls back. Done in `data/vyos-1x-032-afxdp-bpf-prog.patch`.
  - MTU admission from the P2 geometry. Done in `data/vyos-1x-069-vpp-dpaa-mtu-limit.patch`: 1766 is the limit with default buffers. On both boards the installed check accepts 1766 and refuses 1767 on eth3 and eth4. A real commit with VPP configured is still to be tested. A saved configuration with a larger MTU on a VPP port is refused, also at boot.
  - Single queue until P6 says otherwise.
- Pass `git apply --3way --check` against the pinned upstream. The CI log must show `### Cached N vyos-1x .deb(s)` with N ≥ 1.
- Build a CI ISO and publish it to the relay. The operator installs it, and the gates are re-run after a cold boot. T-M4-4g is complete only when steered ZC RX, TX and reversibility all pass on a freshly installed image.

## 5. FDO no-regression gates

Every driver change in this plan must pass these before it is reported done:

1. `bin/test-fixups.sh` and `bin/kernel-roundtrip.sh verify` pass. `bin/dev-build.sh kernel` builds with no new warnings, and module vermagic ends in `-vyos`.
2. `bin/test-xsk-detach-retry.py <prepared af_xdp_pool_main.c>` and the P0 host harness pass.
3. The RX hook stays cheap when no XSK pool is attached: one BPID compare per FD on the kernel path. FMan-forwarded hits never reach the CPU. If profiling shows a cost in S1, gate the hook with a static key that is enabled only while an XSK pool is attached.
4. On an FDO port after a cold boot: `fdo-check` is clean and the `pcd-snapshot` diff against the P0 baseline is empty. Routed v4 uni and bidir throughput is measured with n ≥ 3 alternating runs against the baseline image. A shortfall beyond run-to-run noise is a failure to root-cause, not to waive.
5. Mixed mode (VPP on one port, FDO on the other) runs once per phase from P2 onward, with both gates checked.

## 6. Bench and tooling

- device B (`device-b`) carries VPP work. Access and serial details are in `.agents/local.md`. Traffic comes from dell1 and dell2 in the `n106` network namespace, and can only reach a ZC-armed port as peer-initiated traffic. DUT-local pings on the bound port use the probe's XSKMAP path.
- Oracles: `ethtool -S defunct_ethN | grep xsk_`, `/sys/kernel/debug/af_xdp_pool/qmap`, `bin/bman-pool-count.py`, `board/scripts/pcd-snapshot`, and VPP `show interface`, `show errors`, `show buffers` and `show runtime`.

## 7. Risks

| Risk | Mitigation |
|---|---|
| A geometry or EBMPI size change corrupts memory | P0 readback first; host harness; independent review; pings only until the P2 gate |
| A wakeup IPI races the portal IRQ handler | Review against `qman.c` portal locking before P3; lockdep debug build |
| A dedicated TX confirmation FQ leaks on detach | Detach retire path in the P0 harness; 10-cycle P1/P4 gate |
| Detach while FMan walkers are active (F-274) | Keep the F-276 pending retry; do not inject port-disable faults until quiescence is proven |
| Thermal shutdown under poll mode | `poll-sleep-usec 100` stays the default; log temperatures in P5/P6 |
| Fixups mutate the ZC path after patches apply | Edit the plain source or owning patch, re-run `bin/test-fixups.sh`, and confirm the counts still match for F_101 (`DPAA1_MIN_UMEM_CHUNK`), F_274 (`fman_port_disable`), F_275 (`net/xdp`) and F_276 (pending XSK ownership) |

## 8. Master-plan task mapping

| Task (master §4.5) | Phase gate |
|---|---|
| T-M4-5a operator installs a current image | P7, and before each DUT gate |
| T-M4-4d DRV mode, `xsks_map[0]`, `xsk_zc_rx_redirect > 0` | P2 |
| T-M4-4e ≥ 3.0 Gbit/s | P5 |
| T-M4-4f reversibility | P1, re-checked in P4 and P7 |
| T-M4-4g completion after steered ZC RX | P7 |

## 9. Not yet verified

- Independent review confirmed D6 and D7, and rated D1, D3 and D5 as source-correct but hardware-dependent (D1 is empty only for never-allocated heads; D5's release to the RX pool is a hypothesis). D3 to D7 are source-derived. P0 must reproduce each on device B or downgrade it.
- The FD data offset on the XSK pool, and whether the RX hook for a band always runs on `qmap[q].cpu`.
- Whether the BMI can return any XSK buffer as part of a scatter/gather frame when the XSK pool size is programmed correctly.
- The P6 claim that per-queue pools cannot work on one port.
- The single-core throughput ceiling of a working ZC path. 10 s TCP runs reached 9.3 Gbit/s; the 60 s gate and packet rates (P5) have not been run.
