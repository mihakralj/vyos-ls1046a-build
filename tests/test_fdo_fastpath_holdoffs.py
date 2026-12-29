"""Host contracts for FDO and WGFP fail-closed fast-path hold-offs."""

import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FDO = ROOT / "kernel/fdo/oot-modules/fdo/fdo_flow_offload.c"
WGFP = ROOT / "kernel/common/files/drivers/net/wireguard/fastpath.c"


def _function(source: str, signature: str) -> str:
    start = source.index(signature)
    end = source.index("\n}", start) + 2
    return source[start:end]


def test_fdo_rejects_non_default_conntrack_zones():
    source = FDO.read_text()
    replace = _function(source, "static int fdo_flow_offload_replace(")
    guard = _function(source, "static bool fdo_flow_cookie_default_zone(")

    assert "fdo_flow_cookie_default_zone(f->cookie)" in replace
    assert "nf_ct_zone_equal_any(ct, &nf_ct_zone_dflt)" in guard
    assert "virt_addr_valid((void *)f->cookie)" in replace
    assert "FDO_FALLBACK_POLICY_FENCED" in replace


def test_fdo_holds_unsafe_receive_handlers_and_refreshes_after_upper_changes():
    source = FDO.read_text()
    replace = _function(source, "static int fdo_flow_offload_replace(")
    guard = _function(source, "static bool fdo_flow_ingress_eligible_rcu(")
    notifier = _function(source, "static int fdo_pppoe_netdev_event(")

    assert "fdo_flow_ingress_eligible(ingress_dev)" in replace
    assert "netif_is_l3_slave" in guard and "netif_is_l3_master" in guard
    assert "rcu_access_pointer(dev->rx_handler)" in guard
    assert "netif_is_bridge_port(dev) && netif_is_bridge_master(upper)" in guard
    assert "netif_is_bond_slave(dev) && netif_is_bond_master(upper)" in guard
    assert guard.index("netif_is_l3_slave(dev)") < guard.index("vlan_dev_priv(dev)->real_dev")
    assert guard.index("netif_is_l3_slave(dev)") < guard.index("dev = upper;")
    assert "NETDEV_CHANGEUPPER" in notifier
    assert "fdo_devchg_queue(dev->ifindex)" in notifier


def test_fdo_checks_metadata_and_resolved_vlan_ingress_before_offload():
    source = FDO.read_text()
    replace = _function(source, "static int fdo_flow_offload_replace(")
    guard = _function(source, "static bool fdo_flow_resolved_ingress_eligible(")

    assert "meta_iif = mm.key->ingress_ifindex" in replace
    assert "dev_get_by_index_rcu(&init_net, meta_iif)" in guard
    assert "dev_get_by_index_rcu(&init_net, key->iif)" in guard
    assert "dev_get_by_index_rcu(&init_net, key->logical_iif)" in guard
    vid_ok = _function(source, "static bool fdo_flow_ingress_vid_ok_rcu(")
    assert "fdo_flow_ingress_vid_ok_rcu(dev, vid)" in guard
    assert "__vlan_find_dev_deep_rcu(" in vid_ok
    assert "fdo_flow_ingress_eligible_rcu(vlan)" in vid_ok
    check = replace.index("fdo_flow_resolved_ingress_eligible(&key, meta_iif")
    assert replace.index("fdo_cookie_ingress_vid(f->cookie)") < check
    assert check < replace.index("fdo_hw_port_bind(pid,")


def test_fdo_ingress_topologies(tmp_path):
    source = FDO.read_text()
    guard = _function(source, "static bool fdo_flow_ingress_eligible_rcu(")
    test = tmp_path / "ingress.c"
    test.write_text(
        """
#include <assert.h>
#include <stdbool.h>

enum kind { ETH, VLAN, BOND, BRIDGE };
struct net_device {
    enum kind kind;
    struct net_device *upper, *real_dev;
    bool vrf, rx_handler;
};
static const int init_net;
#define net_eq(a, b) ((a) == (b))
#define dev_net(dev) (&init_net)
#define netif_is_l3_master(dev) false
#define netif_is_l3_slave(dev) ((dev)->vrf)
#define netdev_master_upper_dev_get_rcu(dev) ((dev)->upper)
#define netif_is_bridge_port(dev) ((dev)->upper && (dev)->upper->kind == BRIDGE)
#define netif_is_bridge_master(dev) ((dev)->kind == BRIDGE)
#define netif_is_bond_slave(dev) ((dev)->upper && (dev)->upper->kind == BOND)
#define netif_is_bond_master(dev) ((dev)->kind == BOND)
#define rcu_access_pointer(ptr) (ptr)
#define is_vlan_dev(dev) ((dev)->kind == VLAN)
#define vlan_dev_priv(dev) (dev)
"""
        + guard
        + """
int main(void)
{
    struct net_device eth = { .kind = ETH };
    struct net_device vlan = { .kind = VLAN, .real_dev = &eth };
    struct net_device bond = { .kind = BOND };
    struct net_device bridge = { .kind = BRIDGE };

    assert(fdo_flow_ingress_eligible_rcu(&vlan));
    vlan.vrf = true;
    assert(!fdo_flow_ingress_eligible_rcu(&vlan));
    vlan.vrf = false;
    eth.rx_handler = true;
    assert(!fdo_flow_ingress_eligible_rcu(&vlan));

    eth.upper = &bond;
    assert(fdo_flow_ingress_eligible_rcu(&vlan));
    bond.vrf = true;
    assert(!fdo_flow_ingress_eligible_rcu(&vlan));
    eth.upper = &bridge;
    assert(fdo_flow_ingress_eligible_rcu(&vlan));
    return 0;
}
"""
    )
    binary = tmp_path / "ingress"
    subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", str(test), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


def test_fdo_refuses_vlan_ingress_with_a_stacked_vlan(tmp_path):
    """The FE key holds only the outer TCI, so 100+10 would hit a VID 100 record."""
    source = FDO.read_text()
    guard = _function(source, "static bool fdo_vlan_ingress_stacked_rcu(")
    vid_ok = _function(source, "static bool fdo_flow_ingress_vid_ok_rcu(")
    assert "fdo_vlan_ingress_stacked_rcu(vlan)" in vid_ok

    test = tmp_path / "stacked.c"
    test.write_text(
        """
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>

struct list_head { int unused; };
struct net_device {
    bool vlan;
    struct net_device *master, *uppers[4];
};
#define is_vlan_dev(dev) ((dev)->vlan)
#define netdev_master_upper_dev_get_rcu(dev) ((dev)->master)
#define netdev_for_each_upper_dev_rcu(dev, updev, iter) \\
    for (int i = ((void)(iter), 0); ((updev) = (dev)->uppers[i]); i++)
"""
        + guard
        + """
int main(void)
{
    struct net_device other = { 0 }, cvlan = { .vlan = true };
    struct net_device br = { 0 }, svlan = { .vlan = true };

    assert(!fdo_vlan_ingress_stacked_rcu(&svlan));
    svlan.uppers[0] = &other;
    assert(!fdo_vlan_ingress_stacked_rcu(&svlan));
    svlan.uppers[1] = &cvlan;
    assert(fdo_vlan_ingress_stacked_rcu(&svlan));

    /* eth3.100 in br0 with br0.10: 100+10 belongs to br0.10, not br0. */
    svlan.uppers[0] = svlan.master = &br;
    svlan.uppers[1] = NULL;
    assert(!fdo_vlan_ingress_stacked_rcu(&svlan));
    br.uppers[0] = &cvlan;
    assert(fdo_vlan_ingress_stacked_rcu(&svlan));
    return 0;
}
"""
    )
    binary = tmp_path / "stacked"
    subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", str(test), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


def test_fdo_stacked_check_covers_every_ingress_vid(tmp_path):
    source = FDO.read_text()
    stacked = _function(source, "static bool fdo_vlan_ingress_stacked_rcu(")
    vid_ok = _function(source, "static bool fdo_flow_ingress_vid_ok_rcu(")
    resolved = _function(source, "static bool fdo_flow_resolved_ingress_eligible(")
    # The tuple VID and the VID the hardware key will carry can differ.
    assert "fdo_flow_ingress_vid_ok_rcu(dev, vid)" in resolved
    assert "fdo_flow_ingress_vid_ok_rcu(dev, key->vlan_ingress_vid)" in resolved

    test = tmp_path / "vid.c"
    test.write_text(
        """
#include <assert.h>
#include <stdbool.h>
#include <stddef.h>

typedef unsigned short u16;
#define ETH_P_8021Q 0x8100
#define ETH_P_8021AD 0x88a8
#define BRIDGE_VLAN_INFO_UNTAGGED (1 << 2)
#define htons(x) (x)
struct list_head { int unused; };
struct bridge_vlan_info { u16 flags, vid; };
struct net_device {
    bool vlan, bridge, ineligible;
    u16 vid, pvid, untagged_vid;
    struct net_device *master, *real_dev, *uppers[4];
};
#define is_vlan_dev(dev) ((dev)->vlan)
#define vlan_dev_real_dev(dev) ((dev)->real_dev)
#define netif_is_bridge_master(dev) ((dev)->bridge)
#define netdev_master_upper_dev_get_rcu(dev) ((dev)->master)
#define netdev_for_each_upper_dev_rcu(dev, updev, iter) \\
    for (int i = ((void)(iter), 0); ((updev) = (dev)->uppers[i]); i++)
static int br_vlan_get_pvid_rcu(const struct net_device *dev, u16 *pvid)
{
    *pvid = dev->pvid;
    return 0;
}
static int br_vlan_get_info_rcu(const struct net_device *dev, u16 vid,
                                struct bridge_vlan_info *vinfo)
{
    vinfo->vid = vid;
    vinfo->flags = (dev->untagged_vid && dev->untagged_vid == vid) ?
                   BRIDGE_VLAN_INFO_UNTAGGED : 0;
    return 0;
}
static bool fdo_flow_ingress_eligible_rcu(struct net_device *dev)
{
    return !dev->ineligible;
}
static struct net_device *__vlan_find_dev_deep_rcu(struct net_device *dev, int proto, u16 vid)
{
    (void)proto;
    for (; dev; dev = dev->master)
        for (int i = 0; dev->uppers[i]; i++)
            if (dev->uppers[i]->vlan && dev->uppers[i]->vid == vid)
                return dev->uppers[i];
    return NULL;
}
"""
        + stacked
        + vid_ok
        + """
int main(void)
{
    struct net_device br = { .bridge = true, .pvid = 100 };
    struct net_device br10 = { .vlan = true, .vid = 10, .real_dev = &br };
    struct net_device eth = { .master = &br, .uppers = { &br } };
    struct net_device plain = { 0 };
    struct net_device sv = { .vlan = true, .vid = 100, .real_dev = &plain };
    struct net_device cv = { .vlan = true, .vid = 10, .real_dev = &sv };

    assert(fdo_flow_ingress_vid_ok_rcu(&eth, 0));
    assert(fdo_flow_ingress_vid_ok_rcu(&eth, 100));
    /* VID 100 is br0's PVID: no br0.100 exists, 100+10 belongs to br0.10. */
    br.uppers[0] = &br10;
    assert(!fdo_flow_ingress_vid_ok_rcu(&eth, 100));
    /* br0.10's own single-tag flows are not stacked. */
    assert(fdo_flow_ingress_vid_ok_rcu(&eth, 10));

    plain.uppers[0] = &sv;
    assert(fdo_flow_ingress_vid_ok_rcu(&plain, 100));
    assert(fdo_flow_ingress_vid_ok_rcu(&sv, 100));
    sv.uppers[0] = &cv;
    assert(!fdo_flow_ingress_vid_ok_rcu(&plain, 100));
    sv.uppers[0] = NULL;
    sv.ineligible = true;
    assert(!fdo_flow_ingress_vid_ok_rcu(&plain, 100));
    return 0;
}
"""
    )
    binary = tmp_path / "vid"
    subprocess.run(["cc", "-Wall", "-Wextra", "-Werror", str(test), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True)


def test_wgfp_rx_punts_to_stack_when_outer_path_safety_changes():
    source = WGFP.read_text()
    guard = _function(source, "static bool wgfp_rx_path_blocked(")
    resolve = _function(source, "static bool wgfp_resolve_l2_path(")
    receive = _function(source, "static int wgfp_rx_frame(")

    assert "wgfp_rx_path_blocked(" in guard
    assert "wgfp_rx_path_blocked(" in resolve
    assert "netif_is_l3_master" in guard
    assert "netif_is_l3_slave" in guard
    assert "rx_handler" in guard
    policy_check = _function(source, "static bool wgfp_rx_xfrm_policy_allows(")
    assert "XFRM_POLICY_IN" in policy_check
    assert "policy_count[XFRM_POLICY_IN]" in policy_check
    assert "XFRM_USERPOLICY_BLOCK" in policy_check
    assert "xfrm4_policy_check(" not in policy_check
    assert "wgfp_rx_path_blocked(" in resolve
    assert receive.index("wgfp_rx_path_blocked(") < receive.index("wg_packet_receive(")
    assert receive.index("wgfp_rx_xfrm_policy_allows(") < receive.index("wg_packet_receive(")
    assert receive.index("wgfp_rx_path_blocked(") < receive.index("wgfp_rx_fast_frame(")
    assert receive.index("wgfp_rx_xfrm_policy_allows(") < receive.index("wgfp_rx_fast_frame(")
    assert "netif_receive_skb(skb)" in receive


def test_wgfp_vrf_snapshot_excludes_device_being_unregistered():
    source = WGFP.read_text()
    rebuild = _function(source, "static void wgfp_vrf_count_rebuild(")
    notifier = _function(source, "static int wgfp_netdev_event(")

    assert "dev != exclude" in rebuild
    assert "event == NETDEV_UNREGISTER ? dev : NULL" in notifier


def test_wgfp_vrf_appearing_after_template_creation_punts_tx():
    source = WGFP.read_text()
    peer_frame = _function(source, "static int wgfp_peer_frame(")

    assert "atomic_read(&wgfp_vrf_count)" in peer_frame
    assert peer_frame.index("atomic_read(&wgfp_vrf_count)") < peer_frame.index("wgfp_seal_dst(")
