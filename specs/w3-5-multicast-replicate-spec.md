# W3-5 (`G6` / `#25`): Multicast Offload (`REPLICATE_PKT` `0x02`) Specification

**Status: Bounded replication-group model, IPv4/IPv6 multicast MAC derivation, port-down pruning, and `table_full` exhaustion host tests landed; silicon bring-up gated on cold device A (IPv4 routed MFC -> IPv6 routed MFC -> bridge MDB).**

## 1. Architecture & Hard Bounds

- **Kernel owners:** `ipmr`/`ip6mr` (routed MFC) and bridge switchdev MDB (`SWITCHDEV_OBJ_ID_HOST_MDB` / `SWITCHDEV_OBJ_ID_PORT_MDB`).
- **Bounded replication group, never N unicast records:** Uses microcode opcode `0x02` (`REPLICATE_PKT`) with a root multicast ehash entry pointing to a bounded linked listener chain (`FDO_MC_MAX_LISTENERS = 16` per group, bounded total groups; exhaustion falls back cleanly to software with `fallback_reason: table_full`).
- **Tables & MACs:** Distinct 3-tuple `(S, G, ingress_if)` / `(*, G, ingress_if)` lookup entries separate from the 5-tuple unicast table. Egress multicast MACs are derived deterministically (`01:00:5e:...` for IPv4, `33:33:...` for IPv6).
- **Local membership:** Explicit copy-to-CPU listener when host membership is active.
- **Lifecycle:** Listener join/leave updates the chain atomically with `FMFP_EXTC` INV0 SYNC before freeing retired listener nodes; port-down immediately prunes affected listeners and tears down empty groups with zero duplicates.
