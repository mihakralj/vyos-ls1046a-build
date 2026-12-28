# Frontier unified drop telemetry (T-FR-X5)

This spec defines the read-only counter model behind `frontier-telemetry`
(`board/scripts/frontier-telemetry.py`, installed as
`/usr/local/bin/frontier-telemetry`). It covers the userspace half of
`T-FR-X5` in `plans/FDO-MASTER-PLAN.md`: one model for drop, offload-fallback,
crypto-fault and SFP DOM counters, collected from existing kernel surfaces and
exported as Prometheus text or JSON for VyView (`specs/vyview-readonly-contract.md`).

## Scope and invariants

- Read-only. The collector opens files only for reading, never writes sysfs,
  debugfs, registers, MURAM or `/dev/mem`, and runs only the allowlisted
  commands `tc -s -j qdisc show` and `devlink -s -j trap show`
  (`run_read_only()` rejects anything else, including `ethtool -S`).
- The collector needs no kernel change. Every source except `dpaa` exists in
  the shipped kernel and `fdo.ko`; `dpaa` reads the passive per-cause export
  added by kernel fixup F-353 and is `unavailable` on kernels without it.
- Absent sources are reported, not fatal. Each source has a status of
  `available`, `unavailable` (not present on this system, with a reason) or
  `error` (present but failed, with the exception text). One failing source
  never suppresses the others.
- Not collected on purpose:
  - `/proc/fqid_stats/*`: each file read posts a QMan `queryfq_np`
    management command, and the PCD counters are not a hit/miss oracle.
  - fdo `dump-flows`: per-flow cost; per-flow export belongs to
    `fdo-ipfix-exporter`.
  - `ethtool -S`: never invoked (see below).
  - CAAM `kek`, `tkek`, `tdsk` debugfs blobs: key material. Only the named
    counter files are opened.

## Sources

| Source | Path or command | Privilege | Notes |
|---|---|---|---|
| `netdev` | `/sys/class/net/<if>/statistics/*` | none | All interfaces except `lo`; includes `0171` offload fold-in |
| `dpaa` | `/sys/class/net/<if>/dpaa_counters` | none | F-353 passive BMI, RX-error and ERN counters; see "Passive per-cause counter export" |
| `ethtool` | none (never invoked) | n/a | Always `unavailable`; the JSON source entry lists the affected counters in `counters` |
| `softnet` | `/proc/net/softnet_stat` | none | Hex, 32-bit, one line per CPU |
| `tc` | `tc -s -j qdisc show` | none | Software qdisc statistics |
| `devlink` | `devlink -s -j trap show` | none | Unavailable until a driver registers traps; reads `rx.packets` and, for drop traps, `rx.dropped` |
| `fdo` | fdo genl `get-info` via `/usr/share/ynl/pyynl` | `CAP_NET_ADMIN` in `init_net` | Skipped when `/sys/module/fdo` is absent |
| `caam` | `/sys/kernel/debug/<ctrl>/ctl/*` | root, debugfs mounted | Optional; never a required production surface |
| `sfp` | `/sys/class/hwmon/hwmon*/` with `name` starting `sfp` | none | SFP driver hwmon, base SI units |

## Metric families

| Metric | Type | Unit | Labels |
|---|---|---|---|
| `frontier_drop_packets_total` | counter | packets | `source`, `interface` or `cpu`, `counter`, `reason`; `tc` adds `qdisc`, `parent`, `kind`, `offloaded` |
| `frontier_softnet_time_squeeze_total` | counter | events | `cpu` |
| `frontier_port_frames_total` | counter | frames | `interface`, `counter` (`fmbm_rfrc`, `fmbm_rlfc`, `fmbm_tfrc`); width 32 |
| `frontier_bmi_counters_enabled` | gauge | 0/1 | `interface`, `direction` (`rx`: FMBM_RSTC[EN], `tx`: FMBM_TSTC[EN]) |
| `frontier_devlink_trap_packets_total` | counter | packets | `device`, `trap`, `group`, `type`, `action`, `reason` |
| `frontier_devlink_trap_dropped_total` | counter | packets | as above; drop traps whose driver reports `rx.dropped` (hardware drops) |
| `frontier_offload_fallback_total` | counter | flows | `cause`, `reason` |
| `frontier_offload_flows` | gauge | flows | `kind` = `active`, `max`, `unresolved` |
| `frontier_crypto_requests_total` | counter | requests | `device`, `counter` |
| `frontier_crypto_bytes_total` | counter | bytes | `device`, `counter` |
| `frontier_crypto_fault_status`, `frontier_crypto_fault_detail` | gauge | register | `device` |
| `frontier_crypto_qi_congested_total` | counter | events | `device` |
| `frontier_sfp_temperature_celsius`, `_voltage_volts`, `_bias_amperes`, `_tx_power_watts`, `_rx_power_watts` | gauge | SI | `sfp` |
| `frontier_sfp_alarm` | gauge | 0/1 | `sfp`, `alarm` (hwmon `*_{lcrit,min,max,crit}_alarm`) |
| `frontier_source_up` | gauge | 0/1 | `source` (Prometheus output only) |

The JSON document (`schema: frontier-telemetry/v1`) carries `collected_at`
(wall-clock seconds), `boot_id`, `sources` (status and detail per source) and
`metrics`; each metric has `name`, `type`, `unit`, `source`, `labels`, `value`,
and, where applicable, `reason` and `width` (counter width in bits).

## Why `ethtool -S` is not a source

The dpaa `dpaa_get_ethtool_stats()` (`dpaa_ethtool.c`) resets
`cgr_data.congested_jiffies` and `cgr_data.cgr_congested_count` on every
successful call, so `ethtool -S` on a DPAA port is a read-to-clear operation
that changes driver state seen by every other reader, even if the collector
discarded those two values. It also posts a QMan CGR management query per
read. The collector therefore never runs it, on any driver.

Without F-353 no passive export exists for the following counters, so they
are reported as unavailable (source `ethtool`, status `unavailable`, listed in
`sources.ethtool.counters`). With F-353 every one of them except the
congestion state is read from the `dpaa` source instead; the list is kept
because it names what `ethtool -S` alone would add:

- DPAA RX errors: `rx dma error`, `rx frame physical error`,
  `rx frame size error`, `rx header error`
- QMan enqueue rejections: `qman cg_tdrop`, `qman wred`, `qman error cond`,
  `qman early window`, `qman late window`, `qman fq tdrop`,
  `qman fq retired`, `qman orp disabled`, and the `congested (0/1)` state
- FMan BMI port counters (F-345): `bmi_rx_bad`, `bmi_rx_large`,
  `bmi_rx_filtered`, `bmi_rx_discard`, `bmi_rx_dma_err`,
  `bmi_rx_out_of_buffers`, `bmi_tx_discard`

Aggregate coverage remains through the netdev statistics (for example
`tx_fifo_errors`/`tx_dropped` for enqueue rejections and `rx_missed_errors`
for RX buffer exhaustion). The per-cause split comes from the `dpaa` source.

## Drop-reason taxonomy

Reasons marked (unavailable) have no passive counter; `dpaa` counters need a
kernel with F-353.

| Reason | Counters |
|---|---|
| `stack_rx_drop` | netdev `rx_dropped` |
| `stack_tx_drop` | netdev `tx_dropped` |
| `rx_no_buffer` | netdev `rx_missed_errors`; dpaa `fmbm_rodc` (FMBM_RODC, buffer allocation failed) |
| `rx_overrun` | netdev `rx_fifo_errors`, `rx_over_errors` |
| `rx_frame_error` | netdev `rx_crc_errors`, `rx_length_errors`, `rx_frame_errors`; dpaa `fmbm_rbfc` (FMBM_RBFC), `rx_err_fpe`, `rx_err_fse`, `rx_err_phe` |
| `rx_dma_error` | dpaa `rx_err_dme`, `fmbm_rfldec` (FMBM_RFLDEC: QMan reject plus S/G list DMA error, buffers not released) |
| `rx_classifier_discard` | dpaa `fmbm_rffc` (FMBM_RFFC) |
| `rx_enqueue_reject` | dpaa `fmbm_rfdc` (FMBM_RFDC: RX frame rejected by QMan, WRED or other reject reason) |
| `qman_congestion` | dpaa `ern_cg_tdrop`, `ern_fq_tdrop` |
| `qman_wred` | dpaa `ern_wred` |
| `qman_enqueue_reject` | dpaa `ern_err_cond`, `ern_early_window`, `ern_late_window`, `ern_fq_retired`, `ern_orp_zero` |
| `tx_enqueue_reject` | netdev `tx_fifo_errors` (dpaa and CEETM ERN) |
| `tx_error` | netdev `tx_aborted_errors`, `tx_carrier_errors` |
| `tx_discard` | dpaa `fmbm_tfdc` (DMA error), `fmbm_tfledc` (frame length error), `fmbm_tfufdc` (unsupported format) |
| `qdisc_drop` | `tc` qdisc `drops` |
| `softnet_backlog` | softnet column 2 (`dropped`) |
| `devlink_trap`, `devlink_exception` | devlink trap `rx.packets` for `drop` and `exception` traps; `rx.dropped` for `drop` traps |

FMBM_RLFC (`fmbm_rlfc`, F-345 `bmi_rx_large`) is not a drop: the manual
states oversize frames are truncated, flagged in the FD status and enqueued
like any other frame. It is exported as `frontier_port_frames_total`. The
earlier `rx_oversize` and `rx_discard` reasons are retired: `rx_discard`
described FMBM_RFDC as a generic discard, and F-345's `bmi_rx_dma_err` is
FMBM_RFLDEC, not a plain DMA error counter.

The same frame can be counted by more than one counter (for example a CEETM
ERN increments netdev `tx_fifo_errors` and `tx_dropped`). Sum within one
`counter`, never across counters or sources.

A classful or multiqueue root qdisc already includes the drops of its
children. Sum `tc` series over `parent="root"` only. The children of `mq` all
report handle `0:`, so `parent` is what tells them apart.

Offloaded CEETM qdiscs (`offloaded="true"`) do not update their software
`tc` drop counters. Rejections of software (CPU) enqueues appear in netdev
`tx_fifo_errors` and, split by cause, in dpaa `ern_*`. Rejections of
FMan-originated enqueues (FE-forwarded frames) are not ERN messages to a
software portal; they are expected in the ingress port's `fmbm_rfdc`, which
has no WRED vs tail-drop split (board proof pending, see below). The
per-congestion-group reject counts are only readable with a QMan CEETM
statistics query, which is a management command and therefore not collected.

## Offload fallback taxonomy

fdo `get-info` fallback causes (`kernel/fdo/uapi/fdo.yaml`) map to the
canonical P2 `fallback_reasons` of `specs/frontier-backend-capability-schema.md`:

| fdo cause | Canonical reason |
|---|---|
| `admission-gate` | `packet_gate_warmup` |
| `policy-fenced` | `policy_bypass` |
| `unsupported-proto` | `unsupported_feature` |
| `unsupported-action` | `unsupported_feature` |
| `neigh-unresolved` | `backend_fault` |
| `port-unengaged` | `policy_bypass` |
| `max-flows` | `table_full` |
| `hw-error` | `backend_fault` |

These count declined flows, not dropped packets: fallback traffic is forwarded
in software.

## Reset and wrap semantics

- All counters are monotonic from their source's creation: boot, driver probe,
  interface re-creation or `fdo.ko` load. A decrease means a reset; consumers
  re-baseline (Prometheus `rate()` does this natively). `boot_id` changes on
  every boot.
- `width` 32 counters (softnet columns, dpaa `fmbm_*`) wrap at 2^32. Use
  modular deltas over intervals short enough that a counter cannot advance
  2^32 between samples. For `fmbm_rfrc` at 10G line rate with 64-byte frames
  (14.88 Mpps) that is about 288 s; drop counters advance far slower.
- No collected source has a read side effect. `--no-commands` skips `tc` and
  `devlink` as well.
- fdo counters are read from the `get-info` reply, not from silicon on each
  call; FMan per-flow counters are not part of this model.

## Passive per-cause counter export (F-353)

### Counter inventory

FMan BMI port statistics, LS1046A DPAA Reference Manual sections 5.5.4.5
(Rx port, n = 0x8-0x11) and 5.5.4.6 (Tx port). Register address is
`0x1000*n + offset` in the FMan memory map.

| Offset | Rx register | Counts | Frame fate |
|---|---|---|---|
| 0x0200 | FMBM_RSTC | Statistics enable, EN is bit 0 (`0x80000000`) | n/a |
| 0x0204 | FMBM_RFRC | Received frames | n/a |
| 0x0208 | FMBM_RBFC | Bad frames: CRC, MAC FIFO overflow, coding error | Discarded unless FMBM_RCFG[FDOVR], then sent to FMBM_REFQID[EFQID] |
| 0x020C | FMBM_RLFC | Oversize: above MAXFRM, or above FMBM_PFS[IFSZ]-3*256 | Truncated, flagged, enqueued |
| 0x0210 | FMBM_RFFC | Filtered by parse/classify | Discarded unless FDOVR |
| 0x0214 | FMBM_RFDC | Rejected by QMan: WRED or other reject reasons | Discarded |
| 0x0218 | FMBM_RFLDEC | QMan reject and S/G list DMA error | Discarded, buffers not released |
| 0x021C | FMBM_RODC | Buffer allocation failed | Discarded |
| 0x0220 | FMBM_RBDC | Buffer deallocate operations | n/a (not exported) |
| 0x0224 | FMBM_RPEC | Prepare-to-enqueue or discard NIA, normally equal to RFRC | n/a (not exported) |

| Offset | Tx register | Counts |
|---|---|---|
| 0x0200 | FMBM_TSTC | Statistics enable, EN is bit 0 |
| 0x0204 | FMBM_TFRC | Transmitted frames |
| 0x0208 | FMBM_TFDC | Discards due to DMA error |
| 0x020C | FMBM_TFLEDC | Discards due to frame length error |
| 0x0210 | FMBM_TFUFDC | Discards due to unsupported format |
| 0x0214 | FMBM_TBDC | Buffer deallocate operations (not exported) |

Read semantics, from the manual field descriptions:

- Every counter is Read/Write and free-running. "Read operation returns the
  current count value. Write operation sets the counter value"; there is no
  read-to-clear. The counter "wraps around when the count value reaches
  0xFFFF_FFFF and is incremented".
- Counters advance only while xSTC[EN] is set. FMBM_xSTC is not affected by
  soft reset and is cleared by hard reset. F-345 sets EN in `init_bmi_rx()`
  and `init_bmi_tx()`; before F-345 EN read 0 and every counter stayed 0,
  which is a disabled counter, not a healthy port
  (`arch/fman-microcode-210-programming-reference.md`, FMBM_RSTC row).
- The mainline register struct names FMBM_RBFC `fmbm_rfbc`. The export uses
  the manual name.

QMan per-cause counters:

- There is no passive CCSR counter of enqueue rejections per cause. QMan
  reports a rejected software enqueue as an Enqueue Rejection Notification
  (ERN, RM 3.3.14.5) on the enqueuing portal's message ring. dpaa tallies
  each ERN in per-CPU `struct dpaa_ern_cnt` (`cg_tdrop`, `wred`, `err_cond`,
  `early_window`, `late_window`, `fq_tdrop`, `fq_retired`, `orp_zero`). These
  are plain u64 memory counters, monotonic until the netdev is freed.
- RX-side rejections of FMan enqueues are not ERNs to software; the RX port
  counts them in FMBM_RFDC (and FMBM_RFLDEC).
- CGR state and CEETM congestion-group reject statistics (frame and byte
  counts per CCG, RM table 3-164) exist only as QMan management-command
  replies. A query is not passive: it occupies the portal's management
  command ring and serialises with other commands.
- dpaa RX error FQ tallies, per-CPU `struct dpaa_rx_errors` (`dme`, `fpe`,
  `fse`, `phe`), are memory counters like the ERN ones.

### Existing exposure paths

| Path | Covers | Passive? |
|---|---|---|
| `ethtool -S` (`dpaa_get_ethtool_stats()`) | dpaa per-CPU counters, ERN, RX errors, F-345 BMI subset, CGR congestion | No: resets `cgr_data.congested_jiffies`/`cgr_congested_count` and posts `qman_query_cgr_congested()` |
| `/proc/fqid_stats/*`, wgfp stats | Per-FQ state and counts | No: one `qman_query_fq_np()` management command per FQ |
| `/sys/kernel/debug/fman_pcd/<N>/dcsr/*` | FMan common-block error/event registers (`fmbm_ievr`, `fmqm_etfc`, ...) | Yes, but debugfs: root only, not a production surface; no per-port BMI counters |
| fdo debugfs (`fdo_debugfs.c`) | FDO internals | Compiled out unless `CONFIG_NET_FDO_DEBUG_FS` |
| `/sys/class/net/<if>/{fqids,bpids,device_addr}` | dpaa configuration | Yes; no counters |

None of these gives the per-cause drop counters without a side effect, which
is why the collector never used them.

### Export

F-353 (`bin/kernel-fixups/F_353.py`) adds one 0444 attribute to the existing
dpaa sysfs group, `/sys/class/net/<if>/dpaa_counters`, and two fields to the
F-345 snapshot `struct fman_port_bmi_stats` (`rx_stats_en`, `tx_stats_en`,
read from FMBM_RSTC/FMBM_TSTC[EN] in `fman_port_get_bmi_stats()`).

```mermaid
flowchart LR
    RX["Rx port BMI<br/>FMBM_RSTC, RFRC..RODC"] -->|ioread32be| G["fman_port_get_bmi_stats()"]
    TX["Tx port BMI<br/>FMBM_TSTC, TFRC..TFUFDC"] -->|ioread32be| G
    G --> S["dpaa_eth_show_counters()"]
    P["dpaa per-CPU<br/>rx_errors, ern_cnt"] -->|for_each_possible_cpu sum| S
    S --> F["/sys/class/net/ethN/dpaa_counters"]
    F --> C["frontier-telemetry source dpaa"]
```

Format: one `name value` line per counter, decimal. BMI lines are present
only when the netdev has a MAC with the corresponding port:

```text
fmbm_rstc_en 1
fmbm_rfrc 100000
fmbm_rbfc 0
fmbm_rlfc 0
fmbm_rffc 0
fmbm_rfdc 0
fmbm_rfldec 0
fmbm_rodc 0
fmbm_tstc_en 1
fmbm_tfrc 99999
fmbm_tfdc 0
fmbm_tfledc 0
fmbm_tfufdc 0
rx_err_dme 0
rx_err_fpe 0
rx_err_fse 0
rx_err_phe 0
ern_cg_tdrop 0
ern_wred 0
ern_err_cond 0
ern_early_window 0
ern_late_window 0
ern_fq_tdrop 0
ern_fq_retired 0
ern_orp_zero 0
```

Semantics:

- Passive. The read path is `ioread32be()` of BMI statistic registers and
  plain loads of per-CPU u64s. It writes no register, posts no QMan command,
  takes no lock and stores nothing into driver state. The host gate
  `tests/test_f353_dpaa_counters.py` rejects `iowrite`, `qman_`, `cgr_data`,
  locking and stores through `priv`/`mac_dev` in the show function.
- Snapshot. One read returns values gathered back to back in one call; they
  are not an atomic cut across registers or CPUs. A frame can be counted in
  `fmbm_rfrc` and not yet in a later line.
- Width. `fmbm_*` are raw 32-bit hardware values and wrap at 2^32; the
  collector marks them `width` 32. `rx_err_*` and `ern_*` are u64 and reset
  only when the netdev is re-created.
- Disabled counters. `fmbm_rstc_en 0` or `fmbm_tstc_en 0` means the matching
  BMI counters are frozen. The collector then exports
  `frontier_bmi_counters_enabled 0` and drops that direction's `fmbm_*`
  series rather than reporting frozen values as zero drops.
- Cost and access. About 20 uncached CCSR reads per file read, the same
  registers `ethtool -S` already reads for any user. No rate limit is added.

The collector maps the keys to reasons as in the taxonomy above. `ethtool -S`
remains excluded; only the CGR congestion state (`congested (0/1)`,
`entered congestion`, `congestion time (ms)`) is still ethtool-only.

## Devlink trap registration (design)

Neither dpaa nor fman allocates a devlink instance today, so
`devlink trap show` is empty and hsflowd `dropmon hw=on` has nothing to
report. This section is a design only; no code is proposed with F-353.

- Instance: one devlink per dpaa netdev (`devlink_alloc()` with the MAC
  platform device as parent, `devlink_register()` after `register_netdev()`,
  and a `devlink_port` bound to the netdev), unregistered before
  `unregister_netdev()`.
- Traps: `DEVLINK_TRAP_TYPE_DROP`, action `DEVLINK_TRAP_ACTION_DROP`, fixed.
  `.trap_action_set` returns `-EOPNOTSUPP`; registering a trap changes no
  datapath behaviour.
- Counters: `.trap_drop_counter_get` returns the same values the sysfs
  export prints, so `devlink -s trap show` reports them as `rx.dropped`.
  Report-only drop traps carry no packets, so `rx.packets` stays 0.

| Trap | Group | Counter |
|---|---|---|
| `tail_drop` (generic) | `buffer_drops` | `ern_cg_tdrop` + `ern_fq_tdrop` |
| `early_drop` (generic) | `buffer_drops` | `ern_wred` |
| `rx_enqueue_reject` (driver) | `buffer_drops` | FMBM_RFDC, extended to 64 bits |
| `rx_out_of_buffers` (driver) | `buffer_drops` | FMBM_RODC, extended to 64 bits |
| `rx_bad_frame` (driver) | `l2_drops` | FMBM_RBFC + `rx_err_fpe`/`fse`/`phe` |
| `ingress_flow_action_drop` (generic) | `acl_drops` | FMBM_RFFC |
| `rx_dma_error` (driver) | driver group | FMBM_RFLDEC + `rx_err_dme` |
| `tx_discard` (driver) | driver group | FMBM_TFDC + FMBM_TFLEDC + FMBM_TFUFDC |

Limits:

- devlink drop counters are u64 and must be monotonic. The 32-bit BMI
  registers need a kernel accumulator (a periodic reader that extends each
  value by modular delta, at least every 200 s at 10G). That is the first
  piece of state the passive export avoids, and it is why devlink is
  deferred.
- hsflowd `hw=on` consumes per-packet `devlink_trap_report()` skbs
  (`NET_DM` hardware drops). Counter-only traps give it nothing, so the
  `hsflowd.conf.j2` template keeps `dropmon { ... sw=on hw=off }`. Per-packet
  reports would need the error FQ frames (FDOVR) delivered to the CPU, which
  changes datapath behaviour and is out of scope.
- The collector already reads devlink generically, including `rx.dropped`
  as `frontier_devlink_trap_dropped_total`; it needs no change when traps
  appear.

## Open decisions

1. Fixup vs canonical patch stack. F-353 extends F-345's fixup output
   (`fman_port_get_bmi_stats()` and the ethtool BMI counters are not in
   `kernel/common/patches/board`), so it cannot be a canonical patch without
   first migrating F-345. Recommendation: land F-353 as a count-gated fixup
   now and fold F-345 and F-353 into one board patch during the fixup
   migration in `plans/TA-2026-07-18-002-patch-architecture.md`.
2. sysfs vs fdo genl. sysfs works without `fdo.ko` and without
   `CAP_NET_ADMIN`, which matches VyView's read-only contract. A genl
   attribute would tie BMI telemetry to the offload backend. Recommendation:
   sysfs.
3. ethtool CGR reset. `dpaa_get_ethtool_stats()` still clears the CGR
   congestion counters on read. Recommendation: a separate fixup that stops
   the reset, after which the collector may re-admit `ethtool -S` for the
   congestion state only. Out of scope for F-353.
4. 64-bit accumulation. Recommendation: keep the export raw 32-bit and let
   consumers use modular deltas; add an accumulator only together with
   devlink traps.
5. Devlink traps. Recommendation: defer until the accumulator lands; it
   adds counters to `devlink` but no per-packet hardware dropmon.

## Board proof (pending)

On a cold-booted board running an image with F-353, after A5, read only:

```bash
cat /sys/class/net/eth3/dpaa_counters            # fmbm_rstc_en 1, fmbm_tstc_en 1
sleep 5; cat /sys/class/net/eth3/dpaa_counters   # idle link: identical drop lines, rfrc/tfrc monotonic
ls -l /sys/class/net/eth3/dpaa_counters          # -r--r--r--
frontier-telemetry --no-commands --no-fdo --format json | \
  python3 -c 'import json,sys; d=json.load(sys.stdin); print(d["sources"]["dpaa"])'
ping -c 5 <eth3 peer>; cat /sys/class/net/eth3/dpaa_counters   # fmbm_rfrc and fmbm_tfrc advance by about 5
```

`fmbm_rfdc` attribution for FE-forwarded CEETM rejections needs a separate,
non-flood reproduction and is not part of this proof.

## Usage

```bash
sudo frontier-telemetry                       # Prometheus text on stdout
sudo frontier-telemetry --format json         # VyView JSON document
sudo frontier-telemetry --output /var/lib/node_exporter/frontier.prom
frontier-telemetry --no-commands --no-fdo     # sysfs/procfs only, unprivileged
```

Host tests: `tests/frontier_telemetry_collector.py` (fixture sysfs/procfs/
debugfs trees, absent and failing sources, write guard, command allowlist,
Prometheus format).
