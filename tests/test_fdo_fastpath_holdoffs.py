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
    assert "__vlan_find_dev_deep_rcu(" in guard
    assert "fdo_flow_ingress_eligible_rcu(vlan)" in guard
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
