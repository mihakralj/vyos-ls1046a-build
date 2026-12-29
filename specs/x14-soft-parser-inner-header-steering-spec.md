# T-FR-X14: Soft-parser inner-header steering

## 1. Purpose and scope

The LS1046A ingress RSS hash is computed by the default KeyGen scheme over
the outer header. Tunnel traffic gives that hash almost no entropy. A
VXLAN, Geneve or WireGuard peer pair is one outer 5-tuple, so every inner
flow of the tunnel lands on one Rx FQ and therefore one core. X14 uses a
soft-parser hook to recognise tunnel encapsulations and to make the inner
header (or a per-tunnel entropy field) visible to KeyGen. That spreads one
tunnel's traffic across all four cores.

In scope:

| Encapsulation | Match | Entropy source |
|---|---|---|
| VXLAN | UDP dport 4789 | inner IPv4/IPv6 5-tuple; fall back to the outer UDP sport, which RFC 7348 senders already derive from the inner flow |
| Geneve | UDP dport 6081 | inner 5-tuple after the variable option length; fall back to the outer UDP sport |
| WireGuard | UDP port 51820 (configured) | receiver index (bytes 4..7 of a type-4 data message) |
| SRv6 | IPv6 next-header 43, routing type 4 | inner header only if it lies within parser reach (see §5) |

X14 changes only RSS distribution, meaning which Rx FQ and core receives a
frame. It does not create offload records, change forwarding, or decrypt
anything. ehash flow keys, the W1 inline IPsec path and WGFP are unchanged.

## 2. Current state in this repository

- Ingress RSS is the mainline default scheme in
  `drivers/net/ethernet/freescale/fman/fman_keygen.c`. It hashes
  `KG_SCH_KN_IPSRC1 | KG_SCH_KN_IPDST1 | KG_SCH_KN_L4PSRC | KG_SCH_KN_L4PDST |
  KG_SCH_KN_IPSEC_SPI` (`DEFAULT_HASH_KEY_EXTRACT_FIELDS`), with symmetric
  hashing disabled (`DEFAULT_SYMMETRIC_HASH false`). These are outer fields
  only. Symmetric RSS for the slow path is X7
  ([`x7-slow-path-l4cv-hash-spec.md`](x7-slow-path-l4cv-hash-spec.md)).
- The driver ships two soft-parser programs, as source in
  `specs/reference/fdo-sp/`:
  - `ctl_punt.xml`: the TCP control and TTL punt; `fdo_hw.c` parameters
    `tcp_ctl_punt` and `ttl_punt`.
  - `g4_esp_dispatch.xml`: the HXS 12 ESP dispatch with
    `$nia = 0x480300 | scheme_id` (F-323, in `fman_pcd.c`).
  No program recognises VXLAN, Geneve, WireGuard or SRv6.
- WireGuard has a separate fast path (`dpaa_wgfp`, used from `fdo_hw.c` and
  `fdo_flow_offload.c`), but its Rx distribution still uses the outer hash.
- [`fdo-soft-parser-lcv-scheme-select.md`](fdo-soft-parser-lcv-scheme-select.md)
  scopes the `OR_IV_LCV` mechanism this design relies on. It is still
  scoping-only.

## 3. Design

```mermaid
flowchart LR
    RX[Rx frame] --> HP[Hard parser: Eth/VLAN/IP/UDP]
    HP --> SP{Soft-parser UDP hook}
    SP -- dport 4789/6081/WG --> INJ["Record inner offset in parse-result scratch, OR_IV_LCV TUN bit"]
    SP -- other --> DEF[No change]
    INJ --> KGW{KeyGen scheme walk}
    DEF --> KGW
    KGW -- kgse_mv TUN matches --> TS[Tunnel RSS scheme: GEC extraction of inner tuple or entropy field]
    KGW -- catch-all --> OS[Existing outer RSS scheme]
    TS --> FQ[Rx FQ = hash mod 4 cores]
    OS --> FQ
```

1. **Soft-parser hook.** One program on the UDP HXS identifies tunnel
   frames by destination port. VXLAN and Geneve need a fixed or
   length-derived inner L2 and L3 offset. WireGuard needs a type byte check
   (`0x04`) so handshakes keep outer hashing. The hook stores the
   inner-header offset where a generic extraction command can use it (the
   GEC base is a header code; see §5). It then runs `OR_IV_LCV` with a
   dedicated tunnel bit and returns to the hard parser.
2. **Scheme selection.** A tunnel RSS scheme is placed ahead of the existing
   outer scheme with `kgse_mv` = tunnel bit. The outer scheme stays the
   catch-all. Ports that use X14 move from direct-scheme addressing to the
   match-vector walk for RSS only. FDO's CC and ehash schemes keep their
   existing attachment.
3. **Extraction.** The tunnel scheme builds a small hash-only key (no
   classification): inner source and destination address plus inner ports
   for VXLAN and Geneve, or the 4-byte receiver index for WireGuard. It
   hashes to the same FQ base and FQ count as the outer scheme, so the
   change is limited to which existing Rx FQ receives a frame.
4. **Reordering.** All frames of one inner flow hash to one FQ. Different
   inner flows of the same tunnel may now be processed in parallel. That is
   the intended effect, and it does not reorder within a flow.
5. **Control.** An `fdo.ko` parameter `inner_rss` takes a bitmask of
   encapsulations, default 0. Each bit needs its UDP port configured. The
   WireGuard port comes from the VyOS interface config.

## 4. Dependencies

- `T-FR-X1` (`fman-emulator` CI), per the roadmap diagram in
  [`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md) §3.2. The
  soft-parser bytecode and the scheme walk must be replayed in the emulator
  before any board run.
- The arena budget is shared with `T-FR-X8` (soft-parser CoPP,
  [`x8-soft-parser-copp-spec.md`](x8-soft-parser-copp-spec.md)), with the
  existing punt program and with G4 ESP dispatch. The four must be co-linked
  into one image with a single allocator.
- The `OR_IV_LCV` scheme-select scoping in
  [`fdo-soft-parser-lcv-scheme-select.md`](fdo-soft-parser-lcv-scheme-select.md)
  must reach a positive silicon result first, because X14 reuses that
  mechanism.

## 5. Silicon facts used

| Fact | Source |
|---|---|
| Soft-parser arena is 1,984 B (`0x040`–`0x7FF`) | [`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md) §3.2 (X14 definition); qdrant soft-parser catalog |
| G4 soft-parser allocator: `0x100`–`0x800`, 16 B granules, one `ssa` per HXS per port | qdrant (F-323 G4 dispatch); `fman_pcd.c` |
| `OR_IV_LCV` is a real soft-parser VM opcode that ORs an immediate into the LCV consumed by KeyGen | [`fdo-soft-parser-lcv-scheme-select.md`](fdo-soft-parser-lcv-scheme-select.md) §2 (vendor `FMCSPCreateCode.h`) |
| Per-slot hard-parser `pmda[].lcv` narrowing is closed as a family discriminator. Only HXS slot 0 activated on transit frames | [`fdo-soft-parser-lcv-scheme-select.md`](fdo-soft-parser-lcv-scheme-select.md) §1 |
| KeyGen: 32 schemes, 8 GECs per scheme, 56 B maximum key | [`fman-keygen-flow-key-spec.md`](fman-keygen-flow-key-spec.md); [`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md) §4.2 |
| GEC header-code offset base is the first byte after the EtherType that announced the header (`KG_SCH_GEN_VLAN1` starts at the TCI) | qdrant (F-259, silicon-measured) |
| The GEC 8-bit mask applies to the last byte of a multi-byte extraction, not the first | qdrant (F-259 mask semantics, silicon-measured) |
| Parser reach on engaged ports is 96 B (`FMBM_RPSO = 0x60`). Headers ending beyond it are not parsed | [`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md) §5.2 |
| A soft-parser program can write a parse-result field that a GEC can address as an inner-header base | **unverified**; it needs an emulator trace and a board readback |

Parser reach consequences:

- A VXLAN inner IPv4 TCP tuple ends at 14+20+8+8+14+20+4 = 88 B, which
  fits.
- An IPv6-outer VXLAN inner IPv6 tuple ends at 14+40+8+8+14+40+4 = 128 B,
  beyond 96 B. That case falls back to the outer UDP source port.
- SRv6 with one SID ends its routing header at 14+40+8+16 = 78 B and the inner
  IPv6 tuple at 122 B. SRv6 inner extraction is therefore infeasible at the
  current `FMBM_RPSO`. The only possible SRv6 entropy is the outer IPv6 flow
  label.

## 6. Default-off, safety and fail-closed behaviour

- `inner_rss=0` by default. With it off, no soft-parser bytes are loaded for
  X14 and RSS is byte-identical to today.
- If the arena allocator, the emulator replay check or the post-load
  readback of the soft-parser region fails, the feature stays off for that
  port and the outer scheme remains. The failure is logged once.
- A frame the hook does not fully validate (a short UDP payload, an
  unexpected VXLAN flags byte, a WireGuard type other than 4, or an inner
  header beyond reach) does not set the tunnel bit, so it gets outer RSS.
- The tunnel scheme only selects among the port's existing Rx FQs, so a
  wrong hash can cost balance but never misdeliver a frame.

## 7. Test plan

Host first:

1. Emulator replay (X1) of the soft-parser program over a corpus of VXLAN,
   Geneve, WireGuard (handshake and data), SRv6 and non-tunnel frames.
   Assert the tunnel bit and the inner offset exactly, and assert no change
   for non-matches.
2. Host unit test of the scheme register image: `kgse_mv`, GEC words and
   the FQ base and count are identical to the outer scheme apart from
   extraction.
3. Arena co-link test with X8, `ctl_punt` and G4 ESP: no overlap, total
   within 1,984 B.

Cold-board proof (eth3 or eth4, never eth0):

1. Cold boot with `inner_rss=0`. Record per-CPU Rx softirq counts for one
   VXLAN tunnel carrying 16 inner flows. Expect a single hot core.
2. Cold boot with VXLAN enabled. The same load spreads across four cores.
   Show `/proc/softirqs` deltas and per-FQ frame counts, and show no
   intra-flow reordering in a sequence-numbered UDP inner stream.
3. Repeat for WireGuard data with several peers, and confirm that
   handshakes still use the outer hash.
4. Send an IPv6-outer VXLAN frame with an inner IPv6 header and confirm it
   falls back to the outer source port.

## 8. Open questions

1. Can the hook expose the inner offset through a parse-result field that a
   GEC header code reaches, or must it use a fixed offset from the outer UDP
   header (`HT` = L4 plus a constant)? A fixed offset is enough for VXLAN
   and WireGuard, but not for Geneve with options.
2. Does moving a port to the match-vector walk interact with FDO's
   direct-scheme CC attachment on the same port? The LCV scoping spec
   raises the same question.
3. Is raising `FMBM_RPSO` safe on engaged ports? It would recover SRv6 and
   IPv6-in-IPv6 VXLAN. This is outside X14 unless a silicon measurement shows
   no cost.
