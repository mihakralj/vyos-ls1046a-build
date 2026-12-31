# FDO (formerly ASK2) IPsec ESP hardware offload — CAAM crypto acceleration through the T-M6-4 fast path

**Updated 2026-12-10 · dpaa1 · T-M6-4 / T-M6-IP1 / T-M6-IP2 · Tier 1 substrate VERIFIED on the running image; tunnel gate passed; fast path NOT STARTED. Section 2b compares the possible designs, 2c holds the measurements and the choice (variant C), 2d the other services that could use CAAM.** `fdo_xfrm.c`, `fdo_caam.c`, and `fdo_op.c` are lifecycle stubs, not ESP offload. This document owns the IPsec runbook; task priority and acceptance belong to `FDO-MASTER-PLAN.md` §4.6.4. The 2026-09-06 inventory claimed CAAM was not built; that was wrong (see §1). QI-share and `fdo.ko` still need re-verification before Tier 2 work; the O/H-port test status is corrected below.

The original draft is preserved in `archive/ASK2-IPSEC-OFFLOAD-PLAN-2026-10-15.md` (ASK2 in this historical record = FDO). Its CC-leaf classification, transport-mode parity requirement and per-feature CLI proposal are superseded. Full vendor parity requires the Tier 2 fast path, not just CAAM crypto use.

## 0. The scope fork (read this before anything else)

"IPsec hardware offload" is two different projects that share silicon but not much code:

- **Tier 1 — crypto acceleration.** strongSwan/XFRM keeps running its existing in-kernel software datapath; only the AES/SHA/GCM math moves to CAAM via the Linux Crypto API. No FMan, no `fdo.ko`, no CC-tree. Config + verification work only.
- **Tier 2 — full fast path (T-M6-4).** Class-specific ESP ehash records hand frames through the owned O/H/CAAM path to the resolved egress TX FQ, with XFRM ingestion in `fdo.ko`. Multi-table dispatch is required before ESP coexists with routed/L2 classes on one port. No CC-tree ESP leaf or retired VLAN topology is an assumed prerequisite. Advertise `NETIF_F_HW_ESP` only after all gates pass.

Tier 1 verifies crypto acceleration independently and establishes a measured baseline. It does not close vendor ESP fast-path parity. Tier 2 remains required for that objective; the measurement gate determines engineering priorities, not whether to call Tier 1 full parity. No completion-time estimate is established.

## 1. Substrate audit before implementation

The CAAM build and boot-time items were re-verified on 2026-10-16 against
the running image on `device-a` (`6.18.55-vyos`). The QI-share and `fdo.ko`
items are still the dated 2026-09-06 inventory; re-verify them against the
applied stack before selecting Tier 2 work.

- **Silicon capability** — LS1046A SEC/CAAM implements a full IPsec ESP PROTOCOL OPERATION with per-SA PDB (SPI, seq/ESN, IV/salt, anti-replay scorecard), DES/3DES-CBC/AES-CBC/AES-CTR/AES-CCM/AES-GCM, HMAC via MDHA split-key, NAT-T (RFC 3948), and DPOVRD per-frame override — see `arch/sec-caam.md` §3 and the LS1046A SEC Reference Manual.
- **Kernel config (corrected 2026-10-16)** — the earlier "CAAM is absent" finding only looked at the config fragments. `bin/ci-setup-kernel.sh` (~lines 918–930) forces `CRYPTO_DEV_FSL_CAAM`, `_COMMON`, `_JR`, `_CRYPTO_API_DESC` and `_AHASH_API_DESC` to `=y` after the fragments are merged. Until 2026-10-16 it also set `CRYPTO_DEV_FSL_CAAM_QI`, which does not exist in 6.18 and was silently ignored; QI is built through `CRYPTO_DEV_FSL_CAAM_CRYPTO_API_QI`, which defaulted to `y` because `CRYPTO_API` and `FSL_DPAA` are set. Tier 2 depends on QI (patch 0134 lives in `qi.c`), so the bogus line was replaced by explicit `CRYPTO_API=y` and `CRYPTO_API_QI=y` pins (no change to the resolved config); `kernel/common/vyos-base/40-crypto.config` itself still has no CAAM lines. The running image's resolved config has the whole stack built in: `CAAM`, `JR`, `CRYPTO_API`, `CRYPTO_API_QI`, `AHASH_API`, `PKC_API`, `RNG_API`, `PRNG_API` all `=y`, `RINGSIZE=9`, `DEBUG`/`INTC`/`RNG_TEST` off. `INET_ESP`, `INET6_ESP` and their `_OFFLOAD` variants are `=m`; `XFRM_OFFLOAD=y`. CAAM is not a Tier 1 blocker.
- **QI descriptor sharing** — `kernel/common/patches/board/0134-caam-qi-share.patch` adds `caam_qi_ext_consumer_register()`/`_release()` so an external FMan consumer can redirect a `caam_drv_ctx`'s response FQ to a caller-supplied sink FQID instead of the per-CPU crypto-API callback. Written for Tier 2; **never exercised against real traffic** in this tree.
- **O/H-port substrate: forwards frames since 2026-12-10, once its second enable bit is set.** Patches `0175` and `0189`–`0191` hold the port setup, the CC and KeyGen additions and the inject/capture test. Every earlier test (September 2026, `device-a`) captured nothing because `fman_port_oh_enable()` sets only `FMBM_OCFG[EN]`. The port dequeues only with `FMQM_PnC[EN]` set as well, as `fman_port_enable()` does for transmit ports. The frame never left the input queue; the dump printed the big-endian frame count without conversion, so one waiting frame read as zero. The CC and KeyGen tests of that time had the same fault and say nothing about CC or KeyGen. Results in §2e.
- **`fdo.ko` scaffolding** — `FDO_CAP_ESP_OFFLOAD` (`include/uapi/linux/fdo/fdo.h:226`) and `FDO_ACT_TO_CAAM`/`FDO_ACT_TO_OP` (`include/fdo_internal.h`) are reserved bits. `fdo_hw.c` (~line 1461) hard-rejects both action flags unconditionally today — the reservation is real, the wiring is not. `fdo_caam_init/exit` and `fdo_op_init/exit` are lifecycle-only stubs (`fdo_caam.c`, `fdo_op.c`). The XFRM hooks in `fdo_xfrm.c` are real (§3a step 6).
- **Reusable HM infra** — the HMTD/HMCT header-manipulation engine and NADEN CC-leaf chaining built for VLAN (`plans/archive/ASK2-VLAN-REARCH.md` §2/§4; ASK2 in this historical record = FDO) are silicon-validated and explicitly flagged there as reusable for "IPsec ESP encap" (`plans/OFFLOAD-CAPABILITY-PLAN.md` §1.7). Tier 2 does not need to invent this piece.
- **Binding rules** (`plans/FDO-MASTER-PLAN.md` §2/§4.6.4): XFRM `xfrmdev_ops` is the sole SA authority; never infer SAs from conntrack or add a shadow daemon. In the SEC protocol path (Tier 2) start with AES-GCM and a 16-byte ICV (§3a step 8); AES-CBC-SHA256 follows. Advertise `NETIF_F_HW_ESP` last. Never expose keys in diagnostics or persist them outside XFRM.

**Historical O/H injector limitation (source audit, 2026-11-03).** The injector in `0175-fman-port-oh-reenqueue-infra.patch` creates a zero-filled 64-byte buffer with an Ethernet header declaring IPv4, but leaves the IP version and IHL at zero; it is not a valid IPv4 packet. Its FD has `bpid=0xff`, offset zero and cleared command fields, and the buffer is mapped `DMA_TO_DEVICE`. The helper deliberately leaves the allocation and mapping outstanding, while its capture callback only logs and consumes the FD. Its input-FQ teardown also calls `qman_destroy_fq()` without first quiescing the scheduled object and ignores `qman_release_fqid()`'s return; the success log alone does not establish clean teardown. None of this caused the missing frames (§2e). Do not reuse this diagnostic as a production or repeated-load path; a new experiment needs a validated packet and explicit DMA, headroom, completion and queue ownership.

The installed `.70` vendor NXP ASK detour and its input-FQ context were compared read-only with the FDO diagnostic on 2026-11-03; see `plans/FDO-WIREGUARD-FASTPATH-PLAN.md` P4. Plain delivery to the port's default queue does not need that context (§2e).

## 2. Tier 1 — CAAM crypto acceleration (software XFRM, hardware math)

No FMan/FDO changes. Steps 1–3 were completed on 2026-10-16 (no build change was needed). Steps 4–5 were run on 2026-10-17; reboot-clean passed 2026-10-21 (`device-a`, image 0729: CAAM priorities and 167 self-tests identical after a cold boot, no xfrm leftovers, a re-established tunnel moved the CAAM counters again).

1. **Kernel config — DONE (already present).** See §1. If the config is ever moved from `ci-setup-kernel.sh` into a fragment, keep `CRYPTO_API_QI`: it is built today and Tier 2 needs it.
2. **Boot-time correctness gate — verified 2026-10-16 on `device-a`, except QoS** (`arch/sec-caam.md` §4; these are silent-corruption footguns, not soft warnings):
   - Every CAAM entry in `/proc/crypto` that `caam-check` inspects reports `selftest : passed`. `rng_current = rng-caam`, and `/dev/hwrng` returns data.
   - `SCFG_SNPCNFGCR` (`0x015701A4`) = `0xc0f3e0c0`: `SECRDSNP` and `SECWRSNP` (bits 31/30) are set by firmware.
   - CAAM `MCFGR` (`0x01700004`) = `0x40012305`: ARCACHE = 2, AWCACHE = 3 (cacheable). Re-read both registers after any U-Boot/RCW change.
   - Open: `SCFG_QOS1` = `0x02800000`, `SCFG_QOS2` = `0x03800000`. The SEC master's field has not been decoded against the reference manual. This affects performance, not correctness; decode it before the throughput comparison in step 5.
   - The RNG4 instantiation dmesg line was no longer in the ring buffer on a long-running boot. Capture it on the next cold boot.
3. **Registration and priority — verified 2026-10-16.** The kernel uses the highest-priority implementation, and charon cannot choose per SA. On the running image the Job Ring driver wins every common ESP transform. Each is shown below as JR, then QI, then software:

   | Transform | Job Ring (wins) | QI | Software |
   |---|---|---|---|
   | `authenc(hmac(sha256),cbc(aes))` | `-caam` 3000 | `-caam-qi` 2000 | — |
   | `authenc(hmac(sha1),cbc(aes))` | `-caam` 3000 | `-caam-qi` 2000 | — |
   | `rfc4106(gcm(aes))` | `-caam` 3000 | `-caam-qi` 2000 | `-ce` 300 |
   | `gcm(aes)` | `-caam` 3000 | `-caam-qi` 2000 | `-ce` 300 |
   | `cbc(aes)` | `-caam` 3000 | `-caam-qi` 2000 | `-ce` 300 |
   | `hmac(sha256)` | `-caam` 3000 | — | `-lib` 300 |

   `caam-check` section 5b now prints this table and fails if any CAAM entry's self-test result is anything other than `passed` (or `unknown`). Note that GCM is CAAM-accelerated in Tier 1. The A24a GCM refusal in step 8 applies only to the Tier 2 FMan-driven protocol descriptor path.
4. **Confirm strongSwan uses it.** VyOS's existing `charon` + `kernel-netlink` + in-kernel `esp4`/`esp6` stack needs no VyOS-side change, because it already goes through the kernel Crypto API. Bring up a tunnel against a lab peer (dell1/dell2) with `aes256-sha256` and separately `aes256gcm16`.
5. **Gate.**
   - Tunnel up, and the `ip -s xfrm state` byte counters climb.
   - The CAAM controller debugfs counters (`caam-check` prints them as root) move with traffic. On 2026-10-16 the idle board showed `rq_dequeued 250` and zero for the encrypt/decrypt byte counters. JR-driven ESP moves all of them, including `ob_*`/`ib_*` (verified 2026-10-17, see the result below).
   - Measure CPU load and throughput against a software-only baseline: the same tunnel and traffic with CAAM excluded. Exclude it by blacklisting the `-caam` drivers through `crypto_user`/`cryptomgr`, or by booting a kernel with CAAM disabled. Do not use a build that drops QI.
   - Rekey and reboot clean.

   **Result, 2026-10-17 (`device-a`, kernel 6.18-vyos, FDO dataplane idle on eth4):** steps 4–5 passed except reboot-clean.
   - Setup: VyOS ships strongSwan 6.0.7 (`/usr/sbin/swanctl`; it is not on the `vyos` user's PATH). dell2 `.113` received strongSwan 6.1.0 (`strongswan-swanctl charon-systemd libstrongswan-standard-plugins`). The service is now disabled there, but the package is still installed. The runtime-only IKEv2 PSK tunnel ran `10.99.2.185/32[tcp/5299]` ↔ `10.99.2.113/32[tcp]` with IKE `aes256-sha256-modp2048`, `rekey_time=0`, initiated from dell2. No VyOS config was changed. Traffic was iperf3 from dell2, 4 streams × 20 s: fwd means dell2→DUT (the DUT decrypts) and rev (`-R`) means the DUT encrypts.
   - Counter proof: the CAAM debugfs `rq_dequeued`, `ob_rq_encrypted`/`ib_rq_decrypted` and `ob_bytes_encrypted`/`ib_bytes_decrypted` counters all move in lockstep with `ip -s xfrm state`. For example, CBC rev showed XFRM out 1.77 GB against an `ob_bytes_encrypted` delta of 1.75 GB. JR interrupts `1720000.jr`/`1730000.jr` rose by about 1M per run. The concern that the `ob_*`/`ib_*` counters stay at 0 outside protocol-descriptor mode is therefore wrong; JR ESP increments them, so they can be used as gates.
   - Software baseline method: load `crypto_user`. Use `CRYPTO_MSG_UPDATEALG` to drop `echainiv-authenc-hmac-sha256-cbc-aes-caam` and `rfc4106-gcm-aes-caam` to 100 and their `-caam-qi` variants to 90. Then instantiate `echainiv(authenc(hmac-sha256-lib,cbc-aes-ce))` (priority 3300) and `seqiv(rfc4106-gcm-aes-ce)` through an AF_ALG bind. The explicit instantiation is required because the demoted CAAM entry still matches by name, so the template is never built. Every CAAM counter stayed flat (±1) across both software runs. To restore: delete the three software instances (`CRYPTO_MSG_DELALG`, refcnt 1) and set the priorities back to 3000/2000. UPDATEALG had removed the dependent `seqiv(rfc4106-gcm-aes-caam)` instance, so re-instantiate it. Finally, diff the `/proc/crypto` driver/priority list against a pre-test snapshot; the result was identical. Any leftover software instance would silently beat CAAM until reboot.

   | Suite | Engine | fwd Gbit/s (retx, DUT busy) | rev Gbit/s (retx, DUT busy) |
   |---|---|---|---|
   | AES-CBC-256 / HMAC-SHA2-256 | CAAM JR | 0.436 (32, 49.8%) | 0.614 (3, 51.9%) |
   | AES-CBC-256 / HMAC-SHA2-256 | software (CE) | 0.515 (2374, 33.2%) | 0.330 (107, 32.8%) |
   | AES-GCM-16-256 | CAAM JR | 0.380 (19, 55.4%) | 0.599 (2, 51.3%) |
   | AES-GCM-16-256 | software (CE) | 0.575 (5873, 34.5%) | 0.429 (255, 35.7%) |
   | AES-GCM-16-256 (after restore, with rekey) | CAAM JR | 0.372 (0, 57.3%) | 0.606 (2, 50.3%) |

   - Interpretation: these runs are host-terminated, so they include the DUT TCP stack and iperf3 and are not a gateway-forwarding measurement. "DUT busy" is aggregate across four cores. JR CAAM gives 1.4–1.9× on encrypt but is slower than ARMv8-CE software on decrypt, and costs more CPU in both directions (about 1M JR completion IRQs per run). The per-request Job Ring round trip dominates at MTU-sized packets. Tier 1 is therefore a correctness and offload-plumbing proof, not a performance win, and the Tier 2 (FMan→SEC, no per-packet CPU) case stands.
   - Rekey: `swanctl --rekey --child t1gcm` 8 s into a CAAM GCM run completed with 0 retransmits for that run. The new CHILD_SA was installed and stayed on CAAM.
   - Not done: a gateway-forwarding (routed, not host-terminated) measurement, IPv6, and the SEC QoS decode from step 2.

**Measurement point after Tier 1:** publish crypto-use proof, throughput and CPU against software on the same rig. This can be an independent delivery, but the full-parity objective remains open until Tier 2 passes.

## 2b. Which fast path to build (T-OA-C2)

**Choice: variant C, FMan → SEC → FMan, from the measurements in 2c.** Before those, the published figures did not agree:

```text
                                                        Gbit/s  What limits the figure
NXP slide for the LS1046A, "Crypto"                      8      not stated (no cipher, packet size or setup given)
Vendor NXP ASK, FMan -> SEC -> FMan, TCP, one SA             2.2-2.7  the test hosts' software ESP, per the vendor's own documents
Vendor NXP ASK, ~10 Gbit/s offered to one SA                 ~2.4   SEC or its queue setup, for ONE SA
OpenWrt NXP ASK rows in our CSV, 1 / 4 tunnels               2.49 / 2.47  unknown: no record of the peers used
VyOS today, CAAM job rings, GCM, 1 tunnel up / down      1.61 / 1.03  CPU and job-ring round trip
VyOS today, the same, 4 tunnels up / down                2.44 / 1.23  the same
One A72 core, AES-128-GCM / AES-256-GCM                  4.40 / 3.85  crypto only, no packet handling
One A72 core, ChaCha20-Poly1305                          1.97   crypto only
VyOS WireGuard fast path (ChaCha20), 1 tunnel up / down  4.70 / 4.75  CPU
```

Sources: NXP AMF-NET-T2645 (Tech Days); vendor `docs/testing.md` ("Its ceiling is that host's software ESP rather than the DUT"), `docs/flowtable/ipsec.md` and `ipsec-sa-provenance.md`; `benchmarks/mono-gateway-performance.csv`. The per-core lines are `openssl speed`, 1408-byte blocks, one process at nice 19 on device B while other tests ran, so they are lower bounds.

**2.5 Gbit/s is not SEC's limit.** At most it is the limit of one SA. The vendor's descriptors use `SERIAL` sharing, which lets only one of SEC's three descriptor engines (DECOs) work on an SA at a time, so several SAs together can reach about three times the rate of one. Section 2c confirms this: 3.4 Gbit/s with one key, 9.2 with three. The vendor's rig has one tunnel. During its transfers the vendor board's CPU was about 2 % busy on a release image.

- **A. Steer → CPU builds ESP → CAAM QI → transmit** (the former Tier 1.5). No O/H port needed. The CPU handles each packet's headers but not its payload. It depends on `caam_qi_ext_consumer_register()` (patch `0134`), whose drain and release paths have known unfixed lifetime problems: `empty_caam_fq()` reports success while jobs are still outstanding, and register and release publish the new queue before the old one is empty.
- **B. Steer → CPU builds ESP and encrypts in one pass → transmit.** Same steering, queues, order restoration and transmit slots as `dpaa_wgfp.c`, with AES-GCM in place of ChaCha20-Poly1305. Lowest risk, and one SA can use all cores, but it takes the whole CPU at full rate, as WireGuard does. It is not hardware offload: no `NETIF_F_HW_ESP`, no strongSwan `hw_offload`.
- **C. FMan → SEC → FMan** (Tier 2, §3). The only design that leaves the CPU almost idle. It needs the O/H port (§2e), and it must solve two problems the vendor met: a shared offline-port table forwards a packet without proving which SA decrypted it, so one authenticated peer can forge another peer's inner flow (vendor A280/A287), and the first fix for that wedged the whole FMan (vendor A276). The vendor's final fix, an SA identity in a private VLAN tag, is documented and tested.

Rules for all three: XFRM stays the only SA authority, and flows are created from XFRM state and policy, never inferred. Keys never leave the kernel. An SA is never numbered by two owners: two packets with the same GCM sequence number and key break the cipher. A and B need the shared steering layer (`dpaa_steer`, master §4.8 item 1) first.

**A24a is a descriptor error in the vendor code, not a chip erratum.** The vendor first refused GCM because SEC corrupted authentication tags under load (vendor `9cd027c1`). `HDR_SAVECTX` carried GCM state into the next packet, and the per-SA state was not written back by every job (vendor `451bc18e`). The vendor now ships `HDR_SHARE_SERIAL` without `HDR_SAVECTX`, plus a write-back of the whole PDB (vendor `43f29a0e`): no failed tags at 2.55 Gbit/s. `HDR_SHARE_WAIT` also works but holds one SA to about 0.87 Gbit/s. This concerns only SEC's IPsec protocol descriptors (variant C). The kernel's own GCM descriptors never set `HDR_SAVECTX`. If variant C is built, GCM stays refused until that descriptor passes here.

## 2c. Measurements (2026-12-10, device B, image `2026.12.10-0229-frontier`)

Tool: `bin/testrig-ipsec-crypto.sh` (steps `raw caam spread`, then a reboot, then `ce pcrypt`). `RIG_NS` selects the second DUT.

**The crypto engine alone**, AES-128-GCM encryption without network traffic, cold boot:

```text
Gbit/s (CPU load)          1 key        2 keys       3 keys       4 keys
CAAM job ring, 32 KiB      3.40 (14%)   6.58 (31%)   9.24 (55%)   9.18 (56%)
CAAM QI, 32 KiB            3.40 (15%)   6.62 (32%)   9.39 (55%)   9.24 (57%)
CPU, 32 KiB                4.28 (26%)   8.37 (66%)   12.60 (76%)  16.17 (100%)
CAAM job ring, 1408 B      1.28 (37%)   1.57 (50%)   2.81 (82%)   2.98 (97%)
CAAM QI, 1408 B            1.20 (30%)   1.95 (50%)   3.08 (83%)   3.61 (99%)
CPU, 1408 B                1.05 (26%)   2.05 (51%)   3.06 (76%)   3.99 (99%)
```

SEC encrypts about 9.2 Gbit/s in total and 3.4 with one key, and the total stops growing at three keys, as three DECOs with `SERIAL` sharing predict. The 1408-byte rows show the cost of submitting requests from user space through AF_ALG, not SEC's limit: the CPU is full. SEC's own rate at packet size is in §2f: 2.8 Gbit/s on one SA, about 8 over three or more.

**Routed ESP**, one AES-128-GCM tunnel, 1380-byte route MTU, fastest of three 10 s runs with the median CPU load. `caam` and `spread` ran on the cold boot, `ce` and `pcrypt` on a warm one:

```text
Gbit/s (CPU load)          up, 1 stream  up, 4 streams  down, 1 stream  down, 4 streams
caam, as shipped           1.65 (50%)    2.00 (56%)     1.20 (53%)      1.03 (55%)
spread interrupts          1.73 (30%)    1.65 (49%)     1.14 (53%)      1.02 (53%)
ce, CPU alone              0.80 (30%)    2.34 (59%)     0.76 (28%)      0.74 (29%)
pcrypt, CPU on all cores   1.76 (81%)    1.64 (74%)     1.13 (75%)      1.00 (83%)
```

No provider beats `caam` in both directions, so the shipped setting stays. Four different ways to encrypt end near the same rates, because the crypto is not what limits them. A CPU profile of the `caam` case (1.68 Gbit/s up) has no cipher among its top functions: about 60 % is receive, firewall, forwarding and ESP output, about 30 % is the CAAM completion that finishes and transmits the packet, and CAAM's own driver, DMA mapping and IV code are about 6 %.

**Conclusion: build variant C, FMan → SEC → FMan.** It is the only design that removes the per-packet CPU work, and SEC is fast enough to be worth it. Its limits are one SA (2.8 Gbit/s in each direction with 1400-byte packets, §2f) and SEC's total, which both directions share. Variant B stays the fallback if the O/H port cannot be made to work; a single SA could be faster there, at the cost of the whole CPU.

**Order of work for C:** (1) frames through an O/H port: **works, §2e**, still to do with the parser on and a result without errors; (2) O/H → SEC → O/H with a fixed test key: **works, §2f**; (3) the SA lifecycle through `xfrmdev_ops`; (4) the ESP class in the FMan tables and the post-decrypt SA check. (1) and (2) passed on a cold boot, so (3) can start after the merge to `main`.

## 2d. Other services that could use CAAM

Checked in the 6.18.67 source and on device B. The kernel prefers CAAM wherever the caller accepts an asynchronous driver.

```text
Service                        Today                      Assessment
Random numbers                 CAAM                       Keep.
IPsec                          CAAM job rings             See 2b and 2c.
OpenVPN with DCO (ovpn)        CAAM when AES-GCM          Same question as IPsec: measure, then use one setting for all.
MACsec                         CAAM                       The same.
Kernel TLS                     CAAM if it were used       No service in the image is configured for it.
OpenVPN without DCO, HTTPS,    CPU (OpenSSL)              Leave. Its AF_ALG engine offers only AES-CBC and adds system calls
SSH, IKE                                                  to each request; the CPU's own instructions are faster.
RSA signatures                 CPU, 174/s (2048 bit)      CAAM's RSA is for kernel callers only. ECDSA P-256 certificates
                                                          give 8,714/s on one core without any new code.
Encrypted config (dm-crypt)    CPU                        Leave. dm-crypt refuses drivers that allocate memory per request,
                                                          and CAAM's do.
WireGuard                      CPU fast path              Not possible: this SEC has no ChaCha20 or Poly1305.
SRTP, WPA2, PDCP               not used                   SEC supports them; the image has no such service.
```

So the remaining question is the same for IPsec, OpenVPN DCO and MACsec: is CAAM at priority 3000 the right default over the CPU at 300? For ESP the answer is yes (2c): nothing beats it in both directions. Nothing suggests changing it for OpenVPN DCO or MACsec without a measurement of their own.

## 2e. O/H port forwarding (2026-12-10, device B, image `2026.12.10-0229-frontier`, cold boot)

Port 0x04, input queue on its own channel, default and error queue both the capture queue, 64-byte test frames, registers changed through `/dev/mem`, BMI and QMI counters on:

```text
Test                                                  Dequeued  Captured  Status
A  setup of patch 0175 unchanged                      0         0         -
B  FMQM_PnC[EN] set (0x084400 = 0x90000000)           2         2         0x20
C  bit cleared again                                  0         0         -
D  bit set again                                      2         2         0x20
E  FMBM_OFCA 0x800c0000, FMQM_PnDN 0x00500208 (SDK)   1         1         0x20
F  FMBM_OFNE 0x00500002, no parser                    1         1         0
G  500 more frames with the settings of F             500       500       not checked
```

B and D include the frame left waiting by A and C. Status 0x20 is the expected header error: the test frame announces IPv4 and has no IP header. No discard or error counter moved, and all other ports kept working. Not tested here: a valid packet through the parser, classification, scatter/gather. Valid packets in BMan buffers, bursts and a clean stop followed in §2f.

The fix belongs in `fman_port_enable()` and `fman_port_disable()`, which refused O/H ports; `fman_port_oh_enable()` now calls them and also gets the busy wait on stop (patch `4030`, not yet run on a board). Two further differences from the SDK did not matter for this test and should follow it: `FMBM_OFCA` lacks the mode bits `0x000c0000`, and the SDK fetches only the header (`0x208`) where we fetch the whole frame (`0x20c`).

## 2f. O/H → SEC → O/H (2026-12-10, device B, image `2026.12.10-0229-frontier`, cold boot)

A test module, not part of any image, sent valid IPv4/UDP packets through the path. SEC ran its ESP tunnel protocol (`PCLID` 0x11) with AES-128-GCM-16 and a fixed test key, and took its output buffers from the module's own BMan pool. Both O/H ports (0x04 in front of SEC, 0x05 behind it) had `FMQM_PnC[EN]` set by the module and `FMBM_OFNE` = 0x00500002, so no parser. The path was proven with one packet first, then with bursts of up to 1024 that waited in a parked queue and were released at once. Rates count the inner packet; 1400-byte packets, 1024 per run:

```text
Path                                             SAs       Gbit/s
CPU → SEC encrypt → CPU                          1         2.81 to 2.84
CPU → O/H → SEC encrypt → O/H → CPU              1         2.77 to 2.80
CPU → SEC encrypt → SEC decrypt → CPU            1 pair    2.78 to 2.82
CPU → O/H → SEC encrypt → O/H → decrypt → CPU    1 pair    2.73 to 2.74
CPU → SEC encrypt → CPU                          2         5.56
CPU → SEC encrypt → CPU                          3, 4, 8   8.25, 7.84, 8.17
CPU → SEC encrypt → SEC decrypt → CPU            2 to 8    4.15 to 4.23 in each direction
```

Every frame arrived with status 0, and all buffers came back after every run. Encrypted runs had the right sequence numbers in order; decrypted runs passed SEC's ICV and replay check and matched the original packet byte for byte. The first encrypted packet of the one-packet runs, with and without the O/H ports, was also decrypted in software and is correct.

- **One SA:** 64-byte packets take 0.88 µs each and 1400-byte packets 3.96 µs, which fits about 0.7 µs per packet plus 3.5 Gbit/s. The two O/H ports add about 1 %.
- **These are upper limits.** Not tested: sustained load, physical ports, parser and classification, scatter/gather, CBC-SHA256, ESN, IPv6, NAT-T, CPU load, and an SA fed from both FMan and the CPU. SEC keeps an SA's jobs in order only among frames with the same ICID, so that last case can repeat sequence numbers (seen by the vendor).
- **Kernel defect to fix first:** `struct ipsec_encap_pdb` in `drivers/crypto/caam/pdb.h` is not packed. Its 64-bit IV adds a 4-byte gap at offset 12 that SEC does not expect, and SEC refuses the job with status 0x40001682 (invalid setting in PDB). The vendor patches the same struct. The test module used its own packed copy with a compile-time offset check.
- **Next bench run:** the same paths with the engine of §3a step 7 in place of the test's own descriptors, plus its teardown and a queue that overflows (512 KiB tail drop). Dropped frames must still return their buffers.
- **SEC's output never goes straight to a transmit queue.** A failed job is enqueued to the same output queue, with the error in the FD's status word (SEC RM 6.2.3). A transmit port reads that word as its command (DPAA RM table 5-28) and sends the frame. According to the manual that can be the plaintext input frame, when the output pool is empty; after a replay it is the whole decrypted packet (vendor). The vendor measured an empty pool as status `0x50000008` with address and length 0. The bench module has both cases ready (`fault=1` empty pool, `fault=2` wrong key); not run yet.
- **Descriptor settings that worked:** `HDR_SHARE_SERIAL` without `SAVECTX`, a STORE of the PDB after each job, next header 4 in the PDB, first sequence number 1, IV counted up from the PDB; preheader with `ABS` and `ADDBUF` set (one output buffer), offset 128.

## 2g. Parity with the vendor's IPsec offload, and where to go further (source review, 2026-12-10)

"NXP" is the original `cdx-5.03.1` (`origin/mono-patched` in the vendor repository), "vendor" its current rewrite (`origin/master`, `b811bedc`). "Planned" means no code here yet, "in the engine" means host-tested and not connected to XFRM.

```text
Feature                   NXP original                  Vendor today                FDO
AES-GCM                   ICV 8/12/16, bad ICVs at load  ICV 8/12/16, fixed          ICV 8/12/16 in the engine
AES-CBC, CTR + HMAC       yes                           yes                         in the engine
AES-CCM                   yes                           yes                         in the engine
GMAC                      offered, wrong ICV            refused                     refused
Transport mode, IPv6      yes                           yes                         planned
NAT-T over IPv4           yes                           yes                         planned
ESN                       yes                           yes                         planned
Replay window             none or 64                    none, 32, 64, 128           none, 32, 64, 128
Inbound XFRM interface    not checked                   refused                     in the CPU path (4034)
SA source                 CMM daemon and own netlink    xfrmdev_ops                 xfrmdev_ops, planned
Queues into SEC bounded   no, by default                yes, all SAs share a bound  yes, one bound per SA
Forged cross-SA traffic   possible (A280)               closed, private VLAN tag    must be closed first
```

**Rates cannot be compared directly yet.** The vendor measured 2.29 to 2.55 Gbit/s encrypting and up to 2.72 decrypting through real ports, limited by its test host's software ESP, and about 2.4 Gbit/s on one SA offered 10 Gbit/s. Our 2.8 on one SA and about 8 on three or more (§2f) are bursts in a bench module. Both use the same SEC with `SERIAL` sharing, so one SA should end near the same rate.

**Rules taken from the vendor's defects:**

- **A child SA is offloaded whole or not at all.** strongSwan's `auto` retries each SA and policy separately. `xfrm_state_find()` never pairs an offloaded policy with a software SA, so a tunnel would be up and send nothing. Refuse an outbound policy whose SA is not offloaded (A233). With ESN, XFRM fails `auto`'s second try (crypto offload) and the child SA with it, unless the driver has `xdo_dev_state_advance_esn`; ours is an empty one, so that the try ends in software.
- **Check the ICID before arming.** FMan ports, O/H ports and CPU portals must give SEC the same ICID, or two jobs of one SA take the same sequence number; under GCM that repeats a nonce. If they differ, IPsec stays in software (A199).
- **Ask XFRM policy for every forwarded flow.** A flow's cached route does not show the transform; the vendor forwarded 59 packets in the clear before it looked the policy up.
- **Bound every queue that can hold a SEC output buffer**, the CPU's and a paused port's included. An empty pool stops every SA (A333, A335).
- **An O/H port checks every frame from SEC, in both directions.** Its input queue has `A1` = 2 in context A (`0xa0000002` with the FQ override): the vendor's 210 microcode then drops and counts frames with a SEC error. Prove on the bench, with both fault cases, that our O/H setup does the same before a physical port is connected. SEC can still write the Ethernet header itself (`AOIPHO` = 14, 2 bytes of padding in the PDB), so this port may need no header rewrite.
- **Program the outer MTU**, or full-size frames silently take the CPU path (0.07 instead of 2.54 Gbit/s).
- **IPv6 is offloaded outbound only where no packet can be oversize.** With inner or outer IPv6 a flow is refused unless the tunnel route MTU covers what the LAN port's MAC admits, `max(port MTU, 1500) + 8` bytes of IP (patch `0177`). Over a 1500 B WAN these flows therefore stay in software, at any LAN MTU.
    - **Why:** the hardware path drops an oversize IPv6 packet without a Packet Too Big. Measured on 6.18.70 with IPv6 in IPv6, LAN MTU 1400 and WAN MTU 1500, when the guard still compared the LAN port MTU: inner 1430 B left as a 1504 B packet, inner 1500 B was lost, and no ICMPv6 was sent.
    - Measured again on both kernels with the old guard, LAN MTU 1400, 20 packets of 1500 B: IPv6 in IPv6 lost all of them without a Packet Too Big, and so did IPv4 in IPv6 with DF clear. IPv4 in IPv6 with DF set got its ICMP error, and IPv4 in IPv4 was correct.
    - **To offload them over a 1500 B WAN:** a host pass for oversize IPv6, which `F-262` does not give. Inner IPv4 over outer IPv4 is correct in hardware and not affected.

**Where FDO can go further, in order of value:**

1. **XFRM interfaces (VyOS `vti`) in both directions.** The vendor and mainline refuse an inbound SA with an `if_id` (`xfrm_dev_state_add()`). In the CPU path XFRM finds the interface and checks its policies itself, so patch `4034` allows such an SA for a driver with the input op. With FMan steering a decrypted flow may only match under the SA, interface and policies that admitted it. This is the most useful gain for VyOS, where route-based VPNs use `vti`.
    - **Outbound (`fdo.ipsec_vti`, load-time, default off, no board proof yet).** `fixes/4100` looks the SA up with the interface's `if_id` when the flowtable takes a flow and keeps the XFRM bundle as its route, so `fdo_xfrm_flow()` sees the same kind of flow as for a policy-based tunnel. A rekey, a policy change, a new `if_id` or a route that leaves the interface ends the flow through `dst_check()`. Replies are still only expected from the XFRM interface; cleartext on the WAN port does not match the flow.
    - **Cost when off:** one extra SA lookup per direction when a TCP or UDP flow through the interface is set up.
    - **Cost when on:** these flows skip the interface, in software as well: its TX counters, its qdisc and captures on it miss them.
    - **Not covered:** protocols other than TCP and UDP, flows with source NAT into the interface, an inner family other than the SA's (IPv6 in an IPv4 tunnel), `collect_md` interfaces. They go through the interface as before, and so does a flow that was running while there was no SA, until it ends or its route changes.
    - **Inbound** stays on the CPUs: `fdo_steer_in_prepare()` refuses an SA with an `if_id`. It also refuses `XFRM_STATE_AF_UNSPEC`, which strongSwan sets on every tunnel-mode SA it installs. No tunnel configured through VyOS is therefore steered inbound (`inbound SA ... is not steered (-95)`, both kernels); outbound is. The refusal is deliberate: a decrypted IPv6 packet would carry the IPv4 EtherType. `fdo.ipsec_in_mixed=1` (load-time, default off) lifts it for SAs without an `if_id`: the descriptor copies only the MAC addresses and the private tag, and the SEC writes each packet's EtherType (`ETU`, `AOIPHO` 2, header length + 2; SEC RM 9.1.8.2, 9.1.9.1, table 9-22). A CPU corrects a wrong label on packets that miss the O/H table and counts it in `ipsec_in_relabelled`, which must stay 0. Passed on both kernels from a cold boot, tunnel mode and forced NAT-T, one strongSwan SA per IP version: the receiving CPUs see no packets of offloaded flows, `ipsec_in_relabelled` stays 0, a rekey at 200 packets/s per version loses nothing, and TCP fills the 1 Gbit/s link (0.90 Gbit/s inside the tunnel) at about 2 % CPU instead of 32 %. One SA that carries both IP versions passes as well. Blocking the `fwd` policy under running flows stops them at once, with every packet counted in `XfrmInPolBlock`, and restoring it returns them to hardware. One SA carries 2.5 to 2.6 Gbit/s each way over the 10 Gbit/s ports, at 2 to 6 % CPU. Drops counted in `ipsec_steer_errors` are the SEC's anti-replay check: a peer that encrypts on several CPUs sends packets more than 32 out of order, and software inbound drops them too (`XfrmInStateSeqError`). Four 500 Mbit/s TCP streams on one SA, 6 s: 89,000 to 109,000 drops and 1.3 Gbit/s at window 32, 2,000 to 8,000 and 2.0 Gbit/s at 128, none at 0. The SEC takes windows of 0, 32, 64 and 128; SAs with any other size stay on the CPUs.
    - **Test:** `tests/flowtable-tunnel-e2e/run.sh <kernel> <build> vti`.
2. **More than one SA per tunnel (RFC 9611).** strongSwan 6.1.0 (`per_cpu_sas`) and the kernel (`XFRMA_SA_PCPU`) support it. With flows spread over three SAs, one tunnel could use all three DECOs: up to about 8 Gbit/s one way, or 4.2 each way, in place of 2.8. The peer must support it, and a single flow stays at one SA's rate. Children with separate subnets do the same with any peer.
3. **A bound per SA** in place of one for all, so that one flooded tunnel does not get the others' frames refused. Many SAs together then need a limit too.
4. **SEC and the CPU's AES instructions side by side, divided by SA.** SEC ends near 8 Gbit/s over all SAs; tunnels beyond that could run on the CPU, which routes up to 2.3 Gbit/s of ESP (§2c). The hooks allow it already: an SA that `state_add` refuses runs in software. Missing is a rule for when SEC is full, which needs the sustained rates with FMan steering first. An SA can change sides only at a rekey. With item 2, one tunnel could use both.

Not worth pursuing: dividing the packets of one SA between SEC and the CPU. Both would count sequence numbers, and under GCM a repeated number repeats a nonce. If the CPU gave out the numbers for both, every packet would pass through a CPU again, which is today's limit (§2c). Also not: an outbound path without the second O/H port (§2f: failed frames would be transmitted; the port costs about 1 %), and other sharing modes for one SA. `NEVER` and `ALWAYS` allow no state between jobs, so sequence numbers repeat, and the vendor measured `WAIT` at about 0.87 Gbit/s.

## 3. Tier 2 (variant C) — the T-M6-4 fast path (FMan → CAAM → FMan, zero CPU touch)

### 3a. Phase 1 — land the XFRM/CAAM stubs for real (still no O/H port)

6. Implement `fdo_xfrm_state_add/delete/update` as `xdo_dev_state_*` hooks: XFRM owns SA lifetime; `fdo.ko` mirrors an offloadable SA into a CAAM shared descriptor + PDB. Unsupported algorithms, resource shortage or failed readback return an error before `in_hw` (`plans/FDO-MASTER-PLAN.md` §4.6.1). XFRM propagates errors for explicit packet-offload requests; any software retry is up to the key manager. Done: `fdo_xfrm_params()` turns an XFRM state into the engine's parameters and refuses what the SEC would ignore (host-tested). The hooks are written, compiled and not yet run on a board; they are attached only with the module parameter `fdo.ipsec=1`, which then keeps the module loaded. `fdo.ipsec_ports` (a bitmask of FMan RX port IDs, `0` for all) limits the ports that offer it: strongSwan installs IKE bypass policies on every UP interface that offers ESP offload, so a W1-1 run offers it on the test port only (eth4 is `0x11`, mask `0x20000`), never on the management port. Both can be set from `/etc/modprobe.d`, since `fdo.ko` loads through `modules-load.d`. This first version handles every packet on a CPU: XFRM does all but the crypto, and SEC takes the place of the ESP type's input and output functions (patches `4033` and `4034`, `caam_esp_output()` and `caam_esp_input()`). It stays necessary with FMan steering, because packets that reach a CPU must use SEC's sequence numbers too. A policy of ours carries `XFRM_DEV_OFFLOAD_FLAG_CPU`: without it XFRM accepts a plaintext packet for an offloaded policy as checked by hardware. Refused: outer IP options. **VTI** works the same way. VyOS gives a VTI both `0.0.0.0/0` and `::/0` on one SA, so the engine takes IPv6 inside IPv4 ESP too: the packet's FD command overrides the next header of the PDB (SEC RM table 9-26). **VyOS:** site-to-site tunnels get strongSwan's `hw_offload = auto` (`vyos-1x-070`); W1-1 verifies that a refused suite is retried in software. All of it host-tested only.
7. **SA engine: written, not yet run on a board.** `drivers/crypto/caam/esp_sa.c` with `include/soc/fsl/caam_esp.h` creates, reads and destroys one ESP tunnel SA: descriptor, key, frame queue into SEC, output queue and BMan pool given by the caller. It lives in the CAAM driver because `fdo.ko` is sometimes built without the kernel's private headers, and so that keys stay in one place. Destroy empties and retires the queue, then waits until SEC is idle (`CSTA[IDLE]`), or, with other SAs busy, until SEC takes new IPsec jobs 30 s later with its DECO watchdog on; without that proof the memory is kept. On `dpaa1` as patches `4030` (O/H enable), `4031` (packed PDB) and `4032` (engine), with host tests in `tests/ipsec_substrate.py`.
8. **T-M6-IP1 suite matrix.** The engine builds AES-GCM and AES-CCM with 8, 12 and 16-byte ICVs, and AES-CBC, AES-CTR and 3DES-CBC with HMAC-MD5, SHA-1, SHA-256, SHA-384 and SHA-512 at the ICV lengths the SEC has; AES keys of 128, 192 and 256 bits. Layouts are host-tested; only AES-128-GCM-16 has run on silicon, in the first bench module. With `fdo.ipsec=1`, `fdo_xfrm_params()` admits only the initial board-test suite, AES-CBC with HMAC-SHA-256-128 (master plan §3.3 W1-0). `tests/ipsec_offload_transform_interop.py` runs software-peer interop for the admitted AES key sizes and checks explicit rejection of representative unqualified suites. GCM waits for the A24a descriptor gate (W1-1g); other suites also need software-peer and sustained-load qualification before admission. IPv4 in IPv4, 32-bit sequence numbers, replay window 0, 32, 64 or 128. Refused: GMAC (the SEC leaves the IV out of the ICV), SHA-256 with a 12-byte ICV, AES-XCBC and CMAC, null encryption, ChaCha20 (not in this SEC) and everything else.
9. **`0134-caam-qi-share.patch` is not needed.** The engine owns its queues and does not share the crypto API's, so the known lifetime problems of that patch do not matter here. Remove it once the engine has passed on a board.
10. **Gate (subset of T-M6-IP2).** SA add/delete/update against a real strongSwan peer (not a synthetic descriptor test); rekey overlap; expiry; sequence/anti-replay correctness; confirm no key material reaches debugfs, dmesg, or logs.

### 3b. Phase 2 — O/H-port re-injection substrate

11. **Cause found 2026-12-10 (§2e).** Valid packets in BMan buffers and checked queue retirement passed with the test module (§2f). The enable fix and the packed PDB struct are on `dpaa1`. Next, on an image that has them: a test with the parser on, distinct default and error queues, and a clean `pcd-snapshot` after teardown, on a cold boot. Then repeat the CC and KeyGen tests of `0189`–`0191`, which never received a frame.
12. Define a typed ESP match/key (destination IP + SPI, direction/family and required isolation) and class-specific ehash record. Cross-check the vendor reference and current silicon specs before choosing the extraction and FE→SEC action. Resolve multi-table dispatch for coexistence; reject unsupported cases before publication.
13. Prove the owned loop: FMan/OH → CAAM request → CAAM response → resolved egress TX FQ or required post-decrypt classification. Audit the QI-share callback/FQ contract before wiring; names in the historical draft are not proof of the correct direction. No CC lookup is assumed. Each handoff needs bounded resources, readback, inverse and software fallback.
    **Outbound steering is silicon-verified on cold-booted device B (`fdo.ipsec_steer=1` on top of `fdo.ipsec=1`, both off by default; `b983419c` + `f826b4ab` on `rolling`, `69743b77` + `61ab6ce7` on `trixie`):**

    - **Path:** the LAN port's flow record decrements the TTL, writes the MAC addresses for the tunnel's next hop and enqueues to the SA's second queue into SEC (same descriptor as the CPUs' queue). SEC copies the 14 bytes of Ethernet, waits for that `SEQ LOAD` with `JUMP` + `CALM` (`0xa1001001`, SEC RM 7.10; without it 2–8 % of CPU packets got outer `tot_len=20` and hardware flows stalled), encrypts into a buffer of a pool of its own (`STEER_BUFS=2048`) and enqueues to one queue per egress port into O/H port `0x05`. That queue has context A `0xa000000200000000` and the egress port's no-confirm Tx queue in context B. The O/H port has a flow table of its own (`F-339`) and NXP's advanced-offload settings (`fman_port_oh_adv_offload()`: `OP_FIX_EN`, `FMBM_OFSDM` `0x010ee3e8`, `FMBM_OFSEM` `0x06600000`, parameter-page discard mask) written and read back before enabling: frames refused by SEC (`A1` = 2) are dropped at O/H port `0x05`, their buffers returned to the pool, and their count (`FMBM_OFFC`) added to `ipsec_steer_errors` alongside any error-FQ frames reaching a CPU.
    - **What is steered:** IPv4 TCP flows without NAT through one policy-based tunnel SA, from a port that is untagged or whose VLAN tag is removed, to an untagged port with an MTU up to 1906, without CEETM or a software qdisc. `fdo_xfrm_flow()` currently limits steering to TCP (`f826b4ab` / `61ab6ce7`) because FMan fragments non-DF packets above the record MTU before SEC, which the peer rejects with `XfrmInStateModeError`; non-TCP stays on the CPU path (and TCP sent without DF above tunnel MTU remains a known gap) until post-encryption fragmentation on the O/H port lands in W1-6. VTI traffic stays on the CPU path: its route has no transform when the flowtable sees it. SAs with a byte or packet limit are not steered either, because XFRM does not count steered packets; for the same reason the SA's counters show only what the CPUs sent. During the initial CPU-to-hardware handover of a flow, in-flight CPU packets can arrive late past a 32-packet replay window (`5`–`76` frames per flow start; `0` after handover).
    - **Never in the clear:** the SA's ID is part of the flow's key, and `fdo_fe_flow_insert()`, which every record passes, replaces the port's queue with the SA's or fails. The flow's opposite direction, cleartext from the tunnel's port, is always refused. Netfilter patch `170` offers IPsec routes only for SAs of a driver with `XFRM_DEV_OFFLOAD_FLAG_CPU`.
    - **ICIDs** are read and compared before anything is steered: silicon readback on cold-booted device B (`2026.12.16-2240-rolling`) confirmed `0x3f` on all active Rx/Tx ports (`0x09`/`0x0c`/`0x0d`/`0x10`/`0x11`, `0x29`/`0x2c`/`0x2d`/`0x30`/`0x31`) and all QMan software portals `0..9`, and `0` on O/H ports `0x02`–`0x07`.
    - **An SA is deleted** after its flow records are gone; if they cannot be removed, the SA is kept.

    **Cold-boot device B proof (`2026.12.16-2240-rolling`, `6.18.68-1-vyos`, KASAN, AES-CBC-128 + HMAC-SHA-256-128, no bench `descwait`):**
    - **W1-2 SEC-refusal discard:** bench (`ohfault.ko`, 224 refused frames of 7 kinds) and real driver (`steerfault.ko`, 5,048 injected frames across 6 SEC error statuses on `fqid=0x2fe`, `bpid=5`) dropped and counted every frame (`ipsec_steer_errors` 0→5,048), leaked `0` frames to the wire and returned pool `5` to `2,048/2,048`.
    - **CPU wait & non-DF UDP fallback:** 2,000/2,000 CPU-path 1,200B pings passed (`0` bad outer length/checksum, `XfrmOutStateProtoError` 0); full-size non-DF UDP above tunnel MTU (1,000 × 1,460B and 2,000 × 1,450B `[OFFLOAD]` without `[HW_OFFLOAD]`) took the CPU path and arrived 100% intact (`XfrmInStateModeError` 0).
    - **Steered TCP load, MAC change & rekey:** single-flow TCP 1.74 Gbit/s (1,685,339 frames, 0.027% CPU-sent) and 4-stream TCP 1.73 Gbit/s (1,670,522 frames, 0.011% CPU-sent) passed with `0` bad length/checksum, `0` repeated and `0` missing sequence numbers; next-hop MAC change under steered TCP load switched in both directions (`3` MAC runs across 262,859 frames, `0` repeated/bad); rekey under load (`0xa1030010` → `0xa1030020`, `reqid 110`, 1.75 Gbit/s, 951,020 + 1,084,906 frames) had `0` repeated/missing/late frames, `0` teardown warnings and `0` `ipsec_steer_errors` growth.
    - **Forced egress tail drop:** `steerfault` (`burst=1 status=0`, 2,048 valid 1,014B frames) under 9.43 Gbit/s `eth4` saturation passed all 2,048 through O/H `0x05` (`ipsec_steer_errors` delta `0`), delivered 1,603 on wire (idle control `200/200`, 445 tail-dropped on `0x2b9`/`cgrid 14`) with `0` KASAN/ERN errors and pool `5` back to `2,048/2,048`.

    **Inbound follows** when a hit in an O/H port's table is proven: ESP class record on the WAN port, the SA's queue into SEC, then the O/H port's table with misses to a CPU queue of that SA.
14. **Gate.** Single SA, unidirectional, fixed 5-tuple-equivalent (dest IP + SPI), on a sacrificial port — same de-risk discipline as `plans/archive/ASK2-VLAN-REARCH.md` (ASK2 in this historical record = FDO) §"De-risk experiments before R4": prove the mechanism on a throwaway port before touching a production port's KG scheme.

### 3c. Phase 3 — production gate and CLI

15. Full T-M6-IP2 matrix: bidirectional IPv4/IPv6 tunnel mode; ESN/anti-replay; NAT-T control/data separation; SA lifetime/expiry and rekey overlap; PMTU/encrypted-fragment policy; peer interoperability; negative auth/replay tests; crash/reboot with no stale descriptors or keys; disable/disengage software fallback. Transport mode is optional breadth, not vendor parity on LS104x. Extend the supported-suite matrix deliberately, retaining unsafe-suite fallback; SEC rate policing is a separate parity gate.
16. Advertise `NETIF_F_HW_ESP` only after every gate in step 15 passes — the master plan is explicit this is the last step, not a milestone marker to flip early for visibility.
17. Use existing per-port/per-family `offload ipv4|ipv6` engagement plus XFRM eligibility; no `offload ipsec` leaf. Any global safety switch and initial enablement policy require an explicit decision consistent with the master plan. Advertise no ESP capability before hardware acceptance.

## 4. Open questions to resolve before Phase 2 starts

- Multi-table ESP/routed/L2 precedence, miss delivery and independent SA/flow lifetime on one port. The current single-profile design does not provide this.
- Post-decrypt reclassification versus direct resolved TX disposition, including inbound policy/firewall enforcement and owned resources. Do not encode either as a presumed second CC lookup.
- IPv6 ESP (`esp6`) scope and timing relative to the IPv4-only Tier 2 first landing, matching how IPv6 trailed IPv4 for every other FDO capability.

- A one-way policy (only one direction encrypted) let the flowtable forward the other direction in the clear, in hardware and in software. **Closed by netfilter patch `176`:** the other direction's route now goes through `xfrm_lookup()` with the flow's protocol and ports, a policy without an SA or a block policy refuses the offload, and a source-NATed direction is checked with its translated keys. Reproduced on device A and device B before the fix; host test `tests/dut/nft_flow_route_xfrm.c`.

## 5. Provenance

- Silicon capability: LS1046A SEC Reference Manual Ch. 9, `arch/sec-caam.md`.
- QI descriptor sharing: `kernel/common/patches/board/0134-caam-qi-share.patch`.
- O/H-port substrate status: `kernel/common/patches/board/series` (squashed 0175 and patches 0189–0191), and the 2026-09-02 phase 1g and 2026-09-03 phase 1h board records.
- Reusable HM/NADEN infra: `plans/archive/ASK2-VLAN-REARCH.md` (ASK2 in this historical record = FDO) §2, §4, §7.
- Capability comparison and mechanism recommendation: `decomp/vendor-vs-ask2-offloads.md` (ASK2 in this historical record = FDO; "Capabilities the VENDOR has that FDO does NOT"), `plans/OFFLOAD-CAPABILITY-PLAN.md` §1.7.
- Binding control-plane rules, task IDs and GCM refusal: `plans/FDO-MASTER-PLAN.md` §2/§4.6.1/§4.6.4 (T-M6-4/IP1/IP2).
- Tier 1 live evidence (2026-10-16): `board/scripts/caam-check` sections 5 and 5b on `device-a`, `/proc/config.gz`, and `/dev/mem` reads of `SCFG_SNPCNFGCR`/`MCFGR`.
- Stub state: `kernel/fdo/oot-modules/fdo/fdo_xfrm.c`, `fdo_caam.c`, `fdo_op.c`, `fdo_hw.c` (~line 1461), `include/uapi/linux/fdo/fdo.h:226`.
