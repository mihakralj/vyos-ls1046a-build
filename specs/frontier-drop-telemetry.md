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
- No kernel change. Every counter below already exists in the shipped kernel
  and `fdo.ko`.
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
| `ethtool` | none (never invoked) | n/a | Always `unavailable`; the JSON source entry lists the affected counters in `counters` |
| `softnet` | `/proc/net/softnet_stat` | none | Hex, 32-bit, one line per CPU |
| `tc` | `tc -s -j qdisc show` | none | Software qdisc statistics |
| `devlink` | `devlink -s -j trap show` | none | Unavailable until a driver registers traps |
| `fdo` | fdo genl `get-info` via `/usr/share/ynl/pyynl` | `CAP_NET_ADMIN` in `init_net` | Skipped when `/sys/module/fdo` is absent |
| `caam` | `/sys/kernel/debug/<ctrl>/ctl/*` | root, debugfs mounted | Optional; never a required production surface |
| `sfp` | `/sys/class/hwmon/hwmon*/` with `name` starting `sfp` | none | SFP driver hwmon, base SI units |

## Metric families

| Metric | Type | Unit | Labels |
|---|---|---|---|
| `frontier_drop_packets_total` | counter | packets | `source`, `interface` or `cpu`, `counter`, `reason`; `tc` adds `qdisc`, `kind`, `offloaded` |
| `frontier_softnet_time_squeeze_total` | counter | events | `cpu` |
| `frontier_devlink_trap_packets_total` | counter | packets | `device`, `trap`, `group`, `type`, `action`, `reason` |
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

No passive sysfs, procfs or genl export exists for the following counters,
so they are reported as unavailable (source `ethtool`, status `unavailable`,
listed in `sources.ethtool.counters`) until a read-only export is added:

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
for RX buffer exhaustion). The per-cause split (WRED vs tail drop,
BMI out-of-buffers vs discard) needs a passive export, for example a
read-only genl attribute or sysfs group, which is a separate kernel item.

## Drop-reason taxonomy

Reasons marked (unavailable) have no collected counter today; they are kept
so a future passive export maps onto the same names.

| Reason | Counters |
|---|---|
| `stack_rx_drop` | netdev `rx_dropped` |
| `stack_tx_drop` | netdev `tx_dropped` |
| `rx_no_buffer` | netdev `rx_missed_errors`; `bmi_rx_out_of_buffers` (FMBM_RODC, unavailable) |
| `rx_overrun` | netdev `rx_fifo_errors`, `rx_over_errors` |
| `rx_frame_error` | netdev `rx_crc_errors`, `rx_length_errors`, `rx_frame_errors`; unavailable: `rx frame physical error`, `rx frame size error`, `rx header error`, `bmi_rx_bad` |
| `rx_oversize` | (unavailable) `bmi_rx_large` |
| `rx_dma_error` | (unavailable) `rx dma error`, `bmi_rx_dma_err` |
| `rx_classifier_discard` | (unavailable) `bmi_rx_filtered` (FMBM_RFFC) |
| `rx_discard` | (unavailable) `bmi_rx_discard` (FMBM_RFDC, generic receive-frame discard) |
| `qman_congestion` | (unavailable) `qman cg_tdrop`, `qman fq tdrop` |
| `qman_wred` | (unavailable) `qman wred`, including offloaded CEETM WRED rejections |
| `qman_enqueue_reject` | (unavailable) `qman error cond`, `qman early window`, `qman late window`, `qman fq retired`, `qman orp disabled` |
| `tx_enqueue_reject` | netdev `tx_fifo_errors` (dpaa and CEETM ERN) |
| `tx_error` | netdev `tx_aborted_errors`, `tx_carrier_errors` |
| `tx_discard` | (unavailable) `bmi_tx_discard` |
| `qdisc_drop` | `tc` qdisc `drops` |
| `softnet_backlog` | softnet column 2 (`dropped`) |
| `devlink_trap`, `devlink_exception` | devlink trap `rx.packets` for `drop` and `exception` traps |

The same frame can be counted by more than one counter (for example a CEETM
ERN increments netdev `tx_fifo_errors` and `tx_dropped`). Sum within one
`counter`, never across counters or sources.

Offloaded CEETM qdiscs (`offloaded="true"`) do not update their software
`tc` drop counters; their hardware rejections appear only in netdev
`tx_fifo_errors` (the WRED vs tail-drop split is unavailable, see above).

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
- `width` 32 counters (softnet columns) wrap at 2^32. Use modular deltas
  over intervals short enough that a counter cannot advance 2^32 between
  samples.
- No collected source has a read side effect. `--no-commands` skips `tc` and
  `devlink` as well.
- fdo counters are read from the `get-info` reply, not from silicon on each
  call; FMan per-flow counters are not part of this model.

## hsflowd hardware drop monitor and devlink traps

The `hsflowd.conf.j2` template is upstream vyos-1x
(`data/templates/sflow/hsflowd.conf.j2`) and emits
`dropmon { ... sw=on hw=off }`. `hw=on` only reports drops from devlink traps,
and no LS1046A driver (dpaa, fman, fdo) registers devlink traps today, so the
template is unchanged. The collector already reads devlink traps generically;
once a driver registers them, the `devlink` source becomes `available` with no
collector change. Enabling `hw=on` is a follow-up that depends on that driver
work.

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
