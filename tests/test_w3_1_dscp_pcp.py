"""Host tests for #21 (W3-1 / G12): DSCP->PCP map compilation, conflict fallback, and 0x42 bit-30 encoding."""

from __future__ import annotations

import struct
from typing import Dict, Mapping, Optional, Tuple

INSERT_VLAN_HDR_OPCODE = 0x42
INSERT_VLAN_DSCP_PCP_BIT = 1 << 30  # 0x40000000


def compile_dscp_pcp_table(
    dscp_to_prio: Mapping[int, int],
    egress_qos_map: Mapping[int, int],
    default_pcp: int = 0,
) -> Tuple[int, ...]:
    """Compile a per-DSCP (0..63) -> PCP (0..7) operator view."""
    if not (0 <= default_pcp <= 7):
        raise ValueError(f"default_pcp out of range: {default_pcp}")
    table = []
    for dscp in range(64):
        prio = dscp_to_prio.get(dscp, 0)
        pcp = egress_qos_map.get(prio, default_pcp)
        if not (0 <= pcp <= 7):
            raise ValueError(f"PCP out of range for DSCP {dscp}: {pcp}")
        table.append(pcp)
    return tuple(table)


def compile_hw_group_map(per_dscp: Tuple[int, ...]) -> Tuple[bool, Tuple[int, ...]]:
    """Fold a 64-entry view into the 8-byte dscp_vlanpcp map (index DSCP >> 3).

    Mirrors F-354 fman_pcd_pcp_map_compile(): returns (usable, map); a view
    that differs inside a group of 8 is unusable and maps to all zero.
    """
    if len(per_dscp) != 64:
        raise ValueError("expected 64 DSCP entries")
    groups = tuple(per_dscp[g * 8] for g in range(8))
    usable = all(per_dscp[d] == groups[d >> 3] for d in range(64))
    return (True, groups) if usable else (False, (0,) * 8)


def resolve_fman_owner(
    owner_port: Optional[int], egress_port: int, usable: bool,
) -> Tuple[bool, str]:
    """One owner port per FMan: (set_bit30, fallback_reason)."""
    if owner_port is None or owner_port != egress_port:
        return False, ""
    if not usable:
        return False, "unsupported_feature"
    return True, ""


def resolve_port_dscp_pcp_map(
    vlan_tables: Mapping[int, Tuple[int, ...]],
) -> Tuple[bool, Optional[Tuple[int, ...]], str]:
    """Sibling VLAN egress-qos-map homogeneity on one physical port.

    Returns (ok, agreed_table, fallback_reason).
    """
    if not vlan_tables:
        return True, None, ""
    tables = list(vlan_tables.values())
    first = tables[0]
    for tbl in tables[1:]:
        if tbl != first:
            return False, None, "unsupported_feature"
    return True, first, ""


def encode_insert_vlan_ctl_word(num_hdrs: int, stats_ptr: int = 0, *, dscp_pcp: bool = False) -> bytes:
    """Encode big-endian INSERT_VLAN_HDR (0x42) control word."""
    if not (1 <= num_hdrs <= 2):
        raise ValueError(f"num_hdrs must be 1 or 2, got {num_hdrs}")
    if stats_ptr & ~0x00FFFFFF:
        raise ValueError(f"stats_ptr exceeds 24-bit MURAM offset: 0x{stats_ptr:x}")
    word = (num_hdrs << 24) | (stats_ptr & 0x00FFFFFF)
    if dscp_pcp:
        word |= INSERT_VLAN_DSCP_PCP_BIT
    return struct.pack(">I", word)


def test_dscp_pcp_table_compilation_standard_classes():
    dscp_to_prio = {46: 5, 34: 4, 26: 3, 18: 2, 0: 0}
    egress_qos_map = {5: 5, 4: 4, 3: 3, 2: 2, 0: 0}
    tbl = compile_dscp_pcp_table(dscp_to_prio, egress_qos_map)
    assert len(tbl) == 64
    assert tbl[46] == 5  # EF
    assert tbl[34] == 4  # AF41
    assert tbl[26] == 3  # AF31
    assert tbl[18] == 2  # AF21
    assert tbl[0] == 0   # BE


def test_hw_map_is_eight_groups_indexed_by_dscp_shift_3():
    per_dscp = tuple(7 - (d >> 3) for d in range(64))
    usable, hw = compile_hw_group_map(per_dscp)
    assert usable and hw == (7, 6, 5, 4, 3, 2, 1, 0)
    # CS4 32 and AF41 34 share group 4, so they get the same PCP.
    assert hw[32 >> 3] == hw[34 >> 3]


def test_hw_map_rejects_split_group():
    # EF 46 -> 5 but CS5 40 -> 0: group 5 is not constant.
    per_dscp = compile_dscp_pcp_table({46: 5}, {5: 5, 0: 0})
    usable, hw = compile_hw_group_map(per_dscp)
    assert not usable and hw == (0,) * 8


def test_single_owner_per_fman():
    assert resolve_fman_owner(0x09, 0x09, True) == (True, "")
    assert resolve_fman_owner(0x09, 0x08, True) == (False, "")
    assert resolve_fman_owner(None, 0x09, True) == (False, "")
    assert resolve_fman_owner(0x09, 0x09, False) == (False, "unsupported_feature")


def test_per_port_homogeneity_accepts_identical_and_rejects_conflict():
    t1 = compile_dscp_pcp_table({46: 5}, {5: 5})
    t2 = compile_dscp_pcp_table({46: 5}, {5: 5})
    t_conflict = compile_dscp_pcp_table({46: 5}, {5: 6})

    ok, agreed, reason = resolve_port_dscp_pcp_map({10: t1, 20: t2})
    assert ok and agreed == t1 and reason == ""

    ok_c, agreed_c, reason_c = resolve_port_dscp_pcp_map({10: t1, 20: t_conflict})
    assert not ok_c and agreed_c is None and reason_c == "unsupported_feature"


def test_insert_vlan_ctl_word_bit30_and_single_tag_identity():
    # Single-tag without DSCP->PCP stays byte-identical to existing 0209/F-272 records
    assert encode_insert_vlan_ctl_word(1, 0x048670, dscp_pcp=False) == bytes.fromhex("01048670")
    # Enabling DSCP->PCP sets bit 30 only
    assert encode_insert_vlan_ctl_word(1, 0x048670, dscp_pcp=True) == bytes.fromhex("41048670")
    assert encode_insert_vlan_ctl_word(2, 0, dscp_pcp=False) == bytes.fromhex("02000000")
