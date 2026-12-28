# T-FR-X8: Soft-parser control-plane policing with chained FMPL policers

## 1. Purpose and scope

A router's control plane (BGP, OSPF, BFD, IKE, SSH, IPv6 ND and ARP) shares the
receive path with transit traffic that misses the hardware flow table. Under
a flood of misses, control frames queue behind data and sessions drop. X8
classifies control-plane frames in the FMan soft parser, before KeyGen, and
sends them to dedicated high-priority CPU FQs, each metered by its own FMPL
policer profile. Profiles chain, so an exceeding class falls through to a
shared "other control" bucket and is not dropped outright.

In scope:

- soft-parser classification of the named protocols on the Ethernet, IPv4,
  IPv6 and TCP/UDP HXS hooks;
- per-class FQs;
- chained policer profiles;
- the `fdo.ko` / `fman_pcd` arming API;
- the VyOS CLI binding.

Out of scope: egress shaping, FE-VM records, and any classification of transit
(non-local) traffic.

## 2. Current state in this repository

Paths are relative to the assembled kernel tree that the patch stack under
`kernel/` produces, unless they start with `kernel/`.

- **Soft parser.** `drivers/net/ethernet/freescale/fman/fman_pcd.c` loads the
  F-266/F-334 punt program `fman_pcd_punt_code[]`. It is 34 words at
  `0x040-0x0C7`, assembled by fmc `--sp_only -t 0x20` from
  [`reference/fdo-sp/ctl_punt.xml`](reference/fdo-sp/ctl_punt.xml). Its
  labels are TCP `0x20` on HXS 10, IPv4 `0x33` on HXS 5 and IPv6 `0x4b` on
  HXS 6. A matching frame gets NIA = HPNIA = `0x500002`. Two module params
  select it: `tcp_ctl_punt` for SYN/FIN/RST and `ttl_punt` for TTL or hop
  limit <= 1, IPv4 options and IPv6 Hop-by-Hop. Both are in
  `kernel/fdo/oot-modules/fdo/fdo_hw.c` and both default on.
- **G4 arena.** The same file allocates soft-parser code from
  `FMAN_PCD_G4_PRS_BASE 0x100` to `FMAN_PCD_G4_PRS_END 0x800` in 16-byte
  granules, which is 112 slots. A per-port HXS busy mask,
  `fman_pcd_g4_hxs_mask[]`, tracks attachments. G4 ESP dispatch (F-323) uses
  HXS 12 with `$nia = 0x480300 | scheme_id`. F-324 adds an Ethernet DA-MAC
  exclusion program.
- **Attach.** `fman_port_sp_attach()` in `fman_port.c` writes
  `ssa = (old & ~0x7FF) | 0x400 | label` for one HXS. A port has one soft
  sequence per HXS slot.
- **Punt policer (W3-7, F-352).** `fman_pcd_fe_prepare_punt()` steers the FE
  miss to `FE_MISS_PLCR_NIA 0x004C8000` (an absolute profile, not the per-port
  `FMPL_PMR` window). Profiles
  `FMAN_PCD_PLCR_PUNT_PROFILE_BASE 240` through
  `240 + FMAN_PCD_PLCR_PUNT_PROFILE_COUNT 8 - 1` are reserved, and the generic
  PLCR install path refuses them (`fman_pcd_plcr.c`). It is default off.
- No per-protocol control-plane classes exist. Every punted frame lands on
  one CPU because it skips KeyGen RSS (`fdo_hw.c` comment).

## 3. Design

```mermaid
flowchart TB
    RX[Rx port] --> ETH[HXS 0 Ethernet<br/>ARP 0x0806]
    ETH --> V4[HXS 5 IPv4<br/>proto 89 OSPF, 50/51 ESP/AH]
    ETH --> V6[HXS 6 IPv6<br/>ICMPv6 ND 133-137]
    V4 --> L4[HXS 10 TCP / 11 UDP<br/>179 BGP, 22 SSH, 500/4500 IKE,<br/>3784/3785 BFD]
    V6 --> L4
    L4 -->|class match| PL[FMPL profile class N<br/>GNIA: enqueue CPU FQ N]
    PL -->|RED| PO[FMPL profile other-control<br/>shared bucket]
    PO -->|GREEN| FQO[CPU FQ other]
    PO -->|RED| DROP[discard, counted]
    L4 -->|no match| KG[KeyGen / FE as today]
```

1. **One merged program per hook.** Only one `ssa` per HXS slot per port
   exists, so CoPP cannot coexist with `tcp_ctl_punt` on HXS 10 as a second
   program. Each hook gets one program, generated from a merged NetPDL source
   that covers both the punt rules and the CoPP classes, and is installed
   through the G4 allocator. The hand-encoded punt words are not edited in
   place. Jumps in the soft-parser ISA are absolute, so inserting code moves
   every later jump target.
2. **Class result.** A matching frame sets NIA to the class's policer profile
   (`0x004C8000 | profile`, absolute, as F-352 does) instead of the punt
   HPNIA. The profile's GNIA and YNIA enqueue to the class FQ. Its RNIA points
   at the shared "other control" profile. That profile's RNIA discards.
3. **Profiles.** Use packet mode (`PACKET_MODE 0x1000`), colour-blind, RFC 2698
   (`ALG_TRTCM 0x2000`), with conservative per-class defaults such as BFD at a
   few thousand pps and BGP at a few thousand pps. The profiles come from a
   newly reserved CoPP block disjoint from the punt block 240-247. The block
   must be reserved through the same `plcr_profile_id_reserved()` gate.
4. **FQs.** Each class FQ is a high-priority work queue on the CPU portal
   channel. Classes are spread across CPUs so that one flood cannot starve
   all of them.
5. **Control surface.** Add an `fdo.ko` genl op (`copp-set`, with class, rate
   and burst) and a VyOS leaf under `system acceleration fdo copp`. The leaf
   is absent by default.
6. **Interaction with X3.** `T-FR-X3` (nft ingress-flags offload) defines
   which frames the firewall expects to see in software. CoPP must never
   remove frames that X3 rules match. Classes only re-queue frames to the CPU;
   they never forward.

## 4. Dependencies

- `T-FR-X1` (fman-emulator CI) must land first. Every merged soft-parser
  program has to run in the emulator against a frame corpus before it reaches
  silicon.
- `T-FR-X3` (nft ingress-flags offload) must land first so that CoPP class
  semantics do not conflict with offloaded ingress rules.
- The roadmap diagram in [`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md)
  §3.2 records both edges.

## 5. Silicon facts used

| Fact | Source |
|---|---|
| Parser code RAM is 2048 B at `0x01ac7000`; bytes `0x000-0x03F` are HXS entry points, so 1984 B (`0x040-0x7FF`) is usable | qdrant (soft-parser arena); the programming reference has no soft-parser section |
| `FMPR_RPIMAC` at parser block `+0x844`: PEN `0x1`, PSTAT `0x100` | qdrant |
| Soft-parser jumps are absolute | qdrant |
| `STORE_IV_TO_RA` = `0x0800 \| ((n-1)<<7) \| range_end`; `END_PARSE` `0x1BFF`; RA bytes 93-95 hold NIA and 77-79 hold HPNIA | qdrant; [`fdo-soft-parser-lcv-scheme-select.md`](fdo-soft-parser-lcv-scheme-select.md) |
| FMPL base `0x01AC0000`; 256 profiles x 64 B in 16 KB PRAM; `FMPL_GCR` at `0x000` (EN [31], STEN [30], DEFNIA [23:0]; enabled value `0xC0500002`); `FMPL_PAR` at `0x08C`; `FMPL_DPMR` at `0x200`; `FMPL_PMR1-63` at `0x204+4*(N-1)` | [`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md) §9.1, §9.2 |
| Profile mode bits `COLOR_AWARE 0x8000`, `ALG_TRTCM 0x2000`, `PACKET_MODE 0x1000`, `PIR_DISABLED 0x0040`; CIR = `(exp<<29)\|(mant<<13)`; CBS = `DIV_ROUND_UP(bytes,256)` | reference §9.2 |
| Per-colour GNIA/YNIA/RNIA; RED may chain into another profile | reference §9.3; qdrant (RM §5.11) |
| `FMPL_GCR` EN and STEN must both be set or all policed traffic drops | qdrant (offload catalog) |
| Hard parser handles 16 protocols; soft parser is capability bit 4 (PARSER_SOFTSEQ) | reference §11; qdrant |

Unverified: whether a policer RNIA may name another profile on 210.10.1 when
the first profile was reached from a soft-parser NIA rather than from a
KeyGen scheme. The reference manual describes chaining generically.

## 6. Default-off, safety and fail-closed behaviour

- Off by default. With no CoPP configuration, the HXS programs stay
  byte-identical to today's punt programs, and a `mutate.py --check` style
  host test asserts the word image.
- If any step of arming fails (program load, profile install or FQ create),
  `fdo.ko` rolls back to the previous program and profiles and logs. The port
  stays engaged without CoPP, as `tcp_ctl_punt` does today.
- A class never forwards and never drops in green. The worst failure mode is
  a frame reaching the CPU on a different FQ.
- Never flood-test a policer on the board. An earlier policed iperf3 flood
  watchdog-reset the board (`AGENTS.md`). Use a few pings or a rate-limited
  `pktgen` stream below line rate.

## 7. Test plan

Host first:

1. Emulator (`T-FR-X1`): run each merged program in `fman_emu` against a
   frame corpus (ARP, ND, BGP SYN and data, OSPF hello, BFD, IKE, SSH, transit
   TCP, fragments, VLAN and PPPoE wrapped). Assert the resulting NIA and RA
   for each frame.
2. Host unit test: profile encoder round-trip (CIR/CBS encoding, mode bits,
   RNIA chain) and the reservation gate, which must refuse a CoPP profile ID
   through the generic API.
3. `bin/test-fixups.sh` and `bin/kernel-roundtrip.sh verify`.

Cold-board proof, after A5, on eth3 only:

1. Cold boot. Arm CoPP with one class (BFD). Send BFD at a low rate and read
   the class FQ counter and the profile's green counter.
2. Exceed by a small margin with a few hundred frames per second above the
   class rate. Show that the RED count rises and the frames reach the
   "other control" FQ. Do not flood.
3. Disarm. Show that the HXS programs and `/sys/kernel/debug/fman_pcd` dumps
   match the pre-arm snapshot (pcd-snapshot diff clean, MURAM used unchanged).

## 8. Open questions

1. Is 1984 B enough for punt plus G4 ESP plus F-324 plus all CoPP classes?
   Each attached program also consumes G4 granules. The budget must be
   measured from fmc output.
2. Should CoPP classes bypass RSS entirely (one FQ per class) or use a small
   KeyGen scheme per class for multi-core spreading?
3. How should `tcp_ctl_punt` (SYN/FIN/RST of transit flows) be reconciled with
   a BGP class on TCP 179, which needs every BGP segment and not only control
   flags?
