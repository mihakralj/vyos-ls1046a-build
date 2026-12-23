# T-FR-X12: Suricata inline prefix IPS with hardware shunt (FDO contract)

## 1. Purpose and scope

[`../plans/FDO-SURICATA-OFFLOAD-PLAN.md`](../plans/FDO-SURICATA-OFFLOAD-PLAN.md)
is the authoritative design for Suricata inspection with FDO offload. That
plan covers the products, threat model, decisions D1-D10, invariants INV-1 to
INV-8, the failure matrix, withdrawal, the capacity gate and the tracks.
X12 is Tracks 1 and 2 of that plan:

- **Track 1:** passive prefix IDS (candidate A2);
- **Track 2:** inline prefix IPS with shunt (candidate B).

This spec does not restate the plan. It pins down the part that FDO and the
kernel own, so that the plan's invariants have a concrete enforcement point
in `fdo.ko`:

- the admission predicate for hardware install;
- mark and label sanitisation;
- the generation and incarnation fence;
- per-direction withdrawal acknowledgement and quarantine;
- ruleset-reload revocation;
- the counters that feed the coverage ledger.

Out of scope: Suricata configuration, the approval rule transformation (plan
§7.4) and the VyOS CLI, which are plan R3 and R5 work. Candidates C and D, an
FMan steer to an inline sink and a per-flow mirror, are also out of scope.

## 2. Current state in this repository

- Track 0 is shipped: `data/vyos-1x-062-suricata-offload-bypass-guard.patch`,
  `data/vyos-1x-files/python/vyos/fdo_inspection_guard.py` and
  `bin/test-g7-track0-guard.py` reject the named passive and `action queue`
  bypass combinations at commit time.
- `kernel/fdo/oot-modules/fdo/fdo_flow.c` has a per-cookie ownership
  generation registry (T-M6-A3). It refuses publication when a newer REPLACE
  or a DESTROY superseded the caller's generation. That is the base for the
  INV-3 and INV-6 fence.
- `fdo.ko` has no notion of a conntrack label, an approval or an inspection
  coverage, and no per-flow quarantine state visible to userspace.
- The plan records one IPv4/TCP runtime NFQUEUE prototype (plan §6) and no
  production approval path.

## 3. Design

```mermaid
stateDiagram-v2
    [*] --> Covered: ct new on covered iface
    Covered --> Tainted: fail-open, exception, veto
    Covered --> Approved: owned class rule under barrier
    Tainted --> Tainted: never approved
    Approved --> SWFlow: flow add (rule requires approved)
    SWFlow --> HWRecord: fdo admission check passes
    HWRecord --> Withdrawing: block, reload epoch bump, disable
    SWFlow --> Withdrawing
    Withdrawing --> Retired: both directions acked absent
    Withdrawing --> Unresolved: ack missing or uncertain
    Unresolved --> Retired: explicit reconcile and verified absence
```

### 3.1 FDO admission predicate (INV-3)

When the port has inspection coverage enabled, `fdo.ko` admits a hardware
add, REPLACE or deferred replay only if all of the following hold:

1. The conntrack entry carries the `approved` state bit. Its storage is
   decided by plan §7.2: a conntrack label is preferred over `ct mark`,
   because `ct mark` is writable by many rule sources.
2. The `tainted` bit is clear.
3. The entry's coverage epoch equals the current epoch of the port
   (§3.4).
4. The cookie generation is current (the existing T-M6-A3 gate).

If any check fails, the flow stays in software, or in no flowtable at all,
and a named fallback reason is counted (`inspection_unapproved`,
`inspection_tainted`, `inspection_stale_epoch`). The check runs in the same
RCU section that publishes the record, so a concurrent taint cannot slip in
between check and publish. That is necessary for INV-5 but not sufficient:
the serialized barrier across verdict, veto and pending packets is plan R3
work.

### 3.2 Mark sanitisation

The approval bits must not be settable by packet input or by unrelated rules.
The ruleset generator clears the reserved label or mark bits on ingress of
every covered interface, and on every path that restores marks
(`ct mark set meta mark`, connmark restore). Commit validation rejects
operator rules that write the reserved bits. `fdo.ko` does not trust a bit
pattern alone. It also requires the covered port to have an active coverage
epoch, so a stray bit on an uncovered port grants nothing.

### 3.3 Withdrawal acknowledgement (INV-6)

`fdo.ko` exposes per-direction record state for a cookie over genl: `absent`,
`live`, `deleting` or `unresolved`. A block request:

1. fences adds and replays for the cookie generation;
2. deletes both directions;
3. waits for the FE SYNC that confirms the bucket heads are restored;
4. reports `absent` only after that.

A failed or timed-out delete leaves `unresolved`. The cookie stays fenced
across flowtable GC until userspace reconciles it. This extends the existing
B19 quarantine in the downstream flowtable patch.

### 3.4 Ruleset-reload revocation

Each covered port has a coverage epoch. A Suricata ruleset reload, a class
policy change or an inspector restart bumps the epoch through genl. Records
admitted under an older epoch are listed as stale. They are either retained,
and reported as uninspected remainder, or withdrawn through §3.3, according
to the plan D7 policy. Admission of new hardware records under the old epoch
stops at once.

### 3.5 Counters for the coverage ledger (INV-8)

Per port and direction, `fdo.ko` reports bytes and packets forwarded by
hardware records admitted under inspection, and bytes and packets forwarded
by stale-epoch records. It also reports counts per fallback reason. These are
the hardware-shunted rows of the plan §7.10 ledger.

## 4. Dependencies

The master-plan roadmap diagram has no edge into X12. Plan gates order the
work:

- R0 (contract ratified) and R1 (E1 capture baseline, E6/E7 capacity
  pre-screen) come before any Track 2 code.
- R2 identity and hook audit, R3 approval and barrier.
- R4 failure and withdrawal is the gate for §3.3 and §3.4 above.

## 5. Silicon facts used

X12 changes no silicon programming. Hardware records are the existing routed,
NAT, VLAN and PPPoE records.

| Fact | Source |
|---|---|
| A live FE hit never reaches netfilter hooks, so forward-hook drops cannot stop hardware-forwarded packets | plan §7.7 (upstream behaviour); [`fdo-rewrite-spec.md`](fdo-rewrite-spec.md) |
| Record delete is confirmed by FE SYNC (`FMFP_EXTC`) and bucket-head restore | [`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md) §5.4, §10.4 |
| Per-flow hardware counters at record `+256` (packets) and `+264` (bytes) | [`fman-muram-timestamp-contract.md`](fman-muram-timestamp-contract.md); reference §10 |

## 6. Default-off, safety and fail-closed behaviour

- Off by default. A port without inspection coverage behaves as today. With
  no Suricata configuration, Track 0's commit guard still applies.
- Fail closed toward software and toward not admitting: any unknown state
  bit, any epoch mismatch, or a missing conntrack extension means no
  hardware record.
- Fail closed toward quarantine on withdrawal: an uncertain delete is
  `unresolved`, never silently `absent`.
- The plan's `strict` failure profile is the default. `available` is offered
  only after plan R3 proves the barrier.

## 7. Test plan

Host first:

1. Host pytest for the ruleset generator: every covered interface gets the
   reserved-bit clear, and commit rejects rules that write reserved bits.
   Extend `bin/test-g7-track0-guard.py` or add a sibling test.
2. KUnit or host harness for the `fdo.ko` admission predicate: a table over
   approved, tainted, epoch and generation. Only the all-good row publishes.
3. Withdrawal state machine unit test: injected delete failure leads to
   `unresolved`, which survives GC and needs explicit reconcile.

Cold-board proof, after A5, on eth3/eth4, with the inspector on the board:

1. Plan E1: capture versus wire counts on no acceleration, software flowtable
   and software plus hardware, both directions.
2. Approved flow: an owned class rule approves a TLS flow after the
   handshake. The record appears, and the hardware-shunted counters rise.
3. Unapproved and tainted flows: no record; the fallback reasons count.
4. Reload: an epoch bump. New flows are fenced under the old epoch, and
   stale records are listed and withdrawn per policy with `absent` per
   direction.
5. Block under load: per-direction `absent` acknowledgement. Bytes forwarded
   after the request stay within the plan R4 budget.

## 8. Open questions

1. Is a conntrack label or `ct mark` the approval carrier? This depends on the
   Suricata NFQUEUE verdict API's ability to set labels (plan §7.2).
2. Should the optional kernel choke point (plan §7.5 layer 2) live in the
   nftables flow-add path or only in `fdo.ko`? Putting it only in `fdo.ko`
   does not cover the software flowtable.
3. How is the coverage epoch persisted across `fdo.ko` reload, given that
   plan D10 says approval does not survive?
