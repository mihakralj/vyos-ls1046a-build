"""Host contract tests for FDO Phase 1.1 YNL telemetry (NAT, first-seen, fallbacks)."""

from pathlib import Path
import re

import pytest
import yaml


pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
FDO_DIR = ROOT / "kernel/fdo/oot-modules/fdo"
YAML_SPEC = ROOT / "kernel/fdo/uapi/fdo.yaml"
UAPI_H = FDO_DIR / "include/uapi/linux/fdo/fdo.h"
INTERNAL_H = FDO_DIR / "include/fdo_internal.h"
GENL_C = FDO_DIR / "fdo_genl.c"
ATTR_C = FDO_DIR / "fdo_genl_attr.c"
FLOW_C = FDO_DIR / "fdo_flow.c"
OFFLOAD_C = FDO_DIR / "fdo_flow_offload.c"
STATS_C = FDO_DIR / "fdo_stats.c"
SHOW_OFFLOAD = ROOT / "data/vyos-1x-files/src/op_mode/show_offload.py"
SHOW_FDO = ROOT / "data/vyos-1x-files/src/op_mode/show_fdo_offload.py"

EXPECTED_FLOW_NEW_ATTRS = [
    ("first-seen-ns", "FDO_FLOW_ATTR_FIRST_SEEN_NS", "u64", "NLA_U64"),
    ("nat-flags", "FDO_FLOW_ATTR_NAT_FLAGS", "u8", "NLA_U8"),
    ("nat-src-ip", "FDO_FLOW_ATTR_NAT_SRC_IP", "binary", "NLA_BINARY"),
    ("nat-dst-ip", "FDO_FLOW_ATTR_NAT_DST_IP", "binary", "NLA_BINARY"),
    ("nat-sport", "FDO_FLOW_ATTR_NAT_SPORT", "u16", "NLA_U16"),
    ("nat-dport", "FDO_FLOW_ATTR_NAT_DPORT", "u16", "NLA_U16"),
]

EXPECTED_FALLBACK_ATTRS = [
    ("admission-gate", "FDO_FALLBACK_ATTR_ADMISSION_GATE"),
    ("policy-fenced", "FDO_FALLBACK_ATTR_POLICY_FENCED"),
    ("unsupported-proto", "FDO_FALLBACK_ATTR_UNSUPPORTED_PROTO"),
    ("unsupported-action", "FDO_FALLBACK_ATTR_UNSUPPORTED_ACTION"),
    ("neigh-unresolved", "FDO_FALLBACK_ATTR_NEIGH_UNRESOLVED"),
    ("port-unengaged", "FDO_FALLBACK_ATTR_PORT_UNENGAGED"),
    ("max-flows", "FDO_FALLBACK_ATTR_MAX_FLOWS"),
    ("hw-error", "FDO_FALLBACK_ATTR_HW_ERROR"),
]


def _extract_enum_members(src: str, enum_name: str) -> list[str]:
    m = re.search(rf"enum\s+{enum_name}\s*\{{(.*?)\}};", src, re.S)
    assert m, f"enum {enum_name} not found"
    body = re.sub(r"/\*.*?\*/", "", m.group(1), flags=re.S)
    body = re.sub(r"//.*", "", body)
    members = []
    for tok in body.split(","):
        tok = tok.strip()
        if not tok:
            continue
        name = tok.split("=")[0].strip()
        if name and not name.startswith("__"):
            members.append(name)
    return members


def test_yaml_and_uapi_lockstep():
    spec = yaml.safe_load(YAML_SPEC.read_text())
    uapi = UAPI_H.read_text()

    sets = {s["name"]: s for s in spec["attribute-sets"]}
    assert "fallback" in sets
    assert "flow" in sets
    assert "info" in sets

    # Verify fallback attribute-set order matches enum fdo_fallback_attr.
    fb_yaml = [a["name"] for a in sets["fallback"]["attributes"]]
    assert fb_yaml == [name for name, _ in EXPECTED_FALLBACK_ATTRS]
    for a in sets["fallback"]["attributes"]:
        assert a["type"] == "u64", a

    fb_enum = _extract_enum_members(uapi, "fdo_fallback_attr")
    assert fb_enum[0] == "FDO_FALLBACK_ATTR_UNSPEC"
    assert fb_enum[1:] == [macro for _, macro in EXPECTED_FALLBACK_ATTRS]

    # Verify FDO_INFO_ATTR_FALLBACK in both fdo.yaml and fdo.h at the same index.
    info_yaml = [a["name"] for a in sets["info"]["attributes"]]
    info_enum = _extract_enum_members(uapi, "fdo_info_attr")
    assert info_enum[0] == "FDO_INFO_ATTR_UNSPEC"
    assert len(info_yaml) == len(info_enum) - 1
    assert info_yaml[-1] == "fallback"
    assert info_enum[-1] == "FDO_INFO_ATTR_FALLBACK"
    fb_info_attr = sets["info"]["attributes"][-1]
    assert fb_info_attr["type"] == "nest"
    assert fb_info_attr["nested-attributes"] == "fallback"

    # Verify flow attribute-set order matches enum fdo_flow_attr 1:1.
    flow_yaml_attrs = {a["name"]: a for a in sets["flow"]["attributes"]}
    flow_yaml_names = [a["name"] for a in sets["flow"]["attributes"]]
    flow_enum = _extract_enum_members(uapi, "fdo_flow_attr")
    assert flow_enum[0] == "FDO_FLOW_ATTR_UNSPEC"
    assert len(flow_yaml_names) == len(flow_enum) - 1

    for yname, macro, ytype, _ in EXPECTED_FLOW_NEW_ATTRS:
        assert yname in flow_yaml_attrs
        assert flow_yaml_attrs[yname]["type"] == ytype
        if yname in ("nat-sport", "nat-dport"):
            assert flow_yaml_attrs[yname].get("byte-order") == "big-endian"
        y_idx = flow_yaml_names.index(yname) + 1
        assert flow_enum[y_idx] == macro

    # Verify dump-flows and get-flow ops expose all new flow attributes.
    ops = {o["name"]: o for o in spec["operations"]["list"]}
    for op_name, section in (("dump-flows", "dump"), ("get-flow", "do")):
        reply_attrs = ops[op_name][section]["reply"]["attributes"]
        for yname, _, _, _ in EXPECTED_FLOW_NEW_ATTRS:
            assert yname in reply_attrs, f"{yname} missing from {op_name} reply"

    # UAPI header defines FDO_NATF_* without kernel-only BIT().
    for bit_idx, name in enumerate(("FDO_NATF_SNAT", "FDO_NATF_DNAT", "FDO_NATF_SPAT", "FDO_NATF_DPAT")):
        assert re.search(rf"#define\s+{name}\s+\(1u\s*<<\s*{bit_idx}\)", uapi), name
    assert "BIT(" not in uapi


def test_genl_policies_and_emitters():
    attr = ATTR_C.read_text()
    genl = GENL_C.read_text()

    # fdo_fallback_policy must be defined, exported, and referenced from fdo_info_policy.
    assert "const struct nla_policy fdo_fallback_policy[FDO_FALLBACK_ATTR_MAX + 1]" in attr
    assert "EXPORT_SYMBOL_GPL(fdo_fallback_policy);" in attr
    for _, macro in EXPECTED_FALLBACK_ATTRS:
        assert f"[{macro}]" in attr
    assert "[FDO_INFO_ATTR_FALLBACK]" in attr
    assert "NLA_POLICY_NESTED(fdo_fallback_policy)" in attr

    # fdo_flow_policy covers all new flow attrs so strict nla_parse() succeeds.
    fp_start = attr.index("const struct nla_policy fdo_flow_policy[")
    fp = attr[fp_start:attr.index("\n};", fp_start) + 3]
    for _, macro, _, nla_type in EXPECTED_FLOW_NEW_ATTRS:
        assert f"[{macro}]" in fp and nla_type in fp

    # fdo_genl_fill_one_flow emits first_seen_ns and conditional NAT attrs.
    ff_start = genl.index("int fdo_genl_fill_one_flow(")
    ff = genl[ff_start:genl.index("EXPORT_SYMBOL_GPL(fdo_genl_fill_one_flow);", ff_start)]
    assert "FDO_FLOW_ATTR_FIRST_SEEN_NS" in ff
    assert "f->first_seen_ns" in ff
    assert "FDO_FLOW_ATTR_NAT_FLAGS" in ff
    assert "FDO_FLOW_ATTR_NAT_SRC_IP" in ff
    assert "FDO_FLOW_ATTR_NAT_DST_IP" in ff
    assert "FDO_FLOW_ATTR_NAT_SPORT" in ff
    assert "FDO_FLOW_ATTR_NAT_DPORT" in ff

    # fdo_genl_get_info_fill emits nested FDO_INFO_ATTR_FALLBACK.
    gi_start = genl.index("int fdo_genl_get_info_fill(")
    gi = genl[gi_start:genl.index("EXPORT_SYMBOL_GPL(fdo_genl_get_info_fill);", gi_start)]
    assert "FDO_INFO_ATTR_FALLBACK" in gi
    assert "fdo_fallback_snapshot" in gi
    for _, macro in EXPECTED_FALLBACK_ATTRS:
        assert macro in gi


def test_flow_first_seen_and_fallback_instrumentation():
    flow_c = FLOW_C.read_text()
    offload_c = OFFLOAD_C.read_text()
    stats_c = STATS_C.read_text()
    internal_h = INTERNAL_H.read_text()

    assert "u64 first_seen_ns;" in internal_h
    assert "int hw_fallback_rc;" in internal_h
    assert "f->first_seen_ns = ktime_get_ns();" in flow_c
    assert "f->hw_fallback_rc = rc;" in flow_c
    # S7 unlocked admission-gate fast path must also increment admission-gate.
    assert re.search(
        r"if \(fdo_flow_replace_deferred_unlocked\(cb_priv, f\)\)\s*\{\s*"
        r"fdo_fallback_inc\(FDO_FALLBACK_ADMISSION_GATE\);",
        offload_c,
    )

    # Fallback counter storage lives in fdo_stats.c with exported helpers.
    assert "void fdo_fallback_inc(" in stats_c
    assert "void fdo_fallback_snapshot(" in stats_c

    # Every fallback reason is actually incremented somewhere in fdo_flow*.c.
    combined = flow_c + "\n" + offload_c
    for reason in (
        "FDO_FALLBACK_ADMISSION_GATE",
        "FDO_FALLBACK_POLICY_FENCED",
        "FDO_FALLBACK_UNSUPPORTED_PROTO",
        "FDO_FALLBACK_UNSUPPORTED_ACTION",
        "FDO_FALLBACK_NEIGH_UNRESOLVED",
        "FDO_FALLBACK_PORT_UNENGAGED",
        "FDO_FALLBACK_MAX_FLOWS",
        "FDO_FALLBACK_HW_ERROR",
    ):
        assert f"fdo_fallback_inc({reason})" in combined, reason


def test_vyos_cli_renders_nat_age_and_fallbacks():
    so = SHOW_OFFLOAD.read_text()
    sa = SHOW_FDO.read_text()

    for txt in (so, sa):
        assert "nat-flags" in txt
        assert "nat-src-ip" in txt
        assert "nat-dst-ip" in txt
        assert "nat-sport" in txt
        assert "nat-dport" in txt
        assert "first-seen-ns" in txt

    assert "fallback" in so
    assert "get-info" in so


@pytest.fixture
def offload_clis(monkeypatch):
    import importlib.util
    import sys
    import types

    # Stub VyOS runtime modules not installed on the build host.
    vyos_mod = types.ModuleType("vyos")
    cfg_mod = types.ModuleType("vyos.configquery")
    cfg_mod.ConfigTreeQuery = object
    utils_mod = types.ModuleType("vyos.utils")
    proc_mod = types.ModuleType("vyos.utils.process")
    proc_mod.rc_cmd = lambda cmd: (0, "")
    tab_mod = types.ModuleType("tabulate")
    tab_mod.tabulate = lambda rows, headers=(), tablefmt="simple": str(rows)

    for name, mod in (
        ("vyos", vyos_mod),
        ("vyos.configquery", cfg_mod),
        ("vyos.utils", utils_mod),
        ("vyos.utils.process", proc_mod),
        ("tabulate", tab_mod),
    ):
        monkeypatch.setitem(sys.modules, name, mod)

    def _load(path: Path, modname: str):
        spec = importlib.util.spec_from_file_location(modname, path)
        m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m)
        return m

    # show_offload imports the real inspection-bypass guard, which needs only vyos.ConfigError
    vyos_mod.ConfigError = type("ConfigError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "vyos.fdo_inspection_guard",
                        _load(ROOT / "data/vyos-1x-files/python/vyos/fdo_inspection_guard.py",
                              "vyos.fdo_inspection_guard"))
    return _load(SHOW_OFFLOAD, "show_offload_test"), _load(SHOW_FDO, "show_fdo_offload_test")


def test_vyos_cli_formatting_helpers(offload_clis):
    so, sa = offload_clis
    for mod in (so, sa):
        assert mod._fmt_nat({}) == "-"
        assert mod._fmt_nat({
            "nat-flags": 1 | 4,
            "nat-src-ip": "0a6302b9",
            "nat-sport": 41234,
        }) == "snat 10.99.2.185:41234"
        assert mod._fmt_nat({
            "nat-flags": 2 | 8,
            "nat-dst-ip": "0a63010a",
            "nat-dport": 8080,
        }) == "dnat 10.99.1.10:8080"
        assert mod._fmt_nat({
            "nat-flags": 1,
            "nat-src-ip": "fd990002000000000000000000000185",
        }) == "snat fd99:2::185"
        # 16-byte IPv6 addresses whose lower 12 bytes are zero must stay IPv6.
        assert mod._fmt_ip("fe800000000000000000000000000000") == "fe80::"
        assert mod._fmt_ip("fd990002000000000000000000000000") == "fd99:2::"
        assert mod._fmt_ip("00000000000000000000000000000000") == "::"
        assert mod._fmt_ip("0a6302b9") == "10.99.2.185"
        assert mod._fmt_age(None, 10_000_000_000) == "-"
        assert mod._fmt_age(0, 10_000_000_000) == "-"
        assert mod._fmt_age(5_000_000_000, 17_500_000_000) == "12s"
        assert mod._fmt_age(0 + 1_000_000_000, 126_000_000_000) == "2m05s"
        assert mod._fmt_age(1_000_000_000, 3_721_000_000_000) == "1h02m"

    assert so._fmt_fallbacks({}) is None
    assert so._fmt_fallbacks({"fallback": {"max-flows": 0, "hw-error": 0}}) == "none"
    assert so._fmt_fallbacks({
        "fallback": {
            "admission-gate": 12,
            "unsupported-action": 3,
            "max-flows": 0,
        }
    }) == "admission-gate=12, unsupported-action=3"


@pytest.mark.parametrize("per_interface", [False, True])
def test_offload_cli_reports_ynl_failure(offload_clis, per_interface, monkeypatch, capsys):
    import sys

    so, sa = offload_clis
    mod, args = (sa, ["--intf-name", "lo"]) if per_interface else (so, ["--action", "flow"])
    monkeypatch.setattr(sys, "argv", [mod.__file__, *args])
    monkeypatch.setattr(mod, "rc_cmd", lambda *_args, **_kwargs: (1, "test YNL unavailable"))
    with pytest.raises(SystemExit) as exc:
        mod.main()
    assert exc.value.code == 1
    assert "test YNL unavailable" in capsys.readouterr().out
