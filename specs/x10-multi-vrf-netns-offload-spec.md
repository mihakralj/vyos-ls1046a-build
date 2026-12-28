# T-FR-X10: Multi-VRF and netns-aware hardware flow offload

## 1. Purpose and scope

FDO hardware offload is limited today to interfaces in the initial network
namespace that are neither a VRF master nor enslaved to one. VyOS
deployments use VRFs for management separation, multi-tenant WAN and
customer isolation. Those flows stay in software. X10 extends offload to
VRF-enslaved interfaces, and later to non-initial network namespaces. Each
VRF's FIB, neighbour and flowtable revocation stays isolated, so an event in
one VRF never tears down, or wrongly keeps, a hardware flow in another.

In scope:

- VRF (l3mdev) slaves in `init_net`, which is phase 1;
- per-netns flowtables and `fdo.ko` notifier scoping, which is phase 2;
- conntrack zones that map one-to-one to a VRF.

Out of scope: overlapping address spaces across VRFs that share one ehash key
without a discriminator. That case is fenced until open question 1 is
resolved.

## 2. Current state in this repository

- `kernel/fdo/oot-modules/fdo/fdo_flow_offload.c`
  `fdo_flow_ingress_eligible_rcu()` rejects devices whose `dev_net()` is not
  `init_net`, and devices for which `netif_is_l3_master()` or
  `netif_is_l3_slave()` is true. The caller falls back with
  `FDO_FALLBACK_POLICY_FENCED` and the "VRF or receive handler" reason.
  Non-default conntrack zones are fenced on the same path.
- `kernel/fdo/oot-modules/fdo/fdo_genl.c` registers the family with
  `.netnsok = false`, so the control surface exists only in `init_net`.
- `kernel/fdo/oot-modules/fdo/fdo_neigh.c` and the FIB and netdev notifiers
  filter on `init_net`.
- Flowtable revocation relies on patch 155 (dst check in GC and in
  `nf_flow_table_cleanup()`) and patch 175 (IPv4 route revalidation). Both
  are under `kernel/common/patches/fixes/`. qdrant records that patch 175
  still re-learns flows on VRF route flushes. That limit is known and
  accepted for the default VRF only.
- The ehash flow key ([`fman-keygen-flow-key-spec.md`](fman-keygen-flow-key-spec.md),
  [`fdo-ipv6-dual-lane-key-design.md`](fdo-ipv6-dual-lane-key-design.md))
  contains the ingress port, the 5-tuple, and VLAN TCI and PPPoE SID
  discriminators. It has no VRF or table ID.

## 3. Design

```mermaid
flowchart LR
    subgraph VRF_A[VRF blue]
      A1[eth3.100] --> FTA[flowtable blue]
    end
    subgraph VRF_B[VRF red]
      B1[eth3.200] --> FTB[flowtable red]
    end
    FTA --> FDO[fdo.ko<br/>per-flow vrf_id]
    FTB --> FDO
    FDO --> REC[ehash record<br/>key: port + TCI + 5-tuple]
    FIBA[FIB/neigh events blue] -->|revoke blue only| FDO
    FIBB[FIB/neigh events red] -->|revoke red only| FDO
```

Phase 1, VRF slaves in `init_net`:

1. **Admission.** Admit a flow whose ingress and egress devices are l3mdev
   slaves when the ehash key alone distinguishes the VRF. That holds when
   every VRF ingress is a distinct physical port, or a distinct VLAN TCI on
   a shared port. `fdo.ko` builds an index from (port, TCI) to VRF at engage
   time. If two VRFs share an index, the flow stays fenced with a new
   fallback reason, `vrf_key_ambiguous`.
2. **Ownership.** Each `fdo` flow records its l3mdev master ifindex and its
   FIB table ID.
3. **Revocation.** FIB, neighbour and netdev notifier callbacks resolve the
   event's table or master and revoke only flows with that owner. A VRF
   master going down revokes all flows of that VRF. Revocation uses the same
   per-direction delete and fence as non-VRF flows.
4. **Route revalidation.** Extend patch 175 revalidation to look up the
   route in the flow's VRF table (`flowi4_l3mdev` set from the stored
   master), not in main. If that cannot be done safely, keep VRF flows on
   plain dst-check behaviour and accept re-learn churn.
5. **Conntrack zones.** Admit a non-default zone only when it maps one-to-one
   to the VRF, as VyOS VRF zone binding does. Keep all other zones fenced.

Phase 2, non-initial namespaces:

1. Use the netns-scoped `nf_flow_table_cleanup()` and flowtable APIs from
   Linux 7.4 (see Dependencies).
2. Register `fdo` per-netns state with `pernet_operations`. Set
   `.netnsok = true` only after every genl op checks ownership of the target
   port against the caller's netns.
3. A physical port belongs to exactly one netns at a time. Moving it with
   `ip link set netns` disengages the port first.

## 4. Dependencies

- The Linux 7.4 netns-scoped flowtable cleanup comes first, as the roadmap
  diagram in [`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md)
  §3.2 shows. Its exact upstream form, a netns-scoped
  `nf_flow_table_cleanup()`, is **unverified**. Check it against the 7.4
  tree on the `trixie` channel before phase 2 starts. Phase 1 may run on
  6.18 because it stays in `init_net`.
- Patch 175 IPv4 route revalidation (`kernel/common/patches/fixes/`).

## 5. Silicon facts used

X10 changes no silicon programming. The ehash key, record and KeyGen schemes
stay the same.

| Fact | Source |
|---|---|
| KeyGen generic extracts: 8 (GEC0-7); max key 56 B | [`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md) §11 |
| The 50 B routed key carries VLAN TCI (`gec[6]`) and PPPoE SID (`gec[7]`), so per-VLAN isolation in the key is silicon-proven (F-259) | qdrant (F-259) |
| CC key sizes are fixed to 1, 2, 4, 8, 16, 24, 32, 40, 48 or 56 B; adding a VRF byte would change the key class | reference §11; `AGENTS.md` (F-150) |

## 6. Default-off, safety and fail-closed behaviour

- Off by default. The `fdo.ko` parameter `vrf_offload=0` keeps today's fence.
  The VyOS CLI exposes it only after the board proof.
- Ambiguity fails closed: two VRFs on the same (port, TCI), an unknown zone,
  or an l3mdev without a resolvable table all keep the flow in software and
  count a fallback reason.
- Revocation fails closed: if the owner of an event cannot be resolved,
  revoke all VRF flows on the affected ports.
- Never use eth0 in the board proof. qdrant records that VRF cycling can leak
  routes to eth0; the harness installs `unreachable` metric-4000 routes.

## 7. Test plan

Host first:

1. Host pytest (`tests/`) for the (port, TCI) to VRF index: ambiguity
   detection, add and remove, and port move.
2. KUnit or host harness for the revocation filter: a synthetic FIB event in
   table X revokes only flows owned by table X.
3. Extend `bin/test-nf-flow-revocation.py` with a VRF case that fails
   without the VRF-aware revalidation.

Cold-board proof, after A5, on eth3/eth4 only:

1. Cold boot. Create VRF blue on `eth3.100` and `eth4.100` and VRF red on
   `eth3.200` and `eth4.200`. Show HW_OFFLOAD flows in each with
   `conntrack -L` and `fdo` dump-flows hit counters.
2. Delete a route in blue. Show that blue flows revoke and red flows keep
   their records and counters.
3. Bring the VRF red master down and up. Show that only red revokes.
4. Configure overlapping address spaces on a shared (port, TCI). Show the
   `vrf_key_ambiguous` fallback.

## 8. Open questions

1. When two VRFs share one (port, TCI), is a VRF discriminator in the ehash
   key worth a key-size class change? An example is a per-port 1-byte GEC
   from a soft-parser-written field. That would be an ask-first silicon
   change.
2. Does Linux 7.4 also scope flowtable GC per netns, or only cleanup?
3. Should VRF leaking (a route into another VRF table) ever be offloaded?
