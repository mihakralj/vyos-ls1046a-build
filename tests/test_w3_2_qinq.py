"""Host tests for #22 (W3-2 / G12): QinQ / 802.1ad multi-tag encoding, alignment, and PPPoE-over-QinQ refusal."""

from __future__ import annotations

import struct
from dataclasses import dataclass
from typing import List, Sequence, Tuple

ETH_P_IP = 0x0800
ETH_P_IPV6 = 0x86DD
ETH_P_8021Q = 0x8100
ETH_P_8021AD = 0x88A8


@dataclass(frozen=True)
class VlanTag:
    tpid: int
    tci: int


def encode_qinq_insert_vlan_params(
    tags_outer_to_inner: Sequence[VlanTag],
    l3_ethertype: int,
    stats_ptr: int = 0,
    *,
    has_pppoe: bool = False,
) -> Tuple[bytes, int]:
    """Encode INSERT_VLAN_HDR (0x42) params matching cdx_ehash.c:2242-2249.

    Returns (param_bytes, l2_outer_ethertype).
    """
    n = len(tags_outer_to_inner)
    if n < 1 or n > 2:
        raise ValueError(f"unsupported VLAN stack depth: {n}")
    if has_pppoe and n > 1:
        raise ValueError("PPPoE-over-QinQ is refused (must stay in software)")
    for idx, tag in enumerate(tags_outer_to_inner):
        if tag.tpid not in (ETH_P_8021Q, ETH_P_8021AD):
            raise ValueError(f"unsupported TPID 0x{tag.tpid:04x}")
        if idx == 1 and tag.tpid != ETH_P_8021Q:
            raise ValueError("inner C-tag must use 0x8100")

    ctl = struct.pack(">I", (n << 24) | (stats_ptr & 0x00FFFFFF))
    words: List[int] = [0] * n
    running_et = l3_ethertype
    # Innermost tag wraps L3 EtherType; outer tag wraps inner TPID; L2 gets outer TPID.
    for idx in range(n - 1, -1, -1):
        words[idx] = ((tags_outer_to_inner[idx].tci & 0xFFFF) << 16) | (running_et & 0xFFFF)
        running_et = tags_outer_to_inner[idx].tpid
    body = b"".join(struct.pack(">I", w) for w in words)
    return ctl + body, running_et


def test_single_tag_encoding_is_byte_identical_to_shipped_0209():
    params, l2_et = encode_qinq_insert_vlan_params([VlanTag(ETH_P_8021Q, 0x0014)], ETH_P_IP, 0x048670)
    assert l2_et == ETH_P_8021Q
    assert params == bytes.fromhex("01048670" "00140800")


def test_8021ad_qinq_two_tag_encoding_and_outer_tpid():
    params, l2_et = encode_qinq_insert_vlan_params(
        [VlanTag(ETH_P_8021AD, 100), VlanTag(ETH_P_8021Q, 200)],
        ETH_P_IP,
        stats_ptr=0,
    )
    assert l2_et == ETH_P_8021AD
    # ctl=0x02000000, outer=(100<<16)|0x8100, inner=(200<<16)|0x0800
    assert params == struct.pack(">III", 0x02000000, (100 << 16) | 0x8100, (200 << 16) | 0x0800)


def test_8021q_in_8021q_ipv6_encoding():
    params, l2_et = encode_qinq_insert_vlan_params(
        [VlanTag(ETH_P_8021Q, 300), VlanTag(ETH_P_8021Q, 400)],
        ETH_P_IPV6,
    )
    assert l2_et == ETH_P_8021Q
    assert params == struct.pack(">III", 0x02000000, (300 << 16) | 0x8100, (400 << 16) | 0x86DD)


def test_pppoe_over_qinq_and_depth_3_are_refused():
    try:
        encode_qinq_insert_vlan_params(
            [VlanTag(ETH_P_8021AD, 100), VlanTag(ETH_P_8021Q, 200)],
            ETH_P_IP,
            has_pppoe=True,
        )
        assert False, "PPPoE-over-QinQ must be refused"
    except ValueError as exc:
        assert "PPPoE-over-QinQ" in str(exc)

    try:
        encode_qinq_insert_vlan_params(
            [VlanTag(ETH_P_8021AD, 1), VlanTag(ETH_P_8021Q, 2), VlanTag(ETH_P_8021Q, 3)],
            ETH_P_IP,
        )
        assert False, "3-tag stack must be refused"
    except ValueError:
        pass
