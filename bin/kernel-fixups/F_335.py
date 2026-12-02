"""F-335: Fix BMan SGT fragment buffer leak in dpaa_wgfp_fd_release().

dpaa_wgfp_fd_release() previously released only the top-level FD address to
BMan, ignoring qm_fd_sg frames and leaking all scatter-gather data fragment
buffers back to BMan whenever a multi-buffer frame reached a WGFP RX sink or
RX ERN callback.

Delegate to dpaa_fd_release() (which handles both qm_fd_contig and qm_fd_sg
via dpaa_release_sgt_members() + DMA unmap/remap of the SGT page) and guard
against zero-address FDs.

Idempotent; per-edit count-gated.
"""

import sys

DPAA_ETH_C = "drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"
MARK = "F-335"

EDITS = [
    (
        DPAA_ETH_C,
        "dpaa_wgfp_fd_release delegate to dpaa_fd_release for S/G safety",
        "void dpaa_wgfp_fd_release(const struct qm_fd *fd)\n"
        "{\n"
        "\tstruct dpaa_bp *dpaa_bp = dpaa_bpid2pool(fd->bpid);\n"
        "\tstruct bm_buffer bmb;\n"
        "\n"
        "\tif (!dpaa_bp)\n"
        "\t\treturn;\n"
        "\tbmb.data = 0;\n"
        "\tbm_buffer_set64(&bmb, qm_fd_addr(fd));\n"
        "\tdpaa_bman_release(dpaa_bp, &bmb, 1);\n"
        "}\n",
        "/* F-335: release S/G data fragments via dpaa_fd_release() (no BMan leak). */\n"
        "void dpaa_wgfp_fd_release(const struct qm_fd *fd)\n"
        "{\n"
        "\tstruct dpaa_bp *dpaa_bp = dpaa_bpid2pool(fd->bpid);\n"
        "\n"
        "\tif (!dpaa_bp || !qm_fd_addr(fd))\n"
        "\t\treturn;\n"
        "\tdpaa_fd_release(dpaa_bp->priv->net_dev, fd);\n"
        "}\n",
    ),
]


def main():
    paths = list(dict.fromkeys(p for p, _lbl, _old, _new in EDITS))
    srcs = {}
    for path in paths:
        try:
            with open(path) as f:
                srcs[path] = f.read()
        except FileNotFoundError:
            print(f"### {MARK}: FATAL: {path} not found")
            return 1

    applied = []
    pending = []
    missing = []
    for path, label, old, new in EDITS:
        has_new = new in srcs[path]
        old_cnt = srcs[path].count(old)
        if has_new and old_cnt == 0:
            applied.append(label)
        elif not has_new and old_cnt == 1:
            pending.append((path, label, old, new))
        else:
            missing.append(f"{label} in {path} (old_cnt={old_cnt}, has_new={has_new})")

    if missing:
        print(f"### {MARK}: FATAL: anchor mismatch: {'; '.join(missing)}")
        return 1
    if len(applied) == len(EDITS):
        print(f"### {MARK}: already applied")
        return 0
    if applied:
        print(f"### {MARK}: FATAL: partially applied ({', '.join(applied)})")
        return 1

    for path, _label, old, new in pending:
        srcs[path] = srcs[path].replace(old, new, 1)

    for path, src in srcs.items():
        with open(path, "w") as f:
            f.write(src)

    print(f"### {MARK}: delegated dpaa_wgfp_fd_release() to dpaa_fd_release() for S/G safety")
    return 0


if __name__ == "__main__":
    sys.exit(main())
