"""Host tests for #23 (W3-4): PPPoE-session bridging opt-in gate & PPPoE relay no-go disposition."""

from __future__ import annotations

from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
FDO_BRIDGE = REPO_ROOT / "kernel" / "fdo" / "oot-modules" / "fdo" / "fdo_bridge.c"
W3_4_SPEC = REPO_ROOT / "specs" / "w3-4-pppoe-bridge-and-relay.md"


def test_fdo_bridge_pppoe_session_is_opt_in_and_never_admits_discovery():
    src = FDO_BRIDGE.read_text(encoding="utf-8")
    assert "static bool fdo_bridge_pppoe_session;" in src
    assert "module_param_cb(bridge_pppoe_session, &fdo_bridge_pppoe_session_ops," in src
    assert "fdo_bridge_kick();" in src
    assert "static bool fdo_bridge_ethertype_ok(u16 et)" in src
    assert "ETH_P_PPP_SES" in src
    # Discovery (0x8863) must never be admitted by the ethertype filter
    fn_start = src.index("static bool fdo_bridge_ethertype_ok")
    fn_body = src[fn_start : fn_start + 300]
    assert "ETH_P_PPP_DISC" not in fn_body
    # Enforced in fdo_bridge_fe_action (before switch), fdo_bridge_flow_ok (resync/eviction), and hook
    assert src.count("!fdo_bridge_ethertype_ok(et)") >= 2
    assert "!fdo_bridge_ethertype_ok(ntohs(eth->h_proto))" in src
    assert "(FDO_FAM_V4 | FDO_FAM_V6)" in src


def test_ethertype_policy_model():
    ETH_P_IP = 0x0800
    ETH_P_IPV6 = 0x86DD
    ETH_P_PPP_DISC = 0x8863
    ETH_P_PPP_SES = 0x8864
    ETH_P_ARP = 0x0806

    def ok(et: int, opt_in: bool) -> bool:
        return et in (ETH_P_IP, ETH_P_IPV6) or (opt_in and et == ETH_P_PPP_SES)

    # Default off: strictly IPv4/IPv6
    assert ok(ETH_P_IP, False) and ok(ETH_P_IPV6, False)
    assert not ok(ETH_P_PPP_SES, False)
    assert not ok(ETH_P_PPP_DISC, False)
    assert not ok(ETH_P_ARP, False)

    # Opt-in on (after W2-3): admits PPPoE session (0x8864) only, never discovery (0x8863)
    assert ok(ETH_P_PPP_SES, True)
    assert not ok(ETH_P_PPP_DISC, True)
    assert not ok(ETH_P_ARP, True)


def test_pppoe_relay_no_go_disposition_recorded():
    text = W3_4_SPEC.read_text(encoding="utf-8")
    assert "CLOSED AS EVIDENCED NO-GO" in text
    assert "REPLACE_PPPOE_HDR" in text
    assert "0x8863" in text and "0x8864" in text
