# Features Added to Vanilla VyOS (VyOS Frontier)

This inventory covers what VyOS Frontier adds to upstream VyOS on ARM64. It distinguishes the published baseline from later channel-branch work. *Default off* describes an activation setting, not proof that the feature was published or validated on hardware. See the [master plan](FDO-MASTER-PLAN.md) for open gates and remaining work.

## 1. Build Channels: Rolling and Trixie

| | `rolling` | `trixie` |
|---|---|---|
| Debian base | Debian 12 (Bookworm) | Debian 13 (Trixie) |
| Build policy | Follow upstream VyOS rolling kernel and package inputs at build time | Build Frontier against newer stable Linux and networking userland |
| Kernel in the first paired release | `6.18.70` | `7.4.0` final |
| OpenSSH / OpenSSL in that release | `9.2p1` / `3.0.22` | `10.6p2` / `3.5.10` |
| strongSwan / PowerDNS Recursor / HAProxy in that release | `6.0.7` / `4.8.8` / `3.0.29` | `6.2.0` / `5.4.9` / `3.4.10` |
| VPP in that release | `25.10.0-81` | `25.10.0-81` |

- **Native Debian 13 build:** Trixie carries the Linux 7.x kernel and module packaging changes, Debian 13 live-build inputs, and VyOS compatibility changes for login records, Recursor 5, HAProxy reloads, and OpenSSH without DSA (`vyos-build-011`–`016`; `vyos-1x-072`, `073`, `075`, `076`, `078`). The Trixie manifest verifier checks selected feed packages against the live-build APT candidates. APT priorities can select a lower version than another feed offers, so the published package list is the record of what actually shipped.
- **Same runtime model on both channels:** One ARM64 ISO per channel, not one per dataplane. Each image selects the kernel, FDO, or VPP path at runtime per interface. ISO names are `vyos-<date>-<HHMM>-<channel>-arm64.iso`.
- **Trixie validation:** The published pair passed smoketest parity and channel-switch/upgrade/rollback checks. The [Trixie build comparison](TRIXIE-TX4-TX1-REPORT.md) also records functional reproducibility across two same-source builds, not byte-for-byte identical ISOs. Further Linux 7.4 board and VPP 26.10 qualification remains open.

## 2. FDO Hardware Offload Engine (`fdo.ko` + In-Kernel FMan PCD)

- **Per-interface, per-family runtime offload CLI:** `set interfaces ethernet eth<n> offload ipv4` and `offload ipv6` arm or disarm FMan external-hash (`ehash`) hardware forwarding at runtime without a build-time switch (`vyos-1x-031`, `039`, `052`, `054`).
- **Zero-boilerplate automatic hardware flowtable (`VYOS_FLOWTABLE_FDO_AUTO`):** FDO-armed ports not assigned to a user flowtable automatically join a generated hardware flowtable positioned after firewall filter chains, while keeping ALG control ports (FTP `21`, PPTP `1723`, SIP `5060`/`5061`) in software (`vyos-1x-058`).
- **Flow admission & flood protection:** `set firewall global-options hardware-offload-min-packets` (`063`, default `16`), `hardware-offload-delay` (`055`), flood-adaptive age gating (`offload_flood_rate`), volume gating (`offload_min_packets`/`offload_min_bytes`), and silicon-driven UDP `IPS_ASSURED` promotion so mice floods cannot evict established UDP elephants (`F-312`–`F-315`, `S7`/`S8`).
- **Routed IPv4/IPv6, NAT44/NAT66/PAT & hardware MTU-shrink fragmentation:** Hardware forwarding for routed TCP/UDP unicast and NAT44/NAT66/PAT, plus egress MTU-shrink fragmentation (`F-262`, IPv4 and IPv6 `ipv6_hw_frag=1`) across `1280`–`9000` MTU (`vyos-1x-036`, `037`). The [benchmark results](../benchmarks.md) cover line-rate 10G cases, jumbo frames, and multi-WAN failover and load balancing.
- **802.1Q VLAN offload:** Hardware single-tag push, pop, and VID translation, with PCP!=0 software fallback (`vyos-1x-043`, `044`).
- **PPPoE offload:** Hardware PPPoE session encap, decap, and PPPoE-over-VLAN with MTU-shrink fragmentation (`vyos-1x-053`).
- **L2 bridge & mixed-profile IRB offload (`B7a`/`B7b`):** Hardware known-unicast IPv4/IPv6 L2 switching and integrated routing-and-bridging (`irb_mixed_profile`), aged from silicon hit counters and reflected in `show bridge <br> fdb`.
- **Inline IPsec ESP hardware offload (`FMan -> SEC/CAAM -> FMan`):** Default-on tunnel-mode ESP offload (`hw_offload = auto`, `vyos-1x-070`) supporting AES-GCM, AES-CTR/CBC+HMAC, 3DES, ESN, IPv4 NAT-T (`F-343`), IPv6 ESP, post-SEC O/H fragmentation (`F-342`), and dedicated SEC policer protection (`F-344`).
- **WireGuard Fast Path (`WGFP`):** DPAA1 zero-copy outer-path steering paired with multi-core ARM64 NEON crypto, automatic static WireGuard binding (`vyos-1x-059`), and default outer-UDP conntrack bypass (`disable-wireguard-bypass`, `056`/`057`).
- **Software fallback for policy-sensitive traffic (`W2-6`):** Exact-candidate cold-board tests on both channels verified fallback for VLANs in a VRF and non-default conntrack zones, and WireGuard RX fallback under VRF, macvlan, or inbound XFRM policy. Eligible paths can return to hardware when the constraint is removed.
- **Static exact-match hardware ACLs:** `ethtool -N` ntuple steering and `tc-flower` exact-match hardware drop rules (`F-252`, `F-351`). The `nft ingress flags offload` front end is implemented but still has a separate cold-board check.
- **Inspection & accounting bypass guards:** Commit-time Suricata/NFQUEUE silent-bypass protection (`vyos-1x-062`, `091`), NetFlow offload warnings (`064`), and global state-policy shadowing warnings (`038`). Later channel changes extend topology checks to bridges, bonds and stacked interfaces; see [implemented work awaiting qualification](#12-implemented-work-awaiting-qualification).

## 3. VPP AF_XDP Zero-Copy Dataplane

- **Single-image runtime dataplane switching:** One ISO supports `S0` (kernel/RSS), `S1` (FDO hardware offload), and `S2` (VPP AF_XDP zero-copy) simultaneously per port, with commit-time FDO/VPP mutual exclusion (`vyos-1x-031`) and reversible transitions through `S0`.
- **DPAA1 platform-bus VPP integration:** Recognizes `fsl_dpa` non-PCI ports, keeps the kernel driver bound, runs explicit AF_XDP zero-copy over XSK-backed BMan pools and per-CPU QMan channels (`vyos-1x-010`, `022`, `030`, `032`, kernel patches `4023`–`4029`), and enforces embedded ARM64 resource defaults.
- **VPP VLAN reparenting & MTU guard:** Recreates `vif`/`vif-s` sub-interfaces onto LCP taps when VPP takes over an XDP port (`vyos-1x-088`), restores them cleanly on `delete vpp`, and enforces the `<= 1766` MTU guard for default XSK buffers (`069`).
- **VPP 26.10 build option (`trixie`):** Forward-ported plugin definitions (`vyos-1x-083`) for the opt-in `BUILD_VPP_2610=1` track. This is separate from the published VPP `25.10.0-81` build; see the [VPP plan](VPP.md) and [qualification backlog](FDO-MASTER-PLAN.md#22-distribution-channel-vpp-and-qualification-gaps).

## 4. Hardware QoS (QMan CEETM & FMan Policer)

- **CEETM hardware egress shaping (`vyos-1x-061`):** `set qos policy shaper <name> offload` offloads HTB hierarchical shaping, priority classes, frame-mode WRED (`random-detect`), and 8-queue Weighted Bandwidth Fair Scheduling (`WBFS`) into QMan CEETM (`0112`).
- **FMan hardware ingress policing (`vyos-1x-024`, `025`):** `set interfaces ethernet eth<n> ingress-policer` (`bandwidth`, `burst`, `peak-bandwidth`) installs in-silicon `srTCM`/`trTCM` FMan policer profiles via `tc matchall -> police skip_sw`.

## 5. Tailscale & Headscale VPN Integration

Implemented on both channel branches and exercised in host and QEMU end-to-end suites. Neither VPN package is in the first published pair; cold-DUT checks and exact-ISO qualification remain open. See the [Tailscale and Headscale plan](TAILSCALE-HEADSCALE-WGFP-PLAN.md).

- **Pinned dormant VPN packages:** Channel builds stage source-built `tailscale` (`1.106.6+frontier4`) and pinned `headscale` (`0.29.9`). The services stay inert until explicitly configured; the binaries are excluded from upstream binary stripping (`vyos-build-018`), and VPN secrets are excluded from `generate tech-support` archives (`vyos-1x-089`).
- **Tailscale client CLI (`vpn tailscale`):** Full VyOS config/op-mode lifecycle (`connect`, `disconnect`, `show vpn tailscale`), persistent node identity under `/config/tailscale`, and safe defaults (`--accept-dns=false`, `--accept-routes=false`, `--auto-update=false`, `--ssh=false`).
- **Experimental Tailscale kernel WireGuard backend & opt-in WGFP:** `set vpn tailscale backend kernel` replaces `wireguard-go` using an in-kernel `ML-KEM-768` hybrid WireGuard handshake (`4036`–`4038`), fail-closed `table inet ts_acl` policy enforcement with bidirectional flow/WGFP revocation, `sharedsock` (`AF_PACKET` + cBPF) DISCO/STUN/Geneve sharing, native loopback MagicDNS and link-bound TSMP/ICMP, serialized `vyos.wgfp` binding (`set vpn tailscale dataplane wgfp enable`), and `show vpn tailscale offload`.
- **Standalone Headscale coordination server (`vpn headscale`):** Full VyOS config/op-mode lifecycle (`set vpn headscale ...`), VyOS PKI TLS certificate integration (`vyos-1x-090`), embedded DERP/STUN, pre-validated ACL policy publishing, and isolated preflight validation.

## 6. Native DNS RPZ Filtering (`T9806`)

Implemented without enabling filtering by default. Standalone ARM64 Recursor probes verified policy hits and live removal; installed-image authorization, failure recovery, capacity, and dual-channel board qualification remain open in the [DNS filtering plan](DNS-FORWARDING-FILTERING-PLAN.md).

- **Integrated PowerDNS Recursor RPZ filtering (`vyos-1x-079`, `080`):** `set service dns forwarding filtering` compiles HTTPS RPZ feeds and local `allow-domain`/`block-domain` rules directly into PowerDNS Recursor without external proxy containers.
- **Hardened async refresh & witnessed activation:** Unprivileged download/parse worker (`vyos-dns-filtering`), per-feed and aggregate download budgets (`64 MiB` cap), atomic generation-fenced reload/rollback verified against live Recursor state, offline cached-list boot recovery, `show dns forwarding filtering {sources|lists|list|statistics}`, and manual `update dns forwarding filtering list <name>`.

## 7. Post-Quantum Configuration & Secure Boot

- **Hybrid SSH key exchange:** The first published Rolling image uses the OpenSSH 9.2 `sntrup761x25519-sha512@openssh.com` hybrid; Trixie exposes `mlkem768x25519-sha256` under `service ssh key-exchange` (`vyos-1x-066`). External-peer and board interoperability checks are tracked separately.
- **Post-quantum IPsec & WireGuard policies:** Trixie carries hybrid ML-KEM `additional-key-exchange` for IPsec IKEv2 (`vyos-1x-067`) and IKEv1 deprecation warnings (`065`). Both branches carry `set interfaces wireguard wg<n> require-preshared-key` (`082`).
- **Secure Boot visibility:** MOK-signed out-of-tree kernel modules and `show secure-boot detail` signing-certificate issuer-chain reporting (`vyos-1x-085`).

## 8. Model Context Protocol (`MCP`) Server

- **Authenticated VyOS MCP endpoint (`vyos-1x-041`, `092`):** `set service https api mcp` (disabled by default; `read-only` or `read-write` mode plus optional `introspection`) over HTTPS or SSH `stdio` (`vyos-mcp`), with strict op-mode verb allowlisting and fail-closed secret redaction (`strip_mcp_secrets`).

## 9. Observability, Silicon Telemetry & Diagnostics

- **Backend-neutral acceleration status (`show system acceleration`):** `show system acceleration {capabilities|json}` reports per-port dataplane ownership and capability states using `vyos.frontier_capability` v1 JSON (`T-FR-X4`). VPP and CAAM merge hooks exist; default CLI integration and board checks remain open.
- **Unified non-destructive drop telemetry (`frontier-telemetry`):** Both channel branches carry a read-only CLI exporting `frontier-telemetry/v1` JSON and Prometheus metrics across netdev, passive `F-353` `/sys/class/net/<if>/dpaa_counters` (BMI + QMan ERN without destructive `ethtool -S`), softnet, tc, devlink, FDO YNL, CAAM, and SFP DOM (`T-FR-X5`). Loaded-board counter validation is still open.
- **Silicon IPFIX flow exporter (`fdo-ipfix-exporter`):** RFC 7011 IPFIX v10 UDP exporter polling hardware-backed flow counters from `fdo.ko` over vendored Linux `ynl`. The bundled CLI was cold-board verified with NAT44 and NAT66. It is not a managed VyOS service; see the [silicon telemetry plan](FDO-SILICON-TELEMETRY-PLAN.md).
- **Extended operational commands:** `show offload {config|flow}`, `show interfaces ethernet eth<n> offload fdo flows`, `show hardware {dpaa|crypto|fan|led|firmware}`, and ARM64 CPU/hardware inventory (`vyos-1x-029`, `033`).
- **Built-in diagnostic & forensics utilities (`/usr/local/bin/`):** Eight `*-check` probes (`dpaa1-check`, `fdo-check`, `caam-check`, `vpp-check`, `xsk-zc-check`, `sfp-check`, `fan-check`, `firmware-check`), `support-bundle`, `pcd-snapshot` (`S0`<->`S1` register diff), `fe-obs`, and vendored `ynl`.
- **VyView boundary:** The [read-only dashboard contract](../specs/vyview-readonly-contract.md) covers these data sources, but the integrated Frontier dashboard and feature panels are still delivery work, not a feature of the published pair.

## 10. LS1046A Bare-Metal Platform, Thermal, LEDs & Boot Lifecycle

- **Hardware & driver enablement:** Custom LS1046A board DTB, deterministic front-panel `eth0`–`eth4` port ordering (`027`), 10G SFP+ XFI/Rollball support with automatic stuck-lane reset, CAAM SEC 5.4 hardware crypto & RNG, IEEE 1588 `ptp_qoriq` (`/dev/ptp0`), `INA234` power sensors, `EMC2305` fan controller, `LP5812` RGBW LED driver, and `9578` MTU jumbo frame support.
- **Persistent thermal & status LED policy:** `set system hardware fan zone <zone> {setpoint|critical}` driving the 8-zone `fan-pid` daemon with hardware failsafe, and `set system hardware led {mode|color}` driving `monoledd` (FMan frame-rate throughput ramp) plus the `led` CLI.
- **Direct U-Boot boot chain & image lifecycle:** Single-boot `vyos.env` (no GRUB or kexec double-reboot), 32 MiB eMMC firmware gap (`006`), eMMC install preference with live-USB exclusion (`007`, `048`), automatic DTB staging and QSPI `bootcmd` self-healing (`009`, `011`, `021`, `028`), boot-health trial-counter confirmation (`vyos-boot-confirm`), config-group preservation across channel switches (`074`), and newer-only update checking (`077`).

## 11. Release Qualification, Publication & Evidence

- **Paired release pipeline:** `rolling` and `trixie` build separate unpublished candidates with the same UTC `build_version`. `main` promotes the qualified pair without rebuilding the ISOs. The published release contains both images and channel-specific update feeds (`version.json` and `version-trixie.json`). See the [build and release guide](../README.md#paired-rollingtrixie-candidates).
- **First published pair:** [`2026.12.23-2024-frontier`](https://github.com/hw-offload/vyos-ls1046a-build/releases/tag/2026.12.23-2024-frontier), built by [Rolling CI](https://github.com/hw-offload/vyos-ls1046a-build/actions/runs/51430120175) and [Trixie CI](https://github.com/hw-offload/vyos-ls1046a-build/actions/runs/51430125234). Both exact ISOs passed `fdo-check`, `G1-lead-gate`, `offload-quick`, `A5-smoketests`, `D1-sgmii` with the 2.5-hour `D5` soak, `D2-upgrade-rollback`, and `D3-transitions`. That evidence is specific to those images and does not qualify subsequent commits.
- **Published verification assets:** Each ISO has a SHA-256 checksum, Minisign signature, signed release manifest, and installed package/module inventories. The [release verification guide](../README.md#verifying-a-release) also explains how to check GitHub provenance attestations and SBOMs for releases that provide them.

## 12. Implemented Work Awaiting Qualification

These features are not all part of the published baseline. The [master plan](FDO-MASTER-PLAN.md#21-fdo-silicon-and-feature-parity-gaps) tracks the outstanding silicon gates.

| Area | Implemented scope and evidence boundary |
|---|---|
| Bridge/bond scope and inspection | The all-members rule keeps a bridge or bond in software if any member is not offloaded. Topology-aware inspection guards and flowtable exclusions cover stacked interfaces and Tailscale (`vyos-1x-094`, `096`, `097`). The mixed-member bridge/bond behavior still needs board verification. |
| WireGuard revocation | `F-359` rechecks offloaded peers after completed nftables commits so new `INPUT` policy applies; host-checked, with a live accelerated-peer test still open. |
| Stacked VLANs | Default-off routed 802.1Q-in-802.1Q push (`qinq_offload`, `F-350`, `W3-2a`) put both tags on the wire in a cold-board test. The additional ingress containment for a VLAN with a second VLAN above it or a bridge PVID is host-checked; general QinQ or 802.1ad support is not qualified. |
| Encapsulation and multicast | Default-off ESP transport mode (`ipsec_transport`, `W1-8`), 6in4/4in6 encapsulation only (`tunnel_offload`, `F-358`, `0x44`; decap stays in software), and routed IPv4/IPv6 multicast replication to up to eight members (`mc_offload`, `F-355`). None has a completed silicon gate. |
| Packet treatment | Default-off CPU punt policer (`punt_rate_enable`, `F-352`), FMan-global DSCP-to-PCP map (`dscp_pcp_offload`, `F-354`), and PPPoE-session bridging (`bridge_pppoe_session`, `W3-4`). These are separate from the verified SEC policer, single-tag VLAN offload, and routed PPPoE. |
| Recovery and lab probes | Opt-in port recovery and orphan readmission (`fe_port_recover`/`fe_orphan_readmit`, `F-356`). NAT64 `0x51`/`0x52` (`F-357`) is a debug probe, not production NAT64 forwarding. |

## 13. Bundled Operator & Benchmarking Tools

- **Pre-installed diagnostics & traffic tools:** `vim-tiny`, `tmux`, `tree`, `jq`, `ripgrep`, `ncdu`, `btop`, `iperf3`, `netperf`, `nuttcp`, `flent`, `hping3`, `fping`, `mtr-tiny`, `socat`, `ngrep`, `iftop`, `strace`, `lsof`, `sysstat`, `u-boot-tools`, `libubootenv-tool`, container runtime helpers, and static binaries (`speedtest`, `bandwhich`, `trippy`, `gping`, `doggo`).
- **Repeatable performance evidence:** The [benchmark report](../benchmarks.md) describes the workloads and results, the [offload catalogue](OFFLOAD-TEST-CATALOGUE.md) tracks feature-level coverage, and the [run ledger](../perf/runs.csv) records individual measurements. A catalogue entry is not itself a passing result.
