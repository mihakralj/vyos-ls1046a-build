# plans/archive/

Historical design and forensic documents preserved for bisect/audit purposes. These files describe approaches that have been **abandoned**, **superseded**, or are **dated snapshots** of work that has since landed (or been replaced).

**Do not consult these for current architecture.** They are kept because:

1. They contain accurate facts about silicon behaviour and kernel/driver internals that may be useful when re-investigating a problem.
2. They document why we chose the path we are on (the alternatives we ruled out).
3. They are reachable from older Qdrant memory entries that pre-date the archive move; preserving the filenames keeps those memory entries valid.

**Redirect-note policy (2026-07-19, user decision):** archived docs do **not** keep a redirect stub at their old `plans/` path — `plans/` holds live documents only. Instead each archived doc has a sibling `<name>.archive-note.md` here recording where the content went and which qdrant-cited old path it replaces. Old `plans/<name>.md` paths cited in pre-2026-07-19 memory entries resolve by looking up `<name>.md` (or `<name>.md.archive-note.md`) in this directory.

For current state, see (in order of authority):

- `plans/ASK2-MASTER-PLAN.md` — **The authoritative VyOS Frontier execution plan.**
  Missing-feature inventory, ordered remaining tasks, contracts, acceptance,
  defects and document ownership. Archived milestones are evidence, not
  current task queues. `plans/ASK2-VENDOR-PARITY.md` owns current comparison
  method and evidence.
- `specs/dpaa1-afxdp-modernization-spec.md` — **the authoritative cross-flavor source-of-truth** (one DPAA1 driver core + `pcd_ops`/`qmgmt_ops`; the FMan PCD subsystem now lives in the common board stack, built-in for default/vpp/ask).
- `specs/ask2-rewrite-spec.md` — ASK2 architecture index (v1.12).
- `specs/vpp-dpaa1-ls1046a-spec.md` — VPP-flavor (AF_XDP) design spec.
- `plans/DUAL-DATAPLANE.md` — S0↔S1↔S2 state machine + per-interface CLI contract.
- `plans/archive/ASK2-PATH-A-ARCHITECTURE-DECISION-RECORD.md` — **combined Path A decision record** (merged 2026-07-14) in three parts: (1) ASK-vs-ASK2 comparative analysis, (2) architecture review, (3) course-correction execution plan.

## File index

| File | Topic | Why archived |
|---|---|---|
| `ASK2-PRIORITIZED-TASKS-2026-10-23.md` | Ordered task view of 2026-10-23 | Most items closed; the order is in `plans/ASK2-MASTER-PLAN.md` §3 |
| `ASK2-MASTER-PLAN-2026-12-06.md` | Exact pre-cleanup master snapshot (v2.45.0, commit `7c9f8d71`) | Closed Oct–Nov gate narratives (G1–G5b/G8/G10, T1–T6, F-266/A14 transit history, Nov 9 G4 probe table, superseded Oct 27 LCV design), resolved §5 defect rows, and the full R&D Edge Channel (§1.4/§4.11, extracted into the proposal now archived below) pruned from the live master v2.46.0 |
| `ASK2-MASTER-PLAN-2026-12-06-v2.46.0.md` | Exact pre-rewrite Frontier predecessor (commit `deb4ceef`) | Preserves the v2.46.0 release-line plan, its milestone structure and cross-references before the project became Frontier; superseded by `plans/ASK2-MASTER-PLAN.md` v3.0.0 |
| `ASK2-EDGE-CHANNEL-PROPOSAL.md` | Historical R&D edge-channel proposal and 2026-12-06 static porting analysis | Folded into `plans/ASK2-MASTER-PLAN.md` §1.4 and §4.10; task IDs map from `T-EDGE-*` to `T-FR-*`; proposal retired when the whole build became Frontier |
| `ASK2-MASTER-PLAN-2026-10-15.md` | Exact pre-consolidation master snapshot | Completed baselines, silicon investigations, closed milestones/defects and archive map removed from the live task list; open rewrite tasks folded into master v2.32.0 |
| `ASK2-MASTER-PLAN-2026-10-19.md` | Exact pre-cleanup master snapshot (v2.33.2 plus the T-M8-3 closure) | Closed-gate evidence: per-port disable, factory default on `.145`/`2149`, 23-cell regression battery, T-PARITY-10 same-session A/B, harness verdicts, bridge B6/B7a repeat and soak, PPPoE ASK2-side fragmentation, IPsec Tier 1 run, T-M8-3 counters/`get-flow`/KUnit; live master v2.34.0 keeps one-line pointers |
| `ASK2-REWRITE-PLAN.md` | Full final rewrite review, including vendor records and old measurement protocol | Duplicate live task queue retired 2026-10-15; pending tasks now in master, current method/evidence in `plans/ASK2-VENDOR-PARITY.md` |
| `ASK2-VENDOR-PARITY-2026-10-15.md` | Exact provisional single-run scoreboard and F-266 setup evidence | Current paired campaign supersedes old tables; no final campaign result asserted by the cleanup |
| `ASK2-BRIDGE-OFFLOAD-PLAN-2026-10-15.md` | Exact B0–B6/B7a design/result history and superseded alternatives | Active bridge plan reduced to B7b, mixed-role/multi-table/IRB gaps and current-image acceptance |
| `ASK2-BRIDGE-OFFLOAD-ARCHITECTURE-ANALYSIS.md` | Completed vendor bridge mechanism/topology investigation | Historical recommendations and gap status superseded by the remaining-work bridge plan; reference evidence retained |
| `ASK2-PPPOE-OFFLOAD-PLAN-2026-10-15.md` | Exact parser probe, F-260/F-261/F-262, rig and fragmentation history | Active PPPoE plan holds remaining acceptance and missing vendor features; normal PPPoE no longer gated on soft parser |
| `ASK2-IPSEC-OFFLOAD-PLAN-2026-10-15.md` | Original Tier 1/2 draft | Preserves the superseded CC-leaf, per-feature CLI and transport-mode scope proposals; current IPsec draft follows ehash and master-plan scope |
| `ask2-wireguard-plan.md` | Completed WireGuard software-throughput work: baseline, stage -1 lockdep finding, patches 4011/056/057/4016, E1/E2, P2b-1 results, conntrack-hook analysis | Work done and shipped (`tx_lanes=3`); remaining items folded into `plans/ASK2-WIREGUARD-FASTPATH-PLAN.md` |
| `ask2-wireguard-matrix-106-vs-185.md` | 2026-10-12/13 nine-cell WireGuard matrix, `device-b` vs `device-a` (image 2243) | Completed measurement record; re-run on the shipping image is an open task in the active WireGuard plan |
| `OFFLOAD-CAPABILITY-PLAN-2026-10-15.md` | Exact pre-consolidation capability plan: vendor `.110` verification, shipped routed/NAT/policer/VLAN records (retired CC-leaf+HMTD path, freeze root cause), original build order | Active `OFFLOAD-CAPABILITY-PLAN.md` keeps remaining capabilities only |
| `CC-ACL-OFFLOAD-PLAN-2026-10-15.md` | Exact pre-consolidation ACL plan: Phase 0, the CC match-walker root-cause hunt, `0193`, Phase 1 (`0194`, verified 2026-09-06) | Active `CC-ACL-OFFLOAD-PLAN.md` keeps the open Phase 2 drop ACL |
| `DUAL-DATAPLANE-2026-10-15.md` | Exact v1.6 dual-dataplane plan: evidence base, M0–M2 results, CC-tree vs ehash re-litigation, original M0–M8 graph, superseded `offload ask` CLI | Active `DUAL-DATAPLANE.md` keeps the binding runtime/CLI contract |
| `ASK2-WIREGUARD-FASTPATH-PLAN-2026-10-15.md` | Exact pre-consolidation fast-path plan: P0 feasibility, P1 (G1 PASS), P2a lab seal, alternatives, closed open items | Active plan reduced to remaining phases P2b-2 onward and open items |
| `ASK2-VS-VENDOR-THROUGHPUT.md` | 2026-10-06 A6 throughput/retransmit scoreboard | Historical image/method, replaced for current comparison by `plans/ASK2-VENDOR-PARITY.md` |
| `ASK2-PHASE0.4-PERFORMANCE-REPORT.md` | Completed packet-rate/IMIX/flow-scale report | Historical results are not 0551 current-image parity acceptance |
| `ASK2-PATH-A-ARCHITECTURE-DECISION-RECORD.md` | **Combined Path A decision record** in three parts: (1) ASK-vs-ASK2 comparative analysis — forensic SDK evidence, sequence diagrams, residual-state model, Path A/B/C options; (2) Architecture review — five simplifications, LOC reduction table, component dispositions; (3) Course-correction execution — five phases, 28-patch KEEP/ARCHIVE/PARTIAL audit, M2 gate findings | Superseded by Fork B — FE-VM ehash (July 2026). Three original docs merged 2026-07-14; redirect notes at `ASK-VS-ASK2-COMPARATIVE-REVIEW.md.archive-note.md`, `ASK2-MODERN-ARCHITECTURE-REVIEW.md.archive-note.md`, `ASK2-COURSE-CORRECTION.md.archive-note.md`. |
| `MULTI-FLAVOR-RELEASE.md` | RETIRED multi-flavor build plan (`default` / `ask` / `vpp`) | Retired 2026-06-14; single-image model supersedes per `plans/DUAL-DATAPLANE.md` |
| `ASK-UPSTREAM-SYNC.md` | Legacy ASK 1.x SDK upstream sync workflow | ASK 1.x branch deleted; ASK2 is a clean re-architecture |
| `INTEGRATION-PLAN.md` | Original integration plan before ASK2 spec existed | Superseded by spec + ASK2-IMPLEMENTATION |
| `MIGRATION-PLAN-6.18.md` | Kernel migration from 6.6 → 6.18 | Migration complete; mainline 6.18 is live |
| `PATCH-STACK-FORENSIC-2026-05-14.md` | Dated forensic snapshot of patch stack | Snapshot only — current state lives in ASK2-PHASE2-PATCH-TRIAGE.md |
| `PR14j-DESIGN.md` | Two-stage OH-port MANIP chain wire-up | OH-port subsystem archived in v1.3 (deferred to v1.1 for IPsec re-inject only) |
| `PR14o-DESIGN.md` | FLOW_CLS_REPLACE delivery diagnostic | REPLACE delivery fixed; current blocker is downstream (chain_create -ENOMEM) |
| `PR14x-DESIGN.md` | `fman_pcd_manip_chain_create()` primitive design | API landed and is in use; design doc itself is historical |
| `PR14z5-DESIGN.md` | Dual-pipeline (per-direction CC tree) experiment | Superseded by Path A's single pre-installed CC tree per protocol |
| `PR14z7-DESIGN.md` | FMBM_RFPNE per-port KG-arming via `fman_port_use_kg_hash()` | Superseded by Path A pre-`register_netdev()` PCD install |
| `PR14z22-DESIGN.md` | DROP-miss diagnostic that proved silicon HIT path works | Diagnostic complete — silicon HIT proven at 6.945 Gbps / 16.63 % baseline |
| `PR14z23-DESIGN.md` | TX-confirm NAPI softirq reduction (no-confirm FQ + bpid fast-path) | Approach superseded by Path A inline `FORWARD_FQ_WITH_MANIP` action atom |
| `ASK2-IMPLEMENTATION.md` | ASK2 per-PR implementation tracker (target spec v1.1) | Superseded by the `specs/dpaa1-afxdp-modernization-spec.md` cross-flavor milestone table; ASK2 spec is now v1.6 |
| `ASK2-PHASE2-PATCH-TRIAGE.md` | KEEP/ARCHIVE/PARTIAL classification of `kernel/ask/patches/0001-0053` | The ASK 1.x patch tree it classifies was deleted on `ask20`; FMan PCD now lives in the common board stack |
| `ASK2-CMM-TEST-PARITY.md` | Parity matrix mapping the 38 legacy `cmm/unit_tests` shell tests to ASK2 | The `cmm`/`we-are-mono/ASK` corpus was deleted; ASK2 offload has no CLI harness |
| `ASK2-NEXT-STEPS-2026-05-25.md` | Dated forensic roadmap (KG scheme priority-race) toward ASK2 GA | Snapshot only; references spec v1.3 (now v1.6) and the pre-cross-flavor architecture |
| `PR14z19-PATH-A-DESIGN.md` | Path A boot-time PCD-install design (graft-model replacement) | Design landed; joins its already-archived PR14z* siblings. Current state in the dpaa1 spec |
| `REPO-LAYOUT-REFACTOR.md` | Plan to consolidate `ASK/`, `ask-userspace/`, `data/ask-userspace/` userspace trees | All three trees were deleted on `ask20`; the refactor target no longer exists |
| `DPAA1-FULL-DRIVER-PLAN.md` | Task tracker for the shared DPAA1 kernel binary (single-image, Phase A–E gates) | All PHASE A–C gates closed by 2026-06-14 (AF_XDP ZC, CC/HM/Policer, CEETM); Phase D consumer wiring complete; remaining open items (flood-crash, wire gates, VPP benchmark, ASK2 M2) tracked in `plans/ASK2-MASTER-PLAN.md` §4/§5/§6 (archived 2026-07-19) |
| `patching-improvement-plan.md` (IP-2026-07-19-003) | Implementation scorecard + NF findings register for the patch-architecture improvement program | Superseded by `plans/TA-2026-07-18-002-patch-architecture.md` v1.3 which covers all the same content (archived 2026-07-19) |
| `PATCH-MIGRATION-3WAY.md` | `git apply --3way` + Mergiraf + rerere migration plan | Companion `INTEGRATION-PLAN.md` already archived; migration complete and the process is now documented in `AGENTS.md` |
| `ASK2-JOURNEY-REVIEW-2026-07-18.md` | ASK2 status + forward plan (M2 PASS, M3 infrastructure, NXP SDK oracle, F-072b/c/d, defect register) | Folded into `plans/ASK2-MASTER-PLAN.md` §1/§2/§3/§4/§6 (2026-07-19); redirect note at `ASK2-JOURNEY-REVIEW-2026-07-18.md.archive-note.md` |
| `ASK2-DEVELOPMENT-PLAN.md` | Phase 0–6 Fork-B execution plan + execution log | Folded into master plan §1/§3/§4/§5/§7 (2026-07-19); redirect note at `ASK2-DEVELOPMENT-PLAN.md.archive-note.md` |
| `COMPLETION-PLAN.md` | Cross-track DPAA1/VPP/ASK2 consolidated roadmap | ASK2 build order + harness + DoD folded into master plan §4/§7 (2026-07-19); DPAA1/VPP tracks complete; redirect note at `COMPLETION-PLAN.md.archive-note.md` |
| `ASK2-PHASE2-AUTOMATION-PLAN.md` | Flow-offload automation (nft/YNL/debugfs paths, T1–T6) | Folded into master plan §5 M5 + §6 (2026-07-19); redirect note at `ASK2-PHASE2-AUTOMATION-PLAN.md.archive-note.md` |
| `ASK2-PERFORMANCE-MODERNIZATION.md` | cdx.ko parity analysis + MANIP/NAT opcode gap tables | Parity targets + opcode backlog folded into master plan §4/§5/§7 (2026-07-19); redirect note at `ASK2-PERFORMANCE-MODERNIZATION.md.archive-note.md` |
| `ASK2-F3-F6-UNBLOCK-PROPOSAL.md` | F3/F6 blocker analysis + regression bisect | Findings folded into master plan §6 + §5 (2026-07-19); redirect note at `ASK2-F3-F6-UNBLOCK-PROPOSAL.md.archive-note.md` |
| `ASK-PLANS.md` | 2026-06-09 ASK/ASK2 documentation hub | Hub role superseded by `plans/ASK2-MASTER-PLAN.md` §8 + `specs/ask2-rewrite-spec.md` v1.10 (2026-07-19); hub maintenance rules carried into this README; redirect note at `ASK-PLANS.md.archive-note.md` |
| `UBOOT.md` | U-Boot hardware and environment reference | Consolidated into `plans/BOOT-PROCESS.md` v1.1.0 (2026-07-22) to eliminate ~80% documentation overlap; redirect note at `UBOOT.md.archive-note.md` |
| `ASK2-VLAN-OFFLOAD-PLAN.md` | Inline FE-VM ehash-record VLAN push/pop design (T-M6-8) | Self-declared SUPERSEDED 2026-08-26 — approach proven silicon-dead (froze ~22 pkts); superseded by `plans/ASK2-VLAN-REARCH.md` (still live) |
| `ASK2-NAT-OFFLOAD-PLAN.md` | NAT44/NAT66 hardware offload task plan (T-M6-7) | Shipped — NAT44+NAT66 SHIPPING default-on, all gates PASS (2026-09-05) |
| `ASK2-F195-PROGRESS-REPORT.md` | F-195 resolver diagnosis progress report | Dated snapshot (2026-08-15), folded into master plan's F-195/F-197 narrative (2026-09-05) |
| `ask2-code-review.md` | 2026-08-05 code review | Historical churn record (multi-round self-correction banners); findings tracked in master plan defect register (2026-09-05) |
| `NXP-106-ORACLE-VALIDATION-PLAN.md` | `device-b` vendor-stack oracle validation (Phase 0-3) | All phases executed 2026-08-01; successor is the still-live `NXP-106-DEEP-DIVE-PLAN.md` (2026-09-05) |
| `SOFT-PARSER-PPPOE.md` | 2026-07-14 soft-parser PPPoE roadmap stub | Superseded by full design specs (`specs/ask2-soft-parser-lcv-scheme-select.md` et al.); host-sequencing question closed (2026-09-05) |
| `PERFORMANCE-BENCHMARKS.md` | `device-a ↔ device-b` benchmark record | Self-declared SUPERSEDED — predates current harness/F-198…F-203 work; `device-b` no longer an active harness endpoint (2026-09-05) |
| `OFFLOAD-CAPABILITIES.md` | 2026-08-05 silicon-verified capability inventory (v2.1) | Dated snapshot; superseded by the actively cross-referenced `OFFLOAD-CAPABILITY-PLAN.md` (2026-10-15) |
| `TRAFFIC-HARNESS.md` | LXC CT201/CT202 board-as-gateway traffic harness | Self-declared SUPERSEDED — retired topology; current standard is `ASK2-PERFORMANCE-TEST-HARNESS.md` (2026-09-05) |
| `ASK1-VS-ASK2-TESTS.md` (+ gitignored `ASK1-VS-ASK2-TESTS/`) | ASK 1.0 `.110` vs ASK2 `device-a` comparative harness (heidi/HELGA) | `.110` gone; replaced by the dell rig (`bin/testrig-combo-matrix.sh`) and the `device-b` vendor comparison in `ASK2-REWRITE-PLAN.md` E3 (2026-10-05) |
| `ASK2-PRODUCTION-ARCHITECTURE.md` | 2026-08-11 course-correction to a production architecture | Landed/re-planned in the master plan; the 2026-10-03 rewrite review replaces its vendor-difference inventory (2026-10-05) |
| `ASK2-VLAN-REARCH.md` | CC-leaf → NADEN → HMTD VLAN path ("Option A") | Superseded by the inline FE-VM VLAN path, silicon-validated with patches 0215–0218 (2026-10-05) |
| `ASK2-VLAN-REARCH-EXECUTION.md` | IPv6 VLAN execution plan on the CC/HMTD path | Superseded together with `ASK2-VLAN-REARCH.md` (2026-10-05) |
| `CC-TREE-REBUILD-PLAN.md` | `cc_test` CC-tree rebuild track (F-159–F-162) | Closed as architecturally broken 2026-08-05; CC match walker absent in 210.10.1 per `CC-ACL-OFFLOAD-PLAN.md` (2026-10-05) |
| `EHASH-DUAL-FIX-VERIFICATION-PLAN.md` | 2026-08-07 plan to reach the first genuine ehash HIT | Both defects fixed; M3 HIT gate passed 2026-08-12 (2026-10-05) |
| `MODULE-INVENTORY.md` | Delivered/planned module inventory (v2.1, 2026-08-05) | Stale; master plan status tables and `arch/fman-function-inventory.md` are maintained (2026-10-05) |
| `NXP-106-DEEP-DIVE-PLAN.md` | `device-b` vendor deep-dive phases A–C | Answered 2026-08-11 (`arch/fman-fe-ehash.md`); oracle method continues in `ASK2-REWRITE-PLAN.md` Phase 0 (2026-10-05) |
| `PATCH-FOLD-CAMPAIGN-PLAN.md` | Patch provenance review + fold proposal (2026-08-29) | Executed 2026-08-29/30; authority stays `TA-2026-07-18-002-patch-architecture.md` (2026-10-05) |
| `TF-2026-07-18-001-function-inventory.md` | Dated static-analysis finding on function inventory | Superseded statements; inventory maintained in `arch/fman-function-inventory.md` (2026-10-05) |
| `ZC-RX-SCOPE.md` | True-ZC AF_XDP RX scope brief | Resolved 2026-06-10; follow-on work in `VPP-AFXDP-ZC-FULLSPEED.md` (2026-10-05) |
| `skip-ledger.md` | Patch SKIP ledger (rule P3) | Not enforced by CI; skipped patches removed by the fold/cleanup (2026-10-05) |
| `needs-forward-port/` | Parked 6.6-era INA234 hwmon patch | Forward-ported as board patch `4002` (2026-10-05) |
| `ASK2-MASTER-PLAN-2026-10-09.md` | Full v2.28.0 snapshot of the ASK2 master plan (T-M3-R/T-M7 attempt history, VLAN/NAT/PPPoE/MTU-check delivery narrative, closed defects, dated board-result logs) | Achieved content pruned from the live plan 2026-10-09; live `plans/ASK2-MASTER-PLAN.md` v2.29.0 keeps open work and binding facts with original section numbers and an "Archived sections map"; redirect note at `ASK2-MASTER-PLAN-2026-10-09.md.archive-note.md` |
| `ASK2-REWRITE-PLAN-2026-10-09.md` | Full snapshot of the ASK2 rewrite plan (Phase 0.1–0.3/0.5 oracles, Phase 1 VLAN root cause and fixes 0215–0219, A6 result tables, F-260/F-261/F-262 and IPv6 frag policy history) | Achieved content pruned from the live plan 2026-10-09; live `plans/ASK2-REWRITE-PLAN.md` keeps the churn gate, open board checklist, Phase 2–4 and vendor reference records with original section numbers; redirect note at `ASK2-REWRITE-PLAN-2026-10-09.md.archive-note.md` |

Archived 2026-05-25 as part of the v1.3 doc consolidation following PR14z21 M2 gate run.

Archived 2026-06-08 as part of the dpaa1 cross-flavor doc consolidation: the ASK2 `ask20`-era execution/triage/test-parity trackers and the completed repo-layout / patch-migration plans (the last seven rows above) were superseded once the FMan PCD subsystem moved into the common board stack and `specs/dpaa1-afxdp-modernization-spec.md` became the cross-flavor source-of-truth.

Archived 2026-07-19 as part of the ASK2 master-plan consolidation: the seven plan documents above (journey review, development plan, completion plan, phase-2 automation, performance modernization, F3/F6 unblock proposal, and the ASK-PLANS hub) were superseded by the single authoritative `plans/ASK2-MASTER-PLAN.md`. Later the same day (user decision), the redirect stubs at their old `plans/` paths were moved into this archive as `<name>.md.archive-note.md` files, leaving `plans/` with live documents only.

Archived 2026-09-05 as part of a full `/arch`, `/decomp`, `/plans`, `/specs` doc consolidation pass: nine `plans/` documents (the nine rows above dated 2026-09-05) were retired — two because their tracked work shipped and folded into `plans/ASK2-MASTER-PLAN.md` (NAT offload task plan, F-195 progress report), one historical-churn code review whose findings are tracked in the master plan's defect register, two dated/superseded snapshots each already carrying their own `SUPERSEDED` banner (performance benchmarks, offload-capabilities inventory), one superseded old plan (VLAN offload plan, replaced by the still-live `ASK2-VLAN-REARCH.md`), one completed oracle-validation phase (NXP-106 oracle validation, superseded by the still-live NXP-106 deep-dive plan), and one roadmap stub absorbed into full design specs (soft-parser PPPoE). `plans/ASK2-MASTER-PLAN.md` §8's stale `TRAFFIC-HARNESS.md` row was removed in the same change (that file was archived too). Files still cited as live/authoritative by other current documents were deliberately left in `plans/` despite an initial read suggesting they were fully superseded: `CC-TREE-REBUILD-PLAN.md`, `NXP-106-DEEP-DIVE-PLAN.md`, `TF-2026-07-18-001-function-inventory.md`, and `ZC-RX-SCOPE.md` (all still depended on by `ASK2-MASTER-PLAN.md` §8), plus `ASK2-PRODUCTION-ARCHITECTURE.md` (cited as authoritative by `specs/ask2-rewrite-spec.md`), `EHASH-DUAL-FIX-VERIFICATION-PLAN.md` (cited from `arch/fman-microcode-210-programming-reference.md`), and `ASK2-VLAN-REARCH.md` (cited as current evidence from `ASK2-BRIDGE-OFFLOAD-PLAN.md` and `specs/ask2-vlan-cli-grammar.md`) — these three were archived and then reverted once the cross-reference check surfaced the dependency.

## Maintenance rules (carried over from the archived ASK-PLANS hub)

- When an active Frontier plan is **archived**, add its row to the index above with rationale, and verify the superseded-document register (`plans/ASK2-MASTER-PLAN.md` §8) maps its content forward — in the same change.
- New Frontier planning content goes **into the master plan** (`plans/ASK2-MASTER-PLAN.md`), not into new plan documents.
- This index lists archives; it does **not** carry architecture. Architectural facts belong in `specs/` and `arch/` per the `AGENTS.md` spec/implementation layering rule.
