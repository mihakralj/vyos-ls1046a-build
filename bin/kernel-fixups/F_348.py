"""F-348: Fold hardware-offloaded flow statistics into logical upper netdevs
(802.1Q VLAN, PPPoE, bridge) via dev_get_stats().

Board patch 0171 wired dpaa_get_offload_stats() only into dpaa_get_stats64()
(physical DPAA ports eth0..eth4). Logical upper interfaces (eth3.10, pppoeN,
brN) use their own ndo_get_stats64 / pcpu_sw_netstats implementations in
modular drivers (8021q.ko, ppp_generic.ko, bridge.ko) whose per-CPU u64_stats
seqlocks are single-writer.

Export dpaa_accumulate_offload_stats(dev, storage) from built-in dpaa_eth.c
(skipping physical DPAA ports, which already fold in dpaa_get_stats64(), and
IFF_BONDING masters, whose bond_get_stats() already sums slave dev_get_stats())
and invoke it at the tail of dev_get_stats() in net/core/dev.c.

Applies after F-347. Idempotent; count-gated anchors.
"""

import sys

MARK = "F-348"

DPAA_FO_H = "include/linux/fsl/dpaa_flow_offload.h"
DPAA_ETH_C = "drivers/net/ethernet/freescale/dpaa/dpaa_eth.c"
NET_DEV_C = "net/core/dev.c"

DPAA_FO_H_EDITS = [
    (
        "add dpaa_accumulate_offload_stats declaration under IS_BUILTIN(CONFIG_FSL_DPAA_ETH)",
        "#endif\n"
        "\n"
        "#if IS_ENABLED(CONFIG_DPAA_HW_CEETM)\n",
        "#endif\n"
        "\n"
        "/* F-348: fold silicon-offloaded counters into logical upper netdevs */\n"
        "#if IS_BUILTIN(CONFIG_FSL_DPAA_ETH)\n"
        "void dpaa_accumulate_offload_stats(struct net_device *net_dev,\n"
        "\t\t\t\t   struct rtnl_link_stats64 *s);\n"
        "#else\n"
        "static inline void dpaa_accumulate_offload_stats(struct net_device *net_dev,\n"
        "\t\t\t\t\t\t struct rtnl_link_stats64 *s)\n"
        "{\n"
        "}\n"
        "#endif\n"
        "\n"
        "#if IS_ENABLED(CONFIG_DPAA_HW_CEETM)\n",
    ),
]

DPAA_ETH_C_EDITS = [
    (
        "export dpaa_accumulate_offload_stats in dpaa_eth.c",
        "static void dpaa_get_offload_stats(struct net_device *net_dev,\n"
        "\t\t\t\t   struct rtnl_link_stats64 *s)\n"
        "{\n"
        "\tconst struct dpaa_flow_offload_ops *ops;\n"
        "\n"
        "\trcu_read_lock();\n"
        "\tops = rcu_dereference(dpaa_fo_ops_slot);\n"
        "\tif (ops && ops->offload_stats)\n"
        "\t\tops->offload_stats(net_dev, s);\n"
        "\trcu_read_unlock();\n"
        "}\n",
        "static const struct net_device_ops dpaa_ops;\n"
        "\n"
        "static void dpaa_get_offload_stats(struct net_device *net_dev,\n"
        "\t\t\t\t   struct rtnl_link_stats64 *s)\n"
        "{\n"
        "\tconst struct dpaa_flow_offload_ops *ops;\n"
        "\n"
        "\trcu_read_lock();\n"
        "\tops = rcu_dereference(dpaa_fo_ops_slot);\n"
        "\tif (ops && ops->offload_stats)\n"
        "\t\tops->offload_stats(net_dev, s);\n"
        "\trcu_read_unlock();\n"
        "}\n"
        "\n"
        "/* F-348: fold hardware-offloaded stats into non-DPAA logical netdevs\n"
        " * (VLAN, PPPoE, bridge). Skips physical DPAA ports (already folded in\n"
        " * dpaa_get_stats64()) and bonding masters (bond_get_stats() sums slaves).\n"
        " */\n"
        "void dpaa_accumulate_offload_stats(struct net_device *net_dev,\n"
        "\t\t\t\t   struct rtnl_link_stats64 *s)\n"
        "{\n"
        "\tif (!net_dev || !s || !net_eq(dev_net(net_dev), &init_net))\n"
        "\t\treturn;\n"
        "\tif (net_dev->netdev_ops == &dpaa_ops)\n"
        "\t\treturn;\n"
        "\tif (netif_is_bond_master(net_dev))\n"
        "\t\treturn;\n"
        "\tdpaa_get_offload_stats(net_dev, s);\n"
        "}\n"
        "EXPORT_SYMBOL_GPL(dpaa_accumulate_offload_stats);\n",
    ),
]

NET_DEV_C_EDITS = [
    (
        "include dpaa_flow_offload.h in net/core/dev.c",
        "#include <linux/netdevice.h>\n",
        "#include <linux/netdevice.h>\n"
        "#if IS_BUILTIN(CONFIG_FSL_DPAA_ETH)\n"
        "#include <linux/fsl/dpaa_flow_offload.h>\n"
        "#endif\n",
    ),
    (
        "call dpaa_accumulate_offload_stats in dev_get_stats",
        "\t\tfor_each_possible_cpu(i) {\n"
        "\t\t\tcore_stats = per_cpu_ptr(p, i);\n"
        "\t\t\tstorage->rx_dropped += READ_ONCE(core_stats->rx_dropped);\n"
        "\t\t\tstorage->tx_dropped += READ_ONCE(core_stats->tx_dropped);\n"
        "\t\t\tstorage->rx_nohandler += READ_ONCE(core_stats->rx_nohandler);\n"
        "\t\t\tstorage->rx_otherhost_dropped += READ_ONCE(core_stats->rx_otherhost_dropped);\n"
        "\t\t}\n"
        "\t}\n"
        "\treturn storage;\n"
        "}\n"
        "EXPORT_SYMBOL(dev_get_stats);\n",
        "\t\tfor_each_possible_cpu(i) {\n"
        "\t\t\tcore_stats = per_cpu_ptr(p, i);\n"
        "\t\t\tstorage->rx_dropped += READ_ONCE(core_stats->rx_dropped);\n"
        "\t\t\tstorage->tx_dropped += READ_ONCE(core_stats->tx_dropped);\n"
        "\t\t\tstorage->rx_nohandler += READ_ONCE(core_stats->rx_nohandler);\n"
        "\t\t\tstorage->rx_otherhost_dropped += READ_ONCE(core_stats->rx_otherhost_dropped);\n"
        "\t\t}\n"
        "\t}\n"
        "#if IS_BUILTIN(CONFIG_FSL_DPAA_ETH)\n"
        "\t/* F-348: fold FDO hardware-offloaded stats into logical interfaces */\n"
        "\tdpaa_accumulate_offload_stats(dev, storage);\n"
        "#endif\n"
        "\treturn storage;\n"
        "}\n"
        "EXPORT_SYMBOL(dev_get_stats);\n",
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
    apply_one(DPAA_FO_H, DPAA_FO_H_EDITS)
    apply_one(DPAA_ETH_C, DPAA_ETH_C_EDITS)
    apply_one(NET_DEV_C, NET_DEV_C_EDITS)


if __name__ == "__main__":
    main()
