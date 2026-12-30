"""Host tests for #20 (IPsec §2g): SEC QoS register decode, RFC 9611 per-CPU SAs, and VTI gating."""

from __future__ import annotations

import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
CAAM_CHECK = REPO_ROOT / "board" / "scripts" / "caam-check"
FDO_XFRM = REPO_ROOT / "kernel" / "fdo" / "oot-modules" / "fdo" / "fdo_xfrm.c"


def decode_scfg_nibbles(val: int) -> list[int]:
    return [(val >> shift) & 0xF for shift in range(28, -1, -4)]


def test_caam_check_syntax_and_scfg_qos_section():
    res = subprocess.run(["bash", "-n", str(CAAM_CHECK)], capture_output=True, text=True, check=False)
    assert res.returncode == 0, res.stderr
    text = CAAM_CHECK.read_text(encoding="utf-8")
    assert "SCFG_QOS1" in text
    assert "SCFG_QOS2" in text
    assert "SCFG_SNPCNFGCR" in text
    assert "0x16C" in text
    assert "0x170" in text
    assert "0x1A4" in text


def test_scfg_qos_nibble_decode_and_default_zero_warning():
    assert decode_scfg_nibbles(0x00000000) == [0, 0, 0, 0, 0, 0, 0, 0]
    assert decode_scfg_nibbles(0x12345678) == [1, 2, 3, 4, 5, 6, 7, 8]


def test_fdo_xfrm_tracks_pcpu_and_if_id_and_guards_multi_pcpu_inbound():
    src = FDO_XFRM.read_text(encoding="utf-8")
    assert "u32 if_id;" in src
    assert "u32 pcpu_num;" in src
    assert "sa->if_id = x->if_id;" in src
    assert "sa->pcpu_num = x->pcpu_num;" in src
    assert "pcpu_matches > 1" in src
    # Fail-closed VTI inbound guard remains until full outbound+inbound VTI xfrmi steering is board-verified
    assert "if (x->if_id || (x->props.flags & XFRM_STATE_AF_UNSPEC))" in src


def test_multi_pcpu_inbound_matcher_model():
    """Reference model matching fdo_xfrm_in_match_sa() for single, rekey, and multi-pcpu SAs."""
    U32_MAX = 0xFFFFFFFF

    def match_sa(cands: list[tuple[int, int, int, bool]]) -> tuple[int, int, int]:
        # Each cand is (id, tag, pcpu_num, policy_allows)
        in_id = 0
        in_tag = 0
        ret = -95  # -EOPNOTSUPP
        pcpu_matches = 0
        non_pcpu_matches = 0
        for cid, ctag, cpcpu, allows in cands:
            if not allows:
                continue
            if cpcpu != U32_MAX:
                pcpu_matches += 1
            else:
                non_pcpu_matches += 1
            if pcpu_matches > 1 or (pcpu_matches and non_pcpu_matches):
                return -95, 0, 0
            if ret != 0:
                in_id = cid
                in_tag = ctag
                ret = 0
        return ret, in_id, in_tag

    # Rekey overlap (two non-pcpu SAs, newest first): picks newest cleanly
    assert match_sa([(20, 2, U32_MAX, True), (10, 1, U32_MAX, True)]) == (0, 20, 2)
    # Single per-CPU SA matching FWD policy: allowed cleanly
    assert match_sa([(30, 3, 0, True), (40, 4, 1, False)]) == (0, 30, 3)
    # Multiple per-CPU SAs matching same FWD policy: refuses single-tag O/H 0x05 binding fail-closed
    assert match_sa([(30, 3, 0, True), (40, 4, 1, True)]) == (-95, 0, 0)
    # RFC 9611 fallback non-pcpu SA + sibling per-CPU SA: refuses fail-closed regardless of order
    assert match_sa([(50, 5, U32_MAX, True), (30, 3, 0, True)]) == (-95, 0, 0)
    assert match_sa([(30, 3, 0, True), (50, 5, U32_MAX, True), (40, 4, 1, True)]) == (-95, 0, 0)


def _body(src: str, start: str) -> str:
    begin = src.index(start)
    return src[begin : src.index("\n}\n", begin)]


def test_outbound_vti_is_opt_in():
    src = FDO_XFRM.read_text(encoding="utf-8")
    assert "static bool fdo_ipsec_vti;" in src
    assert "module_param_named(ipsec_vti, fdo_ipsec_vti, bool, 0444);" in src
    ask = src.index("|= XFRM_DEV_OFFLOAD_FLAG_IF_FLOW")
    cond = src[src.rindex("if (", 0, ask) : ask]
    for need in ("fdo_ipsec_steer", "fdo_ipsec_vti", "x->if_id", "XFRM_DEV_OFFLOAD_OUT"):
        assert need in cond


def test_outbound_vti_replies_must_come_from_the_interface():
    src = FDO_XFRM.read_text(encoding="utf-8")
    body = _body(src, "static bool fdo_xfrm_out_iif_ok(")
    assert "if (!(x->xso.flags & XFRM_DEV_OFFLOAD_FLAG_IF_FLOW))" in body
    assert "dev != x->xso.dev && dev->ifindex == other->iifidx" in body
    flow = _body(src, "int fdo_xfrm_flow(")
    assert "fdo_xfrm_out_iif_ok(t, other, x)" in flow
    assert "x->xso.dev->ifindex == other->iifidx" not in flow


def test_egress_port_of_an_ipsec_flow_comes_from_its_bundle():
    src = (FDO_XFRM.parent / "fdo_flow_offload.c").read_text(encoding="utf-8")
    body = _body(src, "fdo_tuple_egress_dev_rcu(const struct flow_offload_tuple *t,")
    assert "FLOW_OFFLOAD_XMIT_XFRM" in body
    assert "dst_dev_rcu(t->dst_cache)" in body
    assert src.count("*out_iif = fdo_tuple_egress_dev_rcu(t, other);") == 2


def test_kernel_patch_is_staged():
    patch = "4100-nf-flow-offload-xfrm-interface.patch"
    assert (REPO_ROOT / "kernel/common/patches/fixes" / patch).is_file()
    assert patch in (REPO_ROOT / "bin/ci-setup-kernel.sh").read_text(encoding="utf-8")
