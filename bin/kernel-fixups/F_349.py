"""F-349: Implement .ndo_fill_forward_path = bond_fill_forward_path in
drivers/net/bonding/bond_main.c for hardware flowtable offload over Linux bond
interfaces (802.3ad LACP, balance-xor, active-backup, balance-rr).

Mainline bonding lacks .ndo_fill_forward_path, causing nf_flow_table_path.c's
dev_fill_forward_path() walk to stop at bondN rather than resolving an active
lower slave netdev (and preserving bondN->dev_addr as info.h_source).

Resolves an active TX-capable slave under RCU:
  - BOND_MODE_ACTIVEBACKUP: bond_xmit_activebackup_slave_get(bond)
  - BOND_MODE_8023AD / BOND_MODE_XOR: deterministic L2 XOR hash over
    ctx->daddr and bond->dev->dev_addr across bond->usable_slaves
  - BOND_MODE_ROUNDROBIN: per-flow round-robin across bond->usable_slaves
  - BOND_MODE_BROADCAST / TLB / ALB: returns -EOPNOTSUPP (software fallback)

Applies after F-348. Idempotent; count-gated anchors.
"""

import sys

MARK = "F-349"
BOND_MAIN_C = "drivers/net/bonding/bond_main.c"

BOND_EDITS = [
    (
        "implement bond_fill_forward_path and wire into bond_netdev_ops",
        "static const struct net_device_ops bond_netdev_ops = {\n",
        "/* F-349: resolve active slave for nf_flow_table hardware offload */\n"
        "static int bond_fill_forward_path(struct net_device_path_ctx *ctx,\n"
        "\t\t\t\t  struct net_device_path *path)\n"
        "{\n"
        "\tstruct net_device *bond_dev = (struct net_device *)ctx->dev;\n"
        "\tstruct bonding *bond = netdev_priv(bond_dev);\n"
        "\tstruct bond_up_slave *slaves;\n"
        "\tstruct slave *slave = NULL;\n"
        "\tunsigned int count;\n"
        "\tu32 hash;\n"
        "\n"
        "\trcu_read_lock();\n"
        "\tswitch (BOND_MODE(bond)) {\n"
        "\tcase BOND_MODE_ACTIVEBACKUP:\n"
        "\t\tslave = bond_xmit_activebackup_slave_get(bond);\n"
        "\t\tbreak;\n"
        "\tcase BOND_MODE_8023AD:\n"
        "\tcase BOND_MODE_XOR:\n"
        "\t\tslaves = rcu_dereference(bond->usable_slaves);\n"
        "\t\tcount = slaves ? READ_ONCE(slaves->count) : 0;\n"
        "\t\tif (count) {\n"
        "\t\t\thash = ctx->daddr[5] ^ bond_dev->dev_addr[5] ^\n"
        "\t\t\t       ((u32)(ctx->daddr[4] ^ bond_dev->dev_addr[4]) << 8);\n"
        "\t\t\tslave = slaves->arr[hash % count];\n"
        "\t\t}\n"
        "\t\tbreak;\n"
        "\tcase BOND_MODE_ROUNDROBIN:\n"
        "\t\tslaves = rcu_dereference(bond->usable_slaves);\n"
        "\t\tcount = slaves ? READ_ONCE(slaves->count) : 0;\n"
        "\t\tif (count && bond->rr_tx_counter) {\n"
        "\t\t\thash = this_cpu_inc_return(*bond->rr_tx_counter);\n"
        "\t\t\tslave = slaves->arr[hash % count];\n"
        "\t\t}\n"
        "\t\tbreak;\n"
        "\tdefault:\n"
        "\t\trcu_read_unlock();\n"
        "\t\treturn -EOPNOTSUPP;\n"
        "\t}\n"
        "\n"
        "\tif (!slave || !bond_slave_can_tx(slave)) {\n"
        "\t\trcu_read_unlock();\n"
        "\t\treturn -ENODEV;\n"
        "\t}\n"
        "\n"
        "\tpath->type = DEV_PATH_ETHERNET;\n"
        "\tpath->dev = ctx->dev;\n"
        "\tctx->dev = slave->dev;\n"
        "\trcu_read_unlock();\n"
        "\treturn 0;\n"
        "}\n"
        "\n"
        "static const struct net_device_ops bond_netdev_ops = {\n"
        "\t.ndo_fill_forward_path\t= bond_fill_forward_path,\n",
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
    apply_one(BOND_MAIN_C, BOND_EDITS)


if __name__ == "__main__":
    main()
