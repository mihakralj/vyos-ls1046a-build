"""F-334: Punt IPv4 packets with IP options (hlen != 5) and IPv6 Hop-by-Hop (nexthdr == 0).

Updates F-266's shared soft-parser image at parser byte 0x040 (label 0x020)
with the vendor `fmc --sp_only -t 0x20` compilation of the updated
specs/reference/ask2-sp/ctl_punt.xml (we-are-mono/ASK A473, commit 30c3b20854):

  - IPv4 HXS (slot 5, label 0x033): punt TTL <= 1 OR ipv4.hlen != 5
  - IPv6 HXS (slot 6, label 0x04b): punt hop limit <= 1 OR ipv6.nexthdr == 0
  - TCP HXS  (slot 10, label 0x020): unchanged fallback stub (F-332 handles
    per-port 4-core RSS TCP punt in the [0x100..0x7fc] arena).

The new checks share the TTL HXS routines, so ask.ko's ttl_punt parameter
(FMAN_PCD_PUNT_TTL) arms and disarms them together with the TTL punt.

Size grows from 30 words (118B+pad, 0x040..0x0b7) to 34 words (134B+pad,
0x040..0x0c7), staying 56 bytes clear of F-323's parser arena at 0x100.

Must run after F-266. Idempotent; count-gated anchors.
"""

import sys

PCD_C = "drivers/net/ethernet/freescale/fman/fman_pcd.c"
MARK = "F-334"

OLD_CODE = """\
static const u32 fman_pcd_punt_code[] = {
\t0x0000b78a, 0x00da0007, 0x00000000, 0x00004031,
\t0x0000095f, 0x00020050, 0x094f0002, 0x00500001,
\t0x1bff0001, 0x1bfe0000, 0xa38e403c, 0x00010000,
\t0xa38e403c, 0x00001843, 0x095f0002, 0x0050094f,
\t0x00020050, 0x1bff0001, 0x1bfe0001, 0x1bfe0000,
\t0x9f8e4050, 0x00010000, 0x9f8e4050, 0x00001857,
\t0x095f0002, 0x0050094f, 0x00020050, 0x1bff0001,
\t0x1bfe0001, 0x1bfe0000,
};"""

NEW_CODE = """\
/* F-334: fmc --sp_only -t 0x20 of specs/reference/ask2-sp/ctl_punt.xml
 * (34 words, 0x040..0x0c7 < 0x100): adds IPv4 hlen!=5 and IPv6 nexthdr==0. */
static const u32 fman_pcd_punt_code[] = {
\t0x0000b78a, 0x00da0007, 0x00000000, 0x00004031,
\t0x0000095f, 0x00020050, 0x094f0002, 0x00500001,
\t0x1bff0001, 0x1bfe0000, 0xa38e4040, 0x00010000,
\t0xa38e4040, 0x00000000, 0x83865040, 0x00051847,
\t0x095f0002, 0x0050094f, 0x00020050, 0x1bff0001,
\t0x1bfe0001, 0x1bfe0000, 0x9f8e4058, 0x00010000,
\t0x9f8e4058, 0x00000000, 0x9b8e4058, 0x0000185f,
\t0x095f0002, 0x0050094f, 0x00020050, 0x1bff0001,
\t0x1bfe0001, 0x1bfe0000,
};"""

OLD_HXS = "\t{ FMAN_PCD_PUNT_TTL, 6, 0x047 },\t/* IPv6 HXS, pmda+0x30 */\n"
NEW_HXS = "\t{ FMAN_PCD_PUNT_TTL, 6, 0x04b },\t/* F-334: IPv6 HXS, pmda+0x30 */\n"


def main():
    try:
        with open(PCD_C) as f:
            src = f.read()
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {PCD_C} not found")
        return 1

    if MARK in src:
        print(f"### {MARK}: already applied")
        return 0

    for label, old in (("punt_code", OLD_CODE), ("ipv6_hxs_label", OLD_HXS)):
        n = src.count(old)
        if n != 1:
            print(f"### {MARK}: FATAL: {label} found {n} times (expected 1)")
            return 1

    src = src.replace(OLD_CODE, NEW_CODE, 1)
    src = src.replace(OLD_HXS, NEW_HXS, 1)
    with open(PCD_C, "w") as f:
        f.write(src)
    print(f"### {MARK}: updated F-266 soft parser with IPv4 options (hlen!=5) and IPv6 HbH (nexthdr==0) punt")
    return 0


if __name__ == "__main__":
    sys.exit(main())
