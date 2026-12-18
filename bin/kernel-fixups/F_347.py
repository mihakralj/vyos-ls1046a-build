"""F-347: FMan 210.10.1 ehash stats/timestamp MURAM big-endian contract &
compile-time layout guards.

In FMan microcode 210.10.1 (en-exthash-lookup.asm), each 320-byte ehash record
carries its 32-byte stats/timestamp extension at record+256:
  +256: __be64 packet_count
  +264: __be64 packet_bytes
  +272: __be32 timestamp
  +276: __be32 reserved
  +280: __be32 timestamp_counter (24-bit MURAM offset of live __be32 timestamp)

When TIMESTAMP_EN (0x0800 in entry flags) is set, the FMan RISC core dereferences
the 24-bit MURAM offset at +280 via big-endian memw.read and writes the 32-bit
word verbatim into DDR at +272 via big-endian memw.write. Any host writer to a
MURAM timestamp slot MUST therefore use big-endian iowrite32be() (never raw
little-endian u32 dereference), and DDR readers at +272 decode with be32_to_cpu().

Defines struct fman_ehash_stats_ext with compile-time static_asserts and
fman_pcd_muram_write_timestamp_be32() / fman_pcd_muram_read_timestamp_be32()
in include/linux/fsl/fman_pcd.h, and uses struct fman_ehash_stats_ext in
fman_pcd.c's fman_pcd_fe_flow_get_stats().

Applies after F-346. Idempotent; count-gated anchors.
"""

import sys

MARK = "F-347"

FMAN_PCD_H = "include/linux/fsl/fman_pcd.h"
FMAN_PCD_C = "drivers/net/ethernet/freescale/fman/fman_pcd.c"

FMAN_PCD_H_EDITS = [
    (
        "include linux/io.h and build_bug.h in fman_pcd.h",
        "#include <linux/types.h>\n",
        "#include <linux/types.h>\n"
        "#include <linux/build_bug.h>\n"
        "#include <linux/io.h>\n",
    ),
    (
        "define struct fman_ehash_stats_ext and BE32 MURAM timestamp helpers",
        "#endif /* __LINUX_FSL_FMAN_PCD_H */",
        "/* F-347: 210.10.1 ehash 320B record stats/timestamp extension at +256.\n"
        " * Microcode reads the 32-bit MURAM slot pointed to by @timestamp_counter\n"
        " * via big-endian memw.read and writes it to @timestamp (+272) via\n"
        " * big-endian memw.write. Host MURAM writers MUST use iowrite32be().\n"
        " */\n"
        "#define FMAN_EHASH_STATS_EXT_OFF\t256U\n"
        "\n"
        "struct fman_ehash_stats_ext {\n"
        "\t__be64 packet_count;\n"
        "\t__be64 packet_bytes;\n"
        "\t__be32 timestamp;\n"
        "\t__be32 reserved;\n"
        "\t__be32 timestamp_counter;\n"
        "\t__be32 pad;\n"
        "};\n"
        "static_assert(sizeof(struct fman_ehash_stats_ext) == 32);\n"
        "static_assert(FMAN_EHASH_STATS_EXT_OFF +\n"
        "\t      offsetof(struct fman_ehash_stats_ext, timestamp) == 272);\n"
        "static_assert(FMAN_EHASH_STATS_EXT_OFF +\n"
        "\t      offsetof(struct fman_ehash_stats_ext, timestamp_counter) == 280);\n"
        "\n"
        "static inline void fman_pcd_muram_write_timestamp_be32(void __iomem *slot,\n"
        "\t\t\t\t\t\t       u32 ts_host)\n"
        "{\n"
        "\tiowrite32be(ts_host, slot);\n"
        "}\n"
        "\n"
        "static inline u32 fman_pcd_muram_read_timestamp_be32(const void __iomem *slot)\n"
        "{\n"
        "\treturn ioread32be(slot);\n"
        "}\n"
        "\n"
        "#endif /* __LINUX_FSL_FMAN_PCD_H */",
    ),
]

FMAN_PCD_C_EDITS = [
    (
        "decode stats via struct fman_ehash_stats_ext in fman_pcd_fe_flow_get_stats",
        "\t\t/* Order the counter loads after the DMA writer's stores. */\n"
        "\t\tdma_rmb();\n"
        "\t\tif (packets)\n"
        "\t\t\t*packets = be64_to_cpu(*(const __be64 *)(r + 256));\n"
        "\t\tif (bytes)\n"
        "\t\t\t*bytes = be64_to_cpu(*(const __be64 *)(r + 264));\n"
        "\t\tif (timestamp)\n"
        "\t\t\t*timestamp = be32_to_cpu(*(const __be32 *)(r + 272));\n",
        "\t\tconst struct fman_ehash_stats_ext *st =\n"
        "\t\t\t(const struct fman_ehash_stats_ext *)(r + FMAN_EHASH_STATS_EXT_OFF);\n"
        "\n"
        "\t\t/* F-347: Order the counter loads after the DMA writer's stores. */\n"
        "\t\tdma_rmb();\n"
        "\t\tif (packets)\n"
        "\t\t\t*packets = be64_to_cpu(st->packet_count);\n"
        "\t\tif (bytes)\n"
        "\t\t\t*bytes = be64_to_cpu(st->packet_bytes);\n"
        "\t\tif (timestamp)\n"
        "\t\t\t*timestamp = be32_to_cpu(st->timestamp);\n",
    ),
]


def apply_one(path: str, edits: list[tuple[str, str, str]]) -> None:
    try:
        with open(path) as f:
            s = f.read()
    except FileNotFoundError:
        print(f"### {MARK}: FATAL: {path} not found")
        sys.exit(1)

    if MARK in s:
        for name, _old, new in edits:
            if new not in s:
                print(f"### {MARK}: FATAL: marker present in {path} but '{name}' missing")
                sys.exit(1)
        print(f"### {MARK}: {path} already applied")
        return

    for name, old, new in edits:
        n = s.count(old)
        if n != 1:
            print(f"### {MARK}: FATAL: '{name}' in {path} matched {n} times (expected 1)")
            sys.exit(1)
        s = s.replace(old, new, 1)

    with open(path, "w") as f:
        f.write(s)
    print(f"### {MARK}: applied {len(edits)} edit(s) to {path}")


def main() -> None:
    apply_one(FMAN_PCD_H, FMAN_PCD_H_EDITS)
    apply_one(FMAN_PCD_C, FMAN_PCD_C_EDITS)


if __name__ == "__main__":
    main()
