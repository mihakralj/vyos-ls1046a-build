"""F-359: count finished nftables commits in struct netns_nftables.

nf_tables_commit() moves base_seq and gencursor before it applies chain
policies and, on 6.18, before nft_set_commit_update() publishes interval sets
(7.x publishes them first), so a change of either does not prove that the new
rules decide packets. Add nft.commits, stored with release semantics after
the last of these steps, just before the commit is announced.
WireGuard's receive offload polls it: once it has changed and a grace period
has passed, no packet is still judged by the old rules.

Idempotent; count-gated anchors.
"""

import sys
from pathlib import Path

MARK = "F-359"
EDITS = {
    Path("include/net/netns/nftables.h"): [
        (
            "\tu8\t\t\tgencursor;\n",
            ("\tu8\t\t\tgencursor;\n"
            "\tunsigned int\t\tcommits;\t/* F-359: rulesets fully in use */\n"),
            "commit counter",
        ),
    ],
    Path("net/netfilter/nf_tables_api.c"): [
        (
            "\tnft_commit_notify(net, NETLINK_CB(skb).portid);\n",
            ("\t/* F-359: rules, policies and sets are all switched now.  Pairs\n"
            "\t * with the smp_load_acquire() in wgfp_ruleset_poll(). */\n"
            "\tsmp_store_release(&net->nft.commits, net->nft.commits + 1);\n"
            "\n"
            "\tnft_commit_notify(net, NETLINK_CB(skb).portid);\n"),
            "count the commit after its last step",
        ),
        (
            ("\t\tif (restart)\n"
            "\t\t\tgoto again;\n"
            "\t}\n"
            "\tnft_gc_seq_end(nft_net, gc_seq);\n"),
            ("\t\tif (restart)\n"
            "\t\t\tgoto again;\n"
            "\t\t/* F-359: an owner-bound table's hooks are gone too. */\n"
            "\t\tsmp_store_release(&net->nft.commits, net->nft.commits + 1);\n"
            "\t}\n"
            "\tnft_gc_seq_end(nft_net, gc_seq);\n"),
            "count owner-bound table release on NETLINK_URELEASE",
        ),
    ],
}


def replace_once(source: str, old: str, new: str, label: str) -> str:
    count = source.count(old)
    if count != 1:
        raise ValueError(f"{label}: expected one anchor, found {count}")
    return source.replace(old, new, 1)


def apply(root: Path) -> None:
    sources = {rel: (root / rel).read_text() for rel in EDITS}
    if all(MARK in text for text in sources.values()):
        print(f"### {MARK}: already applied")
        return
    if any(MARK in text for text in sources.values()):
        raise ValueError(f"partial {MARK} application detected")
    for rel, changes in EDITS.items():
        for old, new, label in changes:
            sources[rel] = replace_once(sources[rel], old, new, f"{rel.name}: {label}")
    for rel, text in sources.items():
        (root / rel).write_text(text)
    print(f"### {MARK}: nftables commit counter applied")


if __name__ == "__main__":
    try:
        apply(Path(sys.argv[1]) if len(sys.argv) > 1 else Path.cwd())
    except (FileNotFoundError, ValueError) as exc:
        print(f"### {MARK}: FATAL: {exc}", file=sys.stderr)
        sys.exit(1)
