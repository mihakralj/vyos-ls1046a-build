# Archive note — ASK2-EDGE-CHANNEL-PROPOSAL.md

Archived: 2026-12-06.

**Why archived:** The proposal described an opt-in R&D edge channel (Linux 7.x,
VPP 26.10, Debian 13) running beside a conservative 6.18 release line. Mono now
ships the stable VyOS image with vendor NXP ASK (`we-are-mono/vyos`), so this
repository has no release line to protect. The whole build became VyOS
Frontier, and the edge channel stopped being a separate channel.

**Where the content went** (`plans/ASK2-MASTER-PLAN.md` v3.0.0):

- §1 baseline table and findings 1–10 → master §1.4 (Frontier version baseline).
- §2 channel rules, board ladder, exit criteria and workstreams C, K, V, N, B,
  Q → master §4.10 (Frontier program). Each `T-EDGE-Xn` ID maps one for one to
  `T-FR-Xn`. The separate `versions.edge.lock`, the `-edge` naming and the
  promotion gate collapsed into one `versions.lock` with one-layer test builds
  and a lock-bump gate (`T-FR-C1`, `T-FR-Q4`).
- §3 edge-only porting blockers → master §5.

The dated static analysis is retained; links were adjusted to resolve from the
archive directory.
