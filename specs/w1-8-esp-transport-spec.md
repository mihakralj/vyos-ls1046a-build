# W1-8: ESP Transport-Mode Offload Specification

W1-8 adds ESP transport mode to the CAAM packet offload. Tunnel mode (W1-1 to W1-7) is unchanged. The prototype (commit `76ac54e3`) added the policy gate behind the `ipsec_transport` module parameter and the per-frame override encoder. This document defines the three parts it left undefined: the PDB layout and flags, the per-frame override, and the inbound finish. They are implemented as decided in section 5 and stay off by default; section 6 lists the board proof still required.

## 1. Scope

- Transport SAs carry traffic that this router originates or terminates: GRE or DMVPN over IPsec, L2TP/IPsec, routing protocols. They run on the CPU path only. The XFRM device hooks `xdo_dev_packet_output` and `xdo_dev_packet_input` hand each packet to `caam_esp_output()` or `caam_esp_input()` (`fdo_xfrm.c:2252-2264`; called from `net/xfrm/xfrm_output.c:567` and `net/xfrm/xfrm_input.c:664` under `XFRM_DEV_OFFLOAD_FLAG_CPU`).
- Transport SAs never get FMan O/H steering or flowtable XFRM records. FMan cannot supply a per-frame `DPOVRD` on the O/H path (`F-339`, qdrant 2026-12-10), and a transport frame needs one whenever its IP header is not the PDB default (section 3). The SEC policer path (`F-344`) is therefore not involved.
- Refused, so they stay in software:
  - NAT-T (RFC 3948 transport needs inner L4 checksum fix-ups that SEC does not do);
  - `AF_UNSPEC` or mixed-family selectors;
  - an inbound replay window above 64 (the legacy protocol's scorecard; see 2.2);
  - GMAC and CCM, as in tunnel mode;
  - an IPv6 extension-header chain longer than `FDO_XFRM_TRS_HDR_MAX` (128 B);
  - IPv4 or IPv6 frames whose NH offset cannot be encoded (3.1).
- Refused per frame on an offloaded SA, counted by XFRM (`XfrmOutStateProtoError`, `XfrmInStateProtoError`) and dropped until K2 passes: IPv4 headers with options and IPv6 headers with extension headers (T2).

## 2. Shared descriptor and PDB

Transport uses the legacy IPsec protocol, `OP_PCLID_IPSEC` (`0x01 << OP_PCLID_SHIFT`, `drivers/crypto/caam/desc.h:470`), instead of the ESP Tunnel protocol `ESP_PCLID_TUNNEL` (PROTID `11h`, `esp_sa.c:28`, `:226`). The kernel's `struct ipsec_encap_pdb` and `struct ipsec_decap_pdb` (`pdb.h:135-148`, `:203-214`) already have the legacy word layout, so `esp_build_encap()`/`esp_build_decap()` gain a transport branch, and `esp_build_tail()` selects the PCLID from a new `caam_esp_params.transport` flag (`include/soc/fsl/caam_esp.h:17-42`). `outer_v6`, `saddr*`, `daddr*` and `copy_df` are meaningless for a transport SA. `outer_v6` is reused to mean "the IP version of the SA" for `IPVSN`.

### 2.1 Encapsulation PDB (SEC RM Table 9-3, p.322)

Word 0 is `HMO(4) | reserved(4) | Next Header(8) | NH Offset(8) | Options(8)`:

| Field | IPv4 SA | IPv6 SA | Source |
| --- | --- | --- | --- |
| HMO | 0: DFC must be 0 in transport (a PDB error otherwise), DTTL 0 | 0 | Tables 9-6/9-7 |
| Next Header | 50 (`IPPROTO_ESP`), written into the IP header's NH byte | 50 | Table 9-3 |
| NH Offset | 1 (any nonzero means byte 9) | 1 (byte 6) | §9.1.4 encap process, p.342 |
| Options | `Cksm 0x80`, `IncIPHdr 0x04`, `IVsrc 0x20` for CBC, `ESN 0x10` if ESN | `IPvsn 0x02`, `IncIPHdr 0x04`, `IVsrc`, `ESN` | Tables 9-4/9-5 |

- Options left clear: `IPHdrSrc 0x08` (the header comes from the input frame, not the PDB), `DSC 0x40` (not applicable without an outer header), and `Tun/Trsp 0x01` (0 = transport).
- Words 1–2 hold the ESN and the sequence number, which SEC writes back. Words 3–6 hold the cipher-specific IV or salt, exactly as in tunnel mode. Word 7 holds the SPI.
- Word 8 (`Opt IP Hdr Len`) is the default IP header length in the input frame: 20 or 40. Nothing follows it, because no header bytes are stored in the PDB.
- This is the vendor encap PDB (`we-are-mono/ASK:cdx/cdx_dpa_ipsec.c:1657-1672`).

### 2.2 Decapsulation PDB (SEC RM Table 9-8, p.325)

Word 0 is `HMO(4) | IP Header Length(12) | NH Offset(8) | Options(8)`:

| Field | IPv4 SA | IPv6 SA | Source |
| --- | --- | --- | --- |
| HMO | 0: ODF/DFV 0, DTTL 0 (local delivery), DSC 0 | 0 | Tables 9-11/9-12 |
| IP Header Length | 20 | 40 | Table 9-8 |
| NH Offset | 1 | 1 | §9.1.6.1, p.351 |
| Options | ARS `01`=32 or `11`=64, `CKSM 0x20`, `OUT_FMT 0x08`, `AOFL 0x04`, `ESN` | ARS, `OUT_FMT`, `AOFL`, `IPVSN 0x02`, `ESN` | Tables 9-9/9-10, p.325-326 |

- `Tun/Trsp` is 0. `AOFL` is valid only with `OUT_FMT=1` and needs SEC era 5.3 or later; LS1046A is era 8.
- Words 1–2 are cipher-specific, word 3 is the ESN, word 4 the sequence number, and words 5–8 the scorecard.
- Table 9-9 lists ARS `10` (128 entries), but the vendor never uses it on the legacy protocol, so the transport gate keeps the prototype's limit of 64 (vendor `cdx_ipsec_backend.h:20-40`, `cdx_dpa_ipsec.c:1340-1365`). Known-answer test K3 settles this on silicon (T4).
- `ESP_PDBOPTS_TECN` (the tunnel decap's bit 5) must not be set: in the legacy layout bit 5 is `CKSM`.
- This is the vendor decap PDB (`cdx_dpa_ipsec.c:1470-1478`).

## 3. Per-frame override (`DPOVRD`)

The PDB holds the defaults for a header without options or extension headers. A frame with IPv4 options or IPv6 extension headers needs a per-frame `DPOVRD` (SEC RM Tables 9-13/9-14, p.328), which applies to both encap and decap:

| Bits | Field | Value |
| --- | --- | --- |
| 31 | `OVRD` | 1 |
| 27..24 | ECN control | 0: transport mode has no outer header to propagate |
| 23..16 | IP Header Length | the full IP header including options and extension headers (at most 60 for IPv4, at most 128 for IPv6 by the gate) |
| 15..8 | NH Offset | 3.1 |
| 7..0 | Next Header | encap: 50; decap: 0 |

This is the prototype's `fdo_xfrm_trs_dpovrd()`, `BIT(31) | len << 16 | nh_off << 8 | (encap ? 50 : 0)`. The driver writes it only when the header length differs from the PDB default. For an IPv4 frame without options or an IPv6 frame without extension headers the override is 0, so steady-state traffic keeps the shared descriptor's fast path.

### 3.1 NH-offset encoding

The encap process text (p.342) defines the offset as follows:

- **IPv4:** any nonzero value selects byte 9.
- **IPv6:** 1 selects byte 6 (the fixed header's Next Header). A value above 1 selects byte `NH_OFFSET × 8`, the Next Header byte of the last extension header before ESP.

The driver derives the offset from what XFRM already computed:

- **Outbound:** `skb_mac_header(skb) - skb_network_header(skb)`. `xfrm4_transport_output()` and `xfrm6_transport_output()` point the MAC header at the protocol byte (`net/xfrm/xfrm_output.c:65-81`). The value must be 9 for IPv4, and 6 or a multiple of 8 for IPv6. Anything else is refused.
- **Inbound:** `XFRM_SPI_SKB_CB(skb)->nhoff` gives the same byte.

Table 9-14 describes the field as "bytes", which conflicts with the process text. The prototype follows the process text, and known-answer test K2 decides which reading is correct.

## 4. Data path

### 4.1 Outbound

After `xfrm{4,6}_transport_output()`, the original IP header has been moved `x->props.header_len` bytes forward to the new network header. The payload stays at `skb->data`, which leaves a gap of ESP header plus IV between the two. SEC needs header and payload as one input. The rules:

- **Input:** a two-entry S/G table: the IP header at `skb_network_header()` for `ihl` bytes, then the payload at `skb->data` for `skb->len` bytes.
- **Output:** one contiguous buffer from `skb_network_header()` for `ihl + hlen + len + tail`. The output payload lands exactly on the input payload, and the header on the header, so the job runs in place with no overlap hazard.
- **Protocol byte:** the driver must not pre-write the protocol byte through `skb_mac_header()`, as `caam_esp_output()` does for the tunnel outer header (`esp_sa.c:831`). SEC reads the original protocol from that byte, puts it in the trailer, and writes 50.
- **Length check:** the tunnel-specific `network_offset == -hlen` check (`esp_sa.c:814`) becomes `network_offset == -(ihl + hlen)` for a transport SA.
- **Fallback if `esp_submit()` cannot take S/G input:** memmove the header to `skb->data - ihl` and submit contiguous input from there. The output then starts `hlen` bytes lower, and its ESP header overlaps the moved input header. This path is allowed only after K4 shows that SEC reads the header before it writes the ESP header.

### 4.2 Inbound finish

`caam_esp_input()` already submits input from `skb_network_header()` (`esp_sa.c:844-886`). For a transport SA:

- **Output pointer:** the network header itself (`out = in`). With `OUT_FMT=1` (§9.1.6.1), SEC writes the modified IP header followed by the decrypted payload. It recomputes the length field, replaces the NH-offset byte with the trailer's Next Header `N`, and, with `CKSM`, the IPv4 checksum. The payload therefore lands at `network + ihl`, which is the current `skb->data`, the old ESP header position. No pull is needed.
- **Completion** (`esp_input_job_done()`, `esp_sa.c:715-760`), transport branch:
  - Read `N` from the NH byte of the returned header, and the payload length from its total length (IPv4) or payload length (IPv6), as `esp_inner_len()` does for the inner header.
  - `__skb_trim(skb, len - ihl)`, then `skb_set_transport_header(skb, -ihl)` so that transport equals network.
  - Set `CHECKSUM_NONE`, then call `xfrm_input_resume(skb, N)`.
- **Hand-off to the stack:** `xfrm4_transport_input()` and `xfrm6_transport_input()` (`net/xfrm/xfrm_input.c:390-426`) see `transport_header == network_header`. They skip the memmove and only rewrite `tot_len` or `payload_len`. `xfrm{4,6}_transport_finish()` then sets the protocol from `N`, and the frame rejoins local delivery like a software-decrypted one. No forwarding path exists for transport SAs.
- **Errors:** a status error restores nothing, because the header is untouched until SEC succeeds. The ICV status still maps to `-EBADMSG`.

```mermaid
sequenceDiagram
    participant X as XFRM (xfrm_input)
    participant D as fdo_xfrm_input
    participant C as caam_esp_input (transport)
    participant S as SEC legacy IPsec decap
    participant T as xfrm_transport_input / finish
    X->>D: skb, data at ESP, network = IP header
    D->>C: sa (transport)
    C->>S: in = out = network header, DPOVRD if ihl != default
    S-->>C: IP header (NH byte = N, length fixed) + payload at network + ihl
    C->>X: trim, transport = network, xfrm_input_resume(skb, N)
    X->>T: no memmove, set tot_len / payload_len, protocol = N
    T-->>X: local delivery
```

### 4.3 Sequence numbers, ESN, lifetime

These are unchanged from tunnel mode: SEC owns the outbound sequence number in the PDB, and the existing `xdo_dev_state_advance_esn` and stats hooks apply. Rekey and delete use the existing SA retirement (`fdo_xfrm_state_delete`).

## 5. Decisions (approved)

- **T1. Output format.** `OUT_FMT=1` with `AOFL`, and `CKSM` for IPv4 (vendor-proven, and it gives the in-place finish of 4.2). `OUT_FMT=0` would keep ESP header, IV and trailer in place and need a software memmove plus trailer parsing.
- **T2. IPv6 extension headers and IPv4 options.** Supported later with a per-frame `DPOVRD`, gated on K2. Until K2 passes, `caam_esp_output()`/`caam_esp_input()` return `-EOPNOTSUPP` for a frame whose header is not the default length, and the frame is counted and dropped. It is never sent with a wrong offset. Per-frame fallback to software ESP is not possible once the SA is offloaded, so a deployment that needs these headers keeps the SA in software until K2 passes.
- **T3. S/G versus memmove on outbound.** S/G input: a two-entry table in the job, header then payload. K4 is not needed.
- **T4. Replay window 128.** Refused in transport, as in the prototype, unless K3 shows the legacy protocol accepts ARS `10`.

None of these writes MURAM or touches FMan. All are CAAM descriptor and skb-layout choices.

### 5.1 Implementation

- `include/soc/fsl/caam_esp.h`: `caam_esp_params.transport` and `CAAM_ESP_TRANSPORT`, which switches the `fdo.ko` gate on at build time. Loading `fdo.ko` with `ipsec_transport=1` still opts in at run time.
- `drivers/crypto/caam/esp_sa.c`:
  - `esp_check()` refuses NAT-T, an FMan queue, a family mismatch and an inbound window of 128.
  - `esp_build_encap()`/`esp_build_decap()` write the PDBs of 2.1 and 2.2.
  - `esp_build_tail()` selects `OP_PCLID_IPSEC`.
  - `esp_trs_output()`/`esp_trs_submit()` run the S/G job of 4.1, and `esp_trs_input()` runs the in-place job of 4.2.
- `tests/ipsec_substrate.py`:
  - Hashes every tunnel descriptor the builder makes against a golden value taken before transport existed.
  - Checks the transport descriptors for every suite, IPv4 and IPv6, and with and without ESN.
  - Runs transport packets through a model SEC, both ways, including the refusals and the error completions.

## 6. Board proof required

The board runs the paired build. Only small known-answer flows are needed, with no flood.

- **K1. Known-answer interop.** For one IPv4 and one IPv6 transport SA per suite (GCM-128/256, CBC+HMAC-SHA256, CTR+HMAC), run offload on one side and software ESP on a Linux peer. Packets must flow both ways and SPI/seq must match `ip -s xfrm state` on both ends. Use `tcpdump` to check that each packet on the wire is `IP | ESP` with protocol 50 and the original protocol in the trailer.
- **K2. NH-offset reading.** Send an IPv6 frame with a hop-by-hop or destination-options header, and an IPv4 frame with options. It must decrypt correctly at the software peer, which confirms that the offset is `NH_OFFSET × 8` and not a byte count.
- **K3. Replay window.** Check windows of 32 and 64 with a replayed and an out-of-window packet: the replay is dropped, and the counter is visible. Try ARS `10` once to settle T4.
- **K4.** Only if T3 chooses memmove: an outbound frame with a 60 B IPv4 header decrypts at the peer.
- **K5. Mixed SAs.** A tunnel SA and a transport SA run on the same device at the same time, and the tunnel path shows no regression (W1-5 inbound and W1-x outbound counters).

### 6.1 Board results

Both routers, cold boot, `ipsec_transport=1`, images `2026.12.31-2221-rolling` (6.18.71) and `2026.12.31-2238-trixie` (7.4.0), over the direct 1G link, manual keys. Each router was the offload side against software ESP on the other.

| Test | Result |
| --- | --- |
| K1 | Pass, 16 of 16: GCM-128, GCM-256, CBC-128+HMAC-SHA256 and CTR-128+HMAC-SHA256, IPv4 and IPv6, both routers. All pings answered (56 B and 1300 B), packet counts match on both ends, only ESP on the wire |
| K2 | Not run: the driver refuses these frames. The refusal works both ways for IPv4 options and IPv6 hop-by-hop headers: 3 of 3 counted (`XfrmOutStateProtoError`, `XfrmInStateProtoError`) and dropped, nothing sent in clear, later traffic unaffected |
| K3 | Pass for windows 32 and 64, IPv4 and IPv6: replayed and out-of-window packets dropped and counted in `XfrmInStateSeqError`, no valid packet refused. Window 128 is refused at SA creation, so ARS `10` stays untested |
| K4 | Not applicable (S/G input) |
| K5 | Pass: an offloaded ESN tunnel with window 128 forwarded 906-907 Mbit/s alone and 897-898 Mbit/s with transport SAs carrying pings (120 of 120 answered), under 1 % CPU in both cases. Paced at 600 Mbit/s the tunnel had no retransmits |

TCP between the routers over a transport SA reached 743-917 Mbit/s with no retransmits; transport runs on the CPUs (8-42 %).

## 7. Evidence

- LS1046A SEC RM (LS1046ASECRM):
  - Table 9-3 (p.322) transport encap PDB, and Tables 9-4/9-5 encap options;
  - Tables 9-6/9-7 encap HMO, where DFC is tunnel-only;
  - Table 9-8 (p.325) decap PDB, Tables 9-9/9-10 (p.325-326) decap options (`OUT_FMT`, `AOFL`, `CKSM`, ARS), and Tables 9-11/9-12 decap HMO;
  - Tables 9-13/9-14 (p.328) transport `DPOVRD`;
  - the encap process (p.342), which gives the NH-offset semantics;
  - §9.1.6.1 (p.351), the transport decap output: modified IP header plus payload, length recomputed, NH byte replaced by `N`.
  - Tunnel-protocol Tables 9-15 to 9-26 differ: `AOIPHO` replaces NH offset, and `TECN` sits at decap bit 5.
- qdrant 2026-12-10 (T-OA-C2, `F-339`): no per-frame `DPOVRD` on the FMan O/H path. qdrant 2026-12-17: W1-5 inbound tunnel offload verified cold on DUT2 `trixie`.
- Assembled kernel: `drivers/crypto/caam/pdb.h:16-65`, `:135-148`, `:203-214`; `desc.h:470`; `esp_sa.c:28-34`, `:167-226`, `:250-340`, `:715-760`, `:801-886`; `include/soc/fsl/caam_esp.h:17-42`; `net/xfrm/xfrm_input.c:390-426`, `:660-675`; `net/xfrm/xfrm_output.c:65-81`, `:555-570`; `net/xfrm/xfrm_device.c:422-446`.
- `fdo.ko`: `fdo_xfrm.c:56-70` (mode gate), `:2252-2264` (packet hooks), `:2595-2601` (ops).
- Vendor: `we-are-mono/ASK:cdx/cdx_dpa_ipsec.c:1340-1365`, `:1470-1478`, `:1657-1672`; `cdx/cdx_ipsec_backend.h:20-40`; `cdx/ask_flowtable_ipsec.c:25-50` (transport MTU adjustment); `cdx/cdx_pcd_desc.c:385-395` (SEC transport output keeps HBH and destination options ahead of ESP).
- Prototype `76ac54e3`: `fdo_xfrm_mode_check()`, `fdo_xfrm_trs_hdr()`, `fdo_xfrm_trs_dpovrd()` and their host tests in `tests/fdo_test_xfrm.c`.
