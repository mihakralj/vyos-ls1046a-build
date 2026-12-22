# W3-2 (`G12` / `#22`): QinQ / 802.1ad Stacked VLAN Offload Specification

**Status: Vendor-verified multi-tag `INSERT_VLAN_HDR` (`0x42`) encoding, `A050385` alignment math, and PPPoE-over-QinQ refusal tests landed; silicon KeyGen `VLAN2` (`0x06`) + `FMPR_PxCTPID` (`0x88A8`) board bring-up remains gated on cold device A.**

## 1. KeyGen & Single-Tag Invariant

- Production `F-259` 50-byte routed key (`[46 B dual-lane | VLAN1 TCI gec[6]=0x81FF0500 | PPPoE SID gec[7]=0x81FF0802]`) MUST remain byte-identical for single-tag and untagged flows.
- Stacked ingress (`vif-s` + `vif-c`) requires extracting both `VLAN1` (`0x05`) and `VLAN2` (`0x06`) TCIs (via a dedicated G4 secondary QinQ scheme) and confirming `FMPR_PxCTPID` recognizes `0x88A8` (`ETH_P_8021AD`) as `VLAN1`.
- **PPPoE-over-QinQ:** explicitly refused (`-EOPNOTSUPP`, stays in software), matching vendor `pppoe.md:267`.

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
