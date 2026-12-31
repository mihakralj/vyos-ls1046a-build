"""Host ASan/UBSan + source-contract test for wireguard/fastpath.c audit fixes."""

import re
import subprocess
import tempfile
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FASTPATH_C = ROOT / "kernel/common/files/drivers/net/wireguard/fastpath.c"
HARNESS = ROOT / "tests/dut/wgfp_rx_observed.c"


def _extract_fn(src: str, name: str) -> str:
    m = re.search(
        rf"(?m)^(?:static )?(?:struct [a-zA-Z0-9_]+ \*|(?:bool|int|void) ){re.escape(name)}\([^;]*?\n\{{\n[\s\S]*?\n\}}\n",
        src,
    )
    assert m, f"function {name} not found in fastpath.c"
    return m.group(0)


def test_wgfp_rx_observed_and_endpoint_matches_asan():
    src = FASTPATH_C.read_text()
    body = _extract_fn(src, "wgfp_endpoint_matches") + "\n" + _extract_fn(src, "wgfp_rx_observed")
    with tempfile.TemporaryDirectory(prefix="wgfp-audit-") as td:
        td_p = Path(td)
        (td_p / "wgfp_audit_body.h").write_text(body)
        bin_path = td_p / "wgfp_rx_observed"
        subprocess.run(
            [
                "cc", "-std=gnu11", "-O2", "-Wall", "-Wextra", "-Werror",
                "-Wno-unused-parameter",
                "-fsanitize=address,undefined", "-fno-sanitize-recover=all",
                "-I", str(td_p), str(HARNESS), "-o", str(bin_path),
            ],
            check=True,
        )
        subprocess.run([str(bin_path)], check=True, timeout=15)


def test_wgfp_fastpath_outer_and_down_guards():
    src = FASTPATH_C.read_text()

    tmpl4 = _extract_fn(src, "wgfp_tmpl4")
    assert ".fl4_sport = htons(wg->incoming_port)" in tmpl4, "wgfp_tmpl4 must set fl4_sport"
    assert "dst_xfrm(&rt->dst)" in tmpl4, "wgfp_tmpl4 must reject IPsec-wrapped outer routes"
    assert "wgfp_outer_ct_natted(" in tmpl4, "wgfp_tmpl4 must reject NAT'd/MASQUERADEd outer UDP"

    tmpl6 = _extract_fn(src, "wgfp_tmpl6")
    assert "ipv6_dst_lookup_flow(" in tmpl6, "wgfp_tmpl6 must use ipv6_dst_lookup_flow() for XFRM lookup"
    assert "dst_xfrm(dst)" in tmpl6, "wgfp_tmpl6 must reject IPsec-wrapped outer routes"
    assert "wgfp_outer_ct_natted(" in tmpl6, "wgfp_tmpl6 must reject NAT'd/MASQUERADEd outer UDP"

    obs = _extract_fn(src, "wg_fastpath_rx_observe")
    assert "wgfp_outer_ct_natted(" not in obs, (
        "wg_fastpath_rx_observe runs per packet; the NAT check belongs to wgfp_pst_rx_sync admission"
    )
    assert "netif_running(wg->dev)" in obs, "wg_fastpath_rx_observe must require wg dev running"

    l2 = _extract_fn(src, "wgfp_resolve_l2_path")
    assert "wgfp_rx_path_blocked(dev_net(dev), dev)" in l2
    blocked = _extract_fn(src, "wgfp_rx_path_blocked")
    assert "netif_is_l3_slave(port)" in blocked and "netif_is_l3_master(port)" in blocked
    assert "rx_handler" in blocked
    assert "wgfp_vrf_count" in blocked

    rx_sync = _extract_fn(src, "wgfp_pst_rx_sync")
    assert "netif_running(pst->wgdev)" in rx_sync, "wgfp_pst_rx_sync must require wgdev running"
    assert "wgfp_outer_ct_natted(" in rx_sync, "wgfp_pst_rx_sync must withdraw NAT'd outer UDP"

    rx_frame = _extract_fn(src, "wgfp_rx_frame")
    assert "netif_running(" in rx_frame, "wgfp_rx_frame must require wgdev running"
    assert "wgfp_rx_xfrm_policy_allows(" in rx_frame
    assert rx_frame.index("wgfp_rx_xfrm_policy_allows(") < rx_frame.index("wg_packet_receive(")

    peer_frame = _extract_fn(src, "wgfp_peer_frame")
    assert "netif_running(pst->wgdev)" in peer_frame, "wgfp_peer_frame must require wgdev running"

    refresh = _extract_fn(src, "wgfp_pst_refresh")
    assert "netif_running(pst->wgdev)" in refresh, "wgfp_pst_refresh must drop template when wgdev down"
    assert "spin_lock_bh(&wgfp_flows_lock)" in refresh and "wgfp_fenced_locked(" in refresh, (
        "wgfp_pst_refresh must serialize pst->tmpl swap under wgfp_flows_lock and honor fence"
    )

    revoke = _extract_fn(src, "wgfp_revoke_scope")
    assert "mutex_lock(&wgfp_lab_lock)" in revoke and "mutex_unlock(&wgfp_lab_lock)" in revoke, (
        "wgfp_revoke_scope must serialize with wgfp_stop_work_fn / wgfp_peer_stop via wgfp_lab_lock"
    )
    assert revoke.count("wgfp_bind_raise_min_obs_locked(") >= 2
    reap = _extract_fn(src, "wgfp_psts_reap")
    assert "wgfp_bind_raise_min_obs_locked(" in reap
    pst_get = _extract_fn(src, "wgfp_pst_get_locked")
    assert "wgfp_bind_min_obs_locked(wgdev)" in pst_get

    nd_ev = _extract_fn(src, "wgfp_netdev_event")
    assert "NETDEV_DOWN" in nd_ev and "wgfp_refresh_psts()" in nd_ev
    assert "wgdev" in nd_ev and "NETDEV_DOWN" in nd_ev

    # Dedicated WQ_UNBOUND | WQ_HIGHPRI workqueue (NO WQ_MEM_RECLAIM)
    code = re.sub(r"/\*[\s\S]*?\*/", "", src)
    code = re.sub(r"//.*", "", code)
    assert re.search(
        r'alloc_workqueue\s*\(\s*"wgfp_ctrl_wq"\s*,\s*WQ_UNBOUND\s*\|\s*WQ_HIGHPRI\s*,\s*0\s*\)',
        code,
    ), "fastpath.c must allocate wgfp_ctrl_wq with WQ_UNBOUND | WQ_HIGHPRI"
    assert "WQ_MEM_RECLAIM" not in code, "wgfp_ctrl_wq must not set WQ_MEM_RECLAIM (RTNL work)"
    assert "schedule_work(" not in code and "schedule_delayed_work(" not in code, (
        "fastpath.c control work must use wgfp_ctrl_wq, not nice-0 system_wq"
    )
    assert "system_wq" not in code, "fastpath.c must not queue control work on system_wq"


def test_wgfp_transmit_respects_software_egress():
    """Direct transmit skips qdiscs and egress filters, so any on the path wins."""
    src = FASTPATH_C.read_text()
    soft = _extract_fn(src, "wgfp_tx_path_soft")
    for dev in ("pst->wgdev->ifindex", "out->ifindex", "path->vlan_ifindex", "path->phys_ifindex"):
        assert f"dpaa_wgfp_egress_soft({dev})" in soft, dev
    for name in ("wgfp_tmpl4", "wgfp_tmpl6"):
        body = _extract_fn(src, name)
        assert body.index("wgfp_tx_path_soft(pst, ") < body.index("dpaa_wgfp_egress(phys_dev)"), name
    hook = src[src.index("static unsigned int wgfp_rflow_hook("):]
    assert "dpaa_wgfp_egress_soft(out->ifindex)" in hook[:hook.index("kzalloc(")]
    fdo = ROOT / "kernel/fdo/oot-modules/fdo"
    scan = (fdo / "fdo_flow_offload.c").read_text()
    assert '"wireguard"' in scan and "(void)dpaa_wgfp_port_quiesce(dev);" in scan
    # Receive offload does not depend on the egress side of the port.
    policy = (fdo / "fdo_hw.c").read_text()
    family = policy[policy.index("static u8 fdo_hw_wgfp_family("):]
    assert "soft_qdisc" not in family[:family.index("\n}\n")]


def test_wgfp_stacked_vlan_gates_receive_only():
    src = FASTPATH_C.read_text()
    assert _extract_fn(src, "wgfp_resolve_l2_path").count("vlan_stacked = wgfp_vlan_stacked(") == 2
    assert "!path.vlan_stacked" in _extract_fn(src, "wgfp_pst_rx_sync")
    assert "vlan_stacked" not in _extract_fn(src, "wgfp_tmpl4")
    event = _extract_fn(src, "wgfp_netdev_event")
    assert event.index("NETDEV_CHANGEUPPER") < event.index("wgfp_refresh_psts();")


def test_wgfp_records_need_a_usable_outer_path(tmp_path):
    """Without a transmit template a record only detours every packet through a sink."""
    src = FASTPATH_C.read_text()
    limit = re.search(r"#define WGFP_TMPL_MISS_MAX\t(\d+)", src)
    assert limit, "WGFP_TMPL_MISS_MAX missing"
    (tmp_path / "t.c").write_text("""
#include <assert.h>
#include <stdbool.h>
typedef unsigned char u8;
#define READ_ONCE(x) (x)
#define WRITE_ONCE(x, v) ((x) = (v))
struct wgfp_pst { u8 tmpl_miss; };
""" + limit.group(0) + "\n" + _extract_fn(src, "wgfp_tmpl_account") + _extract_fn(src, "wgfp_no_outer_path") + """
int main(void)
{
	struct wgfp_pst p = {};
	int i;

	assert(!wgfp_no_outer_path(&p));
	for (i = 1; i < WGFP_TMPL_MISS_MAX; i++) {
		wgfp_tmpl_account(&p, false);
		assert(!wgfp_no_outer_path(&p));
	}
	wgfp_tmpl_account(&p, true);		/* a short gap does not add up */
	assert(!wgfp_no_outer_path(&p));
	for (i = 0; i < 1000; i++)		/* no wrap back to usable */
		wgfp_tmpl_account(&p, false);
	assert(wgfp_no_outer_path(&p));
	wgfp_tmpl_account(&p, true);
	assert(!wgfp_no_outer_path(&p));
	return 0;
}
""")
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", "-fsanitize=address,undefined",
                    str(tmp_path / "t.c"), "-o", str(tmp_path / "t")], check=True)
    subprocess.run([str(tmp_path / "t")], check=True, timeout=15)

    refresh = _extract_fn(src, "wgfp_pst_refresh")
    assert refresh.index("rcu_replace_pointer(pst->tmpl") < refresh.index("wgfp_tmpl_account(pst, t != NULL)")
    learn = _extract_fn(src, "wg_fastpath_learn")
    gate = learn[learn.index(">= WGFP_ADMIT"):learn.index("fl->state = WGFP_PENDING")]
    assert "rcu_access_pointer(fl->pst->tmpl)" in gate
    age = _extract_fn(src, "wgfp_age_run_chunk")
    assert re.search(r"wgfp_no_outer_path\(pst\)\) \{\s+fl->del = true;\s+kick = true;", age)
