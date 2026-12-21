#!/usr/bin/env python3
"""Characterize flowtable handling of unsettled hardware ownership."""

import argparse
import os
from pathlib import Path
import shlex
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests/dut/nf_flow_withdrawal.c"


def section(source, start, end):
    first = source.index(start)
    last = source.index(end, first)
    return source[first:last]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel_source", type=Path)
    parser.add_argument("--characterize", action="store_true",
                        help="report an open gate without returning failure")
    args = parser.parse_args()

    netfilter = args.kernel_source / "net/netfilter"
    offload = (netfilter / "nf_flow_table_offload.c").read_text()
    ip = (netfilter / "nf_flow_table_ip.c").read_text()
    core = (netfilter / "nf_flow_table_core.c").read_text()
    nft = (netfilter / "nf_tables_api.c").read_text()
    rhashtable = (args.kernel_source / "lib/rhashtable.c").read_text()
    fdo = (ROOT / "kernel/fdo/oot-modules/fdo/fdo_flow_offload.c").read_text()
    parts = (
        section(offload, "static void nf_flow_offload_init(",
                "static void flow_offload_hw_close_fixup("),
        section(offload, "static void flow_offload_hw_close_fixup(",
                "static void flow_offload_tuple_stats("),
        section(offload, "static void flow_offload_work_handler(",
                "static void flow_offload_queue_work("),
        section(ip, "static bool nf_flow_hw_record_live(",
                "static void nf_flow_nat_ip_tcp("),
        section(core, "static void nf_flow_offload_gc_step(",
                "void nf_flow_table_gc_run("),
        section(core, "void nf_flow_table_gc_run(",
                "static void nf_flow_offload_work_gc("),
    )
    destroy_parts = (
        section(offload, "void nf_flow_table_offload_flush_cleanup(",
                "static int nf_flow_table_block_setup("),
        section(rhashtable, "void rhashtable_destroy(",
                "EXPORT_SYMBOL_GPL(rhashtable_destroy);"),
        section(core, "static bool nf_flow_tuple_uses_dev(",
                "void nf_flow_table_gc_cleanup("),
        section(core, "static void flow_offload_quarantine_rcu(",
                "EXPORT_SYMBOL_GPL(nf_flow_table_free);"),
        section(nft, "static void nf_tables_flowtable_destroy(",
                "static int nf_tables_fill_gen_info("),
    )

    with tempfile.TemporaryDirectory(prefix="nf-flow-withdrawal-") as directory:
        work = Path(directory)
        (work / "nf_flow_withdrawal_body.h").write_text("\n".join(parts))
        (work / "nf_flow_destroy_body.h").write_text("\n".join(destroy_parts))
        echo_start = fdo.index(" * T-M6-8 FIX:")
        echo = section(fdo[echo_start:], "\n\tif (have_meta_iif) {",
                       "\n\t/*\n\t * T-M6-8b: re-resolve egress_dev")
        (work / "fdo_echo_filter_body.h").write_text(echo)
        dedup = section(fdo, "\n\t{\n\t\tstruct fdo_flow *existing;",
                        "\n\t/*\n\t * T-M6-A3: claim ownership")
        (work / "fdo_dedup_body.h").write_text(dedup)
        delay = section(fdo, "static bool fdo_offload_too_young(",
                        "\n/*\n * S6 static volume gate")
        (work / "fdo_delay_body.h").write_text(delay)
        replace = section(fdo, "static int fdo_flow_offload_replace(",
                          "\nstatic int fdo_flow_offload_destroy(")
        retained = section(fdo, "static int fdo_flow_retained_owner(",
                           "\n}") + "\n}\n"
        (work / "fdo_retained_body.h").write_text(retained)
        retained_start = replace.index("\n\trc = fdo_flow_retained_owner(t, f);")
        delay_start = replace.index("\n\tif (fdo_offload_too_young(")
        if retained_start >= delay_start:
            raise RuntimeError("FDO retained-owner check must precede the delay")
        delay_end = replace.index("\n\t}", delay_start) + len("\n\t}")
        early_delay = replace[retained_start:delay_end]
        if not delay_end <= replace.index(echo) < replace.index(dedup):
            raise RuntimeError("FDO REPLACE ordering changed; update the harness")
        destroy = section(fdo, "static int fdo_flow_offload_destroy(",
                          "\n/*\n * T-M8-3:")
        if destroy.index("xa_erase(&fdo_offload_first_seen") > destroy.index(
                "fdo_flow_gen_tombstone("):
            raise RuntimeError("FDO DESTROY ordering changed; update the harness")
        (work / "fdo_early_delay_body.h").write_text(early_delay)
        binary = work / "nf-flow-withdrawal"
        subprocess.run(
            [*shlex.split(os.environ.get("HOSTCC", "cc")),
             "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
             "-Wno-unused-parameter", "-I", str(work), str(HARNESS),
             "-o", str(binary)],
            check=True,
        )
        command = [str(binary)]
        if args.characterize:
            command.append("--characterize")
        return subprocess.run(command, check=False, timeout=30).returncode


if __name__ == "__main__":
    raise SystemExit(main())
