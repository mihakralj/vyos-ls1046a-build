# FDO (formerly ASK2) & Imported Mono ASK Dataplane Regression Tests

This directory imports the complete DUT test directory from
NXP ASK ([we-are-mono/ASK](https://github.com/we-are-mono/ASK/tree/b6638492706edefb211a21c26ed79a78410d1967/tools/tests)),
together with the original runner, testing guide and required support packages.
The test scenarios retain their original assertions and GPL licensing;
the runner, shared transport and documentation are adapted for this repository.
The upstream snapshot is commit `b6638492706edefb211a21c26ed79a78410d1967`;
the unchanged capacity module's Git blob matches that snapshot.

See [testing.md](testing.md) for the `dell1`/`dell2`, `device_a`/`device_b` wiring,
dependency setup, safe invocation and existing image/TFTP tools.

## Files

| File or directory | Purpose |
|---|---|
| [run_test.py](run_test.py) | Collect locally or stage/launch one hardware worker on `dell2` |
| [bench.json](bench.json) | DUT management, data NICs, namespaces and endpoint addresses |
| [conftest.py](conftest.py) | Shared DUT SSH and LAN/WAN fixtures |
| [ask_orch/](ask_orch/) | Existing orchestration code, SSH profiles, capability gates and artifacts |
| [askd_agent/](askd_agent/) | Existing framed protocol and observation operations; temporary stdio agents |
| [dut/](dut/) | Original staged DUT helper programs; excluded from test discovery |
| [golden/](golden/) | Original expected results and kernel-log allowlist |
| [requirements.txt](requirements.txt) | Pinned Python dependencies |
| [_harness_tests.py](_harness_tests.py) | Host-only adapter regressions; run explicitly |
| [fdo_fe_orphan.py](fdo_fe_orphan.py) | Host FE ownership and G3 failed-delete regressions; run explicitly |
| [fman_port_recover_offset.py](fman_port_recover_offset.py) | Host W4-2 FE workspace recovery fault injection (F-356: ownership, applicability, F-274 busy, barrier, readback, D3 injection) |

## Coverage Boundaries

| Group | Required backend | Current rig |
|---|---|---|
| Portable cases in [smoke.py](smoke.py) | Existing dual-stack routing and SSH | Applicable to `device_a` and `device_b`; no offload claim |
| `flowtable_*` | Native Linux-flowtable/CDX adapter, status API and KASAN | Compatibility-skipped on both current images |
| Multicast, reassembly and mixed profiles | Native-flowtable/CDX features and KASAN | Compatibility-skipped; retain feature-specific checks |
| `ipsec_*`, `cdx_ioctl_*` and DPA tests | CDX, KASAN and the selected debug/feature interfaces | FDO is not CDX; vendor production image lacks instrumentation |
| [abi_snapshot.py](abi_snapshot.py) | Imported ioctl constants and committed golden snapshot | Host-only; does not inspect the running DUT's ABI |
| Original agent/boot smoke cases | KASAN, compatible agent and complete retained boot history | Separate from portable checks |
| Wi-Fi cases | Wi-Fi hardware, matching signed probe/driver binaries and instrumentation | Not part of this wired rig |

The original directory contains 549 collected cases. Nine portable checks were
added without deleting those scenarios. Host adapter checks are separate from
hardware coverage and are not counted as DUT proofs.

The assembled-source CI workflow runs a selected host-only test set under
coverage.py and imports its Python report and two C harness reports into
SonarQube. These reports do not measure DUT or full-suite coverage. When Sonar
is requested, CI also requires a `SONAR_GATE_TOKEN` repository secret whose
principal can read the project's exact-analysis quality gate; the ephemeral
analysis token is separate. A missing or non-passing gate fails that check.

The G3 host cases in `fdo_fe_orphan.py` exercise the `FLUSH_FLOWS` handler,
policy sweep and FE owner-retention code with a mocked FMan delete. The
timeout case must report `UNRESOLVED`, preserve the owner and refuse
re-admission after another flush. The clean control must report `RETIRED`.
This does not test wire containment, restart persistence or silicon faults.

The `readmit` case covers the opt-in W4-3 `fe_orphan_readmit` retry: a
quarantined key is released only when its retried delete settles (`0`,
`-ENOENT`, `-ESTALE`), a timeout or latched INV0 keeps it held, and an
emergency slot is never readmitted. It does not prove DDR-walker
quiescence after a natural SYNC timeout.

Changing a DUT address is not a backend port. In particular, `/proc/cdx_flowtable`,
native generation cookies, CDX ioctl layouts and allocator fault controls have
no assumed FDO equivalents. Missing capabilities remain visible as skips;
`--release` makes selected skips fail. New FDO ports should reuse the numbered
packet, lifecycle, rollback and resource-reuse scenarios while asserting real
FDO state and preserving independent delivery/offload evidence.

## Verification Status

Only tests marked `fdo` run by default; the imported upstream scenarios,
`smoke.py` and `abi_snapshot.py` do not exercise FDO (they need CDX, KASAN and
the DUT UART agent), so they and the host adapter checks are filtered out unless
`FDO_INCLUDE_NON_FDO=1`. [fdo_offload.py](fdo_offload.py) holds 36 cases: `fdo.ko`
loaded with both ports armed, plus IPv4/IPv6 UDP and TCP unicast forwarding
proven by FMan ehash per-record packet counts. On 2026-10-10 34 pass live (the 2 planned-feature gates, bridge and IPsec, fail by design) on
`device_a` (`device-a`) through `dell2`, and the traffic tests fail with the ports disengaged
(`vyos-offload-fdo --port 0x10|0x11 family 0`; re-engage with `family 3`).
`dell2` needed `python3.14-venv`, `git`, `ethtool`, `conntrack`, `nftables`,
`dnsmasq-base`, `ppp` and `python3-scapy`; `dell1` got the same tools except the
venv package.
The launcher needs an SSH agent holding `vyos_key` and `admin_key`.
