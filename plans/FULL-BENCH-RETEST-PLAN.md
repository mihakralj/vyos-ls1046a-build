# Full benchmark retest: rolling and trixie, S0, S1 and S2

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
enabled at runtime, otherwise record `gated:`), or `NA`. `vpp` is `Y` when the row has a native VPP equivalent in
the shipped VyOS `vpp` CLI, otherwise `NA`. `vpp_equiv` names that equivalent, or for `NA` gives the reason
(`unsupported:` or `n/a:`). `rolling_vpp` and `trixie_vpp` hold the best passing S2 values.

**S0/S1 coverage rule.** Every applicable row gets four cells: rolling S0, rolling S1, trixie S0 and trixie S1. No row is
measured on one channel only, in one mode only, or spot-checked on either channel. The only rows without cells are
the rows that are not VyOS features (CARP, captive portal, web proxy) and the S0 cell of offload-only rows
(`sw=NA`, such as engage delay). A cell that cannot be measured is recorded with
the reason and blocks sign-off. It is never left blank by choice.

**S2 (VPP) coverage rule.** Every manifest row is audited in the `vpp` column. Each `vpp=Y` row gets two more
cells, rolling S2 and trixie S2. If the exact image does not provide the audited equivalent on one channel, record
that explicitly for that cell. A `vpp=Y` row without a working driver remains open, not unsupported. Preserve the
original feature, direction, frame size, metric and test criteria. A Linux fallback or mixed VPP/Linux forwarding
path does not count as an S2 result. S2 does not replace or reuse either S0/S1 column.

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
- **dut2 stays idle and powered**, with no reboot or smoketest, while dut1 runs. dut1 eth1/eth2 are cabled to
  dut2 eth1/eth2 at 1G, and a link flap there demotes offloaded flows on dut1 eth3/eth4 to PARTIAL/SW. The only
  dut2 reconfiguration would be the W8 bond job, which borrows it as a transit peer (§7) and undoes every change.
  It runs only with `FB_DUT2_OK=1`, which needs a separate maintainer approval; without it the bond rows stay
  `blocked:`.
- TRex claims both X710 ports on a Dell (`bin/trex/trex_cfg-dell1.yaml` binds `01:00.0` and `01:00.1`), which takes
  dut2's `n106` path offline. That is acceptable while dut2 is idle. `bin/testrig-trex-rebind.sh` restores i40e,
  `n106` and the iperf services after each TRex block.

### 2.2 Order and drift anchors

```mermaid
flowchart LR
  P0[Phase 0<br/>preflight] --> R[Block R<br/>rolling, all waves<br/>S0 + S1]
  R --> T[Block T<br/>trixie, all waves<br/>S0 + S1]
  T --> A[Block A<br/>rolling anchors]
  A --> V[Block V<br/>dut1 VPP<br/>rolling + trixie S2]
  V --> X[Block X<br/>dut2 crossover<br/>trixie, ns-capable cells]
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

### 2.4 VPP block (S2)

- The `d3-vpp` release gate checks transitions and connectivity, not performance. Run S2 separately on dut1 after
  the S0/S1 matrix and rolling drift anchors, before the dut2 crossover. Do not change the active S0/S1 runner state.
- Applicability comes from the VyOS `vpp` CLI: forwarding over linux-cp routes, 802.1Q and nested VLAN
  sub-interfaces, `nat44`, `acl` (including `permit-reflect`), `ipfix`, and `interfaces vpp` bridge (with BVI),
  bonding, GRE, IPIP and VXLAN. Rows that are Linux-only (WireGuard, OpenVPN, L2TP, PPPoE client, NAT66,
  NPTv6, NAT64, shaping, multicast, multi-WAN, Suricata, router-terminated traffic), FDO-specific, or 9k MTU are
  `NA`. IPsec uses `vpp settings ipsec-acceleration`, which mirrors kernel xfrm SAs into VPP in route mode. It covers
  AES-GCM and AES-CBC; AES-CTR and 3DES are `NA` because the mirror does not match the kernel's algorithm names, and
  so are the Linux crypto-provider rows. IPsec under VPP is untested on this board: before its S2 rows, confirm that
  the SAs appear in `vppctl show ipsec sa` and that ESP is not forwarded by Linux.
  The current VPP setup is limited to MTU 1766; see [VPP setup and limits](VPP.md). Before the first S2 run on each image, confirm that every listed equivalent commits and appears in `vppctl`.
- Cold boot each S2 image with the needed CPU and hugepage resources verified. Disengage FDO before assigning
  both test ports to VPP; keep management outside VPP. Capture the VPP version, CPU allocation and config,
  `vpp-check`, and before/after VPP interface and zero-copy RX counter deltas on the relevant ingress ports.
  Also verify that FDO stays disarmed and capture feature-specific proof. Restore the original test-port and
  resource settings afterward and recheck the routed S1 anchor.
- Key S2 evidence and coverage by manifest row ID and channel. Store repetitions and proofs separately from
  S0/S1, ingest validated repetitions as `S2`, and report paired deltas separately. The full-bench runner
  currently schedules only S0/S1. Before the S2 block can run or be signed off, it needs S2 drivers and
  validation. Do not publish S2 figures into the existing Mono CPU/HW columns.

### 2.5 Repetitions and reporting

- iperf3 rows: REPS=3, DUR=15 s, OMIT=3 s (MONO convention). Report the best rep, as `benchmarks.md` does, and keep
  all reps in the raw CSV. `testrig-fdo-matrix.sh` keeps its own steady-state window (DUR=10, STEADY_FROM=3,
  BIDIR_DUR=20, BIDIR_STEADY_FROM=12).
- Congestion control: single-stream TCP runs with `-C cubic`; multi-stream TCP runs with `-C bbr`,
  the generator default (with `fq`). BBR's PROBE_RTT phase drops one flow by about 19 % for about 200 ms every 10 s,
  which with a single stream pulls the 30 s window mean about 2 % below line rate (S0 and S1 alike). The rule lives in
  `bin/testrig_iperf.py` (`congestion_arg`, `expected_congestion`); every driver checks
  `end.sender_tcp_congestion` and `end.receiver_tcp_congestion` and fails the rep on a mismatch. An explicit `-C` in `IPERF_ARGS` (parity profile)
  takes precedence. Never omit `-C`: an iperf3 server up to 3.18 keeps the previous client's algorithm and would send
  `-R` and `--bidir` data with it. Rows that end on the router follow the same rule; VyOS makes `bbr` its default.
- TRex rows: NDR/PDR/MRR binary search with three confirming trials. Flow scaling: REPS=2 per flow count.
- CPS and latency: three runs; use the highest passing CPS or lowest passing latency, and keep the p99 from the selected run when available.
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

**LACP (W8)** is part of the full list. It runs over the dut1<->dut2 eth1/eth2 1G pair with dut2 as transit
peer (§7). If either DUT's eth1/eth2 is down at go-ahead, the five W8 rows are a recorded `cabling:` blocker, not
a skipped scope.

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

- The manifest has `rolling_sw`, `rolling_hw`, `trixie_sw`, `trixie_hw`, `rolling_vpp` and `trixie_vpp` columns. Fill the S0/S1 cells from the wave CSVs and the S2 cells from Block V (§2.4).
  Each cell is the best of its PASS repetitions (highest for rate, lowest for metrics such as latency and loss)
  plus a raw-file reference. An S1 cell also needs the proof named
  by the row's `hw_proof`, and every cell needs a VALID `fe_arm` verdict.
- The public CSV has one VyOS CPU column and one VyOS HW column, and `bin/mono-csv-update.py` writes only those
  (`v1`/`v2`). **Rolling feeds the public columns**, because `main` publishes it and the file keeps the upstream
  website schema.
- **Both channels are recorded in CSV**: `full-bench.py ledger --write` writes
  `benchmarks/vyos-channel-comparison.csv` with one line per row and mode: `rolling`, `trixie` (best passing value or failure
  reason), `delta_pct` (trixie vs rolling) and `better` (`=` inside ±2 %, lower-is-better metrics such as latency,
  loss and failover inverted), plus both image names. `perf/runs.csv` carries every repetition with its `channel`.
- A trixie value that differs from rolling by more than the anchor spread gets a one-line note. Name a known cause
  where one exists: PREEMPT_LAZY on Linux 7.4, or fastnetmon being enabled only on rolling.
- A row is complete only when all four S0/S1 cells (and both S2 cells for `vpp=Y` rows) hold a value or a recorded failure reason (coverage rule).
  The campaign is not signed off while any applicable row is incomplete.
- Update `benchmarks.md` after Block A, never from one block alone. Stage the change for review.

## 7. Tooling

Ready (offline-tested with mocks and dry runs, no rig run yet):

1. **S0/S1 toggle and `fe_arm` sampler**: `bin/testrig-fdo-mode.sh s0|s1|status|sample-start TAG|sample-stop TAG
   s0|s1`. It sets the mode, waits for the armed or empty `fe_arm` state, and samples it once per second on the DUT.
   `sample-stop` prints `FEARM_VERDICT=VALID|INVALID` and exits 3 on INVALID. It refuses to run when the DUT
   hostname does not match `FDO_DUT_HOSTNAME`.
2. **Ledger columns**: `perf/runs.csv` gains `channel`, `mode`, `manifest_row` and `proof_kind`; `perf/campaigns.csv`
   gains `channel`, `build_version` and `pair_id`. `bin/perf-ingest.py --long` ingests one line per cell and
   repetition, and refuses an S1 PASS with `proof_kind=none` (see `OFFLOAD-TEST-CATALOGUE.md` §7).
3. **Universal row adapter**: `bin/testrig-bench-cell.py run` reads a job's manifest rows from
   `$OUTDIR/rows.json`. For each row it:
   - sets up the topology at runtime and runs `REPS` reps;
   - proves the S1 path (ehash hit deltas, xfrm offload state, CEETM offload, tc `in_hw`, WGFP counters);
   - writes one `cells.csv` line per rep, or a reason line (`gated:`, `needs-driver:`, `unsupported:`, `blocked:`,
     `cabling:`);
   - restores everything it changed, including on SIGTERM.

   The port-to-port rows (routed, NAT44/66, port forward, VLAN, PPPoE) run one `testrig-offload-quick.sh` cell
   per rep, using the `bin/fdo-matrix-table.py` direction mapping. The adapter never changes the S0/S1 mode, and
   `self-test` covers its parsers and verdict rules.
4. **S0 in the jumbo drivers**: `testrig-fdo-9k.sh` and `testrig-fdo-bridge.sh` take `FDO_MODE=s0|s1` and
   `FB_FEARM_TAG`, and sample fe_arm per measured phase into `$OUTDIR/fearm.txt`.
5. **Campaign runner**: the local `full-bench` agent skill (`.agents/skills/full-bench/`, gitignored). It is a
   resumable state machine over the manifest with these parts:
   - approval record, rig gate and per-channel image check;
   - job ordering and job routing: `self` for the two jumbo drivers, `adapter` when the adapter handles every row
     of a job, otherwise a `legacy` driver template;
   - detached `systemd-run` launch on dell2, one attempt directory per launch. The wrapper switches the mode,
     samples fe_arm, and always restores S1, including on stop;
   - automatic recording on the first finished poll: `cells.csv`, or the mapped `quick9k-*`, `quick-wan-*` and
     `bridge-9000.csv` files, with the job's fe_arm verdict. Cell validation checks the value, the fe_arm verdict
     and the row's `hw_proof`;
   - reason records, coverage, and the ledger writer, which fills the manifest columns and calls
     `mono-csv-update.py` for rolling.

   Its first run is a supervised shakedown of one job of each kind (see the skill).

Results of the remaining legacy jobs (WireGuard parity/multi, the TRex NDR and flow ladders, `testrig-fdo-matrix.sh`
WGFP combos, PPPoE fragmentation, engage delay, and the S0 crypto providers) are recorded by hand from their outputs
with `full-bench.py record`. These rows have no driver yet and need a `needs-driver:` reason until one exists:

- Port forward over PPPoE (M036–M042). NAT+PPPoE+VLAN (M049–M054) is measured only by `testrig-fdo-wan.sh`
  (`wanfull-*`), and the runner maps those results.
- Multi-WAN (M089–M094): `testrig-fdo-wan.sh` runs the combined-WAN cells, not a multi-WAN policy.
- LACP (M253–M257) is in the adapter's `bond` handler: 802.3ad `bond91` (layer3+4) on dut1 and dut2 over their
  eth1/eth2 1G pair, routed dell1 `10.99.61.112` -> dut1 eth3 -> bond -> dut2 eth4 -> dell2 `n106`
  `10.99.62.113` on fresh prefixes (dut2 mirrors dut1's `10.99.x.185` plan). dut1 is the device under test (mode,
  ehash proof); failover is timed by a dut1 member link down under load. It needs `FDO_DUT2` in `testrig.env`,
  refuses while dut2 runs iperf3 or either DUT's eth1/eth2 is configured or down, and undoes all config.
- **Namespace guard** for drivers without `RIG_NS` support (refuse when `FDO_DUT` is not dut1).

The public CSV keys its Suricata rows as `Up · IDS on/off`, while the manifest uses the website's `1 stream` and
`8 streams`. The ledger writer reports those rows instead of guessing a mapping; map them by hand.

## 8. Decisions and prerequisites at go-ahead

Scope is fixed: every applicable row on both channels, in both modes (coverage rule). This includes the flow-table
ceiling, the CPU-path rows (OpenVPN, Suricata, other tunnels, NPTv6, QinQ, multicast, DNS) and LACP. Only the
maintainer go-ahead and the dut2 decision below remain open:

- Decided: rolling feeds the public CSV; both channels and their deltas go to
  `benchmarks/vyos-channel-comparison.csv`.
- Decided: W8 uses the dut1<->dut2 eth1/eth2 1G cabling (link verified at 1000 Mb/s on both DUTs).
- Approved: F12 (2x SEC policer CIR in pps steps) and the dell2 `pfifo_fast` root qdisc for the IPsec rows.
- Open: borrowing idle dut2 as the W8 bond transit peer (additive config on dut2 eth1/eth2/eth4, undone on exit).
  Until approved, the W8 bond rows are recorded `blocked:`.
- Generators: dnsperf, jq, openvpn and pppoe are installed on both Dells. The PPPoE client secret is read from
  dell1 `/etc/ppp/chap-secrets` (`PPPOE_USER`).
