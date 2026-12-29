#!/usr/bin/env python3
"""Host gate for Priority 1 nf_flow_table DIRECT dst_check, fencing, and revocation."""

import argparse
import os
import shlex
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HARNESS = ROOT / "tests/dut/nf_flow_revocation.c"
ROUTE_HARNESS = ROOT / "tests/dut/nft_flow_route_xfrm.c"


def section(source, start, end):
    first = source.index(start)
    last = source.index(end, first)
    return source[first:last]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kernel_source", type=Path)
    parser.add_argument("--sanitize", action="store_true",
                        help="compile with AddressSanitizer + UBSan")
    args = parser.parse_args()

    netfilter = args.kernel_source / "net/netfilter"
    hdr = (args.kernel_source / "include/net/netfilter/nf_flow_table.h").read_text()
    core = (netfilter / "nf_flow_table_core.c").read_text()
    ip = (netfilter / "nf_flow_table_ip.c").read_text()
    offload = (netfilter / "nf_flow_table_offload.c").read_text()
    nft = (netfilter / "nft_flow_offload.c").read_text()
    path = (netfilter / "nf_flow_table_path.c").read_text()

    # Structural assertions on the kernel source itself (fail on unpatched 6.18.62).
    tuple_def = section(hdr, "struct flow_offload_tuple {", "\n};")
    union_start = tuple_def.rindex("\tunion {")
    if "*dst_cache;" not in tuple_def[:union_start]:
        raise SystemExit("FAIL: struct flow_offload_tuple still hides dst_cache inside union")
    if "dst_cookie;" not in tuple_def[:union_start]:
        raise SystemExit("FAIL: struct flow_offload_tuple still hides dst_cookie inside union")
    if "static inline bool nf_flow_dst_check(" not in hdr:
        raise SystemExit("FAIL: nf_flow_dst_check() not shared in nf_flow_table.h")
    if "bool nf_flow_admission_fenced(" not in hdr:
        raise SystemExit("FAIL: nf_flow_admission_fenced() missing from nf_flow_table.h")
    if "void nf_flow_table_fence_begin(" not in hdr or \
       "void nf_flow_table_fence_end(" not in hdr:
        raise SystemExit("FAIL: nf_flow_table_fence_begin/end missing from nf_flow_table.h")
    if "int nf_flow_table_revoke_match(" not in hdr or \
       "int nf_flow_table_revoke_all(" not in hdr:
        raise SystemExit("FAIL: nf_flow_table_revoke_match/all missing from nf_flow_table.h")
    if "static inline bool nf_flow_dst_check(" in ip:
        raise SystemExit("FAIL: nf_flow_table_ip.c still defines its own XMIT_DIRECT-skipping nf_flow_dst_check()")

    nft_eval = section(nft, "static void nft_flow_offload_eval(", "\nstatic int nft_flow_offload_validate(")
    if "nf_flow_admission_fenced()" not in nft_eval:
        raise SystemExit("FAIL: nft_flow_offload_eval() missing fast-path nf_flow_admission_fenced() check")
    if nft_eval.index("nf_flow_admission_fenced()") > nft_eval.index("nft_flow_route("):
        raise SystemExit("FAIL: nft_flow_offload_eval() must check nf_flow_admission_fenced() before nft_flow_route()")

    dst_check_fn = section(hdr, "static inline bool nf_flow_dst_check(", "\n}") + "\n}\n"
    if "nf_flow_dst_revalidate(tuple, dst)" not in dst_check_fn or \
       "bool nf_flow_dst_revalidate(" not in core:
        raise SystemExit("FAIL: a stale IPv4 dst is not revalidated (nf_flow_dst_revalidate missing): "
                         "every link, MTU or address change re-learns all flows")
    if "static bool nf_flow_fib4_iif_rules(" not in core:
        raise SystemExit("FAIL: revalidation ignores policy rules that match the input interface")
    if "rule->iifname[0] || rule->oifname[0]" not in core:
        raise SystemExit("FAIL: revalidation ignores policy rules that match the output interface")
    route_start = "static struct dst_entry *nft_flow_route_policy(" \
        if "static struct dst_entry *nft_flow_route_policy(" in path else "int nft_flow_route("
    route_fn = section(path, route_start, "\nEXPORT_SYMBOL_GPL(nft_flow_route);")
    if "bool nf_flow_snat_policy_free(" in core:
        route_fn = section(core, "bool nf_flow_snat_policy_free(", "\n}\n") + "\n}\n\n" + route_fn
    if "xfrm_lookup(" not in route_fn:
        raise SystemExit("FAIL: nft_flow_route() builds the other direction's route without IPsec "
                         "policy: a flow re-created after a policy insert forwards in plaintext")
    if "nf_flow_snat_policy_free(" not in route_fn.split("int nft_flow_route(")[-1]:
        raise SystemExit("FAIL: nft_flow_route() ignores IPsec policy on NAT-translated keys")
    revalidate_fn = section(core, "bool nf_flow_dst_revalidate(", "\nEXPORT_SYMBOL_GPL(nf_flow_dst_revalidate);")
    if "nf_flow_snat_policy_free(" not in revalidate_fn:
        raise SystemExit("FAIL: nf_flow_dst_revalidate() ignores IPsec policy on NAT-translated keys")
    fill_route = section(core, "static struct dst_entry *nft_route_dst_fetch(", "\nvoid flow_offload_route_init(")
    free_fns = section(core, "static void flow_offload_route_release(", "\nstatic u32 flow_offload_hash(")
    add_del_fns = section(core, "int flow_offload_add(", "\nvoid flow_offload_teardown(")
    gc_fn = section(core, "static void nf_flow_offload_gc_step(", "\nvoid nf_flow_table_gc_run(")
    cleanup_fn = section(core, "static bool nf_flow_tuple_uses_dev(", "\nvoid nf_flow_table_gc_cleanup(")
    revoke_fns = section(core, "void nf_flow_table_fence_begin(", "\nstatic void flow_offload_quarantine_rcu(")
    quarantine_fn = section(core, "static void flow_offload_quarantine_rcu(", "\nstatic void nf_flow_table_free_step(")
    work_fns = (
        section(offload, "static void flow_offload_work_add(", "\nstatic void flow_offload_hw_close_fixup(")
        + "\n"
        + section(offload, "static void flow_offload_work_handler(", "\nstatic void flow_offload_queue_work(")
        + "\n"
        + section(offload, "static struct flow_offload_work *\nnf_flow_offload_work_alloc(",
                  "\nstatic bool nf_flow_offload_unsupported("
                  if "\nstatic bool nf_flow_offload_unsupported(" in offload
                  else "\nvoid nf_flow_offload_add(")
    )

    with tempfile.TemporaryDirectory(prefix="nf-flow-revocation-") as directory:
        work = Path(directory)
        (work / "nf_revalidate.h").write_text(revalidate_fn)
        (work / "nf_dst_check.h").write_text(dst_check_fn)
        (work / "nf_fill_route.h").write_text(fill_route)
        (work / "nf_free_fns.h").write_text(free_fns)
        (work / "nf_add_del.h").write_text(add_del_fns)
        (work / "nf_gc_step.h").write_text(gc_fn)
        (work / "nf_do_cleanup.h").write_text(cleanup_fn)
        (work / "nf_revoke_fns.h").write_text(revoke_fns)
        (work / "nf_quarantine_fn.h").write_text(quarantine_fn)
        (work / "nf_work_fns.h").write_text(work_fns)
        (work / "nft_flow_route.h").write_text(route_fn)

        first_binary = work / "nf-flow-revocation"
        cflags = [
            "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
            "-Wno-unused-parameter", "-Wno-unused-function",
        ]
        if args.sanitize:
            cflags += ["-fsanitize=address,undefined", "-fno-omit-frame-pointer"]
        rc = 0
        for harness, binary in ((HARNESS, first_binary), (ROUTE_HARNESS, work / "nft-flow-route-xfrm")):
            subprocess.run(
                [*shlex.split(os.environ.get("HOSTCC", "cc")),
                 *cflags, "-I", str(work), str(harness), "-o", str(binary)],
                check=True,
            )
            rc = rc or subprocess.run([str(binary)], check=False, timeout=30).returncode
        return rc


if __name__ == "__main__":
    raise SystemExit(main())
