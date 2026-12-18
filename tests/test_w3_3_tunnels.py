"""Host tests for #24 (W3-3 / G11): 1984B soft-parser arena bounds, 6in4/4in6 L3 templates, and fallbacks."""

from __future__ import annotations

import socket
import struct
from dataclasses import dataclass
from typing import Sequence

SP_ARENA_MAX_BYTES = 1984
OPC_INSERT_L3_HDR = 0x44
OPC_REMOVE_FIRST_IP_HDR = 0x19


@dataclass(frozen=True)
class ArenaSlice:
    name: str
    offset: int
    size: int


def validate_sp_arena(slices: Sequence[ArenaSlice]) -> list[str]:
    """Validate non-overlapping, 4-byte-aligned slices inside the 1984B soft-parser RAM."""
    errors: list[str] = []
    ordered = sorted(slices, key=lambda s: s.offset)
    prev_end = 0
    for s in ordered:
        if s.offset < 0 or s.size <= 0 or (s.offset % 4) or (s.size % 4):
            errors.append(f"{s.name}: invalid offset/size ({s.offset}, {s.size})")
        end = s.offset + s.size
        if end > SP_ARENA_MAX_BYTES:
            errors.append(f"{s.name}: exceeds 1984B arena ({end} > {SP_ARENA_MAX_BYTES})")
        if s.offset < prev_end:
            errors.append(f"{s.name}: overlaps prior slice ending at 0x{prev_end:x}")
        prev_end = max(prev_end, end)
    return errors


def build_6in4_outer_template(
    src_v4: str,
    dst_v4: str,
    ttl: int = 64,
    *,
    dynamic_df: bool = False,
    nested: bool = False,
) -> bytes:
    """Build 20-byte outer IPv4 header template for INSERT_L3_HDR (0x44) 6in4 encap."""
    if dynamic_df:
        raise ValueError("dynamic outer DF unsupported by microcode 0x44 (fallback to SW)")
    if nested:
        raise ValueError("nested tunnels unsupported (fallback to SW)")
    src = socket.inet_pton(socket.AF_INET, src_v4)
    dst = socket.inet_pton(socket.AF_INET, dst_v4)
    return struct.pack("!BBHHHBBH4s4s", 0x45, 0, 20, 0, 0, ttl, 0x29, 0, src, dst)


def build_4in6_outer_template(
    src_v6: str,
    dst_v6: str,
    hop_limit: int = 64,
    *,
    nested: bool = False,
) -> bytes:
    """Build 40-byte outer IPv6 header template for INSERT_L3_HDR (0x44) 4in6 encap."""
    if nested:
        raise ValueError("nested tunnels unsupported (fallback to SW)")
    src = socket.inet_pton(socket.AF_INET6, src_v6)
    dst = socket.inet_pton(socket.AF_INET6, dst_v6)
    return struct.pack("!IHBB16s16s", 6 << 28, 0, 0x04, hop_limit, src, dst)


def test_sp_arena_layout_is_non_overlapping_and_within_1984_bytes():
    layout = [
        ArenaSlice("f266_f334_ctl_punt", 0x40, 136),
        ArenaSlice("f332_rss_punt_ports", 0x100, 384),
        ArenaSlice("w3_3_6in4_hook", 0x280, 128),
        ArenaSlice("w3_3_4in6_hook", 0x300, 128),
    ]
    assert validate_sp_arena(layout) == []

    # Overlap must fail
    bad_overlap = layout + [ArenaSlice("bad", 0x2C0, 64)]
    assert any("overlaps" in e for e in validate_sp_arena(bad_overlap))

    # Overflow > 1984B must fail
    bad_overflow = layout + [ArenaSlice("too_big", 1920, 128)]
    assert any("1984B" in e for e in validate_sp_arena(bad_overflow))


def test_6in4_and_4in6_outer_templates_and_fallbacks():
    h4 = build_6in4_outer_template("198.51.100.1", "198.51.100.2", ttl=64)
    assert len(h4) == 20 and h4[0] == 0x45 and h4[9] == 0x29

    h6 = build_4in6_outer_template("2001:db8::1", "2001:db8::2", hop_limit=64)
    assert len(h6) == 40 and (h6[0] >> 4) == 6 and h6[6] == 0x04

    for kwargs in ({"dynamic_df": True}, {"nested": True}):
        try:
            build_6in4_outer_template("198.51.100.1", "198.51.100.2", **kwargs)
            assert False, f"expected refusal for {kwargs}"
        except ValueError:
            pass
