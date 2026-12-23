# T-FR-X7: Slow-path L4CV and KeyGen hash reuse

## 1. Purpose and scope

Frames that FDO does not forward in hardware still cross the FMan parser and
KeyGen before they reach `dpaa_eth`. Software-forwarded traffic includes
CAKE-shaped ports, Suricata-inspected flows, VRF members, punted control
traffic and every flow before its offload. That work produces two results the
kernel can reuse:

- the parser's L4 checksum-validation outcome, so the stack can skip its own
  checksum verify (`CHECKSUM_UNNECESSARY`);
- the KeyGen hash, so `skb->hash` can be set without running the flow
  dissector in RPS, conntrack, `fq_codel`/CAKE and RFS.

X7 makes both signals correct and complete on every receive path, and adds
the negative test proving a malformed checksum is never reported as valid.

In scope: mainline `dpaa_eth` receive paths (standard, XDP and AF_XDP pools),
FDO sink and punt FQs, and KeyGen hash symmetry for the default RSS scheme.
Out of scope: TX checksum offload (already in mainline), TSO/LRO (not possible
on DPAA1), and any FE-VM record change.

## 2. Current state in this repository

Paths are relative to the assembled kernel tree that the patch stack under
`kernel/` produces.

- `drivers/net/ethernet/freescale/dpaa/dpaa_eth.c` defines
  `FM_FD_STAT_L4CV 0x00000004`. The comment there notes that the bit means
  the parser *attempted* L4 validation; an L4 checksum error is reported
  separately through the FD error bits.
- `rx_csum_offload()` returns `CHECKSUM_UNNECESSARY` when `NETIF_F_RXCSUM` is
  set and the FD status carries `L4CV`. Both the contiguous and the S/G frame
  builders call it.
- `NETIF_F_RXCSUM` is set in `net_dev->features` but is absent from
  `hw_features`, so `ethtool -K ethX rx off` cannot disable it. `NETIF_F_RXHASH`
  is in `hw_features`.
- When `keygen_in_use`, the RX path reads a big-endian 32-bit hash at
  `fman_port_get_hash_result_offset()` and calls `skb_set_hash()` with
  `PKT_HASH_TYPE_L4` when `L4CV` is set and `PKT_HASH_TYPE_L3` otherwise.
- `FM_FD_STAT_RX_ERRORS` covers the parser header error, parser timeout,
  illegal instruction, no-scheme, extraction, CC discard, size, physical and
  DMA errors. A frame carrying any of them is dropped before
  `rx_csum_offload()`.
- `drivers/net/ethernet/freescale/fman/fman_keygen.c` sets
  `DEFAULT_SYMMETRIC_HASH false` for the mainline default RSS scheme. The
  comment records that spreading did not work with symmetric on.
  `KG_SCH_HASH_CONFIG_SYM` is `0x40000000` and the shift field is placed at
  bit 24.
- `drivers/net/ethernet/freescale/fman/fman_pcd_kg.c` PCD schemes set
  `symmetric_hash = true` with `hash_fqid_count = 1` and shift 0. The
  FE-miss RSS slot copies the PCD `symmetric_hash` value. The F-332 readback
  check in `fman_keygen.c` expects `ekfc 0x00180006`.
- FDO sink FQs (`kernel/fdo/oot-modules/fdo/`) and the WGFP sink receive
  through their own consumers. It is unverified whether those consumers
  apply `rx_csum_offload()` and `skb_set_hash()`.

So the mainline mechanism exists. X7 is an audit-and-complete task, not a new
feature.

## 3. Design

```mermaid
flowchart LR
    W[Wire] --> P[FMan parser<br/>L4 checksum check]
    P --> K[KeyGen<br/>scheme hash]
    K -->|ehash HIT| FE[FE-VM forward<br/>not in scope]
    K -->|MISS / punt / sink| D[dpaa_eth RX]
    D --> E{FD error bits?}
    E -->|yes| X[drop and count]
    E -->|no| C{L4CV and RXCSUM?}
    C -->|yes| U[CHECKSUM_UNNECESSARY]
    C -->|no| N[CHECKSUM_NONE]
    U --> H[skb_set_hash L4]
    N --> H2[skb_set_hash L3 or none]
```

1. **Toggle.** Add `NETIF_F_RXCSUM` to `hw_features`, so an operator or a test
   can turn RX checksum reuse off with `ethtool -K ethX rx off`. The default
   stays on, which matches today's behaviour.
2. **Error precedence.** Keep the rule that FD error bits are checked before
   `L4CV`. Add a KUnit case that feeds a synthetic FD with `L4CV` plus the L4
   checksum error bit and asserts the frame never reaches `CHECKSUM_UNNECESSARY`.
3. **Every consumer.** Route the FDO sink, punt and WGFP consumers through the
   same helper pair (`rx_csum_offload()` and the hash read), or document per
   consumer why the parse result is not valid there. One example is a frame
   that went through an O/H port, where the parse result describes the
   pre-SEC frame.
4. **Hash symmetry.** Decide symmetric versus asymmetric for the mainline RSS
   scheme. Keep it asymmetric unless an A/B measurement shows symmetric
   spreading is at least equal on the 4-core board. A symmetric hash helps
   conntrack locality, but the existing comment records a spreading
   regression.
5. **Hash type.** Report `PKT_HASH_TYPE_L4` only when the scheme extracts L4
   ports and the frame has an L4 header. The `L4CV` bit is a proxy for "has
   L4". It must stay a proxy and must not imply that the checksum is valid.

## 4. Dependencies

- `T-FR-X6` (RX FIFO, PHY, eMMC and SFP audit) comes first, as the roadmap
  diagram in [`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md) §3.2
  shows. The X6 RX FIFO audit sets the receive-path baseline that X7 measures
  against.
- No FDO record or MURAM change.

## 5. Silicon facts used

| Fact | Source |
|---|---|
| The 32 B software-visible parse result has no LCV field; the LCV correction is F-213 | qdrant (F-213 correction) |
| KeyGen hash is CRC-64-ECMA-182 (raw); the scheme hash register defines mask and shift | [`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md) §4.5, §11 |
| `kgse_hc` layout: the reference §4.2 describes HMASK at [31:16], SYM at [15] and HSHIFT at [7:0] | [`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md) §4.2 |
| Mainline driver: `KG_SCH_HASH_CONFIG_SYM 0x40000000`, shift at bit 24 | `fman_keygen.c` |
| EKFC extraction order and key serialization | [`fman-keygen-flow-key-spec.md`](fman-keygen-flow-key-spec.md) |
| `L4CV` is a parser "validation attempted" status; the checksum error is a separate FD error bit | `dpaa_eth.c` comment; reference-manual meaning **unverified** on 210.10.1 |

The two `kgse_hc` layouts above disagree. The driver encoding works on
silicon (the F-332 readback passes), so the reference §4.2 row is treated as
suspect. See open question 1.

## 6. Default-off, safety and fail-closed behaviour

- The checksum offload stays on by default because it is mainline behaviour.
  The new `hw_features` toggle gives an operator-visible off switch.
- Fail closed: any FD error bit, any unrecognised parse state, or any consumer
  that cannot prove the parse result describes the delivered bytes reports
  `CHECKSUM_NONE`. A false `CHECKSUM_UNNECESSARY` would deliver corrupted
  payloads to sockets and to Suricata, so uncertainty always resolves to
  "let the stack verify".
- A hash-symmetry change is gated on measurement. It is never changed for a
  hypothesis (`AGENTS.md`, Ask first: changing a known-good silicon
  configuration).

## 7. Test plan

Host first:

1. KUnit (`dpaa_eth` test module or a new `dpaa_rx_csum_kunit`): table-driven
   FD status words covering L4CV alone, L4CV plus each RX error bit,
   no L4CV, and RXCSUM off. Assert the `ip_summed` result and the hash type.
2. A static assert or a KUnit readback that the hash shift and symmetric bits
   in the encoded `kgse_hc` match the chosen policy.
3. `bin/kernel-roundtrip.sh verify` and `bin/test-fixups.sh` for any patch.

Cold-board proof, after A5 qualification, on eth3/eth4 only (never eth0):

1. Cold boot. On a software-forwarded flow, such as a port with
   offload disabled, read `/proc/net/snmp` `InCsumErrors` and `perf`
   `skb_checksum` samples before and after `ethtool -K eth3 rx off`.
2. Malformed-checksum negative test: send TCP and UDP frames with a corrupted
   L4 checksum from the generator into eth3 to a local socket and to a
   forwarded destination. Expect `InCsumErrors` to rise and no payload
   delivery to the socket. A frame delivered as valid fails the test.
3. RPS and hash: confirm that `skb->hash` is non-zero on received frames
   (`perf trace` or a `bpftrace` probe on `netif_receive_skb`) and that
   flow-dissector time drops on the CAKE port.
4. Repeat the check on the FDO punt path (TCP SYN with `tcp_ctl_punt=1`) and on
   a WGFP sink frame, if the consumer is changed.

## 8. Open questions

1. Which `kgse_hc` layout is correct: reference §4.2 (SYM at bit 15) or the
   mainline driver (SYM at bit 30, shift at 24)? Resolve with a register
   readback on the live board, then correct the reference table.
2. Is `L4CV` set for IPv6 with extension headers, for fragments, and for
   PPPoE-encapsulated IP? Tunnelled inner headers are not parsed today.
3. Is the KeyGen hash at the hash-result offset valid on FQs fed by the
   F-266 punt soft parser, given that those frames skip KeyGen?
4. Does the symmetric hash still regress spreading with the current RSS
   scheme set and four cores?
