"""W2-5 (T-M6-FR / A11): IPv4 & IPv6 fragment packet builders and software-policy checks.

Provides deterministic raw IPv4 and IPv6 fragment generators for the A11
software-policy battery on engaged FDO ports:
  - in-order first + non-first fragments
  - out-of-order fragments
  - overlapping fragments
  - tiny first fragment
  - incomplete fragment (timeout/exhaustion probe)

Host pytest suite validates every wire encoding (checksums, MF flags, fragment
offsets, IPv6 Fragment Extension Header next-header chaining, and reassembly
equivalence) offline without touching hardware.
"""

from __future__ import annotations

import socket
import struct
from typing import List, Tuple


def _ipv4_checksum(header: bytes) -> int:
    if len(header) % 2:
        header += b"\x00"
    total = 0
    for i in range(0, len(header), 2):
        total += (header[i] << 8) | header[i + 1]
    while total >> 16:
        total = (total & 0xFFFF) + (total >> 16)
    return (~total) & 0xFFFF


def build_ipv4_fragment(
    src_ip: str,
    dst_ip: str,
    proto: int,
    ident: int,
    offset_bytes: int,
    more_frags: bool,
    payload: bytes,
    ttl: int = 64,
) -> bytes:
    """Build a raw IPv4 fragment packet (no Ethernet header)."""
    if offset_bytes % 8 != 0:
        raise ValueError(f"IPv4 fragment offset must be a multiple of 8 bytes, got {offset_bytes}")
    ver_ihl = 0x45
    total_len = 20 + len(payload)
    flags_frag = (0x2000 if more_frags else 0x0000) | (offset_bytes // 8)
    src = socket.inet_pton(socket.AF_INET, src_ip)
    dst = socket.inet_pton(socket.AF_INET, dst_ip)
    hdr_zero = struct.pack(
        "!BBHHHBBH4s4s",
        ver_ihl,
        0,
        total_len,
        ident & 0xFFFF,
        flags_frag,
        ttl,
        proto,
        0,
        src,
        dst,
    )
    csum = _ipv4_checksum(hdr_zero)
    hdr = struct.pack(
        "!BBHHHBBH4s4s",
        ver_ihl,
        0,
        total_len,
        ident & 0xFFFF,
        flags_frag,
        ttl,
        proto,
        csum,
        src,
        dst,
    )
    return hdr + payload


def fragment_ipv4_payload(
    src_ip: str,
    dst_ip: str,
    proto: int,
    ident: int,
    payload: bytes,
    frag_size: int = 24,
    *,
    reverse: bool = False,
    overlap_bytes: int = 0,
    drop_last: bool = False,
) -> List[bytes]:
    """Split an IPv4 L4 payload into A11 test fragments."""
    if frag_size <= 0 or frag_size % 8 != 0:
        raise ValueError("frag_size must be a positive multiple of 8")
    if overlap_bytes < 0 or overlap_bytes % 8 != 0 or overlap_bytes >= frag_size:
        raise ValueError("overlap_bytes must be a multiple of 8 smaller than frag_size")

    step = frag_size - overlap_bytes
    frags: List[bytes] = []
    off = 0
    while off < len(payload):
        chunk = payload[off : off + frag_size]
        more = (off + frag_size) < len(payload)
        frags.append(build_ipv4_fragment(src_ip, dst_ip, proto, ident, off, more, chunk))
        if not more:
            break
        off += step
    if drop_last and len(frags) > 1:
        frags = frags[:-1]
    if reverse:
        frags.reverse()
    return frags


def build_ipv6_fragment(
    src_ip: str,
    dst_ip: str,
    next_hdr: int,
    ident: int,
    offset_bytes: int,
    more_frags: bool,
    payload: bytes,
    hop_limit: int = 64,
) -> bytes:
    """Build a raw IPv6 packet with a Fragment Extension Header (nexthdr=44)."""
    if offset_bytes % 8 != 0:
        raise ValueError(f"IPv6 fragment offset must be a multiple of 8 bytes, got {offset_bytes}")
    src = socket.inet_pton(socket.AF_INET6, src_ip)
    dst = socket.inet_pton(socket.AF_INET6, dst_ip)
    frag_hdr = struct.pack(
        "!BBHI",
        next_hdr,
        0,
        ((offset_bytes // 8) << 3) | (1 if more_frags else 0),
        ident & 0xFFFFFFFF,
    )
    ipv6_hdr = struct.pack(
        "!IHBB16s16s",
        6 << 28,
        len(frag_hdr) + len(payload),
        44,  # IPv6 Fragment Extension Header
        hop_limit,
        src,
        dst,
    )
    return ipv6_hdr + frag_hdr + payload


def fragment_ipv6_payload(
    src_ip: str,
    dst_ip: str,
    next_hdr: int,
    ident: int,
    payload: bytes,
    frag_size: int = 24,
    *,
    reverse: bool = False,
    overlap_bytes: int = 0,
    drop_last: bool = False,
) -> List[bytes]:
    """Split an IPv6 L4 payload into A11 test fragments."""
    if frag_size <= 0 or frag_size % 8 != 0:
        raise ValueError("frag_size must be a positive multiple of 8")
    if overlap_bytes < 0 or overlap_bytes % 8 != 0 or overlap_bytes >= frag_size:
        raise ValueError("overlap_bytes must be a multiple of 8 smaller than frag_size")

    step = frag_size - overlap_bytes
    frags: List[bytes] = []
    off = 0
    while off < len(payload):
        chunk = payload[off : off + frag_size]
        more = (off + frag_size) < len(payload)
        frags.append(build_ipv6_fragment(src_ip, dst_ip, next_hdr, ident, off, more, chunk))
        if not more:
            break
        off += step
    if drop_last and len(frags) > 1:
        frags = frags[:-1]
    if reverse:
        frags.reverse()
    return frags


def reassemble_ipv4_reference(frags: List[bytes]) -> Tuple[bool, bytes]:
    """Reference non-overlapping IPv4 reassembler for host verification."""
    pieces: dict[int, bytes] = {}
    total_end = None
    for pkt in frags:
        assert _ipv4_checksum(pkt[:20]) == 0
        flags_frag = struct.unpack("!H", pkt[6:8])[0]
        mf = bool(flags_frag & 0x2000)
        off = (flags_frag & 0x1FFF) * 8
        data = pkt[20:]
        pieces[off] = data
        if not mf:
            total_end = off + len(data)
    if total_end is None:
        return False, b""
    buf = bytearray(total_end)
    covered = bytearray(total_end)
    for off, data in sorted(pieces.items()):
        buf[off : off + len(data)] = data
        covered[off : off + len(data)] = b"\x01" * len(data)
    return all(covered), bytes(buf)


# ── Host pytest verification (offline, zero board access) ──────────────

def test_ipv4_inorder_and_out_of_order_reassembly():
    payload = bytes(range(64))
    in_order = fragment_ipv4_payload("10.99.1.112", "10.99.2.113", 17, 0x1234, payload, frag_size=24)
    assert len(in_order) == 3
    ok, out = reassemble_ipv4_reference(in_order)
    assert ok and out == payload

    ooo = fragment_ipv4_payload("10.99.1.112", "10.99.2.113", 17, 0x1235, payload, frag_size=24, reverse=True)
    ok_r, out_r = reassemble_ipv4_reference(ooo)
    assert ok_r and out_r == payload


def test_ipv4_tiny_overlap_and_incomplete_timeout_probes():
    payload = bytes(range(40))
    tiny = fragment_ipv4_payload("10.99.1.112", "10.99.2.113", 6, 0x2001, payload, frag_size=8)
    assert len(tiny) == 5
    assert len(tiny[0]) == 28  # 20 B IPv4 + 8 B tiny first fragment

    ovl = fragment_ipv4_payload("10.99.1.112", "10.99.2.113", 17, 0x2002, payload, frag_size=16, overlap_bytes=8)
    # Offsets must overlap: 0, 8, 16, 24
    offs = [(struct.unpack("!H", p[6:8])[0] & 0x1FFF) * 8 for p in ovl]
    assert offs[:3] == [0, 8, 16]

    incomplete = fragment_ipv4_payload("10.99.1.112", "10.99.2.113", 17, 0x2003, payload, frag_size=16, drop_last=True)
    ok, _ = reassemble_ipv4_reference(incomplete)
    assert not ok


def test_ipv6_fragment_headers_and_overlap():
    payload = bytes(range(64))
    frags = fragment_ipv6_payload("fd99:1::112", "fd99:2::113", 17, 0xAABBCCDD, payload, frag_size=24)
    assert len(frags) == 3
    for idx, pkt in enumerate(frags):
        assert pkt[6] == 44  # IPv6 Fragment Extension Header
        nh, _res, off_m, ident = struct.unpack("!BBHI", pkt[40:48])
        assert nh == 17
        assert ident == 0xAABBCCDD
        assert (off_m >> 3) * 8 == idx * 24
        assert bool(off_m & 1) == (idx < len(frags) - 1)

    ovl = fragment_ipv6_payload("fd99:1::112", "fd99:2::113", 17, 0x11223344, payload, frag_size=16, overlap_bytes=8)
    offs = [(struct.unpack("!H", p[42:44])[0] >> 3) * 8 for p in ovl]
    assert offs[:3] == [0, 8, 16]
