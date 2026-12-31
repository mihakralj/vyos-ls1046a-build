"""Host tests for #24 (W3-3 / G11): 1984B soft-parser arena bounds, 6in4/4in6 L3 templates, and fallbacks."""

from __future__ import annotations

import re
import socket
import struct
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FDO_DIR = ROOT / "kernel/fdo/oot-modules/fdo"

SP_ARENA_MAX_BYTES = 1984
OPC_INSERT_L3_HDR = 0x44
OPC_REMOVE_FIRST_IP_HDR = 0x19


@dataclass(frozen=True)
class ArenaSlice:
    name: str
    offset: int
    size: int


def validate_sp_arena(slices: Sequence[ArenaSlice]) -> list[str]:
    """Validate non-overlapping, 4-byte-aligned slices inside the 1984B soft-parser RAM."""
    errors: list[str] = []
    ordered = sorted(slices, key=lambda s: s.offset)
    prev_end = 0
    for s in ordered:
        if s.offset < 0 or s.size <= 0 or (s.offset % 4) or (s.size % 4):
            errors.append(f"{s.name}: invalid offset/size ({s.offset}, {s.size})")
        end = s.offset + s.size
        if end > SP_ARENA_MAX_BYTES:
            errors.append(f"{s.name}: exceeds 1984B arena ({end} > {SP_ARENA_MAX_BYTES})")
        if s.offset < prev_end:
            errors.append(f"{s.name}: overlaps prior slice ending at 0x{prev_end:x}")
        prev_end = max(prev_end, end)
    return errors


def build_6in4_outer_template(
    src_v4: str,
    dst_v4: str,
    ttl: int = 64,
    *,
    tos: int = 0,
    dynamic_df: bool = False,
    nested: bool = False,
) -> bytes:
    """Build the 20-byte outer IPv4 template for INSERT_L3_HDR (0x44) 6in4 encap.

    Total length, identification and checksum stay zero and the ECN bits are
    cleared, as in the vendor tnl_build_header(); the microcode is expected to
    fill the per-packet fields (unproven on silicon). DF is never set (D5):
    210.10.1 ignores it and the MTU rule keeps every frame below the underlay
    MTU instead.
    """
    if dynamic_df:
        raise ValueError("dynamic outer DF unsupported by microcode 0x44 (fallback to SW)")
    if nested:
        raise ValueError("nested tunnels unsupported (fallback to SW)")
    if ttl == 0:
        raise ValueError("inherited TTL unsupported (fallback to SW)")
    src = socket.inet_pton(socket.AF_INET, src_v4)
    dst = socket.inet_pton(socket.AF_INET, dst_v4)
    if src == bytes(4) or dst == bytes(4):
        raise ValueError("wildcard endpoint unsupported (fallback to SW)")
    return struct.pack("!BBHHHBBH4s4s", 0x45, tos & 0xFC, 0, 0, 0, ttl, 0x29, 0, src, dst)


def build_4in6_outer_template(
    src_v6: str,
    dst_v6: str,
    hop_limit: int = 64,
    *,
    tclass: int = 0,
    flowlabel: int = 0,
    ext_hdr: bool = False,
    nested: bool = False,
) -> bytes:
    """Build the 40-byte outer IPv6 template for INSERT_L3_HDR (0x44) 4in6 encap."""
    if nested:
        raise ValueError("nested tunnels unsupported (fallback to SW)")
    if ext_hdr:
        raise ValueError("encapsulation-limit option header unsupported (fallback to SW)")
    if hop_limit == 0:
        raise ValueError("inherited hop limit unsupported (fallback to SW)")
    if flowlabel >> 20:
        raise ValueError("flow label wider than 20 bits")
    src = socket.inet_pton(socket.AF_INET6, src_v6)
    dst = socket.inet_pton(socket.AF_INET6, dst_v6)
    if src == bytes(16) or dst == bytes(16):
        raise ValueError("wildcard endpoint unsupported (fallback to SW)")
    word0 = (6 << 28) | ((tclass & 0xFC) << 20) | flowlabel
    return struct.pack("!IHBB16s16s", word0, 0, 0x04, hop_limit, src, dst)


def test_sp_arena_layout_is_non_overlapping_and_within_1984_bytes():
    layout = [
        ArenaSlice("f266_f334_ctl_punt", 0x40, 136),
        ArenaSlice("f332_rss_punt_ports", 0x100, 384),
        ArenaSlice("w3_3_6in4_hook", 0x280, 128),
        ArenaSlice("w3_3_4in6_hook", 0x300, 128),
    ]
    assert validate_sp_arena(layout) == []

    # Overlap must fail
    bad_overlap = layout + [ArenaSlice("bad", 0x2C0, 64)]
    assert any("overlaps" in e for e in validate_sp_arena(bad_overlap))

    # Overflow > 1984B must fail
    bad_overflow = layout + [ArenaSlice("too_big", 1920, 128)]
    assert any("1984B" in e for e in validate_sp_arena(bad_overflow))


def test_6in4_and_4in6_outer_templates_and_fallbacks():
    h4 = build_6in4_outer_template("198.51.100.1", "198.51.100.2", ttl=64)
    assert len(h4) == 20 and h4[0] == 0x45 and h4[9] == 0x29

    h6 = build_4in6_outer_template("2001:db8::1", "2001:db8::2", hop_limit=64)
    assert len(h6) == 40 and (h6[0] >> 4) == 6 and h6[6] == 0x04

    for kwargs in ({"dynamic_df": True}, {"nested": True}):
        try:
            build_6in4_outer_template("198.51.100.1", "198.51.100.2", **kwargs)
            assert False, f"expected refusal for {kwargs}"
        except ValueError:
            pass


def _kunit_golden(name: str) -> bytes:
    source = (FDO_DIR / "tests/fdo_test_tunnel.c").read_text()
    match = re.search(rf"{name}\[[^\]]*\] = \{{(.*?)\}};", source, re.DOTALL)
    assert match, f"{name} missing from fdo_test_tunnel.c"
    return bytes(int(tok, 16) for tok in re.findall(r"0x[0-9a-fA-F]{2}", match.group(1)))


def test_kunit_golden_templates_match_host_model():
    assert _kunit_golden("fdo_tnl_golden_6in4") == build_6in4_outer_template(
        "198.51.100.1", "198.51.100.2", ttl=64, tos=0xBB)
    assert _kunit_golden("fdo_tnl_golden_4in6") == build_4in6_outer_template(
        "2001:db8::1", "2001:db8::2", hop_limit=64, tclass=0xB8, flowlabel=0x12345)


def test_model_refuses_per_packet_outer_fields():
    for kwargs in ({"ttl": 0}, {"dynamic_df": True}, {"nested": True}):
        with pytest.raises(ValueError):
            build_6in4_outer_template("198.51.100.1", "198.51.100.2", **kwargs)
    with pytest.raises(ValueError):
        build_6in4_outer_template("0.0.0.0", "198.51.100.2")
    for kwargs in ({"hop_limit": 0}, {"ext_hdr": True}, {"flowlabel": 1 << 20}):
        with pytest.raises(ValueError):
            build_4in6_outer_template("2001:db8::1", "2001:db8::2", **kwargs)
    with pytest.raises(ValueError):
        build_4in6_outer_template("2001:db8::1", "::")


def _function(source: str, signature: str) -> str:
    """Return the definition of a C function, skipping earlier prototypes."""
    start = source.index(signature)
    while source.index(";", start) < source.index("{", start):
        start = source.index(signature, start + 1)
    end = source.index("\n}", start) + 2
    return source[start:end]


def test_tunnel_offload_switch_is_default_off_and_built():
    source = (FDO_DIR / "fdo_tunnel.c").read_text()
    assert re.search(r"^static bool fdo_tunnel_offload;$", source, re.MULTILINE)
    assert "module_param_cb(tunnel_offload, &fdo_tunnel_offload_ops, &fdo_tunnel_offload, 0644);" in source
    assert "fdo_tunnel.o" in (FDO_DIR / "Kbuild").read_text()
    assert "fdo_test_tunnel.o" in (FDO_DIR / "tests/Kbuild").read_text()
    assert "&fdo_tunnel_suite" in (FDO_DIR / "tests/fdo_test_main.c").read_text()


def test_replace_runs_tunnel_gate_only_when_enabled_and_fails_closed():
    source = (FDO_DIR / "fdo_flow_offload.c").read_text()
    replace = _function(source, "static int fdo_flow_offload_replace(")
    gate = _function(source, "static int fdo_tnl_replace_gate(")

    call = replace.index("fdo_tnl_replace_gate(&key, egress_dev, f->cookie, &tnl_path)")
    assert replace.rindex("if (fdo_tnl_enabled())", 0, call) > replace.index(
        "rc = fdo_parse_action(f, &key, &action_flags, &oif, &egress_dev,")
    # Without tunnel_offload a TUNNEL_ENCAP action is refused in parse_action.
    parse = _function(source, "static int fdo_parse_action(")
    encap = parse[parse.index("case FLOW_ACTION_TUNNEL_ENCAP:"):]
    encap = encap[:encap.index("break;")]
    assert "if (!fdo_tnl_enabled() || tnl->mode)" in encap
    assert "fdo_tnl_info_params(act->tunnel, tnl)" in encap
    assert "case FLOW_ACTION_TUNNEL_DECAP:" not in parse
    # Only an approved encap returns 1; decap and every refusal return
    # -EOPNOTSUPP, a non-tunnel flow returns 0.
    assert gate.count("return 1;") == 1 and gate.count("return 0;") == 1
    for verdict in ("FDO_TNL_DECAP_SOFTWARE", "FDO_TNL_NO_PATH", "FDO_TNL_TRANSIT",
                    "FDO_TNL_COMBO", "FDO_TNL_PATH_MISMATCH", "FDO_TNL_MTU",
                    "FDO_TNL_NO_EMITTER"):
        assert verdict in gate, verdict
    assert "#ifndef FMAN_PCD_FE_TNL_INSERT" in gate
    ok = gate.index("return 1;")
    assert gate.rindex("if (v != FDO_TNL_OK", 0, ok) > gate.index("FDO_TNL_MTU")
    # Approved tunnel flows skip the z11 inner next-hop lookup, resolve the
    # underlay next hop through the neighbour path (so MAC changes republish)
    # and must agree with the rule's REDIRECT and ETH mangles.
    assert "if (!tnl_encap) {" in replace
    assert "key.nh_family = nh_v6 ? FDO_FLOW_NH_IPV6 : FDO_FLOW_NH_IPV4;" in replace
    assert "ether_addr_equal(key.next_hop_mac, tnl_path.eth.hdr)" in replace
    assert "ether_addr_equal(key.egress_mac, tnl_path.eth.hdr + ETH_ALEN)" in replace
    assert "if (tnl_path.p.mode && (!tnl_encap || pppoe))" in replace
    # The F-262 MTU block refuses an oversize-capable tunnel flow.
    assert "emtu < fdo_tnl_rx_max_ip(in_mtu))" in replace


def test_hw_insert_hands_template_to_f358_only():
    source = (FDO_DIR / "fdo_flow_offload.c").read_text()
    ins = _function(source, "static int fdo_fe_flow_insert(")
    blk = ins[ins.index("if (key->tnl_type) {"):]
    blk = blk[:blk.index("#endif")]
    assert "#ifdef FMAN_PCD_FE_TNL_INSERT" in blk
    assert "action.tnl_type = key->tnl_type;" in blk
    assert "memcpy(action.tnl_hdr, key->tnl_hdr, key->tnl_hdr_len);" in blk
    assert "return -EOPNOTSUPP;" in blk


def test_tunnel_flows_are_revoked():
    source = (FDO_DIR / "fdo_flow_offload.c").read_text()
    assert "!fdo_devchg_hit(f->key.tnl_ifindex) &&" in _function(
        source, "static int fdo_devchg_collect(")
    fib = _function(source, "static int fdo_fibchg_collect(")
    assert "f->key.tnl_type &&" in fib and "f->key.tnl_remote" in fib
    ev = _function(source, "static int fdo_pppoe_netdev_event(")
    assert "dev->type == ARPHRD_SIT || dev->type == ARPHRD_TUNNEL6" in ev
    assert "event == NETDEV_CHANGE" in ev


def _mtu_rows():
    src = (FDO_DIR / "tests/fdo_test_tunnel.c").read_text()
    table = src[src.index("} fdo_tnl_mtu_cases[] = {"):]
    rows = re.findall(r"\{\s*(\d+),\s*(\d+),\s*(\d+),\s*(\d+),\s*(true|false)\s*\}",
                      table[:table.index("};")])
    assert len(rows) >= 10, "fdo_tnl_mtu_cases missing from fdo_test_tunnel.c"
    return rows


def test_mtu_rule_compiled(tmp_path):
    """Run the module's own rule over the KUnit table. A frame above the port
    MTU still reaches the hardware (B4), so the rule must use what the MAC
    admits."""
    source = (FDO_DIR / "fdo_tunnel.c").read_text()
    rule = source[source.index("unsigned int fdo_tnl_rx_max_ip("):]
    rule = rule[:rule.index("#ifdef FDO_KUNIT_EXPORTS")]
    rows = ",".join("{%s,%s,%s,%s,%s}" % r for r in _mtu_rows())
    prog = tmp_path / "mtu.c"
    prog.write_text(
        "#include <stdbool.h>\n#include <stdio.h>\n"
        "#define ETH_DATA_LEN 1500\n#define VLAN_HLEN 4\n"
        "#define max_t(t, a, b) ((t)(a) > (t)(b) ? (t)(a) : (t)(b))\n"
        + rule +
        "int main(void)\n{\n"
        "\tstruct { unsigned int i, t, l, h; bool ok; } c[] = {" + rows + "};\n"
        "\tint bad = 0;\n"
        "\tfor (unsigned int n = 0; n < sizeof(c) / sizeof(c[0]); n++)\n"
        "\t\tif (fdo_tnl_mtu_ok(c[n].i, c[n].t, c[n].l, c[n].h) != c[n].ok) {\n"
        "\t\t\tprintf(\"row %u\\n\", n);\n\t\t\tbad = 1;\n\t\t}\n"
        "\treturn bad;\n}\n")
    exe = tmp_path / "mtu"
    subprocess.run(["cc", "-Wall", "-Werror", "-o", exe, prog], check=True)
    run = subprocess.run([exe], capture_output=True, text=True)
    assert run.returncode == 0, run.stdout


def test_mtu_rule_matches_the_mac_limit():
    """fdo_tnl_rx_max_ip() mirrors dpaa_apply_max_frame() in patch 0177."""
    patch = next((ROOT / "kernel/common/patches/board").glob("0177-*.patch")).read_text()
    assert ("mfl = max(mtu, ETH_DATA_LEN) + ETH_HLEN + ETH_FCS_LEN + 2 * VLAN_HLEN;"
            in patch)
    source = (FDO_DIR / "fdo_tunnel.c").read_text()
    assert "max_t(unsigned int, mtu, ETH_DATA_LEN) + 2 * VLAN_HLEN" in source


def test_tunnel_gate_preserves_w2_6_holds():
    source = (FDO_DIR / "fdo_flow_offload.c").read_text()
    gate = _function(source, "static int fdo_tnl_replace_gate(")
    tunnel = (FDO_DIR / "fdo_tunnel.c").read_text()
    xfrm = _function(tunnel, "bool fdo_tnl_net_xfrm_allows(")

    assert "fdo_flow_ingress_eligible_rcu(tdev)" in gate
    assert "fdo_flow_ingress_eligible_rcu(link)" in gate
    assert "FDO_TNL_HOLD_PATH" in gate and "FDO_TNL_HOLD_XFRM" in gate
    assert "XFRM_POLICY_IN" in gate and "XFRM_POLICY_OUT" in gate
    assert "policy_count[dir]" in xfrm and "policy_default[dir]" in xfrm
    # The replace path checks the conntrack zone before any tunnel gate.
    replace = _function(source, "static int fdo_flow_offload_replace(")
    assert replace.index("fdo_flow_cookie_default_zone(f->cookie)") < replace.index(
        "fdo_tnl_replace_gate(")


def test_tunnel_netdev_identification_is_exact():
    source = (FDO_DIR / "fdo_tunnel.c").read_text()
    params = _function(source, "bool fdo_tnl_dev_params(")
    # vti6 shares ARPHRD_TUNNEL6; match on the link kind as well.
    assert "ARPHRD_SIT" in params and '"sit"' in params
    assert "ARPHRD_TUNNEL6" in params and '"ip6tnl"' in params
    assert "IP6_TNL_F_IGN_ENCAP_LIMIT" in params
    assert "IP6_TNL_F_USE_ORIG_TCLASS" in params
    assert "IP6_TNL_F_USE_ORIG_FLOWLABEL" in params
    assert "IP6_TNL_F_RCV_DSCP_COPY" in params
    assert "IFF_ISATAP" in params
