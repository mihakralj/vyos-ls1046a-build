"""A VLAN left on defunct_<ifname> after VPP takes an XDP NIC is created again: runs the helper patch 088 adds."""
import re
from pathlib import Path

import pytest

pytestmark = pytest.mark.host
PATCH = next(p for d in ('../data', '.') for p in (Path(__file__).parent / d).glob('vyos-1x-088-*.patch'))


def _added():
    return '\n'.join(l[1:] for l in PATCH.read_text().splitlines() if l.startswith('+') and not l.startswith('+++'))


@pytest.mark.parametrize('kernel, changed', [
    ({'ifname': 'eth3.10', 'link': 'defunct_eth3'}, True),  # VPP took eth3, the VLAN stayed on the NIC
    ({'ifname': 'eth3.10', 'link': 'eth3'}, False),
    ({'ifname': 'eth3.10', 'link_netnsid': 0}, False),  # parent in another namespace: no link name to compare
    (None, False),  # VLAN does not exist yet
])
def test_parent_change_is_detected(kernel, changed):
    body = re.search(r'^def vlan_parent_changed.*?^    return [^\n]*', _added(), re.M | re.S).group(0)
    scope = {'get_interface_config': lambda ifname: kernel}
    exec(body, scope)
    assert scope['vlan_parent_changed']('eth3.10', 'eth3') is changed


def test_vif_and_vif_s_are_created_again():
    calls = re.findall(r'vlan_parent_changed\(\s*(\w+),\s*ifname\s*\)', _added())
    assert sorted(calls) == ['vif_ifname', 'vif_s_ifname']
