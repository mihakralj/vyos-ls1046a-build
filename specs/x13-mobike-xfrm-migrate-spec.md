# T-FR-X13: Zero-drop roaming IPsec hardware offload (XFRM migrate)

## 1. Purpose and scope

IKEv2 MOBIKE (RFC 4555) moves an established IPsec SA to new outer
addresses when a peer roams or a WAN fails over. Today an FDO-offloaded SA
cannot follow a migrate in hardware. Without X13, the SA is either torn down
and renegotiated, which drops traffic, or migrated in software only. X13
makes the hardware SA follow the migrated `xfrm_state` without a teardown,
without sequence-number reuse, and without a cleartext or replay gap.

In scope:

- `XFRM_MSG_MIGRATE_STATE` (single-SA migrate) on Linux 7.x with
  strongSwan 6.x;
- the legacy `XFRM_MSG_MIGRATE` path where it passes `XFRMA_OFFLOAD_DEV`;
- ESP tunnel mode, IPv4 and IPv6 outer;
- NAT-T `UDP_ENCAP_ESPINUDP` add, remove and port change.

Out of scope: transport mode and AH, which FDO does not offload at all.

## 2. Current state in this repository

- `kernel/fdo/oot-modules/fdo/fdo_xfrm.c` implements XFRM packet offload for
  ESP tunnel mode, with NAT-T `UDP_ENCAP_ESPINUDP`. Its `xfrmdev_ops` are
  `xdo_dev_state_add`, `_delete`, `_update_stats`, `_advance_esn` (empty),
  `xdo_dev_policy_add`, `xdo_dev_packet_output` and `xdo_dev_packet_input`.
  It has no migrate-specific handling.
- The SEC owns sequence numbers and the replay window (file header comment).
  `fdo_xfrm_state_update_stats()` reads the SEC counter with
  `caam_esp_sa_seq()` and raises `x->replay.oseq` or `x->replay_esn` to it,
  so XFRM's copy lags the hardware between calls.
- The inbound WAN G4 ESP record key (`fdo_xfrm_build_g4_esp_key()`) contains
  the SPI and the outer source and destination addresses. A migrate that
  changes an outer address therefore changes the silicon key. A migrate that
  keeps the addresses (for example, an encap port change only) collides with
  the live record. The add path refuses that duplicate with `-EEXIST`
  (F-219).
- Kernel config enables `CONFIG_XFRM_MIGRATE=y` and `CONFIG_NET_KEY_MIGRATE=y`
  (`kernel/common/vyos-base/10-networking.config`).
- On 6.18, `xfrm_state_migrate()` (`net/xfrm/xfrm_state.c`) clones the state.
  The clone copies `replay`, `preplay`, `replay_esn` and `curlft`. When the
  request carries offload (`xuo`), it calls `xfrm_dev_state_add()` on the
  clone *before* the old state is deleted. If the device add fails, the whole
  migrate fails.
- `XFRM_MSG_MIGRATE_STATE` is absent from the 6.18 uapi. It is documented
  upstream from v7.2 ("XFRM SA Migrate State", kernel.org networking docs).
  Per that document, hardware offload is inherited by default and
  `XFRM_MIGRATE_STATE_CLEAR_OFFLOAD` suppresses it. The kernel atomically
  copies the sequence number and replay window and deletes the old SA. The
  IKE daemon is expected to install a block policy for the migration window,
  to prevent cleartext leaks and AES-GCM IV reuse.

## 3. Design

```mermaid
sequenceDiagram
    participant IKE as strongSwan (MOBIKE)
    participant X as XFRM core
    participant F as fdo_xfrm
    participant S as SEC / FMan
    IKE->>X: block policy for SA selector
    IKE->>X: XFRM_MSG_MIGRATE_STATE (new addrs, encap)
    X->>F: xdo_dev_state_add(clone, migrate hint)
    F->>S: quiesce old SA outbound steer (hold or punt)
    F->>S: read final SEC seq of old SA
    F->>F: seed clone last_seq = max(xfrm seq, SEC seq)
    F->>S: program new SA descriptor + new G4 ESP key
    X->>F: xdo_dev_state_delete(old)
    F->>S: remove old G4 ESP record, free old descriptor
    IKE->>X: remove block policy
```

1. **Recognise a migrate.** In `xdo_dev_state_add()`, detect that the new
   state is a migrate clone of an offloaded state. Look for an existing
   `fdo_xfrm_sa` with the same SPI, protocol and direction whose
   `xfrm_state` is still live and not yet deleted. Record the link as
   `sa->migrate_from`.
2. **Sequence continuity, outbound.** Before the clone's SEC descriptor is
   built, stop new frames from reaching the old SA's SEC queue. The outbound
   steering record goes to punt, and the IKE block policy covers the
   software path. Then wait for the SEC queue to drain, read the old SA's
   final counter with `caam_esp_sa_seq()`, and seed the new descriptor from
   the larger of that value and the clone's copied counter. Never reuse a
   sequence number under the same key: with AES-GCM, a repeated sequence
   number repeats the IV. If the drain does not complete within a bound,
   refuse the hardware add. XFRM then fails the migrate (6.18) or, with
   `CLEAR_OFFLOAD`, the daemon retries in software.
3. **Replay continuity, inbound.** Seed the new SA's replay window from the
   old SA's SEC state, read the same way, and not only from the clone's
   software copy.
4. **Same-key migrate.** If the new G4 ESP key equals the old one (the
   addresses are unchanged), update the record in place instead of
   adding a second one. That avoids the F-219 `-EEXIST` and a gap.
5. **Old SA delete.** `xdo_dev_state_delete()` on the old state removes its
   record and descriptor only if `migrate_from` did not take them over.
6. **Flows.** Offloaded inner flows that steer to the SA are re-pointed to the
   new SA's SEC queue under the existing cookie generation gate. A flow that
   cannot be re-pointed is withdrawn to software.

## 4. Dependencies

- Linux 7.4 on the `trixie` channel comes first, as the roadmap diagram in
  [`../plans/FDO-MASTER-PLAN.md`](../plans/FDO-MASTER-PLAN.md) §3.2 shows.
  `XFRM_MSG_MIGRATE_STATE` needs Linux 7.2 or later. On `rolling` (6.18),
  only legacy `XFRM_MSG_MIGRATE` exists, and X13 is limited to it.
- strongSwan 6.x with MOBIKE using `XFRM_MSG_MIGRATE_STATE`. The strongSwan
  release that does so is **unverified**.
- The existing W1 inline IPsec stack (`fdo_xfrm.c`, CAAM `caam_esp_sa_seq()`).

## 5. Silicon facts used

| Fact | Source |
|---|---|
| G4 ESP dispatch on HXS 12 with `$nia = 0x480300 \| scheme_id` (F-323) | qdrant (F-323 cold-boot PASS); `fman_pcd.c` |
| Inbound G4 ESP key layout: SPI, IPv4 `0x45` marker, outer saddr and daddr, protocol, EtherType | `fdo_xfrm_build_g4_esp_key()` |
| `0x06` `PREEMPTIVE_CHECKS_ON_IPSEC_PKT` op is 136 B with `FMAN_EHASH_NATT_MAX_SPI` = 16 SPI slots; a NAT-T port change rewrites this array | `fman_pcd.c` `struct fman_ehash_ipsec_preempt_op` `BUILD_BUG_ON`; vendor `fm_ehash.h` |
| Record delete completes on FE SYNC; bucket head restore is the proof | [`../arch/fman-microcode-210-programming-reference.md`](../arch/fman-microcode-210-programming-reference.md) §5.4, §10.4 |
| SEC sequence counter is readable while the SA is live | `caam_esp_sa_seq()` use in `fdo_xfrm.c`; atomicity against in-flight SEC jobs **unverified** |

## 6. Default-off, safety and fail-closed behaviour

- Off by default. The `fdo.ko` parameter `ipsec_migrate=0` refuses the
  hardware add of a migrate clone with `-EOPNOTSUPP`. On 7.2 and later, the
  IKE daemon then retries with `XFRM_MIGRATE_STATE_CLEAR_OFFLOAD`, or
  renegotiates, which is today's behaviour.
- Any doubt about sequence continuity refuses the hardware add. A failed
  migrate is recoverable by rekey. A reused IV is not.
- Inbound: if the old SA's replay state cannot be read, the new SA starts in
  software (no offload) rather than with an empty window.
- The IKE block policy is required during migrate. X13 does not replace it.

## 7. Test plan

Host first:

1. Host or KUnit harness for migrate detection and the seeding rule: the
   new counter is at least the old SEC counter and the clone counter, for
   ESN and non-ESN, both directions.
2. Same-key path: a migrate with unchanged addresses updates in place and
   never returns `-EEXIST`.
3. Fault injection with the existing `fault_sa_alloc_nth` and
   `fault_fq_alloc_nth` params: a failed new-SA allocation leaves the old SA
   fully intact.

Cold-board proof, after A5, trixie image, eth3 or eth4 as WAN (never eth0):

1. Cold boot. Bring up an AES-GCM tunnel to a strongSwan peer with MOBIKE.
   Run a steady UDP stream through it with sequence-numbered payloads.
2. Change the board's WAN address, or fail over between eth3 and eth4.
   Show that the migrate completes, the SA stays offloaded (`ip xfrm state`
   offload flag, FDO SA dump), there are zero duplicate ESP sequence
   numbers in a peer capture, and loss is bounded by the drain window.
3. Change only the NAT-T port: the same-key path updates in place.
4. Repeat on the 6.18 `rolling` image with legacy `XFRM_MSG_MIGRATE`.

## 8. Open questions

1. Does the 7.4 `xfrm_state_migrate` path pass a migrate hint to
   `xdo_dev_state_add()`, or must the driver infer it from SPI and
   direction?
2. Does the 7.x core call `xdo_dev_state_update_stats()` on the old SA before
   copying the sequence number? If so, step 2's readback overlaps it, but
   the drain is still required.
3. Can the CAAM shared descriptor be updated in place with new outer header
   template and encap, avoiding a second descriptor and the drain?
