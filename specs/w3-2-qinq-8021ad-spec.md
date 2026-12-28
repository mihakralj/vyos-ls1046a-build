# W3-2 (`G12` / `#22`): QinQ / 802.1ad Stacked VLAN Offload Specification

**Status: default off (`qinq_offload=0`). Routed push of two 802.1Q tags is proven on a cold-booted board: hardware record hits, both tags on the wire, TTL decremented. Two-tag ingress stays in software because `fdo_parse_action()` refuses a second `VLAN_POP`. Bridged QinQ (two 802.1Q tags, plain bridge) is forwarded with both tags intact. 802.1ad is not verified. Do not enable by default until the inner-tag defect in §1.1 is fixed.**

## 1. KeyGen & Single-Tag Invariant

- Production `F-259` 50-byte routed key (`[46 B dual-lane | VLAN1 TCI gec[6]=0x81FF0500 | PPPoE SID gec[7]=0x81FF0802]`) MUST remain byte-identical for single-tag and untagged flows.
- Stacked ingress (`vif-s` + `vif-c`) requires extracting both `VLAN1` (`0x05`) and `VLAN2` (`0x06`) TCIs (via a dedicated G4 secondary QinQ scheme) and confirming `FMPR_PxCTPID` recognizes `0x88A8` (`ETH_P_8021AD`) as `VLAN1`.
- **PPPoE-over-QinQ:** explicitly refused (`-EOPNOTSUPP`, stays in software), matching vendor `pppoe.md:267`.

### 1.1 Known defect: the routed key does not see the inner tag

The routed key holds only the outer TCI (`gec[6]`). A frame tagged 100 + 10 therefore matches the hardware record of a flow tagged 100 alone when port and 5-tuple are equal, and is forwarded as that flow. It skips the policy of its own interface (`eth3.100.10`). This does not depend on `qinq_offload`: a cold-booted board shows it with the default settings.

- Exposure: one port carries both a single-tagged VLAN with offloaded flows and a second tag inside the same outer VID, and the 5-tuples are equal.
- All eight generic extracts of the routed scheme are in use, so the inner TCI cannot simply be added to the key. The options are a separate scheme for two-tag frames (G4 class dispatch), or a punt of two-tag frames to software.
- Two-tag ingress offload (double pop) needs the separate scheme.

### 1.2 Bridged QinQ

`fdo_bridge_hook()` accepts only IPv4 and IPv6 (and opt-in PPPoE session) after one tag, so stacked traffic never creates a bridge record. The hardware L2 key does match a stacked frame against an existing single-tag record with equal MACs and outer TCI. On a plain bridge (`vlan_filtering 0`) this is harmless: the frame leaves the same port with both tags unchanged. Records that push or pop a tag on a VLAN-aware bridge are not tested with stacked frames.

## 2. Multi-Tag Action Encoding (Cross-Checked Against `we-are-mono/ASK:cdx/cdx_ehash.c:2242-2249`)

- **Control word (`INSERT_VLAN_HDR` `0x42`):** `cpu_to_be32((num_hdrs << 24) | stats_ptr)` where `num_hdrs = 2` for QinQ.
- **Header words (`param->vlanhdr[0..1]`):**
  - Inner tag pushed first with L3 EtherType (`0x0800`/`0x86DD`): `(inner_tci << 16) | l3_ethertype`.
  - Outer tag carries inner TPID (`0x8100`): `(outer_tci << 16) | inner_tpid`.
  - `INSERT_L2_HDR` (`0x41`) carries outer TPID (`0x88A8` for 802.1ad or `0x8100` for 802.1Q-in-802.1Q).
  - **Vendor bug warning:** `we-are-mono/ASK:cdx/cdx_ehash.c:2248` indexes `.tpid` with `ii` (outer-to-inner) while `.tci` uses `jj++` (inner-to-outer), which swaps TPIDs for heterogeneous 802.1ad (`0x88A8` + `0x8100`). Do **not** copy that `[ii]` indexing into the kernel C encoder; match `tests/test_w3_2_qinq.py`.
- **Double-pop:** `STRIP_FIRST_VLAN_HDR` (`0x18`) + `STRIP_VLAN_HDR` (`0x12`), always preceded by `0x04` (`UPDATE_ETH_RX_STATS`) + `0x11` (`STRIP_ETH_HDR`) per the 2026-10-05 positional rule (`0x11` must never be opcode 0).
- **Alignment (`A050385` / `fdo_align.c`):** Pushing/popping 2 tags (`±8 B`) stays 8-byte aligned; single-to-double (`±4 B`) inherits the existing adaptive margin.

## 3. Staged Cold-Boot Verification Order (device A)

1. Routed 802.1Q-in-802.1Q (`0x8100` + `0x8100`).
2. Routed 802.1ad-in-802.1Q (`0x88A8` + `0x8100`) after `FMPR_PxCTPID` confirmation.
3. QinQ bridging (`br0`), asserting single-tag records remain byte-identical.
