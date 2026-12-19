# T-OA-D4 (`#19`): WGFP Spread+P6 1-in-57 FMan-Global Wedge Diagnosis & Re-Test Gate

**Status: Forensic correlation with `F-338` complete; post-`F-338` 60-cycle cold-boot silicon confirmation required before closure.**

## 1. Forensic Evidence (`/mnt/builds/wgfp/plan/wedge-106/`, captured 2026-11-10)

Inspection of the archived `device-b` wedge capture reveals two simultaneous failures:

1. **Global QMan management-command stall (`wgfp-stats.txt`):** every single one of the 9 QMan sink FQs (`0x2bf..0x2c9`, across both ports 5 and 6 and all 4 CPUs + ORP channel) timed out on `QUERYFQ_NP` with `query_err=-110` (`-ETIMEDOUT`), alongside `xmit_fail=1683` and `orp_wait_fail=12`.
2. **Secondary FMan INV0 stall (`fe_extc.txt` & `dmesg.txt`):** `fmfp_extc: 0x80000000 (INV0=1)` (`F-256 delete SYNC failed (-110)`).

## 2. Correlation with `F-338` (`qm_set_memory()` arm64 PFDR Corruption)

- `wedge-106` occurred on **2026-11-10** (with 2 active WGFP tunnel devices, `wgm0` and `wgm1`), nearly four weeks before **`F-338`** (`bin/kernel-fixups/F_338.py`, commit `06b23f83` on 2026-12-06) fixed the arm64 QMan private-memory bug in `drivers/soc/fsl/qbman/qman_ccsr.c`:
  - `qm_set_memory()` zeroed the FQD and PFDR windows through a write-back cacheable `memremap()` without `dcache_clean_inval_poc()` on arm64 (`97777078d695`).
  - Dirty zero lines written back after `INIT_PFDR` zeroed 11–17 PFDR free-list nodes per cold boot; once high queue depth popped a zeroed PFDR node, QMan enqueue paths stalled globally.
- **Candidate hypothesis & caveats:** `F-338` is a plausible candidate contributor to the pre-Dec-6 1-in-57 wedge rate under saturated WGFP spread+P6, **not** a proven causal explanation of `wedge-106`. Two open caveats remain from the `wedge-106` logs: (a) `eth0` ARP still resolved at `t=5246s` and `t=5362s` after the `t=5229s` `F-256` timeout (whereas `F-338` PFDR `head=0` stalls all DPAA ports including `eth0`), and (b) `F-338` does not establish that PFDR exhaustion causes QMan `QUERYFQ_NP` management commands to return `-ETIMEDOUT` (`query_err=-110`). Therefore, a post-`F-338` live stress gate is mandatory to determine whether a distinct WGFP/FMan wedge still reproduces.

## 3. Closure Gate (Silicon Verification Required)

Per `AGENTS.md` and `plans/FDO-MASTER-PLAN.md` §4.10 (`T-FR-Q3`), forensic correlation does **not** close `T-OA-D4` on silicon:

1. **Host regression guard (active):** `tests/test_t_oa_d4_wgfp_wedge_guard.py` (wired into `bin/ci-lead-regression-gate.sh`) ensures `F_338.py` (`dcache_clean_inval_poc`) remains manifested and applied on both `rolling` (`6.18.x`) and `trixie` (`7.4.x`).
2. **Live board gate (pending bench run):** Run >= 60 cold-boot saturated WGFP spread+P6 (`wgfp_rx_fast=2`, `spread=1`) cycles on a post-`F-338` production image (`rolling` `6.18.68+` and `trixie` `7.4-rc7+`) with serial console capture active (`sercap.py` ready; do NOT invoke `fmstall.py`/`fman-wedgecap.py`).
   - If 0/60 wedge: record `T-OA-D4` **not reproduced in 60 post-F-338 runs** with image SHAs and counter logs.
   - If any wedge reproduces: capture serial FPM/QMan registers before power-cycling to isolate a distinct non-`F-338` cause.
