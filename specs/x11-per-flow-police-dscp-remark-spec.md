# T-FR-X11: Per-flow micro-policing and DSCP remarking

## 1. Purpose and scope

The FE-VM `PREEMPTIVE_CHECKS` opcode (`0x05`) carries per-flow fields that
FDO does not use for forwarded flows: a policer profile number, a DSCP match
value and a replacement DSCP. X11 wires those fields so that an offloaded
flow can be metered by an FMPL profile and have its DSCP rewritten in
hardware. Two Linux sources drive it:

- `tc flower ... action police` on the ingress port, which is
  `PREEMPT_POLICE_PKT`;
- `tc flower ... action pedit ex munge ip dsfield`, or nft
  `ip dscp set`, on the flow, which is `PREEMPT_REPLACE_DSCP`.

In scope: forwarded IPv4 and IPv6 flows on L2/TX ehash records; the 0x05
field encoding; profile allocation; and the interaction with W3-1 DSCP to PCP
and with CEETM egress classes.

Out of scope: SEC-bound flows (F-344 already polices them), O/H frag-only
records, and egress shaping, which belongs to CEETM.

## 2. Current state in this repository

Paths are relative to the assembled kernel tree that the patch stack under
`kernel/` produces.

- `drivers/net/ethernet/freescale/fman/fman_pcd.c` emits `0x05` first in L2/TX
  records when `egress_mtu` is set (F-262). It writes `mtu_offset` and
  `OpMask` (`0x01` TX_VALIDATE, plus `0x02` DFBIT_HONOR for IPv4). Byte 3
  (`pp_no`) and `OpMask |= 0x04` are set only for `sec_police` (F-344).
  Bytes 2 (`dscp_match_value`) and 4 (`new_dscp_val`) are always zero.
- `include/linux/fsl/fman_pcd.h`, `struct fman_pcd_vlan_params`, carries
  `egress_mtu`, `dscp_fq_map` (F-328), `sec_plcr_pp_no`, `sec_police` (F-344)
  and `dscp_pcp_map` (W3-1, F-350). It has no per-flow police or remark
  field.
- Routed IPv4 records carry `UPDATE_TTL` (`0x21`) with a 4-byte
  `en_ehash_update_dscp` parameter that is always zero (F-200). The vendor
  uses that word for DSCP marking: `(dscp << 2) | 0x2`.
- The FMPL profile allocator (`fman_pcd_plcr.c`) reserves profiles 240-247 for
  the W3-7 punt policer (F-352) and refuses them on the generic path.
- [`../plans/FDO-QOS-CEETM-PLAN.md`](../plans/FDO-QOS-CEETM-PLAN.md) defers
  per-flow `tc flower police` (`PREEMPT_POLICE_PKT`) to this item.
- [`w3-1-dscp-pcp-spec.md`](w3-1-dscp-pcp-spec.md) owns the DSCP to PCP MURAM
  map (`INSERT_VLAN_HDR` bit 30).

## 3. Design

### 3.1 Record encoding

The vendor `struct en_ehash_preempt_op` (8 B, sealed by F-262) is:

| Byte | Field | X11 use |
|---|---|---|
| 0 | `mtu_offset` | unchanged |
| 1 | `OpMask`: `TX_VALIDATE 0x01`, `DFBIT_HONOR 0x02`, `POLICE_PKT 0x04`, `MATCH_DSCP 0x08`, `REPLACE_DSCP 0x10` | add `0x04`, `0x08`, `0x10` |
| 2 | `dscp_match_value` | DSCP to match when `MATCH_DSCP` is set |
| 3 | `pp_no` | policer profile when `POLICE_PKT` is set |
| 4 | `new_dscp_val` | replacement DSCP when `REPLACE_DSCP` is set |
| 5-7 | pad | zero |

Source: vendor `fm_ehash.h` (`PREEMPT_*` and `en_ehash_preempt_op`), as used by
`create_preemptive_checks_hm()` in the vendor CDX module. Exact microcode
semantics of `MATCH_DSCP` and `REPLACE_DSCP` on 210.10.1 are **unverified**:
whether the IPv4 header checksum is repaired, whether the IPv6 traffic class
is handled, whether ECN bits are preserved, and whether `MATCH_DSCP` gates
`REPLACE_DSCP` or gates the whole record. The vendor encoder never sets
`MATCH_DSCP` or `REPLACE_DSCP`. It remarks through the `UPDATE_TTL` DSCP
word instead.

### 3.2 Two remark paths, one chosen by proof

```mermaid
flowchart TD
    F[Offloaded flow with remark] --> Q{Board proof result}
    Q -->|0x05 REPLACE_DSCP proven| A[0x05 new_dscp_val<br/>v4 and v6]
    Q -->|only UPDATE_TTL word proven| B["0x21 dscp word (dscp<<2) or 0x2<br/>IPv4, 0x29 for IPv6 if proven"]
    Q -->|neither| S[stay in software<br/>fallback unsupported_feature]
```

Use the vendor-exercised `UPDATE_TTL` DSCP word unless the `0x05` path is
proven on silicon. The flag bit `0x2` separates "remark to CS0" from "no
remark", because DSCP 0 is a real codepoint.

### 3.3 Policing

```mermaid
sequenceDiagram
    participant TC as tc flower police
    participant FDO as fdo.ko
    participant PL as fman_pcd_plcr
    participant REC as ehash record
    TC->>FDO: rule (match, rate, burst, conform/exceed)
    FDO->>PL: allocate profile from per-flow pool
    PL-->>FDO: profile id (refcounted)
    FDO->>REC: 0x05 OpMask or 0x04, pp_no = id
    Note over REC: GNIA forwards via record,<br/>RNIA drops (exceed = drop only)
```

1. A per-flow pool of FMPL profiles, disjoint from the F-344 SEC profile and
   the 240-247 punt block, is refcounted per tc rule, not per flow. Many flows
   that match one rule share one profile, which is the `tc` aggregate
   semantic.
2. Only `exceed drop` and `conform pass` are offloaded. Other actions, such
   as `exceed pipe` or `reclassify`, stay in software.
3. A flow that matches a police rule is admitted only if the rule's profile
   is installed. If the pool is exhausted, the flow stays in software with a
   counted reason.

### 3.4 Interaction with W3-1 and CEETM

- Remark happens before the `0x42` DSCP to PCP lookup, so PCP follows the
  new DSCP. Verify the order on the board (§7).
- `dscp_fq_map` (F-328) selects the egress FQ from the DSCP. The DSCP it
  reads (pre- or post-remark) is **unverified**. Until proven, a flow with
  both remark and `dscp_fq_map` is refused.

## 4. Dependencies

- W3-1 (DSCP to PCP) comes first, as the roadmap diagram in
  [`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md) §3.2 shows.
  It establishes the per-port DSCP map ownership and the wire-PCP capture
  harness that X11 reuses.
- CEETM egress classes ([`../plans/FDO-QOS-CEETM-PLAN.md`](../plans/FDO-QOS-CEETM-PLAN.md)).

## 5. Silicon facts used

| Fact | Source |
|---|---|
| `0x05` PREEMPTIVE_CHECKS leads the record; `en_ehash_preempt_op` is 8 B; `0x06` IPsec preempt is 136 B | `fman_pcd.c` F-262/F-343 `BUILD_BUG_ON`s; qdrant |
| `OpMask 0x04` with `pp_no` polices on 210.10.1 for SEC-bound flows | F-344 (`fman_pcd.c`); listed as shipped, default on, in `../plans/FDO-MASTER-PLAN.md` status |
| FMPL profile layout, mode bits, CIR/CBS encoding, per-colour NIAs | [`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md) §9.1-§9.3 |
| `FMPL_GCR` EN [31] and STEN [30] must be set (`0xC0500002`) | reference §9.1 |
| HM `0x0C` IPv4 update (TOS) with automatic checksum exists as a CC-path HM opcode | reference §8.1 |
| `UPDATE_TTL 0x21` DSCP word `(dscp<<2)\|0x2` | vendor `fm_ehash.h` `en_ehash_update_dscp`; vendor CDX `create_update_dscp_hm()`; 210.10.1 behaviour **unverified** |
| `MATCH_DSCP 0x08`, `REPLACE_DSCP 0x10` | vendor `fm_ehash.h`; 210.10.1 behaviour **unverified** |

## 6. Default-off, safety and fail-closed behaviour

- Off by default. The `fdo.ko` parameter `flow_police=0` and
  `flow_remark=0` keep 0x05 bytes 2-4 zero and `OpMask` unchanged, so
  records are byte-identical to today's. A host test asserts this.
- Refuse, never approximate. Any unsupported action, pool exhaustion, or a
  remark combined with `dscp_fq_map` keeps the flow in software.
- Profile lifetime: a profile is freed only after every record that names it
  is deleted and the FE SYNC completes (the F-352 drain order).
- Never flood-test the ingress policer (`AGENTS.md`). Board proofs use a few
  pings or a rate-limited UDP stream a small margin above the configured
  rate.

## 7. Test plan

Host first:

1. Host test of the record encoder: for each combination of police and remark
   flags, assert the 0x05 bytes and that the record length budget still
   holds (the F-262 `BUILD_BUG_ON`).
2. Profile pool unit test: refcount, exhaustion, and refusal of reserved
   IDs.
3. Byte-identical test with both params at 0 against the current record
   golden.

Cold-board proof, after A5, on eth3 to eth4:

1. Cold boot. Remark: offload a UDP flow with nft `ip dscp set cs4`, capture
   on the generator, and confirm the DSCP, the IPv4 header checksum and ECN
   preservation. Repeat for IPv6 traffic class.
2. Remark with VLAN egress and W3-1: confirm that wire PCP follows the new
   DSCP.
3. Police: a `tc flower police rate 1mbit` rule. Send 2 Mbit/s UDP for 10 s.
   Confirm the profile RED counter, about 50% delivery, and that the
   record's HIT counters still rise.
4. Delete the rule: the profile and records are released, and pcd-snapshot
   diff is clean.

## 8. Open questions

1. Does 210.10.1 implement `MATCH_DSCP` and `REPLACE_DSCP` at all, or only
   the bits the vendor encoder sets? Settle it with the fman-emulator
   (`T-FR-X1`) on the `0x05` handler before the board.
2. Is the `UPDATE_TTL` DSCP word honoured for IPv6 `UPDATE_HOPLIMIT` (`0x29`)?
3. Does `dscp_fq_map` read the DSCP before or after remark?
4. Should colour-aware chaining (§9.3) be offered for a two-rate
   `tc police` with `peakrate`?
