# specs/

Design rules, hardware contracts, and scope notes for VyOS Frontier on the LS1046A board. Task order and live build gates live in [`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md), with all active plans listed in [`../plans/README.md`](../plans/README.md). If a plan conflicts with a spec in this folder, the spec wins. Silicon facts live in `arch/`.

## Core dataplane and architecture contracts

| Specification | Scope |
|---|---|
| [`fdo-rewrite-spec.md`](fdo-rewrite-spec.md) | Canonical FDO architecture index (`fdo.ko`, genl/YNL-only production control surface, and section redirects to current sources). |
| [`dpaa1-afxdp-modernization-spec.md`](dpaa1-afxdp-modernization-spec.md) | Shared DPAA1 kernel driver substrate: flavor-ops hooks, XSK-backed BMan pools, per-CPU QMan NAPI, and FMan PCD/CEETM offloads. |
| [`vpp-dpaa1-ls1046a-spec.md`](vpp-dpaa1-ls1046a-spec.md) | VPP AF_XDP integration on LS1046A DPAA1 ports, buffer and MTU limits, thermal constraints, and kernel coexistence. |
| [`vyview-readonly-contract.md`](vyview-readonly-contract.md) | `T-FR-U1` / `U3`: VyView read-only telemetry UI boundary, threat model, and JSON data contract. |
| [`frontier-drop-telemetry.md`](frontier-drop-telemetry.md) | `T-FR-X5`: unified read-only drop, offload-fallback, CAAM and SFP DOM counter model behind `frontier-telemetry`. |

## FMan KeyGen, external hash, and table design

| Specification | Scope |
|---|---|
| [`fman-keygen-flow-key-spec.md`](fman-keygen-flow-key-spec.md) | FMan KeyGen `EKFC` MSB-first extraction order, raw ECMA-182 CRC-64 hash, and FDO flow-key serialization contract. |
| [`fman-muram-timestamp-contract.md`](fman-muram-timestamp-contract.md) | Big-endian MURAM timestamp contract (`UPDATE_STATS_AND_TS`) under FMan microcode `210.10.1`. |
| [`fdo-ipv6-dual-lane-key-design.md`](fdo-ipv6-dual-lane-key-design.md) | Unified dual-lane IPv4/IPv6 ehash key layout on a single match-all `AC_CC` KeyGen scheme. |
| [`fdo-shared-table-multi-protocol-design.md`](fdo-shared-table-multi-protocol-design.md) | Per-port shared external-hash table design carrying routed, VLAN, PPPoE, and L2 bridge flows together. |
| [`fdo-scheme-budget-explainer.md`](fdo-scheme-budget-explainer.md) | Plain-language explainer for the 32-entry FMan KeyGen scheme budget and per-port table allocation. |
| [`fdo-soft-parser-lcv-scheme-select.md`](fdo-soft-parser-lcv-scheme-select.md) | Soft-parser `LCV` bit injection scoping for per-protocol KeyGen scheme selection. |
| [`cc-comparator-compare-window-hypothesis.md`](cc-comparator-compare-window-hypothesis.md) | Coarse Classifier (`CONT_LOOKUP`) 16-byte compare-window analysis and silicon verification protocol. |
| [`reference/nxp-ask-fmc/README.md`](reference/nxp-ask-fmc/README.md) | Verbatim vendor NXP ASK FMC files (`cdx_sp.xml`, `cdx_pcd.xml`, port configs) stored as a static byte-level oracle. |

## Frontier layering, offload policy, and feature spikes

| Specification | Scope |
|---|---|
| [`frontier-board-layering-plan.md`](frontier-board-layering-plan.md) | `T-FR-P1`: Multi-board build layering (`boards/<board>/board.env`) separating common Frontier code from LS1046A board artifacts. |
| [`frontier-backend-capability-schema.md`](frontier-backend-capability-schema.md) | `T-FR-P2`: Backend-neutral dataplane capability schema and software-fallback reporting contract. |
| [`fdo-vlan-cli-grammar.md`](fdo-vlan-cli-grammar.md) | VyOS CLI offload grammar and §9 binding granularity rule (`offload ipv4\|ipv6` per port; VLAN, NAT, PPPoE, and bridge automatic). |
| [`dns-forwarding-filtering-spec.md`](dns-forwarding-filtering-spec.md) | `T9806`: Native PowerDNS Recursor blocklist CLI syntax, list refresh lifecycle, and runtime specification ([plan](../plans/DNS-FORWARDING-FILTERING-PLAN.md)). |
| [`p0-7-transit-tunnels-decision.md`](p0-7-transit-tunnels-decision.md) | `P0-7`: Scope decision memo keeping transit ESP, GRE, IPIP, and 6in4 forwarding on the Linux software path. |
| [`w2-5-fragment-policy.md`](w2-5-fragment-policy.md) | `W2-5` (`T-M6-FR`): Fragment handling disposition confirming IPv4/IPv6 fragments punt cleanly to Linux software reassembly/forwarding. |
| [`w4-port-recovery-spec.md`](w4-port-recovery-spec.md) | `W4-2`/`W4-3`: FE port workspace recovery and same-boot orphan readmit: owned MURAM write set, `INV0` quiescence barrier, fail-closed contract and cold-board proof. |
| [`wave3-new-classes-design.md`](wave3-new-classes-design.md) | `W3-1..W3-5`: Silicon cross-check and pre-implementation design for Wave 3 offload packet classes. |
| [`t-oa-d4-wgfp-wedge-diagnosis.md`](t-oa-d4-wgfp-wedge-diagnosis.md) | `T-OA-D4` (`#19`): Forensic correlation of the WGFP 1-in-57 QMan/FMan wedge with `F-338` arm64 `PFDR` cache-maintenance fix and 60-cycle cold-boot re-test gate. |
| [`t-fr-k7-kernel-feature-spikes.md`](t-fr-k7-kernel-feature-spikes.md) | `T-FR-K7`: Upstream Linux 7.x networking and DPAA1 feature spike evaluations on the `trixie` channel. |
| [`t-fr-v4-vpp-2610-feature-spikes.md`](t-fr-v4-vpp-2610-feature-spikes.md) | `T-FR-V4`: FD.io VPP `26.10` feature spike evaluations for AF_XDP and ARM64 forwarding. |

## Beyond-parity differentiators

Design specs for the `T-FR-X*` items in [`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md) §3.2. None is implemented yet.

| Specification | Scope |
|---|---|
| [`x2-nat64-probe-abi.md`](x2-nat64-probe-abi.md) | `T-FR-X2`: Lab-only `fdo` debugfs ABI, `fman_pcd` emitter and proof criteria for the one-flow `NATPT_4to6`/`NATPT_6to4` (`0x51`/`0x52`) silicon probe. |
| [`x7-slow-path-l4cv-hash-spec.md`](x7-slow-path-l4cv-hash-spec.md) | `T-FR-X7`: Hardware L4 checksum validation and symmetric KeyGen hash reuse on the Linux slow path. |
| [`x8-soft-parser-copp-spec.md`](x8-soft-parser-copp-spec.md) | `T-FR-X8`: Soft-parser control-plane class detection feeding chained FMPL policers before the host. |
| [`x10-multi-vrf-netns-offload-spec.md`](x10-multi-vrf-netns-offload-spec.md) | `T-FR-X10`: VRF and network-namespace scoping of ehash flow keys and offload admission. |
| [`x11-per-flow-police-dscp-remark-spec.md`](x11-per-flow-police-dscp-remark-spec.md) | `T-FR-X11`: Per-flow `PREEMPTIVE_CHECKS` policing and DSCP remark on offloaded flows. |
| [`x12-suricata-inline-prefix-ips-spec.md`](x12-suricata-inline-prefix-ips-spec.md) | `T-FR-X12`: FDO contract for Suricata inline prefix inspection with hardware shunt of verdicted flows. |
| [`x13-mobike-xfrm-migrate-spec.md`](x13-mobike-xfrm-migrate-spec.md) | `T-FR-X13`: Make-before-break hardware SA migration for IKEv2 MOBIKE (`XFRM_MSG_MIGRATE_STATE`). |
| [`x14-soft-parser-inner-header-steering-spec.md`](x14-soft-parser-inner-header-steering-spec.md) | `T-FR-X14`: Inner-header RSS for VXLAN, Geneve and WireGuard via soft parser and `OR_IV_LCV` scheme select. |
| [`x16-hw-flow-aging-iram-spec.md`](x16-hw-flow-aging-iram-spec.md) | `T-FR-X16`: `TIMESTAMP_EN` hardware-stamped flow aging and the gated opt-in IRAM extension path. |

## Post-quantum and boot-chain security

| Specification | Scope |
|---|---|
| [`threat-model.md`](threat-model.md) | Project threat model: assets, trust boundaries, supply-chain and device threats, mitigations, and accepted residual risks. |
| [`wireguard-pq-psk.md`](wireguard-pq-psk.md) | WireGuard pre-shared key (`preshared-key`) generation and CLI policy for post-quantum tunnel resistance. |
| [`pq5-openssl-35-evaluation.md`](pq5-openssl-35-evaluation.md) | `T-FR-PQ5`: OpenSSL 3.5+ post-quantum evaluation comparing Debian 12 (`rolling`) and Debian 13 (`trixie`). |
| [`pq6-kernel-signing-kconfig-audit.md`](pq6-kernel-signing-kconfig-audit.md) | `PQ6`: Linux 7.x module-signature and Kconfig cryptographic posture audit. |
| [`pq7-boot-chain-signing-roadmap.md`](pq7-boot-chain-signing-roadmap.md) | `PQ7`: Release minisign verification and U-Boot / kernel boot-chain post-quantum signing roadmap. |
