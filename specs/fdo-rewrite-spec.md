# FDO (formerly ASK2) Architecture — Canonical Index (v1.12)

> **Current status (2026-12-10).** The external-hash path (FE opcode VM, "ehash", "Fork-B" in older text) is the shipping offload mechanism and forwards flows in hardware. The CC-tree model ("top-N flows plus software tail") was never shipped and is retired. The current contract is in [`DUAL-DATAPLANE.md`](../plans/DUAL-DATAPLANE.md) §1 and measured results are in [`benchmarks.md`](../benchmarks.md). Passages below that call ehash retired, experimental or without a confirmed hit, or CC-tree the shipping path, date from August 2026 and are superseded. Register layouts, offsets and keys are not affected.

**Binding production requirement: the control surface is genl/YNL only. debugfs is `CONFIG_NET_FDO_DEBUG_FS` / `CONFIG_FMAN_PCD_DEBUG_FS`-gated and compiled out of production images.** Consumers must never depend on `/sys/kernel/debug/fdo` or `fman_pcd/fe_*`. The genl `fdo` family (UAPI `kernel/fdo/uapi/fdo.yaml`) is the sole production engage/disengage/flow/stats path.

**Status:** Architecture index. This document maps the FDO (formerly ASK2) architecture landscape and does not contain the architecture itself. The full rewrite spec (v1.1–v1.7) was retired on 2026-07-14.

This document is an index. For silicon facts, go to `arch/`. For design intent, go to [`specs/README.md`](README.md). For sequencing, go to [`plans/README.md`](../plans/README.md).

---

## 1. Architecture — where the facts live now

| Old spec § | Topic | Current authoritative source |
|---|---|---|
| §2 (Hardware context) | FMan v3, 210.10.1 microcode, DPAA1 | `arch/fman.md`, `arch/fman-microcode-210-programming-reference.md` |
| §2.4 (Interrupts) | FMan event IRQ wiring | `arch/soc-integration.md` §4 |
| §2.4(6) (M0 verdict) | External hash with FE opcodes is the shipping datapath. | `arch/fman-fe-ehash.md`, `plans/DUAL-DATAPLANE.md` §1 |
| §3 (API surfaces) | pcd_ops, qmgmt_ops, flavor ops | `specs/dpaa1-afxdp-modernization-spec.md` §5 |
| §3.5a (API consumption table) | Which consumer uses which API | `specs/dpaa1-afxdp-modernization-spec.md` §5 |
| §5 (`fdo.ko` module) | ~2800 LOC in-tree OOT module | `kernel/fdo/oot-modules/fdo/` |
| §6 (userspace daemons) | retired daemon design — deleted in v1.3 | `plans/archive/ASK2-IMPLEMENTATION.md` (ASK2 in this historical record = FDO) |
| §11.1 (Flow ceilings) | Flow records are in DDR; admission is limited by `fdo.max_flows` (default 262,144 directions). | `plans/FDO-FLOW-SCALING-PLAN.md`, `arch/muram.md` |
| §12 (Wire format) | CDX ↔ kernel serialization — deleted v1.3 | `plans/archive/ASK2-IMPLEMENTATION.md` (ASK2 in this historical record = FDO) |
| §13 (fman_pcd subsystem) | KeyGen, CC, HM, Policer, replicator | `arch/fman-pcd.md` (pipeline narrative), `arch/fman-microcode-210-programming-reference.md` (register reference) |
| §13.3 (MURAM exhaustion) | gen_pool reservation, chain_create -ENOMEM | `arch/muram.md` |
| §15 (Implementation status) | Per-module STARTED/NOT_STARTED | `plans/OFFLOAD-CAPABILITY-PLAN.md`, `plans/archive/MODULE-INVENTORY.md` |
| §16 (Risk register) | MURAM sizing, HM chain caps | `arch/muram.md`, `plans/DUAL-DATAPLANE.md` |

## 2. Design intent documents (active)

| Document | Topic |
|---|---|
| [`specs/README.md`](README.md) | Complete index of all active design specifications, silicon contracts, feature spikes, and security memos in `specs/`. |
| [`specs/fman-keygen-flow-key-spec.md`](fman-keygen-flow-key-spec.md) | EKFC extraction, CRC-64 hash, flow key layout and extraction order. |
| [`specs/dpaa1-afxdp-modernization-spec.md`](dpaa1-afxdp-modernization-spec.md) | Shared kernel driver substrate (PCD, QMgmt, AF_XDP ZC) serving all consumers. |
| [`specs/vpp-dpaa1-ls1046a-spec.md`](vpp-dpaa1-ls1046a-spec.md) | VPP AF_XDP integration on DPAA1. |
| [`plans/DUAL-DATAPLANE.md`](../plans/DUAL-DATAPLANE.md) | S0↔S1↔S2 dataplane state machine, reversibility contract and per-interface CLI (`offload ipv4`, `offload ipv6`). S1 (FDO) = external hash with FE opcodes; misses go to the kernel. |
| [`plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md) | **Single authoritative execution plan** — milestones M2–M8, gates, live TODO list. |
| [`plans/archive/ASK2-PRODUCTION-ARCHITECTURE.md`](../plans/archive/ASK2-PRODUCTION-ARCHITECTURE.md) | **Course-correction plan (2026-08-11; ASK2 in this historical record = FDO)** — production architecture (mainline control plane, NXP DPAA1 data plane, **no debugfs in production**) + 6-phase plan (Phases 1–6). The three silicon deltas for M3 OPEN: RCCB AD species, `t_ExtHashResult` record, `OFFLOAD_SUPPORT_EN`/FE-pool. Supersedes the v1.11 "FE-VM ehash dead end" framing for the HIT path. |

## 3. Hardware silicon reference (arch/)

| Document | Topic |
|---|---|
| `arch/fman-microcode-210-programming-reference.md` | **Authoritative** 210.10.1 register/FE/resource reference. Read this first for any register question. |
| `arch/fman-fe-ehash.md` | The shipping offload path: FE-VM init contract, external hash records and reversibility contract. |
| `arch/fman-pcd.md` | PCD pipeline overview: Parser→KeyGen→CC→Policer→Manip. |
| `arch/fman.md` | FMan v3 plumbing (BMI, QMI, FPM, DMA, ports, mEMAC). |
| `arch/muram.md` | MURAM budget and allocation model. Flow records are in DDR. |
| `arch/dpaa1-architecture.md` | DPAA1 programming model primer. |
| `arch/README.md` | Complete arch/ document index. |

## 4. Execution plans (plans/)

| Document | Topic |
|---|---|
| `plans/FDO-MASTER-PLAN.md` | **THE authoritative FDO execution plan (v1.0.0, 2026-07-19).** Ground state, gaps A–E, binding decisions, milestone chain M2–M8 with gates, live TODO list, open defects, harness/gate mechanics, superseded-doc register. Read this and nothing else for sequencing. |
| `plans/archive/ASK2-PRODUCTION-ARCHITECTURE.md` | **Course-correction (2026-08-11; ASK2 in this historical record = FDO).** Production architecture + 6-phase plan. See the top correction banner for the M3 reframe and the genl-only/no-debugfs binding requirement. |
| `plans/DUAL-DATAPLANE.md` | Dataplane state machine (S0/S1/S2) and CLI contract. |
| `plans/archive/TF-2026-07-18-001-function-inventory.md` | Stub/type-drift inventory (F-01–F-23) feeding the master plan §5 re-land series. |
| `plans/FDO-PERFORMANCE-TEST-HARNESS.md` | Current heidi→DUT `device-a`→HELGA throughput harness (supersedes the retired LXC/third-board `plans/archive/TRAFFIC-HARNESS.md`). |
| `plans/OFFLOAD-CAPABILITY-PLAN.md` | Per-capability vendor-vs-FDO mechanism reference (supersedes the dated `plans/archive/OFFLOAD-CAPABILITIES.md` v2.1 snapshot). |
| `plans/archive/MODULE-INVENTORY.md` | Delivered kernel patch inventory (107 board patches as of 2026-07-18). |

## 5. Architecture decision records (archive; ASK2 in this historical record = FDO)

| Document | Topic |
|---|---|
| `plans/archive/ASK2-PATH-A-ARCHITECTURE-DECISION-RECORD.md` | **Combined Path A decision record** — Part 1: NXP ASK-vs-FDO comparative analysis (Path A origin), Part 2: Architecture review (five simplifications), Part 3: Course-correction execution plan (five phases, 28-patch audit). All three parts superseded by Fork B — FE-VM ehash (July 2026). |
| `plans/archive/ASK2-IMPLEMENTATION.md` | Historical implementation plan — superseded by Fork-B (ASK2 in this historical record = FDO) |
| `plans/archive/ASK2-JOURNEY-REVIEW-2026-07-18.md` | Journey review (M2 PASS, M3 infrastructure, NXP SDK oracle comparison; ASK2 in this historical record = FDO) — folded into `plans/FDO-MASTER-PLAN.md` §1/§2/§3/§4/§6 (archived 2026-07-19) |
| `plans/archive/ASK2-DEVELOPMENT-PLAN.md` | Phase 0–6 execution plan (ASK2 in this historical record = FDO) — folded into master plan §1/§3/§4/§5/§7 (archived 2026-07-19) |
| `plans/archive/COMPLETION-PLAN.md` | Cross-track DPAA1/VPP/FDO roadmap — folded into master plan §4/§7 (archived 2026-07-19) |
| `plans/archive/ASK2-PHASE2-AUTOMATION-PLAN.md` | Flow-offload automation T1–T6 (ASK2 in this historical record = FDO) — folded into master plan §5 M5 + §6 (archived 2026-07-19) |
| `plans/archive/ASK2-PERFORMANCE-MODERNIZATION.md` | cdx.ko parity + opcode gaps (ASK2 in this historical record = FDO) — folded into master plan §4/§5/§7 (archived 2026-07-19) |
| `plans/archive/ASK2-F3-F6-UNBLOCK-PROPOSAL.md` | F3/F6 bisect findings (ASK2 in this historical record = FDO) — folded into master plan §6 (archived 2026-07-19) |
| `plans/archive/ASK-PLANS.md` | 2026-06-09 doc hub (ASK2 in this historical record = FDO) — role superseded by this index + master plan §8 (archived 2026-07-19) |

---

*Maintainers: when you add a new architecture fact, file it under the appropriate `arch/`, `specs/`, or `plans/` document — do NOT expand this index. This index exists solely to redirect readers who follow old § references.*