# FDO TODO: Remaining Work

## Engineering Work

### Priority Tier 1 — Vendor Parity and Core Kernel/Dataplane Gaps

1. **W3-3 (G11, Parity P5): Tunnel offload**
   - Encap (`fdo.tunnel_offload`, default off) is board-proven on both channels for B2 (record), B5 (revocation) and B6 (7.4 software path). B1 is shown only by hardware hits; B3 cannot run because nothing in the driver sets bit 27.
   - **B4 (oversize)** passes on both channels (images `2026.12.31-0505`) since a flow is refused unless the tunnel and the underlay can carry what the port's MAC admits. Tunnels over a 1500 B underlay therefore stay in software.
   - **Follow-up:** `F-262` host pass for oversize 6in4, so that encap can be offloaded over a 1500 B underlay. Not proven on the board. 4in6 has no host pass.
   - **Follow-up (D2):** Tunnel decap (`0x19 REMOVE_FIRST_IP_HDR` + soft-parser `0x29/0x04` hooks at >= 0x280). Not written.
2. **W3-7 (Parity P2): Devlink trap policer registration and control**
   - The punt policer can be tested with the load-time lab option `punt_rate_validate`; `punt_rate_enable` stays locked. Run the cold-silicon MISS→PLCR→RSS check first (a few packets, never a flood).
   - Then wire punt policer 1 into `devlink trap policer`; it exposes only SEC policer 2 today.
3. **W3-5 (Parity P6): Multicast offload**
   - Routed MFC (`F_355.py`) and bridged MDB (`PORT_MDB`/`HOST_MDB` in `fdo_mc.c`) are both coded behind `fdo.mc_offload` (default off). Board proof P1-P8 remains.
4. **W1-8 (Parity P4) and IPsec §2g VTI steering**
   - Outbound VTI (`fdo.ipsec_vti`, default off) is board-proven on both channels with manual keys: IPv4 UDP and TCP, rekey without loss, no cleartext after SA removal. A VTI and forced NAT-T set up through VyOS (strongSwan) pass between the routers with `fdo.ipsec_vti` off. Still open: the same VTI with it on.
   - Inbound VTI steering is not written.
   - **Defect, open:** inbound steering never engages for a tunnel configured through VyOS (policy or VTI), because strongSwan marks its SAs `af-unspec`. The CPUs forward the inbound direction; nothing is lost. `fdo.ipsec_in_mixed=1` lifts this for policy tunnels: passed on both routers, including one SA for both IP versions, a policy change under a running flow and 2.6 Gbit/s; default off. Open decisions: make it the default, and a default replay window of 128 instead of strongSwan's 32, which drops reordered packets from fast peers in hardware and software (`plans/FDO-IPSEC-OFFLOAD-PLAN.md`).
   - `specs/w1-8-esp-transport-spec.md` refuses IPv4 options/IPv6 extension headers until DPOVRD per-frame header-length PDBs (K2) are built.
   - Outbound IPsec with inner or outer IPv6 stays in software unless the tunnel route MTU covers what the LAN MAC admits, so oversize packets get a Packet Too Big (`plans/FDO-IPSEC-OFFLOAD-PLAN.md`). Passed on both routers. Offload over a 1500 B WAN needs a host pass for oversize IPv6. Inbound flows stay in software when a decrypted packet could exceed the LAN MTU, counting the 1508 B the WAN MAC admits at any smaller MTU (passed on the board at 1500/1500, 1400/1400 and 1400/1500). In a policy tunnel the peer drops the resulting IPv4 "need to frag", because it is sent outside the tunnel (`XfrmInTmplMismatch`); the same happens with inbound steering off.

### Priority Tier 2 — VPP 26.10, Kernel/Build Hygiene, and Linux 7.4 Userland

5. **VPP AF_XDP Zero-Copy P5–P7 and VPP 26.10 (T-FR-V1–V4, T-OA-E1–E3)**
   - VPP 26.10 builds with DPDK 26.07 (Trixie only, `vpp_2610` workflow option, unpublished). It has not run on a board.
   - Batched RX `xdp_do_flush()` / RCU (P5) in `af_xdp_pool_main.c` and multi-worker / soft-RSS evaluation (P6): measure on a board first (`plans/VPP-AFXDP-ZC-FULLSPEED.md`).
6. **Channel work from N2–N4** (`plans/USERLAND-N1-N3-PREP.md`)
   - Patch `bgpd.frr.j2` auto-route-target for FRR 10.8 (N3).
   - Rebase strongSwan 6.1.0 DMVPN (N2).
   - Verify jool/nat-rtsp/accel-ppp-ng on 7.4 (N4).
   - **Defect, open:** each packet that a hardware drop rule (nft or tc) discards is enqueued to FQID 0 and raises one QMan error interrupt. `F-363` rate-limits its log lines. No buffers are lost. VyOS does not create such rules. A fix needs a drop action without an enqueue (T-FR-X3); do not flood-test it.
7. **Flow Scaling** (`plans/FDO-FLOW-SCALING-PLAN.md`)
   - S6 byte threshold (`hardware-offload-min-bytes`) is board-proven on both channels. Narrowing `fdo_flow_lifecycle_lock` (S4) is rejected: re-profiled, not worth its risk.
   - S5 last-MAC cache is board-proven on both channels: 20 events with an unchanged MAC cause no flow walk, a changed MAC causes one.

### Priority Tier 3 — Standalone Programs and Beyond-Parity Differentiators

8. **VyView Read-Only Frontier Panels (T-FR-U2/U3)**
   - Wire per-port dataplane, fallback reasons, IPsec/WGFP, QoS drops, and `frontier-telemetry/v1` panels in `/mnt/builds/vyview` per `/mnt/builds/vyview-readonly-contract.md` (and push local `ethtool -S` removal commit).
9. **Tailscale Mode C and Conntrack Bypass (057)**
   - Mode C: co-located local Headscale + client.
   - Gated behind Mode A/B + Phase 4 DUT qualification (`plans/TAILSCALE-HEADSCALE-WGFP-PLAN.md`).
10. **Platform Layering (T-FR-P1 → T-FR-P3)**
    - Extract `boards/ls1046a/board.env` (`specs/frontier-board-layering-plan.md`) with byte-identical LS1046A output to unblock the first candidate port (BPI-R4 MT7988A PPE).
11. **Zero-Microcode Differentiators (T-FR-X1, X2b, X7–X16)**
    - **Best immediate ROI:**
      - T-FR-X1: `fman-emulator` host CI harness (unblocks X8/X14/X16).
      - T-FR-X7: `specs/x7-slow-path-l4cv-hash-spec.md` — propagate FMan L4CV checksum + KeyGen `skb->hash` into `dpaa_eth.c` for all software/VRF/Suricata/CAKE traffic.
    - **Conditional / Wave 3+:**
      - T-FR-X2b Jool HW NAT64 hook (if F-357 probe passes on silicon).
      - X8 soft-parser CoPP.
      - X9 live flow mirror via `REPLICATE_PKT`.
      - X10 Linux 7.4 multi-VRF offload.
      - X11 per-flow `0x05` police/remark.
      - X12 Suricata Track 1/2 prefix-IPS (`plans/FDO-SURICATA-OFFLOAD-PLAN.md`).
      - X13 MOBIKE `xfrm_state_migrate`.
      - X14 inner-header RSS.
      - X15 IEEE 1588 PTP.
      - X16 HW-stamped flow aging.

## Coded Work Awaiting Cold-DUT Proof or Qualification

Some remaining items are implemented but still need the stated build, host, or cold-boot board proof. The first published pair predates the Dec 28–30 changes below; do not treat those changes as qualified from the earlier release gates.

| Category | Outstanding work |
|---|---|
| **Dec 28–29 implementations** | Tailscale backend kernel + `ts_acl` + opt-in WGFP on both channels; F-359 WGFP INPUT address-group block (<2 s); NAT-T with a strongSwan peer (F-343 is board-proven with manual keys). |
| **Dec 30–31 kernel/FDO work** | outbound VTI steering (`fdo.ipsec_vti=1`) with strongSwan SAs; F-361 lab-only HC SYNC failure injection for W4-3 same-boot orphan readmit. |
| **Default-off parity and Wave 3 silicon** | W3-7 (F-352 MISS→PLCR→RSS + double-INV0 drain with `punt_rate_validate`, never flood-test); W1-8 (`ipsec_transport=1` K1–K5); W3-5 (`fdo.mc_offload=1` P1–P8); W4-2/W4-3 (F-356 `fe_port_recover=1` + `fe_orphan_readmit` §8); W3-1 (F-354 DSCP→PCP map §3.5); W3-2b (0x88A8 802.1ad after W3-2a); W2-3 → W3-4 (`bridge_pppoe_session=1`). |
| **Already-coded Tier 1 probes and ops** | T-FR-X2 (F-357 0x51/0x52 NAT64 1-flow probe via `bin/fdo-natpt-probe.py`); T-FR-X3 (F-351 nft ingress flags offload drop + shared table); T-FR-X4/X5 live CLI + F-353 `dpaa_counters`; P0-4 9k RX FIFO 80 vs 112 KiB A/B (0179); P0-6 `kunit=true` SA/FQ fault injection; W2-5 A11 fragment battery. |
| **Qualification, defects, and benchmarks** | T9806 DNS RPZ dual-channel qualification (`plans/DNS-FORWARDING-FILTERING-PLAN.md` D0–D4); T-OA-D4 >=60 cold-boot post-F-338 WGFP spread cycles with `sercap.py` (plus Nov 10 2-tunnel bidir single-stream black hole & intermittent GPY115C eth1 BMCR=0x71c0 loopback loss); T-FR-PQ1–PQ4 external PQ interop; #54 ASF-10G-T copper SFP+ & fresh USB-to-eMMC install; TX-5 WGFP delta A/B & TX-8 bidirectional channel switch; parity/soak evidence (W2-1 10k PPPoE, W2-2 B7b, W4-1 24 h soak); and 372 pending rows in `perf/full-retest-manifest.csv` (unblocked after the Dec 25 pppd 2.5.5 rig fix). |

## Recommended Build and Test Sequence

1. **Board tests on images `2026.12.31-0505` (both channels), features on by default or used in normal configurations**
   - Passed on both routers (images `2026.12.31-0238`): XFRM SA ordering, F-343 NAT-T, 094/096 partial-offload bridges and bonds, W3-2a stacked VLANs, F-360 port rules.
   - Passed on `2026.12.31-0505` (both routers): F-359 (accelerated WireGuard peer stops within 0.6 s of an INPUT address-group block and recovers on unblock); Tailscale kernel backend with a bench Headscale: `ts_acl` closed before login, grant revocation under TCP/UDP load (IPv4/IPv6 in software, forwarded IPv4 with WGFP), daemon `SIGKILL` and node deletion on `trixie`.
   - Tailscale still open: SNAT on the enforcing router with fast receive, relay to direct changes with WGFP, failed policy updates, MagicDNS/PeerAPI, MTU steps, Tailscale SaaS, T-OA-D4.
   - Tailscale finding: a peer reachable on several ports can select the management port. `show vpn tailscale offload` then still says `eligible-direct` while every packet is punted to software. Fixed (`cae31709`, `6f6260a2`) and passed on both routers, images `2026.12.31-0636-rolling` and `2026.12.31-0622-trixie`, cold boot: the status names the real outer port, WGFP installs no record for a peer without a usable outer path and withdraws existing ones (4 of 4, punting ended within about 5 s), and grant revocation under WGFP still passes.
   - Passed on both routers (images `2026.12.31-1706-rolling` and `2026.12.31-1730-trixie`, cold boot): software filters on a clsact egress hook are seen for routed and WGFP flows, and offload returns after removal; CEETM DSCP filters stay in hardware; oversize IPv6 in IPsec; `F-363` log limit; the VPP 1766 B MTU commit guard; Tailscale IPv6 with WGFP, including grant revocation.
   - VyOS strongSwan tunnel between the routers: policy mode and forced NAT-T pass on both. VTI failed on `trixie`, because Debian 13 restricts the strongSwan service and the up/down hook crashed; fixed (`vyos-1x-068`, `strongswan.service.d`) and passed on the `1730-trixie` image.
   - By design: WGFP receive stays in software for flows that are source-NATed on egress, which includes Tailscale's default subnet-route NAT.
2. **Default-off silicon gates, one at a time from a cold boot**
   - W3-7 F-352 → W1-8 → W3-5 → W4-2/W4-3 (with F-361) → T-FR-X2/X3.
3. **Off-board code**
   - T-FR-X7 slow-path L4CV + KeyGen `skb->hash`, or the T-FR-X1 `fman-emulator` CI harness.
   - Inbound VTI steering and W3-3 decap (D2).
