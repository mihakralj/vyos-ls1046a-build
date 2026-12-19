# W3-3 (`G11` / `#24`): 6in4 (`sit`) & 4in6 (`ip6_tnl`) Tunnel Offload Specification

**Status: Soft-parser arena budget validator, `INSERT_L3_HDR` (`0x44`) / `REMOVE_FIRST_IP_HDR` (`0x19`) host encoders, and dynamic-DF/nesting refusal tests landed; silicon bring-up gated on cold device A (prefer `trixie` `7.4` `struct flow_offload_tunnel` first).**

## 1. Owned Soft-Parser Arena (`T-M6-SP1` / `T-M6-SP2`)

- **Total budget:** `1984` bytes in FMan parser code RAM (`FMPR_RPIMAC` `0x01AC7844`).
- **Load invariant (`F-266`):** Never write parser code RAM while `PEN=1`; always execute `PEN 1→0` → wait `PSTAT=0` → load → `PEN 0→1`, and write `$nia` (RA bytes 93–95) on punt/redirect.
- **Non-overlapping arena reservations:**
  1. `0x40..0xc7` (`136` bytes): existing `F-266`/`F-334` shared control-punt image (TCP SYN/FIN/RST + IPv4 options + IPv6 Hop-by-Hop).
  2. `0x100..0x27f`: per-port `F-332` RSS punt bytecode (`10` words/port).
  3. Contiguous tunnel soft-parser slots (`>= 0x280`, strictly `< 1984`):
     - `6in4` (`sit`): IPv4 `proto == 0x29` hook advancing parse offset into inner IPv6 header.
     - `4in6` (`ip6_tnl`): IPv6 `nexthdr == 0x04` hook advancing parse offset into inner IPv4 header.

## 2. Encap / Decap & Fail-Closed Limits

- **Encap (`INSERT_L3_HDR` `0x44`):** pre-built outer IPv4 (20 B) or IPv6 (40 B) header template. Microcode 210.10.1 does **not** dynamically copy outer DF from inner packets; flows requiring dynamic outer DF, IPv4 options, IPv6 extension headers, or nested tunnels (`tunnel-in-tunnel`) MUST fall back to software (`unsupported_feature`).
- **Decap (`REMOVE_FIRST_IP_HDR` `0x19`):** strips outer IP header, followed by inner TTL/hop-limit decrement (`0x21`/`0x29`) and `INSERT_L2_HDR` (`0x41`).
- **Revocation:** tunnel endpoint route/neighbour change or `sit`/`ip6tnl` netdev down flushes all records referencing that tunnel netdev.
