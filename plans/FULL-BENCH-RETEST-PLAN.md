# Full benchmark retest: rolling and trixie, S0 and S1

This plan re-measures every row of [`benchmarks.md`](../benchmarks.md) and of the public Mono Gateway matrix
(`benchmarks/mono-gateway-performance.csv`, upstream <https://mono-opnsense.sincevic20.com/performance/>) on both
channels, each in software forwarding (S0) and FDO hardware offload (S1). It reuses the rig, rules and validity
checks of [`FDO-PERFORMANCE-TEST-HARNESS.md`](FDO-PERFORMANCE-TEST-HARNESS.md) and the wave runbook of
[`MONO-MATRIX-BENCHMARK-PLAN.md`](MONO-MATRIX-BENCHMARK-PLAN.md). The row list, with wave, driver and the cells to
fill, is [`perf/full-retest-manifest.csv`](../perf/full-retest-manifest.csv). Besides the published rows (`M*`) and
the flow-table ceiling (`Z*`), the manifest carries frontier rows (`F*`) for functions added since the last
campaign: IPsec cipher, ESN, fragmentation, SEC policer, rekey and S0 crypto-provider variants, WGFP spread, IRB,
bridge-PPPoE, QinQ, UDP throughput per path, MTU-shrink fragmentation, CEETM classes and WRED, tc-flower drop ACL,
IPFIX, and offload engage delay.

**Manifest columns.** `feature` names the code path, `metric` and `unit` say what a cell holds (`tcp_gbps` unless
stated: `rx_gbps`, `mpps`, `ms`, `us`, `cps`, `flows`, `s`), `hw_proof` names the evidence an S1 cell must carry
(`ehash`, `xfrm-offload`, `wgfp`, `ladder`, `ceetm`, `tc-hw`, `none`), and `prereq` lists rig or module
preconditions. `sw` is `Y` or `NA`. `hw` is `Y` (offloaded), `P` (CPU path in both modes: the S1 cell proves the
function survives with FDO armed), `G` (offload behind a module parameter or feature gate: measure if it can be
enabled at runtime, otherwise record `gated:`), or `NA`.

**Coverage rule.** Every applicable row gets four cells: rolling S0, rolling S1, trixie S0 and trixie S1. No row is
measured on one channel only, in one mode only, or spot-checked on either channel. The only rows without cells are
the rows that are not VyOS features (CARP, captive portal, web proxy) and the S0 cell of offload-only rows
(`sw=NA`, such as engage delay). A cell that cannot be measured is recorded with
the reason and blocks sign-off. It is never left blank by choice.

## 1. Start conditions

The bench does not start until all of these hold:

1. A5 smoketests and the other release gates running on dut1, dut2, dell1 and dell2 have finished, and no
   systemd user unit from them is still active on dell2 (`systemctl --user list-units 'soak*' 'bench*' 'perf*'`).
2. The maintainer has given the go-ahead.
3. One paired candidate (same `build_version` on `rolling` and `trixie`) is chosen. Use the pair that is final at
   go-ahead time, not necessarily the pair that is under qualification now.
4. Both ISOs of the pair pass `minisign -V` on the relay.

## 2. Design

### 2.1 One board, both channels

Channel deltas are a few percent on most rows. Board-to-board and session-to-session drift (MSS-step bimodality of
about 1.3 %) is the same size, so both channels are measured on the **same board in the same campaign**:

- **dut1 carries the whole matrix.** Every driver works against dut1 in the generators' root namespace. Most do not
  support dut2's `n106` namespace (`testrig-fdo-matrix.sh`, `testrig-fdo-9k.sh`, `testrig-fdo-wan.sh`,
  `wg-parity.sh`, `testrig-trex-ndr.sh`, `testrig-flow-ladder.sh`, `testrig-cps.py`, `testrig-latprobe.py`,
  `testrig-udp-sweep.sh`, `testrig-fdo-policer.sh`). Pointed at dut2, `testrig-fdo-9k.sh` would change the MTU of
  dut1's generator ports.
- Both images of the pair are installed side by side on dut1 with the `deploy-dut` skill. A channel switch is
  `set system image default-boot` plus a cold boot through the smart plug.
- **dut2 stays idle and powered**, with no reboot, smoketest or reconfiguration, while dut1 runs. dut1 eth1/eth2
  (SGMII) are cabled to dut2 eth1/eth2, and a link flap there demotes offloaded flows on dut1 eth3/eth4 to
  PARTIAL/SW. If dut2 is needed for something else, unplug that cross-cable first.
- TRex claims both X710 ports on a Dell (`bin/trex/trex_cfg-dell1.yaml` binds `01:00.0` and `01:00.1`), which takes
  dut2's `n106` path offline. That is acceptable while dut2 is idle. `bin/testrig-trex-rebind.sh` restores i40e,
  `n106` and the iperf services after each TRex block.

### 2.2 Order and drift anchors

```mermaid
flowchart LR
  P0[Phase 0<br/>preflight] --> R[Block R<br/>rolling, all waves<br/>S0 + S1]
  R --> T[Block T<br/>trixie, all waves<br/>S0 + S1]
  T --> A[Block A<br/>rolling anchors]
  A --> X[Block X<br/>dut2 crossover<br/>trixie, ns-capable cells]
  X --> L[Ledger, review,<br/>CSV + benchmarks.md]
```

- Every block starts with a cold boot and a routed HW reference cell (`offload-quick unicast-up`); the block is
  void if the reference is more than 3 % below the previous block's.
- **Anchor cells** run at the start and end of Blocks R and T and in Block A: unicast up/down/both, NAT44 both,
  64 B MRR at 1 flow, WireGuard 1T up, CPS at the p99 ≤ 0.73 ms bound. A channel delta is reported only if it exceeds
  the anchors' spread within the session.
- Within a block the order is S1 then S0 per wave, so each wave changes the forwarding mode only once.
- Block X repeats the headline cells (`testrig-offload-quick.sh` full, `testrig-wireguard-multi.sh`,
  `testrig-fdo-bridge.sh`) on dut2, which already runs trixie, with `RIG_NS=n106`. It separates the board effect
  from the channel effect and is not published.

### 2.3 Modes

- **S1 (HW)**: shipped config, `firewall flowtable FT offload hardware`. A cell counts as HW only when the per-record
  `fe_ehash_stats` ratio is at least 0.9 (harness §4) and `fe_arm` shows `0x10`/`0x11` in every sample.
- **S0 (SW)**: harness §4.1. Remove the flowtable's `offload hardware`, commit, flush conntrack, and confirm both
  ports are disengaged. A sampler on the DUT reads `/sys/kernel/debug/fman_pcd/0/fe_arm` every second for the whole
  cell, and the cell is valid only if every sample is empty. A software nftables flowtable stays configured, which is
  how VyOS forwards when no HW offload is available.
- `hw=P` rows in the manifest (OpenVPN, Suricata, other tunnels, NPTv6, QinQ, multicast, DNS) have no FDO fast path.
  They are measured with the shipped config. A number goes into the HW column only with HW proof. Otherwise the S1
  cell is recorded as "CPU path" and the CSV's HW column stays empty. They still run in both modes on both channels,
  each with its own S0 and S1 measurement.
- IPsec rows (W7): S1 is inline ESP (FMan → SEC → FMan, `hw_offload = auto`, `fdo.ipsec=1`). S0 is the same tunnel
  with the ports disengaged, which leaves xfrm on CAAM job rings. NAT-T, `esp6` and fragmented ESP have wedged the DPAA
  network before. Run them last in their block, behind a ping watchdog that stops the block on a wedge.

### 2.4 Repetitions and reporting

- iperf3 rows: REPS=3, DUR=15 s, OMIT=3 s (MONO convention). Report the best rep, as `benchmarks.md` does, and keep
  all reps in the raw CSV. `testrig-fdo-matrix.sh` keeps its own steady-state window (DUR=10, STEADY_FROM=3,
  BIDIR_DUR=20, BIDIR_STEADY_FROM=12).
- TRex rows: NDR/PDR/MRR binary search with three confirming trials. Flow scaling: REPS=2 per flow count.
- CPS and latency: three runs; report the median, and the p99 of the best run.
- Record CPU load (all four cores = 100 %) for every cell. The expected signatures are S1 at line rate and a few
  percent CPU, and S0 near 6 Gbit/s on large frames with every core busy. A cell that does not match its signature
  gets investigated before the block continues.

## 3. Phase 0: preflight

Read-only steps first, then the steps that change the rig.

1. Read `.agents/local.md` for current targets. Confirm `work/qual/*-<pair>-*/*.qual.json` and confirm that no gate is
   still running.
2. `bin/testrig-gen-tune.sh check` on dell1 and dell2. Record the output. Do not change tuning during the campaign.
3. Verify cabling: each DUT port's MAC against the Dells' `ip neigh` entries, and the TRex port map in
   `bin/trex/trex_cfg-dell*.yaml` (p0/p1 → DUT eth3/eth4) against the live links.
4. Install both images of the pair on dut1 through `deploy-dut`. Set rolling as the default boot image. Cold boot it
   and record `show version`, `uname -r` and the image name.
5. Apply the bench config with a `#!/bin/vbash` script that sources `script-template`. Save
   `show configuration commands` for each channel. The two exports must differ only in the image-specific lines.
6. `fdo-check` passes. Run the routed HW reference cell and `bin/testrig-offload-quick.sh` (expect 20/20 HW).

## 4. Waves

Wave numbers match `MONO-MATRIX-BENCHMARK-PLAN.md`. The time estimates are for one channel with both modes.

| Wave | Rows (manifest) | Content | Main drivers | Est. h |
|---|---|---|---|---|
| W1 | 83 | NAT44/66, port forward, PPPoE, VLAN, QinQ, routed, multi-WAN, IPFIX | `testrig-offload-quick.sh`, `testrig-fdo-matrix.sh`, `testrig-fdo-wan.sh` | 2.75 |
| W2 | 54 | Bridge v4/v6/B7b, IRB, bridge-PPPoE, all jumbo 9k rows | `testrig-fdo-bridge.sh`, `testrig-fdo-9k.sh` | 2.0 |
| W3 | 31 | WireGuard v4/v6 1T/2T/4T, WGFP spread, WG+NAT+PPPoE+VLAN | `wg-parity.sh`, `wg-matrix.sh`, `testrig-wireguard-multi.sh`, `testrig-fdo-matrix.sh` | 1.75 |
| W4 | 10 | Shaper up/down/both, max rate, latency, CEETM WBFS/priority/WRED | VyOS `qos` (S0 HTB/fq_codel, S1 CEETM), `testrig-latprobe.py` | 1.5 |
| W5 | 63 | Packet sizes, IMIX, NDR/PDR/MRR, flow scaling, concurrent states, latency, flow-table ceiling, tc-flower ACL, engage delay | `testrig-dual-trex-ladder.sh`, `testrig-trex-ndr.sh`, `testrig-flow-ladder.sh` | 3.5 |
| W6 | 39 | CPS, TCP to and from the router, fragmented UDP, UDP per path, MTU-shrink fragmentation | `testrig-cps.py`, iperf3 | 2.0 |
| W7 | 87 | IPsec (all variants), OpenVPN, other tunnels, Suricata, NPTv6, multicast, DNS | `testrig-ipsec-wedge.sh`, `testrig-ipsec-crypto.sh`, ad hoc vbash configs | 3.5 |
| W8 | 5 | LACP, LAGG failover (needs 2×1G cabling) | to be written (§7) | 0.5 |

The 13 non-VyOS rows (CARP, captive portal, web proxy) have no wave and stay empty. With Phase 0, reboots and
anchors, one channel takes about 19 h of rig time. Blocks R and T plus A and X come to about three and a half rig
days.

**Flow-table ceiling** (manifest `Z01`–`Z09`, from `benchmarks.md`): `fdo.max_flows` is a runtime parameter
(mode 0644). Before the cell, raise it and `nf_conntrack_max` to 1,048,576. Afterwards, restore both to the values
recorded in Phase 0. The test needs no boot argument and no `fw_setenv`. It runs on both channels, in both modes:

- S1: the cell is the `ladder3.csv` verdict, `offloaded_max` against the expected flows, and trial loss.
- S0: the same ladder with offload disengaged. The cell is valid only when `offloaded_max` is 0 throughout. It
  reports `trial_loss_pct`, `hold_loss_pct`, `cpu_busy_max` and `trial_kpath_pps_avg`. The script's PASS/FAIL
  verdict is a HW criterion and does not apply to S0.

**LACP (W8)** is part of the full list. A second 1G cable pair from dut1 to a generator must be in place before the
go-ahead, and the bond driver (§7) must be ready. If either is missing at go-ahead, the five W8 rows are a recorded
blocker, not a skipped scope.

## 5. Health, stop rules, artifacts

- Snapshot health counters before and after every wave (harness §6): `fdo-check`, kernel log errors, QMan/BMan
  depletion, FMan RX/TX errors, ERN, `ipsec_steer_errors`, conntrack count. A new kernel warning, a non-zero
  ERN/depletion delta, or `fdo-check` failure stops the block.
- Every MTU change goes through a script with an exit trap that restores 1500 on all four endpoints (harness §7).
- Never overlap suites. Run each wave as a `systemd-run --user` unit on dell2 (`bin/soak-dell2.sh`), so that a
  dropped SSH session cannot leave half a run.
- Artifacts: `dell2:~/testrig/out/full-retest-<pair>/<channel>/<wave>/` (raw CSV, iperf3 JSON, TRex logs, `fe_arm`
  sampler output, health snapshots). Copy them to `perf/` at the end of each block.

## 6. Ledger and publishing

- The manifest has `rolling_sw`, `rolling_hw`, `trixie_sw` and `trixie_hw` columns. Fill them from the wave CSVs.
  Each cell is the median of its PASS repetitions plus a raw-file reference. An S1 cell also needs the proof named
  by the row's `hw_proof`, and every cell needs a VALID `fe_arm` verdict.
- The public CSV has one VyOS CPU column and one VyOS HW column, and `bin/mono-csv-update.py` writes only those
  (`v1`/`v2`). **Rolling feeds the public columns**, because `main` publishes it. Trixie numbers go into a trixie
  column pair in `benchmarks.md`, or into a separate table there.
- A trixie value that differs from rolling by more than the anchor spread gets a one-line note. Name a known cause
  where one exists: PREEMPT_LAZY on Linux 7.4, or fastnetmon being enabled only on rolling.
- A row is complete only when all four channel cells hold a value or a recorded failure reason (coverage rule).
  The campaign is not signed off while any applicable row is incomplete.
- Update `benchmarks.md` after Block A, never from one block alone. Stage the change for review.

## 7. Tooling

Ready (offline-tested, no rig run yet):

1. **S0/S1 toggle and `fe_arm` sampler**: `bin/testrig-fdo-mode.sh s0|s1|status|sample-start TAG|sample-stop TAG
   s0|s1`. It sets the mode, waits for the armed or empty `fe_arm` state, and samples it once per second on the DUT.
   `sample-stop` prints `FEARM_VERDICT=VALID|INVALID` and exits 3 on INVALID. It refuses to run when the DUT
   hostname does not match `FDO_DUT_HOSTNAME`.
2. **Ledger columns**: `perf/runs.csv` gains `channel`, `mode`, `manifest_row` and `proof_kind`; `perf/campaigns.csv`
   gains `channel`, `build_version` and `pair_id`. `bin/perf-ingest.py --long` ingests one line per cell and
   repetition, and refuses an S1 PASS with `proof_kind=none` (see `OFFLOAD-TEST-CATALOGUE.md` §7).
3. **Campaign runner**: the local `full-bench` agent skill (`.agents/skills/full-bench/`, gitignored). It is a
   resumable state machine over the manifest: approval record, rig gate, per-channel image check, job ordering,
   detached `systemd-run` launch on dell2, artifact fetch, cell validation (value, fe_arm verdict, row `hw_proof`),
   reason records (`gated:`, `needs-driver:`, `unsupported:`, `blocked:`, `cabling:`), coverage, and the ledger
   writer that fills the manifest columns and calls `mono-csv-update.py` for rolling.

Still missing, so the affected rows need an ad hoc command per `MONO-MATRIX-BENCHMARK-PLAN.md` or a
`needs-driver:` reason:

- IPsec knobs in `testrig-ipsec-wedge.sh`: cipher (AES-CTR, 3DES), ESN, SA lifetime for rekey under load, and an
  offered-rate SEC policer step (F01–F09, F12, F13).
- Drivers for OpenVPN, GRE/VXLAN/L2TP/SIT, NAT64, NPTv6, multicast, DNS, shaper/CEETM, IRB, tc-flower ACL, IPFIX,
  UDP per path, MTU shrink and the CPS composite rows.
- **LACP driver.** A W8 script that builds a 2×1G bond on dut1 and on the generator, runs iperf3 up, down, both and
  per link, and times failover on a link down. Its MTU and bond changes need an exit trap like the one in harness §7.
- **Namespace guard** for drivers without `RIG_NS` support (refuse when `FDO_DUT` is not dut1).

The public CSV keys its Suricata rows as `Up · IDS on/off`, while the manifest uses the website's `1 stream` and
`8 streams`. The ledger writer reports those rows instead of guessing a mapping; map them by hand.

## 8. Decisions and prerequisites at go-ahead

Scope is fixed: every applicable row on both channels, in both modes (coverage rule). This includes the flow-table
ceiling, the CPU-path rows (OpenVPN, Suricata, other tunnels, NPTv6, QinQ, multicast, DNS) and LACP. What remains:

- Which channel feeds the public CSV columns. This plan assumes rolling, with trixie in its own columns in
  `benchmarks.md`.
- Confirm that the 2×1G cable pair for W8 is in place.
