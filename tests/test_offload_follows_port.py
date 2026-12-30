"""Offload follows the port: VLANs inherit it, a bridge or bond needs every member."""

import importlib.util
import subprocess
import sys
import types
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
ROOT = Path(__file__).resolve().parents[1]
BRIDGE = (ROOT / "kernel/fdo/oot-modules/fdo/fdo_bridge.c").read_text()
ON = {"offload": {"ipv4": {}, "ipv6": {}}}


@pytest.fixture
def guard(monkeypatch):
    vyos = types.ModuleType("vyos")
    vyos.ConfigError = type("ConfigError", (Exception,), {})
    monkeypatch.setitem(sys.modules, "vyos", vyos)
    spec = importlib.util.spec_from_file_location(
        "guard_under_test", ROOT / "data/vyos-1x-files/python/vyos/fdo_inspection_guard.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def bridge(*members):
    return {"member": {"interface": {m: {} for m in members}}}


def test_vlan_follows_port_and_bridge_needs_all(guard):
    eth = {"eth1": {}, "eth3": ON, "eth4": {"offload": {"ipv4": {}}},
           "eth2": {**ON, "disable": {}}}
    topo = {"br0": bridge("eth3", "eth4"), "br1": bridge("eth3", "eth1"),
            "br2": bridge("eth3.10", "eth4"), "br3": bridge("eth3", "wlan0"),
            "br4": bridge("eth3", "eth2"), "br5": {}, "br6": bridge("bond0"),
            "bond0": bridge("eth3", "eth4")}

    def on(name, family="ipv4"):
        return guard.is_offloaded(name, family, eth, topo)

    assert on("eth3.10") and on("eth3.10.20") and not on("eth1.10")
    assert on("br0") and on("br0.7") and not on("br0", "ipv6")
    assert on("br2") and on("br6")
    assert not any(map(on, ("br1", "br1.7", "br3", "br4", "br5", "br9")))


def test_partial_bond_stays_in_software(guard):
    eth = {"eth1": {}, "eth3": ON, "eth4": ON}
    topo = {"bond0": bridge("eth3", "eth1"), "bond1": bridge("eth4"),
            "br0": bridge("bond0"), "pppoe0": {"source_interface": "bond0.7"}}
    assert guard.get_software_uppers("ipv4", eth, topo, ["eth3", "eth4"]) == [
        "bond0", "br0", "pppoe0"]


def test_only_partial_bridges_and_what_is_on_them_stay_in_software(guard):
    eth = {"eth1": {}, "eth3": ON, "eth4": ON}
    topo = {"br0": bridge("eth4"), "br1": bridge("eth3", "eth1"), "br2": bridge("eth1"),
            "pppoe0": {"source_interface": "br1.7"}, "pppoe1": {"source_interface": "eth3"}}
    assert guard.get_software_uppers("ipv4", eth, topo, ["eth3", "eth4"]) == ["br1", "pppoe0"]


def test_kernel_bridge_rule(tmp_path):
    start = BRIDGE.index("static bool fdo_bridge_dev_offloaded(")
    (tmp_path / "offloaded.h").write_text(BRIDGE[start:BRIDGE.index("\n}\n", start) + 3])
    binary = tmp_path / "all_ports"
    subprocess.run(["cc", "-std=gnu11", "-Wall", "-Wextra", "-Werror", f"-I{tmp_path}",
                    str(ROOT / "tests/dut/fdo_bridge_all_ports.c"), "-o", str(binary)], check=True)
    subprocess.run([str(binary)], check=True, timeout=30)
    flow_ok = BRIDGE[BRIDGE.index("static bool fdo_bridge_flow_ok("):]
    assert "!fdo_bridge_dev_offloaded(br, fam)" in flow_ok[:flow_ok.index("\n}\n")]


def test_bonding_checks_inspection_like_bridge():
    patch = (ROOT / "data/vyos-1x-096-bonding-offload-guard.patch").read_text()
    for guard_name in ("verify_suricata_offload_guard", "verify_queue_offload_guard"):
        assert f"+    {guard_name}(\n" in patch
    assert "+    bond['_g7_topology'] = get_lower_topology(conf)" in patch


def test_selective_user_flowtable_and_tailscale_exclusions(guard):
    eth = {"eth3": ON, "eth4": ON}
    fw = {"flowtable": {"FT_USER": {"interface": ["eth3.10"], "offload": "software"}}}
    _, ft_by_fam = guard.get_offloaded_ifaces(eth, fw)
    assert "eth3" not in ft_by_fam["ipv4"]
    assert "eth3.10" in ft_by_fam["ipv4"]
    assert "eth4" in ft_by_fam["ipv4"]

    patch_097 = (ROOT / "data/vyos-1x-097-offload-flowtable-tailscale-and-uppers.patch").read_text()
    assert '{{ key }} "tailscale*" return' in patch_097
    assert "if ifname.startswith('tailscale'):" in patch_097
    assert "user_ifaces.update(resolve_base_ifaces(iface, topology))" in patch_097
    assert "peth['_g7_topology'] = get_lower_topology(conf)" in patch_097


def test_bonding_allows_empty_offload_container():
    patch_098 = (ROOT / "data/vyos-1x-098-bonding-empty-offload-container.patch").read_text()
    assert "+            'offload',\n" in patch_098
