"""Host regression tests for Priority 2 (T1b/T1f) and Priority 3 (P3.4/WGFP revoke) in fdo.ko."""

import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FDO_H = ROOT / "kernel/fdo/oot-modules/fdo/include/fdo_internal.h"
FDO_HW = ROOT / "kernel/fdo/oot-modules/fdo/fdo_hw.c"
FDO_BR = ROOT / "kernel/fdo/oot-modules/fdo/fdo_bridge.c"
FDO_FO = ROOT / "kernel/fdo/oot-modules/fdo/fdo_flow_offload.c"


def _between(src: str, start: str, end: str) -> str:
    i = src.index(start)
    return src[i:src.index(end, i)]


def test_t1b_noconf_tx_netdev_lifetime_and_unregister():
    hw = FDO_HW.read_text()
    br = FDO_BR.read_text()
    fo = FDO_FO.read_text()

    # noconf_tx tracks netdev_hold + legacy_users + l2_users + unregistered + retained
    pcd_struct = _between(hw, "struct fdo_hw_pcd {", "\nstatic struct fdo_hw_pcd *fdo_hw_pcd_inst;")
    for field in (
        "struct net_device *dev;",
        "netdevice_tracker dev_tracker;",
        "u32     legacy_users;",
        "u32     l2_users;",
        "bool    unregistered;",
        "bool    retained;",
    ):
        assert field in pcd_struct, field

    # NETDEV_UNREGISTER notifier with 1-Hz rebroadcast fast-path and clean teardown
    assert "NETDEV_UNREGISTER" in hw
    assert "fdo_hw_netdev_notifier" in hw
    unreg = _between(hw, "static int fdo_hw_netdev_event(", "\nstatic struct notifier_block fdo_hw_netdev_nb")
    assert "noconf_tx[slot_idx].retained" in unreg
    assert "fdo_bridge_dev_quiesce(" in unreg
    assert "fdo_flow_port_withdraw(" in unreg
    assert "dpaa_wgfp_port_quiesce(" in unreg
    assert "netdev_put(" in unreg
    assert "try_module_get(THIS_MODULE)" in unreg
    # Never acquire fdo_hw_prewarm_lock under rtnl in NETDEV_UNREGISTER!
    assert "fdo_hw_prewarm_lock" not in unreg

    # fdo_hw_pcd_teardown checks retained/users and releases netdev_put
    td = _between(hw, "void fdo_hw_pcd_teardown(void)", "\nstruct fdo_hw_pcd *fdo_hw_pcd_get(")
    assert "noconf_tx" in td
    assert "netdev_put(" in td

    # fdo_bridge_rec_del passes r->fqid (not 0) to fdo_hw_l2_record and releases l2_users on r->dead
    rec_del = _between(br, "static int fdo_bridge_rec_del(", "\nvoid fdo_bridge_vlan_pause(")
    assert "fdo_hw_l2_record(r->port, r->key, r->fqid," in rec_del
    assert "fdo_hw_l2_fq_put(" in rec_del

    # fdo_fe_flow_insert re-validates egress tx_fqid under guard->lock before publishing
    fe_start = fo.index("static int fdo_fe_flow_insert(", fo.index("/* F-109: Direct kernel API"))
    fe_ins = fo[fe_start:fo.index("\n/*\n * Fix B: remove", fe_start)]
    assert "fdo_hw_tx_fqid_live_locked(guard," in fe_ins
    assert fe_ins.index("fdo_hw_tx_fqid_live_locked(guard,") < fe_ins.index("fdo_fe_flow_publish(")

    # fdo_flow_block_priv holds netdev_hold / netdev_put outside spinlock
    bp = _between(fo, "struct fdo_flow_block_priv {", "\nstatic struct net_device *\nfdo_flow_block_priv_dev(")
    assert "netdevice_tracker dev_tracker;" in bp
    assert "netdev_hold(dev, &e->priv.dev_tracker" in bp
    assert "netdev_put(" in bp


def test_t1f_synchronous_port_quiesce_before_disengage():
    hw = FDO_HW.read_text()
    fo = FDO_FO.read_text()
    br = FDO_BR.read_text()

    assert "int fdo_bridge_port_quiesce(u8 hw_port_id)" in br
    assert "int fdo_bridge_dev_quiesce(u8 hw_port_id, int ifindex)" in br
    assert "int fdo_flow_port_withdraw(u8 hw_port_id, int ifindex)" in fo

    # fdo_flow_port_withdraw fences SW flowtable admission + synchronize_rcu()
    # across revoke_match and fdo_flow_lifecycle_lock flush so live traffic
    # cannot re-admit flows inside patch 155's settle loop (-EBUSY).
    pw = _between(fo, "int fdo_flow_port_withdraw(", "\nbool fdo_flow_has_port_orphan(")
    for token in (
        "nf_flow_table_fence_begin();",
        "synchronize_rcu();",
        "nf_flow_table_revoke_match(",
        "mutex_lock(&fdo_flow_lifecycle_lock);",
        "mutex_unlock(&fdo_flow_lifecycle_lock);",
        "nf_flow_table_fence_end();",
    ):
        assert token in pw, token
    assert pw.index("nf_flow_table_fence_begin();") < pw.index("synchronize_rcu();")
    assert pw.index("synchronize_rcu();") < pw.index("nf_flow_table_revoke_match(")
    assert pw.index("nf_flow_table_revoke_match(") < pw.index("mutex_lock(&fdo_flow_lifecycle_lock);")
    assert pw.index("mutex_unlock(&fdo_flow_lifecycle_lock);") < pw.index("nf_flow_table_fence_end();")

    # fdo_hw_offload_disengage_admin and fdo_hw_offload_role_prepare withdraw before disengage
    admin = _between(hw, "int fdo_hw_offload_disengage_admin(", "\nEXPORT_SYMBOL_GPL(fdo_hw_offload_disengage_admin);")
    assert "fdo_hw_offload_quiesce_port(" in admin

    prep = _between(hw, "int fdo_hw_offload_role_prepare(", "\nint fdo_hw_offload_role_commit(")
    assert "fdo_hw_offload_quiesce_port_owners(" in prep
    assert prep.index("fdo_hw_offload_quiesce_port_owners(") < prep.index("rc = fdo_hw_offload_disengage(hw_port_id)")


def test_p3_ipv6_frag_default_killswitch_mutex_and_wgfp_policy_revoke():
    hdr = FDO_H.read_text()
    hw = FDO_HW.read_text()
    fo = FDO_FO.read_text()

    assert "extern struct mutex fdo_killswitch_mutex;" in hdr
    assert "DEFINE_MUTEX(fdo_killswitch_mutex);" in hw

    n44 = _between(hw, "static int fdo_nat44_offload_set(", "\nstatic const struct kernel_param_ops fdo_nat44_offload_ops")
    n66 = _between(hw, "static int fdo_nat66_offload_set(", "\nstatic const struct kernel_param_ops fdo_nat66_offload_ops")
    v6f = _between(fo, "static int fdo_ipv6_hw_frag_set(", "\nstatic const struct kernel_param_ops fdo_ipv6_hw_frag_ops")
    for fn in (n44, n66, v6f):
        assert "mutex_lock(&fdo_killswitch_mutex);" in fn
        assert "mutex_unlock(&fdo_killswitch_mutex);" in fn

    # Vendor NXP ASK parity: default ipv6_hw_frag = true (opt-out =0 for RFC 8200)
    assert "static bool fdo_ipv6_hw_frag = true;" in fo

    # Patch 155 SW revocation fenced with nf_flow_table_fence_begin/end after
    # the early fdo_ipv6_hw_frag check and across fdo_flow_lifecycle_lock.
    v6_flush = _between(fo, "static int fdo_flow_v6_frag_flush_sync(void)\n{", "\n/* T-M6-SP4:")
    for token in (
        "if (READ_ONCE(fdo_ipv6_hw_frag))",
        "nf_flow_table_fence_begin();",
        "synchronize_rcu();",
        "nf_flow_table_revoke_match(",
        "mutex_lock(&fdo_flow_lifecycle_lock);",
        "mutex_unlock(&fdo_flow_lifecycle_lock);",
        "nf_flow_table_fence_end();",
    ):
        assert token in v6_flush, token
    assert v6_flush.index("return -EINVAL;") < v6_flush.index("nf_flow_table_fence_begin();")
    assert v6_flush.index("nf_flow_table_fence_begin();") < v6_flush.index("synchronize_rcu();")
    assert v6_flush.index("synchronize_rcu();") < v6_flush.index("nf_flow_table_revoke_match(")
    assert v6_flush.index("nf_flow_table_revoke_match(") < v6_flush.index("mutex_lock(&fdo_flow_lifecycle_lock);")
    assert v6_flush.index("mutex_unlock(&fdo_flow_lifecycle_lock);") < v6_flush.index("nf_flow_table_fence_end();")

    # fdo_flow_policy_revoke also revokes WGFP flows/rflows/obs
    pol = _between(fo, "int fdo_flow_policy_revoke(void)", "\nEXPORT_SYMBOL_GPL(fdo_flow_policy_revoke);")
    assert "dpaa_wgfp_policy_revoke()" in pol


def test_bridge_runner_per_phase_pcd_snapshot_and_muram_check():
    br_sh = (ROOT / "bin/testrig-fdo-bridge.sh").read_text()

    # Token-scoped snapshot path and separate tool-availability flag
    assert 'SNAP_FILE="/tmp/fdo-bridge-${TOKEN}.json"' in br_sh
    assert "HAVE_PCD_TOOL=" in br_sh
    assert "BASE_MURAM=" in br_sh

    # In cleanup(): active phase pcd-snapshot diff MUST run BEFORE testrig-fdo-9k.sh down
    # (otherwise 9k down re-engages 0x10/0x11 and can swap fmbm_rccb offsets).
    cln = _between(br_sh, "cleanup(){", "\ntrap cleanup EXIT")
    assert 'if [ "$HAVE_PCD_SNAP" = 1 ]; then' in cln
    assert 'if [ "$JUMBO_UP" = 1 ]; then' in cln
    assert cln.index('if [ "$HAVE_PCD_SNAP" = 1 ]; then') < cln.index('if [ "$JUMBO_UP" = 1 ]; then')
    assert 'rm -f -- \\"$SNAP_FILE\\"' in cln or 'rm -f -- "$SNAP_FILE"' in cln
    assert "BASE_MURAM" in cln
    assert '[ "$PCD_SNAP_FAILED" = 0 ] || clean_rc=1' in cln

    # In main MTU loop: snapshot is captured per phase AFTER 9k up and diffed BEFORE 9k down
    loop = br_sh[br_sh.index('for m in "${MTU_LIST[@]}"; do'):]
    assert loop.index('"$HERE/testrig-fdo-9k.sh" up') < loop.index("pcd-snapshot capture")
    assert loop.index("pcd-snapshot diff") < loop.index('"$HERE/testrig-fdo-9k.sh" down')
    assert "PCD_SNAP_FAILED=1" in loop


def test_unregister_rebroadcast_waits_for_multicast_roots():
    """A retained netdev is released only after every root feeding its TX FQ is gone."""
    hw = (ROOT / "kernel/fdo/oot-modules/fdo/fdo_hw.c").read_text()
    event = _between(hw, "static int fdo_hw_netdev_event(", "\nstatic struct notifier_block fdo_hw_netdev_nb")
    fast = _between(event, "Fast-path for netdev_wait_allrefs_any()", "/* First unregister pass:")
    quiesce = fast.index("mrc = fdo_mc_dev_quiesce(")
    # Lock order is fdo_mc_hw_mutex -> h->lock, so h->lock is dropped around it.
    assert fast.index("mutex_unlock(&h->lock);") < quiesce < fast.index("mutex_lock(&h->lock);")
    assert quiesce < fast.index("fdo_hw_offload_disengage(port_id)")
    assert "clean = !mrc &&" in fast
    assert len(re.findall(r"\bmrc = ", fast)) == 1
    first = event[event.index("/* First unregister pass:"):]
    # A failed unicast withdraw must not leave multicast copies on the port.
    assert re.search(r";\s+mrc = fdo_mc_dev_quiesce\([^;]+;\s+frc = frc \? frc : mrc;", first)
    assert "clean = !brc && !frc &&" in first
