"""Host contracts for FDO and WGFP fail-closed fast-path hold-offs."""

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
    guard = _function(source, "static bool fdo_flow_ingress_eligible(")
    notifier = _function(source, "static int fdo_pppoe_netdev_event(")

    assert "fdo_flow_ingress_eligible(ingress_dev)" in replace
    assert "netif_is_l3_slave" in guard and "netif_is_l3_master" in guard
    assert "rcu_access_pointer(phys->rx_handler)" in guard
    assert "netif_is_bridge_port(phys)" in guard
    assert "NETDEV_CHANGEUPPER" in notifier
    assert "fdo_devchg_queue(dev->ifindex)" in notifier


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
